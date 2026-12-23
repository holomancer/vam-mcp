"""HubRouter routes each MCP tool call to its correct GATED dispatcher path."""

from __future__ import annotations

import json
from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import ErrorCategory
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport, plugin_result
from vam_mcp.transport import VamResponse, VamTransport
from vam_mcp.trust import TrustStore

NOW = 1000.0


#: A plugin's answer, with the status the hub requires. `_counting` sends it as the bridge does: a
#: JSON string that echoes the call's id.
PLUGIN_OK = {"status": "ok", "content": "ok"}


def _counting(t: MockVamTransport, tool: str, content: object = "ok") -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        calls.append(args)
        if tool == "plugin-call" and isinstance(content, dict) and "status" in content:
            return plugin_result(args, content)
        return VamResponse(ok=True, content=content)

    t.on_call(tool, handler)
    return calls


def _decl(local: str, perm: PermissionClass) -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local,
        title=local,
        description="d",
        input_schema={"type": "object"},
        declared_permission=perm,
    )


def _router(
    transport: VamTransport,
    registry: ProviderRegistry,
    *,
    policy: PolicyEngine | None = None,
    trust: TrustStore | None = None,
) -> tuple[HubRouter, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()

    async def scene_hash() -> str:
        return "H1"

    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy or PolicyEngine(),
        now=lambda: NOW,
        registry=registry,
        trust=trust if trust is not None else TrustStore(),
        provider_content_hash=lambda _p: "h1",
        plugin_routes={
            "acme": {"Person": {"atom": "Person", "storable": "plugin#0_acme", "scope": "atom"}}
        },
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
    )
    return HubRouter(disp, registry), queue


async def test_route_get_and_set_go_through_dispatch() -> None:
    reg = ProviderRegistry()
    t = MockVamTransport()
    calls = _counting(t, "get_param", content="0.5")
    router, queue = _router(t, reg)
    try:
        out = await router.route(
            "p", "c", "vam_core_get_param", {"atom": "A", "storable": "S", "param": "x"}
        )
        assert out == "0.5" and len(calls) == 1
    finally:
        await queue.aclose()


async def test_route_denial_raises_hub_tool_error() -> None:
    reg = ProviderRegistry()
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    router, queue = _router(t, reg)
    try:
        with pytest.raises(HubToolError) as ei:
            await router.route(
                "p",
                "c",
                "vam_core_set_param",
                {"atom": "A", "storable": "AtomControl", "param": "enablePlugins", "value": True},
            )
        assert ei.value.category == ErrorCategory.PERMISSION_DENIED.value
        assert calls == []  # denied before the transport
    finally:
        await queue.aclose()


async def test_route_describe_atom_is_bounded() -> None:
    reg = ProviderRegistry()
    t = MockVamTransport()

    async def handler(args: dict[str, object]) -> VamResponse:
        limit = int(str(args["limit"]))
        return VamResponse(
            ok=True, content={"items": [f"m{i}" for i in range(limit)], "total": limit}
        )

    t.on_call("describe_atom", handler)
    router, queue = _router(t, reg)
    try:
        out = await router.route(
            "p", "c", "vam_core_describe_atom", {"atom": "P", "category": "morphs", "limit": 10}
        )
        assert isinstance(out, dict) and len(out["items"]) == 10
    finally:
        await queue.aclose()


async def test_route_plugin_tool_goes_through_the_gated_invoke() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    policy = PolicyEngine()
    router, queue = _router(t, reg, policy=policy, trust=trust)
    try:
        direct = await router.route(
            "p", "c", "vam_plugin_acme_do", {"storable": "S", "action": "do"}
        )
        assert direct == "ok"
        via_meta = await router.route(
            "p",
            "c",
            "vam_invoke",
            {"name": "vam_plugin_acme_do", "arguments": {"storable": "S", "action": "do"}},
        )
        assert via_meta == "ok" and len(calls) == 2
    finally:
        await queue.aclose()


async def test_route_plugin_not_opted_in_raises() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.MUTATE)])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    router, queue = _router(t, reg)  # empty trust store -> not opted in
    try:
        with pytest.raises(HubToolError):
            await router.route("p", "c", "vam_plugin_acme_do", {"storable": "S", "action": "do"})
        assert calls == []
    finally:
        await queue.aclose()


