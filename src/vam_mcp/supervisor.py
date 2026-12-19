# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM supervisor/watchdog: launch -> ready -> crash-detect -> capture log -> relaunch.

A standalone state machine: the hub does not run this lifecycle itself. ``vam_process`` follows its
capture-before-relaunch rule for its own launches.

VaM dies (native crashes are routine on heavy scenes) and an unattended run must recover without
losing the evidence. The lifecycle this owns:

``IDLE -> LAUNCHING -> READY`` and, on a death, ``CRASHED -> (capture the log) -> LAUNCHING ...``
up to ``max_retries``, then ``PARKED`` (escalate to a human; never a hot relaunch loop).

**Capture-before-relaunch is the load-bearing rule**: a relaunch TRUNCATES VaM's ``-logFile``, so
the crash stacktrace is destroyed by the very act of recovering. :meth:`note_crash` therefore
copies the log aside FIRST and only then allows a relaunch; a supervisor that cannot preserve the
log refuses to relaunch (fail-closed) so evidence is never traded for uptime.

Pure state machine + injected effects (``launch``/``is_alive``/``capture_log``/``clock``), so the
whole policy is unit-testable with zero VaM. The live wiring passes the real launch script, a
``Get-Process`` probe, and a file copy. ASCII-only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

#: Give up after this many relaunches and PARK for a human (never a hot loop).
DEFAULT_MAX_RETRIES = 3
#: A launch that never reaches ready within this many seconds counts as a failed attempt.
DEFAULT_READY_TIMEOUT = 300.0
#: Backoff between relaunch attempts (seconds); index-clamped to the last entry.
DEFAULT_BACKOFF: tuple[float, ...] = (5.0, 15.0, 60.0)


class SupervisorState(StrEnum):
    IDLE = "idle"
    LAUNCHING = "launching"
    READY = "ready"
    CRASHED = "crashed"  # died; the log is captured here, before any relaunch
    PARKED = "parked"  # retry budget spent (or evidence could not be preserved) -> human


class SupervisorError(RuntimeError):
    """The supervisor refused to act (e.g. relaunch requested without capturing the crash log)."""


@dataclass
class Supervisor:
    """Policy for keeping a VaM instance alive without destroying crash evidence.

    ``launch`` starts VaM (returns a pid), ``is_alive(pid)`` probes it, ``capture_log`` preserves
    the current ``-logFile`` and returns the archive path (``None`` if it could not be preserved).
    """

    launch: Callable[[], int]
    is_alive: Callable[[int], bool]
    capture_log: Callable[[], str | None]
    clock: Callable[[], float]
    max_retries: int = DEFAULT_MAX_RETRIES
    ready_timeout: float = DEFAULT_READY_TIMEOUT
    backoff: tuple[float, ...] = DEFAULT_BACKOFF
    _state: SupervisorState = field(default=SupervisorState.IDLE, init=False)
    _pid: int | None = field(default=None, init=False)
    _retries: int = field(default=0, init=False)
    _launched_at: float | None = field(default=None, init=False)
    _crash_logs: list[str] = field(default_factory=list, init=False)
    _log_captured: bool = field(default=False, init=False)

    @property
    def state(self) -> SupervisorState:
        return self._state

    @property
    def pid(self) -> int | None:
        return self._pid

    @property
    def retries(self) -> int:
        return self._retries

    @property
    def crash_logs(self) -> list[str]:
        """Every preserved crash log, oldest first -- the evidence trail."""
        return list(self._crash_logs)

    def start(self) -> SupervisorState:
        """Launch the first instance."""
        return self._do_launch()

    def note_ready(self) -> SupervisorState:
        """The readiness gate reported ready: the attempt succeeded, so the retry budget resets."""
        if self._state is SupervisorState.LAUNCHING:
            self._state = SupervisorState.READY
            self._retries = 0  # a healthy run earns a fresh budget
        return self._state

    def note_crash(self) -> SupervisorState:
        """VaM died. CAPTURE THE LOG FIRST -- a relaunch would truncate it (evidence before uptime).

        A capture failure PARKS rather than relaunching: recovering at the cost of the only
        stacktrace makes the crash un-diagnosable, and a crash-loop would erase it repeatedly.
        """
        self._state = SupervisorState.CRASHED
        self._pid = None
        archived = self.capture_log()
        self._log_captured = archived is not None
        if archived is None:
            self._state = SupervisorState.PARKED  # fail closed: never trade evidence for uptime
            return self._state
        self._crash_logs.append(archived)
        return self._state

    def poll(self) -> SupervisorState:
        """Advance the machine: detect a death, and time out a launch that never reached ready."""
        if self._state in (SupervisorState.READY, SupervisorState.LAUNCHING):
            pid = self._pid
            if pid is not None and not self.is_alive(pid):
                return self.note_crash()
        if self._state is SupervisorState.LAUNCHING and self._launched_at is not None:
            if self.clock() - self._launched_at > self.ready_timeout:
                return self.note_crash()  # a hung launch is a failed attempt, log preserved
        return self._state

    def next_backoff(self) -> float:
        """Seconds to wait before the next relaunch (index-clamped to the last entry)."""
        idx = min(self._retries, len(self.backoff) - 1)
        return self.backoff[idx]

    def relaunch(self) -> SupervisorState:
        """Relaunch after a crash, if the log was preserved and the retry budget remains."""
        if self._state is SupervisorState.PARKED:
            return self._state
        if self._state is not SupervisorState.CRASHED:
            raise SupervisorError(f"relaunch requires the CRASHED state, not {self._state.value}")
        if not self._log_captured:
            raise SupervisorError("refusing to relaunch: the crash log was not preserved")
        if self._retries >= self.max_retries:
            self._state = SupervisorState.PARKED  # escalate; never a hot relaunch loop
            return self._state
        self._retries += 1
        return self._do_launch()

    def _do_launch(self) -> SupervisorState:
        self._pid = self.launch()
        self._launched_at = self.clock()
        self._log_captured = False
        self._state = SupervisorState.LAUNCHING
        return self._state
