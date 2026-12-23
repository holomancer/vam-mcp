"""The stub-freshness parser -- a stub may not declare phantom VaM members."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import stub_freshness as sf
from scripts.stub_freshness import STUB, _stub_members

_SAMPLE = """
public class SuperController : UnityEngine.MonoBehaviour
{
    public static SuperController singleton { get { return null; } }
    public bool isLoading { get { return false; } }
    public Atom GetAtomByUid(string uid) { return null; }
    public delegate void OnSceneLoaded();
    public OnSceneLoaded onSceneLoadedHandlers;
}
"""


def test_parser_finds_methods_fields_and_properties() -> None:
    members = _stub_members(_SAMPLE, "SuperController")
    assert {"singleton", "isLoading", "GetAtomByUid", "onSceneLoadedHandlers"} <= members


def test_a_delegate_type_declaration_is_not_read_as_a_member() -> None:
    # VaM has the delegate TYPE plus a field of that type; counting the type as a method would
    # report a phantom member and fail a perfectly faithful stub.
    assert "OnSceneLoaded" not in _stub_members(_SAMPLE, "SuperController")


_INITIALIZED = """
public class Sample
{
    public bool plain = true;
    public static string Folder = "AddonPackages";
    public readonly int[] sizes = new int[] { 1 };
    public static readonly Dictionary<string, List<int>> map = new Dictionary<string, List<int>>();
    public new string label= "x";
    public virtual bool Same { get { return left == right; } }
    public Func<int, bool> isTwo = x => x == 2;
    public bool Arrow => other;
    public bool Commented
    {
        // A comment above the accessor.
        get { return true; }
    }
    public int WriteOnly { set { local = value; } }
    bool notPublic = true;
    public bool Stub_Knob = true;
    public void Set(int depth = 3) { local = depth; }
}
"""


def test_a_field_with_an_initializer_is_a_member() -> None:
    # Unseen, a field VaM does not have would pass the check as soon as the stub gave it a value.
    assert _stub_members(_INITIALIZED, "Sample") == {
        "plain", "Folder", "sizes", "map", "label", "Same", "isTwo", "Commented", "WriteOnly",
        "Set",
    }  # fmt: skip


@pytest.mark.parametrize(
    "line", ["public bool a == b;", "public bool Arrow => other;", "public Atom Find => x => y;"]
)
def test_a_comparison_or_an_arrow_is_not_an_initializer(line: str) -> None:
    assert sf._FIELD_RE.findall(f"    {line}") == []


def test_an_unknown_type_yields_no_members() -> None:
    assert _stub_members(_SAMPLE, "NoSuchType") == set()


def test_the_shipped_stub_declares_the_vam_types_the_plugin_uses() -> None:
    with open(STUB, encoding="utf-8") as f:
        source = f.read()
    assert "GetAtomByUid" in _stub_members(source, "SuperController")
    assert "GetStorableIDs" in _stub_members(source, "Atom")
    assert "GetAllParamAndActionNames" in _stub_members(source, "JSONStorable")


def test_members_are_extracted_from_NAMESPACED_and_STATIC_stub_types() -> None:
    """``FileManager``/``VarPackage`` live inside ``namespace MVR.FileManagement`` (so they are
    INDENTED, not at column 0) and ``FileManager`` is ``public static class``. A pattern that
    required a column-0 ``public class`` would match neither. This pins the extractor for those two
    shapes, and for the plain one.
    """
    with open(STUB, encoding="utf-8") as f:
        source = f.read()

    file_manager = _stub_members(source, "FileManager")  # indented AND static
    assert {"Refresh", "GetPackage", "UnregisterPackage"} <= file_manager
    # Test affordances stay exempt, so they are never claimed to exist in the real assemblies.
    assert not any(m.startswith("Stub_") for m in file_manager)

    var_package = _stub_members(source, "VarPackage")  # indented
    assert {"Enabled", "Path", "Uid", "FileEntries"} <= var_package

    dcs = _stub_members(source, "DAZCharacterSelector")  # column 0, non-static
    assert {"RefreshDynamicClothes", "RefreshDynamicHair", "RefreshPackageMorphs"} <= dcs


def test_a_type_that_extracts_NOTHING_is_a_failure_not_a_skip() -> None:
    # A skip would fail OPEN: an extractor regression could stop a whole type being checked
    # without anyone noticing.
    from scripts.stub_freshness import EXPECTED_MEMBERLESS, VAM_TYPES

    with open(STUB, encoding="utf-8") as f:
        source = f.read()
    for type_name in VAM_TYPES:
        if type_name in EXPECTED_MEMBERLESS:
            assert _stub_members(source, type_name) == set(), (
                f"{type_name} is listed as memberless but now declares members"
            )
        else:
            assert _stub_members(source, type_name), f"{type_name} extracts no members"


def test_every_plugin_source_reaches_the_compile_check_project() -> None:
    # A source omitted from the csproj would silently escape the CI compile tier.
    #
    # A GLOB discharges this more strongly than any hand-kept list can: it cannot omit a file that
    # does not exist yet, which is precisely how a newly added op would otherwise slip past the
    # compile tier while CI stayed green. The per-name check remains for if the glob is removed.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bepinex = os.path.join(root, "bepinex")
    with open(os.path.join(bepinex, "PluginCompileCheck.csproj"), encoding="utf-8") as f:
        proj = f.read()
    sources = [n for n in os.listdir(bepinex) if n.endswith(".cs")]
    assert sources, "no plugin sources found"
    if '<Compile Include="*.cs" />' not in proj:
        for name in sources:
            assert name in proj, f"{name} is not in the compile-check project"


_NESTED = """
namespace uFileBrowser
{
    public class FileBrowser : UnityEngine.MonoBehaviour
    {
        public bool selectOnClick;

