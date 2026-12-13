# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-1 (audit 05 C2): the plugin build works off the owner's machine, and FAILS when it cannot.

Before: `scripts/build_plugin.py` hard-coded `C:\\Games\\VaMX`, silently dropped every missing VaM
reference (so csc failed with hundreds of unrelated "type not found" errors elsewhere), and
returned 0 with no DLL when csc was absent. Now the VaM folder comes from `--vam-root`, then
`VAM_MCP_VAM_ROOT`, then detection; a missing compiler, folder or reference is a non-zero exit
that names it; and `--deterministic` builds a byte-reproducible DLL (Roslyn) with a build record
that `--verify` can rebuild and compare.

The review of the first cut found the reproducibility depended on things nobody controlled: the
order sources were passed in, which .NET SDK happened to be newest, and a PowerShell-unexpanded
glob crashed the record. Those are pinned below.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import build_plugin as bp

SCRIPT = Path(bp.__file__)


def _make_vam(root: Path) -> Path:
    managed = root / "VaM_Data" / "Managed"
    managed.mkdir(parents=True)
    (root / "VaM.exe").write_bytes(b"")
    for name in bp.REQUIRED_MANAGED + ("UnityEngine.CoreModule.dll",):
        (managed / name).write_bytes(b"x")
    core = root / "BepInEx" / "core"
    core.mkdir(parents=True)
    for name in bp.REQUIRED_BEPINEX:
        (core / name).write_bytes(b"x")
    return root


def _fake_compiler(out_bytes: bytes = b"MZ fake dll") -> Any:
    calls: list[list[str]] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        out = next(a.split(":", 1)[1] for a in args if a.lower().startswith(("/out:", "-out:")))
        Path(out).write_bytes(out_bytes)
        return subprocess.CompletedProcess(args, 0, "", "")

    run.calls = calls  # type: ignore[attr-defined]
    return run


def _sources(tmp_path: Path, *names: str) -> list[str]:
    out = []
    for name in names:
        path = tmp_path / name
        path.write_text(f"class {path.stem} {{}}\n", encoding="utf-8")
        out.append(str(path))
    return out


def _roslyn(tmp_path: Path) -> list[str]:
    bincore = tmp_path / "sdk" / "10.0.302" / "Roslyn" / "bincore"
    bincore.mkdir(parents=True)
    (bincore / "csc.dll").write_bytes(b"csc")
    (bincore / "Microsoft.CodeAnalysis.CSharp.dll").write_bytes(b"cs")
    return ["dotnet", str(bincore / "csc.dll")]


# --- the folder and the references ------------------------------------------------------------


def test_the_script_names_no_machine_specific_folder() -> None:
    assert "C:\\Games" not in SCRIPT.read_text(encoding="utf-8")


def test_references_come_from_the_given_vam_root(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "SomeVaM")
    found, missing = bp.references(root)
    assert missing == []
    assert found and all(Path(f).is_relative_to(root) for f in found)
    assert any(f.endswith("UnityEngine.CoreModule.dll") for f in found)


def test_an_optional_reference_is_used_when_present_and_not_required(tmp_path: Path) -> None:
    # VaM 1.22 has no Assembly-CSharp-firstpass.dll; the old script dropped it silently, the new
    # one must neither require it nor ignore it when a build has one.
    root = _make_vam(tmp_path / "VaM")
    found, missing = bp.references(root)
    assert missing == [] and not any("firstpass" in f for f in found)
    (root / "VaM_Data" / "Managed" / "Assembly-CSharp-firstpass.dll").write_bytes(b"x")
    found, _ = bp.references(root)
    assert any(f.endswith("Assembly-CSharp-firstpass.dll") for f in found)


def test_a_missing_reference_is_named_and_fails_the_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    (root / "VaM_Data" / "Managed" / "Assembly-CSharp.dll").unlink()
    run = _fake_compiler()
    rc = bp.build(["a.cs"], str(tmp_path / "out.dll"), vam_root=root, run=run, csc=["csc"])
    assert rc != 0 and run.calls == []
    assert "Assembly-CSharp.dll" in capsys.readouterr().err


def test_no_vam_root_fails_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from vam_mcp.configure import Detection

    monkeypatch.setattr(bp, "resolve_vam_root", lambda env=None: Detection(None, (), "no VaM here"))
    assert bp.main([str(tmp_path / "out.dll"), "a.cs"]) != 0
    err = capsys.readouterr().err
    assert "no VaM here" in err and "--vam-root" in err


def test_a_vam_root_flag_that_is_not_VaM_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bp.main(["--vam-root", str(tmp_path), str(tmp_path / "out.dll"), "a.cs"]) != 0
    err = capsys.readouterr().err
    assert "does not look like a VaM install" in err
    assert "Pass --vam-root" not in err  # it WAS passed (review minor)


