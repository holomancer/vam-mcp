# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Pre-release cleanup A, Task 3 (spec D4, D5, D6): the handshake, the attach, a departed session.

* D6: the VaM link accepts a PROOF over a fresh, single-use challenge and nothing else. A plaintext
  token is refused, and never reaches a refusal's payload or the log.
* D4: a session attaches only with an identity: a session id that is a non-empty string other than
  the reserved `human`, and a pid that is an int from 1 to 2**32 - 1 (a Windows process id is a
  DWORD; final fix wave M1). A refusal reaches the user with its
  reason and starts no daemon; `ping_hub` (doctor, `hub status`) still says alive. A non-ASCII
  attach token is a refusal, not a crash that leaves the connection open (inventory S1).
* D5: a call still running after its session's last connection closed finishes with its own
  result, takes nothing and writes nothing to the lease. A motion or frames run it started is
  owned by the session that asked, so the release hook stops it.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import os
import socket
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests import test_shared_hub
from tests.test_shared_hub import READ_DEADLINE_S, _env
from vam_mcp import lease, procs, shared_hub
from vam_mcp import lease_gate as lease_gate_module
from vam_mcp.auth import (
    HandshakeVerifier,
    generate_nonce,
    generate_token,
    prove_token,
    verify_handshake,
)
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import is_retriable
from vam_mcp.lease import Requester
from vam_mcp.lease_gate import LEFT_BEFORE_CALL, LEFT_DURING_ACQUIRE, LeaseGate, LeaseHeld
from vam_mcp.net import HandshakeRejected, _perform_handshake
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.shared_hub import HubState
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse
from vam_mcp.wire import Frame, FrameType, encode_frame

#: test_shared_hub's in-process daemon, as a fixture of this module too.
daemon = test_shared_hub.daemon

PROTOCOL = "2"
NOW = 1_000_000_000.0
SECRET = "plaintext-link-token-that-must-never-be-printed"


def _proof(token: str, *, ts: str = str(NOW), nonce: str | None = None) -> dict[str, str]:
    nonce = nonce or generate_nonce()
    return {
        "protocol": PROTOCOL,
        "role": "vam",
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(token, f"{nonce}.{ts}"),
    }


# --------------------------------------------------------------------------------------------------
# D6: the VaM link handshake
# --------------------------------------------------------------------------------------------------


class TestTheLinkAcceptsOnlyAProof:
    def test_there_is_no_switch_that_accepts_a_plaintext_token(self) -> None:
        assert "allow_direct_token" not in inspect.signature(verify_handshake).parameters
        assert "allow_direct_token" not in inspect.signature(HandshakeVerifier).parameters

    def test_a_token_alone_is_refused_however_right_it_is(self) -> None:
        tok = generate_token()
        payload = {"protocol": PROTOCOL, "role": "vam", "token": tok}
        res = verify_handshake(payload, expected_token=tok, expected_protocol=PROTOCOL)
        assert not res.ok and res.reason == "no valid credential (proof required)"
        verifier = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
        assert verifier.verify(payload).reason == "no valid credential (proof required)"

    @pytest.mark.parametrize("missing", ["nonce", "proof", "ts"])
    def test_a_proof_with_a_field_missing_is_refused(self, missing: str) -> None:
        tok = generate_token()
        payload = {k: v for k, v in _proof(tok).items() if k != missing}
        payload["token"] = tok  # a right token beside it changes nothing
        verifier = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
        res = verifier.verify(payload)
        assert not res.ok and res.reason == "malformed proof/nonce/ts"

    def test_a_replayed_frame_is_refused(self) -> None:
        tok = generate_token()
        verifier = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
        frame = _proof(tok)
        assert verifier.verify(frame).ok
        assert verifier.verify(frame).reason == "replayed nonce"

    @pytest.mark.parametrize("ts", [str(NOW - 120.0), str(NOW + 120.0), "soon", ""])
    def test_a_stale_or_unreadable_timestamp_is_refused(self, ts: str) -> None:
        tok = generate_token()
        verifier = HandshakeVerifier(tok, PROTOCOL, max_age_s=30.0, clock=lambda: NOW)
        assert verifier.verify(_proof(tok, ts=ts)).reason == "stale or invalid timestamp"


