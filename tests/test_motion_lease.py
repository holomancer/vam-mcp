# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A motion driver must not outlive its session's LEASE.

The driver runs in the bridge, off the serial lane, for up to 120 s. If the session that started it
releases the lease (`vam_lease release`) or its last proxy leaves, another session can take VaM and
start posing the same body -- while the driver keeps writing it, and then restores its start pose
on top. So the hub stops the driver the moment the starting session's lease goes, with reason
`lease-released`, which the bridge never restores (another session may own the body now).

Through the real router, dispatcher and lease gate on a real file; only VaM is a mock.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.lease import Requester
from vam_mcp.lease_gate import LeaseGate
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

T0 = datetime(2026, 11, 12, 21, 0, 0, tzinfo=UTC)
A = Requester("claude:201", 201, label="starter")
B = Requester("claude:202", 202, label="another session")
START = {
    "mode": "start",
    "atom": "Person",
    "controller": "control",
    "axis": {"x": 0, "y": 0, "z": 1},
    "profile": {"kind": "sine", "amplitude": 0.02, "hz": 1},
    "seconds": 30,
}


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.motion: list[dict[str, Any]] = []
        self.transport = MockVamTransport()

        async def motion(args: dict[str, Any]) -> VamResponse:
            self.motion.append(dict(args))
            return VamResponse(ok=True, content={"started": True})

        self.transport.on_call("motion", motion)
        self.queue = SerialOpQueue()
        self.queue.start()
        disp = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=ProviderRegistry(),
        )
        self.gate = LeaseGate(
            tmp_path / "claude_coord" / "vam_lease.json",
            now=lambda: T0,
            alive=lambda pid: pid in (201, 202),
        )
        self.gate.bind("pA", A)
        self.gate.bind("pB", B)
        self.router = HubRouter(disp, ProviderRegistry(), lease=self.gate)

    async def call(self, principal: str, name: str, args: dict[str, Any]) -> Any:
        return await self.router.route(principal, principal, name, args)

    def stops(self) -> list[dict[str, Any]]:
        return [m for m in self.motion if m.get("mode") == "stop"]


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_releasing_the_lease_stops_the_drivers_run_without_restore(rig: Rig) -> None:
    await rig.call("pA", "vam_core_motion", START)
    assert rig.stops() == []
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_a_gate_attached_AFTER_the_router_is_built_still_stops_it(rig: Rig) -> None:
    # Production attaches the lease late (runtime.attach_coordination does `hub.router.lease =
    # gate`), so a hook wired only at construction would never exist in the real hub. The rig passes
    # the gate to the constructor, so the router is rebuilt here the production way.
    rig.router = HubRouter(rig.router.dispatcher, ProviderRegistry())
    rig.router.lease = rig.gate
    await rig.call("pA", "vam_core_motion", START)
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_a_driver_started_through_vam_invoke_is_stopped_too(rig: Rig) -> None:
    # A client whose tool list lacks vam_core_motion starts it through vam_invoke: the starting
    # session must be recorded on that path too.
    await rig.call("pA", "vam_invoke", {"name": "vam_core_motion", "arguments": START})
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_the_starting_sessions_last_proxy_leaving_stops_it(rig: Rig) -> None:
    await rig.call("pA", "vam_core_motion", START)
    rig.gate.unbind("pA")
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_another_session_releasing_does_not_stop_it(rig: Rig) -> None:
    await rig.call("pA", "vam_core_motion", START)
    rig.gate.unbind("pB")
    await rig.call("pB", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == []


async def test_the_hook_ignores_a_release_of_another_session(rig: Rig) -> None:
    # While A's driver runs A holds the lease, so B cannot actually release one through the gate;
    # the session match is defence in depth, pinned by firing the hook as the gate would for B.
    await rig.call("pA", "vam_core_motion", START)
    assert rig.gate.on_release is not None
    rig.gate.on_release(B.session)
    await _settle()
    assert rig.stops() == []
    rig.gate.on_release(A.session)
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_a_release_in_a_WORKER_THREAD_hands_the_whole_hook_to_the_loop(rig: Rig) -> None:
    # Lease file work runs in worker threads (a read can wait out a replace window), so the gate's
    # release hook fires there. The driver owners are loop state that other calls change meanwhile,
    # so the hook must not read-then-clear them off the loop: it runs ON the loop.
    import threading

    await rig.call("pA", "vam_core_motion", START)
    assert rig.gate.on_release is not None
    hook = rig.gate.on_release
    worker = threading.Thread(target=hook, args=(A.session,))
    worker.start()
    worker.join()
    assert rig.router._motion_owner == A.session  # untouched until the loop runs the hook
    await _settle()
    assert rig.router._motion_owner is None
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_a_principal_with_NO_binding_starts_no_driver(rig: Rig) -> None:
    # There is no stand-in identity: a principal with no session bound to it can take no lease, so
    # its start never reaches VaM.
    from vam_mcp.router import HubToolError

    with pytest.raises(HubToolError, match="no session identity"):
        await rig.call("pOld", "vam_core_motion", START)
    assert rig.motion == []


async def test_no_stop_is_sent_when_no_driver_was_started(rig: Rig) -> None:
    await rig.call("pA", "vam_lease", {"mode": "acquire"})
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.motion == []


async def test_after_the_driver_is_stopped_explicitly_a_release_sends_nothing_more(
    rig: Rig,
) -> None:
    await rig.call("pA", "vam_core_motion", START)
    await rig.call("pA", "vam_core_motion", {"mode": "stop"})
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop"}]


async def test_a_release_while_the_stopped_run_is_still_EASING_BACK_ends_that_too(
    rig: Rig,
) -> None:
    # A stop answers while the bridge is still moving the target back to its start.
    async def motion(args: dict[str, Any]) -> VamResponse:
        rig.motion.append(dict(args))
        return VamResponse(ok=True, content={"running": "false", "restoring": "true"})

    rig.transport.on_call("motion", motion)
    await rig.call("pA", "vam_core_motion", START)
    await rig.call("pA", "vam_core_motion", {"mode": "stop"})
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops()[1:] == [{"mode": "stop", "reason": "lease-released"}]


# --- another session must be able to SEE and STOP a run ------------------------------------------


async def test_another_session_can_read_STATUS_while_the_lease_is_held(rig: Rig) -> None:
    # The tool is MUTATE-class, but `status` changes nothing: B may see what is moving the body
    # while A holds the lease.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pB", "vam_core_motion", {"mode": "status"})
    assert rig.motion[-1]["mode"] == "status"


async def test_another_session_can_STOP_a_run_while_the_lease_is_held(rig: Rig) -> None:
    # Stopping motion is a SAFETY action, so the lease does not gate it: a session that can see a
    # body being driven must be able to stop it, whoever started it.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pB", "vam_core_motion", {"mode": "stop"})
    assert rig.stops()


async def test_another_session_cannot_START_one(rig: Rig) -> None:
    from vam_mcp.router import HubToolError

    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    with pytest.raises(HubToolError) as ei:
        await rig.call("pB", "vam_core_motion", START)
    assert ei.value.category == "lease_held"


async def test_vam_invoke_classifies_by_its_TARGETS_action(rig: Rig) -> None:
    # The target is classified with its OWN arguments. Without them, a per-mode read through invoke
    # (motion status, storable_json get) would count as a write and need the lease.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pB", "vam_invoke", {"name": "vam_core_motion", "arguments": {"mode": "status"}})
    assert rig.motion[-1]["mode"] == "status"


async def test_a_stop_from_ANOTHER_session_never_restores(rig: Rig) -> None:
    # A stop RESTORES the start state by default -- a positional write. Exempting stop from the
    # lease must not let session B move a body in A's (or a later holder's) scene. So a stop from
    # anyone but the run's starter is forwarded with the bridge's no-restore reason.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pA", "vam_core_motion", START)
    out = await rig.call("pB", "vam_core_motion", {"mode": "stop"})
    assert rig.stops()[-1].get("reason") == "lease-released"
    # The reply says the start pose was NOT put back, and why.
    assert out["restored"] is False and "starting" in out["restoreNote"]


async def test_the_starters_own_stop_restores(rig: Rig) -> None:
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pA", "vam_core_motion", START)
    await rig.call("pA", "vam_core_motion", {"mode": "stop"})
    assert "reason" not in rig.stops()[-1]


async def test_a_stop_with_nothing_running_does_not_claim_a_pose_was_left(rig: Rig) -> None:
    # With no run going, "stopped where it was" would be false.
    async def idle(args: dict[str, Any]) -> VamResponse:
        rig.motion.append(dict(args))
        return VamResponse(ok=True, content={"running": "false", "noDriver": "true"})

    rig.transport.on_call("motion", idle)
    out = await rig.call("pB", "vam_core_motion", {"mode": "stop"})
    assert "restored" not in out and "no motion" in out["restoreNote"]


async def test_a_malformed_call_through_vam_invoke_is_refused_not_queued(rig: Rig) -> None:
    # The arguments are checked before the lease. Classified first, a selector under another name
    # ("action" for `mode`) would read as "no mode", which is a write, and the caller would get
    # lease_held (and be QUEUED) instead of being told what is wrong. Nobody is queued for a call
    # that will be refused.
    from vam_mcp.router import HubToolError

    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    for target, inner in (
        ("vam_core_motion", {"action": "stop"}),
        ("vam_core_storable_json", {"action": "get", "atom": "P", "storable": "s"}),
        ("vam_core_load_scene", {"scene": "Saves/scene/x.json"}),
    ):
        with pytest.raises(HubToolError) as ei:
            await rig.call("pB", "vam_invoke", {"name": target, "arguments": inner})
        assert ei.value.category == "bad_request", (target, str(ei.value))
        assert str(ei.value).startswith(f"{target}: "), str(ei.value)
    status = await rig.call("pA", "vam_lease", {"mode": "status"})
    assert not status.get("queue"), status


async def test_a_malformed_call_through_vam_invoke_never_takes_a_free_lease(rig: Rig) -> None:
    from vam_mcp.router import HubToolError

    with pytest.raises(HubToolError) as ei:
        await rig.call(
            "pB", "vam_invoke", {"name": "vam_core_markers", "arguments": {"action": "clear"}}
        )
    assert ei.value.category == "bad_request"
    assert str(ei.value).startswith("vam_core_markers: "), str(ei.value)
    status = await rig.call("pA", "vam_lease", {"mode": "status"})
    assert not status.get("holder") and not status.get("held"), status
