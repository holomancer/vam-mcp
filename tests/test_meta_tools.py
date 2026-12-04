"""P1-15 hub meta-tools: list_capabilities / list_tools / invoke (no laundering) / health."""

from __future__ import annotations

import pytest

from vam_mcp.meta_tools import (
    CapabilityLevel,
    MetaToolError,
    health,
    invoke,
    invoke_permission,
    list_capabilities,
    list_tools,
    refresh_tools,
)
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import PluginManifestRegistered, VamResponse, VamUnavailable


def _allow(_name: str, _permission: PermissionClass) -> None:
    """A no-op authorize gate (never blocks) for dispatch tests."""


def _decl(
    local_name: str,
    *,
    title: str = "",
    description: str = "",
    permission: PermissionClass = PermissionClass.READ,
) -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local_name,
        title=title,
        description=description,
        input_schema={"type": "object"},
        declared_permission=permission,
    )


def _registry_with_core_and_plugin() -> ProviderRegistry:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("get_param"), _decl("set_param")])
    reg.register("acme", ProviderKind.PLUGIN, [_decl("go", description="turns the lights on")])
    return reg


# --- list_capabilities -------------------------------------------------------------------------


def test_list_capabilities_summarizes_each_provider() -> None:
    caps = list_capabilities(_registry_with_core_and_plugin())
    by_id = {c.provider_id: c for c in caps}
    assert by_id["core"].kind is ProviderKind.CORE
    assert by_id["core"].tool_count == 2
    assert by_id["acme"].kind is ProviderKind.PLUGIN
    assert by_id["acme"].tool_count == 1


def test_list_capabilities_keyword_filters_by_provider() -> None:
    caps = list_capabilities(_registry_with_core_and_plugin(), keyword="acm")
    assert [c.provider_id for c in caps] == ["acme"]


# --- list_tools / refresh_tools ----------------------------------------------------------------


def test_list_tools_returns_all_with_resolved_permission() -> None:
    tools = list_tools(_registry_with_core_and_plugin())
    names = {t.name for t in tools}
    assert names == {"vam_core_get_param", "vam_core_set_param", "vam_plugin_acme_go"}
    plugin = next(t for t in tools if t.name == "vam_plugin_acme_go")
    assert plugin.permission is PermissionClass.DESTRUCTIVE  # floored, not the declared read


def test_list_tools_filters_by_provider() -> None:
    tools = list_tools(_registry_with_core_and_plugin(), provider="acme")
    assert [t.name for t in tools] == ["vam_plugin_acme_go"]


def test_list_tools_filters_by_keyword_over_name_title_description() -> None:
    tools = list_tools(_registry_with_core_and_plugin(), keyword="lights")  # in the description
    assert [t.name for t in tools] == ["vam_plugin_acme_go"]
    assert list_tools(_registry_with_core_and_plugin(), keyword="get_param")[0].name.endswith(
        "get_param"
    )


def test_refresh_tools_snapshots_the_whole_catalog() -> None:
    reg = _registry_with_core_and_plugin()
    assert len(refresh_tools(reg)) == 3


# --- invoke (generic dispatch, no laundering) --------------------------------------------------


async def test_invoke_dispatches_to_the_transport() -> None:
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    transport.set_response("vam_plugin_acme_go", content="done")
    resp = await invoke(reg, transport, "vam_plugin_acme_go", {"x": 1}, authorize=_allow)
    assert resp.ok
    assert resp.content == "done"


async def test_invoke_of_an_unknown_tool_raises() -> None:
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    with pytest.raises(MetaToolError):
        await invoke(reg, transport, "vam_plugin_acme_nope", {}, authorize=_allow)


async def test_a_raising_authorize_blocks_the_dispatch() -> None:
    # The core security behavior: a deny (raise) must stop the transport call entirely.
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    reached: list[str] = []

    async def handler(_args: dict[str, object]) -> VamResponse:
        reached.append("called")  # only runs if the transport is actually reached
        return VamResponse(ok=True)

    transport.on_call("vam_plugin_acme_go", handler)

    def deny(_name: str, _permission: PermissionClass) -> None:
        raise PermissionError("blocked")

    with pytest.raises(PermissionError):
        await invoke(reg, transport, "vam_plugin_acme_go", {}, authorize=deny)
    assert reached == []  # the handler never ran -> transport not reached


async def test_invoke_rejects_an_async_authorize_before_dispatch() -> None:
    # MAJOR-2: an async gate would never run; reject it rather than dispatch ungated.
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    transport.set_response("vam_plugin_acme_go", content="x")

    async def async_gate(_name: str, _permission: PermissionClass) -> None:
        return None

    with pytest.raises(MetaToolError):
        await invoke(reg, transport, "vam_plugin_acme_go", {}, authorize=async_gate)  # type: ignore[arg-type]


