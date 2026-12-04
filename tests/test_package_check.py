# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-4: a packaging check -- what a `pip install vam-mcp` would actually get.

Found when it was first run (2026-11-15): the sdist shipped EVERYTHING git tracks -- docs/evidence,
docs/audit, archive/, BACKLOG.md, REVIEW-LOG.md, every test -- 2.7 MB of internal material that
P3-2 says must not go public, and a PyPI upload would have published it. The sdist is now an
explicit include list, and this check refuses anything outside it. The wheel must carry the whole
committed package (incl. the manifest schema and py.typed), the `vam-mcp` entry point and the
pyproject's version; `--install` then installs it into a fresh venv and runs it.
"""

from __future__ import annotations

import io
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

from scripts import package_check as pc

VERSION = pc.project_version()


def _wheel(tmp_path: Path, *, drop: str = "", extra: str = "", version: str = VERSION) -> Path:
    path = tmp_path / f"vam_mcp-{version}-py3-none-any.whl"
    dist = f"vam_mcp-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as z:
        for name in pc.package_files():
            if name != drop:
                z.writestr(name.removeprefix("src/"), "x")
        z.writestr(
            f"{dist}/METADATA", f"Metadata-Version: 2.4\nName: vam-mcp\nVersion: {version}\n"
        )
        z.writestr(
            f"{dist}/entry_points.txt", "[console_scripts]\nvam-mcp = vam_mcp.runtime:main\n"
        )
        z.writestr(f"{dist}/licenses/LICENSE", "vam-mcp Licence 1.0")
        z.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\n")
        z.writestr(f"{dist}/RECORD", "")
        if extra:
            z.writestr(extra, "x")
    return path


def _sdist(tmp_path: Path, *, extra: str = "", drop: str = "") -> Path:
    path = tmp_path / f"vam_mcp-{VERSION}.tar.gz"
    root = f"vam_mcp-{VERSION}"
    names = [*pc.package_files(), "pyproject.toml", "PKG-INFO", "README.md", "LICENSE"]
    with tarfile.open(path, "w:gz") as t:
        for name in [n for n in names if n != drop] + ([extra] if extra else []):
            data = b"x"
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return path


def test_a_complete_wheel_passes(tmp_path: Path) -> None:
    assert pc.check_wheel(_wheel(tmp_path)) == []


def test_a_wheel_missing_a_package_file_fails(tmp_path: Path) -> None:
    problems = pc.check_wheel(_wheel(tmp_path, drop="src/vam_mcp/manifest.schema.json"))
    assert any("manifest.schema.json" in p for p in problems)


def test_a_wheel_with_a_stray_file_fails(tmp_path: Path) -> None:
    problems = pc.check_wheel(_wheel(tmp_path, extra="tests/test_secret.py"))
    assert any("tests/test_secret.py" in p for p in problems)


def test_a_wheel_with_the_wrong_version_fails(tmp_path: Path) -> None:
    assert any("version" in p.lower() for p in pc.check_wheel(_wheel(tmp_path, version="9.9.9")))


def test_a_wheel_without_the_console_script_fails(tmp_path: Path) -> None:
    path = _wheel(tmp_path)
    # Rewrite the entry points without vam-mcp.
    with zipfile.ZipFile(path) as z:
        items = {n: z.read(n) for n in z.namelist()}
    ep = next(n for n in items if n.endswith("entry_points.txt"))
    items[ep] = b"[console_scripts]\nsomething = x:y\n"
    with zipfile.ZipFile(path, "w") as z:
        for n, data in items.items():
            z.writestr(n, data)
    assert any("vam-mcp" in p for p in pc.check_wheel(path))


def test_a_minimal_sdist_passes(tmp_path: Path) -> None:
    assert pc.check_sdist(_sdist(tmp_path)) == []


@pytest.mark.parametrize(
    "leak",
    [
        "docs/evidence/live-2026.json",
        "BACKLOG.md",
        "archive/SPEC.md",
        "tests/test_x.py",
        ".env",
        "src/vam_mcp_internal/notes.py",  # a sibling of the package folder is not the package
    ],
)
def test_an_sdist_carrying_internal_material_fails(tmp_path: Path, leak: str) -> None:
    problems = pc.check_sdist(_sdist(tmp_path, extra=leak))
    assert any(leak in p for p in problems)


def test_an_sdist_that_cannot_build_the_package_fails(tmp_path: Path) -> None:
    assert pc.check_sdist(_sdist(tmp_path, drop="pyproject.toml"))


def test_the_project_declares_the_sdist_include_list() -> None:
    import tomllib

    data = tomllib.loads((pc.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    include = data["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    assert "/src/vam_mcp" in include
    # Anchored: gitignore-style patterns, so a bare "README.md" also took docs/eval/README.md.
    assert all(i.startswith("/") for i in include)
    assert not any(i.lstrip("/").startswith(("docs", "tests", "archive")) for i in include)


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build")
def test_the_REAL_build_passes_the_checks(tmp_path: Path) -> None:
    wheel, sdist = pc.build(tmp_path)
    assert pc.check_wheel(wheel) == []
    assert pc.check_sdist(sdist) == []


# --- review of the first cut -------------------------------------------------------------------


class _FakeRun:
    """Records each command; `fail` names the step (its 2nd and 3rd words) that should fail."""

    def __init__(self, fail: str = "") -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, cmd: list[str], **kw: object) -> object:
        import subprocess

        self.calls.append(cmd)
        step = " ".join(cmd[1:3])
        if self.fail and step == self.fail:
            return subprocess.CompletedProcess(cmd, 1, "", "colorama>=0.4 is not installed")
        out = f"vam-mcp {VERSION}\n" if "--version" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")


def test_install_runs_pip_check_so_an_unlocked_dependency_fails(tmp_path: Path) -> None:
    # Review I1: a dependency added to pyproject without re-locking installed UNPINNED for users
    # while this check said OK. `uv pip check` catches a requirement the lock did not supply.
    run = _FakeRun(fail="pip check")
    problems = pc.install_check(tmp_path / "x.whl", tmp_path, run=run)
    assert problems and "pip check" in problems[0] and "colorama" in problems[0]


def test_install_proves_the_schema_file_is_readable_not_just_importable(tmp_path: Path) -> None:
    # Review I3: the schema loads lazily, so `import vam_mcp.manifest` never touched the file.
    run = _FakeRun()
    assert pc.install_check(tmp_path / "x.whl", tmp_path, run=run) == []
    smoke = next(c for c in run.calls if "-c" in c)
    assert "load_manifest_schema()" in smoke[-1]
    assert any(c[1:3] == ["pip", "check"] for c in run.calls)


def test_a_wheel_with_an_EXTRA_dist_info_file_fails(tmp_path: Path) -> None:
    path = _wheel(tmp_path, extra=f"vam_mcp-{VERSION}.dist-info/payload.py")
    assert any("payload.py" in p for p in pc.check_wheel(path))


def _sdist_with(tmp_path: Path, member: tarfile.TarInfo) -> Path:
    path = _sdist(tmp_path)
    with tarfile.open(path, "r:gz") as t:
        items = [
            (m, (t.extractfile(m) or io.BytesIO()).read() if m.isfile() else b"")
            for m in t.getmembers()
        ]
    with tarfile.open(path, "w:gz") as t:
        for m, data in items:
            t.addfile(m, io.BytesIO(data))
        t.addfile(member, io.BytesIO(b"x") if member.isfile() else None)
    return path


def test_an_sdist_file_outside_its_top_folder_fails(tmp_path: Path) -> None:
    member = tarfile.TarInfo("stray.txt")
    member.size = 1
    assert any("stray.txt" in p for p in pc.check_sdist(_sdist_with(tmp_path, member)))


def test_an_sdist_LINK_fails_whatever_it_points_at(tmp_path: Path) -> None:
    member = tarfile.TarInfo(f"vam_mcp-{VERSION}/src/vam_mcp/evil.py")
    member.type = tarfile.SYMTYPE
    member.linkname = "../../../../etc/passwd"
    assert any("link" in p for p in pc.check_sdist(_sdist_with(tmp_path, member)))


def test_an_sdist_without_the_package_init_fails(tmp_path: Path) -> None:
    assert pc.check_sdist(_sdist(tmp_path, drop="src/vam_mcp/__init__.py"))
