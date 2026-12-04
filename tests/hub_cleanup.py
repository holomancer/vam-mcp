# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Every hub daemon a test starts is STOPPED when the test ends, whatever the code under test does.

THE INCIDENT (2026-10-09). The shared-hub mutation sweep includes "the daemon never exits after the
linger". Under that mutant, tests that start a real hub through `python -m vam_mcp` left immortal
daemons behind: the harness restores the SOURCE, but processes already running keep the mutated
code. A sibling session found one listening on ephemeral ports an hour later. Relying on the
linger to clean up is relying on the code under test to be correct -- which is exactly what a
mutation sweep assumes it is not.

So cleanup does not trust the daemon: ask it to stop, then terminate anything still CLAIMING the
port. Claims are keyed by the CONFIGURED port, so even a mutant that advertises under the wrong key
is found.
"""

from __future__ import annotations

import contextlib
import os
import signal
import time
from collections.abc import Mapping

from vam_mcp.shared_hub import live_claims, stop_daemon

_STARTED: list[tuple[dict[str, str], int]] = []


def track(env: Mapping[str, str], port: int) -> None:
    """Register a hub this test is about to start (by the env and CONFIGURED port it will use)."""
    _STARTED.append((dict(env), port))


def stop_all(grace_s: float = 5.0) -> None:
    for env, port in _STARTED:
        stop_daemon(env, port)
    deadline = time.monotonic() + grace_s
    for env, port in _STARTED:
        while live_claims(env, port) and time.monotonic() < deadline:
            time.sleep(0.1)
        for pid in live_claims(env, port):
            if pid == os.getpid():
                # An IN-PROCESS daemon (the `daemon` fixture) claims with the test process's own
                # pid. Its own fixture cancels it; terminating "it" here would SIGTERM pytest.
                continue
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
    _STARTED.clear()
