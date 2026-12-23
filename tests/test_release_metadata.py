# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Small release-facing claims, each pinned.

- pyproject uses the PEP 639 licence fields (an SPDX expression and the licence file), and says
  what the project is (classifiers, keywords) without a licence classifier.
- the sample VaM package's declared licence agrees with its MIT code.
- CONTRIBUTING says the sign-off is checked by hand, since nothing automates it.
- docs/DEVELOPMENT.md and docs/SUPPORT.md agree on which Claude Desktop route was tested.
- docs/DEVELOPMENT.md says how to let read-only tools through in Claude Desktop.
- AGENTS.local.md, a contributor's own notes, is ignored by git.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _flat(name: str) -> str:
    return " ".join((ROOT / name).read_text(encoding="utf-8").split())


class TestPyproject:
    @staticmethod
    def _doc() -> dict[str, object]:
        return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_the_licence_is_an_spdx_expression_with_its_file(self) -> None:
        project = self._doc()["project"]
        assert isinstance(project, dict)
        assert project["license"] == "LicenseRef-vam-mcp-1.0"
        assert project["license-files"] == ["LICENSE"]

    def test_it_has_classifiers_and_keywords_and_no_licence_classifier(self) -> None:
        project = self._doc()["project"]
        assert isinstance(project, dict)
        classifiers = project["classifiers"]
        assert isinstance(classifiers, list) and classifiers
        # PEP 639: with a licence expression, a "License ::" classifier is an error.
        assert not [c for c in classifiers if c.startswith("License ::")]
        assert any(c.startswith("Programming Language :: Python :: 3") for c in classifiers)
        keywords = project["keywords"]
        assert isinstance(keywords, list) and "mcp" in keywords

    def test_the_build_backend_supports_the_licence_fields(self) -> None:
        # hatchling reads the PEP 639 `license-files` field from 1.27.
        requires = self._doc()["build-system"]
        assert isinstance(requires, dict)
        spec = next(r for r in requires["requires"] if r.startswith("hatchling"))
        match = re.search(r">=\s*1\.(\d+)", spec)
        assert match and int(match.group(1)) >= 27, spec


def test_the_sample_packages_licence_agrees_with_its_mit_code() -> None:
    # VaM's licence list has no MIT. CC BY is the closest permissive value (attribution required,
    # as MIT requires keeping its notice); the credits say the code itself is MIT.
    meta = json.loads(
        (ROOT / "plugins" / "mcp-tools-sample" / "meta.json").read_text(encoding="utf-8")
    )
    assert meta["licenseType"] == "CC BY"
    assert "MIT" in meta["credits"]
    for cs in (ROOT / "plugins" / "mcp-tools-sample" / "Custom").rglob("*.cs"):
        assert "SPDX-License-Identifier: MIT" in cs.read_text(encoding="utf-8")[:300], cs


def test_contributing_says_the_sign_off_is_checked_by_the_maintainer() -> None:
    text = _flat("CONTRIBUTING.md")
    assert "checked by the maintainer before" in text
    assert "no automated check" in text


def test_the_development_and_support_docs_agree_on_which_claude_desktop_route_was_tested() -> None:
    # The .mcpb extension was tested; the hand-written config entry was not.
    support = _flat("docs/SUPPORT.md")
    assert "The `.mcpb` extension, Windows:" in support
    assert "`claude_desktop_config.json` entry has not been checked" in support
    readme = _flat("docs/DEVELOPMENT.md")
    section = readme.split("For **Claude Desktop**", 1)[1][:1500]
    assert "tested on a fresh VaM install;" in section
    assert "`claude_desktop_config.json` entry below is untested" in section


def test_the_docs_say_how_to_let_read_only_tools_through_in_claude_desktop() -> None:
    # In Claude Desktop every tool starts at "Needs approval", so the user has to change it.
    tip = "Read-only tools > Always allow"
    assert tip in _flat("docs/DEVELOPMENT.md")


def test_it_is_declared_stable() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    status = [c for c in project["classifiers"] if c.startswith("Development Status")]
    assert status == ["Development Status :: 5 - Production/Stable"]


def test_a_contributors_local_notes_are_ignored() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "AGENTS.local.md" in [line.strip() for line in lines]
