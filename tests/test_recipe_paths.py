# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-040 finding 5: every path a documented recipe tells an agent to write passes the guard.

docs/recipes/dock-check.md once used `Saves/vam_mcp/dock/check.jpg`, which capture refuses: that is
vam-mcp's own folder, never an agent-chosen path (final security review M3). The recipe was
pinned by a C# test of its CALL, which never meets the hub's path guard. This runs every recipe's
documented `"path"` through the same `WriteScope.validate` the capture tools use.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest

from vam_mcp.paths import PathScopeError, WriteScope

_RECIPES = Path(__file__).resolve().parent.parent / "docs" / "recipes"
_PATH_RE = re.compile(r'"path"\s*:\s*"([^"]+)"')


def _documented_paths() -> list[tuple[str, str]]:
    found = []
    for doc in sorted(_RECIPES.glob("*.md")):
        for raw in _PATH_RE.findall(doc.read_text(encoding="utf-8")):
            found.append((doc.name, raw))
    return found


def test_the_recipes_document_at_least_one_path() -> None:
    # A regex that stopped matching would make the check below pass on nothing.
    assert any(name == "dock-check.md" for name, _ in _documented_paths())


@pytest.mark.parametrize(("doc", "raw"), _documented_paths())
def test_every_recipe_path_passes_the_capture_guard(doc: str, raw: str) -> None:
    root = Path(tempfile.mkdtemp(prefix="vam_recipe_paths_"))
    (root / "Saves").mkdir()
    try:
        WriteScope(root).validate(raw)
    except PathScopeError as e:  # pragma: no cover - the failure message is the point
        pytest.fail(f"{doc}: documented path {raw!r} is refused: {e}")


def test_the_guard_does_refuse_vam_mcps_own_folder() -> None:
    # The check above can fail: the folder the recipe used to name is refused.
    root = Path(tempfile.mkdtemp(prefix="vam_recipe_paths_"))
    (root / "Saves").mkdir()
    with pytest.raises(PathScopeError):
        WriteScope(root).validate("Saves/vam_mcp/dock/check.jpg")
