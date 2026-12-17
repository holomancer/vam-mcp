# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub-side concrete VamTransport over a byte channel (P1-05 async dispatcher).

Wires the pure protocol helpers (``build_request`` / ``translate_event`` / ``map_op_result``) to a
duplex byte channel: a background read loop feeds the ``FrameReader``, routes RESPONSE frames to
per-request pending futures (correlation by id), EVENT frames to the event queue, and heartbeats to
liveness. On channel close every pending call fails ``VamUnavailable`` and the event stream ends.

The concrete socket ByteChannel (the hub accepts VaM's outbound dial per D-017) is the final piece;
this layer is deterministically testable against an in-memory channel.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from typing import Any, Protocol

from vam_mcp.dispatch import UPDATE_REQUESTED, build_request, translate_event
from vam_mcp.errors import TIMEOUT_TIERS, OpClass, map_op_result
from vam_mcp.transport import VamEvent, VamResponse, VamTimeout, VamUnavailable
from vam_mcp.untrusted_text import neutralize
from vam_mcp.wire import (
    Frame,
    FrameReader,
    FrameType,
    UpdateNews,
    WireError,
    encode_frame,
    hub_status_frame,
)

logger = logging.getLogger(__name__)


class ByteChannel(Protocol):
    """A duplex byte channel; ``receive`` returns ``b""`` once the channel is closed."""

    async def send(self, data: bytes) -> None: ...

    async def receive(self) -> bytes: ...

    def close(self) -> None: ...


def _runtime_status(payload: Any) -> dict[str, Any] | None:
    """Parse a heartbeat's runtime status. UNTRUSTED input: anything malformed is ignored.

    SimpleJSON serialises numbers and bools as strings ("12", "false").
    """
    if not isinstance(payload, dict):
        return None
    ago = _finite(payload.get("measuredAgoSec"))
    if "fps" not in payload and "physicsSpeed" not in payload:
        # The bridge WITHHELD its numbers: its last measurement is too old because VaM's main
        # thread stopped ticking. Recorded, so the last good numbers are not left standing.
        if ago is None or ago < 0:
            return None
        return {"mainThreadStalled": True, "measuredAgoSec": ago}
    fps = _finite(payload.get("fps"))
    speed = _finite(payload.get("physicsSpeed"))
    # VaM's simulation cannot meaningfully run 10x faster than real time; a value beyond that is
    # corrupt, not fast.
    if fps is None or speed is None or fps < 0 or speed < 0 or speed > MAX_PHYSICS_SPEED:
        return None
    status: dict[str, Any] = {"fps": fps, "physicsSpeed": speed}
    focused = str(payload.get("focused", "")).lower()
    if focused in ("true", "false"):  # unknown focus is ABSENT, not "not focused"
        status["focused"] = focused == "true"
    if ago is not None and ago >= 0:
        status["measuredAgoSec"] = ago
    # Spec 2026-11-20 (perf request 1, bonus): Unity's heap figures, whole positive bytes only --
    # anything else is absent, never a 0 (Unity reports 0 where it cannot measure).
    for key in HEAP_KEYS:
        raw = str(payload.get(key, "")).strip()
        raw = raw if len(raw) <= MAX_INT_DIGITS else ""  # review M-4: int() of 5000 digits raises
        if raw.isascii() and raw.isdigit() and int(raw) > 0:
            status[key] = int(raw)
    xr = _xr_status(payload.get("xr"))
    if xr:
        status["xr"] = xr
    return status


#: Perf request G (spec 2026-11-20 vr-status, perf-review ruling 1): Unity's own XR state from the
#: heartbeat. Each field is parsed alone; one that does not parse is left out, never guessed.
XR_BOOL_KEYS: tuple[str, ...] = ("enabled", "isDeviceActive", "isPresent")
XR_TEXT_KEYS: tuple[str, ...] = ("loadedDeviceName", "model")
XR_INT_KEYS: tuple[str, ...] = ("eyeTextureWidth", "eyeTextureHeight")
XR_FLOAT_KEYS: tuple[str, ...] = ("refreshRate", "eyeTextureResolutionScale")
#: Unity's UserPresenceState names.
XR_PRESENCE: frozenset[str] = frozenset({"Present", "NotPresent", "Unknown", "Unsupported"})
XR_TEXT_MAX = 80


def _xr_status(raw: Any) -> dict[str, Any]:
    """The heartbeat's `xr` object, typed. UNTRUSTED: the strings are a runtime's own names, so
    they are stripped of control and invisible characters and capped."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in XR_BOOL_KEYS:
        flag = str(raw.get(key, "")).lower()
        if flag in ("true", "false"):
            out[key] = flag == "true"
    for key in XR_TEXT_KEYS:
        text = raw.get(key)
        if isinstance(text, str):
            out[key] = neutralize(text, XR_TEXT_MAX)[0]
    for key in XR_INT_KEYS:
        digits = str(raw.get(key, "")).strip()
        digits = digits if len(digits) <= MAX_INT_DIGITS else ""
        if digits.isascii() and digits.isdigit() and int(digits) > 0:
            out[key] = int(digits)
    for key in XR_FLOAT_KEYS:
        number = _finite(raw.get(key))
        if number is not None and number >= 0:
            out[key] = number
    presence = raw.get("userPresence")
    if isinstance(presence, str) and presence in XR_PRESENCE:
        out["userPresence"] = presence
    return out


#: The most digits a heartbeat integer may have: a long is 19, and int() of a few thousand digits
#: raises past Python's limit, which ended the read loop (review M-4 of request G).
MAX_INT_DIGITS = 19

#: The heap figures the bridge's heartbeat may carry (RuntimeClockOps.cs), in bytes.
HEAP_KEYS: tuple[str, ...] = ("monoUsedBytes", "monoHeapBytes", "allocatedBytes", "reservedBytes")


#: P7-05: the largest physics speed (sim s per real s) treated as a reading rather than corruption.
MAX_PHYSICS_SPEED = 10.0


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class VamClient:
    """A concrete :class:`~vam_mcp.transport.VamTransport` driving VaM over a byte channel."""

    def _hint(self) -> str:
        """The actionable half of a not-connected error, or empty when nobody supplied one.

        Never raises: a diagnosis that broke the error it is explaining would replace a terse
        message with a confusing one.
        """
        if self._disconnected_hint is None:
            return ""
        try:
            return self._disconnected_hint()
        except Exception:  # noqa: BLE001 - a hint is never worth failing a call for
            return ""

    def __init__(
        self,
        channel: ByteChannel,
        *,
        tiers: dict[OpClass, float] | None = None,
        idle_timeout: float | None = None,
        disconnected_hint: Callable[[], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        update_only: bool = False,
    ) -> None:
        self._channel = channel
        # 1.2 spec C (D-094): a VaM on another wire protocol, linked for updates only. It hears
        # the status heartbeat and may send `update_requested`; it is sent no op, and every other
        # frame it sends is refused, said once per connection.
        self._update_only = update_only
        self._refusal_said = False
        self._peer_spoke = False
        # P7-05: the latest runtime status a heartbeat carried, and when it arrived.
        self._clock = clock
        self._runtime: dict[str, Any] | None = None
        self._runtime_at = 0.0
        self._tiers = tiers or TIMEOUT_TIERS
        # A VaM crash gives no TCP FIN (D-017), so a silent link is indistinguishable from a slow
        # one without a deadline. With a heartbeat contract, no frame within idle_timeout == dead.
        self._idle_timeout = idle_timeout
        # P4-14: what to TELL the caller when the link is down. A callable rather than a string
        # because the answer is filesystem evidence read at failure time, and injected rather than
        # imported because the transport must not learn where VaM is installed.
        self._disconnected_hint = disconnected_hint
        self._reader = FrameReader()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[VamEvent | None] = asyncio.Queue()
        self._read_task: asyncio.Task[None] | None = None
        self._closed = False
        # 1.2 spec B3: a press in VaM (`update_requested`) is heard only once THIS connection was
        # offered the controls (a heartbeat with `updateControls`), so a bridge that sends one
        # early, or to a hub that offers none, reaches nothing. One line per connection about a
        # press that was dropped, never a traceback: VaM sends it per press.
        self._controls_offered = False
        self._update_drop_said = False

    @property
    def connected(self) -> bool:
        return not self._closed

    def start(self) -> None:
        """Launch the background read loop (idempotent)."""
        if self._read_task is None:
            self._read_task = asyncio.get_running_loop().create_task(self._read_loop())
            self._read_task.add_done_callback(self._on_read_done)

    @staticmethod
    def _on_read_done(task: asyncio.Task[None]) -> None:
        # The read loop is fire-and-forget; surface an unexpected crash instead of letting it die
        # as a GC-time "Task exception was never retrieved" warning. Cancellation is expected.
        if not task.cancelled() and task.exception() is not None:
            logger.error("read loop crashed", exc_info=task.exception())

    async def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        timeout: float | None = None,
        op_class: OpClass = OpClass.MUTATE,
    ) -> VamResponse:
        """Send one op and await its reply.

        ``op_class`` selects the fallback deadline. It used to be absent, so EVERY call fell back to
        the MUTATE tier (10s) no matter what it was -- a SLOW content op was cut off at a third of
        the budget its own queue tier allowed, and the hub reported a timeout for work that was
        still legitimately running (P3-22, observed live).
        """
        if self._update_only:
            # Never attached, so nothing should ask; refused before the wire if anything does.
            raise VamUnavailable(f"cannot call {tool!r}: this VaM is linked for updates only")
        if self._closed:
            # P4-14: the old message was `cannot call 'X': VaM not connected` and nothing else, so a
            # user who had installed one half of a two-component product had no idea which half.
            raise VamUnavailable(f"cannot call {tool!r}: VaM not connected. {self._hint()}".strip())
        deadline = timeout if timeout is not None else self._tiers[op_class]
        cid, data = build_request(tool, arguments)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[cid] = fut  # register BEFORE the send, or a fast RESPONSE races an unknown id
        try:
            await self._channel.send(data)
            payload = await asyncio.wait_for(fut, deadline)
        except TimeoutError:
            self._pending.pop(cid, None)
            raise VamTimeout(f"call to {tool!r} exceeded {deadline}s") from None
        except Exception:
            self._pending.pop(cid, None)
            raise
        return map_op_result(payload)

    async def events(self) -> AsyncIterator[VamEvent]:
        while True:
            event = await self._events.get()
            if event is None:  # channel closed
                self._events.put_nowait(None)  # re-arm the sentinel for any other/later consumer
                return
            yield event

    async def announce_ai_sessions(self, count: int, update: UpdateNews | None = None) -> None:
        """Spec 9b: tell the bridge how many AI sessions use the hub, and (update-channel spec
        7.4.2) what is behind, if anything; nothing once closed."""
        if self._closed:
            return
        frame = hub_status_frame(count, update=update)
        if "updateControls" in frame.payload:
            # Before the send: VaM can only answer a frame it has, so a press read after this
            # line was made with the controls in hand.
            self._controls_offered = True
        await self._channel.send(encode_frame(frame))

    async def aclose(self) -> None:
        self._channel.close()
        self._shutdown(VamUnavailable("client closed"))
        if self._read_task is not None:
            self._read_task.cancel()
            # Join, so a same-tick loop teardown can't strand it. A crash in the loop was already
            # logged where it happened; re-raising it here is what reached asyncio as "Unhandled
            # exception in client_connected_cb" (found live 2026-11-13).
            with suppress(asyncio.CancelledError, Exception):
                await self._read_task

    # --- read loop ---------------------------------------------------------------------------

    async def _read_loop(self) -> None:
        reason = VamUnavailable("VaM connection closed")
        try:
            while True:
                try:
                    data = await self._receive()
                except TimeoutError:
                    reason = VamUnavailable("VaM heartbeat timed out")
                    break  # no frame within idle_timeout -> the link is dead (D-017)
                except OSError as exc:
                    # A KILLED or crashed VaM reads as a reset (WinError 64 / 10053 / 10054), not
                    # EOF. It is the most ordinary way this link ends: close it like EOF. Letting it
                    # escape crashed the loop and re-raised out of aclose() (found live 2026-11-13).
                    reason = VamUnavailable(f"VaM connection lost ({exc.__class__.__name__})")
                    break
                if not data:
                    break  # channel closed (b"")
                try:
                    frames = self._reader.feed(data)
                except WireError:
                    logger.exception("fatal wire error; dropping the connection")
                    reason = VamUnavailable("VaM sent a malformed frame")
                    break  # a length-framed stream cannot resync (D-017)
                for frame in frames:
                    self._route(frame)
        finally:
            self._shutdown(reason)

    async def _receive(self) -> bytes:
        if self._idle_timeout is None:
            return await self._channel.receive()
        return await asyncio.wait_for(self._channel.receive(), self._idle_timeout)

    @property
    def peer_spoke(self) -> bool:
        """Whether VaM has sent a frame since the handshake: a peer that used its link, unlike a
        1.0-1.1 bridge that hangs up on the update-only ack without a word (D-094)."""
        return self._peer_spoke

    def _route(self, frame: Frame) -> None:
        self._peer_spoke = True
        if self._update_only:
            self._route_update_only(frame)
            return
        if frame.type is FrameType.RESPONSE:
            fut = self._pending.pop(frame.id, None) if frame.id is not None else None
            if fut is not None and not fut.done():
                fut.set_result(frame.payload)
        elif frame.type is FrameType.EVENT:
            if frame.payload.get("event") == UPDATE_REQUESTED:
                self._route_update_request(frame)
                return
            try:
                self._events.put_nowait(translate_event(frame))
            except WireError:
                logger.exception("dropping a malformed event frame")
        elif frame.type is FrameType.HEARTBEAT:
            status = _runtime_status(frame.payload)
            if status is not None:
                self._runtime, self._runtime_at = status, self._clock()
        # unknown-id RESPONSE, PROGRESS, HANDSHAKE: keepalive/liveness, no dispatch here.

    def _route_update_only(self, frame: Frame) -> None:
        """D-094: on an update-only link, a heartbeat is liveness and `update_requested` is a
        press (gated as on any link); anything else is refused, said once per connection, without
        a traceback and without the peer's own words."""
        if frame.type is FrameType.HEARTBEAT:
            return
        if frame.type is FrameType.EVENT and frame.payload.get("event") == UPDATE_REQUESTED:
            self._route_update_request(frame)
            return
        if self._refusal_said:
            logger.debug("refusing a %s frame on an update-only VaM link", frame.type.value)
            return
        self._refusal_said = True
        logger.warning(
            "refusing a %s frame on an update-only VaM link: VaM's plugin speaks another protocol, "
            "so it may only ask for an update (said once per connection)",
            frame.type.value,
        )

    def _route_update_request(self, frame: Frame) -> None:
        """1.2 spec B3: a press in VaM, heard only after this connection was offered the controls,
        and only in the shape `translate_event` re-gates. Anything else is dropped."""
        if not self._controls_offered:
            self._drop_update_request("this connection was not offered the update controls")
            return
        try:
            event = translate_event(frame)
        except WireError as exc:
            self._drop_update_request(str(exc))
            return
        self._events.put_nowait(event)

    def _drop_update_request(self, why: str) -> None:
        if self._update_drop_said:
            logger.debug("dropping an update_requested event from VaM: %s", why)
            return
        self._update_drop_said = True
        logger.warning(
            "dropping an update_requested event from VaM: %s (said once per connection)", why
        )

    @property
    def runtime_status(self) -> dict[str, Any] | None:
        """P7-05: how fast VaM was running at its last heartbeat (fps, physicsSpeed, focused).

        ``None`` until a heartbeat has carried one -- the bridge sends it only after its first full
        measurement window. Never zeros: an unknown rate is not a rate of 0.
        """
        if self._runtime is None:
            return None
        return self._runtime | {"ageSeconds": round(self._clock() - self._runtime_at, 3)}

    def _shutdown(self, exc: Exception) -> None:
        if self._closed:
            return
        self._closed = True
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
        self._events.put_nowait(None)  # end the event stream
