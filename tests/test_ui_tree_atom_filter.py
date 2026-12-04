# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Found in validation 2026-11-20: `ui_tree {atom}` matched only plugin owners, so a plain row
whose hostAtom was that atom (MacGruber's Benchmark canvas) never matched. The bridge now matches
it (UiPlainButtonTests / UiTextTests); the schema must say so, or a caller still reaches for
`hierarchy` instead.
"""

from __future__ import annotations

from vam_mcp.tools.ui import _UI_TREE_SCHEMA


def test_the_atom_filter_says_it_matches_a_plain_rows_host_atom() -> None:
    assert "hostAtom" in _UI_TREE_SCHEMA["properties"]["atom"]["description"]
