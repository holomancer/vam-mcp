# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""What the docs say an agent sees of a WAITING (unapproved) third-party plugin.

Since Task 8b, ``vam_trust_list`` shows a waiting plugin's declared tool names, titles and
descriptions (scanned, and flagged when they look like instructions), so a person knows what they
approve. README, SECURITY and PERMISSIONS kept saying the agent sees "never the plugin's own text"
(final review, 2026-11-18). These checks pin the corrected claim against the code it describes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vam_mcp.router import hub_tool_definitions

ROOT = Path(__file__).resolve().parent.parent
DOCS = ["docs/DEVELOPMENT.md", "SECURITY.md", "docs/PERMISSIONS.md"]

#: The old claim, in each wording it took. None may come back.
STALE = [
    "never the plugin's own text",
    "never by its own text",
    "sees none of the plugin's MCP tool text",
    "never a waiting plugin's own text",
    "projects it down to identity, counts and a fingerprint",
]

#: Where agents and clients read the claim: the tool's published description and hint (and the
#: snapshot and catalogue generated from them), and the trust module's own docstrings (review of
#: this branch, 2026-11-18).
SOURCES = [
    "src/vam_mcp/router.py",
    "src/vam_mcp/annotations.py",
    "src/vam_mcp/plugin_trust.py",
    "tests/fixtures/surface-snapshot.json",
    "docs/TOOLS.md",
]


def _text(name: str) -> str:
    raw = (ROOT / name).read_text(encoding="utf-8")
    # Join adjacent Python string literals ("... tool " "count ...") so a wrapped claim is seen.
    raw = re.sub(r'"\s*\n\s*(?:#[^\n]*\n\s*)*"', "", raw)
    return " ".join(raw.split())


@pytest.mark.parametrize("doc", DOCS + SOURCES)
def test_the_doc_no_longer_says_the_agent_sees_none_of_the_plugins_text(doc: str) -> None:
    text = _text(doc)
    for stale in STALE:
        assert stale not in text, f"{doc} still says {stale!r}"


def test_the_published_description_and_hint_say_what_the_list_shows() -> None:
    from vam_mcp.annotations import TOOL_HINTS

    description = next(d.description for d in hub_tool_definitions() if d.name == "vam_trust_list")
    for text in (description, TOOL_HINTS["vam_trust_list"].reason):
        assert "titles and descriptions" in text, text
        assert "flagged" in text, text


@pytest.mark.parametrize("doc", DOCS)
def test_the_doc_says_the_list_shows_tool_names_titles_and_descriptions(doc: str) -> None:
    assert "names, titles and descriptions" in _text(doc), doc


@pytest.mark.parametrize("doc", DOCS)
def test_the_doc_says_flagged_tools_need_an_acknowledgement(doc: str) -> None:
    assert "acknowledgeFlagged" in _text(doc), doc


@pytest.mark.parametrize("doc", DOCS)
def test_the_doc_says_output_schemas_come_only_after_approval(doc: str) -> None:
    assert "output schemas only after approval" in _text(doc).lower(), doc


def test_the_code_matches_the_claim() -> None:
    # Behaviour, not the listing's source (security review M1 moved the row into a helper): a
    # waiting tool's row carries its title, description and flag; a flagged INPUT schema's text
    # comes escaped; an OUTPUT schema's text never comes before approval, only that it was flagged.
    from vam_mcp.plugin_trust import _tool_row

    entry = {
        "texts": {"t": ("Title", "Desc", ["schema text"], True)},
        "flagged": {"t"},
    }
    row = _tool_row("t", entry)
    assert row["title"] == "Title" and row["description"] == "Desc" and row["flagged"] is True
    assert row["flaggedSchemaText"] == ["schema text"]
    assert row["outputSchemaFlagged"] is True
    assert set(row) == {
        "name",
        "title",
        "description",
        "flagged",
        "flaggedSchemaText",
        "outputSchemaFlagged",
    }
    props = next(
        d.input_schema["properties"] for d in hub_tool_definitions() if d.name == "vam_trust_plugin"
    )
    assert "acknowledgeFlagged" in props


@pytest.mark.parametrize("doc", DOCS)
def test_the_doc_says_flagged_input_schema_text_is_shown(doc: str) -> None:
    assert "flagged input-schema text" in _text(doc).lower(), doc
