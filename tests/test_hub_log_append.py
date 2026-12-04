# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-038a: every process writing the hub log APPENDS, so no line overwrites another.

`spawn_daemon` used to hand the child `open(log, "ab")`. On Windows "append" is the C runtime's
seek-then-write in the PARENT; the child got the bare OS handle and wrote at that handle's own file
position. So two hubs spawned before either wrote (a start race) each wrote from the old end of the
file, and the later one overwrote the earlier one: the respawned hub's line cut to
`54:40,666 INFO ...` on 2026-11-27.

These run REAL child processes through the real spawn path, because the defect lives in how an OS
handle behaves across a process boundary, which no fake can show.
"""

from __future__ import annotations

import io
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

import pytest

from vam_mcp import shared_hub

#: A child that waits for a go-file, then writes one whole line to stderr and exits.
_CHILD = (
    "import os, sys, time\n"
    "go, line = sys.argv[1], sys.argv[2]\n"
    "deadline = time.monotonic() + 30\n"
    "while go != '-' and not os.path.exists(go) and time.monotonic() < deadline:\n"
    "    time.sleep(0.02)\n"
    "sys.stderr.write(line + '\\n')\n"
    "sys.stderr.flush()\n"
)


def _spawn(log: Path, go: str, line: str) -> subprocess.Popen[bytes]:
    return shared_hub.spawn_detached(
        [sys.executable, "-c", _CHILD, go, line], dict(os.environ), log
    )


def _wait(proc: subprocess.Popen[bytes]) -> None:
    assert proc.wait(timeout=60) == 0


def test_two_children_spawned_before_either_writes_both_keep_their_line(tmp_path: Path) -> None:
    # The start race in miniature: BOTH handles are opened (both children spawned) while the file is
    # empty. The first child writes only after the second has written and exited, so with a
    # positioned handle it writes at offset 0 -- over the second child's line.
    log = tmp_path / "state" / "hub.log"
    go = tmp_path / "go"
    first = _spawn(log, str(go), "first child: a whole line, never cut")
    second = _spawn(log, "-", "second child: also whole")
    _wait(second)
    go.touch()
    _wait(first)
    lines = log.read_text(encoding="utf-8").splitlines()
    assert sorted(lines) == [
        "first child: a whole line, never cut",
        "second child: also whole",
    ]


def test_a_child_spawned_into_an_existing_log_appends_after_what_is_there(tmp_path: Path) -> None:
    log = tmp_path / "hub.log"
    log.write_bytes(b"older line\n")
    _wait(_spawn(log, "-", "newer line"))
    assert log.read_text(encoding="utf-8").splitlines() == ["older line", "newer line"]


def test_the_append_only_descriptor_appends_even_after_another_writer_moved_the_end(
    tmp_path: Path,
) -> None:
    # In ONE process: a descriptor opened while the file held 4 bytes must not write at offset 4
    # once another writer has grown the file.
    log = tmp_path / "hub.log"
    log.write_bytes(b"one\n")
    fd = shared_hub.open_append_only(log)
    try:
        with open(log, "ab") as other:
            other.write(b"two\n")
        os.write(fd, b"three\n")
    finally:
        os.close(fd)
    assert log.read_bytes().replace(b"\r\n", b"\n") == b"one\ntwo\nthree\n"


def test_open_append_only_creates_the_file(tmp_path: Path) -> None:
    log = tmp_path / "fresh.log"
    os.close(shared_hub.open_append_only(log))
    assert log.exists() and log.read_bytes() == b""


def test_spawn_daemon_runs_the_hub_through_spawn_detached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    proc: Any = object()

    def fake(argv: list[str], env: Any, log: Path) -> Any:
        seen.append((argv, dict(env), log))
        return proc

    monkeypatch.setattr(shared_hub, "spawn_detached", fake)
    log = tmp_path / "hub.log"
    assert shared_hub.spawn_daemon({"VAM_MCP_PORT": "8799"}, log) is proc
    argv, env, used = seen[0]
    assert argv == [sys.executable, "-m", "vam_mcp", "hub", "serve"] and used == log
    # Review minor 7: the daemon's stderr IS the log; UTF-8 there, like the hand-started handler.
    assert env == {"VAM_MCP_PORT": "8799", "PYTHONIOENCODING": "utf-8"}


def test_spawn_daemon_keeps_an_operators_own_io_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    monkeypatch.setattr(shared_hub, "spawn_detached", lambda a, env, log: seen.append(dict(env)))
    shared_hub.spawn_daemon({"PYTHONIOENCODING": "cp1252"}, tmp_path / "hub.log")
    assert seen == [{"PYTHONIOENCODING": "cp1252"}]


# --------------------------------------------------------------------------------------------------
# G-038b: `hub serve` started by hand logs to the same file
# --------------------------------------------------------------------------------------------------


@pytest.fixture
def quiet_root_logger() -> Any:
    """A root logger as a fresh `hub serve` process has it (no handlers, so `basicConfig` acts), and
    pytest's own put back afterwards."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    root.handlers.clear()
    yield root
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.handlers.extend(handlers)
    root.setLevel(level)


