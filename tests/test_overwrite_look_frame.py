# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-033 F12: `frame` on vam_core_overwrite_look -- the framed thumbnail in the two-call path.

`frame` (and its companions) are part of the preview's arguments, so the commit token binds them;
the preview refuses what the save refuses; the commit frames, writes through the overwrite_look
wire op, and restores the view. A framing refusal leaves the token unspent. Spec "Part 2 rulings".
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

OP = "vam_core_overwrite_look"
LOOK = {"name": "Mia", "atom": "Girl"}
VISIBLE = [{"part": "head", "visible": "true"}, {"part": "headroom", "visible": "true"}]


async def _hash() -> str:
    return "scene-hash-1"


def _make(
    head_visible: bool = True,
) -> tuple[CoreDispatcher, SerialOpQueue, MockVamTransport, list[tuple[str, dict[str, Any]]]]:
    order: list[tuple[str, dict[str, Any]]] = []
    t = MockVamTransport()

    async def gpu(_a: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false"})

    async def cam(args: dict[str, Any]) -> VamResponse:
        order.append(("camera", dict(args)))
        if args.get("mode") == "reset":
            return VamResponse(ok=True, content={"restored": "true", "fovRestored": "true"})
        rows = VISIBLE if head_visible else [{"part": "head", "visible": "false"}]
        return VamResponse(ok=True, content={"allVisible": "true", "keyPoints": rows})

    async def write(args: dict[str, Any]) -> VamResponse:
        order.append(("overwrite_look", dict(args)))
        return VamResponse(ok=True, content={"preset": "Custom/x/Preset_Mia.vap"})

    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    t.on_call("overwrite_look", write)
    queue = SerialOpQueue()
    queue.start()
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=reg,
        commit_tokens=CommitTokenStore(),
        scene_hash=_hash,
    )
    return disp, queue, t, order


async def _preview(disp: CoreDispatcher, args: dict[str, Any]) -> VamResponse:
    return await disp.preview_irreversible("p", OP, dict(args))


async def test_a_framed_overwrite_frames_writes_then_puts_the_view_back() -> None:
    disp, queue, _t, order = _make()
    try:
        args = {**LOOK, "frame": True, "ignore": ["Room"], "liftLighting": False}
        prev = await _preview(disp, args)
        assert prev.ok, prev.error
        res = await disp.commit_irreversible("p", "c", OP, dict(args), prev.content["commit_token"])
        assert res.ok, res.error
        assert [op for op, _a in order] == ["camera", "overwrite_look", "camera"]
        assert order[0][1]["mode"] == "frame" and order[0][1]["ignore"] == ["Room"]
        written = order[1][1]
        for key in ("frame", "ignore", "subjects", "settle", "liftLighting"):
            assert key not in written
        assert written["name"] == "Mia"
        assert res.content["viewRestored"] is True and "framing" in res.content
    finally:
        await queue.aclose()


async def test_the_token_binds_frame() -> None:
    disp, queue, _t, order = _make()
    try:
        prev = await _preview(disp, LOOK)
        res = await disp.commit_irreversible(
            "p",
            "c",
            OP,
            {**LOOK, "frame": True, "liftLighting": False},
            prev.content["commit_token"],
        )
        assert not res.ok and res.category == "permission_denied"
        assert order == []
    finally:
        await queue.aclose()


@pytest.mark.parametrize(
    "extra",
    [
        {"frame": True, "scope": "session", "atom": None},
        {"frame": True, "thumbnail": False},
        {"frame": True, "settle": 99},
        {"ignore": ["Room"]},
        {"settle": 1},
    ],
)
async def test_the_preview_refuses_what_the_save_refuses(extra: dict[str, Any]) -> None:
    disp, queue, _t, _order = _make()
    try:
        args = {k: v for k, v in {**LOOK, **extra}.items() if v is not None}
        res = await _preview(disp, args)
        assert not res.ok and res.category == "bad_request", res
        assert "commit_token" not in (res.content or {})
    finally:
        await queue.aclose()


async def test_a_framing_that_cannot_see_her_head_writes_nothing_and_keeps_the_token() -> None:
    disp, queue, _t, order = _make(head_visible=False)
    try:
        args = {**LOOK, "frame": True, "liftLighting": False}
        prev = await _preview(disp, args)
        token = prev.content["commit_token"]
        res = await disp.commit_irreversible("p", "c", OP, dict(args), token)
        assert not res.ok and res.category == "precondition_failed"
        assert "overwrite_look" not in [op for op, _a in order]
        assert order[-1][1] == {"mode": "reset"}
        # Unspent: the token is still good once the obstacle is cleared.
        assert disp.commit_tokens is not None
        disp.commit_tokens.check(token, "p", _identity(args), 1000.0)
    finally:
        await queue.aclose()


async def test_an_unframed_overwrite_is_unchanged() -> None:
    disp, queue, _t, order = _make()
    try:
        prev = await _preview(disp, LOOK)
        res = await disp.commit_irreversible("p", "c", OP, dict(LOOK), prev.content["commit_token"])
        assert res.ok, res.error
        assert [op for op, _a in order] == ["overwrite_look"]
    finally:
        await queue.aclose()


def _identity(args: dict[str, Any]) -> str:
    from vam_mcp.core_tools import _op_identity

    return _op_identity("overwrite_look", args)


def test_overwrite_look_publishes_frame_and_its_companions() -> None:
    from vam_mcp.router import hub_tool_definitions

    defs = {d.name: d for d in hub_tool_definitions()}
    for name in (OP, OP + "_commit"):
        props = defs[name].input_schema["properties"]
        for key in ("frame", "ignore", "subjects", "settle", "liftLighting"):
            assert key in props, (name, key)


async def test_a_framed_commit_spends_its_token() -> None:
    disp, queue, _t, order = _make()
    try:
        args = {**LOOK, "frame": True, "liftLighting": False}
        token = (await _preview(disp, args)).content["commit_token"]
        assert (await disp.commit_irreversible("p", "c", OP, dict(args), token)).ok
        again = await disp.commit_irreversible("p", "c", OP, dict(args), token)
        assert not again.ok and again.category == "permission_denied"
        assert [op for op, _a in order].count("overwrite_look") == 1
    finally:
        await queue.aclose()
