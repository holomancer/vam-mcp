# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`list_body_parts`: the hub half, and the tool DESCRIPTIONS that send an agent to it.

The read is the plugin's job and is tested there (`tests/csharp/ListBodyPartsTests.cs`). What is
asserted here is the tool's shape, and the descriptions of this tool, `get_transform` and
`set_transform`. `get_transform` does exactly what it promises, but a control handle is not the body
part, and an agent that is not told so will reasonably take one for the other.

The description is what an agent reads before it chooses a tool, so these tests pin the sentences
that steer it.
"""

from __future__ import annotations

from collections.abc import Awaitable

from vam_mcp.core_tools import (
    CORE_TOOLS,
    CoreDispatcher,
    CoreToolError,
    core_tool_definitions,
    validate_args,
)
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _make(transport: MockVamTransport) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=transport, queue=queue, policy=PolicyEngine(), now=lambda: NOW)
    return disp, queue


async def _run(coro: Awaitable[VamResponse], queue: SerialOpQueue) -> VamResponse:
    try:
        return await coro
    finally:
        await queue.aclose()


def test_it_is_a_plain_READ_with_no_write_target() -> None:
    spec = CORE_TOOLS["vam_core_list_body_parts"]
    assert spec.op_class is OpClass.READ
    assert spec.declared is PermissionClass.READ
    assert spec.writes is False
    assert spec.audio_gated is False
    assert spec.wire_tool == "list_body_parts"


async def test_the_arguments_reach_the_wire_tool_unchanged() -> None:
    t = MockVamTransport()
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        calls.append(args)
        return VamResponse(ok=True, content={"parts": [], "total": 0})

    t.on_call("list_body_parts", handler)
    disp, queue = _make(t)
    near = {"x": 0.324, "y": 4.958, "z": 0.174}
    res = await _run(
        disp.dispatch(
            "p", "c", "vam_core_list_body_parts", {"atom": "Man", "near": near, "limit": 5}
        ),
        queue,
    )
    assert res.ok
    assert calls == [{"atom": "Man", "near": near, "limit": 5}]


def test_an_undeclared_argument_is_rejected() -> None:
    assert validate_args(
        "vam_core_list_body_parts", {"atom": "P", "keyword": "hand"}
    ).wire_tool == ("list_body_parts")
    try:
        validate_args("vam_core_list_body_parts", {"atom": "P", "set": "0,1,0"})
    except CoreToolError:
        return
    raise AssertionError("an undeclared argument was accepted on a READ tool")


def test_near_is_published_as_a_VEC3_OBJECT_not_a_string() -> None:
    # The plugin parses `near` with TryVec3, which reads x/y/z KEYS. Publishing it as a string would
    # produce a schema that validates something the bridge silently ignores: the caller would get an
    # unranked list back and no error.
    defs = {d.name: d for d in core_tool_definitions()}
    near = defs["vam_core_list_body_parts"].input_schema["properties"]["near"]
    assert near["type"] == "object"
    assert set(near["properties"]) == {"x", "y", "z"}
    assert near["required"] == ["x", "y", "z"]


# --- what the descriptions say --------------------------------------------------------------------


def test_get_transform_says_a_handle_is_NOT_the_body_part() -> None:
    """Two control handles can sit 2 mm apart while the bodies they drive are far from touching.

    The reply cannot show that, so the description says what a handle is and names the tool that
    lists where the body parts are.
    """
    defs = {d.name: d for d in core_tool_definitions()}
    desc = defs["vam_core_get_transform"].description
    assert "JOINT CENTRE" in desc
    assert "vam_core_list_body_parts" in desc, "it must name the tool to use instead"
    assert "scale" in desc, "the offset grows with scale -- that is when it bites"


def test_set_transform_warns_that_a_PHYSICS_DRIVEN_target_does_not_converge() -> None:
    # Aligning to a controller whose positionState is Off MOVES the target, so a measured correction
    # can open the gap it was meant to close. `held=true` is honest about where this controller went
    # and cannot know the target left.
    defs = {d.name: d for d in core_tool_definitions()}
    desc = defs["vam_core_set_transform"].description
    assert "PHYSICS-DRIVEN TARGET" in desc
    assert "positionState On" in desc, "the remediation must be named, not implied"


def test_the_description_tells_an_agent_when_to_reach_for_it() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    desc = defs["vam_core_list_body_parts"].description
    assert "a name ending in Control is a handle's own" in desc
    assert "unsupported" in desc, "the non-Person case is part of the contract, not a surprise"


# --- the frame of a position delta ----------------------------------------------------------------


def test_set_transform_publishes_deltaSpace_as_a_THREE_WAY_enum() -> None:
    """A boolean would only move the guessing.

    On a Person lying down, a WORLD +Y delta meant to "raise the feet" does not move the legs along
    the body's own up, and a turned body swaps left and right. WHICH FRAME is the ambiguity, so the
    frames are named. 'atom' (the Person's own) is a different answer from 'controller' (the
    handle's own), so one flag could not cover it.
    """
    defs = {d.name: d for d in core_tool_definitions()}
    prop = defs["vam_core_set_transform"].input_schema["properties"]["deltaSpace"]
    assert prop["enum"] == ["world", "atom", "controller"]
    assert "default" in prop["description"].lower()
    assert "rotated body" in prop["description"]


def test_deltaSpace_is_accepted_and_deltaPosition_says_which_frame_it_is_in() -> None:
    spec = CORE_TOOLS["vam_core_set_transform"]
    assert "deltaSpace" in spec.optional
    defs = {d.name: d for d in core_tool_definitions()}
    delta = defs["vam_core_set_transform"].input_schema["properties"]["deltaPosition"]
    # "Relative offset" alone would be true and silent about the frame, and a caller would apply
    # world axes to a face-down body.
    assert "WORLD by default" in delta["description"]


def test_world_is_the_DEFAULT_frame() -> None:
    # A caller that names no frame gets world axes: any other default would change what its deltas
    # mean.
    defs = {d.name: d for d in core_tool_definitions()}
    prop = defs["vam_core_set_transform"].input_schema["properties"]["deltaSpace"]
    assert prop["enum"][0] == "world"
    assert "'world' (default)" in prop["description"]