def _env(tmp_path: Path) -> dict[str, str]:
    return {shared_hub.ENV_STATE_DIR: str(tmp_path / "state"), "VAM_MCP_PORT": "8799"}


#: A REAL `hub serve` process (a fresh root logger, as in production) whose daemon logs one line.
_SERVE = (
    "import logging, sys\n"
    "from vam_mcp import shared_hub\n"
    "async def one_line(**_):\n"
    "    logging.getLogger('vam_mcp.test').info('a line from the hub')\n"
    "shared_hub.run_daemon = one_line\n"
    "sys.exit(shared_hub.serve_daemon_main())\n"
)


async def _one_line(**_: Any) -> None:
    logging.getLogger("vam_mcp.test").info("a line from the hub")


def _hub_lines(log: Path) -> list[str]:
    return [
        ln for ln in log.read_text(encoding="utf-8").splitlines() if "a line from the hub" in ln
    ]


def test_a_hand_started_hub_logs_to_the_hub_log(tmp_path: Path) -> None:
    # `Start-Process ... hub serve` used to log only to its own stderr, which nobody reads.
    env = {**os.environ, **_env(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-c", _SERVE], env=env, capture_output=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    (line,) = _hub_lines(shared_hub.log_path(env, 8799))
    assert line.endswith("INFO vam_mcp.test: a line from the hub")
    assert b"a line from the hub" in done.stderr  # and still on its own stderr


#: A hand-started hub whose daemon fails: `{how}` is a statement raising out of run_daemon.
_FAILING = (
    "import sys\n"
    "from vam_mcp import shared_hub\n"
    "async def fail(**_):\n"
    "    {how}\n"
    "shared_hub.run_daemon = fail\n"
    "sys.exit(shared_hub.serve_daemon_main())\n"
)


@pytest.mark.parametrize(
    ("how", "code", "expected"),
    [
        (
            "raise shared_hub.HubAlreadyHeld('port 8799 is held by pid 4242')",
            3,
            "ERROR vam_mcp.shared_hub: port 8799 is held by pid 4242",
        ),
        ("raise RuntimeError('the daemon fell over')", 1, "RuntimeError: the daemon fell over"),
        # G-038d: a lost start race is INFO, a hub that was already up is a WARNING; both exit 3.
        ("raise shared_hub.HubStartRaceLost('lost it')", 3, "INFO vam_mcp.shared_hub: lost it"),
        ("raise shared_hub.HubAlreadyRunning('up')", 3, "WARNING vam_mcp.shared_hub: up"),
    ],
    ids=["port-held", "crash", "race-lost", "already-running"],
)
def test_a_hand_started_hub_that_fails_says_why_in_the_hub_log(
    tmp_path: Path, how: str, code: int, expected: str
) -> None:
    # Review minor 6: the reason a hand-started hub stopped went to its stderr only.
    env = {**os.environ, **_env(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-c", _FAILING.format(how=how)],
        env=env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == code, done.stderr
    assert expected in shared_hub.log_path(env, 8799).read_text(encoding="utf-8")


def test_a_spawned_hub_whose_stderr_is_the_log_writes_each_line_once(tmp_path: Path) -> None:
    env = {**os.environ, **_env(tmp_path)}
    log = shared_hub.log_path(env, 8799)
    _wait(shared_hub.spawn_detached([sys.executable, "-c", _SERVE], env, log))
    assert len(_hub_lines(log)) == 1


def test_the_hub_log_handler_is_not_attached_when_the_log_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quiet_root_logger: Any
) -> None:
    # A hub that cannot open its log file must still run (and say so on stderr).
    env = _env(tmp_path)

    def refuse(_path: Path) -> int:
        raise PermissionError("denied")

    err = io.StringIO()
    monkeypatch.setattr(shared_hub, "run_daemon", _one_line)
    monkeypatch.setattr(shared_hub, "open_append_only", refuse)
    monkeypatch.setattr(sys, "stderr", err)
    before = list(quiet_root_logger.handlers)
    assert shared_hub.serve_daemon_main(env) == 0
    assert "could not open the hub log" in err.getvalue()
    # And no file handler was left on the root logger: anything serve_daemon_main added writes to
    # stderr only (basicConfig's handler, when the root logger had none).
    added = [h for h in quiet_root_logger.handlers if h not in before]
    assert all(getattr(h, "stream", None) is err for h in added), added


# --------------------------------------------------------------------------------------------------
# G-038a residual: the DAEMON owns its log, whichever spawner started it
# --------------------------------------------------------------------------------------------------
#
# Live 2026-11-28 on afd5dcda: the daemon ran #291's code, but the proxy that spawned it had been
# running since the day before, so ITS spawn_daemon was the old `open(log, "ab")`. The daemon's
# stdout/stderr was that positioned handle; `_attach_hub_log` saw stderr was the log and (rightly)
# added nothing, so every line went through it and a race loser's line overwrote the winner's.

#: A REAL `hub serve` process: the production log setup (`serve_daemon_main`), then -- in place of a
#: hub -- `count` lines through logging and every 4th one also straight to fd 2, the way a C-level
#: write or a traceback reaches it. Waits for the go-file so two of these write INTERLEAVED.
_RACER = (
    "import logging, os, sys, time\n"
    "from vam_mcp import shared_hub\n"
    "name, go, count = sys.argv[1], sys.argv[2], int(sys.argv[3])\n"
    "async def lines(**_):\n"
    "    deadline = time.monotonic() + 30\n"
    "    while not os.path.exists(go) and time.monotonic() < deadline:\n"
    "        time.sleep(0.01)\n"
    "    log = logging.getLogger('vam_mcp.race')\n"
    "    for i in range(count):\n"
    "        log.info('%s logged %04d %s', name, i, 'x' * (i % 37))\n"
    "        if i % 4 == 0:\n"
    "            os.write(2, ('%s raw %04d\\n' % (name, i)).encode('ascii'))\n"
    "        time.sleep(0.001)\n"
    "shared_hub.run_daemon = lines\n"
    "sys.exit(shared_hub.serve_daemon_main())\n"
)

_LOGGED = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} INFO vam_mcp\.race: ([AB]) logged (\d{4}) (x*)$"
)
_RAW = re.compile(r"^([AB]) raw (\d{4})$")
_RACE_LINES = 200


def _old_ab_handle(log: Path) -> IO[bytes]:
    """The pre-#291 spawner's handle, exactly: C-runtime append, which a child does not inherit."""
    return open(log, "ab")  # noqa: SIM115 - closed by the caller once the child has it


def _positioned_handle(log: Path) -> IO[bytes]:
    """A handle with NO append flag, at the current end -- what `"ab"` is in a Windows child, on
    every OS. On POSIX `"ab"` is O_APPEND, so this is the leg that fails first on Linux CI."""
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0))
    os.lseek(fd, 0, os.SEEK_END)
    return os.fdopen(fd, "wb")


