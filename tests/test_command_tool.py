# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-7 + P1-4 (audit 03 rank 4/1; D-039): `vam_core_command`, one tool over an allow-list.

Selection, exiting isolate-edit, renaming and re-parenting an atom, each a VaM method wrapped and
verified by effect in the bridge. Here: a reversible MUTATE (takes the lease, needs no arm), the
schema allows exactly the listed commands, and a call reaches the wire op unchanged.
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
        "reset_physics",  # P1-7 (b)
        "show_hidden_atoms",  # P1-7 (b)
        "select_target",  # G-018: answer VaM's active sphere pick
    }


def test_select_target_is_described_with_its_limits() -> None:
    # G-018: an agent must learn from the description alone that it answers an ACTIVE pick, and
    # that the VR-grab modes are not answerable -- otherwise it tries and reads the refusal.
    definition = _definition()
    assert "select_target" in definition.description  # type: ignore[attr-defined]
    command = definition.input_schema["properties"]["command"]  # type: ignore[attr-defined]
    assert "VR" in command["description"]
    # Review of G-018: VaM's HeadPossess aligns the rig, so the user's view jumps -- disclosed.
    assert "MOVES THE VIEW" in command["description"]


def test_get_state_publishes_the_select_mode() -> None:
    state = next(d for d in core_tool_definitions() if d.name == "vam_core_get_state")
    assert state.output_schema is not None
    assert state.output_schema["properties"]["selectMode"]["type"] == "string"


def test_the_P1_7b_commands_carry_their_arguments() -> None:
    # Bounds are the bridge's (1-600 frames); the hub must accept the names so they reach it.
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
