# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Spec 2026-11-20 frame-stats, Task 4: `vam_core_frames` on the hub.

status is a READ; start takes the lease; any session may stop (a safety action); a run ends when
the starting session's lease is released, as the motion driver's does (builder-check ruling).
Through the real router, dispatcher and lease gate on a real file; only VaM is a mock.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.budget import MAX_DESCRIPTION_CHARS
from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher
from vam_mcp.lease import Requester
from vam_mcp.lease_gate import LeaseGate
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

T0 = datetime(2026, 11, 20, 18, 0, 0, tzinfo=UTC)
A = Requester("claude:301", 301, label="perf run")
B = Requester("claude:302", 302, label="another session")


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.frames: list[dict[str, Any]] = []
        self.transport = MockVamTransport()

        async def frames(args: dict[str, Any]) -> VamResponse:
            self.frames.append(dict(args))
            return VamResponse(ok=True, content={"running": args.get("mode") == "start"})

        self.transport.on_call("frames", frames)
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
            alive=lambda pid: pid in (301, 302),
        )
        self.gate.bind("pA", A)
        self.gate.bind("pB", B)
        self.router = HubRouter(disp, ProviderRegistry())
        self.router.lease = self.gate  # attached late, as production does

    async def call(self, principal: str, name: str, args: dict[str, Any]) -> Any:
        return await self.router.route(principal, principal, name, args)

    def stops(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("mode") == "stop"]


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _definition() -> Any:
    return [d for d in hub_tool_definitions() if d.name == "vam_core_frames"][0]


def test_the_record_and_schema() -> None:
    spec = CORE_TOOLS["vam_core_frames"]
    assert spec.wire_tool == "frames"
    assert spec.required == ("mode",)
    assert set(spec.optional) == {"hitchMs", "maxSeconds", "segments", "trace"}
    schema = _definition().input_schema
    props = schema["properties"]
    assert props["mode"]["enum"] == ["start", "status", "stop"]
    assert props["maxSeconds"]["maximum"] == 1200
    assert props["hitchMs"]["exclusiveMinimum"] == 0
    assert set(props["segments"]["required"]) == {"atom", "storable", "startParam", "endAction"}


def test_the_description_fits_and_says_what_it_measures() -> None:
    d = _definition().description
    assert len(d) <= MAX_DESCRIPTION_CHARS
    low = d.lower()
    assert all(w in low for w in ("start", "status", "stop", "segments"))


async def test_status_needs_no_lease(rig: Rig) -> None:
    await rig.call("pB", "vam_lease", {"mode": "acquire", "label": "busy"})
    await rig.call("pA", "vam_core_frames", {"mode": "status"})
    assert rig.frames == [{"mode": "status"}]


async def test_start_takes_the_lease(rig: Rig) -> None:
    await rig.call("pB", "vam_lease", {"mode": "acquire", "label": "busy"})
    with pytest.raises(HubToolError) as ei:
        await rig.call("pA", "vam_core_frames", {"mode": "start"})
    assert ei.value.category == "lease_held"
    assert rig.frames == []


async def test_another_session_may_stop_a_run(rig: Rig) -> None:
    await rig.call("pA", "vam_core_frames", {"mode": "start"})
    await rig.call("pB", "vam_core_frames", {"mode": "stop"})
    assert rig.stops() == [{"mode": "stop"}]


async def test_releasing_the_starters_lease_stops_the_run(rig: Rig) -> None:
    await rig.call("pA", "vam_core_frames", {"mode": "start"})
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]


async def test_a_principal_with_NO_binding_starts_no_run(rig: Rig) -> None:
    # Pre-release cleanup A (D4): no stand-in `hub:<principal>` identity, so no lease, nothing sent.
    from vam_mcp.router import HubToolError

    with pytest.raises(HubToolError, match="no session identity"):
        await rig.call("pOld", "vam_core_frames", {"mode": "start"})
    assert rig.frames == []


async def test_a_release_after_the_run_was_stopped_sends_nothing(rig: Rig) -> None:
    await rig.call("pA", "vam_core_frames", {"mode": "start"})
    await rig.call("pA", "vam_core_frames", {"mode": "stop"})
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop"}]


async def test_motion_and_frames_are_both_stopped_on_release(rig: Rig) -> None:
    motions: list[dict[str, Any]] = []

    async def motion(args: dict[str, Any]) -> VamResponse:
        motions.append(dict(args))
        return VamResponse(ok=True, content={"started": True})

    rig.transport.on_call("motion", motion)
    await rig.call("pA", "vam_core_frames", {"mode": "start"})
    await rig.call(
        "pA",
        "vam_core_motion",
        {
            "mode": "start",
            "atom": "Person",
            "controller": "control",
            "axis": {"x": 0, "y": 0, "z": 1},
            "profile": {"kind": "sine", "amplitude": 0.02, "hz": 1},
            "seconds": 30,
        },
    )
    await rig.call("pA", "vam_lease", {"mode": "release"})
    await _settle()
    assert rig.stops() == [{"mode": "stop", "reason": "lease-released"}]
    assert [m for m in motions if m.get("mode") == "stop"] == [
        {"mode": "stop", "reason": "lease-released"}
    ]
