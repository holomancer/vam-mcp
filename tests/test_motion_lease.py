# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-14 (b) review finding 1: a motion driver must not outlive its session's LEASE.

The driver runs in the bridge, off the serial lane, for up to 120 s. If the session that started it
releases the lease (`vam_lease release`) or its last proxy leaves, another session can take VaM and
start posing the same body -- while the old driver keeps writing it, and then restores its start
pose on top. So the hub stops the driver the moment the starting session's lease goes, with reason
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
    # FOUND LIVE 2026-11-12: production attaches the lease late (runtime.attach_coordination does
    # `hub.router.lease = gate`), so a hook wired only at construction never existed in the real hub
    # and the run went on to 'completed' after the release. This rig used to pass the gate to the
    # constructor -- kinder than reality. Rebuild the router the production way.
    rig.router = HubRouter(rig.router.dispatcher, ProviderRegistry())
    rig.router.lease = rig.gate
    await rig.call("pA", "vam_core_motion", START)
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_a_driver_started_through_vam_invoke_is_stopped_too(rig: Rig) -> None:
    # FOUND LIVE 2026-11-12: started via vam_invoke (the path a stale client uses), the run went on
    # to 'completed' after the release -- vam_invoke reaches core tools through dispatcher.invoke,
    # not the router's _dispatch, so the owner was never recorded.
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
    # G-045: lease file work runs in worker threads (a read can wait out a replace window), so the
    # gate's release hook fires there. The driver owners are loop state that other calls change
    # meanwhile, so the hook must not read-then-clear them off the loop: it runs ON the loop.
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
    # Pre-release cleanup A (D4): no stand-in identity. G-046 (3)'s never-bound proxy used to run
    # as `hub:<principal>`; now such a principal takes no lease, so nothing reaches VaM.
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


# --- deferred minor (P1-14 review): another session must be able to SEE and STOP a run ------------


async def test_another_session_can_read_STATUS_while_the_lease_is_held(rig: Rig) -> None:
    # `status` was MUTATE-class, so with A holding the lease, B could not even see what was moving
    # the body -- a read refused for a lease it does not change anything under.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pB", "vam_core_motion", {"mode": "status"})
    assert rig.motion[-1]["mode"] == "status"


async def test_another_session_can_STOP_a_run_while_the_lease_is_held(rig: Rig) -> None:
    # Stopping motion is a SAFETY action, the one call the lease never gates (D-051): a session
    # that can see a body being driven must be able to stop it, whoever started it.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pB", "vam_core_motion", {"mode": "stop"})
    assert rig.stops()


async def test_another_session_still_cannot_START_one(rig: Rig) -> None:
    from vam_mcp.router import HubToolError

    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    with pytest.raises(HubToolError) as ei:
        await rig.call("pB", "vam_core_motion", START)
    assert ei.value.category == "lease_held"


async def test_vam_invoke_classifies_by_its_TARGETS_action(rig: Rig) -> None:
    # It classified the target with NO arguments, so a per-action read through invoke still needed
    # the lease (and storable_json `get` through invoke did too).
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pB", "vam_invoke", {"name": "vam_core_motion", "arguments": {"mode": "status"}})
    assert rig.motion[-1]["mode"] == "status"


async def test_a_stop_from_ANOTHER_session_never_restores(rig: Rig) -> None:
    # Review of the deferred-minors batch (I1): a stop RESTORES the start state by default -- a
    # positional write. Exempting stop from the lease must not let session B move a body back into
    # A's (or a later holder C's) scene. So a stop from anyone but the run's starter is forwarded
    # with the bridge's no-restore reason; the starter's own stop restores as before.
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pA", "vam_core_motion", START)
    out = await rig.call("pB", "vam_core_motion", {"mode": "stop"})
    assert rig.stops()[-1].get("reason") == "lease-released"
    # Refusal audit phase 6b (S9): the reply says the start pose was NOT put back, and why.
    assert out["restored"] is False and "starting" in out["restoreNote"]


async def test_the_starters_own_stop_still_restores(rig: Rig) -> None:
    await rig.call("pA", "vam_lease", {"mode": "acquire", "label": "riding"})
    await rig.call("pA", "vam_core_motion", START)
    await rig.call("pA", "vam_core_motion", {"mode": "stop"})
    assert "reason" not in rig.stops()[-1]


async def test_a_stop_with_nothing_running_does_not_claim_a_pose_was_left(rig: Rig) -> None:
    # Review of phase 6b, M11: with no run going, "stopped where it was" is false.
    async def idle(args: dict[str, Any]) -> VamResponse:
        rig.motion.append(dict(args))
        return VamResponse(ok=True, content={"running": "false", "noDriver": "true"})

    rig.transport.on_call("motion", idle)
    out = await rig.call("pB", "vam_core_motion", {"mode": "stop"})
    assert "restored" not in out and "no motion" in out["restoreNote"]


async def test_a_malformed_call_through_vam_invoke_is_refused_not_queued(rig: Rig) -> None:
    # Review of the argument rename (I1): the target was classified on its raw arguments, so a
    # selector under another name read as "no mode" -- a write -- and the caller got lease_held
    # (and was QUEUED) instead of being told what was wrong; a safety stop was blocked for the
    # wrong reason. The arguments come first, and nobody is queued for a call that will be refused.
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
