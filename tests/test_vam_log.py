# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM's in-app Message Log and Error Log, readable by agents (owner, 2026-11-12; audit 03 rank 5).

The bridge op reads the two strings VaM's own panels display. Here: the published tool is a pure
READ, its arguments are the ones the bridge honours, and a call reaches the wire op unchanged.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher, core_tool_definitions
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NAME = "vam_core_vam_log"


def _definition() -> Any:
    return next(d for d in core_tool_definitions() if d.name == NAME)


def test_it_is_a_read_that_writes_nothing() -> None:
    spec = CORE_TOOLS[NAME]
    assert spec.wire_tool == "vam_log"
    assert spec.op_class is OpClass.READ
    assert spec.declared is PermissionClass.READ
    assert spec.writes is False
    assert spec.required == ()
    assert set(spec.optional) == {"which", "limit", "afterErrorCount", "afterMessageCount"}


def test_the_schema_bounds_its_arguments() -> None:
    props = _definition().input_schema["properties"]
    assert props["which"]["enum"] == ["errors", "messages", "both"]
    assert props["limit"]["maximum"] == 500


def test_the_description_names_the_reload_use() -> None:
    # The motivating case: a plugin reload whose compile error only the Error Log shows.
    text = _definition().description.lower()
    assert "error log" in text and "reload" in text


async def test_a_call_reaches_the_wire_op_with_its_arguments() -> None:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        seen.append(args)
        return VamResponse(ok=True, content={"errorCount": 0, "messageCount": 0})

    t.on_call("vam_log", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", NAME, {"which": "errors", "afterErrorCount": 3})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert seen == [{"which": "errors", "afterErrorCount": 3}]
