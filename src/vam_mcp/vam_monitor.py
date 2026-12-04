# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The launch-time MONITOR: records a VaM run's memory, and with limits stops it (a watchdog).

Spec: docs/superpowers/specs/2026-11-20-vam-memory-watchdog-logs-design.md (request 1, reviewed by
the performance session; builder-check rulings at its end; final-review fixes C1, I1-I6, M1-M5,
M19, M20 noted where they apply).

- Started by `vam_process launch {monitor: {...}}`; the limits live in the lease's `vam` block, so
  they belong to THAT launch and a hub that restarts mid-run resumes them (`resume`).
- Reads through the OPERATING SYSTEM every second (`vam_memory`), so it works while VaM is hung.
  Each tick runs in a worker thread: lease locks, file copies, the kill and the readings must never
  freeze the shared hub's event loop (review I4).
- One streak PER LIMIT: a limit crossed on TRIP_STREAK consecutive readings trips it. A reading
  without that limit's figure neither counts nor resets it; `responding` is never a trigger.
- On a trip: the logs are copied first, OUTSIDE the lease lock (review I3); then under the lock the
  record, the pid AND its creation time are re-checked and VaM is stopped at once. A stop that
  does not take is reported and retried on a backoff, without copying the logs again (review I2).
- Never stops VaM under a HUMAN lease (lapsed included, as `close` treats it): the trip is recorded
  once, nothing counts while the user holds VaM, and TRIP_STREAK fresh readings after they let go
  trip it normally.
- A failure inside a tick (a lease that cannot be locked or read, a process table that will not
  enumerate) is logged and recorded, and the monitor tries again next second: it never dies quietly
  (review C1). Only a POSITIVE read of a record naming another run ends it (review I1).
- While it runs it HOLDS the shared hub (its idle exit), so it outlives the session that started it.

ASCII-only.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vam_mcp import lease
from vam_mcp.procs import pid_alive
from vam_mcp.vam_memory import MemoryOps, filetime_to_epoch, reading
from vam_mcp.vam_process import ProcessOps, keep_logs

logger = logging.getLogger(__name__)

GIB = 2**30
#: Consecutive readings over a limit before it trips (3 s at 1 Hz: a one-reading spike never does).
TRIP_STREAK = 3
#: Readings kept for the curve (the peaks are exact regardless: the OS keeps its own).
CURVE_CAP = 600
#: How often the running peaks are persisted into the lease (readings), for a restarted hub.
PERSIST_EVERY = 10
#: How long to wait for a stopped VaM to be gone before saying the stop did not take.
STOP_CONFIRM_S = 5.0
#: After a stop that did not take, readings between further attempts (review I2).
STOP_RETRY_READINGS = 30
LIMIT_KEYS = ("maxPrivateGiB", "minAvailableGiB")

#: The summary's names and where each lives in the run state (review I6/M4: explicit, and the
#: sampled peaks kept apart from the operating system's own).
SUMMARY_KEYS: dict[str, tuple[str, str]] = {
    "peakPrivateBytes": ("peak", "privateBytes"),
    "peakWorkingSetBytes": ("peak", "workingSetBytes"),
    "peakCommitBytes": ("peak", "commitBytes"),
    "osPeakPrivateBytes": ("peak", "osPeakPrivateBytes"),
    "osPeakWorkingSetBytes": ("peak", "osPeakWorkingSetBytes"),
    "osCommitPeakBytes": ("peak", "osCommitPeakBytes"),
    "minAvailableBytes": ("min", "availableBytes"),
}
#: reading figure -> the run-state peak it feeds.
_PROCESS_PEAKS = {
    "privateBytes": "privateBytes",
    "workingSetBytes": "workingSetBytes",
    "peakPrivateBytes": "osPeakPrivateBytes",
    "peakWorkingSetBytes": "osPeakWorkingSetBytes",
}
_SYSTEM_PEAKS = {"commitBytes": "commitBytes", "commitPeakBytes": "osCommitPeakBytes"}


def validate_limits(limits: Mapping[str, Any]) -> dict[str, float]:
    """The monitor's limits: only LIMIT_KEYS, each a finite number > 0 (GiB). `{}` records only."""
    out: dict[str, float] = {}
    for key, value in limits.items():
        if key not in LIMIT_KEYS:
            raise ValueError(f"monitor: unknown limit {key!r} (allowed: {', '.join(LIMIT_KEYS)})")
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not value > 0
            or value != value
            or value == float("inf")
        ):
            raise ValueError(f"monitor: {key} must be a number of GiB above 0 (was {value!r})")
        out[key] = float(value)
    return out


