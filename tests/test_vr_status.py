# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Perf request G (spec 2026-11-20 vr-status): which software fed a VR session, from SteamVR's own
log, its settings and the process table -- never a guess, never a serial or a user name.

The fixtures under tests/fixtures/vr are excerpts of two REAL sessions on the author's PC (built by
scripts/make_vr_fixtures.py, serial and user replaced) plus synthetic ones headed `# synthetic`.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest

from vam_mcp.vr_status import mask, parse_log_time, parse_vrserver_log

FIXTURES = Path(__file__).parent / "fixtures" / "vr"
FAKE = "1FAKESERIAL0042"


def lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


# --- the parser --------------------------------------------------------------------------------


def test_a_virtual_desktop_session_is_connected_through_virtual_desktop() -> None:
    v = parse_vrserver_log(lines("vd_connected.txt"))
    assert v.hmd == "connected"
    assert v.hmd_driver == "oculus"
    assert v.streamer == "virtualdesktop"
    assert v.startup_pid == 17236
    assert v.startup_at == datetime(2026, 10, 30, 22, 48, 51, 308000)


def test_devices_are_counted_by_driver_not_classified_by_serial_suffix() -> None:
    # Planning ruling R1: SteamVR logs no class line per device, so the HMD is excluded and the
    # rest are counted by the driver that added them; VD's hand-skeleton shims are counted apart.
    v = parse_vrserver_log(lines("vd_connected.txt"))
    assert v.other_devices == {"oculus": 2, "VirtualDesktop": 2}
    assert v.hand_shims == 2


def test_the_last_standby_event_of_device_zero_decides_standby() -> None:
    all_lines = lines("vd_connected.txt")
    cut = [ln for ln in all_lines if "23:53:17.446" not in ln and "Graceful" not in ln]
    v = parse_vrserver_log(cut)
    assert v.hmd == "standby"
    assert v.standby_since == datetime(2026, 10, 30, 23, 48, 33, 624000)
    awake = parse_vrserver_log(all_lines)
    assert awake.hmd == "connected" and awake.standby_since is None


def test_other_devices_entering_standby_do_not_make_the_headset_asleep() -> None:
    all_lines = lines("vd_connected.txt")
    cut = [ln for ln in all_lines if " 0 - " not in ln and "Graceful" not in ln]
    assert parse_vrserver_log(cut).hmd == "connected"


def test_a_graceful_exit_marks_the_session_ended() -> None:
    assert parse_vrserver_log(lines("vd_connected.txt")).ended is True
    assert parse_vrserver_log(lines("fail_then_connect.txt")).ended is False


def test_no_headset_is_not_found_with_no_streamer() -> None:
    v = parse_vrserver_log(lines("no_headset.txt"))
    assert v.hmd == "not_found"
    assert v.streamer == "none"
    assert v.startup_pid == 20304
    assert any("HmdNotFound" in e["line"] for e in v.evidence)


def test_only_the_last_startup_block_counts() -> None:
    # Builder ruling 3: vrserver.previous.txt holds three startups (two failed on 10-17, one
    # connected on 10-30).
    v = parse_vrserver_log(lines("three_startups.txt"))
    assert v.startup_pid == 17236
    assert v.hmd == "connected"
    only_1017 = [ln for ln in lines("three_startups.txt") if not ln.startswith("Fri Oct 30")]
    assert parse_vrserver_log(only_1017).startup_pid == 1324
    assert parse_vrserver_log(only_1017).hmd == "not_found"


def test_the_last_event_wins_a_session_that_fails_then_connects() -> None:
    v = parse_vrserver_log(lines("fail_then_connect.txt"))
    assert v.hmd == "connected"
    assert v.streamer == "virtualdesktop"


def test_steam_link_is_the_vrlink_driver_holding_the_headset() -> None:
    v = parse_vrserver_log(lines("steamlink_synthetic.txt"))
    assert v.hmd == "connected"
    assert v.hmd_driver == "vrlink"
    assert v.streamer == "steamlink"
    assert v.other_devices == {"vrlink": 2}


def test_another_driver_is_named() -> None:
    synthetic = [
        "Sat Nov 21 2026 22:00:00.100 [Info] - vrserver 2.18.4 startup with PID=9, config=x",
        "Sat Nov 21 2026 22:00:01.000 [Info] - Active HMD set to lighthouse.LHR-0001",
    ]
    v = parse_vrserver_log(synthetic)
    assert v.streamer == "other:lighthouse"


def test_vrlink_with_no_session_is_not_found() -> None:
    v = parse_vrserver_log(lines("vrlink_only.txt"))
    assert v.hmd == "not_found" and v.streamer == "none"


@pytest.mark.parametrize("junk", [[], [""], ["garbage", "\x00\x01", "Mon Foo 99 [Info] - x"]])
def test_empty_or_garbage_is_unknown_with_a_reason(junk: list[str]) -> None:
    v = parse_vrserver_log(junk)
    assert v.hmd == "unknown" and v.streamer == "unknown"
    assert v.reason
    assert v.startup_pid is None and v.startup_at is None


def test_a_startup_with_no_verdict_yet_is_unknown() -> None:
    v = parse_vrserver_log(lines("no_headset.txt")[:2])
    assert v.hmd == "unknown" and v.startup_pid == 20304
    assert v.reason and "no headset" in v.reason.lower()


# --- evidence and masking ------------------------------------------------------------------------


def test_evidence_is_at_most_four_lines_with_their_time() -> None:
    for name in ("vd_connected.txt", "three_startups.txt", "no_headset.txt"):
        ev = parse_vrserver_log(lines(name)).evidence
        assert 1 <= len(ev) <= 4
        for e in ev:
            assert set(e) == {"at", "line"}
            assert parse_log_time(e["at"]) is not None


