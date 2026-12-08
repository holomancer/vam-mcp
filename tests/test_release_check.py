# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""scripts/release_check.py: each mechanised checklist item fails on the drift it exists to catch.

Each check reads the module-level ``ROOT``, so a test points it at a small fake tree and shows the
check failing on the bad shape and passing on the good one (final review, 2026-11-18).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "release_check.py"

OURS = "// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n"
MIT = "// SPDX-License-Identifier: MIT\n"
PY_OURS = "# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n"
#: The licence the project left (D-068). A header still naming it is drift, not a valid header.
#: Built in two parts so a search-and-replace over the tree can't rewrite it into a valid one.
OLD = "// SPDX-License-Identifier: " + "AGPL-3.0-or-later\n"


@pytest.fixture
def rc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_check_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_check_under_test"] = module
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _pyproject(root: Path, version: str) -> None:
    _write(root, "pyproject.toml", f'[project]\nname = "x"\nversion = "{version}"\n')


def _plugin(root: Path, version: str) -> None:
    _write(
        root,
        "bepinex/VamMcpBridge.cs",
        OURS + f'    [BepInPlugin("vam.mcp.bridge", "VaM MCP", "{version}")]\n',
    )


class TestPluginVersionAgreement:
    """`vam-mcp update` compares the INSTALLED DLL's [BepInPlugin] version with the release tag."""

    def test_fails_when_the_plugin_version_differs_from_pyproject(
        self, rc: ModuleType, tmp_path: Path
    ) -> None:
        _pyproject(tmp_path, "0.0.1")
        _plugin(tmp_path, "0.1.0")
        result = rc.check_plugin_version_agreement()
        assert not result.ok
        assert "0.1.0" in result.detail and "0.0.1" in result.detail

    def test_passes_when_they_match(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.1")
        _plugin(tmp_path, "0.0.1")
        assert rc.check_plugin_version_agreement().ok

    def test_fails_when_the_attribute_cannot_be_read(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.1")
        _write(tmp_path, "bepinex/VamMcpBridge.cs", OURS + "class Nothing {}\n")
        assert not rc.check_plugin_version_agreement().ok

    def test_is_in_the_checklist(self, rc: ModuleType) -> None:
        assert rc.check_plugin_version_agreement in rc.all_checks()

    def test_the_real_tree_agrees(self) -> None:
        spec = importlib.util.spec_from_file_location("release_check_real", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["release_check_real"] = module
        spec.loader.exec_module(module)
        result = module.check_plugin_version_agreement()
        assert result.ok, result.detail


class TestSpdxHeaders:
    def _good_tree(self, root: Path) -> None:
        _write(root, "src/vam_mcp/a.py", PY_OURS)
        _write(root, "scripts/b.py", PY_OURS)
        _write(root, "bepinex/C.cs", OURS)
        _write(root, "examples/VamMcpExampleTool.cs", MIT)
        _write(root, "plugins/mcp-tools-sample/Custom/Scripts/X/VamMcpTools.cs", MIT)

    def test_a_good_tree_passes(self, rc: ModuleType, tmp_path: Path) -> None:
        self._good_tree(tmp_path)
        result = rc.check_spdx_headers()
        assert result.ok, result.detail

    def test_a_cs_source_with_no_header_fails(self, rc: ModuleType, tmp_path: Path) -> None:
        self._good_tree(tmp_path)
        _write(tmp_path, "bepinex/D.cs", "using System;\n")
        result = rc.check_spdx_headers()
        assert not result.ok
        assert "D.cs" in result.detail

    def test_the_sample_plugins_vendored_helper_must_be_mit(
        self, rc: ModuleType, tmp_path: Path
    ) -> None:
        self._good_tree(tmp_path)
        _write(tmp_path, "plugins/mcp-tools-sample/Custom/Scripts/X/VamMcpTools.cs", OURS)
        result = rc.check_spdx_headers()
        assert not result.ok
        assert "VamMcpTools.cs" in result.detail

    def test_a_leftover_AGPL_header_fails(self, rc: ModuleType, tmp_path: Path) -> None:
        self._good_tree(tmp_path)
        _write(tmp_path, "bepinex/Old.cs", OLD)
        result = rc.check_spdx_headers()
        assert not result.ok
        assert "Old.cs" in result.detail

    def test_a_missing_sample_helper_fails(self, rc: ModuleType, tmp_path: Path) -> None:
        # A glob that matches nothing must not read as "all carry the MIT header".
        self._good_tree(tmp_path)
        (tmp_path / "plugins/mcp-tools-sample/Custom/Scripts/X/VamMcpTools.cs").unlink()
        assert not rc.check_spdx_headers().ok


class TestLicenceShipped:
    def test_the_vam_mcp_licence_passes(self, rc: ModuleType, tmp_path: Path) -> None:
        _write(tmp_path, "LICENSE", "vam-mcp Licence 1.0\n\nLicenseRef-vam-mcp-1.0\n")
        result = rc.check_license_shipped()
        assert result.ok, result.detail

    def test_the_old_AGPL_text_fails(self, rc: ModuleType, tmp_path: Path) -> None:
        _write(tmp_path, "LICENSE", "GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3\n")
        assert not rc.check_license_shipped().ok

    def test_no_licence_fails(self, rc: ModuleType) -> None:
        assert not rc.check_license_shipped().ok


class TestChangelogSection:
    def test_fails_with_no_unreleased_or_current_version_section(
        self, rc: ModuleType, tmp_path: Path
    ) -> None:
        _pyproject(tmp_path, "0.0.2")
        _write(tmp_path, "CHANGELOG.md", "# Changelog\n\n## [0.0.1] - 2026-01-01\n")
        assert not rc.check_changelog_section().ok

    def test_passes_with_an_unreleased_section(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.2")
        _write(tmp_path, "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n- x\n")
        assert rc.check_changelog_section().ok

    def test_passes_with_the_current_version_section(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.2")
        _write(tmp_path, "CHANGELOG.md", "# Changelog\n\n## [0.0.2] - 2026-12-01\n")
        assert rc.check_changelog_section().ok

    def test_is_in_the_checklist(self, rc: ModuleType) -> None:
        assert rc.check_changelog_section in rc.all_checks()


class TestReleaseMode:
    """`--release` (the workflow's tag run): the section must be CUT, and the tag must match."""

    def test_unreleased_alone_fails_in_release_mode(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.2")
        _write(tmp_path, "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## [0.0.1]\n")
        assert not rc.check_changelog_section(release=True).ok

    def test_the_cut_section_passes_in_release_mode(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.2")
        _write(tmp_path, "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## [0.0.2] - 2026\n")
        assert rc.check_changelog_section(release=True).ok

    def test_the_tag_must_name_the_pyproject_version(self, rc: ModuleType, tmp_path: Path) -> None:
        _pyproject(tmp_path, "0.0.1")
        assert rc.check_tag("v0.0.1").ok
        assert not rc.check_tag("v0.0.2").ok
        assert not rc.check_tag("0.0.1").ok  # the updater's tags carry the v

    def test_main_runs_both_in_release_mode(
        self, rc: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []

        def fake(name: str) -> object:
            def check() -> object:
                seen.append(name)
                return rc.Result(name, True, "")

            return check

        monkeypatch.setattr(rc, "all_checks", lambda: [fake("plain")])
        monkeypatch.setattr(
            rc, "check_changelog_section", lambda release=False: rc.Result("cl", release, "")
        )
        monkeypatch.setattr(rc, "check_tag", lambda tag: rc.Result("tag", tag == "v9", ""))
        assert rc.main(["--release", "--tag", "v9"]) == 0
        assert rc.main(["--release", "--tag", "v8"]) == 1
        assert rc.main(["--tag", "v9"]) == 2  # a tag check belongs to a release run
        assert rc.main([]) == 0


def test_the_gate_wording_does_not_count_the_gates(rc: ModuleType) -> None:
    # "the ten CI gates" went stale as gates were added; the item now names the workflow instead.
    names = [name for name, _why in rc.CANNOT_CHECK_HERE]
    assert not any("ten" in name.split() for name in names), names


def test_the_version_docstring_names_the_plugin_not_the_hub(rc: ModuleType) -> None:
    # `vam-mcp update` compares the INSTALLED PLUGIN's version (P0-13), not `__version__`.
    doc = rc.check_version_agreement.__doc__ or ""
    assert "compares `vam_mcp.__version__`" not in doc


class TestReleaseSource:
    """D-075: a release's daily check asks this project's own repo. With "none" (as before the
    first release) nobody would hear about the next one."""

    @staticmethod
    def _updater(root: Path, source: str) -> None:
        _write(
            root,
            "src/vam_mcp/updater.py",
            PY_OURS + f'DEFAULT_REPO = "holomancer/vam-mcp"\nRELEASE_SOURCE: str = {source}\n',
        )

    def test_none_fails(self, rc: ModuleType, tmp_path: Path) -> None:
        self._updater(tmp_path, '"none"')
        assert not rc.check_release_source().ok

    def test_another_repo_fails(self, rc: ModuleType, tmp_path: Path) -> None:
        self._updater(tmp_path, '"someone-else/vam-mcp"')
        assert not rc.check_release_source().ok

    def test_this_repo_passes(self, rc: ModuleType, tmp_path: Path) -> None:
        self._updater(tmp_path, '"holomancer/vam-mcp"')
        assert rc.check_release_source().ok

    def test_is_in_the_checklist(self, rc: ModuleType) -> None:
        assert rc.check_release_source in rc.all_checks()

    def test_the_real_tree_passes(self) -> None:
        spec = importlib.util.spec_from_file_location("release_check_real_source", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["release_check_real_source"] = module
        spec.loader.exec_module(module)
        assert module.check_release_source().ok


def test_the_backlog_check_passes_where_the_backlog_is_not_carried(rc: ModuleType) -> None:
    # P3-2: the plan (BACKLOG.md and its parser) stays in the private repo. The public repo's
    # release run must not fail on a file it never has; the private repo still runs the check.
    result = rc.check_backlog_has_no_ghosts()
    assert result.ok
    assert "private repo" in result.detail


def test_the_user_docs_cover_both_halves_across_readme_and_development(rc: ModuleType) -> None:
    # The README became the user entry point and the developer material moved to
    # docs/DEVELOPMENT.md (#332); the check read only README.md and failed every release.
    _write(rc.ROOT, "README.md", "Install BepInEx, then VamMcpBridge.dll comes in the zip.")
    _write(rc.ROOT, "docs/DEVELOPMENT.md", "Run vam-mcp configure; later, vam-mcp update.")
    result = rc.check_readme_documents_both_halves()
    assert result.ok, result.detail
