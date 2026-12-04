# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-06: the swappable VaM link -- ONE hub across MANY plugin connections.

The plugin dials OUT (D-017) and `net.serve_vam` runs a handler PER CONNECTION, so the obvious
wiring -- build the hub inside the handler -- would rebuild the registry and the trust store on
every reconnect. VaM reconnects routinely: a scene load, a plugin reload, a VaM restart. Rebuilding
would drop every registered provider and, worse, silently re-arm the human-approval gate that P4-03
exists to keep down. So the hub is built ONCE around this link, and only the link's INNER client is
swapped.

It also answers the harder half of the entry point: an MCP client connects to the hub over stdio
immediately, while VaM may not be running yet or may have gone away. `connected` reports that
honestly and `call` raises `VamUnavailable` -- a typed failure the router already maps -- rather
than hanging, which is the failure mode NFR-3 names.

EVENTS ARE FUNNELLED, NOT FORWARDED. Each connection's event stream ends when that connection does,
so handing the raw per-connection iterator to the hub would end the hub's subscription on the first
disconnect and never resume. The link owns one durable queue instead; the runtime pumps each
connection into it and posts `VamDisconnected` when the link drops, so a consumer sees one
continuous stream with the drops IN it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from vam_mcp.transport import (
    AnnouncesAiSessions,
    VamDisconnected,
    VamEvent,
    VamResponse,
    VamTransport,
    VamUnavailable,
)
from vam_mcp.wire import UpdateNews

logger = logging.getLogger(__name__)


class VamLink:
    """A :class:`VamTransport` whose backing client can be attached and detached at runtime."""

    def __init__(self, *, event_queue_max: int = 1000) -> None:
        self._inner: VamTransport | None = None
        # BOUNDED. `serve_vam`'s docstring flags that a stalled events consumer buffers
        # unboundedly; an unbounded queue here would turn a wedged consumer into hub memory
        # growth driven by the VaM side.
        self._events: asyncio.Queue[VamEvent] = asyncio.Queue(maxsize=event_queue_max)
        self._dropped_events = 0
        # Spec 9b: how many AI sessions use the hub, kept here so a VaM that connects AFTER the
        # sessions attached is told on attach rather than at the next change.
        self._ai_sessions = 0
        # Update-channel spec 7.4.2: what is behind, carried on the same heartbeat, so a VaM that
        # connects (or restarts) is told at once. The bridge says it once per version and state.
        self._update_news: UpdateNews | None = None
        # Review I3: where the news comes from NOW. The cached value can be a minute old, so a VaM
        # that attaches is told a freshly computed one instead (None: no source, the cache).
        self._news_source: Callable[[], Awaitable[UpdateNews | None]] | None = None
        self._announcing: set[asyncio.Task[None]] = set()

    # --- attachment ------------------------------------------------------------------------

    def attach(self, inner: VamTransport) -> None:
        """Make `inner` the live client. A second attach REPLACES the first.

        Replacing rather than refusing is deliberate: a VaM that died without closing cleanly
        leaves a stale client here, and the next dial-in must win. The stale one is unusable
        anyway -- its socket is gone -- so keeping it would only make the hub prefer a dead link.
        """
        self._inner = inner
        self._announce(refresh=True)

    def detach(self, reason: str = "VaM disconnected") -> None:
        """Drop the live client and tell subscribers, so providers can be withdrawn."""
        if self._inner is None:
            return
        self._inner = None
        self.post_event(VamDisconnected(reason=reason))

    # --- AI-session count (spec 9b) --------------------------------------------------------

    @property
    def ai_sessions(self) -> int:
        return self._ai_sessions

    def set_ai_sessions(self, count: int) -> None:
        """Record how many AI sessions use the hub and tell the attached VaM, if any."""
        self._ai_sessions = count
        self._announce()

    def set_update_news(self, news: UpdateNews | None) -> None:
        """Record what is behind and, when it changed, tell the attached VaM."""
        if news == self._update_news:
            return
        self._update_news = news
        self._announce()

    def set_news_source(self, source: Callable[[], Awaitable[UpdateNews | None]] | None) -> None:
        """What an attach asks for the news, instead of re-sending the cached value."""
        self._news_source = source

    def _announce(self, *, refresh: bool = False) -> None:
        inner = self._inner
        if not isinstance(inner, AnnouncesAiSessions):
            return  # no VaM, or a transport that has no way to say it
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # attached outside a loop (a sync test); the next change in a loop sends it
        task = loop.create_task(self._send_count(inner, refresh=refresh))
        self._announcing.add(task)  # held, or the task can be collected mid-send
        task.add_done_callback(self._announcing.discard)

    async def _send_count(self, inner: AnnouncesAiSessions, *, refresh: bool = False) -> None:
        source = self._news_source
        if refresh and source is not None:
            # Review I3: a VaM that connects hears what is true NOW. A source that fails sends no
            # news rather than the stale one.
            try:
                self._update_news = await source()
            except Exception as exc:  # noqa: BLE001 - the news is optional; the count is not
                logger.debug("could not work out the update news: %s", type(exc).__name__)
                self._update_news = None
        # The CURRENT count at send time, not the one when the task was made: two changes in one
        # tick must leave VaM holding the later one.
        try:
            await inner.announce_ai_sessions(self._ai_sessions, self._update_news)
        except Exception as exc:  # noqa: BLE001 - a dropped link is the pump's to report, not ours
            logger.debug("could not tell VaM the AI-session count: %s", exc)

    # --- VamTransport ----------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        inner = self._inner
        return inner is not None and inner.connected

    @property
    def runtime_status(self) -> dict[str, Any] | None:
        """P7-05: the live client's last heartbeat runtime status, if it has one."""
        inner = self._inner
        status = getattr(inner, "runtime_status", None) if inner is not None else None
        return status if isinstance(status, dict) else None

    async def call(
        self, tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> VamResponse:
        inner = self._inner
        if inner is None:
            # TYPED, and raised rather than returned as ok=False: `VamUnavailable` is what the
            # router already maps to a retriable failure, and it is the difference between an
            # agent being told VaM is not running and an agent waiting on a call that cannot
            # ever complete.
            raise VamUnavailable("VaM is not connected to the hub")
        return await inner.call(tool, arguments, timeout=timeout)

    def events(self) -> AsyncIterator[VamEvent]:
        return self._drain()

    async def _drain(self) -> AsyncIterator[VamEvent]:
        while True:
            yield await self._events.get()

    # --- feeding ---------------------------------------------------------------------------

    def post_event(self, event: VamEvent) -> bool:
        """Publish one event; ``False`` when the queue is full and it was DROPPED.

        Dropping is the lesser evil once the bound is hit -- the alternative is blocking the
        connection pump on a stalled consumer, which stops reading the socket and wedges the VaM
        side. The count is kept so the condition is observable rather than silent.
        """
        try:
            self._events.put_nowait(event)
        except asyncio.QueueFull:
            self._dropped_events += 1
            return False
        return True

    @property
    def dropped_events(self) -> int:
        """How many events were discarded because the queue was full."""
        return self._dropped_events
