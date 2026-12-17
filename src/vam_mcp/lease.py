# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P6-09 / D-032: the VaM LEASE -- several sessions, one running VaM, no trampling.

The format and rules are specified in `docs/lease/SPEC.md`, which vam-mcp OWNS; any other tool that
drives the same VaM (the scene-builder's vamctl prototype) reads and writes the same file and tests
against `tests/fixtures/lease/`. This module is the reference implementation of that spec, kept
free of the hub so it can be tested on its own and so the spec has one executable reading.

**Cooperative coordination between our own sessions, not a security boundary.** Any same-user
process can write the file or claim any session id. It prevents accidents between well-behaved
agents; nothing in the safety model depends on it.

Every mutation is a read-modify-write under an O_EXCL lock file ending in `os.replace`, so two
writers (two sessions, or the hub and the `vam-mcp` CLI) never interleave. A read that cannot
be made (as opposed to one that finds a corrupt file) RAISES `LeaseUnreadable` after a short
Windows retry, so no mutation is ever built on a doc it could not read (G-045 / D-064).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import secrets
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import time as _wall_clock  # a `.tmp`'s age; tests patch `lease.time` for the waits
from typing import Any

from vam_mcp.procs import UNKNOWN, pid_alive, process_started  # shared with the hub's start race

LEASE_DIR = "claude_coord"
LEASE_FILE = "vam_lease.json"
VERSION = 1
#: Control characters (newlines included) are not kept in a label every agent is shown.
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
TTL_S = 600.0
#: A human lease lapses after this many hours unless asked otherwise, and never lasts longer than
#: the maximum (pre-launch spec section 3: a forgotten one must not block every session for ever).
HUMAN_DEFAULT_HOURS = 4
HUMAN_MAX_HOURS = 24
#: The shortest hold: shorter ones would preempt the holder and bump the generation, then lapse at
#: once (the file keeps whole seconds).
HUMAN_MIN_HOURS = 1 / 60
#: A human lease's label is shown to every waiting agent; it may be agent-written (the tool), so it
#: is capped and kept to one plain line.
HUMAN_LABEL_MAX = 80
ENV_SESSION = "VAM_LEASE_SESSION"
#: G-019: Claude Code's id for the CONVERSATION. It outlives the claude process (measured: a
#: `--resume` keeps it in the MCP server's environment, and a desktop session carried its July id
#: in a process started in November), so a launch record can name it. Not the lease identity: a
#: `--continue` handed the MCP server a FRESH id, so a proxy and a CLI could disagree.
ENV_CONVERSATION = "CLAUDE_CODE_SESSION_ID"
_CONVERSATION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,127}")
LOCK_RETRY_S = 0.05
#: How long a writer waits for a Windows reader to let go of the lease file (see write_doc).
REPLACE_TIMEOUT_S = 2.0
#: G-045 / D-064: a Windows READ that meets that replace fails with PermissionError for a moment
#: (measured 2026-11-28 beside a rewriting process, scripts/g045_lease_read_race.py: every window
#: under 9 ms). Tried again every READ_RETRY_S for up to READ_TIMEOUT_S -- over 100x the longest
#: window, and short enough for a reader holding the lock. It blocks the reading thread, so the
#: hub makes these reads in worker threads (review M1).
READ_RETRY_S = 0.01
READ_TIMEOUT_S = 1.0
#: D-064 amended (2026-12-16): a `.tmp` written longer ago than this is a LEFTOVER, never a replace
#: in flight. `write_doc` writes it, then replaces within its replace window (REPLACE_TIMEOUT_S at
#: most), and one blocked rename lasts well under a second (82 ms measured). The `.tmp`'s age, not
#: a caller's read window, says "its writer is gone": a short window must never read as free.
LEFTOVER_TMP_S = REPLACE_TIMEOUT_S + 1.0
LOCK_TIMEOUT_S = 5.0
LOCK_STALE_S = 10.0

#: Time and process liveness are injected so every rule is testable at its exact boundary.
Clock = Callable[[], datetime]
PidAlive = Callable[[int], bool]
ProcessTable = Mapping[int, tuple[int, str]]


class LeaseError(RuntimeError):
    """The lease file could not be locked, or must not be written (it is a newer version)."""


class LeaseUnreadable(LeaseError):
    """G-045 / D-064: the lease file is there but could not be READ (not: could not be parsed).

    Retriable. Raised after the Windows replace window has been waited out, or at once for an error
    waiting cannot fix. Never treated as FREE: a write is never built on a doc it could not read,
    and an unlocked reader says "unreadable right now" rather than give a wrong answer."""