def test_VAM_MCP_VAM_ROOT_is_used_without_the_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _make_vam(tmp_path / "EnvVaM")
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    seen: dict[str, Any] = {}
    monkeypatch.setattr(bp, "build", lambda *a, **k: seen.update(k) or 0)
    assert bp.main([str(tmp_path / "out.dll"), *_sources(tmp_path, "a.cs")]) == 0
    assert seen["vam_root"] == root


# --- the compiler ------------------------------------------------------------------------------


def test_a_missing_compiler_FAILS_rather_than_skipping(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    rc = bp.build(
        ["a.cs"], str(tmp_path / "out.dll"), vam_root=root, run=_fake_compiler(), csc=None
    )
    assert rc != 0
    err = capsys.readouterr().err
    assert "Framework csc" in err and "--deterministic" not in err  # the message fits the mode


def test_a_missing_SDK_is_named_for_a_deterministic_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    rc = bp.build(
        ["a.cs"],
        str(tmp_path / "o.dll"),
        vam_root=root,
        run=_fake_compiler(),
        csc=None,
        deterministic=True,
    )
    err = capsys.readouterr().err
    assert rc != 0 and ".NET SDK" in err
    # The default build now needs the SDK, so the message names the way out.
    assert "--framework-csc" in err


@pytest.mark.parametrize(
    ("installed", "expected"),
    [
        (["8.0.423", "10.0.302"], "10.0.302"),
        (["9.0.100", "10.0.100-preview.7.25380.108"], "9.0.100"),  # a preview never wins
        (["10.0.99", "10.0.302", "10.0.1"], "10.0.302"),  # numeric, not string, order
    ],
)
def test_the_newest_STABLE_sdk_is_chosen(
    tmp_path: Path, installed: list[str], expected: str
) -> None:
    for name in installed:
        bincore = tmp_path / "sdk" / name / "Roslyn" / "bincore"
        bincore.mkdir(parents=True)
        (bincore / "csc.dll").write_bytes(b"")
    csc = bp.roslyn_csc(dotnet="dotnet", sdk_root=tmp_path / "sdk")
    assert csc is not None and Path(csc[-1]).parts[-4] == expected


def test_a_named_sdk_is_used_or_refused(tmp_path: Path) -> None:
    for name in ("8.0.423", "10.0.302", "10.0.100-rc.1.2"):
        bincore = tmp_path / "sdk" / name / "Roslyn" / "bincore"
        bincore.mkdir(parents=True)
        (bincore / "csc.dll").write_bytes(b"")
    root = tmp_path / "sdk"
    named = bp.roslyn_csc("8.0.423", dotnet="dotnet", sdk_root=root)
    assert named is not None and Path(named[-1]).parts[-4] == "8.0.423"
    pre = bp.roslyn_csc("10.0.100-rc.1.2", dotnet="dotnet", sdk_root=root)
    assert pre is not None
    assert bp.roslyn_csc("9.9.999", dotnet="dotnet", sdk_root=root) is None


def test_the_default_build_is_DETERMINISTIC_and_the_framework_csc_is_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "framework_csc", lambda: ["FRAMEWORK"])
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["dotnet", f"ROSLYN-{sdk}"])
    seen: list[dict[str, Any]] = []

    def fake_build(*_a: Any, **k: Any) -> int:
        seen.append(k)
        return 0

    monkeypatch.setattr(bp, "build", fake_build)
    src = _sources(tmp_path, "a.cs")
    out = str(tmp_path / "o.dll")
    # Pre-launch spec 9: the release build is reproducible BY DEFAULT.
    bp.main(["--vam-root", str(root), out, *src])
    bp.main(["--vam-root", str(root), "--sdk", "8.0.1", out, *src])
    # The old spelling still works (scripts and notes use it).
    bp.main(["--vam-root", str(root), "--deterministic", out, *src])
    bp.main(["--vam-root", str(root), "--framework-csc", out, *src])
    assert seen[0]["csc"] == ["dotnet", "ROSLYN-None"] and seen[0]["deterministic"] is True
    assert seen[1]["csc"] == ["dotnet", "ROSLYN-8.0.1"] and seen[1]["deterministic"] is True
    assert seen[2]["csc"] == ["dotnet", "ROSLYN-None"] and seen[2]["deterministic"] is True
    assert seen[3]["csc"] == ["FRAMEWORK"] and seen[3]["deterministic"] is False


@pytest.mark.parametrize(
    "flags", [["--framework-csc", "--deterministic"], ["--framework-csc", "--sdk", "8.0.1"]]
)
def test_the_framework_csc_does_not_mix_with_the_deterministic_flags(
    flags: list[str], tmp_path: Path
) -> None:
    root = _make_vam(tmp_path / "VaM")
    with pytest.raises(SystemExit):
        bp.main(["--vam-root", str(root), *flags, str(tmp_path / "o.dll"), "a.cs"])


