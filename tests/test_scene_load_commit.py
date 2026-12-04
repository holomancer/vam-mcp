# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A long scene load detaches instead of timing out (spec 2026-11-20 scene-load-progress, T3-4).

The TGC load (G-029) answered `serial_queue_timeout; not retriable` after 30 s while VaM kept
loading, the token spent and the bridge's verdict dropped. Now the commit waits exactly as long as
before; past that it answers `{state: "loading", loadId}`, frees the lane, and the tracker records
the real outcome when the bridge replies.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import RETRIABLE, SCENE_LOAD_CEILING_S, D011Category, scene_load_transport_s
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.scene_load import SceneLoadTracker
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0
REPLY = {"loaded": "A.json", "ready": True, "waitedSec": 40.0, "recoverySec": 0.0}
CHECKPOINT = "Saves/vam_mcp/checkpoints/x_20261101_000000_000.json"


class Rig:
    def __init__(self) -> None:
        self.t = MockVamTransport()
        self.release = asyncio.Event()
        self.reply: VamResponse = VamResponse(ok=True, content=dict(REPLY))
        self.hash = "H1"
        self.checkpoint_ok = True
        self.order: list[str] = []

        async def checkpoint(_a: dict[str, Any]) -> VamResponse:
            self.order.append("checkpoint")
            if not self.checkpoint_ok:
                return VamResponse(ok=False, error="disk full", category="internal")
            return VamResponse(ok=True, content={"checkpoint": "Saves/vam_mcp/checkpoints/a.json"})

        async def load(_a: dict[str, Any]) -> VamResponse:
            self.order.append("load")
            await self.release.wait()
            return self.reply

        async def get_state(_a: dict[str, Any]) -> VamResponse:
            self.order.append("get_state")
            return VamResponse(ok=True, content={"ready": "true", "loading": "false"})

        async def write(_a: dict[str, Any]) -> VamResponse:
            self.order.append("set_param")
            return VamResponse(ok=True, content={"value": 1})

        self.t.on_call("checkpoint", checkpoint)
        self.t.on_call("load_scene", load)
        self.t.on_call("restore", load)
        self.t.on_call("get_state", get_state)
        self.t.on_call("set_param", write)
        self.queue = SerialOpQueue()
        self.holds = 0

        def hold() -> Any:
            self.holds += 1
            return lambda: None

        async def scene_hash() -> str:
            return self.hash

        self.tracker = SceneLoadTracker(now=lambda: NOW, hold=hold)
        self.disp = CoreDispatcher(
            transport=self.t,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: NOW,
            commit_tokens=CommitTokenStore(),
            scene_hash=scene_hash,
        )
        self.disp.scene_load = self.tracker

    async def preview(self, name: str = "vam_core_load_scene", args: Any = None) -> Any:
        return await self.disp.preview_irreversible("p", name, dict(args or {"path": "A.json"}))

    async def commit(
        self, token: str, name: str = "vam_core_load_scene", args: Any = None, budget: float = 0.05
    ) -> VamResponse:
        return await self.disp.commit_irreversible(
            "p", "c", name, dict(args or {"path": "A.json"}), token, timeout=budget
        )

    def wire(self, op: str = "load_scene") -> tuple[dict[str, Any], float | None]:
        for (tool, args), timeout in zip(self.t.sent_frames, self.t.sent_timeouts, strict=True):
            if tool == op:
                return args, timeout
        raise AssertionError(f"no {op} frame sent")


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    r = Rig()
    r.queue.start()
    try:
        yield r
    finally:
        r.release.set()
        await asyncio.sleep(0)
        await r.queue.aclose()


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def test_a_fast_load_answers_synchronously_and_is_recorded_done(rig: Rig) -> None:
    rig.release.set()
    prev = await rig.preview()
    res = await rig.commit(str(prev.content["commit_token"]), budget=5.0)
    assert res.ok and res.content["loaded"] == "A.json" and "state" not in res.content
    await _settle()
    view = rig.tracker.view()
    assert view is not None and view["state"] == "done" and view["settleS"] == 40.0
    assert view["op"] == "load_scene" and view["scene"] == "A.json"


