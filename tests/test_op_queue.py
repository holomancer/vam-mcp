"""P1-14 serial op-queue: serialization, read>mutate + round-robin fairness, admission, eviction."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from vam_mcp.errors import D011Category, OpClass
from vam_mcp.op_queue import OpQueueError, SerialOpQueue
from vam_mcp.stop import StopState


async def _settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


class _Lane:
    """A controllable op that occupies the single lane until released."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def work(self) -> str:
        self.started.set()
        await self.release.wait()
        return "blocker"


def _recorder(order: list[str], tag: str) -> Callable[[], Awaitable[str]]:
    """Return a work factory that logs its tag when it runs."""

    async def work() -> str:
        order.append(tag)
        return tag

    return work


async def test_ops_execute_serially_never_overlapping() -> None:
    q = SerialOpQueue()
    q.start()
    active = 0
    max_active = 0

    async def work() -> None:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0)  # yield mid-op; a second op must NOT interleave
        active -= 1

    await asyncio.gather(*(q.submit("c", OpClass.MUTATE, work) for _ in range(5)))
    assert max_active == 1  # the lane is strictly serial
    await q.aclose()


async def test_round_robin_fairness_across_clients() -> None:
    q = SerialOpQueue()
    q.start()
    order: list[str] = []
    lane = _Lane()
    blocker = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()  # worker is now busy; the rest queue up behind it
    # Client A enqueues two, B one - all reads. Fair dispatch interleaves A,B,A (not A,A,B).
    tasks = [
        asyncio.create_task(q.submit("A", OpClass.READ, _recorder(order, "A1"))),
        asyncio.create_task(q.submit("B", OpClass.READ, _recorder(order, "B1"))),
        asyncio.create_task(q.submit("A", OpClass.READ, _recorder(order, "A2"))),
    ]
    await _settle()
    lane.release.set()
    await asyncio.gather(blocker, *tasks)
    assert order == ["A1", "B1", "A2"]
    await q.aclose()


async def test_reads_are_dispatched_before_mutates() -> None:
    q = SerialOpQueue()
    q.start()
    order: list[str] = []
    lane = _Lane()
    blocker = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    # Enqueue a mutate FIRST, then a read; the read must still go first (class priority).
    mutate = asyncio.create_task(q.submit("c", OpClass.MUTATE, _recorder(order, "mutate")))
    read = asyncio.create_task(q.submit("c", OpClass.READ, _recorder(order, "read")))
    await _settle()
    lane.release.set()
    await asyncio.gather(blocker, mutate, read)
    assert order == ["read", "mutate"]
    await q.aclose()


async def test_queue_full_is_rejected() -> None:
    q = SerialOpQueue(max_depth=2)
    q.start()
    lane = _Lane()
    blocker = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()  # blocker is running (not counted in depth once dispatched? it is)
    # depth counts queued+running; blocker occupies 1, one more fills to max_depth=2.
    filler = asyncio.create_task(q.submit("c", OpClass.READ, _recorder([], "f")))
    await _settle()
    with pytest.raises(OpQueueError) as exc:
        await q.submit("c", OpClass.READ, _recorder([], "overflow"))
    assert exc.value.category is D011Category.QUEUE_FULL
    assert exc.value.retry_after is not None
    lane.release.set()
    await asyncio.gather(blocker, filler)
    await q.aclose()


async def test_per_client_cap_is_rate_limited() -> None:
    q = SerialOpQueue(max_depth=100, per_client_cap=2)
    q.start()
    lane = _Lane()
    blocker = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    # "hog" already has the running blocker? no - blocker is client "gate". hog fills its own 2.
    t1 = asyncio.create_task(q.submit("hog", OpClass.READ, _recorder([], "h1")))
    t2 = asyncio.create_task(q.submit("hog", OpClass.READ, _recorder([], "h2")))
    await _settle()
    with pytest.raises(OpQueueError) as exc:
        await q.submit("hog", OpClass.READ, _recorder([], "h3"))
    assert exc.value.category is D011Category.RATE_LIMITED
    # a DIFFERENT client is unaffected by hog's cap
    other = asyncio.create_task(q.submit("other", OpClass.READ, _recorder([], "o1")))
    await _settle()
    lane.release.set()
    await asyncio.gather(blocker, t1, t2, other)
    await q.aclose()


