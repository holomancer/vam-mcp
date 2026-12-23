# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Which software fed a VR session.

The Quest 3 can reach VaM four ways, and only one of them (SteamVR in the middle) gives hand control
in VaM, so "is a headset connected" is not enough: this says whether SteamVR runs, whether its
headset is usable now, which streamer fed it, and the log lines each verdict came from.

Everything is read, nothing is started or changed. The sources are SteamVR's own log
(``vrserver.txt``), its settings, Virtual Desktop's settings and the process table. A verdict the
log cannot support is ``unknown`` with the reason. Serials and the Windows user name never leave:
log lines, driver names, setting values, binding names, the log folder and error texts are masked.

Ground truth from real SteamVR logs (fixtures in tests/fixtures/vr):

- ``vrserver.txt`` is NOT rewritten per SteamVR start: one file can hold several startups, each
  opened by ``vrserver <ver> startup with PID=<n>``. Only the LAST block is the current session.
- The headset is ``Active HMD set to <driver>.<serial>``. SteamVR logs no class line for the other
  devices, so they are counted by driver, never classified by a serial's suffix.
- ``<n> - entering standby`` / ``leaving standby``: index 0 is always the HMD in OpenVR.

ASCII-only.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from vam_mcp.untrusted_text import neutralize

LOG_TIME_FORMAT = "%a %b %d %Y %H:%M:%S.%f"
_LINE = re.compile(
    r"^(?P<at>[A-Z][a-z]{2} [A-Z][a-z]{2} \d{2} \d{4} \d{2}:\d{2}:\d{2}\.\d{3}) "
    r"\[[A-Za-z]+\] - (?P<text>.*)$"
)
_STARTUP = re.compile(r"^vrserver \S+ startup with PID=(?P<pid>\d+)")
_ACTIVE_HMD = re.compile(r"^Active HMD set to (?P<driver>[^.\s]+)\.(?P<serial>\S+)")
_ADDED = re.compile(
    r"^Driver '(?P<driver>[^']+)' finished adding tracked device "
    r"with serial number '(?P<serial>[^']*)'"
)
_ACTIVATING = re.compile(
    r"started activation of tracked device with serial number '(?P<serial>[^']*)'"
)
_STANDBY = re.compile(r"^(?P<index>\d+) - (?P<what>entering|leaving) standby")
_NO_DEVICES = "No connected devices found"
_DRIVER_NO_HMD = re.compile(
    r"^Unable to load driver \S+ because of error VRInitError_Init_HmdNotFound"
)
_VD_RUNTIME = "VirtualDesktop: Loaded Virtual Desktop runtime"
_VD_NO_STREAMER = "VirtualDesktop: Failed to open DriverData"
_HAND_SHIM = (
    "VirtualDesktop: Shimming new TrackedDeviceClass_Controller with CHandSkeletonShimDriver"
)
_HAND_MODE = "VirtualDesktop: Enabling VRChat hand mode"
_GRACEFUL_EXIT = "[vrserver] Graceful exit"

#: A serial shorter than this is not learned for masking: it would blank unrelated digits.
_MIN_SERIAL = 4
MAX_EVIDENCE = 4
#: An evidence line is untrusted log text: cleaned and cut to this.
MAX_EVIDENCE_CHARS = 300

