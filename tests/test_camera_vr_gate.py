"""P3-02 / P1-22: the camera op moves the user's viewpoint, so the VR gate must actually gate it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher, core_tool_definitions
from vam_mcp.errors import D011Category
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore

NOW = 1000.0


def _rig(*, vr: bool | str | None) -> tuple[MockVamTransport, list[dict[str, Any]]]:
    """A transport whose gpu_info reports VR state the way the real bridge does (quoted bools)."""
    calls: list[dict[str, Any]] = []

    async def gpu(_args: dict[str, Any]) -> VamResponse:
        if vr is None:
            return VamResponse(ok=True, content={})  # VR state undetectable
        return VamResponse(ok=True, content={"vrActive": vr, "isMonitorOnly": "false"})

    async def cam(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        return VamResponse(ok=True, content={"placed": {}, "allVisible": "true"})

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    return t, calls


def _disp(t: MockVamTransport) -> tuple[CoreDispatcher, SerialOpQueue]:
    # The VR gate is the control that matters for a view move, which is the point of this file.
    # Consent to move the view in VR is the client's prompt on vam_core_camera_vr, which calls
    # camera(..., vr_viewpoint=True) (pre-launch spec section 3).
    policy = PolicyEngine()
    queue = SerialOpQueue()
    queue.start()
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    return (
        CoreDispatcher(
            transport=t,
            queue=queue,
            policy=policy,
            now=lambda: NOW,
            registry=reg,
            trust=TrustStore(),
        ),
        queue,
    )


async def test_desktop_placement_is_allowed() -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert res.ok
        assert any(c.get("mode") == "orbit" for c in calls)
    finally:
        await queue.aclose()


async def test_vr_without_consent_is_refused_before_the_view_moves() -> None:
    # Moving the navigationRig in VR moves the user's HEAD. Refusing after the fact would be
    # pointless, so the gate must run before anything is dispatched.
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert not res.ok
        assert res.category == D011Category.PERMISSION_DENIED.value
        assert calls == []  # nothing reached the camera op
    finally:
        await queue.aclose()


async def test_vr_through_the_vr_tool_is_allowed_and_auto_resets() -> None:
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}}, vr_viewpoint=True
        )
        assert res.ok
        # The restore must ACTUALLY happen, not just be reported as a flag.
        assert calls[-1].get("mode") == "reset"
    finally:
        await queue.aclose()


async def test_auto_reset_cannot_be_waived_in_vr_on_the_plain_tool() -> None:
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}, "auto_reset": False}
        )
        assert not res.ok and calls == []
        assert "vam_core_camera_vr" in (res.error or "")
    finally:
        await queue.aclose()


async def test_the_vr_tool_leaves_the_view_where_it_was_put_on_request() -> None:
    # Refusal audit phase 6a (#54): with camera_vr the client's prompt is the consent.
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}, "auto_reset": False},
            vr_viewpoint=True,
        )
        assert res.ok, res.error
        assert [c.get("mode") for c in calls] == ["orbit"]  # no reset after
    finally:
        await queue.aclose()


async def test_a_recorded_desktop_launch_answers_when_the_vr_probe_cannot() -> None:
    # Refusal audit phase 6a (#55): vam_process launches VaM with -vrmode None, and the lease
    # records that pid. When gpu_info gives no answer, that record is the evidence of desktop.
    t, calls = _rig(vr=None)
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}},
            desktop_launch=lambda: True,
        )
        assert res.ok, res.error
        assert isinstance(res.content, dict) and "recorded" in res.content["vrState"]
    finally:
        await queue.aclose()


async def test_no_recorded_desktop_launch_still_fails_closed() -> None:
    t, calls = _rig(vr=None)
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}},
            desktop_launch=lambda: False,
        )
        assert not res.ok and calls == []
        assert "undetectable" in (res.error or "")
    finally:
        await queue.aclose()


async def test_an_unreadable_launch_record_fails_closed_and_SAYS_why() -> None:
    # G-045 review n6: the record is the only desktop evidence when the game cannot answer; a lease
    # file that could not be read is still no evidence (VR), and the refusal now says it may pass
    # on a retry. (The gate reads the same file first, so this needs the file to turn unreadable
    # between the gate and this check: rare, but then the refusal should not be a mystery.)
    from vam_mcp.lease import LeaseUnreadable

    def unreadable() -> bool:
        raise LeaseUnreadable("the lease file x could not be read right now; retriable")

    t, calls = _rig(vr=None)
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}},
            desktop_launch=unreadable,
        )
        assert not res.ok and calls == []
        assert "undetectable" in (res.error or "")
        assert "launch record could not be read" in (res.error or "")
        assert "retriable" in (res.error or "")
    finally:
        await queue.aclose()


async def test_a_detected_vr_state_wins_over_a_launch_record() -> None:
    # The record is evidence only when the game cannot answer: a headset put on later is VR.
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}},
            desktop_launch=lambda: True,
        )
        assert not res.ok and calls == []
    finally:
        await queue.aclose()


async def test_undetectable_vr_state_fails_closed_to_vr() -> None:
    # Guessing wrong costs motion sickness, so an unknown VR state is treated as VR.
    t, calls = _rig(vr=None)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert not res.ok and calls == []
        assert "undetectable" in (res.error or "")
    finally:
        await queue.aclose()


async def test_reset_mode_does_not_recurse_into_another_reset() -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "reset"})
        assert res.ok
        assert [c.get("mode") for c in calls] == ["reset"]
    finally:
        await queue.aclose()


# --- P3-32: the self-blocking subject ------------------------------------------------------------
#
# Measured live 2026-07-28: `camera mode=frame` reported `blockedBy:"control"`, pulled the camera
# from z=5.28 to z=0.27, and scored 0 of 2 key points visible. `control` is a Person's own root
# control -- the subject was blocking itself, because `subjects` had never been passed. The bridge
# now names the OWNING ATOM; the hub adds the one fact only it holds, which is what the caller sent.


def _blocked_rig(atom: str) -> MockVamTransport:
    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false", "isMonitorOnly": "true"})

    async def cam(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=True,
            content={
                "pulledInForOcclusion": "true",
                "blockedBy": "control",
                "blockedByAtom": atom,
                "visibleKeyPoints": "0",
                "totalKeyPoints": "2",
            },
        )

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    return t


async def test_a_blocker_with_NO_subjects_supplied_is_explained_to_the_caller() -> None:
    disp, queue = _disp(_blocked_rig("Girl"))
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert res.ok
        assert isinstance(res.content, dict)
        hint = str(res.content.get("hint", ""))
        assert "subjects" in hint and "Girl" in hint
    finally:
        await queue.aclose()


async def test_a_blocker_that_IS_a_declared_subject_is_left_unexplained() -> None:
    # `subjects` was supplied and the blocker is a genuine third party, so there is nothing to
    # explain -- inventing a hint here would be the false alarm that destroys the signal.
    disp, queue = _disp(_blocked_rig("Wall"))
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}, "subjects": ["Girl"]},
        )
        assert res.ok
        assert isinstance(res.content, dict)
        # Since P7-14 a lost shot carries a next-step hint; what must NOT appear is the
        # missing-subjects explanation, which would be the false alarm.
        assert "pass subjects" not in str(res.content.get("hint", ""))
    finally:
        await queue.aclose()


async def test_a_clear_shot_gets_no_hint() -> None:
    t, _calls = _rig(vr="false")
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert res.ok
        assert isinstance(res.content, dict)
        assert "hint" not in res.content
    finally:
        await queue.aclose()


async def test_the_hub_never_overwrites_a_hint_the_bridge_already_sent() -> None:
    t = _blocked_rig("Girl")

    async def cam(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=True,
            content={"blockedByAtom": "Girl", "hint": "from the bridge"},
        )

    t.on_call("camera", cam)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert isinstance(res.content, dict)
        assert res.content["hint"] == "from the bridge"
    finally:
        await queue.aclose()


async def test_a_scene_authored_uid_is_TRUNCATED_before_it_lands_in_hub_prose() -> None:
    # The uid comes from the scene, so a hostile one must not be able to grow an unbounded string
    # inside a sentence the agent reads as the hub's own guidance.
    from vam_mcp.core_tools import MAX_HINT_UID_CHARS

    disp, queue = _disp(_blocked_rig("A" * 400))
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert isinstance(res.content, dict)
        assert "A" * MAX_HINT_UID_CHARS in res.content["hint"]
        assert "A" * (MAX_HINT_UID_CHARS + 1) not in res.content["hint"]
    finally:
        await queue.aclose()


# --- P7-11: one-sided environment walls + the aim default -----------------------------------------


def test_the_published_camera_schema_offers_ignore_and_says_what_it_costs() -> None:
    # The schema is closed (additionalProperties: false), so a strict client cannot send an
    # argument it does not list -- the bridge's `ignore` would be unreachable without this entry.
    from vam_mcp.tools.capture import _CAMERA_SCHEMA

    ignore = _CAMERA_SCHEMA["properties"]["ignore"]
    assert ignore["type"] == "array"
    assert ignore["items"] == {"type": "string"}
    assert "not flagged" in ignore["description"]
    assert "centre" in _CAMERA_SCHEMA["properties"]["lookAt"]["description"]


async def test_ignore_reaches_the_wire_unchanged() -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p", "c", {"mode": "frame", "keyPoints": [{"x": 0, "y": 1, "z": 0}], "ignore": ["Room"]}
        )
        assert res.ok
        assert calls[0]["ignore"] == ["Room"]
    finally:
        await queue.aclose()


# --- P7-14 review: the spring-arm casts FROM the focus, which sits inside the subject -------------


async def test_the_hint_also_fires_when_ONLY_a_key_point_names_the_unlisted_subject() -> None:
    # Outward from inside her body the cast may meet nothing at all (no top-level blocker), while
    # the per-key-point rays still say she hid herself. The hint must not depend on the cast.
    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false", "isMonitorOnly": "true"})

    async def cam(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=True,
            content={
                "pulledInForOcclusion": "false",
                "visibleKeyPoints": "0",
                "keyPoints": [
                    {"inFrame": "true", "visible": "false"},
                    {"inFrame": "true", "visible": "false", "blockedByAtom": "Girl"},
                ],
            },
        )

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}})
        assert isinstance(res.content, dict)
        hint = str(res.content.get("hint", ""))
        assert "subjects" in hint and "Girl" in hint
    finally:
        await queue.aclose()


# --- P7-14 review: a shot that cannot see the subject says what to try next --------------------


def _content_rig(content: dict[str, Any]) -> MockVamTransport:
    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false", "isMonitorOnly": "true"})

    async def cam(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content=dict(content))

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    return t


async def _hint_for(content: dict[str, Any]) -> str:
    disp, queue = _disp(_content_rig(content))
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "frame", "keyPoints": [{"x": 0, "y": 1, "z": 0}], "subjects": ["Girl"]},
        )
        assert isinstance(res.content, dict)
        return str(res.content.get("hint", ""))
    finally:
        await queue.aclose()


async def test_NO_CLEAR_SHOT_gets_a_next_step() -> None:
    hint = await _hint_for(
        {
            "noClearShot": "true",
            "blockedByAtom": "Sofa",
            "visibleKeyPoints": "0",
            "totalKeyPoints": "1",
        }
    )
    assert "autoSearch" in hint and "Sofa" in hint


async def test_a_pull_in_that_still_sees_NOTHING_gets_a_next_step() -> None:
    # Live P7-14: pulled in between a cube and the subject, 0/4 in frame, noClearShot false.
    hint = await _hint_for(
        {
            "pulledInForOcclusion": "true",
            "noClearShot": "false",
            "blockedByAtom": "Cube",
            "visibleKeyPoints": "0",
            "totalKeyPoints": "4",
        }
    )
    assert "autoSearch" in hint and "Cube" in hint


async def test_a_pull_in_that_SEES_the_subject_gets_no_hint() -> None:
    hint = await _hint_for(
        {
            "pulledInForOcclusion": "true",
            "noClearShot": "false",
            "blockedByAtom": "Room",
            "visibleKeyPoints": "2",
            "totalKeyPoints": "4",
        }
    )
    assert hint == ""


# --- P8-05: view-set capture ---------------------------------------------------------------------

_VIEW_SET = {"mode": "view-set", "keyPoints": [{"x": 0, "y": 1.6, "z": 0}]}


def _scoped(t: MockVamTransport, root: Path) -> tuple[CoreDispatcher, SerialOpQueue]:
    disp, queue = _disp(t)
    disp.write_scope = WriteScope(vam_root=root)
    return disp, queue


async def test_a_view_set_capture_path_is_scoped_from_the_CAMERA_route(tmp_path: Path) -> None:
    # The camera tool is routed straight to Dispatcher.camera, NOT through dispatch -- so the
    # write-scope guard only holds if camera() itself calls it. An escape must be refused before
    # the view moves (no camera call at all).
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="false")
    disp, queue = _scoped(t, tmp_path)
    try:
        escape = await disp.camera(
            "p", "c", {**_VIEW_SET, "path": str(tmp_path / "AddonPackages" / "evil.jpg")}
        )
        assert not escape.ok and escape.category == D011Category.PERMISSION_DENIED.value
        assert calls == []
        good = await disp.camera("p", "c", {**_VIEW_SET, "path": str(tmp_path / "Saves" / "v.jpg")})
        assert good.ok, good.error
        assert calls[0]["path"] == str(tmp_path / "Saves" / "v.jpg")
    finally:
        await queue.aclose()


async def test_a_view_set_capture_cannot_write_over_a_SCENE(tmp_path: Path) -> None:
    # PM-2 review C1, from the camera route: the strip is written over whatever is there.
    (tmp_path / "Saves" / "scene").mkdir(parents=True)
    t, calls = _rig(vr="false")
    disp, queue = _scoped(t, tmp_path)
    try:
        res = await disp.camera(
            "p", "c", {**_VIEW_SET, "path": str(tmp_path / "Saves" / "scene" / "Mine.json")}
        )
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert "image" in (res.error or "") and calls == []
    finally:
        await queue.aclose()


async def test_a_capture_path_with_no_write_scope_is_refused(tmp_path: Path) -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)  # no write scope configured
    try:
        res = await disp.camera("p", "c", {**_VIEW_SET, "path": "Saves/v.jpg"})
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert calls == []
    finally:
        await queue.aclose()


@pytest.mark.parametrize("mode", ["get", "reset"])
async def test_a_path_on_get_or_reset_is_refused(tmp_path: Path, mode: str) -> None:
    # G-033 F4: a move captures its own view; get and reset move nothing to capture.
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="false")
    disp, queue = _scoped(t, tmp_path)
    try:
        res = await disp.camera("p", "c", {"mode": mode, "path": "Saves/x.jpg"})
        assert not res.ok and res.category == D011Category.BAD_REQUEST.value
        assert "vam_core_capture (mode view)" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


@pytest.mark.parametrize("mode", ["place", "orbit", "frame"])
async def test_a_path_on_a_move_is_scoped_and_reaches_the_bridge(tmp_path: Path, mode: str) -> None:
    # G-033 F4: place / orbit / frame capture the placed view inside the call.
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="false")
    disp, queue = _scoped(t, tmp_path)
    move: dict[str, Any] = {"mode": mode, "position": {"x": 0, "y": 1, "z": -3}}
    try:
        escape = await disp.camera(
            "p", "c", {**move, "path": str(tmp_path / "AddonPackages" / "evil.jpg")}
        )
        assert not escape.ok and escape.category == D011Category.PERMISSION_DENIED.value
        assert calls == []
        good = await disp.camera("p", "c", {**move, "path": str(tmp_path / "Saves" / "m.jpg")})
        assert good.ok, good.error
        assert calls[0]["path"] == str(tmp_path / "Saves" / "m.jpg")
        assert calls[0]["mode"] == mode
    finally:
        await queue.aclose()


async def test_a_move_capture_is_refused_in_VR(tmp_path: Path) -> None:
    # The VR capture rule is for every capture: a placed frame read off the monitor mirror.
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="true")
    disp, queue = _scoped(t, tmp_path)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "place", "position": {"x": 0, "y": 1, "z": -3}, "path": "Saves/x.jpg"},
            vr_viewpoint=True,
            tool="vam_core_camera_vr",
        )
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert "capture is refused in VR" in (res.error or ""), res.error
        assert calls == []
    finally:
        await queue.aclose()


async def test_a_refused_capture_path_names_the_tool_that_was_called(tmp_path: Path) -> None:
    # Found by dispatch equivalence (Task 9): vam_core_camera_vr's path refusals said
    # 'vam_core_camera', a tool the agent did not call.
    (tmp_path / "Saves").mkdir()
    for vr_viewpoint, name in ((False, "vam_core_camera"), (True, "vam_core_camera_vr")):
        t, calls = _rig(vr="false")
        disp, queue = _scoped(t, tmp_path)
        try:
            res = await disp.camera(
                "p",
                "c",
                {"mode": "view-set", "path": "../outside.png"},
                vr_viewpoint=vr_viewpoint,
                tool=name,
            )
            assert not res.ok and (res.error or "").startswith(f"{name}: "), res.error
            assert calls == []
        finally:
            await queue.aclose()


async def test_both_camera_tools_refuse_a_capture_path_that_is_not_an_image(
    tmp_path: Path,
) -> None:
    # Review I1: camera_vr's entry in the image-only table is what stops it writing JPEG bytes over
    # a saved scene, and only a recorded fixture guarded it.
    (tmp_path / "Saves" / "scene").mkdir(parents=True)
    for vr_viewpoint, name in ((False, "vam_core_camera"), (True, "vam_core_camera_vr")):
        t, calls = _rig(vr="false")
        disp, queue = _scoped(t, tmp_path)
        try:
            res = await disp.camera(
                "p",
                "c",
                {"mode": "view-set", "path": "Saves/scene/x.json"},
                vr_viewpoint=vr_viewpoint,
                tool=name,
            )
            assert not res.ok and (res.error or "").startswith(f"{name}: a capture path must name")
            assert calls == []
        finally:
            await queue.aclose()


async def test_every_camera_refusal_names_the_tool_that_was_called(tmp_path: Path) -> None:
    # Review M2: the view-set-only refusal, the VR capture refusal and the VR gate all said
    # 'camera:'; for camera_vr that named neither tool.
    (tmp_path / "Saves").mkdir()
    cases: list[tuple[dict[str, Any], str]] = [
        ({"mode": "get", "path": "Saves/x.jpg"}, "false"),
        ({"mode": "view-set", "path": "Saves/x.jpg"}, "true"),
        # (auto_reset:false on camera_vr in VR is no longer refused: refusal audit 6a, #54.)
    ]
    for arguments, vr in cases:
        t, _calls = _rig(vr=vr)
        disp, queue = _scoped(t, tmp_path)
        try:
            res = await disp.camera(
                "p", "c", dict(arguments), vr_viewpoint=True, tool="vam_core_camera_vr"
            )
            assert not res.ok and (res.error or "").startswith("vam_core_camera_vr: "), res.error
        finally:
            await queue.aclose()


async def test_the_capture_hints_do_not_advise_what_vr_refuses(tmp_path: Path) -> None:
    # Review M3: "place one and screenshot it" cannot work in VR (the view is put back after every
    # call), and "auto_reset=false" is refused there.
    (tmp_path / "Saves").mkdir()
    t, _calls = _rig(vr="true")
    disp, queue = _scoped(t, tmp_path)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "view-set", "path": "Saves/x.jpg"},
            vr_viewpoint=True,
            tool="vam_core_camera_vr",
        )
        assert not res.ok
        assert "place one and screenshot it" not in (res.error or "")
        assert "vam_core_capture (mode view)" in (res.error or "")
    finally:
        await queue.aclose()


def test_the_published_camera_schema_offers_a_capture_path() -> None:
    schema = next(d.input_schema for d in core_tool_definitions() if d.name == "vam_core_camera")
    assert "path" in schema["properties"] and "includeUi" in schema["properties"]
    text = schema["properties"]["path"]["description"]
    assert "view-set" in text and "place" in text and "orbit" in text and "frame" in text


async def test_a_view_set_CAPTURE_is_refused_in_VR_even_with_consent(tmp_path: Path) -> None:
    # Review I3: a capture holds each angle for a frame -- a viewpoint strobe in a headset -- plus a
    # full-screen read per angle on the main thread, and in VR the backbuffer is the monitor
    # mirror, so the strip would not even show the composed view. Consent to MOVE the view in VR
    # is not consent to this. Undetectable VR state counts as VR (fail closed).
    (tmp_path / "Saves").mkdir()
    for vr in ("true", None):
        t, calls = _rig(vr=vr)
        disp, queue = _disp(t)
        disp.write_scope = WriteScope(vam_root=tmp_path)
        try:
            res = await disp.camera(
                "p",
                "c",
                {**_VIEW_SET, "path": str(tmp_path / "Saves" / "v.jpg")},
                vr_viewpoint=True,
            )
            assert not res.ok and "VR" in (res.error or ""), (vr, res)
            assert calls == []
        finally:
            await queue.aclose()


async def test_a_restored_view_is_said_so_in_the_reply() -> None:
    # Task 13 review M1: after the hub's restore, 'achieved' and 'hudOffsetMeters' describe a view
    # that is gone; the reply says the view was put back.
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    try:
        restored = await disp.camera(
            "p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}}
        )
        kept = await disp.camera(
            "p", "c", {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}, "auto_reset": False}
        )
    finally:
        await queue.aclose()
    assert isinstance(restored.content, dict) and restored.content["viewRestored"] is True
    assert isinstance(kept.content, dict) and "viewRestored" not in kept.content


def test_the_camera_tool_explains_its_two_positions() -> None:
    # Task 13 review M2: the reply's offset fields were unexplained anywhere an agent reads.
    schema = {d.name: d for d in core_tool_definitions()}["vam_core_camera"].input_schema
    text = schema["properties"]["mode"]["description"]
    assert "hudOffsetMeters" in text and "achievedCanonical" in text and "viewRestored" in text


async def test_the_plain_tools_vr_refusal_names_the_plain_tool() -> None:
    # Review of phase 6a, M6: the case moved here from the camera_vr naming test.
    t, calls = _rig(vr="true")
    disp, queue = _disp(t)
    try:
        res = await disp.camera(
            "p",
            "c",
            {"mode": "place", "position": {"x": 0, "y": 1, "z": -3}, "auto_reset": False},
            tool="vam_core_camera",
        )
        assert not res.ok and (res.error or "").startswith("vam_core_camera: "), res.error
    finally:
        await queue.aclose()


def test_the_vr_tool_says_it_can_leave_the_view_moved() -> None:
    # Review of phase 6a, I2: a user deciding to always-allow camera_vr must read the truth.
    from vam_mcp.annotations import TOOL_HINTS

    desc = next(d.description for d in core_tool_definitions() if d.name == "vam_core_camera_vr")
    assert "auto_reset is false" in desc and "always restored" not in desc
    assert "auto_reset is false" in TOOL_HINTS["vam_core_camera_vr"].reason