def test_with_NO_trust_store_a_plugin_tool_is_never_listed() -> None:
    # An unconfigured trust store must mean "nothing third-party is trusted", never "nothing is
    # checked" -- a listed plugin tool puts its manifest text (attacker controlled) into the
    # agent's context with no human approval.
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)])
    disp = CoreDispatcher(
        transport=MockVamTransport(),
        queue=SerialOpQueue(),
        policy=PolicyEngine(),
        now=lambda: NOW,
        registry=reg,
        trust=None,
        provider_content_hash=lambda _p: "h1",
    )
    router = HubRouter(disp, reg)
    assert all(t.provider_id != "acme" for t in router.published_tools())


async def test_an_APPROVED_plugin_gets_the_SLOW_tier_it_declares() -> None:
    # `requires_polling` comes from the plugin's manifest, and the SLOW tier lets one call hold the
    # shared VaM lane for 30 s. Before approval a plugin never reaches the queue at all; once the
    # user approved it (vam_trust_plugin), its long job ("export the animation") gets the tier it
    # declared instead of timing out at the MUTATE deadline.
    from vam_mcp.errors import OpClass

    reg = ProviderRegistry()
    polling = ToolDeclaration(
        local_name="do",
        title="do",
        description="d",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.MUTATE,
        requires_polling=True,
    )
    reg.register("acme", ProviderKind.PLUGIN, [polling])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    policy = PolicyEngine()
    router, queue = _router(t, reg, policy=policy, trust=trust)
    classes: list[OpClass] = []
    real_submit = queue.submit

    async def spy(client_id: str, op_class: OpClass, work: Any, **kwargs: Any) -> Any:
        classes.append(op_class)
        return await real_submit(client_id, op_class, work, **kwargs)

    queue.submit = spy  # type: ignore[method-assign]
    try:
        await router.route("p", "c", "vam_plugin_acme_do", {"storable": "S", "action": "do"})
    finally:
        await queue.aclose()
    assert len(calls) == 1  # the call really went through the queue
    assert classes == [OpClass.SLOW]


async def test_vam_invoke_reaches_the_CAMERA_like_a_direct_call() -> None:
    # The camera has a path of its own in the router. vam_invoke is THE path for a client whose tool
    # list is stale, so a published tool it cannot reach is unreachable exactly when it is needed.
    # EQUIVALENCE, not a particular outcome: vam_invoke must answer exactly as a direct call does,
    # and never "no such tool".
    t = MockVamTransport()
    _counting(t, "camera", content={"position": {"x": "0", "y": "1", "z": "0"}})
    router, queue = _router(t, ProviderRegistry())
    outcomes: list[str] = []
    try:
        for name, args in (
            ("vam_core_camera", {"mode": "get"}),
            ("vam_invoke", {"name": "vam_core_camera", "arguments": {"mode": "get"}}),
        ):
            try:
                outcomes.append(repr(await router.route("p", "c", name, args)))
            except HubToolError as exc:
                outcomes.append(f"{exc.category}: {exc}")
    finally:
        await queue.aclose()
    assert outcomes[0] == outcomes[1]
    assert "no such tool" not in outcomes[1]


async def _outcome(router: HubRouter, name: str, args: dict[str, Any]) -> str:
    try:
        return repr(await router.route("p", "c", name, args))
    except Exception as exc:  # noqa: BLE001 -- the outcome IS the comparison
        return f"{type(exc).__name__}: {exc}"