def test_check_uses_the_default_compiler_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "framework_csc", lambda: ["FRAMEWORK"])
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["dotnet", "ROSLYN"])
    seen: list[dict[str, Any]] = []

    def fake_build(*_a: Any, **k: Any) -> int:
        seen.append(k)
        return 0

    monkeypatch.setattr(bp, "build", fake_build)
    bp.main(["--vam-root", str(root), "--check"])
    assert seen and all(k["csc"] == ["dotnet", "ROSLYN"] and k["deterministic"] for k in seen)
    seen.clear()
    bp.main(["--vam-root", str(root), "--check", "--framework-csc"])
    assert seen and all(k["csc"] == ["FRAMEWORK"] and not k["deterministic"] for k in seen)


def test_both_builds_compile_against_VaMs_own_BCL(tmp_path: Path) -> None:
    # /nostdlib+ is the property the whole script exists for: without it the framework's mscorlib
    # is used and a .NET-4-only API compiles, then fails inside VaM.
    root = _make_vam(tmp_path / "VaM")
    src = _sources(tmp_path, "a.cs")
    for deterministic, csc in ((False, ["csc"]), (True, _roslyn(tmp_path))):
        run = _fake_compiler()
        bp.build(
            src,
            str(tmp_path / "o.dll"),
            vam_root=root,
            run=run,
            csc=csc,
            deterministic=deterministic,
        )
        args = run.calls[0]
        assert any(a in ("/nostdlib+", "-nostdlib+") for a in args)
        assert any(a in ("/noconfig", "-noconfig") for a in args)


# --- the build itself --------------------------------------------------------------------------


def test_a_good_build_reports_the_output_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    out = tmp_path / "VamMcpBridge.dll"
    rc = bp.build(["a.cs"], str(out), vam_root=root, run=_fake_compiler(b"dll!"), csc=["csc"])
    assert rc == 0
    assert hashlib.sha256(b"dll!").hexdigest() in capsys.readouterr().out


def test_a_failed_compile_is_a_failed_build(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "VaM")
    out = tmp_path / "o.dll"

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        out.write_bytes(b"stale")  # a DLL from an earlier build is still there
        return subprocess.CompletedProcess(args, 1, "a.cs(1,1): error CS0246: nope", "")

    assert bp.build(["a.cs"], str(out), vam_root=root, run=run, csc=["csc"]) != 0


def test_main_reports_a_failed_build_as_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "framework_csc", lambda: ["csc"])
    monkeypatch.setattr(bp, "build", lambda *a, **k: 2)
    assert (
        bp.main(["--vam-root", str(root), str(tmp_path / "o.dll"), *_sources(tmp_path, "a.cs")])
        == 1
    )


def test_check_fails_when_the_plugin_fails_even_if_the_examples_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "framework_csc", lambda: ["csc"])
    monkeypatch.setattr(bp, "build", lambda srcs, out, **k: 2 if "check.dll" in out else 0)
    assert bp.main(["--vam-root", str(root), "--check"]) == 1


