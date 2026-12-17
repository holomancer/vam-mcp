# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Stub-freshness guard (P1-12): every VaM member the stub declares must EXIST in the real DLLs.

The hosted-CI compile tier (``bepinex/PluginCompileCheck.csproj``) builds the plugin against
``bepinex/stubs/VamApiStub.cs``. That is only meaningful while the stub still matches reality -- a
stub is otherwise free to declare a method VaM does not have, and CI would happily go green on code
that cannot possibly run. This guard closes that hole: it re-reads the REAL assemblies and fails if
any VaM member in the stub is missing.

It needs VaM installed, so it runs LOCALLY (and in the live lane), not on hosted CI -- the same
split as ``build_plugin.py``. Uses the committed Cecil probe from the sibling toolchain via
PowerShell; if the probe or the assemblies are unavailable it reports SKIPPED (exit 0) rather than
inventing a pass or a failure.

D-081: it also keeps the release's STAND-IN honest (bepinex/refs/src, what the hosted release builds
against): it regenerates the stand-in from a build against VaM into a temp folder and names every
committed file that differs, then requires the build against the committed stand-in to be the build
against VaM (`plugin_refs compare`) and the VaM build to match the manifest. SKIPPED, like the
member check, without VaM or a .NET SDK.

The stand-in is graded against the VaM it was recorded from (bepinex/refs/vam-assemblies.json),
because the release builds for stock VaM. An installed assembly with another SHA-256 (a performance
patch rewrites Assembly-CSharp.dll) is replaced, in a scratch copy, by the recorded one: from
VAM_MCP_STOCK_DIR, or the patcher's `<name>.bak*` beside it. With no such copy the check CANNOT
GRADE (exit 2): neither a pass nor drift, since a patch and a VaM update look the same from here.
The member check above still probes the INSTALLED assemblies: its question is whether the plugin's
stub declares anything the VaM it runs in lacks, and a patch that drops a member should fail it.

Usage: python scripts/stub_freshness.py    (exit 0 OK or SKIPPED, 1 drift, 2 cannot grade)
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

try:
    import build_plugin as bp  # type: ignore[import-not-found,unused-ignore]
    import plugin_refs  # type: ignore[import-not-found,unused-ignore]
except ImportError:  # imported as scripts.stub_freshness (the tests)
    from scripts import build_plugin as bp
    from scripts import plugin_refs

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STUB = os.path.join(HERE, "bepinex", "stubs", "VamApiStub.cs")
_PROBE_REL = ("vam-scene-builder", "scripts", "probe_api.ps1")


def find_probe(start: Path, environ: Mapping[str, str]) -> str | None:
    """The Cecil probe (probe_api.ps1): `VAM_MCP_PROBE_API` when set (None if that file is missing:
    a given path is never silently replaced), else `vam-scene-builder/scripts/probe_api.ps1` in the
    nearest folder enclosing `start` that has one. Searching upward finds it from the main checkout
    (`<workspace>/vam-mcp`) and from a worktree (`<workspace>/vam-mcp/.claude/worktrees/<name>`)
    alike; the old `<repo>/..` only worked from the first."""
    given = environ.get("VAM_MCP_PROBE_API")
    if given:
        return given if os.path.isfile(given) else None
    for folder in (Path(start), *Path(start).parents):
        candidate = folder.joinpath(*_PROBE_REL)
        if candidate.is_file():
            return str(candidate)
    return None


PROBE = find_probe(Path(HERE), os.environ)
VAM_ROOT = Path(r"C:\Games\VaMX")
MANAGED = str(VAM_ROOT / "VaM_Data" / "Managed")

