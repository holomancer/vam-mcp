# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The committed tool catalogue (`docs/TOOLS.md`) matches the code.

The catalogue exists for sessions whose MCP server is NOT connected -- they cannot ask the server,
so a stale file would be believed. Hence the first test: the committed file IS the generator's
output. The rest pin the parts of the generator that comparison cannot judge, such as which registry
a tool's effect is read from.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import tool_catalogue
from scripts.tool_catalogue import (
    OUTPUT,
    effect_of,
    first_sentence,
    generate,
)
from vam_mcp.router import hub_tool_definitions


class TestTheCommittedCatalogueIsCurrent:
    def test_docs_TOOLS_md_is_exactly_what_the_generator_produces(self) -> None:
        assert OUTPUT.read_text(encoding="utf-8") == generate(), (
            "docs/TOOLS.md is stale: run `python scripts/tool_catalogue.py` and commit the result"
        )

    def test_every_published_tool_has_exactly_one_row(self) -> None:
        # Derived from the SAME function the server lists from, so a tool added or removed in code
        # cannot be absent from (or invented in) the catalogue.
        text = OUTPUT.read_text(encoding="utf-8")
        for d in hub_tool_definitions():
            assert text.count(f"| `{d.name}` |") == 1, d.name


class TestTheOtherColumns:
    def test_effect_comes_from_the_REGISTRIES(self) -> None:
        assert effect_of("vam_core_set_param")[0].startswith("writes")
        assert effect_of("vam_core_get_param") == ("read", "get_param")
        # The column's reason to exist: the wire op is NOT always the tool name minus its prefix.
        assert effect_of("vam_core_wait_until_stable")[1] == "sample"
        assert effect_of("vam_core_scene_stop")[1] == "freeze"
        assert effect_of("vam_core_screenshot")[0] == "slow read"
        assert effect_of("vam_core_remove_atom")[0].startswith("irreversible: PREVIEW")
        assert effect_of("vam_core_remove_atom_commit")[0].startswith("irreversible: COMMIT")
        # The effect names the preview's token, and no separate arming step: there is none.
        commit = effect_of("vam_core_remove_atom_commit")[0]
        assert "token" in commit and "arm" not in commit
        assert effect_of("vam_core_camera")[0].startswith("composite")
        # A hub-side copy then ONE wire op, not a composite.
        assert effect_of("vam_core_audio_import") == (
            "hub copies the file into Saves/, then writes",
            "audio_import",
        )
        assert effect_of("vam_health") == ("hub meta-tool", "-")

    def test_purpose_is_one_safe_table_cell(self) -> None:
        assert first_sentence("Read a param. Then more.") == "Read a param."
        assert first_sentence("a | b") == "a \\| b"
        long = first_sentence("x" * 400)
        assert len(long) == 180 and long.endswith("...")


class TestCheckMode:
    def test_check_FAILS_on_a_stale_file_and_passes_on_a_current_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # `--check` is what a human or a CI step runs; a check that always exits 0 is decoration.
        target = tmp_path / "TOOLS.md"
        monkeypatch.setattr(tool_catalogue, "OUTPUT", target)
        monkeypatch.setattr(tool_catalogue, "ROOT", tmp_path)
        target.write_text("stale\n", encoding="utf-8")
        assert tool_catalogue.main(["--check"]) == 1
        target.write_text(generate(), encoding="utf-8", newline="\n")
        assert tool_catalogue.main(["--check"]) == 0


class TestTheCatalogueSaysWhatACommitNeeds:
    # The table keeps only a description's FIRST sentence, so what a commit needs has to be in it.
    def test_every_commits_first_sentence_names_the_token_and_no_arming_step(self) -> None:
        # A commit needs its preview's token; there is no separate arming step.
        commits = {d.name: d for d in hub_tool_definitions() if d.name.endswith("_commit")}
        assert commits
        for name, d in commits.items():
            first = first_sentence(d.description)
            assert "commit_token" in first, name
            assert "arm" not in first.lower().replace("harm", ""), name


class TestHubStateMetaToolsAreNotShownAsPlainReads:
    # vam_lease's class IS read for VaM (it touches nothing there), but the catalogue must say that
    # it changes hub state.
    @pytest.mark.parametrize("name", ["vam_lease"])
    def test_the_effect_column_says_it_changes_hub_state(self, name: str) -> None:
        effect, _wire = effect_of(name)
        assert "hub state" in effect


def test_a_merged_tool_is_catalogued_by_its_members_not_as_a_composite() -> None:
    # Listed as a composite, a merged tool would show no wire op, and one with a mode that writes
    # would hide that it writes.
    effect, wire = tool_catalogue.effect_of("vam_core_watch")
    assert "composite" not in effect and "slow read" in effect and "4 modes" in effect
    assert wire == "sample"
