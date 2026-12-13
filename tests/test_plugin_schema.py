# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The allow-listed rebuild of a plugin's output schema (vam_mcp.plugin_schema, Task 11 review)."""

from __future__ import annotations

from typing import Any

from vam_mcp.plugin_schema import MAX_DEPTH, MAX_NODES, publishable_output_schema


def _nested(depth: int) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "string"}
    for _ in range(depth):
        node = {"type": "object", "properties": {"a": node}}
    return node


def test_the_depth_cap_alone_refuses_a_deep_but_small_schema() -> None:
    # Sweep plugin-path: a 3000-deep schema was refused by the NODE cap first, so the depth cap was
    # untested. Twenty levels is far under the node cap, so only the depth cap can refuse it.
    deep = _nested(MAX_DEPTH + 4)
    assert MAX_DEPTH + 4 < MAX_NODES
    outcome = publishable_output_schema(deep)
    assert outcome.schema is None and "deeper" in outcome.refused


def test_a_schema_at_the_depth_cap_is_published() -> None:
    assert publishable_output_schema(_nested(MAX_DEPTH - 1)).schema is not None


def test_the_node_cap_refuses_a_wide_schema() -> None:
    wide = {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(MAX_NODES)}}
    outcome = publishable_output_schema(wide)
    assert outcome.schema is None and "nodes" in outcome.refused


def test_dropped_keywords_are_reported_for_plugin_check() -> None:
    outcome = publishable_output_schema(
        {"type": "object", "properties": {"a": {"type": "string", "pattern": "x", "format": "uri"}}}
    )
    assert outcome.schema is not None
    assert outcome.dropped == ["format", "pattern"]


def test_a_plugins_own_untrusted_key_is_described_where_the_scan_moves_it() -> None:
    declared = {
        "type": "object",
        "properties": {"untrusted": {"type": "boolean"}},
        "required": ["untrusted"],
        "additionalProperties": False,
    }
    schema = publishable_output_schema(declared).schema
    assert schema is not None
    assert schema["properties"]["untrustedFromSource"] == {"type": "boolean"}
    assert schema["properties"]["untrusted"] == {"type": "array"}
    assert schema["required"] == ["untrustedFromSource"]


def test_a_published_schema_never_closes_on_keys_its_dropped_regex_admitted() -> None:
    # Review of the minors fix: additionalProperties:false beside patternProperties meant "no keys
    # but these patterns"; kept alone it refused every patterned key the plugin returns.
    declared = {"type": "object", "patternProperties": {"^x-": {}}, "additionalProperties": False}
    outcome = publishable_output_schema(declared)
    assert outcome.schema is not None
    assert "additionalProperties" not in outcome.schema
    assert outcome.dropped == ["additionalProperties", "patternProperties"]
