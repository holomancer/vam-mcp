# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A release bundle to test against, built in a temporary folder.

The layout is the release zip's (`<VaM>/vam-mcp/{python,boot.py,current.json,app}`). Its Python
is the interpreter these tests run on, given a `._pth` file beside it the way python.org's
embeddable Python ships one: CPython then imports no `site`, enables no user site-packages, puts
neither the script's folder nor the working folder on `sys.path`, and reads only the folders the
file lists. Like the real one, it lists the standard library and `.`, the Python's own folder,
which holds the extension modules. So `boot.py` runs here as it runs in a real bundle, without
downloading python.org's zip (measured 2026-12-02: `sys.flags.no_site`, `isolated` and
`safe_path` are all set, and `sys.path` is exactly the listed entries).

The interpreter's files are hard-linked where the drive allows it (a copy otherwise), so a bundle
costs no more than a few directory entries.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BOOT = REPO / "bundle" / "boot.py"
PACKAGE = REPO / "src" / "vam_mcp"

#: The interpreter files a Python needs beside it to start (the rest comes from the `._pth`).
_RUNTIME = ("python.exe", "pythonw.exe", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll")


@dataclass(frozen=True)
class Rig:
    vam_root: Path
    root: Path
    python: Path
    boot: Path

    @property
    def app(self) -> Path:
        return self.root / "app"

    @property
    def current(self) -> Path:
        return self.root / "current.json"


def _link_or_copy(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def make_python(folder: Path) -> Path:
    """`folder/python.exe`, an embeddable-like Python (see the module docstring)."""
    base = Path(sys.base_prefix)
    folder.mkdir(parents=True, exist_ok=True)
    dll = f"python{sys.version_info[0]}{sys.version_info[1]}"
    for name in (*_RUNTIME, f"{dll}.dll"):
        if (base / name).exists():
            _link_or_copy(base / name, folder / name)
    # As the embeddable zip ships them: the extension modules (_socket.pyd, select.pyd,
    # _asyncio.pyd...) sit beside python.exe, and the `._pth` reaches them through `.`, the
    # Python's own folder; the pure-Python standard library is the other entry (a zip there).
    for module in sorted((base / "DLLs").iterdir()):
        if module.is_file() and not (folder / module.name).exists():
            _link_or_copy(module, folder / module.name)
    (folder / f"{dll}._pth").write_text(
        f"{base / 'Lib'}\n.\n\n# Uncomment to run site.main() automatically\n#import site\n",
        encoding="utf-8",
        newline="\n",
    )
    return folder / "python.exe"


def make_bundle(vam_root: Path, *, version: str | None = None) -> Rig:
    """An empty bundle under ``vam_root``; ``version`` writes `current.json` naming it."""
    root = vam_root / "vam-mcp"
    python = make_python(root / "python")
    shutil.copy2(BOOT, root / "boot.py")
    (root / "app").mkdir()
    rig = Rig(vam_root=vam_root, root=root, python=python, boot=root / "boot.py")
    if version is not None:
        point(rig, version)
    return rig


def point(rig: Rig, version: object) -> None:
    rig.current.write_text(json.dumps({"version": version}), encoding="utf-8", newline="\n")


#: A stand-in vam_mcp: says which version ran, from where, with which arguments.
FAKE_MAIN = (
    "import sys\n"
    "import vam_mcp\n"
    "print('ran', vam_mcp.__version__, vam_mcp.__file__, sys.argv[1:])\n"
)


def fake_app(rig: Rig, version: str, *, main: str = FAKE_MAIN) -> Path:
    """`app/<version>/vam_mcp`, a stand-in that only reports itself."""
    package = rig.app / version / "vam_mcp"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(f"__version__ = {version!r}\n", encoding="utf-8")
    (package / "__main__.py").write_text(main, encoding="utf-8")
    return package.parent


def real_app(rig: Rig, version: str, *, replace: dict[str, tuple[str, str]] | None = None) -> Path:
    """`app/<version>/`: THIS checkout's vam_mcp, with `__version__` set to ``version``, and the
    test interpreter's installed dependencies reached through a `.pth` (a real bundle has them in
    the folder itself). ``replace`` maps a module file name to an (old, new) text substitution."""
    folder = rig.app / version
    shutil.copytree(PACKAGE, folder / "vam_mcp", ignore=shutil.ignore_patterns("__pycache__"))
    init = folder / "vam_mcp" / "__init__.py"
    text = init.read_text(encoding="utf-8")
    # Whatever this checkout's version is, so a release never has to edit the rig.
    new, count = re.subn(
        r'^__version__ = "[^"]*"$', f"__version__ = {version!r}", text, flags=re.MULTILINE
    )
    assert count == 1, 'vam_mcp/__init__.py no longer has one `__version__ = "..."` line'
    init.write_text(new, encoding="utf-8")
    for name, (before, after) in (replace or {}).items():
        module = folder / "vam_mcp" / name
        source = module.read_text(encoding="utf-8")
        assert before in source, f"{before!r} is not in {name}: update the test"
        module.write_text(source.replace(before, after), encoding="utf-8")
    site_packages = _site_packages()
    (folder / "zz_test_dependencies.pth").write_text(
        f"import site; site.addsitedir({str(site_packages)!r})\n", encoding="utf-8"
    )
    return folder


def _site_packages() -> Path:
    import mcp

    return Path(mcp.__file__).resolve().parents[1]


def tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by relative path, with its bytes (for "unchanged")."""
    out: dict[str, bytes] = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            with contextlib.suppress(OSError):
                out[path.relative_to(folder).as_posix()] = path.read_bytes()
    return out
