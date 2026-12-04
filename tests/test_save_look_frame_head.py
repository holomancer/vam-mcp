# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-033 part 2, live finding L1: a framed look thumbnail is never stored without her head.

Live 2026-11-27 (coordinator, ClaudeGate1_lit, Person Mia): `vam_core_save {mode: look, frame:
true}` stored a TORSO close-up with the head cut off -- the room's collider pulled the camera in
(11/24 key points, "blocked by Room") and the save went ahead with only a warning. Ruled: the
framing sweeps yaw (autoSearch), takes `ignore` / `subjects` for the camera, and refuses to store
when the `head` or `headroom` point is not visible. Spec: "Part 2 rulings", L1; vamctl's
`live-save-look --settle` lesson is the `settle` wait.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_save_look_frame import FRAMED, LOOK, _call, _hub
from vam_mcp.router import HubToolError, hub_tool_definitions


def _rows(head: bool = True, headroom: bool = True, blocker: str | None = None) -> list[Any]:
    rows: list[dict[str, Any]] = [
        {"part": "head", "visible": "true" if head else "false", "inFrame": "true"},
        {"part": "chest", "visible": "true", "inFrame": "true"},
        {
            "part": "headroom",
            "visible": "true" if headroom else "false",
            "inFrame": "true" if headroom else "false",
        },
    ]
    if blocker:
        rows[0]["blockedByAtom"] = blocker
    return rows


async def test_the_recipe_sweeps_yaw_for_a_clear_front() -> None:
    hub, _t, order = _hub()
    await _call(hub, {**LOOK, "frame": True})
    assert order[0][1]["autoSearch"] is True


@pytest.mark.parametrize(("head", "headroom"), [(False, True), (True, False), (False, False)])
async def test_a_framing_that_cannot_see_her_head_stores_nothing(
    head: bool, headroom: bool
) -> None:
    blocked = {**FRAMED, "allVisible": "false", "keyPoints": _rows(head, headroom, "Room")}
    hub, _t, order = _hub(framed=blocked)
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, "frame": True})
    assert err.value.category == "precondition_failed"
    text = str(err.value)
    assert "head" in text and "Room" in text and "ignore" in text
    assert "nothing was saved" in text and "view was put back" in text
    assert [op for op, _a in order] == ["camera", "camera"]
    assert order[-1][1] == {"mode": "reset"}


async def test_a_framing_that_sees_the_head_but_not_the_legs_still_saves() -> None:
    partly = {**FRAMED, "allVisible": "false", "visibleKeyPoints": "2", "keyPoints": _rows()}
    hub, _t, order = _hub(framed=partly)
    content = await _call(hub, {**LOOK, "frame": True})
    assert "save_look" in [op for op, _a in order]
    assert "framingWarning" in content


async def test_ignore_and_subjects_go_to_the_camera_only() -> None:
    hub, _t, order = _hub()
    await _call(
        hub, {**LOOK, "frame": True, "ignore": ["Room"], "subjects": ["Guy"], "settle": 0.01}
    )
    camera = order[0][1]
    assert camera["ignore"] == ["Room"] and camera["subjects"] == ["Guy"]
    assert "settle" not in camera
    saved = order[1][1]
    for key in ("ignore", "subjects", "settle", "frame"):
        assert key not in saved


@pytest.mark.parametrize(
    "extra",
    [{"ignore": ["Room"]}, {"subjects": ["Guy"]}, {"settle": 1}, {"frame": False, "settle": 1}],
)
async def test_the_framing_arguments_without_frame_are_refused(extra: dict[str, Any]) -> None:
    hub, _t, order = _hub()
    with pytest.raises(HubToolError) as err:
        await _call(hub, {**LOOK, **extra})
    assert err.value.category == "bad_request" and "frame" in str(err.value)
    assert order == []


@pytest.mark.parametrize("settle", [-1, 31, float("nan"), "2"])
async def test_a_settle_outside_0_to_30_seconds_is_refused(settle: Any) -> None:
    hub, _t, order = _hub()
    with pytest.raises(HubToolError):
        await _call(hub, {**LOOK, "frame": True, "settle": settle})
    assert order == []


async def test_settle_waits_between_the_framing_and_the_save(monkeypatch: Any) -> None:
    import asyncio

    waited: list[float] = []
    real = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)
        await real(0)

    monkeypatch.setattr("vam_mcp.core_tools.asyncio.sleep", fake_sleep)
    hub, _t, order = _hub()
    await _call(hub, {**LOOK, "frame": True, "settle": 2.5})
    assert 2.5 in waited
    assert [op for op, _a in order] == ["camera", "save_look", "camera"]


async def test_a_search_that_ended_behind_her_still_saves_and_warns() -> None:
    behind = {
        **FRAMED,
        "keyPoints": _rows(),
        "autoSearched": "true",
        "yaw": "330",
        "facingYaw": "180",
    }
    hub, _t, _order = _hub(framed=behind)
    content = await _call(hub, {**LOOK, "frame": True})
    assert "behind" in content["framingWarning"]
    assert content["framing"]["autoSearched"] == "true"


async def test_a_search_that_stayed_near_her_front_does_not_warn() -> None:
    near = {
        **FRAMED,
        "keyPoints": _rows(),
        "autoSearched": "true",
        "yaw": "210",
        "facingYaw": "180",
    }
    hub, _t, _order = _hub(framed=near)
    content = await _call(hub, {**LOOK, "frame": True})
    assert "framingWarning" not in content


def test_the_save_schema_offers_the_framing_companions() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    props = defs["vam_core_save"].input_schema["properties"]
    assert props["ignore"]["type"] == "array" and props["subjects"]["type"] == "array"
    assert props["settle"]["maximum"] == 30 and props["settle"]["minimum"] == 0
