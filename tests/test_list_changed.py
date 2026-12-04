# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P0-4 (audit 2026-11-12, Phase 3): ``tools/list_changed`` is DELIVERED, in both protocol eras.

It was advertised (legacy) and never sent: nothing in production called the fan-out, and on the
2026-07-28 era the SDK drops list-change notifications outright -- that era delivers them only on a
``subscriptions/listen`` stream, which the hub did not serve (so modern discover said
``listChanged: false``). Every test here uses a REAL change source inside a production-built hub
(a trust grant or revoke, a provider registering), never a synthetic call to the notifier.
"""

from __future__ import annotations

from typing import Any

import anyio
import pytest
from mcp.shared.subscriptions import ToolsListChanged
from mcp.types import ToolListChangedNotification

from vam_mcp.app import HubApp, build_hub
from vam_mcp.list_changed import ToolListNotifier
from vam_mcp.models import ProviderKind, ToolDeclaration
from vam_mcp.server import build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import LEGACY, MODERN, connect

ERAS = pytest.mark.parametrize("mode", [LEGACY, MODERN])
WAIT = 3.0  # seconds; the notifier coalesces over ~50 ms


def _app() -> HubApp:
    app = build_hub(MockVamTransport(), env={}, now=lambda: 0.0)
    # A grant persisted from an earlier run, loaded the way production loads one (`restore`, which
    # does not notify) -- so `_revoke` withdraws a REAL grant rather than a no-op.
    app.trust.restore({"optedIn": {"someone.plugin": "a" * 64}, "quarantined": {}})
    return app


def _grant(app: HubApp) -> None:
    app.trust.opt_in("another.plugin", "a" * 64)


def _revoke(app: HubApp) -> None:
    app.trust.opt_out("someone.plugin")


def _register(app: HubApp) -> None:
    decl = ToolDeclaration(
        local_name="find", title="t", description="d", input_schema={"type": "object"}
    )
    app.registry.register("x", ProviderKind.ADAPTER, [decl])


class _Inbox:
    """A legacy client's message handler that records list-change notifications."""

    def __init__(self) -> None:
        self.count = 0
        self.arrived = anyio.Event()

    async def __call__(self, message: Any) -> None:
        if isinstance(message, ToolListChangedNotification):
            self.count += 1
            self.arrived.set()


async def _received_after(mode: str, change: Any) -> bool:
    """Connect a client in ``mode``, apply ``change`` to the hub, report whether it was told."""
    app = _app()
    att = app.notifier.attach()
    server = build_gated_server(app.router, list_changed=att)
    try:
        if mode == LEGACY:
            inbox = _Inbox()
            async with connect(server, LEGACY, message_handler=inbox) as client:
                await client.list_tools()  # a real client lists right after initialize
                change(app)
                with anyio.move_on_after(WAIT):
                    await inbox.arrived.wait()
                return inbox.arrived.is_set()
        async with connect(server, MODERN) as client:
            async with client.listen(tools_list_changed=True) as sub:
                change(app)
                with anyio.move_on_after(WAIT):
                    async for event in sub:
                        return isinstance(event, ToolsListChanged)
            return False
    finally:
        app.notifier.detach(att)
        await app.queue.aclose()


@ERAS
@pytest.mark.parametrize(
    "change", [_grant, _revoke, _register], ids=["grant", "revoke", "register"]
)
async def test_a_real_hub_change_reaches_the_client(mode: str, change: Any) -> None:
    assert await _received_after(mode, change)


@ERAS
async def test_nothing_is_sent_when_nothing_changed(mode: str) -> None:
    assert not await _received_after(mode, lambda _app: None)


@ERAS
async def test_both_eras_advertise_that_the_tool_list_can_change(mode: str) -> None:
    app = _app()
    att = app.notifier.attach()
    try:
        async with connect(build_gated_server(app.router, list_changed=att), mode) as client:
            tools = client.server_capabilities.tools
    finally:
        app.notifier.detach(att)
        await app.queue.aclose()
    assert tools is not None and tools.list_changed is True


async def test_a_burst_of_changes_is_ONE_notice() -> None:
    app = _app()
    att = app.notifier.attach()
    inbox = _Inbox()
    try:
        async with connect(
            build_gated_server(app.router, list_changed=att), LEGACY, message_handler=inbox
        ) as client:
            await client.list_tools()
            for i in range(5):
                app.trust.opt_in(f"p{i}", "b" * 64)
            # Wait for the first notice (no fixed sleep that a slow machine can outrun), then
            # long enough for a second one to show up if the burst was not coalesced.
            with anyio.fail_after(WAIT):
                await inbox.arrived.wait()
            await anyio.sleep(0.5)  # ten coalescing windows
    finally:
        app.notifier.detach(att)
        await app.queue.aclose()
    assert inbox.count == 1


class _Session:
    def __init__(self, *, dead: bool = False) -> None:
        self.dead = dead
        self.sent = 0

    async def send_tool_list_changed(self) -> None:
        if self.dead:
            raise ConnectionResetError("client went away")
        self.sent += 1


async def test_a_dead_legacy_session_neither_blocks_the_rest_nor_stays() -> None:
    notifier = ToolListNotifier()
    dead, live = notifier.attach(), notifier.attach()
    dead.session, live.session = _Session(dead=True), _Session()
    await notifier.broadcast()
    await notifier.broadcast()
    assert live.session.sent == 2
    assert dead.session is None  # dropped on its first failure, not retried every change


