# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Does every reflective name the bridge uses still EXIST in the real assemblies?

source_lint's REFLECTION_ALLOWLIST says which (file, name) lookups the bridge may make; it cannot
say whether the name is still THERE. A VaM or VPB update that renames a private member breaks the
feature silently -- `GetField` returns null at runtime. This maps each allowlisted name to its
assembly, declaring type and kind, and asks a metadata-only reader (scripts/reflection_names_tool/,
System.Reflection.Metadata -- the assembly is never loaded) which are missing.

A LOCAL gate: it needs a VaM install and the .NET SDK. VPB is third-party and often absent; its
targets are checked only when VPB.dll is present. VPB's types are looked for in VPB.dll alone, while
the bridge searches every loaded assembly for them: right while VPB ships as one DLL, and the place
to widen if it is ever split.

    python scripts/reflection_names.py --vam-root <VaM>
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "reflection_names_tool" / "ReflectionNames.csproj"

#: Where each assembly sits under the VaM root.
ASSEMBLIES: dict[str, Path] = {
    "Assembly-CSharp": Path("VaM_Data/Managed/Assembly-CSharp.dll"),
    "VPB": Path("BepInEx/plugins/VPB/VPB.dll"),
}
#: Third-party, usually absent: skipped (not failed) when its file is missing.
OPTIONAL = frozenset({"VPB"})


@dataclass(frozen=True)
class Target:
    assembly: str
    type: str  # namespace-qualified; a nested type is "Outer+Inner"
    kind: str  # "type", "field", "publicfield" or "method"
    #: A method's parameters, as the bridge's GetMethod Type[] names them ('~' between types,
    #: ';' between alternatives the bridge accepts). Empty = looked up by NAME alone, which
    #: GetMethod(name, flags) refuses on overloads -- so exactly one overload must exist.
    sig: str = ""


_SC = "SuperController"
_CSHARP = "Assembly-CSharp"
_DB = "VPB.VpbLocalDatabase"
_HOOK = "VPB.VamHookPlugin"
_LIST = "System.Collections.Generic.List`1<String>"
_HS = "System.Collections.Generic.HashSet`1<String>"
_IE = "System.Collections.Generic.IEnumerable`1<String>"
_CAT_ROW = "VPB.VpbLocalDatabase+GalleryUserTagCategoryInfo"
_LINK_ROW = "VPB.VpbLocalDatabase+GalleryUserTagAssignmentRow"
_SLOTS = (
    "head", "left", "right", "leapLeft", "leapRight",
    *(f"tracker{i}" for i in range(1, 9)),
)  # fmt: skip