def test_check_takes_no_output_or_sources(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        bp.main(["--check", str(tmp_path / "o.dll"), "a.cs"])
    assert exc.value.code == 2


def test_a_mistyped_flag_is_an_error_not_an_output_path(tmp_path: Path) -> None:
    # The old script read any first argument as the output, so `--outt x.dll` wrote a DLL named
    # `--outt` from no sources.
    with pytest.raises(SystemExit) as exc:
        bp.main(["--outt", str(tmp_path / "x.dll"), "a.cs"])
    assert exc.value.code == 2
    assert not (tmp_path / "x.dll").exists()


def test_an_output_that_is_not_a_dll_is_refused(tmp_path: Path) -> None:
    # Forgetting the output made the first .cs the /out: target, and a good compile overwrote it.
    root = _make_vam(tmp_path / "VaM")
    src = _sources(tmp_path, "a.cs", "b.cs")
    run = _fake_compiler()
    assert bp.build(src[1:], src[0], vam_root=root, run=run, csc=["csc"]) != 0
    assert run.calls == [] and Path(src[0]).read_text(encoding="utf-8").startswith("class")


def test_a_shell_glob_that_was_not_expanded_is_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # PowerShell and cmd pass `bepinex/*.cs` through literally; the record then crashed on it.
    root = _make_vam(tmp_path / "VaM")
    _sources(tmp_path, "b.cs", "a.cs")
    seen: list[Any] = []

    def fake_build(srcs: Any, _out: Any, **_k: Any) -> int:
        seen.append(list(srcs))
        return 0

    monkeypatch.setattr(bp, "build", fake_build)
    assert bp.main(["--vam-root", str(root), str(tmp_path / "o.dll"), str(tmp_path / "*.cs")]) == 0
    assert [Path(s).name for s in seen[0]] == ["a.cs", "b.cs"]
    with pytest.raises(SystemExit):
        bp.main(["--vam-root", str(root), str(tmp_path / "o.dll"), str(tmp_path / "*.nothing")])


# --- the deterministic build and its record ----------------------------------------------------


def test_a_deterministic_build_passes_the_reproducibility_flags(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "VaM")
    run = _fake_compiler()
    bp.build(
        _sources(tmp_path, "a.cs"),
        str(tmp_path / "VamMcpBridge.dll"),
        vam_root=root,
        run=run,
        csc=_roslyn(tmp_path),
        deterministic=True,
    )
    args = run.calls[0]
    assert "-deterministic+" in args and "-langversion:5" in args and "-debug-" in args
    # The same optimisation as the Framework build, so the two differ only in the compiler.
    assert "-optimize+" not in args


def test_a_deterministic_build_sorts_its_sources(tmp_path: Path) -> None:
    # Review I1: source order changes the bytes. Two shells that glob differently must agree.
    root = _make_vam(tmp_path / "VaM")
    src = _sources(tmp_path, "b.cs", "a.cs", "C.cs")
    run = _fake_compiler()
    bp.build(
        src,
        str(tmp_path / "o.dll"),
        vam_root=root,
        run=run,
        csc=_roslyn(tmp_path),
        deterministic=True,
    )
    passed = [Path(a).name for a in run.calls[0] if a.endswith(".cs")]
    assert passed == ["C.cs", "a.cs", "b.cs"]  # ordinal, as recorded


def test_a_deterministic_build_records_every_input_in_order(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "VaM")
    src = _sources(tmp_path, "b.cs", "a.cs")
    out = tmp_path / "VamMcpBridge.dll"
    csc = _roslyn(tmp_path)
    rc = bp.build(
        src, str(out), vam_root=root, run=_fake_compiler(b"dll!"), csc=csc, deterministic=True
    )
    assert rc == 0
    record = json.loads(bp.record_path(str(out)).read_text(encoding="utf-8"))
    assert record["output"] == {
        "name": "VamMcpBridge.dll",
        "sha256": hashlib.sha256(b"dll!").hexdigest(),
    }
    assert [s["path"] for s in record["sources"]] == ["a.cs", "b.cs"]
    assert record["sources"][0]["sha256"] == hashlib.sha256(Path(src[1]).read_bytes()).hexdigest()
    assert record["references"]["Assembly-CSharp.dll"] == hashlib.sha256(b"x").hexdigest()
    # Review I2: the SDK and the compiler binaries themselves, so a rebuild can match them.
    assert record["compiler"]["sdk"] == "10.0.302"
    assert record["compiler"]["binaries"]["csc.dll"] == hashlib.sha256(b"csc").hexdigest()
    assert record["compiler"]["binaries"]["Microsoft.CodeAnalysis.CSharp.dll"]
    assert "commit" in record["git"]
    # Nothing machine-specific: it is meant to be published and compared.
    text = json.dumps(record)
    assert str(tmp_path) not in text and json.dumps(str(tmp_path))[1:-1] not in text
    assert json.dumps(bp.HERE)[1:-1] not in text


def test_a_checkout_source_is_recorded_by_its_repo_path() -> None:
    src = Path(bp.BEPINEX) / "ClaudeBridgeOrAnything.cs"
    assert bp.source_key(str(src)) == "bepinex/ClaudeBridgeOrAnything.cs"


def test_a_failed_deterministic_build_leaves_no_stale_record(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "VaM")
    out = tmp_path / "VamMcpBridge.dll"
    bp.record_path(str(out)).write_text("{}", encoding="utf-8")

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "error CS0001", "")

    bp.build(
        _sources(tmp_path, "a.cs"),
        str(out),
        vam_root=root,
        run=run,
        csc=_roslyn(tmp_path),
        deterministic=True,
    )
    assert not bp.record_path(str(out)).exists()


def test_verify_rebuilds_and_compares(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    src = _sources(tmp_path, "a.cs")
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    out.parent.mkdir()
    csc = _roslyn(tmp_path)
    bp.build(src, str(out), vam_root=root, run=_fake_compiler(b"same"), csc=csc, deterministic=True)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc if sdk == "10.0.302" else None)
    sources = {"a.cs": src[0]}
    assert (
        bp.verify(
            bp.record_path(str(out)), vam_root=root, run=_fake_compiler(b"same"), locate=sources.get
        )
        == 0
    )
    assert "MATCH" in capsys.readouterr().out
    assert (
        bp.verify(
            bp.record_path(str(out)),
            vam_root=root,
            run=_fake_compiler(b"other"),
            locate=sources.get,
        )
        == 1
    )
    assert "DIFFERENT" in capsys.readouterr().out
    Path(src[0]).write_text("class Changed {}\n", encoding="utf-8")
    assert (
        bp.verify(
            bp.record_path(str(out)), vam_root=root, run=_fake_compiler(b"same"), locate=sources.get
        )
        == 1
    )
    assert "a.cs" in capsys.readouterr().err  # it names the source that changed


