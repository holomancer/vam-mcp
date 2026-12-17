# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam-mcp call <tool> '<json>'` and `vam-mcp call --stream` (G-032; design
docs/superpowers/specs/2026-11-27-call-cli-design.md).

A script calls a hub tool through the same gates an agent meets: the command is an MCP client of
the proxy every client app runs. The hub connection is injected here (`call_cli.hub_session`), so
these tests check the command; tests/test_call_cli_hub.py runs it against the real gated server.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import pytest
from mcp import types
from mcp.shared.exceptions import MCPError
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT

from vam_mcp import call_cli
from vam_mcp.cli import run_cli
from vam_mcp.router import CLIENT_GATED_TOOLS

TOKEN = "tok-SECRET-1f2e3d"


def _ok(structured: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(structured))],
        structured_content=structured,
    )


def _err(category: str, message: str, retriable: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=f"[{category}] {message}")],
        structured_content={"category": category, "retriable": retriable, "message": message},
        is_error=True,
    )


class FakeHub:
    """One fake hub connection per `open`; records what was called on it."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.opened = 0
        self.env: dict[str, str] | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeHub:
        @asynccontextmanager
        async def hub_session(env: dict[str, str]) -> AsyncIterator[FakeHub]:
            self.opened += 1
            self.env = env
            yield self

        monkeypatch.setattr(call_cli, "hub_session", hub_session)
        return self

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


# --- one call ------------------------------------------------------------------------------------


def test_a_result_is_one_json_document_on_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub(_ok({"result": 1.5})).install(monkeypatch)
    args = '{"atom": "Cube", "storable": "scale", "param": "scale"}'
    assert run_cli(["call", "vam_core_get_param", args], env={}) == 0
    assert hub.calls == [
        ("vam_core_get_param", {"atom": "Cube", "storable": "scale", "param": "scale"})
    ]
    assert json.loads(capsys.readouterr().out) == {"result": 1.5}


def test_the_arguments_default_to_an_empty_object(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = FakeHub(_ok({"vam_connected": True})).install(monkeypatch)
    assert run_cli(["call", "vam_health"], env={}) == 0
    assert hub.calls == [("vam_health", {})]


def test_a_text_only_result_is_printed_as_a_json_string(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(types.CallToolResult(content=[types.TextContent(type="text", text="done")])).install(
        monkeypatch
    )
    assert run_cli(["call", "vam_core_list_atoms"], env={}) == 0
    assert json.loads(capsys.readouterr().out) == "done"


def test_a_hub_error_exits_1_with_the_hubs_error_structure_on_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(_err("lease_held", "VaM is leased to Peer", retriable=True)).install(monkeypatch)
    assert run_cli(["call", "vam_core_set_param", "{}"], env={}) == 1
    out = capsys.readouterr()
    assert json.loads(out.out) == {
        "category": "lease_held",
        "retriable": True,
        "message": "VaM is leased to Peer",
    }
    assert "vam_core_set_param" in out.err and "VaM is leased to Peer" in out.err


def test_an_error_without_structure_still_prints_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(
        types.CallToolResult(content=[types.TextContent(type="text", text="boom")], is_error=True)
    ).install(monkeypatch)
    assert run_cli(["call", "vam_core_list_atoms"], env={}) == 1
    assert json.loads(capsys.readouterr().out) == {
        "category": None,
        "retriable": False,
        "message": "boom",
    }


@pytest.mark.parametrize("bad", ["{not json", "[1, 2]", '"text"', "3"])
def test_arguments_that_are_not_a_json_object_exit_2_before_any_hub_contact(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    hub = FakeHub().install(monkeypatch)
    assert run_cli(["call", "vam_core_get_param", bad], env={}) == 2
    assert hub.opened == 0
    assert "JSON object" in capsys.readouterr().err


@pytest.mark.parametrize("name", sorted(CLIENT_GATED_TOOLS))
def test_a_client_gated_tool_is_refused_before_any_hub_contact(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    hub = FakeHub().install(monkeypatch)
    assert run_cli(["call", name, "{}"], env={}) == 1
    assert hub.opened == 0
    out = capsys.readouterr()
    refusal = json.loads(out.out)
    assert refusal["category"] == "permission_denied"
    assert refusal["retriable"] is False
    # It names why (the client's own prompt) and the route a person can take.
    assert "MCP client" in refusal["message"] and "ask your agent" in refusal["message"]
    assert name in out.err


def test_the_human_lease_refusal_names_the_human_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub().install(monkeypatch)
    run_cli(["call", "vam_lease_human", '{"on": true}'], env={})
    assert "vam-mcp lease human on" in json.loads(capsys.readouterr().out)["message"]


def test_the_plugin_approval_refusal_names_the_trust_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub().install(monkeypatch)
    run_cli(["call", "vam_trust_plugin", "{}"], env={})
    assert "vam-mcp trust opt-in" in json.loads(capsys.readouterr().out)["message"]


def test_vam_invoke_is_not_refused_here_the_hub_refuses_a_gated_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = FakeHub(_err("permission_denied", "must be called directly")).install(monkeypatch)
    assert run_cli(["call", "vam_invoke", '{"name": "vam_core_audio_output"}'], env={}) == 1
    assert [c[0] for c in hub.calls] == ["vam_invoke"]


def test_a_one_shot_commit_is_refused_with_the_stream_route(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub().install(monkeypatch)
    args = json.dumps({"path": "Saves/scene/x.json", "commit_token": TOKEN})
    assert run_cli(["call", "vam_core_load_scene_commit", args], env={}) == 2
    assert hub.opened == 0
    err = capsys.readouterr().err
    assert "--stream" in err and "vam_core_load_scene" in err
    assert TOKEN not in err


def test_a_preview_goes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = FakeHub(_ok({"commit_token": TOKEN})).install(monkeypatch)
    assert run_cli(["call", "vam_core_load_scene", '{"path": "Saves/scene/x.json"}'], env={}) == 0
    assert hub.calls[0][0] == "vam_core_load_scene"


def test_a_name_merely_ending_in_commit_is_not_treated_as_a_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = FakeHub(_ok({})).install(monkeypatch)
    assert run_cli(["call", "vam_plugin_acme_commit", "{}"], env={}) == 0
    assert hub.calls == [("vam_plugin_acme_commit", {})]


def test_a_failed_call_never_echoes_its_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(_err("bad_request", "refused")).install(monkeypatch)
    args = json.dumps({"atom": "Cube", "secret": TOKEN})
    assert run_cli(["call", "vam_core_set_param", args], env={}) == 1
    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err


@pytest.mark.parametrize(
    "raised",
    [
        OSError("connection refused"),
        # Review of Task 11 (I-5): what the MCP client raises when the hub process exits at once
        # -- an exception group wrapping the closed connection, from opening the session.
        ExceptionGroup("unhandled", [ExceptionGroup("inner", [RuntimeError("Connection closed")])]),
    ],
    ids=["os-error", "exception-group"],
)
def test_no_hub_to_reach_exits_3_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raised: Exception
) -> None:
    @asynccontextmanager
    async def unreachable(_env: dict[str, str]) -> AsyncIterator[Any]:
        raise raised
        yield  # pragma: no cover

    monkeypatch.setattr(call_cli, "hub_session", unreachable)
    assert run_cli(["call", "vam_health"], env={}) == 3
    out = capsys.readouterr()
    assert "could not reach the VaM MCP hub" in out.err and "Traceback" not in out.err
    assert out.out == ""


@pytest.mark.parametrize(
    "raised",
    [
        MCPError(CONNECTION_CLOSED, "Connection closed"),
        anyio.ClosedResourceError(),
        anyio.BrokenResourceError(),
        ConnectionResetError("reset"),
        ExceptionGroup("g", [MCPError(CONNECTION_CLOSED, "Connection closed")]),
    ],
    ids=["mcp-closed", "closed-resource", "broken-resource", "reset", "group"],
)
def test_a_connection_lost_during_the_call_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raised: Exception
) -> None:
    FakeHub(raised).install(monkeypatch)
    assert run_cli(["call", "vam_health"], env={}) == 3
    assert "could not reach the VaM MCP hub" in capsys.readouterr().err


@pytest.mark.parametrize(
    "raised",
    [
        # The SDK validates a result against the tool's output schema AFTER the tool ran.
        RuntimeError("Invalid structured content returned by tool vam_core_set_param"),
        MCPError(-32603, "internal error"),
        MCPError(REQUEST_TIMEOUT, "timed out"),
    ],
    ids=["client-validation", "json-rpc-error", "timeout"],
)
def test_a_client_side_failure_AFTER_the_request_is_not_called_no_hub(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raised: Exception
) -> None:
    # Review of G-032 (I2): exit 3 means "the request never reached a hub"; a script that
    # retries on 3 would repeat a write the hub may already have applied.
    FakeHub(raised).install(monkeypatch)
    assert run_cli(["call", "vam_core_set_param", "{}"], env={}) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["category"] == "internal" and error["retriable"] is False
    assert "may have been applied" in error["message"]


def test_a_teardown_error_after_the_result_keeps_the_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub(_ok({"x": 1}))

    @asynccontextmanager
    async def noisy(_env: dict[str, str]) -> AsyncIterator[Any]:
        yield hub
        raise ExceptionGroup("teardown", [RuntimeError("pipe closed")])

    monkeypatch.setattr(call_cli, "hub_session", noisy)
    assert run_cli(["call", "vam_health"], env={}) == 0
    assert json.loads(capsys.readouterr().out) == {"x": 1}


def test_ctrl_c_exits_130_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(KeyboardInterrupt()).install(monkeypatch)
    assert run_cli(["call", "vam_health"], env={}) == 130
    assert "interrupted" in capsys.readouterr().err


def test_the_real_hub_session_starts_the_proxy_with_the_whole_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review of G-032 (M1): every other test replaces hub_session, so this pins its own wiring.
    import sys

    import mcp
    import mcp.client.stdio

    seen: list[Any] = []

    @asynccontextmanager
    async def stdio_client(params: Any) -> AsyncIterator[tuple[None, None]]:
        seen.append(params)
        yield None, None

    class Session:
        def __init__(self, _read: Any, _write: Any) -> None:
            pass

        async def __aenter__(self) -> Session:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def initialize(self) -> None:
            return None

        async def call_tool(self, _name: str, _arguments: dict[str, Any]) -> Any:
            return _ok({})

    monkeypatch.setattr(mcp.client.stdio, "stdio_client", stdio_client)
    monkeypatch.setattr(mcp, "ClientSession", Session)
    env = {"VAM_LEASE_SESSION": "claude:7", "PATH": "p"}
    assert run_cli(["call", "vam_health"], env=env) == 0
    # The whole environment, and the one-shot marker its proxy's attach hello carries (D-096).
    assert seen[0].env == {**env, "VAM_LEASE_ONE_SHOT": "1"}
    assert seen[0].command == sys.executable and seen[0].args == ["-m", "vam_mcp"]


def test_a_hub_that_cannot_be_opened_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @asynccontextmanager
    async def unreachable(_env: dict[str, str]) -> AsyncIterator[Any]:
        raise OSError("no hub")
        yield  # pragma: no cover

    monkeypatch.setattr(call_cli, "hub_session", unreachable)
    assert run_cli(["call", "vam_health"], env={}) == 3
    assert "no hub" in capsys.readouterr().err


def test_the_hub_is_started_with_the_callers_whole_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # VAM_LEASE_SESSION and VAM_MCP_* must reach the proxy, or the lease and state dir differ.
    hub = FakeHub(_ok({})).install(monkeypatch)
    env = {"VAM_LEASE_SESSION": "claude:7", "VAM_MCP_STATE_DIR": "D:/s", "PATH": "p"}
    run_cli(["call", "vam_health"], env=env)
    assert hub.env == env


@pytest.mark.parametrize(
    "argv",
    [["call"], ["call", "--stream", "vam_health"], ["call", "--stream", "vam_health", "{}"]],
)
def test_a_tool_and_stream_are_exclusive_and_one_is_needed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    hub = FakeHub().install(monkeypatch)
    assert run_cli(argv, env={}) == 2
    assert hub.opened == 0
    assert "--stream" in capsys.readouterr().err


# --- --stream ------------------------------------------------------------------------------------


def _stream(monkeypatch: pytest.MonkeyPatch, *lines: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(line + "\n" for line in lines)))


def _replies(out: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.splitlines()]


def test_a_stream_answers_each_line_in_order_on_ONE_connection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub(_ok({"commit_token": TOKEN}), _ok({"loaded": True})).install(monkeypatch)
    _stream(
        monkeypatch,
        json.dumps({"tool": "vam_core_load_scene", "arguments": {"path": "Saves/scene/x.json"}}),
        "",
        json.dumps(
            {
                "tool": "vam_core_load_scene_commit",
                "arguments": {"path": "Saves/scene/x.json", "commit_token": TOKEN},
            }
        ),
    )
    assert run_cli(["call", "--stream"], env={}) == 0
    assert hub.opened == 1
    assert [c[0] for c in hub.calls] == ["vam_core_load_scene", "vam_core_load_scene_commit"]
    assert _replies(capsys.readouterr().out) == [
        {"tool": "vam_core_load_scene", "ok": True, "result": {"commit_token": TOKEN}},
        {"tool": "vam_core_load_scene_commit", "ok": True, "result": {"loaded": True}},
    ]


def test_a_failed_line_replies_with_the_error_and_the_stream_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(_err("lease_held", "held", retriable=True), _ok({"x": 1})).install(monkeypatch)
    _stream(
        monkeypatch,
        json.dumps({"tool": "vam_core_set_param", "arguments": {"atom": "A"}}),
        json.dumps({"tool": "vam_health"}),
    )
    assert run_cli(["call", "--stream"], env={}) == 1
    assert _replies(capsys.readouterr().out) == [
        {
            "tool": "vam_core_set_param",
            "ok": False,
            "error": {"category": "lease_held", "retriable": True, "message": "held"},
        },
        {"tool": "vam_health", "ok": True, "result": {"x": 1}},
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "{not json",
        "[1]",
        '{"arguments": {}}',
        '{"tool": 5}',
        '{"tool": "vam_health", "arguments": [1]}',
    ],
)
def test_a_malformed_line_gets_a_bad_request_reply_and_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    hub = FakeHub(_ok({"x": 1})).install(monkeypatch)
    _stream(monkeypatch, bad, json.dumps({"tool": "vam_health"}))
    assert run_cli(["call", "--stream"], env={}) == 2
    first, second = _replies(capsys.readouterr().out)
    assert first["ok"] is False and first["error"]["category"] == "bad_request"
    assert first["error"]["retriable"] is False
    assert second == {"tool": "vam_health", "ok": True, "result": {"x": 1}}
    assert [c[0] for c in hub.calls] == ["vam_health"]


def test_a_gated_line_is_refused_and_never_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub(_ok({"x": 1})).install(monkeypatch)
    _stream(
        monkeypatch,
        json.dumps({"tool": "vam_core_audio_output", "arguments": {}}),
        json.dumps({"tool": "vam_health"}),
    )
    assert run_cli(["call", "--stream"], env={}) == 1
    first, _second = _replies(capsys.readouterr().out)
    assert first["error"]["category"] == "permission_denied"
    assert [c[0] for c in hub.calls] == ["vam_health"]


def test_a_bad_line_outranks_a_failed_call_in_the_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeHub(_err("not_found", "no")).install(monkeypatch)
    _stream(monkeypatch, json.dumps({"tool": "vam_core_get_param"}), "{bad")
    assert run_cli(["call", "--stream"], env={}) == 2


def test_a_connection_lost_mid_stream_exits_3_keeping_earlier_replies(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub(_ok({"x": 1}), MCPError(CONNECTION_CLOSED, "Connection closed"), _ok({})).install(
        monkeypatch
    )
    _stream(
        monkeypatch,
        json.dumps({"tool": "vam_health"}),
        json.dumps({"tool": "vam_health"}),
        json.dumps({"tool": "vam_health"}),
    )
    assert run_cli(["call", "--stream"], env={}) == 3
    out = capsys.readouterr()
    assert _replies(out.out) == [{"tool": "vam_health", "ok": True, "result": {"x": 1}}]
    assert "could not reach the VaM MCP hub" in out.err and "Traceback" not in out.err
    assert len(hub.calls) == 2


def test_an_empty_stream_opens_nothing_and_exits_0(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = FakeHub().install(monkeypatch)
    _stream(monkeypatch)
    assert run_cli(["call", "--stream"], env={}) == 0
    assert hub.opened == 0


def test_a_client_side_failure_mid_stream_answers_that_line_and_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(RuntimeError("Invalid structured content"), _ok({"x": 1})).install(monkeypatch)
    _stream(
        monkeypatch, json.dumps({"tool": "vam_core_set_param"}), json.dumps({"tool": "vam_health"})
    )
    assert run_cli(["call", "--stream"], env={}) == 1
    first, second = _replies(capsys.readouterr().out)
    assert first["ok"] is False and first["error"]["category"] == "internal"
    assert second == {"tool": "vam_health", "ok": True, "result": {"x": 1}}


def _byte_stdin(monkeypatch: pytest.MonkeyPatch, raw: bytes) -> None:
    # What a pipe looks like on Windows: a text wrapper in the LOCALE code page over the bytes.
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))


def test_stream_lines_are_read_as_UTF_8_whatever_the_console_code_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review of G-032 (I1): a cp1252 decode turned "Café" into mojibake and sent it.
    hub = FakeHub(_ok({})).install(monkeypatch)
    request = {"tool": "vam_core_get_param", "arguments": {"atom": "Café"}}
    line = json.dumps(request, ensure_ascii=False)
    _byte_stdin(monkeypatch, b"\xef\xbb\xbf" + line.encode("utf-8") + b"\n")
    assert run_cli(["call", "--stream"], env={}) == 0
    assert hub.calls == [("vam_core_get_param", {"atom": "Café"})]


def test_a_line_that_is_not_UTF_8_is_a_bad_request_not_a_lost_hub(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = FakeHub(_ok({"x": 1})).install(monkeypatch)
    raw = b'{"tool": "vam_health", "arguments": {"a": "\xff"}}\n{"tool": "vam_health"}\n'
    _byte_stdin(monkeypatch, raw)
    assert run_cli(["call", "--stream"], env={}) == 2
    first, second = _replies(capsys.readouterr().out)
    assert first["error"]["category"] == "bad_request" and "UTF-8" in first["error"]["message"]
    assert second["ok"] is True
    assert [c[0] for c in hub.calls] == ["vam_health"]


def test_ctrl_c_in_a_stream_exits_130(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeHub(KeyboardInterrupt()).install(monkeypatch)
    _stream(monkeypatch, json.dumps({"tool": "vam_health"}))
    assert run_cli(["call", "--stream"], env={}) == 130
    assert "interrupted" in capsys.readouterr().err


#: Re-review of G-032: Ctrl+C while the stdin reader is BLOCKED on a pipe its parent keeps open.
#: A daemon thread blocked in a BufferedReader's readline holds that reader's lock, and the
#: interpreter's shutdown then dies with "Fatal Python error: _enter_buffered_busy" (an access
#: violation on Windows) instead of exiting 130. The script interrupts its own main thread once
#: the reader's frame is on its readline; the pipe is never written, so no hub is contacted.
_INTERRUPTED_WHILE_BLOCKED = """
import _thread, linecache, sys, threading, time
from vam_mcp.call_cli import run_call