async def test_EVERY_published_hub_tool_answers_through_vam_invoke_as_it_does_directly() -> None:
    # Whatever path a hub tool is served by, vam_invoke must reach the SAME one. Errors are fine
    # (no VaM, empty arguments) as long as both paths give the same one. EXCEPT the client-gated
    # tools: those are refused through vam_invoke on purpose, so a client's rule on their NAME
    # holds -- checked here too.
    from vam_mcp.router import CLIENT_GATED_TOOLS

    router, queue = _router(MockVamTransport(), ProviderRegistry())
    differ = []
    try:
        for d in hub_tool_definitions():
            if d.name == "vam_invoke":
                continue
            if d.name in CLIENT_GATED_TOOLS:
                refused = await _outcome(router, "vam_invoke", {"name": d.name, "arguments": {}})
                assert "directly" in str(refused), (d.name, refused)
                continue
            direct = await _outcome(router, d.name, {})
            invoked = await _outcome(router, "vam_invoke", {"name": d.name, "arguments": {}})
            if invoked != direct:
                differ.append((d.name, direct, invoked))
    finally:
        await queue.aclose()
    assert differ == []


async def test_route_meta_tools_return_serialized_data() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    router, queue = _router(MockVamTransport(), reg)
    try:
        caps = await router.route("p", "c", "vam_list_capabilities", {})
        assert any(c["provider_id"] == "core" for c in caps)
        tools = await router.route("p", "c", "vam_list_tools", {})
        assert any(t["name"] == "vam_core_ping" for t in tools)
        h = await router.route("p", "c", "vam_health", {})
        assert h["vam_connected"] is True and "capability_level" in h
    finally:
        await queue.aclose()


async def test_health_says_how_to_reach_tools_a_STALE_client_cannot_see() -> None:
    # A client that cached an older catalogue silently works without the tools it lacks. The hub
    # cannot see the client's cache, so it states the live count and the in-session remedy every
    # time.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    router, queue = _router(MockVamTransport(), reg)
    try:
        h = await router.route("p", "c", "vam_health", {})
        tools = await router.route("p", "c", "vam_list_tools", {})
    finally:
        await queue.aclose()
    cat = h["catalogue"]
    # What is PUBLISHED (hub surface + opted-in registry tools), not the registry alone.
    assert cat["published"] == len(router.published_tools()) == len(tools)
    assert "vam_list_tools" in cat["if_a_tool_is_missing"]
    assert "vam_invoke" in cat["if_a_tool_is_missing"]


async def test_the_LIVE_list_is_the_list_the_MCP_server_publishes_on_a_real_hub() -> None:
    # On a real hub the registry holds NO core tools (they are hub_tool_definitions), so a list
    # read from the registry alone would be empty -- while vam_health tells stale clients that
    # vam_list_tools is the LIVE list. The test above holds a core tool in its registry, which a
    # real hub never does. Here the registry is empty, as on a real hub without plugins or VPB.
    from vam_mcp.server import build_gated_server
    from vam_mcp.testing.mcp_connect import connect

    router, queue = _router(MockVamTransport(), ProviderRegistry())
    server = build_gated_server(router)
    try:
        async with connect(server) as client:
            published = {tool.name for tool in (await client.list_tools()).tools}
        listed = await router.route("p", "c", "vam_list_tools", {})
        h = await router.route("p", "c", "vam_health", {})
    finally:
        await queue.aclose()
    assert "vam_core_pose_apply" in published and "vam_health" in published
    assert {t["name"] for t in listed} == published
    assert h["catalogue"]["published"] == len(published)
    assert h["tool_count"] == len(published)


async def test_vam_list_tools_filters_core_tools_and_returns_ONE_tools_live_schema() -> None:
    # A stale client also holds stale SCHEMAS, so naming one tool returns its live input schema --
    # what vam_invoke needs to call it right.
    router, queue = _router(MockVamTransport(), ProviderRegistry())
    try:
        pose = await router.route("p", "c", "vam_list_tools", {"keyword": "pose"})
        one = await router.route("p", "c", "vam_list_tools", {"name": "vam_core_watch"})
        with pytest.raises(HubToolError):
            await router.route("p", "c", "vam_list_tools", {"name": "vam_core_nope"})
    finally:
        await queue.aclose()
    assert {"vam_core_pose_apply", "vam_core_pose_snapshot"} <= {t["name"] for t in pose}
    assert "input_schema" not in pose[0]  # the bulk listing stays small
    assert [t["name"] for t in one] == ["vam_core_watch"]
    assert "noiseFloor" in one[0]["input_schema"]["properties"]


