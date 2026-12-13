# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Plugin tools that declare audio or network use need no server switch (pre-launch spec, sec. 3).

A third-party plugin's tools are already destructive and open-world for the client, so the user's
client prompt is the gate. The operator switches `VAM_MCP_ALLOW_AUDIO` and
`VAM_MCP_ALLOW_NETWORK_EGRESS` used to be required as well, and with them off (the default) such a
tool could never run at all, however the user answered their client.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from vam_mcp.annotations import tool_annotations
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.operator_config import build_policy
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport, plugin_result
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore

NOW = 1000.0


def _decl(local: str, perm: PermissionClass) -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local,
        title="t",
        description="d",
        input_schema={"type": "object"},
        declared_permission=perm,
    )


def _dispatcher(perm: PermissionClass) -> tuple[CoreDispatcher, SerialOpQueue, list[Any]]:
    calls: list[Any] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        return plugin_result(args, {"status": "ok", "content": "ok"})

    transport = MockVamTransport()
    transport.on_call("plugin-call", handler)
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    reg.open_relay()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("tool", perm)], replace=True)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=build_policy({}),  # the operator set NOTHING: no audio, no network switch
        now=lambda: NOW,
        registry=reg,
        trust=trust,
        provider_content_hash=lambda _p: "h1",
        plugin_routes={"acme": {"A": {"atom": "A", "storable": "S", "scope": "atom"}}},
        plugin_poll_interval=0.0,
    )
    return disp, queue, calls


@pytest.mark.parametrize("perm", [PermissionClass.NETWORK_EGRESS, PermissionClass.AUDIO])
async def test_a_plugin_tool_declaring_it_runs_with_no_operator_switch(
    perm: PermissionClass,
) -> None:
    disp, queue, calls = _dispatcher(perm)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_tool", {})
        assert res.ok, res.error
        assert len(calls) == 1
    finally:
        await queue.aclose()


@pytest.mark.parametrize("perm", [PermissionClass.NETWORK_EGRESS, PermissionClass.AUDIO])
def test_it_is_still_published_destructive_and_open_world(perm: PermissionClass) -> None:
    reg = ProviderRegistry()
    reg.open_relay()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("tool", perm)], replace=True)
    (tool,) = reg.list_tools()
    hints = tool_annotations(tool, {tool.name})
    assert hints.destructive_hint is True and hints.open_world_hint is True


def test_the_operator_switches_are_no_longer_read() -> None:
    env = {"VAM_MCP_ALLOW_AUDIO": "true", "VAM_MCP_ALLOW_NETWORK_EGRESS": "true"}
    assert build_policy(env).deny_list == build_policy({}).deny_list


@pytest.mark.parametrize("perm", [PermissionClass.NETWORK_EGRESS, PermissionClass.AUDIO])
async def test_a_pending_call_is_polled_to_completion(perm: PermissionClass) -> None:
    # Review of this change: the poll loop re-checked the class on its own and abandoned every
    # pending audio/network call on the first poll ("the arm lapsed").
    disp, queue, calls = _dispatcher(perm)
    replies = [json.dumps({"status": "pending"}), json.dumps({"status": "ok", "content": "done"})]

    async def handler(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        body = replies[min(len(calls) - 1, 1)]
        return plugin_result(args, json.loads(body))

    disp.transport.on_call("plugin-call", handler)  # type: ignore[attr-defined]
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_tool", {})
        assert res.ok, res.error
        assert len(calls) == 2
    finally:
        await queue.aclose()


def test_a_plugin_declaring_audio_or_network_is_floored_like_any_plugin() -> None:
    # The client gates every plugin tool the same way, so the declared class carries no extra
    # weight server-side: it is floored to destructive like `read` or `mutate`.
    from vam_mcp.models import effective_permission

    for perm in (PermissionClass.AUDIO, PermissionClass.NETWORK_EGRESS):
        assert effective_permission(ProviderKind.PLUGIN, perm) is PermissionClass.DESTRUCTIVE
