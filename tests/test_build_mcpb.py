# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The Claude Desktop extension (.mcpb), built from this checkout.

A `uv`-type bundle (MCPB manifest 0.4, modelcontextprotocol/mcpb MANIFEST.md + examples/
hello-world-uv): the package's pyproject + tracked source, no bundled dependencies -- the host runs
`uv run --frozen --directory ${__dirname} vam-mcp`, so the user needs no Python of their own.
Installing is the user's act (drag onto Settings > Desktop app > Extensions); this only builds it.

The bundle must install the SAME dependency versions requirements.lock pins and pip-audit checks,
on the Python CI tests, from committed files only, byte-for-byte reproducibly, and validate
against the official schema without the network (vendored in tests/fixtures/mcpb, MIT,
Anthropic).
"""

from __future__ import annotations

import json
import subprocess
import tomllib
import zipfile
from pathlib import Path

import jsonschema
import pytest

from scripts import build_mcpb
from scripts.build_mcpb import build, dirty_paths, lock_pins, manifest, project_version

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "tests" / "fixtures" / "mcpb" / "mcpb-manifest-v0.4.schema.json"


def _fake_lock(staged: Path) -> None:
    # The real lock step runs `uv lock` (network); the bundle's shape is what is tested here.
    (staged / "uv.lock").write_text("# test lock\n", encoding="utf-8")


def _bundle(tmp_path: Path, name: str = "vam-mcp.mcpb") -> zipfile.ZipFile:
    return zipfile.ZipFile(build(tmp_path / name, lock=_fake_lock))


def test_the_bundle_carries_the_package_and_nothing_it_should_not(tmp_path: Path) -> None:
    names = set(_bundle(tmp_path).namelist())
    assert {"manifest.json", "pyproject.toml", "README.md", "LICENSE"} <= names
    assert {"uv.lock", ".python-version"} <= names
    assert "src/vam_mcp/__main__.py" in names and "src/vam_mcp/server.py" in names
    assert not [n for n in names if "__pycache__" in n or n.endswith((".pyc", ".pyo"))]
    allowed = ("src/vam_mcp/", "manifest.json", "pyproject.toml", "README.md", "LICENSE")
    assert all(n.startswith(allowed) or n in {"uv.lock", ".python-version"} for n in names)


def test_only_committed_package_files_ship(tmp_path: Path) -> None:
    # An untracked scratch file in src/vam_mcp must never reach users.
    package = tmp_path / "src" / "vam_mcp"
    package.mkdir(parents=True)
    (package / "a.py").write_text("x = 1\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    (package / "scratch.py").write_text("x = 2\n", encoding="utf-8")
    assert build_mcpb.package_files(tmp_path) == [package / "a.py"]
    assert build_mcpb.package_files(), "the real package lists nothing"


def test_a_dirty_tree_is_reported(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "vam_mcp").mkdir(parents=True)
    tracked = repo / "src" / "vam_mcp" / "a.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"],
        cwd=repo,
        check=True,
    )
    assert dirty_paths(repo) == []
    tracked.write_text("x = 2\n", encoding="utf-8")
    assert dirty_paths(repo) == ["src/vam_mcp/a.py"]


def test_the_manifest_is_valid_against_the_official_0_4_schema() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.validate(manifest(), schema)


def test_the_manifest_runs_the_frozen_lock_with_the_VaM_folder_setting() -> None:
    m = manifest()
    assert m["manifest_version"] == "0.4"
    assert m["name"] == "vam-mcp" and m["version"] == project_version()
    server = m["server"]
    assert server["type"] == "uv" and server["mcp_config"]["command"] == "uv"
    # --frozen installs exactly the shipped uv.lock instead of re-resolving at first start.
    assert server["mcp_config"]["args"] == [
        "run",
        "--frozen",
        "--directory",
        "${__dirname}",
        "vam-mcp",
    ]
    assert server["mcp_config"]["env"]["VAM_MCP_VAM_ROOT"] == "${user_config.vam_root}"
    cfg = m["user_config"]["vam_root"]
    assert cfg["type"] == "directory" and cfg["required"] is False
    # With a default, an unset setting substitutes to "" instead of the literal placeholder.
    assert cfg["default"] == ""
    assert m["compatibility"]["platforms"] == ["win32"]
    assert m["tools_generated"] is True


def test_the_manifest_offers_the_update_check_switch() -> None:
    # Turning the daily check off must not need a terminal.
    m = manifest()
    assert m["server"]["mcp_config"]["env"]["VAM_MCP_UPDATE_CHECK"] == (
        "${user_config.update_check}"
    )
    cfg = m["user_config"]["update_check"]
    assert cfg["type"] == "boolean" and cfg["default"] is True and cfg["required"] is False


def test_the_entry_point_exists_in_the_bundle(tmp_path: Path) -> None:
    z = _bundle(tmp_path)
    m = json.loads(z.read("manifest.json"))
    assert m["server"]["entry_point"] in z.namelist()


def test_the_bundle_pins_the_python_CI_tests(tmp_path: Path) -> None:
    # uv would otherwise pick whatever Python is newest on the machine.
    z = _bundle(tmp_path)
    assert z.read(".python-version").decode("utf-8").strip() == build_mcpb.PYTHON_PIN
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f'"{build_mcpb.PYTHON_PIN}"' in ci


def test_the_shipped_pyproject_constrains_every_lock_pin(tmp_path: Path) -> None:
    # The uv.lock built from it then resolves the versions requirements.lock hash-pins and
    # pip-audit checks, not whatever is newest on the day a user first starts the extension.
    z = _bundle(tmp_path)
    shipped = tomllib.loads(z.read("pyproject.toml").decode("utf-8"))
    pins = lock_pins((ROOT / "requirements.lock").read_text(encoding="utf-8"))
    assert pins and shipped["tool"]["uv"]["constraint-dependencies"] == pins
    original = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert shipped["project"] == original["project"]


def test_lock_pins_reads_name_and_version_and_drops_markers_and_hashes() -> None:
    text = (
        "# header\n"
        "anyio==4.14.2 \\\n"
        "    --hash=sha256:aa\n"
        "    # via mcp\n"
        "colorama==0.4.6 ; sys_platform == 'win32' \\\n"
        "    --hash=sha256:bb\n"
    )
    assert lock_pins(text) == ["anyio==4.14.2", "colorama==0.4.6"]


def test_two_builds_are_byte_identical(tmp_path: Path) -> None:
    # A fixed timestamp and mode per entry, so a published bundle can be rebuilt and compared.
    first = build(tmp_path / "a.mcpb", lock=_fake_lock)
    second = build(tmp_path / "b.mcpb", lock=_fake_lock)
    assert first.read_bytes() == second.read_bytes()
    # Two builds inside zip's 2-second time resolution match by luck; pin the stamp itself.
    with zipfile.ZipFile(first) as z:
        stamps = {(i.date_time, i.external_attr) for i in z.infolist()}
    assert stamps == {((1980, 1, 1, 0, 0, 0), 0o644 << 16)}


def test_the_manifest_licence_is_the_projects() -> None:
    # Claude Desktop shows this field. It must name the licence pyproject declares and the
    # bundle's own LICENSE carries.
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest()["license"] == declared["project"]["license"] == "LicenseRef-vam-mcp-1.0"


def test_the_manifest_version_is_the_projects() -> None:
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest()["version"] == declared["project"]["version"]


def test_main_refuses_a_dirty_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(build_mcpb, "dirty_paths", lambda root=None: ["src/vam_mcp/x.py"])
    assert build_mcpb.main(["--out", str(tmp_path / "x.mcpb")]) == 1
    assert not (tmp_path / "x.mcpb").exists()