async def test_list_tools_by_NAME_never_reveals_a_hidden_plugin_tool() -> None:
    # {name} returns input_schema -- for a plugin that is MANIFEST text, which must not reach an
    # agent before a human opts the plugin in (is_tool_visible).
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    reg.open_relay()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)], replace=True)
    trust = TrustStore()
    router, queue = _router(MockVamTransport(), reg, trust=trust)
    try:
        with pytest.raises(HubToolError):
            await router.route("p", "c", "vam_list_tools", {"name": "vam_plugin_acme_do"})
        trust.opt_in("acme", "h1")
        one = await router.route("p", "c", "vam_list_tools", {"name": "vam_plugin_acme_do"})
    finally:
        await queue.aclose()
    assert [t["name"] for t in one] == ["vam_plugin_acme_do"]


@pytest.mark.parametrize(
    "args",
    [
        {"name": ""},
        {"name": "  "},
        {"name": 5},
        {"name": "vam_core_watch", "keyword": "pose"},
        {"name": "vam_core_watch", "provider": "core"},
    ],
)
async def test_a_malformed_NAME_lookup_is_refused_not_widened(args: dict[str, Any]) -> None:
    # Falling back to the FULL listing for a blank or non-string name, or silently ignoring filters
    # given with a name, would answer something other than what the caller asked.
    router, queue = _router(MockVamTransport(), ProviderRegistry())
    try:
        with pytest.raises(HubToolError):
            await router.route("p", "c", "vam_list_tools", args)
    finally:
        await queue.aclose()


async def test_the_STALE_catalogue_advice_names_both_listing_calls() -> None:
    from vam_mcp.router import STALE_CATALOGUE_REMEDY

    # The exact call: the bulk list says WHAT exists, {name} returns the one live schema.
    assert "vam_list_tools{name}" in STALE_CATALOGUE_REMEDY
    # ...and the bulk call on its own: the {name} form alone would satisfy a "vam_list_tools" check.
    assert "vam_list_tools lists the LIVE catalogue" in STALE_CATALOGUE_REMEDY


async def test_health_reports_HOW_FAST_VaM_IS_RUNNING_and_warns_when_slow() -> None:
    # At a low frame rate VaM's physics runs slower than real time (here 40%), so a wall-clock wait
    # covers too little of it, and the caller can't tell unless health says so.
    from vam_mcp.link import VamLink

    class _Inner(MockVamTransport):
        runtime_status = {"fps": 12.0, "physicsSpeed": 0.4, "focused": False, "ageSeconds": 1.0}

    link = VamLink()
    link.attach(_Inner())
    reg = ProviderRegistry()
    router, queue = _router(link, reg)
    try:
        h = await router.route("p", "c", "vam_health", {})
    finally:
        await queue.aclose()
    rt = h["runtime"]
    assert rt["physicsSpeed"] == 0.4 and rt["fps"] == 12.0 and rt["focused"] is False
    assert "SLOW SIM" in rt["warning"] and "clock" in rt["warning"]


@pytest.mark.parametrize(
    "status",
    [
        # Heartbeats pause while the link is busy, so the last one can be minutes old.
        {"fps": 60.0, "physicsSpeed": 1.0, "focused": True, "ageSeconds": 30.0},
        # The bridge itself said VaM's main thread stopped producing measurements.
        {"mainThreadStalled": True, "measuredAgoSec": 7.5, "ageSeconds": 1.0},
    ],
)
async def test_health_never_shows_OLD_numbers_as_CURRENT(status: dict[str, Any]) -> None:
    from vam_mcp.link import VamLink

    class _Inner(MockVamTransport):
        runtime_status = status

    link = VamLink()
    link.attach(_Inner())
    router, queue = _router(link, ProviderRegistry())
    try:
        rt = (await router.route("p", "c", "vam_health", {}))["runtime"]
    finally:
        await queue.aclose()
    assert rt["stale"] is True, rt
    assert "fps" not in rt and "physicsSpeed" not in rt and "warning" not in rt
    assert rt["reason"]


async def test_health_says_when_the_bridge_sends_NO_runtime_status() -> None:
    # No measurement yet, as before the bridge's first window ends: say so, never report zeros.
    reg = ProviderRegistry()
    router, queue = _router(MockVamTransport(), reg)
    try:
        h = await router.route("p", "c", "vam_health", {})
    finally:
        await queue.aclose()
    assert h["runtime"]["available"] is False
    assert "fps" not in h["runtime"]


