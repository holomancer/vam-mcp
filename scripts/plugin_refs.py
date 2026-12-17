# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-081: does a VamMcpBridge.dll make exactly the references the one built against VaM makes?

The release builds the plugin on a hosted runner against a STAND-IN for VaM's, Unity's, BepInEx's
and the base class library's assemblies (bepinex/refs/src: generated declarations only, never
VaM's code). This drives the Cecil tool (scripts/plugin_refs_tool/, metadata only: nothing is
loaded or run) that proves it. See bepinex/refs/README.md.

    python scripts/plugin_refs.py check <dll>        the DLL against bepinex/refs/references.txt
    python scripts/plugin_refs.py compare <a> <b>    references, disassembly and bytes
    python scripts/plugin_refs.py record --vam-root <VaM> [--sdk VER]
        (local, after a plugin change that adds or drops a reference) build against VaM, regenerate
        the stand-in, build against it, require the two DLLs to be the same, THEN write the stand-in
        and the manifest. A difference writes nothing. On a patched VaM, set VAM_MCP_STOCK_DIR to
        a folder of stock assemblies: each one there is used in place of the installed one.

`check` and `compare` run anywhere with a .NET SDK (a hosted runner included); `record` needs VaM.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

try:
    import build_plugin as bp  # type: ignore[import-not-found,unused-ignore]
except ImportError:  # imported as scripts.plugin_refs (the tests)
    from scripts import build_plugin as bp

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "plugin_refs_tool" / "PluginRefs.csproj"
STAND_IN = ROOT / "bepinex" / "refs" / "src"
#: Recorded from the build against VaM ONLY: what a DLL built from these sources must reference.
MANIFEST = ROOT / "bepinex" / "refs" / "references.txt"
#: What the proof used: the .NET SDK and each stand-in source's SHA-256 (bp.STAND_IN_LOCK).
LOCK = ROOT / "bepinex" / "refs" / "stand-in.json"
#: The output NAME is the assembly's name, which is part of the bytes: always this one.
DLL_NAME = "VamMcpBridge.dll"
#: The VaM the stand-in was recorded from: each reference DLL's SHA-256, by its path under the VaM
#: folder. The release builds for STOCK VaM, and a community performance patch rewrites
#: Assembly-CSharp.dll in place (keeping the original as `Assembly-CSharp.dll.bak`), so
#: stub_freshness grades against exactly these assemblies, never whatever is installed.
ASSEMBLIES = ROOT / "bepinex" / "refs" / "vam-assemblies.json"
#: A folder of stock VaM assemblies: a DLL there is used in place of the installed one of its name.
STOCK_DIR_ENV = "VAM_MCP_STOCK_DIR"
#: What a build against VaM and the generator read, under the VaM folder.
_REF_DIRS = ("VaM_Data/Managed", "BepInEx/core")

#: The built tool, once per process: one build, then the DLL itself is run, so nothing a build
#: prints is read as the tool's answer.
_TOOL_DLL: Path | None = None


