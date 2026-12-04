# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Perf request G: the `vr` block over injected reads (VrOps). Every read can fail or lie; the block
then says why in `reasons` and never raises -- VR status must never make `vam_process status` fail.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime
from pathlib import Path

import pytest

from vam_mcp.vr_status import LogTail, VrOps, no_streamer, real_vr_ops, vr_block

FIXTURES = Path(__file__).parent / "fixtures" / "vr"
FAKE = "1FAKESERIAL0042"
LOGS = r"C:\Program Files (x86)\Steam\logs"
CONFIG = r"C:\Program Files (x86)\Steam\config"
#: 30 s after the vd_connected session's startup (Fri Oct 30 2026 22:48:51.308, local time).
AFTER_VD_START = datetime(2026, 10, 30, 22, 49, 21, 308000).timestamp()


def lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def running(name: str) -> list[str]:
    """A real session as if still running: its closing graceful-exit line cut."""
    return [ln for ln in lines(name) if "Graceful exit" not in ln]


#: The real 10-30 session WITHOUT its closing "Graceful exit": a session still running.
LIVE_VD = running("vd_connected.txt")

STEAMVR_SETTINGS = {
    "steamvr": {
        "installID": "POISON-INSTALL-ID",
        "supersampleManualOverride": True,
        "supersampleScale": 1,
        "background": "#ff0000",
    },
    "LastKnown": {"HMDSerialNumber": "POISON-LASTKNOWN-SERIAL"},
    "application.generated.unity.vam.exe": {
        "hand_interaction_ext_250820_AutosaveURL_steamvrinput": "vr-input-workshop://POISONURL1",
        "hand_interaction_ext_250820_CurrentURL_steamvrinput": "vr-input-workshop://POISONURL2",
        "hand_interaction_ext_250820_NeedToUpdateAutosave_steamvrinput": False,
        "svl_hand_interaction_augmented_250820_CurrentURL_steamvrinput": "vr-input-workshop://3",
        "vd_hand_controller_250820_CurrentURL_steamvrinput": "vr-input-workshop://4",
        "vd_hand_controller_250820_PreviousURL_steamvrinput": "vr-input-workshop://5",
        "worldScale": 1.5,
        "motionSmoothingOverride": 2,
    },
}
VD_SETTINGS = {
    "DeviceName": "Meta Quest 3",
    "LastConnectDate": "2026-11-11T00:00:00Z",
    "CodecName": "HEVC 10-bit",
    "Accounts": {"POISON-ACCOUNT": "x"},
    "ProtectedComputerID": "POISON-COMPUTER-ID",
}
ALL_UP = {
    "vrserver.exe": [17236],
    "virtualdesktop.streamer.exe": [1],
    "virtualdesktop.service.exe": [2],
}


def fake_ops(
    log: list[str] | None = None,
    *,
    procs: dict[str, list[int]] | None = None,
    truncated: bool = False,
    now: float = AFTER_VD_START,
    openvr: object = None,
    vd: object = VD_SETTINGS,
    steamvr: object = STEAMVR_SETTINGS,
    raising: str = "",
    seen: list[Path] | None = None,
) -> VrOps:
    log_lines = LIVE_VD if log is None else log
    running = ALL_UP if procs is None else procs
    paths = openvr if openvr is not None else {"log": [LOGS], "config": [CONFIG]}

    def boom(what: str) -> None:
        if raising in (what, "all"):
            raise OSError(f"{what} failed")

    def processes() -> dict[str, list[int]]:
        boom("processes")
        return running

    def openvr_paths() -> object:
        boom("openvr")
        return paths

    def read_log(path: Path) -> LogTail:
        boom("log")
        if seen is not None:
            seen.append(path)
        return LogTail(log_lines, truncated)

    def vd_settings() -> object:
        boom("vd")
        return vd

    def steamvr_settings(config: Path) -> object:
        boom("steamvr")
        if seen is not None:
            seen.append(config)
        return steamvr

    def clock() -> float:
        boom("now")
        return now

    return VrOps(processes, openvr_paths, read_log, vd_settings, steamvr_settings, clock)