        public class FileAndDirInfo
        {
            public FileButton button;
            public string Name { get; set; }
        }

        public void CancelButtonClicked() { }
    }
}
"""


def test_a_NESTED_class_members_are_not_attributed_to_the_outer_class() -> None:
    """An outer extraction that ran on into the nested class would call its members the outer
    class's own: phantom FileBrowser members that VaM puts on FileAndDirInfo. The outer members
    AFTER the nested class must be found too."""
    outer = _stub_members(_NESTED, "FileBrowser")
    assert outer == {"selectOnClick", "CancelButtonClicked"}
    assert _stub_members(_NESTED, "FileAndDirInfo") == {"button", "Name"}


def test_the_file_dialogs_nested_and_button_types_are_checked_against_vam() -> None:
    from scripts.stub_freshness import VAM_TYPES

    assert VAM_TYPES["FileAndDirInfo"] == "uFileBrowser.FileBrowser+FileAndDirInfo"
    assert VAM_TYPES["FileButton"] == "uFileBrowser.FileButton"


@pytest.mark.parametrize(
    "decl",
    [
        "public struct Cell",
        "public abstract class Base",
        "private class Hidden",
        "internal sealed class Inner",
        "protected class Prot",
        "public enum Mode",
        "class Bare",
        "public static partial class Helpers",
    ],
)
def test_EVERY_kind_of_nested_type_is_stripped_from_the_outer_class(decl: str) -> None:
    # Stripping only `public [static|sealed] class` would count the members of a nested struct, an
    # abstract or non-public class, or an enum as the outer's.
    source = f"""
