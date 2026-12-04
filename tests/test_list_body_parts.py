# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-17 `list_body_parts`: the hub half, and the DOCUMENTATION fix that matters as much.

The read is the plugin's job and is tested there (`tests/csharp/ListBodyPartsTests.cs`). What is
asserted here is the tool's shape -- and, deliberately, the two DESCRIPTIONS. The reported failure
was not caused by a bug in `get_transform`: it did exactly what it promised. It was caused by an
agent reasonably believing a control handle was the body part, because nothing said otherwise.

A tool description is the only thing an agent reads before choosing. Pinning these sentences in a
test is the difference between a lesson recorded and a lesson enforced.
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
            "p", "c", "vam_core_list_body_parts", {"atom": "Giant", "near": near, "limit": 5}
        ),
        queue,
    )
    assert res.ok
    assert calls == [{"atom": "Giant", "near": near, "limit": 5}]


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
    # produce a schema that validates something the bridge silently ignores -- the caller would get
    # an unranked list back and no error. (My first draft of the C# test made exactly that mistake.)
    defs = {d.name: d for d in core_tool_definitions()}
    near = defs["vam_core_list_body_parts"].input_schema["properties"]["near"]
    assert near["type"] == "object"
    assert set(near["properties"]) == {"x", "y", "z"}
    assert near["required"] == ["x", "y", "z"]


# --- the documentation fix ------------------------------------------------------------------------


def test_get_transform_now_says_a_handle_is_NOT_the_body_part() -> None:
    """THE ONE SENTENCE THAT WOULD HAVE PREVENTED THE REPORTED FAILURE.

    An agent aligned two control handles to 2mm and reported success while the bodies were 784mm
    apart. `get_transform` was not wrong -- it was silent about what it returns, and there was no
    other tool to point at.
    """
    defs = {d.name: d for d in core_tool_definitions()}
    desc = defs["vam_core_get_transform"].description
    assert "JOINT CENTRE" in desc
    assert "vam_core_list_body_parts" in desc, "it must name the tool to use instead"
    assert "scale" in desc, "the offset grows with scale -- that is when it bites"


def test_set_transform_warns_that_a_PHYSICS_DRIVEN_target_does_not_converge() -> None:
    # The second finding from the same session: aligning to a controller whose positionState is Off
    # MOVES the target, so a measured correction re-opened a 0.03m gap to 0.73m. `held=true` is
    # honest about where this controller went and cannot know the target left.
    defs = {d.name: d for d in core_tool_definitions()}
    desc = defs["vam_core_set_transform"].description
    assert "PHYSICS-DRIVEN TARGET" in desc
    assert "positionState On" in desc, "the remediation must be named, not implied"


def test_the_new_tool_tells_an_agent_when_to_reach_for_it() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    desc = defs["vam_core_list_body_parts"].description
    assert "not control handles" in desc
    assert "unsupported" in desc, "the non-Person case is part of the contract, not a surprise"


# --- P4-18: the frame of a position delta --------------------------------------------------------


def test_set_transform_publishes_deltaSpace_as_a_THREE_WAY_enum() -> None:
    """A boolean would only have moved the guessing.

    Reported: on a Person at rot (70,180,180) a WORLD +Y "raise the feet" drove the legs backward
    over the spine, and the 180 yaw mirrored left/right. The ambiguity about WHICH FRAME is the bug,
    so the frames are named -- and 'atom' (the person's own) is a different answer from 'controller'
    (the handle's own), which is why one flag could not have covered it.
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
    # The original said only "Relative offset" -- true, and silent about the frame, which is exactly
    # how a caller ends up applying world axes to a face-down body.
    assert "WORLD by default" in delta["description"]


def test_world_remains_the_DEFAULT_so_existing_callers_are_unchanged() -> None:
    # A new frame that silently became the default would rewrite the behaviour of every existing
    # caller -- the opposite of fixing an ambiguity.
    defs = {d.name: d for d in core_tool_definitions()}
    prop = defs["vam_core_set_transform"].input_schema["properties"]["deltaSpace"]
    assert prop["enum"][0] == "world"
    assert "'world' (default)" in prop["description"]
