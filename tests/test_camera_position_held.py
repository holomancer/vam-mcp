# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A view left in place says whether it stayed there.

The bridge reports where the camera was in the frame it moved. Another script can move the
navigation rig a frame later, so with auto_reset false the hub reads the position back.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import core_tools
from vam_mcp.app import build_hub
from vam_mcp.core_tools import CoreDispatcher, core_tool_definitions
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse, VamTimeout, VamUnavailable
from vam_mcp.trust import TrustStore

PLACED = {"x": "7.8", "y": "6.4", "z": "-0.4"}
DROPPED = {"x": "7.8", "y": "1.6", "z": "-0.4"}
PLACE = {
    "mode": "place",
    "position": {"x": 7.8, "y": 6.4, "z": -0.4},
    "lookAt": {"x": 0, "y": 6.4, "z": 0},
}


#: The wait the hub really makes; the tests that do not measure it skip it.
REAL_WAIT_S = core_tools.CAMERA_HELD_CHECK_S


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core_tools, "CAMERA_HELD_CHECK_S", 0.0)


def _rig(
    now: dict[str, str] | None, *, vr: str = "false", moved_ok: bool = True
) -> tuple[MockVamTransport, list[dict[str, Any]]]:
    """A bridge that places at PLACED; a later `get` answers `now` (None: the read fails)."""
    calls: list[dict[str, Any]] = []

    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": vr})

    async def cam(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        if args["mode"] == "reset":
            return VamResponse(ok=True, content={"restored": "true", "driftMeters": "0"})
        if args["mode"] == "get":
            if now is None:
                return VamResponse(ok=False, category="timeout", error="no answer")
            # VaM's menu shifts the live view sideways; the canonical one is what was placed.
            return VamResponse(
                ok=True,
                content={"position": {**now, "x": "9"}, "positionCanonical": dict(now)},
            )
        if not moved_ok:
            return VamResponse(ok=False, category="bad_request", error="no")
        return VamResponse(
            ok=True, content={"achieved": {**PLACED, "x": "9"}, "achievedCanonical": dict(PLACED)}
        )

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    return t, calls


async def _camera(t: MockVamTransport, args: dict[str, Any], **kw: Any) -> VamResponse:
    queue = SerialOpQueue()
    queue.start()
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=reg,
        trust=TrustStore(),
    )
    try:
        return await disp.camera("p", "c", args, **kw)
    finally:
        await queue.aclose()


async def test_a_view_that_moved_after_the_call_is_not_reported_as_held() -> None:
    t, calls = _rig(DROPPED)
    res = await _camera(t, {**PLACE, "auto_reset": False})
    assert res.ok and isinstance(res.content, dict)
    assert res.content["positionHeld"] is False
    assert res.content["positionNow"] == DROPPED
    reason = res.content["positionHeldReason"]
    assert "4.80 m" in reason and "path" in reason
    assert [c["mode"] for c in calls] == ["place", "get"]


async def test_a_view_that_stayed_says_so() -> None:
    t, _calls = _rig({**PLACED, "y": "6.36"})
    res = await _camera(t, {**PLACE, "auto_reset": False})
    assert isinstance(res.content, dict)
    assert res.content["positionHeld"] is True
    assert "positionNow" not in res.content and "positionHeldReason" not in res.content


async def test_six_centimetres_is_not_held() -> None:
    t, _calls = _rig({**PLACED, "y": "6.34"})
    res = await _camera(t, {**PLACE, "auto_reset": False})
    assert isinstance(res.content, dict) and res.content["positionHeld"] is False


@pytest.mark.parametrize("now", [None, {"x": "nan", "y": "1", "z": "1"}, {"x": "1"}])
async def test_a_position_that_cannot_be_read_back_is_not_guessed(
    now: dict[str, str] | None,
) -> None:
    t, _calls = _rig(now)
    res = await _camera(t, {**PLACE, "auto_reset": False})
    assert res.ok and isinstance(res.content, dict)
    assert "positionHeld" not in res.content
    assert "could not be read back" in res.content["positionHeldReason"]


@pytest.mark.parametrize(
    "lost", [VamTimeout("slow"), VamUnavailable("closed"), ConnectionResetError("gone")]
)
async def test_a_read_back_that_fails_keeps_the_moves_reply(lost: Exception) -> None:
    t, _calls = _rig(PLACED)
    answer = t._handlers["camera"]

    async def cam(args: dict[str, Any]) -> VamResponse:
        if args["mode"] == "get":
            raise lost
        return await answer(args)

    t.on_call("camera", cam)
    res = await _camera(t, {**PLACE, "auto_reset": False})
    assert res.ok and isinstance(res.content, dict)
    assert res.content["achievedCanonical"] == PLACED and "positionHeld" not in res.content