#: VaM (Assembly-CSharp) types the stub models, as ``stub name -> name to probe``. They differ when
#: the stub declares the type inside its real namespace: Cecil wants the FULL name, the stub source
#: says the short one. BepInEx/SimpleJSON/UnityEngine are third-party shims whose shape is stable
#: and not part of VaM's own API surface, so they are out of scope.
VAM_TYPES = {
    # Spec 2026-11-20 frame-stats: the six PerfMon statics the collector reads every frame, and
    # the callback fields its MacGruber segment hooks wrap (a phantom member hooks nothing).
    "PerfMon": "MeshVR.PerfMon",
    "JSONStorableString": "JSONStorableString",
    "JSONStorableAction": "JSONStorableAction",
    "SuperController": "SuperController",
    "Atom": "Atom",
    "JSONStorable": "JSONStorable",
    "MVRPluginManager": "MVRPluginManager",
    "MVRScript": "MVRScript",
    "MVRScriptController": "MVRScriptController",
    "MVRPlugin": "MVRPlugin",
    # P3-03. The content-mount path makes real claims about the package index, and the whole
    # reason the op is shaped as it is comes from how these three behave.
    "DAZCharacterSelector": "DAZCharacterSelector",
    # G-037 item 2: worn_items reads the character and its UV set (UVname is on no storable).
    "DAZCharacter": "DAZCharacter",
    # G-040 finding 1: scene-camera takes the WindowCamera RENDER camera pose and its fov.
    "CameraControl": "CameraControl",
    "FileManager": "MVR.FileManagement.FileManager",
    "VarPackage": "MVR.FileManagement.VarPackage",
    # The item identity fields the resolver matches on. These are the whole reason it cannot just
    # compare paths, so a phantom field here would invalidate the resolver silently.
    "DAZDynamicItem": "DAZDynamicItem",
    "DAZClothingItem": "DAZClothingItem",
    "DAZHairGroup": "DAZHairGroup",
    # P3-13. find_morphs reads these directly, including two fields the sibling's version does not
    # use -- lowerCaseResolvedDisplayName and packageUid -- so a phantom member here would be a
    # silent live failure on an op whose whole job is returning names that resolve.
    "DAZMorph": "DAZMorph",
    "DAZMorphBank": "DAZMorphBank",
    "JSONStorableFloat": "JSONStorableFloat",
    "JSONStorableParam": "JSONStorableParam",
    # P3-42. save_look reads WHERE a preset belongs off this type rather than computing a path:
    # VaM builds a preset storable's REGISTERED "presetBrowsePath" with `GetStoreFolderPath(true)`
    # as its suggestedPath and `pm.storeName + "_"` as its fileRemovePrefix. Those two members are
    # the only public route to the store folder (PresetManager is not reachable from a
    # JSONStorable), so a phantom here would mean save_look writing presets somewhere VaM's own
    # browser never looks -- silently, since the store itself would still succeed.
    # (Init also builds an identically-valued `loadPresetWithPathUrl` that it never registers; a
    # live run, not the IL, is what told those two apart.)
    "JSONStorableUrl": "JSONStorableUrl",
    # P3-43. audio_info's whole surface. These carry an unusual burden: the stub declares VaM's
    # audio MUTATORS on purpose (so a test can prove the op calls none of them), which means a
    # phantom here would be a mutator that does not exist being "proved" unused -- a green test
    # about nothing. Verifying them keeps that proof honest.
    "AudioSourceControl": "AudioSourceControl",
    "NamedAudioClip": "NamedAudioClip",
    "AudioClipManager": "AudioClipManager",
    "URLAudioClipManager": "URLAudioClipManager",
    # Task 13 item 2: audio_import polls a queued clip's ready/error/errorMsg.
    "URLAudioClip": "URLAudioClip",
    # P3-05: Atom's THREE typed preset loaders -- LoadAppearancePreset / LoadPhysicalPreset /
    # LoadPreset -- are the whole non-reflective apply path, and `Atom` above is what checks them.
    # There is deliberately no pose entry: Atom has no pose loader and neither does
    # PresetManagerControl (both probed), which is why apply_preset refuses kind="pose".
    # Task 2 (`ui tree`): VaM's OWN UI wrapper classes (Assembly-CSharp), distinct from the
    # UnityEngine.UI components they hold (Button/Toggle/Slider/InputField, which stay out of this
    # dict for the same reason Object/GameObject/Transform do -- genuinely third-party, not VaM's).
    # A phantom here would mean `ui tree` reading a field VaM does not have, which fails silently at
    # runtime (SimpleJSON-style null) rather than at compile time.
    "UIDynamic": "UIDynamic",
    "UIDynamicButton": "UIDynamicButton",
    "UIDynamicToggle": "UIDynamicToggle",
    "UIDynamicSlider": "UIDynamicSlider",
    "UIDynamicTextField": "UIDynamicTextField",
    "UIDynamicPopup": "UIDynamicPopup",
    "UIDynamicColorPicker": "UIDynamicColorPicker",
    # Task 7 (`ui set`): the WIDGET-fallback route for a popup/colour-picker with no backing
    # storable -- the real controls those two UIDynamic wrappers hold. A phantom member here would
    # mean the fallback route silently writing to a field VaM does not have.
    "UIPopup": "UIPopup",
    "HSVColorPicker": "HSVColorPicker",
    # Task 4 (`ui activate`): FreeControllerV3.selected is the atom-scope candidate sequence's
    # first call (Task 1 spike), and `uFileBrowser.FileBrowser` is what the modal block's
    # `fileBrowserOpen` reads. Both already had EXISTING stub members that were never checked
    # (FreeControllerV3 was missing from this dict entirely); adding them here closes that gap
    # instead of adding new unverified members to an already-unchecked type.
    "FreeControllerV3": "FreeControllerV3",
    "FileBrowser": "uFileBrowser.FileBrowser",
    # G-023: `pick` reads VaM's per-directory list and clicks one of its rows.
    "FileAndDirInfo": "uFileBrowser.FileBrowser/FileAndDirInfo",
    "FileButton": "uFileBrowser.FileButton",
    # P0-7: the security toggles the UI deny compares against. A phantom field here would make the
    # deny compare against something VaM does not have -- and silently protect nothing.
    "UserPreferences": "UserPreferences",
    # G-035 person export: the snapshot, the skin, its weights and bones, the mesh and a clothing
    # wrap -- every member the export reads (a phantom here is a silently empty export file).
    "DAZCharacterRun": "DAZCharacterRun",
    "DAZSkinV2": "DAZSkinV2",
    "DAZMergedSkinV2": "DAZMergedSkinV2",
    "DAZSkinV2Node": "DAZSkinV2Node",
    "DAZSkinV2VertexWeights": "DAZSkinV2VertexWeights",
    "DAZSkinV2GeneralVertexWeights": "DAZSkinV2GeneralVertexWeights",
    "DAZBones": "DAZBones",
    "DAZBone": "DAZBone",
    "DAZMesh": "DAZMesh",
    "DAZSkinWrap": "DAZSkinWrap",
    # G-041: the export tells a morph VaM drives every frame from one that did not go back, by
    # VaM's own drivers -- a phantom member here would classify nothing and say so nowhere.
    "SetDAZMorph": "SetDAZMorph",
    "DAZMeshEyelidControl": "DAZMeshEyelidControl",
}

