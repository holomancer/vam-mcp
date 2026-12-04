# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P0-3 (01 I2, 02 C5): the usage guide reaches the agent, and stays true.

The guide lived only in the `vam_usage_guide` PROMPT. Prompts are user-invoked templates, so an
agent never saw it; `instructions` on initialize is the channel clients load (Claude Code loads
"only tool names and server instructions" at session start, capped at 4,096 characters). The
guide had also gone stale: it said unmuting and raising volume were blocked outright, which D-038
made an operator setting that defaults to ALLOWED. So it is now generated from the published tool
table and the live policy, and these tests pin it to both.
"""

from __future__ import annotations

import re
from typing import Any

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from vam_mcp.core_tools import IRREVERSIBLE_OPS, CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.operator_config import build_policy
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, hub_tool_definitions
from vam_mcp.server import build_gated_server, build_instructions, initialization_options
from vam_mcp.testing import MockVamTransport
from vam_mcp.trust import TrustStore


def _router(policy: PolicyEngine | None = None) -> HubRouter:
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    dispatcher = CoreDispatcher(
        transport=MockVamTransport(),
        queue=SerialOpQueue(),
        policy=policy or PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
    )
    return HubRouter(dispatcher, registry)


async def _initialize_instructions(router: HubRouter) -> str | None:
    server = build_gated_server(router, principal="p", client_id="c")
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                lambda: server.run(
                    server_streams[0], server_streams[1], initialization_options(server)
                )
            )
            async with ClientSession(client_streams[0], client_streams[1]) as client:
                result = await client.initialize()
            tg.cancel_scope.cancel()
    return result.instructions


class TestTheGuideReachesTheAgent:
    @pytest.mark.asyncio
    async def test_initialize_carries_the_instructions(self) -> None:
        text = await _initialize_instructions(_router())
        assert text, "initialize returned no instructions"
        assert "two-call" in text.lower()

    def test_it_fits_claude_codes_cap(self) -> None:
        assert len(build_instructions(_router())) <= 4096

    def test_discovery_and_two_call_rules_come_first(self) -> None:
        head = build_instructions(_router())[:600].lower()
        assert "vam_health" in head
        assert "two-call" in head


class TestTheGuideStaysTrue:
    def test_every_tool_it_names_is_published(self) -> None:
        from vam_mcp import vpb_adapter

        # D-080: the VPB adapter's tools are published whenever VPB is bound; rule 9 names its
        # client-gated delete.
        published = {d.name for d in hub_tool_definitions()} | vpb_adapter.merged_names()
        named = set(re.findall(r"\bvam_[a-z_]+\b", build_instructions(_router())))
        named -= {"vam_usage_guide"}  # the prompt, not a tool
        assert named, "the reader found no tool names at all"
        assert named <= published, f"guide names tools that do not exist: {named - published}"

    def test_it_lists_every_two_call_op(self) -> None:
        text = build_instructions(_router())
        for name in IRREVERSIBLE_OPS:
            assert name in text, name

    def test_it_names_the_ONE_route_for_audio_output(self) -> None:
        # D-048: no block and no switch -- the guide says where mute/volume go, and that the
        # client gates it, so an agent does not try set_param first.
        text = build_instructions(_router(build_policy({})))
        assert "vam_core_audio_output" in text
        assert "blocked" not in text.lower()

    def test_it_says_a_refused_call_is_the_users_decision(self) -> None:
        # PM-5 / D-047: the client is the gate, and vam_invoke reaches every tool -- so the guide
        # must tell an agent never to route a refused call around through it, and point at the
        # page that says what gates what.
        text = build_instructions(_router())
        rule = next((ln for ln in text.splitlines() if ln.startswith("9. PERMISSIONS")), "")
        # A full URL: a user who installed the package has no docs/ folder (review minor).
        assert "github.com/holomancer/vam-mcp/blob/main/docs/PERMISSIONS.md" in rule
        assert "never route it around" in rule and "vam_invoke" in rule

    def test_the_instructions_say_tell_once_and_update_only_when_asked(self) -> None:
        # Update-channel spec 7.3: one line, so an agent neither nags nor updates on its own.
        text = build_instructions(_router())
        line = next(ln for ln in text.splitlines() if "`update`" in ln)
        assert "vam_health" in line and "once" in line and "only when" in line

    def test_it_names_EXACTLY_the_tools_vam_invoke_refuses(self) -> None:
        # Task 14d: the guide names the tools a client gates by name; that list must be the
        # router's, so a new client-gated tool cannot go unmentioned (or a removed one linger).
        from vam_mcp.router import CLIENT_GATED_TOOLS

        rule = next(
            ln
            for ln in build_instructions(_router()).splitlines()
            if ln.startswith("9. PERMISSIONS")
        )
        listed = rule.split("vam_invoke refuses the tools a client gates by name:", 1)[1]
        assert set(re.findall(r"\bvam_[a-z_]+\b", listed)) == set(CLIENT_GATED_TOOLS)


class TestToolDescriptionsAreReal:
    def test_no_meta_tool_falls_back_to_a_placeholder(self) -> None:
        for d in hub_tool_definitions():
            assert not d.description.startswith("Hub meta-tool:"), d.name

    @pytest.mark.parametrize("name", sorted(IRREVERSIBLE_OPS))
    def test_a_two_call_pair_says_what_it_destroys(self, name: str) -> None:
        defs: dict[str, Any] = {d.name: d for d in hub_tool_definitions()}
        preview = defs[name].description.lower()
        commit = defs[name + "_commit"].description.lower()
        assert "changes nothing" in preview
        assert name + "_commit" in preview  # where the token goes
        # D-044: no arm by default, so a commit must not tell the agent to arm first.
        assert "vam_arm" not in commit
        # Both state the SAME concrete effect, so an agent knows what it is confirming.
        effect = preview.split("changes nothing:", 1)[1].split(".", 1)[0].strip()
        assert len(effect) > 15 and effect in commit, (name, effect)