def test_a_live_session_gives_its_verdict_and_uptime() -> None:
    b = vr_block(fake_ops())
    assert b["steamvr"]["running"] is True
    assert b["steamvr"]["logDir"] == LOGS
    assert b["steamvr"]["sessionUpS"] == pytest.approx(30.0)
    assert (b["hmd"], b["hmdDriver"], b["streamer"]) == ("connected", "oculus", "virtualdesktop")
    assert b["otherDevices"] == {"oculus": 2, "VirtualDesktop": 2}
    assert b["handSkeletonShims"] == 2
    assert 1 <= len(b["evidence"]) <= 4
    assert "lastSession" not in b and "reasons" not in b


def test_the_log_and_settings_come_from_the_folders_openvr_names() -> None:
    seen: list[Path] = []
    vr_block(fake_ops(seen=seen))
    assert sorted(seen) == sorted([Path(LOGS) / "vrserver.txt", Path(CONFIG)])


def test_a_running_steamvr_whose_pid_the_log_does_not_name_is_unknown() -> None:
    b = vr_block(fake_ops(procs={"vrserver.exe": [999]}))
    assert b["hmd"] == "unknown" and b["streamer"] == "unknown"
    assert b["reasons"]["hmd"] == "the log's last session is not the running SteamVR"
    assert b["lastSession"]["hmd"] == "connected"


def test_a_running_steamvr_whose_logged_session_ended_is_unknown() -> None:
    # Same PID, but the session logged its graceful exit: a reused pid, not that session.
    b = vr_block(fake_ops(lines("vd_connected.txt")))
    assert b["hmd"] == "unknown"
    assert b["reasons"]["hmd"] == "the log's last session is not the running SteamVR"


def test_steamvr_not_running_gives_unknown_and_the_last_session_as_past() -> None:
    b = vr_block(fake_ops(procs={"virtualdesktop.service.exe": [2]}))
    assert b["steamvr"]["running"] is False
    assert b["hmd"] == "unknown" and b["streamer"] == "unknown"
    assert b["reasons"]["hmd"].startswith("SteamVR is not running")
    last = b["lastSession"]
    assert last["hmd"] == "connected" and last["streamer"] == "virtualdesktop"
    assert last["startedAt"] == "Fri Oct 30 2026 22:48:51.308"
    assert last["evidence"]
    assert "sessionUpS" not in b["steamvr"]


def test_a_truncated_tail_without_a_startup_line_is_too_large() -> None:
    b = vr_block(fake_ops(LIVE_VD[5:], truncated=True))
    assert b["hmd"] == "unknown"
    assert b["reasons"]["hmd"] == "session log too large"
    # ... while a truncated tail that still reaches the startup line is fine.
    assert vr_block(fake_ops(truncated=True))["hmd"] == "connected"


def test_standby_reports_how_long_the_headset_has_slept() -> None:
    cut = [ln for ln in LIVE_VD if "23:53:17.446" not in ln]
    asleep_at = datetime(2026, 10, 30, 23, 48, 33, 624000).timestamp()
    b = vr_block(fake_ops(cut, now=asleep_at + 12.0))
    assert b["hmd"] == "standby"
    assert b["standbySinceS"] == pytest.approx(12.0)
    assert any("standby" in h for h in b["hints"])


def test_an_unreadable_clock_leaves_the_times_absent_not_zero() -> None:
    b = vr_block(fake_ops(raising="now"))
    assert b["hmd"] == "connected"
    assert "sessionUpS" not in b["steamvr"]