async def test_a_view_that_was_captured_is_not_told_to_capture_again(tmp_path: Path) -> None:
    (tmp_path / "Saves").mkdir()
    t, _calls = _rig(DROPPED)
    answer = t._handlers["camera"]

    async def cam(args: dict[str, Any]) -> VamResponse:
        reply = await answer(args)
        if args["mode"] == "place":
            assert isinstance(reply.content, dict)
            reply.content["captured"] = "true"
        return reply

    t.on_call("camera", cam)
    hub = build_hub(t, env={}, write_scope=WriteScope(tmp_path))
    args = {**PLACE, "auto_reset": False, "path": "Saves/view.jpg"}
    content: Any = (await hub.router.route_scanned("p", "c", "vam_core_camera", args)).content
    reason = content["positionHeldReason"]
    assert "shows the view as placed" in reason and "repeat the call" not in reason


async def test_the_read_back_waits_for_later_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    # Read at once, it could land in the frame of the move itself.
    monkeypatch.setattr(core_tools, "CAMERA_HELD_CHECK_S", REAL_WAIT_S)
    t, _calls = _rig(PLACED)
    answer = t._handlers["camera"]
    at: dict[str, float] = {}

    async def cam(args: dict[str, Any]) -> VamResponse:
        at[args["mode"]] = time.perf_counter()
        return await answer(args)

    t.on_call("camera", cam)
    await _camera(t, {**PLACE, "auto_reset": False})
    assert at["get"] - at["place"] >= 0.2


def _view_set_rig(rows: list[Any], now: dict[str, str]) -> MockVamTransport:
    t, _calls = _rig(now)
    answer = t._handlers["camera"]

    async def cam(args: dict[str, Any]) -> VamResponse:
        if args["mode"] == "view-set":
            return VamResponse(ok=True, content={"angles": rows})
        return await answer(args)

    t.on_call("camera", cam)
    return t


@pytest.mark.parametrize(("now", "held"), [(PLACED, True), (DROPPED, False)])
async def test_a_view_set_is_judged_by_the_last_angle_it_placed(
    now: dict[str, str], held: bool
) -> None:
    rows: list[Any] = [
        {"angle": "front", "placed": {"x": "0", "y": "1", "z": "3"}},
        {"angle": "back", "placed": dict(PLACED)},
        {"angle": "bogus", "error": "unknown angle name"},
    ]
    res = await _camera(_view_set_rig(rows, now), {"mode": "view-set", "auto_reset": False})
    assert isinstance(res.content, dict) and res.content["positionHeld"] is held


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"angle": "bogus", "error": "unknown angle name"}],
        # The search failed to go back to its best yaw, so 'placed' is not where the camera is.
        [{"angle": "front", "placed": dict(PLACED), "searchFinalPlacementFailed": "true"}],
        ["not a row"],
    ],
    ids=["none", "unknown", "search-failed", "malformed"],
)
async def test_a_view_set_with_no_known_last_position_claims_nothing(rows: list[Any]) -> None:
    res = await _camera(_view_set_rig(rows, DROPPED), {"mode": "view-set", "auto_reset": False})
    assert res.ok and isinstance(res.content, dict) and "positionHeld" not in res.content


async def test_a_restored_view_is_not_read_back() -> None:
    t, calls = _rig(DROPPED)
    res = await _camera(t, dict(PLACE))
    assert isinstance(res.content, dict) and "positionHeld" not in res.content
    assert [c["mode"] for c in calls] == ["place", "reset"]


async def test_a_failed_move_is_not_read_back() -> None:
    t, calls = _rig(DROPPED, moved_ok=False)
    res = await _camera(t, {**PLACE, "auto_reset": False})
    assert not res.ok
    assert [c["mode"] for c in calls] == ["place"]


async def test_in_vr_the_head_moves_the_view_so_it_is_not_read_back() -> None:
    t, calls = _rig(DROPPED, vr="true")
    res = await _camera(t, {**PLACE, "auto_reset": False}, vr_viewpoint=True)
    assert res.ok and isinstance(res.content, dict) and "positionHeld" not in res.content
    assert [c["mode"] for c in calls] == ["place"]


@pytest.mark.parametrize("now", [DROPPED, PLACED])
async def test_a_framed_look_save_warns_when_the_view_moved(
    now: dict[str, str], tmp_path: Path
) -> None:
    (tmp_path / "Saves").mkdir()
    t, _calls = _rig(now)

    async def save(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"preset": "Custom/x/Preset_MyLook.vap"})

    t.on_call("save_look", save)
    hub = build_hub(t, env={}, write_scope=WriteScope(tmp_path))
    args = {"mode": "look", "atom": "Girl", "name": "MyLook", "frame": True}
    content: Any = (await hub.router.route_scanned("p", "c", "vam_core_save", args)).content
    warned = "the thumbnail may not show the framed view" in content.get("framingWarning", "")
    assert warned is (now is DROPPED)


def test_the_camera_tool_explains_position_held() -> None:
    schema = {d.name: d for d in core_tool_definitions()}["vam_core_camera"].input_schema
    assert "positionHeld" in schema["properties"]["mode"]["description"]
