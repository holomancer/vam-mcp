# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The CLI's side of spec 2026-11-20 (builder-check ruling): `vam-mcp vam memory` and
`vam-mcp vam close --keep-logs`, through the same functions the tool uses. A CLI launch offers NO
monitor: no hub task would run it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_vam_process import ME, FakeOS, _write
from vam_mcp import lease
from vam_mcp.cli import run_cli
from vam_mcp.vam_memory import MemoryOps

GIB = 2**30


def _memory() -> MemoryOps:
    return MemoryOps(
        process_memory=lambda pid: {
            "privateBytes": 4 * GIB,
            "peakPrivateBytes": 5 * GIB,
            "workingSetBytes": 3 * GIB,
            "peakWorkingSetBytes": 4 * GIB,
            "pageFaults": 1,
        },
        system_memory=lambda: {
            "commitBytes": 20 * GIB,
            "commitPeakBytes": 30 * GIB,
            "commitLimitBytes": 64 * GIB,
            "physicalTotalBytes": 32 * GIB,
            "availableBytes": 12 * GIB,
        },
        pagefile_in_use=lambda: GIB,
        responding=lambda pid: True,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "VaM.exe").write_bytes(b"")
    (tmp_path / "VaM_Data").mkdir()
    (tmp_path / "logs").mkdir()
    return tmp_path


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeOS:
    import tempfile

    from vam_mcp import vam_memory, vam_process

    # Never the developer's real %TEMP% crash folders.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "Temp"))
    fake = FakeOS()
    monkeypatch.setattr(vam_process, "real_ops", fake.ops)
    monkeypatch.setattr(vam_memory, "real_memory_ops", _memory)
    monkeypatch.setattr(lease, "session_identity", lambda env=None, **_: (ME, 111))
    return fake


def _out(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def test_cli_vam_memory_prints_one_reading_as_json(
    root: Path, patched: FakeOS, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(["vam", "memory", "--vam-root", str(root)], env={}) == 0
    out = _out(capsys)
    assert out["units"] == "bytes" and out["system"]["availableBytes"] == 12 * GIB


def test_cli_vam_memory_window_bounds_are_the_tools(
    root: Path, patched: FakeOS, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_cli(["vam", "memory", "--seconds", "500", "--vam-root", str(root)], env={})
    assert code == 1 and "120" in capsys.readouterr().out


def test_cli_close_keep_logs_passes_the_label(
    root: Path, patched: FakeOS, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(root, lease.empty_doc())
    (root / "logs" / "vam_mcp_launch.log").write_text("x", encoding="utf-8")
    assert run_cli(["vam", "launch", "--vam-root", str(root)], env={}) == 0
    capsys.readouterr()
    assert run_cli(["vam", "close", "--keep-logs", "cli-1", "--vam-root", str(root)], env={}) == 0
    out = _out(capsys)
    assert Path(out["logs"]["folder"]).name.startswith("cli-1-")


def test_cli_launch_offers_no_monitor(root: Path, patched: FakeOS) -> None:
    with pytest.raises(SystemExit) as ei:
        run_cli(["vam", "launch", "--monitor", "{}", "--vam-root", str(root)], env={})
    assert ei.value.code == 2


def test_cli_vam_memory_needs_no_vam_install(
    patched: FakeOS, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review M15: the readings are of the running VaM and the system; an undetectable install
    # (none, or two) must not stop them.
    assert run_cli(["vam", "memory"], env={"VAM_MCP_VAM_ROOT": ""}) == 0
    assert _out(capsys)["units"] == "bytes"


def test_cli_hz_without_seconds_is_refused(
    root: Path, patched: FakeOS, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review M15: a rate means nothing without a window; silently ignoring it would mislead.
    assert run_cli(["vam", "memory", "--hz", "2"], env={}) == 1
    assert "--seconds" in capsys.readouterr().out


def test_cli_launch_monitor_is_refused_with_the_reason(
    root: Path, patched: FakeOS, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review M15: the monitor must outlive the command, so only the hub can run it. Refused BEFORE
    # anything launches.
    code = run_cli(["vam", "launch", "--monitor", "--vam-root", str(root)], env={})
    assert code == 1 and "hub" in capsys.readouterr().out
    assert patched.launched == []


def test_cli_launch_benchmark(root: Path, patched: FakeOS) -> None:
    # Spec 2026-11-20 vam-benchmarks: CLI parity for the launch.
    _write(root, lease.empty_doc())
    assert (
        run_cli(["vam", "launch", "--benchmark", "BenchmarkCrypt", "--vam-root", str(root)], env={})
        == 0
    )
    assert patched.launched[0][1:3] == ["-benchmark", "BenchmarkCrypt"]
