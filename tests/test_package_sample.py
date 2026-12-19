# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""scripts/package_sample.py: the "MCP Tools Sample" .var."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from scripts import package_sample as ps

PLUGIN = "Custom/Scripts/Holomancer/MCPToolsSample/"
#: The first number the real source may build: one above its committed RELEASED.
NEXT = ps.released(ps.SOURCE) + 1


def _names(var: Path) -> list[str]:
    with zipfile.ZipFile(var) as z:
        return sorted(z.namelist())


def test_the_var_holds_exactly_meta_and_the_plugin_folder(tmp_path: Path) -> None:
    var = ps.build(ps.SOURCE, tmp_path, number=NEXT)
    assert var.name == f"Holomancer.MCPToolsSample.{NEXT}.var"
    assert _names(var) == [
        PLUGIN + "MCPToolsSample.cs",
        PLUGIN + "MCPToolsSample.cslist",
        PLUGIN + "VamMcpTools.cs",
        "meta.json",
    ]


def test_the_test_only_fixture_and_the_golden_manifest_are_never_packaged(tmp_path: Path) -> None:
    names = _names(ps.build(ps.SOURCE, tmp_path, number=NEXT))
    assert not any("fixture" in n.lower() or n.endswith("manifest.json") for n in names)


def test_the_same_sources_give_a_byte_identical_var(tmp_path: Path) -> None:
    a = ps.build(ps.SOURCE, tmp_path / "a", number=NEXT).read_bytes()
    b = ps.build(ps.SOURCE, tmp_path / "b", number=NEXT).read_bytes()
    assert a == b


def test_auto_numbering_takes_the_next_number_in_the_output_folder(tmp_path: Path) -> None:
    # A build beside an earlier one takes the next number: one number must name one content.
    (tmp_path / f"Holomancer.MCPToolsSample.{NEXT + 3}.var").write_bytes(b"x")
    (tmp_path / f"Holomancer.MCPToolsSample.{NEXT + 1}.var").write_bytes(b"x")
    assert ps.build(ps.SOURCE, tmp_path).name == f"Holomancer.MCPToolsSample.{NEXT + 4}.var"


def _copy(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    shutil.copytree(ps.SOURCE, src)
    return src


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda p: (p / PLUGIN / "Extra.cs").write_text("// x\n", encoding="utf-8"), "Extra.cs"),
        (lambda p: (p / PLUGIN / "MCPToolsSample.cs").unlink(), "MCPToolsSample.cs"),
        (lambda p: (p / PLUGIN / "notes.txt").write_text("x", encoding="utf-8"), "notes.txt"),
        (
            lambda p: (p / PLUGIN / "MCPToolsSample.cs").write_text(
                "class A { void F(System.Collections.Generic.Dictionary<int,int> d) "
                "{ foreach (var k in d.Keys) {} } }\n",
                encoding="utf-8",
            ),
            ".Keys",
        ),
        (
            lambda p: (p / "meta.json").write_text(
                json.dumps({"creatorName": "Someone", "packageName": "MCPToolsSample"}),
                encoding="utf-8",
            ),
            "creatorName",
        ),
    ],
    ids=["cs-not-in-cslist", "cslist-names-missing", "stray-file", "mono-landmine", "meta"],
)
def test_a_broken_package_is_refused_with_the_reason(
    tmp_path: Path, change: object, said: str
) -> None:
    src = _copy(tmp_path)
    change(src)  # type: ignore[operator]
    with pytest.raises(ps.PackageError, match=said.replace(".", r"\.")):
        ps.build(src, tmp_path / "out", number=1)
    assert not (tmp_path / "out" / "Holomancer.MCPToolsSample.1.var").exists()


def test_verify_rechecks_a_built_var(tmp_path: Path) -> None:
    var = ps.build(ps.SOURCE, tmp_path, number=NEXT)
    assert ps.verify(var) == []


def test_every_entry_carries_the_fixed_timestamp(tmp_path: Path) -> None:
    # Two builds a second apart can be byte-identical by luck, so the byte-identical test above
    # could let an unfixed clock through. Each entry's own time is pinned here.
    with zipfile.ZipFile(ps.build(ps.SOURCE, tmp_path, number=NEXT)) as z:
        assert {info.date_time for info in z.infolist()} == {ps.ZIP_TIME}


# --- release numbers, and a file that is not a package -------------------------------------------
def test_a_number_at_or_below_the_last_release_is_refused(tmp_path: Path) -> None:
    # dist/ is gitignored, so on a fresh clone auto-numbering alone would rebuild an already
    # released number with different code -- and one released number must name one content.
    src = _copy(tmp_path)
    (src / "RELEASED").write_text("4\n", encoding="utf-8")
    with pytest.raises(ps.PackageError, match="released"):
        ps.build(src, tmp_path / "out", number=4)
    assert ps.build(src, tmp_path / "out").name == "Holomancer.MCPToolsSample.5.var"


def test_an_existing_var_is_never_overwritten(tmp_path: Path) -> None:
    ps.build(ps.SOURCE, tmp_path, number=NEXT)
    with pytest.raises(ps.PackageError, match="exists"):
        ps.build(ps.SOURCE, tmp_path, number=NEXT)


def test_the_repo_records_a_last_released_number() -> None:
    assert int((ps.SOURCE / "RELEASED").read_text(encoding="utf-8").strip()) >= 0


def test_verify_reports_a_file_that_is_not_a_package(tmp_path: Path) -> None:
    junk = tmp_path / "Holomancer.MCPToolsSample.1.var"
    junk.write_bytes(b"not a zip")
    problems = ps.verify(junk)
    assert problems and "zip" in problems[0].lower()


# --- constructs banned for VaM's script compiler -------------------------------------------------
@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("namespace N { public class A { public enum Mode { X } } }\n", "enum"),
        ("namespace N { public class A { public int N { get; set; } } }\n", "auto-property"),
    ],
    ids=["enum", "auto-property"],
)
def test_a_construct_banned_for_vams_compiler_is_refused(
    tmp_path: Path, code: str, said: str
) -> None:
    # csc compiles both. An enum crashes VaM's script compiler; an auto-property was never tested
    # alone, so it is banned with enums. The packaging check applies source_lint's MVRScript rules,
    # so no such .var is built.
    src = _copy(tmp_path)
    (src / PLUGIN / "MCPToolsSample.cs").write_text(code, encoding="utf-8")
    with pytest.raises(ps.PackageError, match=said):
        ps.build(src, tmp_path / "out", number=9)
