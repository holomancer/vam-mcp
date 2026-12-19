# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`ui_tree {atom}` matches a plugin's widgets on that atom, and also plain rows whose hostAtom is
that atom, such as a canvas a plugin builds under it. The bridge does the matching
(UiPlainButtonTests / UiTextTests); the schema must say so, or a caller reaches for `hierarchy`
instead.
"""

from __future__ import annotations

from vam_mcp.tools.ui import _UI_TREE_SCHEMA


def test_the_atom_filter_says_it_matches_a_plain_rows_host_atom() -> None:
    assert "hostAtom" in _UI_TREE_SCHEMA["properties"]["atom"]["description"]
