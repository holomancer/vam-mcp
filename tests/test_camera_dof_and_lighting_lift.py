# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub's camera depth-of-field rules (refused in VR like fov, restored on reset), the head
refusal's wording, and the lighting lift of a framed look save (put back when cancelled, failed
or changed by the user)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.test_camera_vr_gate import _disp, _rig
from tests.test_save_look_frame import FRAMED, LOOK, _call, _hub
from tests.test_save_look_lighting import _lighting
from vam_mcp.router import HubToolError
from vam_mcp.transport import VamResponse


@pytest.mark.parametrize("vr", ["true", None])
@pytest.mark.parametrize("arg", [{"dof": True}, {"dof": True, "aperture": 0.5}])
async def test_dof_is_refused_in_vr_like_fov(vr: str | None, arg: dict[str, Any]) -> None:
    # The headset renders through another camera; the monitor camera's effect is not seen.
    t, calls = _rig(vr=vr)
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "subject": "Girl", "distance": 2, **arg},
            vr_viewpoint=True,
            tool="vam_core_camera_vr",
        )
        assert not res.ok and res.category == "precondition_failed", res
        assert "depth of field" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


async def test_dof_false_in_vr_asks_for_no_effect_and_is_not_refused() -> None:
    # An explicit dof:false is not a request for depth of field.
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "subject": "Girl", "distance": 2, "dof": False},
            vr_viewpoint=True,
            tool="vam_core_camera_vr",
        )
        assert res.ok, res.error
    finally:
        await queue.aclose()


async def test_a_dof_move_says_whether_the_users_focus_came_back() -> None:
    # The reset reports dofRestored; the move's reply carries it, as fovRestored.
    t, calls = _rig(vr="false")

    async def cam(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        if args.get("mode") == "reset":
            return VamResponse(ok=True, content={"restored": "true", "dofRestored": "true"})
        return VamResponse(ok=True, content={"allVisible": "true"})

    t.on_call("camera", cam)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "subject": "Girl", "dof": True})
        assert res.ok and res.content["dofRestored"] is True
        plain = await disp.camera("p", "c", {"mode": "orbit", "subject": "Girl"})
        assert "dofRestored" not in plain.content
    finally:
        await queue.aclose()


async def test_the_head_refusal_names_what_hides_the_head() -> None:
    # The first blocked row may be a leg's table, not what hides the head.
    rows = [
        {"part": "lFoot", "visible": "false", "blockedByAtom": "Table"},
        {"part": "head", "visible": "false", "blockedByAtom": "Locker"},
        {"part": "headroom", "visible": "true"},
    ]
    hub, _t, _order = _hub(framed={**FRAMED, "keyPoints": rows})
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, "frame": True})
    assert "Locker" in str(err.value) and "Table" not in str(err.value)


async def test_a_lift_whose_sets_all_failed_is_not_reported_applied() -> None:
    hub, t, order = _hub()
    _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})

    async def refuse(args: dict[str, Any]) -> VamResponse:
        order.append(("set_param", dict(args)))
        return VamResponse(ok=False, category="readback_mismatch", error="no effect")

    t.on_call("set_param", refuse)
    content = await _call(hub, {**LOOK, "frame": True})
    assert content["lightingLift"]["applied"] is False


async def test_a_lift_cancelled_while_its_set_is_in_flight_is_still_put_back() -> None:
    # VaM applied the set; the cancel landed before the reply. The old value is put back.
    hub, t, order = _hub()
    state = _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_set(args: dict[str, Any]) -> VamResponse:
        order.append(("set_param", dict(args)))
        state[args["param"]] = float(args["value"])
        if float(args["value"]) == 1.5:
            entered.set()
            await release.wait()
        return VamResponse(ok=True, content=str(state[args["param"]]))

    t.on_call("set_param", slow_set)
    task = asyncio.create_task(_call(hub, {**LOOK, "frame": True}))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if state["masterIntensity"] == 0.8:
            break
        await asyncio.sleep(0.01)
    assert state["masterIntensity"] == 0.8


async def test_a_set_that_applied_but_failed_to_reply_is_still_put_back() -> None:
    # VaM applied the floor, the reply failed (a timeout). The value is ours.
    hub, t, order = _hub()
    state = _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})

    async def applied_but_failed(args: dict[str, Any]) -> VamResponse:
        order.append(("set_param", dict(args)))
        state[args["param"]] = float(args["value"])
        if float(args["value"]) == 1.5:
            return VamResponse(ok=False, category="timeout", error="timed out")
        return VamResponse(ok=True, content=str(state[args["param"]]))

    t.on_call("set_param", applied_but_failed)
    content = await _call(hub, {**LOOK, "frame": True})
    assert state == {"masterIntensity": 0.8, "diffuseIntensity": 0.5}
    lift = content["lightingLift"]
    assert "userChanged" not in lift and lift["restored"] is True


async def test_a_level_the_user_changed_during_settle_is_left_alone() -> None:
    # As with fov and dof, a value the user set since is theirs.
    hub, t, order = _hub()
    state = _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    real_sleep = asyncio.sleep

    async def user_turns_it_up(seconds: float) -> None:
        state["masterIntensity"] = 2.2  # the user moved VaM's slider while we waited
        await real_sleep(0)

    mp = pytest.MonkeyPatch()
    mp.setattr("vam_mcp.core_tools.asyncio.sleep", user_turns_it_up)
    try:
        content = await _call(hub, {**LOOK, "frame": True, "settle": 1})
    finally:
        mp.undo()
    assert state["masterIntensity"] == 2.2
    assert state["diffuseIntensity"] == 0.5
    assert content["lightingLift"]["restored"] is False
    assert content["lightingLift"]["userChanged"] == ["masterIntensity"]
