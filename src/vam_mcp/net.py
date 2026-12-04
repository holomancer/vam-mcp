# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The concrete loopback socket layer for the VaM link (P1-05, final slice).

D-017: **VaM dials out** to the hub (a Mono-2.0/.NET-3.5 plugin has no ``ClientWebSocket``), so the
hub *listens* and VaM connects in. A dropped link therefore reconnects by VaM re-dialling: the
accept server fires the handler again with a fresh :class:`~vam_mcp.client.VamClient`. There is no
client-side reconnect loop here — the hub keeps the listener up and re-accepts.

``StreamByteChannel`` adapts an asyncio ``StreamReader``/``StreamWriter`` pair to the
:class:`~vam_mcp.client.ByteChannel` the dispatcher drives; the dispatcher's ``FrameReader`` owns
all length-frame reassembly, so ``receive`` just hands raw chunks up (``b""`` on EOF).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Awaitable, Callable, Mapping

from vam_mcp.auth import WIRE_PROTOCOL, HandshakeVerifier, build_hub_ack
from vam_mcp.client import ByteChannel, VamClient
from vam_mcp.errors import OpClass
from vam_mcp.link_diagnosis import REFUSAL_LOG_REPEAT_S, REFUSALS
from vam_mcp.wire import Frame, FrameReader, FrameType, WireError, encode_frame

logger = logging.getLogger(__name__)

_CHUNK = 65536
#: How long to wait for the plugin's first-frame handshake before dropping the connection.
DEFAULT_HANDSHAKE_TIMEOUT = 10.0

VamHandler = Callable[[VamClient], Awaitable[None]]

#: G-030: turns a refused handshake into a sentence about WHICH token it proved (see
#: `link_diagnosis.explain_refused_proof`); "" when there is nothing to say.
RefusalExplainer = Callable[[Mapping[str, object]], str]

#: What a refused handshake keeps for the explainer: the proof and its challenge, nothing else.
_PROOF_FIELDS = ("proof", "nonce", "ts")

#: How long `close_vam_server` waits for hung-up connections to finish before giving up on them.
SHUTDOWN_GRACE_S = 5.0

# The connections each `serve_vam` listener has accepted and not yet finished, so shutdown can hang
# them up. Weak: a server that is dropped takes its entry with it.
_OPEN_CONNECTIONS: weakref.WeakKeyDictionary[asyncio.Server, set[asyncio.StreamWriter]] = (
    weakref.WeakKeyDictionary()
)


