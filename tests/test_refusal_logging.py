# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-030: what the hub's LOG says when it refuses VaM, and how often it says it.

THE INCIDENT (2026-11-16). A freshly launched VaM was refused by the shared hub ("proof
verification failed") every 30 seconds for 50 minutes. The hub logged every refusal -- 100
identical WARNING lines -- and none of them said WHICH token VaM had presented. The cause (a test
fixture had put an older hub's token back into `claude_mcp/bridge_info.json` 85 ms after this hub
wrote its own) took two days and two PRs to find, while the hub had everything needed to name it on
the first refusal: the proof, its own token, and the two files the plugin reads.

So the hub now (a) names the token source the plugin's proof matches, and (b) logs a refusal once
per cause, repeats it at most every ten minutes with a count, and says when VaM gets through again.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from vam_mcp.auth import (
    BridgeInfo,
    HandshakeVerifier,
    generate_nonce,
    prove_token,
    write_bridge_info,
)
from vam_mcp.link_diagnosis import (
    LinkCause,
    RefusalLog,
    RefusalRecord,
    diagnose_link,
    explain_refused_proof,
)
from vam_mcp.paths import hub_store_dir

# --- the throttle ---------------------------------------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_FIRST_refusal_of_a_cause_is_logged() -> None:
    log = RefusalLog(repeat_s=600.0, clock=FakeClock())

    assert log.record("proof verification failed", "1") == 0


def test_a_repeat_inside_the_window_is_NOT_logged() -> None:
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("proof verification failed", "1")

    clock.now += 30.0  # the plugin's retry interval

    assert log.record("proof verification failed", "1") is None


def test_a_repeat_after_the_window_is_logged_with_the_number_it_left_out() -> None:
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("proof verification failed", "1")
    for _ in range(19):  # 19 more dial-ins, 30 s apart: 570 s, all inside the window
        clock.now += 30.0
        assert log.record("proof verification failed", "1") is None

    clock.now += 31.0  # 601 s after the logged line

    # 19 left out, plus this one: the count since the last line, so the line can say it plainly.
    assert log.record("proof verification failed", "1") == 20


def test_a_repeat_EXACTLY_at_the_window_is_logged() -> None:
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("proof verification failed", "1")

    clock.now += 600.0

    assert log.record("proof verification failed", "1") == 1


def test_a_lone_repeat_after_the_window_is_a_REPEAT_not_a_new_cause() -> None:
    # Review M3: dial-ins more than ten minutes apart left nothing out, yet the same cause must not
    # read as news. 0 means "never logged"; a repeat is at least 1.
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("proof verification failed", "1")
    clock.now += 900.0

    assert log.record("proof verification failed", "1") == 1


def test_INTERLEAVED_causes_are_each_throttled_and_counted() -> None:
    # Review M2: tracking only the last logged cause let A,B,A,B log every line, and lost A's count
    # when B came between. Two installs dialling with different tokens do exactly this.
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    results = []
    for cause in ("A", "B", "A", "B", "A", "B"):
        results.append(log.record(cause, "1"))
        clock.now += 30.0
    assert results == [0, 0, None, None, None, None]

    clock.now += 600.0
    assert log.record("A", "1") == 3  # two left out, plus this one
    assert log.record("B", "1") == 3


def test_the_causes_kept_are_BOUNDED() -> None:
    # A hostile local dialer controls part of a reason ("malformed handshake frame: ...").
    log = RefusalLog(repeat_s=600.0, clock=FakeClock())
    for i in range(1000):
        log.record(f"malformed handshake frame: {i}", "")

    assert len(log._causes) <= 64


def test_a_DIFFERENT_cause_is_logged_at_once() -> None:
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("proof verification failed", "1")
    clock.now += 30.0

    assert log.record("protocol mismatch", "0") == 0


def test_a_different_DETAIL_counts_as_a_different_cause() -> None:
    # The same reason with a new explanation (say, the carrier changed again) is news.
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("proof verification failed", "1", "VaM proved the token in A")
    clock.now += 30.0

    assert log.record("proof verification failed", "1", "VaM proved the token in B") == 0


def test_a_success_reports_how_many_were_refused_and_starts_a_new_episode() -> None:
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    for _ in range(3):
        log.record("proof verification failed", "1")
        clock.now += 30.0

    assert log.clear() == 3
    assert log.last is None
    assert log.clear() == 0  # nothing refused since
    # A new episode logs its first refusal again, however soon it comes.
    assert log.record("proof verification failed", "1") == 0


def test_the_record_keeps_the_detail_for_vam_health() -> None:
    log = RefusalLog(repeat_s=600.0, clock=FakeClock())
    log.record("proof verification failed", "1", "the detail")

    assert log.last == RefusalRecord("proof verification failed", "1", "the detail")


# --- naming the token the plugin presented -------------------------------------------------------


def _install(tmp_path: Path, *, cfg_token: str | None) -> Path:
    root = tmp_path / "VaM"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("x", encoding="utf-8")
    (root / "BepInEx" / "config").mkdir(parents=True)
    if cfg_token is not None:
        (root / "BepInEx" / "config" / "vam.mcp.bridge.cfg").write_text(
            f"[bridge]\ntoken = {cfg_token}\n", encoding="utf-8"
        )
    return root


def _carrier(root: Path, token: str, pid: int | None = 4242) -> Path:
    info = BridgeInfo(host="127.0.0.1", port=8760, token=token, protocol="2", pid=pid)
    return write_bridge_info(hub_store_dir(root), info)


def _proof_with(token: str) -> dict[str, object]:
    nonce, ts = generate_nonce(), f"{time.time():.3f}"
    return {
        "protocol": "2",
        "role": "vam",
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(token, f"{nonce}.{ts}"),
    }


def test_a_proof_made_with_the_CARRIERS_stale_token_names_the_carrier(tmp_path: Path) -> None:
    # The 2026-11-16 case: the carrier held an older hub's token, and VaM presented it.
    root = _install(tmp_path, cfg_token="cfg-token")
    carrier = _carrier(root, "older-hubs-token")

    detail = explain_refused_proof(
        _proof_with("older-hubs-token"), hub_token="this-hubs-token", vam_root=root
    )

    # Says the proof MATCHED the carrier, not merely that the carrier holds a foreign token.
    assert detail.startswith(f"VaM proved the token in {carrier}"), detail
    assert "not this hub's" in detail
    assert "4242" in detail  # the pid the file names, so a reader can tell whose it is
    assert "Restart this hub" in detail  # what to do, chosen for THIS cause
    assert "vam.mcp.bridge.cfg" not in detail  # the config is not part of this story


def test_a_carrier_and_config_holding_the_SAME_token_names_both(tmp_path: Path) -> None:
    # Review M7: the proof then matches either file, so claiming one would be a guess.
    root = _install(tmp_path, cfg_token="older-hubs-token")
    carrier = _carrier(root, "older-hubs-token")

    detail = explain_refused_proof(
        _proof_with("older-hubs-token"), hub_token="this-hubs-token", vam_root=root
    )

    assert str(carrier) in detail and "vam.mcp.bridge.cfg" in detail, detail


def test_a_proof_made_with_the_CONFIG_token_names_the_config(tmp_path: Path) -> None:
    root = _install(tmp_path, cfg_token="cfg-token")
    carrier = _carrier(root, "this-hubs-token")

    detail = explain_refused_proof(
        _proof_with("cfg-token"), hub_token="this-hubs-token", vam_root=root
    )

    assert detail.startswith("VaM proved the token in its BepInEx config"), detail
    assert "vam.mcp.bridge.cfg" in detail
    assert str(carrier) in detail and "holds this hub's token" in detail
    assert "although" not in detail  # review round 3: it read awkwardly for a foreign carrier
    assert "did not read it" in detail
    # Review M5: every way that happens, not only an old plugin.
    assert "another install" in detail
    assert "before the file was written" in detail
    assert "same VaM MCP checkout" in detail
    assert "Then restart this hub" not in detail  # the carrier already holds this hub's token


def test_a_config_proof_with_NO_carrier_says_the_carrier_is_missing(tmp_path: Path) -> None:
    root = _install(tmp_path, cfg_token="cfg-token")

    detail = explain_refused_proof(
        _proof_with("cfg-token"), hub_token="this-hubs-token", vam_root=root
    )

    assert detail.startswith("VaM proved the token in its BepInEx config"), detail
    assert "does not exist" in detail
    assert "did not read it" not in detail  # there was nothing to read
    assert "VAM_MCP_VAM_ROOT" in detail  # a hub that knows the install writes the file


def test_a_proof_matching_NOTHING_says_so(tmp_path: Path) -> None:
    root = _install(tmp_path, cfg_token="cfg-token")
    _carrier(root, "this-hubs-token")

    detail = explain_refused_proof(
        _proof_with("a-token-nobody-has"), hub_token="this-hubs-token", vam_root=root
    )

    assert "matches no token" in detail
    assert "another install" in detail


@pytest.mark.parametrize(
    "payload",
    [
        {"protocol": "2", "role": "vam"},  # no proof at all
        {"protocol": "2", "role": "vam", "nonce": 1, "ts": "2", "proof": "x"},  # mistyped
    ],
)
def test_a_payload_without_a_usable_proof_explains_nothing(
    tmp_path: Path, payload: Mapping[str, object]
) -> None:
    root = _install(tmp_path, cfg_token="cfg-token")

    assert explain_refused_proof(payload, hub_token="t", vam_root=root) == ""


def test_a_proof_that_IS_this_hubs_explains_nothing(tmp_path: Path) -> None:
    # A protocol or role refusal carries a perfectly good proof; the token is not the story.
    root = _install(tmp_path, cfg_token="cfg-token")

    assert explain_refused_proof(_proof_with("t"), hub_token="t", vam_root=root) == ""


def test_with_NO_known_install_there_is_nothing_to_compare(tmp_path: Path) -> None:
    assert explain_refused_proof(_proof_with("x"), hub_token="t", vam_root=None) == ""


def test_the_explanation_never_contains_a_token(tmp_path: Path) -> None:
    root = _install(tmp_path, cfg_token="cfg-SECRET-token")
    _carrier(root, "carrier-SECRET-token")

    for proof_token in ("cfg-SECRET-token", "carrier-SECRET-token", "other-SECRET"):
        detail = explain_refused_proof(
            _proof_with(proof_token), hub_token="hub-SECRET-token", vam_root=root
        )
        assert "SECRET" not in detail, detail


def test_vam_health_carries_the_detail(tmp_path: Path) -> None:
    diagnosis = diagnose_link(
        connected=False,
        vam_root=None,
        last_refusal=RefusalRecord(
            "proof verification failed", "2", "VaM proved the token in X, which is not this hub's"
        ),
        hub_protocol="2",
    )

    assert diagnosis.cause is LinkCause.REFUSED_HANDSHAKE
    assert "VaM proved the token in X" in diagnosis.action
    # Review M6: the detail carries its own advice; the generic restart advice could contradict it
    # (restarting the hub does not help a plugin that ignores the carrier). And no nested parens.
    assert "re-issues one" not in diagnosis.action
    assert "(VaM proved" not in diagnosis.action


def test_vam_health_WITHOUT_a_detail_keeps_the_generic_advice() -> None:
    diagnosis = diagnose_link(
        connected=False,
        vam_root=None,
        last_refusal=RefusalRecord("proof verification failed", "2"),
        hub_protocol="2",
    )

    assert "re-issues one" in diagnosis.action


# --- the wiring, through the real server ---------------------------------------------------------


async def _dial(port: int, payload: Mapping[str, object]) -> None:
    from vam_mcp.wire import Frame, FrameType, encode_frame

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=dict(payload))))
    await writer.drain()
    await asyncio.wait_for(reader.read(1), 2.0)  # the hub hangs up (refused) or acks (accepted)
    writer.close()