#: Stub types that also carry a member the real type INHERITS (the stub does not model the real base
#: class), as ``stub name -> real base to probe as well``. Verified, not exempted: the member must
#: exist on that real base. `JSONStorableUrl` (real base `JSONStorableString`, Cecil) carries
#: `inputField` / `inputFieldAlt`, which `ui set` uses to find a url param's own text box (refusal
#: audit phase 2).
INHERITED_FROM = {
    "JSONStorableUrl": "JSONStorableString",
    # `name` is JSONStorableParam's (Cecil: JSONStorableString's base), read off the string param.
    "JSONStorableString": "JSONStorableParam",
    # G-040 finding 3: `ready` (the load-complete flag wear reads) is JSONStorableDynamic's.
    "DAZDynamicItem": "JSONStorableDynamic",
}

#: Types that legitimately declare NO members (one-line marker classes the plugin only needs a name
#: for). Everything else declaring nothing means the extractor stopped matching it -- which is
#: indistinguishable from a clean pass unless it is a hard failure, so it is one. This gate used to
#: print a NOTE and continue, meaning a regex regression would silently stop checking a whole type
#: while CI stayed green (QA review, 2026-07-27).
#: `MVRPluginManager` LEFT this set on 2026-07-29 (P3-09): it now declares CreatePlugin and
#: RemovePluginWithUID, so it is verified against the real assemblies like any other type. Leaving a
#: type here after it grows members would silently exempt it from the check it should now be under.
#: `UIDynamic` joined 2026-08-21 (Task 2, `ui tree`): it is the common base every UIDynamic* widget
#: is scanned as, and the stub needs it only as that base -- every field `ui tree` reads lives on a
#: concrete subclass, each of which DOES declare members and so IS checked normally.
#: `FileBrowser` LEFT this set on 2026-08-21 (Task 8, `ui file`): it now declares GotoDirectory,
#: SelectButtonClicked, CurrentPath and SelectedPath (Task 8's typed adapter's whole surface), so it
#: is verified against the real assemblies like any other type -- the same graduation
#: MVRPluginManager had.
EXPECTED_MEMBERLESS: frozenset[str] = frozenset(
    {"DAZClothingItem", "DAZHairGroup", "UIDynamic", "DAZMergedSkinV2"}
)

