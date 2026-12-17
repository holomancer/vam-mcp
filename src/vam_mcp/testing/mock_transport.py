# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""MockVamTransport - a scriptable in-memory fake VaM.

The linchpin of the mockable-hub test tier (SPEC section 9): every piece of hub logic -
registry, dispatch, list_changed propagation, permission gating, failure handling - is testable
with zero running VaM. Third-party plugin authors can reuse it to test a manifest offline. It is
also the foundation for the recorded-transcript / mock-drift guard (a later layer).

Handlers are async so a test can model latency, a hung op holding the serial lane, and - most
importantly - an in-flight ``call()`` when the link drops (the Risk-8 / NFR-3 "never surface an
untyped hang" guarantee). Not thread-safe; single event-loop use.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from vam_mcp.transport import (
    VamDisconnected,
    VamEvent,
    VamResponse,
    VamTimeout,
    VamUnavailable,
)
from vam_mcp.wire import UpdateNews, hub_status_frame

CallHandler = Callable[[dict[str, Any]], Awaitable[VamResponse]]


class MockVamTransport:
    """An in-memory :class:`~vam_mcp.transport.VamTransport` for tests."""

    def __init__(self) -> None:
        self._handlers: dict[str, CallHandler] = {}
        # ``None`` is the end-of-stream sentinel for events().
        self._events: asyncio.Queue[VamEvent | None] = asyncio.Queue()
        self._connected = True
        self._disconnected = asyncio.Event()
        self._timeout_tools: set[str] = set()
        #: Every (tool, arguments) that reached the wire, in order -- the round-trip ledger.
        self.sent_frames: list[tuple[str, dict[str, Any]]] = []
        #: The DEADLINE each frame was sent with, index-aligned with sent_frames. A deadline that
        #: does not scale with the work in a frame is invisible without this.
        self.sent_timeouts: list[float | None] = []
        # Registered by DEFAULT: the real bridge always understands a batch frame, so a mock that
        # did not would make every batched caller look broken for a reason VaM does not have. A
        # test can still override it with on_call("batch", ...) to model a bridge that refuses.
        self._handlers["batch"] = self._batch
        #: Spec 9b: every AI-session count the hub announced to this VaM, in order.
        self.announced: list[int] = []
        #: ... and the update news each of those announcements carried (None: nothing behind).
        self.announced_news: list[UpdateNews | None] = []
        #: ... and each one as the heartbeat payload the hub's encoder makes of it (1.2 spec B2).
        self.heartbeats: list[dict[str, Any]] = []

    # --- scripting API (test side) ---------------------------------------------------------

    def on_call(self, tool: str, handler: CallHandler) -> None:
        """Register an async handler that computes the response from the call arguments."""
        self._handlers[tool] = handler

    async def _batch(self, arguments: dict[str, Any]) -> VamResponse:
        """Model the bridge's P2-09 ``batch``: run each sub-op's OWN registered handler, in order.

        A batch coalesces TRANSPORT only, so a sub-op must reach its handler with exactly the
        arguments it would have arrived with alone. Modelling it here rather than in each test is
        what lets a wire assertion keep proving what it always proved instead of being rewritten to
        accept a batch blob -- and a fixture that could not stage the batched shape would simply
        hide any bug in the split.

        ``ok`` goes back as SimpleJSON's QUOTED STRING, exactly as the real bridge emits it, so the
        hub's ``_is_true`` handling is exercised rather than bypassed by a convenient python bool.
        """
        ops = arguments.get("ops")
        entries: list[dict[str, Any]] = []
        ok_count = 0
        for index, op in enumerate(ops if isinstance(ops, list) else []):
            tool = str(op.get("tool", "")) if isinstance(op, dict) else ""
            args = (op.get("arguments") if isinstance(op, dict) else None) or {}
            handler = self._handlers.get(tool)
            if handler is None:
                result: dict[str, Any] = {
                    "ok": "false",
                    "category": "indeterminate",
                    "error": f"unknown tool '{tool}'",
                }
            else:
                response = await handler(args)
                if response.ok:
                    ok_count += 1
                    result = {"ok": "true", "content": response.content}
                else:
                    result = {
                        "ok": "false",
                        "category": response.category or "internal",
                        "error": response.error or "batched op failed",
                    }
            entries.append({"index": index, "tool": tool, "result": result})
        return VamResponse(
            ok=True, content={"count": len(entries), "okCount": ok_count, "ops": entries}
        )

    def set_response(self, tool: str, content: Any = None, *, ok: bool = True) -> None:
        """Convenience: always answer ``tool`` with a fixed response."""

        async def _handler(_args: dict[str, Any]) -> VamResponse:
            return VamResponse(ok=ok, content=content)

        self._handlers[tool] = _handler

    def force_timeout(self, tool: str) -> None:
        """Make any call to ``tool`` raise :class:`~vam_mcp.transport.VamTimeout`."""
        self._timeout_tools.add(tool)

    def emit(self, event: VamEvent) -> None:
        """Push a VaM->hub event onto the stream consumed by events()."""
        self._events.put_nowait(event)

    def disconnect(self, reason: str = "vam exited") -> None:
        """Simulate VaM dropping: unblock in-flight calls, emit a disconnect, end the stream."""
        self._connected = False
        self._disconnected.set()
        self._events.put_nowait(VamDisconnected(reason))
        self._events.put_nowait(None)

    def reconnect(self) -> None:
        """Simulate VaM coming back: re-arm the event stream and the in-flight-call gate."""
        self._connected = True
        self._disconnected = asyncio.Event()
        self._events = asyncio.Queue()

    # --- VamTransport surface (hub side) ---------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    async def announce_ai_sessions(self, count: int, update: UpdateNews | None = None) -> None:
        self.announced.append(count)
        self.announced_news.append(update)
        # What the wire would carry, through the hub's own encoder (1.2 spec B2: the controls).
        self.heartbeats.append(hub_status_frame(count, update=update).payload)

    async def call(
        self, tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> VamResponse:
        # Every frame that reached the wire, in order. A ROUND TRIP is the unit P2-09 is about, and
        # counting them is the only way to measure a batching change rather than assert it.
        self.sent_frames.append((tool, arguments))
        self.sent_timeouts.append(timeout)
        if not self._connected:
            raise VamUnavailable(f"cannot call {tool!r}: VaM not connected")
        if tool in self._timeout_tools:
            raise VamTimeout(f"call to {tool!r} timed out")
        handler = self._handlers.get(tool)
        if handler is None:
            return VamResponse(ok=False, error=f"unknown VaM tool {tool!r}")

        # Race the handler against a mid-flight disconnect so a blocked call never hangs.
        handler_fut: asyncio.Future[VamResponse] = asyncio.ensure_future(handler(arguments))
        disconnect_fut: asyncio.Future[bool] = asyncio.ensure_future(self._disconnected.wait())
        waiters: set[asyncio.Future[Any]] = {handler_fut, disconnect_fut}
        done, pending = await asyncio.wait(
            waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        for fut in pending:
            fut.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        if handler_fut in done:
            return handler_fut.result()
        if disconnect_fut in done:
            raise VamUnavailable(f"VaM disconnected mid-call to {tool!r}")
        raise VamTimeout(f"call to {tool!r} exceeded {timeout}s")

    async def events(self) -> AsyncIterator[VamEvent]:
        while True:
            event = await self._events.get()
            if event is None:  # disconnect sentinel
                return
            yield event


def plugin_result(arguments: dict[str, Any], body: dict[str, Any]) -> VamResponse:
    """The bridge's answer to a ``plugin-call``: the plugin's result envelope, echoing the hub's
    ``callId`` from the call's arguments, as the plugin-call ABI requires (D-073)."""
    try:
        sent = json.loads(str(arguments.get("arguments") or "{}"))
    except ValueError:
        sent = {}
    call_id = sent.get("callId") if isinstance(sent, dict) else None
    echoed = {**body, "callId": call_id} if call_id is not None else dict(body)
    return VamResponse(ok=True, content={"result": json.dumps(echoed)})


def echoing_plugin(body: dict[str, Any]) -> CallHandler:
    """A ``plugin-call`` handler whose plugin always answers ``body``, echoing each call's id."""

    async def handler(arguments: dict[str, Any]) -> VamResponse:
        return plugin_result(arguments, body)

    return handler