class LeaseLockTimeout(LeaseError):
    """The lock beside the lease file could not be had in time: another writer holds it. Retriable
    (G-045 second review: the hub refuses with `lease_held`, never an unmapped error)."""


def lease_path(vam_root: Path) -> Path:
    """SPEC "Location": `<VAM_ROOT>/claude_coord/vam_lease.json`."""
    return Path(vam_root) / LEASE_DIR / LEASE_FILE


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def holder_valid(holder: Mapping[str, Any] | None, now: datetime, alive: PidAlive) -> bool:
    """A human holds until its ``expires_utc`` (none, or an unreadable one: already over, D7); an
    agent needs a live pid AND a heartbeat younger than the TTL."""
    if not holder:
        return False
    if holder.get("kind") == "human":
        return now < _human_end(holder)
    pid = holder.get("pid")
    beat = parse_iso(holder.get("heartbeat_utc"))
    if not isinstance(pid, int) or beat is None:
        return False
    return alive(pid) and (now - beat).total_seconds() < TTL_S


def human_expiry_usable(holder: Mapping[str, Any]) -> bool:
    """Whether a human hold's `expires_utc` says when it ends: false for a missing, null or
    unreadable one, or one past the maximum hold (all of which count as already over)."""
    return _human_end(holder) != _EPOCH


_EPOCH = datetime.fromtimestamp(0, UTC)


def _human_end(holder: Mapping[str, Any]) -> datetime:
    """When a human hold ends; the epoch (already over) when its `expires_utc` is missing, null or
    unreadable, or further from `acquired_utc` than the maximum hold (review I3). Only a damaged or
    hand-edited file has such a hold, and it is never "for ever" (pre-release cleanup A, D7)."""
    over = _EPOCH
    ends = parse_iso(holder.get("expires_utc"))
    if ends is None:
        return over
    started = parse_iso(holder.get("acquired_utc"))
    if started is not None and (ends - started).total_seconds() > HUMAN_MAX_HOURS * 3600 + 1:
        return over
    return ends


def nearest_claude_ancestor(start: int, table: ProcessTable) -> int | None:
    """Walk parents from `start` (inclusive) to the first process named `claude(.exe)`.

    Pure, so the walk is testable anywhere; the table comes from the OS. Stops on a cycle, which
    PID reuse can produce in a snapshot.
    """
    seen: set[int] = set()
    pid: int | None = start
    while pid is not None and pid not in seen and pid in table:
        seen.add(pid)
        parent, name = table[pid]
        if name.lower() in ("claude.exe", "claude"):
            return pid
        pid = parent
    return None


def _windows_process_table() -> dict[int, tuple[int, str]]:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined, unused-ignore]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        return {}
    table: dict[int, tuple[int, str]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(entry))
        while ok:
            table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
            ok = kernel32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(snap))
    return table


def process_table() -> dict[int, tuple[int, str]]:
    """Every process: pid -> (parent pid, executable name), from a Toolhelp snapshot."""
    return _windows_process_table()


def sane_conversation(value: object) -> str:
    """A conversation id as given, stripped, or "" when it is not 1-128 of `[0-9A-Za-z._-]` starting
    alphanumeric: it ends up in a shared file and in messages, so anything odd counts as absent."""
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    return stripped if _CONVERSATION_RE.fullmatch(stripped) else ""


def conversation_id(env: Mapping[str, str] | None = None) -> str:
    """This process's Claude conversation id (`CLAUDE_CODE_SESSION_ID`), or "" (G-019)."""
    source = os.environ if env is None else env
    return sane_conversation(source.get(ENV_CONVERSATION))


def session_identity(
    env: Mapping[str, str] | None = None,
    *,
    start_pid: int | None = None,
    table: ProcessTable | None = None,
) -> tuple[str, int]:
    """(session id, pid): `claude:<pid>` of the nearest claude ancestor; `VAM_LEASE_SESSION` wins.

    With no claude ancestor (a script run by hand) the session is this process, `proc:<pid>` --
    unique, and honestly not a Claude session.
    """
    source = os.environ if env is None else env
    me = os.getpid() if start_pid is None else start_pid
    override = (source.get(ENV_SESSION) or "").strip()
    if override:
        return override, me
    found = nearest_claude_ancestor(me, process_table() if table is None else table)
    if found is not None:
        return f"claude:{found}", found
    return f"proc:{me}", me


