# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Every reflective name the bridge uses must still EXIST in the real assemblies.

The bridge reaches a few private VaM members (and VPB's, a usually-absent third-party assembly)
by name -- source_lint's REFLECTION_ALLOWLIST. A VaM or VPB update that renames one breaks a
feature silently at runtime: GetField returns null. `scripts/reflection_names.py --vam-root`
reads the assemblies' METADATA (never loads them) and names any target that is gone.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scripts import reflection_names as rn
from scripts import source_lint


def test_every_allowlisted_name_has_a_target_and_nothing_else_does() -> None:
    assert set(rn.TARGETS) == set(source_lint.REFLECTION_ALLOWLIST)


def test_each_target_names_an_assembly_a_type_and_a_kind() -> None:
    for key, target in rn.TARGETS.items():
        assert target.assembly in rn.ASSEMBLIES, key
        assert target.kind in ("field", "publicfield", "method", "type"), key
        if target.kind == "type":
            assert target.type == key[1], key  # a type lookup names the type itself
        else:
            assert target.type, key
            assert "." in target.type or target.type.isidentifier(), key


def test_a_method_looked_up_by_SIGNATURE_is_checked_by_signature() -> None:
    # GetMethod with an exact Type[] returns null if the parameters change, even when the name
    # survives -- so the gate must compare the parameters too.
    q = rn.queries()
    assert "method|MVR.FileManagement.FileManager|RegisterPackage|String" in q["Assembly-CSharp"]
    assert (
        "method|VPB.VamOnDemandLoader|TryRegisterPackageOnDemand|String~Boolean~Boolean;String~Boolean"
        in q["VPB"]
    )
    # Looked up by NAME alone (GetMethod(name, flags) throws on overloads): exactly one overload.
    assert "method|SuperController|ProcessSelectDoSelect|" in q["Assembly-CSharp"]


def test_a_field_read_with_DEFAULT_flags_must_be_public() -> None:
    # The bridge reads this one with GetField("name"), no flags, which finds PUBLIC members only.
    assert "publicfield|VPB.Gallery+Category|name|" in rn.queries()["VPB"]


def test_a_tool_that_cannot_run_is_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A machine without dotnet gets a message and exit code 2, not a traceback.
    dll = tmp_path / rn.ASSEMBLIES["Assembly-CSharp"]
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"")

    def no_dotnet(*_a: object, **_k: object) -> object:
        raise FileNotFoundError("dotnet")

    monkeypatch.setattr("subprocess.run", no_dotnet)
    monkeypatch.setattr(rn, "_TOOL_DLL", None)
    with pytest.raises(RuntimeError, match="dotnet"):
        rn.check(tmp_path)
    assert rn.main(["--vam-root", str(tmp_path)]) == 2


def test_queries_group_targets_by_assembly() -> None:
    q = rn.queries()
    assert set(q) <= set(rn.ASSEMBLIES)
    assert sum(len(v) for v in q.values()) == len(rn.TARGETS)
    assert "field|SuperController|errorLog|" in q["Assembly-CSharp"]


def test_the_report_names_what_is_missing_and_where_it_is_used() -> None:
    missing = {"Assembly-CSharp": ["field|SuperController|errorLog|"]}
    text = rn.report(missing)
    assert "errorLog" in text and "bepinex/LogOps.cs" in text


def test_a_missing_optional_assembly_is_skipped_not_failed(tmp_path: Path) -> None:
    # VPB is third-party and usually absent: no VPB.dll means its targets are not checked.
    paths = rn.assembly_paths(tmp_path)
    assert paths.get("VPB") is None


def test_a_missing_REQUIRED_assembly_counts_every_target_missing(tmp_path: Path) -> None:
    missing = rn.check(tmp_path)  # no VaM here at all; VPB is optional and skipped
    assert set(missing) == {"Assembly-CSharp"}
    assert missing["Assembly-CSharp"] == rn.queries()["Assembly-CSharp"]


def test_what_the_reader_reports_missing_reaches_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dll = tmp_path / rn.ASSEMBLIES["Assembly-CSharp"]
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"")
    gone = "field|SuperController|errorLog|"
    monkeypatch.setattr(rn, "_run_tool", lambda d, lines: [gone] if gone in lines else [])
    assert rn.check(tmp_path) == {"Assembly-CSharp": [gone]}


VAM = Path("C:/Games/VaMX")
_NO_LOCAL_VAM = not (VAM / "VaM_Data" / "Managed" / "Assembly-CSharp.dll").is_file() or (
    shutil.which("dotnet") is None
)


@pytest.mark.skipif(_NO_LOCAL_VAM, reason="needs a local VaM install and the .NET SDK")
def test_the_reader_REPORTS_a_name_that_does_not_exist() -> None:
    # Validate the instrument: a reader that called everything present would pass the check below.
    dll = VAM / rn.ASSEMBLIES["Assembly-CSharp"]
    bogus = [
        "field|SuperController|noSuchFieldEver|",
        "method|SuperController|NoSuchMethodEver|",
        "type|NoSuchTypeEver|x|",
        # A REAL name on the wrong type, or of the wrong kind, is missing too.
        "field|SuperController|cachedFiles|",
        "method|SuperController|errorLog|",
        "type|SuperController+NoSuchNestedEver|x|",
        # ...and so is a real method with the wrong parameters, or a private field read as public.
        "method|MVR.FileManagement.FileManager|RegisterPackage|Int32",
        # A NAME-ONLY lookup of an overloaded method throws AmbiguousMatchException in the bridge:
        # SelectController has two overloads, so by name alone it is not there.
        "method|SuperController|SelectController|",
        "publicfield|SuperController|errorLog|",
    ]
    present = "field|SuperController|errorLog|"
    assert rn._run_tool(dll, [*bogus, present]) == bogus


@pytest.mark.skipif(shutil.which("dotnet") is None, reason="needs the .NET SDK")
def test_the_public_members_of_a_type_are_read() -> None:
    # Read from the reader's own DLL, so this needs no VaM.
    own = rn._tool()
    found = rn.members(own, ["Program+Names", "NoSuchTypeEver"])
    assert set(found) == {"Program+Names"}  # a type that is not there is left out, not empty
    assert "GetSZArrayType" in found["Program+Names"]
    assert not {"md", ".ctor"} & found["Program+Names"]


@pytest.mark.skipif(
    _NO_LOCAL_VAM, reason="needs a local VaM install and the .NET SDK (like build_plugin)"
)
def test_every_target_exists_in_the_installed_assemblies() -> None:
    missing = rn.check(VAM)
    assert missing == {}, rn.report(missing)
