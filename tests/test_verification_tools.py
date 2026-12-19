# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The verification primitives, hub side.

Each is ONE question with its own CORE_TOOLS entry, though some are published together as one tool
(vam_core_watch, vam_core_capture). Several share the bridge's `sample` op, so the hub pins which
question reaches the plugin: the wire `mode` is the hub's, never something the caller can rewrite.
The plugin-side behaviour is tested against the stub world in `tests/csharp/`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_core_tools import _counting, _make
from tests.test_lease_gate import Rig
from vam_mcp.core_tools import CORE_TOOLS, CoreToolError, validate_args
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools import records
from vam_mcp.tools.merges import member_of


def _published(name: str) -> PermissionClass:
    """The class `name` is published with; a merged tool's member is published as its merged tool
    (vam_core_watch for the waits and watch_hold)."""
    found = member_of(name)
    return {d.name: d.permission for d in hub_tool_definitions()}[found[0] if found else name]


class TestWaitUntil:
    def test_it_is_a_published_READ_over_the_sample_op(self) -> None:
        spec = CORE_TOOLS["vam_core_wait_until"]
        assert spec.wire_tool == "sample"
        assert spec.op_class is OpClass.SLOW and spec.writes is False
        assert _published("vam_core_wait_until") is PermissionClass.READ

    def test_op_and_value_are_REQUIRED(self) -> None:
        with pytest.raises(CoreToolError):
            validate_args("vam_core_wait_until", {"atom": "Person", "value": 1})
        with pytest.raises(CoreToolError):
            validate_args("vam_core_wait_until", {"atom": "Person", "op": "ge"})

    def test_a_caller_CANNOT_rewrite_the_mode(self) -> None:
        # The question is the TOOL's: an agent that sent mode=window through wait_until would get a
        # sample back while believing it had waited.
        with pytest.raises(CoreToolError):
            validate_args(
                "vam_core_wait_until", {"atom": "Person", "op": "ge", "value": 1, "mode": "window"}
            )

    async def test_the_mode_actually_REACHES_THE_WIRE(self) -> None:
        t = MockVamTransport()
        calls = _counting(t, "sample", content={"met": True})
        disp, queue = _make(t)
        try:
            await disp.dispatch(
                "p",
                "c",
                "vam_core_wait_until",
                {"atom": "Person", "storable": "s", "param": "x", "op": "ge", "value": 1},
            )
        finally:
            await queue.aclose()
        assert calls and calls[0].get("mode") == "until"
        assert calls[0].get("op") == "ge"


def _schema(name: str) -> dict[str, object]:
    """`name`'s own schema. A merged tool's member is checked by ITS schema, so a per-mode
    regression cannot hide in the union; the published union must carry its arguments too."""
    published = {d.name: d.input_schema for d in hub_tool_definitions()}
    found = member_of(name)
    if found is None:
        return published[name]
    own: dict[str, object] = records()[name].definition.input_schema
    union = published[found[0]]["properties"]
    assert set(own["properties"]) <= set(union)  # type: ignore[call-overload]
    return own