async def test_a_slow_load_answers_loading_at_the_budget_and_frees_the_lane(rig: Rig) -> None:
    prev = await rig.preview()
    res = await rig.commit(str(prev.content["commit_token"]))
    assert res.ok, res.error
    assert res.content["state"] == "loading"
    assert re.fullmatch(r"load-\d{8}T\d{6}Z-[0-9a-f]{4}", res.content["loadId"])
    assert res.content["op"] == "load_scene" and res.content["scene"] == "A.json"
    assert "vam_process" in res.content["next"]
    assert res.content["autoCheckpoint"] == "Saves/vam_mcp/checkpoints/a.json"
    # The lane is free: a READ completes while the load is still out.
    got = await asyncio.wait_for(rig.disp.dispatch("p", "c", "vam_core_get_state", {}), 2.0)
    assert got.ok and rig.tracker.in_flight() == res.content["loadId"]


async def test_the_late_reply_lands_in_the_tracker(rig: Rig) -> None:
    prev = await rig.preview()
    res = await rig.commit(str(prev.content["commit_token"]))
    load_id = res.content["loadId"]
    rig.release.set()
    await _settle()
    view = rig.tracker.view()
    assert view is not None and view["loadId"] == load_id and view["state"] == "done"
    assert view["result"] == REPLY


async def test_a_bridge_error_is_recorded_failed(rig: Rig) -> None:
    rig.reply = VamResponse(ok=False, error="load failed: boom", category="internal")
    prev = await rig.preview()
    await rig.commit(str(prev.content["commit_token"]))
    rig.release.set()
    await _settle()
    view = rig.tracker.view()
    assert view is not None and view["state"] == "failed"
    assert view["error"] == {"category": "internal", "message": "load failed: boom"}


async def test_a_disconnect_after_detach_is_recorded_lost(rig: Rig) -> None:
    prev = await rig.preview()
    await rig.commit(str(prev.content["commit_token"]))
    rig.t.disconnect()
    await _settle()
    view = rig.tracker.view()
    assert view is not None and view["state"] == "lost" and "disconnected" in view["reason"]


async def test_the_wire_carries_the_load_id_and_the_transport_budget_is_the_bridge_worst_case(
    rig: Rig,
) -> None:
    rig.release.set()
    prev = await rig.preview()
    res = await rig.commit(str(prev.content["commit_token"]), budget=5.0)
    assert res.ok
    args, timeout = rig.wire()
    assert args["loadId"] == rig.tracker.view()["loadId"]  # type: ignore[index]
    assert timeout == scene_load_transport_s(None) == SCENE_LOAD_CEILING_S + 60 + 120 + 60


async def test_an_explicit_timeout_sets_the_transport_budget(rig: Rig) -> None:
    rig.release.set()
    prev = await rig.preview(args={"path": "A.json", "timeout": 100})
    await rig.commit(
        str(prev.content["commit_token"]), args={"path": "A.json", "timeout": 100}, budget=5.0
    )
    _, timeout = rig.wire()
    assert timeout == scene_load_transport_s(100) == 100 + 60 + 100 + 60


@pytest.mark.parametrize("second", ["vam_core_load_scene", "vam_core_restore"])
async def test_a_second_load_during_a_load_is_refused_at_once_token_untouched(
    rig: Rig, second: str
) -> None:
    second_args = (
        {"path": "B.json"} if second == "vam_core_load_scene" else {"checkpoint": CHECKPOINT}
    )
    early = await rig.preview(second, second_args)  # a token minted before the first load
    first = await rig.preview()
    res = await rig.commit(str(first.content["commit_token"]))
    load_id = res.content["loadId"]

    refused = await rig.preview(second, second_args)
    assert not refused.ok and refused.category == D011Category.VAM_NOT_READY.value
    assert load_id in str(refused.error) and "vam_process" in str(refused.error)
    rig.order.clear()
    refused = await rig.commit(str(early.content["commit_token"]), second, second_args)
    assert not refused.ok and refused.category == D011Category.VAM_NOT_READY.value
    assert rig.order == []  # no checkpoint, nothing sent
    assert D011Category.VAM_NOT_READY in RETRIABLE

    rig.release.set()
    await _settle()
    again = await rig.commit(str(early.content["commit_token"]), second, second_args, budget=5.0)
    assert again.ok, again.error  # the token was never spent