def _expected_race_lines() -> list[str]:
    want = []
    for name in "AB":
        for i in range(_RACE_LINES):
            want.append(f"{name} logged {i:04d} {'x' * (i % 37)}")
            if i % 4 == 0:
                want.append(f"{name} raw {i:04d}")
    return sorted(want)


def _race_line_key(line: str) -> str:
    """A log line reduced to what the child wrote, or the raw line itself if it is torn."""
    m = _LOGGED.match(line)
    if m:
        return f"{m.group(1)} logged {m.group(2)} {m.group(3)}"
    return line  # a raw line, or a torn one (which then matches nothing expected)


@pytest.mark.parametrize(
    "opener", [_old_ab_handle, _positioned_handle], ids=["pre-291-ab", "positioned"]
)
def test_two_daemons_handed_an_OLD_spawners_handle_still_append_every_line_whole(
    tmp_path: Path, opener: Any
) -> None:
    # Windows-relevant (the live defect); runs everywhere. Both handles are opened -- both
    # "spawns" done -- while the file ends at the same offset, before either child writes.
    env = {**os.environ, **_env(tmp_path)}
    log = shared_hub.log_path(env, 8799)
    log.parent.mkdir(parents=True)
    log.write_bytes(b"an older hub's last line\n")
    go = tmp_path / "go"
    procs = []
    for name in "AB":
        handle = opener(log)
        try:
            procs.append(
                subprocess.Popen(
                    [sys.executable, "-c", _RACER, name, str(go), str(_RACE_LINES)],
                    stdin=subprocess.DEVNULL,
                    stdout=handle,
                    stderr=handle,
                    env=env,
                )
            )
        finally:
            handle.close()
    # The go-file releases both at once so their writes INTERLEAVE; the pass does not depend on
    # timing (both handles were opened at the same end before either child ran).
    time.sleep(0.5)
    go.touch()
    for proc in procs:
        assert proc.wait(timeout=60) == 0
    lines = log.read_bytes().replace(b"\r\n", b"\n").decode("utf-8").split("\n")
    assert lines[0] == "an older hub's last line" and lines[-1] == ""
    body = lines[1:-1]
    for line in body:  # every line WHOLE: a torn one names itself
        assert _LOGGED.match(line) or _RAW.match(line), f"torn line: {line!r}"
    # ... and every line there exactly ONCE: none overwritten, none doubled.
    assert sorted(_race_line_key(ln) for ln in body) == _expected_race_lines()


