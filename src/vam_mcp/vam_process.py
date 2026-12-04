# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Launch and close VaM, lease-aware (P7-09).

Design: docs/superpowers/specs/2026-10-09-vam-launch-close-design.md.

The lease's `vam` block -- "the VaM process the launch scripts started, and who started it" --
was never written, so the rule "never close a VaM you did not launch" was enforced by memory
alone. These are the launch/stop commands the lease spec assigns that job to: the CLI
(`vam-mcp vam launch|close|status`) and, since D-040, the `vam_process` tool, which calls these
same functions so their rules hold unchanged.

Rules (each refuses with the reason; nothing is guessed):

- launch: never a second instance; never over another session's valid hold or a queue; never from
  an identity that could not close it again (`proc:`); the previous log is copied aside BEFORE
  launching (a launch truncates `-logFile`: evidence first); the log must sit under the VaM root
  and end in .log (VaM truncates it); the scene must be RELATIVE, under Saves/, a .json; the lease
  records {pid, launched_by, started} and bumps `generation` (VaM was restarted under everyone).
- close: only the VaM THIS session launched, identified by pid AND process creation time (a reused
  pid -- even by another VaM -- is never killed, the record is just cleared); never while someone
  else holds it or is queued; a kill that did not take effect keeps the record and says so.
  G-019: "this session" includes the same Claude conversation in a replacement claude process,
  once the recorded launcher process is gone; and a launcher pid reused by a later process (its
  recorded start time differs) is NOT the launcher.

Process enumeration that FAILS is a refusal, never "no VaM is running" (fail closed). Effects are
injected (`ProcessOps`), so every rule is unit-tested with zero VaM. ASCII-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from vam_mcp import lease
from vam_mcp.procs import pid_alive
from vam_mcp.vam_benchmark import NAMES as BENCHMARK_NAMES
from vam_mcp.vam_benchmark import UNITS as BENCHMARK_UNITS
from vam_mcp.vam_benchmark import find_result, parse_result
from vam_mcp.vam_memory import filetime_to_epoch

VAM_EXE = "VaM.exe"
DEFAULT_LOG_RELATIVE = ("logs", "vam_mcp_launch.log")
#: How long `close` waits for a terminated VaM to actually be gone before saying the kill failed.
KILL_CONFIRM_S = 5.0


class VamProcessError(RuntimeError):
    """A launch or close was refused; the message says why."""


@dataclass(frozen=True)
class ProcessOps:
    vam_pids: Callable[[], list[int]]  # every running VaM.exe; RAISES when it cannot tell
    is_vam: Callable[[int], bool]  # alive AND named VaM.exe
    started: Callable[[int], int | None]  # process creation time (identity beyond the pid)
    launch: Callable[[Path, list[str], Path], int]  # exe, args, cwd -> pid
    terminate: Callable[[int], None]
    copy: Callable[[Path, Path], None]


#: A kept-logs label: it names a folder, so nothing that could escape it (spec 2026-11-20).
KEEP_LOGS_LABEL = re.compile(r"[A-Za-z0-9_-]{1,40}")
#: Where kept logs go, under the VaM root: the hub's own folder, which the write scope already
#: keeps agents out of.
RUNS_DIR = ("Saves", "vam_mcp", "runs")
#: Unity's native crash folders, under the user's TEMP folder (%LOCALAPPDATA%\Temp, perf review: the
#: only evidence of a native crash besides the log tail).
CRASH_DIR = ("MeshedVR", "VaM", "Crashes")
#: A crash folder is copied up to this size (review M10: a planted junction or a huge dump must not
#: make the copy unbounded).
CRASH_COPY_CAP = 512 * 2**20


def _check_label(label: str) -> None:
    if not KEEP_LOGS_LABEL.fullmatch(label):
        raise VamProcessError(
            f"keepLogs label {label!r} must be 1-40 characters of A-Za-z0-9_- "
            "(it names the folder the logs are copied into)"
        )


def _launch_epoch(record: Mapping[str, Any]) -> float | None:
    started = record.get("started")
    return filetime_to_epoch(started) if type(started) is int and started > 0 else None


def _newest(paths: list[Path], since: float | None) -> Path | None:
    """The newest by mtime, not before `since` (the launch) when that is known."""
    best: tuple[float, Path] | None = None
    for path in paths:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if since is not None and mtime < since:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, path)
    return best[1] if best is not None else None


def _is_reparse(path: Path) -> bool:
    """A symlink or a Windows junction/reparse point: never followed by the crash copy (M10)."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _copy_crash(src: Path, dst: Path, ops: ProcessOps, failed: list[dict[str, str]]) -> int:
    """Copy a crash folder file by file: reparse points skipped, never followed, capped."""
    total = 0
    for here, dirs, files in os.walk(src, followlinks=False):
        dirs[:] = [d for d in dirs if not _is_reparse(Path(here) / d)]
        for name in files:
            f = Path(here) / name
            if _is_reparse(f):
                continue
            try:
                size = f.stat().st_size
            except OSError as exc:
                failed.append({"file": f"crash/{f.relative_to(src)}", "error": str(exc)})
                continue
            if total + size > CRASH_COPY_CAP:
                failed.append({"file": f"crash/{f.relative_to(src)}", "error": "over the copy cap"})
                continue
            target = dst / f.relative_to(src)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                ops.copy(f, target)
                total += size
            except OSError as exc:
                failed.append({"file": f"crash/{f.relative_to(src)}", "error": str(exc)})
    return total


def _log_source(root: Path, raw: object) -> Path | None:
    """The record's -logFile, re-checked with launch's rule (a .log under the VaM root): the lease
    is a shared file, so a path in it is not trusted to be ours (review M9)."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        path = Path(raw).resolve()
    except OSError:
        return None
    if path.suffix.lower() != ".log" or not path.is_relative_to(root):
        return None
    return path


