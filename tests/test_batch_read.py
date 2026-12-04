# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-20 `vam_core_batch_read`: N DIFFERENT reads in ONE wire frame.

WHY, measured rather than assumed: a live session reported ~1 Hz going through per-call round trips
versus 8+ Hz batched, which was the difference between resolving a ~1 second manoeuvre and not.
Observing a moving system needs several DIFFERENT reads TOGETHER -- two atoms' body parts and a
morph filter describe one instant only if they are taken at one instant.

TWO PROPERTIES CARRY THE SAFETY, and both are asserted here rather than trusted:

  1. READ-ONLY, decided from the TABLE (`spec.writes`) rather than a hand-kept allowlist, so a
     mutating tool added later cannot become batchable by being forgotten. This removes the hard
     question about batching -- N writes under one authorization -- instead of answering it.
  2. AUTHORIZATION IS STILL PER OP. The frame coalesces TRANSPORT only. A denied op is not put on
     the wire and gets its own denial back while its neighbours still run, so one frame is never
     one permission.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher, CoreToolError, batchable_core_reads
from vam_mcp.errors import D011Category
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine, TargetDenyList, WriteTarget
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.tools.schema_parts import MAX_BATCH_OPS
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _frames(transport: MockVamTransport) -> list[dict[str, Any]]:
    """Record each `batch` FRAME, so a test can prove N reads travelled as ONE round trip."""
    seen: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        seen.append(args)
        ops = args.get("ops") or []
        return VamResponse(
            ok=True,
            content={
                "ops": [
                    {"index": i, "result": {"ok": True, "content": {"echo": op.get("tool")}}}
                    for i, op in enumerate(ops)
                ]
            },
        )

    transport.on_call("batch", handler)
    return seen


def _make(
    transport: MockVamTransport, *, policy: PolicyEngine | None = None
) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport, queue=queue, policy=policy or PolicyEngine(), now=lambda: NOW
    )
    return disp, queue


async def test_several_DIFFERENT_reads_travel_as_ONE_frame() -> None:
    """The whole point: heterogeneous, and one round trip."""
    t = MockVamTransport()
    frames = _frames(t)
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch_read(
            "p",
            "c",
            [
                {"tool": "vam_core_list_body_parts", "arguments": {"atom": "Fairy"}},
                {"tool": "vam_core_list_body_parts", "arguments": {"atom": "Giant"}},
                {"tool": "vam_core_find_morphs", "arguments": {"atom": "Fairy", "keyword": "gape"}},
            ],
        )
    finally:
        await queue.aclose()

    assert len(frames) == 1, "three reads must be ONE round trip, not three"
    assert [op["tool"] for op in frames[0]["ops"]] == [
        "list_body_parts",
        "list_body_parts",
        "find_morphs",
    ]
    assert len(results) == 3 and all(r.ok for r in results)


async def test_a_MUTATING_tool_is_REFUSED_and_nothing_is_sent() -> None:
    # The safety boundary. Refusing removes the N-writes-under-one-authorization question rather
    # than answering it, and costs the motivating use case nothing -- it wanted to OBSERVE.
    t = MockVamTransport()
    frames = _frames(t)
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError, match="mutating"):
            await disp.dispatch_batch_read(
                "p",
                "c",
                [
                    {"tool": "vam_core_worn_items", "arguments": {"atom": "Person"}},
                    {
                        "tool": "vam_core_set_param",
                        "arguments": {"atom": "A", "storable": "S", "param": "p", "value": 1},
                    },
                ],
            )
    finally:
        await queue.aclose()
    assert frames == [], "a refused batch must not put its READS on the wire either"


def test_the_read_only_rule_is_derived_from_the_TABLE_not_a_hand_kept_list() -> None:
    """So a mutating tool added later cannot become batchable by being forgotten.

    Asserted by construction: every tool the batch would accept must have `writes=False`, computed
    from CORE_TOOLS at test time rather than compared against a copied list.
    """
    from vam_mcp.core_tools import (
        _BATCH_READ_EXCLUDED,
        _CONTENT_SCOPED,
        _PATH_SCOPED,
        CORE_TOOLS,
    )
    from vam_mcp.errors import OpClass

    accepted = {
        name
        for name, spec in CORE_TOOLS.items()
        if not spec.writes
        and spec.op_class is OpClass.READ
        and name not in _PATH_SCOPED
        and name not in _CONTENT_SCOPED
        and name not in _BATCH_READ_EXCLUDED
    }
    assert accepted, "the batch would accept nothing at all"
    assert all(CORE_TOOLS[n].writes is False for n in accepted)
    # And the two reads that motivated batching are in it.
    assert "vam_core_list_body_parts" in accepted
    assert "vam_core_audio_info" in accepted


