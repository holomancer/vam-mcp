# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The LICENSE is the vam-mcp Licence, and every place that names a licence agrees with it.

These checks are about the ways that can go wrong WITHOUT being obviously wrong: a term that quietly
drops out of an edit, per-file headers and package metadata that name another licence, a personal
detail written into a document every copy carries, and the MIT carve-out. That last one matters
most: plugin authors copy `VamMcpTools.cs` into their own plugins, so a vam-mcp header landing on it
would tell them their own work can't be shared.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.repo_files import authored_sources

ROOT = Path(__file__).resolve().parent.parent
LICENSE = ROOT / "LICENSE"
TEMPLATE = ROOT / "examples" / "VamMcpExampleTool.cs"
HELPER = ROOT / "plugins/mcp-tools-sample/Custom/Scripts/Holomancer/MCPToolsSample/VamMcpTools.cs"

#: SPDX's form for a licence it doesn't list: `LicenseRef-` and an id of letters, digits, `.`, `-`.
LICENCE_ID = "LicenseRef-vam-mcp-1.0"
AGPL_ID = "AGPL-3.0-or-later"
MIT_ID = "MIT"


@pytest.fixture(scope="module")
def licence() -> str:
    return LICENSE.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


class TestTheLicenceIsTheVamMcpLicence:
    def test_it_exists(self) -> None:
        assert LICENSE.is_file(), "pyproject declares a licence the repo does not ship"

    def test_it_is_the_vam_mcp_licence_and_not_the_AGPL(self, licence: str) -> None:
        assert licence.startswith("vam-mcp Licence 1.0\n")
        assert "GNU AFFERO GENERAL PUBLIC LICENSE" not in licence

    def test_the_spdx_id_is_well_formed(self) -> None:
        assert re.fullmatch(r"LicenseRef-[A-Za-z0-9.\-]+", LICENCE_ID)

    def test_it_names_its_spdx_id(self, licence: str) -> None:
        # The id the headers use is written in the licence itself, so a reader of any header can
        # find which document it means.
        assert LICENCE_ID in licence

    def test_the_copyright_holder_is_the_creator_name(self, licence: str) -> None:
        assert "Copyright (c) 2026 Holomancer" in licence


class TestTheChosenTermsAreAllThere:
    """One test per choice the licence makes, so an edit that drops one fails by name."""

    def test_use_is_for_anyone_personal_or_business_commercial_included(self, licence: str) -> None:
        text = _flat(licence)
        assert "for any purpose, personal or business, commercial use included" in text

    def test_changes_are_for_you_and_your_organisation_only(self, licence: str) -> None:
        text = _flat(licence)
        assert "only for your own use or your organisation's internal use" in text
        assert "not even privately to one person" in text

    def test_an_informal_group_is_not_an_organisation(self, licence: str) -> None:
        # Without this, "my modding group" or a Discord server could be read as an organisation
        # and a modified copy shared through it.
        assert "An informal group or an online community is not an organisation" in _flat(licence)

    def test_unmodified_copies_may_be_shared_by_anyone(self, licence: str) -> None:
        text = _flat(licence)
        assert "copy and distribute unmodified copies of the software, to anyone" in text

    def test_unmodified_copies_are_shared_free_of_charge_only(self, licence: str) -> None:
        # A paywall and a paid bundle are the two ways round a bare "don't sell it"; a host that
        # charges for hosting is not selling the copy.
        text = _flat(licence)
        assert "free or not" not in text
        assert "by any means, free of charge" in text
        assert "You may not charge for a copy or for access to one" in text
        assert "as part of something you sell" in text
        assert "does not count as charging for a copy" in text
        # Free-only is about copies: paid work done WITH vam-mcp stays allowed (term 2).
        assert "commercial use included" in text

    def test_package_indexes_and_their_mirrors_are_covered(self, licence: str) -> None:
        # PyPI's terms give it and its mirrors the right to serve unmodified copies whatever the
        # licence says; the licence should say the same rather than collide with it.
        text = _flat(licence)
        assert "package indexes such as PyPI, and their mirrors and caches" in text

    def test_a_hub_reupload_of_the_same_zip_is_covered(self, licence: str) -> None:
        assert "re-uploading the same ZIP to the VaM Hub" in _flat(licence)

    def test_a_pull_request_from_a_public_fork_is_allowed(self, licence: str) -> None:
        # A pull request on GitHub needs the change pushed to a public fork first. Forbidding all
        # sharing of modified copies would make contributing itself a violation.
        text = _flat(licence)
        assert "public fork" in text and "pull request" in text

    def test_changes_go_back_on_the_authors_request(self, licence: str) -> None:
        text = _flat(licence)
        assert "If the author asks you in writing" in text
        assert "within 30 days" in text

    def test_what_you_send_is_licensed_to_the_author_to_ship_and_relicense(
        self, licence: str
    ) -> None:
        text = _flat(licence)
        assert "pull request, patch" in text
        assert "relicense" in text
        assert "irrevocable" in text

    def test_what_you_make_with_it_stays_yours(self, licence: str) -> None:
        assert "These terms don't cover what you make with the software" in _flat(licence)

    def test_the_helper_file_is_MIT_and_the_MIT_text_ships(self, licence: str) -> None:
        text = _flat(licence)
        assert "VamMcpTools.cs" in text
        assert "SPDX-License-Identifier: MIT" in text
        # The MIT licence asks for its permission notice in every copy; the helper's header
        # points here, so the notice has to be here.
        assert "Permission is hereby granted, free of charge" in text
        assert 'THE SOFTWARE IS PROVIDED "AS IS"' in text

    def test_violations_have_a_cure_period(self, licence: str) -> None:
        assert "32 days" in licence

    def test_one_unenforceable_term_leaves_the_rest_standing(self, licence: str) -> None:
        # A term that turns out unenforceable must not take the whole licence with it.
        assert "the rest of these terms still apply" in _flat(licence)


