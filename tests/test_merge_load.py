# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Merge-load is an argument of load_scene, so it runs inside that tool's two-call flow.

Both calls publish `merge`: the commit must state merge:true itself, because the commit is what the
user's MCP client shows, and a commit whose `merge` differs from the preview's is refused.
"""

from __future__ import annotations

from vam_mcp.router import hub_tool_definitions


def _schema(name: str) -> dict[str, object]:
    d = next(d for d in hub_tool_definitions() if d.name == name)
    return d.input_schema


def test_preview_and_commit_both_take_merge_as_a_boolean() -> None:
    for name in ("vam_core_load_scene", "vam_core_load_scene_commit"):
        props = _schema(name)["properties"]
        assert props["merge"]["type"] == "boolean", name  # type: ignore[index]


def test_merge_is_described_as_adding_not_replacing() -> None:
    props = _schema("vam_core_load_scene")["properties"]
    text = props["merge"]["description"].lower()  # type: ignore[index]
    assert "add" in text and "replac" in text
