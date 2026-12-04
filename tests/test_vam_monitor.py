# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The launch-time monitor: records a run, and with limits stops it (spec 2026-11-20, Task 3).

Started through `vam_process launch {monitor: {...}}`, persisted in the lease's `vam` block, run by
the hub. Every rule here runs against injected memory and process effects and a real (tmp)
lease file. Each tick runs in a worker thread (review I4), so the waits here poll on time.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.lease_reads import unreadable_here
from tests.test_vam_process import FakeOS
from vam_mcp import lease
from vam_mcp.vam_memory import FILETIME_EPOCH_OFFSET, MemoryOps
from vam_mcp.vam_monitor import GIB, STOP_RETRY_READINGS, TRIP_STREAK, VamMonitor
from vam_mcp.vam_process import ProcessOps

ME = "claude:111"
PID = 5000
LAUNCH_EPOCH = 1_800_000_000.0
STARTED = int(LAUNCH_EPOCH * 10_000_000) + FILETIME_EPOCH_OFFSET
NOW = datetime(2027, 1, 15, 8, 0, 0, tzinfo=UTC)
SYS = {
    "commitBytes": 20 * GIB,
    "commitPeakBytes": 21 * GIB,
    "commitLimitBytes": 64 * GIB,
    "physicalTotalBytes": 32 * GIB,
    "availableBytes": 12 * GIB,
}


class Rig:
    def __init__(self, root: Path, private_gib: Sequence[float | None], **monitor: float) -> None:
        self.root = root
        self.lease_file = root / "claude_coord" / "vam_lease.json"
        self.lock_file = self.lease_file.with_name(self.lease_file.name + ".lock")
        self.fake = FakeOS(running={PID: "VaM.exe"}, started={PID: STARTED})
        self.private = list(private_gib)
        self.available: list[float] | None = None
        self.responding: bool | None = True
        self.reads = 0
        self.sys_reads = 0
        self.t = LAUNCH_EPOCH + 10.0
        self.holds = 0
        self.releases = 0
        self.exit_after_reads: int | None = None
        self.terminate_raises = False
        #: The read count at each stop attempt, taken in the tick's thread -- a test that read
        #: `self.reads` after seeing the stop raced the ticks still running (a flake under load).
        self.reads_at_stop: list[int] = []
        #: Called (in the tick's thread) after reading N, so a test changes the world at an exact
        #: point between ticks instead of racing them.
        self.after_read: Callable[[int], None] | None = None
        #: Called (in the trip's thread) as each log is copied -- the window between the two
        #: lease-locked checks of a trip.
        self.on_copy: Callable[[], None] | None = None
        self.events = self.fake.events
        (root / "logs").mkdir(parents=True, exist_ok=True)
        (root / "logs" / "vam_mcp_launch.log").write_text("log", encoding="utf-8")
        doc = lease.empty_doc()
        doc["vam"] = {
            "pid": PID,
            "launched_by": ME,
            "started": STARTED,
            "log": str(root / "logs" / "vam_mcp_launch.log"),
            "monitor": dict(monitor),
        }
        self.lease_file.parent.mkdir(parents=True, exist_ok=True)
        lease.write_doc(self.lease_file, doc)

    def memory(self) -> MemoryOps:
        def proc(pid: int) -> dict[str, int] | None:
            i = min(self.reads, len(self.private) - 1)
            self.reads += 1
            if self.exit_after_reads is not None and self.reads >= self.exit_after_reads:
                self.fake.running.pop(PID, None)
            if self.after_read is not None:
                self.after_read(self.reads)
            v = self.private[i]
            if v is None:
                return None
            return {
                "privateBytes": int(v * GIB),
                "peakPrivateBytes": int(v * GIB) + 1,  # the OS's own peak, kept apart (M4)
                "workingSetBytes": int(v * GIB),
                "peakWorkingSetBytes": int(v * GIB),
                "pageFaults": 1,
            }

        def system() -> dict[str, int]:
            out = dict(SYS)
            if self.available is not None:
                i = min(self.sys_reads, len(self.available) - 1)
                out["availableBytes"] = int(self.available[i] * GIB)
            self.sys_reads += 1
            return out

        return MemoryOps(proc, system, lambda: None, lambda pid: self.responding)

    def process(self) -> ProcessOps:
        base = self.fake.ops()

        def copy(src: Path, dst: Path) -> None:
            self.events.append(f"copy {src.name}")
            self.events.append(f"locked {self.lock_file.exists()}")
            shutil.copy2(src, dst)
            if self.on_copy is not None:
                self.on_copy()

        def terminate(pid: int) -> None:
            if self.terminate_raises:
                self.events.append("terminate raised")
                raise RuntimeError("taskkill timed out")
            self.reads_at_stop.append(self.reads)
            base.terminate(pid)

        return ProcessOps(
            vam_pids=base.vam_pids,
            is_vam=base.is_vam,
            started=base.started,
            launch=base.launch,
            terminate=terminate,
            copy=copy,
        )

    def hold(self) -> Callable[[], None]:
        self.holds += 1

        def release() -> None:
            self.releases += 1

        return release

    def now(self) -> float:
        self.t += 1.0
        return self.t

    def monitor(self, memory: MemoryOps | None = None) -> VamMonitor:
        return VamMonitor(
            vam_root=self.root,
            lease_file=self.lease_file,
            memory=memory if memory is not None else self.memory(),
            process=self.process(),
            now=self.now,
            sleep=_yield,
            hold=self.hold,
            temp_dir=None,
            clock=lambda: NOW,
            alive=lambda pid: pid in (111, 222),
            block_sleep=lambda s: None,
        )

    def doc(self) -> dict[str, Any]:
        """The lease, read STRICTLY: an unreadable read raises `LeaseError` (G-042). The lenient
        `read_doc` turned a read that met a tick's write into an empty doc, so a poll indexing
        `["vam"]["monitor"]` raised KeyError on timing alone."""
        return lease.read_doc_strict(self.lease_file)


