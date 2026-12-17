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
import dataclasses
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from vam_mcp.transport import (
    AnnouncesAiSessions,
    UpdateRequested,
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
        # The order news was worked out in (`news_token`), and that of the news held now.
        self._news_clock = 0
        self._news_since = 0
        # 1.2 spec B2/B3: the in-VaM update controls. ``_switches`` reads (auto_update,
        # update_check) as the hub applies them now; ``_on_update`` answers a press. Both None:
        # this hub offers no controls, and its heartbeat is the 1.1 one.
        self._switches: Callable[[], tuple[bool | None, bool]] | None = None
        self._on_update: Callable[[UpdateRequested], None] | None = None
        # The answer to the attached session's last press; a new session starts with none.
        self._update_result: str | None = None
        # The switches as last read: a read that fails sends these rather than dropping the
        # controls (a beat without them clears VaM's Update section). None: never read yet.
        self._known_switches: tuple[bool | None, bool] | None = None
        # 1.2 spec C (D-094): the one update-only session (a VaM on another wire protocol that
        # proved the token), and how to hang it up. Never `_inner`: it hears the heartbeat and may
        # press, nothing else.
        self._update_only: tuple[VamTransport, Callable[[], Awaitable[None]]] | None = None
        # The update-only session's own answer slot (D-094, Rounds 1-2); `_update_result` is the
        # attached VaM's. Each press's answer reaches its own slot (`_AnswerTo`).
        self._update_only_result: str | None = None
        # Round 3: the slot holds an apply's end that came while no update-only session was
        # open; the next one is shown it (it alone can), where any other answer is not.
        self._update_only_kept = False

    # --- attachment ------------------------------------------------------------------------

    def attach(self, inner: VamTransport) -> None:
        """Make `inner` the live client. A second attach REPLACES the first.

        Replacing rather than refusing is deliberate: a VaM that died without closing cleanly
        leaves a stale client here, and the next dial-in must win. The stale one is unusable
        anyway -- its socket is gone -- so keeping it would only make the hub prefer a dead link.
        """
        self._update_result = None  # an answer belongs to the session that pressed
        self._inner = inner
        self._announce(refresh=True)

    def detach(self, reason: str = "VaM disconnected") -> None:
        """Drop the live client and tell subscribers, so providers can be withdrawn."""
        if self._inner is None:
            return
        self._inner = None
        self.post_event(VamDisconnected(reason=reason))

    # --- the update-only session (1.2 spec C, D-094) ----------------------------------------

    def open_update_only(
        self, session: VamTransport, hang_up: Callable[[], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]] | None:
        """Make ``session`` THE update-only session; return how to hang up the one it replaces
        (None: there was none). One at a time, the newest proven one wins, as with `attach`: a
        VaM that died uncleanly leaves a dead one behind. It never touches the attached link:
        `connected` and `call` stay the attached VaM's, no event of it reaches subscribers, and
        the attached VaM is sent nothing for it and keeps the answer it shows (Round 1: a 1.0-1.1
        bridge redials every 30 s). It alone is told the heartbeat now, with the news worked out
        fresh, unless that news changed: then the attached VaM hears it too (`_news_changed`)."""
        previous = self._update_only
        self._update_only = (session, hang_up)
        if self._update_only_result != "started" and not self._update_only_kept:
            # Round 2: a newer session starts without the old one's answer, unless the old one's
            # apply still runs ("started": Update stays disabled, and the apply's end reaches it)
            # or ended while no session was open (Round 3: the end is shown to this one).
            self._update_only_result = None
        self._update_only_kept = False
        self._announce(refresh=True, update_only_alone=True)
        return previous[1] if previous is not None and previous[0] is not session else None

    def close_update_only(self, session: VamTransport) -> None:
        """``session`` ended. Only it: a newer one that replaced it stays."""
        current = self._update_only
        if current is not None and current[0] is session:
            self._update_only = None

    # --- AI-session count (spec 9b) --------------------------------------------------------

    @property
    def ai_sessions(self) -> int:
        return self._ai_sessions

    def set_ai_sessions(self, count: int) -> None:
        """Record how many AI sessions use the hub and tell the attached VaM, if any."""
        self._ai_sessions = count
        self._announce()

    def news_token(self) -> int:
        """Take one BEFORE working out the news, and hand it to :meth:`set_update_news`: news
        whose work began before the news held now was worked out is older, and is dropped."""
        self._news_clock += 1
        return self._news_clock

    def set_update_news(self, news: UpdateNews | None, *, since: int | None = None) -> None:
        """Record what is behind and, when it changed, tell the attached VaM. ``since``: the
        :meth:`news_token` taken before ``news`` was worked out (None: now).

        A change clears the answer to the last press (D-093): it was about the news as it was, and
        would otherwise stay on VaM's screen for good. Except "started", which belongs to the
        apply still running (`UpdateControls`) and is cleared by its end. The news an answer's own
        refresh brings ("checked" and what it found) does not come through here, so it stays."""
        if self._keep_news(news, self.news_token() if since is None else since):
            if self._update_result != "started":
                self._update_result = None
            if self._update_only_result != "started":
                self._update_only_result = None
            self._announce()

    async def update_news_from(self, work: Callable[[], UpdateNews | None]) -> None:
        """Work out the news with ``work`` (files only, in a worker thread) and hold it, unless
        newer news arrived meanwhile (an attach's refresh): the applier pass's way in."""
        since = self.news_token()
        news = await asyncio.to_thread(work)
        self.set_update_news(news, since=since)

    def _keep_news(self, news: UpdateNews | None, since: int) -> bool:
        """Hold ``news`` unless what is held was worked out later (the Task 7 review's race: an
        applier pass that read "staged" before an attach must not replace the attach's fresh
        read, nor a refresh begun before newer news replace it). True when it changed."""
        if since < self._news_since:
            return False
        self._news_since = since
        if news == self._update_news:
            return False
        self._update_news = news
        return True

    def set_news_source(self, source: Callable[[], Awaitable[UpdateNews | None]] | None) -> None:
        """What an attach asks for the news, instead of re-sending the cached value."""
        self._news_source = source

    # --- the in-VaM update controls (1.2 spec B2/B3) ---------------------------------------

    def enable_update_controls(
        self,
        switches: Callable[[], tuple[bool | None, bool]],
        on_request: Callable[[UpdateRequested], None],
    ) -> None:
        """Offer VaM the update controls: every heartbeat from now carries the switches
        ``switches`` reads (in a worker thread, at send time) and `updateControls`, and a press
        from the attached session goes to ``on_request``. A VaM already attached is told now."""
        self._switches = switches
        self._on_update = on_request
        self._announce()

    def set_update_result(self, result: str | None) -> None:
        """The answer to the last press (`wire.UPDATE_RESULTS`, None for none): sent at once,
        with the news and the switches as they are now."""
        self._update_result = result
        self._announce(refresh=True)

    def request_update(self, source: VamTransport, event: UpdateRequested) -> bool:
        """A press from ``source``'s VaM. Heard only from the attached connection or the
        update-only session (D-094: the same controls, so the same floors and lock), and only by
        a hub that offers the controls; ``False`` when it was dropped."""
        handler = self._on_update
        update_only = self._update_only
        heard = source is self._inner or (update_only is not None and source is update_only[0])
        if handler is None or not heard:
            logger.debug("dropping an update request from a VaM that is not linked to this hub")
            return False
        # Round 2: the answer goes back with the press, to the VaM that pressed it.
        answer_to = _AnswerTo(self, source, update_only=source is not self._inner)
        handler(dataclasses.replace(event, answer_to=answer_to))
        return True

    def _answer(self, session: object, update_only: bool, result: str | None) -> None:
        """An answer to a press from ``session`` (`_AnswerTo`). The attached VaM's goes where
        `set_update_result` puts it. The update-only session's goes to its own slot, told to it
        alone; for a session since replaced, only an apply's end (over the "started" the newer one
        inherited) still lands, and anything else is dropped. An answer to an attached VaM since
        replaced is dropped too: the new one never pressed."""
        if not update_only:
            if session is self._inner:
                self.set_update_result(result)
            return
        current = self._update_only
        if current is None:
            # The update-only VaM left mid-apply. Its "started" is kept for the next one, so the
            # apply's end is too (told to nobody): left "started", Update would stay disabled on
            # every later update-only VaM until the hub restarts.
            if self._update_only_result == "started":
                self._update_only_result = result
                self._update_only_kept = True
            return
        if current[0] is not session and self._update_only_result != "started":
            return
        self._update_only_result = result
        self._announce(refresh=True, update_only_alone=True)

    def _with_controls(
        self, news: UpdateNews | None, switches: tuple[bool | None, bool] | None
    ) -> UpdateNews:
        base = news if news is not None else UpdateNews("", "")
        auto, check = switches if switches is not None else (None, None)
        return dataclasses.replace(
            base,
            auto_update=auto,
            update_check=check,
            result=self._update_result,
            controls=True,
        )

    def _announce(self, *, refresh: bool = False, update_only_alone: bool = False) -> None:
        # The attached VaM and the update-only session (D-094) hear the same heartbeat, each with
        # only its own answer (`_answer_for`); ``update_only_alone``: one just opened.
        update_only = self._update_only[0] if self._update_only is not None else None
        inner = None if update_only_alone else self._inner
        targets: list[tuple[AnnouncesAiSessions, bool]] = []
        for t, is_update_only in ((inner, False), (update_only, True)):
            if isinstance(t, AnnouncesAiSessions):
                targets.append((t, is_update_only))
        if not targets:
            return  # no VaM, or a transport that has no way to say it
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # attached outside a loop (a sync test); the next change in a loop sends it
        task = loop.create_task(
            self._send_count(targets, refresh=refresh, by_update_only=update_only_alone)
        )
        self._announcing.add(task)  # held, or the task can be collected mid-send
        task.add_done_callback(self._announcing.discard)

    async def _send_count(
        self,
        targets: list[tuple[AnnouncesAiSessions, bool]],
        *,
        refresh: bool = False,
        by_update_only: bool = False,
    ) -> None:
        source = self._news_source
        if refresh and source is not None:
            # Review I3: a VaM that connects hears what is true NOW. A source that fails sends no
            # news rather than the stale one. Newer news that arrives meanwhile wins.
            since = self.news_token()
            try:
                fresh = await source()
            except Exception as exc:  # noqa: BLE001 - the news is optional; the count is not
                logger.debug("could not work out the update news: %s", type(exc).__name__)
                fresh = None
            if self._keep_news(fresh, since):
                targets = self._news_changed(targets, by_update_only=by_update_only)
        # The CURRENT count at send time, not the one when the task was made: two changes in one
        # tick must leave VaM holding the later one.
        switches = self._switches
        news = self._update_news
        if switches is not None:
            # 1.2 spec B2: the switches as the hub applies them NOW (a file read, off the loop).
            try:
                self._known_switches = await asyncio.to_thread(switches)
            except Exception as exc:  # noqa: BLE001 - the last ones read, rather than no beat
                # Task 8 review: still the controls, with the switches as last read (none
                # yet: left out, and VaM draws no switch it was not told).
                logger.debug("could not read the update switches: %s", type(exc).__name__)
            # The news and the answer as they are at send time, after that read.
            news = self._with_controls(self._update_news, self._known_switches)
        # Side by side (D-094): an update-only peer that stops reading must not hold up the
        # attached VaM's heartbeat behind its own.
        await asyncio.gather(
            *(
                self._send_to(t, self._ai_sessions, self._answer_for(t, is_update_only, news))
                for t, is_update_only in targets
            )
        )

    def _news_changed(
        self, targets: list[tuple[AnnouncesAiSessions, bool]], *, by_update_only: bool
    ) -> list[tuple[AnnouncesAiSessions, bool]]:
        """A refresh one side's session began changed the news (PR C final review, M1). As with
        `set_update_news`: the OTHER side's answer was about the news as it was, so it goes, except
        "started" (its apply's end clears it); and every live session hears the news, the attached
        VaM too when an update-only session's open or answer left it out. The side that began the
        refresh keeps its answer: a "checked" brings the news it found."""
        if not by_update_only:
            if self._update_only_result != "started":
                self._update_only_result = None
            return targets
        if self._update_result != "started":
            self._update_result = None
        inner = self._inner  # never among them: an update-only refresh leaves it out (`_announce`)
        if isinstance(inner, AnnouncesAiSessions):
            return [*targets, (inner, False)]
        return targets

    def _answer_for(
        self, target: object, is_update_only: bool, news: UpdateNews | None
    ) -> UpdateNews | None:
        """``news`` with ``target``'s own answer (D-094): the attached VaM's slot, the update-only
        session's slot, or none for an update-only session replaced since this beat was meant for
        it (Round 2: never the attached VaM's answer)."""
        if news is None or not news.controls:
            return news
        if not is_update_only:
            return news
        current = self._update_only
        mine = current is not None and current[0] is target
        return dataclasses.replace(news, result=self._update_only_result if mine else None)

    @staticmethod
    async def _send_to(inner: AnnouncesAiSessions, count: int, news: UpdateNews | None) -> None:
        try:
            await inner.announce_ai_sessions(count, news)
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


@dataclasses.dataclass(frozen=True)
class _AnswerTo:
    """Where one press's answer goes (D-094, Round 2): the link, the session that pressed, and
    whether it was the update-only one. Equal for two presses from one session, so the controls
    can tell the VaM whose apply ended from the others it kept on "started"."""

    link: VamLink
    session: object
    update_only: bool

    def __call__(self, result: str | None) -> None:
        self.link._answer(self.session, self.update_only, result)
