# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P7-07 hub side: `vam_core_pose_apply` -- one call, N targets, EVERY target authorized.

A whole-pose call carries many writes through one wire frame. D-033 refused a general sequencer
because a script op would carry several writes past the gates each is meant to pass on its own; this
tool exists anyway (spring averaging makes one-at-a-time writes produce the WRONG pose), so the hub
authorizes every controller and every param through the `_authorize_op` the single-op tools use,
before anything is sent. One denial refuses the whole call.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_core_tools import _counting, _make
from vam_mcp.core_tools import CORE_TOOLS, CoreToolError
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.policy import WriteTarget
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing import MockVamTransport

TOOL = "vam_core_pose_apply"


def _pose(**extra: Any) -> dict[str, Any]:
    return {
        "atom": "Person",
        "controllers": [
            {"controller": "control", "position": {"x": 0, "y": 0, "z": 1}},
            {
                "controller": "lHandControl",
                "position": {"x": 0.2, "y": 1.1, "z": 0.3},
                "frame": "atom",
            },
        ],
        **extra,
    }


async def _dispatch(args: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    t = MockVamTransport()
    calls = _counting(t, "pose_apply", content={"applied": 2})
    disp, queue = _make(t)
    try:
        resp = await disp.dispatch("p", "c", TOOL, args)
    finally:
        await queue.aclose()
    return resp, calls


class TestPublished:
    def test_a_MUTATE_tool_over_its_own_SLOW_wire_op(self) -> None:
        spec = CORE_TOOLS[TOOL]
        assert spec.wire_tool == "pose_apply"
        assert spec.op_class is OpClass.SLOW
        published = {d.name: d.permission for d in hub_tool_definitions()}
        assert published[TOOL] is PermissionClass.MUTATE


class TestShape:
    async def test_the_schema_takes_the_same_xyz_object_as_set_transform(self) -> None:
        schemas = {d.name: d.input_schema for d in hub_tool_definitions()}
        item = schemas[TOOL]["properties"]["controllers"]["items"]["properties"]
        transform = schemas["vam_core_set_transform"]["properties"]["position"]
        for key in ("position", "rotation"):
            assert item[key]["type"] == transform["type"] == "object"
            assert item[key]["required"] == ["x", "y", "z"]

    async def test_a_one_second_settle_is_accepted(self) -> None:
        resp, _ = await _dispatch(_pose(settleSeconds=1))
        assert resp.ok, resp

    async def test_vectors_reach_the_wire_as_xyz_objects(self) -> None:
        resp, calls = await _dispatch(_pose())
        assert resp.ok, resp
        sent = calls[0]["controllers"]
        assert sent[0]["position"] == {"x": 0, "y": 0, "z": 1}
        assert sent[1]["position"] == {"x": 0.2, "y": 1.1, "z": 0.3}
        assert sent[1]["frame"] == "atom"

    @pytest.mark.parametrize(
        "bad",
        [
            # Live finding F2: ONE vector shape across the tools -- {x,y,z}, as set_transform,
            # camera and add_atom take. The list form is refused, not silently accepted as a second
            # dialect (the old "object = silent no-op" trap belonged to ClaudeBridge, not vam-mcp).
            {"controller": "control", "position": [0, 0, 1]},
            {"controller": "control", "position": {"x": 0, "y": 0}},
            {"controller": "control", "position": {"x": 0, "y": "a", "z": 1}},
            {"controller": "control", "position": {"x": 0, "y": True, "z": 1}},
            {"controller": "control", "position": {"x": 0, "y": 0, "z": 1, "w": 1}},
            {"controller": "", "position": {"x": 0, "y": 0, "z": 1}},
            {"controller": "control", "frame": "screen"},
            {"position": {"x": 0, "y": 0, "z": 1}},
        ],
    )
    async def test_a_malformed_controller_entry_is_a_caller_error(
        self, bad: dict[str, Any]
    ) -> None:
        with pytest.raises(CoreToolError):
            await _dispatch({"atom": "Person", "controllers": [bad]})

    async def test_the_caps_hold(self) -> None:
        with pytest.raises(CoreToolError):
            await _dispatch({"atom": "Person", "controllers": [{"controller": "c"}] * 65})
        params = [{"storable": "s", "param": "p", "value": 1}] * 129
        with pytest.raises(CoreToolError):
            await _dispatch({"atom": "Person", "params": params})


class TestHoldSpringsRideInParams:
    async def test_a_controller_hold_spring_is_an_ordinary_param(self) -> None:
        # A controller's springs are params on its own storable (live via set_param, 2026-10-09):
        # chestControl.holdRotationSpring 1000 took a lone 15 deg lean from 20% to 65% achieved.
        spring = {"storable": "chestControl", "param": "holdRotationSpring", "value": 1000}
        resp, calls = await _dispatch(_pose(params=[spring]))
        assert resp.ok, resp
        assert calls[0]["params"] == [spring]

    def test_the_description_TELLS_agents_springs_go_in_params(self) -> None:
        text = {d.name: d.description for d in hub_tool_definitions()}[TOOL]
        assert "spring" in text.lower()


class TestOptionsAreTypedNotSilentlyIgnored:
    """Review of P7-07: a mistyped option was silently ignored (ground:true did nothing)."""

    @pytest.mark.parametrize(
        "extra",
        [
            {"ground": True},
            {"ground": {"y": "floor"}},
            {"ground": {"z": 0}},
            {"freeze": "yes"},
            {"collisionOff": 1},
            {"settleSeconds": 0},
            # Live finding F5: settled needs a 1 s quiet window, so a shorter ceiling never settles.
            {"settleSeconds": 0.5},
            {"settleSeconds": 25},
            {"settleSeconds": "3"},
            {"params": [{"storable": "s", "param": "p", "value": {"nested": 1}}]},
        ],
    )
    async def test_a_mistyped_option_is_a_caller_error(self, extra: dict[str, Any]) -> None:
        with pytest.raises(CoreToolError):
            await _dispatch(_pose(**extra))

    async def test_a_duplicate_controller_is_a_caller_error(self) -> None:
        dup = {"controller": "control", "position": {"x": 0, "y": 0, "z": 1}}
        with pytest.raises(CoreToolError):
            await _dispatch({"atom": "Person", "controllers": [dup, dup]})


class TestEveryTargetIsAuthorized:
    async def test_GROUND_authorizes_the_root_it_will_move(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Grounding writes the root's transform even when the root is not in the list.
        seen: list[WriteTarget | None] = []
        t = MockVamTransport()
        _counting(t, "pose_apply", content={})
        disp, queue = _make(t)
        real = disp._authorize_op

        def spy(principal: str, **kw: Any) -> Any:
            seen.append(kw["target"])
            return real(principal, **kw)

        monkeypatch.setattr(disp, "_authorize_op", spy)
        try:
            await disp.dispatch("p", "c", TOOL, {"atom": "Person", "ground": {}})
        finally:
            await queue.aclose()
        assert WriteTarget(storable="control", param="transform") in seen

    async def test_the_BATCH_path_refuses_a_pose(self) -> None:
        # dispatch_batch authorizes per CALL, not per target inside one: it must never carry a pose.
        t = MockVamTransport()
        calls = _counting(t, "pose_apply", content={})
        disp, queue = _make(t)
        try:
            with pytest.raises(CoreToolError):
                await disp.dispatch_batch("p", "c", TOOL, [_pose(), _pose()])
        finally:
            await queue.aclose()
        assert calls == []

    async def test_each_controller_and_param_goes_through_authorize_op(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[tuple[WriteTarget | None, bool]] = []
        t = MockVamTransport()
        _counting(t, "pose_apply", content={})
        disp, queue = _make(t)
        real = disp._authorize_op

        def spy(principal: str, **kw: Any) -> Any:
            seen.append((kw["target"], kw["audio_gated"]))
            return real(principal, **kw)

        monkeypatch.setattr(disp, "_authorize_op", spy)
        args = _pose(
            params=[{"storable": "LeftHandFingerControl", "param": "indexBend", "value": 40}]
        )
        try:
            await disp.dispatch("p", "c", TOOL, args)
        finally:
            await queue.aclose()
        assert (WriteTarget(storable="control", param="transform"), False) in seen
        assert (WriteTarget(storable="lHandControl", param="transform"), False) in seen
        # A param is audio-gated exactly as set_param is.
        assert (WriteTarget(storable="LeftHandFingerControl", param="indexBend"), True) in seen

    @pytest.mark.parametrize(
        "param",
        [
            {
                "storable": "UserPreferences",
                "param": "enablePlugins",
                "value": True,
            },  # root of trust
        ],
    )
    async def test_ONE_refused_param_refuses_the_WHOLE_pose_and_nothing_is_sent(
        self, param: dict[str, Any]
    ) -> None:
        resp, calls = await _dispatch(_pose(params=[param]))
        assert not resp.ok
        assert calls == []

    @pytest.mark.parametrize(
        "param",
        [
            {"storable": "Audio", "param": "masterVolume", "value": 0.9},
            {"storable": "HeadAudioSource", "param": "unmute", "value": True},
        ],
    )
    async def test_an_audio_param_is_LEFT_OUT_and_the_rest_of_the_pose_applies(
        self, param: dict[str, Any]
    ) -> None:
        # Refusal audit phase 4 (#45, INFORM): the controllers move; the audio output-state param
        # is left as it was and named in the reply, with the tool that sets it (D-048).
        resp, calls = await _dispatch(_pose(params=[param]))
        assert resp.ok, resp.error
        assert len(calls) == 1 and calls[0]["params"] == []
        assert isinstance(resp.content, dict)
        assert resp.content["skippedAudioOutput"] == [f"{param['storable']}.{param['param']}"]
