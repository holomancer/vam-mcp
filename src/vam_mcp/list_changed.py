# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P0-4: deliver ``tools/list_changed`` to every connected client, in BOTH protocol eras.

The two eras deliver it on different wires (audit 07 sec 4):

* **legacy** (the initialize handshake, what Claude Code speaks today): a plain notification on the
  connection. The hub records a ``ServerSession`` the first time a connection makes a request and
  sends on it. SDK 2.3.0 builds that object PER REQUEST, but a notification sent with no related
  request goes out on the CONNECTION's outbound (``session.py``), so the captured object stays
  usable for the connection's life. It keeps that first request's dispatch context alive until the
  connection detaches -- a small, bounded cost.
* **modern** (2026-07-28): the SDK drops list-change notifications on the connection; the client
  opens a ``subscriptions/listen`` stream and the server publishes ``ToolsListChanged`` to it.
  Serving that method is also what makes modern discover advertise ``listChanged: true``.

One :class:`ToolListNotifier` per hub; one :class:`ToolListAttachment` per served connection
(the shared daemon builds one ``Server`` per attached proxy). :meth:`ToolListNotifier.changed` is
the SYNCHRONOUS hook the real change sources call -- the registry's ``on_change`` and the trust
store's -- and coalesces a burst into ONE broadcast (SPEC section 16's rate limit).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ToolsListChanged
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

logger = logging.getLogger(__name__)

#: Trailing debounce: a burst of changes inside this window collapses to one notice.
COALESCE_WINDOW_SEC = 0.05

#: How long one legacy connection may take to accept a notice before it is dropped. The daemon's
#: per-connection stream is unbuffered and its writer drains with no timeout, so a client that
#: stopped reading blocks the send for as long as it stays alive.
SEND_TIMEOUT_SEC = 5.0


class ToolListAttachment:
    """One served connection's delivery state: its listen handler and (legacy) its session."""

    def __init__(self, bus: InMemorySubscriptionBus) -> None:
        #: Passed to the ``Server`` as ``on_subscriptions_listen`` (the modern path).
        self.listen = ListenHandler(bus)
        #: The legacy connection's session, once it has made a request; None until then.
        self.session: Any = None

    def note(self, ctx: ServerRequestContext[Any]) -> None:
        """Record a legacy connection's session from any request it makes.

        A modern request is NOT recorded: the listen stream is that era's delivery path, and the SDK
        silently drops a connection-level list-change there (measured 2026-11-12: no exception, the
        modern client receives nothing). So this guard only saves a wasted send per change -- a
        mutation removing it cannot be observed, and none of the tests can kill it.
        """
        if self.session is None and ctx.protocol_version not in MODERN_PROTOCOL_VERSIONS:
            self.session = ctx.session


class ToolListNotifier:
    """Fans a tool-list change out to every attached connection."""

    def __init__(
        self,
        *,
        coalesce_window: float = COALESCE_WINDOW_SEC,
        send_timeout: float = SEND_TIMEOUT_SEC,
    ) -> None:
        self._bus = InMemorySubscriptionBus()
        self._attachments: set[ToolListAttachment] = set()
        self._coalesce_window = coalesce_window
        self._send_timeout = send_timeout
        self._timer: asyncio.TimerHandle | None = None
        # The loop keeps only a weak ref to a task; hold it so it cannot be collected mid-flight.
        self._broadcasts: set[asyncio.Task[None]] = set()
        self._closed = False

    def attach(self) -> ToolListAttachment:
        att = ToolListAttachment(self._bus)
        self._attachments.add(att)
        return att

    @property
    def connections(self) -> int:
        """How many served connections are attached (detach releases one)."""
        return len(self._attachments)

    @property
    def pending(self) -> int:
        """Notices not yet finished: a debounce timer still waiting, plus broadcasts in flight."""
        return (1 if self._timer is not None else 0) + len(self._broadcasts)

    def detach(self, att: ToolListAttachment) -> None:
        self._attachments.discard(att)
        att.session = None

    def changed(self) -> None:
        """The change hook: synchronous, never raises, coalesced.

        A change resets the debounce TIMER; it never cancels a broadcast already sending, so a
        steady trickle of changes cannot abort every broadcast part-way and tell nobody.

        With no running loop (an offline mutation, e.g. the CLI's trust commands) there is no
        connection to tell, so it does nothing. Assumes it is called on the loop thread, as every
        change source is today (``call_later`` is not thread-safe).
        """
        if self._closed:
            return  # a straggling change after the hub stopped tells nobody
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._timer is not None:
            self._timer.cancel()
        self._timer = loop.call_later(self._coalesce_window, self._fire, loop)

    def _fire(self, loop: asyncio.AbstractEventLoop) -> None:
        self._timer = None
        task = loop.create_task(self.broadcast())
        self._broadcasts.add(task)
        task.add_done_callback(self._broadcasts.discard)

    async def aclose(self) -> None:
        """Stop for good: cancel a pending notice and ignore later changes (the hub has stopped)."""
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        tasks = list(self._broadcasts)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def broadcast(self) -> None:
        """Tell every attached connection now.

        Legacy sends run CONCURRENTLY, each under its own timeout, so one client that stopped
        reading can neither block nor delay the others. A failed or timed-out session is dropped:
        it is not retried on every later change.
        """
        await self._bus.publish(ToolsListChanged())
        targets = [(att, att.session) for att in list(self._attachments) if att.session is not None]
        await asyncio.gather(*(self._send(att, session) for att, session in targets))

    async def _send(self, att: ToolListAttachment, session: Any) -> None:
        try:
            await asyncio.wait_for(session.send_tool_list_changed(), self._send_timeout)
        except Exception:  # noqa: BLE001 - incl. the timeout; one client must not stop the rest
            logger.info("dropping a legacy session that failed or stalled on tools/list_changed")
            if att.session is session:
                att.session = None