async def _yield(_s: float) -> None:
    await asyncio.sleep(0)


async def _until(cond: Callable[[], bool], seconds: float = 30.0) -> None:
    """Poll `cond` on time. An unreadable lease (`LeaseError`: a read that met a tick's write) is
    "not yet" (G-042); anything else `cond` raises, such as a KeyError from a READABLE doc
    without the key, fails at once."""
    deadline = time.monotonic() + seconds
    unreadable = 0
    last: lease.LeaseError | None = None
    while time.monotonic() < deadline:
        try:
            if cond():
                return
            last = None  # this attempt read fine: the condition was simply False
        except lease.LeaseError as exc:
            unreadable += 1
            last = exc
        await asyncio.sleep(0.001)
    why = f" ({unreadable} unreadable read{'s' if unreadable != 1 else ''})" if unreadable else ""
    if last is not None:
        raise AssertionError(f"condition never became true{why}; the last read failed") from last
    raise AssertionError(f"condition never became true{why}")


async def _run_reads(m: VamMonitor, rig: Rig, reads: int) -> None:
    assert m.resume()
    await _until(lambda: rig.reads >= reads)
    await m.stop()


def _state(m: VamMonitor) -> dict[str, Any]:
    state = m.state()
    assert state is not None
    return state


async def test_record_only_monitor_keeps_the_curve_and_never_stops(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [10, 20, 30, 40])
    m = rig.monitor()
    assert m.resume(fresh=True)
    await _until(lambda: rig.reads >= 6)
    state = _state(m)
    assert state["active"] is True and state["limits"] == {}
    assert state["peak"]["privateBytes"] == 40 * GIB
    assert "resumed" not in state  # a launch started it (review M5)
    await m.stop()
    assert rig.fake.terminated == []
    assert _state(m)["active"] is False


async def test_resume_uses_a_doc_its_caller_already_read_and_reads_nothing_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # G-045 review M1: the router reads the lease in a worker thread after a launch, because a
    # read can wait out the replace window and resume has to run on the event loop.
    from tests.lease_reads import unreadable_here

    rig = Rig(tmp_path, [10, 20, 30, 40])
    m = rig.monitor()
    doc = lease.read_doc_strict(rig.lease_file)
    met = unreadable_here(monkeypatch, rig.lease_file, reads=1_000_000)
    assert m.resume(fresh=True, doc=doc)
    assert met == []  # it never touched the file
    await m.stop()


async def test_it_records_past_600_seconds_with_a_capped_curve_and_exact_peaks(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, [1.0] * 400 + [9.0] + [1.0] * 500)
    m = rig.monitor()
    await _run_reads(m, rig, 900)
    state = _state(m)
    assert state["readings"] >= 900
    assert state["peak"]["privateBytes"] == 9 * GIB  # the peak was 500 readings ago
    assert len(state["curve"]) == 600