def test_virtual_desktop_keeps_only_three_settings() -> None:
    vd = vr_block(fake_ops())["virtualDesktop"]
    assert vd == {
        "streamerRunning": True,
        "serviceRunning": True,
        "lastHeadset": "Meta Quest 3",
        "lastConnect": "2026-11-11T00:00:00Z",
        "codec": "HEVC 10-bit",
        "notOnPc": ["bitrate", "refreshRate"],
    }


def test_steamvr_settings_are_an_allow_list() -> None:
    s = vr_block(fake_ops())["steamvr"]["settings"]
    assert s["motionSmoothing"] == "not set (SteamVR's default)"
    assert s["supersampleManual"] is True and s["supersampleScale"] == 1
    assert s["vamApp"] == {"worldScale": 1.5, "motionSmoothingApp": 2}
    assert s["vamBindings"] == [
        "hand_interaction_ext",
        "svl_hand_interaction_augmented",
        "vd_hand_controller",
    ]


def test_a_set_motion_smoothing_is_reported_as_set() -> None:
    doc = {"steamvr": {"motionSmoothing": False}}
    assert vr_block(fake_ops(steamvr=doc))["steamvr"]["settings"]["motionSmoothing"] is False


def test_no_secret_from_any_settings_file_reaches_the_block() -> None:
    blob = repr(vr_block(fake_ops()))
    for poison in ("POISON", "vr-input-workshop", "installID", "HMDSerialNumber", "Accounts"):
        assert poison not in blob


def test_no_serial_or_user_reaches_the_block() -> None:
    b = vr_block(fake_ops(openvr={"log": [r"C:\Users\Alice\SteamLogs"], "config": [CONFIG]}))
    blob = repr(b)
    assert FAKE not in blob and "Alice" not in blob
    assert b["steamvr"]["logDir"] == r"C:\Users\<user>\SteamLogs"


@pytest.mark.parametrize("what", ["processes", "openvr", "log", "vd", "steamvr", "now", "all"])
def test_every_failing_read_is_a_reason_never_an_exception(what: str) -> None:
    b = vr_block(fake_ops(raising=what))
    if what in ("processes", "openvr", "log", "all"):
        assert b["hmd"] == "unknown"
        assert b["reasons"]["hmd"]
    else:
        assert b["hmd"] == "connected"


@pytest.mark.parametrize(
    "paths",
    [{}, {"log": []}, {"log": "C:/x"}, {"log": [7]}, {"log": [""]}, [], "junk", 3],
)
def test_an_openvr_paths_file_that_names_no_log_is_a_reason(paths: object) -> None:
    b = vr_block(fake_ops(openvr=paths))
    assert b["hmd"] == "unknown"
    assert "log" in b["reasons"]["hmd"].lower()
    assert b["steamvr"]["logDir"] is None


@pytest.mark.parametrize("junk", [None, [], "x", {"DeviceName": 7, "CodecName": ["x"]}])
def test_junk_settings_files_give_no_values_and_no_exception(junk: object) -> None:
    b = vr_block(fake_ops(vd=junk, steamvr=junk))
    assert "lastHeadset" not in b["virtualDesktop"] and "codec" not in b["virtualDesktop"]
    assert b["steamvr"]["settings"].get("vamBindings", []) == []


def test_hints_name_what_the_user_must_do() -> None:
    off = vr_block(fake_ops(procs={"virtualdesktop.service.exe": [2]}))
    assert any("SteamVR is not running" in h for h in off["hints"])
    assert any("Streamer" in h for h in off["hints"])
    none = vr_block(fake_ops(running("no_headset.txt"), procs={"vrserver.exe": [20304]}))
    assert none["hmd"] == "not_found"
    assert any("no headset" in h.lower() for h in none["hints"])
    assert vr_block(fake_ops())["hints"] == []


def test_preflight_never_tells_the_user_to_start_steamvr() -> None:
    # Builder ruling 1: VaM starts SteamVR itself a few seconds after the spawn.
    b = vr_block(fake_ops(procs={}), preflight=True)
    assert b["preflight"] is True
    assert b["hints"]
    assert not any("steamvr" in h.lower() for h in b["hints"])
    assert "preflight" not in vr_block(fake_ops())


