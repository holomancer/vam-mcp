# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-12 (audit 04 I3; D-039): scene-replacing commits checkpoint the scene FIRST.

load_scene and restore throw away whatever was in the open scene. With a checkpoint taken just
before -- through the ordinary vam_core_checkpoint dispatch -- that loss becomes undoable (restore
the auto checkpoint). A checkpoint that FAILS refuses the commit (an undo point you cannot take is
a destruction you cannot undo), BEFORE the token is redeemed, so the caller can retry. checkpoint:
false (`autoCheckpoint`) opts out, and the commit token binds that choice like any other argument.

Not changed here (owner decision pending, D-039): restore stays a two-call op.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _rig(checkpoint_ok: bool = True) -> tuple[CoreDispatcher, SerialOpQueue, list[str]]:
    t = MockVamTransport()
    order: list[str] = []
    state = {"ok": checkpoint_ok}

    async def checkpoint(_a: dict[str, object]) -> VamResponse:
        order.append("checkpoint")
        if not state["ok"]:
            return VamResponse(ok=False, error="disk full", category="internal")
        return VamResponse(ok=True, content={"checkpoint": "Saves/claude_mcp/auto.json"})

    async def load(_a: dict[str, object]) -> VamResponse:
        order.append("load_scene")
        return VamResponse(ok=True, content={"loaded": "A.json"})

    t.on_call("checkpoint", checkpoint)
    t.on_call("load_scene", load)
    queue = SerialOpQueue()
    queue.start()
    policy = PolicyEngine()

    async def scene_hash() -> str:
        return "H1"

    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=policy,
        now=lambda: NOW,
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
    )
    disp.stub_checkpoint_state = state  # type: ignore[attr-defined]
    return disp, queue, order


async def _commit(disp: CoreDispatcher, args: dict[str, Any]) -> Any:
    prev = await disp.preview_irreversible("p", "vam_core_load_scene", args)
    assert prev.ok, prev.error
    token = str(prev.content["commit_token"])
    return await disp.commit_irreversible("p", "c", "vam_core_load_scene", args, token), token


async def test_the_scene_is_checkpointed_BEFORE_it_is_replaced() -> None:
    disp, queue, order = _rig()
    try:
        res, _ = await _commit(disp, {"path": "A.json"})
        assert res.ok, res.error
        assert order == ["checkpoint", "load_scene"]
        assert res.content["autoCheckpoint"] == "Saves/claude_mcp/auto.json"
    finally:
        await queue.aclose()


async def test_a_failed_checkpoint_refuses_and_leaves_the_token_unspent() -> None:
    disp, queue, order = _rig(checkpoint_ok=False)
    try:
        res, token = await _commit(disp, {"path": "A.json"})
        assert not res.ok
        assert "checkpoint" in (res.error or "")
        assert order == ["checkpoint"]  # nothing was replaced
        # The token was NOT redeemed: once the checkpoint works, the SAME token commits.
        disp.stub_checkpoint_state["ok"] = True  # type: ignore[attr-defined]
        again = await disp.commit_irreversible(
            "p", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert again.ok, again.error
        assert order == ["checkpoint", "checkpoint", "load_scene"]
    finally:
        await queue.aclose()


async def test_autoCheckpoint_false_skips_it() -> None:
    disp, queue, order = _rig()
    try:
        res, _ = await _commit(disp, {"path": "A.json", "autoCheckpoint": False})
        assert res.ok, res.error
        assert order == ["load_scene"]
    finally:
        await queue.aclose()


async def test_the_checkpoint_flag_does_not_reach_the_bridge() -> None:
    t_seen: list[dict[str, object]] = []
    disp, queue, _ = _rig()

    async def load(a: dict[str, object]) -> VamResponse:
        t_seen.append(a)
        return VamResponse(ok=True, content={})

    disp.transport.on_call("load_scene", load)  # type: ignore[attr-defined]
    try:
        await _commit(disp, {"path": "A.json", "autoCheckpoint": True})
        assert t_seen and "autoCheckpoint" not in t_seen[0]
    finally:
        await queue.aclose()


async def test_a_restores_auto_checkpoint_PROTECTS_the_checkpoint_being_restored() -> None:
    # Checkpoint-order review I1: with 20 kept, the auto-checkpoint before restoring the OLDEST
    # one pruned the very file about to be restored. It now names it as protected.
    seen: list[dict[str, object]] = []
    disp, queue, _ = _rig()

    async def checkpoint(a: dict[str, object]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={"checkpoint": "Saves/vam_mcp/checkpoints/auto.json"})

    async def restore(_a: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content={"restored": True})

    disp.transport.on_call("checkpoint", checkpoint)  # type: ignore[attr-defined]
    disp.transport.on_call("restore", restore)  # type: ignore[attr-defined]
    target = "Saves/vam_mcp/checkpoints/oldest_20261101_000000_000.json"
    try:
        prev = await disp.preview_irreversible("p", "vam_core_restore", {"checkpoint": target})
        assert prev.ok, prev.error
        token = str(prev.content["commit_token"])
        res = await disp.commit_irreversible(
            "p", "c", "vam_core_restore", {"checkpoint": target}, token
        )
        assert res.ok, res.error
        assert seen and seen[0].get("protect") == target
    finally:
        await queue.aclose()


async def test_a_load_scene_auto_checkpoint_protects_nothing() -> None:
    seen: list[dict[str, object]] = []
    disp, queue, _ = _rig()

    async def checkpoint(a: dict[str, object]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={"checkpoint": "x.json"})

    disp.transport.on_call("checkpoint", checkpoint)  # type: ignore[attr-defined]
    try:
        await _commit(disp, {"path": "A.json"})
        assert seen and "protect" not in seen[0]
    finally:
        await queue.aclose()


async def test_a_bad_token_takes_no_checkpoint() -> None:
    # Arm-removal review: with nothing else in front of it, a replayed, unknown or another
    # session's token took the auto-checkpoint (which can prune an old one) before being refused.
    disp, queue, order = _rig()
    try:
        args = {"path": "Saves/scene/A.json"}
        (first, token) = await _commit(disp, args)
        assert first.ok
        order.clear()
        replay = await disp.commit_irreversible("p", "c", "vam_core_load_scene", args, token)
        assert not replay.ok and "replayed" in (replay.error or "").lower()
        unknown = await disp.commit_irreversible("p", "c", "vam_core_load_scene", args, "nope")
        assert not unknown.ok
        assert order == []  # no checkpoint, no load
    finally:
        await queue.aclose()