#: Methods: ``public <ret> Name(``. Fields/properties: ``public <type> name;`` / ``{ get``.
_METHOD_RE = re.compile(
    r"^\s*public\s+(?:static\s+|readonly\s+|virtual\s+|new\s+)*[\w<>\[\]., ]+?\s+(\w+)\s*\(",
    re.MULTILINE,
)
_FIELD_RE = re.compile(
    r"^\s*public\s+(?:static\s+|readonly\s+|virtual\s+|new\s+)*"
    r"[\w<>\[\]., ]+?\s+(\w+)\s*(?:;|\{\s*get)",
    re.MULTILINE,
)

#: Members prefixed ``Stub_`` are TEST AFFORDANCES, not claims about VaM's API, and are exempt.
#:
#: The stub legitimately needs a few knobs the real engine has no equivalent of -- a way to make an
#: atom arrive late, to force a throw, to record what was logged -- so the C# unit tier can drive
#: paths that a real VaM would only reach by accident. Those must be EXEMPT from the freshness check
#: without being INVISIBLE to it.
#:
#: Until 2026-07-26 they were invisible by accident: the patterns above did not allow for
#: ``readonly``, so every ``public readonly`` field escaped checking entirely -- meaning a genuine
#: phantom could have hidden behind that keyword and this gate would still have gone green. The
#: keyword is now matched, and exemption is an explicit, greppable naming decision instead.
_TEST_AFFORDANCE_PREFIX = "Stub_"


#: Any nested TYPE: any mix of modifiers, then class/struct/enum/interface (G-023 review #11 -- this
#: matched only `public [static|sealed] class`, so a nested struct, enum or non-public class was
#: still read as the outer type's members).
_NESTED_CLASS_RE = re.compile(
    r"^(?P<indent>[ ]+)"
    r"(?:(?:public|private|protected|internal|static|sealed|abstract|partial|new|unsafe|readonly)\s+)*"
    r"(?:class|struct|enum|interface)\s+\w+"
)


def _without_nested_classes(body: str) -> list[str]:
    """The body's lines minus every NESTED class, which is checked as its own type (G-023).

    Without this the outer extraction runs on into a nested class and reports its members as the
    outer class's own -- phantoms that fail a faithful stub, or, worse, that a real outer member of
    the same name would mask.
    """
    kept: list[str] = []
    skip_until: str | None = None
    for line in body.splitlines():
        if skip_until is not None:
            if line.rstrip() == skip_until + "}":
                skip_until = None
            continue
        nested = _NESTED_CLASS_RE.match(line)
        if nested:
            # A one-line nested class (`class X { }`) closes on its own line.
            if not line.rstrip().endswith("}"):
                skip_until = nested.group("indent")
            continue
        kept.append(line)
    return kept


