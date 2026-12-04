# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""AGENTS.md principle 8, narrowed to PowerShell and then given teeth (user, 2026-08-24).

THE RULE USED TO SAY `.py` / `.ps1` / `.cs` / config, and it was NOT TRUE: six files carried em
dashes, arrows and section signs, and nothing checked. A rule nothing enforces is a suggestion, and
this one had quietly become one.

WHY POWERSHELL AND NOTHING ELSE. The reason the rule was written down is that **Windows PowerShell
5.1 mis-parses non-ASCII** -- it reads a UTF-8 file as ANSI unless there is a BOM, so a stray em
dash inside a string or even a comment can turn into mojibake or a parse error. That hazard is
specific to the PowerShell parser. Python source is UTF-8 by language spec; C# is compiled by csc
from a declared encoding; neither goes near PowerShell in this repo. Applying the rule to them was
cargo-culting the letter of a constraint past the machine that has it.

WHAT THIS GUARDS TODAY: NOTHING, AND THAT IS STATED RATHER THAN IMPLIED. This repo contains ZERO
PowerShell files (`git ls-files "*.ps1"` -> 0). The one `.ps1` it ever executes -- Cecil's
`probe_api.ps1`, driven by `scripts/stub_freshness.py` -- lives in the SIBLING repo, outside this
gate's reach and outside CI's (that gate is local-only, since it needs the real VaM assemblies). So
the invariant below passes vacuously right now, and a second test makes that vacuity LOUD: the day
someone adds the first PowerShell file, it fails and asks them to confirm the gate has teeth.
Otherwise a green check would be mistaken for protection that does not exist.
"""

from __future__ import annotations

from pathlib import Path

from tests.repo_files import ROOT, non_ascii_offenders, sources_matching

#: The PowerShell parser's own file types. `.cmd`/`.bat` are cmd.exe's and are deliberately NOT
#: here -- the rule was narrowed to PowerShell, not to "Windows scripting".
POWERSHELL_PATTERNS = ("*.ps1", "*.psm1", "*.psd1")


class TestTheScanner:
    """The scanner needs its own tests or the invariant below is untestable: with no PowerShell
    file in the repo, an invariant asserting "no offenders" cannot fail for any reason."""

    def test_a_non_ascii_character_is_reported_with_its_line_and_what_it_was(
        self, tmp_path: Path
    ) -> None:
        # The three that actually appear in this project's prose, and the exact hazard: PowerShell
        # 5.1 reading UTF-8 as ANSI turns each into mojibake.
        script = tmp_path / "deploy.ps1"
        script.write_text(
            "Write-Output 'fine'\nWrite-Output 'em — dash'\n# arrow → here\n",
            encoding="utf-8",
        )

        offenders = non_ascii_offenders([script])

        assert [(o.line, o.characters) for o in offenders] == [(2, "—"), (3, "→")]
        assert offenders[0].path.name == "deploy.ps1"

    def test_a_pure_ASCII_file_reports_nothing(self, tmp_path: Path) -> None:
        script = tmp_path / "ok.ps1"
        script.write_text('param([string]$Type)\nWrite-Output "-> $Type"\n', encoding="utf-8")

        assert non_ascii_offenders([script]) == []

    def test_every_offending_character_on_a_line_is_reported_not_just_the_first(
        self, tmp_path: Path
    ) -> None:
        # Reporting one per line would understate the work of fixing it, and the fixer would come
        # back a second time for the same line.
        script = tmp_path / "many.ps1"
        script.write_text("# § and — and →\n", encoding="utf-8")

        assert [o.characters for o in non_ascii_offenders([script])] == ["§—→"]

    def test_a_file_that_cannot_be_DECODED_as_utf8_is_an_offender_not_a_crash(
        self, tmp_path: Path
    ) -> None:
        # A file saved as ANSI is exactly the state the rule exists to prevent, so the scanner must
        # report it rather than raise UnicodeDecodeError and take the whole gate down with it.
        script = tmp_path / "ansi.ps1"
        script.write_bytes(b"Write-Output 'em \x97 dash'\n")

        offenders = non_ascii_offenders([script])

        assert len(offenders) == 1
        assert "not valid UTF-8" in offenders[0].characters

    def test_EVERY_powershell_pattern_is_searched_not_just_the_first(self, tmp_path: Path) -> None:
        # Found by the mutation sweep: `patterns[:1]` survived every other test here, because they
        # all stage `.ps1` and nothing else. PowerShell parses modules (`.psm1`) and manifests
        # (`.psd1`) with the SAME parser and the same ANSI hazard, so a gate that quietly scanned
        # only one of the three would leave two file types unguarded while reporting green.
        for name in ("a.ps1", "b.psm1", "c.psd1", "ignored.txt"):
            (tmp_path / name).write_text("# fine", encoding="utf-8")

        found = sources_matching(tmp_path, POWERSHELL_PATTERNS)

        assert [p.name for p in found] == ["a.ps1", "b.psm1", "c.psd1"]

    def test_generated_directories_are_not_scanned(self, tmp_path: Path) -> None:
        # Same exclusion the licence-header scan uses, from the same helper: a gate that polices
        # build output fails for reasons nobody can fix in a way that persists.
        (tmp_path / "obj").mkdir()
        (tmp_path / "obj" / "generated.ps1").write_text("# —", encoding="utf-8")
        (tmp_path / "real.ps1").write_text("# fine", encoding="utf-8")

        assert [p.name for p in sources_matching(tmp_path, POWERSHELL_PATTERNS)] == ["real.ps1"]


class TestTheRepoInvariant:
    def test_every_PowerShell_file_in_this_repo_is_ASCII(self) -> None:
        offenders = non_ascii_offenders(sources_matching(ROOT, POWERSHELL_PATTERNS))
        assert not offenders, "non-ASCII in PowerShell source: " + "; ".join(
            f"{o.path.relative_to(ROOT).as_posix()}:{o.line} {o.characters!r}" for o in offenders
        )

    def test_the_repo_currently_has_NO_PowerShell_files_at_all(self) -> None:
        """MAKE THE VACUITY LOUD -- the check above cannot fail today, and a green tick would
        otherwise be read as protection that exists.

        This is a deliberate change detector, the same shape as `parked_of(BACKLOG) == []`: when the
        first PowerShell file lands, this fails and the person adding it has to confirm the gate now
        has teeth (and delete this test). Better a failure that asks one question than a gate
        everyone assumes is working.
        """
        found = sources_matching(ROOT, POWERSHELL_PATTERNS)
        assert found == [], (
            "PowerShell files now exist -- the ASCII gate above is no longer vacuous. Confirm it "
            f"covers them and delete this test. Found: {[p.name for p in found]}"
        )


def test_the_NARROWING_is_load_bearing_python_here_really_does_carry_non_ascii() -> None:
    """The narrowing pinned as a DECISION, with a check that can actually fail.

    The first draft of this test asserted `non_ascii_offenders(...) is not None` -- a list is always
    not-None, so it could not have failed, which is the exact shape this project's own evidence
    discipline calls out. What matters is whether the narrowing does any WORK: if the repo happened
    to be all-ASCII anyway, widening the patterns back to `*.py` would break nothing until someone
    typed an em dash, and the decision would be untested either way.

    MEASURED 2026-08-24: six files under `src/` and `tests/` carry non-ASCII (em dashes, arrows,
    section signs). So the invariant above would go RED THE MOMENT `*.py` joined
    POWERSHELL_PATTERNS -- which is what makes the narrowing a real decision rather than a
    preference, and re-widening it a deliberate act with a failing test attached.
    """
    python_offenders = non_ascii_offenders(
        sources_matching(ROOT / "src", ("*.py",)) + sources_matching(ROOT / "tests", ("*.py",))
    )

    assert python_offenders, (
        "expected python sources here to carry non-ASCII; if the repo is now all-ASCII this test "
        "no longer demonstrates anything and the narrowing is untested either way"
    )
    assert "*.py" not in POWERSHELL_PATTERNS
    assert "*.cs" not in POWERSHELL_PATTERNS