class _OneFrame:
    """A ByteChannel that delivers one frame and records what the hub sends back."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._data = encode_frame(Frame(type=FrameType.HANDSHAKE, payload=payload))
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def receive(self) -> bytes:
        data, self._data = self._data, b""
        return data

    def close(self) -> None:
        pass


class TestATokenNeverRidesARefusal:
    @pytest.mark.parametrize(
        "payload",
        [
            {"protocol": PROTOCOL, "role": "vam", "token": SECRET},
            {"protocol": PROTOCOL, "role": "vam", "token": SECRET, "proof": "ab", "ts": "1"},
            {"protocol": PROTOCOL, "role": "vam", "token": SECRET, "nonce": "n", "ts": "1"},
            {
                "protocol": PROTOCOL,
                "role": "vam",
                "token": SECRET,
                "nonce": "n",
                "ts": str(NOW),
                "proof": "00",
            },
        ],
    )
    async def test_the_refusal_payload_and_the_log_carry_no_token(
        self, payload: dict[str, Any], caplog: pytest.LogCaptureFixture
    ) -> None:
        verifier = HandshakeVerifier(SECRET, PROTOCOL, clock=lambda: NOW)
        channel = _OneFrame(payload)
        caplog.set_level(logging.DEBUG)
        with pytest.raises(HandshakeRejected) as caught:
            await _perform_handshake(channel, verifier, protocol=PROTOCOL, timeout=2.0)
        exc = caught.value
        assert exc.payload is not None
        assert "token" not in exc.payload
        assert set(exc.payload) <= {"proof", "nonce", "ts"}
        assert SECRET not in repr(exc.payload) and SECRET not in str(exc)
        assert channel.sent == []  # no ack: the hub proved nothing to a refused peer
        assert SECRET not in caplog.text

    async def test_a_refused_dial_in_logs_no_token(self, caplog: pytest.LogCaptureFixture) -> None:
        from vam_mcp.link_diagnosis import REFUSALS
        from vam_mcp.net import serve_vam

        async def handler(_client: object) -> None:  # pragma: no cover - never entered
            raise AssertionError("a refused dial-in reached the handler")

        REFUSALS.clear()
        caplog.set_level(logging.DEBUG)
        server = await serve_vam(
            handler, port=0, verifier=HandshakeVerifier(SECRET, PROTOCOL), protocol=PROTOCOL
        )
        try:
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            frame = Frame(
                type=FrameType.HANDSHAKE,
                payload={"protocol": PROTOCOL, "role": "vam", "token": SECRET},
            )
            writer.write(encode_frame(frame))
            await writer.drain()
            assert await asyncio.wait_for(reader.read(), 2.0) == b""  # dropped, no ack
            writer.close()
        finally:
            REFUSALS.clear()
            server.close()
            await server.wait_closed()
        assert "no valid credential (proof required)" in caplog.text
        assert SECRET not in caplog.text


# --------------------------------------------------------------------------------------------------
# D4: attaching requires an identity
# --------------------------------------------------------------------------------------------------

#: Every hello field a proxy sends, but the identity: each case adds its own.
BAD_IDENTITIES: list[tuple[str, dict[str, Any], str]] = [
    ("no session", {"session_pid": 4242}, "session"),
    ("an empty session", {"session": "", "session_pid": 4242}, "session"),
    ("a blank session", {"session": "   ", "session_pid": 4242}, "session"),
    ("a non-string session", {"session": 5, "session_pid": 4242}, "session"),
    ("the reserved human", {"session": "human", "session_pid": 4242}, "human"),
    ("no pid", {"session": "claude:1"}, "pid"),
    ("a bool pid", {"session": "claude:1", "session_pid": True}, "pid"),
    ("a zero pid", {"session": "claude:1", "session_pid": 0}, "pid"),
    ("a negative pid", {"session": "claude:1", "session_pid": -7}, "pid"),
    ("a string pid", {"session": "claude:1", "session_pid": "4242"}, "pid"),
    ("a float pid", {"session": "claude:1", "session_pid": 4242.0}, "pid"),
    # Final fix wave, M1: no Windows process id is wider than 32 bits (a DWORD), and a holder pid
    # that wide made pid_alive raise in every other session's lease check.
    ("a pid past 32 bits", {"session": "claude:1", "session_pid": 2**32}, "pid"),
    ("a huge pid", {"session": "claude:1", "session_pid": 10**30}, "pid"),
]


class TestTheHelloIsReadStrictly:
    @pytest.mark.parametrize(
        ("fields", "names"),
        [(c[1], c[2]) for c in BAD_IDENTITIES],
        ids=[c[0] for c in BAD_IDENTITIES],
    )
    def test_a_bad_identity_is_a_REASON_never_a_requester(
        self, fields: dict[str, Any], names: str
    ) -> None:
        got = shared_hub.requester_from_hello(fields)
        assert isinstance(got, str), got
        assert names in got

    def test_a_good_identity_is_a_requester(self) -> None:
        got = shared_hub.requester_from_hello({"session": "claude:1", "session_pid": 4242})
        assert got == Requester("claude:1", 4242, via="vam-mcp")

    def test_the_widest_windows_pid_is_still_an_identity(self) -> None:
        # M1's bound is the DWORD's, not one short of it.
        got = shared_hub.requester_from_hello({"session": "claude:1", "session_pid": 0xFFFFFFFF})
        assert got == Requester("claude:1", 0xFFFFFFFF, via="vam-mcp")


class TestAPidNoWindowsProcessCanHave:
    """Final fix wave, M1: the lease checks a holder's (and a queue entry's) pid with pid_alive in
    EVERY session's lease call. ctypes raised ArgumentError for a pid past 32 bits, so one such
    holder -- an attach before identity_refusal bounded it, or a hand-edited lease file -- made
    every other session's require() and status() fail as INTERNAL, and the TTL never helped."""

    @pytest.mark.parametrize("pid", [2**32, 2**63, 10**30])
    def test_pid_alive_says_no_process_instead_of_raising(self, pid: int) -> None:
        assert procs.pid_alive(pid) is False

    def test_a_pid_past_32_bits_is_never_masked_onto_a_live_one(self) -> None:
        """With OpenProcess's pid declared a DWORD, ctypes MASKS a wider int instead of raising:
        2**32 + this process's pid would open this process and read as alive. (The cases above
        passed by luck: their low 32 bits are no live pid.)"""
        assert procs.pid_alive(2**32 + os.getpid()) is False
        assert procs.process_started(2**32 + os.getpid()) is None

    def test_a_hand_edited_holder_pid_never_breaks_another_sessions_lease_calls(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "vam_lease.json"
        doc = lease.empty_doc()
        stamp = lease.iso(datetime.now(UTC))
        doc["holder"] = {
            "session": "claude:huge",
            "pid": 2**32,
            "kind": "agent",
            "label": "hand-edited",
            "via": "vam-mcp",
            "acquired_utc": stamp,
            "heartbeat_utc": stamp,
        }
        lease.write_doc(path, doc)
        gate = LeaseGate(path)  # the REAL pid_alive, as the hub uses
        gate.bind("pMe", Requester("claude:me", os.getpid()))
        assert gate.status("pMe")["holder"] is None  # no process has that pid: not held
        assert gate.require("pMe") is True  # taken, not an INTERNAL error
        assert lease.read_doc(path)["holder"]["session"] == "claude:me"


def _raw(state: HubState, hello: dict[str, Any] | bytes) -> tuple[dict[str, Any], bytes]:
    """Send one hello line; return the hub's reply and whatever followed it until EOF."""
    line = hello if isinstance(hello, bytes) else (json.dumps(hello) + "\n").encode("utf-8")
    with socket.create_connection(("127.0.0.1", state.client_port), timeout=READ_DEADLINE_S) as s:
        s.sendall(line)
        reader = s.makefile("rb")
        first = reader.readline()
        assert first, "the hub answered nothing"
        rest = reader.read()  # returns only once the hub CLOSES the connection
        reader.close()
    return json.loads(first), rest


class TestTheHubRefusesAnAttachWithoutAnIdentity:
    @pytest.mark.parametrize(
        ("fields", "names"),
        [(c[1], c[2]) for c in BAD_IDENTITIES],
        ids=[c[0] for c in BAD_IDENTITIES],
    )
    def test_it_is_refused_with_its_reason_and_opens_no_session(
        self, daemon: Any, fields: dict[str, Any], names: str
    ) -> None:
        state, principals = daemon
        hello = {shared_hub.ATTACH_KEY: 1, "token": state.token, **fields}
        reply, rest = _raw(state, hello)
        assert reply["attached"] is False
        assert names in reply["reason"]
        assert rest == b""  # closed after the refusal
        assert principals == []  # no session was served

    def test_a_good_identity_attaches_and_is_bound(self, daemon: Any) -> None:
        state, _ = daemon
        attached = shared_hub.try_attach(state, identity=("claude:9", os.getpid()))
        assert attached is not None
        try:
            sock, principal = attached
            reader = sock.makefile("rb")
            init = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"},
                },
            }
            sock.sendall((json.dumps(init) + "\n").encode())
            assert json.loads(reader.readline())["id"] == 1
            gate = daemon.routers[-1].lease
            assert gate is not None and gate.session_of(principal) == "claude:9"
            reader.close()
        finally:
            attached[0].close()

    @pytest.mark.parametrize("token", ["té", "☃" * 8, "\ud800"])
    def test_a_non_ASCII_attach_token_is_refused_and_the_connection_closed(
        self, daemon: Any, token: str
    ) -> None:
        state, principals = daemon
        hello = {shared_hub.ATTACH_KEY: 1, "token": token, "session": "c:1", "session_pid": 1}
        reply, rest = _raw(state, (json.dumps(hello) + "\n").encode("ascii"))  # \u escapes
        assert reply == {"attached": False, "reason": "bad or missing attach token"}
        assert rest == b""
        assert principals == []

    def test_the_order_ping_hub_relies_on_stands(self, daemon: Any) -> None:
        # doctor and `hub status`: a tokened hello with no attach key is "unknown request" --
        # checked BEFORE the identity, so a ping with no identity is still answered alive.
        state, principals = daemon
        reply, _ = _raw(state, {"token": state.token})
        assert reply == {"attached": False, "reason": "unknown request"}
        reply, _ = _raw(state, {"token": state.token, "session": "", "session_pid": 0})
        assert reply == {"attached": False, "reason": "unknown request"}
        # ...and the token before everything: a wrong one is the token refusal, identity or not.
        reply, _ = _raw(state, {shared_hub.ATTACH_KEY: 1, "token": "wrong"})
        assert reply == {"attached": False, "reason": "bad or missing attach token"}
        assert shared_hub.ping_hub(state) == "alive"
        assert principals == []


