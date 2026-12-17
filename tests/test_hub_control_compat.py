# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-081: a newer vam-mcp can always stop and restart an older running hub.

`vam-mcp hub stop` from post-#310 code could not reach a hub started by pre-#310 code ("no shared
hub answered") while that hub's state file sat on disk: `read_state` required the `attach` and
`version` keys #310 added, so the older file read as "no daemon". That was allowed before the first
release (D-069); from the release on it is not (D-076). The control path now reads only what a
control request needs, and these GOLDEN fixtures pin what a 1.0 hub writes and answers:

* `tests/fixtures/hub_control/state-1.0.json` -- the state file;
* `tests/fixtures/hub_control/control-1.0.json` -- the stop and restart requests and replies.

Never edit them to match a later hub. A later version must still stop and restart a hub that wrote
exactly these, and the fake 1.0 hub below is what proves that once the real daemon has moved on.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests import test_shared_hub as _hub_tests
from vam_mcp import shared_hub
from vam_mcp.shared_hub import HubState, read_state, state_path

#: test_shared_hub's in-process daemon (its own state folder, lease file, ephemeral ports, no VaM
#: folder), as `hub`.
hub = _hub_tests.daemon

FIXTURES = Path(__file__).parent / "fixtures" / "hub_control"
GOLDEN_STATE: dict[str, Any] = json.loads((FIXTURES / "state-1.0.json").read_text("utf-8"))
GOLDEN_CONTROL: dict[str, Any] = json.loads((FIXTURES / "control-1.0.json").read_text("utf-8"))
GOLDEN_TOKEN = GOLDEN_STATE["token"]
COMMANDS = ("stop", "restart")


def _env(tmp_path: Path) -> dict[str, str]:
    """The state folder the `hub` fixture's daemon uses (test_shared_hub._env)."""
    return {"VAM_MCP_STATE_DIR": str(tmp_path / "state")}


def _send(command: str, env: dict[str, str], port: int) -> bool:
    if command == "stop":
        return shared_hub.stop_daemon(env, port)
    return shared_hub.request_restart(env, port)


def _wait_gone(path: Path, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not path.exists():
            return True
        time.sleep(0.05)
    return False


# -- the fixtures are what today's hub really writes and answers -----------------------------------


def test_the_hub_writes_the_golden_state_file_shape(hub: Any, tmp_path: Path) -> None:
    """A renamed, removed or retyped key fails here: that change needs a compatibility decision."""
    written = json.loads(state_path(_env(tmp_path), 0).read_text(encoding="utf-8"))
    assert sorted(written) == sorted(GOLDEN_STATE)
    for key, value in GOLDEN_STATE.items():
        assert type(written[key]) is type(value), key


@pytest.mark.parametrize("command", COMMANDS)
def test_current_code_controls_a_real_hub_that_wrote_the_golden_state_file(
    hub: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """The daemon's state file is replaced by the golden one (its live pid, port and token
    substituted); today's `stop_daemon` / `request_restart` reach it, the reply is the golden one,
    and the hub goes away (a restart, with no call running and no lease held, stops at once)."""
    state, _ = hub
    env = _env(tmp_path)
    path = state_path(env, 0)
    golden = {**GOLDEN_STATE, "pid": state.pid, "client_port": state.client_port}
    golden["token"] = state.token
    path.write_text(json.dumps(golden), encoding="utf-8")
    replies: list[dict[str, Any]] = []
    real_control = shared_hub._control

    def spy(*args: Any) -> dict[str, Any]:
        replies.append(real_control(*args))
        return replies[-1]

    monkeypatch.setattr(shared_hub, "_control", spy)
    assert _send(command, env, 0)
    assert replies == [GOLDEN_CONTROL[command]["reply"]]
    assert _wait_gone(path), f"the hub did not go away after {command}"


# -- a 1.0 hub, replayed: what keeps proving it once the real daemon has changed ---------------


class _Hub10:
    """Answers ONE control connection exactly as the golden fixtures say a 1.0 hub does."""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.server.getsockname()[1])
        self.received: list[dict[str, Any]] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        self.server.settimeout(10)
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        with conn:
            request = json.loads(conn.makefile("rb").readline())
            self.received.append(request)
            command = request.get(shared_hub.CONTROL_KEY)
            golden = GOLDEN_CONTROL.get(command)
            if golden is not None and request == golden["request"]:
                conn.sendall((json.dumps(golden["reply"]) + "\n").encode("utf-8"))
            else:  # a 1.0 hub answers anything else as a bad token or an unknown request
                conn.sendall(b'{"attached": false, "reason": "unknown request"}\n')

    def close(self) -> None:
        self.server.close()
        self.thread.join(5)


@pytest.fixture
def hub10() -> Iterator[_Hub10]:
    fake = _Hub10()
    try:
        yield fake
    finally:
        fake.close()


#: The golden state file as an older or newer hub might have written it. Every one carries what a
#: control request needs (pid, client_port, token); nothing else may stop it.
VARIANTS: dict[str, dict[str, Any]] = {
    "golden": dict(GOLDEN_STATE),
    "no version or attach (pre-#310)": {
        k: v for k, v in GOLDEN_STATE.items() if k not in ("version", "attach")
    },
    "another attach protocol and version": {**GOLDEN_STATE, "attach": 99, "version": "9.9.9"},
    "attach of another type": {**GOLDEN_STATE, "attach": "1", "version": None},
    "a field added after 1.0": {**GOLDEN_STATE, "added_later": {"x": [1, 2]}},
    "only what control needs": {k: GOLDEN_STATE[k] for k in ("pid", "client_port", "token")},
}


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("variant", list(VARIANTS))
def test_current_code_controls_a_hub_whatever_its_state_file_says_about_versions(
    hub10: _Hub10, tmp_path: Path, command: str, variant: str
) -> None:
    env = _env(tmp_path)
    path = state_path(env, 8760)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**VARIANTS[variant], "client_port": hub10.port}), "utf-8")
    assert _send(command, env, 8760)
    assert hub10.received == [GOLDEN_CONTROL[command]["request"]]


