"""P1-08 safety spine: the Tier-0/1 target-deny and invoke-flooring.

(The arm and its state machine were removed, pre-launch spec section 2: the MCP client is the only
human gate.)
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


# --- Tier-0/1 target-deny ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "storable,param",
    [
        ("UserPreferences", "enablePlugins"),
        ("UserPreferences", "allowPluginsNetworkAccess"),
        ("UserPreferences", "alwaysAllowPluginsDownloadedFromHub"),
        ("userpreferences", "ENABLEPLUGINS"),  # case-insensitive
        ("SomeOtherStorable", "enablePlugins"),  # param-keyed -> denied via ANY storable path
        ("UserPreferences", "termsOfUseAccepted"),  # terms-accept: the real name (6c)
    ],
)
def test_security_prefs_are_write_denied(storable: str, param: str) -> None:
    reason = TargetDenyList().denies(WriteTarget(storable, param))
    assert reason is not None


def test_browser_url_is_left_to_the_bridges_url_rule() -> None:
    # Refusal audit phase 2 (D-053): the old rule matched a STORABLE named like the atom type, and
    # a browser's address is BrowserGUI.url (live probe 2026-11-18), so it never fired on a real
    # browser while refusing any plugin storable that happened to carry "webpanel" in its id. The
    # bridge's url rule refuses a web address in any url param, BrowserGUI's included.
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("BrowserGUI", "url")) is None
    assert deny.denies(WriteTarget("plugin#0_WebPanelHelper", "url")) is None
    assert deny.denies(WriteTarget("WebBrowser", "url")) is None


def test_a_bridge_token_param_is_write_denied() -> None:
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("ClaudeBridge", "bridgeToken")) is not None
    assert deny.denies(WriteTarget("anything", "BridgeToken")) is not None


def test_the_users_own_claudebridge_plugin_and_atoms_are_writable() -> None:
    # Refusal audit phase 6a (#15): neither bridge registers a storable (the token is a file
    # outside Saves), so the old substring match only blocked the user's legacy ClaudeBridge
    # MVRScript and any atom or storable whose name held "claude_bridge".
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("claude_bridge", "port")) is None
    assert deny.denies(WriteTarget("plugin#0_ClaudeBridge", "enabled")) is None
    assert deny.denies(WriteTarget("ClaudeBridgeLamp", "on")) is None


def test_narrowed_token_match_does_not_false_deny_legit_targets() -> None:
    # MINOR-3: the token/browser matches are narrowed so an unrelated atom is not blanket-denied.
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("SomePlugin_AuthToken", "value")) is None
    assert deny.denies(WriteTarget("WebPanelDecoration", "color")) is None


def test_audio_master_is_NOT_target_denied_since_D048() -> None:
    # D-048: audio output state is routed to its own tool by the dispatcher, not denied here.
    # (tests/test_audio_output_tool.py pins the routing.)
    assert TargetDenyList().denies(WriteTarget("UserPreferences", "masterVolume")) is None


def test_ordinary_param_is_not_denied() -> None:
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("Person", "scale")) is None
    assert deny.denies(WriteTarget("Person#control", "position")) is None


def test_a_denied_target_is_refused() -> None:
    # Root of trust: a security pref is refused. The op's class no longer reaches authorize at all
    # (the arm is gone), so a target is denied whatever the op declared.
    decision = PolicyEngine().authorize(WriteTarget("UserPreferences", "enablePlugins"))
    assert not decision.allowed
    assert decision.category is D011Category.PERMISSION_DENIED


def test_an_ordinary_target_is_allowed_with_no_grant() -> None:
    # No arm: the user's MCP client is the gate (pre-launch spec section 2).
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
    # MAJOR-3: ToolDefinition does NOT validate the class, so a kind=PLUGIN/permission=read object
    # is constructible. invoke_target_permission must re-apply the floor, never trust the field.
    mis_floored = _tool(PermissionClass.READ, ProviderKind.PLUGIN, "acme", "vam_plugin_acme_go")
    assert invoke_target_permission(mis_floored) is PermissionClass.DESTRUCTIVE


# --- structural invariants (review-hardening) --------------------------------------------------


def test_a_name_variant_is_a_plugins_own_param_not_a_security_pref() -> None:
    # Refusal audit phase 6c (#12): MAJOR-2 feared the same effect reached as an ACTION. The IL:
    # the setters of the deny-listed names (enablePlugins, allowPluginsNetworkAccess,
    # alwaysAllowPluginsDownloadedFromHub; termsOfUseAccepted) call
    # FileManager.AssertNotCalledFromPlugin, so a plugin's own "setEnablePlugins" cannot change
    # them; the substring match only refused plugins' own params. (The web/Hub setters do not
    # assert, and were never deny-listed: a residual recorded in SECURITY.md.)
    deny = TargetDenyList()
    assert deny.denies(WriteTarget("UserPreferences", "setEnablePlugins")) is None
    assert deny.denies(WriteTarget("Session", "EnablePluginsAction")) is None
    assert deny.denies(WriteTarget("UserPreferences", "enablePlugins")) is not None


def test_d048_the_rest_of_the_deny_list_is_untouched() -> None:
    # Removing the audio rule took nothing else with it: the root of trust still holds.
    root = WriteTarget(storable="AtomControl", param="enablePlugins")
    assert TargetDenyList().denies(root) is not None
