# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The test-hub cleanup must never terminate the test run itself.

In-process daemons (the `daemon` fixture) claim the port with the TEST PROCESS's pid. If such a
claim were ever left behind, a cleanup that terminates every live claimant would SIGTERM pytest.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests import hub_cleanup
from vam_mcp.shared_hub import starting_marker


def test_cleanup_never_terminates_its_OWN_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[int] = []

    def record(pid: int, sig: int) -> None:
        # Signal 0 is the POSIX LIVENESS PROBE (procs.pid_alive), not a termination. Counting it
        # failed CI on Linux only -- Windows checks liveness through the Win32 API instead.
        if sig != 0:
            killed.append(pid)

    monkeypatch.setattr(os, "kill", record)
    env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
    marker = starting_marker(env, 1234, os.getpid())
    marker.write_text(str(os.getpid()), encoding="utf-8")

    hub_cleanup.track(env, 1234)
    hub_cleanup.stop_all(grace_s=0.1)

    assert os.getpid() not in killed
