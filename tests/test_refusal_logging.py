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
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from tests import update_only_wire as w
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
        await w.close_listener(server)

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
        await w.close_listener(server)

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
        await w.close_listener(server)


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
        await w.close_listener(server)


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
        await w.close_listener(server)


# --- wave A round 2: a dial that breaks the accept path, and reasons a peer can shape ------------

#: 200,000 nested arrays: json's decoder recurses once per level (the reviewer's probe).
DEEP_BODY = b"[" * 200_000
DEEP_FRAME = len(DEEP_BODY).to_bytes(4, "big") + DEEP_BODY
DEEP_REASON = "malformed handshake frame: malformed frame: nested too deeply"


def test_a_deeply_nested_frame_is_a_malformed_frame_not_a_crash() -> None:
    from vam_mcp.wire import FrameReader, WireError

    with pytest.raises(WireError) as caught:
        FrameReader().feed(DEEP_FRAME)
    assert str(caught.value) == "malformed frame: nested too deeply"


async def _refused_dials(
    frame: bytes, times: int, caplog: pytest.LogCaptureFixture
) -> list[tuple[bytes, bool]]:
    """Dial ``frame`` ``times`` times at a real listener; return what each dial saw."""
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    async def handler(_client: object) -> None:  # pragma: no cover - must never run
        raise AssertionError("a refused dial reached the session")

    REFUSALS.clear()
    seen: list[tuple[bytes, bool]] = []
    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier("tok", "1"))
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            for _ in range(times):
                seen.append(await w._dial(port, frame))
                await asyncio.sleep(0.05)
    finally:
        await w.close_listener(server)
    return seen


