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
        and the manifest. A difference writes nothing.

`check` and `compare` run anywhere with a .NET SDK (a hosted runner included); `record` needs VaM.
"""

from __future__ import annotations

import argparse
import glob
import shutil
import subprocess
import sys
import tempfile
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


def record(vam_root: Path, sdk: str | None) -> int:
    """Build against VaM, regenerate the stand-in from that build, build against the stand-in, and
    only when `compare` says the two are the same, replace bepinex/refs/src and write the manifest
    from the VaM build. Returns 0 only then; otherwise nothing committed changes."""
    csc = bp.roslyn_csc(sdk)
    if csc is None:
        print("record needs a .NET SDK (`dotnet`, or the --sdk one)", file=sys.stderr)
        return 2
    sources = plugin_sources()
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real" / DLL_NAME
        stub = Path(tmp) / "stand-in" / DLL_NAME
        fresh = Path(tmp) / "src"
        real.parent.mkdir()
        stub.parent.mkdir()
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
    print(f"recorded {MANIFEST}, {LOCK} and {STAND_IN} from the build against {vam_root}")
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
