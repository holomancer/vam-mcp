# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-040: the hub half of the camera and look-save findings.

Spec docs/superpowers/specs/2026-11-28-g040-camera-wear-design.md. The bridge decides where the
camera stands (tests/csharp/CameraExactTests.cs, CameraCeilingTests.cs); the hub publishes `avoid`,
names it in its "another angle" hint, and carries `includePhysical` to the look save and overwrite.
"""

from __future__ import annotations

from typing import Any

from tests.test_overwrite_look_frame import OP, _make, _preview
from tests.test_save_look_frame import LOOK, _call, _hub
from vam_mcp.core_tools import _suggest_another_angle
from vam_mcp.router import hub_tool_definitions
from vam_mcp.transport import VamResponse


def _defs() -> dict[str, Any]:
    return {d.name: d for d in hub_tool_definitions()}


def test_avoid_is_a_boolean_on_both_camera_tools() -> None:
    for tool in ("vam_core_camera", "vam_core_camera_vr"):
        prop = _defs()[tool].input_schema["properties"]["avoid"]
        assert prop["type"] == "boolean"
        text = prop["description"]
        # One meaning, its defaults, and what an exact move still reports.
        assert "pov" in text and "scene-camera" in text
        assert "adjustments" in text
        assert "ceiling" in text


def test_avoid_false_no_clear_shot_hint_names_avoid() -> None:
    result = VamResponse(
        ok=True,
        content={
            "noClearShot": "true",
            "avoid": "false",
            "blockedByAtom": "Room",
            "visibleKeyPoints": "0",
        },
    )
    hint = _suggest_another_angle(result).content["hint"]
    assert "avoid" in hint
    assert "no camera position on this line" not in hint
    assert "Room" in hint


def test_avoid_true_no_clear_shot_hint_is_unchanged() -> None:
    result = VamResponse(
        ok=True,
        content={"noClearShot": "true", "avoid": "true", "blockedByAtom": "Room"},
    )
    hint = _suggest_another_angle(result).content["hint"]
    assert "no camera position on this line" in hint


def test_include_physical_is_a_boolean_on_save_and_overwrite() -> None:
    defs = _defs()
    save = defs["vam_core_save"].input_schema["properties"]["includePhysical"]
    assert save["type"] == "boolean"
    over = defs["vam_core_overwrite_look"].input_schema["properties"]["includePhysical"]
    assert over["type"] == "boolean"


async def test_include_physical_reaches_the_bridge_on_save() -> None:
    hub, _t, order = _hub()
    await _call(hub, {**LOOK, "includePhysical": True})
    saved = [a for op, a in order if op == "save_look"]
    assert saved and saved[0]["includePhysical"] is True


async def test_include_physical_reaches_the_bridge_on_a_framed_save() -> None:
    hub, t, order = _hub()

    async def nolight(_a: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content="2")

    t.on_call("get_param", nolight)
    await _call(hub, {**LOOK, "frame": True, "includePhysical": True})
    saved = [a for op, a in order if op == "save_look"]
    assert saved and saved[0]["includePhysical"] is True


async def test_include_physical_reaches_the_bridge_on_overwrite() -> None:
    disp, queue, _t, order = _make()
    try:
        args = {"name": "Mia", "atom": "Girl", "includePhysical": True}
        prev = await _preview(disp, args)
        assert prev.ok, prev.error
        res = await disp.commit_irreversible("p", "c", OP, dict(args), prev.content["commit_token"])
        assert res.ok, res.error
        assert order[-1][1]["includePhysical"] is True
    finally:
        await queue.aclose()


async def test_a_framed_save_says_why_its_camera_moved() -> None:
    from tests.test_save_look_frame import FRAMED

    moved = dict(
        FRAMED,
        adjusted="true",
        adjustments=[{"reason": "ceiling", "atom": "Room", "movedM": "0.4"}],
    )
    hub, t, _order = _hub(framed=moved)

    async def nolight(_a: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content="2")

    t.on_call("get_param", nolight)
    content = await _call(hub, {**LOOK, "frame": True})
    assert content["framing"]["adjusted"] == "true"
    assert content["framing"]["adjustments"][0]["reason"] == "ceiling"
