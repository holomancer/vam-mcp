# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P6-09: the hub ENFORCES the VaM lease (docs/lease/SPEC.md) on the calls that need it.

Through the real router and dispatcher, against a real lease file -- the only doubles are the VaM
transport (a scripted mock) and the injected clock/liveness the lease rules are defined against.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.cli import run_cli
from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.lease import Requester, acquire, read_doc
from vam_mcp.lease_gate import LeaseGate, lease_gate_for
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore

T0 = datetime(2026, 10, 8, 21, 0, 0, tzinfo=UTC)
ME = Requester("claude:101", 101, label="this session")
OTHER = Requester("claude:102", 102, label="the other session")
SET_ARGS = {"atom": "Person", "storable": "geometry", "param": "morph", "value": 0.5}
GET_ARGS = {"atom": "Person", "storable": "geometry", "param": "morph"}


def alive(pid: int) -> bool:
    return pid in (101, 102, 103)


class Rig:
    """A real router over a mock VaM, with a lease gate on a real file."""

    def __init__(self, tmp_path: Path, *, available: bool = True) -> None:
        self.path = tmp_path / "claude_coord" / "vam_lease.json"
        self.transport = MockVamTransport()
        self.calls: list[str] = []
        for tool in ("get_param", "set_param", "freeze"):
            self._count(tool)
        self.queue = SerialOpQueue()
        self.queue.start()

        async def scene_hash() -> str:
            return "H1"

        disp = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=ProviderRegistry(),
            trust=TrustStore(),
            provider_content_hash=lambda _p: "h",
            commit_tokens=CommitTokenStore(),
            scene_hash=scene_hash,
        )
        self.gate = LeaseGate(
            self.path if available else None,
            unavailable_reason="no VaM root configured",
            now=lambda: T0,
            alive=alive,
        )
        self.gate.bind("session-1", ME)
        self.router = HubRouter(disp, ProviderRegistry(), lease=self.gate)

    def _count(self, tool: str) -> None:
        async def handler(args: dict[str, Any]) -> VamResponse:
            self.calls.append(tool)
            return VamResponse(ok=True, content={"value": 0.5, "ok": True})

        self.transport.on_call(tool, handler)

    def other_holds(self) -> None:
        assert acquire(self.path, OTHER, now=lambda: T0, alive=alive).granted

    async def call(self, name: str, args: dict[str, Any], principal: str = "session-1") -> Any:
        return await self.router.route(principal, principal, name, args)


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


class TestMutatingCallsNeedTheLease:
    async def test_a_mutating_call_TAKES_a_free_lease_and_goes_through(self, rig: Rig) -> None:
        await rig.call("vam_core_set_param", SET_ARGS)
        assert rig.calls == ["set_param"]
        assert read_doc(rig.path)["holder"]["session"] == "claude:101"

    async def test_while_another_session_holds_it_the_call_is_REFUSED_before_VaM(
        self, rig: Rig
    ) -> None:
        rig.other_holds()
        with pytest.raises(HubToolError) as ei:
            await rig.call("vam_core_set_param", SET_ARGS)
        assert ei.value.category == "lease_held"
        assert rig.calls == []  # never reached VaM
        evidence = ei.value.details
        assert evidence["holder"] == "the other session"
        assert evidence["position"] == 1
        assert evidence["retriable"] is True

    @pytest.mark.parametrize(
        ("name", "args"),
        [
            ("vam_core_ui_panel", {"mode": "open", "scope": "session"}),
            ("vam_core_ui_panel", {"mode": "close", "scope": "session"}),
            ("vam_core_save", {"mode": "scene", "path": "Saves/scene/x.json"}),
            ("vam_core_save", {"mode": "look", "atom": "Person", "name": "x"}),
            ("vam_core_checkpoint", {}),
        ],
    )
    async def test_a_STATE_CHANGING_read_class_tool_still_needs_the_lease(
        self, rig: Rig, name: str, args: dict[str, Any]
    ) -> None:
        # Audit 2026-11-12, P0-5 (02 Important): these are READ for PERMISSION (no arm needed),
        # but they change what is on screen or write files. Classed READ, they skipped the lease,
        # so they could act on a VaM another session holds.
        rig.other_holds()
        with pytest.raises(HubToolError) as ei:
            await rig.call(name, args)
        assert ei.value.category == "lease_held"
        assert rig.calls == []

    async def test_an_UNKNOWN_tool_counts_as_mutating(self, rig: Rig) -> None:
        # A tool this router cannot classify: registered, so it has a trust denial to give, but
        # not approved, so not published. (A name nothing registers is refused before the lease:
        # tests/test_unpublished_names.py.)
        tool = ToolDeclaration("do_thing", "t", "d", {"type": "object"}, PermissionClass.MUTATE)
        rig.router.registry.register("acme", ProviderKind.PLUGIN, [tool])
        rig.other_holds()
        with pytest.raises(HubToolError) as ei:
            await rig.call("vam_plugin_acme_do_thing", {})
        assert ei.value.category == "lease_held"

    async def test_FREEZE_takes_the_lease_like_any_write(self, rig: Rig) -> None:
        # D-051 (owner, 2026-11-17): freeze is a creator's tool -- stop physics while making
        # changes -- not a safety stop. It changes VaM's state, so another session's lease
        # refuses it, as it does every write.
        rig.other_holds()
        with pytest.raises(HubToolError) as ei:
            await rig.call("vam_core_set_mode", {"mode": "freeze"})
        assert ei.value.category == "lease_held"
        assert rig.calls == []


