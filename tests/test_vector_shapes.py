# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""ONE vector shape across the published tool surface -- `{x, y, z}` objects.

With one shape, one tool's output feeds the next without a conversion (list_body_parts and
pose_snapshot report {x,y,z}). The hub validates the object and converts it to whatever the bridge's
wire expects, and a list is refused with the shape to use -- never silently accepted as a second
dialect.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.test_core_tools import _counting, _make
from vam_mcp.core_tools import CORE_TOOLS, CoreToolError
from vam_mcp.paths import WriteScope
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

XYZ = {"x": 0.1, "y": 1.2, "z": -0.3}


def _is_numeric(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    t = schema.get("type")
    kinds = set(t) if isinstance(t, list) else {t}
    return bool(kinds & {"number", "integer"})


def _xyz_lists(schema: Any, path: str = "") -> list[str]:
    """Every property in a JSON schema that LOOKS like a list vector: an array of numbers bounded to
    at most 4 items, or a tuple-style array (`prefixItems` / list `items`) of numbers. Matching only
    the exact `minItems == maxItems == 3` form would let an integer, one-bound or tuple-style vector
    slip past the guard."""
    found: list[str] = []
    if isinstance(schema, dict):
        t = schema.get("type")
        is_array = t == "array" or (isinstance(t, list) and "array" in t)
        items = schema.get("items")
        tuple_items = schema.get("prefixItems") or (items if isinstance(items, list) else None)
        if is_array and (
            (
                _is_numeric(items)
                and 0 < (schema.get("maxItems") or schema.get("minItems") or 99) <= 4
            )
            or (tuple_items and all(_is_numeric(i) for i in tuple_items))
        ):
            found.append(path)
        for key, value in schema.items():
            found += _xyz_lists(value, f"{path}.{key}")
    elif isinstance(schema, list):
        for i, value in enumerate(schema):
            found += _xyz_lists(value, f"{path}[{i}]")
    return found


@pytest.mark.parametrize(
    "offender",
    [
        {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
        {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
        {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 3},
        {"type": "array", "prefixItems": [{"type": "number"}] * 3},
        {"type": "array", "items": [{"type": "number"}] * 3},
    ],
)
def test_the_drift_guard_CATCHES_every_list_vector_form(offender: dict[str, Any]) -> None:
    assert _xyz_lists({"properties": {"v": offender}}) != []


def test_the_drift_guard_leaves_ordinary_number_lists_alone() -> None:
    assert _xyz_lists({"type": "array", "items": {"type": "number"}, "maxItems": 64}) == []


def test_NO_published_tool_takes_an_xyz_LIST() -> None:
    # The symmetric drift guard: a new tool with a list vector fails here, not in an agent's hands.
    offenders = {
        d.name: _xyz_lists(d.input_schema)
        for d in hub_tool_definitions()
        if _xyz_lists(d.input_schema)
    }
    assert offenders == {}


async def _dispatch(
    tool: str, args: dict[str, Any], vam_root: Path | None = None
) -> list[dict[str, Any]]:
    t = MockVamTransport()
    calls = _counting(t, CORE_TOOLS[tool].wire_tool, content={})
    disp, queue = _make(t)
    if vam_root is not None:  # path-taking tools fail closed without a write scope
        disp.write_scope = WriteScope(vam_root=vam_root)
    try:
        await disp.dispatch("p", "c", tool, args)
    finally:
        await queue.aclose()
    return calls


class TestPointsReachTheWireInItsShape:
    async def test_markers(self) -> None:
        calls = await _dispatch("vam_core_markers", {"mode": "add", "points": [{"world": XYZ}]})
        assert calls[0]["points"][0]["world"] == [0.1, 1.2, -0.3]

    async def test_pixel_probe(self) -> None:
        calls = await _dispatch("vam_core_pixel_probe", {"points": [{"world": XYZ}]})
        assert calls[0]["points"][0]["world"] == [0.1, 1.2, -0.3]

    async def test_zoom_shot(self, tmp_path: Path) -> None:
        calls = await _dispatch(
            "vam_core_zoom_shot", {"path": "Saves/x.jpg", "target": {"world": XYZ}}, tmp_path
        )
        assert calls[0]["target"]["world"] == [0.1, 1.2, -0.3]

    async def test_a_body_part_point_passes_untouched(self) -> None:
        calls = await _dispatch(
            "vam_core_pixel_probe", {"points": [{"atom": "Person", "bodyPart": "head"}]}
        )
        assert calls[0]["points"][0] == {"atom": "Person", "bodyPart": "head"}

    async def test_watch_hold_controller_expected(self) -> None:
        calls = await _dispatch(
            "vam_core_watch_hold",
            {"atom": "Person", "controller": "lHandControl", "expected": XYZ, "tolerance": 0.01},
        )
        assert calls[0]["expected"] == [0.1, 1.2, -0.3]

    async def test_watch_hold_param_expected_stays_a_number(self) -> None:
        calls = await _dispatch(
            "vam_core_watch_hold",
            {"atom": "Person", "storable": "s", "param": "p", "expected": 0.5, "tolerance": 0.01},
        )
        assert calls[0]["expected"] == 0.5


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("vam_core_markers", {"mode": "add", "points": [{"world": [0, 1, 0]}]}),
        ("vam_core_pixel_probe", {"points": [{"world": [0, 1, 0]}]}),
        ("vam_core_zoom_shot", {"path": "Saves/x.jpg", "target": {"world": [0, 1, 0]}}),
        (
            "vam_core_watch_hold",
            {"atom": "P", "controller": "c", "expected": [0, 1, 0], "tolerance": 0.01},
        ),
        ("vam_core_pixel_probe", {"points": [{"world": {"x": 0, "y": 1}}]}),
        ("vam_core_pixel_probe", {"points": [{"world": {"x": 0, "y": 1, "z": "2"}}]}),
        ("vam_core_pixel_probe", {"points": [{"world": {"x": 0, "y": True, "z": 2}}]}),
        ("vam_core_pixel_probe", {"points": [{"world": {"x": 0, "y": 1, "z": 2, "w": 3}}]}),
        (
            "vam_core_watch_hold",
            {"atom": "P", "controller": "c", "expected": {"x": 0, "y": 1}, "tolerance": 0.01},
        ),
        # The target decides the shape: a controller is watched against a vector, never a number.
        (
            "vam_core_watch_hold",
            {"atom": "P", "controller": "c", "expected": 0.5, "tolerance": 0.01},
        ),
        ("vam_core_pixel_probe", {"points": [{"world": {"x": float("nan"), "y": 1, "z": 2}}]}),
        ("vam_core_pixel_probe", {"points": [{"world": {"x": float("inf"), "y": 1, "z": 2}}]}),
    ],
)
async def test_a_LIST_or_malformed_vector_is_refused_with_the_shape_to_use(
    tool: str, args: dict[str, Any]
) -> None:
    with pytest.raises(CoreToolError, match=r"\{x, y, z\}"):
        await _dispatch(tool, args)


@pytest.mark.parametrize(
    ("tool", "args", "match"),
    [
        (
            "vam_core_watch_hold",
            {"atom": "P", "storable": "s", "param": "p", "expected": XYZ, "tolerance": 0.01},
            "number",
        ),
        (
            "vam_core_watch_hold",
            {"atom": "P", "storable": "s", "param": "p", "expected": True, "tolerance": 0.01},
            "number",
        ),
        (
            "vam_core_watch_hold",
            {
                "atom": "P",
                "storable": "s",
                "param": "p",
                "expected": float("nan"),
                "tolerance": 0.01,
            },
            "number",
        ),
        (
            "vam_core_watch_hold",
            {
                "atom": "P",
                "storable": "s",
                "param": "p",
                "expected": 1.0,
                "tolerance": float("nan"),
            },
            "tolerance",
        ),
        ("vam_core_pixel_probe", {"points": {"a": {"world": XYZ}}}, "list"),
        ("vam_core_pixel_probe", {"points": ["head"]}, "object"),
        ("vam_core_markers", {"mode": "add", "points": [{"u": 0.5, "v": 0.5}]}, "world"),
        ("vam_core_pixel_probe", {"points": [{"atom": "Person"}]}, "bodyPart"),
    ],
)
async def test_a_malformed_call_is_refused_by_the_hub_with_the_right_shape(
    tool: str, args: dict[str, Any], match: str
) -> None:
    with pytest.raises(CoreToolError, match=match):
        await _dispatch(tool, args)


async def test_zoom_shot_target_must_be_an_object(tmp_path: Path) -> None:
    with pytest.raises(CoreToolError, match="target"):
        await _dispatch("vam_core_zoom_shot", {"path": "Saves/x.jpg", "target": "head"}, tmp_path)


async def test_a_screen_point_stays_valid_for_pixel_probe() -> None:
    calls = await _dispatch("vam_core_pixel_probe", {"points": [{"u": 0.5, "v": 0.5}]})
    assert calls[0]["points"][0] == {"u": 0.5, "v": 0.5}


async def test_the_BATCH_path_prepares_arguments_exactly_as_a_single_call_does() -> None:
    # The vector conversion matters here as much as in a single call: SimpleJSON reads an object
    # positionally, so {z,y,x} on the wire would silently swap axes. One prep function serves both
    # paths.
    t = MockVamTransport()
    calls = _counting(t, "sample", content={})
    disp, queue = _make(t)
    try:
        await disp.dispatch_batch(
            "p",
            "c",
            "vam_core_watch_hold",
            # TWO calls: a single-op batch is routed through dispatch() and would prove nothing.
            [{"atom": "P", "controller": "c", "expected": XYZ, "tolerance": 0.01}] * 2,
        )
    finally:
        await queue.aclose()
    sent = calls[0] if calls else {}
    assert sent.get("expected") == [0.1, 1.2, -0.3]
    assert sent.get("mode") == "hold"  # from the tool's fixed_args


class TestOutputsComeBackInTheSameShape:
    """A vector in a reply has the shape an argument takes, so it can go straight into the next
    call."""

    async def _reply(
        self, tool: str, args: dict[str, Any], content: Any, root: Path | None = None
    ) -> VamResponse:
        t = MockVamTransport()
        _counting(t, CORE_TOOLS[tool].wire_tool, content=content)
        disp, queue = _make(t)
        if root is not None:
            disp.write_scope = WriteScope(vam_root=root)
        try:
            return await disp.dispatch("p", "c", tool, args)
        finally:
            await queue.aclose()

    async def test_markers_position(self) -> None:
        res = await self._reply(
            "vam_core_markers",
            {"mode": "add", "points": [{"world": XYZ}]},
            {"markers": [{"id": "m1", "position": ["0.1", "1.2", "-0.3"]}]},
        )
        assert res.content["markers"][0]["position"] == {"x": 0.1, "y": 1.2, "z": -0.3}

    async def test_pixel_probe_echoes_the_caller_shape(self) -> None:
        res = await self._reply(
            "vam_core_pixel_probe",
            {"points": [{"world": XYZ}]},
            {"points": [{"input": {"world": ["0.1", "1.2", "-0.3"]}, "onScreen": "true"}]},
        )
        assert res.content["points"][0]["input"] == {"world": {"x": 0.1, "y": 1.2, "z": -0.3}}

    async def test_zoom_shot_from_and_target(self, tmp_path: Path) -> None:
        res = await self._reply(
            "vam_core_zoom_shot",
            {"path": "Saves/x.jpg", "target": {"world": XYZ}},
            {"from": ["1", "2", "3"], "target": ["0.1", "1.2", "-0.3"], "path": "Saves/x.jpg"},
            tmp_path,
        )
        assert res.content["from"] == {"x": 1.0, "y": 2.0, "z": 3.0}
        assert res.content["target"] == {"x": 0.1, "y": 1.2, "z": -0.3}

    async def test_zoom_shot_fromLive_is_shaped_like_from(self, tmp_path: Path) -> None:
        # The bridge sends both as lists of strings; one reply must not hold two shapes for the
        # same kind of value.
        res = await self._reply(
            "vam_core_zoom_shot",
            {"path": "Saves/x.jpg", "target": {"world": XYZ}},
            {
                "from": ["0", "1.6", "1.5"],
                "fromLive": ["0.15", "1.6", "1.5"],
                "target": ["0.1", "1.2", "-0.3"],
            },
            tmp_path,
        )
        assert res.content["fromLive"] == {"x": 0.15, "y": 1.6, "z": 1.5}

    async def test_a_REFUSED_zoom_is_shaped_too(self, tmp_path: Path) -> None:
        # A zoom refused for its aim carries from/target in the content the agent reads -- in the
        # same shape as a successful one.
        t = MockVamTransport()

        async def refuse(args: dict[str, Any]) -> VamResponse:
            return VamResponse(
                ok=False,
                content={"from": ["0", "1.6", "1.5"], "target": ["0.1", "1.2", "-0.3"]},
                error="zoom_shot: the camera was NOT aimed at the target",
                category="indeterminate",
            )

        t.on_call(CORE_TOOLS["vam_core_zoom_shot"].wire_tool, refuse)
        disp, queue = _make(t)
        disp.write_scope = WriteScope(vam_root=tmp_path)
        try:
            res = await disp.dispatch(
                "p", "c", "vam_core_zoom_shot", {"path": "Saves/x.jpg", "target": {"world": XYZ}}
            )
        finally:
            await queue.aclose()
        assert not res.ok
        assert res.content["from"] == {"x": 0.0, "y": 1.6, "z": 1.5}
        assert res.content["target"] == {"x": 0.1, "y": 1.2, "z": -0.3}

    async def test_watch_hold_lastValue_for_a_controller(self) -> None:
        res = await self._reply(
            "vam_core_watch_hold",
            {"atom": "P", "controller": "c", "expected": XYZ, "tolerance": 0.01},
            {"lastValue": ["0", "1.272728", "-0.03404905"], "held": "true"},
        )
        assert res.content["lastValue"] == {"x": 0.0, "y": 1.272728, "z": -0.03404905}

    async def test_watch_hold_lastValue_for_a_param_stays_a_number(self) -> None:
        res = await self._reply(
            "vam_core_watch_hold",
            {"atom": "P", "storable": "s", "param": "p", "expected": 0.5, "tolerance": 0.01},
            {"lastValue": "0.5", "held": "true"},
        )
        assert res.content["lastValue"] == "0.5"

    async def test_an_unparseable_vector_is_left_exactly_as_it_was(self, tmp_path: Path) -> None:
        res = await self._reply(
            "vam_core_zoom_shot",
            {"path": "Saves/x.jpg", "target": {"world": XYZ}},
            {"from": ["1", "oops", "3"], "path": "Saves/x.jpg"},
            tmp_path,
        )
        assert res.content["from"] == ["1", "oops", "3"]


def test_every_vector_the_bridge_zoom_sends_is_shaped() -> None:
    # The key list is kept by hand, so read the bridge source: a vector key missing from the list
    # would reach the agent as a list of strings.
    import re

    from vam_mcp.core_tools import ZOOM_VECTOR_KEYS

    src = (Path(__file__).resolve().parents[1] / "bepinex" / "OffscreenOps.cs").read_text(
        encoding="utf-8"
    )
    sent = set(re.findall(r'\["(\w+)"\]\s*=\s*Vec\(', src))
    assert sent, "the pattern found no Vec() keys: update this test with the bridge"
    assert sent <= set(ZOOM_VECTOR_KEYS), sorted(sent - set(ZOOM_VECTOR_KEYS))
