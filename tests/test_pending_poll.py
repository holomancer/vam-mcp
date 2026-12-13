"""P2-11: a plugin's ``"pending"`` result is re-polled to completion, with a bounded budget."""

from __future__ import annotations

import json
from typing import Any

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import D011Category
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport, plugin_result
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore

NOW = 1000.0


def _decl(local: str = "slow") -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local,
        title="t",
        description="d",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.READ,
    )


def _wire(*bodies: str, correlated: bool = True) -> tuple[MockVamTransport, list[dict[str, Any]]]:
    """A transport that returns each body in turn, then repeats the last.

    ``correlated``: the plugin echoes the hub's callId in each body, as the plugin-call ABI
    requires (D-073); False models a plugin, or a stale slot, that does not.
    """
    calls: list[dict[str, Any]] = []
    seq = list(bodies)

    async def handler(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        body = seq[min(len(calls) - 1, len(seq) - 1)]
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None  # a body that is not an object cannot echo anything
        if correlated and isinstance(parsed, dict):
            return plugin_result(args, parsed)
        return VamResponse(ok=True, content={"result": body})

    transport = MockVamTransport()
    transport.on_call("plugin-call", handler)
    return transport, calls


def _dispatcher(transport: MockVamTransport, **kw: Any) -> tuple[CoreDispatcher, SerialOpQueue]:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    reg.open_relay()
    reg.register("acme", ProviderKind.PLUGIN, [_decl()], replace=True)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    policy = PolicyEngine()
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy,
        now=lambda: NOW,  # frozen: proves the poll deadline does NOT depend on the policy clock
        registry=reg,
        trust=trust,
        provider_content_hash=lambda _p: "h1",
        plugin_routes={"acme": {"A": {"atom": "A", "storable": "S", "scope": "atom"}}},
        plugin_poll_interval=0.0,
        **kw,
    )
    return disp, queue


PENDING = json.dumps({"status": "pending"})
DONE = json.dumps({"status": "ok", "content": "FINISHED"})


async def test_a_pending_result_is_polled_to_completion() -> None:
    transport, calls = _wire(PENDING, PENDING, DONE)
    disp, queue = _dispatcher(transport)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert res.ok
        # Task 11: the plugin's envelope is opened -- the agent gets its content, not a string.
        assert res.content == "FINISHED"
        assert len(calls) == 3  # the invoke + two re-reads
        # The follow-ups must RE-READ, never re-invoke: running a slow handler again would double
        # its side effects. `poll` is what tells the bridge to skip CallAction.
        assert "poll" not in calls[0]
        assert all(c.get("poll") is True for c in calls[1:])
    finally:
        await queue.aclose()


async def test_polls_carry_the_same_call_id() -> None:
    # Correlation has to survive polling, or a poll could collect another call's result.
    transport, calls = _wire(PENDING, DONE)
    disp, queue = _dispatcher(transport)
    try:
        await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert calls[0]["callId"] and calls[1]["callId"] == calls[0]["callId"]
    finally:
        await queue.aclose()


async def test_a_never_settling_plugin_times_out_instead_of_returning_pending() -> None:
    # Reporting an unfinished call as if it were a result is the failure this must not have.
    transport, calls = _wire(PENDING)
    disp, queue = _dispatcher(transport, plugin_poll_max=5)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert not res.ok
        assert res.category == D011Category.TIMEOUT.value
        assert len(calls) <= 6  # bounded by plugin_poll_max, not spinning
    finally:
        await queue.aclose()


async def test_a_non_pending_result_is_returned_without_any_poll() -> None:
    transport, calls = _wire(DONE)
    disp, queue = _dispatcher(transport)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert res.ok and len(calls) == 1
    finally:
        await queue.aclose()


async def test_an_unreadable_body_ends_the_loop_rather_than_holding_the_lane() -> None:
    # The plugin body is untrusted and arbitrarily shaped. Anything we cannot read as an EXPLICIT
    # pending must end the loop -- erring the other way lets a malformed body hold the serial VaM
    # lane for the whole budget, which is a denial of service on every other op.
    for body in ("{ not json", "", json.dumps({"status": "ok"}), json.dumps(["not", "a", "dict"])):
        transport, calls = _wire(body)
        disp, queue = _dispatcher(transport)
        try:
            res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
            # Not polled, and (Task 11) only a body with status "ok" is a success.
            assert res.ok is (body == json.dumps({"status": "ok"})), body
            assert len(calls) == 1, f"{body!r} should not have been polled"
        finally:
            await queue.aclose()


async def test_a_failed_call_is_not_treated_as_pending() -> None:
    async def failing(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=False, error="provider exploded", category="provider_error")

    transport = MockVamTransport()
    transport.on_call("plugin-call", failing)
    disp, queue = _dispatcher(transport)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert not res.ok and res.category == "provider_error"
    finally:
        await queue.aclose()


async def test_an_uncorrelated_pending_is_refused_not_polled_blind() -> None:
    # P2-18: a poll RE-READS a storable holding whatever was last written to it. Without the callId
    # echo there is nothing separating THIS call's answer from a stale one an abandoned earlier call
    # finished writing later -- so the pending contract requires correlation.
    transport, calls = _wire(PENDING, DONE, correlated=False)
    disp, queue = _dispatcher(transport)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert not res.ok
        assert res.category == D011Category.PROVIDER_ERROR.value
        assert len(calls) == 1  # refused BEFORE any blind re-read
    finally:
        await queue.aclose()


async def test_an_unechoed_result_is_refused_even_without_pending() -> None:
    # D-073: the echo is required on every result, not only across a polling loop. A single call's
    # slot can hold an earlier call's answer just the same.
    transport, _ = _wire(DONE, correlated=False)
    disp, queue = _dispatcher(transport)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert not res.ok and res.category == D011Category.PROVIDER_ERROR.value
        assert "does not echo this call's callId" in (res.error or "")
    finally:
        await queue.aclose()


async def test_a_final_result_that_lost_the_correlation_is_refused() -> None:
    # Review of Task 12 (M-1): another writer can overwrite the single result slot mid-job with a
    # body that carries NO callId (args that did not parse). Without this check call 1 would be
    # handed someone else's answer as its own.
    replies = [(PENDING, True), (DONE, False)]
    calls: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        body, echoes = replies[min(len(calls) - 1, len(replies) - 1)]
        if echoes:
            return plugin_result(args, json.loads(body))
        return VamResponse(ok=True, content={"result": body})

    transport = MockVamTransport()
    transport.on_call("plugin-call", handler)
    disp, queue = _dispatcher(transport)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_slow", {})
        assert not res.ok
        assert res.category == D011Category.PROVIDER_ERROR.value
        assert "callId" in (res.error or "")
    finally:
        await queue.aclose()