async def test_hung_op_is_evicted_on_timeout() -> None:
    q = SerialOpQueue()
    q.start()

    async def hang() -> None:
        await asyncio.Event().wait()  # never completes

    with pytest.raises(OpQueueError) as exc:
        await q.submit("c", OpClass.READ, hang, timeout=0.05)
    assert exc.value.category is D011Category.SERIAL_QUEUE_TIMEOUT
    # the lane survives eviction: a normal op still runs
    assert await q.submit("c", OpClass.READ, _recorder([], "after")) == "after"
    await q.aclose()


async def test_handler_error_propagates_and_lane_survives() -> None:
    q = SerialOpQueue()
    q.start()

    async def boom() -> None:
        raise ValueError("handler failed")

    with pytest.raises(ValueError):
        await q.submit("c", OpClass.MUTATE, boom)
    # the lane is not poisoned
    assert await q.submit("c", OpClass.READ, _recorder([], "ok")) == "ok"
    await q.aclose()


async def test_capacity_is_released_after_completion() -> None:
    # After ops complete, depth/per-client counts reset so fresh submits are admitted.
    q = SerialOpQueue(max_depth=2, per_client_cap=1)
    q.start()
    assert await q.submit("c", OpClass.READ, _recorder([], "1")) == "1"
    assert (
        await q.submit("c", OpClass.READ, _recorder([], "2")) == "2"
    )  # would fail if not released
    await q.aclose()


async def test_aclose_fails_both_in_flight_and_queued_ops() -> None:
    # F1: aclose must resolve the IN-FLIGHT op's future (not just queued ones), or its caller hangs.
    q = SerialOpQueue()
    q.start()
    lane = _Lane()
    in_flight = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    queued = asyncio.create_task(q.submit("c", OpClass.READ, _recorder([], "never")))
    await _settle()
    await q.aclose()
    with pytest.raises(OpQueueError):
        await asyncio.wait_for(in_flight, 1.0)  # would hang before the F1 fix
    with pytest.raises(OpQueueError):
        await asyncio.wait_for(queued, 1.0)


async def test_worker_death_fails_outstanding_ops_instead_of_hanging() -> None:
    # F2: if the worker dies while the queue is open, supervision must fail outstanding submits.
    q = SerialOpQueue()
    q.start()
    lane = _Lane()
    in_flight = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    queued = asyncio.create_task(q.submit("c", OpClass.READ, _recorder([], "never")))
    await _settle()
    assert q._worker is not None
    q._worker.cancel()  # simulate an unexpected worker exit (not via aclose)
    with pytest.raises(OpQueueError):
        await asyncio.wait_for(in_flight, 1.0)
    with pytest.raises(OpQueueError):
        await asyncio.wait_for(queued, 1.0)
    # the lane is now closed: a new submit fails fast rather than hanging
    with pytest.raises(OpQueueError):
        await q.submit("c", OpClass.READ, _recorder([], "x"))


async def test_cancelled_while_queued_releases_capacity() -> None:
    # Cancelling a queued submit must not leak depth/per-client accounting.
    q = SerialOpQueue(max_depth=3, per_client_cap=3)
    q.start()
    lane = _Lane()
    blocker = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    victim = asyncio.create_task(q.submit("c", OpClass.READ, _recorder([], "victim")))
    await _settle()
    victim.cancel()  # caller goes away while the op sits in the queue
    with pytest.raises(asyncio.CancelledError):
        await victim
    lane.release.set()
    await blocker
    await _settle()
    # capacity fully released -> a fresh burst is admitted and served
    order: list[str] = []
    await asyncio.gather(
        *(q.submit("c", OpClass.READ, _recorder(order, f"n{i}")) for i in range(3))
    )
    assert len(order) == 3
    await q.aclose()


async def test_class_priority_and_round_robin_compose() -> None:
    # Reads from A and B plus a mutate: both reads (RR across clients) precede the mutate.
    q = SerialOpQueue()
    q.start()
    order: list[str] = []
    lane = _Lane()
    blocker = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    tasks = [
        asyncio.create_task(q.submit("A", OpClass.MUTATE, _recorder(order, "mutate"))),
        asyncio.create_task(q.submit("A", OpClass.READ, _recorder(order, "readA"))),
        asyncio.create_task(q.submit("B", OpClass.READ, _recorder(order, "readB"))),
    ]
    await _settle()
    lane.release.set()
    await asyncio.gather(blocker, *tasks)
    assert order == ["readA", "readB", "mutate"]  # both reads first (RR), mutate last
    await q.aclose()


