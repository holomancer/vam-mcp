# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-047: an op inside `vam_core_batch_read` meets ITS tool's own input schema.

FOUND LIVE (Scene Builder, 2026-11-28). `vam_core_find_morphs` caps `limit` at 100, and a direct
call with `limit: 200` is refused. The same call inside a batch_read op went through: the router's
P0-11 schema check ran on the batch's OWN schema, whose `arguments` is any object, and never on the
op's tool. So a tool meant one thing alone and another inside a frame -- types, enums, bounds and
unknown keys all unchecked.

The rule pinned here: a bad op is refused the way the tool itself refuses it, the refusal names
the op's index, and nothing is sent.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import CoreToolError
from vam_mcp.router import HubToolError
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

BATCH = "vam_core_batch_read"
MORPHS = "vam_core_find_morphs"
GOOD = {"tool": "vam_core_list_body_parts", "arguments": {"atom": "Person"}}


def _hub() -> tuple[Any, list[dict[str, Any]]]:
    t = MockVamTransport()
    frames: list[dict[str, Any]] = []

    async def batch(args: dict[str, Any]) -> VamResponse:
        frames.append(args)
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

    t.on_call("batch", batch)
    return build_hub(t, env={}), frames


async def _refusal(ops: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    hub, frames = _hub()
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", BATCH, {"ops": ops})
    return str(err.value), frames


async def test_a_batched_limit_ABOVE_the_tools_maximum_is_refused_naming_the_op() -> None:
    # The live repro: limit 200 against find_morphs' maximum of 100, as op 1 of 2.
    text, frames = await _refusal(
        [GOOD, {"tool": MORPHS, "arguments": {"atom": "Person", "limit": 200}}]
    )
    assert "ops[1]" in text, text
    assert MORPHS in text, text
    assert "maximum" in text, text  # the tool's own words for the bound it broke
    assert frames == [], "a refused batch must put nothing on the wire"


async def test_the_batch_refusal_says_what_the_DIRECT_call_says() -> None:
    hub, _frames = _hub()
    with pytest.raises(HubToolError) as direct:
        await hub.router.route_scanned("p", "c", MORPHS, {"atom": "Person", "limit": 200})
    batched, _ = await _refusal([{"tool": MORPHS, "arguments": {"atom": "Person", "limit": 200}}])
    # The direct refusal is "<tool>: limit: <message>"; the batch adds only the op's index.
    assert str(direct.value) in batched, (str(direct.value), batched)


async def test_a_wrong_TYPE_in_a_batched_op_is_refused() -> None:
    text, frames = await _refusal([{"tool": MORPHS, "arguments": {"atom": "Person", "limit": "5"}}])
    assert "ops[0]" in text and "integer" in text, text
    assert frames == []


async def test_a_value_outside_a_batched_ops_ENUM_is_refused() -> None:
    text, frames = await _refusal(
        [GOOD, GOOD, {"tool": "vam_core_vam_log", "arguments": {"which": "everything"}}]
    )
    assert "ops[2]" in text and "vam_core_vam_log" in text, text
    assert frames == []


async def test_an_UNKNOWN_key_in_a_batched_op_is_refused() -> None:
    text, frames = await _refusal([{"tool": MORPHS, "arguments": {"atom": "Person", "bogus": 1}}])
    assert "ops[0]" in text and "bogus" in text, text
    assert frames == []


async def test_a_missing_REQUIRED_argument_is_refused_by_the_schema_too() -> None:
    text, frames = await _refusal([GOOD, {"tool": MORPHS, "arguments": {}}])
    assert "ops[1]" in text and "atom" in text, text
    assert frames == []


async def test_a_VALID_batch_still_travels_as_one_frame() -> None:
    hub, frames = _hub()
    await hub.router.route_scanned(
        "p",
        "c",
        BATCH,
        {"ops": [GOOD, {"tool": MORPHS, "arguments": {"atom": "Person", "limit": 100}}]},
    )
    assert len(frames) == 1
    assert [op["tool"] for op in frames[0]["ops"]] == ["list_body_parts", "find_morphs"]


async def test_get_transform_is_still_refused_for_its_OWN_reason() -> None:
    # By design (its wire op is shared with set_transform). The schema check runs after the gate,
    # so a bad argument does not hide the real reason.
    text, _ = await _refusal(
        [{"tool": "vam_core_get_transform", "arguments": {"atom": "Person", "bogus": 1}}]
    )
    assert "set_transform" in text, text


async def test_vam_invoke_of_a_batch_meets_the_same_check() -> None:
    # The proxy path: vam_invoke re-enters route for a hub tool, so it must refuse the same op.
    hub, frames = _hub()
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned(
            "p",
            "c",
            "vam_invoke",
            {
                "name": BATCH,
                "arguments": {"ops": [{"tool": MORPHS, "arguments": {"atom": "P", "limit": 200}}]},
            },
        )
    assert "ops[0]" in str(err.value) and "maximum" in str(err.value)
    assert frames == []


async def test_vam_invoke_of_the_tool_itself_is_schema_checked() -> None:
    hub, _ = _hub()
    with pytest.raises(HubToolError, match="maximum"):
        await hub.router.route_scanned(
            "p", "c", "vam_invoke", {"name": MORPHS, "arguments": {"atom": "P", "limit": 200}}
        )
