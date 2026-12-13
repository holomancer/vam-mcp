# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Compile the vam-mcp in-VaM BepInEx plugin .cs files into a .dll, against YOUR VaM's own DLLs.

References VaM's OWN Mono-2.0/3.5 BCL (NOT the framework 4.x mscorlib) via /nostdlib+, so the
compiler FAILS at compile time if the source touches a .NET-4.0-only API absent in VaM's runtime.
No VaM RUNNING is needed; this is a build against the on-disk DLLs.

The VaM folder is `--vam-root`, else `VAM_MCP_VAM_ROOT`, else detection (the same resolver the hub
and `vam-mcp configure` use). Anything missing -- the folder, a VaM or BepInEx reference, a
compiler -- is a NON-ZERO exit that names it (P3-1, audit 05 C2: this used to return 0 with no DLL
when csc was absent, and silently drop missing references).

Two compilers:
- default (pre-launch spec 9: the release build is reproducible BY DEFAULT): Roslyn from a .NET SDK
  (`dotnet`, the newest stable SDK unless `--sdk` names one), `-deterministic+ -langversion:5`,
  sources in ordinal order. The same sources, SDK, VaM DLLs and output file name give a
  byte-identical DLL. It writes `<out>.buildinfo.json`: the SDK and the SHA-256 of the compiler
  binaries, every source (in order), every reference and the output, plus the git commit.
  `--verify <buildinfo.json>` rebuilds from this checkout with the recorded SDK and compares.
  `--deterministic` is still accepted and changes nothing.