async def test_the_server_logs_a_repeated_refusal_ONCE_and_then_the_recovery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    token = "the-hubs-token"
    entered = asyncio.Event()

    async def handler(_client: object) -> None:
        entered.set()

    seen: list[Mapping[str, object]] = []
    threads: list[int] = []

    def explain(payload: Mapping[str, object]) -> str:
        seen.append(payload)
        threads.append(threading.get_ident())
        return "VaM proved the token in X"

    REFUSALS.clear()
    caplog.set_level(logging.INFO, logger="vam_mcp.net")
    server = await serve_vam(
        handler,
        port=0,
        verifier=HandshakeVerifier(token, "2"),
        protocol="2",
        explain_refusal=explain,
    )
    try:
        port = server.sockets[0].getsockname()[1]
        for _ in range(3):
            await _dial(port, _proof_with("a-stale-token"))
        await _dial(port, _proof_with(token))
        await asyncio.wait_for(entered.wait(), 2.0)
    finally:
        REFUSALS.clear()
        server.close()
        await server.wait_closed()

    refusals = [r.getMessage() for r in caplog.records if "rejecting VaM" in r.getMessage()]
    assert len(refusals) == 1, refusals
    assert "proof verification failed" in refusals[0]
    assert "VaM proved the token in X" in refusals[0]
    assert "protocol 2" in refusals[0]
    assert len(seen) == 3  # the explanation is asked for each refusal, so a change is noticed
    # Review M8: the explainer sees the proof fields only -- never a legacy plaintext `token`.
    assert all(set(p) <= {"proof", "nonce", "ts"} for p in seen), seen
    # Review M1: file reads and install detection stay OFF the loop that serves every session.
    assert threading.get_ident() not in threads
    recovered = [r.getMessage() for r in caplog.records if "authenticated after" in r.getMessage()]
    assert recovered and "3 refused" in recovered[0], recovered


