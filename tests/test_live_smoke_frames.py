# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Spec 2026-11-20 frame-stats: the live smoke check for `vam_core_frames`, against a fake VaM.

It must PASS when the collector reports a full window at stop, and FAIL when the report lacks
percentiles, when the run stopped by itself instead of by the stop, when the units do not say
PerfMon's total is not the frame time, or when a call errs. Its stop runs even when start errs.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("live_smoke", ROOT / "scripts" / "live_smoke.py")
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke"] = smoke
_spec.loader.exec_module(smoke)


class FramesVaM:
    def __init__(self) -> None:
        self.faults: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append((name, dict(args)))
        if name != "vam_core_frames":
            return True, f"unexpected {name}"
        mode = args["mode"]
        if mode == "start":
            return "start_errs" in self.faults, {"started": True, "capacity": "16500"}
        if mode == "status":
            return False, {"running": True, "window": {"frames": "60"}}
        window: dict[str, Any] = {"frames": "120", "p50Ms": "16.6", "p99Ms": "33.0"}
        if "no_percentiles" in self.faults:
            window = {"frames": "120"}
        if "no_frames" in self.faults:
            window = {"frames": "0", "p50Ms": "0"}
        units = "totalTimeMs is PerfMon's main-thread time, not the frame time"
        return "stop_errs" in self.faults, {
            "running": False,
            "stopReason": "capacity" if "self_stopped" in self.faults else "stopped",
            "window": window,
            "units": "" if "no_units" in self.faults else units,
        }


def _run(vam: FramesVaM) -> dict[str, Any]:
    async def no_sleep(_s: float) -> None:
        return None

    result: dict[str, Any] = asyncio.run(smoke.check_frames(vam.call, {"sleep": no_sleep}))
    return result


def test_the_frames_check_PASSES_against_a_working_vam() -> None:
    vam = FramesVaM()
    result = _run(vam)
    assert result["passed"] is True, result
    modes = [a["mode"] for n, a in vam.calls]
    assert modes[0] == "start" and modes[-1] == "stop" and "status" in modes


@pytest.mark.parametrize(
    "fault", ["start_errs", "stop_errs", "no_percentiles", "no_frames", "self_stopped", "no_units"]
)
def test_a_single_fault_FAILS_the_check(fault: str) -> None:
    vam = FramesVaM()
    vam.faults.add(fault)
    assert _run(vam)["passed"] is False


def test_the_stop_runs_even_when_the_start_errs() -> None:
    vam = FramesVaM()
    vam.faults.add("start_errs")
    _run(vam)
    assert vam.calls[-1] == ("vam_core_frames", {"mode": "stop"})


def test_the_family_is_in_the_run() -> None:
    assert smoke.check_frames in smoke.FRAMES_CHECKS
    assert all(fn in smoke.CHECKS for fn in smoke.FRAMES_CHECKS)
