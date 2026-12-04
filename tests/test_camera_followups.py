# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-033 part 2: the camera follow-ups the hub publishes (F1-F10) and the capture abort (C-05).

The bridge does the geometry (tests/csharp/Camera*Tests.cs); this file pins the published schema
and the hub's own behaviour. Spec docs/superpowers/specs/2026-11-27-camera-framing-design.md,
"Part 2 rulings".
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_camera_framing import _hub, _props
from tests.test_camera_vr_gate import _disp, _rig
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubToolError
from vam_mcp.transport import VamResponse


@pytest.mark.parametrize("tool", ["vam_core_camera", "vam_core_camera_vr"])
def test_the_camera_publishes_the_follow_up_arguments(tool: str) -> None:
    p = _props(tool)
    assert p["mode"]["enum"] == [
        "get",
        "place",
        "orbit",
        "frame",
        "view-set",
        "pov",
        "scene-camera",
        "reset",
    ]
    assert p["thirds"]["type"] == "boolean"
    assert p["dof"]["type"] == "boolean"
    assert (p["aperture"]["type"], p["aperture"]["minimum"], p["aperture"]["maximum"]) == (
        "number",
        0,
        0.99,
    )
    assert p["viewer"]["type"] == "string" and "pov" in p["viewer"]["description"]
    assert p["sceneCamera"]["type"] == "string"
    assert "WindowCamera" in p["sceneCamera"]["description"]
    assert p["angles"]["maxItems"] == 24
    assert "high" in p["angles"]["description"] and "45/10" in p["angles"]["description"]
    assert "focusDistance" not in p["dof"]["description"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("aperture", 1),
        ("aperture", -1),
        ("margin", 1.0),
        ("thirds", "yes"),
        ("dof", 1),
        ("mode", "portrait"),
    ],
)
async def test_a_bad_follow_up_value_is_refused_before_vam(key: str, value: Any) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned(
            "p", "c", "vam_core_camera", {"mode": "frame", "subject": "Girl", key: value}
        )
    assert err.value.category == "bad_request"
    assert t.sent_frames == []


async def test_the_follow_up_arguments_reach_the_bridge_unchanged() -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    args = {
        "mode": "pov",
        "viewer": "Guy",
        "subject": "Girl",
        "dof": True,
        "aperture": 12,
    }
    try:
        res = await disp.camera("p", "c", dict(args))
        assert res.ok, res.error
        sent = calls[0]
        for k, v in args.items():
            assert sent[k] == v
    finally:
        await queue.aclose()


async def test_a_cancelled_capture_is_stopped_even_with_auto_reset_false(tmp_path: Path) -> None:
    # C-05: the bridge stops a capture only on a reset; a cancelled or abandoned capture call must
    # still send one, or the routine keeps placing the camera after the caller gave up.
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="false")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        if args.get("mode") != "reset":
            entered.set()
            await release.wait()
        return VamResponse(ok=True, content={})

    t.on_call("camera", slow)
    disp, queue = _disp(t)
    disp.write_scope = WriteScope(vam_root=tmp_path)
    try:
        task = asyncio.create_task(
            disp.camera(
                "p",
                "c",
                {
                    "mode": "place",
                    "position": {"x": 0, "y": 1, "z": 2},
                    "path": "Saves/c.jpg",
                    "auto_reset": False,
                },
            )
        )
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(50):
            if any(c.get("mode") == "reset" for c in calls):
                break
            await asyncio.sleep(0.01)
        assert {"mode": "reset"} in calls
    finally:
        release.set()
        await queue.aclose()


async def test_a_finished_capture_with_auto_reset_false_is_not_reset(tmp_path: Path) -> None:
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    disp.write_scope = WriteScope(vam_root=tmp_path)
    try:
        res = await disp.camera(
            "p",
            "c",
            {
                "mode": "place",
                "position": {"x": 0, "y": 1, "z": 2},
                "path": "Saves/c.jpg",
                "auto_reset": False,
            },
        )
        assert res.ok, res.error
        assert all(c.get("mode") != "reset" for c in calls)
    finally:
        await queue.aclose()


async def test_a_capture_that_failed_after_starting_is_stopped(tmp_path: Path) -> None:
    # C-05: a timeout may come after the routine started placing; reset it, auto_reset or not.
    (tmp_path / "Saves").mkdir()
    t, calls = _rig(vr="false")

    async def timed_out(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        if args.get("mode") == "reset":
            return VamResponse(ok=True, content={})
        return VamResponse(ok=False, category="timeout", error="camera: timed out")

    t.on_call("camera", timed_out)
    disp, queue = _disp(t)
    disp.write_scope = WriteScope(vam_root=tmp_path)
    move = {"mode": "place", "position": {"x": 0, "y": 1, "z": 2}, "auto_reset": False}
    try:
        res = await disp.camera("p", "c", {**move, "path": "Saves/c.jpg"})
        assert not res.ok
        assert {"mode": "reset"} in calls
        calls.clear()
        # Without a capture, a failed auto_reset:false move is left where it is (unchanged).
        await disp.camera("p", "c", dict(move))
        assert {"mode": "reset"} not in calls
    finally:
        await queue.aclose()