async def test_a_PATH_bearing_read_is_refused_rather_than_skipping_its_scope_check() -> None:
    # `screenshot` is a read, but its path is checked on the single-op path. Quietly dropping that
    # check to fit it into a frame would trade a boundary for a round trip.
    t = MockVamTransport()
    frames = _frames(t)
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError, match="not batchable"):
            await disp.dispatch_batch_read(
                "p",
                "c",
                # Task 10 step 8: screenshot is vam_core_capture mode view.
                [
                    {
                        "tool": "vam_core_capture",
                        "arguments": {"mode": "view", "path": "Saves/a.jpg"},
                    }
                ],
            )
    finally:
        await queue.aclose()
    assert frames == []


async def test_a_DENIED_op_is_dropped_from_the_frame_while_its_NEIGHBOURS_still_run() -> None:
    """PER-OP AUTHORIZATION, proved by effect.

    One frame must never be one permission. The denied op never reaches the wire, and the ops
    around it are unaffected -- which is exactly what makes batching safe to offer at all.
    """
    policy = PolicyEngine(deny_list=TargetDenyList())
    t = MockVamTransport()
    frames = _frames(t)
    disp, queue = _make(t, policy=policy)

    # A REAL denial in the middle (final review, 2026-11-18: the old body denied nothing once the
    # arm was removed): reading a plugin's MCP result storable is refused to the generic tools.
    try:
        results = await disp.dispatch_batch_read(
            "p",
            "c",
            [
                {"tool": "vam_core_worn_items", "arguments": {"atom": "Person"}},
                {
                    "tool": "vam_core_get_param",
                    "arguments": {
                        "atom": "Person",
                        "storable": "plugin#0",
                        "param": "vamMcpResult",
                    },
                },
                {"tool": "vam_core_audio_info", "arguments": {"atom": "Person"}},
            ],
        )
    finally:
        await queue.aclose()
    assert len(results) == 3
    denied = results[1]
    assert denied.ok is False
    assert denied.category == D011Category.PERMISSION_DENIED
    assert "plugin's MCP tool interface" in str(denied.error)
    # The neighbours ran, in ONE frame that never carried the denied op.
    assert results[0].ok and results[2].ok
    assert len(frames) == 1
    sent = frames[0]["ops"]
    assert len(sent) == 2
    assert all((op.get("arguments") or {}).get("param") != "vamMcpResult" for op in sent)


async def test_more_than_the_cap_is_SPLIT_across_frames_rather_than_refused() -> None:
    # A caller should never have to know the cap exists; a refusal would make them implement the
    # chunking the server already knows how to do.
    t = MockVamTransport()
    frames = _frames(t)
    disp, queue = _make(t)
    one = {"tool": "vam_core_worn_items", "arguments": {"atom": "Person"}}
    ops = [dict(one) for _ in range(MAX_BATCH_OPS + 3)]
    try:
        results = await disp.dispatch_batch_read("p", "c", ops)
    finally:
        await queue.aclose()
    assert len(results) == MAX_BATCH_OPS + 3
    assert len(frames) == 2
    assert len(frames[0]["ops"]) == MAX_BATCH_OPS
    assert len(frames[1]["ops"]) == 3


async def test_an_unknown_tool_and_a_malformed_op_are_REFUSED() -> None:
    t = MockVamTransport()
    _frames(t)
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError, match="unknown tool"):
            await disp.dispatch_batch_read("p", "c", [{"tool": "vam_core_nope", "arguments": {}}])
        with pytest.raises(CoreToolError, match="must be an object"):
            await disp.dispatch_batch_read("p", "c", ["not-an-op"])  # type: ignore[list-item]
    finally:
        await queue.aclose()


def test_the_published_tool_says_it_is_read_only_and_caps_at_the_real_number() -> None:
    from vam_mcp.core_tools import core_tool_definitions

    defs = {d.name: d for d in core_tool_definitions()}
    tool = defs["vam_core_batch_read"]
    assert tool.permission is PermissionClass.READ
    assert "READ-ONLY" in tool.description
    # The cap in the schema must BE the cap, not a number that drifted away from it.
    assert tool.input_schema["properties"]["ops"]["maxItems"] == MAX_BATCH_OPS


async def test_an_empty_op_list_is_an_empty_result_not_an_error() -> None:
    t = MockVamTransport()
    disp, queue = _make(t)
    try:
        assert await disp.dispatch_batch_read("p", "c", []) == []
    finally:
        await queue.aclose()


def test_a_write_target_is_never_built_for_a_batched_read() -> None:
    # Belt to the braces: even if the read-only gate were bypassed, none of the accepted tools can
    # produce a WriteTarget, so none could reach the Tier-0/1 deny or the audio gate.
    from vam_mcp.core_tools import CORE_TOOLS, _write_target

    for name, spec in CORE_TOOLS.items():
        if spec.writes:
            continue
        assert _write_target(spec, {"atom": "A", "storable": "S", "param": "p"}) is None, name
    assert TargetDenyList().denies(WriteTarget(storable="anything", param="read")) is None
    assert D011Category.PERMISSION_DENIED.value == "permission_denied"


