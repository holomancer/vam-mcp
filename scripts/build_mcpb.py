# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Build the Claude Desktop extension: `dist/vam-mcp-<version>.mcpb`.

A `uv`-type MCP Bundle (manifest 0.4: modelcontextprotocol/mcpb's MANIFEST.md and its
examples/hello-world-uv): the package's `pyproject.toml`, its COMMITTED `src/vam_mcp/` files, a
`uv.lock` and a `.python-version`, and NO bundled dependencies. The host starts it with
`uv run --frozen --directory ${__dirname} vam-mcp`, which installs exactly the locked dependencies
into an isolated environment, so the user needs no Python of their own. The VaM folder is an
optional setting; left blank, the hub detects it.

The lock is made at build time from the shipped pyproject with every version `requirements.lock`
hash-pins as a uv constraint, so the bundle installs what pip-audit checked rather than whatever is
newest on the day a user first starts it. That step runs `uv lock` and needs the network.

This only BUILDS the file. Installing it is the user's act: drag it onto Claude Desktop's
Settings > Desktop app > Extensions. `--validate` runs the official validator on the built file's
manifest (needs Node).

Usage:  python scripts/build_mcpb.py [--out dist/vam-mcp-<version>.mcpb] [--validate]
                                     [--allow-dirty]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

#: The files the host needs besides the package, relative to the repo root.
TOP_LEVEL = ("README.md", "LICENSE")
PACKAGE = "src/vam_mcp"
#: What a dirty tree would leak into the bundle.
_SHIPPED_SOURCES = (PACKAGE, "pyproject.toml", "README.md", "LICENSE", "requirements.lock")
_SKIP_SUFFIXES = (".pyc", ".pyo")
#: The Python the bundle runs on: one CI tests (ci.yml), not whatever is newest on the machine.
PYTHON_PIN = "3.12"
#: The validator, pinned so a new release cannot change what "valid" means between two builds.
VALIDATOR = "@anthropic-ai/mcpb@2.1.2"
REPO_URL = "https://github.com/holomancer/vam-mcp"
#: Every zip entry gets this timestamp and mode, so the same files (`uv.lock` included, which is
#: resolved against the live index) give the same bytes.
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_ZIP_MODE = 0o644 << 16
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*==[^\s;\\]+)")


def project_version(root: Path = ROOT) -> str:
    """The version pyproject declares (the one source; `__version__` is checked against it)."""
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def manifest() -> dict[str, Any]:
    """The MCPB manifest (0.4, `uv` server type)."""
    return {
        "manifest_version": "0.4",
        "name": "vam-mcp",
        "display_name": "Virt-A-Mate (VaM MCP)",
        "version": project_version(),
        "description": (
            "Drive a running Virt-A-Mate from Claude: scenes, people, poses, clothing, the camera "
            "and VaM's own UI, through the in-VaM VaM MCP plugin (installed separately)."
        ),
        "author": {"name": "Holomancer"},
        "repository": {"type": "git", "url": REPO_URL},
        "homepage": REPO_URL,
        "license": "LicenseRef-vam-mcp-1.0",
        "server": {
            "type": "uv",
            "entry_point": "src/vam_mcp/__main__.py",
            "mcp_config": {
                "command": "uv",
                "args": ["run", "--frozen", "--directory", "${__dirname}", "vam-mcp"],
                "env": {
                    "VAM_MCP_VAM_ROOT": "${user_config.vam_root}",
                    "VAM_MCP_UPDATE_CHECK": "${user_config.update_check}",
                },
            },
        },
        "user_config": {
            "vam_root": {
                "type": "directory",
                "title": "VaM folder",
                "description": (
                    "The folder that holds VaM.exe. Leave blank to detect it; set it when you have "
                    "more than one VaM install or it lives somewhere unusual."
                ),
                "required": False,
                # Without a default, the host passes the literal `${user_config.vam_root}` for an
                # unset setting; with one it passes "" (mcpb src/shared/config.ts). The hub treats
                # both as unset, but "" is the honest value.
                "default": "",
            },
            # The daily release check, switchable without a terminal.
            "update_check": {
                "type": "boolean",
                "title": "Check for updates",
                "description": (
                    "Once a day, ask GitHub whether a newer VaM MCP has been released, and say so "
                    "in vam_health. Nothing is installed unless you ask."
                ),
                "required": False,
                "default": True,
            },
        },
        # The tool list is not fixed: opted-in third-party VaM plugins add tools at runtime.
        "tools_generated": True,
        "compatibility": {"platforms": ["win32"], "runtimes": {"python": ">=3.11"}},
        "keywords": ["virt-a-mate", "vam", "mcp"],
    }