def keep_logs(
    vam_root: Path,
    record: Mapping[str, Any],
    label: str,
    ops: ProcessOps,
    *,
    now: lease.Clock,
    temp_dir: Path | None,
    extra_json: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """COPY a run's logs into ``Saves/vam_mcp/runs/<label>-<UTC>/`` (requests 1 and 6).

    ``vam-<name>``: the launch's -logFile (from the record, re-validated);
    ``bepinex-LogOutput.log``; the newest VPB log not before the launch (its own ``VPB-*`` name);
    the newest Unity crash folder after it (under ``crash/``, reparse points skipped, capped); and
    any ``extra_json``
    (the monitor's ``monitor.json``). Copies only. A missing source is listed, a failed copy is
    reported, and a folder that cannot be made is an ``error`` -- none of them raises, so keeping
    evidence never traps VaM open. Never called with the lease locked (review I3).
    """
    _check_label(label)
    root = vam_root.resolve()
    runs = root.joinpath(*RUNS_DIR)
    stamp = now().strftime("%Y%m%dT%H%M%SZ")
    folder = runs / f"{label}-{stamp}"
    n = 2
    while folder.exists():
        folder = runs / f"{label}-{stamp}-{n}"
        n += 1
    copied: list[str] = []
    missing: list[str] = []
    failed: list[dict[str, str]] = []
    try:
        folder.mkdir(parents=True)
    except OSError as exc:
        return {"folder": str(folder), "error": str(exc), "copied": [], "missing": [], "failed": []}
    since = _launch_epoch(record)

    def copy_one(src: Path | None, what: str, name: str) -> None:
        if src is None or not src.is_file():
            missing.append(what)
            return
        try:
            ops.copy(src, folder / name)
            copied.append(name)
        except OSError as exc:
            failed.append({"file": name, "error": str(exc)})

    log = _log_source(root, record.get("log"))
    copy_one(log, "logFile", f"vam-{log.name}" if log is not None else "")
    copy_one(root / "BepInEx" / "LogOutput.log", "LogOutput.log", "bepinex-LogOutput.log")
    vpb_dir = root / "BepInEx" / "VPB" / "logs"
    vpb = _newest(list(vpb_dir.glob("VPB-*.log")), since) if vpb_dir.is_dir() else None
    copy_one(vpb, "vpb", vpb.name if vpb is not None else "")
    crash: Path | None = None
    if temp_dir is not None:
        crash_dir = temp_dir.joinpath(*CRASH_DIR)
        if crash_dir.is_dir() and not _is_reparse(crash_dir):
            crash = _newest(
                [d for d in crash_dir.glob("Crash_*") if d.is_dir() and not _is_reparse(d)], since
            )
    if crash is None:
        missing.append("crash")
    else:
        _copy_crash(crash, folder / "crash" / crash.name, ops, failed)
        copied.append(f"crash/{crash.name}")
    for name, payload in (extra_json or {}).items():
        try:
            (folder / name).write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
            copied.append(name)
        except (OSError, TypeError, ValueError) as exc:
            failed.append({"file": name, "error": str(exc)})
    return {"folder": str(folder), "copied": copied, "missing": missing, "failed": failed}


def _scene_arg(scene: str) -> str:
    bad = "path {!r} must be a RELATIVE scene .json under Saves/ (e.g. Saves/scene/X.json)"
    if any(c == '"' or ord(c) < 32 for c in scene):
        raise VamProcessError(bad.format(scene))
    p = PurePosixPath(scene.replace("\\", "/"))
    parts = p.parts
    if (
        p.is_absolute()
        or ":" in scene
        or scene.startswith(("/", "\\"))
        or ".." in parts
        or len(parts) < 2
        or parts[0].lower() != "saves"
        or p.suffix.lower() != ".json"
    ):
        raise VamProcessError(bad.format(scene))
    return f"--vpb.vds.scene={p.as_posix()}"


def _log_path(vam_root: Path, log: Path | None) -> Path:
    """The -logFile, ABSOLUTE and inside the VaM root (VaM's cwd is the root, and VaM truncates the
    file -- a relative path copied from the CLI's cwd would preserve the wrong file, and a path
    anywhere else would be destroyed)."""
    root = vam_root.resolve()
    raw = log if log is not None else Path(*DEFAULT_LOG_RELATIVE)
    path = (raw if raw.is_absolute() else root / raw).resolve()
    if path.suffix.lower() != ".log" or not path.is_relative_to(root):
        raise VamProcessError(
            f"the log {raw} must be a .log file inside the VaM root {root} "
            "(VaM truncates its -logFile)"
        )
    return path


def _vam_block(doc: dict[str, Any]) -> dict[str, Any]:
    vam = doc.get("vam")
    return vam if isinstance(vam, dict) else {"pid": None, "launched_by": None}


def _check_writable(doc: dict[str, Any]) -> None:
    version = doc.get("version", lease.VERSION)
    if isinstance(version, int) and version > lease.VERSION:
        raise VamProcessError(
            f"the lease file is a newer version ({version}) than this VaM MCP understands "
            f"({lease.VERSION}); refusing rather than writing it"
        )


def _others_using(
    doc: dict[str, Any],
    session: str,
    now: lease.Clock,
    alive: lease.PidAlive,
    *,
    holder_may_ignore_queue: bool = False,
) -> str:
    holder = doc.get("holder") or {}
    valid = bool(holder) and lease.holder_valid(holder, now(), alive)
    if valid and holder.get("session") != session:
        return f"{holder.get('session')} holds the VaM lease"
    lapsed = lease.lapsed_human(doc, now)
    if lapsed is not None:
        # Review I2: the user's hold ran out, but they may still be at VaM. Never close under them.
        # D7: a hold with no readable expiry has run out too, and says so rather than "at None".
        # An expiry past the maximum hold is read, but it is a time in the future: it counts as
        # expired, so "lapsed at <that time>" would be false.
        ends = lapsed["expires_utc"]
        if lease.parse_iso(ends) is None:
            when = "has no readable expiry"
        elif not lease.human_expiry_usable(holder):
            when = "has an invalid expiry"
        else:
            when = f"lapsed at {ends}"
        return f"the user's hold on VaM {when}; they may still be using it"
    # A LAUNCH by the session that HOLDS the lease is not blocked by a queue: the queued sessions
    # are waiting for this holder (found live 2026-11-13: the refusal pushed the holder onto a
    # launcher that records no pid). A close still is -- the next session may want VaM running.
    # (A valid holder that is NOT this session already returned above, so `valid` here means mine.)
    # Never on a HUMAN lease (review M3): it is the user's, not an agent's.
    if holder_may_ignore_queue and valid and holder.get("kind") != "human":
        return ""
    queue = [q for q in lease._live_queue(doc, alive, now()) if q.get("session") != session]
    if queue:
        return f"{len(queue)} session(s) are queued for the VaM lease"
    return ""


def _bump(doc: dict[str, Any]) -> None:
    # VaM restarting under everyone IS someone else using VaM: a session that held it before must
    # be told on its next acquire (the lease's generation signal).
    current = doc.get("generation")
    doc["generation"] = (current if isinstance(current, int) else 0) + 1


def launch_vam(
    vam_root: Path,
    lease_file: Path,
    session: str,
    ops: ProcessOps,
    *,
    scene: str | None = None,
    log: Path | None = None,
    now: lease.Clock = lease.utc_now,
    alive: lease.PidAlive | None = None,
    conversation: str = "",
    launcher_pid: int | None = None,
    vr: bool = False,
    monitor: Mapping[str, float] | None = None,
    benchmark: str | None = None,
) -> dict[str, Any]:
    """Launch VaM in desktop mode (or, with ``vr``, in VR through SteamVR: refusal audit phase
    6b, #70) and record WHO launched WHICH process, and its mode, in the lease.

    G-019: with the launcher's Claude `conversation` AND the pid behind its identity, both are
    recorded too, so the same conversation in a replaced claude process can close it later
    (`close_vam`). One without the other is not recorded: nothing could prove the launcher gone.
    """
    # Looked up per call, not bound at definition (a default argument cannot be patched):
    # the CLI path reached the REAL pid_alive in tests (Task 13 follow-up).
    alive = alive if alive is not None else pid_alive
    if session.startswith("proc:"):
        raise VamProcessError(
            f"session {session} is this command's own process, so no later `close` could match "
            "it; run from a Claude session or set VAM_LEASE_SESSION"
        )
    if benchmark is not None:
        # Spec 2026-11-20 vam-benchmarks: one of VaM's nine built-in levels, alone.
        if benchmark not in BENCHMARK_NAMES:
            raise VamProcessError(
                f"no built-in benchmark {benchmark!r}; one of: {', '.join(BENCHMARK_NAMES)}"
            )
        if scene or vr:
            raise VamProcessError(
                "a benchmark launch takes no scene path and no VR: the benchmark IS the scene, and "
                "its .bat runs desktop mode"
            )
    root = vam_root.resolve()
    exe = root / VAM_EXE
    if not exe.is_file():
        raise VamProcessError(f"no {VAM_EXE} in {root}")
    scene_arg = _scene_arg(scene) if scene else None
    # Task 13 follow-up: VaM silently opens its default scene for a path that is not there, so a
    # mistyped path looked like a good launch of the wrong scene. Checked before anything starts.
    if scene and not (root / scene.replace("\\", "/")).is_file():
        raise VamProcessError(
            f"no scene file at {scene!r} under {root}: VaM would open its default scene instead"
        )
    log_path = _log_path(root, log)
    with lease.locked(lease_file):
        doc = lease.read_doc(lease_file)
        _check_writable(doc)  # BEFORE spawning: never leave a VaM the lease cannot record
        running = ops.vam_pids()
        if running:
            vam = _vam_block(doc)
            who = vam.get("launched_by") if vam.get("pid") in running else "nobody recorded"
            raise VamProcessError(
                f"VaM is already running (pid {', '.join(map(str, running))}; launched by {who}) "
                "-- never a second instance"
            )
        busy = _others_using(doc, session, now, alive, holder_may_ignore_queue=True)
        if busy:
            raise VamProcessError(f"not launching: {busy}")
        # EVIDENCE BEFORE RELAUNCH: VaM truncates -logFile on start, destroying the last crash's
        # stacktrace (supervisor.py's load-bearing rule).
        try:
            if log_path.is_file():
                ops.copy(log_path, log_path.with_name(log_path.name + ".prev"))
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if benchmark is not None:
                # The previous session's log holds PerfMon's "Benchmark complete." line too, and
                # VaM truncates it only once it starts: emptied now, a wait can never read it.
                log_path.write_text("", encoding="utf-8")
        except OSError as exc:
            raise VamProcessError(f"could not preserve the previous log: {exc}") from exc
        args = ["-vrmode", "OpenVR" if vr else "None", "-logFile", str(log_path)]
        if benchmark is not None:
            args = ["-benchmark", benchmark, *args]  # the shipped .bat's own order
        if scene_arg:
            args.append(scene_arg)
        pid = ops.launch(exe, args, root)
        record: dict[str, Any] = {"pid": pid, "launched_by": session, "started": ops.started(pid)}
        # Refusal audit phase 6a (#55): the launch mode, so a camera call whose VR probe gives no
        # answer can tell this VaM is on a desktop (recorded_desktop_launch).
        record["vrmode"] = args[args.index("-vrmode") + 1]
        # Spec 2026-11-20: the -logFile, so keepLogs finds it after a hub restart or a crash; and
        # the monitor's limits, so they belong to THIS launch (and a restarted hub resumes them).
        record["log"] = str(log_path)
        if monitor is not None:
            record["monitor"] = dict(monitor)
        if benchmark is not None:
            # Which benchmark, and prefs.json as it was: wait and close compare against it
            # (VaM 1.20.77.2's notes say some benchmarks once overwrote the user's prefs).
            record["benchmark"] = benchmark
            record["prefsSha256"], reason = prefs_hash(root)
            if reason:
                record["prefsReason"] = reason
        # The launcher is recorded only when the identity IS that process (`claude:<pid>`, from the
        # ancestor walk). Under VAM_LEASE_SESSION the pid is the command's own, dead as soon as it
        # returns (review I1). Its START TIME tells it from a later process given the same pid
        # (review I3: Windows reuses pids readily).
        if type(launcher_pid) is int and launcher_pid > 0 and session == f"claude:{launcher_pid}":
            record["launcher_pid"] = launcher_pid
            record["launcher_started"] = ops.started(launcher_pid)
            conversation = lease.sane_conversation(conversation)
            if conversation:
                record["conversation"] = conversation
        doc["vam"] = record
        doc.pop("lastRun", None)  # a new run: the last one's report is history now (M17)
        _bump(doc)
        lease.write_doc(lease_file, doc)
    return {"pid": pid, "launched_by": session, "log": str(log_path), "args": args}


def prefs_hash(root: Path) -> tuple[str | None, str | None]:
    """sha256 of VaM's prefs.json, or (None, why) when it cannot be read."""
    try:
        return hashlib.sha256((root / "prefs.json").read_bytes()).hexdigest(), None
    except OSError as exc:
        return None, f"could not read prefs.json: {exc}"


def _benchmark_report(
    vam_root: Path, record: Mapping[str, Any], stopped_how: str
) -> dict[str, Any] | None:
    """`lastRun.benchmark` for a benchmark launch (spec 2026-11-20 vam-benchmarks): its result,
    parsed from the record's -logFile HERE (so it survives without a wait, from the CLI, after a hub
    restart), and prefs.json compared with launch AFTER VaM stopped -- VaM may write it on
    teardown. `stoppedHow`: killed (vam_process closes with a hard kill, so VaM may never get to
    write it) or exited (it was already gone). None for an ordinary launch."""
    name = record.get("benchmark")
    if not isinstance(name, str) or not name:
        return None
    out: dict[str, Any] = {"name": name, "stoppedHow": stopped_how, "units": BENCHMARK_UNITS}
    reasons: dict[str, str] = {}
    started = record.get("started")
    since = filetime_to_epoch(started) if type(started) is int and started > 0 else None
    line = find_result(Path(str(record.get("log") or "")), since)
    if line is None:
        reasons["result"] = "no result: VaM wrote no 'Benchmark complete.' line for this launch"
    else:
        parsed = parse_result(line)
        out["result"] = parsed["result"]
        out["raw"] = line
        reasons.update(parsed.get("reasons", {}))
    now_hash, why = prefs_hash(vam_root)
    before = record.get("prefsSha256")
    if now_hash is None or not isinstance(before, str):
        out["prefsChangedAtClose"] = None
        reasons["prefsChangedAtClose"] = why or str(
            record.get("prefsReason") or "prefs.json was not hashed at launch"
        )
    else:
        out["prefsChangedAtClose"] = now_hash != before
    if reasons:
        out["reasons"] = reasons
    return out


def _launcher_replaced(vam: dict[str, Any], ops: ProcessOps) -> bool:
    """True when the recorded launcher pid now belongs to a DIFFERENT process (its start time
    changed). An unreadable start time is not proof of a stranger, so it is False."""
    launcher, recorded = vam.get("launcher_pid"), vam.get("launcher_started")
    if type(launcher) is not int or recorded is None:
        return False
    current = ops.started(launcher)
    return current is not None and current != recorded


def _launcher_still_there(vam: dict[str, Any], ops: ProcessOps) -> bool:
    """For a take-over by ANOTHER identity: is the recorded launcher process (whose pid is alive)
    still the one that launched? With no recorded start time, its live pid is all we know: yes.

    #312 review, I2: a launcher pid Windows will not open (reused by a SYSTEM or elevated process)
    reads as alive with an unreadable start time, and was taken for the launcher for good, so the
    same conversation could never close its VaM. The time WAS readable when recorded (it is the
    user's own claude process), so unreadable now means another process. Only here: the launching
    session's OWN close keeps "unreadable is not proof of a stranger" (:func:`_launcher_replaced`),
    since the caller there is that process."""
    recorded = vam.get("launcher_started")
    if recorded is None:
        return True
    return bool(ops.started(vam["launcher_pid"]) == recorded)


def _adopt_refusal(
    vam: dict[str, Any], session: str, conversation: str, alive: lease.PidAlive, ops: ProcessOps
) -> str:
    """G-019: why a caller in `conversation` may NOT close a VaM another identity launched, or ""
    when it may: the SAME conversation, once the recorded launcher process is gone (dead, or its
    pid now another process). Two live processes sharing a conversation stay distinct, so a live
    launcher raises instead (say who to ask). The reason is said, so a refusal is diagnosable."""
    conversation = lease.sane_conversation(conversation)
    recorded = vam.get("conversation")
    launcher = vam.get("launcher_pid")
    if session.startswith("proc:"):
        return "a proc: identity has no claude process to take a launch over from"
    if not isinstance(vam.get("launched_by"), str):
        return "the record names no launcher"
    if not conversation:
        return "this session has no Claude conversation id"
    # `type(...) is int`: True is an int to isinstance, and "pid 1 is not alive" would adopt.
    if not recorded or type(launcher) is not int or launcher <= 0:
        return "the launch record names no conversation and launcher to match"
    if recorded != conversation:
        return "a different conversation launched it"
    if alive(launcher) and _launcher_still_there(vam, ops):
        raise VamProcessError(
            f"VaM pid {vam.get('pid')} was launched by {vam.get('launched_by')} in this same "
            f"conversation, whose claude process (pid {launcher}) is still running -- close it "
            "from there"
        )
    return ""


def close_vam(
    vam_root: Path,
    lease_file: Path,
    session: str,
    ops: ProcessOps,
    *,
    now: lease.Clock = lease.utc_now,
    alive: lease.PidAlive | None = None,
    sleep: Callable[[float], None] = time.sleep,
    conversation: str = "",
    force: bool = False,
    expect: tuple[int, int | None] | None = None,
    keep_logs_label: str | None = None,
    monitor_summary: Mapping[str, Any] | None = None,
    monitor_detail: Mapping[str, Any] | None = None,
    temp_dir: Path | None = None,
) -> dict[str, Any]:
    """`close_if_idle`: close only the VaM this session launched, when nobody else uses it.

    ``force`` (refusal audit phase 6b, #68) also closes a VaM this session did not launch -- the
    user's own, or an idle one another session left -- but still never while another session
    holds or queues for the lease, never under the user's hold, and only when exactly ONE VaM is
    running (with two, which one the user meant is a guess).

    "This session" includes the same Claude `conversation` after its claude process was replaced
    (G-019; see `_adoptable`). The reply then names the identity it took over (`adopted_from`).

    ``expect`` = (pid, start time), with ``force`` only: close the running VaM only if it IS that
    process -- its live start time is checked under the lease lock, so a VaM that exited and
    another that reused its pid is never closed (task eval follow-up, review I4).
    """
    if expect is not None and not force:
        raise VamProcessError(
            "expect_pid / expect_started go with force: true (they narrow a forced close)"
        )
    if keep_logs_label is not None:
        _check_label(keep_logs_label)  # BEFORE anything: an invalid label closes nothing
    # Looked up per call, not bound at definition (a default argument cannot be patched):
    # the CLI path reached the REAL pid_alive in tests (Task 13 follow-up).
    alive = alive if alive is not None else pid_alive
    args = (vam_root, lease_file, session, ops, now, alive, sleep, conversation, force, expect)
    logs: dict[str, Any] | None = None
    snapshot: tuple[object, object] | None = None
    if keep_logs_label is not None:
        # Review I3: the copy can take long under memory pressure, and the lease lock goes stale at
        # 10 s -- so every check runs first under the lock with no effect, the logs are copied
        # OUTSIDE it, and the close re-checks that the record did not change meanwhile.
        plan = _close_locked(*args, dry=True)
        snapshot = plan["snapshot"]
        extra = {"monitor.json": monitor_detail} if monitor_detail is not None else None
        logs = keep_logs(
            vam_root,
            plan["record"],
            keep_logs_label,
            ops,
            now=now,
            temp_dir=temp_dir,
            extra_json=extra,
        )
    try:
        return _close_locked(
            *args, dry=False, logs=logs, snapshot=snapshot, monitor_summary=monitor_summary
        )
    except lease.LeaseUnreadable as exc:
        if logs is None:
            raise
        # G-045 review m1: the logs were already copied; the refusal says where, as the
        # record-changed refusal does.
        raise lease.LeaseUnreadable(
            f"{exc}; nothing was closed (the logs were kept in {logs.get('folder')})"
        ) from exc


def _close_locked(
    vam_root: Path,
    lease_file: Path,
    session: str,
    ops: ProcessOps,
    now: lease.Clock,
    alive: lease.PidAlive,
    sleep: Callable[[float], None],
    conversation: str,
    force: bool,
    expect: tuple[int, int | None] | None,
    *,
    dry: bool,
    logs: Mapping[str, Any] | None = None,
    snapshot: tuple[object, object] | None = None,
    monitor_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The close, under the lease lock. ``dry``: every check, no effect -- returns the record whose
    logs to keep and a snapshot to compare on the real pass."""
    with lease.locked(lease_file):
        doc = lease.read_doc(lease_file)
        _check_writable(doc)
        vam = _vam_block(doc)
        pid = vam.get("pid")
        by = vam.get("launched_by")
        if snapshot is not None and (pid, vam.get("started")) != snapshot:
            where = f" (the logs were kept in {logs.get('folder')})" if logs else ""
            raise VamProcessError(
                "the VaM record changed while the logs were being copied, so nothing was closed"
                + where
            )
        if force and (
            expect is not None or not _launched_here(vam, session, conversation, alive, ops)
        ):
            return _force_close(
                doc,
                lease_file,
                session,
                ops,
                now,
                alive,
                sleep,
                vam,
                expect,
                dry=dry,
                logs=logs,
                monitor_summary=monitor_summary,
                vam_root=vam_root,
            )
        if not isinstance(pid, int):
            running = ops.vam_pids()
            if not running:
                # Perf validation 2026-11-20: nothing runs, so force cannot help; after a watchdog
                # stop (or a closed run) the last run already says where its logs went.
                raise VamProcessError(
                    "VaM is not running, so there is nothing to close." + _last_run_hint(doc)
                )
            raise VamProcessError(
                "no VaM is recorded in the lease, so this session did not launch the one running "
                f"(running: {running}). To close it anyway, resend with force: "
                "true (only when no other session holds or queues for VaM)"
            )
        adopted_from: str | None = None
        if by == session:
            if _launcher_replaced(vam, ops):
                raise VamProcessError(
                    f"VaM pid {pid} was launched by {by}, whose process has exited; this {session} "
                    "is a different process that was given the same pid"
                )
        else:
            refusal = _adopt_refusal(vam, session, conversation, alive, ops)
            if refusal:
                raise VamProcessError(
                    f"VaM pid {pid} was launched by {by}, not {session} ({refusal}). To close it "
                    "anyway, resend with force: true (only when no other session holds or queues "
                    "for VaM)"
                )
            adopted_from = str(by)
        busy = _others_using(doc, session, now, alive)
        if busy:
            raise VamProcessError(f"not closing: {busy}")
        if dry:
            # Also for a VaM that already exited (a crash): the record still names its -logFile
            # and launch time (perf review).
            return {"record": dict(vam), "snapshot": (pid, vam.get("started"))}
        recorded_start = vam.get("started")
        same_process = ops.is_vam(pid) and (
            recorded_start is None or ops.started(pid) == recorded_start
        )
        closed: int | None = None
        if same_process:
            ops.terminate(pid)  # taskkill /F: a hard kill, as every VaM close here has been
            waited = 0.0
            while ops.is_vam(pid) and waited < KILL_CONFIRM_S:
                sleep(0.25)
                waited += 0.25
            if ops.is_vam(pid):
                where = f"; its logs were kept in {logs.get('folder')}" if logs else ""
                raise VamProcessError(
                    f"VaM pid {pid} is still running after the kill (access denied? an elevated "
                    f"VaM?); the lease record is kept{where}"
                )
            closed = pid
        # Not OUR VaM any more (it exited, or its pid now belongs to another process -- even another
        # VaM): never kill it, just clear the stale record.
        doc["vam"] = {"pid": None, "launched_by": None}
        doc["lastRun"] = _last_run(vam, now, same_process, logs, monitor_summary)
        bench = _benchmark_report(vam_root, vam, "killed" if same_process else "exited")
        if bench is not None:
            doc["lastRun"]["benchmark"] = bench
        _bump(doc)
        lease.write_doc(lease_file, doc)
    out: dict[str, Any] = {"closed": closed, "was": pid, "vamWasRunning": same_process}
    if logs is not None:
        out["logs"] = logs
    if monitor_summary is not None:
        out["monitor"] = dict(monitor_summary)
    if adopted_from is not None:
        out["adopted_from"] = adopted_from
    return out


def same_start(live: object, expected: object) -> bool:
    """Is `expected` this process's creation time? Exact, or the same value after a JSON double: a
    FILETIME (~1.3e17) is past 2**53, so a client that parses numbers as doubles (PowerShell, a JS
    MCP client) reads it rounded to a multiple of 16 (1.6 us) and sends that back. A reused pid
    starts at least milliseconds later, far outside that rounding (perf validation 2026-11-20)."""
    if live == expected:
        return True
    if type(live) is not int or type(expected) is not int:
        return False
    return float(live) == float(expected)


def _last_run_hint(doc: Mapping[str, Any]) -> str:
    """Where the last run's logs went, for a close that finds nothing to close."""
    last = doc.get("lastRun")
    if not isinstance(last, Mapping):
        return ""
    how = f"stopped by the {last['stoppedBy']}" if last.get("stoppedBy") else "ended"
    logs = last.get("logs")
    folder = logs.get("folder") if isinstance(logs, Mapping) else None
    where = (
        f"; its logs were already kept in {folder}"
        if folder
        else "; no logs were kept for it (VaM overwrites them on its next launch)"
    )
    return f" The last run (pid {last.get('pid')}) {how}{where}."


def _last_run(
    vam: Mapping[str, Any],
    now: lease.Clock,
    was_running: bool,
    logs: Mapping[str, Any] | None,
    monitor: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """What `status` reports about the run after VaM is gone, until the next launch (builder
    check ruling: a run that did not trip keeps its numbers)."""
    out: dict[str, Any] = {
        "closedUtc": lease.iso(now()),
        "pid": vam.get("pid"),
        "launchedBy": vam.get("launched_by"),
        "vamWasRunning": was_running,
    }
    if logs is not None:
        out["logs"] = dict(logs)
    if monitor is not None:
        out["monitor"] = dict(monitor)
    return out


def _launched_here(
    vam: dict[str, Any], session: str, conversation: str, alive: lease.PidAlive, ops: ProcessOps
) -> bool:
    """True when the ordinary close would take this record: this session launched it (and its
    pid is not a replaced process), or the same conversation may adopt it."""
    pid = vam.get("pid")
    if not isinstance(pid, int):
        return False
    # A record of a VaM that has exited is not this session's VaM any more (review of 6b, M1).
    recorded_start = vam.get("started")
    if not ops.is_vam(pid) or (recorded_start is not None and ops.started(pid) != recorded_start):
        return False
    if vam.get("launched_by") == session:
        return not _launcher_replaced(vam, ops)
    return not _adopt_refusal(vam, session, conversation, alive, ops)


def _force_close(
    doc: dict[str, Any],
    lease_file: Path,
    session: str,
    ops: ProcessOps,
    now: lease.Clock,
    alive: lease.PidAlive,
    sleep: Callable[[float], None],
    vam: dict[str, Any],
    expect: tuple[int, int | None] | None = None,
    *,
    dry: bool = False,
    logs: Mapping[str, Any] | None = None,
    monitor_summary: Mapping[str, Any] | None = None,
    vam_root: Path | None = None,
) -> dict[str, Any]:
    """`close` with ``force``: the ONE running VaM, whoever started it, when nobody else uses
    VaM (refusal audit phase 6b, #68). Called with the lease file locked. With ``expect``, only
    that process (pid AND live start time)."""
    busy = _others_using(doc, session, now, alive)
    if busy:
        raise VamProcessError(f"not closing, even with force: {busy}")
    running = ops.vam_pids()
    if len(running) > 1:
        raise VamProcessError(
            f"{len(running)} VaMs are running (pids {', '.join(map(str, running))}); which one "
            "to close is a guess, so none was. Close the one you mean in VaM or Task Manager"
        )
    if expect is not None:
        want_pid, want_started = expect
        if want_started is None:
            raise VamProcessError(
                f"no start time to check for pid {want_pid} (expect_started); a pid alone is not "
                "the process, so nothing was closed"
            )
        if running and running != [want_pid]:
            raise VamProcessError(
                f"the running VaM is pid {running[0]}, not the expected {want_pid}; nothing was "
                "closed"
            )
        live = ops.started(want_pid) if running else want_started
        if not same_start(live, want_started):
            raise VamProcessError(
                f"pid {want_pid} is now another process (started {live}, expected "
                f"{want_started}); nothing was closed"
            )
    closed: int | None = None
    started_before: int | None = None
    ours = False
    if running:
        target = running[0]
        started_before = ops.started(target)
        ours = vam.get("pid") == target and vam.get("started") in (None, started_before)
    if dry:
        # A forced close's VaM may not be the recorded one: its own start time bounds the logs, and
        # the record's -logFile is used only when the record IS this process.
        basis = dict(vam) if ours or not running else {"started": started_before}
        return {"record": basis, "snapshot": (vam.get("pid"), vam.get("started"))}
    if running:
        target = running[0]
        ops.terminate(target)
        waited = 0.0
        while ops.is_vam(target) and waited < KILL_CONFIRM_S:
            sleep(0.25)
            waited += 0.25
        if ops.is_vam(target):
            where = f"; its logs were kept in {logs.get('folder')}" if logs else ""
            raise VamProcessError(
                f"VaM pid {target} is still running after the kill (access denied? an elevated "
                f"VaM?){where}"
            )
        closed = target
    # Review M8: the run this report is OF is the process closed. The record's launcher and the
    # monitor's summary belong to it only when the record IS that process.
    closed_record: dict[str, Any] = dict(vam) if ours else {"pid": closed, "launched_by": None}
    doc["vam"] = {"pid": None, "launched_by": None}
    doc["lastRun"] = _last_run(
        closed_record, now, closed is not None, logs, monitor_summary if ours else None
    )
    # Final review I2: with nothing running, the record IS the run that ended (a crash then a
    # forced close); its result is kept as on the ordinary path.
    if (ours or not running) and vam_root is not None:
        bench = _benchmark_report(vam_root, vam, "killed" if closed is not None else "exited")
        if bench is not None:
            doc["lastRun"]["benchmark"] = bench
    _bump(doc)
    lease.write_doc(lease_file, doc)
    out: dict[str, Any] = {"closed": closed, "forced": True}
    if logs is not None:
        out["logs"] = logs
    # Only the record OF THE VaM CLOSED names its launcher: a stale record (an old VaM that exited)
    # would name someone else (found live, phase 6b).
    by = vam.get("launched_by")
    recorded = (
        closed is not None
        and vam.get("pid") == closed
        and (vam.get("started") is None or vam.get("started") == started_before)
    )
    out["was_launched_by"] = (
        by if recorded and isinstance(by, str) else "not recorded (started outside VaM MCP)"
    )
    return out


def recorded_desktop_launch(lease_file: Path, ops: ProcessOps) -> bool:
    """True when the running VaM is the one this hub launched with ``-vrmode None``: the lease
    records its pid, start time and mode (refusal audit phase 6a, #55). Evidence of desktop for a
    camera call whose VR probe gave no answer. Anything else -- no record, another VaM, a reused
    pid, another mode or none recorded, or a SECOND VaM running beside ours (the bridge could be
    talking to that one, review M1) -- is not evidence."""
    vam = _vam_block(lease.read_doc(lease_file))
    pid, started = vam.get("pid"), vam.get("started")
    if type(pid) is not int or started is None or vam.get("vrmode") != "None":
        return False
    return ops.vam_pids() == [pid] and ops.is_vam(pid) and ops.started(pid) == started


def vam_status(lease_file: Path, ops: ProcessOps) -> dict[str, Any]:
    """The lease's record, whether it is still VaM, and any instance the lease does not know."""
    doc = lease.read_doc(lease_file)
    vam = _vam_block(doc)
    pid = vam.get("pid")
    running = ops.vam_pids()
    out: dict[str, Any] = {
        "vam": vam,
        "recordedIsRunning": isinstance(pid, int) and ops.is_vam(pid),
        "untracked": [p for p in running if p != pid],
    }
    if isinstance(doc.get("lastRun"), dict):
        out["lastRun"] = doc["lastRun"]
    return out


# --- real effects (Windows) -------------------------------------------------------------------


def _vam_table() -> dict[int, str]:
    """VaM.exe pids from the Toolhelp snapshot (lease.py's -- no subprocess, no locale decoding).
    An EMPTY table is impossible on a running system, so it is a failure, never "no VaM"."""
    table = lease._windows_process_table()
    if not table:
        raise VamProcessError("could not enumerate processes; refusing rather than guessing")
    return {pid: name for pid, (_ppid, name) in table.items() if name.lower() == VAM_EXE.lower()}


def _process_start_time(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined, unused-ignore]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        ok = kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            return None
        return (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def _launch_detached(exe: Path, args: list[str], cwd: Path) -> int:
    """As shared_hub.spawn_daemon does: no inherited stdio, its own process group, breakaway from
    the caller's job (or VaM dies with the command or session that launched it)."""
    env = {k: v for k, v in os.environ.items() if k != lease.ENV_SESSION and "TOKEN" not in k}
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
    }
    new_group = 0x00000200  # CREATE_NEW_PROCESS_GROUP
    breakaway = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
    argv = [str(exe), *args]
    try:
        return subprocess.Popen(argv, creationflags=new_group | breakaway, **kwargs).pid
    except OSError:
        return subprocess.Popen(argv, creationflags=new_group, **kwargs).pid


def _terminate(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/F"],
        capture_output=True,
        creationflags=0x08000000,  # CREATE_NO_WINDOW
        timeout=10,
        check=False,
    )


def _copy(src: Path, dst: Path) -> None:
    shutil.copyfile(src, dst)  # streamed: a large log never sits whole in memory (review I3)


def real_ops() -> ProcessOps:
    return ProcessOps(
        vam_pids=lambda: sorted(_vam_table()),
        is_vam=lambda pid: pid in _vam_table(),
        started=_process_start_time,
        launch=_launch_detached,
        terminate=_terminate,
        copy=_copy,
    )
