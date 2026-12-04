# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-14 (b), G-010: `vam_core_motion` -- the frame-rate motion driver's hub surface.

The driver itself (profiles, tick, stops, restore) lives in the bridge and is pinned by the C# tier
(MotionProfileTests, MotionTests); spec in docs/superpowers/specs/ (motion-driver-design).
Here: it is
ONE tool (D-039) that MUTATES under the lease, its write target is exactly what set_transform /
set_param would declare -- so an operator's deny cannot be bypassed through the driver -- and a call
reaches the wire unchanged.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.core_tools import (
    CORE_TOOLS,
    CoreDispatcher,
    CoreToolError,
    _write_target,
    core_tool_definitions,
)
from vam_mcp.errors import D011Category, OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NAME = "vam_core_motion"


def test_it_is_one_mutating_tool_over_the_motion_wire_op() -> None:
    spec = CORE_TOOLS[NAME]
    assert spec.wire_tool == "motion"
    assert spec.op_class is OpClass.MUTATE
    assert spec.declared is PermissionClass.MUTATE
    assert spec.writes is True
    assert spec.required == ("mode",)
    assert [n for n in CORE_TOOLS if "motion" in n] == [NAME]


def test_a_controller_drive_targets_the_controller_transform_like_set_transform() -> None:
    args = {
        "mode": "start",
        "atom": "P",
        "controller": "hipControl",
        "axis": {"x": 0, "y": 0, "z": 1},
    }
    t = _write_target(CORE_TOOLS[NAME], args)
    same = _write_target(
        CORE_TOOLS["vam_core_set_transform"], {"atom": "P", "controller": "hipControl"}
    )
    assert t == same
    assert t is not None and (t.storable, t.param) == ("hipControl", "transform")


def test_a_param_drive_targets_the_param_like_set_param() -> None:
    args = {"mode": "start", "atom": "P", "storable": "Timeline", "param": "Scrubber"}
    t = _write_target(CORE_TOOLS[NAME], args)
    assert t == _write_target(
        CORE_TOOLS["vam_core_set_param"],
        {"atom": "P", "storable": "Timeline", "param": "Scrubber", "value": 1.0},
    )


def test_status_and_stop_target_the_driver_itself() -> None:
    for action in ("status", "stop"):
        t = _write_target(CORE_TOOLS[NAME], {"mode": action})
        assert t is not None and (t.storable, t.param) == ("motion", None)


def test_the_schema_offers_the_spec_arguments() -> None:
    d = next(t for t in core_tool_definitions() if t.name == NAME)
    props = d.input_schema["properties"]
    assert set(props) == {
        "mode",
        "atom",
        "controller",
        "axis",
        "space",
        "storable",
        "param",
        "profile",
        "seconds",
        "restore",
        "engagement",
    }
    assert props["mode"]["enum"] == ["start", "status", "stop"]
    assert props["space"]["enum"] == ["world", "local"]
    assert props["profile"]["properties"]["kind"]["enum"] == ["keyframes", "sine", "riding"]
    assert props["seconds"]["maximum"] == 120
    assert set(CORE_TOOLS[NAME].optional) == set(props) - {"mode"}
    for word in ("physics tick", "grab", "120"):
        assert word in d.description


async def _dispatch(args: dict[str, Any]) -> list[dict[str, Any]]:
    t = MockVamTransport()
    seen: list[dict[str, Any]] = []

    async def handler(a: dict[str, Any]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={"started": True})

    t.on_call("motion", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", NAME, args)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    return seen


async def test_a_start_reaches_the_wire_unchanged() -> None:
    args = {
        "mode": "start",
        "atom": "P",
        "controller": "hipControl",
        "axis": {"x": 0, "y": 0, "z": 1},
        "profile": {"kind": "sine", "amplitude": 0.02, "hz": 1},
        "seconds": 10,
        "engagement": {"male": "P", "receiver": "F"},
    }
    assert await _dispatch(args) == [args]


async def test_a_non_finite_run_length_is_refused_at_the_hub() -> None:
    with pytest.raises(CoreToolError, match="seconds"):
        await _dispatch({"mode": "status", "seconds": float("nan")})


async def test_a_volume_drive_is_routed_to_the_audio_tool_like_set_param() -> None:
    # Found by test_audio_reachability on the first gate run: a param drive names a FREE target, so
    # a volume ramp through the driver meets the same routing as set_param (D-048: output state only
    # through vam_core_audio_output), and nothing reaches the wire.
    t = MockVamTransport()
    seen: list[dict[str, Any]] = []

    async def handler(a: dict[str, Any]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={})

    t.on_call("motion", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch(
            "p",
            "c",
            NAME,
            {
                "mode": "start",
                "atom": "Person",
                "storable": "HeadAudioSource",
                "param": "volume",
                "profile": {"kind": "sine", "amplitude": 0.5, "hz": 1},
                "seconds": 5,
            },
        )
    finally:
        await queue.aclose()
    assert not res.ok
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert "vam_core_audio_output" in (res.error or "")
    assert seen == []
