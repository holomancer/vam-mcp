"""Spec 9b: the hub tells the bridge how many AI sessions are attached, so VaM's setup screen can
say "the hub is running but no AI app is using it". A COUNT only: nothing about who.

Three moments carry it: a session attaching, a session leaving, and VaM (re)connecting -- a VaM that
connects after the sessions did would otherwise never hear the count until the next change.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.test_client import _MemChannel
from vam_mcp import cli, runtime, shared_hub
from vam_mcp.auth import generate_token
from vam_mcp.client import VamClient
from vam_mcp.link import VamLink
from vam_mcp.operator_config import ENV_SELF_PROVISION
from vam_mcp.shared_hub import ENV_STATE_DIR
from vam_mcp.testing import MockVamTransport
from vam_mcp.wire import FrameReader, FrameType, encode_frame, hub_status_frame

WIRE = Path(__file__).resolve().parent / "fixtures" / "wire"


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


class TestTheFrame:
    def test_it_is_a_heartbeat_carrying_ONLY_the_count(self) -> None:
        frame = hub_status_frame(3)

        assert frame.type is FrameType.HEARTBEAT
        assert frame.id is None
        assert frame.payload == {"aiSessions": 3}

    def test_a_negative_count_is_never_sent(self) -> None:
        assert hub_status_frame(-1).payload == {"aiSessions": 0}

    def test_the_wire_fixture_is_exactly_what_the_hub_sends(self) -> None:
        # The C# side decodes THIS file (WireFixtureTests), so a rename on either side fails a test.
        doc = json.loads((WIRE / "hub-status.json").read_text(encoding="utf-8"))
        assert doc["heartbeat"] == encode_frame(hub_status_frame(2)).hex()


class TestTheClientSendsIt:
    async def test_announce_writes_one_hub_status_frame(self) -> None:
        ch = _MemChannel()
        client = VamClient(ch)

        await client.announce_ai_sessions(2)

        frames = FrameReader().feed(b"".join(ch.sent))
        assert len(frames) == 1
        assert frames[0].type is FrameType.HEARTBEAT
        assert frames[0].payload == {"aiSessions": 2}

    async def test_a_CLOSED_client_sends_nothing_and_does_not_raise(self) -> None:
        ch = _MemChannel()
        client = VamClient(ch)
        await client.aclose()

        await client.announce_ai_sessions(1)

        assert ch.sent == []


class TestTheLinkKeepsVaMTold:
    async def test_a_change_reaches_the_attached_VaM(self) -> None:
        link = VamLink()
        inner = MockVamTransport()
        link.attach(inner)
        await _settle()

        link.set_ai_sessions(2)
        await _settle()

        assert inner.announced[-1] == 2

    async def test_a_VaM_that_connects_LATER_is_told_the_current_count(self) -> None:
        link = VamLink()
        link.set_ai_sessions(1)
        inner = MockVamTransport()

        link.attach(inner)
        await _settle()

        assert inner.announced == [1]

    async def test_a_RECONNECT_tells_the_new_VaM_too(self) -> None:
        link = VamLink()
        link.set_ai_sessions(1)
        first, second = MockVamTransport(), MockVamTransport()
        link.attach(first)
        await _settle()
        link.detach()
        link.set_ai_sessions(0)
        link.attach(second)
        await _settle()

        assert first.announced == [1]
        assert second.announced == [0]

    async def test_with_no_VaM_attached_nothing_is_sent_and_nothing_raises(self) -> None:
        link = VamLink()

        link.set_ai_sessions(4)
        await _settle()

        assert link.ai_sessions == 4

    async def test_a_FAILING_send_does_not_escape(self, caplog: pytest.LogCaptureFixture) -> None:
        class Broken(MockVamTransport):
            async def announce_ai_sessions(self, count: int, update: object = None) -> None:
                raise ConnectionResetError("gone")

        caplog.set_level(logging.DEBUG, logger="vam_mcp.link")
        link = VamLink()
        link.attach(Broken())
        link.set_ai_sessions(1)
        await _settle()

        # Caught and noted, rather than left in a task nobody awaits.
        assert "could not tell VaM the AI-session count: gone" in caplog.text
        assert link.ai_sessions == 1

    async def test_a_transport_WITHOUT_the_method_is_simply_not_told(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Old:
            connected = True

        caplog.set_level(logging.DEBUG, logger="vam_mcp.link")
        link = VamLink()
        link.attach(Old())  # type: ignore[arg-type]
        link.set_ai_sessions(1)
        await _settle()

        # Not even attempted: no send was tried, so none failed.
        assert "could not tell VaM" not in caplog.text
        assert link.ai_sessions == 1


class TestTheSharedHubCounts:
    def test_attach_and_detach_report_the_live_count(self) -> None:
        seen: list[int] = []
        sessions = shared_hub._Sessions(linger=60, on_change=seen.append)

        sessions.open()
        sessions.open()
        sessions.close()

        assert seen == [1, 2, 1]

    async def test_the_daemon_wires_the_count_to_the_link(self) -> None:
        link = VamLink()
        inner = MockVamTransport()
        link.attach(inner)
        sessions = shared_hub.sessions_for(link, linger=60)

        sessions.open()
        await _settle()
        sessions.close()
        await _settle()

        assert inner.announced[-2:] == [1, 0]


class TestEdgeCases:
    async def test_two_changes_in_one_tick_leave_VaM_holding_the_LATER_count(self) -> None:
        link = VamLink()
        inner = MockVamTransport()
        link.attach(inner)
        await _settle()

        link.set_ai_sessions(1)
        link.set_ai_sessions(2)
        await _settle()

        assert inner.announced[-1] == 2
        assert 1 not in inner.announced

    async def test_the_single_session_hub_counts_ITS_one_session_while_it_serves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # `vam-mcp hub stdio`: this process IS the one AI session, for as long as stdio is served.
        events: list[object] = []

        def record(self: VamLink, count: int) -> None:
            events.append(count)

        class FakeServer:
            async def run(self, *_: object) -> None:
                events.append("serving")

        @contextlib.asynccontextmanager
        async def fake_stdio() -> AsyncIterator[tuple[None, None]]:
            yield None, None

        monkeypatch.setattr(VamLink, "set_ai_sessions", record)
        monkeypatch.setattr(runtime, "attach_coordination", lambda _hub, _env: None)
        monkeypatch.setattr(runtime, "stdio_server", fake_stdio)
        monkeypatch.setattr(runtime, "build_gated_server", lambda *_a, **_k: FakeServer())
        monkeypatch.setattr(runtime, "initialization_options", lambda _s: None)
        env = {
            runtime.ENV_TOKEN: generate_token(),
            ENV_SELF_PROVISION: "false",
            ENV_STATE_DIR: str(tmp_path),
        }

        await asyncio.wait_for(runtime.run_hub(env=env, port=0), timeout=20)

        assert events == [1, "serving", 0]


class TestHubStatusDoesNotCountAsASession:
    def test_status_PINGS_rather_than_attaching(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # An attach is a session: each `hub status` would look to VaM like an AI app arriving and
        # leaving.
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
        monkeypatch.setattr(shared_hub, "read_state", lambda _p: state)
        monkeypatch.setattr(shared_hub, "ping_hub", lambda _s: "alive")

        def no_attach(_s: object) -> None:
            raise AssertionError("hub status opened a session")

        monkeypatch.setattr(shared_hub, "try_attach", no_attach)

        assert cli.run_cli(["hub", "status"], env={"VAM_MCP_STATE_DIR": str(tmp_path)}) == 0
        assert "shared hub running" in capsys.readouterr().out