async def test_two_readings_over_do_not_trip_three_do(tmp_path: Path) -> None:
    assert TRIP_STREAK == 3
    rig = Rig(tmp_path, [30, 30, 10, 30, 30, 30], maxPrivateGiB=28.0)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.fake.terminated != [])
    assert rig.reads == 6  # not after reading 2: the 10 in between reset the streak


async def test_each_limit_keeps_its_own_streak(tmp_path: Path) -> None:
    # Review M2: private over on readings 1,3,5 and available under on 2,4,6 is "some limit over"
    # on every reading -- but no ONE limit was over three times in a row, so nothing trips.
    rig = Rig(tmp_path, [30, 5] * 10, maxPrivateGiB=28.0, minAvailableGiB=2.0)
    rig.available = [10, 1] * 10
    m = rig.monitor()
    await _run_reads(m, rig, 12)
    assert rig.fake.terminated == []


async def test_responding_false_never_trips(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [5.0] * 20, maxPrivateGiB=28.0)
    rig.responding = False
    m = rig.monitor()
    await _run_reads(m, rig, 15)
    assert rig.fake.terminated == []


async def test_an_unreadable_reading_neither_trips_nor_resets(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [30, 30, None, None, 30, 10, 10], maxPrivateGiB=28.0)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.fake.terminated != [])
    assert rig.reads == 5  # 30, 30, (unknown), (unknown), 30 -> three over in a row


async def test_min_available_limit_trips(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [5.0] * 10, minAvailableGiB=2.0)
    rig.available = [10, 10, 1, 1, 1, 1]
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.fake.terminated != [])
    await _until(lambda: "lastRun" in rig.doc())
    last = rig.doc()["lastRun"]
    assert last["stoppedBy"] == "watchdog" and "availableBytes" in last["reason"]
    assert last["atBytes"] == 1 * GIB


async def test_a_trip_keeps_logs_first_then_stops_then_records_last_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [30.0] * 10, maxPrivateGiB=28.0)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: "lastRun" in rig.doc())
    assert rig.events.index("copy vam_mcp_launch.log") < rig.events.index("terminate")
    # Review I3: the copy ran with the lease UNLOCKED.
    assert "locked True" not in rig.events and "locked False" in rig.events
    doc = rig.doc()
    assert doc["vam"]["pid"] is None
    last = doc["lastRun"]
    assert last["stoppedBy"] == "watchdog"
    assert last["atBytes"] == 30 * GIB and last["afterS"] > 0
    folder = Path(last["logs"]["folder"])
    assert folder.name.startswith("watchdog-")
    assert last["monitor"]["peakPrivateBytes"] == 30 * GIB
    # Review M4: the OS's own peak is reported apart from the sampled one.
    assert last["monitor"]["osPeakPrivateBytes"] == 30 * GIB + 1
    # Review I5: the whole curve rides in the kept folder.
    kept = json.loads((folder / "monitor.json").read_text(encoding="utf-8"))
    assert kept["limits"] == {"maxPrivateGiB": 28.0} and len(kept["curve"]) >= TRIP_STREAK
    await _until(lambda: rig.releases == 1)
    assert rig.holds == 1


async def test_a_stop_that_does_not_take_is_reported_and_retried_on_a_backoff(
    tmp_path: Path,
) -> None:
    # Review I2: an elevated VaM survives the kill. The monitor says so, keeps watching, copies the
    # logs ONCE, and tries again only after STOP_RETRY_READINGS more readings.
    rig = Rig(tmp_path, [30.0] * 200, maxPrivateGiB=28.0)
    rig.fake.kill_fails = True
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: len(rig.fake.terminated) == 1)
    await _until(lambda: "stopFailed" in _state(m))
    await _until(lambda: len(rig.fake.terminated) == 2)
    first, second = rig.reads_at_stop[:2]
    assert second - first >= STOP_RETRY_READINGS
    await m.stop()
    assert sum(1 for e in rig.events if e == "copy vam_mcp_launch.log") == 1
    state = _state(m)
    assert "still running" in state["stopFailed"]["why"]
    assert state["stopFailed"]["logs"]["folder"]
    assert rig.doc()["vam"]["pid"] == PID  # the record stays: VaM is still running


