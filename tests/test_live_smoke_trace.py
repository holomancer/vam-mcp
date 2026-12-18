# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-036 (spec 2026-11-27 frame-trace): the live smoke check for `vam_core_frames` `trace`.

A known sine drives the smoke Cube's root; the check must recover its peak-to-peak and period
from the CSV, see nothing off the axis and a rising clock, and find the trace's first pose where
get_transform read the controller before anything moved. It must FAIL when the file was not
written, is flat, has the wrong period, or a call errs -- and both runs are stopped either way.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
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

HEADER = "frame,t,st,sx,sy,sz,sqx,sqy,sqz,sqw,tx,ty,tz,tqx,tqy,tqz,tqw,sact,tact"
FIXTURES = ROOT / "tests" / "fixtures" / "smoke"
#: G-044: the two CSVs the live smoke wrote on main e9bc5457 (2026-11-28, ~31 fps, so VaM's 72 Hz
#: physics at 2 steps a frame ran at ~0.86 of the wall clock). The old judge measured the period on
#: `t` and failed both: 1.157 s and 1.176 s for a 1 Hz sine. On `st` both are 1.000 s.
LIVE_RUNS = {
    "trace-slow-sim-2026-11-28-run1.csv": {"wall": 1.1572, "speed": 0.8652, "sim": 4.0833},
    "trace-slow-sim-2026-11-28-run2.csv": {"wall": 1.1763, "speed": 0.8512, "sim": 3.9444},
}


