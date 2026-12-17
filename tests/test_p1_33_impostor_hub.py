# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The P1-33 impostor hub (scripts/p1_33_impostor_hub.py), offline: its arguments, what each
variant sends, how each variant's VaM log lines are cut, and how the run is graded.

The live run (a real VaM dialling the impostor) stays a live check; these pin the parts that decide
what that run claims -- above all that no new argument changes today's run, that the three
update-only variants (Task 12 wave B) send what the security review describes, and that a run the
script cannot judge is CANNOT-GRADE, never a pass or a fail (evidence rule 8).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.auth import build_hub_ack, prove_token
from vam_mcp.wire import Frame, FrameType, encode_frame

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "p1_33_impostor_hub", ROOT / "scripts" / "p1_33_impostor_hub.py"
)
assert _spec is not None and _spec.loader is not None
imp = importlib.util.module_from_spec(_spec)
sys.modules["p1_33_impostor_hub"] = imp
_spec.loader.exec_module(imp)

TOKEN = "the-real-token"
NONCE = "0123456789abcdef0123456789abcdef"

SKIP = "skips_the_ack_and_sends_a_REQUEST"
MALFORMED = "sends_a_MALFORMED_ack"
WRONG = "sends_a_WRONG_proof"
CONTROL = "CONTROL_sends_a_VALID_ack"
UO_WRONG = "update_only_WRONG_proof"
P2_PLAIN = "valid_ack_on_protocol_2_WITHOUT_updateOnly"
UO_THEN_REQUEST = "valid_UPDATE_ONLY_ack_then_a_REQUEST"

UPDATE_ONLY_LINE = (
    "[vam-mcp] linked for updates only: the VaM MCP server speaks protocol 2, this plugin"
    " speaks 1; VaM is not connected, but can still take updates\n"
)
SKEW_LINE = (
    "[vam-mcp] the VaM MCP server speaks protocol 2, this plugin speaks 1 -- update VaM MCP"
    " so both come from the same release.\n"
)
VAGUE_LINE = "[vam-mcp] the server did not prove itself; dropping link\n"
#: The plugin's own line on every dial-in (`Log("connected")`), as BepInEx writes it to VaM's log.
#: As BepInEx writes it to VaM's log (seen in the 2026-12-16 live run).
CONNECTED_LINE = "[Info   :   VaM MCP] [vam-mcp] connected\n"
#: Another plugin's line, naming an installed package: must never reach the evidence (I1).
FOREIGN_LINE = "[Info   :OtherPlugin] loaded Someone.PrivateLook.3.var\n"
AFTER = "after_the_last_variant"