async def test_submit_after_close_is_rejected() -> None:
    q = SerialOpQueue()
    q.start()
    await q.aclose()
    with pytest.raises(OpQueueError) as exc:
        await q.submit("c", OpClass.READ, _recorder([], "x"))
    assert exc.value.category is D011Category.VAM_NOT_CONNECTED


# --- P1-11: hard human-stop preempts the serial queue ------------------------------------------


async def test_hard_stop_preempts_in_flight_and_queued() -> None:
    q = SerialOpQueue()
    q.start()
    lane = _Lane()
    in_flight = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    queued = asyncio.create_task(q.submit("c", OpClass.READ, _recorder([], "never")))
    await _settle()
    q.hard_stop()  # human STOP: both the running op AND the queued op are cancelled
    for task in (in_flight, queued):
        with pytest.raises(OpQueueError) as exc:
            await asyncio.wait_for(task, 1.0)
        assert exc.value.category is D011Category.HARD_STOP_ACTIVE
    assert q.stop_state is StopState.HUMAN_STOPPED
    await q.aclose()


async def test_submit_is_rejected_while_hard_stopped() -> None:
    q = SerialOpQueue()
    q.start()
    q.hard_stop()
    with pytest.raises(OpQueueError) as exc:
        await q.submit("c", OpClass.READ, _recorder([], "x"))
    assert exc.value.category is D011Category.HARD_STOP_ACTIVE
    await q.aclose()


async def test_agent_resume_cannot_clear_a_human_stop_on_the_queue() -> None:
    q = SerialOpQueue()
    q.start()
    q.hard_stop()
    assert q.agent_resume() is False  # the agent CANNOT lift a human stop (D-005)
    with pytest.raises(OpQueueError):
        await q.submit("c", OpClass.READ, _recorder([], "x"))  # still stopped
    q.clear_hard_stop()  # only a human clears it
    order: list[str] = []
    assert await q.submit("c", OpClass.READ, _recorder(order, "ok")) == "ok"  # lane resumed
    assert order == ["ok"]
    await q.aclose()


async def test_agent_pause_gates_the_lane_and_agent_can_resume() -> None:
    q = SerialOpQueue()
    q.start()
    q.agent_pause()
    assert q.stop_state is StopState.AGENT_PAUSED
    with pytest.raises(OpQueueError) as exc:
        await q.submit("c", OpClass.READ, _recorder([], "x"))
    assert exc.value.category is D011Category.HARD_STOP_ACTIVE
    assert q.agent_resume() is True  # the agent MAY clear its own pause
    assert await q.submit("c", OpClass.READ, _recorder([], "ok")) == "ok"
    await q.aclose()


async def test_hard_stop_releases_capacity_so_resume_admits_a_full_batch() -> None:
    # Review MAJOR #3 accounting: after preempting an in-flight + queued op, depth/inflight must
    # return to zero so the lane admits max_depth ops again once a human clears the stop.
    q = SerialOpQueue(max_depth=3, per_client_cap=3)
    q.start()
    lane = _Lane()
    in_flight = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    queued = [
        asyncio.create_task(q.submit("c", OpClass.READ, _recorder([], f"q{i}"))) for i in range(2)
    ]
    await _settle()
    q.hard_stop()
    for task in (in_flight, *queued):
        with pytest.raises(OpQueueError):
            await asyncio.wait_for(task, 1.0)
    q.clear_hard_stop()
    order: list[str] = []
    # capacity fully released -> a fresh max_depth batch is admitted and served
    await asyncio.gather(
        *(q.submit("c", OpClass.READ, _recorder(order, f"n{i}")) for i in range(3))
    )
    assert len(order) == 3
    await q.aclose()


async def test_agent_pause_preempts_a_running_op() -> None:
    # agent_pause must preempt an in-flight op too (not only gate new submits).
    q = SerialOpQueue()
    q.start()
    lane = _Lane()
    in_flight = asyncio.create_task(q.submit("gate", OpClass.READ, lane.work))
    await lane.started.wait()
    q.agent_pause()
    with pytest.raises(OpQueueError) as exc:
        await asyncio.wait_for(in_flight, 1.0)
    assert exc.value.category is D011Category.HARD_STOP_ACTIVE
    await q.aclose()


async def test_double_hard_stop_and_aclose_while_stopped_are_safe() -> None:
    q = SerialOpQueue()
    q.start()
    q.hard_stop()
    q.hard_stop()  # idempotent
    assert q.stop_state is StopState.HUMAN_STOPPED
    await q.aclose()  # closing a hard-stopped queue must not hang or error