def test_check_also_compiles_the_plugin_side_sample_and_its_fixture_with_the_library(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Pre-launch Task 12: the helper library authors copy, the sample, and the blocking fixture are
    # MVRScripts VaM compiles itself, so they must compile as C# 5 against VaM's own DLLs. The
    # fixture is compiled WITH the library it uses (it is never packaged with the sample).
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "framework_csc", lambda: ["csc"])
    builds: list[tuple[list[str], str]] = []

    def build(srcs: list[str], out: str, **_k: object) -> int:
        builds.append(([Path(s).name for s in srcs], Path(out).name))
        return 0

    monkeypatch.setattr(bp, "build", build)
    assert bp.main(["--vam-root", str(root), "--check"]) == 0
    by_out = dict((out, srcs) for srcs, out in builds)
    assert sorted(by_out["vam_mcp_tools_sample.dll"]) == ["MCPToolsSample.cs", "VamMcpTools.cs"]
    assert sorted(by_out["vam_mcp_tools_fixture.dll"]) == [
        "McpToolsBlockingFixture.cs",
        "VamMcpTools.cs",
    ]


def test_check_also_compiles_the_bepinex_app_tools_sample_with_the_library(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # App scope: the BepInEx sample is the reference VPB copies, built WITH the helper library, so
    # it must keep compiling against the same references as the bridge.
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "framework_csc", lambda: ["csc"])
    builds: list[tuple[list[str], str]] = []

    def build(srcs: list[str], out: str, **_k: object) -> int:
        builds.append(([Path(s).name for s in srcs], Path(out).name))
        return 0

    monkeypatch.setattr(bp, "build", build)
    assert bp.main(["--vam-root", str(root), "--check"]) == 0
    by_out = dict((out, srcs) for srcs, out in builds)
    assert sorted(by_out["vam_mcp_app_tools_sample.dll"]) == ["AppToolsSample.cs", "VamMcpTools.cs"]


# --- Task 14a review ----------------------------------------------------------------------------


def test_check_writes_NO_build_records(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # --check compiles to throwaway DLLs: a record for each (and git subprocesses per build) is
    # waste, and records left in %TEMP% describe nothing anyone will verify.
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: ["dotnet", "ROSLYN"])
    seen: list[dict[str, Any]] = []

    def fake_build(*_a: Any, **k: Any) -> int:
        seen.append(k)
        return 0

    monkeypatch.setattr(bp, "build", fake_build)
    bp.main(["--vam-root", str(root), "--check"])
    assert seen and all(k.get("record") is False for k in seen)


def test_a_build_without_a_record_writes_none(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "VaM")
    out = tmp_path / "o.dll"
    rc = bp.build(
        _sources(tmp_path, "a.cs"),
        str(out),
        vam_root=root,
        run=_fake_compiler(),
        csc=_roslyn(tmp_path),
        deterministic=True,
        record=False,
    )
    assert rc == 0 and out.exists() and not bp.record_path(str(out)).exists()


def test_check_with_no_SDK_says_so_ONCE(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: None)
    rc = bp.main(["--vam-root", str(root), "--check"])
    err = capsys.readouterr().err
    assert rc != 0
    assert err.count("no compiler") == 1, err


@pytest.mark.parametrize("flags", [["--framework-csc"], ["--sdk", "8.0.1"]])
def test_verify_takes_no_compiler_choice(flags: list[str], tmp_path: Path) -> None:
    # --verify uses the SDK the RECORD names; a flag that looks like it changes that would be
    # silently ignored.
    root = _make_vam(tmp_path / "VaM")
    with pytest.raises(SystemExit):
        bp.main(["--vam-root", str(root), "--verify", "x.buildinfo.json", *flags])


def test_verify_notes_a_DIRTY_record_and_DIFFERENT_compiler_binaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    src = _sources(tmp_path, "a.cs")
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    out.parent.mkdir()
    csc = _roslyn(tmp_path)
    bp.build(src, str(out), vam_root=root, run=_fake_compiler(b"same"), csc=csc, deterministic=True)
    rec_path = bp.record_path(str(out))
    record = json.loads(rec_path.read_text(encoding="utf-8"))
    record["git"]["dirty"] = True
    record["compiler"]["binaries"]["csc.dll"] = "0" * 64
    rec_path.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)
    rc = bp.verify(
        rec_path, vam_root=root, run=_fake_compiler(b"same"), locate={"a.cs": src[0]}.get
    )
    text = capsys.readouterr().out
    assert rc == 0  # the bytes still match; the notes explain what a mismatch would mean
    assert "uncommitted" in text
    assert "csc.dll differs" in text


# --- D-081: the build against the stand-in (bepinex/refs/src), with no VaM -------------------

_KEY = "00000000000000000400000000000000"  # the 16-byte ECMA key, as the BCL stand-ins carry


def _stand_in(folder: Path, name: str, needs: str = "-", key: str = "-") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.cs"
    path.write_text(
        f"// stand-in: {name}\n// needs: {needs}\n// publickey: {key}\n"
        f"// metadataversion: v2.0.50727\nnamespace N {{ }}\n",
        encoding="utf-8",
    )
    return path


