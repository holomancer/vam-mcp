"""The concrete loopback socket layer: a real VaM dial-in over 127.0.0.1 (P1-05 final slice)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from vam_mcp.auth import (
    HandshakeVerifier,
    generate_nonce,
    generate_token,
    prove_token,
    verify_proof,
)
from vam_mcp.client import VamClient
from vam_mcp.net import serve_vam
from vam_mcp.transport import VamResponse, VamUnavailable
from vam_mcp.wire import Frame, FrameReader, FrameType, encode_frame


async def _recv_frame(reader: asyncio.StreamReader) -> Frame:
    """Read exactly one length-framed frame off a stream (the VaM side of the wire)."""
    fr = FrameReader()
    while True:
        chunk = await reader.read(4096)
        if not chunk:
            raise EOFError("stream closed before a full frame")
        frames = fr.feed(chunk)
        if frames:
            return frames[0]


class _Plugin:
    """The VaM side of the wire with a PERSISTENT frame reader (batched frames are not dropped)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._fr = FrameReader()
        self._q: list[Frame] = []

    async def recv(self) -> Frame:
        while not self._q:
            chunk = await self._reader.read(4096)
            if not chunk:
                raise EOFError("stream closed")
            self._q.extend(self._fr.feed(chunk))
        return self._q.pop(0)

    async def send(self, frame: Frame) -> None:
        self._writer.write(encode_frame(frame))
        await self._writer.drain()

    def close(self) -> None:
        self._writer.close()


def _handshake_frame(
    token: str, *, protocol: str = "1", role: str = "vam", nonce: str | None = None
) -> tuple[Frame, str]:
    nonce = nonce or generate_nonce()
    ts = str(time.time())
    payload = {
        "protocol": protocol,
        "role": role,
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(token, f"{nonce}.{ts}"),
    }
    return Frame(type=FrameType.HANDSHAKE, payload=payload), nonce


async def _port_of(server: asyncio.Server) -> int:
    return int(server.sockets[0].getsockname()[1])


async def test_socket_round_trip() -> None:
    result: dict[str, VamResponse] = {}
    done = asyncio.Event()

    async def handler(client: VamClient) -> None:
        result["resp"] = await client.call("vam_core_get_param", {"name": "x"}, timeout=2.0)
        done.set()

    server = await serve_vam(handler, port=0)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        req = await _recv_frame(reader)  # the hub-side handler sends its REQUEST
        assert req.type is FrameType.REQUEST
        assert req.payload == {"tool": "vam_core_get_param", "arguments": {"name": "x"}}
        writer.write(
            encode_frame(
                Frame(type=FrameType.RESPONSE, id=req.id, payload={"ok": True, "content": 42})
            )
        )
        await writer.drain()
        await asyncio.wait_for(done.wait(), 2.0)
        assert result["resp"].content == 42
        writer.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_socket_eof_fails_the_pending_call() -> None:
    outcome: dict[str, Any] = {}
    done = asyncio.Event()

    async def handler(client: VamClient) -> None:
        try:
            await client.call("vam_core_x", {}, timeout=2.0)
        except VamUnavailable as exc:
            outcome["err"] = exc
        finally:
            done.set()

    server = await serve_vam(handler, port=0)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        await _recv_frame(reader)  # let the request go out, then VaM vanishes without answering
        writer.close()
        await writer.wait_closed()
        await asyncio.wait_for(done.wait(), 2.0)
        assert isinstance(outcome["err"], VamUnavailable)
    finally:
        server.close()
        await server.wait_closed()


