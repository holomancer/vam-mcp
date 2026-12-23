# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam_core_save mode:look frame:true` frames the thumbnail, then puts the view back.

Without `frame`, the thumbnail is whatever the camera shows. With it, the hub composes three ops
the bridge already has -- camera frame, save_look, camera reset -- so every look is framed alike.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse, VamTimeout

_ROOT = Path(tempfile.mkdtemp(prefix="vam_save_look_frame_"))
(_ROOT / "Saves").mkdir(exist_ok=True)
SAVE = "vam_core_save"
LOOK = {"mode": "look", "atom": "Girl", "name": "MyLook"}

#: The thumbnail recipe, as literals: never recomputed from the constant under test.
RECIPE = {
    "mode": "frame",
    "subject": "Girl",
    "shot": "full",
    "topFrac": 0.58,
    "facing": "subject",
    "margin": 1.15,
    "fov": 40,
    # When something blocks the front view, the camera searches for a yaw that sees the Person.
    "autoSearch": True,
}

FRAMED = {
    "ok": "true",
    "fitDistance": "2.1",
    "visibleKeyPoints": "7",
    "totalKeyPoints": "7",
    "allVisible": "true",
    "headroomM": "0.24",
    "subjectScale": "1",
    "facingFallback": "false",
    "fov": "40",
}


def _hub(
    *,
    vr: str = "false",
    framed: dict[str, Any] | None = None,
    save_ok: bool = True,
    camera_ok: bool = True,
    restored: str = "true",
    camera_raises: BaseException | None = None,
    camera_category: str = "bad_request",
) -> tuple[Any, MockVamTransport, list[tuple[str, dict[str, Any]]]]:
    t = MockVamTransport()
    order: list[tuple[str, dict[str, Any]]] = []

    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": vr})

    async def cam(args: dict[str, Any]) -> VamResponse:
        order.append(("camera", dict(args)))
        if args.get("mode") == "reset":
            verdict = {"restored": restored, "fovRestored": restored, "driftMeters": "0"}
            if restored != "true":
                verdict |= {"driftMeters": "0.4", "reason": "0.4 m off"}
            return VamResponse(ok=True, content=verdict)
        if camera_raises is not None:
            raise camera_raises
        if not camera_ok:
            return VamResponse(ok=False, category=camera_category, error="camera: refused")
        return VamResponse(ok=True, content=dict(framed or FRAMED))

    async def save(args: dict[str, Any]) -> VamResponse:
        order.append(("save_look", dict(args)))
        if not save_ok:
            return VamResponse(ok=False, category="provider_error", error="save_look: failed")
        return VamResponse(ok=True, content={"preset": "Custom/x/Preset_MyLook.vap"})

    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    t.on_call("save_look", save)
    return build_hub(t, env={}, write_scope=WriteScope(_ROOT)), t, order


async def _call(hub: Any, args: dict[str, Any]) -> Any:
    return (await hub.router.route_scanned("p", "c", SAVE, args)).content


def test_save_offers_frame_as_a_boolean() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    prop = defs[SAVE].input_schema["properties"]["frame"]
    assert prop["type"] == "boolean"
    assert "thumbnail" in prop["description"]


async def test_frame_moves_the_camera_then_saves_then_puts_the_view_back() -> None:
    hub, _t, order = _hub()
    content = await _call(hub, {**LOOK, "frame": True})
    assert [op for op, _a in order] == ["camera", "save_look", "camera"]
    # auto_reset false is the hub's own (the reset below is its own too): never on the wire.
    assert order[0][1] == RECIPE
    assert "frame" not in order[1][1]
    assert order[1][1]["atom"] == "Girl" and order[1][1]["name"] == "MyLook"
    assert order[2][1] == {"mode": "reset"}
    assert content["preset"] == "Custom/x/Preset_MyLook.vap"
    assert content["framing"]["fitDistance"] == "2.1"
    assert content["framing"]["headroomM"] == "0.24"
    assert content["viewRestored"] is True
    assert content["fovRestored"] is True
    assert "framingWarning" not in content


async def test_the_view_is_put_back_even_when_the_save_fails() -> None:
    hub, _t, order = _hub(save_ok=False)
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert [op for op, _a in order] == ["camera", "save_look", "camera"]
    assert order[-1][1] == {"mode": "reset"}


async def test_a_framing_the_bridge_refused_stores_nothing_and_sends_no_reset() -> None:
    # A refusal moved nothing; a reset then could pull back an earlier, deliberate view.
    hub, _t, order = _hub(camera_ok=False)
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert [op for op, _a in order] == ["camera"]


