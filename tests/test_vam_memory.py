# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Hub-side VaM and system memory readings (spec 2026-11-20 vam-memory-watchdog-logs, Task 1).

The readings come from the OPERATING SYSTEM, not the bridge, so they work while VaM is hung -- the
G-029 heavy load paged for ~8 min with every bridge call timing out. The effects are injected
(`MemoryOps`), so every rule here runs with no VaM and on any OS.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from vam_mcp import vam_memory
from vam_mcp.vam_memory import FILETIME_EPOCH_OFFSET, MemoryOps, filetime_to_epoch, reading, sample

PROC = {
    "privateBytes": 12 * 2**30,
    "peakPrivateBytes": 14 * 2**30,
    "workingSetBytes": 9 * 2**30,
    "peakWorkingSetBytes": 10 * 2**30,
    "pageFaults": 123456,
}
SYS = {
    "commitBytes": 30 * 2**30,
    "commitPeakBytes": 41 * 2**30,
    "commitLimitBytes": 64 * 2**30,
    "physicalTotalBytes": 32 * 2**30,
    "availableBytes": 3 * 2**30,
}
NOW = 1_800_000_000.0
#: A VaM that started 120 s before NOW, as a Windows FILETIME (100 ns ticks since 1601).
STARTED = int((NOW - 120.0) * 10_000_000) + FILETIME_EPOCH_OFFSET


def _ops(
    proc: dict[str, int] | None = None,
    system: dict[str, int] | None = None,
    pagefile: int | None = 5 * 2**30,
    responding: bool | None = True,
) -> MemoryOps:
    return MemoryOps(
        process_memory=lambda pid: None if proc is None else dict(proc),
        system_memory=lambda: dict(SYS if system is None else system),
        pagefile_in_use=lambda: pagefile,
        responding=lambda pid: responding,
    )


def _read(pids: list[int], ops: MemoryOps) -> dict[str, Any]:
    return reading(pids, ops, started=lambda pid: STARTED, now=lambda: NOW)


def test_filetime_round_trips_to_epoch_seconds() -> None:
    assert filetime_to_epoch(STARTED) == pytest.approx(NOW - 120.0)


def test_one_vam_reading_has_every_field_in_bytes() -> None:
    r = _read([4242], _ops(proc=PROC))
    assert r["units"] == "bytes"
    assert r["process"] == {
        **PROC,
        "pid": 4242,
        "responding": True,
        "uptimeS": pytest.approx(120.0),
    }
    assert r["system"] == {**SYS, "pagefileInUseBytes": 5 * 2**30}
    assert r["unreadable"] == []
    assert isinstance(r["at"], str) and r["at"].endswith("Z")


def test_an_unreadable_figure_is_absent_and_named_never_zero() -> None:
    partial = {k: v for k, v in SYS.items() if k != "availableBytes"}
    r = _read([4242], _ops(proc=None, system=partial, pagefile=None, responding=None))
    assert r["process"] == {"pid": 4242, "uptimeS": pytest.approx(120.0)}
    assert "availableBytes" not in r["system"] and "pagefileInUseBytes" not in r["system"]
    assert set(r["unreadable"]) == {"process", "availableBytes", "pagefileInUseBytes", "responding"}
    # Never a zero standing in for "unknown".
    assert 0 not in r["system"].values()


def test_no_vam_gives_the_system_reading_and_process_null() -> None:
    r = _read([], _ops(proc=PROC))
    assert r["process"] is None
    assert r["system"]["availableBytes"] == SYS["availableBytes"]
    assert "processes" not in r


def test_two_vams_are_all_listed_with_no_guess() -> None:
    r = _read([11, 22], _ops(proc=PROC))
    assert r["process"] is None
    assert [p["pid"] for p in r["processes"]] == [11, 22]
    assert all(p["privateBytes"] == PROC["privateBytes"] for p in r["processes"])


def test_a_hung_vam_reads_responding_false() -> None:
    assert _read([7], _ops(proc=PROC, responding=False))["process"]["responding"] is False


