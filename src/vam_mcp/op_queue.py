# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Serial op-queue: one VaM lane, fairness, admission, timeout eviction (P1-14, NFR-3/4, sec 9a).

VaM has a single main thread, so every op runs on ONE serial lane. N concurrent MCP clients share
it, so the queue must (a) serialize execution, (b) stay FAIR so a greedy client cannot starve
others, and (c) bound its own memory + a client's share via admission control.

* **fairness** - ops are dispatched ``read`` before ``mutate`` before ``slow`` (a cheap read is not
  stuck behind a 5-8s content-load), and WITHIN a class round-robin across clients (a client that
  floods the lane is interleaved with everyone else, never served back-to-back). LIMIT: with strict
  class priority and no aging, aggregate read pressure ACROSS clients (each under its own cap) can
  still defer a mutate unboundedly - the per-client cap bounds a SINGLE client's share, not the
  cross-client total. Accepted for P1; add mutate-aging if a live load test shows starvation.
* **admission** - over the global ``max_depth`` -> ``queue_full``; over a client's cap ->
  ``rate_limited`` (both retriable, with ``retry_after``); never unbounded growth (NFR-4c).
* **eviction** - each op runs under its per-class timeout tier; a hung op is evicted (the waiter is
  freed with ``serial_queue_timeout``) so it cannot DoS the lane. This assumes ``work`` coroutines
  are cancellation-cooperative (one that swallows ``CancelledError`` holds the lane until it ends).
  NB: eviction frees the WAITER; a synchronous handler that truly freezes VaM's main thread is the
  live ``unrecoverable_hang`` case handled by the P1-06 liveness watchdog, not here.

Cancelling a ``submit`` after the op has been dispatched cancels the *waiter* but does NOT abort the
side effect - ``work`` runs to completion and its result is discarded, so for a non-idempotent
mutate "I cancelled" does not mean "VaM was not mutated".

Deterministically testable: the caller supplies each op as a ``work`` coroutine factory, so tests
drive timing with their own awaitables (no wall-clock sleeps).
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict, defaultdict, deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from vam_mcp.errors import TIMEOUT_TIERS, D011Category, OpClass
from vam_mcp.stop import StopController, StopState

logger = logging.getLogger(__name__)

#: Dispatch priority: a cheap read jumps ahead of a mutate, which jumps ahead of a slow load.
_CLASS_ORDER: tuple[OpClass, ...] = (OpClass.READ, OpClass.MUTATE, OpClass.SLOW)

DEFAULT_MAX_DEPTH = 64
DEFAULT_PER_CLIENT_CAP = 8
#: Advertised backoff on an admission rejection (seconds); the client retries after this.
DEFAULT_RETRY_AFTER = 1.0

Work = Callable[[], Awaitable[Any]]


class OpQueueError(RuntimeError):
    """An op was refused (admission) or evicted (timeout). ``category`` is the D-011 reason."""

    def __init__(self, category: D011Category, *, retry_after: float | None = None) -> None:
        super().__init__(category.value)
        self.category = category
        self.retry_after = retry_after


@dataclass
class _Waiter:
    client_id: str
    op_class: OpClass
    work: Work
    timeout: float
    future: asyncio.Future[Any]
    released: bool = False  # admission count returned exactly once (idempotent _release guard)