def _stub_members(source: str, type_name: str) -> set[str]:
    """Members (methods + fields/properties) declared on ``type_name`` inside the stub.

    ``delegate`` lines declare a TYPE, not a member, so they are skipped -- otherwise a nested
    delegate reads as a phantom method (VaM has the delegate type + a field of that type).
    """
    # Stop at the closing brace AT THE CLASS'S OWN INDENT, or at the next declaration on that same
    # indent. Without the second alternative a ONE-LINE body (``class X : Y { }``) has no closing
    # brace on a line of its own to stop at, so the match runs into the NEXT class and attributes
    # its members to this one -- which is how this guard once reported a phantom
    # ``MVRPluginManager.script``. A checker that mis-attributes members is worse than no checker,
    # because its green is not evidence of anything.
    #
    # Indent is captured rather than pinned to column 0 so a type declared inside its real namespace
    # (``MVR.FileManagement``) is still found. Pinning to column 0 did not FAIL for those types --
    # it silently skipped them, which is the failure mode this gate is supposed to prevent.
    match = re.search(
        rf"^(?P<indent>[ ]*)public (?:static |sealed )?class {type_name}\b[^{{]*{{"
        rf"(?P<body>.*?)(?:^(?P=indent)}}|^(?P=indent)public )",
        source,
        re.MULTILINE | re.DOTALL,
    )
    if not match:
        return set()
    body = "\n".join(
        ln for ln in _without_nested_classes(match.group("body")) if " delegate " not in ln
    )
    found = set(_METHOD_RE.findall(body)) | set(_FIELD_RE.findall(body))
    return {m for m in found if not m.startswith(_TEST_AFFORDANCE_PREFIX)}


def _real_members(type_name: str) -> set[str] | None:
    """Method names Cecil reports on the real type, or ``None`` when the probe is unavailable."""
    if PROBE is None or not os.path.isdir(MANAGED):
        return None
    try:
        out = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                PROBE,
                "-Type",
                type_name,
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    # probe lines look like: "M  ReturnType  Name(ArgTypes)" / "P  Type  name" / "F  Type  name"
    names = set()
    for line in out.splitlines():
        m = re.match(r"^[MPF]\s+\S+\s+(\w+)", line.strip())
        if m:
            names.add(m.group(1))
    return names or None


_FIX = "re-record with `python scripts/plugin_refs.py record --vam-root <VaM>`"


class CannotGrade(Exception):
    """An installed assembly is not the one the stand-in was recorded from, and no copy of the
    recorded one was found: a patched install and a VaM update look the same from here."""


def _recorded_copy(vam_root: Path, rel: str, want: str, environ: Mapping[str, str]) -> Path | None:
    """A file whose SHA-256 is `want`: the one of that name in VAM_MCP_STOCK_DIR, else a
    `<name>.bak*` beside the installed one (where a patcher keeps the original). Only the hash
    decides: a backup of an older patch is never taken for stock."""
    installed = vam_root / rel
    candidates = sorted(installed.parent.glob(glob.escape(installed.name) + ".bak*"))
    stock = environ.get(plugin_refs.STOCK_DIR_ENV)
    if stock:
        candidates.insert(0, Path(stock) / installed.name)
    for candidate in candidates:
        if candidate.is_file() and plugin_refs.sha256(candidate) == want:
            return candidate
    return None


