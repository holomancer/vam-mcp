# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-043: a hub stop waits for REAL calls, never for a session's idle listen stream.

Every `vam-mcp hub stop` since 2026-11-15 logged "N call(s) still running after 5s; hanging up",
N = the attached sessions, and took the full 5 s drain. Root cause, reproduced with a real proxy and
a real daemon: a 2026-07-28 client (Claude Code 2.1.325 is one) keeps ONE `subscriptions/listen`
request open for the life of its connection. The SDK answers it only when the stream ends, and the
StopGate counted it as a call still running, so the drain could only ever time out.

These run the real mechanism wherever it is feasible: the real SDK `Client`, the real
`python -m vam_mcp` proxy over stdio, and the real daemon (`run_daemon`, in-process so a call can
be held open and its log read) on a private port and state dir -- never the live hub on 8760.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mcp.types as types
import pytest
from mcp import Client, MCPError, StdioServerParameters
from mcp.client.subscriptions import SubscriptionLost
from mcp.shared.message import SessionMessage
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from tests.test_shared_hub import ME, READ_DEADLINE_S, _env, _free_port, _session
from vam_mcp import shared_hub
from vam_mcp.router import HubRouter
from vam_mcp.shared_hub import (
    ERR_HUB_STOPPING_NOT_RUN,
    ERR_LOST_IN_FLIGHT,
    HUB_STOPPING_METHOD,
    HubState,
    StopGate,
    serve_mcp_over_stream,
)

STILL_RUNNING = "still running after"


@dataclass
class _Hub:
    env: dict[str, str]
    port: int
    state: HubState
    done: threading.Event


@contextlib.contextmanager
def _hub(tmp_path: Path, linger: str = "60") -> Iterator[_Hub]:
    """A real shared-hub daemon on its own loop thread, private port and state dir."""
    port = _free_port()
    env = _env(tmp_path, port, linger=linger)
    loop = asyncio.new_event_loop()
    done = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        with contextlib.suppress(BaseException):
            loop.run_until_complete(shared_hub.run_daemon(env=env, port=port))
        done.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + READ_DEADLINE_S
    state = None
    while state is None and time.monotonic() < deadline and not done.is_set():
        state = shared_hub.read_state(shared_hub.state_path(env, port))
        time.sleep(0.02)
    assert state is not None, "the daemon never advertised"
    try:
        yield _Hub(env, port, state, done)
    finally:
        if not done.is_set():
            shared_hub.stop_daemon(env, port)
            done.wait(READ_DEADLINE_S)
        thread.join(READ_DEADLINE_S)
        # What asyncio.run does on exit: cancel what is left (a call still "running"), let it end.
        leftover = asyncio.all_tasks(loop)
        for task in leftover:
            task.cancel()
        with contextlib.suppress(BaseException):
            loop.run_until_complete(asyncio.gather(*leftover, return_exceptions=True))
        loop.close()


async def _stop(hub: _Hub) -> float:
    """`vam-mcp hub stop`, timed until the daemon has actually exited."""
    began = time.monotonic()
    assert await asyncio.to_thread(shared_hub.stop_daemon, hub.env, hub.port)
    assert await asyncio.to_thread(hub.done.wait, 30.0), "the hub never stopped"
    return time.monotonic() - began


def _client(hub: _Hub) -> Client:
    # After the stop the proxy reattaches and SPAWNS a replacement `hub serve` on the same private
    # port and state dir. A 1 s linger lets that one exit by itself once the proxy is gone, even
    # if it was spawned too late for hub_cleanup to see its claim (review of d60fdc75, M2).
    env = {**hub.env, "VAM_MCP_HUB_LINGER": "1"}
    server = StdioServerParameters(command=sys.executable, args=["-m", "vam_mcp"], env=env)
    return Client(server, mode="auto", read_timeout_seconds=60)


async def _drain_events(sub: Any) -> None:
    async for _event in sub:
        pass


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if STILL_RUNNING in r.getMessage()]