async def test_a_stop_that_raises_is_recorded_not_fatal(tmp_path: Path) -> None:
    # Review C1: taskkill timing out raises; the monitor records it and keeps going.
    rig = Rig(tmp_path, [30.0] * 100, maxPrivateGiB=28.0)
    rig.terminate_raises = True
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: "stopFailed" in _state(m))
    assert "taskkill timed out" in _state(m)["stopFailed"]["why"]
    seen = rig.reads
    await _until(lambda: rig.reads >= seen + 5)
    assert _state(m)["active"] is True
    await m.stop()


async def test_an_unreadable_lease_is_retried_never_read_as_closed(tmp_path: Path) -> None:
    # Review C1 + I1: a lease the monitor cannot make sense of must neither kill the monitor nor
    # be mistaken for "the record is gone". Here a CORRUPT file, which the strict read refuses (the
    # lenient read_doc would call it free); a read that meets a replace is retried first (G-045).
    rig = Rig(tmp_path, [1.0] * 500)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.reads >= 2)
    # Under the lock, as every real writer does (G-042 review): a tick's `_persist` replaces the
    # file under it, so neither can meet that replace, nor can it overwrite the broken file.
    with lease.locked(rig.lease_file):
        good = rig.lease_file.read_text(encoding="utf-8")
        rig.lease_file.write_text("{ not json", encoding="utf-8")
    await _until(lambda: _state(m).get("error", {}).get("consecutive", 0) >= 3)
    assert _state(m)["active"] is True and rig.releases == 0
    with lease.locked(rig.lease_file):
        rig.lease_file.write_text(good, encoding="utf-8")
    await _until(lambda: "error" not in _state(m))
    seen = rig.reads
    await _until(lambda: rig.reads > seen)
    assert _state(m)["active"] is True
    await m.stop()


async def test_a_trip_never_kills_a_reused_pid(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [30.0] * 10, maxPrivateGiB=28.0)
    memory = rig.memory()

    def reused_after_second(pid: int) -> Mapping[str, int] | None:
        out = memory.process_memory(pid)
        if rig.reads == 2:
            rig.fake.started[PID] = STARTED + 1  # the pid belongs to another process from now on
        return out

    m = rig.monitor(
        MemoryOps(
            reused_after_second, memory.system_memory, memory.pagefile_in_use, memory.responding
        )
    )
    assert m.resume()
    await _until(lambda: _state(m)["active"] is False)
    assert rig.fake.terminated == [] and rig.reads == 2


async def test_no_stop_under_a_human_lease_lapsed_included_then_trips_after_release(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, [30.0] * 40, maxPrivateGiB=28.0)
    doc = rig.doc()
    beat = lease.iso(NOW - timedelta(hours=5))  # LAPSED: still the user's (as close treats it)
    doc["holder"] = {
        "session": "human",
        "pid": None,
        "kind": "human",
        "label": "user at VaM",
        "via": "vam-mcp",
        "acquired_utc": beat,
        "heartbeat_utc": beat,
        "expires_utc": lease.iso(NOW - timedelta(hours=1)),
    }
    lease.write_doc(rig.lease_file, doc)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.reads >= 10)
    assert rig.fake.terminated == []
    assert "trippedUnderHumanLease" in _state(m)
    assert not any(e.startswith("copy") for e in rig.events)  # no logs kept for a held VaM
    # Under the lock, as every real writer does: the monitor's tick thread writes the same
    # file, and two unlocked writers collide on its shared `.tmp` (seen as a PermissionError).
    with lease.locked(rig.lease_file):
        doc = rig.doc()
        doc["holder"] = None  # the user lets go
        lease.write_doc(rig.lease_file, doc)
    seen = rig.reads
    await _until(lambda: rig.fake.terminated != [])
    assert rig.reads - seen >= TRIP_STREAK


def _human() -> dict[str, Any]:
    beat = lease.iso(NOW)
    return {
        "session": "human",
        "pid": None,
        "kind": "human",
        "label": "user at VaM",
        "via": "vam-mcp",
        "acquired_utc": beat,
        "heartbeat_utc": beat,
        "expires_utc": lease.iso(NOW + timedelta(hours=1)),
    }


