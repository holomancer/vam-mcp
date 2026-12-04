# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam-mcp plugin call <provider> <tool> '<json>'` (pre-launch spec 7, plan Task 11).

For plugin AUTHORS: call one of their plugin's tools through the running hub -- the same gates an
agent meets (approval, lease, scan) -- and print what came back. The hub call is injected here
(`cli.hub_call`), so these tests check the command, not a live hub.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from mcp import types

from vam_mcp import cli
from vam_mcp.cli import run_cli

Calls = list[tuple[str, dict[str, Any]]]


def _fake(result: types.CallToolResult) -> tuple[Calls, Any]:
    calls: Calls = []

    async def hub_call(
        name: str, arguments: dict[str, Any], env: dict[str, str]
    ) -> types.CallToolResult:
        calls.append((name, arguments))
        return result

    return calls, hub_call


def _ok(structured: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(structured))],
        structured_content=structured,
    )


def test_it_calls_the_namespaced_tool_and_prints_the_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls, fake = _fake(_ok({"text": "HI"}))
    monkeypatch.setattr(cli, "hub_call", fake)
    code = run_cli(["plugin", "call", "acme", "echo_upper", '{"text": "hi"}'], env={})
    assert code == 0
    assert calls == [("vam_plugin_acme_echo_upper", {"text": "hi"})]
    assert json.loads(capsys.readouterr().out) == {"text": "HI"}


def test_the_arguments_default_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, fake = _fake(_ok({}))
    monkeypatch.setattr(cli, "hub_call", fake)
    assert run_cli(["plugin", "call", "acme", "count_atoms"], env={}) == 0
    assert calls == [("vam_plugin_acme_count_atoms", {})]


def test_a_full_tool_name_is_used_as_given(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, fake = _fake(_ok({}))
    monkeypatch.setattr(cli, "hub_call", fake)
    run_cli(["plugin", "call", "acme", "vam_plugin_acme_count_atoms"], env={})
    assert calls[0][0] == "vam_plugin_acme_count_atoms"


def test_a_refused_or_failed_call_exits_1_and_says_why(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = types.CallToolResult(
        content=[types.TextContent(type="text", text="[provider_error] the plugin reported X")],
        structured_content={"category": "provider_error", "message": "the plugin reported X"},
        is_error=True,
    )
    _calls, fake = _fake(error)
    monkeypatch.setattr(cli, "hub_call", fake)
    assert run_cli(["plugin", "call", "acme", "echo_upper", "{}"], env={}) == 1
    assert "the plugin reported X" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["{not json", "[1, 2]", '"text"'])
def test_arguments_that_are_not_a_json_object_are_refused_before_any_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    calls, fake = _fake(_ok({}))
    monkeypatch.setattr(cli, "hub_call", fake)
    assert run_cli(["plugin", "call", "acme", "echo_upper", bad], env={}) == 2
    assert calls == []
    assert "JSON object" in capsys.readouterr().err


@pytest.mark.parametrize(
    "raised",
    [
        OSError("connection refused"),
        # Review of Task 11 (I-5): what the MCP client actually raises when the hub process exits
        # at once -- an exception group wrapping the closed connection.
        ExceptionGroup("unhandled", [ExceptionGroup("inner", [RuntimeError("Connection closed")])]),
    ],
    ids=["os-error", "exception-group"],
)
def test_no_hub_to_reach_is_a_clear_error_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raised: Exception
) -> None:
    async def unreachable(
        _name: str, _arguments: dict[str, Any], _env: dict[str, str]
    ) -> types.CallToolResult:
        raise raised

    monkeypatch.setattr(cli, "hub_call", unreachable)
    assert run_cli(["plugin", "call", "acme", "echo_upper", "{}"], env={}) == 3
    err = capsys.readouterr().err
    assert "could not reach the VaM MCP hub" in err and "Traceback" not in err


def test_the_hub_is_started_with_the_authors_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review of Task 11 (I-6): the MCP client's default child environment drops VAM_MCP_*, so a
    # hub started from here would miss its state dir, token and VaM root.
    seen: list[dict[str, str]] = []

    async def hub_call(
        _name: str, _arguments: dict[str, Any], env: dict[str, str]
    ) -> types.CallToolResult:
        seen.append(env)
        return _ok({})

    monkeypatch.setattr(cli, "hub_call", hub_call)
    run_cli(["plugin", "call", "acme", "t"], env={"VAM_MCP_STATE_DIR": "D:/state", "PATH": "p"})
    assert seen[0]["VAM_MCP_STATE_DIR"] == "D:/state" and seen[0]["PATH"] == "p"


def test_an_unknown_plugin_tool_says_it_may_need_approving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = types.CallToolResult(
        content=[types.TextContent(type="text", text="[not_found] no such tool")],
        structured_content={"category": "not_found", "message": "no such tool"},
        is_error=True,
    )
    _calls, fake = _fake(error)
    monkeypatch.setattr(cli, "hub_call", fake)
    assert run_cli(["plugin", "call", "acme", "echo_upper"], env={}) == 1
    assert "vam_trust_list" in capsys.readouterr().err