@pytest.mark.parametrize(
    ("procs", "log", "want"),
    [
        ({}, "vd_connected.txt", True),  # nothing running: no streamer
        ({"virtualdesktop.streamer.exe": [1]}, "vd_connected.txt", False),
        ({"vrserver.exe": [4100]}, "steamlink_synthetic.txt", False),  # Steam Link has a headset
        ({"vrserver.exe": [20304]}, "no_headset.txt", True),
    ],
)
def test_no_streamer_only_when_neither_streamer_nor_a_steamvr_headset(
    procs: dict[str, list[int]], log: str, want: bool
) -> None:
    b = vr_block(fake_ops(running(log), procs=procs), preflight=True)
    assert no_streamer(b) is want


def test_vam_is_unknown_unless_the_router_supplies_it() -> None:
    assert vr_block(fake_ops())["vam"] == {"known": False, "reason": "VaM is not connected"}
    given = {"known": True, "enabled": True}
    assert vr_block(fake_ops(), vam=given)["vam"] == given


def test_the_real_reads_give_a_block_and_never_raise() -> None:
    b = vr_block(real_vr_ops())
    assert b["hmd"] in ("connected", "standby", "not_found", "unknown")
    assert isinstance(b["steamvr"]["running"], bool)


def test_the_real_log_read_is_tail_only_and_reports_truncation(tmp_path: Path) -> None:
    from vam_mcp import vr_status

    log = tmp_path / "vrserver.txt"
    log.write_bytes(b"first line\n" + b"x" * 300 + b"\nsecond\nthird\n")
    small = vr_status.read_log_tail(log, limit=20)
    assert small.truncated is True
    assert small.lines == ["second", "third"]  # the cut partial line is dropped
    whole = vr_status.read_log_tail(log, limit=10_000)
    assert whole.truncated is False and whole.lines[0] == "first line"


def test_the_tail_limit_is_four_mebibytes() -> None:
    from vam_mcp import vr_status

    assert vr_status.LOG_TAIL_BYTES == 4194304


def test_no_reported_name_reads_like_an_instruction() -> None:
    # Planning ruling R7: SteamVR names two keys "...Override"; the hub's untrusted-text scan flags
    # "override", so every status carried a false flag. The block reports them under its own names.
    from vam_mcp.untrusted_text import scan

    b = vr_block(fake_ops())
    assert scan("vam_process", {"vr": b}).untrusted == []


def test_the_not_running_reason_points_at_last_session_only_when_there_is_one() -> None:
    b = vr_block(fake_ops([], procs={}))
    assert "lastSession" not in b
    assert b["reasons"]["hmd"] == "SteamVR is not running"
    past = vr_block(fake_ops(procs={}))
    assert "lastSession" in past and "lastSession" in past["reasons"]["hmd"]


def test_a_real_missing_file_error_does_not_leak_the_user_name(tmp_path: Path) -> None:
    # Review C-1: an OSError's text carries repr() of its path, backslashes doubled.
    from vam_mcp import vr_status

    missing = Path(r"C:\Users\SomeoneElse\AppData\Local\openvr\openvrpaths.vrpath")
    ops = dataclasses.replace(fake_ops(), openvr_paths=lambda: vr_status._read_json(missing))
    b = vr_block(ops)
    assert "SomeoneElse" not in repr(b)
    assert "not installed" in b["reasons"]["hmd"]


def test_an_unreadable_process_table_is_unknown_not_not_running() -> None:
    # Review M-3: a warning is only for a fact known to be bad. An unreadable process table says
    # nothing about SteamVR or the Streamer, so neither reads as "not running".
    b = vr_block(fake_ops(raising="processes"), preflight=True)
    assert b["steamvr"]["running"] is None
    assert b["virtualDesktop"]["streamerRunning"] is None
    assert b["virtualDesktop"]["serviceRunning"] is None
    assert no_streamer(b) is False
    assert not any("not running" in h for h in vr_block(fake_ops(raising="processes"))["hints"])


