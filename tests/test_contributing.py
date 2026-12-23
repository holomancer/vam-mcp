"""CONTRIBUTING.md carries a sign-off rule. It is prose, so these tests pin the parts that can go
stale against the repository: the commands it tells a contributor to run, the files it says are
MIT, and that the LICENSE carries no AGPL section 7 permission.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRIBUTING = ROOT / "CONTRIBUTING.md"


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
    # A hand-picked list would miss the plugin-side tests CI runs, so a contributor changing the
    # MIT helper library would never run its tests.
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
    # A path under one of the repo's folders, or one with a file extension under any folder.
    folders = "|".join(re.escape(p.name) for p in ROOT.iterdir() if p.is_dir())
    text = re.sub(r"https?://\S+", "", _text(CONTRIBUTING))
    named = set(re.findall(rf"(?<![\w./-])(?:{folders})/[\w./-]*\w", text))
    named |= set(re.findall(r"(?<![\w./-])[\w-][\w.-]*/[\w./-]*\.[a-z]{2,6}\b", text))
    assert {"bepinex/PluginCompileCheck.csproj", "scripts/build_plugin.py"} <= named
    assert [rel for rel in sorted(named) if not (ROOT / rel).exists()] == []


def _missing_files(text: str) -> list[str]:
    """Every .md file and relative link target `text` names that is not in the repo."""
    named = set(re.findall(r"[\w./-]+\.md\b", text))
    for target in re.findall(r"\]\(([^)\s]+)\)", text):
        if not target.startswith(("http://", "https://", "mailto:", "#")):
            named.add(target.split("#")[0])
    return sorted(n for n in named if n and not (ROOT / n).exists())


def test_it_points_at_no_missing_file() -> None:
    # A contributor told to read a file that is not in the repo would find nothing.
    assert _missing_files(_text(CONTRIBUTING)) == []


def test_the_missing_file_check_can_fail() -> None:
    assert _missing_files("Read docs/NO-SUCH-FILE.md and [x](no/such/dir).") == [
        "docs/NO-SUCH-FILE.md",
        "no/such/dir",
    ]


def test_it_sends_an_agent_to_the_public_agents_guide() -> None:
    # Outside contributors' agents need the same rules.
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
    # must say "a few", not claim all of them are MIT.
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


def test_the_licence_carries_no_linking_exception_permission() -> None:
    # The vam-mcp Licence has no copyleft, so the LICENSE must not carry an AGPL section 7
    # permission, and the bridge source carries the vam-mcp licence header.
    assert "Additional permission under GNU AGPL version 3 section 7" not in _text(ROOT / "LICENSE")
    bridge = (ROOT / "bepinex" / "VamMcpBridge.cs").read_text(encoding="utf-8").splitlines()[0]
    assert bridge == "// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0"


def test_it_says_which_licence_a_contribution_comes_under() -> None:
    # The vam-mcp Licence licenses what a contributor sends to the author to ship and relicense;
    # CONTRIBUTING must say that, and must not describe a copyleft licence.
    text = " ".join(_text(CONTRIBUTING).split())
    assert "vam-mcp Licence" in text
    assert "relicense" in text
    assert "source-available" in text
    assert "AGPL" not in text
    assert "copyleft" not in text