#: The session id the lease gives the user's own hold (`set_human`). No agent may act as it: it
#: would refresh, and release, the user's hold as its own (pre-release cleanup A, inventory S2).
RESERVED_SESSION = "human"

#: The widest pid an identity may carry: a Windows process id is a DWORD. Final fix wave, M1: a
#: wider one made `pid_alive` raise in every session's check of the holder it was.
MAX_PID = 0xFFFFFFFF


def identity_refusal(session: object, pid: object) -> str | None:
    """Why `(session, pid)` cannot be an agent's lease identity, or None when it can (D4).

    The ONE check every way in uses: the shared hub's attach, the proxy before it spawns a hub, and
    the stdio hub at start. A session id is a non-empty string other than RESERVED_SESSION; a pid
    is an int from 1 to MAX_PID (a bool is not one). The reasons never echo the values: an attach
    hello's are a peer's, of any size."""
    if not isinstance(session, str) or not session.strip():
        return "the session id must be a non-empty string"
    if session == RESERVED_SESSION:
        return f"the session id {RESERVED_SESSION!r} is reserved for the user's own hold"
    if type(pid) is not int or pid <= 0:
        return "the session pid must be an integer above 0"
    if pid > MAX_PID:
        return "the session pid must fit in 32 bits, as a Windows process id does"
    return None


@contextlib.contextmanager
def locked(
    path: Path,
    *,
    timeout: float | None = None,
    retry: float = LOCK_RETRY_S,
    stale: float = LOCK_STALE_S,
) -> Iterator[None]:
    """Hold the O_EXCL lock file beside `path`; break one older than `stale` (a crashed writer).
    ``timeout`` defaults to LOCK_TIMEOUT_S, read at call time; past it, `LeaseLockTimeout`."""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    if timeout is None:
        timeout = LOCK_TIMEOUT_S
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except PermissionError:
            # O_CREAT|O_EXCL on a lock file another holder is DELETING fails with
            # ERROR_ACCESS_DENIED, not ERROR_FILE_EXISTS: the same contention, reported
            # differently. Seen in CI -- one of eight concurrent acquirers crashed out of acquire().
            if time.monotonic() >= deadline:
                raise LeaseLockTimeout(f"could not lock {lock} within {timeout:g}s") from None
            time.sleep(retry)
            continue
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > stale:
                    lock.unlink()
                    continue
            if time.monotonic() >= deadline:
                raise LeaseLockTimeout(f"could not lock {lock} within {timeout:g}s") from None
            time.sleep(retry)
            continue
        os.close(fd)
        break
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def empty_doc() -> dict[str, Any]:
    return {
        "version": VERSION,
        "generation": 0,
        "holder": None,
        "queue": [],
        "vam": {"pid": None, "launched_by": None},
        "last_generation": {},
    }


def read_raw(path: Path, *, timeout: float | None = None) -> str | None:
    """The file's text, or None when there is no file. RAISES `LeaseUnreadable` when it is there
    but cannot be read (G-045 / D-064): a PermissionError -- a read meeting a writer's
    `os.replace`, another process holding the file, or a directory at the path -- is tried again
    every READ_RETRY_S for up to ``timeout`` (default READ_TIMEOUT_S) first; any other OSError is
    unreadable at once, since waiting cannot fix it. Bytes that are not UTF-8 raise ValueError
    (UnicodeDecodeError): that is a CORRUPT file, the callers' "unparseable" case, not this one.

    A MISSING file is tried again the same way while a replace may be in flight
    (`_replace_in_flight`, D-064 amended 2026-12-16): on Windows the name can be gone for as long as
    a writer's rename call blocks. Otherwise it is read once more at once, and missing twice in a
    row is None: a file that never existed is None without a wait.

    The wait BLOCKS the calling thread: a caller on the hub's event loop runs this in a worker
    thread, or passes a short ``timeout`` (review M1: one stalled loop stalls every session)."""
    window = READ_TIMEOUT_S if timeout is None else timeout
    deadline = time.monotonic() + window
    missing_once = False
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except (PermissionError, FileNotFoundError) as exc:
            if isinstance(exc, FileNotFoundError) and not _replace_in_flight(path):
                if missing_once:
                    return None
                # Once more, at once: between this read and the looks one replace can end and the
                # NEXT begin (its `.tmp` written after the look for it), so one miss with no write
                # in sight is not yet "missing" (#361 review I2).
                missing_once = True
                continue
            missing_once = False
            if time.monotonic() < deadline:
                time.sleep(READ_RETRY_S)
                continue
            raise LeaseUnreadable(_unreadable_message(path, exc, window)) from exc
        except OSError as exc:
            raise LeaseUnreadable(_unreadable_message(path, exc, window)) from exc


