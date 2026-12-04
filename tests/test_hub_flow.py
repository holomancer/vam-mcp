"""End-to-end seam: VaM events -> resilient pump -> registry -> a callable tool, with zero VaM."""

from __future__ import annotations

import asyncio

from vam_mcp.hub import pump_events
from vam_mcp.models import ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import PluginManifestRegistered, ProviderUnregistered


def _decl(name: str) -> ToolDeclaration:
    return ToolDeclaration(local_name=name, title="t", description="d", input_schema={})


async def test_event_pump_updates_registry_and_clears_on_disconnect() -> None:
    changes: list[int] = []
    reg = ProviderRegistry(on_change=lambda: changes.append(1))
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])  # first-party, in-process
    reg.open_relay()  # first-party registered -> now the third-party relay may accept plugins

    mock = MockVamTransport()
    pump = asyncio.create_task(pump_events(mock, reg))
    mock.emit(PluginManifestRegistered("acme", (_decl("go"),)))
    mock.emit(ProviderUnregistered("acme"))
    mock.disconnect()  # emits VamDisconnected (clears) then ends the stream
    await asyncio.wait_for(pump, timeout=1.0)

    assert reg.list_tools() == []  # disconnect cleared core + everything
    # register core + register acme + unregister acme + clear-on-disconnect
    assert len(changes) == 4


async def test_pump_survives_bad_event_and_applies_the_good_one() -> None:
    # A reserved-id squat raises inside apply_event; the pump must log-and-continue, not die
    # and drop every subsequent (valid) event. on_change snapshots capture state at apply time,
    # before the later disconnect clears everything.
    snapshots: list[list[str]] = []
    reg = ProviderRegistry(on_change=lambda: snapshots.append([t.name for t in reg.list_tools()]))
    reg.register("core", ProviderKind.CORE, [_decl("ping")])  # first-party
    reg.open_relay()
    mock = MockVamTransport()
    pump = asyncio.create_task(pump_events(mock, reg))

    mock.emit(PluginManifestRegistered("vpb", (_decl("x"),)))  # reserved -> raises, no on_change
    mock.emit(PluginManifestRegistered("acme", (_decl("go"),)))  # good -> on_change with acme
    mock.disconnect()
    await asyncio.wait_for(pump, timeout=1.0)

    # the good event landed despite the bad (reserved-id) one
    assert any("vam_plugin_acme_go" in snap for snap in snapshots)


async def test_registered_tool_is_callable_through_transport() -> None:
    reg = ProviderRegistry()
    mock = MockVamTransport()
    mock.set_response("vam_core_get_param", content=0.7)

    reg.register("core", ProviderKind.CORE, [_decl("get_param")])  # first-party, in-process
    tool = reg.get_tool("vam_core_get_param")
    assert tool is not None

    resp = await mock.call(tool.name, {"name": "x"})
    assert resp.ok
    assert resp.content == 0.7