class TestWhatNeverNeedsIt:
    async def test_a_READ_goes_through_while_another_holds_it_and_does_not_queue(
        self, rig: Rig
    ) -> None:
        rig.other_holds()
        await rig.call("vam_core_get_param", GET_ARGS)
        assert rig.calls == ["get_param"]
        assert read_doc(rig.path)["queue"] == []

    async def test_vam_invoke_takes_its_TARGETS_class(self, rig: Rig) -> None:
        rig.other_holds()
        await rig.call("vam_invoke", {"name": "vam_core_get_param", "arguments": GET_ARGS})
        with pytest.raises(HubToolError) as ei:
            await rig.call("vam_invoke", {"name": "vam_core_set_param", "arguments": SET_ARGS})
        assert ei.value.category == "lease_held"
        assert rig.calls == ["get_param"]


class TestHeartbeat:
    async def test_a_READ_by_the_HOLDER_refreshes_its_heartbeat(self, tmp_path: Path) -> None:
        r = Rig(tmp_path)
        try:
            await r.call("vam_core_set_param", SET_ARGS)
            later = datetime(2026, 10, 8, 21, 5, 0, tzinfo=UTC)
            r.gate.now = lambda: later
            await r.call("vam_core_get_param", GET_ARGS)
            assert read_doc(r.path)["holder"]["heartbeat_utc"] == "2026-10-08T21:05:00Z"
        finally:
            await r.queue.aclose()


class TestTheLeaseTool:
    async def test_status_acquire_release(self, rig: Rig) -> None:
        got = await rig.call("vam_lease", {"mode": "acquire", "label": "pose batch"})
        assert got["granted"] is True
        assert read_doc(rig.path)["holder"]["label"] == "pose batch"
        status = await rig.call("vam_lease", {"mode": "status"})
        assert status["holder"]["session"] == "claude:101"
        assert status["you"] == "claude:101"
        released = await rig.call("vam_lease", {"mode": "release"})
        assert released["released"] is True
        assert read_doc(rig.path)["holder"] is None

    async def test_acquire_while_held_QUEUES_and_says_where(self, rig: Rig) -> None:
        rig.other_holds()
        got = await rig.call("vam_lease", {"mode": "acquire"})
        assert got["granted"] is False
        assert got["position"] == 1
        assert "the other session" in got["advice"]

    async def test_an_agent_can_NEVER_claim_the_human_lease(self, rig: Rig) -> None:
        # The human lease is the user's, through vam_lease_human (which their client asks about),
        # never an action of the agent's own vam_lease.
        with pytest.raises(HubToolError):
            await rig.call("vam_lease", {"mode": "human"})
        assert read_doc(rig.path)["holder"] is None

    @pytest.mark.parametrize("action", ["human", "grant", ""])
    def test_the_GATE_itself_refuses_an_unknown_action(self, rig: Rig, action: str) -> None:
        # Sweep lease-gate (2026-11-15): the published schema refuses "human" on the route, so the
        # gate's own refusal -- the layer that holds if the schema ever loosens -- went untested.
        with pytest.raises(ValueError):
            rig.gate.tool("session-1", {"mode": action})
        assert read_doc(rig.path)["holder"] is None