@pytest.mark.parametrize("category", ["indeterminate", "internal"])
async def test_a_framing_that_failed_after_vam_may_have_moved_is_reset(category: str) -> None:
    hub, _t, order = _hub(camera_ok=False, camera_category=category)
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert [op for op, _a in order] == ["camera", "camera"]
    assert order[-1][1] == {"mode": "reset"}


async def test_a_camera_timeout_is_reset_and_stores_nothing() -> None:
    # A timed-out move may have applied (fov 40 and the placement).
    hub, _t, order = _hub(camera_raises=VamTimeout("camera timed out"))
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert "save_look" not in [op for op, _a in order]
    assert order[-1][1] == {"mode": "reset"}


async def test_in_vr_frame_is_refused_before_anything_moves_or_is_stored() -> None:
    hub, _t, order = _hub(vr="true")
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, "frame": True})
    assert "vam_core_save" in str(err.value)
    assert order == []


async def test_a_partly_blocked_framing_still_saves_and_says_so() -> None:
    blocked = {**FRAMED, "allVisible": "false", "visibleKeyPoints": "3", "blockedByAtom": "Room"}
    hub, _t, order = _hub(framed=blocked)
    content = await _call(hub, {**LOOK, "frame": True})
    assert "save_look" in [op for op, _a in order]
    assert "3 of 7" in content["framingWarning"] and "Room" in content["framingWarning"]


@pytest.mark.parametrize(
    "extra",
    [
        {"scope": "session", "atom": None},
        {"scope": "session"},
        {"atom": None},
        {"thumbnail": False},
    ],
)
async def test_frame_without_an_atom_or_without_a_thumbnail_is_refused(
    extra: dict[str, Any],
) -> None:
    hub, t, order = _hub()
    args = {**LOOK, "frame": True, **extra}
    args = {k: v for k, v in args.items() if v is not None}
    with pytest.raises(HubToolError) as err:
        await _call(hub, args)
    assert err.value.category == "bad_request" and "frame" in str(err.value)
    assert order == []
    assert [f for f in t.sent_frames if f[0] == "camera"] == []


async def test_frame_false_saves_the_current_view_and_sends_no_frame_key() -> None:
    hub, _t, order = _hub()
    await _call(hub, {**LOOK, "frame": False})
    assert [op for op, _a in order] == ["save_look"]
    assert "frame" not in order[0][1]


async def test_a_view_that_did_not_come_back_is_reported_as_not_restored() -> None:
    hub, _t, _order = _hub(restored="false")
    content = await _call(hub, {**LOOK, "frame": True})
    assert content["viewRestored"] is False
    assert content["viewRestoreReason"] == "0.4 m off"
    assert content["fovRestored"] is False


async def test_a_bad_save_argument_is_refused_before_the_camera_moves() -> None:
    hub, _t, order = _hub()
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True, "path": "Saves/x.vap"})
    assert order == []


async def test_a_failed_save_still_says_whether_the_view_came_back() -> None:
    hub, _t, _order = _hub(save_ok=False)
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, "frame": True})
    assert "view was put back" in str(err.value)


async def test_a_long_blocker_name_is_truncated_in_the_warning() -> None:
    long_name = "R" * 500
    blocked = {**FRAMED, "allVisible": "false", "visibleKeyPoints": "3", "blockedByAtom": long_name}
    hub, _t, _order = _hub(framed=blocked)
    content = await _call(hub, {**LOOK, "frame": True})
    assert long_name not in content["framingWarning"]
    assert "R" * 64 in content["framingWarning"]


async def test_a_cancelled_framed_save_still_resets_the_view() -> None:
    import asyncio

    hub, t, order = _hub()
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
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    for _ in range(50):
        if order[-1][0] == "camera":
            break
        await asyncio.sleep(0.01)
    assert order[-1] == ("camera", {"mode": "reset"})


async def test_the_dispatcher_checks_the_save_arguments_before_the_camera_moves() -> None:
    # Below the router's schema check: the composition's own guard.
    from vam_mcp.core_tools import CoreToolError

    hub, _t, order = _hub()
    with pytest.raises(CoreToolError):
        await hub.dispatcher.save_look_framed(
            "p", "c", {"atom": "Girl", "name": "MyLook", "frame": True, "bogus": 1}
        )
    assert order == []


async def test_a_framing_refused_while_a_scene_loads_sends_no_reset() -> None:
    # vam_not_ready means a scene load began and nothing was sent, so there is nothing to undo.
    hub, _t, order = _hub(camera_ok=False, camera_category="vam_not_ready")
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True})
    assert [op for op, _a in order] == ["camera"]