def tool() -> Path:
    """The built PluginRefs.dll (`dotnet <it> ...`); RuntimeError when it cannot be built."""
    global _TOOL_DLL
    if _TOOL_DLL is None:
        out = TOOL.parent / "bin" / "gate"
        try:
            built = subprocess.run(
                ["dotnet", "build", str(TOOL), "--nologo", "-v", "q", "-o", str(out)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                check=False, timeout=600,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"could not run dotnet (the .NET SDK): {exc}") from exc
        if built.returncode != 0:
            raise RuntimeError(f"building the plugin_refs tool failed: {built.stdout[-800:]}")
        _TOOL_DLL = out / "PluginRefs.dll"
    return _TOOL_DLL


def _run_tool(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["dotnet", str(tool()), *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, timeout=600,
    )  # fmt: skip


def _say(done: subprocess.CompletedProcess[str]) -> int:
    if done.stdout:
        print(done.stdout, end="")
    if done.stderr:
        print(done.stderr, end="", file=sys.stderr)
    return done.returncode


def check(
    dll: Path, manifest: Path | None = None, stand_in: Path | None = None, lock: Path | None = None
) -> int:
    """0 when `dll` makes exactly the references in the manifest AND the stand-in it was built
    from is the recorded one; 1 naming each reference or stand-in file that differs.

    The references alone miss an edited constant or enum value (the compiler inlines it), so a
    stand-in edited by hand or mis-merged fails here by its SHA-256 (review I1)."""
    drift = bp.stand_in_drift(stand_in or STAND_IN, lock or LOCK)
    for line in drift:
        print(f"STAND-IN DRIFT: {line}", file=sys.stderr)
    rc = _say(_run_tool("check", str(dll), str(manifest or MANIFEST)))
    return 1 if drift and rc == 0 else rc


def compare(a: Path, b: Path) -> int:
    """0 when the two DLLs make the same references and disassemble the same (bytes reported)."""
    return _say(_run_tool("compare", str(a), str(b)))


def plugin_sources() -> list[str]:
    return sorted(glob.glob(str(Path(bp.BEPINEX) / "*.cs")))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def valid_assembly_key(rel: str) -> bool:
    """A record key is one file name directly in one of the reference folders, in forward slashes.
    Anything else (absolute, `..`, a deeper or other folder) could make a scratch copy write outside
    its temp folder -- on Windows `dest / "C:/..."` IS that absolute path -- so it is refused."""
    parent, _, name = rel.rpartition("/")
    return parent in _REF_DIRS and bool(name) and name not in (".", "..") and "\\" not in name


def assembly_digests(vam_root: Path) -> dict[str, str]:
    """Each reference DLL a build against `vam_root` uses: its SHA-256, by its path under VaM."""
    found, _missing = bp.references(vam_root)
    return {Path(p).relative_to(vam_root).as_posix(): sha256(Path(p)) for p in found}


def with_replacements(vam_root: Path, replace: Mapping[str, Path], dest: Path) -> Path:
    """`vam_root` itself when `replace` is empty. Otherwise a copy of its reference folders' DLLs at
    `dest`, with each `replace` key (a path under VaM) taken from its value: the install itself is
    never written."""
    if not replace:
        return vam_root
    for rel in _REF_DIRS:
        (dest / rel).mkdir(parents=True)
        for dll in (vam_root / rel).glob("*.dll"):
            shutil.copyfile(dll, dest / rel / dll.name)
    for rel, src in replace.items():
        shutil.copyfile(src, dest / rel)
    return dest


def _write_assemblies(digests: Mapping[str, str]) -> None:
    text = json.dumps(dict(sorted(digests.items())), indent=2) + "\n"
    ASSEMBLIES.write_text(text, encoding="utf-8", newline="\n")


def record(vam_root: Path, sdk: str | None, environ: Mapping[str, str] | None = None) -> int:
    """Build against VaM, regenerate the stand-in from that build, build against the stand-in, and
    only when `compare` says the two are the same, replace bepinex/refs/src and write the manifest
    from the VaM build, and the assemblies it was built from. Returns 0 only then; otherwise nothing
    committed changes. A DLL in `VAM_MCP_STOCK_DIR` is used in place of the installed one."""
    csc = bp.roslyn_csc(sdk)
    if csc is None:
        print("record needs a .NET SDK (`dotnet`, or the --sdk one)", file=sys.stderr)
        return 2
    stock = (os.environ if environ is None else environ).get(STOCK_DIR_ENV)
    replace: dict[str, Path] = {}
    maybe_patched: list[str] = []
    for rel in assembly_digests(vam_root):
        installed = vam_root / rel
        copy = Path(stock) / installed.name if stock else None
        if copy is not None and copy.is_file():
            replace[rel] = copy
            print(f"using the stock {rel} from {copy}")
        elif any(installed.parent.glob(glob.escape(installed.name) + ".bak*")):
            maybe_patched.append(rel)
    if maybe_patched:
        # A patcher keeps the original beside what it rewrote. Recording the installed file then
        # would put a PATCHED assembly into the stand-in and its hash into the record, and the gate
        # would pass against the patch from then on. Only the user knows which file is stock.
        for rel in maybe_patched:
            print(f"{rel} has a backup beside it, so it may be patched, and the stand-in is "
                  f"recorded from stock VaM. Put the stock file (the installed one or the backup, "
                  f"whichever is stock) in a folder, set {STOCK_DIR_ENV} to it, and record "
                  f"again. Nothing was recorded.", file=sys.stderr)  # fmt: skip
        return 1
    sources = plugin_sources()
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real" / DLL_NAME
        stub = Path(tmp) / "stand-in" / DLL_NAME
        fresh = Path(tmp) / "src"
        real.parent.mkdir()
        stub.parent.mkdir()
        vam_root = with_replacements(vam_root, replace, Path(tmp) / "vam")
        if bp.build(sources, str(real), vam_root=vam_root, csc=csc, deterministic=True,
                    record=False):  # fmt: skip
            print("the build against VaM failed: nothing was recorded", file=sys.stderr)
            return 1
        dirs = [vam_root / "VaM_Data" / "Managed", vam_root / "BepInEx" / "core"]
        if _say(_run_tool("gen", str(real), str(fresh), *map(str, dirs))) != 0:
            print("generating the stand-in failed: nothing was recorded", file=sys.stderr)
            return 1
        if bp.build(sources, str(stub), stand_in=fresh, csc=csc, deterministic=True,
                    record=False):  # fmt: skip
            print(
                "the build against the new stand-in failed: nothing was recorded", file=sys.stderr
            )
            return 1
        if compare(real, stub) != 0:
            print(
                "the stand-in build is NOT the build against VaM: the stand-in and the manifest "
                "were NOT written. Find the root cause in the generator (the lines above say "
                "where the two part); never patch a stand-in by hand."
            )
            return 1
        manifest = _run_tool("manifest", str(real))
        if manifest.returncode != 0:
            return _say(manifest)
        for old in STAND_IN.glob("*.cs"):
            old.unlink()
        STAND_IN.mkdir(parents=True, exist_ok=True)
        for new in sorted(fresh.glob("*.cs")):
            shutil.copyfile(new, STAND_IN / new.name)
        MANIFEST.write_text(manifest.stdout, encoding="utf-8", newline="\n")
        bp.write_stand_in_lock(STAND_IN, LOCK, bp.sdk_of(csc))
        _write_assemblies(assembly_digests(vam_root))
    print(f"recorded {MANIFEST}, {LOCK}, {ASSEMBLIES} and {STAND_IN} from the build against VaM")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="(local) re-record the stand-in and the manifest")
    rec.add_argument("--vam-root", required=True, help="the VaM folder")
    rec.add_argument("--sdk", default=None, help="the .NET SDK version (else the newest stable)")
    chk = sub.add_parser("check", help="a DLL against bepinex/refs/references.txt")
    chk.add_argument("dll")
    cmp_ = sub.add_parser("compare", help="two DLLs: references, disassembly, bytes")
    cmp_.add_argument("a")
    cmp_.add_argument("b")
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            return record(Path(args.vam_root), args.sdk)
        if args.command == "check":
            return check(Path(args.dll))
        return compare(Path(args.a), Path(args.b))
    except RuntimeError as exc:
        print(f"plugin_refs: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
