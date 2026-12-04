# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The scene-load tracker (spec 2026-11-20 scene-load-progress, Task 2).

One per hub: VaM loads one scene at a time. It records every load_scene/restore the hub sends --
fast or detached -- so `vam_process` status/wait/health can say what is loading and how it ended.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any

import pytest

from vam_mcp.scene_load import SceneLoadTracker, new_load_id

REPLY = {"ready": True, "waitedSec": 30.0, "recoverySec": 2.5, "sceneName": "TGC"}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Hold:
    def __init__(self) -> None:
        self.taken = 0
        self.released = 0

    def __call__(self) -> Any:
        self.taken += 1

        def release() -> None:
            self.released += 1

        return release


def _tracker(
    reading: Any = None, *, clock: Clock | None = None, hold: Hold | None = None
) -> SceneLoadTracker:
    return SceneLoadTracker(
        now=clock or Clock(),
        hold=hold or Hold(),
        end_reading=(lambda: reading) if reading else None,
    )


def test_the_load_id_format() -> None:
    a = new_load_id(datetime(2027, 1, 15, 8, 0, 0, tzinfo=UTC))
    b = new_load_id(datetime(2027, 1, 15, 8, 0, 0, tzinfo=UTC))
    assert re.fullmatch(r"load-20270115T080000Z-[0-9a-f]{4}", a)
    assert a.startswith("load-20270115T080000Z-") and b.startswith("load-20270115T080000Z-")


def test_a_load_is_loading_then_done_with_split_times() -> None:
    clock = Clock()
    t = _tracker(clock=clock)
    t.begin("load-1", "load_scene", "Saves/scene/TGC.json")
    clock.t += 42.0
    view = t.view()
    assert view == {
        "loadId": "load-1",
        "op": "load_scene",
        "scene": "Saves/scene/TGC.json",
        "state": "loading",
        "elapsedS": 42.0,
    }
    clock.t += 3.0
    t.finish(REPLY, load_id="load-1")
    done = t.view()
    assert done is not None
    assert done["state"] == "done" and done["totalS"] == 45.0
    assert done["settleS"] == 30.0 and done["recoveryS"] == 2.5
    # A's live validation: "ready" is not "FPS and memory settled" -- the view says what it means.
    assert "committed" in done["settleMeans"] and "FPS" in done["settleMeans"]
    assert done["result"] == REPLY


def test_recovery_seconds_default_to_zero() -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "s")
    t.finish({"ready": True, "waitedSec": 3.0}, load_id="load-1")
    assert t.view()["recoveryS"] == 0.0  # type: ignore[index]


def test_done_snapshots_memory_at_the_end() -> None:
    calls: list[int] = []
    reading = {"process": {"privateBytes": 9, "peakPrivateBytes": 12}, "system": {}}

    def end() -> dict[str, Any]:
        calls.append(1)
        return reading

    t = SceneLoadTracker(now=Clock(), hold=Hold(), end_reading=end)
    t.begin("load-1", "load_scene", "s")
    assert calls == []
    t.finish(REPLY, load_id="load-1")
    assert calls == [1]
    assert t.view()["memoryAtEnd"] == reading  # type: ignore[index]


def test_no_memory_reading_is_named_never_empty() -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "s")
    t.finish(REPLY, load_id="load-1")
    view = t.view()
    assert view is not None and "memoryAtEnd" not in view
    assert "memoryAtEnd" in view["reasons"]


def test_failed_and_lost_states() -> None:
    t = _tracker()
    t.begin("load-1", "restore", "Saves/vam_mcp/checkpoints/x.json")
    t.fail("internal", "load failed: boom", load_id="load-1")
    v = t.view()
    assert v is not None and v["state"] == "failed"
    assert v["error"] == {"category": "internal", "message": "load failed: boom"}
    t.begin("load-2", "load_scene", "s")
    t.lose("VaM disconnected", load_id="load-2")
    v = t.view()
    assert v is not None and v["state"] == "lost" and v["reason"] == "VaM disconnected"


def test_a_late_terminal_for_an_older_load_is_ignored() -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "a")
    t.begin("load-2", "load_scene", "b")
    t.finish(REPLY, load_id="load-1")
    v = t.view()
    assert v is not None and v["loadId"] == "load-2" and v["state"] == "loading"