def graded_assemblies(vam_root: Path, environ: Mapping[str, str]) -> dict[str, Path] | None:
    """What to grade with in place of the installed assemblies, by path under VaM (empty: the
    install IS the recorded VaM). None when the record cannot be read. Raises CannotGrade when an
    installed assembly differs from the record and no copy of the recorded one is found."""
    try:
        recorded = json.loads(plugin_refs.ASSEMBLIES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(recorded, dict) or not all(
        plugin_refs.valid_assembly_key(k) and isinstance(v, str) for k, v in recorded.items()
    ):
        return None
    installed = plugin_refs.assembly_digests(vam_root)
    replace: dict[str, Path] = {}
    ungraded: list[str] = []
    stock = plugin_refs.STOCK_DIR_ENV
    for rel in sorted(set(recorded) | set(installed)):
        want, have = recorded.get(rel), installed.get(rel)
        if want == have:
            continue
        if want is None:
            ungraded.append(f"{rel} is not in {plugin_refs.ASSEMBLIES.name}: if VaM itself "
                            f"changed, {_FIX}")  # fmt: skip
            continue
        copy = _recorded_copy(vam_root, rel, want, environ)
        if copy is None:
            ungraded.append(
                f"{rel} is not the assembly the stand-in was recorded from (installed sha256 "
                f"{have[:12] if have else 'missing'}, recorded {want[:12]}), and no copy of the "
                f"recorded one is in {stock} or beside it ({Path(rel).name}.bak*). If it is "
                f"patched, point {stock} at a folder holding the stock file; if VaM itself "
                f"changed, {_FIX}"
            )
            continue
        replace[rel] = copy
    if ungraded:
        raise CannotGrade("\n".join(ungraded))
    return replace


def stand_in_fresh(vam_root: Path, environ: Mapping[str, str] | None = None) -> list[str]:
    """D-081: what is wrong with the committed stand-in against `vam_root` (empty: nothing).

    Regenerates the stand-in from a build against VaM into a temp folder and names each committed
    file that is missing, extra or different; then requires the build against the COMMITTED
    stand-in to compare equal to the build against VaM, and the VaM build to make exactly the
    manifest's references. Writes nothing (`plugin_refs.py record` is what re-records).

    Builds with the SDK the stand-in was proven with (bepinex/refs/stand-in.json), and names each
    stand-in file that differs from that record: the release refuses those too. Grades against the
    recorded VaM assemblies (graded_assemblies; CannotGrade when they are not to be had)."""
    environ = os.environ if environ is None else environ
    fix = _FIX
    sdk = bp.proven_sdk(plugin_refs.LOCK)
    csc = bp.roslyn_csc(sdk) if sdk else None
    if csc is None:
        return [f"the .NET SDK the stand-in was proven with ({sdk or 'none recorded'}) is not "
                f"installed: install it, or {fix}"]  # fmt: skip
    committed = Path(plugin_refs.STAND_IN)
    problems: list[str] = list(bp.stand_in_drift(committed, plugin_refs.LOCK))
    try:
        replace = graded_assemblies(vam_root, environ)
    except CannotGrade as exc:
        if not problems:
            raise
        # Drift seen without VaM stays drift (exit 1); the rest is named, not hidden.
        return problems + [f"the rest cannot be graded: {line}" for line in str(exc).splitlines()]
    if replace is None:
        problems.append(f"cannot read {plugin_refs.ASSEMBLIES.name}, the record of the VaM "
                        f"assemblies the stand-in was generated from; {fix}")  # fmt: skip
        replace = {}
    sources = plugin_refs.plugin_sources()
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real" / plugin_refs.DLL_NAME
        stub = Path(tmp) / "stand-in" / plugin_refs.DLL_NAME
        fresh = Path(tmp) / "src"
        real.parent.mkdir()
        stub.parent.mkdir()
        vam_root = plugin_refs.with_replacements(vam_root, replace, Path(tmp) / "vam")
        if bp.build(sources, str(real), vam_root=vam_root, csc=csc, deterministic=True,
                    record=False):  # fmt: skip
            return ["the build against VaM failed"]
        dirs = [vam_root / "VaM_Data" / "Managed", vam_root / "BepInEx" / "core"]
        gen = plugin_refs._run_tool("gen", str(real), str(fresh), *map(str, dirs))
        if gen.returncode != 0:
            return [f"generating the stand-in failed: {(gen.stdout + gen.stderr)[-400:]}"]
        now = {p.name: p.read_bytes() for p in fresh.glob("*.cs")}
        kept = {p.name: p.read_bytes() for p in committed.glob("*.cs")}
        for name in sorted(set(now) | set(kept)):
            where = f"bepinex/refs/src/{name}"
            if name not in kept:
                problems.append(f"{where} is missing: the plugin now uses that assembly; {fix}")
            elif name not in now:
                problems.append(f"{where} is no longer generated; {fix}")
            elif now[name] != kept[name]:
                problems.append(f"{where} is stale (the generator writes it differently); {fix}")
        if bp.build(sources, str(stub), stand_in=committed, csc=csc, deterministic=True,
                    record=False):  # fmt: skip
            problems.append(f"the build against the committed stand-in failed; {fix}")
        else:
            compared = plugin_refs._run_tool("compare", str(real), str(stub))
            if compared.returncode != 0:
                problems.append(
                    "the build against the committed stand-in is NOT the build against VaM:\n"
                    + compared.stdout
                )
        checked = plugin_refs._run_tool("check", str(real), str(plugin_refs.MANIFEST))
        if checked.returncode != 0:
            problems.append(f"the manifest is stale; {fix}:\n{checked.stdout}")
    # Last, so it is not lost in the build output: a backup of an OLD stock VaM looks exactly like
    # this after a real VaM update, and only the person running the check knows which it is.
    for rel, copy in replace.items():
        print(f"NOTE: graded with {copy} in place of the installed {rel}, which is not the "
              f"recorded one (patched?). If VaM itself was updated, this graded the OLD VaM: "
              f"re-record from the new one.")  # fmt: skip
    return problems


def _stand_in_main() -> int:
    if not (VAM_ROOT / "VaM_Data" / "Managed").is_dir() or bp.roslyn_csc() is None:
        print("SKIPPED: the stand-in check (needs VaM and a .NET SDK)")
        return 0
    try:
        problems = stand_in_fresh(VAM_ROOT)
    except RuntimeError as exc:  # the Cecil tool could not be built or run
        print(f"SKIPPED: the stand-in check ({exc})")
        return 0
    except CannotGrade as exc:
        for line in str(exc).splitlines():
            print(f"STAND-IN CANNOT GRADE: {line}")
        print("--- stand-in freshness CANNOT GRADE: this VaM is not the one the stand-in was "
              "recorded from (neither a pass nor drift) ---")  # fmt: skip
        return 2
    for problem in problems:
        print(f"STAND-IN DRIFT: {problem}")
    if problems:
        print(f"--- stand-in freshness FAILED: {len(problems)} problem(s) ---")
        return 1
    print("--- stand-in freshness OK: regenerated identically, and its build is VaM's ---")
    return 0


def main() -> int:
    members = _member_main()
    stand_in = _stand_in_main()
    # Drift anywhere is a failure (1); otherwise a cannot-grade (2) is what is reported.
    return 1 if members or stand_in == 1 else stand_in


def _member_main() -> int:
    with open(STUB, encoding="utf-8") as f:
        source = f.read()

    missing: list[str] = []
    checked = 0
    for type_name, probe_name in VAM_TYPES.items():
        declared = _stub_members(source, type_name)
        if not declared:
            if type_name in EXPECTED_MEMBERLESS:
                print(f"NOTE: {type_name} is a marker class with no members (expected)")
                continue
            missing.append(
                f"{type_name}: NO members extracted from the stub -- the extractor stopped "
                f"matching this type, so it is no longer being checked at all"
            )
            continue
        real = _real_members(probe_name)
        if real is None:
            print(f"SKIPPED: cannot probe {probe_name} (VaM assemblies or Cecil probe unavailable)")
            return 0
        base = INHERITED_FROM.get(type_name)
        if base is not None:
            real = real | (_real_members(base) or set())
        checked += len(declared)
        for name in sorted(declared):
            if name not in real:
                missing.append(f"{type_name}.{name}")

    for name in missing:
        print(f"STUB DRIFT: {name} is declared in the stub but NOT in the real VaM assemblies")
    if missing:
        print(f"--- stub freshness FAILED: {len(missing)} phantom member(s) ---")
        return 1
    print(
        f"--- stub freshness OK: {checked} VaM member(s) verified against the real assemblies ---"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
