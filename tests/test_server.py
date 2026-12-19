"""MCP server layer: a real in-memory client round-trip (list/call).

The tools/list_changed fan-out is tested in test_list_changed.py.
"""

from __future__ import annotations

from mcp.types import TextContent

from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry
from vam_mcp.server import build_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect


def _decl(name: str = "get_param") -> ToolDeclaration:
    return ToolDeclaration(
        local_name=name,
        title="Get param",
        description="d",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.READ,
    )


async def test_client_lists_registry_tools_without_hub_internal_fields() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("get_param")])
    server = build_server(reg, MockVamTransport())

    async with connect(server) as client:
        result = await client.list_tools()

    assert [t.name for t in result.tools] == ["vam_core_get_param"]
    tool = result.tools[0]
    assert tool.input_schema == {"type": "object"}
    # permission / requires_polling are hub-internal - the emitted Tool has no such fields at all.
    assert not hasattr(tool, "permission")
    assert not hasattr(tool, "requires_polling")


async def test_client_calls_tool_routed_to_transport() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping")])
    mock = MockVamTransport()
    mock.set_response("vam_core_ping", content="pong")
    server = build_server(reg, mock)

    async with connect(server) as client:
        result = await client.call_tool("vam_core_ping", {})

    assert not result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert block.text == "pong"


async def test_failed_transport_call_surfaces_as_tool_error() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("boom")])
    mock = MockVamTransport()
    mock.set_response("vam_core_boom", content=None, ok=False)
    server = build_server(reg, mock)

    async with connect(server) as client:
        result = await client.call_tool("vam_core_boom", {})

    assert result.is_error


async def test_output_schema_tool_lists_and_calls_without_error() -> None:
    # A tool declaring output_schema must still list + call cleanly. This registry-only server
    # answers with text alone, and a client rejects a result without structured content when the
    # tool advertises an outputSchema, so the server does not advertise one.
    reg = ProviderRegistry()
    reg.register(
        "core",
        ProviderKind.CORE,
        [
            ToolDeclaration(
                local_name="typed",
                title="Typed",
                description="d",
                input_schema={"type": "object"},
                output_schema={"type": "object"},
            )
        ],
    )
    mock = MockVamTransport()
    mock.set_response("vam_core_typed", content="ok")
    server = build_server(reg, mock)

    async with connect(server) as client:
        listed = await client.list_tools()
        assert listed.tools[0].output_schema is None  # not advertised: the results are text alone
        result = await client.call_tool("vam_core_typed", {})

    assert not result.is_error
