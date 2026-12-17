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
import time
import traceback
import weakref
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import TracebackType

from vam_mcp import __version__
from vam_mcp.auth import (
    PROTOCOL_MISMATCH,
    WIRE_PROTOCOL,
    HandshakeVerifier,
    build_hub_ack,
    plain_protocol,
    shown_protocol,
)
from vam_mcp.client import ByteChannel, VamClient
from vam_mcp.errors import OpClass
from vam_mcp.link_diagnosis import (
    REFUSAL_CAUSES_KEPT,
    REFUSAL_LOG_REPEAT_S,
    REFUSAL_REASON_MAX_LEN,
    REFUSALS,
    RefusalRecord,
)
from vam_mcp.untrusted_text import one_line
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


#: 1.1's reason for a peer that went away before its handshake was done: at EOF, and since wave A
#: round 4 on a reset too (as `client.py` already treats one).
CLOSED_BEFORE_HANDSHAKE = "channel closed before handshake"


@dataclass(frozen=True)
class _Accepted:
    """A handshake the hub acked: the bytes read past it, and whether the link is update-only
    (D-094), with the plain protocol word the peer named (`auth.plain_protocol`)."""

    leftover: bytes
    update_only: bool = False
    peer_protocol: str = ""


async def _perform_handshake(
    channel: ByteChannel,
    verifier: HandshakeVerifier,
    *,
    protocol: str,
    timeout: float,
    update_only: bool = False,
) -> _Accepted:
    """Read + verify the plugin's FIRST frame (D-017 pin (c)); send the mutual ack; return leftover.

    The hub acts on NOTHING until this completes: an absent/malformed/non-handshake first frame or a
    failed auth raises :class:`HandshakeRejected` and the caller drops the link before any dispatch.
    On success the hub replies with a HANDSHAKE ack proving token knowledge over the plugin's nonce
    (mutual auth), and any bytes already read past the handshake frame are returned for replay.

    ``update_only`` (1.2 spec C, D-094): whether this listener offers the update-only link. A peer
    the verifier finds proven on another protocol then gets the update-only ack (`updateOnly`,
    `hubVersion`); without the offer it is refused exactly as 1.1 refused it.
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
        except OSError as exc:
            # A reset (VaM crashing mid-dial, a port scan) is the peer going away, as EOF is; never
            # the backstop's "a vam-mcp bug" (wave A, round 4). After TimeoutError: it is an
            # OSError too, and keeps its own reason.
            raise HandshakeRejected(CLOSED_BEFORE_HANDSHAKE) from exc
        if not data:
            raise HandshakeRejected(CLOSED_BEFORE_HANDSHAKE)
        try:
            frames = reader.feed(data)
        except WireError as exc:
            raise HandshakeRejected(f"malformed handshake frame: {exc}") from exc

    first, extras = frames[0], frames[1:]
    if first.type is not FrameType.HANDSHAKE:
        raise HandshakeRejected(f"first frame was {first.type.value}, not a handshake")
    # A listener that offers no update-only link has the verifier refuse a proven peer on another
    # protocol as 1.1 did, "protocol mismatch", before its nonce is spent.
    result = verifier.verify(first.payload, allow_update_only=update_only)
    claimed = first.payload.get("protocol")
    if not result.ok:
        raise HandshakeRejected(
            result.reason or "handshake rejected",
            # Raw here: `_note_refusal` renders it before it is kept or logged (wave A, I1).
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
    peer = plain_protocol(claimed) if result.update_only else None
    if result.update_only and peer is None:
        # The verifier opens nothing for a protocol that is not a plain word; refused anyway if it
        # ever did, so no other text a peer sent is ever named in the log or in health.
        raise HandshakeRejected(PROTOCOL_MISMATCH)
    ack = build_hub_ack(
        verifier.expected_token,
        client_nonce,
        protocol=protocol,
        update_only=result.update_only,
        hub_version=__version__ if result.update_only else None,
    )
    try:
        await channel.send(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=ack)))
    except OSError as exc:
        # Gone before it heard the ack: the handshake never completed (wave A, round 4).
        raise HandshakeRejected(CLOSED_BEFORE_HANDSHAKE) from exc
    return _Accepted(
        b"".join(encode_frame(f) for f in extras) + reader.pending_bytes(),
        update_only=result.update_only,
        peer_protocol=peer or "",
    )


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


#: What health says about a dial-in the hub itself failed to handle before its handshake was
#: accepted (wave A, round 3). Never empty: a refusal with no detail gets the TOKEN advice, which
#: would send the user chasing a token for a hub bug.
HUB_FAULT_DETAIL = "the hub failed while handling this dial-in (a vam-mcp bug); see the hub log"


class _FaultLog:
    """Hub faults on a link whose peer proved the token: each cause (the exception's class and
    where it was raised) is logged at ERROR, with its traceback, once per window. VaM redials
    every few seconds, so a line per dial would bury the hub log (wave A, round 3)."""

    def __init__(
        self,
        repeat_s: float = REFUSAL_LOG_REPEAT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repeat_s = repeat_s
        self._clock = clock
        self._logged: dict[tuple[str, str, int], float] = {}

    def should_log(self, exc: BaseException) -> bool:
        frames = traceback.extract_tb(exc.__traceback__)
        where = frames[-1] if frames else None
        cause = (
            type(exc).__name__,
            where.filename if where is not None else "",
            (where.lineno or 0) if where is not None else 0,
        )
        now = self._clock()
        logged_at = self._logged.get(cause)
        if logged_at is not None and now - logged_at < self._repeat_s:
            return False
        if cause not in self._logged and len(self._logged) >= REFUSAL_CAUSES_KEPT:
            self._logged.clear()  # bounded; a cause logged again early is the cheap failure
        self._logged[cause] = now
        return True


#: The hub's own faults on proven links. One process, one listener, one log.
_HUB_FAULTS = _FaultLog()

#: Frames kept per traceback in a hub fault's ERROR, the last ones (where it broke). A
#: RecursionError between two functions has about a thousand (wave A, round 5).
HUB_FAULT_FRAMES_KEPT = 50

#: Frames kept in the WARNING for a dial-in the hub failed to handle before its handshake was
#: accepted: a refusal line, logged for peers that proved nothing (wave A, rounds 3 and 6).
REFUSAL_FRAMES_KEPT = 20

#: What a traceback prints for an exception whose `str()` itself raises; ours says the same.
UNPRINTABLE_EXCEPTION = "<exception str() failed>"


def _capped_frames(tb: TracebackType | None, keep: int) -> str:
    """A traceback's frames as `traceback.format_tb` gives them, the last ``keep``, with one line
    saying how many earlier ones were left out. The one capping path (wave A, round 6)."""
    frames = traceback.format_tb(tb)
    dropped = len(frames) - keep
    kept = "".join(frames[-keep:])
    if dropped > 0:
        return f"  ({dropped} earlier frames omitted)\n{kept}"
    return kept


def _exception_text(exc: BaseException) -> str:
    """An exception's text as one bounded line. Never raises: a `__str__` that does would carry
    the fault out of the backstop, to asyncio's unthrottled log on every redial (round 6)."""
    try:
        return one_line(exc, REFUSAL_REASON_MAX_LEN)
    except Exception:  # noqa: BLE001 - any failure to print is printed as such
        return UNPRINTABLE_EXCEPTION