class HandshakeRejected(RuntimeError):
    """The plugin's first-frame handshake was absent, malformed, or failed auth -> drop the link.

    Carries the protocol version the peer CLAIMED, when it claimed one, so the refusal can be
    reported with both numbers instead of leaving "is this version skew?" as a theory to test.
    """

    def __init__(
        self,
        message: str,
        peer_protocol: str = "",
        payload: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.peer_protocol = peer_protocol
        #: The handshake the VERIFIER refused, so the hub can say which token it proved (G-030).
        #: None for a refusal before there was one (timeout, closed, malformed, wrong frame).
        self.payload = payload


class StreamByteChannel:
    """A :class:`~vam_mcp.client.ByteChannel` over an asyncio stream pair."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer

    async def send(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def receive(self) -> bytes:
        return await self._reader.read(_CHUNK)  # b"" at EOF

    def close(self) -> None:
        if not self._writer.is_closing():
            self._writer.close()


class _ReplayChannel:
    """Wraps a channel, replaying pre-read bytes (the post-handshake tail) before delegating.

    The accept-loop handshake reader may pull bytes past the handshake frame off the socket; this
    hands them to the session's own reader without loss, and without the ``VamClient`` needing to
    know a handshake ever happened.
    """

    def __init__(self, inner: ByteChannel, prebuffer: bytes) -> None:
        self._inner = inner
        self._pre = prebuffer

    async def send(self, data: bytes) -> None:
        await self._inner.send(data)

    async def receive(self) -> bytes:
        if self._pre:
            data, self._pre = self._pre, b""
            return data
        return await self._inner.receive()

    def close(self) -> None:
        self._inner.close()


async def _perform_handshake(
    channel: ByteChannel, verifier: HandshakeVerifier, *, protocol: str, timeout: float
) -> bytes:
    """Read + verify the plugin's FIRST frame (D-017 pin (c)); send the mutual ack; return leftover.

    The hub acts on NOTHING until this completes: an absent/malformed/non-handshake first frame or a
    failed auth raises :class:`HandshakeRejected` and the caller drops the link before any dispatch.
    On success the hub replies with a HANDSHAKE ack proving token knowledge over the plugin's nonce
    (mutual auth), and any bytes already read past the handshake frame are returned for replay.
    """
    reader = FrameReader()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    frames: list[Frame] = []
    while not frames:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise HandshakeRejected("handshake timed out")
        try:
            data = await asyncio.wait_for(channel.receive(), remaining)
        except TimeoutError as exc:
            raise HandshakeRejected("handshake timed out") from exc
        if not data:
            raise HandshakeRejected("channel closed before handshake")
        try:
            frames = reader.feed(data)
        except WireError as exc:
            raise HandshakeRejected(f"malformed handshake frame: {exc}") from exc

    first, extras = frames[0], frames[1:]
    if first.type is not FrameType.HANDSHAKE:
        raise HandshakeRejected(f"first frame was {first.type.value}, not a handshake")
    result = verifier.verify(first.payload)
    if not result.ok:
        claimed = first.payload.get("protocol")
        raise HandshakeRejected(
            result.reason or "handshake rejected",
            peer_protocol=claimed if isinstance(claimed, str) else "",
            # The proof fields only: a hostile peer can put a plaintext `token` in the frame, and
            # it must not ride along on an exception a future log line could print (D6).
            payload={k: first.payload[k] for k in _PROOF_FIELDS if k in first.payload},
        )

    # Prove the hub knows the token over the plugin's nonce (mutual). An accepted frame always has
    # one: the proof is the only credential (D6). Refused, never acked, should a verifier say so.
    client_nonce = first.payload.get("nonce")
    if not isinstance(client_nonce, str):
        raise HandshakeRejected("no valid credential (proof required)")
    ack = build_hub_ack(verifier.expected_token, client_nonce, protocol=protocol)
    await channel.send(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=ack)))
    return b"".join(encode_frame(f) for f in extras) + reader.pending_bytes()


def _explain(explainer: RefusalExplainer | None, payload: Mapping[str, object] | None) -> str:
    """Ask the explainer about a refused handshake. Never raises: a diagnosis that fails must not
    turn a refusal into a crashed accept path."""
    if explainer is None or payload is None:
        return ""
    try:
        return explainer(payload)
    except Exception:  # noqa: BLE001 - the refusal itself must still be recorded and logged
        logger.exception("could not explain a refused VaM handshake")
        return ""


def _note_refusal(
    exc: HandshakeRejected, detail: str, protocol: str, generation: int | None = None
) -> None:
    """Record a refusal, and log it unless it repeats one logged less than the window ago (G-030:
    the plugin redials every 30 s, and one WARNING per dial buried the one that mattered).
    `generation` is REFUSALS' when the refusal began: see `RefusalLog.record`."""
    reason = str(exc)
    if generation is not None and generation != REFUSALS.generation:
        # A dial-in authenticated while this one was being explained: it no longer describes the
        # link. Dropped, with a trace for whoever is debugging two dialers at once.
        logger.debug("not recording a VaM refusal overtaken by a success: %s", reason)
        return
    since = REFUSALS.record(reason, exc.peer_protocol, detail, generation=generation)
    if since is None:
        return
    claimed = exc.peer_protocol or "none"
    # G-038c: the explanation is a sentence with its own full stop, and both lines below punctuate
    # after it ("retry.. While", "retry.; 3 refused"). One stop goes; the words never do.
    explained = f" -- {detail.removesuffix('.')}" if detail else ""
    if since == 0:
        logger.warning(
            "rejecting VaM dial-in: %s (VaM claimed protocol %s; this hub speaks %s)%s. While it "
            "repeats, this is logged again at most every %d min.",
            reason,
            claimed,
            protocol,
            explained,
            int(REFUSAL_LOG_REPEAT_S // 60),
        )
    else:
        logger.warning(
            "still rejecting VaM dial-ins: %s (VaM claimed protocol %s; this hub speaks %s)%s; "
            "%d refused since the last line, this one included",
            reason,
            claimed,
            protocol,
            explained,
            since,
        )


async def serve_vam(
    handler: VamHandler,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    tiers: dict[OpClass, float] | None = None,
    idle_timeout: float | None = None,
    verifier: HandshakeVerifier | None = None,
    protocol: str = WIRE_PROTOCOL,
    handshake_timeout: float = DEFAULT_HANDSHAKE_TIMEOUT,
    explain_refusal: RefusalExplainer | None = None,
) -> asyncio.Server:
    """Listen for VaM's outbound dial; run ``handler`` with a fresh ``VamClient`` per connection.

    Loopback-only by default (D-005: 127.0.0.1). ``port=0`` binds an ephemeral port (read it back
    off the returned server's ``sockets``). Each accepted connection is a (re)connect: ``handler``
    owns the session for its lifetime; the client is always closed on return. Returns the started
    ``asyncio`` server — the caller controls its lifetime (close it + ``wait_closed``).

    Note: ``Server.close`` + ``wait_closed`` stops the *listener* but does not cancel in-flight
    connection handlers (standard asyncio), so a graceful drain needs handler-side cooperation —
    tracked for the P1-06 hub supervisor along with the event-queue bound (a stalled ``events``
    consumer buffers unboundedly here).

    When ``verifier`` is given (P1-07), the plugin's FIRST frame must be a valid handshake before
    the session starts: a failed/absent handshake drops the link and ``handler`` is never entered
    (an unauthenticated dial-in reaches no dispatch). Without a ``verifier`` the accept path is
    unchanged (the transport-only tests and the pre-auth dev window).

    ``explain_refusal`` (G-030) is asked about each handshake the verifier refuses; what it says
    goes into the log line and the refusal record. A refusal is logged once per cause, then at most
    every `REFUSAL_LOG_REPEAT_S` with a count, and the first authenticated dial-in after refusals
    says how many there were.
    """

    open_writers: set[asyncio.StreamWriter] = set()

    async def _on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        open_writers.add(writer)
        try:
            await _serve_connection(reader, writer)
        finally:
            open_writers.discard(writer)

    async def _serve_connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        channel: ByteChannel = StreamByteChannel(reader, writer)
        if verifier is not None:
            try:
                leftover = await _perform_handshake(
                    channel, verifier, protocol=protocol, timeout=handshake_timeout
                )
            except HandshakeRejected as exc:
                # RECORD IT. Logging alone is what produced the reported failure: the hub told its
                # log it had refused this connection and told the CALLER it was "waiting for VaM",
                # sending them to start a game that was already running and dialling every 30s.
                # In a worker thread: the explainer reads files and may detect the install, and
                # this loop serves every attached session.
                generation = REFUSALS.generation
                detail = ""
                if explain_refusal is not None and exc.payload:
                    detail = await asyncio.to_thread(_explain, explain_refusal, exc.payload)
                _note_refusal(exc, detail, protocol, generation)
                channel.close()
                return
            # AUTHENTICATED. Anything we refused earlier described a problem that is now over, and
            # a refusal that outlives its cause is the same lie in the other direction.
            refused = REFUSALS.clear()
            if refused:
                logger.info("VaM authenticated after %d refused dial-in(s)", refused)
            if leftover:
                channel = _ReplayChannel(channel, leftover)
        client = VamClient(channel, tiers=tiers, idle_timeout=idle_timeout)
        client.start()
        try:
            await handler(client)
        except Exception:
            # Contain a per-connection handler crash to this session; never let it surface as a
            # loud loop-level "unhandled exception in callback" that other connections don't cause.
            logger.exception("VaM connection handler failed")
        finally:
            await client.aclose()

    server = await asyncio.start_server(_on_connect, host, port)
    _OPEN_CONNECTIONS[server] = open_writers
    return server


async def close_vam_server(server: asyncio.Server, *, grace: float = SHUTDOWN_GRACE_S) -> None:
    """Stop listening, HANG UP every live VaM connection, and wait (bounded) for them to finish.

    `server.close()` alone stops only the listener. Since Python 3.12, `wait_closed()` then waits
    for every open connection -- and the VaM link never closes on its own, because the plugin
    holds it for as long as VaM runs. Found live 2026-11-13: an idle hub logged "shutting down"
    and stayed alive holding VaM's link, so VaM never dialled the hub that replaced it. Hanging up
    is also right for VaM: its plugin redials, and reaches whichever hub is current.

    Never raises and never hangs past ``grace``: a shutdown that can wedge is the bug this fixes.
    """
    server.close()
    open_writers = _OPEN_CONNECTIONS.get(server, set())
    for writer in list(open_writers):
        with contextlib.suppress(Exception):
            writer.close()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(server.wait_closed(), timeout=grace)
    # close() is a request: a transport with unflushed data to a stuck peer finishes writing first,
    # possibly never. Whatever outlived the grace is cut now.
    for writer in list(open_writers):
        with contextlib.suppress(Exception):
            writer.transport.abort()