async def test_a_read_whose_WIRE_OP_is_shared_with_an_ASYNC_write_is_refused() -> None:
    """`get_transform` and `set_transform` are both the wire op `transform`.

    The bridge's allow-list keys on the WIRE name, so admitting this read would admit the
    multi-frame write -- whose deferred reply would answer over the FRAME's request id. That list is
    the bridge's INDEPENDENT guard against a mistaken hub, so the read is excluded here rather than
    the guard being widened there.
    """
    t = MockVamTransport()
    frames = _frames(t)
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError, match="shared with the multi-frame"):
            await disp.dispatch_batch_read(
                "p", "c", [{"tool": "vam_core_get_transform", "arguments": {"atom": "Person"}}]
            )
    finally:
        await queue.aclose()
    assert frames == []


async def test_a_SLOW_read_is_refused_because_it_answers_over_several_frames() -> None:
    # `checkpoint` is writes=False but multi-frame. An async op inside a batch registers a pending
    # reply that would later answer over the frame's request id.
    t = MockVamTransport()
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError, match="several frames"):
            await disp.dispatch_batch_read("p", "c", [{"tool": "vam_core_checkpoint"}])
    finally:
        await queue.aclose()


def test_EVERY_tool_the_hub_will_batch_is_ALSO_batchable_at_the_BRIDGE() -> None:
    """The two allow-lists must agree, or the hub accepts what the far side refuses.

    They live in different languages and cannot share a constant, so this reads the bridge's list
    out of the C# source (the op registry's batch flags, via scripts/wire_ops.py) and compares.
    That is exactly the drift this project keeps being bitten by -- a guard on one side of a
    boundary that the other side does not honour.
    """
    from scripts.wire_ops import batchable_ops
    from vam_mcp.core_tools import (
        _BATCH_READ_EXCLUDED,
        _CONTENT_SCOPED,
        _PATH_SCOPED,
        CORE_TOOLS,
    )
    from vam_mcp.errors import OpClass

    bridge_ok = set(batchable_ops())
    assert "get_param" in bridge_ok and "transform" not in bridge_ok, "the reader is broken"

    for name, spec in CORE_TOOLS.items():
        if (
            spec.writes
            or spec.op_class is not OpClass.READ
            or name in _PATH_SCOPED
            or name in _CONTENT_SCOPED
            or name in _BATCH_READ_EXCLUDED
        ):
            continue
        assert spec.wire_tool in bridge_ok, (
            f"{name} would be batched by the hub but its wire op {spec.wire_tool!r} is not in the "
            "bridge's op registry as batchable -- the far side would refuse it per op"
        )


# --- P4-26: the two paginated READS join the batch, WITHOUT losing their hub-side guards ---------


def test_list_atoms_and_describe_atom_are_batchable_now() -> None:
    # They were excluded for a mechanical reason, not a principled one: neither had a CoreToolSpec,
    # because both had a bespoke dispatch path, so the batch's table lookup missed them.
    # `list_atoms` is literally batchable in the BRIDGE's own registry -- the far side would have
    # run it all along.
    names = batchable_core_reads()
    assert "vam_core_list_atoms" in names
    assert "vam_core_describe_atom" in names


async def test_a_BATCHED_describe_atom_is_page_capped_EXACTLY_like_the_single_call() -> None:
    """THE GUARD THAT MUST NOT BE LOST IN THE MOVE.

    `_bound_describe_page` is the hub-side promise that a misbehaving VaM side cannot over-return:
    even if the bridge ignores the requested page size, the agent's reply is bounded. It ran on the
    single-call path only. Admitting these tools to the batch by giving them a spec -- and nothing
    else -- would send the same arguments and return VaM's raw page, silently dropping the
    token-budget guarantee for exactly the caller who batches because they are sampling in a loop.
    """
    t = MockVamTransport()

    async def over_return(args: dict[str, Any]) -> VamResponse:
        ops = args.get("ops")
        assert isinstance(ops, list)
        return VamResponse(
            ok=True,
            content={
                "ops": [
                    {
                        "index": index,
                        # 500 items for a page of 5: a bridge that ignores `limit`.
                        "result": {
                            "ok": True,
                            "content": {
                                "items": [f"morph_{i}" for i in range(500)],
                                "total": 500,
                            },
                        },
                    }
                    for index, _op in enumerate(ops)
                ]
            },
        )

    t.on_call("batch", over_return)
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch_read(
            "p",
            "c",
            [
                {
                    "tool": "vam_core_describe_atom",
                    "arguments": {"atom": "Person", "category": "morphs", "limit": 5},
                }
            ],
        )
    finally:
        await queue.aclose()
    assert len(results) == 1
    content = results[0].content
    assert isinstance(content, dict)
    assert len(content["items"]) == 5, "the batch member escaped the hub-side page cap"
    assert content["total"] == 500 and content["has_more"] is True