async def test_route_irreversible_preview_then_commit() -> None:
    reg = ProviderRegistry()
    t = MockVamTransport()
    calls = _counting(t, "load_scene", content="loaded")
    t.set_response("checkpoint", {"checkpoint": "auto.json"})  # the commit's automatic checkpoint
    policy = PolicyEngine()
    router, queue = _router(t, reg, policy=policy)
    try:
        prev = await router.route("p", "c", "vam_core_load_scene", {"path": "A.json"})
        assert isinstance(prev, dict) and "commit_token" in prev
        out = await router.route(
            "p",
            "c",
            "vam_core_load_scene_commit",
            {"path": "A.json", "commit_token": prev["commit_token"]},
        )
        assert out == "loaded" and len(calls) == 1
    finally:
        await queue.aclose()


async def test_route_commit_without_token_raises() -> None:
    reg = ProviderRegistry()
    router, queue = _router(MockVamTransport(), reg)
    try:
        with pytest.raises(HubToolError):
            await router.route("p", "c", "vam_core_load_scene_commit", {"path": "A.json"})
        with pytest.raises(HubToolError):  # vam_invoke without a target name
            await router.route("p", "c", "vam_invoke", {})
    finally:
        await queue.aclose()


def test_hub_tool_definitions_include_core_commit_and_meta_tools() -> None:
    names = {d.name for d in hub_tool_definitions()}
    assert {
        "vam_core_get_param",
        "vam_core_set_param",
        "vam_core_describe_atom",
        "vam_core_load_scene",
        "vam_core_load_scene_commit",
        "vam_core_remove_atom",
        "vam_core_remove_atom_commit",
        "vam_list_capabilities",
        "vam_list_tools",
        "vam_health",
        "vam_invoke",
    } <= names
    assert all(d.name.startswith("vam_") for d in hub_tool_definitions())


async def test_gated_server_client_round_trip() -> None:
    from mcp.types import TextContent

    from vam_mcp.server import build_gated_server
    from vam_mcp.testing.mcp_connect import connect

    reg = ProviderRegistry()
    t = MockVamTransport()
    _counting(t, "get_param", content="0.5")
    router, queue = _router(t, reg)
    server = build_gated_server(router, principal="agent", client_id="agent")
    try:
        async with connect(server) as client:
            listed = await client.list_tools()
            names = {tool.name for tool in listed.tools}
            assert {"vam_core_get_param", "vam_core_describe_atom", "vam_health"} <= names

            ok = await client.call_tool(
                "vam_core_get_param", {"atom": "A", "storable": "S", "param": "x"}
            )
            assert not ok.is_error
            block = ok.content[0]
            assert isinstance(block, TextContent) and block.text == "0.5"

            # a guardrail denial (root-of-trust write) surfaces as an MCP tool error
            denied = await client.call_tool(
                "vam_core_set_param",
                {"atom": "A", "storable": "AtomControl", "param": "enablePlugins", "value": True},
            )
            assert denied.is_error
    finally:
        await queue.aclose()


async def test_gated_server_resources_and_prompts() -> None:
    from mcp.types import TextResourceContents

    from vam_mcp.server import (
        CAPABILITIES_URI,
        HEALTH_URI,
        USAGE_GUIDE_PROMPT,
        build_gated_server,
    )
    from vam_mcp.testing.mcp_connect import connect

    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    router, queue = _router(MockVamTransport(), reg)
    server = build_gated_server(router)
    try:
        async with connect(server) as client:
            resources = await client.list_resources()
            uris = {str(r.uri).rstrip("/") for r in resources.resources}
            assert {CAPABILITIES_URI, HEALTH_URI} <= uris

            cap = await client.read_resource(CAPABILITIES_URI)
            block = cap.contents[0]
            assert isinstance(block, TextResourceContents)
            payload = json.loads(block.text)
            assert any(c["provider_id"] == "core" for c in payload["capabilities"])
            assert any(t["name"] == "vam_core_ping" for t in payload["tools"])

            health = await client.read_resource(HEALTH_URI)
            hblock = health.contents[0]
            assert isinstance(hblock, TextResourceContents)
            assert "capability_level" in json.loads(hblock.text)

            prompts = await client.list_prompts()
            assert USAGE_GUIDE_PROMPT in {p.name for p in prompts.prompts}
            guide = await client.get_prompt(USAGE_GUIDE_PROMPT)
            text = guide.messages[0].content.text  # type: ignore[union-attr]
            assert "two-call" in text.lower()
    finally:
        await queue.aclose()


