# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`fov` on vam_core_camera sets the DESKTOP view's vertical field of view; zoom shares it.

One meaning (vertical degrees) and one range (1..120) on the camera and the zoom capture. In VR
the headset owns the view's fov, so the camera refuses it and names the zoom capture, which
renders off-screen.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

import pytest

from tests.test_camera_vr_gate import _disp, _rig
from vam_mcp.app import build_hub
from vam_mcp.errors import ErrorCategory
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools import schema_parts
from vam_mcp.transport import VamResponse

REPO = Path(__file__).resolve().parents[1]
_ROOT = Path(tempfile.mkdtemp(prefix="vam_camera_fov_"))
(_ROOT / "Saves").mkdir(exist_ok=True)
LOOK = {"x": 0, "y": 1, "z": 0}


def _defs() -> dict[str, Any]:
    return {d.name: d for d in hub_tool_definitions()}


def _fov(tool: str) -> dict[str, Any]:
    prop: dict[str, Any] = _defs()[tool].input_schema["properties"]["fov"]
    return prop


@pytest.mark.parametrize("tool", ["vam_core_camera", "vam_core_camera_vr", "vam_core_capture"])
def test_every_fov_on_the_surface_is_vertical_degrees_1_to_120(tool: str) -> None:
    # Literals, not the constants: a mutation raising the constant must not satisfy this.
    fov = _fov(tool)
    assert (fov["type"], fov["minimum"], fov["maximum"]) == ("number", 1, 120)
    assert "vertical" in fov["description"].lower()


def test_the_shared_bounds_are_1_and_120() -> None:
    assert (schema_parts.FOV_DEGREES_MIN, schema_parts.FOV_DEGREES_MAX) == (1, 120)


def test_the_bridge_uses_the_same_bounds() -> None:
    src = (REPO / "bepinex" / "CameraOps.cs").read_text(encoding="utf-8")
    lo = re.search(r"const float MinFovDeg = ([0-9.]+)f;", src)
    hi = re.search(r"const float MaxFovDeg = ([0-9.]+)f;", src)
    assert lo and hi
    assert (float(lo.group(1)), float(hi.group(1))) == (1.0, 120.0)
    zoom = (REPO / "bepinex" / "OffscreenOps.cs").read_text(encoding="utf-8")
    assert "fov >= MinFovDeg && fov <= MaxFovDeg" in zoom


def test_the_camera_says_what_fov_does_and_capture_view_says_it_inherits_it() -> None:
    camera = _fov("vam_core_camera")["description"]
    assert "auto_reset" in camera and "VR" in camera
    capture = _defs()["vam_core_capture"].description
    assert "fov" in capture


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={})

    t.on_call("camera", ok)
    t.on_call("gpu_info", ok)
    return build_hub(t, env={}, write_scope=WriteScope(_ROOT)), t


@pytest.mark.parametrize("fov", [0.5, 121, 400])
async def test_an_out_of_range_camera_fov_is_refused_before_vam(fov: float) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned(
            "p",
            "c",
            "vam_core_camera",
            {"mode": "place", "position": LOOK, "lookAt": LOOK, "fov": fov},
        )
    assert err.value.category == "bad_request" and "fov" in str(err.value)
    assert t.sent_frames == []


@pytest.mark.parametrize(
    ("vr", "vr_tool"), [("true", False), ("true", True), (None, False), (None, True)]
)
async def test_fov_in_vr_is_refused_before_the_view_moves(vr: str | None, vr_tool: bool) -> None:
    # The headset owns the fov in VR; an undetectable VR state counts as VR.
    t, calls = _rig(vr=vr)
    disp, queue = _disp(t)
    try:
        tool = "vam_core_camera_vr" if vr_tool else "vam_core_camera"
        res = await disp.camera(
            "p",
            "c",
            {"mode": "orbit", "lookAt": LOOK, "fov": 90},
            vr_viewpoint=vr_tool,
            tool=tool,
        )
        assert not res.ok
        assert res.category == ErrorCategory.PRECONDITION_FAILED.value
        assert tool in (res.error or "") and "headset" in (res.error or "")
        assert "vam_core_capture" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