async def test_nothing_counts_toward_a_trip_while_the_user_holds_vam(tmp_path: Path) -> None:
    # Exact count: tripped (blocked) at reading 3; the user lets go during reading 10, whose tick
    # had already seen the hold; readings 11, 12, 13 are the TRIP_STREAK fresh ones.
    rig = Rig(tmp_path, [30.0] * 40, maxPrivateGiB=28.0)
    doc = rig.doc()
    doc["holder"] = _human()
    lease.write_doc(rig.lease_file, doc)

    def release(n: int) -> None:
        if n == 10:
            d = rig.doc()
            d["holder"] = None
            lease.write_doc(rig.lease_file, d)

    rig.after_read = release
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.fake.terminated != [])
    assert rig.reads == 13


async def test_the_user_taking_vam_while_the_logs_are_copied_stops_nothing(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, [30.0] * 10, maxPrivateGiB=28.0)

    def take() -> None:
        with lease.locked(rig.lease_file):
            d = rig.doc()
            d["holder"] = _human()
            lease.write_doc(rig.lease_file, d)

    rig.on_copy = take
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.reads >= 8)
    await m.stop()
    assert rig.fake.terminated == []


async def test_a_pid_reused_while_the_logs_are_copied_is_not_killed(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [30.0] * 10, maxPrivateGiB=28.0)

    def reuse() -> None:
        rig.fake.started[PID] = STARTED + 3  # VaM exited; Windows gave its pid to another program

    rig.on_copy = reuse
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: _state(m)["active"] is False)
    assert rig.fake.terminated == []


async def test_vam_exiting_ends_the_monitor_and_keeps_its_peaks(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [4.0, 6.0, 5.0, 5.0])
    rig.exit_after_reads = 3
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: "lastRun" in rig.doc())
    last = rig.doc()["lastRun"]
    assert last["exited"] is True and last["monitor"]["peakPrivateBytes"] == 6 * GIB
    assert rig.doc()["vam"]["pid"] == PID  # the record stays, so close {keepLogs} still works
    await _until(lambda: rig.releases == 1)


async def test_a_replaced_record_ends_the_old_monitor(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [30.0] * 50, maxPrivateGiB=28.0)

    def replace(n: int) -> None:
        if n == 1:
            doc = rig.doc()
            doc["vam"] = {"pid": 6000, "launched_by": "claude:222", "started": STARTED + 5}
            lease.write_doc(rig.lease_file, doc)

    rig.after_read = replace
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.releases == 1)
    assert rig.fake.terminated == [] and rig.reads == 1


async def test_a_close_made_elsewhere_gets_the_monitors_figures(tmp_path: Path) -> None:
    # Review M19: the CLI (or another hub) closed VaM and wrote lastRun without this monitor's
    # figures; the monitor adds them as it ends.
    rig = Rig(tmp_path, [7.0] * 50)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.reads >= 3)
    with lease.locked(rig.lease_file):
        doc = rig.doc()
        doc["vam"] = {"pid": None, "launched_by": None}
        doc["lastRun"] = {"closedUtc": lease.iso(NOW), "pid": PID, "vamWasRunning": True}
        lease.write_doc(rig.lease_file, doc)
    await _until(lambda: rig.releases == 1)
    assert rig.doc()["lastRun"]["monitor"]["peakPrivateBytes"] == 7 * GIB


async def test_a_new_run_is_never_touched_by_the_old_runs_task(tmp_path: Path) -> None:
    # Review M1: resuming onto a new run cancels the old task; its cleanup must not mark the NEW
    # run inactive (they used to share one state dict).
    rig = Rig(tmp_path, [1.0] * 500)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.reads >= 2)
    rig.fake.running[6000] = "VaM.exe"
    rig.fake.started[6000] = STARTED + 7
    with lease.locked(rig.lease_file):  # the monitor is ticking: write as a real writer does
        doc = rig.doc()
        doc["vam"] = {**doc["vam"], "pid": 6000, "started": STARTED + 7}
        lease.write_doc(rig.lease_file, doc)
    assert m.resume(fresh=True)
    await _until(lambda: rig.releases == 1)  # the old task has finished
    state = _state(m)
    assert state["pid"] == 6000 and state["active"] is True
    await m.stop()


async def test_it_holds_the_hub_while_running_and_releases_after(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [1.0] * 5)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.holds == 1)
    assert rig.releases == 0
    rig.fake.running.pop(PID)
    await _until(lambda: rig.releases == 1)