async def test_a_detached_server_is_no_longer_notified() -> None:
    notifier = ToolListNotifier()
    att = notifier.attach()
    session = _Session()
    att.session = session
    notifier.detach(att)
    await notifier.broadcast()
    assert session.sent == 0


def test_a_change_with_no_running_loop_is_harmless() -> None:
    # Offline mutation (the CLI's trust commands) must not raise because no event loop exists.
    ToolListNotifier().changed()


def test_detaching_releases_the_connection() -> None:
    # The shared daemon attaches once per proxy connection for its whole life; a detach that kept
    # the attachment would grow without bound across a long session of reconnects.
    notifier = ToolListNotifier()
    for _ in range(3):
        notifier.detach(notifier.attach())
    kept = notifier.attach()
    assert notifier.connections == 1
    notifier.detach(kept)
    assert notifier.connections == 0


# --- review of P0-4, 2026-11-12 --------------------------------------------------------------


class _Stalled:
    """A client that stopped reading: the send never completes."""

    def __init__(self) -> None:
        self.sent = 0

    async def send_tool_list_changed(self) -> None:
        await anyio.sleep_forever()


async def test_a_stalled_session_does_not_starve_the_others() -> None:
    # Review I1: the daemon's per-connection stream has no buffer and its writer drains with no
    # timeout, so a client that stops reading blocks the send. Sent in turn, that one client held
    # every connection after it hostage for as long as it stayed alive.
    notifier = ToolListNotifier(send_timeout=0.1)
    stalled, live = notifier.attach(), notifier.attach()
    stalled.session, live.session = _Stalled(), _Session()
    with anyio.fail_after(WAIT):
        await notifier.broadcast()
    assert live.session.sent == 1
    assert stalled.session is None  # dropped, not retried on every later change


class _Slow:
    def __init__(self) -> None:
        self.sent = 0
        self.started = anyio.Event()

    async def send_tool_list_changed(self) -> None:
        self.started.set()
        await anyio.sleep(0.2)
        self.sent += 1


async def test_a_change_during_a_broadcast_does_not_cancel_it() -> None:
    # Review I1: `changed()` cancelled the previous task even after it had left its debounce sleep,
    # so a steady trickle of changes could abort every broadcast part-way and tell nobody.
    notifier = ToolListNotifier(coalesce_window=0.01)
    att = notifier.attach()
    slow = _Slow()
    att.session = slow
    notifier.changed()
    with anyio.fail_after(WAIT):
        await slow.started.wait()
    notifier.changed()  # arrives while the first broadcast is sending
    with anyio.move_on_after(WAIT):  # poll, not a fixed sleep a slow machine can outrun
        while slow.sent < 2:
            await anyio.sleep(0.02)
    assert slow.sent == 2


def test_trust_reports_a_change_only_when_a_grant_actually_changed() -> None:
    # Review M2: every stall of a never-granted plugin used to tell every client to re-list.
    from vam_mcp.trust import TrustStore

    store = TrustStore()
    fired: list[int] = []
    store.on_change = lambda: fired.append(1)
    store.opt_out("never.granted")
    assert fired == []
    store.opt_in("p", "h1")
    store.opt_in("p", "h1")  # same version again: nothing changed
    assert len(fired) == 1
    store.opt_in("p", "h2")  # a new version is a change
    store.opt_out("p")
    store.opt_out("p")
    assert len(fired) == 3


async def test_a_pending_notice_is_cancelled_on_close() -> None:
    # Review M5: a coalesced broadcast still pending when the hub stops is cancelled, not left
    # for the loop to destroy ("Task was destroyed but it is pending").
    notifier = ToolListNotifier(coalesce_window=10.0)
    att = notifier.attach()
    session = _Session()
    att.session = session
    notifier.changed()
    await notifier.aclose()
    assert notifier.pending == 0
    assert session.sent == 0


async def test_stalled_sessions_cost_ONE_timeout_not_one_each() -> None:
    # Sent in turn, every stalled client would add a full timeout before the clients behind it
    # heard anything (5 s each in production). Sent together, the whole broadcast costs one.
    # Generous margins (review): together ~1 s, in turn >= 3 s, the bound halfway between.
    notifier = ToolListNotifier(send_timeout=1.0)
    for _ in range(3):
        notifier.attach().session = _Stalled()
    live = notifier.attach()
    live.session = _Session()
    started = anyio.current_time()
    with anyio.fail_after(WAIT):
        await notifier.broadcast()
    assert anyio.current_time() - started < 2.0  # in turn: >= 3.0
    assert live.session.sent == 1


async def test_a_closed_notifier_stays_closed() -> None:
    # Review of P1-3 (M3): a change arriving after `aclose` (a straggling registry event during
    # shutdown) re-armed the timer and started a broadcast on a hub that had stopped.
    notifier = ToolListNotifier(coalesce_window=0.01)
    att = notifier.attach()
    session = _Session()
    att.session = session
    await notifier.aclose()
    notifier.changed()
    assert notifier.pending == 0
    await anyio.sleep(0.1)
    assert session.sent == 0
