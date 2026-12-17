# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A hub that REFUSED a connection must not report that it is waiting for one.

THE INCIDENT (reported by a sibling session, reproduced here 2026-08-07). `vam_health` said:

    vam_connected: false
    link_cause:   "waiting_for_vam"
    link_action:  "...the hub is just waiting for VaM. Start VaM; the plugin dials on startup."

while VaM was running, dialling every 30 seconds, and being REFUSED BY THIS HUB -- which is the one
participant that knew for certain, having done the refusing. The reporter went to VaM's own log to
find out, and said that without it they would have concluded the plugin was not installed. A whole
session fell back to a different tool.

THE RULE THIS PINS: an OBSERVATION beats an INFERENCE. Every other cause is deduced from files on
disk -- is BepInEx there, do two config tokens match -- and those deductions can be wrong in ways a
refusal cannot: the hub either rejected a handshake or it did not. So a recorded refusal outranks
the whole filesystem ladder, including the token comparison, which reads the plugin's CONFIG token
while the plugin PREFERS the provisioned one in bridge_info.json and can therefore be comparing a
pair that is not in play at all.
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
    # Without a refusal recorded this same install diagnoses as "waiting for VaM" -- which is
    # exactly what was reported, and is the answer that sent the reporter to fix the wrong thing.
    assert diagnose_link(connected=False, vam_root=root, hub_token="shared-token").cause is (
        LinkCause.WAITING_FOR_VAM
    )


def test_the_action_carries_the_REASON_the_hub_itself_gave(tmp_path: Path) -> None:
    # The hub knows WHY it refused. Reporting "refused" without the reason would repeat the
    # original sin one level down: a state named, with the diagnosis left to the reader.
    diagnosis = diagnose_link(
        connected=False,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="token mismatch", peer_protocol="1"),
    )

    assert "token mismatch" in diagnosis.action


def test_a_PROTOCOL_difference_is_named_with_BOTH_versions(tmp_path: Path) -> None:
    # The sibling's own hypothesis was version skew, and it was wrong -- both halves were on
    # protocol "1" and the break was elsewhere. Printing both numbers is what makes that
    # checkable by the person reading the message instead of a theory they have to test.
    diagnosis = diagnose_link(
        connected=False,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="protocol mismatch", peer_protocol="0"),
        hub_protocol="1",
    )

    assert "0" in diagnosis.action and "1" in diagnosis.action


def test_a_refusal_OUTRANKS_the_token_comparison_it_could_contradict(tmp_path: Path) -> None:
    # The token ladder reads the plugin's CONFIG token; the plugin prefers the provisioned one in
    # bridge_info.json. So the two can differ on disk while the live handshake is perfectly fine --
    # and did, here, on 2026-08-07. An inference that can be wrong must not outrank an observation
    # that cannot: the hub either refused this connection or it did not.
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

    Every test above hands `diagnose_link` a record. None of them proves the hub ever MAKES one --
    and a refusal that is logged and not recorded is precisely the bug: the hub knew, and the caller
    was told the opposite. So this drives a real rejection through the real server.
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
    # An ABSENT claim is not a mismatch. Alleging "different builds" here would send the reader
    # straight back to the version theory that was already wrong once -- and it is the expensive
    # wrong answer, because it implies a rebuild rather than a hub restart.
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
    # A refusal that outlives its cause is the same lie pointing the other way: the hub would keep
    # explaining a link that is now up. Drives the REAL server, because the clearing happens in the
    # accept path and nowhere a unit test would otherwise look.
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
    """THE WIRING. Every test above calls `diagnose_link` directly; none proves the hub consults
    the log at all. That gap is exactly how the reported bug shipped -- so this goes through the
    same `_diagnose` the health tool calls."""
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
    # A refusal from before a successful connect explains nothing. It must not resurrect itself
    # over a link that is up -- the reporter's complaint in the other direction.
    diagnosis = diagnose_link(
        connected=True,
        vam_root=_installed(tmp_path),
        hub_token="shared-token",
        last_refusal=RefusalRecord(reason="token mismatch", peer_protocol="1"),
    )

    assert diagnosis.cause is LinkCause.CONNECTED


def test_the_HUB_ITSELF_reports_an_update_only_link() -> None:
    # 1.2 spec C (D-094): health names the mismatch through the same record and `_diagnose`.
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
        # Wave A (M3): while the link is live it wins over a later refusal, as an attached VaM
        # does; once its session ends, the refusal is the newer observation, and says so.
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
