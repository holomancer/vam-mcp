# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""vam_core_security_pref READS VaM's nine security preferences and changes none of them.

It was a setter (refusal audit phase 6c) that reached a private VaM toggle with reflection to do it,
and the Hub's security screening rejected the release. The owner's ruling (2026-12-08): the agent
may read all nine, change none in either direction, and nothing reaches VaM's private members.
Changing one is the user's own act in VaM's preferences. Because it is now a plain read, no client
gates it by name and vam_invoke may call it."""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_core_tools import _make, _run
from vam_mcp.annotations import tool_annotations
from vam_mcp.core_tools import CoreToolError, validate_args
from vam_mcp.policy import TargetDenyList, WriteTarget
from vam_mcp.router import CLIENT_GATED_TOOLS, GRANT_TOOLS, hub_tool_definitions
from vam_mcp.testing import MockVamTransport

TOOL = "vam_core_security_pref"

NINE = {
    "enableWebBrowser",
    "allowNonWhitelistDomains",
    "enableWebBrowserProfile",
    "enableWebMisc",
    "enableHub",
    "enableHubDownloader",
    "enablePlugins",
    "allowPluginsNetworkAccess",
    "alwaysAllowPluginsDownloadedFromHub",
}


def _definition() -> Any:
    return {d.name: d for d in hub_tool_definitions()}[TOOL]


def test_it_is_published_read_only_and_not_gated_by_name() -> None:
    hints = tool_annotations(_definition(), {d.name for d in hub_tool_definitions()})
    assert hints.read_only_hint is True
    assert hints.destructive_hint is not True
    assert TOOL not in CLIENT_GATED_TOOLS and TOOL not in GRANT_TOOLS


def test_the_schema_has_no_value_argument_and_names_exactly_the_nine() -> None:
    schema = _definition().input_schema
    assert set(schema["properties"]) == {"pref"}
    assert set(schema["properties"]["pref"]["enum"]) == NINE
    assert not schema.get("required")
    assert schema["additionalProperties"] is False


def test_the_description_says_it_reads_and_changing_one_is_the_users_act() -> None:
    text = _definition().description
    assert text.split()[0] == "Read"
    assert "never changes" in text and "user's own act" in text


@pytest.mark.parametrize("value", [True, False, "true", "false", 1, 0])
def test_a_write_attempt_is_refused_for_any_value(value: object) -> None:
    # Regression: it used to take {pref, value} and set the preference.
    with pytest.raises(CoreToolError, match="value"):
        validate_args(TOOL, {"pref": "enablePlugins", "value": value})
    with pytest.raises(CoreToolError, match="value"):
        validate_args(TOOL, {"value": value})


@pytest.mark.parametrize("pref", sorted(NINE))
async def test_a_write_attempt_sends_nothing_to_vam(pref: str) -> None:
    t = MockVamTransport()
    t.set_response("security_pref", {"prefs": {pref: False}})
    disp, queue = _make(t)
    with pytest.raises(CoreToolError, match="unexpected argument"):
        await _run(disp.dispatch("p", "c", TOOL, {"pref": pref, "value": True}), queue)
    assert not [f for f in t.sent_frames if f[0] == "security_pref"]


async def test_a_read_of_all_nine_reaches_the_bridge_op_with_no_arguments() -> None:
    t = MockVamTransport()
    t.set_response("security_pref", {"prefs": dict.fromkeys(sorted(NINE), False)})
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", TOOL, {}), queue)
    assert res.ok, res.error
    assert t.sent_frames[-1] == ("security_pref", {})


async def test_a_read_of_one_names_it_on_the_wire() -> None:
    t = MockVamTransport()
    t.set_response("security_pref", {"prefs": {"enableHub": True}})
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", TOOL, {"pref": "enableHub"}), queue)
    assert res.ok, res.error
    assert t.sent_frames[-1] == ("security_pref", {"pref": "enableHub"})


@pytest.mark.parametrize(
    "name", ["enablePlugins", "allowPluginsNetworkAccess", "termsOfUseAccepted", "acceptPlugin"]
)
def test_the_generic_tools_still_refuse_a_security_pref_and_say_it_is_the_users(name: str) -> None:
    reason = TargetDenyList().denies(WriteTarget("UserPreferences", name))
    assert reason is not None
    assert "user's own act" in reason and TOOL in reason


@pytest.mark.parametrize("name", ["EnablePluginsOnLoad", "myacceptpluginlist", "enableHubTab"])
def test_a_plugins_own_param_with_a_similar_name_is_writable(name: str) -> None:
    # The old SUBSTRING match refused a third-party plugin's own params by accident.
    assert TargetDenyList().denies(WriteTarget("plugin#0_X", name)) is None


def test_the_bridge_source_has_no_private_toggle_reflection() -> None:
    # The Hub rejected a release that read VaM's private network-access toggles with reflection.
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "bepinex"
    for path in root.glob("*.cs"):  # the plugin source; the stubs are a subfolder
        text = path.read_text(encoding="utf-8")
        for needle in (
            'GetField("allowPluginsNetworkAccessToggle',
            "NetworkToggleField",
            "PrivateToggle",
            "PrivateInstance",
            "SetSecurityPref",
            "NetworkAccessToggle(",
        ):
            assert needle not in text, f"{path.name} mentions {needle}"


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


def test_a_pending_plugin_poll_gives_up_before_the_slow_tier_evicts_it() -> None:
    # Review of 6c, I4: equal deadlines meant eviction always won, so the agent never learnt the
    # plugin was still 'pending'.
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.errors import TIMEOUT_TIERS, OpClass

    assert CoreDispatcher.plugin_poll_timeout < TIMEOUT_TIERS[OpClass.SLOW]
