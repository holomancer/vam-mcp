# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam-mcp call` against the REAL gated server (G-032, spec ruling 1: the same path as MCP).

The only doubles are the VaM transport (scripted) and the lease clock/liveness. Each opened hub
connection is a real `build_gated_server` over a real `HubRouter` with a `LeaseGate` on a real
lease file, reached through the SDK's in-memory MCP client -- what `hub_session` yields in
production is the same `call_tool` interface over stdio.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import call_cli
from vam_mcp.cli import run_cli
from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.lease import Requester, acquire
from vam_mcp.lease_gate import LeaseGate
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore

T0 = datetime(2026, 11, 27, 12, 0, 0, tzinfo=UTC)
ME = Requester("claude:101", 101, label="the script's session")
OTHER = Requester("claude:102", 102, label="Peer: live checks")
SET_ARGS = {"atom": "Person", "storable": "geometry", "param": "morph", "value": 0.5}


def alive(pid: int) -> bool:
    return pid in (101, 102)


class Hub:
    """What the shared hub keeps across connections: the lease file and the commit tokens. Every
    `open` is a new connection with a new principal, as each proxy attach is (D-010)."""

    def __init__(self, tmp_path: Path) -> None:
        self.lease_path = tmp_path / "claude_coord" / "vam_lease.json"
        self.tokens = CommitTokenStore()
        self.vam_calls: list[str] = []
        self.opened = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> Hub:
        @asynccontextmanager
        async def hub_session(_env: dict[str, str]) -> AsyncIterator[Any]:
            self.opened += 1
            principal = f"session-{self.opened}"
            transport = MockVamTransport()
            for op in ("set_param", "load_scene"):
                transport.on_call(op, self._recorder(op))
            transport.set_response("checkpoint", {"checkpoint": "auto.json"})
            queue = SerialOpQueue()
            queue.start()

            async def scene_hash() -> str:
                return "H1"

            dispatcher = CoreDispatcher(
                transport=transport,
                queue=queue,
                policy=PolicyEngine(),
                now=lambda: 1000.0,
                registry=ProviderRegistry(),
                trust=TrustStore(),
                provider_content_hash=lambda _p: "h",
                commit_tokens=self.tokens,
                scene_hash=scene_hash,
            )
            gate = LeaseGate(self.lease_path, now=lambda: T0, alive=alive)
            gate.bind(principal, ME)
            router = HubRouter(dispatcher, ProviderRegistry(), lease=gate)
            server = build_gated_server(router, principal=principal, client_id=principal)
            try:
                async with connect(server) as client:
                    yield client
            finally:
                await queue.aclose()

        monkeypatch.setattr(call_cli, "hub_session", hub_session)
        return self

    def _recorder(self, op: str) -> Any:
        async def handler(_args: dict[str, Any]) -> VamResponse:
            self.vam_calls.append(op)
            return VamResponse(ok=True, content={"ok": True, "value": 0.5})

        return handler

    def other_session_holds_the_lease(self) -> None:
        assert acquire(self.lease_path, OTHER, now=lambda: T0, alive=alive).granted


def _stream(monkeypatch: pytest.MonkeyPatch, *requests: dict[str, Any]) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(json.dumps(r) + "\n" for r in requests)))


def test_a_write_while_another_session_holds_vam_gets_lease_held_RETRIABLE(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = Hub(tmp_path).install(monkeypatch)
    hub.other_session_holds_the_lease()
    assert run_cli(["call", "vam_core_set_param", json.dumps(SET_ARGS)], env={}) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["category"] == "lease_held"
    assert error["retriable"] is True
    assert "Peer: live checks" in error["message"]
    assert hub.vam_calls == []  # refused before VaM


def test_a_free_lease_is_taken_and_the_write_reaches_vam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = Hub(tmp_path).install(monkeypatch)
    assert run_cli(["call", "vam_core_set_param", json.dumps(SET_ARGS)], env={}) == 0
    assert hub.vam_calls == ["set_param"]
    holder = json.loads(hub.lease_path.read_text(encoding="utf-8"))["holder"]
    assert holder["session"] == ME.session


def test_a_preview_and_its_commit_run_in_one_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hub = Hub(tmp_path).install(monkeypatch)
    # The script reads the token from the preview's reply, so the commit line is written after.
    lines: list[str] = []

    class Script:
        def readline(self) -> str:
            if not lines:
                lines.append("preview")
                return (
                    json.dumps({"tool": "vam_core_load_scene", "arguments": {"path": "A.json"}})
                    + "\n"
                )
            if len(lines) == 1:
                lines.append("commit")
                preview = json.loads(capsys.readouterr().out.splitlines()[-1])
                token = preview["result"]["commit_token"]
                return (
                    json.dumps(
                        {
                            "tool": "vam_core_load_scene_commit",
                            "arguments": {"path": "A.json", "commit_token": token},
                        }
                    )
                    + "\n"
                )
            return ""

    monkeypatch.setattr("sys.stdin", Script())
    assert run_cli(["call", "--stream"], env={}) == 0
    commit = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert commit["tool"] == "vam_core_load_scene_commit" and commit["ok"] is True, commit
    assert hub.vam_calls == ["load_scene"]
    assert hub.opened == 1


def test_why_a_one_shot_commit_is_refused_a_token_is_bound_to_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Spec ruling 3's premise, pinned: a preview on one connection, its commit on another (two
    # streams = two connections, as two one-shot calls would be) is refused by the HUB.
    hub = Hub(tmp_path).install(monkeypatch)
    _stream(monkeypatch, {"tool": "vam_core_load_scene", "arguments": {"path": "A.json"}})
    assert run_cli(["call", "--stream"], env={}) == 0
    token = json.loads(capsys.readouterr().out)["result"]["commit_token"]
    _stream(
        monkeypatch,
        {
            "tool": "vam_core_load_scene_commit",
            "arguments": {"path": "A.json", "commit_token": token},
        },
    )
    assert run_cli(["call", "--stream"], env={}) == 1
    reply = json.loads(capsys.readouterr().out)
    assert reply["ok"] is False and reply["error"]["category"] == "permission_denied", reply
    assert hub.vam_calls == []
    assert hub.opened == 2