def test_the_hold_is_taken_at_begin_and_released_once() -> None:
    hold = Hold()
    t = _tracker(hold=hold)
    t.begin("load-1", "load_scene", "s")
    assert (hold.taken, hold.released) == (1, 0)
    t.finish(REPLY, load_id="load-1")
    t.finish(REPLY, load_id="load-1")
    t.lose("x", load_id="load-1")
    assert (hold.taken, hold.released) == (1, 1)


def test_a_new_load_releases_an_unfinished_ones_hold() -> None:
    hold = Hold()
    t = _tracker(hold=hold)
    t.begin("load-1", "load_scene", "a")
    t.begin("load-2", "load_scene", "b")
    assert (hold.taken, hold.released) == (2, 1)


def test_in_flight_only_while_loading() -> None:
    t = _tracker()
    assert t.in_flight() is None and t.view() is None and t.summary() is None
    t.begin("load-1", "load_scene", "s")
    assert t.in_flight() == "load-1"
    assert t.summary() == {"loadId": "load-1", "state": "loading", "elapsedS": 0.0}
    t.finish(REPLY, load_id="load-1")
    assert t.in_flight() is None
    assert t.summary() == {"loadId": "load-1", "state": "done", "totalS": 0.0}


async def test_wait_done_returns_when_finished_and_false_at_timeout() -> None:
    t = _tracker()
    assert await t.wait_done(0.01) is True  # nothing loading: nothing to wait for
    t.begin("load-1", "load_scene", "s")
    assert await t.wait_done(0.01) is False

    async def later() -> None:
        await asyncio.sleep(0.02)
        t.finish(REPLY, load_id="load-1")

    task = asyncio.ensure_future(later())
    assert await t.wait_done(5.0) is True
    await task


@pytest.mark.parametrize("bad", [None, "x", {"waitedSec": "nan"}])
def test_a_malformed_reply_is_still_done_with_the_times_absent(bad: Any) -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "s")
    t.finish(bad, load_id="load-1")
    v = t.view()
    assert v is not None and v["state"] == "done" and "settleS" not in v


async def test_a_new_load_wakes_whoever_waited_on_the_old_one() -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "a")
    old = t._done
    waiter = asyncio.ensure_future(t.wait_done(60.0))
    for _ in range(10):  # until it is really waiting: 3.11's wait_for takes a task of its own
        await asyncio.sleep(0)
    assert old._waiters and not waiter.done()
    t.begin("load-2", "load_scene", "b")
    # Woken, not timed out: well inside its 60 s, in however many loop turns this Python needs.
    done, _ = await asyncio.wait({waiter}, timeout=5.0)
    waiter.cancel()
    assert done == {waiter} and waiter.result() is True


async def test_finish_with_reading_takes_the_reading_off_the_event_loop() -> None:
    # The reading enumerates processes and asks the OS: it must not stall the shared hub's loop.
    import threading

    seen: list[bool] = []

    def end() -> dict[str, Any]:
        seen.append(threading.current_thread() is threading.main_thread())
        return {"process": None, "system": {}}

    t = SceneLoadTracker(now=Clock(), hold=Hold(), end_reading=end)
    t.begin("load-1", "load_scene", "s")
    await t.finish_with_reading(REPLY, load_id="load-1")
    assert seen == [False]
    assert t.view()["memoryAtEnd"] == {"process": None, "system": {}}  # type: ignore[index]


# --- final review fixes -------------------------------------------------------------------------


def test_a_detached_load_is_delivered_once_whatever_its_state() -> None:
    # Review I1: MacGruber detaches at 30 s and finishes at 36.9 s; the agent's wait arrives later.
    t = _tracker()
    assert t.undelivered() is None
    t.begin("load-1", "load_scene", "s")
    t.mark_detached("load-1")
    t.finish(REPLY, load_id="load-1")
    view = t.undelivered()
    assert view is not None and view["state"] == "done" and view["detached"] is True
    t.mark_delivered("load-1")
    assert t.undelivered() is None


def test_a_synchronous_load_is_never_pending_delivery() -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "s")
    t.finish(REPLY, load_id="load-1")
    assert t.undelivered() is None