def _three_stand_ins(folder: Path) -> Path:
    _stand_in(folder, "Assembly-CSharp", "UnityEngine.CoreModule mscorlib")
    _stand_in(folder, "UnityEngine.CoreModule", "mscorlib")
    _stand_in(folder, "mscorlib", "-", _KEY)
    return folder


def _out_of(args: list[str]) -> str:
    return next(a.split(":", 1)[1] for a in args if a.startswith("-out:"))


def test_stand_ins_are_ordered_by_their_needs(tmp_path: Path) -> None:
    found = bp.stand_ins(_three_stand_ins(tmp_path / "src"))
    assert [s.name for s in found] == ["mscorlib", "UnityEngine.CoreModule", "Assembly-CSharp"]
    corlib, core, game = found
    assert corlib.needs == () and corlib.public_key == _KEY
    assert corlib.metadata_version == "v2.0.50727"
    assert core.needs == ("mscorlib",) and core.public_key is None
    assert game.needs == ("UnityEngine.CoreModule", "mscorlib")
    assert game.path == tmp_path / "src" / "Assembly-CSharp.cs"


def test_a_stand_in_needing_a_missing_one_is_refused(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _stand_in(src, "mscorlib")
    _stand_in(src, "BepInEx", "UnityEngine.CoreModule mscorlib")
    with pytest.raises(ValueError, match=r"BepInEx.*UnityEngine\.CoreModule"):
        bp.stand_ins(src)


def test_a_stand_in_cycle_is_refused(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _stand_in(src, "mscorlib")
    _stand_in(src, "A", "B mscorlib")
    _stand_in(src, "B", "A mscorlib")
    with pytest.raises(ValueError, match=r"cycle.*A.*B"):
        bp.stand_ins(src)


def test_stand_ins_compile_with_their_key_and_corlib_flags(tmp_path: Path) -> None:
    run = _fake_compiler()
    refs = bp.build_stand_ins(["csc"], _three_stand_ins(tmp_path / "src"), tmp_path / "refs", run)
    assert [Path(r).name for r in refs] == [
        "mscorlib.dll", "UnityEngine.CoreModule.dll", "Assembly-CSharp.dll"
    ]  # fmt: skip
    corlib, core, game = run.calls
    for call in run.calls:
        for flag in ("-langversion:5", "-deterministic+", "-nostdlib+", "-noconfig", "-debug-"):
            assert flag in call
    # Only the corlib names its metadata version; only a keyed assembly is public-signed.
    assert "-runtimemetadataversion:v2.0.50727" in corlib
    assert not any(a.startswith("-runtimemetadataversion") for a in core + game)
    assert "-publicsign+" in corlib and "-publicsign+" not in core + game
    keyfile = next(a.split(":", 1)[1] for a in corlib if a.startswith("-keyfile:"))
    assert Path(keyfile).read_bytes() == bytes.fromhex(_KEY)
    assert "-reference:" + refs[0] in core and "-reference:" + refs[1] in game
    assert _out_of(game) == refs[2]


def test_a_stand_in_that_does_not_compile_is_named(tmp_path: Path) -> None:
    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "x.cs(1,1): error CS1002: ; expected", "")

    with pytest.raises(RuntimeError, match=r"mscorlib.*CS1002"):
        bp.build_stand_ins(["csc"], _three_stand_ins(tmp_path / "src"), tmp_path / "refs", run)


def test_a_stand_in_build_needs_no_vam(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    src = _three_stand_ins(tmp_path / "src")
    csc = _roslyn(tmp_path)
    run = _fake_compiler()
    real_build = bp.build

    def no_vam(arg: str | None) -> tuple[Path | None, str]:
        raise AssertionError("a stand-in build must not look for VaM")

    monkeypatch.setattr(bp, "_root", no_vam)
    monkeypatch.setattr(bp, "STAND_IN", src)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)
    monkeypatch.setattr(bp, "build", lambda *a, **k: real_build(*a, **{**k, "run": run}))
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    out.parent.mkdir()
    assert bp.main(["--stand-in", str(out), *_sources(tmp_path, "a.cs")]) == 0
    plugin = run.calls[-1]
    assert _out_of(plugin) == str(out)
    refs = [Path(a.split(":", 1)[1]).name for a in plugin if a.startswith("-reference:")]
    assert sorted(refs) == ["Assembly-CSharp.dll", "UnityEngine.CoreModule.dll", "mscorlib.dll"]
    assert plugin[-1].endswith("a.cs")


def test_a_stand_in_build_records_its_stand_in_sources(tmp_path: Path) -> None:
    src = _three_stand_ins(tmp_path / "src")
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    out.parent.mkdir()
    rc = bp.build(
        _sources(tmp_path, "a.cs"), str(out), stand_in=src, csc=_roslyn(tmp_path),
        deterministic=True, run=_fake_compiler(),
    )  # fmt: skip
    assert rc == 0
    record = json.loads(bp.record_path(str(out)).read_text(encoding="utf-8"))
    digest = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in src.glob("*.cs")}
    assert record["references"] == {"kind": "stand-in", "sources": digest}
    assert str(tmp_path) not in json.dumps(record)


