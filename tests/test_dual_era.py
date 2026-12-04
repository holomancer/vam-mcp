# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-1 (D-041): the hub's essential behaviour in BOTH protocol eras SDK 2.x serves.

`legacy` is the initialize-handshake era (what Claude Code speaks today); `auto` discovers the
2026-07-28 modern era against an in-process 2.x server. A low-level `Server` gets dual-era serving
for list/call for free (audit 07 sec 1), but an ERROR is where the eras differ most: a raised error
is masked to "Internal server error" on modern connections, so the refusal path is pinned here in
both, with `raise_exceptions=True` so a handler that raises instead of returning fails outright.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp.types import TextContent

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import CAPABILITIES_URI, USAGE_GUIDE_PROMPT, build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import LEGACY, MODERN, connect
from vam_mcp.transport import VamResponse

ERAS = pytest.mark.parametrize("mode", [LEGACY, MODERN])


def _server(reply: VamResponse) -> tuple[Any, SerialOpQueue]:
    t = MockVamTransport()

    async def handler(_a: dict[str, object]) -> VamResponse:
        return reply

    t.on_call("get_param", handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0, registry=registry
    )
    return build_gated_server(HubRouter(disp, registry), principal="p", client_id="c"), queue


GET = {"atom": "Person", "storable": "geometry", "param": "scale"}


@ERAS
async def test_tools_are_listed_with_annotations_and_output_schemas(mode: str) -> None:
    server, queue = _server(VamResponse(ok=True, content=1.0))
    try:
        async with connect(server, mode, raise_exceptions=True) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
    finally:
        await queue.aclose()
    sample = tools["vam_core_watch"]
    assert sample.annotations is not None and sample.annotations.read_only_hint is True
    assert sample.output_schema is not None and "properties" in sample.output_schema


@ERAS
async def test_a_successful_call_carries_text_and_structure(mode: str) -> None:
    server, queue = _server(VamResponse(ok=True, content=1.25))
    try:
        async with connect(server, mode, raise_exceptions=True) as client:
            res = await client.call_tool("vam_core_get_param", GET)
    finally:
        await queue.aclose()
    assert res.is_error is False
    assert res.structured_content == {"result": 1.25}
    assert res.content[0].type == "text"


@ERAS
async def test_a_refusal_is_a_categorised_result_never_a_raised_error(mode: str) -> None:
    server, queue = _server(VamResponse(ok=True, content=1.0))
    try:
        async with connect(server, mode, raise_exceptions=True) as client:
            res = await client.call_tool("vam_core_no_such_tool", {})
    finally:
        await queue.aclose()
    assert res.is_error is True
    assert res.content[0].type == "text"
    assert res.content[0].text.startswith("[not_found;")
    assert res.structured_content is not None and res.structured_content["category"] == "not_found"


@ERAS
async def test_resources_and_the_usage_prompt_are_served(mode: str) -> None:
    server, queue = _server(VamResponse(ok=True, content=1.0))
    try:
        async with connect(server, mode, raise_exceptions=True) as client:
            listed = {str(r.uri) for r in (await client.list_resources()).resources}
            read = await client.read_resource(CAPABILITIES_URI)
            prompt = await client.get_prompt(USAGE_GUIDE_PROMPT)
    finally:
        await queue.aclose()
    assert CAPABILITIES_URI in listed
    assert read.contents and "capabilities" in read.contents[0].text  # type: ignore[union-attr]
    assert prompt.messages and prompt.messages[0].role == "user"


# --- review of P2-1, 2026-11-12 ----------------------------------------------------------


def _raising_server(exc: BaseException) -> tuple[Any, SerialOpQueue]:
    t = MockVamTransport()

    async def handler(_a: dict[str, object]) -> VamResponse:
        raise exc

    t.on_call("get_param", handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0, registry=registry
    )
    return build_gated_server(HubRouter(disp, registry), principal="p", client_id="c"), queue


@ERAS
async def test_an_UNEXPECTED_exception_is_still_a_returned_categorised_result(mode: str) -> None:
    # Review finding 1 (Critical): 1.x's decorator turned ANY exception into an isError result; the
    # 2.x handler caught only the hub's own error types, so a socket reset became a code-0 JSON-RPC
    # error (legacy) or a bare "Internal server error" (modern) -- the message and category lost.
    server, queue = _raising_server(ConnectionResetError("bridge socket reset mid-call"))
    try:
        async with connect(server, mode, raise_exceptions=True) as client:
            res = await client.call_tool("vam_core_get_param", GET)
    finally:
        await queue.aclose()
    assert res.is_error is True
    first = res.content[0]
    assert isinstance(first, TextContent)
    text = first.text
    assert text.startswith("[internal;")
    assert "bridge socket reset mid-call" in text
    assert res.structured_content is not None and res.structured_content["category"] == "internal"