def test_a_reservation_makes_the_tracker_busy_but_not_in_flight() -> None:
    # Review I2: two commits must not both pass the check; writes (the auto-checkpoint) must not
    # wait on a reservation.
    t = _tracker()
    r = t.reserve()
    assert r is not None and t.busy() is not None and t.in_flight() is None
    assert t.reserve() is None  # a second commit cannot reserve
    t.unreserve(r)
    assert t.busy() is None


def test_busy_names_an_in_flight_load() -> None:
    t = _tracker()
    t.begin("load-1", "load_scene", "s")
    assert t.busy() == "load-1"


async def test_done_comes_at_once_and_the_memory_reading_lands_after() -> None:
    # Review M4: a synchronous reply must not leave the tracker "loading" while the reading runs.
    import threading

    gate = threading.Event()

    def end() -> dict[str, Any]:
        gate.wait(timeout=5)
        return {"system": {}}

    t = SceneLoadTracker(now=Clock(), hold=Hold(), end_reading=end)
    t.begin("load-1", "load_scene", "s")
    task = asyncio.ensure_future(t.finish_with_reading(REPLY, load_id="load-1"))
    await asyncio.sleep(0.01)
    assert t.in_flight() is None and t.view()["state"] == "done"  # type: ignore[index]
    gate.set()
    await task
    assert t.view()["memoryAtEnd"] == {"system": {}}  # type: ignore[index]


def test_the_done_view_splits_out_the_uid_settle_so_the_parts_add_up() -> None:
    # Validation: totalS 31.57 = settleS 17.08 + uidSettleSec 13.99 + ~0.5, and uidSettle was
    # missing from the done view, so the parts did not add up.
    clock = Clock()
    t = _tracker(clock=clock)
    t.begin("load-1", "load_scene", "s")
    clock.t += 31.57
    t.finish({"waitedSec": "17.08", "uidSettleSec": "13.99", "recoverySec": "0"}, load_id="load-1")
    done = t.view()
    assert done is not None
    assert done["uidSettleS"] == 13.99
    assert done["settleS"] + done["uidSettleS"] + done["recoveryS"] <= done["totalS"]


def test_forget_clears_the_record_and_its_hold() -> None:
    hold = Hold()
    t = _tracker(hold=hold)
    t.begin("load-1", "load_scene", "s")
    t.forget()
    assert t.view() is None and t.in_flight() is None and hold.released == 1


def test_the_start_time_comes_from_the_trackers_own_clock() -> None:
    # Review Minor 5: one clock -- the injected `now` -- for elapsed seconds and the start time.
    clock = Clock()
    clock.t = 1_800_000_000.0
    t = _tracker(clock=clock)
    t.begin("load-1", "load_scene", "s")
    assert t.started_utc() == datetime.fromtimestamp(1_800_000_000.0, UTC)


def test_a_lost_load_remembers_when_it_was_lost() -> None:
    clock = Clock()
    clock.t = 1_800_000_000.0
    t = _tracker(clock=clock)
    t.begin("load-1", "load_scene", "s")
    clock.t += 5
    t.lose("x", load_id="load-1")
    assert t.lost_utc() == datetime.fromtimestamp(1_800_000_005.0, UTC)


def test_a_recovery_that_did_not_run_says_why() -> None:
    # Validation of #266: recover:false must read "not run", never like a complete recovery.
    clock = Clock()
    t = _tracker(clock=clock)
    t.begin("load-1", "load_scene", "s")
    t.finish(
        {"waitedSec": "10", "recoverySec": "0", "recoveryNotRun": "recover:false"}, load_id="load-1"
    )
    done = t.view()
    assert done is not None and done["recoveryS"] == 0.0
    assert (
        "not run" in done["reasons"]["recoveryS"]
        and "recover:false" in done["reasons"]["recoveryS"]
    )


def test_a_healthy_load_carries_no_recovery_reason() -> None:
    # Review M5: "nothing was missing" is not a missing or odd figure; it stays out of reasons.
    t = _tracker(clock=Clock())
    t.begin("load-1", "load_scene", "s")
    t.finish(
        {"waitedSec": "10", "recoverySec": "0", "recoveryNotRun": "nothing was missing"},
        load_id="load-1",
    )
    done = t.view()
    assert done is not None and "recoveryS" not in (done.get("reasons") or {})