_QUOTED_SERIAL = re.compile(r"(serial number ')(?![^']*<serial>)[^']*(')")
_HMD_SERIAL = re.compile(r"(Active HMD set to [^.\s]+\.)(?!<serial>)\S+")
#: The user's profile folder in any form a path takes: either separator, a DOUBLED backslash (an
#: OSError's text carries repr() of its path), and a name with spaces in it.
_USER_DIR = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+)[^\\/'\"\r\n]+", re.IGNORECASE)


def parse_log_time(text: str) -> datetime | None:
    """SteamVR's local time stamp (``Wed Nov 11 2026 13:13:27.478``), naive; None if not one."""
    try:
        return datetime.strptime(text, LOG_TIME_FORMAT)
    except ValueError:
        return None


def mask(text: str, serials: Iterable[str]) -> str:
    """Replace every known serial, any quoted ``serial number '...'``, the active HMD's serial
    and the Windows user name. Known serials go first, longest first, so a prefix never splits
    one."""
    for serial in sorted(set(serials), key=len, reverse=True):
        if len(serial) >= _MIN_SERIAL:
            text = text.replace(serial, "<serial>")
    text = _QUOTED_SERIAL.sub(r"\1<serial>\2", text)
    text = _HMD_SERIAL.sub(r"\1<serial>", text)
    return _USER_DIR.sub(r"\1<user>", text)


@dataclass(frozen=True)
class LogVerdict:
    """What one SteamVR session's log supports. ``reason`` explains an ``unknown``."""

    hmd: str
    hmd_driver: str | None
    streamer: str
    other_devices: dict[str, int]
    hand_shims: int
    evidence: list[dict[str, str]]
    startup_pid: int | None
    startup_at: datetime | None
    standby_since: datetime | None
    ended: bool
    reason: str | None
    serials: frozenset[str] = field(default_factory=frozenset)


def _learn(serials: set[str], serial: str) -> None:
    if len(serial) >= _MIN_SERIAL:
        serials.add(serial)
    base = serial.split("_", 1)[0]
    if len(base) >= _MIN_SERIAL:
        serials.add(base)


def parse_vrserver_log(lines: Iterable[str]) -> LogVerdict:
    """Walk the LAST session in a vrserver log. The last event wins: a session can log no headset
    first and get one when the Streamer starts."""
    parsed: list[tuple[str, str]] = []
    for raw in lines:
        m = _LINE.match(raw.rstrip("\r\n"))
        if m is not None:
            parsed.append((m.group("at"), m.group("text")))
    start_pid: int | None = None
    start_at: datetime | None = None
    for i in range(len(parsed) - 1, -1, -1):
        sm = _STARTUP.match(parsed[i][1])
        if sm is not None:
            start_pid = int(sm.group("pid"))
            start_at = parse_log_time(parsed[i][0])
            parsed = parsed[i:]
            break

    serials: set[str] = set()
    active: tuple[str, str, str, str] | None = None  # driver, serial, at, text
    not_found: tuple[str, str] | None = None
    last_presence = ""  # "active" | "none": the later of the two wins
    driver_no_hmd: tuple[str, str] | None = None
    added: list[tuple[str, str]] = []
    standby: tuple[str, str, str] | None = None  # what, at, text
    vd_runtime: tuple[str, str] | None = None
    vd_no_streamer: tuple[str, str] | None = None
    hand_mode: tuple[str, str] | None = None
    shims = 0
    ended = False
    for at, text in parsed:
        if (hm := _ACTIVE_HMD.match(text)) is not None:
            active = (hm.group("driver"), hm.group("serial"), at, text)
            standby = None  # an older standby is not this headset's
            _learn(serials, hm.group("serial"))
            last_presence = "active"
        elif text.startswith(_NO_DEVICES):
            not_found = (at, text)
            last_presence = "none"
        elif _DRIVER_NO_HMD.match(text):
            driver_no_hmd = driver_no_hmd or (at, text)
        elif (am := _ADDED.match(text)) is not None:
            added.append((am.group("driver"), am.group("serial")))
            _learn(serials, am.group("serial"))
        elif (sb := _STANDBY.match(text)) is not None:
            if sb.group("index") == "0":
                standby = (sb.group("what"), at, text)
        elif text.startswith(_VD_RUNTIME):
            vd_runtime = (at, text)
        elif text.startswith(_VD_NO_STREAMER):
            vd_no_streamer = vd_no_streamer or (at, text)
        elif text.startswith(_HAND_SHIM):
            shims += 1
        elif text.startswith(_HAND_MODE):
            hand_mode = hand_mode or (at, text)
        elif text.startswith(_GRACEFUL_EXIT):
            ended = True
        if (act := _ACTIVATING.search(text)) is not None:
            _learn(serials, act.group("serial"))

    reason: str | None = None
    hmd_driver: str | None = None
    standby_since: datetime | None = None
    chosen: list[tuple[str, str]] = []
    if last_presence == "active" and active is not None:
        hmd_driver = active[0]
        chosen.append((active[2], active[3]))
        if standby is not None and standby[0] == "entering":
            hmd = "standby"
            standby_since = parse_log_time(standby[1])
            chosen.append((standby[1], standby[2]))
        else:
            hmd = "connected"
        if hmd_driver == "vrlink":
            # Checked first: the VD Streamer can run while the user came in by Steam Link.
            streamer = "steamlink"
        elif vd_runtime is not None:
            streamer = "virtualdesktop"
            chosen.insert(1, vd_runtime)
        else:
            streamer = f"other:{hmd_driver}"
    elif not_found is not None or driver_no_hmd is not None:
        hmd, streamer = "not_found", "none"
        chosen.append(not_found or driver_no_hmd)  # type: ignore[arg-type]
        if vd_no_streamer is not None:
            chosen.append(vd_no_streamer)
    else:
        hmd, streamer = "unknown", "unknown"
        reason = (
            "the log has no SteamVR session in it"
            if not parsed
            else "the session's log names no headset and no 'no headset' line yet"
        )
    if hand_mode is not None:
        chosen.append(hand_mode)
    if not chosen and start_pid is not None:
        chosen.append(next((p for p in parsed if _STARTUP.match(p[1])), parsed[0]))

    hmd_serial = active[1] if active is not None and hmd_driver is not None else None
    others: dict[str, int] = {}
    for driver, serial in added:
        if serial != hmd_serial:
            others[driver] = others.get(driver, 0) + 1
    # Driver names are log text too. Masked only here, once nothing compares them any more.
    if hmd_driver is not None:
        streamer = mask(streamer, serials)
        hmd_driver = mask(hmd_driver, serials)
    masked: dict[str, int] = {}
    for driver, count in others.items():
        name = mask(driver, serials)
        masked[name] = masked.get(name, 0) + count
    evidence = [
        {"at": at, "line": neutralize(mask(text, serials), MAX_EVIDENCE_CHARS)[0]}
        for at, text in chosen[:MAX_EVIDENCE]
    ]
    return LogVerdict(
        hmd=hmd,
        hmd_driver=hmd_driver,
        streamer=streamer,
        other_devices=masked,
        hand_shims=shims,
        evidence=evidence,
        startup_pid=start_pid,
        startup_at=start_at,
        standby_since=standby_since,
        ended=ended,
        reason=reason,
        serials=frozenset(serials),
    )


# --- the block -----------------------------------------------------------------------------------

#: The tail of vrserver.txt that is read: it must reach the last startup line.
LOG_TAIL_BYTES = 4 * 1024 * 1024
STEAMVR_EXE = "vrserver.exe"
VD_STREAMER_EXE = "virtualdesktop.streamer.exe"
VD_SERVICE_EXE = "virtualdesktop.service.exe"
NOT_THE_RUNNING_SESSION = "the log's last session is not the running SteamVR"
LOG_TOO_LARGE = "session log too large"
VAM_APP_KEY = "application.generated.unity.vam.exe"
#: The render keys reported from SteamVR's own block and VaM's per-app block, as SteamVR's name ->
#: the name reported; never the whole file (it holds an installID and the last headset's serial).
#: Two are renamed: "...Override" reads like an instruction to the hub's
#: untrusted-text scan, which flagged every status that carried one.
RENDER_KEYS: dict[str, str] = {
    "motionSmoothing": "motionSmoothing",
    "motionSmoothingOverride": "motionSmoothingApp",
    "supersampleManualOverride": "supersampleManual",
    "supersampleScale": "supersampleScale",
    "worldScale": "worldScale",
    "preferredRefreshRate": "preferredRefreshRate",
    "allowSupersampleFiltering": "allowSupersampleFiltering",
}
MOTION_SMOOTHING_DEFAULT = "not set (SteamVR's default)"
_BINDING = re.compile(r"^(?P<type>.+)_\d{6}_CurrentURL_steamvrinput$")
#: Set in the headset's Virtual Desktop app; no PC-side file holds them.
VD_NOT_ON_PC: tuple[str, ...] = ("bitrate", "refreshRate")
_MAX_SETTING_TEXT = 80


@dataclass(frozen=True)
class LogTail:
    """The end of a log, as lines; ``truncated`` when the file was longer than what was read."""

    lines: list[str]
    truncated: bool


@dataclass(frozen=True)
class VrOps:
    """The reads the block needs. Each may raise or return junk; the block catches both."""

    processes: Callable[[], dict[str, list[int]]]  # lower-case exe name -> pids
    openvr_paths: Callable[[], Any]  # openvrpaths.vrpath, parsed
    read_log: Callable[[Path], LogTail]
    vd_settings: Callable[[], Any]  # StreamerSettings.json, parsed
    steamvr_settings: Callable[[Path], Any]  # <config>\steamvr.vrsettings, parsed
    now: Callable[[], float]  # epoch seconds


def _first_path(doc: Any, key: str) -> str | None:
    entry = doc.get(key) if isinstance(doc, dict) else None
    if isinstance(entry, list) and entry and isinstance(entry[0], str) and entry[0].strip():
        return entry[0]
    return None


def _scalar(value: Any) -> Any:
    """A setting's value when it is a plain scalar; None otherwise (never a nested object)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float) and math.isfinite(value):
        return value
    if isinstance(value, str) and len(value) <= _MAX_SETTING_TEXT:
        return mask(value, ())
    return None


def steamvr_settings_view(doc: Any) -> dict[str, Any]:
    """The allow-listed render settings and the NAMES of VaM's chosen controller bindings."""
    if not isinstance(doc, dict):
        # Nothing read is not "SteamVR's default"; it is unknown.
        return {"known": False, "reason": "steamvr.vrsettings is not a JSON object"}
    out: dict[str, Any] = {"motionSmoothing": MOTION_SMOOTHING_DEFAULT}
    steamvr = doc.get("steamvr")
    if isinstance(steamvr, dict):
        for key, name in RENDER_KEYS.items():
            value = _scalar(steamvr.get(key))
            if value is not None:
                out[name] = value
    app = doc.get(VAM_APP_KEY)
    app_view: dict[str, Any] = {}
    names: set[str] = set()
    if isinstance(app, dict):
        for key, raw in app.items():
            if key in RENDER_KEYS and (value := _scalar(raw)) is not None:
                app_view[RENDER_KEYS[key]] = value
            elif isinstance(key, str) and (m := _BINDING.match(key)) is not None:
                names.add(mask(m.group("type"), ()))
    out["vamApp"] = app_view
    out["vamBindings"] = sorted(names)
    return out


def vd_settings_view(doc: Any) -> dict[str, Any]:
    """Only DeviceName, LastConnectDate and CodecName: the file also holds accounts and an id."""
    out: dict[str, Any] = {}
    if not isinstance(doc, dict):
        return out
    for key, name in (
        ("DeviceName", "lastHeadset"),
        ("LastConnectDate", "lastConnect"),
        ("CodecName", "codec"),
    ):
        value = doc.get(key)
        if isinstance(value, str) and value and len(value) <= _MAX_SETTING_TEXT:
            out[name] = mask(value, ())
    return out


def _try(errors: dict[str, str], key: str, read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception as exc:  # noqa: BLE001 - every read is best-effort: say why, never fail
        errors[key] = _describe(exc)
        return None


def _describe(exc: BaseException) -> str:
    """Why a read failed, WITHOUT the path an OSError carries: the reason names the
    file it was about itself. Masked all the same, for any other exception's text."""
    if isinstance(exc, OSError) and exc.strerror:
        return f"{type(exc).__name__}: {exc.strerror}"
    return mask(f"{type(exc).__name__}: {exc}", ())


def _since(now: float | None, then: datetime | None) -> float | None:
    if now is None or then is None:
        return None
    try:
        gap = now - then.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    return round(gap, 1) if gap >= 0 else None


def _session_view(verdict: LogVerdict) -> dict[str, Any]:
    past: dict[str, Any] = {"hmd": verdict.hmd, "streamer": verdict.streamer}
    if verdict.startup_at is not None:
        past["startedAt"] = verdict.startup_at.strftime(LOG_TIME_FORMAT)[:-3]
    past["evidence"] = verdict.evidence
    return past


def vr_block(
    ops: VrOps, *, vam: Mapping[str, Any] | None = None, preflight: bool = False
) -> dict[str, Any]:
    """The `vr` block of vam_process. Never raises: a failed read becomes a
    reason (without the clock, only the elapsed times are left out).

    ``preflight`` is the block a ``vr: true`` launch takes BEFORE it spawns VaM: VaM starts
    SteamVR itself, so its hints never ask the user to start it.
    """
    errors: dict[str, str] = {}
    raw_procs = _try(errors, "processes", ops.processes)
    procs = (
        {
            str(k).lower(): [p for p in v if type(p) is int] if isinstance(v, list) else []
            for k, v in raw_procs.items()
        }
        if isinstance(raw_procs, dict)
        else None
    )
    raw_now = _try(errors, "now", ops.now)
    now = float(raw_now) if isinstance(raw_now, int | float) and math.isfinite(raw_now) else None
    paths = _try(errors, "openvr", ops.openvr_paths)
    log_dir, config_dir = _first_path(paths, "log"), _first_path(paths, "config")

    steamvr_pids = list(procs.get(STEAMVR_EXE) or []) if procs is not None else []
    steamvr: dict[str, Any] = {
        # None = unknown (the process table could not be read), never "not running"
        "running": bool(steamvr_pids) if procs is not None else None,
        "logDir": mask(log_dir, ()) if log_dir else None,
    }
    settings_doc = (
        _try(errors, "steamvrSettings", lambda: ops.steamvr_settings(Path(config_dir)))
        if config_dir
        else None
    )
    if config_dir is None:
        steamvr["settings"] = {
            "known": False,
            "reason": "openvrpaths.vrpath names no config folder",
        }
    elif "steamvrSettings" in errors:
        steamvr["settings"] = {
            "known": False,
            "reason": f"steamvr.vrsettings could not be read ({errors['steamvrSettings']})",
        }
    else:
        steamvr["settings"] = steamvr_settings_view(settings_doc)

    verdict: LogVerdict | None = None
    why: str | None = None
    if procs is None:
        why = f"the process table could not be read ({errors.get('processes', 'no answer')})"
    if log_dir is None:
        if errors.get("openvr", "").startswith("FileNotFoundError"):
            # No openvrpaths.vrpath at all is "not installed", not "names no log".
            why = why or "SteamVR is not installed here: there is no openvrpaths.vrpath (no log)"
        else:
            why = why or (
                "SteamVR's log folder is unknown: openvrpaths.vrpath names no log "
                f"({errors.get('openvr', 'no log entry')})"
            )
    else:
        tail = _try(errors, "log", lambda: ops.read_log(Path(log_dir) / "vrserver.txt"))
        if isinstance(tail, LogTail):
            verdict = parse_vrserver_log(tail.lines)
            if tail.truncated and verdict.startup_pid is None:
                verdict, why = None, why or LOG_TOO_LARGE
        else:
            why = why or f"SteamVR's log could not be read ({errors.get('log', 'no answer')})"

    block: dict[str, Any] = {"steamvr": steamvr}
    live = False
    if why is None and verdict is not None:
        if not steamvr_pids:
            why = "SteamVR is not running" + (
                "; its log's last session is in lastSession, as past"
                if verdict.startup_pid is not None
                else ""
            )
        elif verdict.startup_pid not in steamvr_pids or verdict.ended:
            why = NOT_THE_RUNNING_SESSION
        else:
            live = True
    if live and verdict is not None:
        block["hmd"] = verdict.hmd
        if verdict.hmd_driver is not None:
            block["hmdDriver"] = verdict.hmd_driver
        standby = _since(now, verdict.standby_since)
        if standby is not None:
            block["standbySinceS"] = standby
        block["streamer"] = verdict.streamer
        up = _since(now, verdict.startup_at)
        if up is not None:
            steamvr["sessionUpS"] = up
        if verdict.reason:
            block["reasons"] = {"hmd": verdict.reason}
        block["otherDevices"] = verdict.other_devices
        block["handSkeletonShims"] = verdict.hand_shims
        block["evidence"] = verdict.evidence
    else:
        block["hmd"], block["streamer"] = "unknown", "unknown"
        block["reasons"] = {"hmd": why or "no verdict"}
        block["otherDevices"], block["handSkeletonShims"], block["evidence"] = {}, 0, []
        if verdict is not None and verdict.startup_pid is not None:
            block["lastSession"] = _session_view(verdict)

    vd: dict[str, Any] = {
        "streamerRunning": bool(procs.get(VD_STREAMER_EXE)) if procs is not None else None,
        "serviceRunning": bool(procs.get(VD_SERVICE_EXE)) if procs is not None else None,
    }
    vd_doc = _try(errors, "vdSettings", ops.vd_settings)
    vd.update(vd_settings_view(vd_doc))
    if not isinstance(vd_doc, dict):
        vd["settingsKnown"] = False
        vd["settingsReason"] = (
            f"StreamerSettings.json could not be read ({errors['vdSettings']})"
            if "vdSettings" in errors
            else "StreamerSettings.json is not a JSON object"
        )
    vd["notOnPc"] = list(VD_NOT_ON_PC)
    block["virtualDesktop"] = vd
    block["vam"] = (
        dict(vam) if vam is not None else {"known": False, "reason": "VaM is not connected"}
    )
    vd_installed = vd["serviceRunning"] or isinstance(vd_doc, dict)
    block["hints"] = _hints(block, vd_installed=vd_installed, preflight=preflight)
    if preflight:
        block["preflight"] = True
    return block


def _hints(block: Mapping[str, Any], *, vd_installed: bool, preflight: bool) -> list[str]:
    hints: list[str] = []
    if block["steamvr"]["running"] is False and not preflight:
        hints.append("SteamVR is not running (VaM starts it when it is launched in VR).")
    headset_live = block["steamvr"]["running"] and block["hmd"] in ("connected", "standby")
    if vd_installed and block["virtualDesktop"]["streamerRunning"] is False and not headset_live:
        hints.append(
            "Virtual Desktop's Streamer is not running on this PC: start it, then connect from "
            "the headset (or use Steam Link)."
        )
    if block["hmd"] == "not_found":
        hints.append("No headset is connected to the running SteamVR session.")
    elif block["hmd"] == "standby":
        hints.append("The headset is in standby (asleep or off the head).")
    return hints


def failed_block(exc: BaseException, *, preflight: bool = False) -> dict[str, Any]:
    """The block's full shape when building it failed outright: everything unknown, the reason
    masked, no hint and no warning."""
    reason = f"VR status could not be read ({_describe(exc)})"
    block: dict[str, Any] = {
        "steamvr": {"running": None, "logDir": None, "settings": {}},
        "hmd": "unknown",
        "streamer": "unknown",
        "reasons": {"hmd": reason},
        "otherDevices": {},
        "handSkeletonShims": 0,
        "evidence": [],
        "virtualDesktop": {"streamerRunning": None, "serviceRunning": None},
        "vam": {"known": False, "reason": reason},
        "hints": [],
    }
    if preflight:
        block["preflight"] = True
    return block


def no_streamer(block: Mapping[str, Any]) -> bool:
    """No VD Streamer runs and no SteamVR session holds a headset: a VR launch has nothing to
    show on (the pre-flight warning)."""
    # Only a KNOWN fact warns: an unknown Streamer state (None, or a failed block)
    # is not "no streamer".
    if block.get("virtualDesktop", {}).get("streamerRunning") is not False:
        return False
    return not (
        block.get("steamvr", {}).get("running") and block.get("hmd") in ("connected", "standby")
    )


# --- real reads (Windows) ------------------------------------------------------------------------


def read_log_tail(path: Path, limit: int = LOG_TAIL_BYTES) -> LogTail:
    """The last ``limit`` bytes as lines, the cut partial first line dropped."""
    with path.open("rb") as fh:
        size = fh.seek(0, 2)
        start = max(0, size - limit)
        fh.seek(start)
        data = fh.read()
    found = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and found:
        found = found[1:]
    return LogTail(found, start > 0)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))


def _process_names() -> dict[str, list[int]]:
    from vam_mcp import lease

    table = lease._windows_process_table()
    if not table:  # impossible on a running system: a failure, never "nothing runs"
        raise OSError("the process snapshot was empty")
    out: dict[str, list[int]] = {}
    for pid, (_ppid, name) in table.items():
        out.setdefault(name.lower(), []).append(pid)
    return out


def _env_path(var: str, *parts: str) -> Path:
    base = os.environ.get(var)
    if not base:
        raise OSError(f"%{var}% is not set")
    return Path(base, *parts)


def real_vr_ops() -> VrOps:
    """The reads on this PC."""
    return VrOps(
        processes=_process_names,
        openvr_paths=lambda: _read_json(_env_path("LOCALAPPDATA", "openvr", "openvrpaths.vrpath")),
        read_log=read_log_tail,
        vd_settings=lambda: _read_json(
            _env_path("PROGRAMDATA", "Virtual Desktop", "StreamerSettings.json")
        ),
        steamvr_settings=lambda config: _read_json(config / "steamvr.vrsettings"),
        now=time.time,
    )
