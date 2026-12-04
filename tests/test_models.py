"""Models: D-009 namespacing + charset, D-005 permission flooring/trust, provenance, hashing."""

from __future__ import annotations

import pytest

from vam_mcp.models import (
    PermissionClass,
    ProviderKind,
    ToolDefinition,
    effective_permission,
    namespace_prefix,
    validate_provider_id,
)


def _tool(name: str, kind: ProviderKind) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        title="t",
        description="d",
        input_schema={},
        permission=PermissionClass.READ,
        provider_id="p",
        kind=kind,
    )


def test_namespace_prefix_per_kind() -> None:
    assert namespace_prefix(ProviderKind.CORE, "core") == "vam_core_"
    assert namespace_prefix(ProviderKind.ADAPTER, "vpb") == "vam_adapter_vpb_"
    assert namespace_prefix(ProviderKind.PLUGIN, "acme") == "vam_plugin_acme_"


def test_plugin_permission_floored_to_destructive() -> None:
    for declared in (PermissionClass.READ, PermissionClass.MUTATE, PermissionClass.DESTRUCTIVE):
        assert effective_permission(ProviderKind.PLUGIN, declared) is PermissionClass.DESTRUCTIVE


def test_plugin_audio_and_network_are_floored_like_any_class() -> None:
    # Pre-launch spec section 3: every plugin tool is gated by the user's client the same way, so a
    # declared audio/network class carries no extra weight server-side.
    for perm in (PermissionClass.AUDIO, PermissionClass.NETWORK_EGRESS):
        assert effective_permission(ProviderKind.PLUGIN, perm) is PermissionClass.DESTRUCTIVE


def test_plugin_cannot_declare_unsafe() -> None:
    with pytest.raises(ValueError, match="unsafe"):
        effective_permission(ProviderKind.PLUGIN, PermissionClass.UNSAFE)


def test_first_party_keeps_declared_permission() -> None:
    assert effective_permission(ProviderKind.CORE, PermissionClass.READ) is PermissionClass.READ
    assert effective_permission(ProviderKind.CORE, PermissionClass.UNSAFE) is PermissionClass.UNSAFE
    assert (
        effective_permission(ProviderKind.ADAPTER, PermissionClass.MUTATE) is PermissionClass.MUTATE
    )


def test_tool_definition_rejects_bad_charset() -> None:
    with pytest.raises(ValueError, match="charset"):
        _tool("vam.core.bad", ProviderKind.CORE)  # dots are illegal per D-009


def test_tool_definition_trusted_reflects_kind() -> None:
    assert _tool("vam_core_x", ProviderKind.CORE).trusted
    assert _tool("vam_adapter_vpb_x", ProviderKind.ADAPTER).trusted
    assert not _tool("vam_plugin_acme_x", ProviderKind.PLUGIN).trusted


def test_tool_definition_is_hashable_by_identity() -> None:
    # frozen + eq=False -> identity hash, so the dict fields don't blow up hashing.
    tool = _tool("vam_core_x", ProviderKind.CORE)
    assert tool in {tool}


def test_validate_provider_id() -> None:
    validate_provider_id("vpb")
    validate_provider_id("acme-tools")
    with pytest.raises(ValueError):
        validate_provider_id("Bad_Id")  # uppercase + underscore not allowed in a slug