class TestTheProxyShowsARefusal:
    def test_try_attach_RAISES_the_hubs_reason(self, daemon: Any) -> None:
        state, _ = daemon
        with pytest.raises(shared_hub.AttachRefused, match="human"):
            shared_hub.try_attach(state, identity=("human", os.getpid()))

    def test_a_stale_state_files_token_is_still_None_so_a_hub_is_started(self, daemon: Any) -> None:
        # Not a refusal of THIS session: the state file names a hub that is not the one listening
        # (a crashed hub's leftover). Starting one is right, as before.
        state, _ = daemon
        forged = HubState(**{**state.__dict__, "token": "not-the-token"})
        assert shared_hub.try_attach(forged, identity=("claude:1", os.getpid())) is None

    def test_connect_or_spawn_SPAWNS_NOTHING_for_a_refusal(
        self, daemon: Any, tmp_path: Path
    ) -> None:
        state, _ = daemon
        env = _env(tmp_path, 0, linger="30")  # the daemon fixture's state dir
        env["VAM_LEASE_SESSION"] = "human"
        assert shared_hub.read_state(shared_hub.state_path(env, 0)) == state
        spawned: list[Any] = []

        def spawn(_env: Any, _log: Path) -> Any:
            spawned.append(_env)
            raise AssertionError("a daemon was spawned for a refused attach")

        with pytest.raises(shared_hub.AttachRefused) as caught:
            shared_hub.connect_or_spawn(env, spawn=spawn, wait_s=2.0)
        assert spawned == []
        assert "human" in str(caught.value)
        assert "could not attach in time" not in str(caught.value)

    def test_the_proxy_PRINTS_the_reason_and_serves_it_degraded(
        self,
        daemon: Any,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        env = _env(tmp_path, 0, linger="30")
        env["VAM_LEASE_SESSION"] = "human"
        spawned: list[Any] = []

        def no_spawn(*a: Any, **k: Any) -> Any:
            spawned.append(a)
            raise AssertionError("a daemon was spawned for a refused attach")

        degraded: list[str] = []

        async def serve_degraded(reason: str) -> None:
            degraded.append(reason)

        monkeypatch.setattr(shared_hub, "spawn_detached", no_spawn)
        monkeypatch.setattr(shared_hub, "serve_degraded", serve_degraded)
        # A client that has already gone: if the attach were ACCEPTED, the proxy ends at once
        # (exit 0) instead of serving this test's stdin for ever.
        monkeypatch.setattr(sys, "stdin", _Stream(b""))
        monkeypatch.setattr(sys, "stdout", _Stream(b""))
        assert shared_hub.run_proxy(env) == 1
        assert spawned == []
        err = capsys.readouterr().err
        assert "reserved" in err and "human" in err
        assert len(degraded) == 1 and "reserved" in degraded[0]

    def test_with_NO_hub_running_a_refused_identity_starts_NO_hub(self, tmp_path: Path) -> None:
        # Fix round 1, finding 1: VAM_LEASE_SESSION is used verbatim. A daemon spawned for an
        # identity every hub refuses would refuse the hello, then idle out its linger.
        env = _env(tmp_path, test_shared_hub._free_port())
        env["VAM_LEASE_SESSION"] = "human"
        assert shared_hub.read_state(shared_hub.state_path(env, int(env["VAM_MCP_PORT"]))) is None
        spawned: list[Any] = []

        def spawn(_env: Any, _log: Path) -> Any:
            spawned.append(_env)
            raise AssertionError("a daemon was spawned for an identity every hub refuses")

        with pytest.raises(shared_hub.AttachRefused) as caught:
            shared_hub.connect_or_spawn(env, spawn=spawn, wait_s=2.0)
        assert spawned == []
        assert "human" in str(caught.value) and "VAM_LEASE_SESSION" in str(caught.value)

    def test_a_refused_REATTACH_gives_up_at_once(self) -> None:
        calls = {"n": 0}

        def connect() -> tuple[socket.socket, str, HubState]:
            calls["n"] += 1
            raise shared_hub.AttachRefused("VaM MCP: the shared hub refused this session: no")

        proxy = shared_hub.Proxy({}, io.BytesIO(), io.BytesIO(), connect=connect, max_reattach=3)
        assert proxy._reattach() is False
        assert calls["n"] == 1  # the same identity would be refused again: no retries


class TestTheStdioHubRefusesTheSameIdentities:
    # Fix round 1, finding 2: `vam-mcp hub stdio` binds its one principal to session_identity(env)
    # -- verbatim from VAM_LEASE_SESSION -- and as `human` it would act as the user's own hold.
    def test_run_hub_refuses_before_anything_starts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vam_mcp import runtime

        def must_not_start(**_kw: Any) -> Any:
            raise AssertionError("the stdio hub started for a refused identity")

        monkeypatch.setattr(runtime, "running_hub", must_not_start)
        env = _env(tmp_path, test_shared_hub._free_port())
        env["VAM_LEASE_SESSION"] = "human"
        with pytest.raises(runtime.IdentityRefused, match="reserved"):
            asyncio.run(runtime.run_hub(env=env))

    def test_the_cli_prints_the_reason_and_exits_2(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from vam_mcp import runtime
        from vam_mcp.cli import run_cli

        def must_not_start(**_kw: Any) -> Any:
            raise AssertionError("the stdio hub started for a refused identity")

        monkeypatch.setattr(runtime, "running_hub", must_not_start)
        env = _env(tmp_path, test_shared_hub._free_port())
        env["VAM_LEASE_SESSION"] = "human"
        assert run_cli(["hub", "stdio"], env) == 2
        err = capsys.readouterr().err
        assert "reserved" in err and "VAM_LEASE_SESSION" in err


#: A line of nested brackets inside the attach cap: RecursionError in json.loads on 3.11 (from
#: about 1000 levels) and 3.12 (from about 4094).
NESTED = b"[" * (shared_hub.MAX_ATTACH_LINE - 1) + b"\n"


@pytest.fixture
def json_recursion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make json.loads raise on NESTED as 3.11 and 3.12 do, on every interpreter: a newer one
    (3.14, the sweep venv) parses it, and these tests would then guard nothing there. `json` is
    one module, so the test's own parsing goes through this too; only NESTED-like text raises."""
    real = json.loads

    def loads(text: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(text, str) and text.startswith("[[[["):
            raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")
        return real(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)  # the module shared_hub uses: one object


@pytest.mark.usefixtures("json_recursion")
class TestNestedBracketsAreARefusalNotACrash:
    # Fix round 1, finding 6 (the class of S1): RecursionError escaped on_client before the token
    # check, with no answer and the connection open.
    def test_the_hub_answers_and_closes(self, daemon: Any) -> None:
        state, principals = daemon
        reply, rest = _raw(state, NESTED)
        assert reply == {"attached": False, "reason": "bad or missing attach token"}
        assert rest == b""
        assert principals == []

    def test_a_non_string_token_is_no_token(self, daemon: Any) -> None:
        state, _ = daemon
        reply, _ = _raw(state, {shared_hub.ATTACH_KEY: 1, "token": [state.token]})
        assert reply == {"attached": False, "reason": "bad or missing attach token"}

    @pytest.mark.parametrize("client", ["try_attach", "ping_hub", "stop_daemon"])
    def test_a_client_reading_such_a_REPLY_does_not_crash(
        self, tmp_path: Path, client: str
    ) -> None:
        # The same parse on the proxy's side: whatever listens on the recorded port may answer so.
        import threading

        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]

        def answer() -> None:
            conn, _ = server.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(NESTED)

        t = threading.Thread(target=answer, daemon=True)
        t.start()
        state = HubState(
            pid=os.getpid(),
            vam_port=1,
            client_port=port,
            token="t",
            started=0.0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        try:
            if client == "try_attach":
                assert shared_hub.try_attach(state, identity=("claude:1", 1)) is None
            elif client == "ping_hub":
                assert shared_hub.ping_hub(state) == "no answer"
            else:
                env = _env(tmp_path, test_shared_hub._free_port())
                shared_hub.write_state(shared_hub.state_path(env, int(env["VAM_MCP_PORT"])), state)
                assert shared_hub.stop_daemon(env) is False
        finally:
            t.join(READ_DEADLINE_S)
            server.close()


class _Stream:
    """A text stream stand-in whose `.buffer` is a byte stream (what run_proxy reads)."""

    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)


# --------------------------------------------------------------------------------------------------
# D5: a departed session is not an unbound one
# --------------------------------------------------------------------------------------------------

T0 = datetime(2026, 12, 1, 21, 0, 0, tzinfo=UTC)
A = Requester("claude:601", 601, label="the session that leaves")
B = Requester("claude:602", 602, label="another session")
SET_ARGS = {"atom": "Person", "storable": "geometry", "param": "morph", "value": 0.5}
GET_ARGS = {"atom": "Person", "storable": "geometry", "param": "morph"}
MOTION = {
    "mode": "start",
    "atom": "Person",
    "controller": "control",
    "axis": {"x": 0, "y": 0, "z": 1},
    "profile": {"kind": "sine", "amplitude": 0.02, "hz": 1},
    "seconds": 30,
}


class Rig:
    """A real router, dispatcher and gate on a real lease file; VaM is a mock whose replies the
    test can hold back, so a session can leave WHILE its call runs."""

    def __init__(self, tmp_path: Path) -> None:
        self.path = tmp_path / "claude_coord" / "vam_lease.json"
        self.transport = MockVamTransport()
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.hold: dict[str, asyncio.Event] = {}
        self.arrived: dict[str, asyncio.Event] = {}
        replies: dict[str, dict[str, Any]] = {
            "set_param": {"value": 0.5, "before": 0.1},
            "get_param": {"value": 0.1},
            "motion": {"started": True},
            "frames": {"started": True},
        }
        for wire_op, content in replies.items():
            self._serve(wire_op, content)
        self.queue = SerialOpQueue()
        self.queue.start()
        disp = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=ProviderRegistry(),
        )
        self.gate = LeaseGate(self.path, now=lambda: T0, alive=lambda pid: pid in (601, 602))
        self.gate.bind("pA", A)
        self.gate.bind("pB", B)
        self.router = HubRouter(disp, ProviderRegistry(), lease=self.gate)

    def _serve(self, wire_op: str, content: dict[str, Any]) -> None:
        async def handler(args: dict[str, Any]) -> VamResponse:
            self.sent.append((wire_op, dict(args)))
            if wire_op in self.arrived:
                self.arrived[wire_op].set()
            if wire_op in self.hold:
                await self.hold[wire_op].wait()
            return VamResponse(ok=True, content=dict(content))

        self.transport.on_call(wire_op, handler)

    def holding(self, wire_op: str) -> asyncio.Event:
        """Hold `wire_op`'s reply until the returned event is set."""
        self.hold[wire_op] = asyncio.Event()
        self.arrived[wire_op] = asyncio.Event()
        return self.hold[wire_op]

    async def call(self, principal: str, name: str, args: dict[str, Any]) -> Any:
        return await self.router.route(principal, principal, name, args)

    def stops(self, wire_op: str) -> list[dict[str, Any]]:
        return [a for op, a in self.sent if op == wire_op and a.get("mode") == "stop"]

    def lease_bytes(self) -> bytes:
        return self.path.read_bytes() if self.path.exists() else b""


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.fixture
def lease_calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, str]]]:
    """Every acquire, heartbeat and release the gate makes, with the session it acts for."""
    calls: list[tuple[str, str]] = []
    for fn in ("acquire", "heartbeat", "release"):
        real = getattr(lease_gate_module, fn)

        def spy(path: Any, who: Any, *a: Any, _real: Any = real, _fn: str = fn, **k: Any) -> Any:
            calls.append((_fn, who.session if isinstance(who, Requester) else who))
            return _real(path, who, *a, **k)

        monkeypatch.setattr(lease_gate_module, fn, spy)
    yield calls