#: One entry per REFLECTION_ALLOWLIST pair (a test keeps the two identical).
TARGETS: dict[tuple[str, str], Target] = {
    ("bepinex/ContentOps.cs", "RegisterPackage"): Target(
        _CSHARP, "MVR.FileManagement.FileManager", "method", "String"
    ),
    ("bepinex/ContentOps.cs", "TryRegisterPackageOnDemand"): Target(
        "VPB", "VPB.VamOnDemandLoader", "method", "String~Boolean~Boolean;String~Boolean"
    ),
    ("bepinex/ContentOps.cs", "VPB.VamOnDemandLoader"): Target(
        "VPB", "VPB.VamOnDemandLoader", "type"
    ),
    ("bepinex/VamMcpBridge.cs", "plugins"): Target(_CSHARP, "MVRPluginManager", "field"),
    ("bepinex/CommandOps.cs", "selectMode"): Target(_CSHARP, _SC, "field"),
    ("bepinex/CommandOps.cs", "selectionInstances"): Target(_CSHARP, _SC, "field"),
    ("bepinex/CommandOps.cs", "ProcessSelectDoSelect"): Target(_CSHARP, _SC, "method"),
    ("bepinex/UiFileOps.cs", "cachedFiles"): Target(_CSHARP, "uFileBrowser.FileBrowser", "field"),
    ("bepinex/UiFileOps.cs", "displayedFileButtons"): Target(
        _CSHARP, "uFileBrowser.FileBrowser", "field"
    ),
    ("bepinex/VpbTagOps.cs", _DB): Target("VPB", _DB, "type"),
    ("bepinex/VpbTagOps.cs", _HOOK): Target("VPB", _HOOK, "type"),
    ("bepinex/VpbTagOps.cs", "TryReadAllGalleryUserTagNames"): Target("VPB", _DB, "method", _LIST),
    ("bepinex/VpbTagOps.cs", "TryLoadGalleryUserTagsForCategory"): Target(
        "VPB", _DB, "method", f"String~System.Collections.Generic.Dictionary`2<String,{_HS}>"
    ),
    # VPB has a second overload taking its SQLite Connection first; the bridge binds this one.
    ("bepinex/VpbTagOps.cs", "TryGetGalleryUserTagsForRow"): Target(
        "VPB", _DB, "method", f"String~String~String~{_HS}"
    ),
    ("bepinex/VpbTagOps.cs", "TryAssignGalleryUserTagsToRow"): Target(
        "VPB", _DB, "method", f"String~String~String~{_IE}~Int32&"
    ),
    ("bepinex/VpbTagOps.cs", "TryRemoveGalleryUserTagsFromRow"): Target(
        "VPB", _DB, "method", f"String~String~String~{_IE}~Int32&"
    ),
    ("bepinex/VpbTagOps.cs", "IsGalleryAllVarPseudoCategory"): Target(
        "VPB", _DB, "method", "String"
    ),
    ("bepinex/VpbTagOps.cs", "singleton"): Target("VPB", _HOOK, "field"),
    ("bepinex/VpbTagOps.cs", "m_GalleryCategories"): Target("VPB", _HOOK, "field"),
    # Read off each entry of m_GalleryCategories, a List<VPB.Gallery+Category>, with GetField's
    # DEFAULT flags, which find PUBLIC members only.
    ("bepinex/VpbTagOps.cs", "name"): Target("VPB", "VPB.Gallery+Category", "publicfield"),
    # Tag categories (VPB 0.31+). The list call is bound by NAME (its parameter is a List of VPB's
    # own struct), so exactly one overload must exist; the struct's fields are read with GetField's
    # default flags (public).
    ("bepinex/VpbTagCategoryOps.cs", "TryListGalleryUserTagCategories"): Target(
        "VPB", _DB, "method"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryCreateGalleryUserTagCategory"): Target(
        "VPB", _DB, "method", "String~String~Int64&"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryAssignGalleryUserTagCategoryBatch"): Target(
        "VPB", _DB, "method", f"{_IE}~Int64"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryReadGalleryUserTagCategoryAssignments"): Target(
        "VPB", _DB, "method", "System.Collections.Generic.Dictionary`2<String,Int64>"
    ),
    # Category delete / rename / recolour, and the tag purge / merge / rename.
    ("bepinex/VpbTagCategoryOps.cs", "TryDeleteGalleryUserTagCategory"): Target(
        "VPB", _DB, "method", "Int64"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryRenameGalleryUserTagCategory"): Target(
        "VPB", _DB, "method", "Int64~String"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TrySetGalleryUserTagCategoryColor"): Target(
        "VPB", _DB, "method", "Int64~String"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryPurgeGalleryUserTagGlobally"): Target(
        "VPB", _DB, "method", "String~Int32&"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryMergeGalleryUserTagsInto"): Target(
        "VPB", _DB, "method", f"{_IE}~String~String&~Int32&"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryPreviewGalleryUserTagRenameMergeConflict"): Target(
        "VPB", _DB, "method", "String~String~String&~Boolean&"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "TryRenameGalleryUserTagPrefixWithChildren"): Target(
        "VPB", _DB, "method", "String~String~String&~Int32&"
    ),
    # The whole item-link table (bound by NAME: its List<> holds VPB's own struct), the struct's
    # public fields, and VPB's own per-panel tag refresh plus its filter (a READ).
    ("bepinex/VpbTagCategoryOps.cs", "TryReadAllGalleryUserTagAssignments"): Target(
        "VPB", _DB, "method"
    ),
    **{
        ("bepinex/VpbTagCategoryOps.cs", field): Target("VPB", _LINK_ROW, "publicfield")
        for field in ("TagName", "Category", "PkgUid", "InternalPath")
    },
    ("bepinex/VpbTagCategoryOps.cs", "InvalidateTags"): Target("VPB", "VPB.GalleryPanel", "method"),
    ("bepinex/VpbTagCategoryOps.cs", "RefreshFilesThenUpdateTabs"): Target(
        "VPB", "VPB.GalleryPanel", "method", "Boolean"
    ),
    ("bepinex/VpbTagCategoryOps.cs", "activeUserTags"): Target("VPB", "VPB.GalleryPanel", "field"),
    **{
        ("bepinex/VpbTagCategoryOps.cs", field): Target("VPB", _CAT_ROW, "publicfield")
        for field in ("Id", "Name", "Color")
    },
    # VPB's own gallery refresh after a category write (what its Tag Editor calls).
    ("bepinex/VpbTagCategoryOps.cs", "VPB.Gallery"): Target("VPB", "VPB.Gallery", "type"),
    ("bepinex/VpbTagCategoryOps.cs", "singleton"): Target("VPB", "VPB.Gallery", "field"),
    ("bepinex/VpbTagCategoryOps.cs", "panels"): Target("VPB", "VPB.Gallery", "field"),
    # GetMethod with Type.EmptyTypes: the no-parameter overload, and it is the only one.
    ("bepinex/VpbTagCategoryOps.cs", "AfterTagCategoryChange"): Target(
        "VPB", "VPB.GalleryPanel", "method"
    ),
    ("bepinex/LogOps.cs", "errorLog"): Target(_CSHARP, _SC, "field"),
    ("bepinex/LogOps.cs", "msgLog"): Target(_CSHARP, _SC, "field"),
    **{
        ("bepinex/StateOps.cs", f"{slot}PossessedController"): Target(_CSHARP, _SC, "field")
        for slot in _SLOTS
    },
}