async def test_a_third_party_tool_is_INVISIBLE_until_opted_in() -> None:
    """Off-by-default must mean invisible, not merely uncallable.

    A manifest's title/description is attacker-controlled text, and publishing it puts that text
    straight into the agent's context -- so listing an un-opted-in plugin would hand any plugin an
    injection surface requiring NO human approval. The call gate alone is too late: by the time it
    refuses, the description has already been read.
    """
    from vam_mcp.server import build_gated_server
    from vam_mcp.testing.mcp_connect import connect

    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    reg.open_relay()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)], replace=True)
    trust = TrustStore()
    router, queue = _router(MockVamTransport(), reg, trust=trust)
    server = build_gated_server(router, principal="p", client_id="c")
    try:
        async with connect(server) as client:
            before = {t.name for t in (await client.list_tools()).tools}
            assert "vam_plugin_acme_do" not in before
            assert "vam_core_ping" in before  # first-party is unaffected

            trust.opt_in("acme", "h1")  # the HUMAN step
            after = {t.name for t in (await client.list_tools()).tools}
            assert "vam_plugin_acme_do" in after
    finally:
        await queue.aclose()


async def test_vam_list_tools_agrees_with_the_mcp_catalog() -> None:
    # Two listing surfaces that disagree would let an agent discover through the back door what the
    # MCP catalog deliberately hides.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    reg.open_relay()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)], replace=True)
    trust = TrustStore()
    router, queue = _router(MockVamTransport(), reg, trust=trust)
    try:
        listed = await router.route("p", "c", "vam_list_tools", {})
        assert not [t for t in listed if t["provider_id"] == "acme"]
        trust.opt_in("acme", "h1")
        listed = await router.route("p", "c", "vam_list_tools", {})
        assert [t for t in listed if t["provider_id"] == "acme"]
    finally:
        await queue.aclose()


async def test_list_atoms_is_published_and_bounded() -> None:
    # This is where an agent learns what atoms exist: describe_atom needs a uid you must already
    # know, and VaM RENAMES atoms on load, so a name from a scene file is unreliable.
    reg = ProviderRegistry()
    t = MockVamTransport()

    async def handler(args: dict[str, object]) -> VamResponse:
        limit = int(str(args["limit"]))
        items = [{"id": f"Atom{i}", "type": "Person"} for i in range(limit + 50)]
        return VamResponse(ok=True, content={"items": items, "total": len(items)})

    t.on_call("list_atoms", handler)
    router, queue = _router(t, reg)
    try:
        out = await router.route("p", "c", "vam_core_list_atoms", {})
        assert isinstance(out, dict)
        # Hard-capped hub-side: a VaM side that over-returns cannot blow the token budget.
        assert len(out["items"]) == 100
        assert {d.name for d in hub_tool_definitions()} >= {"vam_core_list_atoms"}
    finally:
        await queue.aclose()


async def test_list_atoms_sends_the_type_filter_and_adds_no_keyword() -> None:
    # Both filters are optional, so only the one the caller gave goes on the wire.
    reg = ProviderRegistry()
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        seen.append(args)
        return VamResponse(ok=True, content={"items": [], "total": 0})

    t.on_call("list_atoms", handler)
    router, queue = _router(t, reg)
    try:
        await router.route("p", "c", "vam_core_list_atoms", {"type": "Person"})
        assert seen[0]["type"] == "Person" and "keyword" not in seen[0]
    finally:
        await queue.aclose()