namespace N
{{
    public class Outer : UnityEngine.MonoBehaviour
    {{
        public bool before;

        {decl}
        {{
            public int insideNested;
        }}

        public void After() {{ }}
    }}
}}
"""
    assert _stub_members(source, "Outer") == {"before", "After"}


def test_an_inherited_member_map_names_only_checked_types() -> None:
    # A base listed for a type the guard never checks would verify nothing.
    for type_name, base in sf.INHERITED_FROM.items():
        assert type_name in sf.VAM_TYPES
        assert base and base != type_name


# --- the stand-in in bepinex/refs/src is what the generator writes ----------------------------


#: The reference DLLs a VaM build uses (build_plugin.references), by their path under VaM.
_VAM_DLLS = (
    "VaM_Data/Managed/mscorlib.dll",
    "VaM_Data/Managed/System.dll",
    "VaM_Data/Managed/System.Core.dll",
    "VaM_Data/Managed/System.Xml.dll",
    "VaM_Data/Managed/UnityEngine.dll",
    "VaM_Data/Managed/Assembly-CSharp.dll",
    "BepInEx/core/BepInEx.dll",
    "BepInEx/core/0Harmony.dll",
    "BepInEx/core/0Harmony20.dll",
)
_ACS = "VaM_Data/Managed/Assembly-CSharp.dll"
STOCK = b"stock Assembly-CSharp"
PATCHED = b"Assembly-CSharp with a performance patch"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _StandInWorld:
    """A fake VaM whose assemblies the stand-in was recorded from, and what each build saw."""

    def __init__(self, vam: Path) -> None:
        self.vam = vam
        #: Per build against a VaM: the folder it was given and its Assembly-CSharp.dll's bytes.
        self.vam_builds: list[tuple[Path, bytes]] = []
        #: Per `gen`: the Assembly-CSharp.dll bytes in the Managed folder it read.
        self.gen_reads: list[bytes] = []

    def install(self, rel: str, data: bytes) -> Path:
        path = self.vam / rel
        path.write_bytes(data)
        return path


def _stand_in_world(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gen_text: str, compare_rc: int
) -> _StandInWorld:
    from scripts import build_plugin as bp
    from scripts import plugin_refs

    committed = tmp_path / "src"
    committed.mkdir()
    (committed / "mscorlib.cs").write_text("// corlib\n", encoding="utf-8")
    (committed / "UnityEngine.CoreModule.cs").write_text("// core\n", encoding="utf-8")
    world = _StandInWorld(tmp_path / "VaM")
    for rel in _VAM_DLLS:
        (world.vam / rel).parent.mkdir(parents=True, exist_ok=True)
        world.install(rel, STOCK if rel == _ACS else f"stock {rel}".encode())

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        if args[0] == "gen":
            # As strict as the real generator, which reads every assembly in both folders, not
            # only the one a test cares about.
            if bp.references(Path(args[3]).parents[1])[1]:
                return subprocess.CompletedProcess(list(args), 1, "", "missing assemblies")
            world.gen_reads.append((Path(args[3]) / "Assembly-CSharp.dll").read_bytes())
            out = Path(args[2])
            out.mkdir(parents=True)
            (out / "mscorlib.cs").write_text("// corlib\n", encoding="utf-8")
            (out / "UnityEngine.CoreModule.cs").write_text(gen_text, encoding="utf-8")
            return subprocess.CompletedProcess(list(args), 0, "", "")
        rc = compare_rc if args[0] == "compare" else 0
        return subprocess.CompletedProcess(list(args), rc, f"{args[0]} rc={rc}\n", "")

    def build(sources: Any, out: str, **kwargs: Any) -> int:
        if kwargs.get("vam_root") is not None:
            root = Path(kwargs["vam_root"])
            if bp.references(root)[1]:  # the real build fails on any missing reference
                return 1
            world.vam_builds.append((root, (root / _ACS).read_bytes()))
        Path(out).write_bytes(b"dll")
        return 0

    lock = tmp_path / "stand-in.json"
    bp.write_stand_in_lock(committed, lock, "9.9.9")
    assemblies = tmp_path / "vam-assemblies.json"
    assemblies.write_text(
        json.dumps({rel: _sha((world.vam / rel).read_bytes()) for rel in _VAM_DLLS}),
        encoding="utf-8",
    )
    monkeypatch.setattr(plugin_refs, "_run_tool", tool)
    monkeypatch.setattr(plugin_refs, "STAND_IN", committed)
    monkeypatch.setattr(plugin_refs, "LOCK", lock)
    monkeypatch.setattr(plugin_refs, "ASSEMBLIES", assemblies)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["csc"] if sdk == "9.9.9" else None)
    monkeypatch.setattr(bp, "build", build)
    return world


_STUB_OF_TWO = """
public class PerfMon
{
    public static float physicsTime = 1f;
    public static int phantom = 2;
}
public class MVRPlugin
{
    public string uid;
}
"""


def _member_world(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real: Callable[..., dict[str, set[str]]]
) -> None:
    from scripts import build_plugin as bp

    dll = tmp_path / "VaM" / "VaM_Data" / "Managed" / "Assembly-CSharp.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"")
    stub = tmp_path / "stub.cs"
    stub.write_text(_STUB_OF_TWO, encoding="utf-8")
    monkeypatch.setattr(sf, "STUB", str(stub))
    monkeypatch.setattr(sf, "ASSEMBLY", dll)
    monkeypatch.setattr(sf, "VAM_TYPES", {"PerfMon": "MeshVR.PerfMon", "MVRPlugin": "MVRPlugin"})
    monkeypatch.setattr(sf, "INHERITED_FROM", {"MVRPlugin": "PluginBase"})
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["csc"])
    monkeypatch.setattr(sf, "reflection_names", SimpleNamespace(members=real))


def test_a_member_vam_does_not_have_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []

    def real(dll: Path, types: list[str]) -> dict[str, set[str]]:
        asked.extend(types)
        return {"MeshVR.PerfMon": {"physicsTime"}, "MVRPlugin": set(), "PluginBase": {"uid"}}

    _member_world(monkeypatch, tmp_path, real)
    assert sf._member_main() == 1
    out = capsys.readouterr().out
    assert "PerfMon.phantom" in out and "physicsTime" not in out
    # `uid` is the real base's, which is asked for too.
    assert "MVRPlugin.uid" not in out and "PluginBase" in asked


def test_a_type_vam_does_not_have_is_drift_not_a_skip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _member_world(
        monkeypatch, tmp_path, lambda dll, types: {"MVRPlugin": {"uid"}, "PluginBase": set()}
    )
    assert sf._member_main() == 1
    assert "MeshVR.PerfMon" in capsys.readouterr().out


def test_members_that_could_not_be_read_are_never_a_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # VaM and the SDK are there, so a reader that fails is a broken check, not a skipped one.
    def broken(dll: Path, types: list[str]) -> dict[str, set[str]]:
        raise RuntimeError("the reader did not build")

    _member_world(monkeypatch, tmp_path, broken)
    monkeypatch.setattr(sf, "VAM_ROOT", tmp_path)
    monkeypatch.setattr(sf, "_stand_in_main", lambda: 0)
    assert sf.main() == 2
    out = capsys.readouterr().out
    assert "CANNOT GRADE" in out and "the reader did not build" in out and "OK" not in out


def test_the_member_check_is_skipped_without_vam(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sf, "ASSEMBLY", tmp_path / "Assembly-CSharp.dll")
    assert sf._member_main() == 0
    assert "SKIPPED" in capsys.readouterr().out


def test_a_stand_in_tool_that_cannot_run_is_never_a_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # VaM and the SDK are there, so a tool that fails is a broken check, not a skipped one.
    def broken(vam_root: Path) -> list[str]:
        raise RuntimeError("the tool did not build")

    from scripts import build_plugin as bp

    (tmp_path / "VaM_Data" / "Managed").mkdir(parents=True)
    monkeypatch.setattr(sf, "VAM_ROOT", tmp_path)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["csc"])
    monkeypatch.setattr(sf, "stand_in_fresh", broken)
    monkeypatch.setattr(sf, "_member_main", lambda: 0)
    assert sf.main() == 2
    out = capsys.readouterr().out
    assert "CANNOT GRADE" in out and "the tool did not build" in out and "OK" not in out


def test_a_stand_in_edited_since_its_record_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    from scripts import plugin_refs

    (plugin_refs.STAND_IN / "mscorlib.cs").write_text("// edited\n", encoding="utf-8")
    problems = sf.stand_in_fresh(vam.vam, {})
    assert any("mscorlib.cs" in p and "differs" in p for p in problems)


def test_the_freshness_check_builds_with_the_proven_sdk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # roslyn_csc() answers None for any SDK but the proven 9.9.9: a fresh stand-in passing here
    # means the proof was rebuilt with the SDK the lock names.
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    assert sf.stand_in_fresh(vam.vam, {}) == []


def test_a_stale_stand_in_file_is_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core, regenerated differently\n", 0)
    problems = sf.stand_in_fresh(vam.vam, {})
    assert len(problems) == 1
    assert "UnityEngine.CoreModule.cs" in problems[0] and "record" in problems[0]


def test_a_stand_in_build_that_differs_from_the_real_one_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 1)
    problems = sf.stand_in_fresh(vam.vam, {})
    assert problems and "NOT the build against VaM" in problems[0]


def test_a_fresh_stand_in_has_no_problems(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    assert sf.stand_in_fresh(vam.vam, {}) == []


# --- A patched install: grade against the stock VaM the stand-in was recorded from ---------------
#
# A community performance patch rewrites Assembly-CSharp.dll and keeps the original beside it as
# `Assembly-CSharp.dll.bak`. The release builds for stock VaM, so comparing a stock recording with
# a patched assembly would report "drift" that no re-record could fix. The record names each
# assembly's SHA-256 (bepinex/refs/vam-assemblies.json); a differing one is graded through a copy
# whose hash IS the recorded one, or not graded at all.


def test_an_unpatched_vam_is_graded_as_it_is_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    assert sf.stand_in_fresh(world.vam, {}) == []
    assert world.vam_builds == [(world.vam, STOCK)]
    assert world.gen_reads == [STOCK]


def test_a_patched_vam_is_graded_against_the_stock_copy_beside_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    world.install(_ACS, PATCHED)
    world.install(_ACS + ".bak2", b"an older patch")
    world.install(_ACS + ".bak", STOCK)
    before = sorted(p.relative_to(world.vam) for p in world.vam.rglob("*"))

    assert sf.stand_in_fresh(world.vam, {}) == []
    # Both the build against VaM and the generator read the stock assembly, never the patched one.
    [(root, built_from)] = world.vam_builds
    assert built_from == STOCK and root != world.vam
    assert world.gen_reads == [STOCK]
    out = capsys.readouterr().out
    assert "Assembly-CSharp.dll.bak" in out and "patched" in out
    # A backup of an OLD stock VaM looks the same after a real VaM update, so say so.
    assert "re-record" in out and "updated" in out
    # The install is left exactly as it was found.
    assert (world.vam / _ACS).read_bytes() == PATCHED
    assert sorted(p.relative_to(world.vam) for p in world.vam.rglob("*")) == before


def test_a_stock_folder_supplies_the_stock_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    world.install(_ACS, PATCHED)
    stock = tmp_path / "stock"
    stock.mkdir()
    (stock / "Assembly-CSharp.dll").write_bytes(STOCK)
    assert sf.stand_in_fresh(world.vam, {"VAM_MCP_STOCK_DIR": str(stock)}) == []
    assert [b for _, b in world.vam_builds] == [STOCK]
    assert world.gen_reads == [STOCK]


def test_a_copy_that_is_not_the_recorded_assembly_is_never_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Poisoned: a backup AND a stock folder exist, but neither holds the recorded assembly.
    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    world.install(_ACS, PATCHED)
    world.install(_ACS + ".bak", b"an older patch")
    stock = tmp_path / "stock"
    stock.mkdir()
    (stock / "Assembly-CSharp.dll").write_bytes(b"VaM 1.23, say")
    with pytest.raises(sf.CannotGrade) as caught:
        sf.stand_in_fresh(world.vam, {"VAM_MCP_STOCK_DIR": str(stock)})
    message = str(caught.value)
    assert "VaM_Data/Managed/Assembly-CSharp.dll" in message
    assert _sha(PATCHED)[:12] in message and _sha(STOCK)[:12] in message
    assert "VAM_MCP_STOCK_DIR" in message and "record" in message
    # Nothing was built or generated from an assembly the record does not name.
    assert world.vam_builds == [] and world.gen_reads == []


def test_an_assembly_the_record_does_not_name_cannot_be_graded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    world.install("VaM_Data/Managed/UnityEngine.NewModule.dll", b"new in a VaM update")
    with pytest.raises(sf.CannotGrade, match="UnityEngine.NewModule.dll"):
        sf.stand_in_fresh(world.vam, {})
    assert world.vam_builds == []


def test_a_missing_assembly_record_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import plugin_refs

    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    plugin_refs.ASSEMBLIES.unlink()
    problems = sf.stand_in_fresh(world.vam, {})
    assert any("vam-assemblies.json" in p and "record" in p for p in problems)


@pytest.mark.parametrize(
    "key",
    [
        "ABSOLUTE",
        "VaM_Data/Managed/../../Assembly-CSharp.dll",
        "VaM_Data/Managed/sub/Assembly-CSharp.dll",
        "Elsewhere/Assembly-CSharp.dll",
        "VaM_Data\\Managed\\Assembly-CSharp.dll",
    ],
)
def test_a_record_naming_a_file_outside_the_reference_folders_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    # Poisoned: the extra key's recorded hash is the stock one, and a stock backup sits beside the
    # installed file. Unchecked, an absolute key would make the scratch copy write the backup over
    # the INSTALLED DLL (on Windows `dest / "C:/..."` is that absolute path).
    from scripts import plugin_refs

    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    world.install(_ACS, PATCHED)
    world.install(_ACS + ".bak", STOCK)
    if key == "ABSOLUTE":
        key = (world.vam / _ACS).as_posix()
    recorded = json.loads(plugin_refs.ASSEMBLIES.read_text(encoding="utf-8"))
    recorded[key] = _sha(STOCK)
    plugin_refs.ASSEMBLIES.write_text(json.dumps(recorded), encoding="utf-8")
    problems = sf.stand_in_fresh(world.vam, {})
    assert any("vam-assemblies.json" in p for p in problems)
    assert (world.vam / _ACS).read_bytes() == PATCHED


@pytest.mark.parametrize("record", ["[]", '{"VaM_Data/Managed/mscorlib.dll": 1}', "not json"])
def test_a_record_of_the_wrong_shape_is_unreadable_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, record: str
) -> None:
    from scripts import plugin_refs

    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    plugin_refs.ASSEMBLIES.write_text(record, encoding="utf-8")
    problems = sf.stand_in_fresh(world.vam, {})
    assert any("vam-assemblies.json" in p for p in problems)


def test_drift_found_before_grading_is_still_drift(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # An edited stand-in needs no VaM to see. Not grading the rest must not hide it.
    from scripts import plugin_refs

    world = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    (plugin_refs.STAND_IN / "mscorlib.cs").write_text("// edited\n", encoding="utf-8")
    world.install(_ACS, PATCHED)
    problems = sf.stand_in_fresh(world.vam, {})
    assert any("mscorlib.cs" in p and "differs" in p for p in problems)
    assert any("Assembly-CSharp.dll" in p and "cannot be graded" in p for p in problems)


def _gate_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, members: int) -> None:
    from scripts import build_plugin as bp

    managed = tmp_path / "VaM" / "VaM_Data" / "Managed"
    managed.mkdir(parents=True)
    monkeypatch.setattr(sf, "VAM_ROOT", tmp_path / "VaM")
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["csc"])
    monkeypatch.setattr(sf, "_member_main", lambda: members)

    def cannot(vam_root: Path, environ: Any = None) -> list[str]:
        raise sf.CannotGrade("VaM_Data/Managed/Assembly-CSharp.dll is not the recorded one")

    monkeypatch.setattr(sf, "stand_in_fresh", cannot)


def test_cannot_grade_exits_2_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A cannot-grade is neither a pass (0) nor drift (1), and the printed text agrees.
    _gate_world(monkeypatch, tmp_path, members=0)
    assert sf.main() == 2
    out = capsys.readouterr().out
    assert "CANNOT GRADE" in out and "Assembly-CSharp.dll" in out
    assert "FAILED" not in out and "OK" not in out


def test_a_member_failure_outranks_cannot_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _gate_world(monkeypatch, tmp_path, members=1)
    assert sf.main() == 1


@pytest.mark.parametrize(("installs", "exit_code"), [(0, 0), (2, 2)], ids=["none", "two"])
def test_no_single_vam_is_skipped_only_when_there_is_none(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    installs: int,
    exit_code: int,
) -> None:
    found = tuple(tmp_path / f"VaM{i}" for i in range(installs))
    monkeypatch.setattr(sf, "VAM_ROOT", None)
    monkeypatch.setattr(sf, "ASSEMBLY", None)
    monkeypatch.setattr(sf, "installed_vams", lambda: found, raising=False)
    assert sf.main() == exit_code
    out = capsys.readouterr().out
    assert ("SKIPPED" in out) is (installs == 0)
    assert ("CANNOT GRADE" in out) is (installs != 0)
