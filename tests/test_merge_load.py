# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-5 (a) (audit 03 rank 2; D-039): merge-load is a MODE of load_scene, inside its two-call flow.

The commit token binds the preview's arguments, so a preview WITHOUT merge cannot be committed as a
merge (or the reverse) -- what the agent confirmed is what runs.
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