def _stand_in_release(tmp_path: Path) -> tuple[Path, Path, list[str], list[str]]:
    src = _three_stand_ins(tmp_path / "src")
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    out.parent.mkdir()
    csc = _roslyn(tmp_path)
    sources = _sources(tmp_path, "a.cs")
    run = _fake_compiler(b"same")
    assert bp.build(sources, str(out), stand_in=src, csc=csc, deterministic=True, run=run) == 0
    return src, bp.record_path(str(out)), csc, sources


def test_verify_a_stand_in_record_rebuilds_with_the_stand_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src, record, csc, sources = _stand_in_release(tmp_path)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)
    run = _fake_compiler(b"same")
    locate = {"a.cs": sources[0]}.get
    assert bp.verify(record, vam_root=None, run=run, locate=locate, stand_in=src) == 0
    assert "MATCH" in capsys.readouterr().out
    assert any("-reference:" in a and "mscorlib.dll" in a for a in run.calls[-1])


def test_verify_names_a_changed_stand_in_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src, record, csc, sources = _stand_in_release(tmp_path)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)
    # Keep the header: the edit must still COMPILE, so only the recorded hash can catch it (the
    # sweep found this test passing on a header the edit had wiped out).
    core = src / "UnityEngine.CoreModule.cs"
    core.write_text(core.read_text(encoding="utf-8") + "// edited by hand\n", encoding="utf-8")
    locate = {"a.cs": sources[0]}.get
    rc = bp.verify(record, vam_root=None, run=_fake_compiler(b"same"), locate=locate, stand_in=src)
    assert rc == 1
    err = capsys.readouterr().err
    assert "UnityEngine.CoreModule.cs" in err and "differs from the recorded stand-in" in err


def test_main_verifies_a_stand_in_record_without_looking_for_a_vam(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Review Focus 3, at the command line: a machine with no VaM (a runner) can --verify.
    _, record, _, _ = _stand_in_release(tmp_path)

    def no_vam(arg: str | None) -> tuple[Path | None, str]:
        raise AssertionError("verifying a stand-in record must not look for VaM")

    seen: list[Path | None] = []

    def verify(record_file: Path, *, vam_root: Path | None, **k: Any) -> int:
        seen.append(vam_root)
        return 0

    monkeypatch.setattr(bp, "_root", no_vam)
    monkeypatch.setattr(bp, "verify", verify)
    assert bp.main(["--verify", str(record)]) == 0
    assert seen == [None]


def test_verify_a_stand_in_record_against_a_vam_also_builds_against_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src, record, csc, sources = _stand_in_release(tmp_path)
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)
    locate = {"a.cs": sources[0]}.get

    def compiler(vam_bytes: bytes) -> Any:
        def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            against_vam = any(str(root) in a for a in args)
            Path(_out_of(args)).write_bytes(vam_bytes if against_vam else b"same")
            return subprocess.CompletedProcess(args, 0, "", "")

        return run

    assert bp.verify(record, vam_root=root, run=compiler(b"same"), locate=locate, stand_in=src) == 0
    assert f"MATCH against {root}" in capsys.readouterr().out
    rc = bp.verify(record, vam_root=root, run=compiler(b"other"), locate=locate, stand_in=src)
    assert rc == 1
    assert f"DIFFERENT against {root}" in capsys.readouterr().out


def test_verify_a_vam_record_still_needs_a_vam(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_vam(tmp_path / "VaM")
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    out.parent.mkdir()
    sources = _sources(tmp_path, "a.cs")
    bp.build(sources, str(out), vam_root=root, run=_fake_compiler(), csc=_roslyn(tmp_path),
             deterministic=True)  # fmt: skip
    rc = bp.verify(bp.record_path(str(out)), vam_root=None, locate={"a.cs": sources[0]}.get)
    assert rc == 2
    assert "--vam-root" in capsys.readouterr().err


def test_a_missing_output_folder_is_created(tmp_path: Path) -> None:
    # A fresh hosted checkout has no dist/ (it is git-ignored): Roslyn cannot create it, so the
    # release build of dist/VamMcpBridge.dll failed with CS2012 before the build made the folder.
    src = _three_stand_ins(tmp_path / "src")
    out = tmp_path / "dist" / "VamMcpBridge.dll"
    rc = bp.build(
        _sources(tmp_path, "a.cs"), str(out), stand_in=src, csc=_roslyn(tmp_path),
        deterministic=True, run=_fake_compiler(),
    )  # fmt: skip
    assert rc == 0
    assert out.is_file()


def _lock(tmp_path: Path, src: Path, sdk: str = "9.9.9") -> Path:
    lock = tmp_path / "stand-in.json"
    bp.write_stand_in_lock(src, lock, sdk)
    return lock


def test_the_stand_in_lock_records_the_sdk_and_every_stand_in_source(tmp_path: Path) -> None:
    src = _three_stand_ins(tmp_path / "src")
    lock = json.loads(_lock(tmp_path, src).read_text(encoding="utf-8"))
    digest = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in src.glob("*.cs")}
    assert lock == {"sdk": "9.9.9", "sources": digest}
    assert bp.stand_in_drift(src, tmp_path / "stand-in.json") == []