async def test_a_stale_token_never_begins_a_load(rig: Rig) -> None:
    prev = await rig.preview()
    rig.hash = "H2"
    res = await rig.commit(str(prev.content["commit_token"]))
    assert not res.ok and rig.tracker.view() is None


async def test_a_missing_scene_never_begins_a_load(rig: Rig) -> None:
    prev = await rig.preview()
    rig.t.set_response("file_exists", {"exists": "false"})
    res = await rig.commit(str(prev.content["commit_token"]))
    assert not res.ok and rig.tracker.view() is None


async def test_a_failed_checkpoint_never_begins_a_load(rig: Rig) -> None:
    prev = await rig.preview()
    rig.checkpoint_ok = False
    res = await rig.commit(str(prev.content["commit_token"]))
    assert not res.ok and rig.tracker.view() is None


async def test_restore_detaches_the_same_way(rig: Rig) -> None:
    prev = await rig.preview("vam_core_restore", {"checkpoint": CHECKPOINT})
    res = await rig.commit(
        str(prev.content["commit_token"]), "vam_core_restore", {"checkpoint": CHECKPOINT}
    )
    assert res.ok and res.content["state"] == "loading" and res.content["op"] == "restore"
    assert res.content["scene"] == CHECKPOINT
    rig.release.set()
    await _settle()
    assert rig.tracker.view()["state"] == "done"  # type: ignore[index]


async def test_without_a_tracker_a_commit_is_exactly_as_before(rig: Rig) -> None:
    rig.disp.scene_load = None
    rig.release.set()
    prev = await rig.preview()
    res = await rig.commit(str(prev.content["commit_token"]), budget=5.0)
    args, timeout = rig.wire()
    assert res.ok and "loadId" not in args and timeout == 5.0


def test_scene_load_ceiling_matches_the_bridge() -> None:
    src = (Path(__file__).parents[1] / "bepinex" / "VamMcpBridge.cs").read_text(encoding="utf-8")
    m = re.search(r"const float SceneLoadCeilingSec = (\d+)f;", src)
    assert m is not None and float(m.group(1)) == SCENE_LOAD_CEILING_S


# --- Task 4: writes wait for an in-flight load --------------------------------------------------

SET = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}


async def _detached(rig: Rig) -> str:
    prev = await rig.preview()
    res = await rig.commit(str(prev.content["commit_token"]))
    assert res.content["state"] == "loading"
    return str(res.content["loadId"])


async def test_a_write_during_a_short_load_waits_then_runs(rig: Rig) -> None:
    await _detached(rig)
    write = asyncio.ensure_future(rig.disp.dispatch("p", "c", "vam_core_set_param", dict(SET)))
    await asyncio.sleep(0.05)
    assert "set_param" not in rig.order  # held while VaM loads
    rig.release.set()
    res = await asyncio.wait_for(write, 5.0)
    assert res.ok, res.error
    assert rig.order.index("set_param") > rig.order.index("load")


async def test_a_write_during_a_long_load_gets_retriable_vam_not_ready_at_its_deadline(
    rig: Rig,
) -> None:
    load_id = await _detached(rig)
    res = await rig.disp.dispatch("p", "c", "vam_core_set_param", dict(SET), timeout=0.05)
    assert not res.ok and res.category == D011Category.VAM_NOT_READY.value
    assert load_id in str(res.error) and "vam_process" in str(res.error)
    assert "set_param" not in rig.order


async def test_reads_never_wait_for_a_load(rig: Rig) -> None:
    await _detached(rig)
    res = await asyncio.wait_for(rig.disp.dispatch("p", "c", "vam_core_get_state", {}), 1.0)
    assert res.ok


# --- final review fixes -------------------------------------------------------------------------