async def test_a_BATCHED_list_atoms_still_gets_its_positions_NUMERIC() -> None:
    # The other half of the same class of loss. VaM sends every scalar as a QUOTED STRING, and the
    # single-call path converts; a batched read that skipped it would hand the agent
    # {"x": "0.5"} -- which fails schema validation in the very next tool the agent composes with,
    # and which was found live rather than reasoned about.
    t = MockVamTransport()

    async def positions(args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=True,
            content={
                "ops": [
                    {
                        "index": 0,
                        "result": {
                            "ok": True,
                            "content": {
                                "items": [
                                    {
                                        "id": "Person",
                                        "position": {"x": "0.5", "y": "1", "z": "-2"},
                                    }
                                ],
                                "total": 1,
                            },
                        },
                    }
                ]
            },
        )

    t.on_call("batch", positions)
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch_read(
            "p", "c", [{"tool": "vam_core_list_atoms", "arguments": {}}]
        )
    finally:
        await queue.aclose()
    content = results[0].content
    assert isinstance(content, dict)
    assert content["items"][0]["position"] == {"x": 0.5, "y": 1.0, "z": -2.0}


async def test_a_BATCHED_describe_atom_STILL_REQUIRES_an_atom() -> None:
    # The argument rules live in PAGED_READS, so the batch path gets exactly the direct path's:
    # if it had its own handling the rule would apply on one path and not the other.
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError):
            await disp.dispatch_batch_read(
                "p", "c", [{"tool": "vam_core_describe_atom", "arguments": {"keyword": "x"}}]
            )
    finally:
        await queue.aclose()


async def test_the_batched_wire_ARGUMENTS_are_the_same_ones_the_single_call_sends() -> None:
    # Clamping (offset floor, limit ceiling) and dropping empty filters happen in argument prep. If
    # the batch passed the caller's arguments through raw, an over-large `limit` would reach VaM on
    # one path and not the other -- and the two paths would disagree about what the same call means.
    t = MockVamTransport()
    seen: list[dict[str, Any]] = []

    async def single(args: dict[str, Any]) -> VamResponse:
        seen.append(dict(args))
        return VamResponse(ok=True, content={"items": [], "total": 0})

    async def batched(args: dict[str, Any]) -> VamResponse:
        ops = args.get("ops")
        assert isinstance(ops, list)
        for op in ops:
            assert isinstance(op, dict)
            seen.append(dict(op.get("arguments") or {}))
        return VamResponse(
            ok=True,
            content={
                "ops": [{"index": 0, "result": {"ok": True, "content": {"items": [], "total": 0}}}]
            },
        )

    t.on_call("list_atoms", single)
    t.on_call("batch", batched)
    disp, queue = _make(t)
    args: dict[str, Any] = {"offset": -5, "limit": 10_000, "type": "  ", "keyword": "head"}
    try:
        await disp.list_atoms("p", "c", dict(args))
        await disp.dispatch_batch_read(
            "p", "c", [{"tool": "vam_core_list_atoms", "arguments": dict(args)}]
        )
    finally:
        await queue.aclose()
    assert len(seen) == 2
    assert seen[0] == seen[1]
    assert seen[0]["offset"] == 0  # the negative offset was floored, not forwarded
    assert "type" not in seen[0]  # a blank filter is dropped, not sent as ""


async def test_a_BATCHED_unfiltered_describe_atom_says_what_it_listed() -> None:
    # Review of phase 6a, M6: the batch path shares PAGED_READS, so it gets the same note.
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": ["control"], "total": 1})
    disp, queue = _make(t)
    try:
        res = await disp.dispatch_batch_read(
            "p", "c", [{"tool": "vam_core_describe_atom", "arguments": {"atom": "Person"}}]
        )
    finally:
        await queue.aclose()
    assert "vam_core_find_morphs" in str(res)


async def test_a_BATCHED_clamped_list_atoms_limit_is_said() -> None:
    # Refusal audit phase 6b (S7): the batch path says it as the single call does.
    t = MockVamTransport()
    t.set_response("list_atoms", {"items": [], "total": 0})
    disp, queue = _make(t)
    try:
        res = await disp.dispatch_batch_read(
            "p", "c", [{"tool": "vam_core_list_atoms", "arguments": {"limit": 9999}}]
        )
    finally:
        await queue.aclose()
    assert "limitClamped" in str(res)
