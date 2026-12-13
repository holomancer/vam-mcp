# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Plugin tools appear even when NONE of our tools changed the scene.

Found live 2026-11-13 (Phase 5 exit proof). Discovery swept on VaM ATTACH and after our own
plugin/scene tools -- and nowhere else. On a cold launch VaM attaches before its scene exists (the
bridge answers "SuperController not ready"), so the attach sweep found nothing and nothing swept
again: an opted-in plugin's tool never appeared. The same blind spot covers the user loading a
scene from VaM's own menu, or adding a plugin through VaM's UI -- the ordinary ways a scene changes.

The fix is a periodic re-sweep while VaM is connected. A sweep that changes nothing posts nothing,
so the steady state is one cheap bridge read per interval.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import anyio
import pytest

from tests.test_plugin_discovery import _bridge, _service, _Sink
from tests.test_plugin_identity import _row
from vam_mcp import runtime
from vam_mcp.operator_config import ENV_SELF_PROVISION
from vam_mcp.plugin_discovery import PluginDiscovery
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import PluginManifestRegistered, VamResponse
from vam_mcp.trust_persistence import ENV_TRUST_FILE


def _always(_pid: str) -> bool:
    return True


async def _until(predicate: Any, timeout: float = 5.0) -> None:
    with anyio.fail_after(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class TestThePeriodicSweep:
    async def test_a_plugin_that_appears_WITHOUT_any_trigger_is_found(self) -> None:
        rows: list[dict[str, Any]] = []  # the scene has no plugin yet
        sink = _Sink()
        service = _service(_bridge(rows), sink)
        loop = asyncio.create_task(service.run_periodic(0.01, connected=lambda: True))
        try:
            await asyncio.sleep(0.05)
            assert sink.posted == []
            rows.append(_row())  # the user loads a scene with the plugin, from VaM's own menu
            await _until(lambda: any(isinstance(e, PluginManifestRegistered) for e in sink.posted))
        finally:
            loop.cancel()

    async def test_it_does_NOT_sweep_while_VaM_is_away(self) -> None:
        bridge = _bridge([_row()])
        service = _service(bridge, _Sink())
        loop = asyncio.create_task(service.run_periodic(0.01, connected=lambda: False))
        await asyncio.sleep(0.1)
        loop.cancel()
        assert [tool for tool, _ in bridge.sent_frames if tool == "manifests"] == []

    async def test_a_steady_state_posts_NOTHING(self) -> None:
        sink = _Sink()
        service = _service(_bridge([_row()]), sink)
        loop = asyncio.create_task(service.run_periodic(0.01, connected=lambda: True))
        try:
            await _until(lambda: len(sink.posted) == 1)
            await asyncio.sleep(0.1)  # many more sweeps of the same scene
            assert len(sink.posted) == 1
        finally:
            loop.cancel()

    async def test_a_provider_the_REGISTRY_lost_is_registered_again(self) -> None:
        # Posting only CHANGES must not strand a plugin the registry dropped behind discovery's
        # back: a VaM disconnect wipes every provider while discovery still remembers them, and the
        # reconnect's sweep sees "nothing changed". The registry is the source of truth.
        registered: set[str] = set()
        sink = _Sink()
        service = PluginDiscovery(
            _bridge([_row()]),
            post=sink.post,
            set_routes=sink.set_routes,
            is_registered=lambda pid: pid in registered,
        )
        await service.sweep()
        (first,) = sink.posted
        assert isinstance(first, PluginManifestRegistered)
        registered.add(first.provider_id)  # the pump applied it
        await service.sweep()
        assert len(sink.posted) == 1  # present and unchanged: quiet
        registered.clear()  # VaM dropped; the registry withdrew everything
        await service.sweep()
        assert len(sink.posted) == 2
        again = sink.posted[-1]
        assert isinstance(again, PluginManifestRegistered)
        assert (again.provider_id, again.subject) == (first.provider_id, first.subject)

    async def test_a_CHANGED_manifest_is_re_registered(self) -> None:
        rows = [_row()]
        sink = _Sink()
        service = _service(_bridge(rows), sink)
        await service.sweep()
        rows[0] = _row(url=rows[0]["url"].replace(".12:", ".13:"))  # a version bump, same id
        await service.sweep()
        assert len(sink.posted) == 2
        second = sink.posted[-1]
        assert isinstance(second, PluginManifestRegistered) and second.version == "13"

    async def test_a_sweep_whose_link_DROPPED_before_its_posts_changes_nothing(self) -> None:
        # Review Minor 4: the reply arrives, VaM drops, and the posts land AFTER the disconnect in
        # the queue -- publishing tools with no VaM behind them until it returns.
        bridge = MockVamTransport()

        async def manifests(_a: dict[str, Any]) -> VamResponse:
            bridge.disconnect()
            return VamResponse(ok=True, content={"providers": [_row()]})

        bridge.on_call("manifests", manifests)
        sink = _Sink()
        assert await _service(bridge, sink).sweep() is None
        assert sink.posted == []
        assert sink.routes == {"stale": {"x": {"atom": "x"}}}  # untouched

    async def test_a_FORCED_sweep_re_posts_what_is_unchanged(self) -> None:
        # Review Minor 3: the attach sweep can run before a queued VamDisconnected is applied, see
        # "registered and unchanged", post nothing -- and then the disconnect wipes it. The attach
        # sweep is forced, as every sweep was before the change filter.
        sink = _Sink()
        service = PluginDiscovery(
            _bridge([_row()]), post=sink.post, set_routes=sink.set_routes, is_registered=_always
        )
        await service.sweep()
        await service.sweep()
        assert len(sink.posted) == 1
        await service.sweep(force=True)
        assert len(sink.posted) == 2

    async def test_the_BRIDGES_own_cost_is_what_gets_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Review Minor 11: the hub's round trip includes frame-queue latency; only the bridge can
        # say what a sweep cost VaM's main thread.
        bridge = MockVamTransport()
        bridge.set_response(
            "manifests", {"providers": [], "scanned": {"managers": 1, "elapsedMs": "3.25"}}
        )
        caplog.set_level(logging.INFO, logger="vam_mcp.plugin_discovery")
        await _service(bridge, _Sink()).sweep()
        assert any("3.25 ms in VaM" in r.getMessage() for r in caplog.records), [
            r.getMessage() for r in caplog.records
        ]

    async def test_the_BepInEx_pass_cost_is_logged_beside_the_total(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # App scope: the BepInEx plugin pass has its own budget (under 2 ms), so its share of the
        # sweep is logged on its own, not only inside the total.
        bridge = MockVamTransport()
        bridge.set_response(
            "manifests", {"providers": [], "scanned": {"elapsedMs": "3.25", "appMs": "0.4"}}
        )
        caplog.set_level(logging.INFO, logger="vam_mcp.plugin_discovery")
        await _service(bridge, _Sink()).sweep()
        assert any("0.4 ms of it on BepInEx plugins" in r.getMessage() for r in caplog.records), [
            r.getMessage() for r in caplog.records
        ]

    async def test_a_REPEATED_failure_is_logged_once_not_every_interval(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # VaM still loading answers "not ready" for a minute; an INFO line every interval would
        # bury the log the operator reads to find out why their tool is missing.
        bridge = MockVamTransport()
        bridge.set_response("manifests", {"error": "SuperController not ready"}, ok=False)
        service = _service(bridge, _Sink())
        caplog.set_level(logging.INFO, logger="vam_mcp.plugin_discovery")
        loop = asyncio.create_task(service.run_periodic(0.01, connected=lambda: True))
        try:
            await _until(lambda: len([t for t, _ in bridge.sent_frames if t == "manifests"]) >= 5)
        finally:
            loop.cancel()
        infos = [r for r in caplog.records if r.levelno >= logging.INFO]
        assert len(infos) == 1, [r.getMessage() for r in infos]

    async def test_a_sweep_that_RAISES_does_not_end_the_loop(self) -> None:
        # Raised from INSIDE sweep() past its own guards (a hub callback), so only the loop's guard
        # stands between one bad sweep and discovery ending for the rest of the session.
        rows: list[dict[str, Any]] = []
        sink = _Sink()
        raised = 0

        def set_routes(routes: dict[str, dict[str, dict[str, str]]]) -> None:
            nonlocal raised
            if raised == 0:
                raised += 1
                raise RuntimeError("boom")
            sink.set_routes(routes)

        service = PluginDiscovery(
            _bridge(rows), post=sink.post, set_routes=set_routes, is_registered=_always
        )
        loop = asyncio.create_task(service.run_periodic(0.01, connected=lambda: True))
        try:
            await _until(lambda: raised == 1)
            rows.append(_row())
            await _until(lambda: bool(sink.posted))
        finally:
            loop.cancel()


def _production(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], Any]:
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
    monkeypatch.setattr(runtime, "PLUGIN_RESWEEP_SEC", 0.02)
    env = {ENV_SELF_PROVISION: "false", ENV_TRUST_FILE: str(tmp_path / "trust.json")}
    return seen, env


def _has_plugin_tool(app: Any) -> bool:
    return any("vam_plugin_" in p.name for p in app.registry.list_tools())


async def test_the_PRODUCTION_hub_brings_a_plugin_BACK_after_VaM_reconnects(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disconnect wipes the registry while discovery still remembers the plugin. The reconnect's
    sweep sees "unchanged" -- so without asking the registry, the tool would never come back."""
    seen, env = _production(tmp_path, monkeypatch)
    async with runtime.running_hub(env=env, port=0) as running:
        app = running.hub
        first = _bridge([_row()])
        first.set_response("ping", {})
        attached = asyncio.create_task(seen["on_vam"](first))
        await _until(lambda: _has_plugin_tool(app))
        first.disconnect()  # VaM restarts
        await attached
        await _until(lambda: not _has_plugin_tool(app))
        second = _bridge([_row()])  # the same scene, the same plugin
        second.set_response("ping", {})
        again = asyncio.create_task(seen["on_vam"](second))
        try:
            await _until(lambda: _has_plugin_tool(app))
        finally:
            second.disconnect()
            await again


async def test_a_reconnect_RACING_its_own_disconnect_still_keeps_the_plugin(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Minor 3: the new connection's sweep can run while the OLD connection's disconnect is
    still queued. The registry still has the plugin, so an unforced sweep posts nothing -- and the
    disconnect, applied next, wipes it. The attach sweep is forced so it re-posts behind it."""
    from vam_mcp.link import VamLink
    from vam_mcp.transport import VamDisconnected

    seen, env = _production(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, "PLUGIN_RESWEEP_SEC", 3600.0)  # no periodic rescue in this test
    gate = asyncio.Event()
    gate.set()
    held = asyncio.Event()
    real_events = VamLink.events

    async def gated(self: VamLink) -> Any:
        async for event in real_events(self):
            if isinstance(event, VamDisconnected) and not gate.is_set():
                held.set()
                await gate.wait()  # the pump has NOT applied the disconnect yet
            yield event

    monkeypatch.setattr(VamLink, "events", gated)

    async with runtime.running_hub(env=env, port=0) as running:
        app = running.hub
        first = _bridge([_row()])
        first.set_response("ping", {})
        attached = asyncio.create_task(seen["on_vam"](first))
        await _until(lambda: _has_plugin_tool(app))

        gate.clear()
        first.disconnect()
        await attached
        await asyncio.wait_for(held.wait(), 5.0)
        assert _has_plugin_tool(app)  # the disconnect is queued, not applied

        second = _bridge([_row()])
        second.set_response("ping", {})
        again = asyncio.create_task(seen["on_vam"](second))
        try:
            await _until(lambda: len([t for t, _ in second.sent_frames if t == "manifests"]) >= 1)
            await asyncio.sleep(0.05)  # the attach sweep has posted (or not)
            gate.set()  # now the old disconnect is applied, then whatever the sweep posted
            await asyncio.sleep(0.2)
            assert _has_plugin_tool(app), "the reconnect's plugin was wiped by the old disconnect"
        finally:
            second.disconnect()
            await again


async def test_the_PRODUCTION_hub_finds_a_plugin_from_a_scene_loaded_IN_VAM(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through `running_hub`: attach while VaM is still loading, then the scene appears."""
    seen, env = _production(tmp_path, monkeypatch)

    ready = False
    rows = [_row()]
    vam = MockVamTransport()

    async def manifests(_a: dict[str, Any]) -> VamResponse:
        if not ready:  # exactly what the live bridge said at attach
            return VamResponse(ok=False, content=None, error="SuperController not ready")
        return VamResponse(ok=True, content={"providers": list(rows)})

    vam.on_call("manifests", manifests)
    vam.set_response("ping", {})

    async with runtime.running_hub(env=env, port=0) as running:
        app = running.hub
        attached = asyncio.create_task(seen["on_vam"](vam))
        try:
            await asyncio.sleep(0.1)  # the attach sweep has run and found nothing usable
            assert not [p for p in app.registry.list_tools() if "vam_plugin_" in p.name]
            ready = True  # VaM finishes loading its scene; no tool of ours was called
            await _until(lambda: _has_plugin_tool(app))
        finally:
            vam.disconnect()
            await attached