class TestHealth:
    async def test_vam_health_reports_the_lease(self, rig: Rig) -> None:
        rig.other_holds()
        health = await rig.call("vam_health", {})
        assert health["lease"]["holder"]["label"] == "the other session"

    async def test_with_NO_lease_file_location_nothing_is_gated_and_health_SAYS_so(
        self, tmp_path: Path
    ) -> None:
        r = Rig(tmp_path, available=False)
        try:
            await r.call("vam_core_set_param", SET_ARGS)
            assert r.calls == ["set_param"]
            health = await r.call("vam_health", {})
            assert health["lease"]["available"] is False
            assert "no VaM root configured" in health["lease"]["reason"]
        finally:
            await r.queue.aclose()


class TestDisconnect:
    async def test_the_LAST_proxy_of_a_session_leaving_releases_its_lease(self, rig: Rig) -> None:
        rig.gate.bind("session-2", ME)  # the same Claude session, attached twice
        await rig.call("vam_core_set_param", SET_ARGS)
        rig.gate.unbind("session-1")
        assert read_doc(rig.path)["holder"] is not None  # session-2 still carries claude:101
        rig.gate.unbind("session-2")
        assert read_doc(rig.path)["holder"] is None

    async def test_a_HUB_SHUTDOWN_detach_KEEPS_the_lease_for_the_reattach(self, rig: Rig) -> None:
        # G-022 (2026-11-13, twice): `vam-mcp hub stop` detached every proxy, and each detach
        # released its session's lease as if the session had ended -- mid-deploy, with a peer
        # queued. The Claude session is still alive; its proxy reattaches to the new hub as the
        # same session, so the lease (bound to the session's pid + heartbeat) must survive.
        await rig.call("vam_core_set_param", SET_ARGS)
        rig.gate.hub_closing()
        rig.gate.unbind("session-1")
        holder = read_doc(rig.path)["holder"]
        assert holder is not None and holder["session"] == ME.session


def test_the_lease_file_is_the_SPEC_format(tmp_path: Path) -> None:
    # The hub writes the same file vamctl reads: spot-check the shape it leaves behind.
    path = tmp_path / "vam_lease.json"
    gate = LeaseGate(path, now=lambda: T0, alive=alive)
    gate.bind("p", ME)
    gate.require("p")
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["version"] == 1
    assert doc["holder"]["via"] == "vam-mcp"
    assert doc["last_generation"] == {"claude:101": 1}


def test_a_LABELLED_acquire_keeps_the_sessions_conversation(tmp_path: Path) -> None:
    # G-019: the acquire rebinds the requester with its label; the conversation id the proxy sent
    # must survive that, or vam_process could no longer recognise the session after a swap.
    gate = LeaseGate(tmp_path / "vam_lease.json", now=lambda: T0, alive=alive)
    gate.bind("p", Requester(ME.session, ME.pid, conversation="conv-1"))
    gate.tool("p", {"mode": "acquire", "label": "deploy"})
    found = gate.requester_of("p")
    assert found is not None and found.conversation == "conv-1" and found.label == "deploy"
    assert gate.requester_of("nobody") is None