async def test_an_explainer_that_RAISES_never_breaks_the_refusal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    async def handler(_client: object) -> None:  # pragma: no cover - must never be entered
        raise AssertionError("refused dial-in reached the handler")

    def explain(_payload: Mapping[str, object]) -> str:
        raise OSError("disk on fire")

    REFUSALS.clear()
    caplog.set_level(logging.INFO, logger="vam_mcp.net")
    server = await serve_vam(
        handler, port=0, verifier=HandshakeVerifier("t", "2"), protocol="2", explain_refusal=explain
    )
    try:
        port = server.sockets[0].getsockname()[1]
        await _dial(port, _proof_with("wrong"))
        assert REFUSALS.last is not None
        assert REFUSALS.last.reason == "proof verification failed"
    finally:
        REFUSALS.clear()
        server.close()
        await server.wait_closed()

    assert any("rejecting VaM" in r.getMessage() for r in caplog.records)


async def test_a_NON_ASCII_proof_is_refused_and_recorded_not_a_crash() -> None:
    # Review (pre-existing): hmac.compare_digest raises TypeError on a non-ASCII str, which escaped
    # the accept path as an unhandled exception -- no refusal recorded, the connection left open.
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    async def handler(_client: object) -> None:  # pragma: no cover - must never be entered
        raise AssertionError("refused dial-in reached the handler")

    REFUSALS.clear()
    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier("t", "2"), protocol="2")
    try:
        port = server.sockets[0].getsockname()[1]
        payload = dict(_proof_with("t"))
        payload["proof"] = "é" * 64
        await _dial(port, payload)
        assert REFUSALS.last is not None
        assert REFUSALS.last.reason == "proof verification failed"
    finally:
        REFUSALS.clear()
        server.close()
        await server.wait_closed()