class TestNothingItMustNotContain:
    def test_no_personal_details(self, licence: str) -> None:
        # Every copy carries this file. The creator name is the only identity it may name.
        assert re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", licence) is None, "an email address"
        # (Account names are test_privacy_scrub.py's check; it scans code and tests, not LICENSE.)

    def test_no_mention_of_the_licence_it_was_modelled_on(self, licence: str) -> None:
        # Its texts may be adapted only if the result drops every mention of its name and site.
        assert "polyform" not in licence.lower()

    def test_it_does_not_call_itself_open_source(self, licence: str) -> None:
        assert "open source" not in licence.lower().replace("-", " ")

    def test_it_is_PLAIN_TEXT(self, licence: str) -> None:
        assert re.search(r"<(html|body|head|p|div|a href|/a)>", licence) is None
        assert licence.isascii(), "keep it ASCII, like every other file a copy carries"


#: The scan for authored files is `tests/repo_files.py`, shared with the PowerShell ASCII check, so
#: this check and that one skip the same generated folders.
def _missing_header(base: Path, pattern: str) -> list[str]:
    return [
        p.relative_to(ROOT).as_posix()
        for p in authored_sources(base, pattern)
        if f"SPDX-License-Identifier: {LICENCE_ID}" not in p.read_text(encoding="utf-8")[:200]
        and f"SPDX-License-Identifier: {MIT_ID}" not in p.read_text(encoding="utf-8")[:200]
    ]


class TestTheScanLooksAtAUTHOREDFilesOnly:
    def test_generated_build_output_is_not_policed(self, tmp_path: Path) -> None:
        # A .cs file MSBuild writes into obj/ has no header, and no way to give it one that survives
        # the next build.
        (tmp_path / "obj" / "Debug").mkdir(parents=True)
        (tmp_path / "obj" / "Debug" / "Generated.cs").write_text("// <autogenerated />", "utf-8")
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "Copy.cs").write_text("no header", encoding="utf-8")
        (tmp_path / "Real.cs").write_text("// SPDX-License-Identifier: X", encoding="utf-8")

        found = authored_sources(tmp_path, "*.cs")

        assert [p.name for p in found] == ["Real.cs"]

    def test_a_REAL_source_file_is_still_found_at_any_depth(self, tmp_path: Path) -> None:
        # The other direction: an exclusion list that swallowed real sources would leave the header
        # checks with nothing to check.
        (tmp_path / "a" / "b").mkdir(parents=True)
        (tmp_path / "a" / "b" / "Deep.cs").write_text("x", encoding="utf-8")

        assert [p.name for p in authored_sources(tmp_path, "*.cs")] == ["Deep.cs"]

    def test_a_directory_merely_NAMED_like_a_source_is_not_excluded(self, tmp_path: Path) -> None:
        # `objects/` and `binding/` are ordinary names. Matching on path SEGMENTS rather than on a
        # substring is what keeps the exclusion from quietly eating them.
        for name in ("objects", "binding"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "F.cs").write_text("x", encoding="utf-8")

        assert len(authored_sources(tmp_path, "*.cs")) == 2


class TestTheHeadersAgreeWithTheLicence:
    def test_the_server_sources_carry_the_licence_identifier(self) -> None:
        missing = _missing_header(ROOT / "src" / "vam_mcp", "*.py")
        assert not missing, f"no SPDX header: {missing}"

    def test_the_in_VaM_plugin_sources_carry_it_too(self) -> None:
        missing = _missing_header(ROOT / "bepinex", "*.cs")
        assert not missing, f"no SPDX header: {missing}"

    def test_the_SCRIPTS_carry_it_too(self) -> None:
        """`scripts/` ships in the repo like `src/` and `bepinex/`, so a new script without a
        header fails here."""
        missing = _missing_header(ROOT / "scripts", "*.py")
        assert not missing, f"no SPDX header: {missing}"

    def test_NO_tracked_file_names_the_AGPL_in_its_header(self) -> None:
        # One AGPL header would offer that file on terms the project does not give. Docs that carry
        # an identifier have it as an HTML comment. Tracked files only: a checkout can hold other
        # worktrees' trees under `.claude/worktrees/`.
        tracked = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.py", "*.cs", "*.md"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\0")
        stale = [
            rel
            for rel in tracked
            if rel
            and not rel.startswith("archive/")
            and f"SPDX-License-Identifier: {AGPL_ID}"
            in (ROOT / rel).read_text(encoding="utf-8", errors="replace")[:300]
        ]
        assert not stale, f"still AGPL: {stale}"

    def test_pyproject_declares_the_same_identifier(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        assert project["license"] == LICENCE_ID


class TestTheAuthorTemplateStaysPERMISSIVE:
    @pytest.mark.parametrize("path", [TEMPLATE, HELPER], ids=["template", "helper"])
    def test_the_copy_me_files_are_MIT(self, path: Path) -> None:
        # THE CARVE-OUT THAT MATTERS. Plugin authors copy these into their own plugins; a vam-mcp
        # header here would be a licensing statement nobody meant to make, and it would look like
        # every other file in the repo.
        head = path.read_text(encoding="utf-8")[:200]
        assert f"SPDX-License-Identifier: {MIT_ID}" in head
        assert LICENCE_ID not in head
        assert AGPL_ID not in head

    def test_the_author_guide_says_MIT(self) -> None:
        # The prose and the header must not disagree -- an author reads the guide, not the header.
        assert "MIT" in (ROOT / "examples" / "README.md").read_text(encoding="utf-8")