class TestHonestVerdicts:
    """What an agent needs so that a verdict agrees with its own numbers: a noise floor, the
    simulated clock, and descriptions that say when a result is not proof."""

    async def test_sample_PUBLISHES_and_FORWARDS_a_noise_floor(self) -> None:
        assert "noiseFloor" in _schema("vam_core_sample")["properties"]  # type: ignore[operator]
        t = MockVamTransport()
        calls = _counting(t, "sample", content={})
        disp, queue = _make(t)
        try:
            await disp.dispatch(
                "p",
                "c",
                "vam_core_sample",
                {"atom": "Person", "storable": "s", "param": "x", "noiseFloor": 0.002},
            )
        finally:
            await queue.aclose()
        assert calls and float(str(calls[0]["noiseFloor"])) == 0.002

    @pytest.mark.parametrize(
        ("tool", "extra"),
        [
            ("vam_core_sample", {}),
            ("vam_core_wait_until_stable", {"tolerance": 0.001}),
            ("vam_core_wait_until", {"op": "ge", "value": 1}),
        ],
    )
    async def test_every_sampler_PUBLISHES_and_FORWARDS_the_sim_clock(
        self, tool: str, extra: dict[str, object]
    ) -> None:
        # Physics settles in SIMULATED time; a caller must be able to ask for that clock.
        assert "clock" in _schema(tool)["properties"]  # type: ignore[operator]
        t = MockVamTransport()
        calls = _counting(t, "sample", content={})
        disp, queue = _make(t)
        try:
            await disp.dispatch(
                "p",
                "c",
                tool,
                {"atom": "Person", "storable": "s", "param": "x", "clock": "sim"} | extra,
            )
        finally:
            await queue.aclose()
        assert calls and calls[0]["clock"] == "sim"

    def test_set_transform_TELLS_the_agent_a_frozen_body_did_not_move(self) -> None:
        text = {d.name: d.description for d in hub_tool_definitions()}["vam_core_set_transform"]
        assert "frozen" in text.lower() and "targetStored" in text

    def test_the_settle_window_says_it_must_ELAPSE_before_a_verdict(self) -> None:
        props = _schema("vam_core_wait_until_stable")["properties"]
        text = props["settleWindow"]["description"]  # type: ignore[index]
        assert "elapse" in text.lower()


class TestPoseSnapshot:
    """A whole pose in one READ."""

    def test_it_is_a_published_READ_over_its_own_wire_op(self) -> None:
        spec = CORE_TOOLS["vam_core_pose_snapshot"]
        assert spec.wire_tool == "pose_snapshot"
        assert spec.op_class is OpClass.READ and spec.writes is False
        assert _published("vam_core_pose_snapshot") is PermissionClass.READ

    def test_the_atom_is_REQUIRED(self) -> None:
        with pytest.raises(CoreToolError):
            validate_args("vam_core_pose_snapshot", {})

    async def test_it_reaches_the_wire_with_the_atom(self) -> None:
        t = MockVamTransport()
        calls = _counting(t, "pose_snapshot", content={"count": 0})
        disp, queue = _make(t)
        try:
            await disp.dispatch("p", "c", "vam_core_pose_snapshot", {"atom": "Person"})
        finally:
            await queue.aclose()
        assert calls and calls[0]["atom"] == "Person"


class TestWatchHold:
    def test_it_is_a_published_READ_over_the_sample_op_in_HOLD_mode(self) -> None:
        spec = CORE_TOOLS["vam_core_watch_hold"]
        assert spec.wire_tool == "sample"
        assert spec.fixed_args.get("mode") == "hold"
        assert _published("vam_core_watch_hold") is PermissionClass.READ

    def test_expected_and_tolerance_are_REQUIRED(self) -> None:
        with pytest.raises(CoreToolError):
            validate_args(
                "vam_core_watch_hold", {"atom": "P", "controller": "c", "tolerance": 0.01}
            )
        with pytest.raises(CoreToolError):
            validate_args(
                "vam_core_watch_hold", {"atom": "P", "controller": "c", "expected": [0, 0, 0]}
            )

    async def test_a_controller_position_REACHES_THE_WIRE_as_a_list(self) -> None:
        t = MockVamTransport()
        calls = _counting(t, "sample", content={"held": True})
        disp, queue = _make(t)
        try:
            await disp.dispatch(
                "p",
                "c",
                "vam_core_watch_hold",
                {
                    "atom": "P",
                    "controller": "lHandControl",
                    "expected": {"x": 0, "y": 1, "z": 0},
                    "tolerance": 0.01,
                },
            )
        finally:
            await queue.aclose()
        assert calls[0].get("mode") == "hold"
        assert calls[0].get("controller") == "lHandControl"
        assert calls[0].get("expected") == [0, 1, 0]  # the op's own form on the wire


