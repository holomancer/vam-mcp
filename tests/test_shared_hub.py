# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-005: N Claude sessions, ONE hub -- and when that is impossible, SAY WHY.

The failure (2026-10-08): five sessions in one folder, each launching `python -m vam_mcp`, each
binding the VaM port; the first won and every other session's server died with "Connection closed".
These tests pin the replacement shape (D-010: one daemon, thin proxies) end to end with real
processes, plus the pieces that are only testable in isolation: the proxy surviving a daemon that
goes away, and the parse that names whoever holds the port.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any

import pytest

from tests import hub_cleanup
from tests.lease_reads import unreadable_here
from vam_mcp import lease, shared_hub
from vam_mcp.lease import Requester
from vam_mcp.shared_hub import (
    REATTACH_ID_PREFIX,
    HubState,
    Proxy,
    clear_state,
    config_fingerprint,
    linger_from_env,
    parse_netstat_listener,
    parse_tasklist_name,
    port_in_use_reason,
    read_state,
    state_path,
    try_attach,
    write_state,
)

#: How long any single read in these tests may block before it counts as a failure.
READ_DEADLINE_S = 10.0
#: The identity a test attach speaks for (D4: an attach without one is refused).
ME = ("claude:test", os.getpid())

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


#: Test VaM ports come from BELOW every OS's ephemeral range (Linux 32768+, Windows/macOS 49152+).
#: A port from bind(0) is ephemeral: once released, any process's outgoing connection can be given
#: it before the daemon binds, and the test fails as a "foreign holder" (see TestTheTestPortCannot-
#: BeStolen). A port here can still be taken by a LISTENER, but that is named, not a silent steal.
_TEST_PORTS = range(20000, 32768)


def _free_port() -> int:
    for _ in range(200):
        port = random.choice(_TEST_PORTS)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise AssertionError("no bindable test port in 20000-32767")


def _env(tmp_path: Path, port: int, linger: str = "1") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("VAM_MCP_")}
    # Strip the caller's VAM_MCP_* settings, then RE-ASSERT the guard: stripping it is how test hubs
    # self-provisioned a test port into the developer's real VaM config (2026-10-09).
    env["VAM_MCP_SELF_PROVISION"] = "false"
    env["VAM_MCP_PORT"] = str(port)
    env["VAM_MCP_STATE_DIR"] = str(tmp_path / "state")
    env["VAM_MCP_HUB_LINGER"] = linger
    # Never the user's real lease beside their VaM install (P6-09): each test hub gets its own.
    env["VAM_MCP_LEASE_FILE"] = str(tmp_path / "lease.json")
    env["PYTHONUNBUFFERED"] = "1"
    hub_cleanup.track(env, port)  # stopped at teardown whatever the code under test does
    return env


