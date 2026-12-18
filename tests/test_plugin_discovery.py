# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Phase 5 E-1 (audit 06 C1): third-party plugin tools are DISCOVERED in production.

Nothing in `src/` ever swept for manifests, so the bridge's `manifests` op, `diff_manifests` and
the call routes ran only in hand-assembled scripts
(`scripts/client_and_withdrawal_live.py`). A `PluginDiscovery` service now sweeps on every VaM
attach and after any op that changes the loaded plugins. It feeds
the events through the link's own event queue -- ordered after a pending disconnect -- and keeps
the dispatcher's call routes current.
"""

from __future__ import annotations

import asyncio
from typing import Any

import anyio
import pytest

from tests.test_plugin_identity import SUBJECT, URL, _row
from vam_mcp import runtime
from vam_mcp.app import build_hub
from vam_mcp.operator_config import ENV_SELF_PROVISION
from vam_mcp.plugin_discovery import PluginDiscovery
from vam_mcp.testing import MockVamTransport, plugin_result
from vam_mcp.transport import PluginManifestRegistered, ProviderUnregistered, VamEvent, VamResponse
from vam_mcp.trust_persistence import ENV_TRUST_FILE


def _bridge(rows: list[dict[str, Any]]) -> MockVamTransport:
    """A bridge whose `manifests` op answers with whatever `rows` holds at the time."""
    t = MockVamTransport()

    async def manifests(_a: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"providers": list(rows), "count": len(rows)})

    t.on_call("manifests", manifests)
    return t


class _Sink:
    def __init__(self) -> None:
        self.posted: list[VamEvent] = []
        self.routes: dict[str, dict[str, dict[str, str]]] = {"stale": {"x": {"atom": "x"}}}
        self.full = False  # model the link's bounded queue refusing an event

    def post(self, event: VamEvent) -> bool:
        if self.full:
            return False
        self.posted.append(event)
        return True

    def set_routes(self, routes: dict[str, dict[str, dict[str, str]]]) -> None:
        self.routes = dict(routes)


def _service(transport: Any, sink: _Sink) -> PluginDiscovery:
    # Everything posted counts as registered: a quiet registry, so only real CHANGES post.
    return PluginDiscovery(
        transport, post=sink.post, set_routes=sink.set_routes, is_registered=lambda _pid: True
    )


class TestTheSweep:
    async def test_it_posts_the_registrations_and_sets_the_routes(self) -> None:
        sink = _Sink()
        await _service(_bridge([_row()]), sink).sweep()
        (event,) = sink.posted
        assert isinstance(event, PluginManifestRegistered)
        # The url travels in the route so the bridge can refuse a slot that now runs a different
        # plugin (review of E-1/E-2, I4).
        # One route per loaded copy, by the `instance` a call names it with (spec section 10).
        assert sink.routes == {
            event.provider_id: {
                "Person": {
                    "atom": "Person",
                    "storable": "plugin#0_Echo",
                    "scope": "atom",
                    "url": URL,
                }
            }
        }

    async def test_a_provider_that_is_gone_is_withdrawn_and_its_route_dropped(self) -> None:
        rows = [_row()]
        sink = _Sink()
        service = _service(_bridge(rows), sink)
        await service.sweep()
        registered = sink.posted[0]
        assert isinstance(registered, PluginManifestRegistered)
        rows.clear()
        await service.sweep()
        assert sink.posted[-1] == ProviderUnregistered(provider_id=registered.provider_id)
        assert sink.routes == {}

    @pytest.mark.parametrize("failure", ["raises", "not-ok", "garbage"])
    async def test_a_FAILED_sweep_changes_nothing(self, failure: str) -> None:
        rows = [_row()]
        sink = _Sink()
        t = _bridge(rows)
        service = _service(t, sink)
        await service.sweep()
        routes, posted = dict(sink.routes), len(sink.posted)

        async def broken(_a: dict[str, Any]) -> VamResponse:
            if failure == "raises":
                raise ConnectionResetError("link dropped mid-sweep")
            if failure == "not-ok":
                # A refusal that still carries a shape: reading it would withdraw every plugin.
                return VamResponse(ok=False, content={"providers": []}, error="busy")
            return VamResponse(ok=True, content="not a mapping")

        t.on_call("manifests", broken)
        rows.clear()  # were the sweep to succeed, this would withdraw everything
        await service.sweep()  # never raises
        assert sink.routes == routes
        assert len(sink.posted) == posted


class TestTheTriggers:
    @pytest.mark.parametrize(
        "tool",
        ["vam_core_add_plugin", "vam_core_remove_plugin", "vam_core_reload_plugin"],
    )
    async def test_an_op_that_changes_the_plugins_sweeps_after_it_SUCCEEDS(self, tool: str) -> None:
        app = build_hub(MockVamTransport(), env={}, now=lambda: 0.0, start_queue=False)
        swept: list[int] = []

        async def sweep() -> None:
            swept.append(1)

        app.router.after_plugins_changed = sweep

        async def ok(*_a: Any, **_k: Any) -> VamResponse:
            return VamResponse(ok=True, content={})

        async def failed(*_a: Any, **_k: Any) -> VamResponse:
            return VamResponse(ok=False, content=None, error="no such uid")

        app.dispatcher.dispatch = failed  # type: ignore[method-assign]
        await app.router._dispatch("p", "c", tool, {}, caller=app.router._caller_of("p"))
        assert swept == []
        app.dispatcher.dispatch = ok  # type: ignore[method-assign]
        await app.router._dispatch("p", "c", tool, {}, caller=app.router._caller_of("p"))
        assert swept == [1]

    @pytest.mark.parametrize("op", ["vam_core_load_scene", "vam_core_restore"])
    async def test_a_scene_changing_COMMIT_sweeps_after_it_succeeds(self, op: str) -> None:
        app = build_hub(MockVamTransport(), env={}, now=lambda: 0.0, start_queue=False)
        swept: list[int] = []

        async def sweep() -> None:
            swept.append(1)

        app.router.after_plugins_changed = sweep

        async def commit(*_a: Any, **_k: Any) -> VamResponse:
            return VamResponse(ok=True, content={})

        app.dispatcher.commit_irreversible = commit  # type: ignore[method-assign]
        await app.router._dispatch(
            "p", "c", f"{op}_commit", {"commit_token": "t"}, caller=app.router._caller_of("p")
        )
        assert swept == [1]

    async def test_an_unrelated_op_does_not_sweep(self) -> None:
        app = build_hub(MockVamTransport(), env={}, now=lambda: 0.0, start_queue=False)
        swept: list[int] = []

        async def sweep() -> None:
            swept.append(1)

        app.router.after_plugins_changed = sweep

        async def ok(*_a: Any, **_k: Any) -> VamResponse:
            return VamResponse(ok=True, content={})

        app.dispatcher.dispatch = ok  # type: ignore[method-assign]
        await app.router._dispatch(
            "p", "c", "vam_core_list_plugins", {}, caller=app.router._caller_of("p")
        )
        assert swept == []


# --- the production path: running_hub, the real composition root ------------------------------


async def test_the_PRODUCTION_path_discovers_gates_calls_and_keeps_the_grant(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the audit asked for: no hand-opened relay, no hand-set routes, no injected hash."""
    seen: dict[str, Any] = {}

    class FakeServer:
        sockets = ()

        def close(self) -> None: ...

        async def wait_closed(self) -> None: ...

    async def fake_serve_vam(handler: Any, **kwargs: Any) -> FakeServer:
        seen["on_vam"] = handler
        return FakeServer()

    monkeypatch.setattr(runtime, "serve_vam", fake_serve_vam)
    monkeypatch.setattr(runtime, "attach_coordination", lambda _hub, _env: None)
    env = {ENV_SELF_PROVISION: "false", ENV_TRUST_FILE: str(tmp_path / "trust.json")}

    rows = [_row()]
    vam = _bridge(rows)
    calls: list[dict[str, Any]] = []

    async def ping(_a: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={})  # no VPB: the adapter stays unpublished

    async def plugin_call(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        return plugin_result(args, {"status": "ok", "content": {"text": "HI"}})

    vam.on_call("ping", ping)
    vam.on_call("plugin-call", plugin_call)

    async with runtime.running_hub(env=env, port=0) as running:
        app = running.hub
        # The router's post-op re-sweep is wired to THIS hub's discovery service.
        assert app.router.after_plugins_changed == running.discovery.sweep
        attached = asyncio.create_task(seen["on_vam"](vam))

        async def provider() -> str:
            with anyio.fail_after(10):
                while True:
                    plugins = [p for p in app.registry.list_tools() if "vam_plugin_" in p.name]
                    if plugins:
                        return plugins[0].provider_id
                    await asyncio.sleep(0.01)

        pid = await provider()
        tool = f"vam_plugin_{pid}_echo_upper"
        published = {t.name for t in app.router.published_tools()}
        assert tool not in published  # off by default: invisible

        resolver = app.dispatcher.provider_content_hash
        assert resolver is not None
        app.trust.opt_in(SUBJECT, resolver(pid))
        assert tool in {t.name for t in app.router.published_tools()}

        # A plugin tool is floored to destructive; the user's client asks before it (no arm).
        await app.router.route("p", "c", tool, {"text": "hi"})
        assert calls and calls[-1]["storable"] == "plugin#0_Echo"  # routed to the real host
        assert calls[-1]["url"] == URL  # with the plugin it must still be running (review I4)

        # The plugin leaves the scene (a sweep sees it gone), then comes back.
        rows.clear()
        await running.discovery.sweep()
        with anyio.fail_after(10):
            while app.registry.has_provider(pid):
                await asyncio.sleep(0.01)
        rows.append(_row())
        await running.discovery.sweep()
        with anyio.fail_after(10):
            while not app.registry.has_provider(pid):
                await asyncio.sleep(0.01)
        assert tool in {t.name for t in app.router.published_tools()}  # the grant held

        vam.disconnect()
        await attached


async def test_a_provider_found_WITHOUT_a_url_routes_without_one() -> None:
    # Nothing to verify against: the bridge must not be asked to compare with an empty string.
    sink = _Sink()
    await _service(_bridge([_row(url=None)]), sink).sweep()
    (route,) = sink.routes.values()
    assert "url" not in route


async def test_a_DROPPED_event_is_sent_again_on_the_next_sweep() -> None:
    # Review (minor): the link's event queue is bounded and DROPS when full. The sweep advanced its
    # memory anyway, so a dropped withdrawal was never re-sent and a dead plugin's tool stayed
    # published until the next disconnect.
    rows = [_row()]
    sink = _Sink()
    service = _service(_bridge(rows), sink)
    await service.sweep()
    registered = sink.posted[0]
    assert isinstance(registered, PluginManifestRegistered)
    rows.clear()
    sink.full = True
    await service.sweep()
    assert sink.posted == [registered]  # the withdrawal really was dropped
    sink.full = False
    await service.sweep()
    assert sink.posted[-1] == ProviderUnregistered(provider_id=registered.provider_id)


async def test_an_UNIDENTIFIED_providers_raw_url_is_still_verified_on_every_call() -> None:
    # A SELF:/ url gives no package identity (its grant is slot-keyed, see I3), but the bridge can
    # still refuse a slot that now runs a different plugin -- the very reuse I3 is about.
    sink = _Sink()
    await _service(_bridge([_row(url="SELF:/Custom/Scripts/Tools.cs")]), sink).sweep()
    (routes,) = sink.routes.values()
    (route,) = routes.values()
    assert route["url"] == "SELF:/Custom/Scripts/Tools.cs"
