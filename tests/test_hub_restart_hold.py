# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A hub restart is INVISIBLE to a session.

Without these, a restart would surface as errors: "NOT sent -- retry" (-31001) while the proxy
reattached, and "outcome UNKNOWN" (-31002) for the call that met the dying hub. Three behaviours
prevent that, each safe for EVERY tool, destructive ones included, because none of them ever
repeats a call that may have run:

* the PROXY holds a call it could not send until the replacement link is up, then sends it;
* a STOPPING hub answers new calls -31003 "NOT run" instead of losing them, and the proxy resends
  those to the replacement without showing the client;
* the hub announces the stop to every attached session: its proxy stops writing to the dying link.

A call that was already RUNNING when the hub died stays -31002: it may have happened, so it is
never resent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
from typing import Any

import mcp.types as types
import pytest
from mcp.shared.message import SessionMessage

from tests.test_shared_hub import READ_DEADLINE_S, _adopt, _Client, _FakeDaemon, _initialize
from vam_mcp import shared_hub
from vam_mcp.shared_hub import (
    ERR_HUB_STOPPING_NOT_RUN,
    ERR_LOST_IN_FLIGHT,
    ERR_REATTACHING_NOT_SENT,
    HUB_STOPPING_METHOD,
    HubState,
    StopGate,
    serve_mcp_over_stream,
)

STATE = HubState(
    pid=1, vam_port=0, client_port=0, token="", started=0, fingerprint="", version="0.0.1", attach=1
)


def _links(*daemons: _FakeDaemon, gate: threading.Event | None = None) -> Any:
    """A connect() handing out the given fake daemons in order, optionally waiting on `gate`
    before each one after the first (a slow reattach)."""
    it = iter(daemons)
    calls = {"n": 0}

    def connect() -> tuple[socket.socket, str, HubState]:
        calls["n"] += 1
        if calls["n"] > 1 and gate is not None:
            assert gate.wait(READ_DEADLINE_S), "the test never released the reattach"
        link = next(it, None)
        if link is None:
            raise shared_hub.AttachFailed("no more fake daemons")
        return link.theirs, "session", STATE

    return connect


CALL = {"jsonrpc": "2.0", "id": 31, "method": "tools/call", "params": {"name": "x"}}


class TestTheProxyHoldsACallThroughAReattach:
    def test_a_call_made_DURING_a_reattach_reaches_the_replacement(self) -> None:
        first, second = _FakeDaemon(), _FakeDaemon()
        release = threading.Event()
        client = _Client(_links(first, second, gate=release))
        try:
            _initialize(client, first)
            first.die()
            _wait_until(lambda: client.proxy._sock is None)
            client.send(CALL)  # sent while the reattach is still blocked
            release.set()
            _adopt(client, second)
            assert second.recv()["id"] == 31  # held, then sent once the new link was up
            second.send({"jsonrpc": "2.0", "id": 31, "result": {"ok": True}})
            assert client.recv() == {"jsonrpc": "2.0", "id": 31, "result": {"ok": True}}
        finally:
            release.set()
            client.close()
            second.die()
            client.runner.join(10)

    def test_a_held_call_is_answered_NOT_SENT_when_the_reattach_GIVES_UP(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shared_hub, "REATTACH_BACKOFF_S", 0.0)
        first = _FakeDaemon()
        release = threading.Event()
        client = _Client(_links(first, gate=release), max_reattach=1)
        try:
            _initialize(client, first)
            first.die()
            _wait_until(lambda: client.proxy._sock is None)
            client.send(CALL)
            release.set()  # ...and there is no replacement
            answer = client.recv()
            assert answer["id"] == 31
            assert answer["error"]["code"] == ERR_REATTACHING_NOT_SENT
        finally:
            release.set()
            client.close()
            client.runner.join(10)

    def test_a_call_is_held_only_up_to_the_HOLD_LIMIT(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shared_hub, "REATTACH_HOLD_S", 0.3)
        first, second = _FakeDaemon(), _FakeDaemon()
        release = threading.Event()
        client = _Client(_links(first, second, gate=release))
        try:
            _initialize(client, first)
            first.die()
            _wait_until(lambda: client.proxy._sock is None)
            client.send(CALL)
            answer = client.recv()  # the reattach is still blocked: the hold runs out
            assert answer["id"] == 31
            assert answer["error"]["code"] == ERR_REATTACHING_NOT_SENT
        finally:
            release.set()
            client.close()
            second.die()
            client.runner.join(10)


