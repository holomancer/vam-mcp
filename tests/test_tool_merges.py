"""The same-weight rule for merged tools (pre-launch spec 6b, principle 4; Task 10 step 2).

A merged tool's members must share their four MCP hints (read-only, destructive, idempotent,
open-world): a client that prompts for a destructive tool must not be asked once for a tool that
is sometimes a read and sometimes a delete. Each group below lists the tools a merge joins: its
members' hints (published, or once merged kept as unpublished records) are checked against each
other and against the merged tool's once it ships.
"""

from __future__ import annotations

import pytest
from mcp import types

from vam_mcp.annotations import tool_annotations
from vam_mcp.router import hub_tool_definitions
from vam_mcp.tools import records
from vam_mcp.tools.merges import member_names

C = "vam_core_"

#: merged tool -> the tools it replaces. Add a row BEFORE merging; the test refuses a mixed row.
MERGES: dict[str, tuple[str, ...]] = {
    C + "watch": (C + "sample", C + "wait_until", C + "wait_until_stable", C + "watch_hold"),
    C + "set_mode": (C + "scene_play", C + "scene_stop", C + "game_mode"),
    # ui_scroll is NOT here: it is not idempotent (each page-down moves again). Spec 6b's
    # ui_panel row is split by this rule; test_ui_scroll_stays_out_of_ui_panel pins why.
    C + "ui_panel": (C + "ui_activate", C + "ui_close"),
    # remove_plugin stays separate: it runs no code, so it is not open-world.
    C + "plugin": (C + "add_plugin", C + "reload_plugin"),
    C + "wear": (C + "wear_item", C + "remove_all_worn"),
    C + "capture": (C + "screenshot", C + "zoom_shot"),
    # checkpoint stays separate: it deletes the oldest restore points beyond 20 (destructive).
    C + "save": (C + "save_scene", C + "save_look"),
    # Refusal audit phase 4b: every way VaM changes audio output state, behind the one tool.
    C + "audio_output": (
        C + "audio_param",
        C + "audio_action",
        C + "audio_binding",
        C + "audio_ui",
        C + "audio_click",
        C + "audio_ramp",
        C + "audio_trigger",
    ),
}


def _hints() -> dict[str, types.ToolAnnotations]:
    """Every published tool's hints, and every merged tool's MEMBER's (unpublished once merged, but
    its reviewed hints are what the merged tool publishes)."""
    defs = hub_tool_definitions()
    names = {d.name for d in defs}
    found = records()
    members = [found[m].definition for m in member_names()]
    return {d.name: tool_annotations(d, names) for d in [*defs, *members]}


def _four(a: types.ToolAnnotations) -> tuple[object, ...]:
    """The four hints, compared field by field (a future non-hint field must not split a group)."""
    return (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint)


def test_every_shipped_merge_is_in_this_table_with_the_same_members() -> None:
    # Review I-2: a NEW merged tool cannot skip the same-weight check by not being listed here.
    from vam_mcp.tools.merges import MERGES as SHIPPED

    for name, merge in SHIPPED.items():
        assert name in MERGES, name
        assert set(merge.modes.values()) == set(MERGES[name]), name


@pytest.mark.parametrize("merged", sorted(MERGES))
def test_a_merged_tool_and_its_members_share_one_weight(merged: str) -> None:
    hints = _hints()
    present = [n for n in (merged, *MERGES[merged]) if n in hints]
    assert present, f"{merged}: neither the merged tool nor any member is published"
    weights = {n: _four(hints[n]) for n in present}
    assert len(set(weights.values())) == 1, weights


def test_ui_scroll_stays_out_of_ui_panel() -> None:
    hints = _hints()
    panel = hints.get(C + "ui_panel") or hints[C + "ui_activate"]
    assert hints[C + "ui_scroll"] != panel
    assert C + "ui_scroll" not in MERGES[C + "ui_panel"]


@pytest.mark.parametrize(
    "outside, group",
    [(C + "remove_plugin", C + "plugin"), (C + "checkpoint", C + "save")],
)
def test_the_tools_spec_6b_keeps_separate_really_differ_in_weight(outside: str, group: str) -> None:
    hints = _hints()
    inside = next(hints[n] for n in (group, *MERGES[group]) if n in hints)
    assert hints[outside] != inside