def test_verify_proof_is_False_for_a_non_ASCII_proof() -> None:
    from vam_mcp.auth import verify_proof

    assert verify_proof("t", "n.1", "é" * 64) is False


def test_a_repeat_after_the_window_is_logged_as_STILL_refusing_with_the_count(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review M4: the second log line had no test at all.
    from vam_mcp import net

    clock = FakeClock()
    monkeypatch.setattr(net, "REFUSALS", RefusalLog(repeat_s=600.0, clock=clock))
    caplog.set_level(logging.INFO, logger="vam_mcp.net")
    exc = net.HandshakeRejected("proof verification failed", peer_protocol="2")
    net._note_refusal(exc, "the detail", "2")
    for _ in range(19):
        clock.now += 30.0
        net._note_refusal(exc, "the detail", "2")
    clock.now += 31.0
    net._note_refusal(exc, "the detail", "2")

    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 2, lines
    assert lines[0].startswith("rejecting VaM dial-in: proof verification failed")
    assert lines[1].startswith("still rejecting VaM dial-ins: proof verification failed")
    assert "20 refused since the last line, this one included" in lines[1]
    assert "the detail" in lines[1]


def test_each_window_counts_from_its_OWN_last_line() -> None:
    clock = FakeClock()
    log = RefusalLog(repeat_s=600.0, clock=clock)
    log.record("A", "1")
    for _ in range(3):
        clock.now += 30.0
        log.record("A", "1")
    clock.now += 600.0
    assert log.record("A", "1") == 4
    for _ in range(5):
        clock.now += 30.0
        log.record("A", "1")
    clock.now += 600.0

    assert log.record("A", "1") == 6  # five left out since the last line, plus this one


def test_a_lone_repeat_after_the_window_is_logged_as_STILL_refusing(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import net

    clock = FakeClock()
    monkeypatch.setattr(net, "REFUSALS", RefusalLog(repeat_s=600.0, clock=clock))
    caplog.set_level(logging.INFO, logger="vam_mcp.net")
    exc = net.HandshakeRejected("proof verification failed", peer_protocol="2")
    net._note_refusal(exc, "", "2")
    clock.now += 900.0
    net._note_refusal(exc, "", "2")

    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 2, lines
    assert lines[1].startswith("still rejecting VaM dial-ins"), lines[1]
    assert "1 refused since the last line, this one included" in lines[1]


@pytest.mark.parametrize("field", ["nonce", "ts"])
async def test_a_NON_ASCII_challenge_is_refused_and_recorded_not_a_crash(field: str) -> None:
    # Review round 2: a lone surrogate survives the JSON frame and made prove_token raise
    # UnicodeEncodeError -- the same accept-path crash as a non-ASCII proof, by another field.
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    async def handler(_client: object) -> None:  # pragma: no cover - must never be entered
        raise AssertionError("refused dial-in reached the handler")

    REFUSALS.clear()
    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier("t", "2"), protocol="2")
    try:
        port = server.sockets[0].getsockname()[1]
        payload = dict(_proof_with("t"))
        payload[field] = "\ud800"
        await _dial(port, payload)
        assert REFUSALS.last is not None
        assert REFUSALS.last.reason == "proof verification failed"
    finally:
        REFUSALS.clear()
        server.close()
        await server.wait_closed()


def test_a_refusal_recorded_AFTER_a_success_it_predates_is_dropped() -> None:
    # Review round 2: the explainer runs in a thread, so a refused dial-in can finish recording
    # after a later dial-in authenticated and cleared the log. That stale refusal would then make
    # vam_health say "VaM was refused" about a link that came up.
    log = RefusalLog(repeat_s=600.0, clock=FakeClock())
    generation = log.generation
    log.clear()  # an authenticated dial-in, while the refused one was being explained

    assert log.record("proof verification failed", "2", generation=generation) is None
    assert log.last is None
    assert log.clear() == 0
    # The current generation still records.
    assert log.record("proof verification failed", "2", generation=log.generation) == 0


def test_a_config_proof_beside_a_FOREIGN_carrier_says_the_plugin_ignored_it(tmp_path: Path) -> None:
    # Review round 2: the plugin reads the carrier first, so proving the config token while a
    # carrier exists means it did not read the carrier; a hub restart alone does not fix that.
    root = _install(tmp_path, cfg_token="cfg-token")
    _carrier(root, "older-hubs-token")

    detail = explain_refused_proof(
        _proof_with("cfg-token"), hub_token="this-hubs-token", vam_root=root
    )

    assert detail.startswith("VaM proved the token in its BepInEx config"), detail
    assert "did not read it" in detail
    assert "same VaM MCP checkout" in detail
    assert "VAM_MCP_VAM_ROOT" not in detail
    assert "Then restart this hub" in detail  # the carrier also holds the wrong token


async def test_the_server_drops_a_refusal_a_SUCCESS_overtook_while_it_was_explained(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    async def handler(_client: object) -> None:  # pragma: no cover - must never be entered
        raise AssertionError("refused dial-in reached the handler")

    def explain(_payload: Mapping[str, object]) -> str:
        REFUSALS.clear()  # stands in for a dial-in that authenticated meanwhile
        return "VaM proved the token in X"

    REFUSALS.clear()
    caplog.set_level(logging.DEBUG, logger="vam_mcp.net")
    server = await serve_vam(
        handler, port=0, verifier=HandshakeVerifier("t", "2"), protocol="2", explain_refusal=explain
    )
    try:
        port = server.sockets[0].getsockname()[1]
        await _dial(port, _proof_with("wrong"))
        assert REFUSALS.last is None, "a refusal outlived the success that overtook it"
        # Review round 3: dropped, but not without a trace.
        dropped = [r for r in caplog.records if "overtaken" in r.getMessage()]
        assert dropped and dropped[0].levelno == logging.DEBUG, dropped
    finally:
        REFUSALS.clear()
        server.close()
        await server.wait_closed()
