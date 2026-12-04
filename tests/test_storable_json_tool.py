# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-5 (b) (audit 03 rank 2): `vam_core_storable_json` -- a storable's whole JSON, get and restore.

A restore writes MANY params at once, so it must not become a way around the guards a single
set_param meets. Every top-level key is authorized as its own target, through the SAME chokepoint
(`_authorize_op`: the per-target deny + the audio gate), before anything is sent. `get` is a read
and needs no lease; `restore` does.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.operator_config import build_policy
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NAME = "vam_core_storable_json"


async def _dispatch(
    args: dict[str, Any], policy: PolicyEngine | None = None
) -> tuple[Any, list[dict[str, object]]]:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(a: dict[str, object]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={"complete": True})

    t.on_call("storable_json", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=policy or build_policy({}), now=lambda: 1000.0
    )
    try:
        res = await disp.dispatch("p", "c", NAME, args)
    finally:
        await queue.aclose()
    return res, seen


def test_it_is_a_mutate_on_the_storable_json_wire_op() -> None:
    spec = CORE_TOOLS[NAME]
    assert spec.wire_tool == "storable_json"
    assert spec.declared is PermissionClass.MUTATE
    assert spec.op_class is OpClass.MUTATE
    assert spec.required == ("mode", "storable")


async def test_a_clean_restore_reaches_the_bridge_intact() -> None:
    args = {"mode": "restore", "atom": "Box", "storable": "trigger", "json": {"label": "Pull"}}
    res, seen = await _dispatch(args)
    assert res.ok, res.error
    assert seen and seen[0]["json"] == {"label": "Pull"}


async def test_a_restore_carrying_a_ROOT_OF_TRUST_key_is_refused_before_vam() -> None:
    # The same name a set_param would be refused for, hidden among harmless keys.
    from vam_mcp.policy import _ROOT_OF_TRUST_NAMES

    token = sorted(_ROOT_OF_TRUST_NAMES)[0]
    json = {"label": "ok", token: "true"}
    res, seen = await _dispatch({"mode": "restore", "atom": "A", "storable": "s", "json": json})
    assert not res.ok
    assert seen == []


async def test_an_unmute_inside_the_json_is_routed_to_the_audio_tool() -> None:
    # D-048: output state has one route; a restore carrying it is refused with the pointer.
    policy = build_policy({})
    json = {"volume": "0.5", "unmute": "true"}
    args = {"mode": "restore", "atom": "A", "storable": "AudioSource", "json": json}
    res, seen = await _dispatch(args, policy)
    assert not res.ok and "vam_core_audio_output" in (res.error or "")
    assert seen == []


@pytest.mark.parametrize("action", ["get"])
async def test_get_reaches_the_bridge(action: str) -> None:
    res, seen = await _dispatch({"mode": action, "atom": "Box", "storable": "trigger"})
    assert res.ok, res.error
    assert seen[0]["mode"] == "get"


async def test_get_needs_no_lease_but_restore_does(tmp_path: Any) -> None:
    from vam_mcp.lease import Requester
    from vam_mcp.lease_gate import LeaseGate
    from vam_mcp.models import ProviderKind
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter, HubToolError

    t = MockVamTransport()

    async def handler(a: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content={"json": {}})

    t.on_call("storable_json", handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=build_policy({}), now=lambda: 1000.0, registry=registry
    )
    gate = LeaseGate(tmp_path / "lease.json", alive=lambda _pid: True)
    gate.bind("me", Requester("claude:1", 1))
    gate.bind("other", Requester("claude:2", 2))
    router = HubRouter(disp, registry, lease=gate)
    try:
        await router.route("other", "c", "vam_lease", {"mode": "acquire", "label": "busy"})
        await router.route("me", "c", NAME, {"mode": "get", "atom": "Box", "storable": "t"})
        with pytest.raises(HubToolError) as ei:
            await router.route(
                "me",
                "c",
                NAME,
                {"mode": "restore", "atom": "Box", "storable": "t", "json": {"a": 1}},
            )
        assert ei.value.category == "lease_held"
    finally:
        await queue.aclose()