def interrupt_once_blocked():
    # Wait until the reader thread's own frame sits on its readline (so the pass is not vacuous
    # on a slow machine: the re-review's point), say so, then interrupt the main thread.
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        for t in threading.enumerate():
            if t.name != "vam-mcp-call-stdin":
                continue
            frame = sys._current_frames().get(t.ident)
            line = linecache.getline(frame.f_code.co_filename, frame.f_lineno) if frame else ""
            if "readline()" in line:
                time.sleep(0.2)
                print("reader-blocked", file=sys.stderr, flush=True)
                _thread.interrupt_main()
                return
        time.sleep(0.05)
    print("reader-never-blocked", file=sys.stderr, flush=True)
    _thread.interrupt_main()

threading.Thread(target=interrupt_once_blocked, daemon=True).start()
sys.exit(run_call(None, "{}", stream=True, env={}))
"""


def test_ctrl_c_while_the_reader_is_blocked_on_an_open_pipe_exits_130_cleanly() -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    src = str(Path(call_cli.__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    proc = subprocess.Popen(  # noqa: S603 - our own module, fixed argv
        [sys.executable, "-c", _INTERRUPTED_WHILE_BLOCKED],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        code = proc.wait(timeout=60)  # NOT communicate(): that would close stdin (an EOF)
        assert proc.stderr is not None
        err = proc.stderr.read().decode("utf-8", "replace")
    finally:
        if proc.poll() is None:
            proc.kill()
        assert proc.stdin is not None
        proc.stdin.close()
    assert "Fatal Python error" not in err, err
    assert code == 130, (code, err)
    assert "interrupted" in err
    assert "reader-blocked" in err, err  # the case under test really happened


def test_stdin_that_cannot_be_read_is_exit_2_not_a_lost_hub(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Re-review minor: pythonw has no stdin at all; that is not "could not reach the hub".
    hub = FakeHub().install(monkeypatch)
    monkeypatch.setattr("sys.stdin", None)
    assert run_cli(["call", "--stream"], env={}) == 2
    err = capsys.readouterr().err
    assert "cannot read stdin" in err and "could not reach" not in err
    assert hub.opened == 0


def test_a_timeout_is_not_a_lost_connection() -> None:
    # TimeoutError subclasses OSError, but a timed-out request may still have been applied.
    assert call_cli.connection_lost(TimeoutError("read timed out")) is False
    assert call_cli.connection_lost(ConnectionResetError("reset")) is True