async def test_a_tick_never_blocks_the_event_loop(tmp_path: Path) -> None:
    # Review I4: a reading that stalls (memory pressure) must not freeze every session's calls.
    # G-074: this used to sleep 50 ms and then expect the reading to have stalled. How soon the
    # tick's worker thread first runs is the OS scheduler's business: under CPU contention it was
    # 141-219 ms in 10 of 40 runs (15-31 ms otherwise), and the test failed. So it now waits for
    # the stall, bounded, and proves the point by ORDER, not by a clock: the event loop sees the
    # reading stalled while that reading is still waiting. A tick run on the loop itself could
    # only be seen once the reading had returned.
    rig = Rig(tmp_path, [1.0] * 50)
    base = rig.memory()
    gate = threading.Event()
    stalled = threading.Event()
    returned = threading.Event()

    def slow(pid: int) -> Mapping[str, int] | None:
        stalled.set()
        gate.wait(timeout=10)
        returned.set()
        return base.process_memory(pid)

    m = rig.monitor(MemoryOps(slow, base.system_memory, base.pagefile_in_use, base.responding))
    assert m.resume()
    await _until(stalled.is_set)  # polled from the event loop, which must keep running
    assert not returned.is_set()  # seen while the reading is still stalled in its thread
    gate.set()
    await m.stop()


async def test_resume_without_a_monitor_block_or_a_live_vam_does_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [1.0])
    doc = rig.doc()
    doc["vam"].pop("monitor")
    lease.write_doc(rig.lease_file, doc)
    assert rig.monitor().resume() is False
    rig2 = Rig(tmp_path / "b", [1.0])
    rig2.fake.running.pop(PID)
    assert rig2.monitor().resume() is False


async def test_resume_restarts_from_the_lease_and_reports_the_gap(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [1.0] * 30)
    doc = rig.doc()
    doc["vam"]["monitor"]["progress"] = {
        "at": LAUNCH_EPOCH + 5.0,
        "peakPrivateBytes": 3 * GIB,
        "osPeakPrivateBytes": 4 * GIB,
        "minAvailableBytes": 1 * GIB,
    }
    lease.write_doc(rig.lease_file, doc)
    m = rig.monitor()  # a fresh hub
    assert m.resume()
    await _until(lambda: rig.reads >= 1)
    state = _state(m)
    assert state["resumed"] is True and state["resumedAfter"] > 0
    assert "at least" in state["resumedNote"]
    # Review I6: every persisted summary name maps back to where it lives.
    summary = m.summary()
    assert summary is not None
    assert summary["peakPrivateBytes"] >= 3 * GIB
    assert summary["osPeakPrivateBytes"] >= 4 * GIB
    assert summary["minAvailableBytes"] == 1 * GIB
    await m.stop()


async def test_resume_without_persisted_progress_says_the_gap_is_unknown(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [1.0] * 30)
    m = rig.monitor()
    assert m.resume()
    state = _state(m)
    assert state["resumed"] is True and state["resumedAfter"] is None
    await m.stop()


async def test_progress_is_persisted_for_a_restarted_hub(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [2.0] * 50)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: "progress" in rig.doc()["vam"]["monitor"])
    await m.stop()
    progress = rig.doc()["vam"]["monitor"]["progress"]
    assert progress["peakPrivateBytes"] == 2 * GIB and progress["at"] > LAUNCH_EPOCH


async def test_a_poll_that_meets_a_replace_waits_instead_of_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # G-042 (seen once under load): the poll read the lease while a tick's `_persist` replaced it,
    # the lenient reader turned the failed read into an empty doc, and `["monitor"]` raised.
    rig = Rig(tmp_path, [2.0] * 50)
    m = rig.monitor()
    assert m.resume()  # reads the lease on this thread: arm the fault after it
    met = unreadable_here(monkeypatch, rig.lease_file, reads=1)
    await _until(lambda: "progress" in rig.doc()["vam"]["monitor"])
    assert met == [rig.lease_file]  # the fault was really met: without it this proves nothing
    await m.stop()


