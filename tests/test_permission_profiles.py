# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Ready-to-use client permission profiles, GENERATED from the tools' own hints.

The client is the permission gate, and Claude Code gates by tool NAME only, so a profile is a list
of names. Written by hand it would drift with every new or renamed tool, so
`scripts/permission_profiles.py` derives it from `tool_annotations` -- the same hints Claude Desktop
groups by -- and `--check` fails when the committed files are stale.

- "development": every vam-mcp tool allowed, except the grants (such as approving a plugin), which
  ask.
- "careful": offline reads, and edits that another edit undoes, are allowed; anything destructive or
  open-world asks; so do the tools a client gates by name (audio output, Hub install and others),
  `vam_core_mount_package`, and `vam_invoke`, which calls other tools by name. Tools not in the list
  (a third-party plugin's, once approved) fall to Claude Code's default, which asks.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import types

from scripts import permission_profiles as pp
from vam_mcp.annotations import tool_annotations
from vam_mcp.models import ToolDefinition

DEFS = pp.published_tools()
PUBLISHED = {d.name for d in DEFS}


def _hints(name: str) -> types.ToolAnnotations:
    tool = next(d for d in DEFS if d.name == name)
    return tool_annotations(tool, PUBLISHED)


def test_the_committed_profiles_are_current() -> None:
    assert pp.stale() == []


def test_careful_lists_every_published_tool_exactly_once() -> None:
    careful = pp.profiles(DEFS)["careful"]["permissions"]
    allow, ask = careful["allow"], careful["ask"]
    named = [pp.rule(n) for n in PUBLISHED]
    assert sorted(allow + ask) == sorted(named)
    assert not set(allow) & set(ask)


def test_careful_asks_for_every_destructive_or_open_world_tool() -> None:
    ask = set(pp.profiles(DEFS)["careful"]["permissions"]["ask"])
    for name in PUBLISHED:
        hints = _hints(name)
        if hints.destructive_hint or hints.open_world_hint:
            assert pp.rule(name) in ask, name


def test_careful_allows_the_read_only_tools() -> None:
    # Read-only AND offline: a read that reaches the internet (vam_hub_resources) asks.
    allow = set(pp.profiles(DEFS)["careful"]["permissions"]["allow"])
    for name in PUBLISHED - pp.ALWAYS_ASK:
        hints = _hints(name)
        if hints.read_only_hint and not hints.open_world_hint:
            assert pp.rule(name) in allow, name


def test_careful_asks_for_the_tools_that_carry_a_users_own_decision() -> None:
    ask = set(pp.profiles(DEFS)["careful"]["permissions"]["ask"])
    for name in ("vam_invoke", "vam_core_audio_output", "vam_core_install_package"):
        assert pp.rule(name) in ask, name


def test_development_allows_the_whole_server_except_the_grants() -> None:
    # Even "development" asks before a grant (approving a plugin widens what the agent may do); ask
    # beats allow in Claude Code.
    from vam_mcp.router import GRANT_TOOLS

    dev = pp.profiles(DEFS)["development"]["permissions"]
    assert dev == {"allow": [pp.SERVER_RULE], "ask": [pp.rule(n) for n in sorted(GRANT_TOOLS)]}
    assert pp.rule("vam_trust_plugin") in dev["ask"]


def test_the_profiles_are_valid_settings_json() -> None:
    for name, profile in pp.profiles(DEFS).items():
        assert json.loads(json.dumps(profile)) == profile, name


def _a_read_tool() -> ToolDefinition:
    return next(d for d in DEFS if _hints(d.name).read_only_hint)


def test_a_tool_that_is_only_open_world_still_asks() -> None:
    # The open-world hint on its own, with no destructive hint beside it, is enough to ask.
    import dataclasses

    from vam_mcp.models import PermissionClass

    tool = dataclasses.replace(
        _a_read_tool(), name="vam_x_fetch", permission=PermissionClass.NETWORK_EGRESS
    )
    careful = pp.profiles([*DEFS, tool])["careful"]["permissions"]
    assert pp.rule("vam_x_fetch") in careful["ask"]


@pytest.mark.parametrize(
    # LITERAL, not pp.ALWAYS_ASK: a name dropped from that set must fail here, not vanish.
    "name",
    ["vam_invoke", "vam_core_audio_output", "vam_core_install_package"],
)
def test_the_decision_tools_ask_even_if_their_hints_were_harmless(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each is also destructive or open-world; the list must hold without that, so the hints
    # themselves are patched harmless here.
    from mcp import types

    harmless = types.ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
    monkeypatch.setattr(pp, "tool_annotations", lambda tool, published: harmless)
    careful = pp.profiles(DEFS)["careful"]["permissions"]
    assert pp.rule(name) in careful["ask"]


def test_the_drift_check_catches_a_stale_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pp, "OUT_DIR", tmp_path)
    monkeypatch.setattr(pp, "ROOT", tmp_path)
    (tmp_path / "claude-code-careful.json").write_text("{}\n", encoding="utf-8")
    assert sorted(pp.stale()) == ["claude-code-careful.json", "claude-code-development.json"]


# --- the page that explains the profiles -------------------------------------------------------

PAGE = pp.ROOT / "docs" / "PERMISSIONS.md"


def test_the_page_names_every_tool_careful_asks_for() -> None:
    # The list on the page is generated: one kept by hand would miss tools.
    text = PAGE.read_text(encoding="utf-8")
    block = text.split(pp.ASK_START, 1)[1].split(pp.ASK_END, 1)[0]
    for r in pp.profiles(DEFS)["careful"]["permissions"]["ask"]:
        assert f"`{r.removeprefix(pp.SERVER_RULE + '__')}`" in block, r


def test_the_page_block_is_current() -> None:
    assert pp.stale_page() is False


def test_always_ask_is_the_client_gated_tools_plus_the_reach_alls() -> None:
    from vam_mcp.router import CLIENT_GATED_TOOLS

    assert CLIENT_GATED_TOOLS <= pp.ALWAYS_ASK
    assert "vam_invoke" in pp.ALWAYS_ASK
    # Every mode of tag_edit is undone by another (tag_delete removes a name), so it is not in the
    # list; tag_delete is irreversible and client-gated, so it is there through the router.
    assert "vam_adapter_vpb_tag_edit" not in pp.ALWAYS_ASK
    assert "vam_adapter_vpb_tag_delete" in pp.ALWAYS_ASK


def test_careful_asks_before_an_irreversible_VPB_tag_edit_and_allows_a_reversible_one() -> None:
    # VPB's tag tools are split by risk: tag_delete asks by its own name; tag_edit is allowed like
    # every tool another call undoes.
    careful = pp.profiles(DEFS)["careful"]["permissions"]
    assert pp.rule("vam_adapter_vpb_tag_delete") in careful["ask"]
    assert pp.rule("vam_adapter_vpb_tag_edit") in careful["allow"]


def test_the_page_says_the_arm_and_class_settings_are_not_read() -> None:
    # There is no arm and there are no class switches: the page must not send anyone to set them,
    # and says they are not read.
    text = PAGE.read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if "`allow_unsafe`" in ln)
    assert "No longer read" in line and "require_arm" in line