async def test_on_the_desktop_the_fov_reaches_the_bridge_and_is_reset_after() -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": LOOK, "fov": 90})
        assert res.ok, res.error
        assert calls[0].get("fov") == 90
        assert calls[-1] == {"mode": "reset"}  # auto_reset puts the fov back with the view
    finally:
        await queue.aclose()


@pytest.mark.parametrize("mode", ["get", "reset"])
async def test_fov_on_get_or_reset_in_vr_is_the_bridges_bad_request_not_a_vr_refusal(
    mode: str,
) -> None:
    # `get` is never refused in VR; a fov it cannot take is the bridge's bad_request,
    # the same answer as on the desktop.
    t, _calls = _rig(vr="true")

    async def bridge(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=False, category="bad_request", error="'fov' is for a move")

    t.on_call("camera", bridge)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": mode, "fov": 60}, vr_viewpoint=mode == "reset")
        assert not res.ok and res.category == "bad_request"
        assert "'fov' is for a move" in (res.error or "")
    finally:
        await queue.aclose()


def _restoring_rig(fov_restored: str) -> tuple[MockVamTransport, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false"})

    async def cam(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        if args.get("mode") == "reset":
            return VamResponse(ok=True, content={"restored": "true", "fovRestored": fov_restored})
        return VamResponse(ok=True, content={"fov": "90", "fovRequested": "90"})

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    return t, calls


@pytest.mark.parametrize(("said", "expected"), [("false", False), ("true", True)])
async def test_the_reply_says_whether_auto_reset_put_the_fov_back(
    said: str, expected: bool
) -> None:
    # The reset's verdict on the fov must not be thrown away: viewRestored alone would hide a
    # lens that did not come back.
    t, _calls = _restoring_rig(said)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": LOOK, "fov": 90})
        assert res.ok and isinstance(res.content, dict)
        assert res.content["fovRestored"] is expected
    finally:
        await queue.aclose()


@pytest.mark.parametrize(
    ("reset", "expected", "why"),
    [
        (VamResponse(ok=True, content={"restored": "true", "driftMeters": "0"}), True, None),
        # A move that placed nothing leaves nothing to put back.
        (
            VamResponse(ok=True, content={"restored": "false", "reason": "nothing to restore"}),
            True,
            None,
        ),
        (
            VamResponse(
                ok=True,
                content={"restored": "false", "driftMeters": "1.2", "reason": "1.2 m off"},
            ),
            False,
            "1.2 m off",
        ),
        # Another call's capture was running: the view is not back yet.
        (
            VamResponse(
                ok=True,
                content={"restored": "false", "deferred": "true", "reason": "a capture runs"},
            ),
            False,
            "a capture runs",
        ),
        (VamResponse(ok=False, category="timeout", error="no answer"), False, "no answer"),
        (VamResponse(ok=True, content=None), False, None),
    ],
)
async def test_the_reply_says_whether_auto_reset_put_the_VIEW_back(
    reset: VamResponse, expected: bool, why: str | None
) -> None:
    t = MockVamTransport()

    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false"})

    async def cam(args: dict[str, Any]) -> VamResponse:
        return reset if args.get("mode") == "reset" else VamResponse(ok=True, content={})

    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": LOOK})
        assert res.ok and isinstance(res.content, dict)
        assert res.content["viewRestored"] is expected
        assert res.content.get("viewRestoreReason") == why
    finally:
        await queue.aclose()


async def test_a_move_without_fov_says_nothing_about_restoring_one() -> None:
    t, _calls = _restoring_rig("false")
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "orbit", "lookAt": LOOK})
        assert isinstance(res.content, dict) and "fovRestored" not in res.content
    finally:
        await queue.aclose()


def test_the_descriptions_carry_the_hints_a_caller_needs() -> None:
    # Capture view needs auto_reset=false to keep a wider fov; zoom names fromLive;
    # the camera's fov says the world UI refuses it.
    capture = _defs()["vam_core_capture"].description
    assert "auto_reset=false" in capture and "fromLive" in capture
    assert "world UI" in _fov("vam_core_camera")["description"]