@pytest.mark.parametrize(
    ("seconds", "hz", "bound"),
    [(121.0, 1.0, "120"), (-1.0, 1.0, "0"), (10.0, 0.2, "0.25"), (10.0, 5.0, "4")],
)
async def test_sample_bounds(seconds: float, hz: float, bound: str) -> None:
    with pytest.raises(ValueError, match=bound):
        await sample(
            lambda: [1],
            _ops(proc=PROC),
            started=lambda pid: STARTED,
            now=lambda: NOW,
            sleep=_no_sleep,
            seconds=seconds,
            hz=hz,
        )


async def _no_sleep(_s: float) -> None:
    return None


async def test_sample_reports_peaks_and_min_over_the_window() -> None:
    privates = iter([10, 30, 20])
    availables = iter([5, 1, 3])

    def proc(_pid: int) -> dict[str, int]:
        return {**PROC, "privateBytes": next(privates) * 2**30}

    def system() -> dict[str, int]:
        return {**SYS, "availableBytes": next(availables) * 2**30}

    ops = MemoryOps(proc, system, lambda: None, lambda pid: True)
    out = await sample(
        lambda: [1],
        ops,
        started=lambda pid: STARTED,
        now=lambda: NOW,
        sleep=_no_sleep,
        seconds=2.0,
        hz=1.0,
    )
    assert len(out["samples"]) == 3
    assert out["peak"]["privateBytes"] == 30 * 2**30
    assert out["min"]["availableBytes"] == 1 * 2**30
    assert out["seconds"] == 2.0 and out["hz"] == 1.0


class _Clock:
    """A clock that a reading advances (a slow OS call) and a sleep advances (the wait)."""

    def __init__(self, per_reading: float) -> None:
        self.t = NOW
        self.per_reading = per_reading
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


async def test_slow_readings_never_stretch_the_window() -> None:
    # Review M13: each reading takes 0.6 s; at 1 Hz the wait between them is the REST of the
    # second, so 3 readings still span 2 s, not 2 x (0.6 + 1) s.
    clock = _Clock(per_reading=0.6)

    def proc(_pid: int) -> dict[str, int]:
        clock.t += clock.per_reading
        return dict(PROC)

    ops = MemoryOps(proc, lambda: dict(SYS), lambda: None, lambda pid: True)
    out = await sample(
        lambda: [1],
        ops,
        started=lambda pid: STARTED,
        now=clock.now,
        sleep=clock.sleep,
        seconds=2.0,
        hz=1.0,
    )
    assert clock.slept == [pytest.approx(0.4), pytest.approx(0.4)]
    assert [round(p["t"], 3) for p in out["samples"]] == [0.6, 1.6, 2.6]


async def test_sample_keeps_each_vams_peaks_apart() -> None:
    # Review M20: two VaMs -- a peak per process, never one figure mixing both.
    def proc(pid: int) -> dict[str, int]:
        return {**PROC, "privateBytes": pid * 2**30}

    ops = MemoryOps(proc, lambda: dict(SYS), lambda: None, lambda pid: True)
    out = await sample(
        lambda: [3, 7],
        ops,
        started=lambda pid: STARTED,
        now=lambda: NOW,
        sleep=_no_sleep,
        seconds=1.0,
        hz=1.0,
    )
    assert out["peakByPid"]["3"]["privateBytes"] == 3 * 2**30
    assert out["peakByPid"]["7"]["privateBytes"] == 7 * 2**30
    assert "privateBytes" not in out["peak"]


async def test_sample_is_cancellable() -> None:
    async def slow_sleep(s: float) -> None:
        await asyncio.sleep(3600)

    task = asyncio.ensure_future(
        sample(
            lambda: [1],
            _ops(proc=PROC),
            started=lambda pid: STARTED,
            now=lambda: NOW,
            sleep=slow_sleep,
            seconds=60.0,
            hz=1.0,
        )
    )
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_real_ops_read_this_process() -> None:
    # Review M12: the private WinDLL bindings with their argtypes/restypes return real figures.
    import os

    ops = vam_memory.real_memory_ops()
    me = ops.process_memory(os.getpid())
    assert me is not None and me["privateBytes"] > 0
    assert me["peakPrivateBytes"] >= me["privateBytes"]
    system = ops.system_memory()
    assert system["commitLimitBytes"] >= system["commitBytes"] > 0
    assert system["physicalTotalBytes"] > system["availableBytes"] > 0