def _query(key: tuple[str, str], target: Target) -> str:
    return f"{target.kind}|{target.type}|{key[1]}|{target.sig}"


def queries() -> dict[str, list[str]]:
    """The tool's input lines, grouped by assembly."""
    out: dict[str, list[str]] = {}
    for key, target in sorted(TARGETS.items()):
        out.setdefault(target.assembly, []).append(_query(key, target))
    return out


def assembly_paths(vam_root: Path) -> dict[str, Path | None]:
    """Each assembly's file under `vam_root`, or None when it is not there."""
    return {
        name: (vam_root / rel) if (vam_root / rel).is_file() else None
        for name, rel in ASSEMBLIES.items()
    }


#: The built reader, once per process: one build, then the DLL itself is run, so nothing a build
#: prints can be read as a "missing" line.
_TOOL_DLL: Path | None = None


def _sh(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a command; any failure to run it (no dotnet, a timeout) is a clear RuntimeError."""
    try:
        return subprocess.run(
            cmd, input=stdin, capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=False, timeout=600,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"could not run {cmd[0]} (the .NET SDK, dotnet): {exc}") from exc


def _tool() -> Path:
    global _TOOL_DLL
    if _TOOL_DLL is None:
        out = TOOL.parent / "bin" / "gate"
        built = _sh(["dotnet", "build", str(TOOL), "--nologo", "-v", "q", "-o", str(out)])
        if built.returncode != 0:
            raise RuntimeError(
                f"building the reflection_names reader failed: {built.stdout[-800:]}"
            )
        _TOOL_DLL = out / "ReflectionNames.dll"
    return _TOOL_DLL


def _run_tool(dll: Path, lines: list[str]) -> list[str]:
    proc = _sh(["dotnet", str(_tool()), "check", str(dll)], "\n".join(lines) + "\n")
    if proc.returncode != 0:
        raise RuntimeError(f"reflection_names reader failed on {dll}: {proc.stderr[-800:]}")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def members(dll: Path, types: Sequence[str]) -> dict[str, set[str]]:
    """{type: the public methods, properties and fields it declares itself} for each of `types`
    (namespace-qualified, nested as "Outer+Inner") that is in `dll`; one that is not is left out."""
    proc = _sh(["dotnet", str(_tool()), "members", str(dll)], "\n".join(types) + "\n")
    if proc.returncode != 0:
        raise RuntimeError(f"reflection_names reader failed on {dll}: {proc.stderr[-800:]}")
    found: dict[str, set[str]] = {}
    for line in proc.stdout.splitlines():
        type_name, _, member = line.strip().partition("|")
        if type_name:
            found.setdefault(type_name, set()).update({member} - {""})
    return found


def check(vam_root: Path) -> dict[str, list[str]]:
    """{assembly: [missing query lines]} -- empty when every name exists. A REQUIRED assembly
    that is absent counts every one of its targets as missing; an optional one is skipped."""
    missing: dict[str, list[str]] = {}
    paths = assembly_paths(vam_root)
    for assembly, lines in queries().items():
        dll = paths.get(assembly)
        if dll is None:
            if assembly not in OPTIONAL:
                missing[assembly] = list(lines)
            continue
        gone = _run_tool(dll, lines)
        if gone:
            missing[assembly] = gone
    return missing


def report(missing: dict[str, list[str]]) -> str:
    """One line per missing name, with the bridge file that looks it up."""
    by_query = {_query(k, t): k[0] for k, t in TARGETS.items()}
    rows = [
        f"  {assembly}: {line}  (used by {by_query.get(line, '?')})"
        for assembly, lines in sorted(missing.items())
        for line in lines
    ]
    if not rows:
        return "--- reflection names OK: every allowlisted name exists ---"
    return "--- reflection names MISSING (VaM/VPB renamed or removed them) ---\n" + "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vam-root", required=True)
    args = ap.parse_args(argv)
    try:
        missing = check(Path(args.vam_root))
    except RuntimeError as exc:
        print(f"--- reflection names: could not check -- {exc}")
        return 2
    print(report(missing))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
