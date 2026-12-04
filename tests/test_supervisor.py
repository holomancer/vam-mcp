"""P1-20 VaM supervisor: kill VaM mid-run -> recovers, and the crash log is PRESERVED first."""

from __future__ import annotations

import pytest

from vam_mcp.supervisor import Supervisor, SupervisorError, SupervisorState


class _Fake:
    """Scriptable VaM: launch hands out pids, `kill` makes the current pid dead."""

    def __init__(self, *, capture_ok: bool = True) -> None:
        self.next_pid = 100
        self.alive: set[int] = set()
        self.captures = 0
        self.capture_ok = capture_ok
        self.t = 0.0

    def launch(self) -> int:
        self.next_pid += 1
        self.alive.add(self.next_pid)
        return self.next_pid

    def is_alive(self, pid: int) -> bool:
        return pid in self.alive

    def capture_log(self) -> str | None:
        self.captures += 1
        if not self.capture_ok:
            return None
        return f"crash-{self.captures}.log"

    def clock(self) -> float:
        return self.t

    def kill(self, pid: int) -> None:
        self.alive.discard(pid)


def _sup(fake: _Fake, **kw: object) -> Supervisor:
    return Supervisor(
        launch=fake.launch,
        is_alive=fake.is_alive,
        capture_log=fake.capture_log,
        clock=fake.clock,
        **kw,  # type: ignore[arg-type]
    )


def test_start_launches_and_ready_settles() -> None:
    f = _Fake()
    s = _sup(f)
    assert s.start() is SupervisorState.LAUNCHING and s.pid is not None
    assert s.poll() is SupervisorState.LAUNCHING  # alive, not yet ready
    assert s.note_ready() is SupervisorState.READY


def test_kill_mid_run_is_detected_and_recovers_with_the_log_preserved() -> None:
    # THE P1-20 ACCEPTANCE: kill VaM mid-run -> recovers + the crash log is preserved.
    f = _Fake()
    s = _sup(f)
    s.start()
    s.note_ready()
    first_pid = s.pid
    assert first_pid is not None

    f.kill(first_pid)
    assert s.poll() is SupervisorState.CRASHED  # death detected
    assert s.crash_logs == ["crash-1.log"]  # evidence captured BEFORE any relaunch

    assert s.relaunch() is SupervisorState.LAUNCHING
    assert s.pid != first_pid and s.pid is not None  # a fresh instance
    assert s.note_ready() is SupervisorState.READY


def test_the_log_is_captured_before_the_relaunch_that_would_truncate_it() -> None:
    f = _Fake()
    s = _sup(f)
    s.start()
    s.note_ready()
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    s.poll()
    assert f.captures == 1  # captured at crash time...
    s.relaunch()
    assert f.captures == 1  # ...and the relaunch did not need another (evidence already safe)


def test_a_capture_failure_parks_rather_than_trading_evidence_for_uptime() -> None:
    f = _Fake(capture_ok=False)
    s = _sup(f)
    s.start()
    s.note_ready()
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    assert s.poll() is SupervisorState.PARKED  # fail closed
    assert s.crash_logs == []
    assert s.relaunch() is SupervisorState.PARKED  # stays parked


def test_retry_cap_parks_instead_of_hot_looping() -> None:
    f = _Fake()
    s = _sup(f, max_retries=2)
    s.start()
    s.note_ready()
    for _ in range(2):  # two crashes -> two relaunches, budget spent
        pid = s.pid
        assert pid is not None
        f.kill(pid)
        s.poll()
        assert s.relaunch() is SupervisorState.LAUNCHING
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    s.poll()
    assert s.relaunch() is SupervisorState.PARKED  # escalate to a human
    assert s.retries == 2


def test_a_healthy_run_resets_the_retry_budget() -> None:
    f = _Fake()
    s = _sup(f, max_retries=1)
    s.start()
    s.note_ready()
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    s.poll()
    s.relaunch()
    assert s.retries == 1
    s.note_ready()  # the recovered instance became healthy
    assert s.retries == 0  # fresh budget, so a later unrelated crash still recovers
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    s.poll()
    assert s.relaunch() is SupervisorState.LAUNCHING


def test_a_launch_that_never_reaches_ready_times_out_as_a_failed_attempt() -> None:
    f = _Fake()
    s = _sup(f, ready_timeout=100.0)
    s.start()
    f.t = 50.0
    assert s.poll() is SupervisorState.LAUNCHING  # still within the window
    f.t = 200.0
    assert s.poll() is SupervisorState.CRASHED  # hung launch -> failed attempt
    assert s.crash_logs == ["crash-1.log"]  # log preserved for the hang too


def test_relaunch_outside_crashed_is_refused() -> None:
    f = _Fake()
    s = _sup(f)
    s.start()
    s.note_ready()
    with pytest.raises(SupervisorError):
        s.relaunch()  # READY, nothing to recover from


def test_backoff_grows_then_clamps() -> None:
    f = _Fake()
    s = _sup(f, backoff=(1.0, 2.0), max_retries=5)
    s.start()
    s.note_ready()
    assert s.next_backoff() == 1.0
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    s.poll()
    s.relaunch()
    assert s.next_backoff() == 2.0
    pid = s.pid
    assert pid is not None
    f.kill(pid)
    s.poll()
    s.relaunch()
    assert s.next_backoff() == 2.0  # clamped to the last entry


def test_crash_logs_accumulate_as_an_evidence_trail() -> None:
    f = _Fake()
    s = _sup(f, max_retries=5)
    s.start()
    s.note_ready()
    for _ in range(3):
        pid = s.pid
        assert pid is not None
        f.kill(pid)
        s.poll()
        s.relaunch()
    assert s.crash_logs == ["crash-1.log", "crash-2.log", "crash-3.log"]