def test_the_page_says_captures_can_replace_an_image() -> None:
    # careful allows screenshots, which can overwrite an image under Saves.
    assert "replace an earlier image" in PAGE.read_text(encoding="utf-8")


def test_the_page_drift_check_catches_a_stale_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = tmp_path / "PERMISSIONS.md"
    page.write_text(
        f"intro\n{pp.ASK_START}\n- `nothing`: stale\n{pp.ASK_END}\nend\n", encoding="utf-8"
    )
    monkeypatch.setattr(pp, "PAGE", page)
    assert pp.stale_page() is True


def test_a_tool_without_a_hint_entry_still_gets_a_reason_on_the_page() -> None:
    import dataclasses

    from vam_mcp.models import PermissionClass

    tool = dataclasses.replace(
        _a_read_tool(), name="vam_x_fetch", permission=PermissionClass.NETWORK_EGRESS
    )
    reasons = dict(pp.ask_reasons([*DEFS, tool]))
    assert reasons["vam_x_fetch"] == "open-world"


def test_a_merged_core_tool_gets_its_members_reasons_not_the_bare_fallback() -> None:
    # A merged tool has no TOOL_HINTS entry of its own. The bare fallback, "`vam_core_plugin`:
    # destructive", would drop WHY (it runs a plugin's code), so each mode's member reason is kept,
    # labelled by mode.
    from vam_mcp.annotations import TOOL_HINTS
    from vam_mcp.tools.merges import MERGES

    reasons = dict(pp.ask_reasons(DEFS))
    bare = {
        n
        for n, why in reasons.items()
        if n.startswith("vam_core_") and why in {"destructive", "open-world"}
    }
    assert bare == set()
    merge = MERGES["vam_core_plugin"]
    for mode, member in merge.modes.items():
        assert f"{mode}: {TOOL_HINTS[member].reason}" in reasons["vam_core_plugin"]


def test_the_page_says_why_vpb_tag_delete_asks() -> None:
    # A specific line, not a generic one: what it destroys and how to rebuild it.
    reasons = dict(pp.ask_reasons(DEFS))
    assert "vam_adapter_vpb_tag_edit" not in reasons
    why = reasons["vam_adapter_vpb_tag_delete"]
    assert "deletes" in why and "merges" in why and "rebuild" in why


def test_careful_asks_before_a_mount_that_can_enable_a_disabled_package() -> None:
    # mount_package's enable:true removes the user's own .disabled marker for good. Claude Code
    # gates by name only, so allowing the tool would allow that argument too: every mount asks, and
    # the page says why.
    careful = json.loads((pp.OUT_DIR / "claude-code-careful.json").read_text())
    assert "mcp__vam__vam_core_mount_package" in careful["permissions"]["ask"]
    assert "mcp__vam__vam_core_mount_package" not in careful["permissions"]["allow"]
    page = pp.PAGE.read_text(encoding="utf-8")
    line = next(x for x in page.splitlines() if x.startswith("- `vam_core_mount_package`"))
    assert ".disabled" in line