- `--framework-csc`: the .NET Framework csc (C# 5) that ships with Windows, for a machine with no
  .NET SDK. Not reproducible, and it writes no build record.

D-081, `--stand-in`: the same Roslyn build with NO VaM: it compiles the stand-in for VaM's, Unity's,
BepInEx's and the base class library's assemblies (bepinex/refs/src: generated declarations only,
see bepinex/refs/README.md) to reference DLLs in a temp folder, then the plugin against them. The
release builds this way on a hosted runner. Its record names each stand-in source's SHA-256; its
`--verify` needs no VaM, and `--verify <record> --vam-root <VaM>` ALSO builds against that VaM and
compares, which is how anyone checks a release DLL against their own VaM.

Usage: python scripts/build_plugin.py [--vam-root DIR] [--sdk VER | --framework-csc]
                                      <out.dll> <src.cs|glob> [...]
       python scripts/build_plugin.py --stand-in [--sdk VER] <out.dll> <src.cs|glob> [...]
       python scripts/build_plugin.py [--vam-root DIR] [--framework-csc] --check
         (compile bepinex/*.cs, examples/, tests/fixtures/vam/ and the plugin-side sample
          to temp DLLs, report)
       python scripts/build_plugin.py [--vam-root DIR] --verify <out.dll.buildinfo.json>
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "src"))  # a plain checkout, before `pip install -e .`

from vam_mcp.configure import looks_like_vam_root, resolve_vam_root  # noqa: E402

BEPINEX = os.path.join(HERE, "bepinex")
EXAMPLES = os.path.join(HERE, "examples")
#: In-VaM MVRScript TEST FIXTURES (deliberately hostile plugins used by live checks). Compiled with
#: the same tier as examples/ so a fixture cannot silently rot into something VaM refuses to load --
#: a fixture that does not compile makes the check it backs vacuous rather than failing loudly.
VAM_FIXTURES = os.path.join(HERE, "tests", "fixtures", "vam")
#: Pre-launch Task 12: the plugin side -- the helper library authors copy (VamMcpTools.cs) with the
#: "MCP Tools Sample" that uses it, and the sample's test-only blocking fixture (never packaged, so
#: it is compiled with the library rather than with the sample).
SAMPLE = os.path.join(
    HERE, "plugins", "mcp-tools-sample", "Custom", "Scripts", "Holomancer", "MCPToolsSample"
)
SAMPLE_FIXTURES = os.path.join(HERE, "plugins", "mcp-tools-sample", "fixtures")
#: App scope: the BepInEx plugin sample (the reference VPB copies), compiled WITH the library.
APP_SAMPLE = os.path.join(HERE, "plugins", "app-tools-sample")
#: D-081: the stand-in, one generated declaration-only source per assembly the plugin references
#: (written by `python scripts/plugin_refs.py record`; never edited by hand).
STAND_IN = Path(HERE) / "bepinex" / "refs" / "src"
#: What `record` proved the stand-in with: the .NET SDK and each stand-in source's SHA-256. The
#: manifest cannot see an edited constant or enum value (the compiler inlines it), and another
#: Roslyn may compile the thinner stand-in differently: the release builds with exactly this SDK
#: and refuses a stand-in whose sources differ from these (review I1, I2).
STAND_IN_LOCK = Path(HERE) / "bepinex" / "refs" / "stand-in.json"

#: In `<VaM>/VaM_Data/Managed`. Every one is required; UnityEngine*.dll is globbed on top.
REQUIRED_MANAGED: tuple[str, ...] = (
    "mscorlib.dll",
    "System.dll",
    "System.Core.dll",
    "System.Xml.dll",
    "UnityEngine.dll",
    "Assembly-CSharp.dll",
)
#: Referenced when present. VaM 1.22 ships no firstpass assembly; a Unity build that has one
#: puts plugin-visible types there, so it is used if found.
OPTIONAL_MANAGED: tuple[str, ...] = ("Assembly-CSharp-firstpass.dll",)
#: In `<VaM>/BepInEx/core` (BepInEx 5.4.x).
REQUIRED_BEPINEX: tuple[str, ...] = ("BepInEx.dll", "0Harmony.dll", "0Harmony20.dll")
#: Recorded with a deterministic build: the compiler is these binaries, not just a version string.
_ROSLYN_BINARIES = ("csc.dll", "Microsoft.CodeAnalysis.CSharp.dll", "Microsoft.CodeAnalysis.dll")

_FRAMEWORK_CSC = (
    r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe",
)
_SDK = re.compile(r"^(\d+)\.(\d+)\.(\d+)(-.+)?$")
_GLOB_CHARS = frozenset("*?[")
Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def framework_csc() -> list[str] | None:
    """The .NET Framework csc that ships with Windows, or None."""
    for path in _FRAMEWORK_CSC:
        if os.path.exists(path):
            return [path]
    return None


def roslyn_csc(
    sdk: str | None = None, *, dotnet: str | None = None, sdk_root: Path | None = None
) -> list[str] | None:
    """`dotnet <SDK>/Roslyn/bincore/csc.dll`: the named SDK, else the newest STABLE one; None when
    there is no .NET SDK or the named one is not installed. A preview is used only when named, so
    installing one never silently changes what a deterministic build produces."""
    exe = dotnet or shutil.which("dotnet")
    if exe is None:
        return None
    root = sdk_root or Path(exe).resolve().parent / "sdk"
    installed = {p.parts[-4]: p for p in root.glob("*/Roslyn/bincore/csc.dll")}
    if sdk is not None:
        return [exe, str(installed[sdk])] if sdk in installed else None
    stable = []
    for name in installed:
        m = _SDK.match(name)
        if m and not m.group(4):
            stable.append((tuple(int(m.group(i)) for i in (1, 2, 3)), name))
    return [exe, str(installed[max(stable)[1]])] if stable else None


def references(vam_root: Path) -> tuple[list[str], list[str]]:
    """(found, missing) reference DLLs under `vam_root`; any missing one fails the build."""
    managed = vam_root / "VaM_Data" / "Managed"
    core = vam_root / "BepInEx" / "core"
    wanted = [managed / n for n in REQUIRED_MANAGED] + [core / n for n in REQUIRED_BEPINEX]
    found = [str(p) for p in wanted if p.exists()]
    missing = [str(p) for p in wanted if not p.exists()]
    found += [str(managed / n) for n in OPTIONAL_MANAGED if (managed / n).exists()]
    extra = sorted(glob.glob(str(managed / "UnityEngine*.dll")))
    found += [p for p in extra if p not in found]
    return found, missing


def _sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_key(path: str) -> str:
    """A source's name in the record and its sort key: its path in the checkout (forward slashes),
    or just its file name when it lives elsewhere -- never a machine-specific path."""
    absolute = os.path.abspath(path)
    try:
        rel = os.path.relpath(absolute, HERE)
    except ValueError:  # another drive on Windows
        return os.path.basename(absolute)
    return os.path.basename(absolute) if rel.startswith("..") else rel.replace(os.sep, "/")


def record_path(out: str) -> Path:
    return Path(os.path.abspath(out) + ".buildinfo.json")


def _flags(deterministic: bool, out: str) -> list[str]:
    if not deterministic:
        # The Framework csc treats a forward-slash path as an OPTION: backslash absolute paths only.
        return ["/nologo", "/nostdlib+", "/noconfig", "/target:library", "/out:" + out]
    # No -optimize+: the Framework build is unoptimised, so the two DLLs differ only in the
    # compiler. -debug- embeds no paths, so the checkout's location does not reach the bytes.
    return [
        "-nologo",
        "-nostdlib+",
        "-noconfig",
        "-target:library",
        "-deterministic+",
        "-langversion:5",
        "-debug-",
        "-out:" + out,
    ]


@dataclass(frozen=True)
class StandIn:
    """One stand-in source and what its header says (the generator writes the header)."""

    name: str  # the assembly it stands in for, e.g. "UnityEngine.CoreModule"
    path: Path
    needs: tuple[str, ...]  # the stand-ins it references
    public_key: str | None  # hex, for an assembly that is strong-named in VaM
    metadata_version: str  # e.g. "v2.0.50727"; only the corlib (no needs) passes it on


_HEADERS = ("stand-in", "needs", "publickey", "metadataversion")
#: How every stand-in compiles: C# 5 as the plugin, deterministic, against only the stand-ins.
_STAND_IN_FLAGS = (
    "-nologo", "-nostdlib+", "-noconfig", "-target:library", "-deterministic+", "-langversion:5",
    "-debug-",
)  # fmt: skip


def _read_stand_in(path: Path) -> StandIn:
    head: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("//"):
            break
        key, sep, value = line[2:].strip().partition(":")
        if sep and key in _HEADERS:
            head.setdefault(key, value.strip())
    missing = [k for k in _HEADERS if k not in head]
    if missing:
        raise ValueError(f"{path.name} has no `// {missing[0]}:` header line")
    needs = tuple(n for n in head["needs"].split() if n != "-")
    key = head["publickey"]
    return StandIn(head["stand-in"], path, needs, None if key in ("", "-") else key,
                   head["metadataversion"])  # fmt: skip


def stand_ins(src: Path) -> list[StandIn]:
    """Every stand-in in `src`, each after the ones it needs (ties by name). ValueError names a
    stand-in that needs one `src` does not have, or the stand-ins that need each other in a cycle,
    before anything is compiled."""
    found: dict[str, StandIn] = {}
    for path in sorted(Path(src).glob("*.cs")):
        s = _read_stand_in(path)
        if s.name in found:
            raise ValueError(
                f"{found[s.name].path.name} and {path.name} both stand in for {s.name}"
            )
        found[s.name] = s
    if not found:
        raise ValueError(f"{src} has no stand-in sources")
    for s in found.values():
        lacking = [n for n in s.needs if n not in found]
        if lacking:
            raise ValueError(
                f"the stand-in {s.name} needs {', '.join(lacking)}, which {src} does not have"
            )
    ordered: list[StandIn] = []
    done: set[str] = set()
    while len(ordered) < len(found):
        ready = [
            s for name, s in sorted(found.items())
            if name not in done and all(n in done for n in s.needs)
        ]  # fmt: skip
        if not ready:
            left = ", ".join(sorted(set(found) - done))
            raise ValueError(f"the stand-ins need each other in a cycle: {left}")
        ordered.extend(ready)
        done.update(s.name for s in ready)
    return ordered


def build_stand_ins(
    csc: Sequence[str], src: Path, out_dir: Path, run: Runner = subprocess.run
) -> list[str]:
    """Compile every stand-in in `src` to `<out_dir>/<assembly>.dll`, in dependency order; returns
    the DLL paths. The corlib (the one that needs nothing) gets its metadata version, a stand-in for
    a strong-named assembly is public-signed with that assembly's public key, so the plugin's
    AssemblyRefs carry the same name, version and token as against VaM. RuntimeError names the
    stand-in that does not compile."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    built: dict[str, str] = {}
    for s in stand_ins(src):
        dll = os.path.abspath(out_dir / f"{s.name}.dll")
        extra: list[str] = []
        if s.public_key:
            key = out_dir / f"{s.name}.publickey"
            key.write_bytes(bytes.fromhex(s.public_key))
            extra += ["-publicsign+", "-keyfile:" + os.path.abspath(key)]
        if not s.needs:
            extra.append("-runtimemetadataversion:" + s.metadata_version)
        refs = ["-reference:" + built[n] for n in s.needs]
        args = [*csc, *_STAND_IN_FLAGS, "-out:" + dll, *extra, *refs, str(s.path)]
        p = run(args, capture_output=True, text=True)
        if p.returncode != 0 or not os.path.exists(dll):
            text = (p.stdout or "") + (p.stderr or "")
            errors = [line for line in text.splitlines() if "error" in line.lower()]
            raise RuntimeError(
                f"the stand-in {s.name} ({s.path.name}) does not compile: "
                + ("; ".join(errors[:5]) or f"exit {p.returncode}")
            )
        built[s.name] = dll
    return list(built.values())


def _git_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", HERE, *args], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else ""

    return {
        "commit": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain", "--", "bepinex")),
    }


def _stand_in_digests(stand_in: Path) -> dict[str, str]:
    return {p.name: _sha256(p) for p in sorted(Path(stand_in).glob("*.cs"))}


def sdk_of(csc: Sequence[str]) -> str:
    """The SDK version of a Roslyn command: `<dotnet>/sdk/<version>/Roslyn/bincore/csc.dll`."""
    parts = Path(csc[-1]).parts
    return parts[-4] if len(parts) >= 4 else ""


def write_stand_in_lock(src: Path, lock: Path, sdk: str) -> None:
    """Record the SDK the stand-in in `src` was proven with and each of its sources' SHA-256."""
    body = {"sdk": sdk, "sources": _stand_in_digests(src)}
    Path(lock).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                          newline="\n")  # fmt: skip


def proven_sdk(lock: Path | None = None) -> str | None:
    """The SDK the stand-in was proven with, or None when there is no readable lock."""
    try:
        sdk = json.loads(Path(lock or STAND_IN_LOCK).read_text(encoding="utf-8"))["sdk"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return sdk if isinstance(sdk, str) and sdk else None


def stand_in_drift(src: Path | None = None, lock: Path | None = None) -> list[str]:
    """Each stand-in source that is missing, not recorded, or differs from the lock (empty: none).

    A stand-in is generated, never edited: a difference means a hand edit or a bad merge, which a
    build against it would ship without any reference changing."""
    src, lock = Path(src or STAND_IN), Path(lock or STAND_IN_LOCK)
    fix = "a stand-in is never edited by hand: re-record (`python scripts/plugin_refs.py record`)"
    try:
        recorded = json.loads(lock.read_text(encoding="utf-8"))["sources"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"cannot read {lock.name}, the record of the stand-in ({exc}); {fix}"]
    here = _stand_in_digests(src)
    drift = []
    for name in sorted(set(recorded) | set(here)):
        if name not in here:
            drift.append(f"{name} is missing from {src}; {fix}")
        elif name not in recorded:
            drift.append(f"{name} is not recorded in {lock.name}; {fix}")
        elif here[name] != recorded[name]:
            drift.append(f"{name} differs from the stand-in recorded in {lock.name}; {fix}")
    return drift


def _write_record(
    out: str,
    compiler: Sequence[str],
    flags: Sequence[str],
    sources: Sequence[str],
    refs: list[str],
    stand_in: Path | None = None,
) -> Path:
    csc_path = Path(compiler[-1])
    references: dict[str, Any] = (
        {"kind": "stand-in", "sources": _stand_in_digests(stand_in)}
        if stand_in is not None
        else {os.path.basename(r): _sha256(r) for r in refs}
    )
    record: dict[str, Any] = {
        "compiler": {
            "sdk": sdk_of(compiler),
            "binaries": {
                name: _sha256(csc_path.parent / name)
                for name in _ROSLYN_BINARIES
                if (csc_path.parent / name).exists()
            },
            "flags": ["-out:<out>" if f.startswith("-out:") else f for f in flags],
        },
        # ORDERED: the order is part of what the compiler saw.
        "sources": [{"path": source_key(s), "sha256": _sha256(s)} for s in sources],
        # A VaM build: each VaM / BepInEx DLL's hash. A stand-in build: each stand-in source's.
        "references": references,
        "output": {"name": os.path.basename(out), "sha256": _sha256(out)},
        "git": _git_state(),
    }
    path = record_path(out)
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def build(
    sources: Sequence[str],
    out: str,
    *,
    vam_root: Path | None = None,
    csc: list[str] | None,
    deterministic: bool = False,
    record: bool = True,
    run: Runner = subprocess.run,
    stand_in: Path | None = None,
) -> int:
    """Compile `sources` to `out`. Returns 0 only when a DLL was produced.

    Against `vam_root`'s own DLLs, or (D-081) with `stand_in` against the stand-in sources in that
    folder, compiled first to a temp folder: no VaM. ``record=False`` skips the build record
    (`--check` compiles throwaway DLLs).
    """
    if not out.lower().endswith(".dll"):
        # Forgetting the output made the first source the /out: target, and a good compile then
        # overwrote it.
        print(f"the output must be a .dll, not {out}", file=sys.stderr)
        return 2
    if deterministic:
        # Before anything can fail (the stand-ins included): never leave a record for a DLL not
        # built now.
        record_path(os.path.abspath(out)).unlink(missing_ok=True)
    if csc is None:
        need = (
            "a .NET SDK (`dotnet`; or the SDK given with --sdk is not installed). Without one, "
            "--framework-csc builds with the .NET Framework compiler instead (not reproducible)"
            if deterministic
            else "the .NET Framework csc (C:\\Windows\\Microsoft.NET\\Framework64\\v4.0.30319)"
        )
        print(f"no compiler: this build needs {need}; nothing was built", file=sys.stderr)
        return 2
    if stand_in is not None:
        if not deterministic:
            print("the stand-in build is the reproducible Roslyn build only", file=sys.stderr)
            return 2
        with tempfile.TemporaryDirectory() as tmp:
            try:
                refs = build_stand_ins(csc, stand_in, Path(tmp), run)
            except (ValueError, RuntimeError, OSError) as exc:
                print(f"cannot build the stand-in: {exc}; nothing was built", file=sys.stderr)
                return 2
            return _compile(sources, out, csc, refs, deterministic, record, run, stand_in)
    if vam_root is None:
        print("no VaM folder to build against (or build with --stand-in)", file=sys.stderr)
        return 2
    refs, missing = references(vam_root)
    if missing:
        hint = (
            " (is BepInEx 5.4.x installed? run VaM once after installing it)"
            if any("BepInEx" in m for m in missing)
            else ""
        )
        print(
            f"{vam_root} is missing references the plugin compiles against: "
            + ", ".join(missing)
            + hint,
            file=sys.stderr,
        )
        return 2
    return _compile(sources, out, csc, refs, deterministic, record, run, None)


def _compile(
    sources: Sequence[str],
    out: str,
    csc: list[str],
    refs: list[str],
    deterministic: bool,
    record: bool,
    run: Runner,
    stand_in: Path | None,
) -> int:
    out = os.path.abspath(out)
    # A fresh checkout has no dist/ (git-ignored), and the compiler does not create folders.
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sources = [os.path.abspath(s) for s in sources]
    if deterministic:
        # Source ORDER changes the bytes (review I1), and shells glob in different orders.
        sources = sorted(sources, key=source_key)
    flags = _flags(deterministic, out)
    ref_flag = "-reference:" if deterministic else "/reference:"
    args = [*csc, *flags, *[ref_flag + r for r in refs], *sources]
    p = run(args, capture_output=True, text=True)
    for line in ((p.stdout or "") + (p.stderr or "")).splitlines():
        if "error" in line.lower() or "warning" in line.lower():
            print(line)
    if p.returncode != 0 or not os.path.exists(out):
        print(f"--- build FAILED (exit={p.returncode}) ---", file=sys.stderr)
        return p.returncode or 1
    size = os.path.getsize(out) // 1024
    print(f"--- built {out} ({size} KB) sha256={_sha256(out)} ---")
    if deterministic and record:
        print(f"--- build record: {_write_record(out, csc, flags, sources, refs, stand_in)} ---")
    return 0


def _locate_in_checkout(key: str) -> str | None:
    path = os.path.join(HERE, *key.split("/"))
    return path if os.path.isfile(path) else None


def verify(
    record_file: Path,
    *,
    vam_root: Path | None,
    run: Runner = subprocess.run,
    locate: Callable[[str], str | None] = _locate_in_checkout,
    stand_in: Path = STAND_IN,
) -> int:
    """Rebuild what `record_file` describes, with its SDK, and compare the output's SHA-256.

    A VaM record rebuilds against `vam_root` (required). A stand-in record (D-081) rebuilds against
    the stand-in in `stand_in` (no VaM); given `vam_root` too, it ALSO builds against that VaM and
    says whether that DLL is the recorded one ("MATCH against <VaM>").

    Exits 1 when a recorded source or stand-in source is missing or changed (named), when the SDK
    is not installed, or when a rebuilt DLL differs. A differing VaM or BepInEx reference is
    reported, because that alone explains a different DLL.
    """
    record = json.loads(Path(record_file).read_text(encoding="utf-8"))
    is_stand_in = record["references"].get("kind") == "stand-in"
    if not is_stand_in and vam_root is None:
        print(
            "this record was built against VaM's own assemblies: give --vam-root <VaM folder>",
            file=sys.stderr,
        )
        return 2
    problems = []
    sources = []
    for entry in record["sources"]:
        path = locate(entry["path"])
        if path is None:
            problems.append(f"{entry['path']} is missing")
        elif _sha256(path) != entry["sha256"]:
            problems.append(f"{entry['path']} differs from the recorded source")
        else:
            sources.append(path)
    if is_stand_in:
        recorded: dict[str, str] = record["references"]["sources"]
        here = _stand_in_digests(stand_in)
        for name in sorted(set(recorded) | set(here)):
            where = source_key(str(Path(stand_in) / name))
            if name not in here:
                problems.append(f"{where} is missing")
            elif name not in recorded:
                problems.append(f"{where} is not in the record")
            elif here[name] != recorded[name]:
                problems.append(f"{where} differs from the recorded stand-in")
    if problems:
        print("cannot verify: " + "; ".join(problems), file=sys.stderr)
        return 1
    if not is_stand_in and vam_root is not None:
        refs, _ = references(vam_root)
        mine = {os.path.basename(r): _sha256(r) for r in refs}
        for name, digest in sorted(record["references"].items()):
            if mine.get(name) != digest:
                print(
                    f"note: {name} differs from the recorded one (another VaM or BepInEx version)"
                )
    csc = roslyn_csc(record["compiler"]["sdk"])
    if record.get("git", {}).get("dirty"):
        print(
            "note: the recorded build was made from uncommitted changes, so its sources match a "
            "working tree, not the recorded commit"
        )
    if csc is not None:
        bincore = Path(csc[-1]).parent
        for name, digest in sorted(record["compiler"].get("binaries", {}).items()):
            mine_bin = bincore / name
            if not mine_bin.exists() or _sha256(mine_bin) != digest:
                print(f"note: {name} differs from the recorded compiler binary (another SDK build)")
    name, want = record["output"]["name"], record["output"]["sha256"]
    rc = 0
    # The DLL beside the record (a release's two assets): MATCH must be about the file you hold.
    suffix = ".buildinfo.json"
    beside = Path(str(record_file)[: -len(suffix)]) if str(record_file).endswith(suffix) else None
    if beside is not None and beside.is_file() and _sha256(beside) != want:
        print(f"DIFFERENT: {beside} is {_sha256(beside)}, not the recorded {want}")
        rc = 1
    against_vam: str | None = None
    kept: str | None = None
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, name)
        if build(
            sources, out, vam_root=None if is_stand_in else vam_root, csc=csc, deterministic=True,
            run=run, stand_in=stand_in if is_stand_in else None,
        ):  # fmt: skip
            return 1
        got = _sha256(out)
        if is_stand_in and vam_root is not None:
            # The same output NAME: it is the assembly's name, so it is part of the bytes.
            vam_out = os.path.join(tmp, "vam", name)
            os.makedirs(os.path.dirname(vam_out))
            if build(sources, vam_out, vam_root=vam_root, csc=csc, deterministic=True,
                     record=False, run=run):  # fmt: skip
                return 1
            against_vam = _sha256(vam_out)
            if against_vam != want:
                # Keep it (the temp folder goes): its references say why, e.g. another BepInEx.
                kept = os.path.join(tempfile.mkdtemp(prefix="vam_mcp_verify_"), name)
                shutil.copyfile(vam_out, kept)
    if got == want:
        print(f"MATCH: the rebuilt {name} is byte-identical ({got})")
    else:
        print(f"DIFFERENT: rebuilt {got}, recorded {want}")
        rc = 1
    if against_vam is not None:
        if against_vam == want:
            print(
                f"MATCH against {vam_root}: the {name} your VaM compiles from these sources is "
                f"byte-identical to the recorded one ({against_vam})"
            )
        else:
            print(f"DIFFERENT against {vam_root}: built {against_vam}, recorded {want}")
            print(
                f"the build against your VaM is kept at {kept}. To see which assembly, type or "
                f"member reference differs (another VaM or BepInEx version?), run:\n"
                f"  python scripts/plugin_refs.py check {kept}"
            )
            rc = 1
    return rc


def _expand(patterns: Sequence[str], parser: argparse.ArgumentParser) -> list[str]:
    """Expand globs the shell passed through literally (PowerShell and cmd do not expand them)."""
    out: list[str] = []
    for pattern in patterns:
        if _GLOB_CHARS & set(pattern):
            matches = sorted(glob.glob(pattern))
            if not matches:
                parser.error(f"{pattern} matches no file")
            out.extend(matches)
        else:
            out.append(pattern)
    return out


def _root(arg: str | None) -> tuple[Path | None, str]:
    if arg:
        path = Path(arg).expanduser()
        if not looks_like_vam_root(path):
            return None, f"{path} does not look like a VaM install (no VaM.exe / VaM_Data)"
        return path, ""
    found = resolve_vam_root()
    return found.root, f"{found.reason}. Pass --vam-root <VaM folder>"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--vam-root", default=None, help="the VaM folder (else detected)")
    parser.add_argument(
        "--deterministic",
        action="store_true",
        help="the default (reproducible Roslyn build); kept so older commands still work",
    )
    parser.add_argument("--sdk", default=None, help="the .NET SDK version for the Roslyn build")
    parser.add_argument(
        "--framework-csc",
        action="store_true",
        help="build with the .NET Framework csc instead (no .NET SDK; not reproducible)",
    )
    parser.add_argument("--check", action="store_true", help="compile everything to temp DLLs")
    parser.add_argument("--verify", default=None, help="rebuild a .buildinfo.json and compare")
    parser.add_argument(
        "--stand-in",
        action="store_true",
        help="build against the stand-in in bepinex/refs/src instead of a VaM (D-081)",
    )
    parser.add_argument("out", nargs="?", help="the DLL to write")
    parser.add_argument("sources", nargs="*", help=".cs files or globs")
    args = parser.parse_args(argv)
    if args.stand_in and (args.framework_csc or args.check or args.verify or args.vam_root):
        parser.error(
            "--stand-in is a Roslyn build of <out.dll> <src...> with no VaM: no --framework-csc, "
            "--check, --verify or --vam-root"
        )
    if args.verify and (args.framework_csc or args.sdk):
        parser.error("--verify uses the SDK its record names: no --framework-csc or --sdk")
    if args.framework_csc and (args.deterministic or args.sdk):
        parser.error(
            "--framework-csc is the non-reproducible build; it takes no --deterministic/--sdk"
        )
    deterministic = not args.framework_csc
    if args.check or args.verify:
        if args.out or args.sources:
            parser.error("--check and --verify take no output or sources")
    elif not args.out or not args.sources:
        parser.error("give <out.dll> <src.cs> [...], or --check, or --verify")
    root: Path | None = None
    if args.verify:
        try:
            kind = json.loads(Path(args.verify).read_text(encoding="utf-8"))["references"]
        except (OSError, ValueError, KeyError) as exc:
            print(f"cannot read the build record {args.verify}: {exc}", file=sys.stderr)
            return 2
        # A stand-in record rebuilds with no VaM; a VaM is used only when one is named.
        needs_vam = not (isinstance(kind, dict) and kind.get("kind") == "stand-in")
        if needs_vam or args.vam_root:
            root, reason = _root(args.vam_root)
            if root is None:
                print(f"cannot verify: {reason}", file=sys.stderr)
                return 2
        return verify(Path(args.verify), vam_root=root, stand_in=STAND_IN)
    if not args.stand_in:
        root, reason = _root(args.vam_root)
        if root is None:
            print(f"cannot build: {reason}", file=sys.stderr)
            return 2
    sdk = args.sdk
    if args.stand_in and sdk is None:
        # The stand-in is proven byte-identical with one Roslyn: build with that one, never with
        # whatever SDK is newest on this machine or runner image (review I2).
        sdk = proven_sdk(STAND_IN_LOCK)
        if sdk is None or roslyn_csc(sdk) is None:
            print(
                f"the stand-in was proven with .NET SDK {sdk or '(unknown)'} "
                f"({STAND_IN_LOCK.name}), which is not installed: install it, or name another "
                "with --sdk (that DLL is then not the proven build)",
                file=sys.stderr,
            )
            return 2
    csc = roslyn_csc(sdk) if deterministic else framework_csc()
    stand_in = STAND_IN if args.stand_in else None

    def one(srcs: Sequence[str], out: str) -> int:
        return build(
            srcs, out, vam_root=root, csc=csc, deterministic=deterministic,
            record=not args.check, stand_in=stand_in,
        )  # fmt: skip

    if not args.check:
        return 1 if one(_expand(args.sources, parser), args.out) else 0
    tmp = tempfile.gettempdir()
    if csc is None:
        # Say it once, not once per compile target.
        return one(["unused.cs"], os.path.join(tmp, "vam_mcp_check.dll"))
    rc = one(
        sorted(glob.glob(os.path.join(BEPINEX, "*.cs"))), os.path.join(tmp, "vam_mcp_check.dll")
    )
    # P2-15: also compile examples/ -- SEPARATELY, because they are MVRScript plugins VaM compiles
    # on its own, not part of the BepInEx assembly. This is the file every third-party author
    # copies, so a template that does not compile is a defect shipped to the community.
    for label, directory, name in (
        ("examples/", EXAMPLES, "vam_mcp_examples.dll"),
        ("tests/fixtures/vam/", VAM_FIXTURES, "vam_mcp_fixtures.dll"),
    ):
        srcs = sorted(glob.glob(os.path.join(directory, "*.cs")))
        if srcs:
            print(f"--- {label} ---")
            rc = one(srcs, os.path.join(tmp, name)) or rc
    library = os.path.join(SAMPLE, "VamMcpTools.cs")
    for label, srcs, name in (
        ("plugins/mcp-tools-sample/", sorted(glob.glob(os.path.join(SAMPLE, "*.cs"))),
         "vam_mcp_tools_sample.dll"),
        ("plugins/mcp-tools-sample/fixtures/ + the library",
         sorted([*glob.glob(os.path.join(SAMPLE_FIXTURES, "*.cs")), library]),
         "vam_mcp_tools_fixture.dll"),
        ("plugins/app-tools-sample/ + the library",
         sorted([*glob.glob(os.path.join(APP_SAMPLE, "*.cs")), library]),
         "vam_mcp_app_tools_sample.dll"),
    ):  # fmt: skip
        print(f"--- {label} ---")
        rc = one(srcs, os.path.join(tmp, name)) or rc
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