def test_the_failed_block_has_the_full_shape_and_never_warns() -> None:
    from vam_mcp.vr_status import failed_block

    b = failed_block(RuntimeError(r"x C:\Users\SomeoneElse\y"), preflight=True)
    assert {"steamvr", "virtualDesktop", "vam", "hints", "hmd", "streamer", "evidence"} <= set(b)
    assert b["preflight"] is True and b["hmd"] == "unknown"
    assert "SomeoneElse" not in repr(b)
    assert no_streamer(b) is False


@pytest.mark.parametrize("what", ["unreadable", "junk", "no config"])
def test_settings_not_read_are_not_reported_as_steamvrs_default(what: str) -> None:
    # Review I-3: "not set (SteamVR's default)" is a reading of the file; with no file read it is
    # a guess, so the block says the settings are unknown and why.
    if what == "unreadable":
        ops = fake_ops(raising="steamvr")
    elif what == "junk":
        ops = fake_ops(steamvr=["not", "a", "doc"])
    else:
        ops = fake_ops(openvr={"log": [LOGS]})
    s = vr_block(ops)["steamvr"]["settings"]
    assert "motionSmoothing" not in s
    assert s["known"] is False and s["reason"]


@pytest.mark.parametrize("what", ["unreadable", "junk"])
def test_virtual_desktop_settings_not_read_say_why(what: str) -> None:
    ops = fake_ops(raising="vd") if what == "unreadable" else fake_ops(vd="junk")
    vd = vr_block(ops)["virtualDesktop"]
    assert vd["settingsKnown"] is False and vd["settingsReason"]
    assert vr_block(fake_ops())["virtualDesktop"].get("settingsKnown", True) is True


@pytest.mark.parametrize("junk", [{"vrserver.exe": 5}, {"vrserver.exe": "x"}, {7: None}])
def test_junk_in_the_process_table_never_raises(junk: dict) -> None:  # type: ignore[type-arg]
    # Review M-5.
    b = vr_block(fake_ops(procs=junk))
    assert b["hmd"] in ("connected", "unknown")


@pytest.mark.parametrize("bad", [float("inf"), float("nan")])
def test_a_non_finite_clock_gives_no_times(bad: float) -> None:
    b = vr_block(fake_ops(now=bad))
    assert "sessionUpS" not in b["steamvr"] and "standbySinceS" not in b


def test_no_streamer_hint_while_a_steamvr_session_holds_a_headset() -> None:
    # Review M-6: Steam Link connected, VD Streamer off: nothing to tell the user to start.
    b = vr_block(fake_ops(running("steamlink_synthetic.txt"), procs={"vrserver.exe": [4100]}))
    assert b["hmd"] == "connected"
    assert not any("Streamer" in h for h in b["hints"])


def test_the_not_running_hint_does_not_promise_a_launch() -> None:
    # Review M-6: a desktop VaM may be running, and then a vr launch is refused.
    hints = vr_block(fake_ops(procs={}))["hints"]
    assert any("SteamVR is not running" in h for h in hints)
    assert not any("vam_process" in h for h in hints)


def test_an_os_error_reason_never_carries_its_path() -> None:
    # Sweep survivor: the reason that DOES embed a read's error (the log read) must not carry the
    # path an OSError holds -- with a user name in it.
    def missing(_path: Path) -> LogTail:
        raise FileNotFoundError(
            2, "No such file or directory", r"C:\Users\SomeoneElse\logs\vrserver.txt"
        )

    b = vr_block(dataclasses.replace(fake_ops(), read_log=missing))
    assert "No such file or directory" in b["reasons"]["hmd"]
    assert "SomeoneElse" not in repr(b) and "vrserver.txt'" not in b["reasons"]["hmd"]
