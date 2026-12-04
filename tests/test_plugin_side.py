# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The plugin side (pre-launch Task 12): the "MCP Tools Sample" manifest, as the hub will read it.

The C# tests (tests/csharp-plugin) pin the manifest the sample GENERATES to the committed golden
file plugins/mcp-tools-sample/manifest.json; these check that file the way an author would before
shipping, and the way the hub will once the plugin is loaded.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vam_mcp.cli import run_cli
from vam_mcp.manifest import parse_manifest
from vam_mcp.plugin_schema import publishable_output_schema

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "plugins" / "mcp-tools-sample" / "manifest.json"


def test_the_samples_manifest_passes_plugin_check_strict(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run_cli(["plugin", "check", "--strict", str(GOLDEN)]) == 0, capsys.readouterr().out


def test_the_hub_reads_every_sample_tool_with_its_class_and_polling() -> None:
    parsed = parse_manifest(json.loads(GOLDEN.read_text(encoding="utf-8")), provider_id="sample")
    tools = {d.local_name: d for d in parsed.declarations}
    assert set(tools) == {"count_atoms", "nudge_atom", "set_note", "wait_frames", "reset_note"}
    assert tools["count_atoms"].declared_permission.value == "read"
    assert tools["nudge_atom"].declared_permission.value == "mutate"
    assert tools["wait_frames"].requires_polling
    assert not parsed.quarantined


def test_count_atoms_output_schema_is_published_whole() -> None:
    doc = json.loads(GOLDEN.read_text(encoding="utf-8"))
    (count,) = [t for t in doc["tools"] if t["name"] == "count_atoms"]
    outcome = publishable_output_schema(count["outputSchema"])
    assert outcome.schema is not None and outcome.dropped == []


def test_the_manifest_records_the_library_version() -> None:
    assert json.loads(GOLDEN.read_text(encoding="utf-8"))["library"] == "VamMcpTools/1"