class TestWhereTheHubLooksForTheFile:
    def test_an_explicit_VAM_MCP_LEASE_FILE_wins(self, tmp_path: Path) -> None:
        target = tmp_path / "elsewhere.json"
        gate = lease_gate_for({"VAM_MCP_LEASE_FILE": str(target)}, WriteScope(vam_root=tmp_path))
        assert gate.path == target

    def test_otherwise_it_is_beside_the_SAME_install_the_write_scope_resolved(
        self, tmp_path: Path
    ) -> None:
        # One root for writes, provisioning and the lease -- three answers from one detector.
        gate = lease_gate_for({}, WriteScope(vam_root=tmp_path))
        assert gate.path == tmp_path / "claude_coord" / "vam_lease.json"

    def test_with_no_root_the_gate_is_UNAVAILABLE_and_says_why(self) -> None:
        status = lease_gate_for({}, None).status()
        assert status["available"] is False
        assert "VaM root" in status["reason"]


class TestTheHumanLeaseCommand:
    def test_human_on_and_off_from_the_CLI(self, tmp_path: Path, capsys: Any) -> None:
        env = {"VAM_MCP_LEASE_FILE": str(tmp_path / "lease.json")}
        assert run_cli(["lease", "human", "on"], env) == 0
        assert read_doc(tmp_path / "lease.json")["holder"]["kind"] == "human"
        assert run_cli(["lease", "status"], env) == 0
        assert "human" in capsys.readouterr().out
        assert run_cli(["lease", "human", "off"], env) == 0
        assert read_doc(tmp_path / "lease.json")["holder"] is None


class TestAcquireCanWait:
    async def test_a_WAITING_acquire_is_granted_when_the_holder_releases(self, rig: Rig) -> None:
        import asyncio

        from vam_mcp.lease import release

        rig.other_holds()

        async def other_finishes() -> None:
            await asyncio.sleep(0.3)
            release(rig.path, OTHER.session)

        releaser = asyncio.create_task(other_finishes())
        got = await rig.call("vam_lease", {"mode": "acquire", "wait_s": 5})
        await releaser
        assert got["granted"] is True

    async def test_a_waiting_acquire_TIMES_OUT_with_its_queue_position(self, rig: Rig) -> None:
        import time

        rig.other_holds()
        started = time.monotonic()
        got = await rig.call("vam_lease", {"mode": "acquire", "wait_s": 0.4})
        assert got["granted"] is False
        assert got["position"] == 1
        # It really waited (the lower bound is a floor a slow runner only raises), and it really
        # stopped: the ceiling is the 120 s cap it would run to, so 20 s is no race (G-054).
        assert 0.3 <= time.monotonic() - started < 20.0

    async def test_one_call_never_waits_past_the_CAP_however_long_it_asks(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Without the cap an agent's wait_s holds an MCP request open for as long as it likes. It
        # can always ask again, and keeps its queue position when it does.
        import time

        from vam_mcp import router as router_module

        monkeypatch.setattr(router_module, "LEASE_MAX_WAIT_S", 0.3)
        rig.other_holds()
        started = time.monotonic()
        got = await rig.call("vam_lease", {"mode": "acquire", "wait_s": 60})
        assert got["granted"] is False and got["position"] == 1
        # 60 s was asked for; stopping at the 0.3 s cap leaves 20 s of room (G-054)
        assert time.monotonic() - started < 20.0


class TestStatusNamesTheSession:
    # Pre-release cleanup A (D4): there is no stand-in identity any more. A bound session is named;
    # a principal with no binding is named as none, never as a made-up "hub:<principal>".
    async def test_a_session_WITH_its_identity_is_named(self, rig: Rig) -> None:
        status = await rig.call("vam_lease", {"mode": "status"})
        assert status["you"] == "claude:101"
        assert "identity_warning" not in status

    async def test_a_principal_with_NO_binding_is_named_as_none(self, rig: Rig) -> None:
        status = await rig.call("vam_lease", {"mode": "status"}, principal="session-9")
        assert status["you"] is None
        assert "identity_warning" not in status


class TestSessionOf:
    def test_a_bound_principal_names_its_claude_session(self, rig: Rig) -> None:
        assert rig.gate.session_of("session-1") == "claude:101"

    def test_an_unbound_principal_has_none(self, rig: Rig) -> None:
        assert rig.gate.session_of("session-9") is None
