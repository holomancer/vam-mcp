"""ProviderRegistry: namespacing, trust flooring, reserved ids, replace, provenance, events."""

from __future__ import annotations

import pytest

from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry, RegistrationError
from vam_mcp.transport import (
    PluginManifestRegistered,
    ProviderStalled,
    ProviderUnregistered,
    VamDisconnected,
)


def _decl(
    local_name: str = "do_thing", perm: PermissionClass = PermissionClass.READ
) -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local_name,
        title="t",
        description="d",
        input_schema={"type": "object"},
        declared_permission=perm,
    )


# --- namespacing / provenance --------------------------------------------------------------


def test_register_core_namespaces_and_publishes() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])
    tool = reg.get_tool("vam_core_get_param")
    assert tool is not None
    assert tool.permission is PermissionClass.READ
    assert tool.provider_id == "core"
    assert tool.kind is ProviderKind.CORE
    assert tool.trusted
    assert [t.name for t in reg.list_tools()] == ["vam_core_get_param"]


def test_plugin_permission_floored_and_kind_untrusted() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("peek", PermissionClass.READ)])
    tool = reg.get_tool("vam_plugin_acme_peek")
    assert tool is not None
    assert tool.permission is PermissionClass.DESTRUCTIVE
    assert tool.kind is ProviderKind.PLUGIN
    assert not tool.trusted


def test_adapter_keeps_permission_and_namespace() -> None:
    reg = ProviderRegistry()
    reg.register("vpb", ProviderKind.ADAPTER, [_decl("load", PermissionClass.MUTATE)])
    tool = reg.get_tool("vam_adapter_vpb_load")
    assert tool is not None
    assert tool.permission is PermissionClass.MUTATE
    assert tool.kind is ProviderKind.ADAPTER


def test_core_empty_id_normalizes() -> None:
    reg = ProviderRegistry()
    reg.register("", ProviderKind.CORE, [_decl("ping")])
    assert reg.get_tool("vam_core_ping") is not None
    assert reg.has_provider("core")


def test_output_schema_and_polling_propagate() -> None:
    reg = ProviderRegistry()
    decl = ToolDeclaration(
        local_name="poll",
        title="t",
        description="d",
        input_schema={"type": "object"},
        output_schema={"type": "number"},
        requires_polling=True,
    )
    reg.register("core", ProviderKind.CORE, [decl])
    tool = reg.get_tool("vam_core_poll")
    assert tool is not None
    assert tool.output_schema == {"type": "number"}
    assert tool.requires_polling is True


def test_get_tool_miss_returns_none() -> None:
    assert ProviderRegistry().get_tool("vam_core_nope") is None


# --- collisions / reserved ids / error contract --------------------------------------------


def test_duplicate_provider_rejected() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl()])
    with pytest.raises(RegistrationError, match="already registered"):
        reg.register("acme", ProviderKind.PLUGIN, [_decl()])


def test_reserved_adapter_id_blocks_plugin() -> None:
    reg = ProviderRegistry()  # "vpb" reserved by default
    with pytest.raises(RegistrationError, match="reserved"):
        reg.register("vpb", ProviderKind.PLUGIN, [_decl()])


def test_adapter_id_stays_reserved_after_unregister() -> None:
    reg = ProviderRegistry()
    reg.register("mytool", ProviderKind.ADAPTER, [_decl()])
    reg.unregister("mytool")
    with pytest.raises(RegistrationError, match="reserved"):
        reg.register("mytool", ProviderKind.PLUGIN, [_decl("other")])


def test_duplicate_local_name_within_provider_rejected_atomically() -> None:
    reg = ProviderRegistry()
    with pytest.raises(RegistrationError, match="duplicate tool"):
        reg.register("acme", ProviderKind.PLUGIN, [_decl("x"), _decl("x")])
    assert not reg.has_provider("acme")  # a failed registration must not half-add


def test_bad_provider_id_raises_registration_error_not_bare_valueerror() -> None:
    reg = ProviderRegistry()
    with pytest.raises(RegistrationError):
        reg.register("Bad_Id", ProviderKind.PLUGIN, [_decl()])