def _replace_in_flight(path: Path) -> bool:
    """After a read found no file: may a writer's replace be in flight? (D-064 amended 2026-12-16)

    Measured on Windows 11 10.0.26300 (D-064's amendment; `scripts/g045_rename_gap_probe.py`):
    beside a rewriting process the name is sometimes GONE while `<file>.tmp` is still there, for as
    long as the rename call blocks (gaps up to 81 ms seen), with os.replace, FileRenameInfo and
    POSIX FileRenameInfoEx alike, and never for a file nobody renames. Read as "missing", that is a
    held lease read as free and a VaM record read as gone (the memory monitor then stops).

    The `.tmp` is looked at FIRST, then the file: a replace that lands between the two looks leaves
    the file there. Yes when the file is there by now, or the `.tmp` was written less than
    LEFTOVER_TMP_S ago (a write under way). An older `.tmp` is a leftover (its writer died, or gave
    up on its replace; the next write rewrites it), so no. A look that cannot be made counts as a
    write made just now: wait, never "free"."""
    written = _modified(path.with_name(path.name + ".tmp"))
    if _modified(path) is not None:
        return True
    return written is not None and _wall_clock() - written < LEFTOVER_TMP_S


def _modified(p: Path) -> float | None:
    """When `p` was last written; None when it is not there; +inf when that cannot be told (it
    then counts as written just now: a write may be under way, so the reader waits)."""
    try:
        return os.stat(p).st_mtime
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return math.inf


def _unreadable_message(path: Path, exc: OSError, window: float) -> str:
    """What was tried, and that it is retriable. Nothing about writes: a read cannot know what its
    caller already wrote (review m1); a caller that knows says so."""
    waited = (
        f" (tried for {window:g}s)" if isinstance(exc, (PermissionError, FileNotFoundError)) else ""
    )
    return f"the lease file {path} could not be read right now{waited}: {exc}; retriable"


def read_doc_strict(path: Path) -> dict[str, Any]:
    """The lease document, RAISING `LeaseError` for a CORRUPT file too -- where `read_doc` calls a
    corrupt file FREE. For the VaM monitor, which ends when the record names another run, so must
    never read "no record" from a file it could not make sense of (review of the memory monitor,
    I1). Unreadable is handled exactly as `read_doc` handles it since G-045 (the replace window
    waited out, then `LeaseUnreadable`); a file that does not exist is genuinely empty."""
    try:
        text = read_raw(path)
        if text is None:
            return empty_doc()
        raw = json.loads(text)
    except ValueError as exc:
        raise LeaseError(f"could not parse {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise LeaseError(f"{path} is not a lease document")
    return {**empty_doc(), **raw}  # the same fields read_doc keeps


def read_doc(path: Path, *, timeout: float | None = None) -> dict[str, Any]:
    """The lease document. Missing or UNPARSEABLE => FREE (a corrupt file must not wedge everyone).

    UNREADABLE is not unparseable (G-045 / D-064): after the Windows replace window this RAISES
    `LeaseUnreadable`, so a read-modify-write refuses instead of writing `empty_doc()` over the
    holder, the queue and the VaM record, and an unlocked reader can say so instead of "free".

    Fields this reader does not know are PRESERVED, so a newer writer's additions survive.
    """
    try:
        text = read_raw(path, timeout=timeout)
        raw = json.loads(text) if text is not None else None
    except ValueError:
        return empty_doc()
    if not isinstance(raw, dict):
        return empty_doc()
    doc = empty_doc()
    doc.update(raw)
    if not isinstance(doc["generation"], int):
        doc["generation"] = 0
    if not isinstance(doc["holder"], dict):
        doc["holder"] = None
    if not isinstance(doc["queue"], list):
        doc["queue"] = []
    if not isinstance(doc["last_generation"], dict):
        doc["last_generation"] = {}
    return doc


def write_doc(path: Path, doc: Mapping[str, Any], *, replace_timeout: float | None = None) -> None:
    """`.tmp` then `os.replace`, under the caller's lock. A NEWER-version file is never written.
    ``replace_timeout`` (default REPLACE_TIMEOUT_S): how long to wait for a reader to let go;
    past it the PermissionError is raised."""
    version = doc.get("version", VERSION)
    if isinstance(version, int) and version > VERSION:
        raise LeaseError(
            f"{path} is lease format v{version}; this reader knows v{VERSION} and will not "
            "overwrite it (that would drop fields it does not understand)"
        )
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(dict(doc), indent=2), encoding="utf-8", newline="\n")
    # Windows: `status()` reads without the lock (by design), and an open handle makes os.replace
    # onto the file fail with ERROR_ACCESS_DENIED. A reader holds it for one read, so wait a moment
    # rather than LOSE the write -- seen in CI as a release that never happened. Bounded.
    deadline = time.monotonic() + (
        REPLACE_TIMEOUT_S if replace_timeout is None else replace_timeout
    )
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(LOCK_RETRY_S)