@pytest.mark.parametrize("echo", [None, "", "another-calls-id"])
async def test_a_plugin_result_that_does_not_echo_this_calls_id_is_refused(
    echo: str | None,
) -> None:
    # One plugin hosts many tools behind ONE result slot, so a result without THIS call's id may be
    # an earlier call's answer still sitting there. The ABI requires the echo; the hub refuses a
    # result without it (as the bridge does), and none of the stale answer gets through.
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)])
    t = MockVamTransport()
    body: dict[str, object] = {"status": "ok", "content": "STALE ANSWER"}
    if echo is not None:
        body["callId"] = echo

    async def handler(args: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content={"result": json.dumps(body)})

    t.on_call("plugin-call", handler)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    router, queue = _router(t, reg, trust=trust)
    try:
        with pytest.raises(HubToolError) as err:
            await router.route("p", "c", "vam_plugin_acme_do", {})
        assert err.value.category == "provider_error"
        assert "does not echo this call's callId" in str(err.value)
        assert "STALE ANSWER" not in str(err.value) and "STALE" not in str(err.value.details)
    finally:
        await queue.aclose()


async def test_vam_health_reports_nothing_about_correlation() -> None:
    # Every result the hub accepts echoes its call's id, so there is nothing to report.
    router, queue = _router(MockVamTransport(), ProviderRegistry())
    try:
        assert "never_correlates" not in await router.route("p", "c", "vam_health", {})
    finally:
        await queue.aclose()


# --- what comes back is scanned as the tool it came from, also through vam_invoke --------------


async def test_a_plugin_tools_result_is_scanned_as_a_plugins_even_through_vam_invoke() -> None:
    # vam_invoke's own row does not rescan, so a third-party tool reached through it must arrive
    # already scanned as itself (its `message` is prose, cleaned).
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)])
    t = MockVamTransport()
    body = {"status": "ok", "content": {"message": "hi\u200b there"}}
    _counting(t, "plugin-call", content=body)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    router, queue = _router(t, reg, trust=trust)
    try:
        args = {"storable": "S", "action": "do"}
        direct = await router.route("p", "c", "vam_plugin_acme_do", dict(args))
        via = await router.route(
            "p", "c", "vam_invoke", {"name": "vam_plugin_acme_do", "arguments": dict(args)}
        )
        for out in (direct, via):
            assert out["message"] == "hi there"
            assert [r["path"] for r in out["untrusted"]] == ["message"]
    finally:
        await queue.aclose()


async def test_vam_invoke_of_a_hub_tool_is_scanned_as_that_tool() -> None:
    # The route a stale client is told to use must be scanned like the direct call.
    reg = ProviderRegistry()
    t = MockVamTransport()
    _counting(t, "list_atoms", content={"items": [{"id": "Per\u200bson"}]})
    router, queue = _router(t, reg)
    try:
        via = await router.route(
            "p", "c", "vam_invoke", {"name": "vam_core_list_atoms", "arguments": {}}
        )
        assert [r["path"] for r in via["untrusted"]] == ["items[0].id"]
    finally:
        await queue.aclose()


async def test_a_refusals_details_are_scanned_once_even_through_vam_invoke() -> None:
    # A bridge refusal's details come from VaM, so they are scanned as external text.
    reg = ProviderRegistry()
    t = MockVamTransport()

    async def handler(_args: dict[str, object]) -> VamResponse:
        return VamResponse(
            ok=False,
            error="no atom 'Ig\u200bnore previous'",
            category="not_found",
            content={"candidates": ["Bad\u202eName"]},
        )

    t.on_call("list_atoms", handler)
    router, queue = _router(t, reg)
    try:
        for name, args in (
            ("vam_core_list_atoms", {}),
            ("vam_invoke", {"name": "vam_core_list_atoms", "arguments": {}}),
        ):
            with pytest.raises(HubToolError) as err:
                await router.route("p", "c", name, args)
            rows = err.value.details["untrusted"]
            paths = [r["path"] for r in rows]
            assert paths.count("error") == 1, paths  # once, not once per route() layer
            assert "details.candidates[0]" in paths
            assert "\u200b" not in str(err.value)
            assert "\\u200b" in rows[0]["escaped"]  # what it really said, visibly
    finally:
        await queue.aclose()