def _csv(
    hz: float = 1.0,
    amp: float = 0.15,
    lag: int = 3,
    seconds: float = 4.0,
    off: float = 0.0,
    sim_rate: float = 1.0,
    sine_clock: str = "st",
    st_glitch: str = "",
    t_back: bool = False,
    phase: float = 0.0,
    st_scale: float = 1.0,
    rest: int = 0,
) -> str:
    """A trace of a sine at 60 rows per WALL second. `sim_rate` is simulated seconds per wall
    second (st = sim_rate x t); `sine_clock` says which clock the sine follows: vam_core_motion's
    is the simulated one. `st_glitch` "held" repeats one st value (float Time.time after a long
    uptime at a high frame rate), "back" steps it back once. `st_scale` writes the `st` column
    scaled (a trace that under-reports the simulated clock) while the sine keeps the true one.
    `rest` rows at the rest pose come first (the trace starts before the motion), then `seconds`
    of the sine."""
    lines = [HEADER]
    n = rest + int(seconds * 60)

    def clock(row: int) -> float:
        # Before the motion started (a rest row) the sine has not moved yet.
        row = row - rest if rest == 0 else max(row - rest, 0)
        return row / 60.0 * (sim_rate if sine_clock == "st" else 1.0)

    for i in range(n):
        t = i / 60.0
        st = t * sim_rate
        if st_glitch == "held" and i == n // 2:
            st = (i - 1) / 60.0 * sim_rate  # the sim clock did not advance on this row
        if st_glitch == "back" and i == n // 2:
            st = (i - 2) / 60.0 * sim_rate  # the sim clock stepped back
        if t_back and i == n // 2:
            t = (i - 2) / 60.0  # the wall clock stepped back
        sx = amp * math.sin(2 * math.pi * (hz * clock(i) + phase))
        tx = amp * math.sin(2 * math.pi * (hz * clock(i - lag) + phase))
        sy = 1.0 + (off if i == n // 2 else 0.0)
        st *= st_scale
        lines.append(f"{i + 100},{t},{st},{sx},{sy},0,0,0,0,1,{tx},1,0,0,0,0,1,1,1")
    return "\n".join(lines) + "\n"


def _live(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_the_summary_recovers_a_known_sine() -> None:
    s = smoke.trace_csv_summary(_csv())
    assert s["rows"] == 240
    assert abs(s["sxPeakToPeak"] - 0.30) < 0.01
    assert abs(s["periodS"] - 1.0) < 0.05
    assert abs(s["periodWallS"] - 1.0) < 0.05
    assert abs(s["physicsSpeed"] - 1.0) < 0.001
    assert abs(s["simSeconds"] - 239 / 60) < 0.001
    assert s["offAxisM"] < 0.001
    assert s["tRises"] is True
    assert s["stAdvances"] is True
    assert s["lagRows"] == 3


#: Every figure the summary reports, so an unreadable CSV is checked for all of them.
FIGURES = (
    "sxPeakToPeak",
    "offAxisM",
    "periodS",
    "periodWallS",
    "physicsSpeed",
    "simSeconds",
    "tRises",
    "stAdvances",
    "lagRows",
)


def test_an_unreadable_csv_reads_as_none_never_zero() -> None:
    for text in ("", HEADER + "\n", HEADER + "\n1,0,a,b,c\n2,0,a,b,c\n3,0,a,b,c\n"):
        s = smoke.trace_csv_summary(text)
        assert {k: s[k] for k in FIGURES} == dict.fromkeys(FIGURES)


def test_a_csv_without_the_sim_clock_is_unreadable() -> None:
    # The period is measured on `st`; a file without it (FrameTraceOps always writes one) is not
    # a trace this reader knows, so EVERY figure is None -- nothing falls back to the wall clock.
    rows = _csv().splitlines()
    text = "\n".join(",".join(c for j, c in enumerate(r.split(",")) if j != 2) for r in rows)
    s = smoke.trace_csv_summary(text + "\n")
    assert {k: s[k] for k in FIGURES} == dict.fromkeys(FIGURES)


def test_a_run_whose_clocks_did_not_move_has_no_physics_speed() -> None:
    # Three rows on one instant: a rate of 0/0 is unreadable, never 0 or a division error.
    text = HEADER + "\n" + "".join(f"{i},0,0,{i},1,0,0,0,0,1,0,1,0,0,0,0,1,1,1\n" for i in range(3))
    assert smoke.trace_csv_summary(text)["physicsSpeed"] is None


def test_a_slow_sim_keeps_the_period_on_the_sim_clock() -> None:
    # VaM at 0.85 of real time: vam_core_motion's sine is 1 Hz in SIMULATED seconds, which is
    # 1/0.85 s on the wall clock. The period is the commanded one; the wall figure is context.
    s = smoke.trace_csv_summary(_csv(sim_rate=0.85))
    assert abs(s["periodS"] - 1.0) < 0.02
    assert abs(s["periodWallS"] - 1.0 / 0.85) < 0.02
    assert abs(s["physicsSpeed"] - 0.85) < 0.001


def test_a_sine_on_the_wall_clock_is_not_the_commanded_period_when_the_sim_is_slow() -> None:
    s = smoke.trace_csv_summary(_csv(sim_rate=0.85, sine_clock="t"))
    assert abs(s["periodS"] - 0.85) < 0.02


def test_a_sim_clock_that_steps_back_does_not_advance() -> None:
    s = smoke.trace_csv_summary(_csv(st_glitch="back"))
    assert s["tRises"] is True and s["stAdvances"] is False


def test_a_sim_clock_that_holds_for_a_row_still_advances() -> None:
    # Review G-044 nit 8: st is float32 Time.time, so after hours of uptime two fast frames can
    # share a value. A held row breaks no crossing (they interpolate on x), a step back would.
    s = smoke.trace_csv_summary(_csv(st_glitch="held"))
    assert s["stAdvances"] is True
    assert abs(s["periodS"] - 1.0) < 0.05


def test_a_sim_clock_that_never_moves_does_not_advance() -> None:
    text = (
        HEADER
        + "\n"
        + "".join(f"{i},{i / 60},5,{i},1,0,0,0,0,1,0,1,0,0,0,0,1,1,1\n" for i in range(9))
    )
    s = smoke.trace_csv_summary(text)
    assert s["tRises"] is True and s["stAdvances"] is False


@pytest.mark.parametrize("name", sorted(LIVE_RUNS))
def test_the_live_csvs_give_the_commanded_sine_on_the_sim_clock(name: str) -> None:
    s = smoke.trace_csv_summary(_live(name))
    assert abs(s["periodS"] - 1.0) < 0.01
    assert abs(s["periodWallS"] - LIVE_RUNS[name]["wall"]) < 0.001
    assert abs(s["physicsSpeed"] - LIVE_RUNS[name]["speed"]) < 0.001
    assert abs(s["simSeconds"] - LIVE_RUNS[name]["sim"]) < 0.001
    assert abs(s["sxPeakToPeak"] - 0.30) < 0.001
    assert s["offAxisM"] < 0.001
    assert s["tRises"] is True and s["stAdvances"] is True


def test_a_flat_source_has_no_period_and_no_lag() -> None:
    s = smoke.trace_csv_summary(_csv(amp=0.0))
    assert s["periodS"] is None
    assert s["lagRows"] is None
    assert s["sxPeakToPeak"] == 0.0


class TraceVaM:
    def __init__(self, tmp: Path) -> None:
        self.faults: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.file = tmp / "trace.csv"
        self.sim_rate = 1.0
        #: vam_core_motion status polls before the stop, and whether the stop came.
        self.motion_polls = 0
        self.motion_stopped = False
        #: The sine's phase in cycles at the first row (negative: it starts below its centre).
        self.phase = 0.0
        #: A real CSV to hand back instead of a synthetic one; its first row is the rest pose.
        self.text: str | None = None
        #: With the "motion_ends" fault, the status poll at which the motion reports it stopped.
        self.motion_ends_at = 3
        #: The fake's wall clock (review round 5): the harness's sleeps advance it, and so do the
        #: round trips below, so the trace, the motion and the harness's clock agree on time.
        self.now = 0.0
        #: Wall seconds from the trace's start to the motion's (one round trip); the trace's rest
        #: rows are this long.
        self.start_s = 0.1
        #: Wall seconds the frames stop takes to be served (a stall on the shared link).
        self.stop_s = 0.0
        self.trace_started = 0.0
        self.max_seconds = 0.0

    def clock(self) -> float:
        return self.now

    def _amplitude(self) -> float:
        """The sine the trace records: the commanded 0.15 m unless a fault says otherwise."""
        for fault, amp in (("flat", 0.0), ("small_amplitude", 0.1), ("big_amplitude", 0.5)):
            if fault in self.faults:
                return amp
        return 0.15

    async def sleep(self, seconds: float) -> None:
        self.now += seconds

    def _rest(self) -> dict[str, str]:
        if self.text is None:
            return {"x": "0.5", "y": "1", "z": "0"}
        row = self.text.splitlines()[1].split(",")
        return {"x": row[3], "y": row[4], "z": row[5]}

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append((name, dict(args)))
        mode = args.get("mode")
        if name == "vam_core_get_state":
            return False, {"autoSimulation": "true", "frozen": "false"}
        if name == "vam_core_get_transform":
            return False, {"position": self._rest()}
        if name == "vam_core_motion":
            if mode == "start":
                self.now += self.start_s
                return "motion_errs" in self.faults, {"started": True}
            if mode == "stop":
                self.motion_stopped = True
                return False, {"running": False, "stopReason": "stopped"}
            if self.motion_stopped:
                return False, {"running": False, "restored": True}
            # The live status shape (live-shapes-posing-2026-11-16.json): `elapsed` is the
            # driver's own SIMULATED seconds, a poll every TRACE_POLL_S wall seconds.
            self.motion_polls += 1
            unreadable = (
                "motion_status_unreadable" in self.faults
                or ("motion_status_flaky" in self.faults and self.motion_polls % 2 == 0)
                # Every poll after the 70th errs: a link that went bad near the end of the run.
                or ("motion_status_tail_errs" in self.faults and self.motion_polls > 70)
            )
            if unreadable:
                return True, "[not_connected; retriable] VaM is not connected"
            elapsed = self.sim_rate * smoke.TRACE_POLL_S * self.motion_polls
            if "elapsed_under" in self.faults:
                elapsed /= 10.0  # MotionOps reports a tenth of the time its own sine ran
            if "elapsed_dead" in self.faults:
                elapsed = 0.0  # a driver that says it runs but never ticks
            if "motion_ends" in self.faults and self.motion_polls >= self.motion_ends_at:
                # MotionOps' own stop causes (tests/csharp/MotionTests.cs): grabbed, target-gone.
                # Its `elapsed` freezes at the stop (StopMotion), as here (review round 4).
                elapsed = self.sim_rate * smoke.TRACE_POLL_S * self.motion_ends_at
                return False, {
                    "running": False,
                    "stopReason": "grabbed",
                    "seconds": 6.0,
                    "elapsed": elapsed,
                }
            return False, {"running": True, "seconds": 6.0, "elapsed": elapsed}
        if name != "vam_core_frames":
            return True, f"unexpected {name}"
        if mode == "start":
            self.trace_started, self.max_seconds = self.now, float(args["maxSeconds"])
            first = self._rest()
            if "start_disagrees" in self.faults:
                first = {**first, "x": f"{float(first['x']) + 0.4:g}"}
            return "start_errs" in self.faults, {"trace": {"sourceStart": first}}
        if mode == "status":
            return False, {"running": True}
        # Review round 3: the CSV spans the wall time the harness really polled for (a poll every
        # TRACE_POLL_S), so its `st` agrees with the motion's `elapsed` as a real trace's does.
        # "truncated" writes only the first three quarters of it (a trace that lost rows). The
        # rest rows come first (review round 4), and the sine runs on while the stop is served.
        # A trace whose own maxSeconds passes ends itself there (FrameOps: max-seconds).
        self.now += self.stop_s
        self_stopped = self.now - self.trace_started > self.max_seconds
        wall = max(self.motion_polls, 1) * smoke.TRACE_POLL_S + self.stop_s
        if self_stopped:
            wall = self.max_seconds - self.start_s
        text = self.text or _csv(
            rest=round(self.start_s * 60),
            seconds=wall * 0.75 if "truncated" in self.faults else wall,
            st_scale=0.3 if "st_scaled" in self.faults else 1.0,
            amp=self._amplitude(),
            hz=2.0 if "wrong_period" in self.faults else 1.0,
            off=0.05 if "off_axis" in self.faults else 0.0,
            sim_rate=self.sim_rate,
            sine_clock="t" if "wall_clock_sine" in self.faults else "st",
            st_glitch="back" if "st_back" in self.faults else "",
            t_back="t_back" in self.faults,
            phase=self.phase,
        )
        self.file.write_text(text, encoding="utf-8")
        written = "false" if "not_written" in self.faults else "true"
        trace: dict[str, Any] = {"written": written, "absolutePath": str(self.file)}
        if "trace_lost" in self.faults:
            trace["lost"] = "SmokeCube:object"  # FrameTraceOps: an endpoint went (trace-gone)
        # FrameOps' stop reply (live-shapes-sampling-2026-11-16.json): the harness's stop says
        # "stopped"; a run that ended itself says why (max-seconds, capacity, trace-gone, ...).
        # "trace_lost" keeps "stopped": an endpoint that went as the harness stopped the run.
        ended_itself = self_stopped or "trace_self_stopped" in self.faults
        reason = "max-seconds" if ended_itself else "stopped"
        return "stop_errs" in self.faults, {"stopReason": reason, "trace": trace}


def _run(vam: TraceVaM, clock: Any = None) -> dict[str, Any]:
    ctx: dict[str, Any] = {"sleep": vam.sleep, "atom": "SmokeCube", "clock": vam.clock}
    if clock is not None:
        ctx["clock"] = clock
    result: dict[str, Any] = asyncio.run(smoke.check_frames_trace(vam.call, ctx))
    return result


def test_the_trace_check_PASSES_against_a_working_vam(tmp_path: Path) -> None:
    vam = TraceVaM(tmp_path)
    result = _run(vam)
    assert result["passed"] is True, result
    frames = [a for n, a in vam.calls if n == "vam_core_frames"]
    assert frames[0]["trace"] == {"source": "SmokeCube:control", "target": "SmokeCube:object"}
    names = [n for n, _ in vam.calls]
    # the trace starts BEFORE the motion, so its first pose is the rest pose
    assert names.index("vam_core_frames") < names.index("vam_core_motion")


@pytest.mark.parametrize(
    "fault",
    [
        "start_errs",
        "stop_errs",
        "motion_errs",
        "not_written",
        "flat",
        "small_amplitude",  # the period reads right; only the peak-to-peak can see it
        "wrong_period",
        "off_axis",
        "start_disagrees",
        "st_back",
        "t_back",
        "trace_self_stopped",
        "trace_lost",
    ],
)
def test_a_single_fault_FAILS_the_check(tmp_path: Path, fault: str) -> None:
    vam = TraceVaM(tmp_path)
    vam.faults.add(fault)
    result = _run(vam)
    assert result["passed"] is False
    # Each of these was graded and failed: none is "cannot grade".
    assert result["after"]["cannotGrade"] is None


def test_a_run_too_slow_to_show_two_periods_cannot_be_graded(tmp_path: Path) -> None:
    # Review G-044 minor 5, round 3: the run waits up to 20 wall seconds for 4 simulated ones, so
    # only a VaM below ~0.11 of real time is cut short of the 2.25 periods the period needs: at
    # 0.05 the motion has run 1 simulated second. Say so rather than "wrong period".
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.05
    result = _run(vam)
    assert result["passed"] is False
    assert result["gradeable"] is False
    assert result["action"]["end"] == "wall cap"
    reason = result["after"]["cannotGrade"]
    assert isinstance(reason, str) and "physicsSpeed 0.05" in reason
    assert "1.00 of 4 simulated s" in reason


@pytest.mark.parametrize(("sim_rate", "start_s"), [(0.01, 0.1), (0.03, 0.1), (0.115, 2.0)])
def test_a_vam_slower_still_cannot_be_graded_either(
    tmp_path: Path, sim_rate: float, start_s: float
) -> None:
    # Review round 4: at 0.01 and 0.03 the motion ran 0.2 and 0.6 simulated s, too little for the
    # sine to reach its trough (0.75 periods), so its peak-to-peak is judged only within what it
    # could have shown. At 0.115 after a slow 2 s round trip it ran 2.07 s: the trace spans 2.30 s
    # with its rest rows, but the MOTION ran under the 2.25 s the period needs, so the need is
    # judged on its own `elapsed`.
    vam = TraceVaM(tmp_path)
    vam.sim_rate, vam.start_s = sim_rate, start_s
    result = _run(vam)
    assert result["gradeable"] is False, result["after"]
    assert result["action"]["end"] == "wall cap"


@pytest.mark.parametrize(
    ("sim_rate", "fault"),
    [
        (0.03, "flat"),  # 0.6 periods: the crest (0.25) has shown, so a flat source is a defect
        (0.01, "big_amplitude"),  # never above twice the amplitude, however short the run
    ],
)
def test_a_wrong_source_in_a_very_short_run_is_a_graded_failure(
    tmp_path: Path, sim_rate: float, fault: str
) -> None:
    # Review round 5: below 0.75 periods the peak-to-peak is still bounded by what the sine must
    # have shown, so a flat or oversized source is reported, not called too short to judge.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = sim_rate
    vam.faults.add(fault)
    result = _run(vam)
    assert result["passed"] is False
    assert result["gradeable"] is True, result["after"]


@pytest.mark.parametrize("faults", [("elapsed_under",), ("elapsed_dead", "flat")])
def test_a_motion_whose_elapsed_disagrees_with_the_trace_is_a_graded_failure(
    tmp_path: Path, faults: tuple[str, ...]
) -> None:
    # Review round 5: at full speed the motion reports a tenth of its run (or nothing, from a
    # driver that never ticks). The trace's own clocks say VaM ran at real time, so "VaM ran too
    # slow" would be false: the trace spans far more simulated time than the motion says it ran.
    vam = TraceVaM(tmp_path)
    vam.faults.update(faults)
    result = _run(vam)
    assert result["action"]["end"] == "wall cap"
    assert result["passed"] is False
    assert result["gradeable"] is True, result["after"]
    assert result["after"]["simAgrees"] is False


def test_a_slow_stop_is_still_the_harness_ending_the_trace(tmp_path: Path) -> None:
    # Review round 5: a 30 s stall on the shared link before the stop is served. The trace's own
    # cap leaves room for it, so the harness's stop still ends the run, and the trace that ran on
    # through the stall agrees with the motion (the stall is measured, not assumed).
    vam = TraceVaM(tmp_path)
    vam.stop_s = 30.0
    result = _run(vam)
    assert result["passed"] is True, result["after"]


def test_a_wrong_period_read_from_a_short_run_is_a_graded_failure(tmp_path: Path) -> None:
    # Review round 6: at 0.1 the cap leaves 2 simulated s of motion, under the 2.25 the period
    # needs, but a 2 Hz sine (a frequency defect) still shows three crossings 0.5 s apart. A
    # period that was read and is wrong is a defect, not a run too short to judge.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.1
    vam.faults.add("wrong_period")
    result = _run(vam)
    assert abs(result["after"]["summary"]["periodS"] - 0.5) < 0.02
    assert result["passed"] is False
    assert result["gradeable"] is True, result["after"]


def test_the_tail_is_measured_from_the_poll_whose_reading_was_kept(tmp_path: Path) -> None:
    # Review round 6: the last 30 status polls err (the link went bad), so the motion's `elapsed`
    # is the 70th poll's. The trace ran on through those 30 polls; the time it may exceed that
    # `elapsed` by is measured from the 70th poll, so a slow VaM still reads CANNOT GRADE rather
    # than a trace that disagrees with the motion.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.1
    vam.faults.add("motion_status_tail_errs")
    result = _run(vam)
    assert result["action"]["motionElapsedS"] == pytest.approx(0.1 * 0.2 * 70)
    assert result["after"]["simAgrees"] is True
    assert result["gradeable"] is False, result["after"]


def test_a_vam_running_faster_than_real_time_is_allowed_for(tmp_path: Path) -> None:
    # If VaM's simulation ever outruns the wall clock (physicsSpeed 1.5), the 2 s before the
    # motion started hold 3 simulated seconds: the allowance scales by the run's own speed.
    vam = TraceVaM(tmp_path)
    vam.sim_rate, vam.start_s = 1.5, 2.0
    result = _run(vam)
    assert result["passed"] is True, result["after"]


def test_a_clock_that_never_moves_still_ends_the_run(tmp_path: Path) -> None:
    # A clock the sleeps do not move (a test's no-op sleep against the real clock): the poll
    # count that goes with the 20 s cap ends the run, so it never polls for 20 real seconds.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.01
    result = _run(vam, clock=lambda: 0.0)
    assert result["action"]["polls"] == 100


def test_a_slow_motion_start_is_measured_too(tmp_path: Path) -> None:
    # Review round 5: 5 s pass between the trace's start and the motion's (a busy link), so the
    # trace has 5 s of rest rows the motion's `elapsed` never counted. Measured on the harness's
    # clock, they are allowed for; the run still passes.
    vam = TraceVaM(tmp_path)
    vam.start_s = 5.0
    result = _run(vam)
    assert result["passed"] is True, result["after"]
    assert result["action"]["outsidePollsWallS"] == pytest.approx(5.2)


def test_a_trace_that_outlived_its_own_cap_FAILS(tmp_path: Path) -> None:
    # A stall longer than the headroom: the trace ended itself (max-seconds), which the check
    # cannot tell from a FrameOps defect, so it fails.
    vam = TraceVaM(tmp_path)
    vam.stop_s = 60.0
    result = _run(vam)
    assert result["action"]["stop"]["stopReason"] == "max-seconds"
    assert result["passed"] is False


def test_a_flat_source_on_a_slow_run_is_a_graded_failure(tmp_path: Path) -> None:
    # At 0.05 the motion ran a whole period, so a source that never moved is a defect to report,
    # not a run too short to judge.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.05
    vam.faults.add("flat")
    result = _run(vam)
    assert result["passed"] is False
    assert result["gradeable"] is True


def test_a_run_at_physics_speed_0_4_waits_for_its_4_simulated_seconds_and_PASSES(
    tmp_path: Path,
) -> None:
    # Review round 3: the slow speed earlier runs here saw is no longer a cannot-grade: the run
    # lasts 10 wall seconds (50 polls) and covers its two periods and more.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.4
    result = _run(vam)
    assert result["passed"] is True, result["after"]
    assert result["gradeable"] is True
    assert result["action"]["polls"] == 50


def test_a_motion_that_stopped_early_FAILS_and_is_not_called_slow(tmp_path: Path) -> None:
    # Review round 3: at full speed the motion stopped after 0.6 simulated s (a grab, a scene
    # load). The trace is short because the MOTION ended, not because VaM ran slow: a graded
    # failure, with the motion's own stop reason in the evidence.
    vam = TraceVaM(tmp_path)
    vam.faults.add("motion_ends")
    result = _run(vam)
    assert result["passed"] is False
    assert result["after"]["cannotGrade"] is None and result["gradeable"] is True
    assert result["action"]["end"] == "motion stopped"
    assert result["action"]["lastMotion"]["stopReason"] == "grabbed"
    assert result["action"]["motionElapsedS"] == pytest.approx(0.6)


def test_a_motion_that_stopped_early_FAILS_even_when_its_trace_reads_well(tmp_path: Path) -> None:
    # Stopped after 3 simulated seconds: two periods fit and the sine reads right, but the motion
    # did not run as commanded (it should have outlasted TRACE_SIM_S), so the check fails.
    vam = TraceVaM(tmp_path)
    vam.faults.add("motion_ends")
    vam.motion_ends_at = 15
    result = _run(vam)
    assert abs(result["after"]["summary"]["periodS"] - 1.0) < 0.02
    assert result["passed"] is False
    assert result["after"]["cannotGrade"] is None


def test_a_trace_whose_sim_clock_under_reports_FAILS_and_is_not_called_slow(
    tmp_path: Path,
) -> None:
    # Review round 3: the motion ran its 4 simulated seconds but `st` reads 0.3 of them (a
    # FrameTraceOps defect). That is a wrong trace, not a slow VaM.
    vam = TraceVaM(tmp_path)
    vam.faults.add("st_scaled")
    result = _run(vam)
    assert result["action"]["motionElapsedS"] == pytest.approx(4.0)
    assert result["passed"] is False
    assert result["after"]["cannotGrade"] is None
    assert result["after"]["simAgrees"] is False


def test_a_trace_that_lost_rows_FAILS_although_its_period_reads_right(tmp_path: Path) -> None:
    # The CSV spans 3 simulated seconds of a motion that ran 4: the period still reads 1.0, so
    # only the cross-check against the motion's own `elapsed` can see it.
    vam = TraceVaM(tmp_path)
    vam.faults.add("truncated")
    result = _run(vam)
    assert abs(result["after"]["summary"]["periodS"] - 1.0) < 0.02
    assert result["passed"] is False
    assert result["after"]["simAgrees"] is False


def test_a_trace_that_spans_the_motion_agrees_with_it(tmp_path: Path) -> None:
    result = _run(TraceVaM(tmp_path))
    assert result["after"]["simAgrees"] is True


def test_a_motion_whose_status_never_reads_FAILS(tmp_path: Path) -> None:
    # Without one reading of the motion's `elapsed` the trace cannot be checked against it.
    vam = TraceVaM(tmp_path)
    vam.faults.add("motion_status_unreadable")
    result = _run(vam)
    assert result["action"]["motionElapsedS"] is None
    assert result["passed"] is False
    assert result["after"]["cannotGrade"] is None
    # The evidence says why: nothing to agree with is not agreement.
    assert result["after"]["simAgrees"] is False


def test_a_status_poll_that_errs_keeps_the_last_reading(tmp_path: Path) -> None:
    # Every second poll errs, the 100th (the last, at the cap) among them: the run is judged on
    # the 99th poll's reading, not on nothing.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.05
    vam.faults.add("motion_status_flaky")
    result = _run(vam)
    assert result["action"]["polls"] == 100
    assert result["action"]["motionElapsedS"] == pytest.approx(0.05 * 0.2 * 99)
    assert result["after"]["cannotGrade"] is not None


@pytest.mark.parametrize(
    ("sim_rate", "faults", "polls"),
    [
        (1.0, (), 20),  # 4 simulated s at real time: 20 polls of 0.2 s
        (0.85, (), 24),  # the G-044 live run's speed: 4.7 wall s
        (0.5, (), 40),  # the speed earlier smoke runs here saw
        (0.1, (), 100),  # never gets there: capped at 20 wall s (100 polls)
        (1.0, ("motion_status_unreadable",), 100),  # no measurement: the cap, never a guess
        (1.0, ("motion_ends",), 3),  # the motion stopped (a grab, a scene load): no point waiting
    ],
)
def test_the_trace_runs_until_the_motion_has_run_4_simulated_seconds(
    tmp_path: Path, sim_rate: float, faults: tuple[str, ...], polls: int
) -> None:
    # G-044 review: the motion and st run on SIMULATED time, so the run lasts until the motion's
    # own `elapsed` (simulated seconds) reaches TRACE_SIM_S, measured rather than predicted.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = sim_rate
    vam.faults.update(faults)
    result = _run(vam)
    frames = [a for n, a in vam.calls if n == "vam_core_frames"]
    assert frames[0]["maxSeconds"] == 60  # the 20 s cap plus headroom: the harness stops it
    assert sum(1 for a in frames if a.get("mode") == "status") == polls
    assert result["action"]["polls"] == polls


def test_the_trace_stops_at_the_wall_clock_cap(tmp_path: Path) -> None:
    # A slow round trip: each clock read is a second later. The cap counts from before the trace
    # starts (read 0), the motion's start is read 1, the polls read 2..19 and the read at 20 is the
    # cap, so the wall clock ends the run, after 18 polls, not the motion.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.1
    ticks = iter(range(1000))
    _run(vam, clock=lambda: float(next(ticks)))
    frames = [a for n, a in vam.calls if n == "vam_core_frames"]
    assert sum(1 for a in frames if a.get("mode") == "status") == 18


@pytest.mark.parametrize(
    "fault",
    [
        "st_back",
        "start_disagrees",
        "off_axis",
        "not_written",
        "flat",
        "trace_self_stopped",
        "trace_lost",
    ],
)
def test_a_real_failure_in_a_short_run_is_not_called_cannot_grade(
    tmp_path: Path, fault: str
) -> None:
    # Review round 2: CANNOT GRADE is only for a run whose other clauses all passed; a defect
    # that run length cannot explain must not read as "VaM ran too slow".
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.05
    vam.faults.add(fault)
    result = _run(vam)
    assert result["passed"] is False
    assert result["after"]["cannotGrade"] is None


def test_the_console_line_says_cannot_grade() -> None:
    # Review round 3 (AGENTS evidence rule 8): a cannot-grade is a result, not a failure, so its
    # line does not say FAIL.
    graded = {"check": "frames trace", "passed": False, "after": {"cannotGrade": None}}
    short = {
        "check": "frames trace",
        "passed": False,
        "gradeable": False,
        "after": {"cannotGrade": "the trace spans 1.00 simulated s"},
    }
    assert smoke.result_line({"check": "x", "passed": True, "after": None}) == "PASS x"
    assert smoke.result_line(graded) == "FAIL frames trace"
    assert smoke.result_line(short) == (
        "CANNOT GRADE frames trace -- the trace spans 1.00 simulated s"
    )


def test_the_reason_does_not_repeat_the_verdict(tmp_path: Path) -> None:
    # Review round 4: the console line says CANNOT GRADE once; the reason is just the reason.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.05
    reason = _run(vam)["after"]["cannotGrade"]
    assert isinstance(reason, str) and reason.startswith("the trace spans")


def test_a_cannot_grade_does_not_fail_the_run_and_is_named() -> None:
    # Rule 8: the exit code must agree with the prose, so a run whose only non-pass could not be
    # graded passes; the check is named in the evidence so nobody reads it as a pass. The list is
    # `cannotGradeChecks`: a check's own `cannotGrade` is its reason (review round 4).
    ok = {"check": "a", "passed": True}
    short = {"check": "frames trace", "passed": False, "gradeable": False}
    bad = {"check": "b", "passed": False}
    assert smoke.run_verdict([ok, short]) == {
        "passed": True,
        "cannotGradeChecks": ["frames trace"],
    }
    assert smoke.run_verdict([ok, short, bad]) == {
        "passed": False,
        "cannotGradeChecks": ["frames trace"],
    }
    assert smoke.run_verdict([ok]) == {"passed": True, "cannotGradeChecks": []}
    assert smoke.run_verdict([bad]) == {"passed": False, "cannotGradeChecks": []}


@pytest.mark.parametrize(("extra", "code"), [((), 0), (({"check": "b", "passed": False},), 1)])
def test_the_exit_code_and_evidence_agree_with_a_cannot_grade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[dict[str, Any], ...],
    code: int,
) -> None:
    short: dict[str, Any] = {
        "check": "frames trace",
        "passed": False,
        "gradeable": False,
        "after": {"cannotGrade": "too slow"},
    }
    results: list[dict[str, Any]] = [{"check": "a", "passed": True, "after": None}, short, *extra]

    async def fake_live(_root: str, _no_scene: bool = False) -> list[dict[str, Any]]:
        return [dict(r) for r in results]

    monkeypatch.setattr(smoke, "_live", fake_live)
    out = tmp_path / "evidence.json"
    assert smoke.main(["--evidence", str(out)]) == code
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["passed"] is (code == 0)
    assert doc["cannotGradeChecks"] == ["frames trace"]
    assert "cannotGrade" not in doc
    printed = capsys.readouterr().out
    assert "CANNOT GRADE frames trace -- too slow" in printed
    assert "1 check could not be graded: frames trace" in printed


def test_a_readable_period_from_too_short_a_run_still_cannot_be_graded(tmp_path: Path) -> None:
    # Two crossings (0.05 s and 1.05 s) fit in 1.6 simulated seconds (physicsSpeed 0.08, cut
    # short by the wall cap) and read the right period, but one period's worth is no grade.
    vam = TraceVaM(tmp_path)
    vam.sim_rate, vam.phase = 0.08, -0.05
    result = _run(vam)
    assert abs(result["after"]["summary"]["periodS"] - 1.0) < 0.02
    assert result["passed"] is False
    assert result["after"]["cannotGrade"] is not None


def test_the_wall_clock_must_rise_strictly() -> None:
    # `t` is a double Stopwatch: two rows on one instant mean the trace is broken.
    assert smoke._rises([0.0, 0.1, 0.2]) is True
    assert smoke._rises([0.0, 0.1, 0.1, 0.2]) is False


def test_a_graded_run_says_nothing_about_grading(tmp_path: Path) -> None:
    result = _run(TraceVaM(tmp_path))
    assert result["passed"] is True and result["after"]["cannotGrade"] is None
    assert result["gradeable"] is True
    assert result["action"]["end"] == "simulated time reached"


def test_the_trace_check_PASSES_while_vam_runs_slow(tmp_path: Path) -> None:
    # G-044: the live failure. VaM's sim at 0.85 of real time, the sine on the sim clock.
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.85
    result = _run(vam)
    assert result["passed"] is True, result
    # Reported as context: how far behind the wall clock the simulation ran.
    assert abs(result["after"]["summary"]["physicsSpeed"] - 0.85) < 0.001


def test_a_sine_on_the_wall_clock_FAILS_when_vam_runs_slow(tmp_path: Path) -> None:
    vam = TraceVaM(tmp_path)
    vam.sim_rate = 0.85
    vam.faults.add("wall_clock_sine")
    assert _run(vam)["passed"] is False


@pytest.mark.parametrize("name", sorted(LIVE_RUNS))
def test_the_trace_check_PASSES_on_the_live_csvs(tmp_path: Path, name: str) -> None:
    vam = TraceVaM(tmp_path)
    vam.text = _live(name)
    result = _run(vam)
    assert result["passed"] is True, result["after"]


@pytest.mark.parametrize("fault", ["start_errs", "motion_errs"])
def test_both_runs_are_stopped_even_when_a_start_errs(tmp_path: Path, fault: str) -> None:
    vam = TraceVaM(tmp_path)
    vam.faults.add(fault)
    _run(vam)
    stops = [(n, a) for n, a in vam.calls if a.get("mode") == "stop"]
    assert ("vam_core_frames", {"mode": "stop"}) in stops
    assert ("vam_core_motion", {"mode": "stop"}) in stops


def test_the_check_is_in_the_sampling_family() -> None:
    assert smoke.check_frames_trace in smoke.SAMPLING_CHECKS
    assert smoke.check_frames_trace in smoke.CHECKS
