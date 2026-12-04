"""P1-14 outbound send-queue: frame-class-scoped drop-oldest backpressure (NFR-4b)."""

from __future__ import annotations

import pytest

from vam_mcp.send_queue import (
    COALESCABLE,
    OfferOutcome,
    SendClass,
    SendOverflow,
    SendQueue,
)


def test_offer_under_capacity_enqueues_fifo() -> None:
    q = SendQueue(capacity=3)
    assert q.offer(SendClass.COMMAND, "a") is OfferOutcome.ENQUEUED
    assert q.offer(SendClass.RESULT, "b") is OfferOutcome.ENQUEUED
    assert len(q) == 2
    assert [i.payload for i in q.drain()] == ["a", "b"]  # FIFO


def test_capacity_must_be_positive() -> None:
    with pytest.raises(ValueError):
        SendQueue(capacity=0)


def test_full_queue_drops_oldest_coalescable_to_admit_a_new_frame() -> None:
    q = SendQueue(capacity=3)
    q.offer(SendClass.PROGRESS, "p1")  # oldest coalescable
    q.offer(SendClass.RESULT, "r1")
    q.offer(SendClass.HEARTBEAT, "h1")
    # Full. A new never-drop frame evicts the OLDEST coalescable (p1), not r1/h1.
    assert q.offer(SendClass.ERROR, "e1") is OfferOutcome.DROPPED_OLDEST
    payloads = [i.payload for i in q.drain()]
    assert "p1" not in payloads  # oldest coalescable dropped
    assert payloads == ["r1", "h1", "e1"]  # never-drop preserved, new appended


def test_full_of_never_drop_rejects_a_never_drop_frame() -> None:
    q = SendQueue(capacity=2)
    q.offer(SendClass.RESULT, "r1")
    q.offer(SendClass.ERROR, "e1")
    with pytest.raises(SendOverflow):
        q.offer(SendClass.HARD_STOP, "stop")  # cannot drop a critical frame -> tear down
    assert len(q) == 2  # unchanged


def test_full_of_never_drop_drops_an_incoming_coalescable_frame() -> None:
    q = SendQueue(capacity=2)
    q.offer(SendClass.RESULT, "r1")
    q.offer(SendClass.LIST_CHANGED, "lc")
    # A new coalescable frame is itself dropped (stale-able), queue unchanged, no overflow.
    assert q.offer(SendClass.PROGRESS, "p") is OfferOutcome.DROPPED_NEW
    assert [i.payload for i in q.drain()] == ["r1", "lc"]


def test_composition_flood_preserves_never_drop_and_drops_only_coalescable() -> None:
    # A progress/heartbeat flood must never evict a queued result/error/list_changed/hard-stop.
    q = SendQueue(capacity=4)
    q.offer(SendClass.RESULT, "r1")
    q.offer(SendClass.ERROR, "e1")
    q.offer(SendClass.HARD_STOP, "stop")
    q.offer(SendClass.PROGRESS, "p_old")  # the only coalescable frame
    for i in range(50):  # flood
        outcome = q.offer(SendClass.PROGRESS, f"p{i}")
        assert outcome in (OfferOutcome.DROPPED_OLDEST, OfferOutcome.DROPPED_NEW)
    survivors = {i.payload for i in q.drain()}
    assert {"r1", "e1", "stop"} <= survivors  # every never-drop frame survived the flood
    assert len(survivors) == 4  # capacity held; only one coalescable slot churned


def test_heartbeat_is_coalescable_and_criticals_are_not() -> None:
    assert COALESCABLE == {SendClass.PROGRESS, SendClass.HEARTBEAT}
    criticals = {
        SendClass.COMMAND,
        SendClass.RESULT,
        SendClass.ERROR,
        SendClass.LIST_CHANGED,
        SendClass.AUDIT,
        SendClass.HARD_STOP,
    }
    assert not (criticals & COALESCABLE)  # disjoint: no critical class is ever droppable


def test_with_multiple_coalescables_the_oldest_is_evicted_first() -> None:
    q = SendQueue(capacity=4)
    q.offer(SendClass.PROGRESS, "p_old")  # oldest coalescable
    q.offer(SendClass.RESULT, "r1")
    q.offer(SendClass.HEARTBEAT, "hb")  # newer coalescable
    q.offer(SendClass.PROGRESS, "p_new")  # newest coalescable
    assert q.offer(SendClass.ERROR, "e1") is OfferOutcome.DROPPED_OLDEST
    payloads = [i.payload for i in q.drain()]
    assert payloads == [
        "r1",
        "hb",
        "p_new",
        "e1",
    ]  # only the OLDEST coalescable (p_old) went; order kept


def test_pop_is_fifo_and_raises_when_empty() -> None:
    q = SendQueue(capacity=2)
    q.offer(SendClass.RESULT, "a")
    assert q.pop().payload == "a"
    with pytest.raises(IndexError):
        q.pop()