class TestANotRunReplyIsResentNotShown:
    def test_a_NOT_RUN_answer_from_a_stopping_hub_is_RESENT_to_the_replacement(self) -> None:
        first, second = _FakeDaemon(), _FakeDaemon()
        client = _Client(_links(first, second))
        try:
            _initialize(client, first)
            client.send(CALL)
            assert first.recv()["id"] == 31
            not_run = {"code": ERR_HUB_STOPPING_NOT_RUN, "message": "hub stopping; NOT run"}
            first.send({"jsonrpc": "2.0", "id": 31, "error": not_run})
            first.die()
            _adopt(client, second)
            assert second.recv() == CALL  # the same request, unchanged
            second.send({"jsonrpc": "2.0", "id": 31, "result": {"ok": True}})
            # The client never saw the -31003: only the real answer.
            assert client.recv() == {"jsonrpc": "2.0", "id": 31, "result": {"ok": True}}
        finally:
            client.close()
            second.die()
            client.runner.join(10)

    def test_a_NOT_RUN_call_with_no_replacement_is_NOT_SENT_not_lost(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # It is KNOWN not to have run, so "outcome UNKNOWN" would be a lie.
        monkeypatch.setattr(shared_hub, "REATTACH_BACKOFF_S", 0.0)
        first = _FakeDaemon()
        client = _Client(_links(first), max_reattach=1)
        try:
            _initialize(client, first)
            client.send(CALL)
            assert first.recv()["id"] == 31
            not_run = {"code": ERR_HUB_STOPPING_NOT_RUN, "message": "hub stopping; NOT run"}
            first.send({"jsonrpc": "2.0", "id": 31, "error": not_run})
            first.die()
            answer = client.recv()
            assert answer["id"] == 31
            assert answer["error"]["code"] == ERR_REATTACHING_NOT_SENT
        finally:
            client.close()
            client.runner.join(10)

    def test_a_call_that_was_RUNNING_is_still_outcome_unknown_never_resent(self) -> None:
        # The safety line: it may have happened, so it must not run twice.
        first, second = _FakeDaemon(), _FakeDaemon()
        client = _Client(_links(first, second))
        try:
            _initialize(client, first)
            client.send(CALL)
            assert first.recv()["id"] == 31
            first.die()
            answer = client.recv()
            assert answer["id"] == 31
            assert answer["error"]["code"] == ERR_LOST_IN_FLIGHT
            _adopt(client, second)
            client.send({"jsonrpc": "2.0", "id": 32, "method": "tools/list"})
            assert second.recv()["id"] == 32  # NOT 31: nothing was resent
        finally:
            client.close()
            second.die()
            client.runner.join(10)


class TestTheStopNoticeStopsWritesToADyingLink:
    def test_after_the_notice_a_call_waits_for_the_replacement(self) -> None:
        first, second = _FakeDaemon(), _FakeDaemon()
        client = _Client(_links(first, second))
        try:
            _initialize(client, first)
            first.send({"jsonrpc": "2.0", "method": HUB_STOPPING_METHOD})
            # The notice is for the proxy, never the client. Give the proxy a moment to read it.
            _wait_until(lambda: client.proxy._draining)
            client.send(CALL)
            # The call is HELD while the old link is still up (not merely sent after it died) ...
            _wait_until(lambda: bool(client.proxy._unsent))
            # ... and nothing was written to the dying link.
            first.ours.settimeout(0.2)
            with pytest.raises(TimeoutError):
                first.recv()
            first.die()
            _adopt(client, second)
            assert second.recv()["id"] == 31  # not written to the dying link
            second.send({"jsonrpc": "2.0", "id": 31, "result": {}})
            assert client.recv()["id"] == 31
        finally:
            client.close()
            second.die()
            client.runner.join(10)


def _wait_until(cond: Any, timeout: float = READ_DEADLINE_S) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition never became true"
        time.sleep(0.01)


# --------------------------------------------------------------------------- the hub's side
async def _serve(gate: StopGate) -> tuple[Any, Any, list[Any], Any]:
    """A real serve_mcp_over_stream on a loopback socket; `run` records what reached it."""
    seen: list[Any] = []

    async def run(read: Any, write: Any) -> None:
        async for msg in read:
            seen.append(msg)
            m = getattr(msg, "message", None)
            if m is not None and getattr(m, "id", None) is not None:
                reply = types.JSONRPCResponse(jsonrpc="2.0", id=m.id, result={})
                await write.send(SessionMessage(reply))

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await serve_mcp_over_stream(reader, writer, run, gate=gate)

    server = await asyncio.start_server(on_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    return server, (reader, writer), seen, port


async def _line(reader: asyncio.StreamReader) -> dict[str, Any]:
    return json.loads(await asyncio.wait_for(reader.readline(), READ_DEADLINE_S))  # type: ignore[no-any-return]


REQ = {"jsonrpc": "2.0", "id": 5, "method": "tools/list"}


class TestAStoppingHubSaysNotRun:
    async def test_a_request_after_the_stop_is_answered_NOT_RUN_and_never_reaches_the_server(
        self,
    ) -> None:
        gate = StopGate()
        server, (reader, writer), seen, _ = await _serve(gate)
        try:
            gate.stopping.set()
            writer.write((json.dumps(REQ) + "\n").encode())
            await writer.drain()
            answer = await _line(reader)
            if answer.get("method") == HUB_STOPPING_METHOD:  # the stop notice may come first
                answer = await _line(reader)
            assert answer["id"] == 5
            assert answer["error"]["code"] == ERR_HUB_STOPPING_NOT_RUN
            assert seen == []
        finally:
            writer.close()
            server.close()

    async def test_an_attached_session_is_TOLD_the_hub_is_stopping(self) -> None:
        gate = StopGate()
        server, (reader, writer), _, _ = await _serve(gate)
        try:
            await asyncio.sleep(0.05)
            gate.stopping.set()
            notice = await _line(reader)
            assert notice == {"jsonrpc": "2.0", "method": HUB_STOPPING_METHOD}
        finally:
            writer.close()
            server.close()

    async def test_the_drain_waits_for_a_RUNNING_call_and_gives_up_at_its_limit(self) -> None:
        gate = StopGate()
        gate.begin()
        assert await gate.drain(0.05) is False  # still running at the limit
        gate.end()
        assert await gate.drain(0.05) is True

    async def test_requests_in_flight_are_COUNTED_until_answered(self) -> None:
        gate = StopGate()
        counted: list[int] = []

        async def run(read: Any, write: Any) -> None:
            async for msg in read:
                counted.append(gate.in_flight)
                reply = types.JSONRPCResponse(jsonrpc="2.0", id=msg.message.id, result={})
                await write.send(SessionMessage(reply))

        server, reader, writer = await _serve_with(gate, run)
        try:
            writer.write((json.dumps(REQ) + "\n").encode())
            await writer.drain()
            assert (await _line(reader))["id"] == 5
            assert counted == [1]
            assert gate.in_flight == 0
        finally:
            writer.close()
            server.close()


def test_the_not_run_code_is_an_application_code() -> None:
    assert ERR_HUB_STOPPING_NOT_RUN == -31003


class _DeadSock:
    """A link whose writes fail but which the proxy has not yet dropped (it has not read EOF)."""

    def sendall(self, _data: bytes) -> None:
        raise OSError("peer gone")


def test_a_held_call_waits_for_a_DIFFERENT_link_than_the_one_that_refused_it() -> None:
    out_sock, _peer = socket.socketpair()
    proxy = shared_hub.Proxy({}, out_sock.makefile("rb"), out_sock.makefile("wb"))
    dead = _DeadSock()
    proxy._sock = dead  # type: ignore[assignment]
    good_ours, good_theirs = socket.socketpair()
    good_theirs.settimeout(READ_DEADLINE_S)

    def replace() -> None:
        import time

        time.sleep(0.2)
        with proxy._link_changed:
            proxy._sock = good_ours
            proxy._link_changed.notify_all()

    threading.Thread(target=replace, daemon=True).start()
    line = json.dumps(CALL).encode() + b"\n"
    assert proxy._hold_and_send(line, dead) is True  # type: ignore[arg-type]
    assert json.loads(good_theirs.makefile("rb").readline())["id"] == 31
    for s in (out_sock, _peer, good_ours, good_theirs):
        s.close()


class TestTheDrainSeesACallThatIsStillRunning:
    async def test_a_RUNNING_call_keeps_the_drain_waiting(self) -> None:
        gate = StopGate()
        answer_now = asyncio.Event()

        async def run(read: Any, write: Any) -> None:
            async for msg in read:
                m = getattr(msg, "message", None)
                if m is not None and getattr(m, "id", None) is not None:
                    await answer_now.wait()  # the call is "running"
                    reply = types.JSONRPCResponse(jsonrpc="2.0", id=m.id, result={})
                    await write.send(SessionMessage(reply))

        async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await serve_mcp_over_stream(reader, writer, run, gate=gate)

        server = await asyncio.start_server(on_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write((json.dumps(REQ) + "\n").encode())
            await writer.drain()
            await asyncio.sleep(0.1)  # the hub has read it and started "running" it
            assert await gate.drain(0.05) is False
            answer_now.set()
            assert (await _line(reader))["id"] == 5
            assert await gate.drain(1.0) is True
        finally:
            answer_now.set()
            writer.close()
            server.close()


# ---------------------------------------------- edge cases of the hold and the resend
def test_a_client_that_never_sent_INITIALIZE_still_gets_its_NOT_RUN_call_resent() -> None:
    # A client of the sessionless protocol era sends no initialize, so there is no handshake to
    # replay -- the resend must not depend on the replay branch, or the call is silently dropped.
    first, second = _FakeDaemon(), _FakeDaemon()
    client = _Client(_links(first, second))
    try:
        client.send(CALL)
        assert first.recv()["id"] == 31
        not_run = {"code": ERR_HUB_STOPPING_NOT_RUN, "message": "hub stopping; NOT run"}
        first.send({"jsonrpc": "2.0", "id": 31, "error": not_run})
        first.die()
        assert second.recv() == CALL  # no replay first: there was no initialize
        second.send({"jsonrpc": "2.0", "id": 31, "result": {"ok": True}})
        assert client.recv() == {"jsonrpc": "2.0", "id": 31, "result": {"ok": True}}
    finally:
        client.close()
        second.die()
        client.runner.join(10)


class _FlakySock:
    """Accepts the first `ok` writes, then fails: a replacement that dies mid-resend."""

    def __init__(self, ok: int) -> None:
        self.ok = ok
        self.written: list[bytes] = []

    def sendall(self, data: bytes) -> None:
        if len(self.written) >= self.ok:
            raise OSError("replacement died")
        self.written.append(data)


def _bare_proxy() -> tuple[shared_hub.Proxy, Any, list[socket.socket]]:
    out_sock, read_sock = socket.socketpair()
    read_sock.settimeout(READ_DEADLINE_S)
    proxy = shared_hub.Proxy({}, out_sock.makefile("rb"), out_sock.makefile("wb"))
    return proxy, read_sock.makefile("rb"), [out_sock, read_sock]


def test_a_resend_that_fails_PARTWAY_never_sends_the_written_call_again() -> None:
    proxy, client_out, socks = _bare_proxy()
    lines = []
    for rid in (41, 42):
        line = json.dumps({"jsonrpc": "2.0", "id": rid, "method": "tools/call"}).encode() + b"\n"
        proxy._note_outbound(line)
        proxy._unsent.discard(json.dumps(rid))  # it WAS sent to the old hub, which said NOT run
        lines.append(line)
    proxy._resend = list(lines)
    flaky = _FlakySock(ok=1)
    with pytest.raises(OSError):
        proxy._write_resend(flaky)  # type: ignore[arg-type]
    assert flaky.written == [lines[0]]
    # 41 reached the dying replacement: it may have run there, so it is NEVER resent ...
    assert proxy._resend == [lines[1]]
    answer = json.loads(client_out.readline())
    assert answer["id"] == 41 and answer["error"]["code"] == ERR_LOST_IN_FLIGHT
    for s in socks:
        s.close()


class _LockCheckingDict(dict):  # type: ignore[type-arg]
    def __init__(self, lock: Any) -> None:
        super().__init__()
        self.lock = lock

    def pop(self, *args: Any) -> Any:
        assert self.lock.locked(), "shared request state changed outside _outstanding_lock"
        return super().pop(*args)


def test_failing_a_request_changes_shared_state_UNDER_the_lock() -> None:
    proxy, client_out, socks = _bare_proxy()
    line = json.dumps(CALL).encode() + b"\n"
    proxy._note_outbound(line)
    checked = _LockCheckingDict(proxy._outstanding_lock)
    checked.update(proxy._outstanding)
    proxy._outstanding = checked
    proxy._fail_request(line)
    assert json.loads(client_out.readline())["error"]["code"] == ERR_REATTACHING_NOT_SENT
    for s in socks:
        s.close()


def test_a_hold_keeps_trying_until_its_deadline_not_once() -> None:
    proxy, _client_out, socks = _bare_proxy()
    first_dead, second_dead = _DeadSock(), _DeadSock()
    proxy._sock = first_dead  # type: ignore[assignment]
    good_ours, good_theirs = socket.socketpair()
    good_theirs.settimeout(READ_DEADLINE_S)

    def churn() -> None:
        import time

        time.sleep(0.1)
        with proxy._link_changed:  # a replacement that is ALSO already dead
            proxy._sock = second_dead  # type: ignore[assignment]
            proxy._link_changed.notify_all()
        time.sleep(0.2)
        with proxy._link_changed:
            proxy._sock = good_ours
            proxy._link_changed.notify_all()

    threading.Thread(target=churn, daemon=True).start()
    line = json.dumps(CALL).encode() + b"\n"
    assert proxy._hold_and_send(line, first_dead) is True  # type: ignore[arg-type]
    assert json.loads(good_theirs.makefile("rb").readline())["id"] == 31
    for s in [*socks, good_ours, good_theirs]:
        s.close()


def test_a_NOTIFICATION_is_never_held_it_goes_to_the_draining_link() -> None:
    # A cancel must reach the hub where the call is RUNNING, not wait for the next one.
    proxy, _client_out, socks = _bare_proxy()
    ours, theirs = socket.socketpair()
    theirs.settimeout(READ_DEADLINE_S)
    proxy._sock = ours
    proxy._draining = True
    cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}
    proxy._forward((json.dumps(cancel) + "\n").encode())
    assert json.loads(theirs.makefile("rb").readline()) == cancel
    for s in [*socks, ours, theirs]:
        s.close()


async def _serve_with(gate: StopGate, run: Any) -> tuple[Any, Any, Any]:
    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await serve_mcp_over_stream(reader, writer, run, gate=gate)

    server = await asyncio.start_server(on_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    return server, reader, writer


async def _never_answers(read: Any, write: Any) -> None:
    async for _msg in read:
        pass


async def _settle(cond: Any) -> None:
    for _ in range(200):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never became true")


class TestTheRunningCountNeverLeaks:
    async def test_a_CANCELLED_call_stops_counting(self) -> None:
        # SDK 2.x never answers a request the client cancelled (Esc on a tool call).
        gate = StopGate()
        server, reader, writer = await _serve_with(gate, _never_answers)
        try:
            writer.write((json.dumps(REQ) + "\n").encode())
            await writer.drain()
            await _settle(lambda: gate.in_flight == 1)
            cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled",
                      "params": {"requestId": 5}}  # fmt: skip
            writer.write((json.dumps(cancel) + "\n").encode())
            await writer.drain()
            await _settle(lambda: gate.in_flight == 0)
        finally:
            writer.close()
            server.close()

    async def test_an_INVALID_request_is_never_counted(self) -> None:
        gate = StopGate()
        server, reader, writer = await _serve_with(gate, _never_answers)
        try:
            bad = {"jsonrpc": "2.0", "id": 6, "method": 12345}
            writer.write((json.dumps(bad) + "\n").encode())
            writer.write((json.dumps(REQ) + "\n").encode())
            await writer.drain()
            await _settle(lambda: gate.in_flight >= 1)
            await asyncio.sleep(0.05)
            assert gate.in_flight == 1  # only the valid one
        finally:
            writer.close()
            server.close()

    async def test_a_CLOSED_stream_releases_what_it_was_counting(self) -> None:
        gate = StopGate()
        server, reader, writer = await _serve_with(gate, _never_answers)
        try:
            writer.write((json.dumps(REQ) + "\n").encode())
            await writer.drain()
            await _settle(lambda: gate.in_flight == 1)
            writer.close()
            await _settle(lambda: gate.in_flight == 0)
        finally:
            server.close()


async def test_a_final_line_WITHOUT_its_newline_is_never_run() -> None:
    # A proxy whose write failed after all but the newline holds and resends the call: the hub
    # must not ALSO run the truncated copy it saw before EOF.
    gate = StopGate()
    seen: list[Any] = []

    async def record(read: Any, write: Any) -> None:
        async for msg in read:
            seen.append(msg)

    server, reader, writer = await _serve_with(gate, record)
    try:
        writer.write(json.dumps(REQ).encode())  # no newline
        await writer.drain()
        writer.close()
        await asyncio.sleep(0.2)
        assert seen == []
    finally:
        server.close()


def test_EVERY_attached_session_is_told_before_the_hub_hangs_up(tmp_path: Any) -> None:
    # There is no `holds` flag. Every proxy holds calls through a reattach, so every attached
    # session is told; its hello asks for nothing.
    from tests.test_shared_hub import _env, _free_port

    port = _free_port()
    env = _env(tmp_path, port, linger="60")
    loop = asyncio.new_event_loop()
    done = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        with contextlib.suppress(BaseException):
            loop.run_until_complete(shared_hub.run_daemon(env=env, port=port))
        done.set()

    threading.Thread(target=run, daemon=True).start()
    _wait_until(lambda: shared_hub.read_state(shared_hub.state_path(env, port)) is not None)
    state = shared_hub.read_state(shared_hub.state_path(env, port))
    assert state is not None
    sock = socket.create_connection(("127.0.0.1", state.client_port), timeout=READ_DEADLINE_S)
    try:
        hello = shared_hub.attach_hello(identity=("claude:hold", 4242), token=state.token)
        assert set(hello) == {shared_hub.ATTACH_KEY, "token", "session", "session_pid"}
        sock.sendall((json.dumps(hello) + "\n").encode())
        reader = sock.makefile("rb")
        assert json.loads(reader.readline())["attached"] is True
        assert shared_hub.stop_daemon(env, port)
        assert done.wait(READ_DEADLINE_S)
        rest = [json.loads(line) for line in reader.read().splitlines() if line.strip()]
        assert rest == [{"jsonrpc": "2.0", "method": HUB_STOPPING_METHOD}]  # told, then closed
    finally:
        sock.close()
        if not done.is_set():
            loop.call_soon_threadsafe(lambda: [t.cancel() for t in asyncio.all_tasks(loop)])
