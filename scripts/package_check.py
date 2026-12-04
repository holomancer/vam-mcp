# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Check what `pip install vam-mcp` would actually get (P3-4: a packaging check).

Builds the wheel and sdist with `uv build`, then checks:

- the WHEEL holds every committed file of `src/vam_mcp` (the manifest schema and `py.typed`
  included) and nothing else besides its .dist-info; its version is pyproject's; it declares the
  `vam-mcp = vam_mcp.runtime:main` console script;
- the SDIST holds only what building the package and its licence need (`SDIST_ALLOWED`). Found when
  this was first run: the sdist shipped everything git tracks -- docs/evidence, docs/audit,
  archive/, BACKLOG.md, the tests -- internal material P3-2 says must not go public.

`--install` also installs the wheel into a fresh venv (the locked, hash-pinned dependencies first)
and runs the console script, so a broken entry point or a missing runtime file fails here, not on a
user's machine. That step needs the network unless uv's cache already has the dependencies.

Usage:  python scripts/package_check.py [--install] [--keep DIR]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "src/vam_mcp"
#: Files (or folders, with a trailing "/") the sdist may hold, relative to its top folder.
#: `pyproject.toml`, `PKG-INFO` and `.gitignore` are added by the build backend (hatchling) itself;
#: the .gitignore holds only generic patterns.
SDIST_ALLOWED: tuple[str, ...] = (
    "src/vam_mcp/",
    "pyproject.toml",
    "PKG-INFO",
    ".gitignore",
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "SECURITY.md",
)
_SDIST_REQUIRED = ("pyproject.toml", "src/vam_mcp/__init__.py")
_ENTRY_POINT = "vam-mcp = vam_mcp.runtime:main"


def project_version(root: Path = ROOT) -> str:
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _norm_version(v: str) -> str:
    """PEP 440 normalisation (`0.1.0-rc1` builds as `0.1.0rc1`), without a dependency."""
    try:
        from packaging.version import Version

        return str(Version(v))
    except Exception:  # noqa: BLE001 - packaging absent or an invalid string: compare as given
        return v.strip()