class SerialOpQueue:
    """A single-lane scheduler with read>mutate fairness, per-client caps, and timeout eviction."""

    def __init__(
        self,
        *,
        max_depth: int = DEFAULT_MAX_DEPTH,
        per_client_cap: int = DEFAULT_PER_CLIENT_CAP,
        timeouts: dict[OpClass, float] | None = None,
        retry_after: float = DEFAULT_RETRY_AFTER,
        stop: StopController | None = None,
    ) -> None:
        self._max_depth = max_depth
        self._per_client_cap = per_client_cap
        self._timeouts = timeouts or TIMEOUT_TIERS
        self._retry_after = retry_after
        self._stop = stop if stop is not None else StopController()
        # class -> ordered {client_id: FIFO of waiters}; front client is least-recently-served (RR).
        self._queues: dict[OpClass, OrderedDict[str, deque[_Waiter]]] = {
            cls: OrderedDict() for cls in _CLASS_ORDER
        }
        self._depth = 0
        self._inflight: dict[str, int] = defaultdict(int)  # queued + running, per client
        self._wake = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self._current: asyncio.Task[None] | None = None  # the in-flight op, cancellable for preempt
        # The reason an in-flight cancellation reports (preempt=hard_stop; aclose/crash swap it).
        self._cancel_category = D011Category.HARD_STOP_ACTIVE
        self._closed = False

    @property
    def stop_state(self) -> StopState:
        return self._stop.state

    def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.get_running_loop().create_task(self._run())
            self._worker.add_done_callback(self._on_worker_done)

    def _on_worker_done(self, task: asyncio.Task[None]) -> None:
        # Supervision (F2): if the worker ever exits while the queue is still open, it silently
        # stops draining and every outstanding + future submit would hang. Close the lane and fail
        # everything pending (in-flight + queued) so callers get a typed error, not a deadlock.
        if self._closed:
            return  # normal shutdown via aclose
        self._closed = True
        if not task.cancelled() and task.exception() is not None:
            logger.error("op-queue worker crashed", exc_info=task.exception())
        self._cancel_category = D011Category.INTERNAL
        if self._current is not None and not self._current.done():
            self._current.cancel()  # release the in-flight caller
        self._fail_all(OpQueueError(D011Category.INTERNAL))

    async def submit(
        self,
        client_id: str,
        op_class: OpClass,
        work: Work,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Admit + enqueue an op; await its result, or raise ``OpQueueError`` on refuse/evict."""
        if self._closed:
            raise OpQueueError(D011Category.VAM_NOT_CONNECTED)
        if self._stop.stopped:  # human hard-stop or agent pause: refuse new work
            raise OpQueueError(D011Category.HARD_STOP_ACTIVE)
        if self._depth >= self._max_depth:
            raise OpQueueError(D011Category.QUEUE_FULL, retry_after=self._retry_after)
        if self._inflight[client_id] >= self._per_client_cap:
            raise OpQueueError(D011Category.RATE_LIMITED, retry_after=self._retry_after)
        waiter = _Waiter(
            client_id=client_id,
            op_class=op_class,
            work=work,
            timeout=timeout if timeout is not None else self._timeouts[op_class],
            future=asyncio.get_running_loop().create_future(),
        )
        self._queues[op_class].setdefault(client_id, deque()).append(waiter)
        self._depth += 1
        self._inflight[client_id] += 1
        self._wake.set()
        return await waiter.future

    # --- stop control (P1-11) -------------------------------------------------------------------

    def hard_stop(self) -> None:
        """Human hard stop: preempt the lane - cancel the in-flight op + fail all queued, and refuse

        new submits until a human clears it. An agent ``agent_resume`` can NEVER lift this (D-005).
        """
        self._stop.human_stop()
        self._preempt(D011Category.HARD_STOP_ACTIVE)

    def clear_hard_stop(self) -> None:
        """Human clears the hard stop (out-of-band); the lane resumes accepting work."""
        self._stop.human_clear()
        self._wake.set()

    def agent_pause(self) -> None:
        """The agent pauses its own work (preempts like a stop, but the agent may resume it)."""
        self._stop.agent_pause()
        self._preempt(D011Category.HARD_STOP_ACTIVE)

    def agent_resume(self) -> bool:
        """Clear an agent pause. Returns False (and changes nothing) while human-stopped (D-005)."""
        resumed = self._stop.agent_resume()
        if resumed:
            self._wake.set()
        return resumed

    def _preempt(self, category: D011Category) -> None:
        # Release the in-flight caller and fail every queued op with `category`; the worker then
        # idles (it re-checks stopped before the next pick) until a resume/clear wakes it.
        self._cancel_category = category
        if self._current is not None and not self._current.done():
            self._current.cancel()
        self._fail_all(OpQueueError(category))

    async def aclose(self) -> None:
        self._closed = True
        self._cancel_category = D011Category.VAM_NOT_CONNECTED
        if self._current is not None and not self._current.done():
            self._current.cancel()  # release the in-flight caller (F1)
        self._wake.set()  # wake an idle worker so it re-checks _closed and exits on its own
        if self._worker is not None:
            with suppress(asyncio.CancelledError):
                await self._worker
        self._fail_all(OpQueueError(D011Category.VAM_NOT_CONNECTED))

    def _fail_all(self, exc: OpQueueError) -> None:
        for waiter in self._drain_all():
            if not waiter.future.done():
                waiter.future.set_exception(exc)
            self._release(
                waiter
            )  # queued ops never reach _execute, so release their admission count

    # --- worker ---------------------------------------------------------------------------------

    async def _run(self) -> None:
        while not self._closed:
            waiter = None if self._stop.stopped else self._next()
            if waiter is None:  # nothing to do, or stopped: idle until woken (submit / resume)
                await self._wake.wait()
                self._wake.clear()
                continue
            await self._execute(waiter)

    async def _execute(self, waiter: _Waiter) -> None:
        if waiter.future.done():  # caller cancelled while queued: skip the work, release its count
            self._release(waiter)
            return
        self._current = asyncio.ensure_future(self._invoke(waiter))
        try:
            await self._current
        except asyncio.CancelledError:
            # Distinguish cancelling the OP (preempt/timeout: lane survives) from cancelling the
            # WORKER itself (aclose/crash: unwind). Only the latter sets this task's cancelling().
            current = asyncio.current_task()
            if current is not None and current.cancelling() > 0:
                raise
            # If _current was cancelled BEFORE _invoke's body ran, its finally never resolved the
            # future - do it here so the caller is never left hanging (review MAJOR #3).
            if not waiter.future.done():
                self._reject(waiter, OpQueueError(self._cancel_category))
        finally:
            self._current = None
            self._release(waiter)  # idempotent: no-op if _invoke's finally already released

    async def _invoke(self, waiter: _Waiter) -> None:
        # _release runs here (not in _execute) so the admission count settles in the SAME step as
        # the future resolution - otherwise submit's awaiter could resume before the count is freed.
        try:
            result = await asyncio.wait_for(waiter.work(), waiter.timeout)
        except TimeoutError:
            self._reject(waiter, OpQueueError(D011Category.SERIAL_QUEUE_TIMEOUT))
        except asyncio.CancelledError:
            # Preempted (hard-stop) or closing: resolve the in-flight future with the set reason.
            self._reject(waiter, OpQueueError(self._cancel_category))
            raise
        except Exception as exc:  # a handler error rides back to its own caller, lane survives
            self._reject(waiter, exc)
        else:
            if not waiter.future.done():
                waiter.future.set_result(result)
        finally:
            self._release(waiter)

    def _release(self, waiter: _Waiter) -> None:
        if waiter.released:  # exactly-once: _invoke's finally AND _execute's finally both call this
            return
        waiter.released = True
        self._depth -= 1
        self._inflight[waiter.client_id] -= 1
        if self._inflight[waiter.client_id] <= 0:
            del self._inflight[waiter.client_id]

    @staticmethod
    def _reject(waiter: _Waiter, exc: BaseException) -> None:
        if not waiter.future.done():
            waiter.future.set_exception(exc)

    def _next(self) -> _Waiter | None:
        for cls in _CLASS_ORDER:
            clients = self._queues[cls]
            for client_id in list(clients.keys()):
                dq = clients[client_id]
                if dq:
                    waiter = dq.popleft()
                    if dq:
                        clients.move_to_end(client_id)  # round-robin: served client goes last
                    else:
                        del clients[client_id]
                    return waiter
        return None

    def _drain_all(self) -> list[_Waiter]:
        drained: list[_Waiter] = []
        for clients in self._queues.values():
            for dq in clients.values():
                drained.extend(dq)
            clients.clear()
        return drained