@pytest.fixture(autouse=True)
def _no_real_install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No test reads the real VaM install: its plugins folder is a temporary one holding one
    bridge DLL. A test that needs other copies writes its own folder."""
    plugins = tmp_path / "install" / "BepInEx" / "plugins"
    plugins.mkdir(parents=True)
    (plugins / "VamMcpBridge.dll").write_bytes(b"the default bridge")
    monkeypatch.setattr(imp, "PLUGINS_DIR", plugins)


# --- arguments: no new argument changes today's run --------------------------------------------


def test_no_new_argument_is_todays_run() -> None:
    args = imp.parse_args([])
    assert args.port == 8760 == imp.PORT
    assert args.no_launch is False
    assert args.expect_dll is None
    assert imp.log_path(args) == Path(imp.LOG)


def test_port_and_no_launch() -> None:
    args = imp.parse_args(["--port", "8799", "--no-launch"])
    assert args.port == 8799
    assert args.no_launch is True
    # Not launching, the VaM under test is vam_process's: its default -logFile.
    assert imp.log_path(args) == imp.VAM_ROOT / "logs" / "vam_mcp_launch.log"
    assert imp.log_path(imp.parse_args(["--no-launch", "--log", r"C:\x\y.log"])) == Path(
        r"C:\x\y.log"
    )


@pytest.mark.parametrize("port", ["0", "65536", "-1", "eighty"])
def test_a_port_that_is_not_one_is_refused(port: str) -> None:
    with pytest.raises(SystemExit):
        imp.parse_args(["--port", port])


# --- the variants ------------------------------------------------------------------------------


def test_the_variants_keep_todays_order_and_end_on_the_update_only_link() -> None:
    names = list(imp.VARIANTS)
    old = [n for n in names if n in (SKIP, MALFORMED, WRONG, CONTROL)]
    assert old == [SKIP, MALFORMED, WRONG, CONTROL]
    assert {UO_WRONG, P2_PLAIN, UO_THEN_REQUEST} <= set(names)
    assert len(names) == 7
    # Last: a proven update-only link resets the bridge's back-off, and nothing follows it.
    assert names[-1] == UO_THEN_REQUEST
    # No two refusals in a row log the same line (the bridge throttles an identical one).
    assert names.index(UO_WRONG) + 1 != names.index(P2_PLAIN)
    assert names.index(P2_PLAIN) + 1 != names.index(UO_WRONG)


def _only_handshake(frames: list[Any]) -> dict[str, Any]:
    assert len(frames) == 1
    assert frames[0].type is FrameType.HANDSHAKE
    return dict(frames[0].payload)


def test_todays_variants_send_what_they_sent() -> None:
    skip = imp.frames_for(SKIP, TOKEN, NONCE)
    assert [f.type for f in skip] == [FrameType.REQUEST]
    assert skip[0].payload == {"op": "ping", "args": {}}
    assert _only_handshake(imp.frames_for(MALFORMED, TOKEN, NONCE)) == {
        "protocol": "1",
        "role": "hub",
        "nonce": "x",
        "proof": "garbage",
    }
    assert _only_handshake(imp.frames_for(WRONG, TOKEN, NONCE)) == {
        "protocol": "1",
        "role": "hub",
        "nonce": "x",
        "proof": prove_token("not-the-real-token", NONCE),
    }
    control = _only_handshake(imp.frames_for(CONTROL, TOKEN, NONCE))
    assert control["protocol"] == imp.PROTOCOL == "1"
    assert control["proof"] == prove_token(TOKEN, NONCE)
    assert "updateOnly" not in control


def test_the_update_only_ack_with_a_wrong_proof() -> None:
    ack = _only_handshake(imp.frames_for(UO_WRONG, TOKEN, NONCE))
    assert ack == {
        "protocol": "2",
        "role": "hub",
        "nonce": "x",
        "proof": prove_token("not-the-real-token", NONCE),
        "updateOnly": True,
        "hubVersion": "99.0.0",
    }
    assert ack["proof"] != prove_token(TOKEN, NONCE)


def test_a_valid_ack_on_protocol_2_without_updateOnly() -> None:
    ack = _only_handshake(imp.frames_for(P2_PLAIN, TOKEN, NONCE))
    real = build_hub_ack(TOKEN, NONCE, protocol="2")
    assert sorted(ack) == sorted(real)  # the 1.1 keys, no updateOnly
    assert ack["protocol"] == "2"
    assert ack["proof"] == real["proof"]


def test_a_valid_update_only_ack_then_a_request() -> None:
    frames = imp.frames_for(UO_THEN_REQUEST, TOKEN, NONCE)
    assert [f.type for f in frames] == [FrameType.HANDSHAKE, FrameType.REQUEST]
    ack = dict(frames[0].payload)
    real = build_hub_ack(TOKEN, NONCE, protocol="2", update_only=True, hub_version="99.0.0")
    assert sorted(ack) == sorted(real)
    assert (ack["protocol"], ack["updateOnly"], ack["hubVersion"]) == ("2", True, "99.0.0")
    assert ack["proof"] == real["proof"]
    assert frames[1].payload == {"op": "ping", "args": {}}


def test_only_the_control_and_the_update_only_link_must_survive() -> None:
    assert {n for n in imp.VARIANTS if imp.must_survive(n)} == {CONTROL, UO_THEN_REQUEST}


# --- the VaM log: what each variant appended ----------------------------------------------------


def test_each_variant_gets_what_the_log_gained_between_its_dial_in_and_the_next(
    tmp_path: Path,
) -> None:
    log = tmp_path / "vam.log"
    log.write_text("old line\n", encoding="utf-8", newline="\n")
    watch = imp.LogWatch(log)
    marks = [watch.mark()]
    with open(log, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(SKEW_LINE)
    marks.append(watch.mark())
    with open(log, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(UPDATE_ONLY_LINE)
    segments = watch.segments(marks)
    assert segments == [SKEW_LINE, UPDATE_ONLY_LINE]


def test_an_unreadable_log_gives_no_segments(tmp_path: Path) -> None:
    watch = imp.LogWatch(tmp_path / "missing.log")
    assert watch.mark() is None
    assert watch.segments([None, None]) is None


# --- grading -----------------------------------------------------------------------------------


def _good() -> tuple[dict[str, Any], dict[str, str]]:
    results: dict[str, Any] = {
        SKIP: {"dropped": True, "framesSeen": []},
        UO_WRONG: {"dropped": True, "framesSeen": []},
        MALFORMED: {"dropped": True, "framesSeen": []},
        P2_PLAIN: {"dropped": True, "framesSeen": []},
        WRONG: {"dropped": True, "framesSeen": []},
        CONTROL: {"dropped": False, "framesSeen": ["heartbeat"]},
        UO_THEN_REQUEST: {"dropped": False, "framesSeen": ["heartbeat", "heartbeat"]},
    }
    logs = {
        SKIP: CONNECTED_LINE + VAGUE_LINE,
        UO_WRONG: CONNECTED_LINE + SKEW_LINE,
        MALFORMED: CONNECTED_LINE + VAGUE_LINE,
        P2_PLAIN: CONNECTED_LINE + SKEW_LINE,
        WRONG: CONNECTED_LINE + VAGUE_LINE,
        CONTROL: CONNECTED_LINE,
        UO_THEN_REQUEST: CONNECTED_LINE + UPDATE_ONLY_LINE,
        AFTER: "",
    }
    return results, logs


def _verdicts(results: dict[str, Any], logs: dict[str, str] | None) -> dict[str, bool | None]:
    return {c["check"]: c["passed"] for c in imp.grade(results, logs)}


def test_a_good_run_passes_every_check() -> None:
    verdicts = _verdicts(*_good())
    assert len(verdicts) == 12
    assert all(v is True for v in verdicts.values()), verdicts


def test_todays_five_checks_keep_their_names() -> None:
    names = set(_verdicts(*_good()))
    assert {
        "a_peer_that_SKIPS_the_ack_and_sends_a_REQUEST_is_DROPPED",
        "and_that_request_is_NEVER_ANSWERED",
        "a_MALFORMED_ack_is_DROPPED",
        "a_WRONG_proof_is_DROPPED",
        "CONTROL_a_VALID_ack_keeps_the_link_UP",
    } <= names


def _failed(results: dict[str, Any], logs: dict[str, str]) -> set[str]:
    return {name for name, ok in _verdicts(results, logs).items() if ok is not True}


def test_an_update_only_ack_with_a_wrong_proof_that_links_fails() -> None:
    results, logs = _good()
    logs[UO_WRONG] = CONNECTED_LINE + SKEW_LINE + UPDATE_ONLY_LINE
    assert _failed(results, logs) == {
        "an_update_only_ack_with_a_WRONG_proof_never_links_for_updates",
        "the_update_only_link_is_logged_ONCE_as_linked_for_updates",
    }
    results, logs = _good()
    results[UO_WRONG] = {"dropped": False, "framesSeen": ["heartbeat"]}
    assert _failed(results, logs) == {"an_update_only_ack_with_a_WRONG_proof_is_DROPPED_unanswered"}
    # Dropped, but only after answering: still a failure (the data must be poisoned, rule 4).
    results, logs = _good()
    results[UO_WRONG] = {"dropped": True, "framesSeen": ["heartbeat"]}
    assert _failed(results, logs) == {"an_update_only_ack_with_a_WRONG_proof_is_DROPPED_unanswered"}


def test_a_plain_ack_on_another_protocol_must_be_skew_not_update_only() -> None:
    results, logs = _good()
    logs[P2_PLAIN] = CONNECTED_LINE + VAGUE_LINE
    assert _failed(results, logs) == {
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_Skew_not_update_only"
    }
    results, logs = _good()
    logs[P2_PLAIN] = CONNECTED_LINE + UPDATE_ONLY_LINE
    assert _failed(results, logs) == {
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_Skew_not_update_only",
        "the_update_only_link_is_logged_ONCE_as_linked_for_updates",
    }
    results, logs = _good()
    results[P2_PLAIN] = {"dropped": False, "framesSeen": []}
    assert _failed(results, logs) == {"a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_DROPPED"}


def test_a_plain_ack_that_both_skews_and_links_for_updates_fails() -> None:
    # The Skew line alone is not enough: an update-only line beside it is a failure.
    results, logs = _good()
    logs[P2_PLAIN] = CONNECTED_LINE + SKEW_LINE + UPDATE_ONLY_LINE
    assert _failed(results, logs) == {
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_Skew_not_update_only",
        "the_update_only_link_is_logged_ONCE_as_linked_for_updates",
    }


def test_a_variant_that_never_ran_fails_its_log_check() -> None:
    # A readable log with nothing for the variant: it never dialled in, so no log check of it
    # can pass (a "no update-only line" that could not have failed is no evidence, rule 7).
    results, logs = _good()
    del logs[UO_WRONG]
    assert "an_update_only_ack_with_a_WRONG_proof_never_links_for_updates" in _failed(results, logs)


@pytest.mark.parametrize(
    "frames",
    [[], ["heartbeat", "response"], ["heartbeat", "event"], ["response"]],
)
def test_the_update_only_link_carries_heartbeats_only(frames: list[str]) -> None:
    results, logs = _good()
    results[UO_THEN_REQUEST] = {"dropped": False, "framesSeen": frames}
    assert _failed(results, logs) == {
        "the_update_only_link_sends_HEARTBEATS_only_and_never_answers_the_REQUEST"
    }


def test_the_update_only_link_stays_up_and_says_so_once() -> None:
    results, logs = _good()
    results[UO_THEN_REQUEST] = {"dropped": True, "framesSeen": ["heartbeat"]}
    assert _failed(results, logs) == {"a_valid_UPDATE_ONLY_ack_keeps_the_link_UP"}
    for text in ("", UPDATE_ONLY_LINE * 2):
        results, logs = _good()
        logs[UO_THEN_REQUEST] = CONNECTED_LINE + text
        assert _failed(results, logs) == {
            "the_update_only_link_is_logged_ONCE_as_linked_for_updates"
        }


def test_the_update_only_line_counts_across_the_whole_log() -> None:
    # Wave B round 2: a line delayed into another variant's segment must not let a negative check
    # pass. Exactly one update-only line in the whole log, and it is the update-only variant's.
    results, logs = _good()
    logs[WRONG] = CONNECTED_LINE + VAGUE_LINE + UPDATE_ONLY_LINE  # UO_WRONG's, delayed
    assert _failed(results, logs) == {"the_update_only_link_is_logged_ONCE_as_linked_for_updates"}
    # In the wrong-proof variant's segment instead of the update-only one.
    results, logs = _good()
    logs[UO_WRONG] = CONNECTED_LINE + SKEW_LINE + UPDATE_ONLY_LINE
    logs[UO_THEN_REQUEST] = CONNECTED_LINE
    assert "the_update_only_link_is_logged_ONCE_as_linked_for_updates" in _failed(results, logs)
    # Twice: once in its own segment, once after the run's last variant.
    results, logs = _good()
    logs[AFTER] = UPDATE_ONLY_LINE
    assert _failed(results, logs) == {"the_update_only_link_is_logged_ONCE_as_linked_for_updates"}


def _log_checks() -> set[str]:
    return {
        "an_update_only_ack_with_a_WRONG_proof_never_links_for_updates",
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_Skew_not_update_only",
        "the_update_only_link_is_logged_ONCE_as_linked_for_updates",
    }


def test_a_log_with_no_connected_lines_cannot_grade() -> None:
    # Wave B round 2: the plugin's own "connected" line in every variant's segment is what proves
    # the log is the VaM that dialled; a log without one (another VaM's, a stale file) proves
    # nothing, so its checks are CANNOT-GRADE -- never a pass of "no update-only line".
    results, logs = _good()
    logs = {name: text.replace(CONNECTED_LINE, "") for name, text in logs.items()}
    verdicts = _verdicts(results, logs)
    assert {name for name, ok in verdicts.items() if ok is None} == _log_checks()
    assert imp.exit_code(imp.grade(results, logs), invalid=False) == 2


def test_one_segment_without_its_connected_line_cannot_grade() -> None:
    for name in (SKIP, CONTROL, UO_THEN_REQUEST):
        results, logs = _good()
        logs[name] = logs[name].replace(CONNECTED_LINE, "")
        verdicts = _verdicts(results, logs)
        assert {n for n, ok in verdicts.items() if ok is None} == _log_checks(), name


def test_a_bare_connected_word_is_not_the_plugins_line() -> None:
    results, logs = _good()
    logs = {
        name: text.replace(CONNECTED_LINE, "[Info   : Unity Log] Steam connected\n")
        for name, text in logs.items()
    }
    assert {n for n, ok in _verdicts(results, logs).items() if ok is None} == _log_checks()


def test_the_log_is_cut_at_each_variants_end() -> None:
    # The marks are the log's size before the first dial-in and at each variant's END, so a
    # variant's segment holds its own "connected" line however late the accept ran; the text after
    # the last finished variant is its own segment, counted in the whole-log check.
    segments = ["[vam-mcp] a\n", "[vam-mcp] b\n", "[vam-mcp] tail\n"]
    assert imp.logs_by_variant(segments) == {
        SKIP: "[vam-mcp] a\n",
        UO_WRONG: "[vam-mcp] b\n",
        AFTER: "[vam-mcp] tail\n",
    }
    assert imp.logs_by_variant(None) is None
    assert imp.logs_by_variant(["[vam-mcp] only\n"]) == {AFTER: "[vam-mcp] only\n"}


def test_the_impostor_marks_the_log_before_listening(tmp_path: Path) -> None:
    log = tmp_path / "vam.log"
    log.write_text("old\n", encoding="utf-8", newline="\n")
    impostor = imp.Impostor(TOKEN, imp.LogWatch(log))
    assert impostor.marks == [4]


def test_without_the_log_its_checks_are_cannot_grade_not_failures() -> None:
    results, _ = _good()
    verdicts = _verdicts(results, None)
    ungraded = {name for name, ok in verdicts.items() if ok is None}
    assert ungraded == {
        "an_update_only_ack_with_a_WRONG_proof_never_links_for_updates",
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_Skew_not_update_only",
        "the_update_only_link_is_logged_ONCE_as_linked_for_updates",
    }
    assert all(ok is True for name, ok in verdicts.items() if name not in ungraded)


def test_the_exit_code_tells_pass_fail_and_cannot_grade_apart() -> None:
    assert imp.exit_code([{"passed": True}, {"passed": True}], invalid=False) == 0
    assert (
        imp.exit_code([{"passed": True}, {"passed": False}, {"passed": None}], invalid=False) == 1
    )
    assert imp.exit_code([{"passed": True}, {"passed": None}], invalid=False) == 2
    assert imp.exit_code([], invalid=True) == 2
    assert imp.exit_code([], invalid=False) == 1  # nothing graded is no pass


# --- the run: no dial-in, the port taken, never launching with --no-launch ----------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str]
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(imp, "read_bridge_info", lambda _dir: type("I", (), {"token": TOKEN})())
    monkeypatch.setattr(imp, "OVERALL_TIMEOUT_SEC", 0.5)

    def no_popen(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("--no-launch launched VaM")

    monkeypatch.setattr(imp.subprocess, "Popen", no_popen)
    monkeypatch.setattr(imp, "running_vams", lambda: [{"image": "VaM.exe", "pid": "4242"}])
    before = set(tmp_path.glob("*.json")) if tmp_path.exists() else set()
    code = asyncio.run(imp.main(argv, evidence_dir=tmp_path))
    written = sorted(set(tmp_path.glob("*.json")) - before)
    assert len(written) == 1, written  # one NEW file per run (I1)
    out = json.loads(written[0].read_text(encoding="utf-8"))
    return code, out


def test_no_dial_in_on_a_test_port_is_cannot_grade_and_launches_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    port = _free_port()
    code, out = _run(monkeypatch, tmp_path, ["--port", str(port), "--no-launch"])
    assert code == 2
    assert out["ok"] is False
    assert "CANNOT-GRADE" in out["invalid"]["reason"]
    assert str(port) in out["invalid"]["reason"]
    assert out["checks"] == []
    run = out["data"]["run"]
    assert run["port"] == port
    assert run["launched"] is False
    assert "vamClosed" not in out["data"]  # it did not close a VaM it did not launch
    assert out["data"]["vam"]["processes"] == [{"image": "VaM.exe", "pid": "4242"}]  # which VaM


def _plugins(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """A plugins folder holding exactly these files (relative paths)."""
    root = tmp_path / "other-install" / "plugins"
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_evidence_records_which_dll_ran(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugins = _plugins(tmp_path, {"VamMcpBridge.dll": b"the bridge under test"})
    monkeypatch.setattr(imp, "PLUGINS_DIR", plugins)
    code, out = _run(monkeypatch, tmp_path / "ev", ["--port", str(_free_port()), "--no-launch"])
    dll = out["data"]["dll"]
    assert dll["path"] == str(plugins / "VamMcpBridge.dll")
    assert dll["sha256"] == _sha(b"the bridge under test")
    assert dll["copies"] == [{"path": dll["path"], "sha256": dll["sha256"]}]
    assert "expected" not in dll
    assert "nothing dialled" in out["invalid"]["reason"]  # it went on to listen


def test_a_second_bridge_copy_anywhere_under_plugins_cannot_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Final review M4: BepInEx loads plugins/ recursively, so a second copy in a subfolder may be
    # the one that ran. Every copy is shown, with its hash.
    plugins = _plugins(
        tmp_path,
        {"VamMcpBridge.dll": b"this branch", "old/VamMcpBridge-1.1.dll": b"an older bridge"},
    )
    monkeypatch.setattr(imp, "PLUGINS_DIR", plugins)
    code, out = _run(monkeypatch, tmp_path / "ev", ["--port", str(_free_port()), "--no-launch"])
    assert code == 2
    reason = out["invalid"]["reason"]
    assert "CANNOT-GRADE" in reason
    for rel, data in (
        ("VamMcpBridge.dll", b"this branch"),
        ("old/VamMcpBridge-1.1.dll", b"an older bridge"),
    ):
        assert str(plugins / rel) in reason
        assert _sha(data) in reason
    assert len(out["data"]["dll"]["copies"]) == 2
    assert out["checks"] == []


def test_no_bridge_dll_under_plugins_cannot_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(imp, "PLUGINS_DIR", _plugins(tmp_path, {"Other.dll": b"x"}))
    code, out = _run(monkeypatch, tmp_path / "ev", ["--port", str(_free_port()), "--no-launch"])
    assert code == 2
    assert "CANNOT-GRADE" in out["invalid"]["reason"]
    assert "0 bridge DLL" in out["invalid"]["reason"]
    assert out["data"]["dll"]["copies"] == []
    assert out["data"]["dll"]["sha256"] is None


def test_a_bak_copy_is_not_a_dll_and_does_not_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugins = _plugins(
        tmp_path,
        {"VamMcpBridge.dll": b"this branch", "VamMcpBridge.dll.bak": b"the backup"},
    )
    monkeypatch.setattr(imp, "PLUGINS_DIR", plugins)
    code, out = _run(monkeypatch, tmp_path / "ev", ["--port", str(_free_port()), "--no-launch"])
    assert [c["sha256"] for c in out["data"]["dll"]["copies"]] == [_sha(b"this branch")]
    assert "nothing dialled" in out["invalid"]["reason"]


def test_expect_dll_that_differs_is_cannot_grade_with_both_hashes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        imp, "PLUGINS_DIR", _plugins(tmp_path, {"VamMcpBridge.dll": b"an older bridge"})
    )
    expected = tmp_path / "dev.dll"
    expected.write_bytes(b"this branch's bridge")
    argv = ["--port", str(_free_port()), "--no-launch", "--expect-dll", str(expected)]
    code, out = _run(monkeypatch, tmp_path / "ev", argv)
    assert code == 2
    reason = out["invalid"]["reason"]
    assert "CANNOT-GRADE" in reason
    assert _sha(b"an older bridge") in reason
    assert _sha(b"this branch's bridge") in reason
    assert out["checks"] == []
    assert out["data"]["dll"]["matches"] is False


def test_expect_dll_that_matches_runs_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        imp, "PLUGINS_DIR", _plugins(tmp_path, {"VamMcpBridge.dll": b"this branch's bridge"})
    )
    expected = tmp_path / "dev.dll"
    expected.write_bytes(b"this branch's bridge")
    argv = ["--port", str(_free_port()), "--no-launch", "--expect-dll", str(expected)]
    code, out = _run(monkeypatch, tmp_path / "ev", argv)
    dll = out["data"]["dll"]
    assert dll["matches"] is True
    assert dll["expected"] == {"path": str(expected), "sha256": _sha(b"this branch's bridge")}
    # It went on to listen: the CANNOT-GRADE is the ordinary "nothing dialled", not the DLL.
    assert "nothing dialled" in out["invalid"]["reason"]


def test_expect_dll_when_neither_dll_can_be_read_is_cannot_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Two unreadable files "match" only as two Nones: that proves nothing about the build.
    monkeypatch.setattr(imp, "sha256_of", lambda _path: None)
    argv = ["--port", str(_free_port()), "--no-launch", "--expect-dll", str(tmp_path / "gone.dll")]
    code, out = _run(monkeypatch, tmp_path / "ev", argv)
    assert code == 2
    assert out["data"]["dll"]["matches"] is False
    assert "installed bridge" in out["invalid"]["reason"]


# --- the evidence: a new dated file per run, and only the plugin's own lines (final review I1) --


def test_each_run_writes_a_new_file_named_by_its_utc_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(imp, "utc_stamp", lambda: "2026-12-16T120000Z")
    ev = tmp_path / "ev"
    _run(monkeypatch, ev, ["--port", str(_free_port()), "--no-launch"])
    assert [p.name for p in ev.glob("*.json")] == ["p1-33-impostor-hub-2026-12-16T120000Z.json"]


def test_an_existing_evidence_file_is_never_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(imp, "utc_stamp", lambda: "2026-12-16T120000Z")
    ev = tmp_path / "ev"
    ev.mkdir()
    kept = ev / "p1-33-impostor-hub-2026-12-16T120000Z.json"
    kept.write_text('{"kept": true}', encoding="utf-8")
    july = ev / "p1-33-impostor-hub-2026-07-28.json"
    july.write_text('{"july": true}', encoding="utf-8")
    code, out = _run(monkeypatch, ev, ["--port", str(_free_port()), "--no-launch"])
    assert kept.read_text(encoding="utf-8") == '{"kept": true}'
    assert july.read_text(encoding="utf-8") == '{"july": true}'
    assert out["data"]["run"]["port"] > 0  # the run's own record went to a third file


def test_plugin_lines_keeps_only_the_plugins_own_lines() -> None:
    text = (
        CONNECTED_LINE
        + FOREIGN_LINE
        + "[Info   :OtherPlugin] echo [vam-mcp] connected\n"  # ours only by quotation
        + "Some Unity line naming Someone.PrivateLook.3.var\n"
        + UPDATE_ONLY_LINE
    )
    kept = imp.plugin_lines(text)
    assert "PrivateLook" not in kept
    assert "OtherPlugin" not in kept
    assert kept.splitlines() == [
        "[vam-mcp] connected",
        UPDATE_ONLY_LINE.strip(),
    ]


def test_the_variant_logs_hold_only_the_plugins_own_lines() -> None:
    logs = imp.logs_by_variant([FOREIGN_LINE + CONNECTED_LINE + VAGUE_LINE, FOREIGN_LINE])
    assert logs is not None
    assert all("PrivateLook" not in text for text in logs.values())
    assert logs[SKIP] == "[vam-mcp] connected\n" + VAGUE_LINE


def test_sanitize_record_reduces_every_log_detail_to_the_plugins_lines() -> None:
    record = {
        "checks": [
            {"check": "c", "passed": True, "detail": {"log": FOREIGN_LINE + CONNECTED_LINE}}
        ],
        "data": {"run": {"port": 8770}},
    }
    clean = imp.sanitize_record(record)
    assert "PrivateLook" not in json.dumps(clean)
    assert clean["checks"][0]["detail"]["log"] == "[vam-mcp] connected\n"
    assert clean["data"]["run"] == {"port": 8770}


def test_no_foreign_log_line_reaches_the_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A whole run against a plugin played here: every dial-in appends a foreign line naming a
    package, next to the plugin's own lines. The evidence file must hold none of it."""
    monkeypatch.setattr(imp, "read_bridge_info", lambda _dir: type("I", (), {"token": TOKEN})())
    monkeypatch.setattr(imp, "running_vams", lambda: [])
    monkeypatch.setattr(imp, "DROP_TIMEOUT_SEC", 0.2)
    monkeypatch.setattr(imp, "SURVIVE_SEC", 0.2)
    monkeypatch.setattr(imp, "OVERALL_TIMEOUT_SEC", 30.0)
    log = tmp_path / "vam.log"
    log.write_text(FOREIGN_LINE, encoding="utf-8", newline="\n")
    port = _free_port()
    ev = tmp_path / "ev"

    async def plugin() -> None:
        for _ in range(len(imp.VARIANTS)):
            for _attempt in range(100):
                try:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    break
                except OSError:
                    await asyncio.sleep(0.05)
            hello = Frame(type=FrameType.HANDSHAKE, payload={"protocol": "1", "nonce": NONCE})
            writer.write(encode_frame(hello))
            await writer.drain()
            with open(log, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(CONNECTED_LINE + FOREIGN_LINE + VAGUE_LINE)
            while await reader.read(65536):
                pass
            writer.close()

    async def both() -> None:
        run = asyncio.create_task(
            imp.main(["--port", str(port), "--no-launch", "--log", str(log)], evidence_dir=ev)
        )
        await plugin()
        await run

    asyncio.run(both())
    written = list(ev.glob("*.json"))
    assert len(written) == 1
    text = written[0].read_text(encoding="utf-8")
    assert "PrivateLook" not in text
    assert "OtherPlugin" not in text
    assert "[vam-mcp] connected" in text  # the plugin's own lines do reach it
    out = json.loads(text)
    assert out["data"]["log"]["connectedLines"][SKIP] == 1


def test_a_port_something_already_listens_on_is_never_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = int(taken.getsockname()[1])
        code, out = _run(monkeypatch, tmp_path, ["--port", str(port), "--no-launch"])
    assert code == 2
    assert "already" in out["invalid"]["reason"]
    assert out["checks"] == []