@dataclass(frozen=True)
class Requester:
    session: str
    pid: int
    label: str = ""
    via: str = "vam-mcp"
    kind: str = "agent"
    #: G-019: the Claude conversation it serves ("" when unknown). Never written to the lease
    #: holder; only a VaM launch record carries it.
    conversation: str = ""


@dataclass(frozen=True)
class AcquireResult:
    granted: bool
    generation: int
    holder: dict[str, Any] | None
    #: 1-based queue position when NOT granted.
    position: int | None = None
    #: Generations others held it since this session last did; None = it never held it.
    generations_since: int | None = None
    #: True when THIS call took a free lease (False when it only refreshed one already held), so
    #: a one-shot call that took it implicitly can hand it back when it ends. A lease the session
    #: held but let lapse (past its TTL) counts as free: it is taken again, so given back too.
    taken: bool = False
    #: True when THIS call put the session in the queue (False when it was there already), so a
    #: one-shot attach that queued can drop the entry it made, and only that one (D-096).
    queued: bool = False
    #: The `hold_id` of the hold THIS call took, or of the queue entry it made ("" otherwise): a
    #: one-shot attach gives back only that one, and only while it is still in the file (D-096,
    #: review round 1; :func:`release`'s ``only``).
    hold: str = ""

    @property
    def used_by_someone_else(self) -> bool:
        return bool(self.generations_since)

    def advice(self) -> str:
        if not self.granted:
            who = (self.holder or {}).get("label") or (self.holder or {}).get("session", "?")
            return f"VaM is leased to {who}; you are #{self.position} in the queue"
        if self.used_by_someone_else:
            return (
                "VaM was used by someone else since you last held it: reload your scene and "
                "re-verify before trusting anything"
            )
        return ""


def _queued_still_waiting(q: Mapping[str, Any], alive: PidAlive, now: datetime) -> bool:
    """Is this queue entry's process still the one that queued? (#312 review, I2)

    A queue entry has no heartbeat, and a pid Windows cannot open reads as ALIVE (`pid_alive`, so
    a holder is never dropped on a guess). A session that queued, lost its hub (no release) and
    exited could leave its pid to a SYSTEM or elevated process: a ghost at the head of the queue
    for good. So an entry records its process's creation time (`started`), and keeps its place
    only while that pid runs a process created at that time. Unreadable now counts as gone: the
    time WAS readable when it queued (it is the user's own claude), so a pid that cannot be opened
    now belongs to another process. An entry without a time (another writer's) is believed while
    its pid is alive, but one Windows cannot open only for :data:`TTL_S` after it queued (the
    holder's own window), then it lapses: never a wedge for good. Holders keep
    access-denied-as-alive; they heartbeat."""
    pid = q.get("pid")
    if type(pid) is not int or not alive(pid):
        return False
    recorded = q.get("started")
    if type(recorded) is int and recorded > 0:
        return bool(process_started(pid) == recorded)
    if process_started(pid) != UNKNOWN:
        return True
    since = parse_iso(q.get("since_utc"))
    return since is not None and (now - since).total_seconds() < TTL_S


def _live_queue(
    doc: Mapping[str, Any], alive: PidAlive, now: datetime | None = None
) -> list[dict[str, Any]]:
    at = utc_now() if now is None else now
    return [q for q in doc["queue"] if isinstance(q, dict) and _queued_still_waiting(q, alive, at)]