async def test_invoke_propagates_a_transport_error() -> None:
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    transport.disconnect()  # link down -> transport.call raises VamUnavailable
    with pytest.raises(VamUnavailable):
        await invoke(reg, transport, "vam_plugin_acme_go", {}, authorize=_allow)


def test_invoke_permission_is_the_targets_floored_class() -> None:
    reg = _registry_with_core_and_plugin()
    # a plugin tool that self-declared read is enforced as destructive, never laundered
    assert invoke_permission(reg, "vam_plugin_acme_go") is PermissionClass.DESTRUCTIVE
    assert invoke_permission(reg, "vam_core_get_param") is PermissionClass.READ


async def test_invoke_hands_the_guardrail_the_targets_floored_class() -> None:
    # End-to-end no-laundering: the authorize hook must see the TARGET's destructive class, never
    # vam_invoke's own weaker class (Security NEW-3).
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    transport.set_response("vam_plugin_acme_go", content="ok")
    seen: dict[str, PermissionClass] = {}

    def authorize(name: str, permission: PermissionClass) -> None:
        seen[name] = permission

    await invoke(reg, transport, "vam_plugin_acme_go", {}, authorize=authorize)
    assert seen["vam_plugin_acme_go"] is PermissionClass.DESTRUCTIVE


# --- health ------------------------------------------------------------------------------------


def test_health_reports_counts_and_queue_depth() -> None:
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    h = health(reg, transport, queue_depth=3)
    assert h.vam_connected
    assert h.provider_count == 2
    assert h.tool_count == 3
    assert h.queue_depth == 3


def test_health_capability_level_is_truthful_to_the_catalog() -> None:
    reg = ProviderRegistry()
    transport = MockVamTransport()
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])
    assert health(reg, transport).capability_level is CapabilityLevel.CORE  # core only
    reg.register("acme", ProviderKind.PLUGIN, [_decl("go")])
    assert health(reg, transport).capability_level is CapabilityLevel.EXTENDED  # a plugin present
    transport.disconnect()
    assert health(reg, transport).capability_level is CapabilityLevel.DISCONNECTED  # link down


def test_health_disconnected_overrides_a_populated_catalog() -> None:
    # Truthfulness: even with providers registered, a dropped link means nothing is invocable.
    reg = _registry_with_core_and_plugin()
    transport = MockVamTransport()
    transport.disconnect()
    assert health(reg, transport).capability_level is CapabilityLevel.DISCONNECTED


def test_adapter_only_catalog_is_core_level() -> None:
    reg = ProviderRegistry()
    reg.register("vpb", ProviderKind.ADAPTER, [_decl("load")])
    assert health(reg, MockVamTransport()).capability_level is CapabilityLevel.CORE


def test_a_zero_tool_provider_still_counts() -> None:
    # A provider that advertised an empty manifest must still appear (registry-derived, not tools).
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])
    reg.register("acme", ProviderKind.PLUGIN, [])  # zero tools
    assert health(reg, MockVamTransport()).provider_count == 2
    assert {c.provider_id for c in list_capabilities(reg)} == {"core", "acme"}
    # ...and its presence still lifts the level to EXTENDED (a plugin registered).
    assert health(reg, MockVamTransport()).capability_level is CapabilityLevel.EXTENDED


def test_filters_that_match_nothing_return_empty() -> None:
    reg = _registry_with_core_and_plugin()
    assert list_tools(reg, provider="nonexistent") == []
    assert list_tools(reg, keyword="zzz-no-such") == []
    assert list_capabilities(reg, keyword="zzz") == []


def test_empty_keyword_matches_everything() -> None:
    # Documented behavior: "" behaves as no filter (same as None), not match-nothing.
    reg = _registry_with_core_and_plugin()
    assert len(list_tools(reg, keyword="")) == 3


# --- D-018: generic-dispatch fallback (a tool added without list_changed is still reachable) ----


async def test_a_tool_added_after_the_initial_list_is_reachable_without_list_changed() -> None:
    # Backs the D-018 decision to defer wire-level list_changed: a client that never gets a
    # list_changed notification still reaches a dynamically-registered tool via generic dispatch.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])
    reg.open_relay()
    assert {t.name for t in list_tools(reg)} == {"vam_core_get_param"}  # initial snapshot

    # A plugin registers LATER (no list_changed emitted to a hypothetical HTTP client).
    reg.apply_event(PluginManifestRegistered("acme", (_decl("go", description="d"),)))
    # refresh_tools / list_tools re-snapshot from the live registry -> the new tool is listed...
    assert "vam_plugin_acme_go" in {t.name for t in list_tools(reg)}
    assert "vam_plugin_acme_go" in {t.name for t in refresh_tools(reg)}
    # ...and invocable through the generic dispatch, with its floored class enforced.
    transport = MockVamTransport()
    transport.set_response("vam_plugin_acme_go", content="ran")
    resp = await invoke(reg, transport, "vam_plugin_acme_go", {}, authorize=_allow)
    assert resp.content == "ran"
