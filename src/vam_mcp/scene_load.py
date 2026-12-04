# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The scene-load TRACKER: what the hub knows about the scene load it sent last (G-029).

Spec: docs/superpowers/specs/2026-11-20-scene-load-progress-design.md.

A heavy scene (TGC, ~13 min, paging) outlives any wait a tool call can hold, and the old answer
was `serial_queue_timeout` with the commit token spent and the bridge's verdict thrown away. The
dispatcher now records EVERY `load_scene` / `restore` it sends here -- fast or detached -- so
`vam_process` status/wait/health can say what is loading, and how the last one ended:

- `loading` -> `done` (the bridge's reply, with the settle and recovery seconds kept APART, the
  hub's total, and one memory reading taken at the end) | `failed` (the bridge refused or erred)
  | `lost` (the link dropped or the transport gave up; the bridge's own `last_load` may still
  know).
- One load at a time (VaM loads one scene at a time). A terminal call for an OLDER load is ignored.
- While a load is in flight it HOLDS the shared hub up (the monitor's hold), so a 13-min load that
  outlives its session is still recorded.

ASCII-only.
"""

from __future__ import annotations

import asyncio
import math
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

#: What `settleS` measures (project A's live validation: VaM can sit at 0.7 FPS with memory still
#: climbing after "ready", so it must not read as "everything settled").
SETTLE_MEANS = (
    "until the scene committed and its atom set stopped changing; textures may still stream "
    "and FPS and memory may still be moving"
)
#: `finish` takes the end-of-load reading itself unless one is given; `_LATER`: the caller does.
_TAKE = object()
_LATER = object()
_NO_READING = "no memory reading is available on this hub (the readings are Windows-only)"


def new_load_id(now: datetime) -> str:
    """`load-<UTC stamp>-<4 hex>`: sortable, and unique enough for one hub's loads."""
    return f"load-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(2)}"


def _seconds(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return round(number, 3) if math.isfinite(number) and number >= 0 else None


class SceneLoadTracker:
    """See the module docstring. Synchronous bookkeeping on the event loop; `wait_done` awaits."""

    def __init__(
        self,
        *,
        now: Callable[[], float],
        hold: Callable[[], Callable[[], None]],
        end_reading: Callable[[], dict[str, Any] | None] | None = None,
    ) -> None:
        self.now = now
        self.hold = hold
        self.end_reading = end_reading
        self._record: dict[str, Any] | None = None
        self._started = 0.0
        self._started_utc: datetime | None = None
        self._lost_utc: datetime | None = None
        self._release: Callable[[], None] | None = None
        self._done = asyncio.Event()
        self._done.set()
        #: The task finishing the current load (its memory reading runs in a thread), kept so it
        #: is not garbage-collected mid-flight.
        self.pending: asyncio.Future[None] | None = None
        #: A commit between its busy check and `begin` (review I2): checked and taken with no await
        #: in between, so two commits can never both pass. Not "in flight": writes (the commit's
        #: own auto-checkpoint) do not wait on it.
        self._reserved: object | None = None
        #: loadIds of detached loads a `wait` has already returned (review I1).
        self._delivered: set[str] = set()

    # -- the load's life ----------------------------------------------------------------------

    def begin(self, load_id: str, op: str, scene: str) -> None:
        """A load was sent. Replaces the last record; releases an unfinished one's hold."""
        self._let_go()
        self._done.set()  # anyone waiting on an unfinished older load is not left hanging
        self._record = {"loadId": load_id, "op": op, "scene": scene, "state": "loading"}
        self._started = self.now()
        self._started_utc = datetime.fromtimestamp(self.now(), UTC)  # one clock (review M5)
        self._lost_utc = None
        self._release = self.hold()
        self._done = asyncio.Event()

    def reserve(self) -> object | None:
        """Take the one load slot for a commit about to send (None when busy)."""
        if self.busy() is not None:
            return None
        self._reserved = object()
        return self._reserved

    def unreserve(self, token: object) -> None:
        if self._reserved is token:
            self._reserved = None

    def busy(self) -> str | None:
        """Why another load may not start now: the in-flight loadId, or a commit in progress."""
        load_id = self.in_flight()
        if load_id is not None:
            return load_id
        return "a load being committed" if self._reserved is not None else None

    def mark_detached(self, load_id: str) -> None:
        """The commit answered "loading": a `wait` owes the caller this load's outcome."""
        if self._record is not None and self._record["loadId"] == load_id:
            self._record["detached"] = True

    def undelivered(self) -> dict[str, Any] | None:
        """The view of a detached load no `wait` has returned yet (whatever its state)."""
        record = self._record
        if record is None or not record.get("detached") or record["loadId"] in self._delivered:
            return None
        return self.view()

    def mark_delivered(self, load_id: str) -> None:
        self._delivered.add(load_id)

    async def finish_with_reading(self, reply: object, *, load_id: str) -> None:
        """`finish` at once, then the end-of-load memory reading in a worker thread (it enumerates
        processes and asks the OS, which must never stall the shared hub's event loop). The load is
        `done` the moment its reply arrives (review M4)."""
        if self._current(load_id) is None:
            return
        self.finish(reply, load_id=load_id, reading=_LATER)
        if self.end_reading is None:
            return
        reading = await asyncio.to_thread(self.end_reading)
        record = self._record
        if record is None or record["loadId"] != load_id:
            return
        reasons = record.get("reasons") or {}
        reasons.pop("memoryAtEnd", None)
        if isinstance(reading, dict):
            record["memoryAtEnd"] = reading
        else:
            reasons["memoryAtEnd"] = _NO_READING
        if reasons:
            record["reasons"] = reasons
        else:
            record.pop("reasons", None)

    def finish(
        self, reply: object, *, load_id: str, reading: dict[str, Any] | None | object = _TAKE
    ) -> None:
        """The bridge's reply arrived (ok): `done`, with the times split and memory at the end.
        ``reading``: one already taken (by `finish_with_reading`); by default it is taken here."""
        record = self._current(load_id)
        if record is None:
            return
        body: Mapping[str, Any] = reply if isinstance(reply, Mapping) else {}
        record["state"] = "done"
        record["totalS"] = self._elapsed()
        settle = _seconds(body.get("waitedSec"))
        if settle is not None:
            record["settleS"] = settle
            record["settleMeans"] = SETTLE_MEANS
            record["recoveryS"] = _seconds(body.get("recoverySec")) or 0.0
            not_run = body.get("recoveryNotRun")
            if not_run and not_run != "nothing was missing":  # review M5: not an odd figure
                # Validation of #266: a load-time A/B passes recover:false; 0 must not read as done.
                record.setdefault("reasons", {})["recoveryS"] = f"recovery was not run ({not_run})"
            # Validation of B: the bridge's uid-settle wait is its own part, so settle + uidSettle +
            # recovery (+ hub transit) add up to the total.
            uid = _seconds(body.get("uidSettleSec"))
            if uid is not None:
                record["uidSettleS"] = uid
        record["result"] = reply
        if reading is _TAKE:
            reading = self.end_reading() if self.end_reading is not None else None
        if isinstance(reading, dict):
            record["memoryAtEnd"] = reading
        elif reading is _LATER:
            record.setdefault("reasons", {})["memoryAtEnd"] = "being read (a moment)"
        else:
            record.setdefault("reasons", {})["memoryAtEnd"] = _NO_READING
        self._end()

    def fail(self, category: str, message: str, *, load_id: str) -> None:
        """The bridge refused or erred: `failed`."""
        record = self._current(load_id)
        if record is None:
            return
        record["state"] = "failed"
        record["totalS"] = self._elapsed()
        record["error"] = {"category": category, "message": message}
        self._end()

    def lose(self, reason: str, *, load_id: str) -> None:
        """No reply will come (the link dropped, or the transport gave up): `lost`."""
        record = self._current(load_id)
        if record is None:
            return
        record["state"] = "lost"
        record["totalS"] = self._elapsed()
        self._lost_utc = datetime.fromtimestamp(self.now(), UTC)
        record["reason"] = reason
        self._end()

    def forget(self) -> None:
        """A new VaM was launched: the previous VaM's load is not this one's (validation of B --
        a fresh launch's wait returned the previous process's load). Clears it and its hold."""
        self._let_go()
        self._done.set()
        self._record = None
        self._started_utc = None

    def lost_utc(self) -> datetime | None:
        """When the current record's load was lost, to place a watchdog stop against it."""
        return self._lost_utc if self._record is not None else None

    def started_utc(self) -> datetime | None:
        """When the current record's load began (wall clock), to place a watchdog stop in it."""
        return self._started_utc if self._record is not None else None

    # -- reading it ---------------------------------------------------------------------------

    def in_flight(self) -> str | None:
        """The loadId while a load is `loading`, else None."""
        record = self._record
        return str(record["loadId"]) if record and record["state"] == "loading" else None

    async def wait_done(self, timeout: float) -> bool:
        """True once no load is in flight; False if one still is after `timeout` seconds."""
        if self.in_flight() is None:
            return True
        try:
            await asyncio.wait_for(self._done.wait(), max(0.0, timeout))
        except TimeoutError:
            return False
        return True

    def view(self) -> dict[str, Any] | None:
        """The record; a loading one carries its elapsed seconds."""
        if self._record is None:
            return None
        out = dict(self._record)
        if out["state"] == "loading":
            out["elapsedS"] = self._elapsed()
        return out

    def summary(self) -> dict[str, Any] | None:
        """One line for `vam_health`."""
        view = self.view()
        if view is None:
            return None
        key = "elapsedS" if view["state"] == "loading" else "totalS"
        return {"loadId": view["loadId"], "state": view["state"], key: view.get(key)}

    # -- internals ----------------------------------------------------------------------------

    def _current(self, load_id: str) -> dict[str, Any] | None:
        record = self._record
        if record is None or record["loadId"] != load_id or record["state"] != "loading":
            return None
        return record

    def _elapsed(self) -> float:
        return round(max(0.0, self.now() - self._started), 3)

    def _end(self) -> None:
        self._let_go()
        self._done.set()

    def _let_go(self) -> None:
        release, self._release = self._release, None
        if release is not None:
            release()