def acquire(
    path: Path, me: Requester, *, now: Clock = utc_now, alive: PidAlive = pid_alive
) -> AcquireResult:
    """SPEC "Acquire": refresh if held; take if free and first in line; otherwise queue."""
    with locked(path):
        doc = read_doc(path)
        t = now()
        holder = doc["holder"]
        if holder and holder.get("session") == me.session and holder_valid(holder, t, alive):
            holder["heartbeat_utc"] = iso(t)
            write_doc(path, doc)
            return AcquireResult(True, doc["generation"], holder, generations_since=0)

        doc["queue"] = queue = _live_queue(doc, alive, t)
        first_in_line = not queue or queue[0].get("session") == me.session
        if not holder_valid(holder, t, alive) and first_in_line:
            prev = doc["last_generation"].get(me.session)
            since: int | None
            if isinstance(prev, int) and prev == doc["generation"]:
                since = 0  # nobody has taken it since this session did
            else:
                doc["generation"] += 1
                since = doc["generation"] - 1 - prev if isinstance(prev, int) else None
            doc["last_generation"][me.session] = doc["generation"]
            doc["queue"] = [q for q in queue if q.get("session") != me.session]
            doc["holder"] = {
                "session": me.session,
                "pid": me.pid,
                "kind": me.kind,
                "label": me.label,
                "via": me.via,
                "acquired_utc": iso(t),
                "heartbeat_utc": iso(t),
                "hold_id": new_hold_id(),
            }
            write_doc(path, doc)
            return AcquireResult(
                True,
                doc["generation"],
                doc["holder"],
                generations_since=since,
                taken=True,
                hold=doc["holder"]["hold_id"],
            )

        queued = not any(q.get("session") == me.session for q in queue)
        if queued:
            entry: dict[str, Any] = {
                "session": me.session,
                "pid": me.pid,
                "label": me.label,
                "via": me.via,
                "since_utc": iso(t),
                "hold_id": new_hold_id(),
            }
            started = process_started(me.pid)
            if started is not None and started > 0:  # not UNKNOWN: a time is recorded or none
                entry["started"] = started
            queue.append(entry)
        position = 1 + [q.get("session") for q in queue].index(me.session)
        write_doc(path, doc)
        valid = holder if holder_valid(holder, t, alive) else None
        hold = str(queue[-1]["hold_id"]) if queued else ""
        return AcquireResult(
            False, doc["generation"], valid, position=position, queued=queued, hold=hold
        )


