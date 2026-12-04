# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-10 (audit 02 I3a; D-039): `vam_core_get_state`, ONE read for VaM's session state.

It is the missing "get" half of game_mode, scene_stop/scene_play, ui_activate/ui_close and the
selection. Here: it is a pure READ with no arguments, it reaches the wire op, and it does not need
the lease (reads never do).
"""

from __future__ import annotations

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher, core_tool_definitions
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NAME = "vam_core_get_state"


def test_it_is_a_read_with_no_arguments() -> None:
    spec = CORE_TOOLS[NAME]
    assert spec.wire_tool == "get_state"
    assert spec.op_class is OpClass.READ
    assert spec.declared is PermissionClass.READ
    assert spec.writes is False
    assert spec.required == () and spec.optional == ()
    d = next(d for d in core_tool_definitions() if d.name == NAME)
    assert d.input_schema["properties"] == {}
    assert d.input_schema.get("additionalProperties") is False


def test_the_description_says_what_it_reads() -> None:
    d = next(d for d in core_tool_definitions() if d.name == NAME)
    text = d.description.lower()
    for word in ("mode", "frozen", "panel", "selection"):
        assert word in text, word


async def test_a_call_reaches_the_wire_op() -> None:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        seen.append(args)
        return VamResponse(ok=True, content={"gameMode": "play"})

    t.on_call("get_state", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", NAME, {})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert seen == [{}]