def _hub_fault_trace(exc: BaseException) -> str:
    """A hub fault as a traceback reads, made safe for the log (wave A, rounds 4-5): capped frames;
    the exception's text as one bounded line; and one level of its chain (the cause, else the
    context, unless `from None` hid it) by class name and frames only, never its text, which may
    carry what the peer sent."""
    text = (
        "Traceback (most recent call last):\n"
        f"{_capped_frames(exc.__traceback__, HUB_FAULT_FRAMES_KEPT)}"
        f"{type(exc).__name__}: {_exception_text(exc)}"
    )
    if exc.__cause__ is not None:
        chained, label = exc.__cause__, "Caused by"
    elif exc.__context__ is not None and not exc.__suppress_context__:
        chained, label = exc.__context__, "During handling of"
    else:
        return text
    frames = _capped_frames(chained.__traceback__, HUB_FAULT_FRAMES_KEPT)
    return f"{text}\n{label} {type(chained).__name__}:\n{frames}".rstrip()


@dataclass
class _Progress:
    """How far a dial-in got: set once its handshake was accepted (the peer proved the token)."""

    accepted: bool = False


def _note_refusal(
    exc: HandshakeRejected,
    detail: str,
    protocol: str,
    generation: int | None = None,
    *,
    trace: str = "",
) -> None:
    """Record a refusal, and log it unless it repeats one logged less than the window ago (G-030:
    the plugin redials every 30 s, and one WARNING per dial buried the one that mattered).
    `generation` is REFUSALS' when the refusal began: see `RefusalLog.record`."""
    # One line, bounded: a peer can shape part of some reasons (security wave A, round 2).
    reason = one_line(str(exc), REFUSAL_REASON_MAX_LEN)
    if generation is not None and generation != REFUSALS.generation:
        # A dial-in authenticated while this one was being explained: it no longer describes the
        # link. Dropped, with a trace for whoever is debugging two dialers at once.
        logger.debug("not recording a VaM refusal overtaken by a success: %s", reason)
        return
    # The peer's protocol as the hub may say it, whoever built `exc` (wave A, I1).
    shown = shown_protocol(exc.peer_protocol)
    since = REFUSALS.record(reason, shown, detail, generation=generation)
    if since is None:
        return
    claimed = shown or "none"
    # G-038c: the explanation is a sentence with its own full stop, and both lines below punctuate
    # after it ("retry.. While", "retry.; 3 refused"). One stop goes; the words never do.
    explained = f" -- {detail.removesuffix('.')}" if detail else ""
    # The stack frames of a hub fault (round 3), on lines of their own after the 1.1 line.
    frames = f"\n{trace}" if trace else ""
    if since == 0:
        logger.warning(
            "rejecting VaM dial-in: %s (VaM claimed protocol %s; this hub speaks %s)%s. While it "
            "repeats, this is logged again at most every %d min.%s",
            reason,
            claimed,
            protocol,
            explained,
            int(REFUSAL_LOG_REPEAT_S // 60),
            frames,
        )
    else:
        logger.warning(
            "still rejecting VaM dial-ins: %s (VaM claimed protocol %s; this hub speaks %s)%s; "
            "%d refused since the last line, this one included%s",
            reason,
            claimed,
            protocol,
            explained,
            since,
            frames,
        )


#: What the refusal log keeps for an update-only link (D-094): never a refusal reason 1.1 gave.
UPDATE_ONLY_LINK = "update-only link"


def _note_update_only(peer_protocol: str, protocol: str) -> RefusalRecord | None:
    """Record an update-only link for health (`LinkCause.UPDATE_ONLY`), and log it once per cause
    like a refusal: a 1.0-1.1 bridge reads the update-only ack as skew and redials every 30 s
    (2,880 dials a day, one line). Returns the record, so the session's end can forget it.

    No generation is passed, unlike `_note_refusal`: nothing is awaited between the handshake and
    this note, so no success can overtake it. The record itself starts a new generation
    (`RefusalLog.record`), so a refusal still being explained in a worker thread, begun before this
    link opened, is dropped rather than written over it."""
    since = REFUSALS.record(UPDATE_ONLY_LINK, peer_protocol, update_only=True)
    record = REFUSALS.last
    if since is None:
        return record
    logger.warning(
        "VaM linked for updates only: VaM's plugin speaks protocol %s; this hub speaks %s; VaM "
        "can still take updates, nothing else, until both halves are the same version.%s",
        peer_protocol,
        protocol,
        f" ({since} such links since the last line)" if since else "",
    )
    return record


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
    update_only: VamHandler | None = None,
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

    ``update_only`` (1.2 spec C, D-094) offers the update-only link: a peer that proves the token,
    freshly, with an unused nonce, on ANOTHER wire protocol is acked as update-only and its
    connection goes to ``update_only`` instead of ``handler``, with a client that sends it no op
    and hears nothing from it but `update_requested`. It is recorded for health and never clears a
    refusal (the link it describes is still not up). Without it, that peer is refused as in 1.1.
    """

    open_writers: set[asyncio.StreamWriter] = set()

    async def _on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        open_writers.add(writer)
        progress = _Progress()
        try:
            await _serve_connection(reader, writer, progress)
        except Exception as exc:  # noqa: BLE001 - one dial must never take a traceback per dial
            # The backstop (security wave A, rounds 2-3): the link is closed whatever broke.
            if progress.accepted:
                # The peer proved the token: what broke is the hub's own bug. Not a refusal (no
                # record, no counters, no token advice); an ERROR with the whole traceback, once
                # per cause per window.
                if _HUB_FAULTS.should_log(exc):
                    # Frames capped, text one line, the chain by class and frames only: even a
                    # proven peer starts no line of its own (wave A, rounds 4-5).
                    logger.error(
                        "the hub failed while serving a VaM link (a vam-mcp bug); while it "
                        "repeats, this is logged again at most every %d min\n%s",
                        int(REFUSAL_LOG_REPEAT_S // 60),
                        _hub_fault_trace(exc),
                    )
            else:
                # Before the handshake was accepted: a refusal through the throttle, naming the
                # class and the stack frames (where the hub broke) but never the exception's
                # text, which may hold what an unproven peer sent.
                _note_refusal(
                    HandshakeRejected(f"could not handle a VaM dial-in ({type(exc).__name__})"),
                    HUB_FAULT_DETAIL,
                    protocol,
                    trace=_capped_frames(exc.__traceback__, REFUSAL_FRAMES_KEPT).rstrip(),
                )
        finally:
            open_writers.discard(writer)
            writer.close()

    async def _serve_connection(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter, progress: _Progress
    ) -> None:
        channel: ByteChannel = StreamByteChannel(reader, writer)
        session = handler
        linked_for_updates = False
        noted: RefusalRecord | None = None
        if verifier is None:
            progress.accepted = True  # no handshake to pass: whatever breaks is the hub's
        if verifier is not None:
            try:
                accepted = await _perform_handshake(
                    channel,
                    verifier,
                    protocol=protocol,
                    timeout=handshake_timeout,
                    update_only=update_only is not None,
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
            progress.accepted = True  # acked: the peer proved the token
            if accepted.update_only and update_only is not None:
                # PROVEN, on another protocol: updates only. Not the link (it stays down), so no
                # refusal is cleared; health names the mismatch instead.
                noted = _note_update_only(accepted.peer_protocol, protocol)
                session = update_only
                linked_for_updates = True
            else:
                # AUTHENTICATED. Anything we refused earlier described a problem that is now over,
                # and a refusal that outlives its cause is the same lie in the other direction.
                refused = REFUSALS.clear()
                if refused:
                    logger.info("VaM authenticated after %d refused dial-in(s)", refused)
            if accepted.leftover:
                channel = _ReplayChannel(channel, accepted.leftover)
        client = VamClient(
            channel, tiers=tiers, idle_timeout=idle_timeout, update_only=linked_for_updates
        )
        client.start()
        try:
            await session(client)
        except Exception:
            # Contain a per-connection handler crash to this session; never let it surface as a
            # loud loop-level "unhandled exception in callback" that other connections don't cause.
            logger.exception("VaM connection handler failed")
        finally:
            await client.aclose()
            if noted is not None:
                # Round 1 (D-094): a VaM that spoke on its update-only link and left is not linked
                # any more, so health stops naming it. One that hung up without a word (a 1.0-1.1
                # bridge rejecting the ack, to redial in 30 s) leaves it: the mismatch stands.
                # Either way the link is no longer live, so a later refusal is newer (wave A, M3).
                REFUSALS.end_update_only(noted, forget=client.peer_spoke)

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
