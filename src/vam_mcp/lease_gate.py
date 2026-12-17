# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P6-09 / D-032: the hub side of the VaM lease -- WHICH calls need it, and on whose behalf.

`lease.py` implements the file protocol; this maps hub principals (one per attached session) onto
lease sessions (one per Claude session, shared with that session's vamctl), takes the lease
implicitly for a call that needs it, refreshes the holder's heartbeat on every other call, and
releases when the last proxy carrying a session leaves.

A gate whose file location is unknown (no VaM root configured or detected) ENFORCES NOTHING and
says so in `vam_health`: the lease is cooperative coordination, not a security layer (D-032), and a
hub that refused every write because it could not find a coordination file would be broken for
the very users who never run a second session.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from vam_mcp import lease as _lease
from vam_mcp.errors import LEASE_HELD as _LEASE_HELD
from vam_mcp.lease import (
    HUMAN_DEFAULT_HOURS,
    Clock,
    LeaseError,
    LeaseLockTimeout,
    LeaseUnreadable,
    PidAlive,
    Requester,
    acquire,
    heartbeat,
    holder_valid,
    lease_path,
    read_doc,
    release,
    status,
    utc_now,
)
from vam_mcp.lease import set_human as set_human_lease
from vam_mcp.paths import WriteScope
from vam_mcp.procs import pid_alive

#: The D-011 category a lease refusal carries. Retriable: the holder will release, or lapse.
#: Defined in errors.py beside the enum it extends, so is_retriable knows it (G-032).
LEASE_HELD = _LEASE_HELD

log = logging.getLogger(__name__)

#: G-045 reviews: the window of a BEST-EFFORT lease call, whose failure only costs a heartbeat or
#: is retried later (logged). `unbind` runs on the hub's event loop (shared_hub's detach), where
#: the full 1 s read window, the 5 s lock wait (behind a worker that is itself waiting out a read)
#: or the 2 s replace wait would stall every session, so it bounds its lock, its read and its
#: write by this, and hands a release it could not make to a background thread. A READ call's
#: heartbeat `touch` bounds its lock and its read by it, so it never holds the lock for the full
#: second, nor waits seconds for it. 50 ms covers the longest replace window measured (under
#: 9 ms) five times over.
BEST_EFFORT_TIMEOUT_S = 0.05
#: The longest pause between a background release's attempts (it starts at the best-effort window
#: and doubles): a file held for minutes is not polled hard, and a short spell costs little delay.
RELEASE_RETRY_MAX_S = 5.0


#: G-045 second review: what a caller is told when its session's last proxy left while the lease
#: was being taken for it (the acquire runs in a worker thread), and the lease went straight back.
LEFT_DURING_ACQUIRE = (
    "this session's last connection to the hub closed while its lease was being taken, so the "
    "lease was given back and nothing was sent to VaM; retry from a connected session"
)

#: Final fix wave, M2: what a lease call is told when its session's last proxy had ALREADY left
#: when the call reached the gate. Nothing was taken (LEFT_DURING_ACQUIRE's "given back" would
#: be untrue), and nothing is written.
LEFT_BEFORE_CALL = (
    "this session's last connection to the hub closed before this call ran, so nothing was taken "
    "and nothing was sent to VaM; retry from a connected session"
)

#: Pre-release cleanup A (D4, D5): what a lease call is told for a principal with no binding that
#: has not left either. No production principal is one (the stdio hub binds its only one, and the
#: daemon refuses an attach without an identity), so it is a caller's mistake: refused, never
#: given a stand-in identity, and nothing is taken or written.
NO_IDENTITY = (
    "this connection has no session identity, so the lease cannot be taken for it and nothing was "
    "sent to VaM; reconnect the vam MCP server"
)

#: D-096: what a ONE-SHOT attach (`vam-mcp call`) is told when it closed while its lease check
#: ran and the check took nothing for it: nothing is sent to VaM (LEFT_DURING_ACQUIRE's "given
#: back" would be untrue of this check). Review round 1: true whether or not the call took the
#: lease on an earlier write -- its close gave that one back, unless the session's vam MCP
#: server is still connected or the session holds it again since -- so it says no more. A waiting
#: `vam_lease acquire` (the router's poll) does not stop on it; its next poll meets the departure
#: before the acquire and returns LEFT_BEFORE_CALL, one poll later. Nothing is taken either way.
LEFT_DURING_CHECK = (
    "this connection closed while its lease was being checked, so nothing was sent to VaM and "
    "this check took nothing; only a lease this connection took itself goes back as it "
    "closes, and none while its session's vam MCP server stays connected"
)


class NoLeaseIdentity(RuntimeError):
    """D4: the call's connection has no session identity, so no lease can be taken for it. Not
    `LeaseHeld`: no other session holds anything, and waiting cannot help (precondition_failed)."""


class SessionLeft(RuntimeError):
    """The call's session left (before the call, or while its lease was being taken). Not
    `LeaseHeld`: nobody else holds anything, and a retry from a departed session can never succeed
    (G-060's parked item: it reached the client as lease_held, retriable). precondition_failed."""


class LeaseHeld(RuntimeError):
    """Another session holds VaM. Carries the evidence the caller needs to wait or ask."""

    def __init__(self, message: str, evidence: dict[str, Any]) -> None:
        super().__init__(message)
        self.evidence = evidence


class LeaseGate:
    def __init__(
        self,
        path: Path | None,
        *,
        unavailable_reason: str = "",
        now: Clock = utc_now,
        alive: PidAlive = pid_alive,
    ) -> None:
        self.path = path
        self.unavailable_reason = unavailable_reason
        self.now = now
        self.alive = alive
        self._bound: dict[str, Requester] = {}
        #: G-045 second review: lease calls run in worker threads while the loop binds and unbinds,
        #: so `_bound` is changed, and iterated, only under this (never held across file work).
        self._bound_lock = threading.Lock()
        #: Principals whose proxy has left (unbound, not bound again). A lease call still running
        #: for one -- or queued for a worker thread before it left -- takes nothing and writes
        #: nothing (G-045 re-review M1, pre-release cleanup A D5): its session has no binding left
        #: to act as. Read and changed under `_bound_lock`.
        #: Principals are per connection (`session-<n>`, never reused), so this grows by one short
        #: string per connection closed.
        self._departed: set[str] = set()
        #: The departures the hub's own close caused (G-022): their sessions keep what they hold.
        self._closed_out: set[str] = set()
        #: D-096 (G6, the 1.2.0 live run): principals attached ONE-SHOT, a `vam-mcp call` (or
        #: `plugin call`) connection. Its session identity is its Claude session's, which may hold
        #: the lease by another route (a script, a vamctl); its detach must not end that lease.
        #: Kept after the detach, like `_departed` (principals are never reused), so a lease call
        #: still running for one knows what it was. Read and changed under `_bound_lock`.
        self._one_shot: set[str] = set()
        #: The one-shot principals that took a hold or made a queue entry themselves, each with
        #: that acquisition's `hold_id` (`AcquireResult.hold`): on its detach the call gives back
        #: that one only, and only while it is still in the file (review round 1). Cleared for a
        #: session whose lease this gate releases. Read and changed under `_bound_lock`.
        self._owes: dict[str, str] = {}
        #: P1-14 (b): called with the Claude session id whenever this gate RELEASES that session's
        #: lease (an explicit `vam_lease release`, or its last proxy leaving). The router uses it to
        #: stop a motion driver the session started -- a driver must not outlive its lease.
        self.on_release: Callable[[str], None] | None = None
        #: Pre-release cleanup A (D5): how many times each session's lease has been RELEASED here
        #: (every release that fires `on_release`). A motion or frames start reads it before and
        #: after: a release in between fired the hook before the run had an owner to stop. A count,
        #: not a state check at the end: the session may have reattached meanwhile. Read and
        #: changed under `_bound_lock`; one small int per session.
        self._releases: dict[str, int] = {}
        #: G-022: set while the HUB itself shuts down. Its proxies detach then, but their Claude
        #: sessions are alive and reattach to the next hub as the same session, so their leases
        #: are kept (the lease file still lapses on pid death or heartbeat TTL as always).
        #: RESIDUAL (review M3): a session whose MCP server stays disconnected while its Claude
        #: process lives keeps the lease until the heartbeat TTL (600 s) -- the pid is the nearest
        #: `claude` ancestor, which can be the long-lived desktop app. Never reset: a gate belongs
        #: to one hub process, which does not serve again after it starts closing.
        self._hub_closing = False

    # -- identity ---------------------------------------------------------------------------------

    def bind(self, principal: str, requester: Requester, *, one_shot: bool = False) -> None:
        """Record which Claude session a hub principal speaks for (from the attach handshake).
        ``one_shot``: a `vam-mcp call` attach (the hello's `one_shot`, D-096), which ends on its
        detach only a lease it took itself."""
        with self._bound_lock:
            self._bound[principal] = requester
            self._departed.discard(principal)
            self._closed_out.discard(principal)
            self._owes.pop(principal, None)
            if one_shot:
                self._one_shot.add(principal)
            else:
                self._one_shot.discard(principal)

    def identity_of(self, principal: str) -> str | None:
        """The session id a lease call for `principal` acts as NOW, or None with no binding (it
        left, D5). Taken before a worker-thread call, so its give-back names the same session even
        if the principal unbinds meanwhile (G-045 re-review M4)."""
        who = self._who(principal)
        return who.session if who is not None else None

    def has_left(self, principal: str) -> bool:
        """Has `principal`'s proxy left (unbound and not bound again)? False for one still
        connected, bound or not: a never-bound principal had no session to leave (D4)."""
        with self._bound_lock:
            return principal in self._departed

    def requester_of(self, principal: str) -> Requester | None:
        """The whole bound requester (G-019: vam_process needs its pid and conversation)."""
        return self._bound.get(principal)

    def session_of(self, principal: str) -> str | None:
        """The Claude session id a principal is bound to, or None."""
        found = self._bound.get(principal)
        return found.session if found is not None else None

    def hub_closing(self) -> None:
        """The hub is shutting down: detaches from now on keep their session's lease (G-022)."""
        self._hub_closing = True

    def unbind(self, principal: str) -> None:
        """A proxy left. Release its session's lease -- unless another proxy still carries it, or
        the hub itself is shutting down (G-022: the session reattaches to the next hub).

        D-096: a ONE-SHOT attach (`vam-mcp call`) is no proxy. Its detach gives back only the
        one acquisition it made itself (a free lease, or the queue entry it made), and only while
        that same hold is still in the file and no proxy of its session is attached: the session
        may hold the lease by another route, or have taken it again since, and a call never ends
        a lease it did not take. Calls do not count for "the last proxy": when that one leaves,
        the session's lease is released as before, whatever calls remain."""
        with self._bound_lock:
            gone = self._bound.pop(principal, None)
            # Every detach is a departure: a call still running for this principal takes nothing
            # (re-review M1). One the hub's own close causes is ALSO marked closed-out: its session
            # reattaches to the next hub and keeps its lease, so nothing it holds is given back
            # (G-022; final review m7, convergence m-1).
            self._departed.add(principal)
            if self._hub_closing:
                self._closed_out.add(principal)
            one_shot = principal in self._one_shot
            hold = self._owes.pop(principal, None)
            if gone is None:
                return  # never bound (D4): it acted as no session, so it holds nothing
            if one_shot and hold is None:
                return  # D-096: a call that took nothing ends nothing
            session = gone.session
            carried = self._carried(session)
        if self.path is None or self._hub_closing or carried:
            return
        try:
            # On the event loop (shared_hub's detach): every wait it can meet is the short one.
            released = release(
                self.path,
                session,
                read_timeout=BEST_EFFORT_TIMEOUT_S,
                lock_timeout=BEST_EFFORT_TIMEOUT_S,
                replace_timeout=BEST_EFFORT_TIMEOUT_S,
                only=hold,
            )
        except (LeaseError, OSError) as exc:  # OSError: a replace a reader held past its window
            # Review m1: said, never silent. Re-review I-A: and tried again off the loop with the
            # full windows -- a QUEUE entry has no TTL and lapses only when its pid exits, which
            # for a long-lived desktop app can be hours, with every later session behind it.
            log.warning(
                "could not release %s's lease as its last proxy left (%s); retrying in the "
                "background",
                session,
                exc,
            )
            self._release_later(session, only=hold)
            return
        if released:
            self._released(session)

    def _release_later(self, session: str, *, only: str | None = None) -> None:
        """unbind's fallback: the same release in a daemon thread, with the full read and replace
        windows, unless the session has reattached by then (it keeps its lease, as G-022 wants).
        The reattach is checked once the FILE lock is held (`release(unless=)`), so a session that
        came back while the lock was busy is never released by it. A busy lock, an unreadable file
        or a blocked replace is tried again, backing off to RELEASE_RETRY_MAX_S, for up to the
        heartbeat TTL (final review m5: by then a hold has lapsed anyway; only a queue entry is
        left, and it is the one that would otherwise wait for its pid). It stops once the hub is
        closing (final review m6: a daemon thread frozen at exit inside the lock leaves a lock file
        the next hub waits out; the session reattaches there instead)."""
        path = self.path
        if path is None:
            return

        def run() -> None:
            deadline = time.monotonic() + _lease.TTL_S
            pause = BEST_EFFORT_TIMEOUT_S
            failure: Exception | None = None
            # Two hub-closing stops: this loop condition (between attempts) and `unless` (inside
            # an attempt already waiting for the lock when the close began). Neither is in the
            # sweep (AGENTS evidence rule 5): dropping the loop condition leaves `unless` to stop
            # it (equivalent), and dropping `unless` is caught only if an attempt happens to be
            # mid-wait at the close -- a kill that depends on timing, which a test cannot pin.
            while not self._hub_closing:
                try:
                    released = release(
                        path,
                        session,
                        lock_timeout=BEST_EFFORT_TIMEOUT_S,
                        unless=lambda: self._hub_closing or self._reattached(session),
                        only=only,
                    )
                except (LeaseLockTimeout, LeaseUnreadable, OSError) as exc:
                    failure = exc
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(pause)
                    pause = min(pause * 2, RELEASE_RETRY_MAX_S)
                    continue
                except LeaseError as exc:  # a newer-format file: waiting cannot fix it
                    failure = exc
                    break
                if released:
                    self._released(session)  # the router hands its hook to the loop
                return
            if self._hub_closing:
                log.info(
                    "abandoned the background release of %s's lease: the hub is closing, and "
                    "the session keeps it for its reattach (G-022)",
                    session,
                )
            elif failure is not None:
                log.warning(
                    "could not release %s's lease in the background either: %s. A held lease "
                    "lapses on its heartbeat TTL; a queue entry only when its pid exits",
                    session,
                    failure,
                )

        threading.Thread(target=run, name=f"lease-release-{session}", daemon=True).start()

    def _reattached(self, session: str) -> bool:
        """Is `session` carried by a bound proxy again? Takes `_bound_lock` (no file work)."""
        with self._bound_lock:
            return self._carried(session)

    def _carried(self, session: str) -> bool:
        """Is `session` still carried by a bound PROXY? One-shot calls never carry it (D-096,
        review round 1). Called under `_bound_lock`."""
        return any(r.session == session and p not in self._one_shot for p, r in self._bound.items())

    def _took(self, principal: str, result: _lease.AcquireResult) -> bool:
        """Note the acquisition a one-shot `principal` made itself, a free lease taken or its
        queue entry (D-096), by its `hold_id`, so its detach gives back that one only; True when
        this call made either. A departed principal is not noted: the caller's give-back handles
        what it took."""
        took = result.taken or result.queued
        if took:
            with self._bound_lock:
                if principal in self._one_shot and principal not in self._departed:
                    self._owes[principal] = result.hold
        return took

    def releases_of(self, session: str) -> int:
        """How many times `session`'s lease has been released here (D5; see `_releases`)."""
        with self._bound_lock:
            return self._releases.get(session, 0)

    def _left_during(self, principal: str, session: str) -> bool:
        """G-045 second review: did `principal` leave while its lease call ran in a worker thread,
        its session carried by no proxy now? Then whatever the acquire did for it -- a grant or a
        queue entry (re-review I-A) -- protects nobody and blocks everyone else. Not a departure
        the hub's own close caused: G-022 keeps that session's lease across the restart (re-review
        M2, final review m7)."""
        with self._bound_lock:
            return (
                principal in self._departed
                and principal not in self._closed_out
                and not self._carried(session)
            )

    def _gives_back(self, principal: str, result: _lease.AcquireResult) -> tuple[bool, str | None]:
        """Of a principal that left during its acquire: is what its session holds now its to give
        back, and which hold (None: the session's, whatever it is)? A proxy's, always; a one-shot
        call's only the acquisition this acquire made, by its `hold_id` (D-096)."""
        with self._bound_lock:
            if principal not in self._one_shot:
                return True, None
        if result.taken or result.queued:
            return True, result.hold
        return False, None

    def _give_back_left(self, who: Requester, only: str | None = None) -> None:
        """What an acquire did for a session that left meanwhile is undone: `release` clears its
        hold and drops its queue entry either way (``only``: just that one acquisition, D-096) --
        unless the session is back by the time the lock is held (final review m8, as the
        background release does)."""
        released = False
        if self.path is not None:
            try:
                released = release(
                    self.path,
                    who.session,
                    unless=lambda: self._reattached(who.session),
                    only=only,
                )
            except (LeaseError, OSError) as exc:
                log.warning("could not give back %s's lease after it left: %s", who.session, exc)
        if released:
            self._released(who.session)

    def _released(self, session: str) -> None:
        with self._bound_lock:
            self._releases[session] = self._releases.get(session, 0) + 1
            # D-096: released, so nothing a call took is left to give back; a lease the session
            # takes again by another route is not the call's.
            for gone in [
                p for p in self._owes if (b := self._bound.get(p)) and b.session == session
            ]:
                del self._owes[gone]
        if self.on_release is not None:
            self.on_release(session)

    def _who(self, principal: str) -> Requester | None:
        """The requester `principal` is bound to, or None (never bound, or left: D4, D5)."""
        return self._bound.get(principal)

    # -- enforcement ------------------------------------------------------------------------------

    def require(self, principal: str) -> bool:
        """Take the lease for a call that needs it, or raise :class:`LeaseHeld` (and queue),
        :class:`SessionLeft` for a principal whose session left, or :class:`NoLeaseIdentity` for
        one that was never bound (D4).

        True when this call TOOK a free lease (not one the session already held)."""
        if self.path is None:
            return False
        with self._bound_lock:  # the identity read with the check, so no unbind falls between
            departed = principal in self._departed
            who = self._who(principal)
        if departed:
            # Gone before this ran: nothing is taken, under no identity (re-review M1), and the
            # reason says so (final fix wave M2: not `left`'s "given back").
            raise SessionLeft(LEFT_BEFORE_CALL)
        if who is None:
            raise NoLeaseIdentity(NO_IDENTITY)
        result = acquire(self.path, who, now=self.now, alive=self.alive)
        self._took(principal, result)
        if self._left_during(principal, who.session):
            gives, only = self._gives_back(principal, result)
            if not gives:
                raise SessionLeft(LEFT_DURING_CHECK)  # D-096: nothing of its own to give back
            self._give_back_left(who, only)
            raise SessionLeft(LEFT_DURING_ACQUIRE)
        if not result.granted:
            holder = result.holder or {}
            raise LeaseHeld(
                result.advice(),
                {
                    "holder": holder.get("label") or holder.get("session"),
                    "holder_session": holder.get("session"),
                    "holder_kind": holder.get("kind"),
                    "position": result.position,
                    "generation": result.generation,
                    "retriable": True,
                },
            )
        return result.taken

    def give_back(self, principal: str, session: str | None = None) -> None:
        """Release a lease a one-shot call took implicitly (peer finding 2026-11-20: a close
        kept it, and the next session queued behind a lease that protected nothing).
        ``session``: the identity the call took it as (`identity_of` before the call), so a
        principal that unbound meanwhile still gives back the right one (re-review M4)."""
        if self.path is None:
            return
        if session is None:
            session = self.identity_of(principal)
            if session is None:
                return  # no binding: it took nothing as any session (D5)
        try:
            released = release(self.path, session)
        except (LeaseError, OSError) as exc:  # OSError: a replace a reader held (final review m4)
            # Review m1: the session keeps a lease it took implicitly until the TTL -- said.
            log.warning("could not release %s's lease after its one-shot call: %s", session, exc)
            return
        if released:
            self._released(session)

    def touch(self, principal: str) -> None:
        """Any other call: refresh the heartbeat if this session is the holder (SPEC: every op)."""
        session = self.identity_of(principal)
        if self.path is None or session is None:
            return  # no binding (it left, D5): it holds nothing to keep alive
        # Best-effort: the TTL is 600 s and every op refreshes. OSError: a replace a reader held
        # past its window, which must not fail the READ call it rides on (final review m4).
        with contextlib.suppress(LeaseError, OSError):
            heartbeat(
                self.path,
                session,
                now=self.now,
                read_timeout=BEST_EFFORT_TIMEOUT_S,
                lock_timeout=BEST_EFFORT_TIMEOUT_S,  # re-review M3: awaited before every READ
                replace_timeout=BEST_EFFORT_TIMEOUT_S,
            )

    # -- the vam_lease tool and vam_health --------------------------------------------------------

    def tool(self, principal: str, arguments: dict[str, Any]) -> dict[str, Any]:
        mode = arguments.get("mode", "status")
        if mode == "status":
            return self.status(principal)
        if self.path is None:
            return self.status(principal)
        if mode == "acquire":
            refused = {
                "granted": False,
                "generation": None,
                "position": None,
                "generations_since": None,
                "advice": LEFT_DURING_ACQUIRE,
                "holder": None,
            }
            label = arguments.get("label")
            labelled = isinstance(label, str) and bool(label.strip())
            with self._bound_lock:
                # ONE check under the lock unbind takes: a principal gone before this ran takes
                # nothing, as no identity (re-review M1), and is never re-bound with its label --
                # this runs in a worker thread, and a ghost binding would keep the session's other
                # proxies from ever releasing on their detach (G-045 second review).
                if principal in self._departed:
                    return refused | {"advice": LEFT_BEFORE_CALL}  # nothing taken (M2)
                who = self._who(principal)
                if who is None:
                    return refused | {"advice": NO_IDENTITY}  # D4: a label binds nobody
                if labelled:
                    # A bound principal's label is updated, keeping its conversation.
                    who = dataclasses.replace(who, label=str(label).strip())
                    self._bound[principal] = who
            result = acquire(self.path, who, now=self.now, alive=self.alive)
            self._took(principal, result)
            if self._left_during(principal, who.session):
                gives, only = self._gives_back(principal, result)
                if not gives:
                    return refused | {"advice": LEFT_DURING_CHECK}  # D-096: nothing of its own
                self._give_back_left(who, only)
                return refused
            return {
                "granted": result.granted,
                "generation": result.generation,
                "position": result.position,
                "generations_since": result.generations_since,
                "advice": result.advice(),
                "holder": _lease.shown(result.holder),  # no `hold_id` (D-096 review round 1)
            }
        if mode == "release":
            session = self.identity_of(principal)
            if session is None:
                return {"released": False}  # no binding (it left, D5): it holds nothing
            released = release(self.path, session)
            if released:
                self._released(session)
            return {"released": released}
        raise ValueError(
            f"vam_lease: unknown mode {mode!r} (status | acquire | release). To take VaM for "
            "the user, use vam_lease_human."
        )

    def set_human(self, on: bool, *, label: str = "", hours: float | None = None) -> dict[str, Any]:
        """`vam_lease_human`: the user takes VaM (``on``) or gives it back. Preempts any agent."""
        if self.path is None:
            raise ValueError(f"vam_lease_human: no lease file ({self.unavailable_reason})")
        before = read_doc(self.path).get("holder") or {}
        displaced = (
            before.get("session")
            if on and before.get("kind") != "human" and holder_valid(before, self.now(), self.alive)
            else None
        )
        result = set_human_lease(
            self.path,
            on,
            label=label,
            hours=HUMAN_DEFAULT_HOURS if hours is None else hours,
            now=self.now,
        )
        if isinstance(displaced, str):
            # Review I1: the displaced agent's motion driver (and anything else bound to its lease)
            # must not keep moving a body under the user's hands -- the same hook a release fires.
            self._released(displaced)
        cleared = not on and before.get("kind") == "human"
        return {
            "human": on,
            "cleared": cleared if not on else None,
            "generation": result.generation,
            "holder": _lease.shown(result.holder),  # no `hold_id` (D-096 review round 2)
        }

    def status(self, principal: str | None = None) -> dict[str, Any]:
        if self.path is None:
            return {"available": False, "reason": self.unavailable_reason}
        try:
            view = status(self.path, now=self.now, alive=self.alive) | {"available": True}
        except LeaseUnreadable as exc:
            # G-045 / D-064: say so, never "free" -- no holder, queue or generation is known. The
            # why goes in `reasons`, as elsewhere (`unreadable` already names a LIST of fields).
            # G-046 (4): no `available` either. True read as "free" beside readable:false, and
            # false already means "no lease file, nothing is gated" -- which is not true here.
            view = {
                "path": str(self.path),
                "readable": False,
                "reasons": {"file": str(exc)},
                "retriable": True,
            }
        if principal is not None:
            view["you"] = self.identity_of(principal)  # None: no binding (it left, D5)
        return view


#: An explicit lease-file location. Wins over the install-relative default -- for an operator with
#: an unusual layout, and for every test that starts a real hub (which must never touch the lease
#: beside the user's own VaM install).
ENV_LEASE_FILE = "VAM_MCP_LEASE_FILE"


def lease_gate_for(env: Mapping[str, str], scope: WriteScope | None) -> LeaseGate:
    """The hub's gate: an explicit file, else beside the install the WRITE SCOPE resolved.

    Reusing the write scope's root keeps one answer to "which VaM is this" across writes,
    provisioning and the lease; two detectors could disagree on a machine with two installs.
    """
    explicit = (env.get(ENV_LEASE_FILE) or "").strip()
    if explicit:
        return LeaseGate(Path(explicit))
    if scope is not None:
        return LeaseGate(lease_path(scope.vam_root))
    return LeaseGate(
        None,
        unavailable_reason=(
            "no VaM root configured or detected, so there is no lease file to coordinate on and "
            f"nothing is gated -- set VAM_MCP_VAM_ROOT (or {ENV_LEASE_FILE})"
        ),
    )
