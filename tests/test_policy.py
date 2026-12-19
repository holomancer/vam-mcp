"""Server-side safety policy: the target deny list and invoke-flooring.

The MCP client is the only human gate, so nothing here holds or checks a grant.
"""

from __future__ import annotations

import pytest

from vam_mcp.errors import D011Category
from vam_mcp.models import (
    PermissionClass,
    ProviderKind,
    ToolDefinition,
    effective_permission,
)
from vam_mcp.policy import (
    PolicyEngine,
    TargetDenyList,
    WriteTarget,
    invoke_target_permission,
)


def _tool(perm: PermissionClass, kind: ProviderKind, provider: str, name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        title="",
        description="",
        input_schema={"type": "object"},
        permission=perm,
        provider_id=provider,
        kind=kind,
    )


# --- the target deny list ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "storable,param",
    [
        ("UserPreferences", "enablePlugins"),
        ("UserPreferences", "allowPluginsNetworkAccess"),
        ("UserPreferences", "alwaysAllowPluginsDownloadedFromHub"),
        ("userpreferences", "ENABLEPLUGINS"),  # case-insensitive
        ("SomeOtherStorable", "enablePlugins"),  # param-keyed -> denied via ANY storable path
        ("UserPreferences", "termsOfUseAccepted"),  # terms-accept: VaM's own name
    ],
)
def test_security_prefs_are_write_denied(storable: str, param: str) -> None:
    reason = TargetDenyList().denies(WriteTarget(storable, param))
    assert reason is not None


def test_browser_url_is_left_to_the_bridges_url_rule() -> None:
    # A browser's address is the url param BrowserGUI.url, and the bridge's url rule refuses a web
    # address in any url param. A rule here on a STORABLE's name would only refuse a plugin whose id
    # happens to carry "webpanel".
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("BrowserGUI", "url")) is None
    assert deny.denies(WriteTarget("plugin#0_WebPanelHelper", "url")) is None
    assert deny.denies(WriteTarget("WebBrowser", "url")) is None


def test_a_bridge_token_param_is_write_denied() -> None:
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("ClaudeBridge", "bridgeToken")) is not None
    assert deny.denies(WriteTarget("anything", "BridgeToken")) is not None


def test_the_users_own_claudebridge_plugin_and_atoms_are_writable() -> None:
    # The bridge registers no storable (the token is a file outside Saves), so a match on a bridge's
    # name would only block the user's own plugins, storables and atoms that carry it.
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("claude_bridge", "port")) is None
    assert deny.denies(WriteTarget("plugin#0_ClaudeBridge", "enabled")) is None
    assert deny.denies(WriteTarget("ClaudeBridgeLamp", "on")) is None


def test_narrowed_token_match_does_not_false_deny_legit_targets() -> None:
    # The token match is exact and there is no browser match, so an unrelated target that only looks
    # like one is not denied.
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("SomePlugin_AuthToken", "value")) is None
    assert deny.denies(WriteTarget("WebPanelDecoration", "color")) is None


def test_audio_master_is_NOT_target_denied() -> None:
    # Audio output state is routed to its own tool by the dispatcher, not denied here.
    # (tests/test_audio_output_tool.py pins the routing.)
    assert TargetDenyList().denies(WriteTarget("UserPreferences", "masterVolume")) is None


def test_ordinary_param_is_not_denied() -> None:
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("Person", "scale")) is None
    assert deny.denies(WriteTarget("Person#control", "position")) is None


def test_a_denied_target_is_refused() -> None:
    # Root of trust: a security pref is refused. authorize is not told the op's class, so a target
    # is denied whatever the op declared.
    decision = PolicyEngine().authorize(WriteTarget("UserPreferences", "enablePlugins"))
    assert not decision.allowed
    assert decision.category is D011Category.PERMISSION_DENIED


def test_an_ordinary_target_is_allowed_with_no_grant() -> None:
    # The user's MCP client is the gate, not this module.
    assert PolicyEngine().authorize(WriteTarget("Person", "scale")).allowed


def test_no_target_and_no_package_is_allowed() -> None:
    assert PolicyEngine().authorize(None).allowed


# --- invoke-flooring (no laundering) -----------------------------------------------------------


def test_invoke_inherits_a_floored_plugin_target_class() -> None:
    # A third-party plugin tool that self-declared read is floored to destructive; vam_invoke must
    # enforce THAT, never launder it back down to a weaker class.
    floored = effective_permission(ProviderKind.PLUGIN, PermissionClass.READ)
    assert floored is PermissionClass.DESTRUCTIVE
    target = _tool(floored, ProviderKind.PLUGIN, "acme", "vam_plugin_acme_go")
    assert invoke_target_permission(target) is PermissionClass.DESTRUCTIVE


def test_invoke_preserves_a_core_read_target_class() -> None:
    target = _tool(PermissionClass.READ, ProviderKind.CORE, "core", "vam_core_get_param")
    assert invoke_target_permission(target) is PermissionClass.READ


def test_invoke_refloors_a_mis_floored_plugin_definition() -> None:
    # ToolDefinition does NOT validate the class, so a kind=PLUGIN/permission=read object is
    # constructible. invoke_target_permission must re-apply the floor, never trust the field.
    mis_floored = _tool(PermissionClass.READ, ProviderKind.PLUGIN, "acme", "vam_plugin_acme_go")
    assert invoke_target_permission(mis_floored) is PermissionClass.DESTRUCTIVE


# --- the deny list matches exact names ---------------------------------------------------------


def test_a_name_variant_is_a_plugins_own_param_not_a_security_pref() -> None:
    # VaM's own setters for its plugin settings refuse a call from an MVRScript plugin, so a
    # plugin's own "setEnablePlugins" cannot change them, and a substring match would only refuse
    # plugins' own params. (VaM's web browser and Hub setters do not refuse one: see SECURITY.md.
    # They are not on the deny list.)
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("UserPreferences", "setEnablePlugins")) is None
    assert deny.denies(WriteTarget("Session", "EnablePluginsAction")) is None
    assert deny.denies(WriteTarget("UserPreferences", "enablePlugins")) is not None


def test_a_security_pref_is_denied_through_an_atoms_storable() -> None:
    # The root of trust is keyed on the param, so the storable's name does not matter.
    root = WriteTarget(storable="AtomControl", param="enablePlugins")
    assert TargetDenyList().denies(root) is not None
