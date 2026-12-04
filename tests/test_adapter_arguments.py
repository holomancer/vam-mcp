# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Review of P2-1, finding 2: a FIRST-PARTY adapter tool's arguments are checked against its schema.

SDK 1.x checked every `tools/call` against the published inputSchema; 2.x checks nothing, and the
hub's own P0-11 check covered only the fixed hub surface. So the VPB adapter tools (first-party, two
of them writing) took `limit: "lots"` or an unknown key straight to the wire. Third-party PLUGIN
tools are deliberately NOT schema-checked here (an attacker-supplied schema can be a ReDoS); that is
recorded in D-041.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.models import PermissionClass, ProviderKind, ToolDefinition
from vam_mcp.router import HubToolError, check_registry_arguments

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "match": {"type": "string", "enum": ["any", "all"]},
    },
    "additionalProperties": False,
}


def _tool(kind: ProviderKind) -> ToolDefinition:
    return ToolDefinition(
        name="vam_adapter_x_find",
        title="t",
        description="d",
        input_schema=SCHEMA,
        permission=PermissionClass.READ,
        provider_id="x",
        kind=kind,
    )


@pytest.mark.parametrize(
    "args",
    [{"limit": "lots"}, {"limit": 5000}, {"match": "xor"}, {"bogus": 1}],
)
def test_a_first_party_adapter_tool_refuses_arguments_its_schema_forbids(
    args: dict[str, Any],
) -> None:
    with pytest.raises(HubToolError) as err:
        check_registry_arguments(_tool(ProviderKind.ADAPTER), args)
    assert err.value.category == "bad_request"
    assert "vam_adapter_x_find" in str(err.value)


def test_good_adapter_arguments_pass() -> None:
    check_registry_arguments(_tool(ProviderKind.ADAPTER), {"limit": 5, "match": "all"})


def test_a_third_party_plugin_tool_is_not_schema_checked_by_the_hub() -> None:
    # Deliberate: its schema is attacker text (ReDoS); the plugin validates its own input.
    check_registry_arguments(_tool(ProviderKind.PLUGIN), {"limit": "lots", "bogus": 1})


async def _route(name: str, arguments: dict[str, Any]) -> None:
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.testing import MockVamTransport

    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    from vam_mcp.models import ToolDeclaration

    decl = ToolDeclaration(local_name="find", title="t", description="d", input_schema=SCHEMA)
    registry.register("x", ProviderKind.ADAPTER, [decl])
    assert registry.get_tool("vam_adapter_x_find") is not None
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=MockVamTransport(),
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
    )
    try:
        await HubRouter(disp, registry).route("p", "c", name, arguments)
    finally:
        await queue.aclose()


@pytest.mark.parametrize("via_invoke", [False, True])
async def test_the_router_applies_it_directly_and_through_vam_invoke(via_invoke: bool) -> None:
    bad = {"limit": "lots"}
    with pytest.raises(HubToolError) as err:
        if via_invoke:
            await _route("vam_invoke", {"name": "vam_adapter_x_find", "arguments": bad})
        else:
            await _route("vam_adapter_x_find", bad)
    assert err.value.category == "bad_request"