class _HeldCall:
    """Holds `vam_health` open inside the daemon for `hold` seconds: a genuinely running call."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, hold: float) -> None:
        self.started = threading.Event()
        self.started_at = 0.0  # time.monotonic() when the call began running IN the daemon
        original = HubRouter.route_scanned

        async def held(router: Any, principal: str, client_id: str, name: str, args: Any) -> Any:
            if name == "vam_health":
                self.started_at = time.monotonic()
                self.started.set()
                await asyncio.sleep(hold)
            return await original(router, principal, client_id, name, args)

        monkeypatch.setattr(HubRouter, "route_scanned", held)


# ------------------------------------------------------------------ the symptom, end to end
class TestAnIdleSessionDoesNotHoldTheStop:
    async def test_a_MODERN_session_listening_for_list_changes_neither_delays_nor_is_counted(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        caplog.set_level(logging.INFO, logger="vam_mcp.shared_hub")
        # G-054: a stop that counted the idle listen would wait out the whole drain. Make that 60 s,
        # so the bound below is 10 s of room against a ~0.3 s stop, not a 2.5 s stopwatch race.
        monkeypatch.setattr(shared_hub, "DRAIN_S", 60.0)
        with _hub(tmp_path) as hub:
            async with _client(hub) as client:
                assert client.protocol_version in MODERN_PROTOCOL_VERSIONS
                async with client.listen(tools_list_changed=True) as sub:
                    # Entered only after the hub ACKNOWLEDGED the listen: it is open on the hub.
                    assert sub.honored.tools_list_changed is True
                    took = await _stop(hub)
                    # It ends LOST, not gracefully: "re-listen and refetch" is what makes the
                    # client listen again on the next hub (D-065; a graceful result would not).
                    with pytest.raises(SubscriptionLost):
                        await asyncio.wait_for(_drain_events(sub), READ_DEADLINE_S)
        assert _warnings(caplog) == []
        # Before G-043 this took the whole 5 s drain, every time (measured: 5.32 s).
        assert took < 10.0, f"the stop took {took:.2f}s with only an idle session attached"


class TestARealCallIsStillWaitedFor:
    async def test_a_call_that_FINISHES_inside_the_drain_is_answered_and_not_warned_about(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        caplog.set_level(logging.INFO, logger="vam_mcp.shared_hub")
        held = _HeldCall(monkeypatch, hold=1.0)
        with _hub(tmp_path) as hub:
            async with _client(hub) as client, client.listen(tools_list_changed=True):
                call = asyncio.ensure_future(client.call_tool("vam_health", {}))
                assert await asyncio.to_thread(held.started.wait, READ_DEADLINE_S)
                await _stop(hub)
                stopped_at = time.monotonic()
                result = await asyncio.wait_for(call, READ_DEADLINE_S)
        assert result.is_error is False  # its REAL answer, not "outcome unknown"
        assert _warnings(caplog) == []
        # Measured from when the call began running in the daemon: the stop outlasted its 1 s.
        waited = stopped_at - held.started_at
        assert waited >= 1.0, f"the stop did not wait for the running call ({waited:.2f}s)"

    async def test_a_call_that_OUTLIVES_the_drain_is_the_warning_and_the_listen_is_not_counted(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        caplog.set_level(logging.INFO, logger="vam_mcp.shared_hub")
        monkeypatch.setattr(shared_hub, "DRAIN_S", 0.5)
        held = _HeldCall(monkeypatch, hold=20.0)
        with _hub(tmp_path) as hub:
            async with _client(hub) as client, client.listen(tools_list_changed=True):
                call = asyncio.ensure_future(client.call_tool("vam_health", {}))
                assert await asyncio.to_thread(held.started.wait, READ_DEADLINE_S)
                took = await _stop(hub)
                with pytest.raises(MCPError) as lost:
                    await asyncio.wait_for(call, READ_DEADLINE_S)
                assert lost.value.code == ERR_LOST_IN_FLIGHT  # the proxy: outcome UNKNOWN
        # ONE: the call. The same session's open listen is not a call (it said 2 before G-043).
        assert [w.split(" call(s)")[0] for w in _warnings(caplog)] == ["1"]
        assert took >= 0.5


# ------------------------------------------------------------------ the gate, directly
async def _serve_with(gate: StopGate, run: Any) -> tuple[Any, Any, Any]:
    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await serve_mcp_over_stream(reader, writer, run, gate=gate)
        finally:
            writer.close()  # as the daemon's on_client does; wait_closed() waits for it (3.12+)

    server = await asyncio.start_server(on_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    return server, reader, writer


LISTEN = {
    "jsonrpc": "2.0",
    "id": "listen-1",
    "method": "subscriptions/listen",
    "params": {"notifications": {"toolsListChanged": True}},
}
CALL = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "vam_health"}}


class TestTheGateCountsCallsNotStreams:
    async def test_an_open_LISTEN_is_never_counted_and_a_tools_call_is(self) -> None:
        gate = StopGate()
        seen: list[Any] = []

        async def never_answers(read: Any, write: Any) -> None:
            async for msg in read:
                seen.append(msg)

        server, _reader, writer = await _serve_with(gate, never_answers)
        try:
            writer.write((json.dumps(LISTEN) + "\n").encode())
            await writer.drain()
            await _until(lambda: len(seen) == 1)  # it reached the server: it is open there
            assert gate.in_flight == 0
            assert await gate.drain(0.05) is True  # nothing to wait for
            writer.write((json.dumps(CALL) + "\n").encode())
            await writer.drain()
            await _until(lambda: len(seen) == 2)
            assert gate.in_flight == 1
            assert await gate.drain(0.05) is False
        finally:
            await _close(writer, server)

    async def test_a_listen_ANSWERED_or_cancelled_later_never_drives_the_count_negative(
        self,
    ) -> None:
        # The listen's eventual result (a graceful close) and a cancel of it must not "end" a
        # call that was never begun -- that would release a REAL call's wait early.
        gate = StopGate()

        async def answers_the_listen(read: Any, write: Any) -> None:
            async for msg in read:
                m = msg.message
                if isinstance(m, types.JSONRPCRequest) and m.method == "subscriptions/listen":
                    reply = types.JSONRPCResponse(jsonrpc="2.0", id=m.id, result={})
                    await write.send(SessionMessage(reply))

        server, reader, writer = await _serve_with(gate, answers_the_listen)
        try:
            writer.write((json.dumps(CALL) + "\n").encode())  # a real call, never answered
            await writer.drain()
            await _until(lambda: gate.in_flight == 1)
            writer.write((json.dumps(LISTEN) + "\n").encode())
            await writer.drain()
            assert json.loads(await asyncio.wait_for(reader.readline(), 5))["id"] == "listen-1"
            cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled",
                      "params": {"requestId": "listen-1"}}  # fmt: skip
            writer.write((json.dumps(cancel) + "\n").encode())
            await writer.drain()
            await asyncio.sleep(0.1)
            assert gate.in_flight == 1  # still the call, and only the call
        finally:
            await _close(writer, server)


async def _close(writer: asyncio.StreamWriter, server: asyncio.Server) -> None:
    """Close the test's end, then the server, and WAIT for its handler so none is left pending."""
    writer.close()
    with contextlib.suppress(ConnectionError):
        await writer.wait_closed()
    server.close()
    await asyncio.wait_for(server.wait_closed(), READ_DEADLINE_S)


