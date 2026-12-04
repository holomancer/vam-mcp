# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The session soak test (owner, 2026-11-14): two sessions, a hub restart mid-task, a queued peer.

The task eval runs ONE fresh agent per task, so it never sees what peers keep hitting over a long
session: G-019 (a session losing what it owned), G-022 (a hub restart dropping leases). This test
runs the production path -- two real `python -m vam_mcp` proxies, each speaking for its own Claude
session, attached to one real hub daemon -- and asserts, across a hub restart:

* the holder's lease survives, and the queued peer is still queued behind it;
* the restart is INVISIBLE: the calls made across it are answered with results, no errors, inside
  a deadline (they are only slower);
* the queue proceeds: when the holder releases, the peer's next acquire is granted.

History: this test FOUND (2026-11-14) that a restart surfaced as errors -- up to 2.3 s of -31001
"NOT sent" while the proxy reattached, and a -31002 "outcome UNKNOWN" for the call that met the
dying hub. Fixed the same day (owner's go-ahead): the proxy holds a call through a reattach, and a
stopping hub answers late calls "NOT run" (resent by the proxy) and announces the stop. See
tests/test_hub_restart_hold.py for the pieces.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.test_shared_hub import INIT, _close, _env, _free_port, _rpc, _start_proxy
from vam_mcp import shared_hub

#: The first call after a hub restart waits for the proxy to reattach (REATTACH_HANDSHAKE_S = 30)
#: and may have to start the replacement hub; anything slower than this is a hang.
CALL_DEADLINE_S = 45.0


class Session:
    """One Claude session's MCP server process, with replies read on a thread (a pipe read on
    Windows cannot time out, and a hang must FAIL the test rather than stall it)."""

    def __init__(self, env: dict[str, str], session: str) -> None:
        self.session = session
        self.proc = _start_proxy({**env, "VAM_LEASE_SESSION": session})
        self.lines: queue.Queue[str] = queue.Queue()
        self._next_id = 100
        self.outage: dict[str, Any] = {}
        self.stderr: list[str] = []
        threading.Thread(target=self._pump, daemon=True).start()
        # Drained too: a chatty proxy (reattach logs) must not fill the pipe and block, which
        # would read as a false "hang".
        threading.Thread(target=self._drain, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr.append(line)

    def reply(self, want_id: int) -> dict[str, Any]:
        deadline = time.monotonic() + CALL_DEADLINE_S
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(
                    f"{self.session}: no reply to id {want_id} in {CALL_DEADLINE_S}s"
                )
            try:
                msg = json.loads(self.lines.get(timeout=left))
            except queue.Empty:
                continue
            if msg.get("id") == want_id:
                return msg  # type: ignore[no-any-return]

    def initialize(self) -> None:
        _rpc(self.proc, INIT)
        assert "result" in self.reply(1)
        _rpc(self.proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, action: str, **extra: Any) -> dict[str, Any]:
        """One vam_lease call; the raw JSON-RPC reply (result OR error), never a hang."""
        self._next_id += 1
        call_id = self._next_id
        _rpc(
            self.proc,
            {
                "jsonrpc": "2.0",
                "id": call_id,
                "method": "tools/call",
                "params": {"name": "vam_lease", "arguments": {"mode": action, **extra}},
            },
        )
        return self.reply(call_id)

    def lease(self, action: str, **extra: Any) -> dict[str, Any]:
        reply = self.call(action, **extra)
        assert "result" in reply, reply
        return json.loads(reply["result"]["content"][0]["text"])  # type: ignore[no-any-return]

    def timed_lease(self, action: str, **extra: Any) -> dict[str, Any]:
        """A lease call that must SUCCEED; how long it took goes in `self.outage`."""
        t0 = time.monotonic()
        result = self.lease(action, **extra)
        self.outage = {"seconds": round(time.monotonic() - t0, 2)}
        return result

    def close(self) -> str:
        return _close(self.proc)


def _holder(status: dict[str, Any]) -> str | None:
    holder = status.get("holder")
    return holder.get("session") if isinstance(holder, dict) else None


def _queued(status: dict[str, Any]) -> list[str]:
    return [q.get("session", "") for q in status.get("queue", []) if isinstance(q, dict)]


class TestTwoSessionsAcrossAHubRestart:
    def test_the_lease_holds_nothing_hangs_and_the_queue_proceeds(self, tmp_path: Path) -> None:
        port = _free_port()
        env = _env(tmp_path, port, linger="60")
        sessions: list[Session] = []
        try:
            a = Session(env, "claude:soak-A")
            sessions.append(a)
            b = Session(env, "claude:soak-B")
            sessions.append(b)
            a.initialize()
            b.initialize()

            assert a.lease("acquire", label="soak: A's batch")["granted"] is True
            refused = b.lease("acquire", label="soak: B waits")
            assert refused["granted"] is False and refused["position"] == 1, refused

            # The hub goes away mid-batch, between calls (an update, a crash, `vam-mcp hub stop`).
            assert shared_hub.stop_daemon(env, port), "the hub did not stop"

            # The first calls after the restart are ANSWERED -- held through the reattach, no
            # error -- and the lease is still A's with B queued (G-022: a restart used to drop
            # every lease).
            after = a.timed_lease("status")
            assert _holder(after) == "claude:soak-A", after
            assert "claude:soak-B" in _queued(after), after
            still = b.timed_lease("acquire")
            assert still["granted"] is False, still
            print(f"restart delay seen by A: {a.outage}; by B: {b.outage}")

            # The queue proceeds: A finishes, B gets VaM.
            assert a.lease("release")["released"] is True
            granted = b.lease("acquire", label="soak: B's turn")
            assert granted["granted"] is True, granted
            assert _holder(b.lease("status")) == "claude:soak-B"
            assert b.lease("release")["released"] is True
        finally:
            for s in sessions:
                try:
                    s.close()
                except (AssertionError, subprocess.TimeoutExpired):
                    s.proc.kill()