async def test_a_poll_of_a_readable_doc_without_the_key_fails_at_once(tmp_path: Path) -> None:
    # The other half of G-042: only an UNREADABLE read is "not yet". A writer that published the
    # doc without `vam.monitor` would be a product bug, and the poll must say so, not wait it out.
    rig = Rig(tmp_path, [1.0])
    doc = rig.doc()
    doc["vam"].pop("monitor")
    lease.write_doc(rig.lease_file, doc)
    with pytest.raises(KeyError, match="monitor"):
        await _until(lambda: "progress" in rig.doc()["vam"]["monitor"], seconds=2.0)


async def test_a_poll_of_a_lease_that_stays_unreadable_fails_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # "Not yet" is bounded: a lease that never reads still fails, naming the read that failed.
    rig = Rig(tmp_path, [1.0])
    # G-045 review n8: since then each read waits out the replace window first (1 s on Windows);
    # a short one keeps this poll a 0.2 s poll.
    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 0.01)
    unreadable_here(monkeypatch, rig.lease_file, reads=1_000_000)
    with pytest.raises(
        AssertionError, match=r"\(\d+ unreadable reads?\); the last read failed"
    ) as err:
        await _until(lambda: "progress" in rig.doc()["vam"]["monitor"], seconds=0.2)
    assert isinstance(err.value.__cause__, lease.LeaseError)


async def test_resume_is_idempotent(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [1.0] * 30)
    m = rig.monitor()
    assert m.resume() and m.resume()
    await _until(lambda: rig.reads >= 3)
    assert rig.holds == 1
    await m.stop()


async def test_summary_and_detail_only_for_their_own_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path, [1.0] * 30)
    m = rig.monitor()
    assert m.resume()
    await _until(lambda: rig.reads >= 2)
    assert m.summary_for(PID, STARTED) is not None
    assert m.summary_for(PID, STARTED + 1) is None
    assert m.detail_for(6000, STARTED) is None
    detail = m.detail_for(PID, STARTED)
    assert detail is not None and detail["curve"] and detail["limits"] == {}
    await m.stop()


@pytest.mark.parametrize(
    "bad",
    [
        {"maxPrivateGiB": 0},
        {"minAvailableGiB": -1},
        {"x": 1},
        {"maxPrivateGiB": True},
        {"maxPrivateGiB": float("nan")},
        {"maxPrivateGiB": float("inf")},
    ],
)
def test_limits_are_validated(bad: dict[str, Any]) -> None:
    from vam_mcp.vam_monitor import validate_limits

    with pytest.raises(ValueError):
        validate_limits(bad)


async def test_a_pid_reused_between_the_reading_and_the_stop_is_not_killed(tmp_path: Path) -> None:
    # The loop checks the process before it reads; the STOP re-checks pid + creation time under the
    # lease lock, because VaM can exit -- and Windows reuse its pid -- between the two.
    rig = Rig(tmp_path, [30.0] * 10, maxPrivateGiB=28.0)
    memory = rig.memory()

    def reused_on_third(pid: int) -> dict[str, int] | None:
        out = memory.process_memory(pid)
        if rig.reads >= TRIP_STREAK:
            rig.fake.started[PID] = STARTED + 99  # another process now has the pid
        return None if out is None else dict(out)

    m = rig.monitor(
        MemoryOps(reused_on_third, memory.system_memory, memory.pagefile_in_use, memory.responding)
    )
    assert m.resume()
    await _until(lambda: rig.releases == 1)
    assert rig.fake.terminated == []
    assert not any(e.startswith("copy") for e in rig.events)  # another process's logs: none


async def test_stop_returns_only_after_the_tick_in_its_thread_finished(tmp_path: Path) -> None:
    # Found by a full-suite race (2026-11-20): stop() cancelled the task while a tick kept running
    # in its worker thread and wrote the lease after stop() had returned.
    rig = Rig(tmp_path, [1.0] * 50)
    base = rig.memory()
    gate = threading.Event()
    stalled = threading.Event()
    finished: list[bool] = []

    def slow(pid: int) -> Mapping[str, int] | None:
        stalled.set()
        gate.wait(timeout=5)
        out = base.process_memory(pid)
        finished.append(True)
        return out

    m = rig.monitor(MemoryOps(slow, base.system_memory, base.pagefile_in_use, base.responding))
    assert m.resume()
    await _until(stalled.is_set)
    stopping = asyncio.ensure_future(m.stop())
    await asyncio.sleep(0.05)
    assert not stopping.done()  # the tick is still in its thread
    gate.set()
    await asyncio.wait_for(stopping, 5.0)
    assert finished == [True]
