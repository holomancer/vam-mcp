# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Refusal audit phase 6c (#12, #13): VaM's own security preferences had no route at all, so "turn
on 'Allow plugins network access' so my TTS plugin works" was refused outright. One tool sets one
preference, and the user's client gates it by NAME: destructive, open-world, and refused by
vam_invoke so a deny on it cannot be walked around."""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_core_tools import _make, _run
from vam_mcp.annotations import tool_annotations
from vam_mcp.policy import TargetDenyList, WriteTarget
from vam_mcp.router import CLIENT_GATED_TOOLS, GRANT_TOOLS, hub_tool_definitions
from vam_mcp.testing import MockVamTransport

TOOL = "vam_core_security_pref"


def _definition() -> Any:
    return {d.name: d for d in hub_tool_definitions()}[TOOL]


def test_it_is_published_client_gated_destructive_and_open_world() -> None:
    hints = tool_annotations(_definition(), {d.name for d in hub_tool_definitions()})
    assert hints.destructive_hint is True and hints.open_world_hint is True
    assert TOOL in CLIENT_GATED_TOOLS and TOOL in GRANT_TOOLS


def test_the_schema_names_exactly_vams_security_preferences() -> None:
    schema = _definition().input_schema
    assert set(schema["properties"]["pref"]["enum"]) == {
        "enableWebBrowser",
        "allowNonWhitelistDomains",
        "enableWebBrowserProfile",
        "enableWebMisc",
        "enableHub",
        "enableHubDownloader",
        "enablePlugins",
        "allowPluginsNetworkAccess",  # through VaM's own toggle (its setter is private)
        "alwaysAllowPluginsDownloadedFromHub",
    }
    assert schema["properties"]["value"]["type"] == "boolean"
    assert set(schema["required"]) == {"pref", "value"}


async def test_it_reaches_the_bridge_op() -> None:
    t = MockVamTransport()
    t.set_response("security_pref", {"pref": "enableHub", "before": "false", "after": "true"})
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", TOOL, {"pref": "enableHub", "value": True}), queue)
    assert res.ok, res.error
    assert t.sent_frames[-1] == ("security_pref", {"pref": "enableHub", "value": True})


@pytest.mark.parametrize(
    "name", ["enablePlugins", "allowPluginsNetworkAccess", "termsOfUseAccepted", "acceptPlugin"]
)
def test_the_generic_tools_still_refuse_a_security_pref_and_name_the_route(name: str) -> None:
    reason = TargetDenyList().denies(WriteTarget("UserPreferences", name))
    assert reason is not None and TOOL in reason


@pytest.mark.parametrize("name", ["EnablePluginsOnLoad", "myacceptpluginlist", "enableHubTab"])
def test_a_plugins_own_param_with_a_similar_name_is_writable(name: str) -> None:
    # The old SUBSTRING match refused a third-party plugin's own params by accident.
    assert TargetDenyList().denies(WriteTarget("plugin#0_X", name)) is None


def test_plugin_network_access_is_offered_again() -> None:
    # Review of 6c, I2: it goes through VaM's own toggle (the user's click), not refused.
    schema = _definition().input_schema
    assert "allowPluginsNetworkAccess" in schema["properties"]["pref"]["enum"]


def test_a_pending_plugin_poll_gives_up_before_the_slow_tier_evicts_it() -> None:
    # Review of 6c, I4: equal deadlines meant eviction always won, so the agent never learnt the
    # plugin was still 'pending'.
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.errors import TIMEOUT_TIERS, OpClass

    assert CoreDispatcher.plugin_poll_timeout < TIMEOUT_TIERS[OpClass.SLOW]


def test_the_slow_tier_flag_is_part_of_what_the_user_approved() -> None:
    # Review of 6c, M1: requires_polling picks the 30 s tier, so a plugin that adds it after
    # approval must ask again.
    from vam_mcp.models import PermissionClass, ToolDeclaration
    from vam_mcp.trust import declarations_content_hash

    def decl(polling: bool) -> ToolDeclaration:
        return ToolDeclaration(
            local_name="do", title="do", description="d", input_schema={"type": "object"},
            declared_permission=PermissionClass.MUTATE, requires_polling=polling,
        )  # fmt: skip

    assert declarations_content_hash([decl(True)]) != declarations_content_hash([decl(False)])
