# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The sampling family of live smoke checks (pre-launch spec section 8).

The fake answers in the shapes the smoke HARNESS saw live on 2026-11-16
(tests/fixtures/smoke/live-shapes-sampling-2026-11-16.json). vam_core_motion drives the smoke Cube's
`scale` as a sine of known amplitude, so each sampling tool is judged against a value whose
behaviour is KNOWN. The fake keeps a virtual clock: every call spends its `seconds`, the drive ends
when its own seconds run out, and the stopped drive restores the value a few polls later -- so a
check that does not really wait, or a drive too short to outlast the checks, fails here.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.tools.merges import dispatched, member_names

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_sampling", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_sampling"] = smoke
_spec.loader.exec_module(smoke)

SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-sampling-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
#: Samples per (virtual) second, as live (~12 Hz achieved).
HZ = 12.7  # not a multiple of the 1 Hz sine, so the drive never stops exactly on a zero


async def _no_sleep(_s: float) -> None:
    return None


class SampleVaM:
    """The smoke Cube's scale, optionally driven by one 1 Hz sine, on a virtual clock."""

    def __init__(self) -> None:
        self.scale = 1.0
        self.clock = 0.0
        self.drive: dict[str, Any] | None = None
        self.faults: set[str] = set()
        self.calls: list[str] = []
        self.errs: set[str] = set()  # "tool#n": the n-th call of tool reports an error
        self.counts: dict[str, int] = {}

    def ctx(self) -> dict[str, Any]:
        return {"vam_root": ".", "atom": "SmokeCube", "sleep": _no_sleep}

    def driven(self) -> bool:
        return self.drive is not None and bool(self.drive["running"])

    # --- the driven value on the virtual clock ------------------------------------------------
    def _value_at(self, t: float) -> float:
        d = self.drive
        if d is None or not d["running"]:
            return self.scale
        if t - d["t0"] >= d["seconds"]:  # the drive ran out on its own and restored the value
            d["running"] = False
            self.scale = float(d["start"])
            return self.scale
        if "motion_inert" in self.faults:
            return float(d["start"])
        return float(d["start"]) + 0.5 * math.sin(2 * math.pi * (t - d["t0"]))

    def _window(self, seconds: float, until: Any = None) -> list[tuple[float, float]]:
        out = []
        for _ in range(max(1, int(seconds * HZ))):
            self.clock += 1.0 / HZ
            v = self._value_at(self.clock)
            if self.driven():
                self.scale = v
            out.append((self.clock, v))
            if until is not None and until(v):
                break
        return out

    def _stats(self, base: str, rows: list[tuple[float, float]]) -> dict[str, Any]:
        reply: dict[str, Any] = copy.deepcopy(SHAPES[base])
        values = [v for _, v in rows]
        lo, hi = min(values), max(values)
        reply.update(min=lo, max=hi, range=hi - lo, mean=sum(values) / len(values))
        reply.update(first=values[0], last=values[-1], samples=len(values))
        reply.update(seconds=rows[-1][0] - rows[0][0] + 1.0 / HZ)
        return reply

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        # The check calls vam_core_watch with a mode (Task 10); this fake answers as the member
        # the hub resolves it to, so its recorded shapes stay keyed by the old tools.
        if name in member_names():  # a member's own name is refused, as the hub refuses it
            self.calls.append(name)
            return True, f"[not_found; not retriable] {unpublished_refusal(name)}"
        name, args = dispatched(name, args)
        self.calls.append(name)
        self.counts[name] = self.counts.get(name, 0) + 1
        err, reply = self._answer(name, args)
        if f"{name}#{self.counts[name]}" in self.errs:
            err = True
        return err, reply

    def _answer(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_get_state":
            return False, {"autoSimulation": "no_physics" not in self.faults, "frozen": False}
        if name == "vam_core_storable_json":
            return False, {"storable": "scale", "json": {"id": "scale", "scale": f"{self.scale:g}"}}
        if name == "vam_core_set_param":
            if "write_ignored" not in self.faults:
                self.scale = float(args["value"])
            return False, float(args["value"])
        if name == "vam_core_motion":
            return self._motion(args)
        if name == "vam_core_sample":
            return self._sample(args)
        if name == "vam_core_wait_until":
            return self._wait_until(args)
        if name == "vam_core_wait_until_stable":
            return self._stable(args)
        if name == "vam_core_watch_hold":
            return self._hold(args)
        return True, f"unexpected {name}"

    def _sample(self, args: dict[str, Any]) -> tuple[bool, Any]:
        moving = self.driven()
        rows = self._window(float(args.get("seconds", 3)))
        if "sample_flat" in self.faults:
            rows = [(t, rows[0][1]) for t, _ in rows]
        base = "vam_core_sample#moving" if moving else "vam_core_sample#still"
        reply = self._stats(base, rows)
        start = float(self.drive["start"]) if self.drive else self.scale
        if not moving and "still_jitters" in self.faults:
            reply.update(range=0.01)
        if not moving and "still_offset" in self.faults:
            reply.update(mean=self.scale + 0.1)
        if moving and "swing_low" in self.faults:
            reply.update(min=start - 0.8)
        if moving and "swing_high" in self.faults:
            reply.update(max=start + 0.8)
        return False, reply

    def _hold(self, args: dict[str, Any]) -> tuple[bool, Any]:
        moving = self.driven()
        frames = [self._value_at(self.clock + i / 60.0) for i in range(20)]
        self.clock += 20 / 60.0
        expected = float(args["expected"])
        bad = sum(1 for v in frames if abs(v - expected) > float(args["tolerance"]))
        if "hold_blind" in self.faults or (not moving and "hold_blind_still" in self.faults):
            bad = 0
        if "hold_paranoid" in self.faults:
            bad = 20
        base = "vam_core_watch_hold#held" if bad == 0 else "vam_core_watch_hold#overwritten"
        reply: dict[str, Any] = copy.deepcopy(SHAPES[base])
        reply.update(
            badFrames=str(bad), held="true" if bad == 0 else "false", lastValue=f"{frames[-1]:g}"
        )
        if moving and "held_false_no_bad_frames" in self.faults:
            reply["badFrames"] = "0"
        if moving and "held_flag_missing" in self.faults:
            del reply["held"]  # neither true nor false: not evidence of an overwrite
        return False, reply

    def _wait_until(self, args: dict[str, Any]) -> tuple[bool, Any]:
        target, op = float(args["value"]), args["op"]
        seconds = float(args.get("seconds", 10))

        def hit(v: float) -> bool:
            return v >= target if op == "ge" else v <= target

        if "returns_at_once" in self.faults:
            seconds = 1.0 / HZ
        rows = self._window(seconds, until=None if "met_never" in self.faults else hit)
        met = hit(rows[-1][1]) and "met_never" not in self.faults
        if "met_always" in self.faults:
            met = True
        base = "vam_core_wait_until#met" if met else "vam_core_wait_until#unmet"
        reply = self._stats(base, rows)
        reply.update(met=met, timedOut=not met, reachedValue=rows[-1][1])
        reply.update(condition=f"value {op} {target:g}")
        if met:
            reply["secondsToMet"] = rows[-1][0] - rows[0][0]
        if met and op == "ge" and "met_zero_seconds" in self.faults:
            reply["secondsToMet"] = 0.0
        if met and op == "ge" and "met_one_sample" in self.faults:
            reply["samples"] = 1
        if not met and "unmet_short" in self.faults:
            reply["seconds"] = 0.1
        reachable = target < 2.0
        if reachable and op == "ge" and "reached_but_unmet" in self.faults:
            reply.update(met=False)
        if reachable and op == "ge" and "met_but_low" in self.faults:
            reply.update(reachedValue=1.0)
        if not reachable and "unreachable_met" in self.faults:
            reply.update(met=True)
        if not reachable and "unmet_no_timeout" in self.faults:
            reply.update(timedOut=False)
        return False, reply

    def _stable(self, args: dict[str, Any]) -> tuple[bool, Any]:
        tol, seconds = float(args["tolerance"]), float(args.get("seconds", 3))
        window = 0.75
        rows: list[tuple[float, float]] = []
        stable = False
        for _ in range(max(1, int(seconds * HZ))):
            rows += self._window(1.0 / HZ)
            self._tick_restore()
            rows[-1] = (rows[-1][0], self.scale if not self.driven() else rows[-1][1])
            tail = [v for t, v in rows if t > rows[-1][0] - window]
            if rows[-1][0] - rows[0][0] >= window and max(tail) - min(tail) <= tol:
                stable = True
                break
        if "always_stable" in self.faults:
            stable = True
        if "never_stable" in self.faults:
            stable = False
        base = (
            "vam_core_wait_until_stable#settled" if stable else "vam_core_wait_until_stable#moving"
        )
        reply = self._stats(base, rows)
        reply["stable"] = stable
        if stable and "settles_elsewhere" in self.faults:
            reply["last"] = self.scale + 0.2
        if stable and "settled_flat" in self.faults:
            reply["range"] = 0.0
        if stable and "settled_barely" in self.faults:
            reply["range"] = 0.02  # it caught only the drive's last wisp, not the drive
        return False, reply

    def _tick_restore(self) -> None:
        d = self.drive
        if d is not None and d.get("stopping") and "no_restore" not in self.faults:
            d["polls"] = d.get("polls", 0) + 1
            if d["polls"] >= 3:  # the restore lands a few frames after the stop
                self.scale = float(d["start"])
                d["restored"] = True

    def _motion(self, args: dict[str, Any]) -> tuple[bool, Any]:
        action = args["mode"]
        if action == "start":
            self.drives = getattr(self, "drives", 0) + 1
            self.drive = {
                "n": self.drives,
                "start": self.scale,
                "t0": self.clock,
                "seconds": float(args["seconds"]),
                "running": True,
                "restored": False,
            }
            reply = copy.deepcopy(SHAPES["vam_core_motion#start_param"])
            reply["startValue"] = self.scale
            return False, reply
        d = self.drive
        if action == "stop":
            if d is not None:
                self.scale = self._value_at(self.clock)
                if d["running"]:
                    d["running"] = False
                    d["stopping"] = True
            return False, copy.deepcopy(SHAPES["vam_core_motion#stop_param"])
        reply = copy.deepcopy(SHAPES["vam_core_motion#stop_param"])
        if d is not None and d.get("stopping"):
            self._tick_restore()
            flag = bool(d.get("restored")) and "restored_flag_never" not in self.faults
            reply.update(restored=flag, restoring=not flag)
        elif d is not None and not d["running"]:
            flag = not (d["n"] == 2 and "settle_restore_flag_never" in self.faults)
            reply.update(restored=flag, restoring=not flag)
        return False, reply


def run(vam: SampleVaM) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(smoke.check_sampling(vam.call, vam.ctx()))
    return result


# --- the honest run ---------------------------------------------------------------------------


def test_the_sampling_check_PASSES_against_a_working_vam_and_puts_scale_back() -> None:
    vam = SampleVaM()
    result = run(vam)
    assert result["passed"] is True, result["after"]["verdicts"]
    assert vam.scale == 1.0 and not vam.driven()


def test_the_fixture_is_the_grounding_run() -> None:
    assert "GROUNDING" in SHAPES["_about"]
    assert SHAPES["vam_core_sample#still"]["range"] == 0.0
    assert SHAPES["vam_core_wait_until#met"]["met"] is True
    assert SHAPES["vam_core_wait_until#unmet"]["timedOut"] is True
    assert SHAPES["vam_core_watch_hold#overwritten"]["held"] == "false"


# --- each fault fails the check ---------------------------------------------------------------


@pytest.mark.parametrize(
    "fault",
    [
        "sample_flat",
        "met_never",
        "met_always",
        "always_stable",
        "never_stable",
        "hold_blind",
        "hold_paranoid",
        "write_ignored",
        "motion_inert",
        "no_restore",
        "still_jitters",
        "still_offset",
        "swing_low",
        "swing_high",
        "reached_but_unmet",
        "met_but_low",
        "unreachable_met",
        "unmet_no_timeout",
        "settles_elsewhere",
        "returns_at_once",
        "held_flag_missing",
        "met_zero_seconds",
        "met_one_sample",
        "unmet_short",
        "settled_flat",
        "settled_barely",
        "held_false_no_bad_frames",
        "restored_flag_never",
        "settle_restore_flag_never",
    ],
)
def test_a_single_fault_FAILS_the_check(fault: str) -> None:
    vam = SampleVaM()
    vam.faults.add(fault)
    assert run(vam)["passed"] is False


def test_a_write_watch_hold_calls_held_but_that_never_landed_FAILS() -> None:
    vam = SampleVaM()
    vam.faults.update({"write_ignored", "hold_blind_still"})
    assert run(vam)["passed"] is False


def test_a_drive_too_short_to_outlast_the_checks_is_caught() -> None:
    # The drive must still be running when watch_hold looks for the overwrite.
    vam = SampleVaM()
    real = vam._motion

    def short(args: dict[str, Any]) -> tuple[bool, Any]:
        if args["mode"] == "start":
            args = {**args, "seconds": 1.0}
        return real(args)

    vam._motion = short  # type: ignore[method-assign]
    assert run(vam)["passed"] is False


@pytest.mark.parametrize(
    "call",
    [
        "vam_core_sample#1",
        "vam_core_sample#2",
        "vam_core_set_param#1",
        "vam_core_set_param#2",
        "vam_core_set_param#3",
        "vam_core_watch_hold#1",
        "vam_core_watch_hold#2",
        "vam_core_wait_until#1",
        "vam_core_wait_until#2",
        "vam_core_wait_until#3",
        "vam_core_wait_until_stable#1",
        "vam_core_wait_until_stable#2",
        "vam_core_motion#1",
        "vam_core_motion#2",
    ],
)
def test_any_one_call_reporting_an_error_FAILS_the_check(call: str) -> None:
    vam = SampleVaM()
    vam.errs.add(call)
    assert run(vam)["passed"] is False


def test_without_running_physics_nothing_is_driven() -> None:
    vam = SampleVaM()
    vam.faults.add("no_physics")
    assert run(vam)["passed"] is False
    assert "vam_core_motion" not in vam.calls and "vam_core_set_param" not in vam.calls


def test_an_unreadable_before_state_drives_nothing() -> None:
    vam = SampleVaM()

    async def blind(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_storable_json":
            return True, "[not_connected; retriable] VaM is not connected"
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    assert asyncio.run(smoke.check_sampling(blind, vam.ctx()))["passed"] is False
    assert "vam_core_motion" not in vam.calls and "vam_core_set_param" not in vam.calls


@pytest.mark.parametrize("raising", ["vam_core_wait_until", "vam_core_watch_hold"])
def test_the_scale_is_put_back_even_when_a_read_raises_and_the_restore_never_lands(
    raising: str,
) -> None:
    # The put-back set_param is the only thing that restores the value when the driver's own
    # restore does not happen (a lost link, a scene load, a stop error).
    vam = SampleVaM()
    vam.faults.add("no_restore")

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if dispatched(name, args)[0] == raising:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_sampling(flaky, vam.ctx()))
    assert vam.scale == 1.0
    assert not vam.driven()


def test_the_scale_is_put_back_when_the_restore_never_lands() -> None:
    vam = SampleVaM()
    vam.faults.add("no_restore")
    assert run(vam)["passed"] is False
    assert vam.scale == 1.0


def test_a_failed_start_waits_for_no_restore() -> None:
    vam = SampleVaM()
    vam.errs.add("vam_core_motion#1")
    run(vam)
    motions = [c for c in vam.calls if c == "vam_core_motion"]
    assert len(motions) == 2  # the start and the stop: no polling for a restore that cannot come


def test_after_the_checks_raised_no_settle_drive_is_started() -> None:
    # The settle measurement belongs to a run that got that far; after an exception it would only
    # move the scale again while the error is on its way out.
    vam = SampleVaM()
    starts: list[dict[str, Any]] = []

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if dispatched(name, args)[0] == "vam_core_wait_until":
            raise RuntimeError("transport dropped")
        if name == "vam_core_motion" and args.get("mode") == "start":
            starts.append(args)
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_sampling(flaky, vam.ctx()))
    assert len(starts) == 1
    assert vam.scale == 1.0


def test_the_settle_drive_outlasts_a_slow_round_trip() -> None:
    # The watch must start while the short drive is still moving the value; one simulated second
    # was within one slow round trip (review M7).
    assert smoke.SETTLE_DRIVE_S >= 3.0