def _same_run(record: Mapping[str, Any], pid: int, started: int) -> bool:
    return record.get("pid") == pid and record.get("started") == started


@dataclass
class _Run:
    """One monitored run. Its task touches only THIS object (review M1)."""

    pid: int
    started: int
    limits: dict[str, float]
    launch_epoch: float
    state: dict[str, Any] = field(default_factory=dict)
    curve: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=CURVE_CAP))
    streaks: dict[str, int] = field(default_factory=dict)
    last_stop_attempt: int | None = None


class VamMonitor:
    """One per hub: VaM is a single instance, so one run is monitored at a time."""

    def __init__(
        self,
        *,
        vam_root: Path,
        lease_file: Path,
        memory: MemoryOps,
        process: ProcessOps,
        now: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        hold: Callable[[], Callable[[], None]],
        temp_dir: Path | None,
        clock: lease.Clock = lease.utc_now,
        alive: lease.PidAlive = pid_alive,
        block_sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.vam_root = vam_root
        self.lease_file = lease_file
        self.memory = memory
        self.process = process
        self.now = now
        self.sleep = sleep
        self.hold = hold
        self.temp_dir = temp_dir
        self.clock = clock
        self.alive = alive
        self.block_sleep = block_sleep
        self._lock = threading.Lock()
        self._task: asyncio.Task[None] | None = None
        self._inflight: asyncio.Future[bool] | None = None
        self._run: _Run | None = None

    # -- public -------------------------------------------------------------------------------

    def resume(self, *, fresh: bool = False, doc: Mapping[str, Any] | None = None) -> bool:
        """Monitor the run the lease records, when it names a live VaM (pid AND creation time) with
        a `monitor` block. Idempotent. ``fresh``: a launch just started it; otherwise (a hub start)
        the state says it RESUMED, with the gap when the lease knows it (review M5). ``doc``: the
        lease as a caller already read it strictly, off the event loop this must run on (a read
        can wait out the replace window, G-045 M1); None reads it here."""
        source = doc if doc is not None else lease.read_doc_strict(self.lease_file)
        record = source.get("vam")
        if not isinstance(record, Mapping):
            return False
        pid, started, limits = record.get("pid"), record.get("started"), record.get("monitor")
        if type(pid) is not int or type(started) is not int or not isinstance(limits, Mapping):
            return False
        if not self.process.is_vam(pid) or self.process.started(pid) != started:
            return False
        current = self._run
        if (
            current is not None
            and (current.pid, current.started) == (pid, started)
            and self._task is not None
            and not self._task.done()
        ):
            return True
        if self._task is not None and not self._task.done():
            self._task.cancel()  # its finally touches only its own _Run (review M1)
        run = _Run(
            pid=pid,
            started=started,
            limits={k: float(v) for k, v in limits.items() if k in LIMIT_KEYS},
            launch_epoch=filetime_to_epoch(started),
        )
        run.state = {
            "active": True,
            "pid": pid,
            "started": started,
            "limits": dict(run.limits),
            "readings": 0,
            "peak": {},
            "min": {},
        }
        if not fresh:
            self._carry_progress(run, limits.get("progress"))
        with self._lock:
            self._run = run
        self._task = asyncio.get_running_loop().create_task(self._watch(run))
        return True

    def current_run(self) -> tuple[int, int] | None:
        run = self._run
        return None if run is None else (run.pid, run.started)

    def state(self) -> dict[str, Any] | None:
        """What `status` shows: active, the run, limits, peaks, the minimum available, the curve."""
        run = self._run
        if run is None:
            return None
        with self._lock:
            out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in run.state.items()}
            out["curve"] = list(run.curve)
        return out

    def detail(self) -> dict[str, Any] | None:
        """The full record for `monitor.json`: the summary plus the whole curve and the limits."""
        run = self._run
        summary = self.summary()
        if run is None or summary is None:
            return None
        with self._lock:
            return {**summary, "limits": dict(run.limits), "curve": list(run.curve)}

    def summary_for(self, pid: object, started: object) -> dict[str, Any] | None:
        """The summary only when this monitor's run IS (pid, started) -- never another run's."""
        run = self._run
        if run is None or (run.pid, run.started) != (pid, started):
            return None
        return self.summary()

    def detail_for(self, pid: object, started: object) -> dict[str, Any] | None:
        run = self._run
        if run is None or (run.pid, run.started) != (pid, started):
            return None
        return self.detail()

    def summary(self) -> dict[str, Any] | None:
        """The compact summary `close` returns and `lastRun` keeps (SUMMARY_KEYS names)."""
        run = self._run
        if run is None:
            return None
        with self._lock:
            out: dict[str, Any] = {
                "pid": run.pid,
                "started": run.started,
                "readings": run.state.get("readings", 0),
                "durationS": run.state.get("durationS", 0.0),
                "curveTail": list(run.curve)[-10:],
            }
            for name, (bucket, key) in SUMMARY_KEYS.items():
                value = run.state.get(bucket, {}).get(key)
                if isinstance(value, int):
                    out[name] = value
        return out

    async def stop(self) -> None:
        """Cancel the running task (hub shutdown). The lease keeps the limits for the next hub."""
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        # A tick already in its worker thread finishes its lease write before stop() returns.
        inflight = self._inflight
        if inflight is not None and not inflight.done():
            with contextlib.suppress(Exception):
                await asyncio.wait({inflight})

    def cancel(self) -> None:
        """Cancel without waiting (a synchronous caller replacing this monitor)."""
        if self._task is not None and not self._task.done():
            self._task.cancel()

    # -- internals ----------------------------------------------------------------------------

    def _carry_progress(self, run: _Run, progress: object) -> None:
        """A hub that restarted mid-run: carry the persisted peaks and say how long the gap was."""
        run.state["resumed"] = True
        if not isinstance(progress, Mapping):
            run.state["resumedAfter"] = None
            run.state["resumedNote"] = "no progress was persisted yet: the gap is unknown"
            return
        at = progress.get("at")
        if isinstance(at, int | float):
            run.state["resumedAfter"] = round(max(0.0, self.now() - float(at)), 3)
            run.state["resumedNote"] = "at least: progress is persisted every 10 readings"
        for name, (bucket, key) in SUMMARY_KEYS.items():
            value = progress.get(name)
            if isinstance(value, int) and not isinstance(value, bool):
                run.state[bucket][key] = value

    def _take(self, run: _Run, r: Mapping[str, Any]) -> None:
        raw = r.get("process")
        proc: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        system: Mapping[str, Any] = r.get("system") or {}
        point: dict[str, Any] = {"at": r.get("at")}
        with self._lock:
            s = run.state
            s["readings"] += 1
            s["durationS"] = round(self.now() - run.launch_epoch, 3)
            for figure, key in _PROCESS_PEAKS.items():
                v = proc.get(figure)
                if isinstance(v, int):
                    s["peak"][key] = max(s["peak"].get(key, v), v)
                    if figure in ("privateBytes", "workingSetBytes"):
                        point[figure] = v
            for figure, key in _SYSTEM_PEAKS.items():
                v = system.get(figure)
                if isinstance(v, int):
                    s["peak"][key] = max(s["peak"].get(key, v), v)
            v = system.get("availableBytes")
            if isinstance(v, int):
                s["min"]["availableBytes"] = min(s["min"].get("availableBytes", v), v)
                point["availableBytes"] = v
            run.curve.append(point)

    def _verdicts(self, run: _Run, r: Mapping[str, Any]) -> dict[str, tuple[bool, str, int]]:
        """Per limit: (over?, reason, value), only for limits whose figure the reading has."""
        raw = r.get("process")
        proc: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        system: Mapping[str, Any] = r.get("system") or {}
        out: dict[str, tuple[bool, str, int]] = {}
        if "maxPrivateGiB" in run.limits:
            v = proc.get("privateBytes")
            if isinstance(v, int):
                limit = run.limits["maxPrivateGiB"]
                out["maxPrivateGiB"] = (
                    v > limit * GIB,
                    f"privateBytes over maxPrivateGiB {limit:g}",
                    v,
                )
        if "minAvailableGiB" in run.limits:
            v = system.get("availableBytes")
            if isinstance(v, int):
                limit = run.limits["minAvailableGiB"]
                out["minAvailableGiB"] = (
                    v < limit * GIB,
                    f"availableBytes under minAvailableGiB {limit:g}",
                    v,
                )
        return out

    def _human_holds(self, doc: Mapping[str, Any]) -> bool:
        holder = doc.get("holder")
        return isinstance(holder, Mapping) and holder.get("kind") == "human"

    def _persist(self, run: _Run) -> None:
        summary = self.summary() or {}
        with lease.locked(self.lease_file):
            doc = lease.read_doc_strict(self.lease_file)
            record = doc.get("vam")
            if not isinstance(record, dict) or not _same_run(record, run.pid, run.started):
                return
            monitor = record.get("monitor")
            if not isinstance(monitor, dict):
                return
            progress: dict[str, Any] = {"at": self.now()}
            progress.update({k: summary[k] for k in SUMMARY_KEYS if k in summary})
            if "stopFailed" in run.state:
                monitor["stopFailed"] = run.state["stopFailed"]
            monitor["progress"] = progress
            lease.write_doc(self.lease_file, doc)

    def _end(self, run: _Run, extra: Mapping[str, Any]) -> None:
        """Write `lastRun` for this run (when the record still names it)."""
        with lease.locked(self.lease_file):
            doc = lease.read_doc_strict(self.lease_file)
            record = doc.get("vam")
            if not isinstance(record, Mapping) or not _same_run(record, run.pid, run.started):
                return
            last: dict[str, Any] = {
                "closedUtc": lease.iso(self.clock()),
                "pid": run.pid,
                "launchedBy": record.get("launched_by"),
                **extra,
            }
            summary = self.summary()
            if summary is not None:
                last["monitor"] = summary
            doc["lastRun"] = last
            if extra.get("stoppedBy"):
                doc["vam"] = {"pid": None, "launched_by": None}
                current = doc.get("generation")
                doc["generation"] = (current if isinstance(current, int) else 0) + 1
            lease.write_doc(self.lease_file, doc)

    def _merge_into_foreign_close(self, run: _Run, doc: Mapping[str, Any]) -> None:
        """Review M19: a close made elsewhere (the CLI, another hub) cleared the record without this
        monitor's figures. When its `lastRun` is THIS run and has none, add them."""
        last = doc.get("lastRun")
        if not isinstance(last, Mapping) or last.get("pid") != run.pid or "monitor" in last:
            return
        summary = self.summary()
        if summary is None:
            return
        with lease.locked(self.lease_file):
            fresh = lease.read_doc_strict(self.lease_file)
            current = fresh.get("lastRun")
            if isinstance(current, dict) and current.get("pid") == run.pid:
                current.setdefault("monitor", summary)
                lease.write_doc(self.lease_file, fresh)

    def _trip(self, run: _Run, reason: str, value: int) -> bool:
        """Logs first (outside the lock), then the stop under the lock with every check repeated.
        True when VaM was stopped. Runs in a worker thread."""
        with lease.locked(self.lease_file):
            doc = lease.read_doc_strict(self.lease_file)
            record = doc.get("vam")
            if not isinstance(record, Mapping) or not _same_run(record, run.pid, run.started):
                return False
            if not self.process.is_vam(run.pid) or self.process.started(run.pid) != run.started:
                return False  # it exited, or the pid is another process now: never kill it
            if self._human_holds(doc):
                with self._lock:
                    run.state.setdefault(
                        "trippedUnderHumanLease",
                        {"atBytes": value, "reason": reason, "at": lease.iso(self.clock())},
                    )
                return False
            snapshot = dict(record)
        logs: dict[str, Any] | None = None
        if "stopFailed" not in run.state:  # review I2: never a second copy for the same run
            try:
                logs = keep_logs(
                    self.vam_root,
                    snapshot,
                    "watchdog",
                    self.process,
                    now=self.clock,
                    temp_dir=self.temp_dir,
                    extra_json={"monitor.json": self.detail() or {}},
                )
            except Exception as exc:  # noqa: BLE001 - evidence must never block the stop (C1)
                logger.exception("vam monitor: keeping the logs failed; stopping VaM anyway")
                logs = {"error": str(exc)}
        run.last_stop_attempt = run.state.get("readings", 0)
        with lease.locked(self.lease_file):
            doc = lease.read_doc_strict(self.lease_file)
            record = doc.get("vam")
            if not isinstance(record, Mapping) or not _same_run(record, run.pid, run.started):
                return False
            if not self.process.is_vam(run.pid) or self.process.started(run.pid) != run.started:
                return False  # it exited or was reused WHILE the logs were copied
            if self._human_holds(doc):
                return False  # the user took VaM while the logs were copied
            try:
                self.process.terminate(run.pid)
            except Exception as exc:  # noqa: BLE001 - e.g. taskkill timing out (C1)
                logger.exception("vam monitor: the stop raised")
                self._stop_failed(run, f"the stop raised: {exc}", logs, locked=True)
                return False
        waited = 0.0
        while self.process.is_vam(run.pid) and waited < STOP_CONFIRM_S:
            self.block_sleep(0.25)
            waited += 0.25
        if self.process.is_vam(run.pid) and self.process.started(run.pid) == run.started:
            self._stop_failed(run, "VaM is still running after the stop (an elevated VaM?)", logs)
            return False
        self._end(
            run,
            {
                "stoppedBy": "watchdog",
                "reason": reason,
                "atBytes": value,
                "afterS": run.state.get("durationS", 0.0),
                "logs": logs,
                "vamWasRunning": True,
            },
        )
        return True

    def _stop_failed(
        self, run: _Run, why: str, logs: Mapping[str, Any] | None, *, locked: bool = False
    ) -> None:
        with self._lock:
            entry: dict[str, Any] = {"at": lease.iso(self.clock()), "why": why}
            if logs is not None:
                entry["logs"] = dict(logs)
            elif "stopFailed" in run.state and "logs" in run.state["stopFailed"]:
                entry["logs"] = run.state["stopFailed"]["logs"]
            run.state["stopFailed"] = entry
        if not locked:  # persisted so status says so after a hub restart too
            with contextlib.suppress(Exception):
                self._persist(run)

    def _tick(self, run: _Run) -> bool:
        """One second's work, in a worker thread. True when monitoring this run is over."""
        # Unreadable (after the replace window) or CORRUPT both RAISE: the tick is retried, never
        # read as "gone" (read_doc would call a corrupt file free).
        doc = lease.read_doc_strict(self.lease_file)
        current = doc.get("vam")
        if not isinstance(current, Mapping) or not _same_run(current, run.pid, run.started):
            self._merge_into_foreign_close(run, doc)
            return True  # positively closed, or another launch replaced the record
        if not self.process.is_vam(run.pid) or self.process.started(run.pid) != run.started:
            self._end(run, {"exited": True, "vamWasRunning": False})
            return True
        r = reading([run.pid], self.memory, started=self.process.started, now=self.now)
        self._take(run, r)
        verdicts = self._verdicts(run, r)
        human_after_trip = "trippedUnderHumanLease" in run.state and self._human_holds(doc)
        tripped: tuple[str, int] | None = None
        for limit, (over, reason, value) in verdicts.items():
            if human_after_trip or not over:
                run.streaks[limit] = 0
            else:
                run.streaks[limit] = run.streaks.get(limit, 0) + 1
                if run.streaks[limit] >= TRIP_STREAK and tripped is None:
                    tripped = (reason, value)
        if tripped is not None:
            readings = run.state.get("readings", 0)
            backoff = (
                "stopFailed" in run.state
                and run.last_stop_attempt is not None
                and readings - run.last_stop_attempt < STOP_RETRY_READINGS
            )
            if not backoff:
                if self._trip(run, *tripped):
                    return True
                run.streaks = {}  # TRIP_STREAK fresh readings before the next attempt
        if run.state.get("readings", 0) % PERSIST_EVERY == 0:
            self._persist(run)  # the progress, and a stopFailed, survive a hub restart
        return False

    async def _watch(self, run: _Run) -> None:
        release = self.hold()
        failures = 0
        try:
            while True:
                try:
                    # Shielded and kept: cancelling the task must not orphan a tick still running in
                    # its thread (it may be writing the lease); stop() waits for it.
                    tick = asyncio.ensure_future(asyncio.to_thread(self._tick, run))
                    self._inflight = tick
                    done = await asyncio.shield(tick)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a monitor never dies quietly (C1)
                    failures += 1
                    logger.exception("vam monitor: a tick failed (%d in a row); retrying", failures)
                    with self._lock:
                        run.state["error"] = {
                            "at": lease.iso(self.clock()),
                            "message": str(exc)[:300],
                            "consecutive": failures,
                        }
                    done = False
                else:
                    if failures:
                        failures = 0
                        with self._lock:
                            run.state.pop("error", None)
                if done:
                    return
                await self.sleep(1.0)
        finally:
            with self._lock:
                run.state["active"] = False
            release()