async def test_two_concurrent_commits_one_is_refused_before_its_token_is_spent(rig: Rig) -> None:
    # Review I2: parallel tool calls must never both reach the bridge.
    a = await rig.preview(args={"path": "A.json"})
    b = await rig.preview(args={"path": "B.json"})
    ra, rb = await asyncio.gather(
        rig.commit(str(a.content["commit_token"]), args={"path": "A.json"}),
        rig.commit(str(b.content["commit_token"]), args={"path": "B.json"}),
    )
    results = [ra, rb]
    loading = [r for r in results if r.ok and r.content.get("state") == "loading"]
    refused = [r for r in results if not r.ok]
    assert len(loading) == 1 and len(refused) == 1
    assert refused[0].category == D011Category.VAM_NOT_READY.value
    assert sum(1 for tool, _ in rig.t.sent_frames if tool == "load_scene") == 1
    rig.release.set()
    await _settle()
    loser = "B.json" if loading[0].content["scene"] == "A.json" else "A.json"
    token = str((b if loser == "B.json" else a).content["commit_token"])
    again = await rig.commit(token, args={"path": loser}, budget=5.0)
    assert again.ok, again.error  # the refused commit's token was never spent


async def test_a_detached_load_is_owed_to_wait(rig: Rig) -> None:
    load_id = await _detached(rig)
    owed = rig.tracker.undelivered()
    assert owed is not None and owed["loadId"] == load_id


async def test_a_commit_while_disconnected_begins_no_load(rig: Rig) -> None:
    # Review M9: nothing was sent, so there is no load to report as lost.
    args = {"path": "A.json", "autoCheckpoint": False}
    prev = await rig.preview(args=args)
    rig.t.disconnect()
    res = await rig.commit(str(prev.content["commit_token"]), args=args)
    assert not res.ok and res.category == D011Category.VAM_NOT_CONNECTED.value
    assert rig.tracker.view() is None


async def test_a_write_admitted_before_a_load_began_is_refused_when_it_runs(rig: Rig) -> None:
    # Review M10: the admission check passed, then a load began before the write's turn.
    gate = asyncio.Event()

    async def slow_read(_a: dict[str, Any]) -> VamResponse:
        await gate.wait()
        return VamResponse(ok=True, content={"ready": "true", "loading": "false"})

    rig.t.on_call("get_state", slow_read)
    read = asyncio.ensure_future(rig.disp.dispatch("p", "c", "vam_core_get_state", {}))
    await asyncio.sleep(0.01)  # the lane is busy
    write = asyncio.ensure_future(rig.disp.dispatch("p", "c", "vam_core_set_param", dict(SET)))
    await asyncio.sleep(0.01)  # admitted, queued
    rig.tracker.begin("load-x", "load_scene", "s")
    gate.set()
    res = await asyncio.wait_for(write, 5.0)
    await read
    assert not res.ok and res.category == D011Category.VAM_NOT_READY.value
    assert "set_param" not in rig.order


async def test_the_send_refuses_if_another_load_began_since_its_checks(rig: Any) -> None:
    # Review I2, the last line of defence: whatever reached the send (a path without the commit's
    # reservation), a load already in flight is never overwritten and nothing is sent.
    rig.tracker.begin("load-x", "load_scene", "x")
    res = await rig.disp._scene_load_submit(
        "p", "c", "load_scene", {"path": "A.json"}, label="vam_core_load_scene", timeout=0.05
    )
    assert not res.ok and res.category == D011Category.VAM_NOT_READY.value
    assert "load-x" in str(res.error)
    assert not any(tool == "load_scene" for tool, _ in rig.t.sent_frames)
    assert rig.tracker.in_flight() == "load-x"


def test_the_hub_listens_past_the_bridges_worst_case() -> None:
    # Review Minor 1: uid settle now has its own clock, so the bridge's worst case is the commit
    # wait + min(t, 60) + min(t, 120); the hub listens past it, pinned to the C# constants.
    import re
    from pathlib import Path as _P

    from vam_mcp.errors import scene_load_transport_s

    src = (_P(__file__).resolve().parents[1] / "bepinex" / "VamMcpBridge.cs").read_text(
        encoding="utf-8"
    )
    uid = float(re.search(r"UidSettleBudgetSec = (\d+)f;", src).group(1))  # type: ignore[union-attr]
    rec = float(re.search(r"RecoveryBudgetSec = (\d+)f;", src).group(1))  # type: ignore[union-attr]
    for t in (5.0, 60.0, 100.0, 121.0, 3600.0):
        worst = t + min(t, uid) + min(t, rec)
        assert scene_load_transport_s(t) >= worst + 30, t