async def test_socket_idle_timeout_kills_a_silent_link() -> None:
    outcome: dict[str, Any] = {}
    done = asyncio.Event()

    async def handler(client: VamClient) -> None:
        try:
            await client.call("vam_core_x", {}, timeout=5.0)
        except VamUnavailable as exc:
            outcome["err"] = exc
        finally:
            done.set()

    server = await serve_vam(handler, port=0, idle_timeout=0.1)
    try:
        # VaM dials in but never sends a heartbeat or a response -> the link is declared dead.
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        await _recv_frame(reader)
        await asyncio.wait_for(done.wait(), 2.0)
        assert isinstance(outcome["err"], VamUnavailable)
        writer.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_heartbeat_sustains_a_slow_link() -> None:
    # The central D-017 contract: any frame (incl. HEARTBEAT) resets the idle window, so a steady
    # heartbeat keeps a link alive across multiple idle periods until the real response lands.
    result: dict[str, Any] = {}
    done = asyncio.Event()

    async def handler(client: VamClient) -> None:
        result["resp"] = await client.call("vam_core_slow", {}, timeout=5.0)
        done.set()

    server = await serve_vam(handler, port=0, idle_timeout=0.5)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        req = await _recv_frame(reader)
        for _ in range(3):  # beat every 0.2s across ~0.6s total (> one 0.5s window) -> proves reset
            writer.write(encode_frame(Frame(type=FrameType.HEARTBEAT)))
            await writer.drain()
            await asyncio.sleep(0.2)
        writer.write(
            encode_frame(
                Frame(type=FrameType.RESPONSE, id=req.id, payload={"ok": True, "content": "alive"})
            )
        )
        await writer.drain()
        await asyncio.wait_for(done.wait(), 3.0)
        assert result["resp"].content == "alive"  # link never declared dead
        writer.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_reconnect_reaccepts_a_fresh_client() -> None:
    connections: list[int] = []
    ready = asyncio.Event()

    async def handler(_client: VamClient) -> None:
        connections.append(1)
        if len(connections) >= 2:
            ready.set()

    server = await serve_vam(handler, port=0)
    try:
        port = await _port_of(server)
        for _ in range(2):  # VaM dials, drops, re-dials -> two independent sessions
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            await writer.wait_closed()
        await asyncio.wait_for(ready.wait(), 2.0)
        assert len(connections) == 2
    finally:
        server.close()
        await server.wait_closed()


# --- P1-07 accept-loop handshake gate -------------------------------------------------------------


async def test_handshake_gate_accepts_a_valid_dial_in_and_proves_the_hub() -> None:
    token = generate_token()
    result: dict[str, VamResponse] = {}
    done = asyncio.Event()

    async def handler(client: VamClient) -> None:
        result["resp"] = await client.call("vam_core_get_param", {"name": "x"}, timeout=2.0)
        done.set()

    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(token, "1"))
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        plugin = _Plugin(reader, writer)
        frame, nonce = _handshake_frame(token)
        await plugin.send(frame)
        ack = await asyncio.wait_for(plugin.recv(), 2.0)
        assert ack.type is FrameType.HANDSHAKE and ack.payload["role"] == "hub"
        assert verify_proof(token, nonce, ack.payload["proof"])  # mutual: hub proved over our nonce
        req = await asyncio.wait_for(plugin.recv(), 2.0)  # session now runs
        assert req.type is FrameType.REQUEST
        await plugin.send(
            Frame(type=FrameType.RESPONSE, id=req.id, payload={"ok": True, "content": 42})
        )
        await asyncio.wait_for(done.wait(), 2.0)
        assert result["resp"].content == 42
        plugin.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_handshake_gate_rejects_a_wrong_token_before_any_dispatch() -> None:
    entered = {"v": False}

    async def handler(_client: VamClient) -> None:
        entered["v"] = True

    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(generate_token(), "1"))
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        plugin = _Plugin(reader, writer)
        frame, _ = _handshake_frame(generate_token())  # a token the hub never provisioned
        await plugin.send(frame)
        with pytest.raises(EOFError):  # hub drops the link, no ack
            await asyncio.wait_for(plugin.recv(), 2.0)
        assert entered["v"] is False  # handler never entered -> reached no dispatch
    finally:
        server.close()
        await server.wait_closed()


