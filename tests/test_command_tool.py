# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam_core_command`, one tool over an allow-list.

Selection and the sphere pick, exiting isolate-edit, renaming and re-parenting an atom, a physics
reset and showing hidden atoms: each wraps a VaM method, and the bridge checks the effect or says
`verified: false`. Here: a reversible MUTATE (takes the lease, needs no client
gate), the schema allows exactly the listed commands, and a call reaches the wire op unchanged.
"""

from __future__ import annotations

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher, core_tool_definitions
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NAME = "vam_core_command"


def _definition() -> object:
    return next(d for d in core_tool_definitions() if d.name == NAME)


def test_it_is_a_reversible_mutate() -> None:
    spec = CORE_TOOLS[NAME]
    assert spec.wire_tool == "command"
    assert spec.op_class is OpClass.MUTATE
    assert spec.declared is PermissionClass.MUTATE
    assert spec.required == ("command",)


def test_the_schema_allows_exactly_the_wrapped_commands() -> None:
    props = _definition().input_schema["properties"]  # type: ignore[attr-defined]
    assert set(props["command"]["enum"]) == {
        "select",
        "clear_selection",
        "exit_isolate_edit",
        "rename_atom",
        "set_parent",
        "reset_physics",
        "show_hidden_atoms",
        "select_target",  # answers VaM's active sphere pick
    }


def test_select_target_is_described_with_its_limits() -> None:
    # An agent must learn from the description alone that it answers an ACTIVE pick, and
    # that the VR-grab modes are not answerable -- otherwise it tries and reads the refusal.
    definition = _definition()
    assert "select_target" in definition.description  # type: ignore[attr-defined]
    command = definition.input_schema["properties"]["command"]  # type: ignore[attr-defined]
    assert "VR" in command["description"]
    # VaM's HeadPossess aligns the rig, so the user's view jumps -- disclosed.
    assert "MOVES THE VIEW" in command["description"]


def test_get_state_publishes_the_select_mode() -> None:
    state = next(d for d in core_tool_definitions() if d.name == "vam_core_get_state")
    assert state.output_schema is not None
    assert state.output_schema["properties"]["selectMode"]["type"] == "string"


def test_the_frames_and_on_commands_carry_their_arguments() -> None:
    # The schema and the bridge both bound frames to 1-600; the hub must accept the names so they
    # reach it.
    props = _definition().input_schema["properties"]  # type: ignore[attr-defined]
    assert props["frames"]["type"] == "integer"
    assert props["on"]["type"] == "boolean"
    assert {"frames", "on"} <= set(CORE_TOOLS[NAME].optional)


async def test_a_call_reaches_the_wire_op() -> None:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        seen.append(args)
        return VamResponse(ok=True, content={"selection": {"atom": "Goth"}})

    t.on_call("command", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", NAME, {"command": "select", "atom": "Goth"})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert seen == [{"command": "select", "atom": "Goth"}]
