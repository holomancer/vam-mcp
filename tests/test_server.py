"""MCP server layer: a real in-memory client round-trip (list/call).

The tools/list_changed fan-out is tested in test_list_changed.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.lowlevel import Server
from mcp.types import TextContent

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import VamResponse


def _decl(name: str = "get_param") -> ToolDeclaration:
    return ToolDeclaration(
        local_name=name,
        title="Get param",
        description="d",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.READ,
    )


@asynccontextmanager
async def _served(transport: MockVamTransport, *names: str) -> AsyncIterator[Server[Any]]:
    """The gated server over ``transport``, with the named core tools registered."""
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [_decl(n) for n in names])
    queue = SerialOpQueue()
    queue.start()
    dispatcher = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
    )
    try:
        yield build_gated_server(HubRouter(dispatcher, registry))
    finally:
        await queue.aclose()


def _answering(response: VamResponse) -> MockVamTransport:
    mock = MockVamTransport()

    async def handler(_args: dict[str, object]) -> VamResponse:
        return response

    mock.on_call("get_param", handler)
    return mock


_ARGS = {"atom": "A", "storable": "S", "param": "p"}


async def test_client_lists_registry_tools_without_hub_internal_fields() -> None:
    async with _served(MockVamTransport(), "get_param") as server, connect(server) as client:
        result = await client.list_tools()

    tool = next(t for t in result.tools if t.name == "vam_core_get_param")
    assert tool.input_schema["type"] == "object"
    # permission / requires_polling are hub-internal - the emitted Tool has no such fields at all.
    assert not hasattr(tool, "permission")
    assert not hasattr(tool, "requires_polling")


async def test_client_calls_tool_routed_to_transport() -> None:
    mock = _answering(VamResponse(ok=True, content="pong"))
    async with _served(mock, "get_param") as server, connect(server) as client:
        result = await client.call_tool("vam_core_get_param", _ARGS)

    assert not result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert block.text == "pong"


async def test_failed_transport_call_surfaces_as_tool_error() -> None:
    mock = _answering(VamResponse(ok=False, error="boom", category="internal"))
    async with _served(mock, "get_param") as server, connect(server) as client:
        result = await client.call_tool("vam_core_get_param", _ARGS)

    assert result.is_error