def package_files(root: Path = ROOT) -> list[str]:
    """The committed files of the package (repo-relative, forward slashes; -z so a non-ASCII name
    is not quoted by core.quotepath)."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", PACKAGE], cwd=root, capture_output=True, check=True
    ).stdout.decode("utf-8")
    return sorted(n for n in out.split("\0") if n and "__pycache__" not in n)


#: The only files a wheel's .dist-info may hold.
_DIST_INFO_FILES = frozenset(
    {"METADATA", "WHEEL", "RECORD", "entry_points.txt", "licenses/LICENSE"}
)


def check_wheel(wheel: Path) -> list[str]:
    """Problems with a built wheel; [] when it is right."""
    problems: list[str] = []
    version = _norm_version(project_version())
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
        dists = {n.split("/", 1)[0] for n in names if n.split("/", 1)[0].endswith(".dist-info")}
        if len(dists) != 1:
            return [f"the wheel has {len(dists)} .dist-info folders, not one"]
        dist = next(iter(dists)) + "/"
        expected = {n.removeprefix("src/") for n in package_files()}
        for name in sorted(expected - names):
            problems.append(f"the wheel is missing {name}")
        for name in sorted(names - expected):
            if not name.startswith(dist) or name[len(dist) :] not in _DIST_INFO_FILES:
                problems.append(f"the wheel carries a file that is not part of the package: {name}")
        meta = z.read(dist + "METADATA").decode("utf-8") if dist + "METADATA" in names else ""
        found = next(
            (
                ln[len("Version:") :].strip()
                for ln in meta.splitlines()
                if ln.startswith("Version:")
            ),
            "",
        )
        if _norm_version(found) != version:
            problems.append(f"the wheel's version {found!r} is not pyproject's {version}")
        entry = dist + "entry_points.txt"
        points = z.read(entry).decode("utf-8") if entry in names else ""
        if _ENTRY_POINT not in [ln.strip() for ln in points.splitlines()]:
            problems.append(f"the wheel does not declare the console script `{_ENTRY_POINT}`")
    return problems


def check_sdist(sdist: Path) -> list[str]:
    """Problems with a built sdist; [] when it holds only what it should."""
    problems: list[str] = []
    members: list[str] = []
    with tarfile.open(sdist) as t:
        for m in t.getmembers():
            if m.isdir():
                continue
            if "/" not in m.name:
                problems.append(f"the sdist carries {m.name} outside its top folder")
                continue
            name = m.name.split("/", 1)[1]
            if not m.isfile():  # a symlink or hardlink: never published, whatever it points at
                problems.append(f"the sdist carries a link, {name}")
                continue
            members.append(name)
    for name in members:
        if not any(name == a or (a.endswith("/") and name.startswith(a)) for a in SDIST_ALLOWED):
            problems.append(f"the sdist carries {name}, which is not meant to be published")
    for name in _SDIST_REQUIRED:
        if name not in members:
            problems.append(f"the sdist is missing {name}, so the package cannot be built from it")
    return problems


def _run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def build(out: Path) -> tuple[Path, Path]:
    """`uv build` into `out`; returns (wheel, sdist) as BUILT (named by the backend, so a
    normalised version does not break the lookup)."""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv not found: install it (winget install astral-sh.uv)")
    done = _run([uv, "build", "--directory", str(ROOT), "--out-dir", str(out)])
    if done.returncode:
        raise RuntimeError(f"uv build failed: {done.stderr.strip()[-500:]}")
    wheels, sdists = sorted(out.glob("*.whl")), sorted(out.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise RuntimeError(f"expected one wheel and one sdist in {out}, got {wheels + sdists}")
    return wheels[0], sdists[0]


#: What the installed package must be able to do: import its entry modules AND read its data
#: file through importlib.resources (the schema loads lazily, so an import alone proves nothing).
_SMOKE = (
    "import vam_mcp.server, vam_mcp.doctor, vam_mcp.manifest; "
    "vam_mcp.manifest.load_manifest_schema()"
)


def install_check(wheel: Path, work: Path, *, run: Any = _run) -> list[str]:
    """Install the wheel into a fresh venv (locked dependencies first) and run it."""
    uv = shutil.which("uv") or "uv"
    venv = work / "venv"
    # This interpreter: CI's setup-python gives the version under test, and nothing is downloaded.
    py = venv / "Scripts" / "python.exe"
    steps = [
        [uv, "venv", "--python", sys.executable, str(venv)],
        [
            uv,
            "pip",
            "install",
            "--python",
            str(py),
            "--require-hashes",
            "-r",
            str(ROOT / "requirements.lock"),
        ],
        [uv, "pip", "install", "--python", str(py), "--no-deps", str(wheel)],
        # A dependency added to pyproject but not re-locked would otherwise install UNPINNED for a
        # real user while this check said OK (review I1): the wheel's own requirements must all be
        # satisfied by the locked set.
        [uv, "pip", "check", "--python", str(py)],
    ]
    for step in steps:
        done = run(step)
        if done.returncode:
            detail = (done.stderr or done.stdout or "").strip()[-400:]
            return [f"{' '.join(step[1:3])} failed: {detail}"]
    script = venv / "Scripts" / "vam-mcp.exe"
    problems = []
    done = run([str(script), "--version"])
    if done.returncode or f"vam-mcp {project_version()}" not in (done.stdout or ""):
        problems.append(f"the installed console script did not report the version: {done.stdout!r}")
    done = run([str(py), "-I", "-c", _SMOKE])
    if done.returncode:
        problems.append(
            f"the installed package does not work: {(done.stderr or '').strip()[-400:]}"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--install", action="store_true", help="also install and run the wheel")
    parser.add_argument("--keep", type=Path, default=None, help="build here and keep the files")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        out = args.keep or Path(tmp)
        wheel, sdist = build(out)
        problems = check_wheel(wheel) + check_sdist(sdist)
        if args.install and not problems:
            problems += install_check(wheel, Path(tmp))
    for p in problems:
        print(f"FAIL: {p}")
    if problems:
        return 1
    print(
        f"--- package check OK: {wheel.name}, {sdist.name}"
        + (", installed and run" if args.install else "")
        + " ---"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