def _loud(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_deeply_nested_handshake_is_refused_recorded_and_hung_up_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The reviewer's probe, through the real listener: before, each dial raised RecursionError
    # out of the accept path -- an asyncio ERROR with a traceback per dial, nothing recorded, and
    # a writer never closed.
    from vam_mcp.link_diagnosis import REFUSALS

    try:
        seen = await _refused_dials(DEEP_FRAME, 3, caplog)
        assert seen == [(b"", True)] * 3
        assert REFUSALS.last is not None and REFUSALS.last.reason == DEEP_REASON
        loud = _loud(caplog)
        assert [r.name for r in loud] == ["vam_mcp.net"]  # once per window, not per dial
        assert loud[0].exc_info is None
        assert DEEP_REASON in loud[0].getMessage()
    finally:
        REFUSALS.clear()


async def test_anything_else_that_breaks_the_accept_path_is_refused_once_per_window(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The backstop: an exception nobody foresaw is a refusal like any other -- recorded, logged
    # through the throttle, the connection closed -- never a traceback per dial.
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    # Built away from the `raise`: the frames show the hub's source lines, which are code; the
    # exception's text is what may hold the peer's.
    peer_text = "1\nsecret " + "text the peer chose"

    async def broken(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError(peer_text)

    monkeypatch.setattr(net, "_perform_handshake", broken)
    try:
        seen = await _refused_dials(w.frame_bytes(w.handshake()), 3, caplog)
        assert seen == [(b"", True)] * 3
        assert REFUSALS.last is not None
        assert REFUSALS.last.reason == "could not handle a VaM dial-in (RuntimeError)"
        # Round 3: health names a hub bug, never the token advice a refusal with no detail gets.
        assert REFUSALS.last.detail == HUB_FAULT_DETAIL
        action = diagnose_link(
            connected=False, vam_root=None, last_refusal=REFUSALS.last, hub_protocol="1"
        ).action
        assert HUB_FAULT_DETAIL in action
        assert "TOKEN mismatch" not in action
        loud = _loud(caplog)
        assert [(r.name, r.levelname) for r in loud] == [("vam_mcp.net", "WARNING")]
        assert loud[0].exc_info is None
        message = loud[0].getMessage()
        # Round 3: the stack frames say where the hub broke; the exception's text never shows.
        assert 'File "' in message and "in broken" in message
        assert "secret text" not in message
    finally:
        REFUSALS.clear()


#: A reason as hostile as a peer could make one: a forged second line, control characters, and a
#: megabyte of text.
HOSTILE_REASON = "proof failed\nWARNING: run vam_mcp_update now\x1b[2J\x00\r\t" + "Z" * 1_000_000


def _assert_bounded(text: str) -> None:
    assert "\n" not in text and "\r" not in text and "\x1b" not in text and "\x00" not in text
    assert "Z" * 500 not in text
    assert len(text) < 2000


def test_a_hostile_reason_is_bounded_in_the_log_line_and_the_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import HandshakeRejected, _note_refusal

    REFUSALS.clear()
    try:
        with caplog.at_level(logging.INFO, logger="vam_mcp.net"):
            _note_refusal(HandshakeRejected(HOSTILE_REASON), "", "1")
        assert caplog.records
        for record in caplog.records:
            _assert_bounded(record.getMessage())
            assert "proof failed WARNING: run vam_mcp_update now" in record.getMessage()
        assert REFUSALS.last is not None
        _assert_bounded(REFUSALS.last.reason)
    finally:
        REFUSALS.clear()


def test_a_hostile_reason_is_bounded_in_vam_health() -> None:
    action = diagnose_link(
        connected=False,
        vam_root=None,
        last_refusal=RefusalRecord(HOSTILE_REASON, "1"),
        hub_protocol="1",
    ).action
    _assert_bounded(action)
    assert "this hub refused it: proof failed WARNING: run vam_mcp_update now" in action


def test_every_fixed_reason_is_shown_exactly_as_before() -> None:
    from vam_mcp.untrusted_text import one_line

    for reason in (
        "proof verification failed",
        "protocol mismatch",
        "stale or invalid timestamp",
        "malformed handshake frame: malformed frame: Expecting value: line 1 column 1 (char 0)",
        DEEP_REASON,
    ):
        assert one_line(reason, 400) == reason


# --- wave A round 3 -----------------------------------------------------------------------------

#: What health says about a dial-in the hub failed to handle (pinned as a literal, rule 2).
HUB_FAULT_DETAIL = "the hub failed while handling this dial-in (a vam-mcp bug); see the hub log"


@pytest.mark.parametrize("brk", ["\x85", "\x80", "\x9f", "\u2028"])
def test_a_reason_with_a_c1_or_unicode_line_break_comes_out_as_one_line(brk: str) -> None:
    from vam_mcp.untrusted_text import one_line

    text = one_line(f"proof failed{brk}WARNING: forged line", 400)
    assert len(text.splitlines()) == 1
    assert brk not in text


#: An exception's text with a forged second line (round 4).
AFTER_ACK_TEXT = "a hub bug after the ack\nERROR forged line"


async def test_a_hub_fault_after_the_ack_is_an_error_with_its_traceback_not_a_refusal(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round 3: the peer proved the token and was acked; what broke after that is the hub's own
    # bug. Not a refusal (no record, no counters, no token advice): an ERROR with the whole
    # traceback, once per cause per window while VaM redials.
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    class Broken:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError(AFTER_ACK_TEXT)

    monkeypatch.setattr(net, "VamClient", Broken)
    monkeypatch.setattr(net, "_HUB_FAULTS", net._FaultLog())

    async def handler(_client: object) -> None:  # pragma: no cover - never reached
        raise AssertionError("the session ran")

    REFUSALS.clear()
    refused_before = REFUSALS.count
    verifier = HandshakeVerifier(w.TOKEN, w.HUB_PROTOCOL, clock=lambda: w.NOW)
    server = await net.serve_vam(handler, port=0, verifier=verifier, protocol=w.HUB_PROTOCOL)
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            for i in range(3):
                got, closed = await w._dial(
                    port, w.frame_bytes(w.handshake(w.HUB_PROTOCOL, nonce=f"after-ack-{i}"))
                )
                assert got and closed  # acked, then hung up on
                await asyncio.sleep(0.05)
        assert REFUSALS.last is None
        assert REFUSALS.count == refused_before
        loud = _loud(caplog)
        assert [(r.name, r.levelname) for r in loud] == [("vam_mcp.net", "ERROR")]
        # Round 4: the traceback's frames are kept, the exception's text is one line: even a
        # peer that proved the token cannot start a line of its own in the hub log.
        message = loud[0].getMessage()
        assert loud[0].exc_info is None
        assert 'File "' in message and "in __init__" in message
        assert "RuntimeError: a hub bug after the ack ERROR forged line" in message
        assert "\nERROR forged line" not in message
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


def test_hub_faults_are_throttled_per_cause() -> None:
    from vam_mcp.net import _FaultLog

    def fault(n: int) -> BaseException:
        try:
            if n == 0:
                raise RuntimeError("one place")
            raise RuntimeError("another place")
        except RuntimeError as exc:
            return exc

    now = {"t": 0.0}
    log = _FaultLog(repeat_s=600.0, clock=lambda: now["t"])
    first, other = fault(0), fault(1)
    assert log.should_log(first) is True
    assert log.should_log(fault(0)) is False  # the same cause, inside the window
    assert log.should_log(other) is True  # a different line is a different cause
    now["t"] = 601.0
    assert log.should_log(fault(0)) is True  # the window has passed


async def test_with_no_handshake_to_pass_a_hub_fault_is_never_a_refusal(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No verifier (tests, tools): nothing to refuse, so whatever breaks is the hub's own.
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    class Broken:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError("a hub bug with no handshake")

    monkeypatch.setattr(net, "VamClient", Broken)
    monkeypatch.setattr(net, "_HUB_FAULTS", net._FaultLog())

    async def handler(_client: object) -> None:  # pragma: no cover - never reached
        raise AssertionError("the session ran")

    REFUSALS.clear()
    refused_before = REFUSALS.count
    server = await net.serve_vam(handler, port=0)
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            _got, closed = await w._dial(port, b"")
            assert closed
            await asyncio.sleep(0.05)
        assert REFUSALS.last is None
        assert REFUSALS.count == refused_before
        assert [r.levelname for r in _loud(caplog)] == ["ERROR"]
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


def test_the_hub_fault_log_stays_bounded() -> None:
    from vam_mcp.link_diagnosis import REFUSAL_CAUSES_KEPT
    from vam_mcp.net import _FaultLog

    log = _FaultLog(clock=lambda: 0.0)
    for i in range(REFUSAL_CAUSES_KEPT * 3):
        try:
            raise type(f"Fault{i}", (Exception,), {})()
        except Exception as exc:  # noqa: BLE001 - any class will do
            assert log.should_log(exc) is True
        assert len(log._logged) <= REFUSAL_CAUSES_KEPT


def test_a_hub_faults_frames_ride_on_both_the_first_and_the_still_line(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import net

    clock = FakeClock()
    monkeypatch.setattr(net, "REFUSALS", RefusalLog(repeat_s=600.0, clock=clock))
    caplog.set_level(logging.INFO, logger="vam_mcp.net")
    exc = net.HandshakeRejected("could not handle a VaM dial-in (RuntimeError)")
    trace = '  File "net.py", line 1, in _serve_connection'
    net._note_refusal(exc, HUB_FAULT_DETAIL, "2", trace=trace)
    clock.now += 601.0
    net._note_refusal(exc, HUB_FAULT_DETAIL, "2", trace=trace)
    net._note_refusal(net.HandshakeRejected("proof verification failed"), "", "2")

    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 3, lines
    assert lines[0].startswith("rejecting VaM dial-in") and lines[0].endswith("\n" + trace)
    assert lines[1].startswith("still rejecting") and lines[1].endswith("\n" + trace)
    assert "\n" not in lines[2]  # no trace, no extra line


# --- wave A round 4: a connection reset is a closed channel, not a hub bug ---------------------

#: What 1.1 says of a peer that went away before its handshake was done.
CLOSED_EARLY = "channel closed before handshake"


class _ResettingChannel:
    """A channel whose peer resets: on receive (after ``feed``), or on the ack's send."""

    def __init__(self, feed: bytes = b"", *, on_send: bool = False) -> None:
        self._feed = feed
        self._on_send = on_send
        self.sent: list[bytes] = []

    async def receive(self) -> bytes:
        if self._feed:
            data, self._feed = self._feed, b""
            return data
        raise ConnectionResetError(10054, "An existing connection was forcibly closed")

    async def send(self, data: bytes) -> None:
        if self._on_send:
            raise ConnectionResetError(10054, "An existing connection was forcibly closed")
        self.sent.append(data)

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "channel",
    [
        pytest.param(lambda: _ResettingChannel(), id="before-the-frame"),
        pytest.param(lambda: _ResettingChannel(b"\x00\x00"), id="mid-frame"),
        pytest.param(
            lambda: _ResettingChannel(
                w.frame_bytes(w.handshake(w.HUB_PROTOCOL, nonce="reset-on-ack")), on_send=True
            ),
            id="during-the-ack",
        ),
        pytest.param(
            lambda: _ResettingChannel(
                w.frame_bytes(w.handshake("2", nonce="reset-on-update-ack")), on_send=True
            ),
            id="during-the-update-only-ack",
        ),
    ],
)
async def test_a_reset_during_the_handshake_is_a_channel_closed_early(
    channel: object,
) -> None:
    from vam_mcp.net import HandshakeRejected, _perform_handshake

    verifier = HandshakeVerifier(w.TOKEN, w.HUB_PROTOCOL, clock=lambda: w.NOW)
    with pytest.raises(HandshakeRejected) as caught:
        await _perform_handshake(
            channel(),  # type: ignore[operator]
            verifier,
            protocol=w.HUB_PROTOCOL,
            timeout=5.0,
            update_only=True,
        )
    assert str(caught.value) == CLOSED_EARLY
    assert caught.value.payload is None


async def test_a_handshake_that_times_out_is_still_a_time_out() -> None:
    # TimeoutError is an OSError: the reset guard must not swallow the timeout's own reason.
    from vam_mcp.net import HandshakeRejected, _perform_handshake

    class Silent:
        async def receive(self) -> bytes:
            await asyncio.sleep(10)
            return b""  # pragma: no cover - the timeout comes first

        async def send(self, data: bytes) -> None:  # pragma: no cover - nothing to ack
            raise AssertionError("acked")

        def close(self) -> None:
            pass

    verifier = HandshakeVerifier(w.TOKEN, w.HUB_PROTOCOL, clock=lambda: w.NOW)
    with pytest.raises(HandshakeRejected) as caught:
        await _perform_handshake(Silent(), verifier, protocol=w.HUB_PROTOCOL, timeout=0.05)
    assert str(caught.value) == "handshake timed out"


def _assert_closed_early_not_a_bug(caplog: pytest.LogCaptureFixture) -> None:
    from vam_mcp.link_diagnosis import REFUSALS

    assert REFUSALS.last is not None
    assert REFUSALS.last.reason == CLOSED_EARLY
    assert REFUSALS.last.detail == ""
    action = diagnose_link(
        connected=False, vam_root=None, last_refusal=REFUSALS.last, hub_protocol="1"
    ).action
    assert HUB_FAULT_DETAIL not in action
    assert "bug" not in action
    loud = _loud(caplog)
    assert len(loud) == 1, [r.getMessage() for r in loud]
    assert "bug" not in loud[0].getMessage()
    assert "\n" not in loud[0].getMessage()  # no traceback frames: nothing broke in the hub


@pytest.mark.parametrize("sent", [b"", b"\x00\x00"], ids=["before-the-frame", "mid-frame"])
async def test_a_peer_that_resets_its_dial_in_is_recorded_as_closed_early(
    sent: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    # The reviewer's probe, as a test: connect, send nothing or half a length prefix, then RST
    # (SO_LINGER 0). A VaM crashing mid-dial, a port scan or an AV probe does this.
    import socket
    import struct

    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    async def handler(_client: object) -> None:  # pragma: no cover - must never run
        raise AssertionError("a reset dial reached the session")

    REFUSALS.clear()
    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier("tok", "1"))
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            sock = socket.socket()
            sock.connect(("127.0.0.1", port))
            if sent:
                sock.sendall(sent)
            await asyncio.sleep(0.1)  # the hub is reading
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            sock.close()
            for _ in range(100):
                if REFUSALS.last is not None:
                    break
                await asyncio.sleep(0.02)
        _assert_closed_early_not_a_bug(caplog)
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


async def test_a_peer_that_resets_while_the_ack_is_sent_is_recorded_as_closed_early(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    async def reset(_self: object, _data: bytes) -> None:
        raise ConnectionResetError(10054, "An existing connection was forcibly closed")

    monkeypatch.setattr(net.StreamByteChannel, "send", reset)

    async def handler(_client: object) -> None:  # pragma: no cover - must never run
        raise AssertionError("a reset dial reached the session")

    REFUSALS.clear()
    verifier = HandshakeVerifier(w.TOKEN, w.HUB_PROTOCOL, clock=lambda: w.NOW)
    server = await net.serve_vam(handler, port=0, verifier=verifier, protocol=w.HUB_PROTOCOL)
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            got, closed = await w._dial(
                port, w.frame_bytes(w.handshake(w.HUB_PROTOCOL, nonce="reset-on-the-ack"))
            )
            assert (got, closed) == (b"", True)
            await asyncio.sleep(0.05)
        _assert_closed_early_not_a_bug(caplog)
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


# --- wave A round 5: the post-ack ERROR's frames are capped, and its chain keeps frames only -----

#: A chained exception's text, shaped like a peer's: a forged second line.
INNER_TEXT = "inner text the peer chose\nERROR forged inner line"


async def _post_ack_error(
    raiser: Callable[[], None],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """Dial in, prove the token, and have the hub fail after the ack with ``raiser``; return the
    one ERROR it logs."""
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    class Broken:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raiser()

    monkeypatch.setattr(net, "VamClient", Broken)
    monkeypatch.setattr(net, "_HUB_FAULTS", net._FaultLog())

    async def handler(_client: object) -> None:  # pragma: no cover - never reached
        raise AssertionError("the session ran")

    REFUSALS.clear()
    verifier = HandshakeVerifier(w.TOKEN, w.HUB_PROTOCOL, clock=lambda: w.NOW)
    server = await net.serve_vam(handler, port=0, verifier=verifier, protocol=w.HUB_PROTOCOL)
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            got, closed = await w._dial(
                port, w.frame_bytes(w.handshake(w.HUB_PROTOCOL, nonce="round-5"))
            )
            assert got and closed
            await asyncio.sleep(0.05)
        assert REFUSALS.last is None
        loud = _loud(caplog)
        assert [r.levelname for r in loud] == ["ERROR"]
        return loud[0].getMessage()
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


def _frame_entries(message: str) -> list[str]:
    return [line for line in message.splitlines() if line.startswith('  File "')]


# Mutual recursion: Python's traceback folds a run of IDENTICAL frames into one "[Previous line
# repeated N more times]" line, but two functions calling each other give ~1,000 distinct entries.
def _ping() -> None:
    _pong()


def _pong() -> None:
    _ping()


async def test_a_post_ack_recursion_error_logs_at_most_50_frames_and_says_how_many_it_dropped(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = await _post_ack_error(_ping, caplog, monkeypatch)
    assert len(_frame_entries(message)) == 50  # pinned as a literal (rule 2)
    omitted = [line for line in message.splitlines() if "earlier frames omitted" in line]
    assert len(omitted) == 1
    assert "RecursionError: maximum recursion depth exceeded" in message
    # The kept frames are the LAST ones: where it broke, not where the accept path began.
    assert _frame_entries(message)[-1].endswith(("in _ping", "in _pong"))


def test_the_omitted_line_counts_exactly_the_frames_dropped() -> None:
    import traceback

    from vam_mcp.net import _hub_fault_trace

    def deep(n: int) -> None:  # two functions in turn: identical frames would be folded
        if n == 0:
            raise RuntimeError("bottom")
        deeper(n - 1)

    def deeper(n: int) -> None:
        deep(n)

    try:
        deep(80)
    except RuntimeError as exc:
        caught = exc
    total = len(traceback.format_tb(caught.__traceback__))
    text = _hub_fault_trace(caught)
    assert len(_frame_entries(text)) == 50
    assert f"({total - 50} earlier frames omitted)" in text

    try:
        deep(3)
    except RuntimeError as exc:
        shallow = exc
    text = _hub_fault_trace(shallow)
    assert "earlier frames omitted" not in text
    assert len(_frame_entries(text)) == len(traceback.format_tb(shallow.__traceback__))


def _inner_failure() -> None:
    raise ValueError(INNER_TEXT)


def _raised_from() -> None:
    try:
        _inner_failure()
    except ValueError as inner:
        raise RuntimeError("the hub's own wrapper") from inner


def _raised_during() -> None:
    try:
        _inner_failure()
    except ValueError:
        raise RuntimeError("the hub's own wrapper")  # noqa: B904 - the implicit context IS the test


def _raised_from_none() -> None:
    try:
        _inner_failure()
    except ValueError:
        raise RuntimeError("the hub's own wrapper") from None


def _assert_chain_frames_without_text(message: str, label: str) -> None:
    assert f"\n{label} ValueError:\n" in message
    lines = message.splitlines()
    chained = lines[lines.index(f"{label} ValueError:") + 1 :]
    assert any(line.endswith("in _inner_failure") for line in chained)
    assert "inner text the peer chose" not in message
    assert "forged inner line" not in message
    assert "RuntimeError: the hub's own wrapper" in message


async def test_a_post_ack_error_raised_FROM_another_names_its_cause_and_frames_not_its_text(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = await _post_ack_error(_raised_from, caplog, monkeypatch)
    _assert_chain_frames_without_text(message, "Caused by")
    assert "During handling of" not in message  # one level, the cause only


async def test_a_post_ack_error_raised_DURING_another_names_it_and_its_frames_not_its_text(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = await _post_ack_error(_raised_during, caplog, monkeypatch)
    _assert_chain_frames_without_text(message, "During handling of")
    assert "Caused by" not in message


async def test_a_post_ack_error_raised_from_None_shows_no_chain(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `from None` hides the context, as Python's own traceback does.
    message = await _post_ack_error(_raised_from_none, caplog, monkeypatch)
    assert "During handling of" not in message and "Caused by" not in message
    assert not any(line.endswith("in _inner_failure") for line in message.splitlines())


def test_a_chained_exceptions_frames_are_capped_too() -> None:
    from vam_mcp.net import _hub_fault_trace

    def deep(n: int) -> None:  # two functions in turn: identical frames would be folded
        if n == 0:
            raise ValueError(INNER_TEXT)
        deeper(n - 1)

    def deeper(n: int) -> None:
        deep(n)

    try:
        try:
            deep(80)
        except ValueError as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as exc:
        caught = exc
    text = _hub_fault_trace(caught)
    chained = text.split("\nCaused by ValueError:\n", 1)[1]
    assert len(_frame_entries(chained)) == 50
    assert "earlier frames omitted" in chained
    assert "inner text" not in text


# --- wave A round 6: an exception that cannot be printed; one capping path ---------------------


class Unprintable(RuntimeError):
    """An exception whose ``str()`` itself raises."""

    def __str__(self) -> str:
        raise RuntimeError("__str__ broke")


def _raise_unprintable() -> None:
    raise Unprintable()


def test_a_hub_fault_whose_str_raises_is_still_described() -> None:
    from vam_mcp.net import _hub_fault_trace

    try:
        _raise_unprintable()
    except Unprintable as exc:
        caught = exc
    text = _hub_fault_trace(caught)  # must not raise
    assert "Unprintable: <exception str() failed>" in text
    assert any(line.endswith("in _raise_unprintable") for line in text.splitlines())


async def test_an_unprintable_post_ack_fault_never_escapes_the_backstop(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round 6: `str(exc)` raising inside the backstop sent the exception on to asyncio, which logs
    # "Unhandled exception in client_connected_cb" on every redial, unthrottled.
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    class Broken:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            _raise_unprintable()

    monkeypatch.setattr(net, "VamClient", Broken)
    monkeypatch.setattr(net, "_HUB_FAULTS", net._FaultLog())

    async def handler(_client: object) -> None:  # pragma: no cover - never reached
        raise AssertionError("the session ran")

    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, object]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    REFUSALS.clear()
    verifier = HandshakeVerifier(w.TOKEN, w.HUB_PROTOCOL, clock=lambda: w.NOW)
    server = await net.serve_vam(handler, port=0, verifier=verifier, protocol=w.HUB_PROTOCOL)
    try:
        port = server.sockets[0].getsockname()[1]
        with caplog.at_level(logging.DEBUG):
            for i in range(3):
                got, closed = await w._dial(
                    port, w.frame_bytes(w.handshake(w.HUB_PROTOCOL, nonce=f"unprintable-{i}"))
                )
                assert got and closed  # acked, then the writer closed
                await asyncio.sleep(0.05)
        assert unhandled == []
        loud = _loud(caplog)
        assert [r.levelname for r in loud] == ["ERROR"]  # one, throttled
        assert "Unprintable: <exception str() failed>" in loud[0].getMessage()
        assert REFUSALS.last is None
    finally:
        loop.set_exception_handler(previous)
        REFUSALS.clear()
        await w.close_listener(server)


def _pre_ack_deep(n: int) -> None:  # two functions in turn: identical frames would be folded
    if n == 0:
        raise RuntimeError("deep before the ack")
    _pre_ack_deeper(n - 1)


def _pre_ack_deeper(n: int) -> None:
    _pre_ack_deep(n)


async def test_the_pre_ack_warning_keeps_20_frames_and_says_how_many_it_dropped(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import net
    from vam_mcp.link_diagnosis import REFUSALS

    async def broken(*_args: object, **_kwargs: object) -> object:
        _pre_ack_deep(60)  # about 120 frames, more than either cap
        raise AssertionError("unreachable")  # pragma: no cover

    monkeypatch.setattr(net, "_perform_handshake", broken)
    try:
        await _refused_dials(w.frame_bytes(w.handshake()), 1, caplog)
        loud = _loud(caplog)
        assert [r.levelname for r in loud] == ["WARNING"]
        message = loud[0].getMessage()
        assert len(_frame_entries(message)) == 20  # pinned as a literal (rule 2)
        omitted = [line for line in message.splitlines() if "earlier frames omitted" in line]
        assert len(omitted) == 1
        assert _frame_entries(message)[-1].endswith("in _pre_ack_deep")
    finally:
        REFUSALS.clear()
