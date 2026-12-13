"""Pre-launch spec 11 (owner actions): CONTRIBUTING.md with a sign-off rule, and a draft linking
exception for the owner. Both are prose, so these tests pin the parts that can go stale against the
repository: the commands it tells a contributor to run, the files it says are MIT, and that the
exception draft is marked superseded (D-068 replaced the AGPL it was written for).
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.internal_files import internal

ROOT = Path(__file__).resolve().parents[1]
CONTRIBUTING = ROOT / "CONTRIBUTING.md"
EXCEPTION = ROOT / "docs" / "LINKING-EXCEPTION-DRAFT.md"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_contributions_must_be_signed_off_under_the_DCO() -> None:
    text = _text(CONTRIBUTING)
    assert "git commit -s" in text
    assert "Signed-off-by:" in text
    assert "https://developercertificate.org/" in text
    assert "Developer Certificate of Origin 1.1" in text


def test_every_script_it_names_exists() -> None:
    scripts = set(re.findall(r"scripts/([a-z_]+\.py)", _text(CONTRIBUTING)))
    assert scripts
    for name in scripts:
        assert (ROOT / "scripts" / name).is_file(), name


def _ci_commands() -> list[str]:
    """Every command CI runs (installs aside), with the quiet-output flags dropped."""
    lines = []
    for line in (
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8").splitlines()
    ):
        words = r"(?:python|pip|pip-audit|mypy|ruff|pytest|dotnet)(?=\s|$)"
        match = re.match(rf"\s+(?:run:\s+)?({words}.*)", line)
        if match and not re.search(r"\bpip install\b", match.group(1)):
            lines.append(match.group(1).replace(" -v q --nologo", "").strip())
    return lines


def test_it_names_EVERY_command_CI_runs() -> None:
    # Review of Task 14c: a hand-picked list missed the plugin-side tests CI runs, so a contributor
    # changing the MIT helper library would never have run its tests.
    commands = _ci_commands()
    assert "dotnet test tests/csharp-plugin/McpToolsSample.Tests.csproj" in commands
    text = _text(CONTRIBUTING)
    for command in commands:
        assert command in text, command


def test_the_dev_extra_it_installs_exists() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r"^\[project\.optional-dependencies\]\n(?:.*\n)*?dev = \[", pyproject, re.M)
    assert 'pip install -e ".[dev]"' in _text(CONTRIBUTING)


def test_every_project_file_it_names_exists() -> None:
    for rel in ("bepinex/PluginCompileCheck.csproj", "tests/csharp", "SECURITY.md"):
        assert (ROOT / rel).exists(), rel
        assert rel in _text(CONTRIBUTING)


def test_it_points_at_no_file_the_public_repo_lacks() -> None:
    # AGENTS-INTERNAL.md is the maintainers' own and stays out of the public repo; an outside
    # contributor told to read it would find nothing.
    assert "AGENTS-INTERNAL" not in _text(CONTRIBUTING)


def test_it_sends_an_agent_to_the_public_agents_guide() -> None:
    # Owner, 2026-12-12: AGENTS.md went public so outside contributors' agents get the same rules.
    assert "AGENTS.md" in _text(CONTRIBUTING)


def test_the_MIT_places_it_names_really_are_MIT() -> None:
    # The contributor is told which licence their change falls under: those places must carry the
    # MIT header, every source file in them.
    # (The in-VaM test fixtures are mixed -- CONTRIBUTING says "a few" and that the header
    # decides -- so only the two places it calls wholly MIT are checked file by file.)
    for place in ("examples", "plugins/mcp-tools-sample"):
        assert place in _text(CONTRIBUTING), place
        sources = [p for p in (ROOT / place).rglob("*.cs")]
        assert sources, place
        for source in sources:
            head = source.read_text(encoding="utf-8").splitlines()[:3]
            assert any("SPDX-License-Identifier: MIT" in line for line in head), source


def test_the_mixed_fixtures_are_not_called_MIT_wholesale() -> None:
    # Only some of the in-VaM test fixtures carry an MIT header; while that is so, CONTRIBUTING
    # must say "a few" (the first draft said all of them were MIT).
    fixtures = list((ROOT / "tests" / "fixtures" / "vam").glob("*.cs"))
    mit = [
        f
        for f in fixtures
        if any(
            "SPDX-License-Identifier: MIT" in ln
            for ln in f.read_text(encoding="utf-8").splitlines()[:3]
        )
    ]
    if fixtures and len(mit) < len(fixtures):
        assert "a few in-VaM test fixtures" in _text(CONTRIBUTING)


def test_the_linking_exception_draft_is_SUPERSEDED_and_never_entered_the_licence() -> None:
    # D-068: the exception was an AGPL section 7 permission. The vam-mcp Licence has no copyleft
    # for it to relax, so the draft stays only as history and must say so at the top.
    draft = _text(internal(EXCEPTION))
    assert "Status: superseded" in draft
    assert "Additional permission under GNU AGPL version 3 section 7" not in _text(ROOT / "LICENSE")
    bridge = (ROOT / "bepinex" / "VamMcpBridge.cs").read_text(encoding="utf-8").splitlines()[0]
    assert bridge == "// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0"


def test_it_says_which_licence_a_contribution_comes_under() -> None:
    # The vam-mcp Licence licenses what a contributor sends to the author to ship and relicense;
    # CONTRIBUTING must say that, not the AGPL's "you keep it under the file's licence".
    text = " ".join(_text(CONTRIBUTING).split())
    assert "vam-mcp Licence" in text
    assert "relicense" in text
    assert "source-available" in text
    assert "AGPL" not in text
    assert "copyleft" not in text