async def test_handshake_gate_rejects_a_non_handshake_first_frame() -> None:
    entered = {"v": False}

    async def handler(_client: VamClient) -> None:
        entered["v"] = True

    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(generate_token(), "1"))
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        plugin = _Plugin(reader, writer)
        await plugin.send(Frame(type=FrameType.HEARTBEAT))  # skips the mandatory handshake
        with pytest.raises(EOFError):
            await asyncio.wait_for(plugin.recv(), 2.0)
        assert entered["v"] is False
    finally:
        server.close()
        await server.wait_closed()


async def test_handshake_gate_rejects_a_replayed_handshake() -> None:
    token = generate_token()
    connections: list[int] = []

    async def handler(_client: VamClient) -> None:
        connections.append(1)

    server = await serve_vam(handler, port=0, verifier=HandshakeVerifier(token, "1"))
    try:
        port = await _port_of(server)
        frame, _ = _handshake_frame(token)  # capture ONE handshake, dial twice with it

        reader1, writer1 = await asyncio.open_connection("127.0.0.1", port)
        p1 = _Plugin(reader1, writer1)
        await p1.send(frame)
        first_ack = await asyncio.wait_for(p1.recv(), 2.0)
        assert first_ack.type is FrameType.HANDSHAKE  # first dial accepted

        reader2, writer2 = await asyncio.open_connection("127.0.0.1", port)
        p2 = _Plugin(reader2, writer2)
        await p2.send(frame)  # identical frame -> replayed nonce
        with pytest.raises(EOFError):
            await asyncio.wait_for(p2.recv(), 2.0)  # second rejected
        p1.close()
    finally:
        server.close()
        await server.wait_closed()


# --- 1.2 spec C (D-094): the update-only link -----------------------------------------------------


async def test_a_proven_dial_in_on_another_protocol_reaches_only_the_update_only_handler() -> None:
    token = generate_token()
    attached: list[VamClient] = []
    update_only: list[VamClient] = []
    done = asyncio.Event()

    async def handler(client: VamClient) -> None:  # pragma: no cover - must never be entered
        attached.append(client)

    async def on_update_only(client: VamClient) -> None:
        update_only.append(client)
        done.set()
        await asyncio.sleep(0.2)

    server = await serve_vam(
        handler, port=0, verifier=HandshakeVerifier(token, "1"), update_only=on_update_only
    )
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        plugin = _Plugin(reader, writer)
        frame, nonce = _handshake_frame(token, protocol="2")
        await plugin.send(frame)
        ack = await asyncio.wait_for(plugin.recv(), 2.0)
        assert ack.payload["updateOnly"] is True and ack.payload["protocol"] == "1"
        assert verify_proof(token, nonce, ack.payload["proof"])  # still mutual
        await asyncio.wait_for(done.wait(), 2.0)
        assert attached == []
        # The client it gets sends no op: it is linked for updates only.
        with pytest.raises(VamUnavailable, match="updates only"):
            await update_only[0].call("vam_core_get_param", {"name": "x"}, timeout=1.0)
        plugin.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_an_update_only_link_clears_no_refusal() -> None:
    # The link it describes is still down: the refusals before it stay counted, so the first
    # real link afterwards still says how many there were.
    from vam_mcp.link_diagnosis import REFUSALS

    token = generate_token()

    async def handler(_client: VamClient) -> None:
        pass

    async def on_update_only(_client: VamClient) -> None:
        pass

    REFUSALS.clear()
    REFUSALS.record("an earlier refusal", "1")
    generation = REFUSALS.generation
    server = await serve_vam(
        handler, port=0, verifier=HandshakeVerifier(token, "1"), update_only=on_update_only
    )
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", await _port_of(server))
        plugin = _Plugin(reader, writer)
        await plugin.send(_handshake_frame(token, protocol="2")[0])
        await asyncio.wait_for(plugin.recv(), 2.0)
        plugin.close()
        # Not cleared: the earlier refusal is still counted (Round 1: the update-only record does
        # start a new generation, so a refusal still being explained is dropped).
        assert REFUSALS.generation == generation + 1
        assert REFUSALS.last is not None and REFUSALS.last.update_only
        assert REFUSALS.clear() == 1  # the earlier refusal, and only it
    finally:
        REFUSALS.clear()
        server.close()
        await server.wait_closed()
