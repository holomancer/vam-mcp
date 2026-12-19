# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A hub that REFUSED a connection must not report that it is waiting for one.

Without the refusal, `vam_health` would say `waiting_for_vam` ("Start VaM") about a VaM that is
running, dialling every 30 seconds, and being REFUSED BY THIS HUB, which is the one participant that
knows for certain. The user would go looking for a missing plugin.

THE RULE THIS PINS: an OBSERVATION beats an INFERENCE. The causes below it are deduced from files on
disk -- is BepInEx there, do the two tokens match -- and those deductions can be wrong in ways a
refusal cannot: the hub either rejected a handshake or it did not. So a recorded refusal outranks
the whole filesystem ladder, the token comparison included: the token on disk is not always the one
the plugin presented.
"""

from __future__ import annotations

from pathlib import Path

from tests import update_only_wire as w
from vam_mcp.link_diagnosis import LinkCause, RefusalRecord, diagnose_link


def _installed(tmp_path: Path) -> Path:
    """A COMPLETE, correct-looking install: every filesystem check passes, so the only thing left
    to explain a down link is what was observed."""
    root = tmp_path / "VaM"
    (root / "BepInEx" / "core").mkdir(parents=True)
    (root / "BepInEx" / "core" / "BepInEx.dll").write_text("x", encoding="utf-8")
    (root / "BepInEx" / "plugins").mkdir(parents=True)
    (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").write_text("x", encoding="utf-8")
    (root / "BepInEx" / "config").mkdir(parents=True)
    (root / "BepInEx" / "config" / "vam.mcp.bridge.cfg").write_text(
        "[bridge]\ntoken = shared-token\n", encoding="utf-8"
    )
    (root / "VaM.exe").write_text("x", encoding="utf-8")
    (root / "VaM_Data").mkdir()
    return root


def test_a_refused_dial_in_is_reported_as_a_refusal_not_as_waiting(tmp_path: Path) -> None:
    root = _installed(tmp_path)

    diagnosis = diagnose_link(
        connected=False,
        vam_root=root,
        hub_token="shared-token",
        last_refusal=RefusalRecord(
            reason="no valid credential (proof required)", peer_protocol="1"
        ),
    )

    assert diagnosis.cause is LinkCause.REFUSED_HANDSHAKE
    # Without a refusal recorded this same install diagnoses as "waiting for VaM", which would send
    # the user to fix the wrong thing.
    assert diagnose_link(connected=False, vam_root=root, hub_token="shared-token").cause is (
        LinkCause.WAITING_FOR_VAM
    )


def test_the_action_carries_the_REASON_the_hub_itself_gave(tmp_path: Path) -> None:
    # The hub knows WHY it refused. "Refused" without the reason would name a state and leave the
    # diagnosis to the reader.
    diagnosis = diagnose_link(
        connected=False,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="token mismatch", peer_protocol="1"),
    )

    assert "token mismatch" in diagnosis.action


def test_a_PROTOCOL_difference_is_named_with_BOTH_versions(tmp_path: Path) -> None:
    # Printing both numbers lets the person reading the message check for a version skew, instead
    # of having to test the theory.
    diagnosis = diagnose_link(
        connected=False,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="protocol mismatch", peer_protocol="0"),
        hub_protocol="1",
    )

    assert "0" in diagnosis.action and "1" in diagnosis.action


def test_a_refusal_OUTRANKS_the_token_comparison_it_could_contradict(tmp_path: Path) -> None:
    # The token check compares what is on disk now, and a file can change after the plugin read it.
    # An inference that can be wrong must not outrank an observation that cannot: the hub either
    # refused this connection or it did not.
    root = _installed(tmp_path)

    diagnosis = diagnose_link(
        connected=False,
        vam_root=root,
        hub_token="a-different-token",  # would infer TOKEN_MISMATCH on its own
        last_refusal=RefusalRecord(reason="protocol mismatch", peer_protocol="0"),
    )

    assert diagnosis.cause is LinkCause.REFUSED_HANDSHAKE


async def test_the_SERVER_actually_records_what_it_refuses() -> None:
    """THE WIRING, which is the half that goes untested.

    Every test above hands `diagnose_link` a record. None of them proves the hub ever MAKES one, and
    if a refusal were only logged, the hub would know and the caller would be told the opposite. So
    this drives a real rejection through the real server.
    """
    import asyncio
    import time

    from vam_mcp.auth import HandshakeVerifier, generate_nonce, generate_token, prove_token
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam
    from vam_mcp.wire import Frame, FrameType, encode_frame

    REFUSALS.clear()

    async def handler(_client: object) -> None:  # pragma: no cover - must never be entered
        raise AssertionError("an unauthenticated dial-in must not reach the handler")

    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(generate_token(), "1"))
    try:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        nonce, ts = generate_nonce(), str(time.time())
        payload = {  # a well-formed handshake proving a token the hub never provisioned
            "protocol": "1",
            "role": "vam",
            "nonce": nonce,
            "ts": ts,
            "proof": prove_token(generate_token(), f"{nonce}.{ts}"),
        }
        writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=payload)))
        await writer.drain()
        await asyncio.wait_for(reader.read(1), 2.0)  # wait for the hub to hang up
        writer.close()

        assert REFUSALS.last is not None, "the hub refused a dial-in and did not record it"
        assert REFUSALS.last.peer_protocol == "1"
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


def test_a_refusal_with_NO_protocol_claim_does_not_allege_version_skew(tmp_path: Path) -> None:
    # An ABSENT claim is not a mismatch. "Different builds" would be the expensive wrong answer
    # here: it asks for another plugin DLL where a hub restart may do.
    diagnosis = diagnose_link(
        connected=False,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="handshake timed out", peer_protocol=""),
        hub_protocol="1",
    )

    assert "different builds" not in diagnosis.action
    assert "TOKEN mismatch" in diagnosis.action


async def test_a_SUCCESSFUL_handshake_clears_the_record() -> None:
    # A refusal that outlived its cause would explain the next dropped link with a problem that is
    # over. Drives the REAL server, because the clearing happens in the accept path.
    import asyncio
    import time

    from vam_mcp.auth import HandshakeVerifier, generate_nonce, generate_token, prove_token
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam
    from vam_mcp.wire import Frame, FrameType, encode_frame

    token = generate_token()
    entered = asyncio.Event()

    async def handler(_client: object) -> None:
        entered.set()

    REFUSALS.record("an earlier refusal", "1")
    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(token, "1"))
    try:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        nonce, ts = generate_nonce(), str(time.time())
        writer.write(
            encode_frame(
                Frame(
                    type=FrameType.HANDSHAKE,
                    payload={
                        "protocol": "1",
                        "role": "vam",
                        "nonce": nonce,
                        "ts": ts,
                        "proof": prove_token(token, f"{nonce}.{ts}"),  # the RIGHT token
                    },
                )
            )
        )
        await writer.drain()
        await asyncio.wait_for(entered.wait(), 2.0)

        assert REFUSALS.last is None, "a stale refusal survived a successful connect"
        writer.close()
    finally:
        REFUSALS.clear()
        await w.close_listener(server)


def test_the_HUB_ITSELF_reports_the_refusal_not_just_the_pure_function() -> None:
    """THE WIRING. A test that calls `diagnose_link` directly doesn't prove that the hub consults
    its refusal log, so this goes through the same `_diagnose` the health tool calls."""
    from vam_mcp.app import _diagnose
    from vam_mcp.link_diagnosis import REFUSALS

    REFUSALS.clear()
    try:
        REFUSALS.record("no valid credential (proof required)", "1")

        diagnosis = _diagnose(connected=False, env={})

        assert diagnosis.cause is LinkCause.REFUSED_HANDSHAKE
        assert "no valid credential" in diagnosis.action
    finally:
        REFUSALS.clear()


def test_a_CONNECTED_link_ignores_a_stale_refusal(tmp_path: Path) -> None:
    # A refusal from before a successful connect explains nothing about a link that is up.
    diagnosis = diagnose_link(
        connected=True,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="token mismatch", peer_protocol="1"),
    )

    assert diagnosis.cause is LinkCause.CONNECTED


def test_the_HUB_ITSELF_reports_an_update_only_link() -> None:
    # A VaM that proved the token on another protocol: health names the mismatch through the same
    # record and `_diagnose`.
    from vam_mcp.app import _diagnose
    from vam_mcp.link_diagnosis import REFUSALS

    REFUSALS.clear()
    try:
        REFUSALS.record("update-only link", "2", update_only=True)
        diagnosis = _diagnose(connected=False, env={})
        assert diagnosis.cause is LinkCause.UPDATE_ONLY
        assert diagnosis.action.startswith(
            "VaM's plugin speaks protocol 2; this hub speaks 1; VaM can still take updates"
        )
        live = REFUSALS.last
        assert live is not None
        # While the link is live it wins over a later refusal, as an attached VaM does; once its
        # session ends, the refusal is the newer observation, and health names it.
        REFUSALS.record("proof verification failed", "1")
        assert _diagnose(connected=False, env={}).cause is LinkCause.UPDATE_ONLY
        REFUSALS.end_update_only(live)
        assert _diagnose(connected=False, env={}).cause is LinkCause.REFUSED_HANDSHAKE
    finally:
        REFUSALS.clear()


async def test_a_SUCCESSFUL_handshake_clears_an_update_only_record() -> None:
    # Once a VaM on the hub's own protocol links, the mismatch is over.
    import asyncio
    import time

    from vam_mcp.auth import HandshakeVerifier, generate_nonce, generate_token, prove_token
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam
    from vam_mcp.wire import Frame, FrameType, encode_frame

    token = generate_token()
    entered = asyncio.Event()

    async def handler(_client: object) -> None:
        entered.set()

    REFUSALS.clear()
    REFUSALS.record("update-only link", "2", update_only=True)
    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(token, "1"))
    try:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        nonce, ts = generate_nonce(), str(time.time())
        payload = {
            "protocol": "1",
            "role": "vam",
            "nonce": nonce,
            "ts": ts,
            "proof": prove_token(token, f"{nonce}.{ts}"),
        }
        writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=payload)))
        await writer.drain()
        await asyncio.wait_for(entered.wait(), 2.0)
        assert REFUSALS.last is None
        writer.close()
    finally:
        REFUSALS.clear()
        await w.close_listener(server)
