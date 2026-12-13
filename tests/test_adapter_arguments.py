# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Review of P2-1, finding 2: a FIRST-PARTY adapter tool's arguments are checked against its schema.

SDK 1.x checked every `tools/call` against the published inputSchema; 2.x checks nothing, and the
hub's own P0-11 check covered only the fixed hub surface. So the VPB adapter tools (first-party, two
of them writing) took `limit: "lots"` or an unknown key straight to the wire. Third-party PLUGIN
tools are checked against their schema REBUILT without regex keywords (an attacker-supplied schema
can be a ReDoS, D-041; the D-088 amendment).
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


def _tool(kind: ProviderKind, schema: dict[str, Any] | None = None) -> ToolDefinition:
    return ToolDefinition(
        name="vam_adapter_x_find",
        title="t",
        description="d",
        input_schema=SCHEMA if schema is None else schema,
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


@pytest.mark.parametrize("args", [{"limit": "lots"}, {"bogus": 1}, {}])
def test_a_plugin_tool_refuses_arguments_its_declared_schema_forbids(args: dict[str, Any]) -> None:
    # Final review minor: a missing required argument reached the plugin, which refused it itself.
    schema = {**SCHEMA, "required": ["limit"]}
    with pytest.raises(HubToolError) as err:
        check_registry_arguments(_tool(ProviderKind.PLUGIN, schema), args)
    assert err.value.category == "bad_request"


def test_a_plugin_schemas_regex_is_never_run_by_the_hub() -> None:
    # D-041: a plugin's `pattern` is attacker text (ReDoS). It is dropped, which only loosens the
    # check; the plugin still validates its own input.
    evil = {"type": "object", "properties": {"s": {"type": "string", "pattern": "^(a+)+$"}}}
    check_registry_arguments(_tool(ProviderKind.PLUGIN, evil), {"s": "a" * 40 + "!"})
    with pytest.raises(HubToolError):
        check_registry_arguments(_tool(ProviderKind.PLUGIN, evil), {"s": 3})


def test_a_plugin_schema_the_hub_cannot_rebuild_is_left_to_the_plugin() -> None:
    deep: dict[str, Any] = {"type": "object"}
    for _ in range(40):
        deep = {"type": "object", "properties": {"x": deep}}
    check_registry_arguments(_tool(ProviderKind.PLUGIN, deep), {"x": "anything"})


@pytest.mark.parametrize(
    ("schema", "args"),
    [
        # additionalProperties means "not in properties or patternProperties": dropping only the
        # regex would close the schema on every key the regex admitted.
        (
            {"type": "object", "patternProperties": {"^x-": {}}, "additionalProperties": False},
            {"x-a": "v"},
        ),
        # items means "after prefixItems": dropping only prefixItems would refuse every element.
        (
            {
                "type": "object",
                "properties": {"p": {"type": "array", "prefixItems": [{}], "items": False}},
            },
            {"p": [1]},
        ),
    ],
)
def test_dropping_a_keyword_never_makes_the_hub_stricter_than_the_plugin(
    schema: dict[str, Any], args: dict[str, Any]
) -> None:
    # Review of the minors fix: D-041 / D-088 promise a dropped keyword only LOOSENS the check.
    check_registry_arguments(_tool(ProviderKind.PLUGIN, schema), args)


@pytest.mark.parametrize("kind", [ProviderKind.ADAPTER, ProviderKind.PLUGIN])
def test_a_new_schema_is_never_checked_with_a_freed_schemas_validator(kind: ProviderKind) -> None:
    # Review of the minors fix: the validator cache compared id() alone. A freed schema's id is
    # reused almost at once, so a plugin reloaded with a new schema was checked against its old one.
    def ints() -> dict[str, Any]:
        return {"type": "object", "properties": {"v": {"type": "integer"}}}

    def strs() -> dict[str, Any]:
        return {"type": "object", "properties": {"v": {"type": "string"}}}

    first = _tool(kind, ints())
    check_registry_arguments(first, {"v": 1})
    freed = id(first.input_schema)
    del first
    second = _tool(kind, strs())
    for _ in range(1000):
        if id(second.input_schema) == freed:
            break
        second = _tool(kind, strs())
    check_registry_arguments(second, {"v": "text"})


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
