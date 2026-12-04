# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-1 (a) (audit 01 I4, 02 C3 / sec 3.8): results carry `structuredContent`.

Every result used to be ONE TextContent holding json.dumps(content), so a client had to parse prose
to get fields the hub already had as an object. MCP 2025-11-25 allows structured content AND the
serialised text together ("SHOULD also send the serialized JSON as text"), so adding it breaks no
client: the text block is unchanged and still first.

* success with an object -> structuredContent IS that object;
* success with a scalar (get_param returns a bare value) -> {"result": value}, because structured
  content must be an object;
* an error -> {category, retriable, message, details}: the fields the error TEXT prefix encodes,
  machine-readable (02's fix for the dropped category).

outputSchema is P1-1 (b): the SDK validates a declared schema server-side, so a wrong one turns a
good call into an error -- it is done per tool, not wholesale.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import VamResponse


async def _call(tool: str, args: dict[str, Any], wire: str, reply: VamResponse) -> Any:
    t = MockVamTransport()

    async def handler(_a: dict[str, object]) -> VamResponse:
        return reply

    t.on_call(wire, handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0, registry=registry
    )
    server = build_gated_server(HubRouter(disp, registry), principal="p", client_id="c")
    try:
        async with connect(server) as client:
            return await client.call_tool(tool, args)
    finally:
        await queue.aclose()


@pytest.mark.asyncio
async def test_an_object_result_is_ALSO_structured_content_and_the_text_is_unchanged() -> None:
    reply = {"atom": "Person", "sources": [], "readOnly": True}
    res = await _call(
        "vam_core_audio_info", {"atom": "Person"}, "audio_info", VamResponse(ok=True, content=reply)
    )
    assert res.is_error is False
    assert res.structured_content == reply
    assert res.content[0].type == "text"
    assert json.loads(res.content[0].text) == reply  # back-compat: same JSON text, first


@pytest.mark.asyncio
async def test_a_scalar_result_is_wrapped_because_structured_content_is_an_object() -> None:
    res = await _call(
        "vam_core_get_param",
        {"atom": "P", "storable": "geometry", "param": "scale"},
        "get_param",
        VamResponse(ok=True, content=1.25),
    )
    assert res.structured_content == {"result": 1.25}
    assert json.loads(res.content[0].text) == 1.25


@pytest.mark.asyncio
async def test_an_error_carries_its_category_and_retriable_flag_as_structure() -> None:
    res = await _call(
        "vam_core_get_param",
        {"atom": "P", "storable": "geometry", "param": "nope"},
        "get_param",
        VamResponse(ok=False, error="no float param 'nope'", category="not_found"),
    )
    assert res.is_error is True
    sc = res.structured_content
    assert sc["category"] == "not_found"
    assert sc["retriable"] is False
    assert "nope" in sc["message"]
    assert res.content[0].text.startswith("[not_found; not retriable]")  # text unchanged


@pytest.mark.asyncio
async def test_an_UNKNOWN_tool_is_a_categorised_not_found_not_a_bare_exception() -> None:
    # Found by the stdio transcript once it recorded structure: the router let CoreToolError
    # escape, so the SDK rendered "no such tool" as plain text with no category at all.
    res = await _call("vam_core_nope", {}, "get_param", VamResponse(ok=True, content={}))
    assert res.is_error is True
    assert res.structured_content["category"] == "not_found"
    assert res.content[0].text.startswith("[not_found; not retriable]")


@pytest.mark.asyncio
async def test_every_published_tool_declares_an_object_output_schema() -> None:
    # P1-1 (b): with structured content on every result (above), every tool can promise an object.
    # The SDK then ENFORCES it server-side -- a result that lost its structure fails loudly.
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=MockVamTransport(),
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
    )
    server = build_gated_server(HubRouter(disp, registry), principal="p", client_id="c")
    try:
        async with connect(server) as client:
            tools = (await client.list_tools()).tools
    finally:
        await queue.aclose()
    assert len(tools) > 70
    assert all((t.output_schema or {}).get("type") == "object" for t in tools)


@pytest.mark.asyncio
async def test_results_and_errors_still_pass_once_a_schema_is_declared() -> None:
    ok = await _call(
        "vam_core_get_param",
        {"atom": "P", "storable": "geometry", "param": "scale"},
        "get_param",
        VamResponse(ok=True, content=1.25),
    )
    assert ok.is_error is False and ok.structured_content == {"result": 1.25}
    bad = await _call(
        "vam_core_get_param",
        {"atom": "P", "storable": "geometry", "param": "x"},
        "get_param",
        VamResponse(ok=False, error="no param", category="not_found"),
    )
    assert bad.is_error is True and bad.structured_content["category"] == "not_found"