def test_the_deciding_lines_are_the_evidence() -> None:
    ev = [e["line"] for e in parse_vrserver_log(lines("vd_connected.txt")).evidence]
    assert any(ln.startswith("Active HMD set to oculus.<serial>") for ln in ev)
    assert any("Loaded Virtual Desktop runtime" in ln for ln in ev)
    assert any("Enabling VRChat hand mode" in ln for ln in ev)


def test_no_serial_survives_in_the_evidence() -> None:
    for name in ("vd_connected.txt", "three_startups.txt", "steamlink_synthetic.txt"):
        v = parse_vrserver_log(lines(name))
        blob = repr(v.evidence)
        assert FAKE not in blob and "2FAKELINK0077" not in blob


def test_a_serial_in_a_line_no_rule_expects_is_still_masked() -> None:
    # Review focus 2: masking uses every serial the session revealed, not only the lines it parsed.
    serials = {FAKE}
    assert mask(f"oculus: Initialized Oculus device {FAKE}", serials) == (
        "oculus: Initialized Oculus device <serial>"
    )
    assert mask(f"Active HMD set to oculus.{FAKE}", serials) == "Active HMD set to oculus.<serial>"
    assert mask(f"'{FAKE}_Controller_Left'", serials) == "'<serial>_Controller_Left'"


def test_a_quoted_serial_number_is_masked_even_when_unlearned() -> None:
    assert mask("with serial number 'ZZZ999'", set()) == "with serial number '<serial>'"


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (r"C:\Users\Alice\AppData\Local\openvr", r"C:\Users\<user>\AppData\Local\openvr"),
        ("c:/Users/bob/x.txt", "c:/Users/<user>/x.txt"),
        (r"D:\Games\Steam\logs", r"D:\Games\Steam\logs"),
    ],
)
def test_the_user_profile_path_is_masked(raw: str, want: str) -> None:
    assert mask(raw, set()) == want


def test_log_time_parses_steamvrs_format_and_rejects_others() -> None:
    assert parse_log_time("Wed Nov 11 2026 13:13:27.478") == datetime(
        2026, 11, 11, 13, 13, 27, 478000
    )
    assert parse_log_time("2026-11-11 13:13") is None
    assert parse_log_time("") is None


def test_no_fixture_holds_a_real_looking_user_path() -> None:
    for f in FIXTURES.iterdir():
        assert not re.search(r"\\Users\\(?!someone\\)", f.read_text(encoding="utf-8"))


# --- review C-1 / I-1: the user name in every form a path takes --------------------------------


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        # repr() of a path, as an OSError's text carries it: the backslashes are DOUBLED.
        (
            r"No such file: 'C:\\Users\\SomeoneElse\\AppData\\openvr'",
            r"No such file: 'C:\\Users\\<user>\\AppData\\openvr'",
        ),
        # a profile folder with a space in it
        (r"C:\Users\John Smith\Steam\logs", r"C:\Users\<user>\Steam\logs"),
        (
            r"config=C:\Users\John Smith\Steam\config, runtime=x",
            r"config=C:\Users\<user>\Steam\config, runtime=x",
        ),
    ],
)
def test_the_user_name_is_masked_in_every_path_form(raw: str, want: str) -> None:
    assert mask(raw, set()) == want


def test_a_no_headset_line_after_the_headset_wins() -> None:
    # Review I-4: the last presence event wins in BOTH directions (the spec: "the last event
    # wins"), so a later "No connected devices found" is not hidden by an earlier active HMD.
    later = lines("fail_then_connect.txt") + [
        "Sat Nov 21 2026 21:05:00.000 [Info] - No connected devices found. "
        "Returning best error VRInitError_Init_HmdNotFound"
    ]
    v = parse_vrserver_log(later)
    assert v.hmd == "not_found" and v.streamer == "none"


def test_a_steam_link_headset_is_steam_link_even_with_virtual_desktop_loaded() -> None:
    # Review M-1: the VD Streamer can run while the user connected through Steam Link.
    both = lines("steamlink_synthetic.txt")
    both.insert(
        2, "Sat Nov 21 2026 20:00:00.500 [Info] - VirtualDesktop: Loaded Virtual Desktop runtime"
    )
    assert parse_vrserver_log(both).streamer == "steamlink"


def test_a_new_active_headset_clears_an_older_standby() -> None:
    # Review M-2: a standby from before a re-activation is not the new headset's.
    asleep = [
        ln for ln in lines("vd_connected.txt") if "23:53:17.446" not in ln and "Graceful" not in ln
    ]
    again = asleep + [
        "Fri Oct 30 2026 23:59:00.000 [Info] - Active HMD set to oculus.1FAKESERIAL0042"
    ]
    v = parse_vrserver_log(again)
    assert v.hmd == "connected" and v.standby_since is None


def test_evidence_lines_are_cleaned_and_capped() -> None:
    # Review M-10: log text is untrusted; a chosen line is stripped of control characters and cut.
    hostile = [
        "Sat Nov 21 2026 22:00:00.100 [Info] - vrserver 2.18.4 startup with PID=9, config=x",
        "Sat Nov 21 2026 22:00:01.000 [Info] - No connected devices found.\x1b[31m" + "y" * 5000,
    ]
    ev = parse_vrserver_log(hostile).evidence
    assert all(len(e["line"]) <= 300 for e in ev)
    assert not any("\x1b" in e["line"] for e in ev)
