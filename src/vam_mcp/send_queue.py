# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Outbound send-queue with frame-class backpressure (P1-14, NFR-4b).

A bounded outbound queue that never grows without limit and never silently loses a critical frame.
Backpressure is FRAME-CLASS-SCOPED (NFR-4b, QA MAJOR): when the queue is full, room is made by
dropping the OLDEST *coalescable* frame (a stale ``progress``/``heartbeat`` is superseded by a newer
one), so the never-drop classes keep flowing. If nothing coalescable can be dropped:

* an incoming coalescable frame is itself dropped (it is stale-able), and
* an incoming never-drop frame raises :class:`SendOverflow` - the consumer has stalled with a full
  queue of critical frames, so the caller must tear the connection down rather than lose one or grow
  unbounded.

Pure + synchronous (no async, no I/O) - the transport drains it; this module only decides admission.
``offer`` is a non-atomic check-then-act with no lock, so it is CONFINED to a single thread (the
hub's event-loop thread); a producer on another thread (e.g. a VaM callback) must marshal onto it,
never call ``offer`` directly.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import StrEnum, auto
from typing import Any


class SendClass(StrEnum):
    """The backpressure class of an outbound frame."""

    # Never-drop: losing one is a correctness/safety failure.
    COMMAND = auto()
    RESULT = auto()
    ERROR = auto()
    LIST_CHANGED = auto()
    AUDIT = auto()
    HARD_STOP = auto()
    # Coalescable: a newer frame supersedes an older one, so the oldest may be dropped when full.
    PROGRESS = auto()
    HEARTBEAT = auto()


#: The coalescable classes - the only ones ever dropped (drop-oldest scoped to these, NFR-4b).
COALESCABLE: frozenset[SendClass] = frozenset({SendClass.PROGRESS, SendClass.HEARTBEAT})


class OfferOutcome(StrEnum):
    """What :meth:`SendQueue.offer` did with a frame."""

    ENQUEUED = auto()  # accepted with room to spare
    DROPPED_OLDEST = auto()  # full: evicted the oldest coalescable frame to admit this one
    DROPPED_NEW = auto()  # full of never-drop frames: dropped this (coalescable) frame instead
    # (a never-drop frame that cannot be admitted raises SendOverflow instead of an outcome)


class SendOverflow(RuntimeError):
    """The queue is full of never-drop frames and another never-drop frame arrived: tear down."""


@dataclass(frozen=True)
class SendItem:
    """One queued outbound frame."""

    cls: SendClass
    payload: Any


class SendQueue:
    """A bounded FIFO with frame-class-scoped drop-oldest backpressure."""

    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self._capacity = capacity
        self._items: deque[SendItem] = deque()

    def __len__(self) -> int:
        return len(self._items)

    def offer(self, cls: SendClass, payload: Any) -> OfferOutcome:
        """Admit a frame, applying frame-class backpressure; may raise :class:`SendOverflow`."""
        item = SendItem(cls, payload)
        if len(self._items) < self._capacity:
            self._items.append(item)
            return OfferOutcome.ENQUEUED
        # Full: make room by evicting the oldest coalescable frame, if any.
        if self._evict_oldest_coalescable():
            self._items.append(item)
            return OfferOutcome.DROPPED_OLDEST
        # Nothing coalescable to drop - the queue is all never-drop frames.
        if cls in COALESCABLE:
            return OfferOutcome.DROPPED_NEW  # drop the incoming stale-able frame, not the queue
        raise SendOverflow(f"send queue full of never-drop frames; cannot admit {cls.value}")

    def pop(self) -> SendItem:
        """Remove and return the oldest frame (FIFO). Raises ``IndexError`` when empty."""
        return self._items.popleft()

    def drain(self) -> list[SendItem]:
        """Remove and return all queued frames in FIFO order."""
        drained = list(self._items)
        self._items.clear()
        return drained

    def _evict_oldest_coalescable(self) -> bool:
        for index, item in enumerate(self._items):
            if item.cls in COALESCABLE:
                del self._items[index]
                return True
        return False
