# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-033 F11: a framed look thumbnail lifts the scene lighting for the shot, then puts it back.

vamctl `live-save-look` lifted CoreControl's GlobalLighting (masterIntensity to 1.5, diffuse to
1.1) so a look reads clearly whatever the scene's own lighting -- but it restored outside any
finally, so an aborted run left the scene lifted (lesson L-05). On by default with `frame`
(owner, 2026-11-27); `liftLighting: false` skips it. Spec "Part 2 rulings", F11.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_save_look_frame import LOOK, _call, _hub
from vam_mcp.router import HubToolError
from vam_mcp.transport import VamResponse


def _lighting(t: Any, order: list[Any], levels: dict[str, float] | None) -> dict[str, Any]:
    """Stage GlobalLighting on the mock: `levels` None = the storable does not exist."""
    state: dict[str, Any] = dict(levels or {})

    async def get(args: dict[str, Any]) -> VamResponse:
        order.append(("get_param", dict(args)))
        if levels is None:
            return VamResponse(
                ok=False, category="item_missing", error="no storable GlobalLighting"
            )
        return VamResponse(ok=True, content=str(state[args["param"]]))

    async def put(args: dict[str, Any]) -> VamResponse:
        order.append(("set_param", dict(args)))
        state[args["param"]] = float(args["value"])
        return VamResponse(ok=True, content=str(state[args["param"]]))

    t.on_call("get_param", get)
    t.on_call("set_param", put)
    return state


def _ops(order: list[Any]) -> list[str]:
    return [op for op, _a in order]


async def test_a_dark_scene_is_lifted_for_the_shot_and_put_back_after() -> None:
    hub, t, order = _hub()
    state = _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    content = await _call(hub, {**LOOK, "frame": True})
    sets = [a for op, a in order if op == "set_param"]
    assert [(a["param"], a["value"]) for a in sets] == [
        ("masterIntensity", 1.5),
        ("diffuseIntensity", 1.1),
        ("masterIntensity", 0.8),
        ("diffuseIntensity", 0.5),
    ]
    assert all(a["scope"] == "scene" and a["storable"] == "GlobalLighting" for a in sets)
    # Lifted for the save, restored after it.
    ops = _ops(order)
    assert ops.index("save_look") > ops.index("set_param")
    assert ops.index("save_look") < len(ops) - 1 - ops[::-1].index("set_param")
    assert state == {"masterIntensity": 0.8, "diffuseIntensity": 0.5}
    lift = content["lightingLift"]
    assert lift["applied"] is True and lift["restored"] is True
    assert lift["masterIntensity"] == {"before": 0.8, "used": 1.5}


async def test_a_bright_scene_is_left_alone() -> None:
    hub, t, order = _hub()
    _lighting(t, order, {"masterIntensity": 2.0, "diffuseIntensity": 1.3})
    content = await _call(hub, {**LOOK, "frame": True})
    assert "set_param" not in _ops(order)
    assert content["lightingLift"]["masterIntensity"] == {"before": 2.0, "used": 2.0}


async def test_only_the_lower_one_is_lifted() -> None:
    hub, t, order = _hub()
    _lighting(t, order, {"masterIntensity": 2.0, "diffuseIntensity": 0.4})
    await _call(hub, {**LOOK, "frame": True})
    sets = [(a["param"], a["value"]) for op, a in order if op == "set_param"]
    assert sets == [("diffuseIntensity", 1.1), ("diffuseIntensity", 0.4)]


async def test_the_lighting_is_put_back_when_the_save_fails() -> None:
    hub, t, order = _hub(save_ok=False)
    state = _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert state == {"masterIntensity": 0.8, "diffuseIntensity": 0.5}
    assert order[-1] == ("camera", {"mode": "reset"})


async def test_the_lighting_is_put_back_when_the_call_is_cancelled() -> None:
    import asyncio

    hub, t, order = _hub()
    state = _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_save(args: dict[str, Any]) -> VamResponse:
        order.append(("save_look", dict(args)))
        entered.set()
        await release.wait()
        return VamResponse(ok=True, content={})

    t.on_call("save_look", slow_save)
    task = asyncio.create_task(_call(hub, {**LOOK, "frame": True}))
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    # VaM finishes the save it was given; the restore queues behind it on the serial lane.
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if order[-1] == ("camera", {"mode": "reset"}):
            break
        await asyncio.sleep(0.01)
    assert state == {"masterIntensity": 0.8, "diffuseIntensity": 0.5}


async def test_lift_lighting_false_skips_it() -> None:
    hub, t, order = _hub()
    _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    content = await _call(hub, {**LOOK, "frame": True, "liftLighting": False})
    assert "get_param" not in _ops(order) and "set_param" not in _ops(order)
    assert "lightingLift" not in content


async def test_an_unreadable_lighting_by_default_is_reported_and_the_save_goes_ahead() -> None:
    hub, t, order = _hub()
    _lighting(t, order, None)
    content = await _call(hub, {**LOOK, "frame": True})
    assert "save_look" in _ops(order)
    assert content["lightingLift"]["applied"] is False
    assert "GlobalLighting" in content["lightingLift"]["reason"]


async def test_an_explicit_lift_that_cannot_read_the_lighting_refuses_before_moving() -> None:
    hub, t, order = _hub()
    _lighting(t, order, None)
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, "frame": True, "liftLighting": True})
    assert err.value.category == "precondition_failed"
    assert "camera" not in _ops(order) and "save_look" not in _ops(order)


async def test_a_framing_that_cannot_see_her_head_never_touches_the_lighting() -> None:
    from tests.test_save_look_frame import FRAMED

    blocked = {**FRAMED, "keyPoints": [{"part": "head", "visible": "false"}]}
    hub, t, order = _hub(framed=blocked)
    _lighting(t, order, {"masterIntensity": 0.8, "diffuseIntensity": 0.5})
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert "set_param" not in _ops(order)


async def test_lift_lighting_without_frame_is_refused() -> None:
    hub, _t, order = _hub()
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, "liftLighting": True})
    assert err.value.category == "bad_request"
    assert order == []
