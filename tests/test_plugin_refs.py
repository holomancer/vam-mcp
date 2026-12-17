# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-081: the manifest of what VamMcpBridge.dll references is recorded from the build against VaM
and nothing else, and the build against the committed stand-in makes exactly those references.

The last test is the one a hosted runner relies on: it needs only a .NET SDK, no VaM.
"""

from __future__ import annotations

import glob
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import build_plugin as bp
from scripts import plugin_refs


class _FakeTool:
    """Stands in for `dotnet PluginRefs.dll ...`: records each call, answers from a table."""

    def __init__(self, compare_rc: int) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.compare_rc = compare_rc

    def __call__(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if args[0] == "gen":
            out = Path(args[2])
            out.mkdir(parents=True, exist_ok=True)
            (out / "mscorlib.cs").write_text("// regenerated\n", encoding="utf-8")
            return subprocess.CompletedProcess(list(args), 0, "wrote mscorlib.cs", "")
        if args[0] == "compare":
            verdict = "bytes: IDENTICAL" if self.compare_rc == 0 else "bytes: DIFFERENT"
            return subprocess.CompletedProcess(list(args), self.compare_rc, verdict, "")
        if args[0] == "manifest":
            return subprocess.CompletedProcess(list(args), 0, f"manifest of {args[1]}\n", "")
        raise AssertionError(f"unexpected tool call {args}")


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, compare_rc: int) -> _FakeTool:
    tool = _FakeTool(compare_rc)
    stand_in = tmp_path / "refs" / "src"
    stand_in.mkdir(parents=True)
    (stand_in / "mscorlib.cs").write_text("// committed\n", encoding="utf-8")
    (stand_in / "Gone.cs").write_text("// no longer referenced\n", encoding="utf-8")
    monkeypatch.setattr(plugin_refs, "_run_tool", tool)
    monkeypatch.setattr(plugin_refs, "STAND_IN", stand_in)
    monkeypatch.setattr(plugin_refs, "MANIFEST", tmp_path / "refs" / "references.txt")
    monkeypatch.setattr(plugin_refs, "LOCK", tmp_path / "refs" / "stand-in.json")
    monkeypatch.setattr(plugin_refs, "ASSEMBLIES", tmp_path / "refs" / "vam-assemblies.json")
    monkeypatch.delenv("VAM_MCP_STOCK_DIR", raising=False)
    csc = ["dotnet", str(tmp_path / "sdk" / "9.9.9" / "Roslyn" / "bincore" / "csc.dll")]
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)

    def build(sources: Any, out: str, **kwargs: Any) -> int:
        kind = "stand-in" if kwargs.get("stand_in") is not None else "vam"
        Path(out).write_text(kind, encoding="utf-8")
        tool.calls.append(("build", kind, out, str(kwargs.get("stand_in") or kwargs["vam_root"])))
        return 0

    monkeypatch.setattr(bp, "build", build)
    return tool


def test_record_refuses_when_the_two_builds_differ(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup(monkeypatch, tmp_path, compare_rc=1)
    assert plugin_refs.record(tmp_path / "VaM", None) == 1
    assert not plugin_refs.MANIFEST.exists()
    # Nothing committed changes when the proof fails.
    assert (plugin_refs.STAND_IN / "mscorlib.cs").read_text(encoding="utf-8") == "// committed\n"
    assert (plugin_refs.STAND_IN / "Gone.cs").exists()
    assert "NOT" in capsys.readouterr().out


def test_record_writes_the_manifest_from_the_REAL_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool = _setup(monkeypatch, tmp_path, compare_rc=0)
    vam = tmp_path / "VaM"
    assert plugin_refs.record(vam, None) == 0
    builds = [c for c in tool.calls if c[0] == "build"]
    real = next(c[2] for c in builds if c[1] == "vam")
    assert next(c[3] for c in builds if c[1] == "vam") == str(vam)
    # gen and the manifest both read the build against VaM; the stand-in build is only compared.
    assert next(c for c in tool.calls if c[0] == "gen")[1] == real
    assert next(c for c in tool.calls if c[0] == "manifest") == ("manifest", real)
    assert plugin_refs.MANIFEST.read_text(encoding="utf-8") == f"manifest of {real}\n"
    # The stand-in folder is replaced by what gen wrote: a stale file does not linger.
    assert sorted(p.name for p in plugin_refs.STAND_IN.glob("*.cs")) == ["mscorlib.cs"]
    assert (plugin_refs.STAND_IN / "mscorlib.cs").read_text(encoding="utf-8") == "// regenerated\n"
    # Review I1/I2: the SDK the proof used and the hash of every stand-in source it wrote.
    lock = json.loads(plugin_refs.LOCK.read_text(encoding="utf-8"))
    digest = hashlib.sha256((plugin_refs.STAND_IN / "mscorlib.cs").read_bytes()).hexdigest()
    assert lock == {"sdk": "9.9.9", "sources": {"mscorlib.cs": digest}}


def test_a_failed_stand_in_build_during_record_says_so_on_stderr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup(monkeypatch, tmp_path, compare_rc=0)
    real_build = bp.build

    def build(sources: Any, out: str, **kwargs: Any) -> int:
        return 1 if kwargs.get("stand_in") is not None else real_build(sources, out, **kwargs)

    monkeypatch.setattr(bp, "build", build)
    assert plugin_refs.record(tmp_path / "VaM", None) == 1
    assert "the build against the new stand-in failed" in capsys.readouterr().err


#: What a stand-in body may hold: nothing, `throw null;`, or an interface/abstract accessor list.
_ALLOWED_BODIES = {"", "throw null;", "get;", "set;", "get; set;", "add; remove;"}


def test_every_stand_in_body_is_throw_null_or_empty_as_its_header_says() -> None:
    # The EULA line: declarations only. Each innermost one-line `{ ... }` is checked, and the
    # header says exactly what it holds (review minor: it claimed `throw null` for every body).
    for path in sorted(plugin_refs.STAND_IN.glob("*.cs")):
        text = path.read_text(encoding="utf-8")
        assert "every body is `throw null` or empty" in text, path.name
        for line in text.splitlines():
            for inner in re.findall(r"\{([^{}\n]*)\}", line):
                assert inner.strip() in _ALLOWED_BODIES, f"{path.name}: {line.strip()}"


def test_a_failed_record_writes_no_stand_in_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup(monkeypatch, tmp_path, compare_rc=1)
    assert plugin_refs.record(tmp_path / "VaM", None) == 1
    assert not plugin_refs.LOCK.exists()
    assert not plugin_refs.ASSEMBLIES.exists()


def _fake_vam(root: Path, acs: bytes) -> dict[str, bytes]:
    files = {
        f"VaM_Data/Managed/{n}": f"stock {n}".encode()
        for n in ("mscorlib.dll", "System.dll", "System.Core.dll", "System.Xml.dll")
    }
    files["VaM_Data/Managed/UnityEngine.dll"] = b"stock UnityEngine"
    files["VaM_Data/Managed/UnityEngine.CoreModule.dll"] = b"stock CoreModule"
    files["VaM_Data/Managed/Assembly-CSharp.dll"] = acs
    for n in ("BepInEx.dll", "0Harmony.dll", "0Harmony20.dll"):
        files[f"BepInEx/core/{n}"] = f"stock {n}".encode()
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return files


def _digests(files: dict[str, bytes]) -> dict[str, str]:
    return {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}


def test_record_writes_the_assemblies_it_built_against(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 2026-12-17: what stub_freshness grades against. Each reference DLL by its path under VaM.
    _setup(monkeypatch, tmp_path, compare_rc=0)
    files = _fake_vam(tmp_path / "VaM", b"stock Assembly-CSharp")
    assert plugin_refs.record(tmp_path / "VaM", None) == 0
    recorded = json.loads(plugin_refs.ASSEMBLIES.read_text(encoding="utf-8"))
    assert recorded == _digests(files)


def test_record_takes_a_stock_assembly_from_the_stock_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A patched install records the STOCK assembly, and builds and generates from it.
    tool = _setup(monkeypatch, tmp_path, compare_rc=0)
    files = _fake_vam(tmp_path / "VaM", b"patched Assembly-CSharp")
    acs_bak = tmp_path / "VaM" / "VaM_Data" / "Managed" / "Assembly-CSharp.dll.bak"
    acs_bak.write_bytes(b"whatever the patcher kept")
    stock = tmp_path / "stock"
    stock.mkdir()
    (stock / "Assembly-CSharp.dll").write_bytes(b"stock Assembly-CSharp")
    monkeypatch.setenv("VAM_MCP_STOCK_DIR", str(stock))
    seen: list[bytes] = []

    def build(sources: Any, out: str, **kwargs: Any) -> int:
        if kwargs.get("vam_root") is not None:
            acs = Path(kwargs["vam_root"]) / "VaM_Data" / "Managed" / "Assembly-CSharp.dll"
            seen.append(acs.read_bytes())
        Path(out).write_text("dll", encoding="utf-8")
        return 0

    monkeypatch.setattr(bp, "build", build)
    real_tool = plugin_refs._run_tool

    def gen_reads(*args: str) -> subprocess.CompletedProcess[str]:
        if args[0] == "gen":
            seen.append((Path(args[3]) / "Assembly-CSharp.dll").read_bytes())
        return real_tool(*args)

    monkeypatch.setattr(plugin_refs, "_run_tool", gen_reads)
    assert plugin_refs.record(tmp_path / "VaM", None) == 0
    assert seen == [b"stock Assembly-CSharp", b"stock Assembly-CSharp"]
    files["VaM_Data/Managed/Assembly-CSharp.dll"] = b"stock Assembly-CSharp"
    assert json.loads(plugin_refs.ASSEMBLIES.read_text(encoding="utf-8")) == _digests(files)
    assert "Assembly-CSharp.dll" in capsys.readouterr().out
    assert tool.calls  # the fake tool really ran
    assert (tmp_path / "VaM" / "VaM_Data" / "Managed" / "Assembly-CSharp.dll").read_bytes() == (
        b"patched Assembly-CSharp"
    )


def test_record_refuses_an_assembly_with_a_backup_beside_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review M1: unasked, record would build the PATCHED assembly into the stand-in and its hash
    # into the record, and from then on the gate would pass against the patch. A backup beside a
    # reference means "maybe patched": record from stock only when told which file that is.
    tool = _setup(monkeypatch, tmp_path, compare_rc=0)
    _fake_vam(tmp_path / "VaM", b"patched Assembly-CSharp")
    managed = tmp_path / "VaM" / "VaM_Data" / "Managed"
    (managed / "Assembly-CSharp.dll.bak").write_bytes(b"stock Assembly-CSharp")
    assert plugin_refs.record(tmp_path / "VaM", None) == 1
    err = capsys.readouterr().err
    assert "VaM_Data/Managed/Assembly-CSharp.dll" in err and "VAM_MCP_STOCK_DIR" in err
    assert not any(c[0] == "build" for c in tool.calls)
    assert not plugin_refs.ASSEMBLIES.exists() and not plugin_refs.LOCK.exists()


_PROVEN_SDK = bp.proven_sdk() if hasattr(bp, "proven_sdk") else None


@pytest.mark.skipif(bp.roslyn_csc(_PROVEN_SDK) is None, reason="needs the proven .NET SDK")
def test_the_stand_in_build_makes_exactly_the_recorded_references(tmp_path: Path) -> None:
    out = tmp_path / "VamMcpBridge.dll"
    sources = sorted(glob.glob(str(Path(bp.BEPINEX) / "*.cs")))
    assert bp.main(["--stand-in", str(out), *sources]) == 0
    assert plugin_refs.check(out) == 0


@pytest.mark.skipif(bp.roslyn_csc(_PROVEN_SDK) is None, reason="needs the proven .NET SDK")
def test_a_stand_in_constant_edited_by_hand_fails_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review Focus 1 / review I1: Mathf.Deg2Rad is inlined into the plugin, so this edit makes the
    # SAME references and a DIFFERENT DLL. The check must still fail, naming the file.
    edited = tmp_path / "src"
    shutil.copytree(plugin_refs.STAND_IN, edited)
    core = edited / "UnityEngine.CoreModule.cs"
    text = core.read_text(encoding="utf-8")
    assert "Deg2Rad = " in text
    core.write_text(re.sub(r"Deg2Rad = [^;]+;", "Deg2Rad = 1f;", text), encoding="utf-8",
                    newline="\n")  # fmt: skip
    out = tmp_path / "VamMcpBridge.dll"
    sources = sorted(glob.glob(str(Path(bp.BEPINEX) / "*.cs")))
    assert bp.build(sources, str(out), stand_in=edited, csc=bp.roslyn_csc(_PROVEN_SDK),
                    deterministic=True, record=False) == 0  # fmt: skip
    capsys.readouterr()
    assert plugin_refs.check(out, stand_in=edited) == 1
    said = capsys.readouterr()
    assert "MATCH" in said.out  # the references alone do not see it ...
    assert "UnityEngine.CoreModule.cs" in said.err and "differs" in said.err  # ... the lock does
