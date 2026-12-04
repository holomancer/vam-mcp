# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P0-11 (08): the hub checks every first-party call against the tool's schema.

Until now the only type check was the MCP SDK's, applied to a DIRECT `tools/call` (SDK 1.30,
`lowlevel/server.py:536`). It is gone in SDK 2.x (07), and `vam_invoke` never had it: the hub's
own `validate_args` checks presence, non-empty strings and a finite timeout, not types or enums.
So a wrong type travelled to the bridge, which each op handled (or did not) its own way. The check
now lives in the hub's router, the one chokepoint both call paths share.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore


@pytest.fixture
async def rig() -> Any:
    t = MockVamTransport()
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        calls.append(args)
        return VamResponse(ok=True, content={"errorCount": 0, "messageCount": 0})

    t.on_call("vam_log", handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
    )
    try:
        yield HubRouter(disp, registry), calls
    finally:
        await queue.aclose()


BAD = [
    pytest.param({"which": "everything"}, "which", id="enum"),
    pytest.param({"limit": "lots"}, "limit", id="type"),
    pytest.param({"limit": 5000}, "limit", id="maximum"),
    pytest.param({"limit": True}, "limit", id="bool-is-not-an-integer"),
]


class TestAWrongArgumentNeverReachesVaM:
    @pytest.mark.parametrize(("args", "field"), BAD)
    async def test_a_DIRECT_call(self, rig: Any, args: dict[str, Any], field: str) -> None:
        router, calls = rig
        with pytest.raises(HubToolError) as err:
            await router.route("p", "c", "vam_core_vam_log", args)
        assert err.value.category == "bad_request"
        assert field in str(err.value)
        assert calls == []

    @pytest.mark.parametrize(("args", "field"), BAD)
    async def test_through_VAM_INVOKE(self, rig: Any, args: dict[str, Any], field: str) -> None:
        router, calls = rig
        with pytest.raises(HubToolError) as err:
            await router.route(
                "p", "c", "vam_invoke", {"name": "vam_core_vam_log", "arguments": args}
            )
        assert err.value.category == "bad_request"
        assert field in str(err.value)
        assert calls == []

    async def test_a_valid_call_still_goes_through(self, rig: Any) -> None:
        # The before-state for every case above: the same tool, well-formed, reaches the wire.
        router, calls = rig
        await router.route("p", "c", "vam_core_vam_log", {"which": "errors", "limit": 5})
        assert calls == [{"which": "errors", "limit": 5}]


def test_every_hub_schema_is_itself_a_valid_schema() -> None:
    # A broken schema would make the validator raise SchemaError on the first call of that tool.
    from jsonschema import Draft202012Validator

    from vam_mcp.router import hub_tool_definitions

    for d in hub_tool_definitions():
        Draft202012Validator.check_schema(d.input_schema)
