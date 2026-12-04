# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-081: the Cecil tool (scripts/plugin_refs_tool) on a tiny library + app pair.

The fixtures stand in for VaM: tests/fixtures/plugin_refs/corlib.cs is a hand-written "mscorlib",
lib.cs the "real" assembly, app.cs the "plugin". Every one is compiled with the build's own Roslyn
(build_plugin.roslyn_csc), so these run on any machine with a .NET SDK, a hosted runner included.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import build_plugin as bp
from scripts import plugin_refs

FIXTURES = Path(__file__).parent / "fixtures" / "plugin_refs"
CSC = bp.roslyn_csc()

pytestmark = pytest.mark.skipif(CSC is None, reason="needs the .NET SDK (dotnet)")

_LIB_FLAGS = [
    "-nologo", "-nostdlib+", "-noconfig", "-target:library", "-deterministic+",
    "-langversion:5", "-debug-",
]  # fmt: skip


def _csc(args: list[str]) -> None:
    assert CSC is not None
    done = subprocess.run([*CSC, *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout[-2000:]


def _tool(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["dotnet", str(plugin_refs.tool()), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )  # fmt: skip


def _real(tmp: Path, lib_source: str | None = None) -> Path:
    """Build corlib -> Lib -> App the way the "real" build does; returns the folder."""
    tmp.mkdir(parents=True, exist_ok=True)
    corlib = tmp / "mscorlib.dll"
    _csc([*_LIB_FLAGS, "-runtimemetadataversion:v2.0.50727", "-out:" + str(corlib),
          str(FIXTURES / "corlib.cs")])  # fmt: skip
    lib_cs = FIXTURES / "lib.cs"
    if lib_source is not None:
        lib_cs = tmp / "lib.cs"
        lib_cs.write_text(lib_source, encoding="utf-8")
    _csc([*_LIB_FLAGS, "-reference:" + str(corlib), "-out:" + str(tmp / "Lib.dll"), str(lib_cs)])
    _app(tmp / "App.dll", [str(corlib), str(tmp / "Lib.dll")])
    return tmp


def _app(out: Path, refs: list[str]) -> None:
    _csc([*bp._flags(True, str(out)), *("-reference:" + r for r in refs), str(FIXTURES / "app.cs")])


def test_manifest_qualifies_every_reference_by_assembly(tmp_path: Path) -> None:
    real = _real(tmp_path / "real")
    done = _tool("manifest", str(real / "App.dll"))
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert any(line.startswith("assemblyref Lib version=1.2.3.4 token=null ") for line in lines)
    assert any(line.startswith("assemblyref mscorlib version=0.0.0.0 ") for line in lines)
    # The overload the app's call chose, qualified by the assembly that declares it.
    assert any(
        line.startswith("memberref method ")
        and "[Lib]Lib.Thing::Pick(valuetype [mscorlib]System.Int32)" in line
        for line in lines
    ), lines
    assert "typeref [Lib]Lib.Thing" in lines
    assert "typeref [mscorlib]System.Object" in lines


def test_check_matches_its_own_manifest_and_names_a_missing_line(tmp_path: Path) -> None:
    real = _real(tmp_path / "real")
    dll = real / "App.dll"
    manifest = tmp_path / "references.txt"
    manifest.write_text(_tool("manifest", str(dll)).stdout, encoding="utf-8")

    same = _tool("check", str(dll), str(manifest))
    assert same.returncode == 0, same.stdout
    assert "MATCH" in same.stdout

    lines = manifest.read_text(encoding="utf-8").splitlines()
    dropped = next(line for line in lines if "::Pick(valuetype [mscorlib]System.Int32)" in line)
    manifest.write_text("\n".join(x for x in lines if x != dropped) + "\n", encoding="utf-8")
    differ = _tool("check", str(dll), str(manifest))
    assert differ.returncode == 1, differ.stdout
    assert "only in dll: " + dropped in differ.stdout


def test_compare_finds_a_different_constant_with_equal_references(tmp_path: Path) -> None:
    a = _real(tmp_path / "a")
    v2 = (FIXTURES / "lib.cs").read_text(encoding="utf-8").replace("Limit = 7", "Limit = 8")
    b = _real(tmp_path / "b", v2)
    done = _tool("compare", str(a / "App.dll"), str(b / "App.dll"))
    assert done.returncode == 1, done.stdout
    assert "references: EQUAL" in done.stdout
    assert "disassembly: DIFFERENT" in done.stdout


def test_generated_stand_in_rebuilds_the_app_byte_identically(tmp_path: Path) -> None:
    real = _real(tmp_path / "real")
    src = tmp_path / "src"
    gen = _tool("gen", str(real / "App.dll"), str(src), str(real))
    assert gen.returncode == 0, gen.stdout + gen.stderr
    assert sorted(p.name for p in src.glob("*.cs")) == ["Lib.cs", "mscorlib.cs"]

    assert CSC is not None
    refs = bp.build_stand_ins(CSC, src, tmp_path / "refs", subprocess.run)
    stub = tmp_path / "stub" / "App.dll"
    stub.parent.mkdir()
    _app(stub, refs)
    done = _tool("compare", str(real / "App.dll"), str(stub))
    assert done.returncode == 0, done.stdout
    assert "bytes: IDENTICAL" in done.stdout, done.stdout
