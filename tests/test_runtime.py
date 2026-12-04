"""P4-06: the hub as a startable PROCESS, and the link that survives VaM reconnecting.

The headline test is `test_python_m_vam_mcp_answers_tools_list`: it launches the real entry point as
a subprocess and speaks MCP to it over stdio. Everything else in this repo has been tested by
assembling parts in-process, which is exactly how a hub that could not start at all still had 363
green tests.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from typing import Any

import pytest

from tests import hub_cleanup
from vam_mcp.link import VamLink
from vam_mcp.runtime import DEFAULT_PORT, ENV_PORT, port_from_env, pump_connection
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamDisconnected, VamUnavailable


class TestTheLinkSurvivesReconnects:
    async def test_a_call_before_VaM_connects_FAILS_TYPED_rather_than_hanging(self) -> None:
        # An MCP client is answered at startup while VaM may not be running for hours. A hang here
        # is the NFR-3 failure mode; VamUnavailable is what the router already maps.
        link = VamLink()

        assert link.connected is False
        with pytest.raises(VamUnavailable):
            await link.call("ping", {})

    async def test_once_attached_calls_REACH_the_client(self) -> None:
        link = VamLink()
        inner = MockVamTransport()
        inner.set_response("ping", {"ready": "true"})
        link.attach(inner)

        assert link.connected is True
        assert (await link.call("ping", {})).ok is True

    async def test_after_a_DETACH_calls_fail_again(self) -> None:
        # The other direction. Without it, a link that never really detached would pass the test
        # above and quietly send calls into a dead socket.
        link = VamLink()
        link.attach(MockVamTransport())
        link.detach()

        assert link.connected is False
        with pytest.raises(VamUnavailable):
            await link.call("ping", {})

    async def test_a_RECONNECT_replaces_the_stale_client(self) -> None:
        # A VaM that died without closing leaves a stale client; the next dial-in must win, since
        # the stale one's socket is gone and preferring it would make the hub prefer a dead link.
        link = VamLink()
        dead, fresh = MockVamTransport(), MockVamTransport()
        dead.set_response("ping", {"who": "dead"})
        fresh.set_response("ping", {"who": "fresh"})

        link.attach(dead)
        link.attach(fresh)

        # Asserted on WHICH client answered, not merely that a call succeeded -- the stale one
        # would also have returned ok.
        assert (await link.call("ping", {})).content == {"who": "fresh"}

    async def test_a_DETACH_tells_subscribers_so_providers_can_be_withdrawn(self) -> None:
        link = VamLink()
        link.attach(MockVamTransport())
        stream = link.events()

        link.detach(reason="VaM went away")

        event = await asyncio.wait_for(anext(stream), timeout=1.0)
        assert isinstance(event, VamDisconnected)
        assert event.reason == "VaM went away"

    async def test_detaching_when_nothing_is_attached_says_NOTHING(self) -> None:
        # Otherwise a shutdown path that detaches defensively would emit a disconnect for a link
        # that was never up, and consumers would withdraw providers that no connection registered.
        link = VamLink()
        link.detach()
        assert link.dropped_events == 0
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(link.events()), timeout=0.05)

    async def test_the_event_queue_is_BOUNDED_and_says_when_it_drops(self) -> None:
        # serve_vam's own docstring flags that a stalled consumer buffers unboundedly. Blocking
        # instead would stop the connection pump reading its socket and wedge the VaM side, so
        # dropping is the lesser evil -- but it must be countable, not silent.
        link = VamLink(event_queue_max=2)

        assert link.post_event(VamDisconnected(reason="1")) is True
        assert link.post_event(VamDisconnected(reason="2")) is True
        assert link.post_event(VamDisconnected(reason="3")) is False
        assert link.dropped_events == 1


class TestTheConnectionPump:
    async def test_it_forwards_events_and_detaches_when_the_stream_ENDS(self) -> None:
        link = VamLink()
        inner = MockVamTransport()
        inner.disconnect("from VaM")  # queues the event AND the stream terminator

        await asyncio.wait_for(pump_connection(link, inner), timeout=2.0)

        assert link.connected is False  # detached on the way out
        first = await asyncio.wait_for(anext(link.events()), timeout=1.0)
        assert isinstance(first, VamDisconnected)

    async def test_an_event_stream_that_THROWS_does_not_kill_the_hub(self) -> None:
        # A dropped TCP link surfaces as an exception mid-iteration. Letting it escape would take
        # the whole hub down with one flaky connection.
        class Exploding(MockVamTransport):
            def events(self) -> Any:
                async def _gen() -> Any:
                    raise ConnectionResetError("link dropped")
                    yield  # pragma: no cover - generator marker

                return _gen()

        link = VamLink()
        await asyncio.wait_for(pump_connection(link, Exploding()), timeout=2.0)
        assert link.connected is False


class TestTheAttachHook:
    # G-012: each VaM connection re-syncs the VPB tag adapter, because a disconnect clears every
    # provider and the next VaM may or may not have VPB.
    async def test_pump_connection_runs_on_attach_once_per_connection(self) -> None:
        calls: list[bool] = []

        async def hook() -> None:
            calls.append(True)

        for n in (1, 2):
            link = VamLink()
            inner = MockVamTransport()
            pump = asyncio.create_task(pump_connection(link, inner, on_attach=hook))
            for _ in range(5):
                await asyncio.sleep(0)
            assert len(calls) == n  # ran while the connection was live
            inner.disconnect("from VaM")
            await asyncio.wait_for(pump, timeout=2.0)

    async def test_a_hook_still_running_when_the_connection_ends_is_cancelled(self) -> None:
        # A slow sync from a DEAD connection must never undo what the next connection published.
        cancelled: list[bool] = []
        started = asyncio.Event()

        async def slow_hook() -> None:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        link = VamLink()
        inner = MockVamTransport()
        pump = asyncio.create_task(pump_connection(link, inner, on_attach=slow_hook))
        await asyncio.wait_for(started.wait(), timeout=1.0)
        inner.disconnect("from VaM")
        await asyncio.wait_for(pump, timeout=2.0)
        for _ in range(3):
            await asyncio.sleep(0)
        # OBSERVED, not inferred from "it has not finished yet" -- a 30 s hook that was never
        # cancelled has not finished either, which is how the first version of this test passed
        # with the cancel deleted.
        assert cancelled == [True]

    async def test_a_raising_hook_does_not_end_the_event_pump(self) -> None:
        async def hook() -> None:
            raise RuntimeError("sync blew up")

        link = VamLink()
        inner = MockVamTransport()
        inner.disconnect("from VaM")
        await asyncio.wait_for(pump_connection(link, inner, on_attach=hook), timeout=2.0)
        first = await asyncio.wait_for(anext(link.events()), timeout=1.0)
        assert isinstance(first, VamDisconnected)  # the events still flowed


class TestThePortIsOperatorConfigured:
    def test_it_defaults_to_the_port_the_plugin_dials(self) -> None:
        assert port_from_env({}) == DEFAULT_PORT == 8760

    def test_the_operator_can_move_it(self) -> None:
        assert port_from_env({ENV_PORT: "9999"}) == 9999

    def test_a_TYPO_is_loud_rather_than_silently_defaulting(self) -> None:
        # Silently listening on 8760 would look like a working hub right up until the operator
        # wondered why their port was ignored.
        with pytest.raises(ValueError, match=ENV_PORT):
            port_from_env({ENV_PORT: "eight thousand"})


def _rpc(proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def _read_reply(proc: subprocess.Popen[str], want_id: int, timeout: float = 20.0) -> dict[str, Any]:
    """Read until the reply with `want_id` arrives; notifications and logs are skipped."""
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout
    while True:
        line = proc.stdout.readline()
        if not line:
            raise AssertionError("hub closed stdout before replying")
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("id") == want_id:
            return message  # type: ignore[no-any-return]
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for reply")


class TestTheProcessActuallyStarts:
    def test_python_m_vam_mcp_answers_tools_list(self, tmp_path: Any) -> None:
        # THE END-TO-END CLAIM, and the one nothing else in the suite could make: the entry point
        # starts, speaks MCP over stdio, and publishes the core surface -- with NO VaM running,
        # which is the normal state when a client launches the hub.
        env = dict(os.environ)
        env[ENV_PORT] = "0"  # ephemeral: never fight the real 8760 or a leaked listener
        env["PYTHONUNBUFFERED"] = "1"
        # The entry point is now a PROXY to a shared daemon (G-005): keep that daemon's attach file
        # out of the user's real state dir, and let it exit promptly once this test detaches.
        env["VAM_MCP_STATE_DIR"] = str(tmp_path / "state")
        env["VAM_MCP_HUB_LINGER"] = "1"
        env["VAM_MCP_LEASE_FILE"] = str(tmp_path / "lease.json")  # never the user's real lease
        hub_cleanup.track(env, 0)  # stopped at teardown whatever the code under test does
        proc = subprocess.Popen(
            [sys.executable, "-m", "vam_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            _rpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "0"},
                    },
                },
            )
            initialized = _read_reply(proc, 1)
            assert "result" in initialized, initialized

            _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            listed = _read_reply(proc, 2)

            names = {t["name"] for t in listed["result"]["tools"]}
            assert "vam_core_list_atoms" in names, sorted(names)
            # Third-party tools stay INVISIBLE with no opt-in -- the trust gate is live in the
            # real process, not just in unit tests.
            assert not any(n.startswith("vam_plugin_") for n in names)
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:  # pragma: no cover - shutdown regression guard
                proc.kill()
                raise AssertionError("hub did not exit when stdin closed") from None