def test_plugin_unsafe_declaration_raises_registration_error() -> None:
    reg = ProviderRegistry()
    with pytest.raises(RegistrationError):
        reg.register("acme", ProviderKind.PLUGIN, [_decl("x", PermissionClass.UNSAFE)])


# --- replace / lifecycle -------------------------------------------------------------------


def test_re_register_with_replace_swaps_atomically() -> None:
    changes: list[int] = []
    reg = ProviderRegistry(on_change=lambda: changes.append(1))
    reg.register("acme", ProviderKind.PLUGIN, [_decl("v1")])
    reg.register("acme", ProviderKind.PLUGIN, [_decl("v2")], replace=True)
    assert reg.get_tool("vam_plugin_acme_v1") is None
    assert reg.get_tool("vam_plugin_acme_v2") is not None
    assert len(changes) == 2


def test_plugin_id_reusable_after_unregister() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("a")])
    reg.unregister("acme")
    reg.register("acme", ProviderKind.PLUGIN, [_decl("b")])  # id freed
    assert reg.get_tool("vam_plugin_acme_b") is not None


def test_empty_declarations_registers_provider_and_fires_once() -> None:
    changes: list[int] = []
    reg = ProviderRegistry(on_change=lambda: changes.append(1))
    reg.register("acme", ProviderKind.PLUGIN, [])
    assert reg.has_provider("acme")
    assert reg.list_tools() == []
    assert len(changes) == 1


# --- change callback semantics -------------------------------------------------------------


def test_on_change_fires_on_register_and_unregister() -> None:
    changes: list[int] = []
    reg = ProviderRegistry(on_change=lambda: changes.append(1))
    reg.register("core", ProviderKind.CORE, [_decl()])
    reg.unregister("core")
    assert len(changes) == 2


def test_on_change_observes_post_mutation_state() -> None:
    counts: list[int] = []

    def cb() -> None:
        counts.append(len(reg.list_tools()))

    reg = ProviderRegistry(on_change=cb)
    reg.register("core", ProviderKind.CORE, [_decl("x")])
    reg.clear()
    assert counts == [1, 0]  # callback sees the NEW state (list_changed contract)


def test_clear_on_empty_does_not_fire() -> None:
    changes: list[int] = []
    reg = ProviderRegistry(on_change=lambda: changes.append(1))
    reg.clear()
    assert changes == []


# --- apply_event (wire) --------------------------------------------------------------------


def _opened_registry() -> ProviderRegistry:
    """A registry with a first-party provider registered and the third-party relay opened."""
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping")])
    reg.open_relay()
    return reg


def test_apply_event_register_then_unregister() -> None:
    reg = _opened_registry()
    reg.apply_event(PluginManifestRegistered("acme", (_decl("go"),)))
    tool = reg.get_tool("vam_plugin_acme_go")
    assert tool is not None
    assert tool.kind is ProviderKind.PLUGIN  # wire events are ALWAYS third-party
    reg.apply_event(ProviderUnregistered("acme"))
    assert reg.get_tool("vam_plugin_acme_go") is None


def test_a_stalled_provider_is_withdrawn_like_a_disappearance() -> None:
    # P2-10: a provider that froze VaM's main thread is quarantined in-VaM, so leaving its tools in
    # the catalog would advertise something guaranteed to be refused. Withdraw them to match.
    reg = _opened_registry()
    reg.apply_event(PluginManifestRegistered("acme", (_decl("go"),)))
    assert reg.get_tool("vam_plugin_acme_go") is not None
    reg.apply_event(ProviderStalled("acme", host="4:atom|1:A|plugin#0", elapsed_ms=12000))
    assert reg.get_tool("vam_plugin_acme_go") is None


def test_a_stall_event_cannot_remove_a_first_party_provider() -> None:
    # Same trust rule as every other wire event: the wire may never touch core/adapter.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("x")])
    reg.apply_event(ProviderStalled("core", host="h", elapsed_ms=99999))
    assert reg.get_tool("vam_core_x") is not None


def test_apply_event_re_registration_replaces_not_raises() -> None:
    reg = _opened_registry()
    reg.apply_event(PluginManifestRegistered("acme", (_decl("v1"),)))
    reg.apply_event(PluginManifestRegistered("acme", (_decl("v2"),)))  # must not raise
    assert reg.get_tool("vam_plugin_acme_v1") is None
    assert reg.get_tool("vam_plugin_acme_v2") is not None


