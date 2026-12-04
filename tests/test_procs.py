# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`procs.pid_alive`: a process the hub may not open is still a process (#311 review, minor).

OpenProcess fails for two different reasons. ERROR_INVALID_PARAMETER (87) means no process has the
pid: dead. ERROR_ACCESS_DENIED (5) means one does, and we may not query it (System, a protected
process, another user's): alive. Reading every failure as dead made `sweep_dead_claims` delete a
claim it could not query, and the lease drop a holder it could not see.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp import procs


class _CannotOpen:
    """kernel32 whose OpenProcess always fails; the error code comes from the `_last_error` seam."""

    def __init__(self) -> None:
        self.opened: list[int] = []

    def OpenProcess(self, _access: int, _inherit: bool, pid: int) -> int:  # noqa: N802 - Win32 name
        self.opened.append(pid)
        return 0

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"pid_alive called {name} without a handle")


@pytest.mark.parametrize(
    ("error", "alive"),
    [(5, True), (87, False)],  # ERROR_ACCESS_DENIED, ERROR_INVALID_PARAMETER
    ids=["access-denied-is-alive", "no-such-process-is-dead"],
)
def test_an_open_that_fails_is_dead_only_when_there_is_no_such_process(
    monkeypatch: pytest.MonkeyPatch, error: int, alive: bool
) -> None:
    kernel = _CannotOpen()
    monkeypatch.setattr(procs, "_kernel32", lambda: kernel)
    monkeypatch.setattr(procs, "_last_error", lambda: error)
    assert procs.pid_alive(1234) is alive
    assert kernel.opened == [1234]


def test_the_error_codes_are_windows_own() -> None:
    # Pinned as literals: a constant checked against itself proves nothing (AGENTS.md, rule 2).
    assert (procs.ERROR_ACCESS_DENIED, procs.ERROR_INVALID_PARAMETER) == (5, 87)


def test_the_real_system_process_is_alive() -> None:
    # PID 4 is Windows' System process, always running. A process that is not elevated is refused
    # PROCESS_QUERY_LIMITED_INFORMATION on it (access denied, measured 2026-12-03), so this read it
    # as dead; an elevated one (a CI runner) opens it and reads STILL_ACTIVE. Either way: alive.
    assert procs.pid_alive(4) is True


def test_a_pid_that_names_no_process_is_still_dead() -> None:
    # The real call, not the seam: a child that exited, with its handle closed, names no process,
    # so OpenProcess answers 87 and the pid reads as dead (the sweep's case).
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(30)
    pid = child.pid
    del child  # the Popen handle is closed with it; the pid then names no process
    assert procs.pid_alive(pid) is False