class TestASessionThatLeavesMidCall:
    async def test_its_set_param_returns_ITS_OWN_result_and_the_lease_is_left_alone(
        self, rig: Rig, lease_calls: list[tuple[str, str]]
    ) -> None:
        release_reply = rig.holding("set_param")
        task = asyncio.ensure_future(rig.call("pA", "vam_core_set_param", SET_ARGS))
        await asyncio.wait_for(rig.arrived["set_param"].wait(), READ_DEADLINE_S)
        rig.gate.unbind("pA")  # its last proxy left: its lease is released here
        after_leaving = rig.lease_bytes()
        assert json.loads(after_leaving)["holder"] is None
        lease_calls.clear()
        release_reply.set()
        result = await asyncio.wait_for(task, READ_DEADLINE_S)
        assert result["value"] == 0.5  # the call's own result, no exception
        assert lease_calls == []
        assert rig.lease_bytes() == after_leaving

    @pytest.mark.parametrize(
        ("name", "args"),
        [
            ("vam_core_get_param", GET_ARGS),
            ("vam_health", {}),
            ("vam_lease", {"mode": "status"}),
        ],
    )
    async def test_a_READ_arriving_after_it_left_answers_and_touches_nothing(
        self, rig: Rig, lease_calls: list[tuple[str, str]], name: str, args: dict[str, Any]
    ) -> None:
        await rig.call("pA", "vam_lease", {"mode": "acquire"})
        rig.gate.unbind("pA")
        before = rig.lease_bytes()
        lease_calls.clear()
        got = await rig.call("pA", name, args)
        assert got is not None
        assert lease_calls == []
        assert rig.lease_bytes() == before

    async def test_its_status_names_NO_identity(self, rig: Rig) -> None:
        rig.gate.unbind("pA")
        status = await rig.call("pA", "vam_lease", {"mode": "status"})
        assert status["you"] is None
        assert "identity_warning" not in status
        health = await rig.call("pA", "vam_health", {})
        assert health["lease"]["you"] is None

    async def test_a_lease_call_after_it_left_takes_nothing(
        self, rig: Rig, lease_calls: list[tuple[str, str]]
    ) -> None:
        rig.gate.unbind("pA")
        before = rig.lease_bytes()
        lease_calls.clear()  # the departure's own release
        acquired = await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "ghost"})
        # Final fix wave, M2: it is told it left BEFORE the call, not that a lease was taken for
        # it and given back -- nothing was taken.
        assert acquired["granted"] is False and acquired["advice"] == LEFT_BEFORE_CALL
        began = time.monotonic()
        waited = await rig.call("pA", "vam_lease", {"mode": "acquire", "wait_s": 30})
        assert waited["granted"] is False and waited["advice"] == LEFT_BEFORE_CALL
        assert time.monotonic() - began < 5.0  # answered at once, not after 30 s of polling
        released = await rig.call("pA", "vam_lease", {"mode": "release"})
        assert released["released"] is False
        assert lease_calls == []
        assert rig.lease_bytes() == before
        assert rig.gate.session_of("pA") is None  # the label never re-bound it

    async def test_a_write_after_it_left_is_refused_and_sends_nothing(
        self, rig: Rig, lease_calls: list[tuple[str, str]]
    ) -> None:
        rig.gate.unbind("pA")
        lease_calls.clear()
        with pytest.raises(HubToolError) as caught:
            await rig.call("pA", "vam_core_set_param", SET_ARGS)
        # Final fix wave, M2: what happened -- it left before the call -- not a lease "being taken
        # ... and given back", when nothing was taken.
        assert str(caught.value) == f"vam_core_set_param: {LEFT_BEFORE_CALL}"  # D-073
        # G-060's parked item: not lease_held, which says "retry" -- a departed session's retry
        # can never succeed.
        assert caught.value.category == "precondition_failed"
        assert not is_retriable(caught.value.category)
        assert rig.sent == []
        assert lease_calls == []

    async def test_a_write_whose_session_leaves_DURING_the_acquire_is_not_retriable(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = lease.acquire

        def leave_then_acquire(*a: Any, **kw: Any) -> Any:
            rig.gate.unbind("pA")
            return real(*a, **kw)

        monkeypatch.setattr(lease_gate_module, "acquire", leave_then_acquire)
        with pytest.raises(HubToolError) as caught:
            await rig.call("pA", "vam_core_set_param", SET_ARGS)
        assert str(caught.value) == f"vam_core_set_param: {LEFT_DURING_ACQUIRE}"  # D-073
        assert caught.value.category == "precondition_failed"
        assert not is_retriable(caught.value.category)
        assert rig.sent == []

    def test_the_left_before_text_claims_nothing_was_taken(self) -> None:
        assert "before this call" in LEFT_BEFORE_CALL
        assert "nothing was taken" in LEFT_BEFORE_CALL
        assert "being taken" not in LEFT_BEFORE_CALL and "given back" not in LEFT_BEFORE_CALL
        # The other text stays for the case it describes: the session left DURING the acquire.
        assert "being taken" in LEFT_DURING_ACQUIRE and "given back" in LEFT_DURING_ACQUIRE

    async def test_a_waiting_acquire_whose_session_leaves_DURING_it_is_told_the_lease_went_back(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = lease.acquire  # what lease_gate imported

        def leave_then_acquire(*a: Any, **kw: Any) -> Any:
            rig.gate.unbind("pA")
            return real(*a, **kw)

        monkeypatch.setattr(lease_gate_module, "acquire", leave_then_acquire)
        began = time.monotonic()
        got = await rig.call("pA", "vam_lease", {"mode": "acquire", "wait_s": 30})
        # Stopped at the FIRST poll, with what happened then (not the next poll's "left before").
        assert got["granted"] is False and got["advice"] == LEFT_DURING_ACQUIRE
        assert time.monotonic() - began < 5.0
        assert json.loads(rig.lease_bytes())["holder"] is None

    async def test_its_undo_list_after_it_left_is_a_clean_refusal(self, rig: Rig) -> None:
        rig.gate.unbind("pA")
        with pytest.raises(HubToolError, match="no session identity") as caught:
            await rig.call("pA", "vam_core_undo", {"mode": "list"})
        assert "last connection to the hub closed" in str(caught.value)
        assert caught.value.category == "precondition_failed"

    async def test_its_motion_stop_after_it_left_never_restores(self, rig: Rig) -> None:
        await rig.call("pA", "vam_core_motion", MOTION)
        rig.gate.unbind("pA")
        await _settle()
        rig.sent.clear()
        await rig.call("pA", "vam_core_motion", {"mode": "stop"})
        assert rig.stops("motion") == [{"mode": "stop", "reason": "lease-released"}]

    @pytest.mark.parametrize(
        ("tool", "wire_op"), [("vam_core_motion", "motion"), ("vam_core_frames", "frames")]
    )
    async def test_a_run_STARTED_as_its_session_left_is_stopped_by_the_release_hook(
        self, rig: Rig, tool: str, wire_op: str
    ) -> None:
        start = MOTION if tool == "vam_core_motion" else {"mode": "start"}
        release_reply = rig.holding(wire_op)
        task = asyncio.ensure_future(rig.call("pA", tool, start))
        await asyncio.wait_for(rig.arrived[wire_op].wait(), READ_DEADLINE_S)
        rig.gate.unbind("pA")  # the release hook fires now, before the run has an owner
        release_reply.set()
        await asyncio.wait_for(task, READ_DEADLINE_S)
        await _settle()
        assert rig.stops(wire_op) == [{"mode": "stop", "reason": "lease-released"}]

    async def test_a_session_that_leaves_just_AFTER_its_lease_was_taken_still_owns_its_run(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The owner is read when the call ENTERS the router, not when it reaches the dispatch: a
        # departure between the two (the acquire runs in a worker thread) must not leave the run
        # filed under no session, which no release would ever stop.
        real_require = rig.gate.require

        def require_then_leave(principal: str) -> bool:
            taken = real_require(principal)
            rig.gate.unbind(principal)
            return taken

        monkeypatch.setattr(rig.gate, "require", require_then_leave)
        await rig.call("pA", "vam_core_motion", MOTION)
        await _settle()
        assert rig.stops("motion") == [{"mode": "stop", "reason": "lease-released"}]
        assert rig.router._motion_owner is None

    async def test_a_run_whose_session_left_and_REATTACHED_during_its_start_is_stopped(
        self, rig: Rig
    ) -> None:
        # Fix round 1, finding 3: the departure released the lease and fired the hook with no owner
        # yet; the session came back through a new proxy before the start returned. Its lease is
        # still gone (another session may hold VaM now), so the run must stop.
        release_reply = rig.holding("motion")
        task = asyncio.ensure_future(rig.call("pA", "vam_core_motion", MOTION))
        await asyncio.wait_for(rig.arrived["motion"].wait(), READ_DEADLINE_S)
        rig.gate.unbind("pA")
        rig.gate.bind("pA-again", A)  # the reattach
        release_reply.set()
        await asyncio.wait_for(task, READ_DEADLINE_S)
        await _settle()
        assert rig.stops("motion") == [{"mode": "stop", "reason": "lease-released"}]

    async def test_a_run_whose_lease_another_proxy_RELEASED_during_its_start_is_stopped(
        self, rig: Rig
    ) -> None:
        # The same session's other proxy gives the lease back while the start runs.
        rig.gate.bind("pA2", A)
        release_reply = rig.holding("motion")
        task = asyncio.ensure_future(rig.call("pA", "vam_core_motion", MOTION))
        await asyncio.wait_for(rig.arrived["motion"].wait(), READ_DEADLINE_S)
        assert (await rig.call("pA2", "vam_lease", {"mode": "release"}))["released"] is True
        release_reply.set()
        await asyncio.wait_for(task, READ_DEADLINE_S)
        await _settle()
        assert rig.stops("motion") == [{"mode": "stop", "reason": "lease-released"}]

    async def test_a_run_whose_session_is_STILL_carried_is_not_stopped(self, rig: Rig) -> None:
        # Another proxy of the same Claude session stays: nothing was released, nothing stops.
        rig.gate.bind("pA2", A)
        release_reply = rig.holding("motion")
        task = asyncio.ensure_future(rig.call("pA", "vam_core_motion", MOTION))
        await asyncio.wait_for(rig.arrived["motion"].wait(), READ_DEADLINE_S)
        rig.gate.unbind("pA")
        release_reply.set()
        await asyncio.wait_for(task, READ_DEADLINE_S)
        await _settle()
        assert rig.stops("motion") == []
        assert rig.router._motion_owner == A.session

    async def test_a_run_whose_hub_is_CLOSING_is_not_stopped(self, rig: Rig) -> None:
        # G-022: the session reattaches to the next hub and keeps its lease; nothing was released.
        release_reply = rig.holding("motion")
        task = asyncio.ensure_future(rig.call("pA", "vam_core_motion", MOTION))
        await asyncio.wait_for(rig.arrived["motion"].wait(), READ_DEADLINE_S)
        rig.gate.hub_closing()
        rig.gate.unbind("pA")
        release_reply.set()
        await asyncio.wait_for(task, READ_DEADLINE_S)
        await _settle()
        assert rig.stops("motion") == []


def test_dispatch_cannot_be_called_without_its_caller() -> None:
    # Fix round 1, finding 4: a default would re-read the owner late, after the call's awaits.
    caller = inspect.signature(HubRouter._dispatch).parameters["caller"]
    assert caller.kind is inspect.Parameter.KEYWORD_ONLY
    assert caller.default is inspect.Parameter.empty


class TestANeverBoundPrincipal:
    """No production principal is unbound (stdio binds "agent", the daemon binds every attach),
    so one is a caller's mistake: refused cleanly, never given a stand-in identity."""

    def test_require_refuses_it_and_takes_nothing(
        self, tmp_path: Path, lease_calls: list[tuple[str, str]]
    ) -> None:
        gate = LeaseGate(tmp_path / "lease.json", now=lambda: T0, alive=lambda _p: True)
        with pytest.raises(lease_gate_module.NoLeaseIdentity) as caught:
            gate.require("nobody")
        assert not isinstance(caught.value, LeaseHeld)  # nobody holds anything (fix 5)
        assert str(caught.value) == lease_gate_module.NO_IDENTITY
        assert lease_calls == []
        assert not (tmp_path / "lease.json").exists()

    def test_a_labelled_acquire_does_not_bind_it(
        self, tmp_path: Path, lease_calls: list[tuple[str, str]]
    ) -> None:
        gate = LeaseGate(tmp_path / "lease.json", now=lambda: T0, alive=lambda _p: True)
        got = gate.tool("nobody", {"mode": "acquire", "label": "a label"})
        assert got["granted"] is False and got["advice"] == lease_gate_module.NO_IDENTITY
        assert gate.session_of("nobody") is None
        assert lease_calls == []

    def test_a_bound_principals_label_is_still_updated(self, tmp_path: Path) -> None:
        gate = LeaseGate(tmp_path / "lease.json", now=lambda: T0, alive=lambda p: p == 601)
        gate.bind("pA", A)
        got = gate.tool("pA", {"mode": "acquire", "label": "renamed"})
        assert got["granted"] is True and got["holder"]["label"] == "renamed"
        found = gate.requester_of("pA")
        assert found is not None and found.label == "renamed"

    async def test_its_waiting_acquire_answers_AT_ONCE(
        self, rig: Rig, lease_calls: list[tuple[str, str]]
    ) -> None:
        began = time.monotonic()
        got = await rig.call("pZ", "vam_lease", {"mode": "acquire", "wait_s": 30})
        assert got["granted"] is False and got["advice"] == lease_gate_module.NO_IDENTITY
        assert time.monotonic() - began < 5.0  # nobody to wait for: not 30 s of polling
        assert lease_calls == []

    async def test_a_write_from_it_is_refused_and_sends_nothing(self, rig: Rig) -> None:
        with pytest.raises(HubToolError, match="no session identity") as caught:
            await rig.call("pZ", "vam_core_set_param", SET_ARGS)
        # Not lease_held ("another session holds VaM"): nobody does, and waiting cannot help.
        assert caught.value.category == "precondition_failed"
        assert rig.sent == []

    async def test_its_undo_is_told_it_never_had_a_session_not_that_one_left(
        self, rig: Rig
    ) -> None:
        # Final fix wave, M2: it never had a session, so no session's connection closed.
        with pytest.raises(HubToolError, match="no session identity") as caught:
            await rig.call("pZ", "vam_core_undo", {"mode": "list"})
        text = str(caught.value)
        assert "never bound" in text
        assert "last connection" not in text and "closed" not in text
        assert caught.value.category == "precondition_failed"
        assert rig.sent == []

    def test_unbinding_it_releases_nothing(
        self, tmp_path: Path, lease_calls: list[tuple[str, str]]
    ) -> None:
        gate = LeaseGate(tmp_path / "lease.json", now=lambda: T0, alive=lambda _p: True)
        gate.unbind("nobody")
        assert lease_calls == []

    def test_its_identity_is_None_and_its_give_back_and_touch_do_nothing(
        self, tmp_path: Path, lease_calls: list[tuple[str, str]]
    ) -> None:
        gate = LeaseGate(tmp_path / "lease.json", now=lambda: T0, alive=lambda _p: True)
        assert gate.identity_of("nobody") is None
        gate.give_back("nobody")
        gate.touch("nobody")
        assert lease_calls == []