#: A `hub serve` whose log setup runs with `{patch}` applied first; it writes `before` to stdout
#: (buffered: stdout to a file is block-buffered) BEFORE the setup, then one log line and one raw
#: fd-1 line after it.
_ONE_SETUP = (
    "import logging, os, sys\n"
    "from vam_mcp import shared_hub\n"
    "{patch}\n"
    "sys.stdout.write('1 buffered before the setup\\n')\n"
    "async def after(**_):\n"
    "    logging.getLogger('vam_mcp.test').info('2 a line from the hub')\n"
    "    os.write(1, b'3 straight to fd 1\\n')\n"
    "shared_hub.run_daemon = after\n"
    "sys.exit(shared_hub.serve_daemon_main())\n"
)


def _run_setup(
    tmp_path: Path, patch: str, *, stdout_is_log: bool, stderr_is_log: bool = True
) -> tuple[Path, bytes]:
    env = {**os.environ, **_env(tmp_path)}
    log = shared_hub.log_path(env, 8799)
    log.parent.mkdir(parents=True)
    log.write_bytes(b"older\n")
    handle = _positioned_handle(log)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _ONE_SETUP.format(patch=patch)],
            stdin=subprocess.DEVNULL,
            stdout=handle if stdout_is_log else subprocess.PIPE,
            stderr=handle if stderr_is_log else subprocess.PIPE,
            env=env,
        )
    finally:
        handle.close()
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err
    return log, out or b""


def _log_lines(log: Path) -> list[str]:
    return log.read_bytes().replace(b"\r\n", b"\n").decode("utf-8").splitlines()


def test_what_stdout_buffered_before_the_reopen_comes_out_first(tmp_path: Path) -> None:
    # The flush before dup2: without it the buffered line leaves later, through the new handle,
    # after lines written since -- the log would read out of order.
    log, _ = _run_setup(tmp_path, "", stdout_is_log=True)
    lines = _log_lines(log)
    assert lines[0] == "older"
    assert lines[1] == "1 buffered before the setup", lines
    assert lines[-1] == "3 straight to fd 1" and lines[-2].endswith("2 a line from the hub")


#: A `hub serve` whose stdout ONLY is the log (stderr elsewhere): after the setup it waits for the
#: go-file, then writes one line straight to fd 1.
_STDOUT_ONLY = (
    "import os, sys, time\n"
    "from vam_mcp import shared_hub\n"
    "go = sys.argv[1]\n"
    "async def later(**_):\n"
    "    deadline = time.monotonic() + 30\n"
    "    while not os.path.exists(go) and time.monotonic() < deadline:\n"
    "        time.sleep(0.01)\n"
    "    os.write(1, b'the hub, on stdout\\n')\n"
    "shared_hub.run_daemon = later\n"
    "sys.exit(shared_hub.serve_daemon_main())\n"
)


