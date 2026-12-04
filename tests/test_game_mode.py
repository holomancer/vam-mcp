# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-014: switch VaM between Play and Edit mode (Edit adds toolbar columns and edit-only panels).

The bridge op wraps VaM's own ``SuperController.gameMode`` setter and reads the mode back. Here:
the published tool's class, its argument, and that a call reaches the wire op unchanged.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.tools import records
from vam_mcp.transport import VamResponse

NAME = "vam_core_game_mode"


def _definition() -> Any:
    # game_mode is a member of vam_core_set_mode since Task 10: its own (unpublished) record.
    return records()[NAME].definition


def test_it_is_a_MUTATE_write_with_a_pinned_target() -> None:
    # It changes VaM's state (and, with auto-freeze on, whether animation runs), so it takes the
    # lease like scene_stop does -- and its target is a literal, so no argument can aim it
    # elsewhere.
    spec = CORE_TOOLS[NAME]
    assert spec.wire_tool == "game_mode"
    assert spec.op_class is OpClass.MUTATE
    assert spec.declared is PermissionClass.MUTATE
    assert spec.writes is True
    assert spec.required == ("mode",)
    assert spec.target_storable_literal == "scene"
    assert spec.target_param_literal == "gameMode"


def test_the_schema_allows_exactly_play_and_edit() -> None:
    schema = _definition().input_schema
    assert schema["properties"]["mode"]["enum"] == ["play", "edit"]
    assert schema["additionalProperties"] is False


def test_the_description_warns_that_play_can_unfreeze_animation() -> None:
    # VaM's setter, with auto-freeze on, unfreezes on the way to Play -- undoing a scene_stop.
    text = _definition().description.lower()
    assert "unfreeze" in text and "scene_stop" in text


async def test_a_call_reaches_the_game_mode_wire_op_with_the_mode() -> None:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        seen.append(args)
        return VamResponse(ok=True, content={"mode": "edit"})

    t.on_call("game_mode", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", NAME, {"mode": "edit"})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert seen == [{"mode": "edit"}]