def _start_proxy(env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "vam_mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _rpc(proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def _reply(proc: subprocess.Popen[str], want_id: int) -> dict[str, Any]:
    assert proc.stdout is not None
    while True:
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read() if proc.stderr is not None else ""
            raise AssertionError(f"closed stdout before replying; stderr: {err}")
        with_id = json.loads(line)
        if with_id.get("id") == want_id:
            return with_id  # type: ignore[no-any-return]


def _tool_names(proc: subprocess.Popen[str]) -> set[str]:
    _rpc(proc, INIT)
    assert "result" in _reply(proc, 1)
    _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    return {t["name"] for t in _reply(proc, 2)["result"]["tools"]}


def _close(proc: subprocess.Popen[str]) -> str:
    if proc.stdin is not None:
        proc.stdin.close()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:  # pragma: no cover - shutdown regression guard
        proc.kill()
        raise AssertionError("proxy did not exit when its stdin closed") from None
    return proc.stderr.read() if proc.stderr is not None else ""


def _wait_port_free(port: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return True
            except OSError:
                pass
        time.sleep(0.1)
    return False


def _wait_gone(path: Path, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not path.exists():
            return True
        time.sleep(0.1)
    return False


class TestTheTestPortCannotBeStolen:
    def test_a_test_VaM_port_is_BELOW_every_OS_ephemeral_range_and_bindable(self) -> None:
        # CI 2026-10-09 (ubuntu, main 7e42b51): the two-session test picked port 40693 -- inside
        # Linux's ephemeral range (32768-60999) -- released it, and before either daemon bound it
        # some process's OUTGOING connection was auto-assigned that local port. Both daemons lost,
        # no listener existed ("owner unknown"), both sessions degraded. Reproduced exactly with a
        # connected, non-listening socket on the port. 8760 in production is never ephemeral; the
        # tests must not be either. Linux's floor is 32768, Windows'/macOS' 49152.
        for _ in range(50):
            port = _free_port()
            assert 1024 < port < 32768, port
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))


class _FakeHubStart:
    """Stands in for `running_hub`: fails startup with `errors` in turn, then starts."""

    def __init__(self, errors: list[OSError]) -> None:
        self.errors = list(errors)
        self.attempts = 0

    @contextlib.asynccontextmanager
    async def __call__(self, **_: Any) -> Any:
        self.attempts += 1
        if self.errors:
            raise self.errors.pop(0)
        yield object()


def _in_use() -> OSError:
    import errno

    return OSError(errno.EADDRINUSE, "Address already in use")


class TestASimultaneousStartIsRetriedNotLost:
    """THE CI FLAKE, root-caused 2026-10-09 with in-daemon instrumentation on Linux CI: two daemons
    started in the same millisecond BOTH bound the VaM port (SO_REUSEADDR permits that while
    neither listens), then called listen() concurrently and BOTH got EADDRINUSE -- so no hub came
    up and both sessions degraded, with nothing on the port afterwards ("owner unknown")."""

    def _run(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        fake: _FakeHubStart,
        serve_error: OSError | None = None,
    ) -> list[float]:
        slept: list[float] = []

        async def fake_sleep(s: float) -> None:
            slept.append(s)

        async def serve(*_: Any, **__: Any) -> None:
            if serve_error is not None:
                raise serve_error

        monkeypatch.setattr(shared_hub, "running_hub", fake)
        monkeypatch.setattr(shared_hub, "_serve_sessions", serve)
        monkeypatch.setattr(shared_hub, "_bind_retry_sleep", fake_sleep)
        monkeypatch.setattr(shared_hub, "port_owner", lambda port: None)
        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}
        asyncio.run(shared_hub.run_daemon(env=env, port=_free_port()))
        return slept

    def test_a_COLLISION_is_retried_after_a_RANDOM_delay_and_the_hub_starts(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        drawn: list[tuple[float, float]] = []

        def fake_uniform(a: float, b: float) -> float:
            drawn.append((a, b))
            return 0.1234

        monkeypatch.setattr(random, "uniform", fake_uniform)
        fake = _FakeHubStart([_in_use(), _in_use()])
        slept = self._run(monkeypatch, tmp_path, fake)
        assert fake.attempts == 3
        # The delay IS the random draw, over the stated range: a fixed delay would make two
        # colliding daemons retry in lockstep and collide again.
        assert slept == [0.1234, 0.1234]
        assert drawn == [shared_hub.BIND_RETRY_DELAY_S] * 2
        lo, hi = shared_hub.BIND_RETRY_DELAY_S
        assert 0 < lo < hi

    def test_an_error_AFTER_the_hub_is_up_is_not_a_start_race(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        fake = _FakeHubStart([])
        with pytest.raises((OSError, shared_hub.HubAlreadyHeld)):
            self._run(monkeypatch, tmp_path, fake, serve_error=_in_use())
        assert fake.attempts == 1  # a running hub is never restarted by the start-race retry

    def test_a_port_that_STAYS_held_still_fails_readably(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        fake = _FakeHubStart([_in_use()] * 10)
        with pytest.raises(shared_hub.HubAlreadyHeld):
            self._run(monkeypatch, tmp_path, fake)
        assert fake.attempts == shared_hub.BIND_ATTEMPTS

    def test_any_OTHER_startup_error_is_not_retried(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import errno

        fake = _FakeHubStart([OSError(errno.EACCES, "denied")])
        with pytest.raises(OSError) as info:
            self._run(monkeypatch, tmp_path, fake)
        assert not isinstance(info.value, shared_hub.HubAlreadyHeld)
        assert fake.attempts == 1


@pytest.fixture
def live_child() -> Iterator[subprocess.Popen[bytes]]:
    """A REAL live process with a PID of its own: the stand-in for another hub daemon."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL
    )
    try:
        yield child
    finally:
        child.kill()
        child.wait(timeout=20)


def _claim(env: dict[str, str], port: int, pid: int) -> None:
    marker = shared_hub.starting_marker(env, port, pid)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(pid), encoding="utf-8")


def _record(env: dict[str, str], port: int, pid: int, started: float = 0.0) -> None:
    state = HubState(
        pid=pid,
        vam_port=port,
        client_port=1,
        token="t",
        started=started,
        fingerprint="f",
        version="0.0.1",
        attach=1,
    )
    path = state_path(env, port)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_state(path, state)


class TestWhoHoldsThePortIsClassified:
    """G-038d (live 2026-11-28, hub-8760.log line 11816): a start-race LOSER called the winning hub
    "not a shared VaM MCP hub -- most likely an older per-session vam-mcp server", at ERROR.
    `run_daemon` never asked who the holder was. These use REAL live PIDs and real claim/attach
    files; only the OS lookup of the port's owner is given, as the PID it would name."""

    PORT = 8799

    def _env(self, tmp_path: Path) -> dict[str, str]:
        return {shared_hub.ENV_STATE_DIR: str(tmp_path / "state")}

    def test_a_holder_with_a_live_CLAIM_on_the_port_is_a_shared_hub(
        self, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        env = self._env(tmp_path)
        _claim(env, self.PORT, live_child.pid)
        owner = shared_hub.PortOwner(live_child.pid, "python.exe")
        assert shared_hub.holder_is_shared_hub(env, self.PORT, owner) is True

    def test_a_holder_the_ATTACH_FILE_records_is_a_shared_hub(
        self, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # A live hub whose claim file was deleted (a cleaner, by hand) still has its attach file.
        env = self._env(tmp_path)
        _record(env, self.PORT, live_child.pid)
        owner = shared_hub.PortOwner(live_child.pid)
        assert shared_hub.holder_is_shared_hub(env, self.PORT, owner) is True

    def test_a_live_holder_with_neither_is_FOREIGN(
        self, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # client_and_withdrawal_live.py holding 8760 (line 11815) was this case, and was rightly
        # an ERROR.
        env = self._env(tmp_path)
        other = shared_hub.PortOwner(live_child.pid + 1_000_000)
        _claim(env, self.PORT, other.pid)  # someone ELSE's claim, and a dead one
        _record(env, self.PORT, other.pid)
        owner = shared_hub.PortOwner(live_child.pid)
        assert shared_hub.holder_is_shared_hub(env, self.PORT, owner) is False

    def test_a_claim_on_ANOTHER_port_does_not_count(
        self, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        env = self._env(tmp_path)
        _claim(env, self.PORT + 1, live_child.pid)
        _record(env, self.PORT + 1, live_child.pid)
        owner = shared_hub.PortOwner(live_child.pid)
        assert shared_hub.holder_is_shared_hub(env, self.PORT, owner) is False

    def test_an_attach_file_naming_a_DEAD_pid_is_not_proof(self, tmp_path: Path) -> None:
        # PID reuse: the recorded hub died and its PID now belongs to whatever holds the port.
        env = self._env(tmp_path)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=20)
        _record(env, self.PORT, dead.pid)
        owner = shared_hub.PortOwner(dead.pid)
        assert shared_hub.holder_is_shared_hub(env, self.PORT, owner) is False

    def test_an_UNKNOWN_owner_is_never_called_a_hub(
        self, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # A claim by some daemon is not proof that IT holds the port.
        env = self._env(tmp_path)
        _claim(env, self.PORT, live_child.pid)
        assert shared_hub.holder_is_shared_hub(env, self.PORT, None) is False

    def _lose(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, owner_pid: int
    ) -> pytest.ExceptionInfo[shared_hub.HubAlreadyHeld]:
        async def no_sleep(_s: float) -> None:
            return None

        monkeypatch.setattr(shared_hub, "running_hub", _FakeHubStart([_in_use()] * 10))
        monkeypatch.setattr(shared_hub, "_bind_retry_sleep", no_sleep)
        monkeypatch.setattr(
            shared_hub, "port_owner", lambda port: shared_hub.PortOwner(owner_pid, "python.exe")
        )
        with pytest.raises(shared_hub.HubAlreadyHeld) as info:
            asyncio.run(shared_hub.run_daemon(env=self._env(tmp_path), port=self.PORT))
        return info

    def test_a_loser_to_a_SHARED_HUB_says_it_lost_the_start_race(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        _claim(self._env(tmp_path), self.PORT, live_child.pid)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubStartRaceLost)
        text = str(info.value)
        assert "not a shared VaM MCP hub" not in text and "hub stdio" not in text
        assert f"PID {live_child.pid}" in text and "won the start race" in text
        assert f"VaM port {self.PORT}" in text

    def test_a_winner_that_ADVERTISED_after_this_daemon_started_is_still_a_race(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # Live 11816: the winner wrote its attach file at 54.88; the loser was spawned at ~52.
        _record(self._env(tmp_path), self.PORT, live_child.pid, started=time.time() + 60)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubStartRaceLost)

    def test_a_winner_advertised_SECONDS_before_run_daemon_began_is_still_a_race(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # Re-review Important: run_daemon starts ~1.6 s of imports after the spawn, so a winner
        # spawned a moment earlier can advertise BEFORE the loser's run_daemon begins -- in the
        # live incident, plausibly. 3 s before is still a race.
        _record(self._env(tmp_path), self.PORT, live_child.pid, started=time.time() - 3)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubStartRaceLost)

    def test_a_hub_advertised_just_past_the_margin_is_already_running(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # The boundary, pinned as a literal (never against the constant under test): 30 s.
        assert shared_hub.UP_BEFORE_MARGIN_S == 30.0
        _record(self._env(tmp_path), self.PORT, live_child.pid, started=time.time() - 35)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubAlreadyRunning)

    def test_a_hub_advertised_just_INSIDE_the_margin_is_still_a_race(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        _record(self._env(tmp_path), self.PORT, live_child.pid, started=time.time() - 25)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubStartRaceLost)

    def test_an_OLD_attach_file_from_ANOTHER_hub_does_not_make_the_winner_old(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # A dead hub's leftover attach file is old; the claimed winner mid-start is not that hub.
        env = self._env(tmp_path)
        _claim(env, self.PORT, live_child.pid)
        _record(env, self.PORT, live_child.pid + 1_000_000, started=time.time() - 3600)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubStartRaceLost)

    def test_a_hub_that_was_UP_before_this_daemon_started_is_not_called_a_race(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # Review minor 1: a proxy also spawns when an attach to a RUNNING hub fails (wedged, slow),
        # and `hub serve` by hand meets a running hub. Neither is a race, and the session may well
        # not attach: a WARNING-level class, with advice that names the PID.
        env = self._env(tmp_path)
        _claim(env, self.PORT, live_child.pid)
        _record(env, self.PORT, live_child.pid, started=time.time() - 3600)
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert isinstance(info.value, shared_hub.HubAlreadyRunning)
        assert not isinstance(info.value, shared_hub.HubStartRaceLost)
        text = str(info.value)
        assert "won the start race" not in text and "not a shared VaM MCP hub" not in text
        assert f"already holds VaM port {self.PORT}" in text
        assert f"PID {live_child.pid}" in text and "hub stop" in text

    def test_a_loser_to_a_FOREIGN_holder_keeps_the_error_and_the_advice(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        info = self._lose(monkeypatch, tmp_path, live_child.pid)
        assert not isinstance(info.value, shared_hub.HubStartRaceLost)
        assert str(info.value) == port_in_use_reason(
            self.PORT,
            shared_hub.PortOwner(live_child.pid, "python.exe"),
            shared_hub.log_path(self._env(tmp_path), self.PORT),
        )

    def test_a_session_that_could_not_attach_to_the_holding_hub_is_told_THAT(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_child: subprocess.Popen[bytes]
    ) -> None:
        # _explain_exit is what a DEGRADED session shows its agent: the same false advice reached
        # the user there whenever the attach timed out behind a hub that does hold the port.
        env = self._env(tmp_path)
        _claim(env, self.PORT, live_child.pid)
        monkeypatch.setattr(
            shared_hub, "port_owner", lambda port: shared_hub.PortOwner(live_child.pid)
        )
        log = shared_hub.log_path(env, self.PORT)
        text = shared_hub._explain_exit(env, self.PORT, shared_hub.EXIT_PORT_HELD, log)
        assert "not a shared VaM MCP hub" not in text
        assert f"shared VaM MCP hub (PID {live_child.pid})" in text and str(log) in text
        # Review minor 4: `hub stop` needs an answering hub; the PID is the way out when it is not.
        assert f"or end PID {live_child.pid}" in text
        # ... and a foreign holder still gets the original sentence, word for word.
        shared_hub.starting_marker(env, self.PORT, live_child.pid).unlink()
        assert shared_hub._explain_exit(
            env, self.PORT, shared_hub.EXIT_PORT_HELD, log
        ) == port_in_use_reason(self.PORT, shared_hub.PortOwner(live_child.pid), log)

    def test_hub_status_does_not_call_a_starting_hub_foreign(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        live_child: subprocess.Popen[bytes],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from vam_mcp import cli

        env = {**self._env(tmp_path), "VAM_MCP_PORT": str(self.PORT)}
        _claim(env, self.PORT, live_child.pid)  # claimed, port held, no attach file yet
        monkeypatch.setattr(
            shared_hub, "port_owner", lambda port: shared_hub.PortOwner(live_child.pid)
        )
        assert cli.run_cli(["hub", "status"], env=env) == 1
        out = capsys.readouterr().out
        assert "not a shared VaM MCP hub" not in out
        assert f"shared VaM MCP hub (PID {live_child.pid})" in out and "not answering" in out


#: A process that holds a port the way a winning daemon does mid-start: a CLAIM file, then a
#: listener. Prints its OWN pid once it listens: with a venv, `sys.executable` is a launcher whose
#: child interpreter is what holds the port and writes the claim (live: launcher 15252, interpreter
#: 28776), so `Popen.pid` is NOT the holder.
_CLAIMED_LISTENER = (
    "import os, socket, sys, time\n"
    "state, port = sys.argv[1], int(sys.argv[2])\n"
    "os.makedirs(state, exist_ok=True)\n"
    "open(os.path.join(state, 'hub-%d.claim-%d' % (port, os.getpid())), 'w').close()\n"
    "s = socket.socket(); s.bind(('127.0.0.1', port)); s.listen()\n"
    "print('listening %d' % os.getpid(), flush=True)\n"
    "time.sleep(120)\n"
)


def test_a_real_hub_serve_that_loses_the_race_logs_INFO_and_exits_port_held(
    tmp_path: Path,
) -> None:
    # End to end, with the OS naming the holder (netstat on Windows; lsof elsewhere, if installed).
    port = _free_port()
    env = _env(tmp_path, port)
    holder = subprocess.Popen(
        [sys.executable, "-c", _CLAIMED_LISTENER, env["VAM_MCP_STATE_DIR"], str(port)],
        stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
    )
    try:
        assert holder.stdout is not None
        word, pid_text = holder.stdout.readline().split()
        assert word == b"listening"
        holder_pid = int(pid_text)
        owner = shared_hub.port_owner(port)
        assert owner is not None and owner.pid == holder_pid
        done = subprocess.run(
            [sys.executable, "-m", "vam_mcp", "hub", "serve"],
            env=env,
            capture_output=True,
            timeout=120,
            check=False,
        )
    finally:
        holder.kill()
        holder.wait(timeout=20)
    assert done.returncode == shared_hub.EXIT_PORT_HELD, done.stderr
    text = shared_hub.log_path(env, port).read_text(encoding="utf-8")
    assert f"INFO vam_mcp.shared_hub: VaM MCP: another shared hub (PID {holder_pid}" in text
    assert "ERROR" not in text and "not a shared VaM MCP hub" not in text


@pytest.fixture
def dead_pid() -> int:
    """The PID of a process that has EXITED (a real one, so the OS really answers "not running")."""
    child = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)
    child.wait(timeout=60)
    return child.pid


class TestDeadClaimsAreSwept:
    """G-082 (live 2026-12-02): `%LOCALAPPDATA%\\vam-mcp` held about 100 `hub-8760.claim-<pid>`
    files back to October. A daemon removes its own claim when it exits, but one that is killed
    or crashes never does. Every hub now removes, at start, the claims for ITS port whose process
    is gone -- never a live one's, and never another port's."""

    def _plant(self, env: dict[str, str], port: int, *pids: int) -> None:
        for pid in pids:
            _claim(env, port, pid)

    def _claims(self, env: dict[str, str]) -> set[str]:
        return {p.name for p in shared_hub.state_dir(env).glob("hub-*.claim-*")}

    def test_dead_claims_for_this_port_go_and_live_ones_stay(
        self, tmp_path: Path, live_child: subprocess.Popen[bytes], dead_pid: int
    ) -> None:
        env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
        self._plant(env, 8760, dead_pid, live_child.pid, os.getpid(), 2**31 - 2)
        self._plant(env, 8761, dead_pid)  # another port's claim is that port's hub's business
        (tmp_path / "hub-8760.claim-notapid").write_text("x", encoding="utf-8")
        shared_hub.sweep_dead_claims(env, 8760)
        assert self._claims(env) == {
            f"hub-8760.claim-{live_child.pid}",
            f"hub-8760.claim-{os.getpid()}",
            f"hub-8761.claim-{dead_pid}",
            "hub-8760.claim-notapid",
        }

    @pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
    def test_a_claim_that_vanishes_or_is_locked_is_tolerated(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        dead_pid: int,
        error: type[OSError],
    ) -> None:
        env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
        self._plant(env, 8760, dead_pid, 2**31 - 2)
        real_unlink = Path.unlink

        def unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == f"hub-8760.claim-{dead_pid}":
                raise error("another hub got there first, or it is open")
            real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", unlink)
        shared_hub.sweep_dead_claims(env, 8760)  # no raise
        assert self._claims(env) == {f"hub-8760.claim-{dead_pid}"}  # the other one still went

    def test_a_missing_state_folder_is_nothing_to_sweep(self, tmp_path: Path) -> None:
        shared_hub.sweep_dead_claims({"VAM_MCP_STATE_DIR": str(tmp_path / "none")}, 8760)

    def test_a_hub_sweeps_its_port_at_start_before_it_serves(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        live_child: subprocess.Popen[bytes],
        dead_pid: int,
    ) -> None:
        port = _free_port()
        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}
        self._plant(env, port, dead_pid, live_child.pid)
        seen: list[set[str]] = []

        async def serve(*_: Any, **__: Any) -> None:
            seen.append(self._claims(env))

        monkeypatch.setattr(shared_hub, "running_hub", _FakeHubStart([]))
        monkeypatch.setattr(shared_hub, "_serve_sessions", serve)
        asyncio.run(shared_hub.run_daemon(env=env, port=port))
        assert seen == [{f"hub-{port}.claim-{live_child.pid}", f"hub-{port}.claim-{os.getpid()}"}]
        assert self._claims(env) == {f"hub-{port}.claim-{live_child.pid}"}  # its own went too


class TestTheClientIsAllowedToRefreshItsToolList:
    def test_initialize_DECLARES_that_the_tool_list_can_change(self, tmp_path: Path) -> None:
        # P7-04 (live 2026-10-09): a session kept a stale catalogue -- new tools invisible -- after
        # its proxy reattached to a newer hub, although the proxy DOES send tools/list_changed. The
        # hub declared tools.listChanged=false (the SDK default), and a client honours that
        # notification only when the server said its list can change. The registry's own
        # list_changed for plugin-registered tools was ignored for the same reason.
        env = _env(tmp_path, _free_port())
        proxy = _start_proxy(env)
        try:
            _rpc(proxy, INIT)
            caps = _reply(proxy, 1)["result"]["capabilities"]
        finally:
            _close(proxy)
        assert caps["tools"]["listChanged"] is True, caps


class TestTwoSessionsShareOneHub:
    def test_TWO_concurrent_sessions_both_get_the_core_tools_from_ONE_daemon(
        self, tmp_path: Path
    ) -> None:
        # THE G-005 REGRESSION. Under the old shape the second process bound the same VaM port and
        # died with OSError 10048; its client saw "Connection closed" and no tools at all.
        port = _free_port()
        env = _env(tmp_path, port)
        first = _start_proxy(env)
        second = _start_proxy(env)
        try:
            names_first = _tool_names(first)
            names_second = _tool_names(second)
        finally:
            err_first = _close(first)
            err_second = _close(second)

        assert "vam_core_list_atoms" in names_first, err_first
        assert "vam_core_list_atoms" in names_second, err_second
        # And it really is ONE hub, not two that happened to both start.
        pids = [re.search(r"attached to shared hub pid (\d+)", e) for e in (err_first, err_second)]
        assert all(pids), (err_first, err_second)
        assert pids[0] and pids[1] and pids[0].group(1) == pids[1].group(1)

    def test_the_daemon_EXITS_after_the_linger_once_nobody_is_attached(
        self, tmp_path: Path
    ) -> None:
        # A hub nobody uses must not hold the VaM port forever -- the leaked-listener failure the
        # old in-process hub avoided by dying with its one client.
        port = _free_port()
        env = _env(tmp_path, port, linger="1")
        proxy = _start_proxy(env)
        try:
            _tool_names(proxy)
            attach_file = state_path(env, port)
            assert attach_file.exists()
        finally:
            _close(proxy)

        try:
            assert _wait_gone(attach_file), "daemon still advertised after the linger"
            # WAIT for it, with a deadline: the daemon withdraws its attach file FIRST (stop
            # advertising, then tear down), so the listener can still be closing at this instant --
            # an immediate probe flaked on Linux CI (2026-10-09, errno 98).
            assert _wait_port_free(port), "the VaM port is still held after the daemon exited"
        finally:
            # A daemon that does NOT exit (the failure under test) must not outlive the test.
            shared_hub.stop_daemon(env, port)


def _fingerprint_1_1(env: dict[str, str]) -> str:
    """`config_fingerprint` exactly as 1.0.1 and 1.1.0 shipped it (615cdcb0,
    src/vam_mcp/shared_hub.py:222): EVERY `VAM_MCP_*` variable but the state dir and the config
    path, the update switches included. A copy on purpose, not an import: it stands for an older
    install's code, which this branch cannot change."""
    import hashlib

    items = sorted(
        (k, v)
        for k, v in env.items()
        if k.startswith("VAM_MCP_")
        and k not in ("VAM_MCP_STATE_DIR", "VAM_MCP_CONFIG")
        and v.strip()
        and not v.strip().startswith("${")
    )
    return hashlib.sha256(json.dumps(items).encode("utf-8")).hexdigest()[:16]


def _wait_log(path: Path, needle: str, timeout: float = 20.0) -> str:
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        with contextlib.suppress(OSError):
            text = path.read_text(encoding="utf-8", errors="replace")
        if needle in text:
            return text
        time.sleep(0.1)
    raise AssertionError(f"{needle!r} never reached {path}: {text[-2000:]}")


class TestTheUpdateSettingsAreLive:
    """Spec A6 / F1: the update switches are re-read live, so they leave the settings fingerprint,
    and the proxy tells the daemon it spawns which keys came from `config.toml`."""

    def test_spawned_daemon_receives_the_file_keys(self, tmp_path: Path) -> None:
        # A REAL proxy spawns a REAL daemon. The file supplies update_check; auto_update is set in
        # the environment too, so the environment wins it and it must NOT be listed. The daemon
        # re-runs the entry point itself, where every file value is already present: a marker it
        # computed on its own would be empty, so this passes only if the proxy handed it over.
        port = _free_port()
        env = _env(tmp_path, port, linger="30")
        env["VAM_MCP_AUTO_UPDATE"] = "false"
        state = Path(env["VAM_MCP_STATE_DIR"])
        state.mkdir(parents=True, exist_ok=True)
        (state / "config.toml").write_text(
            "update_check = false\nauto_update = true\n", encoding="utf-8"
        )
        proxy = _start_proxy(env)
        try:
            assert "vam_core_list_atoms" in _tool_names(proxy)
            text = _wait_log(shared_hub.log_path(env, port), "settings the config file supplied")
        finally:
            _close(proxy)
        line = next(ln for ln in text.splitlines() if "settings the config file supplied" in ln)
        assert "VAM_MCP_UPDATE_CHECK" in line, line
        assert "VAM_MCP_AUTO_UPDATE" not in line, line
        # The marker never reads as an unknown setting in the daemon (D8 warns about those).
        assert "VAM_MCP_FILE_KEYS is not a VaM MCP setting" not in text

    def test_fingerprint_ignores_the_update_settings(self) -> None:
        base = {"VAM_MCP_PORT": "8760"}
        live = {
            **base,
            "VAM_MCP_UPDATE_CHECK": "false",
            "VAM_MCP_AUTO_UPDATE": "true",
            "VAM_MCP_FILE_KEYS": "VAM_MCP_AUTO_UPDATE",
        }
        assert config_fingerprint(base) == config_fingerprint(live)
        # Still a fingerprint of everything else (the precondition: it can differ at all).
        assert config_fingerprint(live) != config_fingerprint({**live, "VAM_MCP_HUB_LINGER": "5"})
        assert _fingerprint_1_1(live) != _fingerprint_1_1(base)

    def test_a_proxy_meeting_an_older_daemon_fingerprint_is_benign(self, tmp_path: Path) -> None:
        # What a fingerprint mismatch does (1.0.1, 1.1.0 and now: Proxy.run, doctor._hub_check):
        # the proxy prints settings_mismatch_note to stderr and attaches anyway; nothing refuses,
        # restarts or respawns on it. Shown with REAL processes: the daemon's advertised
        # fingerprint is replaced by what a 1.1 daemon started with these settings advertises.
        port = _free_port()
        env = _env(tmp_path, port, linger="30")
        env["VAM_MCP_UPDATE_CHECK"] = "true"
        env["VAM_MCP_AUTO_UPDATE"] = "false"
        first = _start_proxy(env)
        second: subprocess.Popen[str] | None = None
        err_second = ""
        try:
            names_first = _tool_names(first)
            path = state_path(env, port)
            running = read_state(path)
            assert running is not None
            older = _fingerprint_1_1(env)
            # Preconditions: this daemon agrees with this proxy, and a 1.1 one would not.
            assert running.fingerprint == config_fingerprint(env)
            assert older != running.fingerprint
            import dataclasses

            write_state(path, dataclasses.replace(running, fingerprint=older))
            second = _start_proxy(env)
            names_second = _tool_names(second)
            # The first session is still served by the same daemon.
            _rpc(first, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            assert "result" in _reply(first, 3)
        finally:
            err_first = _close(first)
            if second is not None:
                err_second = _close(second)
        assert names_second == names_first and "vam_core_list_atoms" in names_second
        assert shared_hub.settings_mismatch_note() in err_second, err_second
        assert f"attached to shared hub pid {running.pid}" in err_second, err_second
        assert shared_hub.settings_mismatch_note() not in err_first
        # No restart and no second daemon: still the one hub, as advertised.
        after = read_state(path)
        assert after is None or after.pid == running.pid


class TestAPortHeldBySomethingElseIsNamed:
    def test_the_session_is_DEGRADED_not_dead_and_names_the_cause(self, tmp_path: Path) -> None:
        # G-005 ask (b). "Connection closed" told the agent nothing; the cause must reach the
        # session that needs it -- in the server instructions AND behind vam_health.
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = int(holder.getsockname()[1])
        proxy = _start_proxy(_env(tmp_path, port))
        try:
            _rpc(proxy, INIT)
            init = _reply(proxy, 1)
            _rpc(proxy, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            _rpc(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "vam_health", "arguments": {}},
                },
            )
            health = json.loads(_reply(proxy, 2)["result"]["content"][0]["text"])
        finally:
            stderr = _close(proxy)
            holder.close()

        instructions = init["result"]["instructions"]
        assert f"VaM port {port} is held by" in instructions
        assert health["hub_available"] is False
        assert f"VaM port {port} is held by" in health["cause"]
        assert f"VaM port {port} is held by" in stderr  # and the one readable line, on stderr
        # Windows always has netstat, so the PID is not optional: it is the whole point.
        assert f"PID {os.getpid()}" in health["cause"], health["cause"]


class TestTheReadableReason:
    def test_it_names_the_port_the_pid_and_the_process(self) -> None:
        line = port_in_use_reason(8760, shared_hub.PortOwner(19464, "python.exe"))
        assert "VaM port 8760" in line
        assert "PID 19464 (python.exe)" in line
        assert "\n" not in line  # ONE line

    def test_an_unknown_owner_is_said_rather_than_invented(self) -> None:
        assert "owner unknown" in port_in_use_reason(8760, None)


class TestPortOwnerParsing:
    NETSTAT = (
        "\nActive Connections\n\n  Proto  Local Address          Foreign Address        State"
        "           PID\n  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1"
        "\n  TCP    127.0.0.1:18760        0.0.0.0:0              LISTENING       777\n"
        "  TCP    127.0.0.1:8760         0.0.0.0:0              LISTENING       19464\n"
        "  TCP    127.0.0.1:8760         127.0.0.1:50000        ESTABLISHED     19464\n"
    )

    def test_netstat_finds_the_LISTENER_on_exactly_that_port(self) -> None:
        # 18760 ends in "8760": a substring match would name the wrong process.
        assert parse_netstat_listener(self.NETSTAT, 8760) == 19464
        assert parse_netstat_listener(self.NETSTAT, 18760) == 777
        assert parse_netstat_listener(self.NETSTAT, 9999) is None

    def test_tasklist_csv_yields_the_image_name(self) -> None:
        out = '"python.exe","19464","Console","1","45,000 K"\n'
        assert parse_tasklist_name(out) == "python.exe"
        assert parse_tasklist_name("INFO: No tasks are running.\n") == ""


class TestStateFile:
    def _state(self, pid: int = 1) -> HubState:
        return HubState(
            pid=pid,
            vam_port=8760,
            client_port=50000,
            token="t",
            started=0.0,
            fingerprint="f",
            version="0.0.1",
            attach=1,
        )

    def test_round_trip(self, tmp_path: Path) -> None:
        path = tmp_path / "hub.json"
        write_state(path, self._state())
        assert read_state(path) == self._state()

    def test_a_file_without_a_fingerprint_reads_as_NO_daemon(self, tmp_path: Path) -> None:
        # Pre-release cleanup A (D3): every hub writes `fingerprint`; only an earlier private one
        # did not. Such a file is not a hub to attach to (a damaged one reads the same way).
        path = tmp_path / "hub.json"
        write_state(path, self._state())
        doc = json.loads(path.read_text(encoding="utf-8"))
        del doc["fingerprint"]
        path.write_text(json.dumps(doc), encoding="utf-8")
        assert read_state(path) is None

    def test_a_proxy_never_attaches_through_a_file_without_a_fingerprint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env = _env(tmp_path, _free_port())
        env["VAM_LEASE_SESSION"] = "claude:prea4"
        path = shared_hub.state_path(env, int(env["VAM_MCP_PORT"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        write_state(path, self._state())
        doc = json.loads(path.read_text(encoding="utf-8"))
        del doc["fingerprint"]
        path.write_text(json.dumps(doc), encoding="utf-8")
        tried: list[Any] = []
        monkeypatch.setattr(shared_hub, "try_attach", lambda state, **_: tried.append(state))

        class Spawned(Exception):
            pass

        def spawn(_env: Any, _log: Path) -> Any:
            raise Spawned

        with pytest.raises(Spawned):  # it starts a hub of its own instead
            shared_hub.connect_or_spawn(env, spawn=spawn, wait_s=1.0)
        assert tried == []

    def test_a_torn_file_reads_as_NO_daemon_rather_than_raising(self, tmp_path: Path) -> None:
        path = tmp_path / "hub.json"
        path.write_text('{"pid": 1, "vam_port"', encoding="utf-8")
        assert read_state(path) is None

    def test_clear_removes_only_its_OWN_record(self, tmp_path: Path) -> None:
        # A successor daemon may already have replaced the file; deleting ITS record would strand
        # every session trying to find it.
        path = tmp_path / "hub.json"
        write_state(path, self._state(pid=2))
        clear_state(path, pid=1)
        assert path.exists()
        clear_state(path, pid=2)
        assert not path.exists()


class TestSettings:
    def test_linger_is_validated_loudly(self) -> None:
        assert linger_from_env({}) == shared_hub.DEFAULT_LINGER_S
        assert linger_from_env({"VAM_MCP_HUB_LINGER": "5"}) == 5.0
        with pytest.raises(ValueError, match="VAM_MCP_HUB_LINGER"):
            linger_from_env({"VAM_MCP_HUB_LINGER": "soon"})
        with pytest.raises(ValueError, match="negative"):
            linger_from_env({"VAM_MCP_HUB_LINGER": "-1"})

    def test_the_fingerprint_ignores_HOW_the_hub_was_found_but_not_WHAT_it_is(self) -> None:
        base = {"VAM_MCP_PORT": "8760"}
        assert config_fingerprint(base) == config_fingerprint(
            {**base, "VAM_MCP_STATE_DIR": "elsewhere", "PATH": "x"}
        )
        assert config_fingerprint(base) != config_fingerprint({**base, "VAM_MCP_VAM_ROOT": "D:/"})

    @pytest.mark.parametrize("blank", ["", "  ", "${user_config.vam_root}"])
    def test_a_blank_or_placeholder_setting_fingerprints_like_an_unset_one(
        self, blank: str
    ) -> None:
        # P3-3 .mcpb review M4: an extension passes "" or the literal placeholder for a setting the
        # user left blank; that means the same as Claude Code's unset variable, so attaching to a
        # hub one of them started must not warn about "different settings".
        base = {"VAM_MCP_PORT": "8760"}
        assert config_fingerprint(base) == config_fingerprint({**base, "VAM_MCP_VAM_ROOT": blank})


def test_the_daemon_does_not_run_from_the_spawning_clients_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P3-3 .mcpb review I4: a daemon spawned by a Claude Desktop extension inherited the extension's
    # folder as its working directory, and on Windows a running process's cwd cannot be removed, so
    # updating or uninstalling the extension could fail while the shared hub lived on.
    seen: dict[str, Any] = {}

    def fake_popen(argv: list[str], **kwargs: Any) -> Any:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr("vam_mcp.shared_hub.subprocess.Popen", fake_popen)
    log = tmp_path / "state" / "hub.log"
    shared_hub.spawn_daemon({}, log)
    assert Path(seen["cwd"]) == log.parent


# --------------------------------------------------------------------------------------------------
# In-process daemon: auth and per-session identity
# --------------------------------------------------------------------------------------------------


class _Daemon(tuple):  # type: ignore[type-arg]
    """``(state, principals)`` -- unpacks as before -- plus the daemon's loop and the routers its
    sessions were served with, so a test can make a REAL hub change on the hub's own thread."""

    loop: asyncio.AbstractEventLoop
    routers: list[Any]
    #: Spec 9b: the VaM link each session counter reported to.
    links: list[Any]

    def __new__(
        cls,
        state: HubState,
        principals: list[str],
        *,
        loop: Any,
        routers: list[Any],
        links: list[Any] | None = None,
    ) -> _Daemon:
        self = super().__new__(cls, (state, principals))
        self.loop, self.routers, self.links = loop, routers, links or []
        return self


@pytest.fixture
def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[HubState, list[str]]]:
    """A real daemon on ephemeral ports in a background loop; yields its state + the principals
    `build_gated_server` was built with."""
    principals: list[str] = []
    routers: list[Any] = []
    from vam_mcp.server import build_gated_server as real_build

    def spy(router: Any, *, principal: str = "agent", client_id: str = "agent", **kw: Any) -> Any:
        principals.append(f"{principal}/{client_id}")
        routers.append(router)
        return real_build(router, principal=principal, client_id=client_id, **kw)

    monkeypatch.setattr(shared_hub, "build_gated_server", spy)
    links: list[Any] = []
    real_sessions_for = shared_hub.sessions_for

    def sessions_spy(link: Any, linger: float) -> Any:
        links.append(link)
        return real_sessions_for(link, linger)

    monkeypatch.setattr(shared_hub, "sessions_for", sessions_spy)
    env = _env(tmp_path, 0, linger="30")
    ready = threading.Event()
    states: list[HubState] = []
    loop = asyncio.new_event_loop()

    def on_ready(state: HubState) -> None:
        states.append(state)
        ready.set()

    task_holder: list[asyncio.Task[None]] = []

    def run() -> None:
        asyncio.set_event_loop(loop)
        task = loop.create_task(shared_hub.run_daemon(env=env, port=0, on_ready=on_ready))
        task_holder.append(task)
        try:
            loop.run_until_complete(task)
        except (asyncio.CancelledError, Exception):
            pass

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(30), "daemon never came up"
    try:
        yield _Daemon(states[0], principals, loop=loop, routers=routers, links=links)
    finally:
        loop.call_soon_threadsafe(task_holder[0].cancel)
        thread.join(15)


def _wait_for(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition never held"
        time.sleep(0.02)


def _session(sock: socket.socket) -> IO[bytes]:
    reader = sock.makefile("rb")
    sock.sendall((json.dumps(INIT) + "\n").encode())
    assert json.loads(reader.readline())["id"] == 1
    return reader


class TestTheAttachEndpoint:
    def test_a_LIVE_hub_change_reaches_an_attached_session_as_list_changed(
        self, daemon: _Daemon
    ) -> None:
        # P0-4, through the production daemon: the socket, the per-proxy server, the hub's own
        # notifier. The change is the VPB tag adapter publishing -- `sync_vpb_adapter`, which runs
        # on every VaM attach -- not `trust.opt_in`, which has no production caller yet (P4-07).
        from vam_mcp.testing import MockVamTransport
        from vam_mcp.transport import VamResponse
        from vam_mcp.vpb_adapter import sync_vpb_adapter

        state, _ = daemon
        link = try_attach(state, identity=ME)
        assert link is not None
        sock = link[0]
        sock.settimeout(READ_DEADLINE_S)
        vam = MockVamTransport()

        async def ping(_args: dict[str, Any]) -> VamResponse:
            tags = {"available": "true", "missing": []}
            return VamResponse(ok=True, content={"vpb": {"present": "true", "tags": tags}})

        vam.on_call("ping", ping)
        try:
            reader = _session(sock)
            initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            sock.sendall((json.dumps(initialized) + "\n").encode())
            listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
            sock.sendall((json.dumps(listing) + "\n").encode())
            while json.loads(reader.readline()).get("id") != 2:
                pass
            registry = daemon.routers[-1].registry
            published = asyncio.run_coroutine_threadsafe(
                sync_vpb_adapter(vam, registry, delay_s=0), daemon.loop
            ).result(READ_DEADLINE_S)
            assert published.available  # the change really happened
            seen: list[str] = []
            while "notifications/tools/list_changed" not in seen:
                seen.append(json.loads(reader.readline()).get("method", ""))
        finally:
            sock.close()

    def test_the_VaM_link_hears_how_many_AI_sessions_are_attached(self, daemon: _Daemon) -> None:
        # Spec 9b: VaM's setup screen says "no AI app is using the hub" from this count.
        state, _ = daemon
        assert len(daemon.links) == 1
        link = daemon.links[0]
        attached = try_attach(state, identity=ME)
        assert attached is not None
        try:
            _session(attached[0])
            _wait_for(lambda: link.ai_sessions == 1)
        finally:
            attached[0].close()
        _wait_for(lambda: link.ai_sessions == 0)

    def test_a_WRONG_token_is_refused(self, daemon: tuple[HubState, list[str]]) -> None:
        state, _ = daemon
        forged = HubState(**{**state.__dict__, "token": "not-the-token"})
        assert try_attach(forged, identity=ME) is None

    def test_each_session_is_its_OWN_principal_all_the_way_to_the_router(
        self, daemon: tuple[HubState, list[str]]
    ) -> None:
        # Arm grants are per-principal (SPEC): two sessions sharing one identity would let one
        # session's arm authorise the other's calls.
        state, principals = daemon
        first = try_attach(state, identity=ME)
        second = try_attach(state, identity=ME)
        assert first is not None and second is not None
        try:
            _session(first[0])
            _session(second[0])
            assert first[1] != second[1]
            assert principals == [f"{first[1]}/{first[1]}", f"{second[1]}/{second[1]}"]
        finally:
            first[0].close()
            second[0].close()


# --------------------------------------------------------------------------------------------------
# Proxy reattach, against scripted fake daemons
# --------------------------------------------------------------------------------------------------


class _FakeDaemon:
    """One end of a socketpair, scripted line by line from the test."""

    def __init__(self) -> None:
        self.ours, self.theirs = socket.socketpair()
        # EVERY blocking read in this file has a deadline. Without one, a mutant that withholds a
        # message (no error for the in-flight call, no re-initialize) HANGS the test instead of
        # failing it -- and a hung sweep can only be stopped by a kill that skips the harness's
        # restore, which is exactly how mutation 4 of shared-hub.json was left applied once.
        self.ours.settimeout(READ_DEADLINE_S)
        self.reader = self.ours.makefile("rb")

    def recv(self) -> dict[str, Any]:
        line = self.reader.readline()
        assert line, "proxy closed the link"
        return json.loads(line)  # type: ignore[no-any-return]

    def send(self, doc: dict[str, Any]) -> None:
        self.ours.sendall((json.dumps(doc) + "\n").encode())

    def die(self) -> None:
        self.ours.shutdown(socket.SHUT_RDWR)
        self.ours.close()


class TestThePingThatOpensNoSession:
    """`vam-mcp doctor` must see a running hub without becoming one of its sessions: an attach
    opens a session, logs it, and restarts the idle timer on detach (doctor review I3)."""

    def test_a_running_hub_answers_alive_and_no_session_is_opened(
        self, daemon: tuple[HubState, list[str]]
    ) -> None:
        state, principals = daemon
        assert shared_hub.ping_hub(state) == "alive"
        assert principals == []  # build_gated_server never ran: no session

    def test_a_wrong_token_is_refused_not_alive(self, daemon: tuple[HubState, list[str]]) -> None:
        import dataclasses

        state, _ = daemon
        assert shared_hub.ping_hub(dataclasses.replace(state, token="wrong")) == "refused"

    def test_nothing_listening_is_no_answer(self, tmp_path: Path) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        state = HubState(
            pid=1,
            vam_port=1,
            client_port=free,
            token="t",
            started=0.0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        assert shared_hub.ping_hub(state, timeout=0.5) == "no answer"


class TestTheProxySurvivesItsDaemon:
    def test_in_flight_calls_FAIL_LOUDLY_and_the_session_continues_on_a_replacement(self) -> None:
        state = HubState(
            pid=1,
            vam_port=0,
            client_port=0,
            token="",
            started=0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        old, new = _FakeDaemon(), _FakeDaemon()
        links = iter([old, new])

        def connect() -> tuple[socket.socket, str, HubState]:
            # FAITHFUL to the real contract: connect_or_spawn raises AttachFailed when it cannot
            # attach. A bare StopIteration here escaped the proxy's thread on CI (2026-10-09) when
            # teardown's daemon-death beat the stdin EOF and the proxy tried one more reattach.
            link = next(links, None)
            if link is None:
                raise shared_hub.AttachFailed("no more fake daemons")
            return link.theirs, "session", state

        # The client's stdio, as socketpairs rather than pipes so the TEST side can time out.
        client_in_sock, proxy_in_sock = socket.socketpair()
        proxy_out_sock, client_out_sock = socket.socketpair()
        client_out_sock.settimeout(READ_DEADLINE_S)
        stdin = proxy_in_sock.makefile("rb")
        stdout = proxy_out_sock.makefile("wb")
        client_in = client_in_sock.makefile("wb")
        client_out = client_out_sock.makefile("rb")
        proxy = Proxy({}, stdin, stdout, connect=connect)
        runner = threading.Thread(target=proxy.run, daemon=True)
        runner.start()

        def client_send(doc: dict[str, Any]) -> None:
            client_in.write((json.dumps(doc) + "\n").encode())
            client_in.flush()

        def client_recv() -> dict[str, Any]:
            return json.loads(client_out.readline())  # type: ignore[no-any-return]

        # Normal start on the first daemon.
        client_send(INIT)
        assert old.recv()["method"] == "initialize"
        old.send({"jsonrpc": "2.0", "id": 1, "result": {"ok": 1}})
        assert client_recv()["id"] == 1
        client_send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert old.recv()["method"] == "notifications/initialized"

        # A call goes out... and the daemon dies before answering it.
        client_send({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}})
        assert old.recv()["id"] == 7
        old.die()

        failed = client_recv()
        assert failed["id"] == 7
        assert "UNKNOWN" in failed["error"]["message"]  # outcome unknown, said plainly

        # The replacement is a NEW server: it must be re-initialized before it serves anything,
        # and the client must never see that second initialize's answer.
        replay = new.recv()
        assert replay["method"] == "initialize"
        assert str(replay["id"]).startswith(REATTACH_ID_PREFIX)
        new.send({"jsonrpc": "2.0", "id": replay["id"], "result": {"ok": 2}})
        assert new.recv()["method"] == "notifications/initialized"
        assert client_recv()["method"] == "notifications/tools/list_changed"

        # And the session carries on.
        client_send({"jsonrpc": "2.0", "id": 8, "method": "tools/list"})
        assert new.recv()["id"] == 8
        new.send({"jsonrpc": "2.0", "id": 8, "result": {"tools": []}})
        assert client_recv() == {"jsonrpc": "2.0", "id": 8, "result": {"tools": []}}

        client_in.close()
        client_in_sock.shutdown(socket.SHUT_WR)
        new.die()
        runner.join(10)
        assert not runner.is_alive()


class _Client:
    """The MCP client's side of a Proxy's stdio, with a deadline on every read."""

    def __init__(self, connect: Any, *, max_reattach: int = 3) -> None:
        client_in_sock, proxy_in_sock = socket.socketpair()
        proxy_out_sock, client_out_sock = socket.socketpair()
        client_out_sock.settimeout(READ_DEADLINE_S)
        self._in_sock = client_in_sock
        self._in = client_in_sock.makefile("wb")
        self._out = client_out_sock.makefile("rb")
        self.proxy = Proxy(
            {},
            proxy_in_sock.makefile("rb"),
            proxy_out_sock.makefile("wb"),
            connect=connect,
            max_reattach=max_reattach,
        )
        self.runner = threading.Thread(target=self.proxy.run, daemon=True)
        self.runner.start()

    def send(self, doc: dict[str, Any]) -> None:
        self._in.write((json.dumps(doc) + "\n").encode())
        self._in.flush()

    def recv(self) -> dict[str, Any]:
        return json.loads(self._out.readline())  # type: ignore[no-any-return]

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._in.close()
            self._in_sock.shutdown(socket.SHUT_WR)


def _initialize(client: _Client, daemon: _FakeDaemon) -> None:
    client.send(INIT)
    assert daemon.recv()["method"] == "initialize"
    daemon.send({"jsonrpc": "2.0", "id": 1, "result": {"ok": 1}})
    assert client.recv()["id"] == 1
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert daemon.recv()["method"] == "notifications/initialized"


def _adopt(client: _Client, daemon: _FakeDaemon) -> None:
    """The replacement daemon's re-initialize, answered; the client hears list_changed."""
    replay = daemon.recv()
    assert replay["method"] == "initialize"
    daemon.send({"jsonrpc": "2.0", "id": replay["id"], "result": {"ok": 2}})
    assert daemon.recv()["method"] == "notifications/initialized"
    assert client.recv()["method"] == "notifications/tools/list_changed"


class TestTheProxySurvivesManyRestarts:
    """2026-11-13: after a day of hub restarts, one session's next call hung for the client's
    full 30-minute timeout. Two defects: the reattach counter never reset after a SUCCESS, so a
    long-lived proxy gave up on its (max_reattach+1)th restart ever; and a request arriving after
    the link was lost went into the old socket (still open at the OS level: its makefile reader
    held it) and was never answered."""

    STATE = HubState(
        pid=1,
        vam_port=0,
        client_port=0,
        token="",
        started=0,
        fingerprint="",
        version="0.0.1",
        attach=1,
    )

    def test_the_reattach_budget_is_PER_LOSS_not_per_lifetime(self) -> None:
        first, second, third = _FakeDaemon(), _FakeDaemon(), _FakeDaemon()
        links = iter([first, second, third])

        def connect() -> tuple[socket.socket, str, HubState]:
            link = next(links, None)
            if link is None:
                raise shared_hub.AttachFailed("no more fake daemons")
            return link.theirs, "session", self.STATE

        client = _Client(connect, max_reattach=1)
        try:
            _initialize(client, first)
            first.die()
            _adopt(client, second)
            # The second hub WORKS (it answers a call) before dying: only a link that carried a
            # real message refills the budget (review I2), so a crash-loop cannot.
            client.send({"jsonrpc": "2.0", "id": 8, "method": "tools/list"})
            assert second.recv()["id"] == 8
            second.send({"jsonrpc": "2.0", "id": 8, "result": {"tools": []}})
            assert client.recv()["id"] == 8
            second.die()  # a SECOND restart: with a lifetime budget of 1 the proxy gave up here
            _adopt(client, third)
            client.send({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
            assert third.recv()["id"] == 9
            third.send({"jsonrpc": "2.0", "id": 9, "result": {"tools": []}})
            assert client.recv() == {"jsonrpc": "2.0", "id": 9, "result": {"tools": []}}
        finally:
            client.close()
            third.die()
            client.runner.join(10)

    def test_a_hub_that_dies_right_after_the_handshake_does_NOT_loop_forever(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Review I2: with the budget refilled on every handshake, a crash-looping hub (answers the
        # replayed initialize, then dies) was respawned forever with no backoff.
        monkeypatch.setattr(shared_hub, "REATTACH_BACKOFF_S", 0.0)
        first = _FakeDaemon()
        connects = {"n": 0}

        def connect() -> tuple[socket.socket, str, HubState]:
            connects["n"] += 1
            if connects["n"] == 1:
                return first.theirs, "session", self.STATE
            if connects["n"] > 20:
                raise shared_hub.AttachFailed("the test's own limit")
            crashing = _FakeDaemon()

            def answer_then_die() -> None:
                with contextlib.suppress(Exception):
                    replay = crashing.recv()
                    crashing.send({"jsonrpc": "2.0", "id": replay["id"], "result": {}})
                    crashing.recv()  # notifications/initialized
                    crashing.die()

            threading.Thread(target=answer_then_die, daemon=True).start()
            return crashing.theirs, "session", self.STATE

        client = _Client(connect, max_reattach=2)
        try:
            _initialize(client, first)
            first.die()
            client.runner.join(READ_DEADLINE_S)
            assert not client.runner.is_alive(), "the proxy kept respawning a crash-looping hub"
            assert connects["n"] <= 1 + 2  # the first link, then the budget of 2
        finally:
            client.close()

    def test_a_request_DURING_a_slow_reattach_is_HELD_and_delivered_not_lost(self) -> None:
        # The hang's mechanism: while the proxy reattaches, `_sock` still pointed at the OLD
        # socket (its makefile reader keeps it open at the OS level), so a request "sent" into it
        # succeeded and vanished -- untracked, never answered, the client waiting out its timeout.
        # 2026-11-14: such a request is now HELD and delivered to the replacement (it was never
        # sent, so that is safe for any tool); tests/test_hub_restart_hold.py covers the limits.
        first, second = _FakeDaemon(), _FakeDaemon()
        reattaching = threading.Event()
        release = threading.Event()
        calls = {"n": 0}

        def connect() -> tuple[socket.socket, str, HubState]:
            calls["n"] += 1
            if calls["n"] == 1:
                return first.theirs, "session", self.STATE
            if calls["n"] > 2:
                # CI 2026-12-01: second.die() below can reach the proxy before the client's EOF
                # does. Handing it `second` again then gave it a socket it had already closed.
                raise shared_hub.AttachFailed("no more fake daemons")
            reattaching.set()
            assert release.wait(READ_DEADLINE_S), "test never released the reattach"
            return second.theirs, "session", self.STATE

        client = _Client(connect)
        try:
            _initialize(client, first)
            first.die()
            assert reattaching.wait(READ_DEADLINE_S), "the proxy never started to reattach"
            client.send({"jsonrpc": "2.0", "id": 31, "method": "tools/call", "params": {}})
            release.set()
            _adopt(client, second)
            assert second.recv()["id"] == 31
            second.send({"jsonrpc": "2.0", "id": 31, "result": {}})
            assert client.recv() == {"jsonrpc": "2.0", "id": 31, "result": {}}
        finally:
            release.set()
            client.close()
            second.die()
            client.runner.join(10)

    def test_a_link_already_closed_when_it_is_handed_over_is_a_FAILED_ATTEMPT(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # CI 2026-12-01 (WinError 10038): a connect that returned a closed socket raised from
        # `settimeout`, outside the handling of a failed attempt, and the proxy thread died with a
        # bare traceback instead of trying the next hub.
        crashed: list[BaseException | None] = []
        monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(a.exc_value))
        first, closed, good = _FakeDaemon(), _FakeDaemon(), _FakeDaemon()
        closed.theirs.close()
        links = iter([first, closed, good])

        def connect() -> tuple[socket.socket, str, HubState]:
            link = next(links, None)
            if link is None:
                raise shared_hub.AttachFailed("no more fake daemons")
            return link.theirs, "session", self.STATE

        client = _Client(connect)
        try:
            _initialize(client, first)
            first.die()
            _adopt(client, good)
            assert crashed == []
        finally:
            client.close()
            good.die()
            client.runner.join(10)

    def test_only_DEAD_links_exhaust_the_budget_and_the_reason_is_printed(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Review of #301, Minors 3 and 4: each dead link is one attempt of the budget, and "giving
        # up" must not come without its cause.
        first = _FakeDaemon()
        connects = {"n": 0}

        def connect() -> tuple[socket.socket, str, HubState]:
            connects["n"] += 1
            if connects["n"] == 1:
                return first.theirs, "session", self.STATE
            if connects["n"] > 20:
                raise shared_hub.AttachFailed("the test's own limit")
            dead = _FakeDaemon()
            dead.ours.close()
            dead.theirs.close()
            return dead.theirs, "session", self.STATE

        client = _Client(connect, max_reattach=2)
        try:
            _initialize(client, first)
            first.die()
            client.runner.join(READ_DEADLINE_S)
            assert not client.runner.is_alive(), "the proxy never gave up on dead links"
            assert connects["n"] == 1 + 2  # the first link, then the budget of 2
        finally:
            client.close()
        closed = socket.socket()
        closed.close()
        with pytest.raises(OSError) as failure:
            closed.settimeout(1.0)
        said = capsys.readouterr().err
        assert said.count(str(failure.value)) == 2
        assert said.index(str(failure.value)) < said.index("giving up")


class TestProxyRaces:
    """Review M4 of the fixes batch."""

    STATE = HubState(
        pid=1,
        vam_port=0,
        client_port=0,
        token="",
        started=0,
        fingerprint="",
        version="0.0.1",
        attach=1,
    )

    def test_one_request_gets_EXACTLY_one_answer_when_both_failure_paths_race(self) -> None:
        # The stdin thread could record id X just before the socket loop's _fail_outstanding took
        # its snapshot, then find no socket and fail X itself: two contradictory errors for one id.
        proxy = Proxy({}, io.BytesIO(), io.BytesIO(), connect=lambda: (None, "", self.STATE))  # type: ignore[arg-type,return-value]
        emitted: list[dict[str, Any]] = []
        proxy._emit_doc = emitted.append  # type: ignore[method-assign,assignment]
        line = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call"}).encode()
        proxy._note_outbound(line)
        proxy._fail_outstanding()  # the socket loop's sweep...
        proxy._fail_request(line)  # ...and the stdin thread's own failure, for the same id
        assert [d["id"] for d in emitted] == [5]

    def test_stdin_closing_DURING_a_reattach_still_lets_the_proxy_exit(self) -> None:
        # stdin EOF while `_sock` is None used to leave the NEW socket open forever: the proxy
        # blocked on it and kept the hub from going idle.
        first, second = _FakeDaemon(), _FakeDaemon()
        reattaching, release = threading.Event(), threading.Event()
        calls = {"n": 0}

        def connect() -> tuple[socket.socket, str, HubState]:
            calls["n"] += 1
            if calls["n"] == 1:
                return first.theirs, "session", self.STATE
            reattaching.set()
            assert release.wait(READ_DEADLINE_S)
            return second.theirs, "session", self.STATE

        client = _Client(connect)
        try:
            _initialize(client, first)
            first.die()
            assert reattaching.wait(READ_DEADLINE_S)
            client.close()  # the MCP client goes away mid-reattach
            deadline = time.monotonic() + READ_DEADLINE_S
            while not client.proxy._done.is_set() and time.monotonic() < deadline:
                time.sleep(0.02)
            release.set()
            client.runner.join(READ_DEADLINE_S)
            assert not client.runner.is_alive(), "the proxy never exited after its client left"
        finally:
            release.set()
            second.die()


class TestAReplacementThatNeverAnswers:
    def test_a_SILENT_replacement_is_abandoned_for_the_next(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The reattach waited forever for the replayed initialize's answer; one silent hub held
        # the whole session. It now gives up on that hub after REATTACH_HANDSHAKE_S and tries again.
        monkeypatch.setattr(shared_hub, "REATTACH_HANDSHAKE_S", 0.3)
        state = HubState(
            pid=1,
            vam_port=0,
            client_port=0,
            token="",
            started=0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        first, silent, good = _FakeDaemon(), _FakeDaemon(), _FakeDaemon()
        links = iter([first, silent, good])

        def connect() -> tuple[socket.socket, str, HubState]:
            link = next(links, None)
            if link is None:
                raise shared_hub.AttachFailed("no more fake daemons")
            return link.theirs, "session", state

        client = _Client(connect)
        try:
            _initialize(client, first)
            first.die()
            assert silent.recv()["method"] == "initialize"  # ...and it never answers
            _adopt(client, good)
        finally:
            client.close()
            good.die()
            client.runner.join(10)


#: JSON-RPC's reserved range. 2026-07-28 calls -32000..-32019 the "legacy" sub-range that "new
#: implementations SHOULD NOT use" (audit 01 I8); the rest is pre-defined by JSON-RPC itself.
RESERVED = range(-32768, -32000 + 1)


class TestTheProxyIsEraAgnostic:
    """P2-1's deferred proxy items (audit 01 I8 step 2), built with P0-4 in Phase 3."""

    def test_a_MODERN_client_is_not_replayed_an_initialize_nor_sent_an_unsolicited_notice(
        self,
    ) -> None:
        # A 2026-07-28 client sends no `initialize`, so there is nothing to replay; and it learns of
        # list changes on a `subscriptions/listen` stream, which it re-establishes after a restart
        # (its in-flight listen is failed below). A synthesized notification is unsolicited for it.
        state = HubState(
            pid=1,
            vam_port=0,
            client_port=0,
            token="",
            started=0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        old, new = _FakeDaemon(), _FakeDaemon()
        links = iter([old, new])

        def connect() -> tuple[socket.socket, str, HubState]:
            link = next(links, None)
            if link is None:
                raise shared_hub.AttachFailed("no more fake daemons")
            return link.theirs, "session", state

        client_in_sock, proxy_in_sock = socket.socketpair()
        proxy_out_sock, client_out_sock = socket.socketpair()
        client_out_sock.settimeout(READ_DEADLINE_S)
        client_in = client_in_sock.makefile("wb")
        client_out = client_out_sock.makefile("rb")
        proxy = Proxy(
            {}, proxy_in_sock.makefile("rb"), proxy_out_sock.makefile("wb"), connect=connect
        )
        runner = threading.Thread(target=proxy.run, daemon=True)
        runner.start()

        def client_send(doc: dict[str, Any]) -> None:
            client_in.write((json.dumps(doc) + "\n").encode())
            client_in.flush()

        def client_recv() -> dict[str, Any]:
            return json.loads(client_out.readline())  # type: ignore[no-any-return]

        listen = {"tools_list_changed": True}
        client_send({"jsonrpc": "2.0", "id": 3, "method": "subscriptions/listen", "params": listen})
        assert old.recv()["id"] == 3
        old.die()

        lost = client_recv()
        assert lost["id"] == 3  # the listen stream is told it ended: the client re-listens
        assert lost["error"]["code"] == -31002
        assert lost["error"]["code"] not in RESERVED

        # A modern reattach has no handshake to wait on, so wait for the proxy to adopt the
        # replacement link (sending earlier is the "NOT sent -- retry" path, tested separately).
        deadline = time.monotonic() + READ_DEADLINE_S
        while proxy._sock is not new.theirs:
            assert time.monotonic() < deadline, "the proxy never reattached"
            time.sleep(0.01)

        # The replacement receives the client's next request FIRST -- no replayed initialize --
        # and the client's next frame is that request's answer, not a synthesized notice.
        client_send({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
        assert new.recv()["id"] == 5
        new.send({"jsonrpc": "2.0", "id": 5, "result": {"tools": []}})
        assert client_recv() == {"jsonrpc": "2.0", "id": 5, "result": {"tools": []}}

        client_in.close()
        client_in_sock.shutdown(socket.SHUT_WR)
        new.die()
        runner.join(10)
        assert not runner.is_alive()

    def test_a_modern_client_that_FELL_BACK_to_initialize_is_still_treated_as_modern(
        self,
    ) -> None:
        # Review of 9d5d78b (I1). A 2.x client in "auto" mode probes `server/discover` with a 10 s
        # timeout and, on a timeout, falls back to `initialize`. A cold hub spawn can take longer
        # than that (the proxy waits up to 30 s), so the daemon answers discover -- locking the
        # connection modern -- and refuses the late `initialize` with -32022. The proxy had
        # already RECORDED that initialize, so a reattach replayed it, locking the NEW connection
        # to the legacy era: every later modern request then failed for the rest of the session.
        state = HubState(
            pid=1,
            vam_port=0,
            client_port=0,
            token="",
            started=0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        old, new = _FakeDaemon(), _FakeDaemon()
        links = iter([old, new])

        def connect() -> tuple[socket.socket, str, HubState]:
            link = next(links, None)
            if link is None:
                raise shared_hub.AttachFailed("no more fake daemons")
            return link.theirs, "session", state

        client_in_sock, proxy_in_sock = socket.socketpair()
        proxy_out_sock, client_out_sock = socket.socketpair()
        client_out_sock.settimeout(READ_DEADLINE_S)
        client_in = client_in_sock.makefile("wb")
        client_out = client_out_sock.makefile("rb")
        proxy = Proxy(
            {}, proxy_in_sock.makefile("rb"), proxy_out_sock.makefile("wb"), connect=connect
        )
        runner = threading.Thread(target=proxy.run, daemon=True)
        runner.start()

        def client_send(doc: dict[str, Any]) -> None:
            client_in.write((json.dumps(doc) + "\n").encode())
            client_in.flush()

        def client_recv() -> dict[str, Any]:
            return json.loads(client_out.readline())  # type: ignore[no-any-return]

        client_send({"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}})
        assert old.recv()["method"] == "server/discover"
        client_send({**INIT, "id": 2})  # the timed-out probe's fallback
        assert old.recv()["method"] == "initialize"
        unsupported = {"code": -32022, "message": "Unsupported protocol version"}
        old.send({"jsonrpc": "2.0", "id": 2, "error": unsupported})
        old.send({"jsonrpc": "2.0", "id": 1, "result": {"supportedVersions": ["2026-07-28"]}})
        assert {client_recv()["id"], client_recv()["id"]} == {1, 2}
        old.die()

        deadline = time.monotonic() + READ_DEADLINE_S
        while proxy._sock is not new.theirs:
            assert time.monotonic() < deadline, "the proxy never reattached"
            time.sleep(0.01)
        # Nothing replayed, and no synthesized notice: the next frames are the client's own.
        client_send({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
        assert new.recv()["id"] == 5
        new.send({"jsonrpc": "2.0", "id": 5, "result": {"tools": []}})
        assert client_recv() == {"jsonrpc": "2.0", "id": 5, "result": {"tools": []}}

        client_in.close()
        client_in_sock.shutdown(socket.SHUT_WR)
        new.die()
        runner.join(10)
        assert not runner.is_alive()

    def test_a_call_that_could_not_be_SENT_uses_an_application_code(self) -> None:
        out_sock, read_sock = socket.socketpair()
        read_sock.settimeout(READ_DEADLINE_S)
        proxy = Proxy({}, out_sock.makefile("rb"), out_sock.makefile("wb"))
        line = b'{"jsonrpc": "2.0", "id": 9, "method": "tools/call"}\n'
        proxy._note_outbound(line)  # production order: _stdin_loop records every request first
        proxy._fail_request(line)
        doc = json.loads(read_sock.makefile("rb").readline())
        assert doc["id"] == 9
        assert doc["error"]["code"] == -31001
        assert doc["error"]["code"] not in RESERVED
        assert "NOT sent" in doc["error"]["message"]
        out_sock.close()
        read_sock.close()


class TestAReattachThatCannotStartAHubGivesUpCleanly:
    def test_an_OSError_while_spawning_ends_the_session_instead_of_hanging_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Spawning a replacement daemon can raise OSError (the venv's interpreter rebuilt by an
        # update while a session was open). Only AttachFailed was caught, so the error escaped the
        # reattach loop: the proxy died with a traceback and the client saw only "Connection
        # closed", instead of the readable "could not reattach; giving up" with its reason.
        state = HubState(
            pid=1,
            vam_port=0,
            client_port=0,
            token="",
            started=0,
            fingerprint="",
            version="0.0.1",
            attach=1,
        )
        first = _FakeDaemon()
        calls = [0]

        def connect() -> tuple[socket.socket, str, HubState]:
            calls[0] += 1
            if calls[0] == 1:
                return first.theirs, "session", state
            raise OSError(2, "No such file or directory: python.exe")

        crashed: list[BaseException] = []
        monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(a.exc_value))
        monkeypatch.setattr(time, "sleep", lambda s: None)

        client_in_sock, proxy_in_sock = socket.socketpair()
        proxy_out_sock, client_out_sock = socket.socketpair()
        stdin = proxy_in_sock.makefile("rb")
        stdout = proxy_out_sock.makefile("wb")
        proxy = Proxy({}, stdin, stdout, connect=connect)
        runner = threading.Thread(target=proxy.run, daemon=True)
        runner.start()
        try:
            first.die()  # the hub goes away; the proxy tries to start another and cannot
            runner.join(10)
            assert not runner.is_alive(), "the proxy hung instead of giving up"
            assert crashed == [], crashed
            assert calls[0] >= 2
        finally:
            client_in_sock.close()


class TestTheDaemonSpeaksForEachSessionsLease:
    def test_a_session_is_bound_from_its_HELLO_and_released_when_it_LEAVES(
        self, daemon: tuple[HubState, list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state, _ = daemon
        attached = try_attach(state, identity=("claude:777", os.getpid()))
        assert attached is not None
        sock = attached[0]
        reader = _session(sock)
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "vam_lease", "arguments": {"mode": "acquire", "label": "e2e"}},
        }
        sock.sendall((json.dumps(call) + "\n").encode())
        assert json.loads(reader.readline())["id"] == 2
        lease_file = tmp_path / "lease.json"
        assert (
            json.loads(lease_file.read_text(encoding="utf-8"))["holder"]["session"] == "claude:777"
        )

        # The proxy goes away. shutdown, not close: the makefile reader still references the
        # socket, so close() alone would leave it open and the daemon would never see EOF.
        sock.shutdown(socket.SHUT_RDWR)
        reader.close()
        sock.close()
        # G-042: the daemon's thread releases the lease while this polls it, and a read that meets
        # that write's os.replace fails on Windows: an unreadable read is "not yet". The seam makes
        # the first poll meet one.
        met = unreadable_here(monkeypatch, lease_file, reads=1)
        deadline = time.monotonic() + READ_DEADLINE_S
        last: lease.LeaseError | None = None
        while time.monotonic() < deadline:
            try:
                holder = lease.read_doc_strict(lease_file)["holder"]
            except lease.LeaseError as exc:
                last = exc
            else:
                last = None
                if holder is None:
                    assert met == [lease_file]
                    return
            time.sleep(0.05)
        if last is not None:
            raise AssertionError("the lease never became readable to check its holder") from last
        raise AssertionError("the lease outlived the only session that held it")


class TestAOneShotCallEndsOnlyWhatItTook:
    """G6 (the 1.2.0 live run, D-096): `vam-mcp call` attached as its Claude session, the identity
    that held the lease through a script, and its detach released that lease. Its proxy now says
    it is one-shot in the attach hello (an additive key: an older hub ignores it, and a proxy's
    hello is unchanged), and the hub binds it so."""

    def test_only_a_one_shot_hello_carries_the_key(self) -> None:
        hello = shared_hub.attach_hello(identity=("claude:1", 1), token="t", one_shot=True)
        assert hello["one_shot"] is True
        assert "one_shot" not in shared_hub.attach_hello(identity=("claude:1", 1), token="t")

    @pytest.mark.parametrize(
        ("hello", "one_shot"),
        [
            ({"one_shot": True}, True),
            ({}, False),  # every proxy, and a 1.0-1.2.0 `call`: releases as before
            ({"one_shot": "true"}, False),  # only the JSON true counts
            ({"one_shot": 1}, False),
            ({"one_shot": [True]}, False),
        ],
    )
    def test_the_hub_reads_only_a_true_one_shot(
        self, hello: dict[str, Any], one_shot: bool
    ) -> None:
        assert shared_hub.one_shot_from_hello(hello) is one_shot

    def test_the_proxy_of_a_call_says_one_shot_and_no_other_does(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[bool] = []

        def attach(_state: HubState, **kwargs: Any) -> tuple[socket.socket, str]:
            seen.append(kwargs["one_shot"])
            return socket.socket(), "p"

        monkeypatch.setattr(shared_hub, "read_state", lambda _p: object())
        monkeypatch.setattr(shared_hub, "try_attach", attach)
        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_LEASE_SESSION": "claude:1"}
        for marked in (False, True):
            given = {**env, shared_hub.ENV_ONE_SHOT: "1"} if marked else env
            sock, _p, _s = shared_hub.connect_or_spawn(given)
            sock.close()
        assert seen == [False, True]

    def test_the_call_command_marks_its_proxy_one_shot(self) -> None:
        from vam_mcp import call_cli

        env = {"PATH": "x"}
        assert call_cli.proxy_env(env) == {"PATH": "x", shared_hub.ENV_ONE_SHOT: "1"}
        assert env == {"PATH": "x"}  # the caller's own copy is left alone

    def test_the_marker_never_reaches_a_daemon_the_call_starts(self, tmp_path: Path) -> None:
        spawned: list[dict[str, str]] = []

        def spawn(env: Any, _log: Path) -> Any:
            spawned.append(dict(env))
            raise shared_hub.AttachFailed("stop here")

        env = {
            "VAM_MCP_STATE_DIR": str(tmp_path),
            "VAM_LEASE_SESSION": "claude:1",
            shared_hub.ENV_ONE_SHOT: "1",
        }
        with pytest.raises(shared_hub.AttachFailed):
            shared_hub.connect_or_spawn(env, spawn=spawn)
        assert spawned and shared_hub.ENV_ONE_SHOT not in spawned[0]
        assert spawned[0]["VAM_LEASE_SESSION"] == "claude:1"

    def test_a_call_from_a_session_holding_the_lease_leaves_it_held(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The whole production path: `call` starts the real proxy, which starts the real daemon.
        # The lease is taken through the file, as the live run's script took it.
        from vam_mcp import call_cli

        port = _free_port()
        env = _env(tmp_path, port, linger="60")
        env["VAM_LEASE_SESSION"] = "claude:g6"
        lease_file = Path(env["VAM_MCP_LEASE_FILE"])
        assert lease.acquire(lease_file, Requester("claude:g6", os.getpid(), label="batch")).taken
        assert call_cli.run_call("vam_health", "{}", stream=False, env=env) == 0
        assert "lease" in json.loads(capsys.readouterr().out)
        log = shared_hub.log_path(env, port)
        deadline = time.monotonic() + READ_DEADLINE_S
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError):
                if " detached " in log.read_text(encoding="utf-8", errors="replace"):
                    break
            time.sleep(0.05)
        else:
            raise AssertionError("the call's session never detached")
        holder = lease.read_doc(lease_file)["holder"]
        assert holder is not None and holder["session"] == "claude:g6"


class TestTheConversationTravelsWithTheIdentity:
    """G-019: the proxy's hello carries the Claude conversation id, so the hub can tell the same
    conversation in a replaced claude process from a stranger."""

    def test_the_hello_carries_a_sane_conversation_and_omits_an_absent_one(self) -> None:
        hello = shared_hub.attach_hello(identity=("claude:1", 1), token="t", conversation="conv-1")
        assert hello["conversation"] == "conv-1"
        assert "conversation" not in shared_hub.attach_hello(identity=("claude:1", 1), token="t")

    def test_the_hub_binds_it_and_drops_a_malformed_one(self) -> None:
        got = shared_hub.requester_from_hello(
            {"session": "claude:1", "session_pid": 1, "conversation": "conv-1"}
        )
        assert isinstance(got, Requester)
        assert got.session == "claude:1" and got.conversation == "conv-1"
        odd = shared_hub.requester_from_hello(
            {"session": "claude:1", "session_pid": 1, "conversation": "a b/../c"}
        )
        assert isinstance(odd, Requester) and odd.conversation == ""
        # A hello with no usable identity: a reason, never a requester (D4; the cases are in
        # test_attach_identity).
        assert isinstance(shared_hub.requester_from_hello({"session": "claude:1"}), str)
        assert isinstance(shared_hub.requester_from_hello({"session": 5, "session_pid": 1}), str)
        bool_pid = {"session": "claude:1", "session_pid": True}
        assert isinstance(shared_hub.requester_from_hello(bool_pid), str)

    def test_connect_sends_the_conversation_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent: list[str] = []
        state = shared_hub.HubState(
            pid=1,
            vam_port=8760,
            client_port=1,
            token="t",
            started=0.0,
            fingerprint="f",
            version="0.0.1",
            attach=1,
        )

        def fake_attach(st: Any, **kw: Any) -> Any:
            sent.append(kw.get("conversation", "<none>"))
            return (object(), "p")

        monkeypatch.setattr(shared_hub, "read_state", lambda _path: state)
        monkeypatch.setattr(shared_hub, "try_attach", fake_attach)
        shared_hub.connect_or_spawn(
            {"VAM_LEASE_SESSION": "claude:x", "CLAUDE_CODE_SESSION_ID": "conv-9"}
        )
        assert sent == ["conv-9"]

    def test_a_real_attach_delivers_it_to_the_hub(
        self, daemon: tuple[HubState, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # End to end over the socket (review M5): try_attach sends it, the hub's attach handler
        # turns the hello into the requester it binds.
        state, _ = daemon
        seen: list[Any] = []
        real = shared_hub.requester_from_hello

        def spy(hello: dict[str, Any]) -> Any:
            got = real(hello)
            seen.append(got)
            return got

        monkeypatch.setattr(shared_hub, "requester_from_hello", spy)
        attached = try_attach(state, identity=("claude:778", os.getpid()), conversation="conv-e2e")
        assert attached is not None
        attached[0].close()
        assert [(r.session, r.conversation) for r in seen] == [("claude:778", "conv-e2e")]


class TestTheProxySendsItsIdentity:
    def test_a_real_session_is_known_to_the_hub_by_its_CLAUDE_session(self, tmp_path: Path) -> None:
        # The id both the hub and vamctl key the lease on. VAM_LEASE_SESSION stands in for the
        # claude.exe ancestor walk, which a test process has no claude ancestor for.
        env = _env(tmp_path, _free_port())
        env["VAM_LEASE_SESSION"] = "claude:e2e-session"
        proxy = _start_proxy(env)
        try:
            _tool_names(proxy)
            _rpc(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "vam_lease", "arguments": {"mode": "status"}},
                },
            )
            status = json.loads(_reply(proxy, 3)["result"]["content"][0]["text"])
        finally:
            _close(proxy)
        assert status["you"] == "claude:e2e-session"


class TestALoserWaitsForASlowWinner:
    def test_a_proxy_whose_daemon_LOST_the_race_attaches_to_the_winner_however_slow_it_is(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Found by CI (2 of 4 Windows runs, 2026-10-08): two sessions start together, both spawn a
        # daemon, one wins the VaM port. The LOSER's proxy gave the winner a fixed 2 s to advertise
        # itself, and on a slow runner the winner took longer -- so the proxy reported the shared
        # hub ITSELF as "not a shared VaM MCP hub" and served a degraded session. Exactly the
        # several-sessions-at-once case G-005 exists for. Here the winner is made slow on purpose:
        # it binds the port, then takes 3 s (over the old grace) to advertise.
        port = _free_port()
        env = _env(tmp_path, port, linger="5")
        real_write = shared_hub.write_state

        def slow_write(path: Path, state: HubState) -> Path:
            time.sleep(3.0)
            return real_write(path, state)

        monkeypatch.setattr(shared_hub, "write_state", slow_write)
        loop = asyncio.new_event_loop()
        task_holder: list[asyncio.Task[None]] = []

        def run_winner() -> None:
            asyncio.set_event_loop(loop)
            task = loop.create_task(shared_hub.run_daemon(env=env, port=port))
            task_holder.append(task)
            with contextlib.suppress(BaseException):
                loop.run_until_complete(task)

        winner = threading.Thread(target=run_winner, daemon=True)
        winner.start()
        deadline = time.monotonic() + READ_DEADLINE_S
        while time.monotonic() < deadline:  # wait until the winner HOLDS the port
            if shared_hub.port_owner(port) is not None:
                break
            time.sleep(0.05)

        def losing_daemon(_env: Any, _log: Path) -> subprocess.Popen[bytes]:
            # What a daemon that lost the bind does: exit at once, saying the port is held.
            code = f"import sys; sys.exit({shared_hub.EXIT_PORT_HELD})"
            return subprocess.Popen([sys.executable, "-c", code])

        try:
            sock, principal, state = shared_hub.connect_or_spawn(env, spawn=losing_daemon)
        finally:
            loop.call_soon_threadsafe(lambda: task_holder and task_holder[0].cancel())
            winner.join(15)
        sock.close()
        assert principal.startswith("session-")
        assert state.vam_port == port


async def test_cancelling_the_idle_wait_with_sessions_attached_LEAKS_no_tasks() -> None:
    # A daemon stopped by cancellation (Ctrl-C) while sessions are attached left the two helper
    # waits it races pending forever -- "Task was destroyed but it is pending" at exit, and a leak
    # for as long as the loop lives.
    sessions = shared_hub._Sessions(linger=60)
    sessions.open()
    waiter = asyncio.ensure_future(sessions.wait_until_idle_too_long())
    await asyncio.sleep(0.05)
    waiter.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await waiter
    await asyncio.sleep(0)
    leftovers = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert leftovers == []


class TestStoppingWithSessionsAttached:
    def test_a_hub_asked_to_STOP_with_a_session_attached_actually_EXITS_and_frees_the_port(
        self, tmp_path: Path
    ) -> None:
        # Found live (2026-10-09): `vam-mcp hub stop` with four sessions attached logged "shutting
        # down" and then hung -- since Python 3.12, Server.wait_closed() waits for every OPEN
        # connection, and shutdown never closed the sessions. The zombie kept the VaM port, so no
        # new hub could start and every newly opened session came up degraded.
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
        deadline = time.monotonic() + READ_DEADLINE_S
        state = None
        while time.monotonic() < deadline and state is None:
            state = read_state(state_path(env, port))
            time.sleep(0.05)
        assert state is not None, "daemon never advertised"
        attached = try_attach(state, identity=ME)
        assert attached is not None
        sock = attached[0]
        sock.settimeout(READ_DEADLINE_S)
        try:
            assert shared_hub.stop_daemon(env, port)
            assert done.wait(READ_DEADLINE_S), "the daemon never exited with a session attached"
            # The session was told the hub is stopping (2026-11-14; every attached session is),
            # then CLOSED (so its proxy reattaches), not left talking to a dead hub.
            received = b""
            while chunk := sock.recv(4096):
                received += chunk
            notice = {"jsonrpc": "2.0", "method": shared_hub.HUB_STOPPING_METHOD}
            assert received == json.dumps(notice).encode("utf-8") + b"\n"
        finally:
            sock.close()
            if not done.is_set():
                loop.call_soon_threadsafe(lambda: [t.cancel() for t in asyncio.all_tasks(loop)])


class TestAHubRestartKeepsTheLease:
    def test_a_hub_STOP_does_not_release_an_attached_sessions_lease(self, tmp_path: Path) -> None:
        # G-022 (seen twice, 2026-11-13): `vam-mcp hub stop` hung up on every session and each
        # detach released its lease as if the session had ended -- mid-deploy, with a peer queued.
        # The session is alive and reattaches to the next hub, so its lease must survive the stop.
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
        deadline = time.monotonic() + READ_DEADLINE_S
        state = None
        while time.monotonic() < deadline and state is None:
            state = read_state(state_path(env, port))
            time.sleep(0.05)
        assert state is not None, "daemon never advertised"
        attached = try_attach(state, identity=("claude:888", os.getpid()))
        assert attached is not None
        sock = attached[0]
        sock.settimeout(READ_DEADLINE_S)
        reader = _session(sock)
        lease_file = tmp_path / "lease.json"
        try:
            call = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "vam_lease", "arguments": {"mode": "acquire", "label": "d"}},
            }
            sock.sendall((json.dumps(call) + "\n").encode())
            assert json.loads(reader.readline())["id"] == 2
            assert json.loads(lease_file.read_text(encoding="utf-8"))["holder"]["session"] == (
                "claude:888"
            )
            assert shared_hub.stop_daemon(env, port)
            assert done.wait(READ_DEADLINE_S), "the daemon never exited"
            # What asyncio.run does on exit, which the real hub process gets and this hand-run
            # loop does not: cancel the leftover tasks and let them finish. The session handlers'
            # `finally` (the unbind that used to release the lease) runs HERE; without this the
            # test passed with or without the fix.
            # Gathered INSIDE the loop: with nothing left over (3.11, whose wait_closed lets the
            # handlers end first) a gather made out here asks for a current loop there is not.
            leftover = asyncio.all_tasks(loop)
            for task in leftover:
                task.cancel()

            async def finish() -> None:
                await asyncio.gather(*leftover, return_exceptions=True)

            loop.run_until_complete(finish())
            holder = json.loads(lease_file.read_text(encoding="utf-8"))["holder"]
            assert holder is not None and holder["session"] == "claude:888"
        finally:
            reader.close()
            sock.close()
            if not done.is_set():
                loop.call_soon_threadsafe(lambda: [t.cancel() for t in asyncio.all_tasks(loop)])


class TestBothErasThroughTheRealProxy:
    """P2-1 deferred minor: the dual-era tests ran in-process only. Here a real SDK client launches
    the real `python -m vam_mcp` proxy over stdio, which attaches to a real daemon over its socket
    -- the whole production path -- and the NEGOTIATED era is asserted, not assumed."""

    @pytest.mark.parametrize(("mode", "modern"), [("legacy", False), ("auto", True)])
    async def test_a_round_trip_in_each_era(self, tmp_path: Path, mode: str, modern: bool) -> None:
        from mcp import Client, StdioServerParameters
        from mcp_types.version import MODERN_PROTOCOL_VERSIONS

        env = _env(tmp_path, _free_port())
        server = StdioServerParameters(command=sys.executable, args=["-m", "vam_mcp"], env=env)
        async with Client(server, mode=mode, read_timeout_seconds=60) as client:
            assert (client.protocol_version in MODERN_PROTOCOL_VERSIONS) is modern
            tools = {t.name for t in (await client.list_tools()).tools}
            assert "vam_core_list_atoms" in tools
            health = await client.call_tool("vam_health", {})
            assert health.is_error is False  # VaM is absent here: a result that SAYS so
            assert client.server_capabilities.tools is not None
            assert client.server_capabilities.tools.list_changed is True
            if modern:
                async with client.listen(tools_list_changed=True) as sub:
                    assert sub.honored.tools_list_changed is True


class TestHolds:
    """Spec 2026-11-20 (perf review): a running VaM monitor keeps the shared hub alive while its VaM
    runs, so a long heavy load stays guarded after the session that started it goes away. A hold is
    NOT an AI session: VaM's setup screen never counts it."""

    async def test_a_hold_keeps_an_idle_hub_alive_and_its_release_starts_the_linger(self) -> None:
        sessions = shared_hub._Sessions(linger=0.05)
        release = sessions.hold()
        waiter = asyncio.ensure_future(sessions.wait_until_idle_too_long())
        await asyncio.sleep(0.2)
        assert not waiter.done()  # well past the linger: the hold keeps it up
        release()
        await asyncio.wait_for(waiter, timeout=2.0)

    async def test_holds_are_not_reported_as_ai_sessions(self) -> None:
        counts: list[int] = []
        sessions = shared_hub._Sessions(linger=60, on_change=counts.append)
        release = sessions.hold()
        release()
        assert counts == []

    async def test_a_stop_ends_the_hub_even_with_a_hold(self) -> None:
        sessions = shared_hub._Sessions(linger=60)
        sessions.hold()
        waiter = asyncio.ensure_future(sessions.wait_until_idle_too_long())
        await asyncio.sleep(0)
        sessions.stop.set()
        sessions.changed.set()
        await asyncio.wait_for(waiter, timeout=2.0)

    async def test_a_release_is_idempotent(self) -> None:
        sessions = shared_hub._Sessions(linger=60)
        release = sessions.hold()
        other = sessions.hold()
        release()
        release()
        assert sessions.holds == 1
        other()
        assert sessions.holds == 0


class TestTheMonitorIsWired:
    def test_wire_monitor_gives_the_router_the_sessions_hold(self) -> None:
        got: list[object] = []

        class Router:
            def attach_monitor(self, hold: object) -> None:
                got.append(hold)

        sessions = shared_hub._Sessions(linger=60)
        shared_hub._wire_monitor(Router(), sessions)
        assert got == [sessions.hold]

    def test_a_failing_monitor_never_stops_the_hub(self) -> None:
        class Router:
            def attach_monitor(self, hold: object) -> None:
                raise RuntimeError("boom")

        shared_hub._wire_monitor(Router(), shared_hub._Sessions(linger=60))  # no raise

    def test_serve_sessions_wires_it_and_detaches_it_at_shutdown(self) -> None:
        # The daemon builds its own router, so the call sites are pinned here (the perf review's
        # most important gap: a monitor that died with the hub's idle exit guarded nothing).
        import inspect

        source = inspect.getsource(shared_hub._serve_sessions)
        assert "_wire_monitor(router, sessions)" in source
        assert "await router.detach_monitor()" in source
