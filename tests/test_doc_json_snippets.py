# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Every ```json block a user may paste parses as JSON.

The README's release-zip Quick start once showed `"D:\\VaM\\vam-mcp\\python\\python.exe"` with
single backslashes: `\\V` is no JSON escape, so a claude_desktop_config.json pasted from it did not
load at all. The user-facing docs are the README, docs/*.md (not the design records under
docs/superpowers or docs/audit) and the examples' README.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: Docs whose json blocks are shapes, not something to paste: an agent prompt that elides fields
#: with `{ ... }`.
_ILLUSTRATIVE = {"VPB-INTEGRATION-PROMPT.md"}
USER_DOCS = sorted(
    [
        ROOT / "docs" / "DEVELOPMENT.md",
        *(p for p in (ROOT / "docs").glob("*.md") if p.name not in _ILLUSTRATIVE),
        ROOT / "examples" / "README.md",
    ]
)
#: A fenced block, at the margin or indented inside a list item; its lines keep that indent,
#: which JSON ignores.
_JSON_BLOCK = re.compile(r"^[ \t]*```json[ \t]*\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)


def _blocks() -> list[tuple[str, int, str]]:
    out = []
    for doc in USER_DOCS:
        text = doc.read_text(encoding="utf-8")
        for match in _JSON_BLOCK.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            out.append((doc.relative_to(ROOT).as_posix(), line, match.group(1)))
    return out


def test_the_docs_have_json_blocks_to_check() -> None:
    # A reader that found nothing would pass every case below vacuously.
    assert any(doc == "docs/DEVELOPMENT.md" for doc, _line, _body in _blocks())


@pytest.mark.parametrize(("doc", "line", "body"), _blocks(), ids=lambda v: str(v)[:40])
def test_every_json_block_parses(doc: str, line: int, body: str) -> None:
    try:
        json.loads(body)
    except ValueError as exc:
        pytest.fail(f"{doc}:{line}: a ```json block a user would paste does not parse: {exc}")