def shown(entry: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A holder or queue entry as a tool shows it: without `hold_id`, which only the gate's
    release reads (D-096, review round 1). A tool's result keeps the shape it had before."""
    if entry is None:
        return None
    return {k: v for k, v in entry.items() if k != "hold_id"}


def new_hold_id() -> str:
    """A fresh `hold_id`: names ONE acquisition (a hold or a queue entry), so a release can tell
    it from a later one of the same session, even one in the same second (D-096, review round
    1). Random, not secret: it grants nothing."""
    return secrets.token_hex(8)


def heartbeat(
    path: Path,
    session: str,
    *,
    now: Clock = utc_now,
    read_timeout: float | None = None,
    lock_timeout: float | None = None,
    replace_timeout: float | None = None,
) -> bool:
    """Refresh the holder's heartbeat -- only if `session` IS the holder (nothing written else).
    ``read_timeout`` / ``lock_timeout`` / ``replace_timeout``: shorter windows, for a best-effort
    caller (a READ call's touch)."""
    with locked(path, timeout=lock_timeout):
        doc = read_doc(path, timeout=read_timeout)
        holder = doc["holder"]
        if not holder or holder.get("session") != session:
            return False
        holder["heartbeat_utc"] = iso(now())
        write_doc(path, doc, replace_timeout=replace_timeout)
        return True


def release(
    path: Path,
    session: str,
    *,
    read_timeout: float | None = None,
    lock_timeout: float | None = None,
    replace_timeout: float | None = None,
    unless: Callable[[], bool] | None = None,
    only: str | None = None,
) -> bool:
    """Clear the holder if `session` holds it, and drop `session` from the queue either way.
    ``only``: a `hold_id` (`AcquireResult.hold`): clear the holder and drop a queue entry only
    when they ARE that one acquisition, checked under the lock with the write (D-096, review
    round 1: a one-shot call gives back what it took, never a hold its session took again since).
    ``read_timeout`` / ``lock_timeout`` / ``replace_timeout``: shorter windows, for a best-effort
    caller on an event loop (together they bound how long it can wait: the lock's holder may
    itself be waiting out a read, and a reader holding the file delays the replace).
    ``unless``: asked once the lock is held; True leaves the file alone (a late release whose
    session has come back meanwhile)."""
    with locked(path, timeout=lock_timeout):
        if unless is not None and unless():
            return False
        doc = read_doc(path, timeout=read_timeout)

        def ours(entry: Mapping[str, Any]) -> bool:
            if entry.get("session") != session:
                return False
            return only is None or entry.get("hold_id") == only

        held = bool(doc["holder"]) and ours(doc["holder"])
        if held:
            doc["holder"] = None
        queue = [q for q in doc["queue"] if not (isinstance(q, dict) and ours(q))]
        changed = held or len(queue) != len(doc["queue"])
        doc["queue"] = queue
        if changed:
            write_doc(path, doc, replace_timeout=replace_timeout)
        return held


def status(path: Path, *, now: Clock = utc_now, alive: PidAlive = pid_alive) -> dict[str, Any]:
    """Read-only view for `vam_health`: the VALID holder (if any), the live queue, the generation.

    No lock: every writer ends in `os.replace`, so a read always sees a whole file -- or, on
    Windows, meets the replace and is retried (G-045). RAISES `LeaseUnreadable` when the file stays
    unreadable: the caller says so, never "free".
    """
    doc = read_doc(path)
    holder = doc["holder"] if holder_valid(doc["holder"], now(), alive) else None
    view: dict[str, Any] = {
        "path": str(path),
        "generation": doc["generation"],
        "holder": shown(holder),
        "queue": [shown(q) for q in _live_queue(doc, alive, now())],
        "vam": doc.get("vam"),
    }
    lapsed = lapsed_human(doc, now)
    if lapsed is not None:
        view["human_lapsed"] = lapsed
    return view


def lapsed_human(doc: Mapping[str, Any], now: Clock = utc_now) -> dict[str, Any] | None:
    """Review I2: the user's hold ran out but the file still names them -- they may well still be at
    VaM. Reported (never silently FREE) until another holder replaces it. A hold with no readable
    expiry has run out too (D7); its `expires_utc` is reported as written, or None."""
    holder = doc.get("holder")
    if not isinstance(holder, Mapping) or holder.get("kind") != "human":
        return None
    if now() < _human_end(holder):
        return None
    ends = holder.get("expires_utc")
    shown = ends if isinstance(ends, str) else None
    return {"label": holder.get("label", ""), "expires_utc": shown}


def set_human(
    path: Path,
    on: bool,
    *,
    label: str = "",
    hours: float = HUMAN_DEFAULT_HOURS,
    now: Clock = utc_now,
) -> AcquireResult:
    """The user takes VaM for themselves (``on``) or gives it back (``off``).

    Set by a person: at a terminal (`vam-mcp lease human`) or by asking their agent
    (`vam_lease_human`, which every MCP client asks about and `vam_invoke` refuses; pre-launch
    spec section 3). It lapses after ``hours`` (default 4, at most 24), so a forgotten one cannot
    block every session for ever.

    ON preempts any holder, because the user at the controls outranks every agent, and bumps the
    generation so the displaced agent is told on its next acquire. OFF clears only a HUMAN holder.
    """
    if on and not (HUMAN_MIN_HOURS <= hours <= HUMAN_MAX_HOURS):
        raise ValueError(
            f"a human lease lasts at least a minute and at most {HUMAN_MAX_HOURS} hours, "
            f"not {hours!r} hours"
        )
    label = " ".join(CONTROL_CHARS.sub(" ", label).split())[:HUMAN_LABEL_MAX]
    with locked(path):
        doc = read_doc(path)
        if on:
            started = now()
            t = iso(started)
            doc["generation"] += 1
            doc["holder"] = {
                "session": "human",
                "pid": 0,
                "kind": "human",
                "label": label or "the user, driving VaM by hand",
                "via": "vam-mcp",
                "acquired_utc": t,
                "heartbeat_utc": t,
                "expires_utc": iso(started + timedelta(hours=hours)),
            }
            doc["last_generation"]["human"] = doc["generation"]
        elif doc["holder"] and doc["holder"].get("kind") == "human":
            doc["holder"] = None
        write_doc(path, doc)
        return AcquireResult(on, doc["generation"], doc["holder"])