def test_stand_in_drift_names_each_edited_missing_and_extra_file(tmp_path: Path) -> None:
    # Review I1: a constant or enum value is inlined, so an edited stand-in can make the same
    # references and still compile a different DLL; only the recorded hashes catch it on a runner.
    src = _three_stand_ins(tmp_path / "src")
    lock = _lock(tmp_path, src)
    (src / "UnityEngine.CoreModule.cs").write_text("// edited by hand\n", encoding="utf-8")
    (src / "Assembly-CSharp.cs").unlink()
    (src / "Extra.cs").write_text("// not recorded\n", encoding="utf-8")
    drift = bp.stand_in_drift(src, lock)
    assert len(drift) == 3
    assert any("UnityEngine.CoreModule.cs" in d and "differs" in d for d in drift)
    assert any("Assembly-CSharp.cs" in d and "missing" in d for d in drift)
    assert any("Extra.cs" in d and "not recorded" in d for d in drift)


def test_no_stand_in_lock_is_drift(tmp_path: Path) -> None:
    src = _three_stand_ins(tmp_path / "src")
    drift = bp.stand_in_drift(src, tmp_path / "stand-in.json")
    assert len(drift) == 1 and "stand-in.json" in drift[0]


def test_the_stand_in_build_uses_the_sdk_the_stand_in_was_proven_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review I2: the stand-in is proven byte-identical with ONE Roslyn; the newest SDK on a runner
    # image is not necessarily that one.
    src = _three_stand_ins(tmp_path / "src")
    monkeypatch.setattr(bp, "STAND_IN", src)
    monkeypatch.setattr(bp, "STAND_IN_LOCK", _lock(tmp_path, src, "9.9.9"))
    asked: list[str | None] = []

    def csc_for(sdk: str | None = None, **k: Any) -> list[str] | None:
        asked.append(sdk)
        return None

    monkeypatch.setattr(bp, "roslyn_csc", csc_for)
    out = tmp_path / "rel" / "VamMcpBridge.dll"
    assert bp.main(["--stand-in", str(out), *_sources(tmp_path, "a.cs")]) == 2
    assert asked == ["9.9.9"]
    assert "9.9.9" in capsys.readouterr().err


def test_a_failed_stand_in_build_leaves_no_stale_record(tmp_path: Path) -> None:
    # Review minor: the stand-ins failed before _compile ran, so an earlier run's record survived
    # beside the old DLL and still described it.
    src = tmp_path / "src"
    _stand_in(src, "Assembly-CSharp", "mscorlib")  # needs a stand-in that is not there
    out = tmp_path / "dist" / "VamMcpBridge.dll"
    out.parent.mkdir()
    out.write_bytes(b"old dll")
    bp.record_path(str(out)).write_text("{}", encoding="utf-8")
    rc = bp.build(
        _sources(tmp_path, "a.cs"), str(out), stand_in=src, csc=_roslyn(tmp_path),
        deterministic=True, run=_fake_compiler(),
    )  # fmt: skip
    assert rc == 2
    assert not bp.record_path(str(out)).exists()


def test_verify_names_a_dll_beside_the_record_that_is_not_the_recorded_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review minor: MATCH must be about the file the user holds, not only about the record.
    src, record, csc, sources = _stand_in_release(tmp_path)
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)
    beside = tmp_path / "rel" / "VamMcpBridge.dll"
    beside.write_bytes(b"swapped")
    locate = {"a.cs": sources[0]}.get
    rc = bp.verify(record, vam_root=None, run=_fake_compiler(b"same"), locate=locate, stand_in=src)
    assert rc == 1
    assert f"DIFFERENT: {beside}" in capsys.readouterr().out


def test_a_vam_build_that_differs_is_kept_and_the_check_that_explains_it_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review minor: "DIFFERENT against <VaM>" alone says nothing about why (another BepInEx?).
    src, record, csc, sources = _stand_in_release(tmp_path)
    root = _make_vam(tmp_path / "VaM")
    monkeypatch.setattr(bp, "roslyn_csc", lambda sdk=None, **k: csc)

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        against_vam = any(str(root) in a for a in args)
        Path(_out_of(args)).write_bytes(b"other" if against_vam else b"same")
        return subprocess.CompletedProcess(args, 0, "", "")

    locate = {"a.cs": sources[0]}.get
    assert bp.verify(record, vam_root=root, run=run, locate=locate, stand_in=src) == 1
    said = capsys.readouterr().out
    kept = re.search(r"python scripts/plugin_refs\.py check (\S+)", said)
    assert kept, said
    assert Path(kept.group(1)).read_bytes() == b"other"