def test_a_daemon_whose_STDOUT_only_is_the_log_appends_there_too(tmp_path: Path) -> None:
    # Review minor 3: the reopen used to run only when STDERR was the log. Another writer grows
    # the file after the child's handle was opened; a positioned stdout would write over it.
    env = {**os.environ, **_env(tmp_path)}
    log = shared_hub.log_path(env, 8799)
    log.parent.mkdir(parents=True)
    log.write_bytes(b"older\n")
    go = tmp_path / "go"
    handle = _positioned_handle(log)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _STDOUT_ONLY, str(go)],
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.PIPE,
            env=env,
        )
    finally:
        handle.close()
    time.sleep(0.5)
    other = shared_hub.open_append_only(log)
    try:
        os.write(other, b"another writer's longer line\n")
    finally:
        os.close(other)
    go.touch()
    _, err = proc.communicate(timeout=60)
    assert proc.returncode == 0, err
    assert _log_lines(log) == ["older", "another writer's longer line", "the hub, on stdout"]


def test_a_reopen_whose_dup2_fails_keeps_the_hub_running_and_says_so(tmp_path: Path) -> None:
    # Review minor 2: an OSError from flush/dup2 escaped before serve_daemon_main's try, so the
    # hub died over its log -- exactly what D-063 says must not happen.
    patch = "def fail(*_):\n    raise OSError(24, 'too many open files')\nos.dup2 = fail"
    log, _ = _run_setup(tmp_path, patch, stdout_is_log=True)
    text = log.read_text(encoding="utf-8")
    assert text.count("could not re-open the hub log") == 1, text
    assert "2 a line from the hub" in text and "3 straight to fd 1" in text


def test_a_daemon_whose_stdout_is_NOT_the_log_leaves_stdout_alone(tmp_path: Path) -> None:
    log, out = _run_setup(tmp_path, "", stdout_is_log=False)
    assert b"3 straight to fd 1" in out and b"1 buffered" in out
    text = log.read_text(encoding="utf-8")
    assert "2 a line from the hub" in text and "straight to fd 1" not in text


def test_a_log_that_cannot_be_reopened_keeps_the_inherited_handle_and_says_so_once(
    tmp_path: Path,
) -> None:
    # D-063: the daemon keeps logging through the handle it was given (losing every line is worse
    # than a possible overwrite in a start race), and says once why it could not do better.
    patch = (
        "def refuse(path):\n"
        "    raise PermissionError('denied')\n"
        "shared_hub.open_append_only = refuse"
    )
    log, _ = _run_setup(tmp_path, patch, stdout_is_log=True)
    text = log.read_text(encoding="utf-8")
    assert text.count("could not re-open the hub log") == 1, text
    assert "WARNING vam_mcp.shared_hub: could not re-open the hub log" in text
    assert "2 a line from the hub" in text and "3 straight to fd 1" in text


def test_a_failed_reopen_of_a_STDOUT_only_log_is_reported_IN_the_log(tmp_path: Path) -> None:
    # Re-review minor 1: with stderr elsewhere, the WARNING went out before the hub-log handler
    # existed, so it reached only a stderr that is not the log.
    patch = "def fail(*_):\n    raise OSError(24, 'too many open files')\nos.dup2 = fail"
    log, _ = _run_setup(tmp_path, patch, stdout_is_log=True, stderr_is_log=False)
    text = log.read_text(encoding="utf-8")
    assert text.count("WARNING vam_mcp.shared_hub: could not re-open the hub log") == 1, text


def test_the_go_file_really_holds_a_child_back(tmp_path: Path) -> None:
    # The instrument behind the race test: a child given a go-file does not write until it exists.
    # Without this, the race test could pass because the children merely happened to run in order.
    log = tmp_path / "hub.log"
    go = tmp_path / "go"
    first = _spawn(log, str(go), "A")
    time.sleep(0.2)
    assert first.poll() is None  # still waiting for the go-file
    go.touch()
    _wait(first)
    assert log.read_text(encoding="utf-8").splitlines() == ["A"]