def test_apply_event_unregister_unknown_is_noop() -> None:
    reg = ProviderRegistry()
    reg.apply_event(ProviderUnregistered("ghost"))  # must not raise
    assert reg.list_tools() == []


def test_apply_event_cannot_unregister_first_party() -> None:
    # A relayed (untrusted) unregister must never remove core/adapter tools.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("x")])
    reg.apply_event(ProviderUnregistered("core"))
    assert reg.get_tool("vam_core_x") is not None


def test_apply_event_disconnect_clears_and_fires_once() -> None:
    changes: list[int] = []
    reg = ProviderRegistry(on_change=lambda: changes.append(1))
    reg.register("core", ProviderKind.CORE, [_decl()])
    reg.apply_event(VamDisconnected("bye"))
    assert reg.list_tools() == []
    assert len(changes) == 2  # one register + one clear


# --- P2-02: register-first-party-before-relay (D-015 / 19.1) --------------------------------


def test_a_plugin_arriving_before_the_relay_opens_is_refused() -> None:
    # A plugin that loads first cannot register (so it can't squat an adapter id slot, 19.1).
    reg = ProviderRegistry()
    assert not reg.relay_open
    with pytest.raises(RegistrationError):
        reg.apply_event(PluginManifestRegistered("acme", (_decl("go"),)))
    assert reg.list_tools() == []


def test_the_relay_opens_WITHOUT_a_first_party_provider_and_reserved_ids_still_hold() -> None:
    # Phase 5 E-1 (audit 06 C1 break 3): requiring a CORE/ADAPTER provider made the relay
    # unopenable in production -- core is never in the registry, and VPB only when its tag store
    # binds. What actually refuses a squat is the RESERVED-ID set, fixed at construction.
    reg = ProviderRegistry()
    reg.open_relay()
    assert reg.relay_open
    with pytest.raises(RegistrationError):
        reg.apply_event(PluginManifestRegistered("vpb", (_decl("x"),)))


def test_relay_opens_after_first_party_registration() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping")])
    reg.open_relay()
    assert reg.relay_open
    reg.apply_event(PluginManifestRegistered("acme", (_decl("go"),)))  # now accepted
    assert reg.get_tool("vam_plugin_acme_go") is not None


def test_a_plugin_cannot_squat_a_reserved_adapter_id_even_with_the_relay_open() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping")])
    reg.open_relay()
    with pytest.raises(RegistrationError):
        reg.apply_event(PluginManifestRegistered("vpb", (_decl("x"),)))  # vpb is reserved (19.1)


def test_a_plugin_cannot_squat_a_registered_adapters_id() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping")])
    reg.register("myadapter", ProviderKind.ADAPTER, [_decl("adapt")])  # reserves its id
    reg.open_relay()
    with pytest.raises(RegistrationError):
        reg.apply_event(PluginManifestRegistered("myadapter", (_decl("evil"),)))


def test_a_disconnect_clears_providers_but_keeps_the_relay_and_the_reservations() -> None:
    # Phase 5 E-1: re-closing on disconnect meant every reconnect had to re-open it, racing the
    # pump that applies the disconnect. The reservations are what protect first-party ids, and
    # they survive `clear()`.
    reg = ProviderRegistry()
    reg.register("myadapter", ProviderKind.ADAPTER, [_decl("adapt")])
    reg.open_relay()
    reg.apply_event(VamDisconnected("bye"))
    assert reg.relay_open
    reg.apply_event(PluginManifestRegistered("acme", (_decl("go"),)))
    assert reg.get_tool("vam_plugin_acme_go") is not None
    with pytest.raises(RegistrationError):
        reg.apply_event(PluginManifestRegistered("myadapter", (_decl("evil"),)))


def test_core_is_a_provider_via_the_same_register_path() -> None:
    # Structural: core is registered through register() with kind=CORE (no hardcoded core branch);
    # it lands in the flat catalog, vam_core_-namespaced, exactly like any other provider.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])
    tool = reg.get_tool("vam_core_get_param")
    assert tool is not None
    assert tool.kind is ProviderKind.CORE
    assert reg.provider_kind("core") is ProviderKind.CORE