def lock_pins(text: str) -> list[str]:
    """`name==version` for each package a `uv pip compile` lock pins (markers, hashes dropped)."""
    return [m.group(1) for line in text.splitlines() if (m := _PIN.match(line))]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def package_files(root: Path = ROOT) -> list[Path]:
    """The package's COMMITTED files (an untracked scratch file must never reach users)."""
    names = _git(root, "ls-files", "-z", "--", PACKAGE).split("\0")
    return [
        root / n
        for n in sorted(names)
        if n and "__pycache__" not in n and not n.endswith(_SKIP_SUFFIXES)
    ]


def dirty_paths(root: Path = ROOT) -> list[str]:
    """Shipped files whose working copy differs from the commit (or that are untracked)."""
    out = _git(root, "status", "--porcelain", "--untracked-files=all", "--", *_SHIPPED_SOURCES)
    return [line[3:] for line in out.splitlines() if line.strip()]


def shipped_pyproject(text: str, pins: list[str]) -> str:
    """The repo's pyproject plus the lock's pins as uv constraints (nothing else changes)."""
    if "[tool.uv]" in text:
        raise ValueError("pyproject already has [tool.uv]; merge the constraints by hand")
    body = ",\n".join(f"  {json.dumps(p)}" for p in pins)
    return (
        text.rstrip("\n")
        + "\n\n# Added by scripts/build_mcpb.py: the versions requirements.lock hash-pins.\n"
        + f"[tool.uv]\nconstraint-dependencies = [\n{body},\n]\n"
    )


def uv_lock(staged: Path) -> None:
    """Resolve the staged project into `uv.lock` (needs uv and the network)."""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv not found: install it (winget install astral-sh.uv) to build")
    subprocess.run([uv, "lock", "--directory", str(staged), "--python", PYTHON_PIN], check=True)


def stage(into: Path, *, lock: Callable[[Path], None] = uv_lock) -> Path:
    """Copy the bundle's files into `into` (a fresh directory), write its manifest, lock it."""
    for name in TOP_LEVEL:
        shutil.copy2(ROOT / name, into / name)
    pins = lock_pins((ROOT / "requirements.lock").read_text(encoding="utf-8"))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    (into / "pyproject.toml").write_text(
        shipped_pyproject(pyproject, pins), encoding="utf-8", newline="\n"
    )
    for path in package_files():
        target = into / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    (into / ".python-version").write_text(PYTHON_PIN + "\n", encoding="utf-8", newline="\n")
    (into / "manifest.json").write_text(
        json.dumps(manifest(), indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    lock(into)
    return into


def build(out: Path, *, lock: Callable[[Path], None] = uv_lock) -> Path:
    """Stage and zip the bundle to `out`, reproducibly; returns `out`."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        staged = stage(Path(tmp), lock=lock)
        files = sorted(
            (p for p in staged.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(staged).as_posix(),
        )
        with zipfile.ZipFile(out, "w") as z:
            for path in files:
                info = zipfile.ZipInfo(path.relative_to(staged).as_posix(), _ZIP_EPOCH)
                info.external_attr = _ZIP_MODE
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, path.read_bytes())
    return out


def validate(bundle: Path) -> int:
    """Run the OFFICIAL validator on the manifest INSIDE the built file (needs Node)."""
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if npx is None:
        print("npx not found: install Node.js to validate", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "manifest.json"
        with zipfile.ZipFile(bundle) as z:
            target.write_bytes(z.read("manifest.json"))
        return subprocess.run(
            [npx, "-y", VALIDATOR, "validate", str(target)], check=False
        ).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--validate", action="store_true", help="run the official mcpb validator")
    parser.add_argument(
        "--allow-dirty", action="store_true", help="build even with uncommitted shipped files"
    )
    args = parser.parse_args(argv)
    dirty = dirty_paths()
    if dirty and not args.allow_dirty:
        print(
            "refusing to build: these shipped files differ from the commit: " + ", ".join(dirty),
            file=sys.stderr,
        )
        return 1
    out = args.out or ROOT / "dist" / f"vam-mcp-{project_version()}.mcpb"
    path = build(out)
    print(f"built {path} ({path.stat().st_size} bytes)")
    return validate(path) if args.validate else 0


if __name__ == "__main__":
    raise SystemExit(main())