async def _until(cond: Any) -> None:
    for _ in range(500):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never became true")


# ------------------------------------------------------------------ the shutdown line
class TestTheShutdownLineNamesItsCause:
    async def test_a_STOP_says_stop_requested(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="vam_mcp.shared_hub")
        with _hub(tmp_path) as hub:
            await _stop(hub)
        lines = [r.getMessage() for r in caplog.records if "shutting down" in r.getMessage()]
        assert lines == ["stop requested: shutting down"]

    def test_the_LINGER_says_no_sessions(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="vam_mcp.shared_hub")
        with _hub(tmp_path, linger="1") as hub:
            assert hub.done.wait(READ_DEADLINE_S), "the idle hub never exited"
        lines = [r.getMessage() for r in caplog.records if "shutting down" in r.getMessage()]
        assert lines == ["no sessions for 1s: shutting down"]


# ------------------------------------------------------------------ attaching during the stop
class TestAnAttachDuringTheStop:
    def test_is_ACCEPTED_told_at_once_its_call_NOT_run_and_it_does_not_delay_the_stop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Decided (D-065): accepted, not refused. Refusing would send its proxy to spawn a hub that
        # cannot bind the port the stopping hub still holds. Accepted, it is told the hub is
        # stopping, nothing of it runs here, and it is hung up on with everyone else.
        held = _HeldCall(monkeypatch, hold=1.5)  # keeps the drain open while B attaches
        # G-054: a second drain for B would be a whole DRAIN_S; at 60 s it is unmistakable, and the
        # bound below leaves ~10x room over A's 1.5 s call and the settle (measured 1.8 s).
        monkeypatch.setattr(shared_hub, "DRAIN_S", 60.0)
        with _hub(tmp_path) as hub:
            a = shared_hub.try_attach(hub.state, identity=ME)
            assert a is not None
            sock_a = a[0]
            sock_a.settimeout(READ_DEADLINE_S)
            reader_a = _session(sock_a)  # a legacy session: initialize first
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "vam_health", "arguments": {}}}  # fmt: skip
            sock_a.sendall((json.dumps(call) + "\n").encode())
            assert held.started.wait(READ_DEADLINE_S)
            began = time.monotonic()
            assert shared_hub.stop_daemon(hub.env, hub.port)

            b = shared_hub.try_attach(hub.state, identity=ME)  # while the drain waits on A's call
            assert b is not None, "an attach during the stop was refused"
            sock_b = b[0]
            sock_b.settimeout(READ_DEADLINE_S)
            reader_b = sock_b.makefile("rb")
            try:
                first = json.loads(reader_b.readline())
                assert first == {"jsonrpc": "2.0", "method": HUB_STOPPING_METHOD}
                probe = {"jsonrpc": "2.0", "id": 9, "method": "tools/list"}
                sock_b.sendall((json.dumps(probe) + "\n").encode())
                answer = json.loads(reader_b.readline())
                assert answer["id"] == 9
                assert answer["error"]["code"] == ERR_HUB_STOPPING_NOT_RUN
                assert hub.done.wait(READ_DEADLINE_S)
                took = time.monotonic() - began
                assert reader_b.read() == b""  # hung up on, so its proxy reattaches
                # A's call was waited for and ANSWERED (B did not cut the drain short).
                answers = [json.loads(line) for line in reader_a.read().splitlines()]
                assert [m.get("id") for m in answers if "id" in m] == [2]
                assert "result" in next(m for m in answers if m.get("id") == 2)
            finally:
                reader_b.close()
                sock_b.close()
                reader_a.close()
                sock_a.close()
        # A's 1.5 s call, the settle and teardown -- not a second drain for B.
        assert took < 20.0, f"the stop took {took:.2f}s"
