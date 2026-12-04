"""P1-12 tier (b): the stub-freshness parser -- a stub may not declare phantom VaM members."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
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


def test_an_unknown_type_yields_no_members() -> None:
    assert _stub_members(_SAMPLE, "NoSuchType") == set()


def test_the_shipped_stub_declares_the_vam_types_the_plugin_uses() -> None:
    with open(STUB, encoding="utf-8") as f:
        source = f.read()
    assert "GetAtomByUid" in _stub_members(source, "SuperController")
    assert "GetStorableIDs" in _stub_members(source, "Atom")
    assert "GetAllParamAndActionNames" in _stub_members(source, "JSONStorable")


def test_members_are_extracted_from_NAMESPACED_and_STATIC_stub_types() -> None:
    """P3-03 added types the original extractor silently skipped.

    ``FileManager``/``VarPackage`` live inside ``namespace MVR.FileManagement`` (so they are
    INDENTED, not at column 0) and ``FileManager`` is ``public static class``. The original pattern
    required a column-0 ``public class``, so it matched neither -- and because the gate then merely
    skipped a type it could not extract, adding them changed nothing and reported success. This
    pins the extractor for exactly those two shapes.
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
    # The gate used to fail OPEN here: an extractor regression printed a NOTE and stayed green,
    # so a whole type could stop being checked without anyone noticing.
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
    """G-023: the outer extraction ran on into the nested class and called its members the outer
    class's own -- three phantom FileBrowser members that VaM puts on FileAndDirInfo. Worse, the
    reverse also held: the outer members AFTER the nested class were still found only by luck."""
    outer = _stub_members(_NESTED, "FileBrowser")
    assert outer == {"selectOnClick", "CancelButtonClicked"}
    assert _stub_members(_NESTED, "FileAndDirInfo") == {"button", "Name"}


def test_nested_and_new_file_dialog_types_are_checked_against_vam() -> None:
    from scripts.stub_freshness import VAM_TYPES

    assert VAM_TYPES["FileAndDirInfo"] == "uFileBrowser.FileBrowser/FileAndDirInfo"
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
    # G-023 review #11: only `public [static|sealed] class` was stripped, so a nested struct, an
    # abstract or non-public class, or an enum still had its members counted as the outer's.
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


# --- D-081: the stand-in in bepinex/refs/src is what the generator writes today ---------------


def _stand_in_world(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gen_text: str, compare_rc: int
) -> Path:
    from scripts import build_plugin as bp
    from scripts import plugin_refs

    committed = tmp_path / "src"
    committed.mkdir()
    (committed / "mscorlib.cs").write_text("// corlib\n", encoding="utf-8")
    (committed / "UnityEngine.CoreModule.cs").write_text("// core\n", encoding="utf-8")

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        if args[0] == "gen":
            out = Path(args[2])
            out.mkdir(parents=True)
            (out / "mscorlib.cs").write_text("// corlib\n", encoding="utf-8")
            (out / "UnityEngine.CoreModule.cs").write_text(gen_text, encoding="utf-8")
            return subprocess.CompletedProcess(list(args), 0, "", "")
        rc = compare_rc if args[0] == "compare" else 0
        return subprocess.CompletedProcess(list(args), rc, f"{args[0]} rc={rc}\n", "")

    def build(sources: Any, out: str, **kwargs: Any) -> int:
        Path(out).write_bytes(b"dll")
        return 0

    lock = tmp_path / "stand-in.json"
    bp.write_stand_in_lock(committed, lock, "9.9.9")
    monkeypatch.setattr(plugin_refs, "_run_tool", tool)
    monkeypatch.setattr(plugin_refs, "STAND_IN", committed)
    monkeypatch.setattr(plugin_refs, "LOCK", lock)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["csc"] if sdk == "9.9.9" else None)
    monkeypatch.setattr(bp, "build", build)
    return tmp_path / "VaM"


def _probe_at(root: Path) -> Path:
    probe = root / "vam-scene-builder" / "scripts" / "probe_api.ps1"
    probe.parent.mkdir(parents=True)
    probe.write_text("# probe\n", encoding="utf-8")
    return probe


def test_the_probe_is_found_from_a_worktree_too(tmp_path: Path) -> None:
    # Pre-existing: PROBE was <repo>/../vam-scene-builder, so in <repo>/.claude/worktrees/<name>
    # the member check always printed SKIPPED. The nearest enclosing folder that has it wins.
    probe = _probe_at(tmp_path / "workspace")
    worktree = tmp_path / "workspace" / "vam-mcp" / ".claude" / "worktrees" / "w"
    worktree.mkdir(parents=True)
    assert sf.find_probe(worktree, {}) == str(probe)
    assert sf.find_probe(tmp_path / "workspace" / "vam-mcp", {}) == str(probe)


def test_the_probe_path_can_be_given(tmp_path: Path) -> None:
    probe = _probe_at(tmp_path / "elsewhere")
    env = {"VAM_MCP_PROBE_API": str(probe)}
    assert sf.find_probe(tmp_path / "repo", env) == str(probe)
    # A given path that does not exist is not silently replaced by a search.
    assert sf.find_probe(tmp_path / "repo", {"VAM_MCP_PROBE_API": str(tmp_path / "no.ps1")}) is None


def test_no_probe_anywhere_is_none(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    assert sf.find_probe(tmp_path / "repo", {}) is None


def test_a_stand_in_edited_since_its_record_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    from scripts import plugin_refs

    (plugin_refs.STAND_IN / "mscorlib.cs").write_text("// edited\n", encoding="utf-8")
    problems = sf.stand_in_fresh(vam)
    assert any("mscorlib.cs" in p and "differs" in p for p in problems)


def test_the_freshness_check_builds_with_the_proven_sdk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # roslyn_csc() answers None for any SDK but the proven 9.9.9: a fresh stand-in passing here
    # means the proof was rebuilt with the SDK the lock names.
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    assert sf.stand_in_fresh(vam) == []


def test_a_stale_stand_in_file_is_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core, regenerated differently\n", 0)
    problems = sf.stand_in_fresh(vam)
    assert len(problems) == 1
    assert "UnityEngine.CoreModule.cs" in problems[0] and "record" in problems[0]


def test_a_stand_in_build_that_differs_from_the_real_one_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 1)
    problems = sf.stand_in_fresh(vam)
    assert problems and "NOT the build against VaM" in problems[0]


def test_a_fresh_stand_in_has_no_problems(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vam = _stand_in_world(monkeypatch, tmp_path, "// core\n", 0)
    assert sf.stand_in_fresh(vam) == []