def test_a_detached_restart_is_refused_by_a_10_hub_never_run_as_a_plain_one(
    hub10: _Hub10, tmp_path: Path
) -> None:
    """The detached restart (auto-update to another attach protocol) is a command a 1.0 hub does
    not know: it answers "unknown request", so the request fails closed rather than restarting
    under attached AI apps."""
    env = _env(tmp_path)
    path = state_path(env, 8760)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**GOLDEN_STATE, "client_port": hub10.port}), "utf-8")
    assert not shared_hub.request_restart(env, 8760, until_detached=True)
    assert len(hub10.received) == 1
    assert hub10.received[0][shared_hub.CONTROL_KEY] not in GOLDEN_CONTROL


@pytest.mark.parametrize(
    "broken",
    [
        {"token": ""},
        {"token": 7},
        {"client_port": "50123"},
        {"client_port": True},
        {"client_port": 0},
        {"client_port": 65536},
        {"pid": "4242"},
        {"pid": None},
    ],
)
def test_a_state_file_without_a_usable_control_field_means_no_hub(
    tmp_path: Path, broken: dict[str, Any]
) -> None:
    path = tmp_path / "hub-8760.json"
    path.write_text(json.dumps({**GOLDEN_STATE, **broken}), encoding="utf-8")
    assert shared_hub.read_control_target(path) is None


@pytest.mark.parametrize("text", ["", "[1, 2]", '{"pid": 1', "null"])
def test_a_torn_or_odd_state_file_means_no_hub_rather_than_raising(
    tmp_path: Path, text: str
) -> None:
    path = tmp_path / "hub-8760.json"
    path.write_text(text, encoding="utf-8")
    assert shared_hub.read_control_target(path) is None
    assert not shared_hub.stop_daemon({"VAM_MCP_STATE_DIR": str(tmp_path)}, 8760)


def test_a_session_still_reads_the_golden_state_file_and_ignores_later_fields(
    tmp_path: Path,
) -> None:
    """Sessions keep their checks (an attach protocol mismatch is refused by `try_attach`), but a
    field a later hub adds is optional: the 1.0 file, and the 1.0 file plus a new key, both read."""
    path = tmp_path / "hub-8760.json"
    expected = HubState(**GOLDEN_STATE)
    path.write_text(json.dumps(GOLDEN_STATE), encoding="utf-8")
    assert read_state(path) == expected
    path.write_text(json.dumps({**GOLDEN_STATE, "added_later": 1}), encoding="utf-8")
    assert read_state(path) == expected