class TestBurst:
    def test_screenshot_accepts_burst_and_every(self) -> None:
        args = validate_args(
            "vam_core_screenshot", {"path": "Saves/vam_mcp/b.jpg", "burst": 4, "every": 2}
        )
        assert args is not None

    def test_the_schema_bounds_the_burst(self) -> None:
        # Published as vam_core_capture (mode view).
        schema = {d.name: d.input_schema for d in hub_tool_definitions()}["vam_core_capture"]
        assert schema["properties"]["burst"]["maximum"] == 16
        assert schema["properties"]["every"]["minimum"] == 1


class TestMarkersAndProbe:
    def test_markers_WRITE_and_the_probe_only_reads(self) -> None:
        assert CORE_TOOLS["vam_core_markers"].writes is True
        assert _published("vam_core_markers") is PermissionClass.MUTATE
        assert CORE_TOOLS["vam_core_pixel_probe"].writes is False
        assert _published("vam_core_pixel_probe") is PermissionClass.READ

    async def test_markers_need_the_LEASE_and_the_probe_does_not(self, tmp_path: Path) -> None:
        # Markers change what the user sees, so another session holding VaM blocks them; reading
        # pixels never does.
        rig = Rig(tmp_path)
        try:
            rig.other_holds()
            with pytest.raises(HubToolError) as ei:
                await rig.call(
                    "vam_core_markers",
                    {"mode": "add", "points": [{"world": {"x": 0, "y": 1, "z": 0}}]},
                )
            assert ei.value.category == "lease_held"
            rig._count("pixel_probe")
            await rig.call("vam_core_pixel_probe", {"points": [{"u": 0.5, "v": 0.5}]})
            assert "pixel_probe" in rig.calls
        finally:
            await rig.queue.aclose()


class TestMeshDelta:
    def test_it_is_a_published_READ_over_its_own_op(self) -> None:
        spec = CORE_TOOLS["vam_core_mesh_delta"]
        assert spec.wire_tool == "mesh_delta"
        assert spec.writes is False
        assert _published("vam_core_mesh_delta") is PermissionClass.READ

    def test_phase_is_REQUIRED(self) -> None:
        with pytest.raises(CoreToolError):
            validate_args("vam_core_mesh_delta", {"atom": "Person"})
        assert validate_args(
            "vam_core_mesh_delta",
            {"atom": "Person", "phase": "after", "nearBodyPart": "lHand", "radius": 0.05},
        )


class TestZoomShot:
    def test_it_is_a_published_READ_over_offscreen_capture(self) -> None:
        spec = CORE_TOOLS["vam_core_zoom_shot"]
        assert spec.wire_tool == "offscreen_capture"
        assert spec.writes is False
        assert _published("vam_core_zoom_shot") is PermissionClass.READ

    async def test_a_path_outside_the_write_scope_never_reaches_VaM(self, tmp_path: Path) -> None:
        # The same outer gate screenshot has: the bridge re-checks, but the hub refuses first.
        from vam_mcp.paths import WriteScope

        t = MockVamTransport()
        calls = _counting(t, "offscreen_capture", content={"path": "x"})
        disp, queue = _make(t)
        disp.write_scope = WriteScope(vam_root=tmp_path)
        try:
            res = await disp.dispatch(
                "p",
                "c",
                "vam_core_zoom_shot",
                {"path": "AddonPackages/x.jpg", "target": {"world": {"x": 0, "y": 1, "z": 0}}},
            )
        finally:
            await queue.aclose()
        assert res.ok is False
        assert res.category == "permission_denied"
        assert calls == []


def test_markers_clear_takes_IDS() -> None:
    # Without 'ids', 'clear' removes every marker. With them the bridge clears just the named ones
    # (and reports any unknown id), so a check can remove only its own.
    validate_args("vam_core_markers", {"mode": "clear", "ids": ["m1", "m2"]})
    schema = {d.name: d for d in hub_tool_definitions()}["vam_core_markers"].input_schema
    assert schema["properties"]["ids"]["items"]["type"] == "string"
    text = {d.name: d for d in hub_tool_definitions()}["vam_core_markers"].description
    assert "or just 'ids'" in text
