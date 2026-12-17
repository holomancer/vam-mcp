# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""What auto-update remembers (1.2 spec A3, A4; D-089), in `auto-update.json` in the hub's state
folder.

ONCE PER VERSION, NEVER A LOOP (A3): `last` is the version the last automatic pass acted on, when,
and its result (`applied`, `staged`, `held` or `failed`, with an `error` or a `reason`); a failure
sets `next_try_at`, and nothing retries before it, across hub restarts too, because it is here and
not in memory.

A ROLLBACK IS REMEMBERED (A4): `update_apply.rollback` adds the version it left to
`rolled_back_from`, and auto-update never applies a listed version (a newer release is fine). A
person or agent choosing that version on purpose takes it off the list: applying it
(`update_apply.apply` without ``by_auto``), or rolling back onto it (a rollback of a rollback).
At most :data:`MAX_ROLLED_BACK` are kept, the newest. A rollback whose record cannot be written
(tried `update_apply.RECORD_TRIES` times) keeps the versions it left in a PENDING NOTE beside the
file (:data:`PENDING_NAME`): the pass reads them as rolled back, and the next write that lands
folds them into the list and removes the note (PR A residual 1).

UNTRUSTED ON READ, like `update-check.json`: the file sits in a folder the user can write, so every
field is gated again (versions must pass `updater.parse_version`, times must be finite and not
negative, the reason comes from a fixed shape, the error holds no hidden character and is capped).
EACH SECTION ON ITS OWN (PR A final review, Important 1): a bad field costs that field, or `last`
when its version or time is unusable, and never the rolled-back list; a longer list is read as its
newest :data:`MAX_ROLLED_BACK`; a `result` this hub does not know (a newer hub's word) is kept and
counts as "already" for its version. What it cannot read (list entries that are not versions, keys
it does not know) is kept, bounded, and written back, so a rollback from a newer version never
loses that version's records. A document that is not a JSON object (bytes that are not UTF-8
included) reads as ``damaged``: what it listed is unknown, so the pass holds (`state_unreadable`)
and writes nothing over it until a person's change (:func:`with_rollbacks`) writes a clean record
(PR A residual 2). Whatever :func:`write_state` writes reads back whole (it cleans the one
free-text field, and refuses anything else that would not), so a failure's `next_try_at` is never
lost to its own error text (Review Focus 2).

WHO WRITES, AND UNDER WHICH LOCK: every change is a read, change, write, made under the update
lock (`update_apply._one_at_a_time`, the same file and the same in-process lock), so two never
interleave. Two ways in, and which to use:

* :func:`update_state` (and :func:`note_rollback` / :func:`forget_rollback` as they default):
  for a caller NOT holding the lock, such as the auto-update pass recording its result after
  `update_apply.apply` returned. It takes the lock itself, waiting up to ``wait``, and raises
  `update_apply.UpdateBusy` when it is still held then.
* :func:`update_state_held` (and ``held=True``): ONLY for a caller already inside the lock, such as
  `update_apply.apply` and `rollback`. The in-process lock is not re-entrant: taking it again
  there would wait and then fail busy.

The read in a change is strict: a file that is not there is the empty state; a damaged one is
replaced only by a person's change (the pass's record writes nothing over it); any other read
failure (a Windows sharing violation while another hub or `doctor` reads it) raises, and the file
is left as it was.
Read leniently there, a brief failure would wipe `last`, `next_try_at` and the rolled-back list.
:func:`read_state`, for readers that only look (health), reads any failure as "no record". The
PASS reads strictly too: an unreadable file means do nothing this pass and record nothing, never
"no record" and never "allowed".

THE PASS (1.2 spec A1-A5, A8, F5, F6; plan Task 4), :func:`run_auto_update`: a minute after the
hub starts, after each answer of the daily check and on each tick of the plugin applier, one
:func:`run_pass`. It never asks GitHub for a release: it acts on the one the daily check cached
(G-078's repo binding kept, and only a release bound to this hub's own release source,
:func:`other_source`), and only while that check's latest answer was not a failure. What it
does is :func:`decide`'s, a pure function of the settings (re-read live each pass, Task 3), this
file, the release, the install (:class:`World`) and the release's protocol:

* ``skip`` (nothing recorded): auto_update off, not the release bundle (A1: uvx, `.mcpb`, pip and
  source installs are updated by their own channel), a release from another source, nothing
  newer, a version a rollback left (in the file, or read earlier by this hub), a version already
  applied or staged (once per version), or a failure's day not yet over. The screen runs again
  inside the update lock, before any apply, so a rollback that lands meanwhile stands.
* ``held`` (recorded once, looked at again each pass, never a failure): the release names no
  protocol auto-update can trust (`unknown_protocol`: a person's apply still works); its wire
  protocol differs while VaM runs (`vam_running`); its attach protocol differs while an AI app is
  attached (`ai_app_attached`; the count is read again at the last moment before `current.json`
  flips, since the download and the try-out take a while); its wire protocol differs and no VaM
  lease file is known (`no_lease_file`).
* ``apply``: `update_apply.apply_held` of both halves under the update lock, taken without waiting
  (A8: busy means the next pass, nothing recorded). A different wire protocol is applied in ONE
  pass while VaM is closed: the update lock, then the real VaM lease (F5; the plugin applier's
  order), VaM checked again under it (and once more at the last moment before `current.json`
  flips), the hub switched, then the plugin, the result recorded, and the lease then the lock given
  back LAST. A plugin half that fails after the hub switched keeps the switch (the update-only
  link can repair that state) and is recorded `failed`. Another attach protocol also restarts the
  hub only once no AI app is attached (`shared_hub.RESTART_DETACHED`), since one attaching after
  the flip could not follow the new daemon. A hold seen at the last moment returns ``held``, as
  recorded.
* ``failed``: the update package failed its digest check; nothing was applied.

"Never a loop" does not rest on this file alone: the hub also remembers what it last recorded
(:class:`Memory`), so a write that fails cannot turn a failure's day into a retry every minute.
The protocol is read from the verified update package before anything is unpacked, once per
release (remembered for the hub's lifetime; a held release is not downloaded every minute), and
the apply that follows reuses those bytes rather than downloading them again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from vam_mcp import lease, plugin_update, update_apply, update_check, updater
from vam_mcp.bundle import Bundle
from vam_mcp.operator_config import UpdateSettings, live_update_settings
from vam_mcp.procs import pid_alive
from vam_mcp.untrusted_text import hidden, strip_hidden
from vam_mcp.updater import Fetch, Release, Response, UpdateError, is_newer, plain_version
from vam_mcp.vam_process import ProcessOps

logger = logging.getLogger(__name__)

STATE_NAME = "auto-update.json"
RESULTS = ("applied", "staged", "held", "failed")
#: The most rolled-back versions kept, the newest. A longer list in the file (a newer hub's) is
#: read as its newest :data:`MAX_ROLLED_BACK` entries, never refused whole.
MAX_ROLLED_BACK = 32
#: What a writer keeps of what it could not read, so a newer hub's data survives a rewrite: an
#: entry of the rolled-back list at most this long in JSON, ...
MAX_OTHER_ENTRY_CHARS = 256
#: ... and at most this many top-level keys it does not know, each at most this long in JSON.
MAX_EXTRA_KEYS = 16
MAX_EXTRA_CHARS = 4096
#: ... each named in at most this many characters.
MAX_EXTRA_KEY_CHARS = 64
#: Beside the state file: the versions a rollback left when its record could not be written
#: (`update_apply._rollback_record`), until the next write that lands folds them into the list.
PENDING_NAME = "auto-update.pending-rollback.json"
#: The most rolled-back versions the hub remembers for its lifetime (:attr:`Memory.rolled_back`);
#: the oldest go first.
MAX_REMEMBERED_ROLLBACKS = 256
#: The keys this hub reads; any other top-level key is kept as it was (:attr:`AutoState.extra`).
KNOWN_KEYS = ("last", "next_try_at", "rolled_back_from")
#: The most an `error` may hold. The longest the update path writes today (an `ApplyError` naming
#: a folder under a deep VaM path) is a few hundred characters.
MAX_ERROR_CHARS = 1024
#: A `reason` is a word of the hub's (`unknown_protocol`, `vam_running`, `ai_app_attached`), never
#: prose: lower case, digits and underscores, at most 40 characters.
_REASON = re.compile(r"[a-z][a-z0-9_]{0,39}", re.ASCII)
#: A `result` this hub does not know: a word of a newer hub's (the reason's shape) is kept as it
#: is; anything else reads as this. Both count as "already" for their version (:func:`screen`).
UNKNOWN_RESULT = "unknown"


@dataclass(frozen=True)
class Last:
    """The last automatic pass that acted on a release: its version, when (epoch seconds), its
    result (one of :data:`RESULTS`; read from a file, a newer hub's word or
    :data:`UNKNOWN_RESULT`), and an `error` (failed) or a `reason` (held)."""

    version: str
    at: float
    result: str
    error: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class AutoState:
    """What auto-update remembers. The default is "no record". ``rolled_back_other`` and
    ``extra`` are what this hub could not read and keeps for the writer that could: list entries
    that are not versions, and top-level keys it does not know (bounded). ``damaged``: the name
    of the file (:data:`STATE_NAME` or :data:`PENDING_NAME`) that is there and is not a JSON
    object, so whatever it listed is unknown: auto holds, and only a person's change
    (:func:`with_rollbacks`) writes over it. Empty: neither is."""

    last: Last | None = None
    next_try_at: float | None = None
    rolled_back_from: tuple[str, ...] = ()
    rolled_back_other: tuple[Any, ...] = ()
    extra: tuple[tuple[str, Any], ...] = ()
    damaged: str = ""


def state_path(env: Mapping[str, str] | None = None) -> Path:
    from vam_mcp.shared_hub import state_dir

    return state_dir(env) / STATE_NAME


class _Bad(Exception):
    """A field that does not pass its gate."""


def _time(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Bad
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise _Bad
    return number


def _version(value: object) -> str:
    plain = plain_version(value) if isinstance(value, str) else None
    if plain is None:
        raise _Bad
    return plain


def _error(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_ERROR_CHARS or hidden(value):
        raise _Bad
    return value


def _reason(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _REASON.fullmatch(value) is None:
        raise _Bad
    return value


def _last(value: object) -> Last | None:
    """`last`, or None when its version or time is unusable. A bad `error` or `reason` costs only
    itself; a result this hub does not know is kept as a word or read as :data:`UNKNOWN_RESULT`."""
    if not isinstance(value, dict):
        return None
    try:
        version, at = _version(value.get("version")), _time(value.get("at"))
    except _Bad:
        return None
    result = value.get("result")
    if not isinstance(result, str) or _REASON.fullmatch(result) is None:
        result = UNKNOWN_RESULT
    return Last(
        version=version,
        at=at,
        result=result,
        error=_or_none(_error, value.get("error")),
        reason=_or_none(_reason, value.get("reason")),
    )


def _or_none(gate: Callable[[object], str | None], value: object) -> str | None:
    try:
        return gate(value)
    except _Bad:
        return None


def _small(value: object, limit: int) -> bool:
    """Does ``value`` write back as JSON of at most ``limit`` characters (no NaN, no deep nest)?"""
    try:
        return len(json.dumps(value, allow_nan=False)) <= limit
    except (ValueError, TypeError, RecursionError):
        return False


def _rolled_back(value: object) -> tuple[tuple[str, ...], tuple[Any, ...]]:
    """(the versions, the entries that are not versions), from the newest :data:`MAX_ROLLED_BACK`
    entries of a list; nothing from anything else."""
    if not isinstance(value, list):
        return (), ()
    versions: list[str] = []
    other: list[Any] = []
    for item in value[-MAX_ROLLED_BACK:]:
        try:
            version = _version(item)
        except _Bad:
            if _small(item, MAX_OTHER_ENTRY_CHARS):
                other.append(item)
            continue
        if version not in versions:
            versions.append(version)
    return tuple(versions), tuple(other)


def _extra(doc: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
    kept = [
        (key, value)
        for key, value in doc.items()
        if key not in KNOWN_KEYS
        and len(key) <= MAX_EXTRA_KEY_CHARS
        and _small(value, MAX_EXTRA_CHARS)
    ]
    return tuple(kept[:MAX_EXTRA_KEYS])


def _gate(doc: object) -> AutoState:
    """Each section on its own (PR A final review, Important 1): one bad field never costs the
    rolled-back list. Only a document that is not an object reads as the empty state."""
    if not isinstance(doc, dict):
        raise _Bad
    versions, other = _rolled_back(doc.get("rolled_back_from"))
    return AutoState(
        last=_last(doc.get("last")),
        next_try_at=_or_time(doc.get("next_try_at")),
        rolled_back_from=versions,
        rolled_back_other=other,
        extra=_extra(doc),
    )


def _or_time(value: object) -> float | None:
    try:
        return _time(value)
    except _Bad:
        return None


def read_state(path: Path) -> AutoState:
    """The remembered state, with the pending note's versions; a missing or unreadable file is
    :class:`AutoState()`, one that is not a JSON object ``damaged``. For readers that only look;
    a change reads with :func:`update_state_held`, the pass with :func:`_read_strict`."""
    return _with_pending(_read_file(path, strict=False), *_read_pending(path, strict=False))


def _read_strict(path: Path) -> AutoState:
    """What the pass decides on: the file and the pending note, a missing one being empty; any
    other read failure raises (the module docstring says why)."""
    return _with_pending(_read_file(path, strict=True), *_read_pending(path, strict=True))


def _read_file(path: Path, *, strict: bool) -> AutoState:
    # UnicodeDecodeError is a ValueError, not an OSError: bytes that are not UTF-8 are a damaged
    # file, not one that could not be opened (PR A residual 2: it raised past both readers).
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return AutoState()
    except UnicodeDecodeError:
        return AutoState(damaged=path.name)
    except OSError:
        if strict:
            raise
        return AutoState()
    return _parse(text, path.name)


def _parse(text: str, name: str) -> AutoState:
    # RecursionError: json.loads raises it, not ValueError, for nesting past its limit ("[" * 1e5).
    try:
        return _gate(json.loads(text))
    except (ValueError, RecursionError, _Bad):
        return AutoState(damaged=name)


def pending_path(path: Path) -> Path:
    """The pending note beside the state file ``path`` (:data:`PENDING_NAME`)."""
    return path.with_name(PENDING_NAME)


def _read_pending(path: Path, *, strict: bool) -> tuple[tuple[str, ...], str]:
    """(the versions the pending note beside ``path`` lists, its name when it is damaged).
    Missing: nothing. Not readable now: raises when ``strict``, else nothing."""
    note = _read_file(pending_path(path), strict=strict)
    return note.rolled_back_from, note.damaged


def _with_pending(state: AutoState, pending: tuple[str, ...], damaged: str) -> AutoState:
    """``state`` with the pending versions it does not list yet, as the newest; a damaged note
    makes the state damaged (what it listed is unknown), named by the state file first."""
    missing = tuple(v for v in pending if v not in state.rolled_back_from)
    if missing:
        listed = (state.rolled_back_from + missing)[-MAX_ROLLED_BACK:]
        state = replace(state, rolled_back_from=listed)
    return replace(state, damaged=state.damaged or damaged) if damaged else state


def note_pending(path: Path, versions: tuple[str, ...]) -> bool:
    """Keep ``versions`` as rolled back in the pending note beside ``path``, when the state file
    itself could not be written (`update_apply._rollback_record`, under the update lock). The
    note is read first, so the versions an earlier failure kept stay; a note that cannot be read
    now is never written over. False when the versions could not be kept (logged)."""
    plain = tuple(v for v in (plain_version(n) for n in versions) if v is not None)
    try:
        kept, _damaged = _read_pending(path, strict=True)
        listed = _with_pending(AutoState(rolled_back_from=kept), plain, "").rolled_back_from
        _write_doc(pending_path(path), {"rolled_back_from": list(listed)})
    except Exception as exc:  # noqa: BLE001 - the caller says the version may come back
        logger.warning(
            "auto-update: the pending note of rolled-back versions could not be written (%s)",
            type(exc).__name__,
        )
        return False
    return True


def _drop_pending(path: Path) -> None:
    """The pending note, once its versions are in the state file. A note that cannot be removed
    now stays: its versions are listed already, so folding it again changes nothing."""
    try:
        pending_path(path).unlink(missing_ok=True)
    except OSError:
        logger.debug("auto-update: the pending note could not be removed yet", exc_info=True)


def _doc(state: AutoState) -> dict[str, Any]:
    doc: dict[str, Any] = {}
    if state.last is not None:
        last: dict[str, Any] = {
            "version": state.last.version,
            "at": state.last.at,
            "result": state.last.result,
        }
        if state.last.error is not None:
            last["error"] = strip_hidden(state.last.error)[:MAX_ERROR_CHARS]
        if state.last.reason is not None:
            last["reason"] = state.last.reason
        doc["last"] = last
    if state.next_try_at is not None:
        doc["next_try_at"] = state.next_try_at
    # What this hub could not read is written back first (the oldest end), within the newest
    # MAX_ROLLED_BACK the next reader keeps, so a newer hub's entries outlive this hub's rewrite.
    room = MAX_ROLLED_BACK - len(state.rolled_back_from)
    other = list(state.rolled_back_other)[len(state.rolled_back_other) - room :] if room > 0 else []
    doc["rolled_back_from"] = other + list(state.rolled_back_from)
    for key, value in state.extra:
        if key not in KNOWN_KEYS:
            doc[key] = value
    return doc


def write_state(path: Path, state: AutoState) -> None:
    """Atomically (`update_check.write_json`). The `error` is cleaned of hidden characters and
    capped on the way in; anything else that would not read back as written raises ValueError,
    and the file is left as it was."""
    doc = _doc(state)
    cleaned = replace(state, damaged="")
    if state.last is not None:
        cleaned = replace(cleaned, last=replace(state.last, error=doc["last"].get("error")))
    kept = len(doc["rolled_back_from"]) - len(state.rolled_back_from)
    cleaned = replace(cleaned, rolled_back_other=tuple(doc["rolled_back_from"][:kept]))
    try:
        same = _gate(doc) == cleaned
    except _Bad:
        same = False
    if not same:
        raise ValueError("this auto-update state would not read back as written; nothing written")
    _write_doc(path, doc)


def _write_doc(path: Path, doc: dict[str, Any]) -> None:
    update_check.write_json(path, doc)


Change = Callable[[AutoState], AutoState]


def update_state(path: Path, fn: Change, *, wait: float | None = None) -> AutoState:
    """Read, ``fn``, write, under the update lock, which this takes (waiting up to ``wait``,
    default `update_apply.BUSY_WAIT_S`; `update_apply.UpdateBusy` after). For a caller NOT
    holding it. ``path`` is :func:`state_path`: the lock file is beside it, in the state folder.
    Returns the state written (or read, when ``fn`` changed nothing and nothing was written)."""
    limit = update_apply.BUSY_WAIT_S if wait is None else wait
    with update_apply.holding_lock(path.parent / update_apply.LOCK_NAME, wait=limit):
        return update_state_held(path, fn)


def update_state_held(path: Path, fn: Change) -> AutoState:
    """:func:`update_state` for a caller ALREADY holding the update lock (`update_apply.apply`
    and `rollback`). Never call it outside the lock.

    The pending note's versions are folded in, and the note removed once the write lands (PR A
    residual 1). A damaged state is written over only by a change that clears ``damaged`` (a
    person's, :func:`with_rollbacks`); any other (the pass's record) writes nothing, so what the
    file listed is never lost to auto (PR A residual 2)."""
    state = _read_file(path, strict=True)
    pending, damaged = _read_pending(path, strict=True)
    new = fn(_with_pending(state, pending, damaged))
    if new.damaged:
        return new
    if new != state:
        write_state(path, new)
    if pending or damaged:
        _drop_pending(path)
    return new


def with_rollbacks(
    state: AutoState, *, note: tuple[str, ...] = (), forget: tuple[str, ...] = ()
) -> AutoState:
    """``state`` with ``forget`` taken off the rolled-back list, then ``note`` added to it (so a
    version in both stays listed: the conservative answer). A noted version is listed once, as the
    newest; the oldest go past :data:`MAX_ROLLED_BACK`. What is not a version is ignored. A
    person's change: it clears ``damaged``, so it replaces a record auto could not read."""
    gone = {v for v in (plain_version(f) for f in forget) if v is not None}
    kept = [v for v in state.rolled_back_from if v not in gone]
    for version in (v for v in (plain_version(n) for n in note) if v is not None):
        kept = [v for v in kept if v != version] + [version]
    return replace(state, rolled_back_from=tuple(kept[-MAX_ROLLED_BACK:]), damaged="")


def note_rollback(
    path: Path, from_version: str, *, held: bool = False, wait: float | None = None
) -> None:
    """A rollback left ``from_version``: auto-update never applies it again. ``held``: the caller
    holds the update lock (module docstring)."""
    _change(path, lambda s: with_rollbacks(s, note=(from_version,)), held=held, wait=wait)


def forget_rollback(
    path: Path, version: str, *, held: bool = False, wait: float | None = None
) -> None:
    """A person or agent chose ``version`` on purpose: auto-update may apply it again. Nothing is
    written when it was not listed. ``held`` as for :func:`note_rollback`."""
    _change(path, lambda s: with_rollbacks(s, forget=(version,)), held=held, wait=wait)


def note_plugin_installed(path: Path, version: str, *, now: float) -> bool:
    """G7 of the 1.2.0 live run (D-097): the plugin applier installed the staged plugin
    ``version``, so a record that says auto-update STAGED that version now says APPLIED, dated
    ``now``: the same once-per-version meaning (:func:`screen` reads both as "already"). A record
    of another version, or of another result, is never rewritten, and nothing is written when
    there is nothing to change. ONLY for a caller holding the update lock (the applier's passes
    and the launch hook do); the write is :func:`update_state_held`'s, so a damaged record is
    never written over. True when the record was changed."""
    wanted = plain_version(version)

    def is_staged(state: AutoState) -> bool:
        last = state.last
        return last is not None and last.version == wanted and last.result == "staged"

    if wanted is None or not is_staged(read_state(path)):  # a look first: most installs have none
        return False

    changed: list[bool] = []

    def change(state: AutoState) -> AutoState:
        if not is_staged(state) or state.last is None:
            return state  # read again under the lock: another writer changed it meanwhile
        changed.append(True)
        return replace(state, last=replace(state.last, result="applied", at=now))

    update_state_held(path, change)
    return bool(changed)


def _change(path: Path, fn: Change, *, held: bool, wait: float | None) -> None:
    if held:
        update_state_held(path, fn)
    else:
        update_state(path, fn, wait=wait)


# -- the pass (1.2 spec A1-A5, A8, F5, F6) -------------------------------------------------------

#: Why a pass did nothing. Nothing is recorded for these.
SKIP_REASONS = (
    "off",
    "not_bundle",
    "nothing_newer",
    "rolled_back",
    "already",
    "too_soon",
    "other_source",
)
#: Why a pass waits on a release it would otherwise apply. Recorded as `held` with the reason, and
#: looked at again on every pass without counting as a try.
HELD_REASONS = (
    "unknown_protocol",
    "vam_running",
    "ai_app_attached",
    "no_lease_file",
    "state_unreadable",
)


@dataclass(frozen=True)
class World:
    """The install as a pass finds it: its kind (`update_check.install_kind`), the hub version
    `current.json` names, the installed plugin's (None: none or unreadable), whether a VaM.exe
    runs (an unreadable process table says it does), how many AI sessions are attached, and the
    wire and attach protocols THIS running hub speaks."""

    kind: str
    hub: str
    plugin: str | None
    vam_running: bool
    ai_sessions: int
    running_wire: str
    running_attach: int


@dataclass(frozen=True)
class Decision:
    """What :func:`decide` concluded: ``action`` "skip" or "held" with a ``reason``, or "apply"
    with the ``parts`` and whether it must run under the VaM lease with VaM closed (``lease``:
    the release speaks another wire protocol). :func:`run_pass` also returns "failed" with a
    ``reason`` when it could not even start: the update package failed its digest check
    ("unverified_package"), so nothing was applied."""

    action: str
    reason: str = ""
    parts: str = ""
    lease: bool = False


def skip(reason: str) -> Decision:
    return Decision(action="skip", reason=reason)


def held(reason: str) -> Decision:
    return Decision(action="held", reason=reason)


def apply(parts: str, *, lease: bool = False) -> Decision:
    return Decision(action="apply", parts=parts, lease=lease)


def failed(reason: str) -> Decision:
    """The pass set out to apply and could not even start: nothing was applied (recorded
    `failed`, so the day's wait applies)."""
    return Decision(action="failed", reason=reason)


def screen(
    settings: UpdateSettings, state: AutoState, release: Release, world: World, now: float
) -> Decision | None:
    """The part of :func:`decide` that needs no protocol, so a pass downloads nothing when one of
    these answers. None: the release's protocol decides."""
    if not settings.auto:
        return skip("off")
    if world.kind != "bundle":
        return skip("not_bundle")
    if other_source(release) is not None:
        return skip("other_source")
    latest = plain_version(release.version)
    if latest is None:
        return skip("nothing_newer")
    hub_behind = is_newer(world.hub, latest) is True
    plugin_behind = world.plugin is not None and is_newer(world.plugin, latest) is True
    if not (hub_behind or plugin_behind):
        return skip("nothing_newer")
    if latest in state.rolled_back_from:
        return skip("rolled_back")
    # What a damaged file listed is unknown: it may be this version. Held until a person's change
    # writes a clean record (PR A residual 2).
    if state.damaged:
        return held("state_unreadable")
    last = state.last
    # Applied, staged, or a result this hub does not know (a newer hub's word, or a damaged one):
    # all "already" for that version, the conservative reading (PR A final review, Important 1).
    if last is not None and last.version == latest and last.result not in ("held", "failed"):
        return skip("already")
    # Nothing is tried before a failure's day is over, a newer release included (at most a day's
    # wait).
    if waiting(state.next_try_at, now):
        return skip("too_soon")
    return None


def other_source(release: Release) -> str | None:
    """The repository a cached release's files are bound to, when it is not the one this hub's
    daily check asks now (`updater.RELEASE_SOURCE`, read now); None when they all are. Auto acts
    only on its own source: a tampered `update-check.json` must not steer it to another repo (PR
    A final review, minor 1). A person's apply is not held to this. One rule for the pass and
    health."""
    wanted = updater.RELEASE_SOURCE
    for asset in release.assets.values():
        if asset.repo != wanted:
            return asset.repo
    return None


def waiting(wait: float | None, now: float) -> bool:
    """Does a failure's ``next_try_at`` still hold the pass back at ``now``? One rule, shared by
    :func:`screen` and health (:func:`health_view`). A wait further ahead than a day was written
    by a clock that has since moved back: it is not kept, or it could last years (the daily
    check's own rule, `update_check.due`)."""
    return wait is not None and now < wait <= now + update_check.DAY_S + update_check.CLOCK_SLACK_S


def decide(
    settings: UpdateSettings,
    state: AutoState,
    release: Release,
    world: World,
    now: float,
    protocol: update_apply.ReleaseProtocol | None,
) -> Decision:
    """What one automatic pass does about ``release`` (the module docstring). Pure."""
    early = screen(settings, state, release, world, now)
    if early is not None:
        return early
    if protocol is None:
        return held("unknown_protocol")
    wire_changes = protocol.wire != world.running_wire
    if wire_changes and world.vam_running:
        return held("vam_running")
    if protocol.attach != world.running_attach and world.ai_sessions > 0:
        return held("ai_app_attached")
    return apply("both", lease=wire_changes)


def world_of(install: update_apply.Install, *, ai_sessions: int) -> World:
    """The :class:`World` of ``install``, read now (files and the process table)."""
    from vam_mcp.auth import WIRE_PROTOCOL
    from vam_mcp.shared_hub import ATTACH_PROTOCOL

    ops = install.ops if install.ops is not None else plugin_update._real_ops()
    return World(
        kind="bundle" if install.bundle is not None else update_check.install_kind(),
        hub=update_apply._hub_version(install),
        plugin=update_check.installed_plugin(install.vam_root),
        vam_running=plugin_update._vam_running(ops),
        ai_sessions=ai_sessions,
        running_wire=WIRE_PROTOCOL,
        running_attach=ATTACH_PROTOCOL,
    )


#: (version, the package's declared digest) -> the protocol it names (None: none to trust).
Protocols = dict[tuple[str, str | None], update_apply.ReleaseProtocol | None]


@dataclass
class Memory:
    """What the pass remembers for the hub's lifetime (:func:`run_auto_update` keeps one).

    ``protocols``: each release's protocol, read once. ``last`` / ``next_try_at``: what the pass
    last recorded, kept here too, so "never a loop" does not rest on `auto-update.json` alone (the
    review of Task 4, Important 2; the plugin applier's `_Backoff` is the precedent). ``said``:
    the waits already logged, so each is logged once. ``write_failed``: this hub's last write of
    `auto-update.json` failed (cleared by one that lands); the memory then wins over the file.
    ``rolled_back``: every version this hub has read as rolled back, kept for its lifetime and
    screened with the file's list, so a file lost or damaged later cannot free one (PR A final
    review, Important 1); the newest :data:`MAX_REMEMBERED_ROLLBACKS`, in the order last read.
    ``current``: the release the pass last acted on, for the runner's log."""

    protocols: Protocols = field(default_factory=dict)
    last: Last | None = None
    next_try_at: float | None = None
    said: set[tuple[str, str]] = field(default_factory=set)
    write_failed: bool = False
    current: str = ""
    rolled_back: dict[str, None] = field(default_factory=dict)


#: The install a pass acts on, as it is now -> its :class:`World`.
WorldNow = Callable[[update_apply.Install], World]


class _VamStarted(update_apply.ApplyError):
    """VaM started after the lease was taken and before the hub would switch (Review Focus 3)."""


class _AiAttached(update_apply.ApplyError):
    """An AI app attached after the decision and before a switch to another attach protocol (the
    review of Task 4, Important 1)."""


class _Remembering:
    """``fetch``, keeping the update package's answer it gave for the protocol read, so the apply
    that follows in the same pass gets the same bytes instead of a second download. They are
    checked against the release's size and sha256 again there (`updater.download_verified`)."""

    def __init__(self, fetch: Fetch, keep: str | None) -> None:
        self._fetch = fetch
        self._keep = keep
        self._kept: Response | None = None

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> Response:
        if url == self._keep and self._kept is not None:
            return self._kept
        response = self._fetch(url, headers, timeout)
        if url == self._keep and response.status == 200:
            self._kept = response
        return response


def _package_url(release: Release) -> str | None:
    asset = release.assets.get(update_apply.APP_ASSET.format(version=release.version))
    return asset.url if asset is not None else None


def _protocol(
    release: Release, fetch: Fetch, protocols: Protocols
) -> update_apply.ReleaseProtocol | None:
    """The release's protocol, from its verified package (`update_apply._protocol_only`: None when
    the release has no package with a digest, or the package names none it can trust). Raises
    `update_apply.ApplyError` when the package fails its size or digest check."""
    asset = release.assets.get(update_apply.APP_ASSET.format(version=release.version))
    key = (release.version, asset.digest if asset is not None else None)
    if key in protocols:
        return protocols[key]
    found = update_apply._protocol_only(release, fetch)
    protocols.clear()  # only the latest release's is ever needed again
    protocols[key] = found
    return found


#: (result, its error or reason), or None: nothing happened and nothing is recorded.
Outcome = tuple[str, str | None] | None


class Recorder(Protocol):
    def __call__(self, outcome: Outcome, *, lock_held: bool = False) -> None: ...


def _apply_once(install: update_apply.Install, release: Release) -> Outcome:
    """`update_apply.apply_held` of both halves, by auto (a rollback's record is kept). The caller
    holds the update lock: the pass takes it, and screens again inside it, before any apply (PR A
    final review, Important 1b).

    A switch of the hub here asks the shared hub to restart once idle (`install.restart`), also
    while AI apps are attached: that is intended (spec A5), because their proxies hold their calls
    across the restart and attach again to the new daemon (D-046). It is safe only while the new
    version speaks the SAME attach protocol; another one is held while any AI app is attached, and
    the count is read again at the last moment before the switch (:func:`_last_moment`)."""
    try:
        out = update_apply.apply_held(
            install, release.version, "both", release=release, by_auto=True
        )
    except _VamStarted:
        return ("held", "vam_running")
    except _AiAttached:
        return ("held", "ai_app_attached")
    except UpdateError as exc:
        return ("failed", str(exc))  # fixed hub words (update_apply's rule)
    except Exception as exc:  # noqa: BLE001 - recorded as a failure, never lost, never a loop
        logger.warning("auto-update: the update failed", exc_info=True)
        return ("failed", f"the update failed ({type(exc).__name__})")
    plugin = out.get("plugin") or {}
    if plugin.get("state") == "failed":
        # The hub switch (if any) is kept: the update-only link can repair that state (F5).
        return ("failed", str(plugin.get("reason") or "the plugin was not updated"))
    if out["staged"]:
        return ("staged", None)
    return ("applied", None)


def _last_moment(
    try_out: update_apply.TryOut,
    *,
    ops: ProcessOps | None,
    sessions_now: Callable[[], int] | None,
) -> update_apply.TryOut:
    """``try_out``, then, at the last moment before `current.json` flips, what the decision rested
    on is read again, since a download and a try-out can take a while:

    * ``ops`` (another wire protocol): a VaM started since the check under the lease stops it;
    * ``sessions_now`` (another attach protocol): an AI app attached since the decision stops it,
      or the restart into the new daemon would cut it off (the review of Task 4, Important 1).

    Stopped, the version just unpacked is removed again (`update_apply.install_hub`) and nothing
    is switched."""

    def guarded(bundle: Bundle, version: str) -> None:
        try_out(bundle, version)
        if ops is not None and plugin_update._vam_running(ops):
            raise _VamStarted(
                f"VaM started while VaM MCP {version} was being prepared; nothing was switched"
            )
        if sessions_now is not None and sessions_now() > 0:
            raise _AiAttached(
                f"an AI app attached while VaM MCP {version} was being prepared; nothing was "
                "switched"
            )

    return guarded


def _say_once(memory: Memory, version: str, condition: str, message: str) -> None:
    """``message`` (``%s``: the version) at info once per (version, condition), then debug."""
    key = (version, condition)
    if key in memory.said:
        logger.debug(message, version)
        return
    memory.said.add(key)
    logger.info(message, version)


#: G9 of the 1.2.0 live run (D-099): the skips a person can act on, each logged at INFO once per
#: (version, reason) for the hub's lifetime (:func:`_say_once`). Never "off" or "nothing_newer"
#: (nothing to say), nor "not_bundle" or "too_soon" (health's `auto_update` block says those).
#: Hub words only: the other source's name, read from a file, stays out of the log.
SKIP_SAID = {
    "rolled_back": "auto-update: %s is a version you rolled back from, so it is left for you to "
    "install",
    # Review round 1: `screen` says "already" for applied, staged, AND a result word this hub
    # does not know (a newer hub's, or a damaged one), so the line names none of them. G14 of the
    # 1.2.0 live run: "it is not installed again" read as done or refused while a staged plugin
    # still waited for VaM to close, so the line says what this pass does, and what still comes,
    # as a condition rather than a claim (review round 1 of that fix, M6: short, and true for
    # applied, staged and unknown results alike).
    "already": "auto-update: %s already has a result in its record; this pass starts no new "
    "install (a staged plugin still goes in once VaM is closed)",
    "other_source": "auto-update: %s comes from another source than the releases this hub "
    "checks, so it is left for you to install",
}


def _said_skip(memory: Memory, version: str, decision: Decision) -> Decision:
    """``decision`` (a :func:`screen` answer), its :data:`SKIP_SAID` line logged once first."""
    message = SKIP_SAID.get(decision.reason) if decision.action == "skip" else None
    if message is not None:
        _say_once(memory, version, f"skip:{decision.reason}", message)
    return decision


def _apply_under_lease(
    install: update_apply.Install,
    release: Release,
    record: Recorder,
    *,
    sessions_now: Callable[[], int] | None,
    memory: Memory,
) -> Outcome:
    """F5: both halves in one pass, VaM closed. The caller holds the update lock (taken first, in
    the plugin applier's order: the review of Task 4, minor 2); this takes the real VaM lease
    (taken and checked as the applier does, `plugin_update._vam_closed_under_lease`). The pass and
    the applier share one lease identity, so taking the lease first let an applier pass see it
    "granted" and swap a staged DLL under ours. Then the hub, then the plugin, the result
    recorded, and both given back in reverse: the lease, then the lock. Another session using
    VaM: nothing, the next pass tries again. No lease file known: held `no_lease_file`, recorded
    once per version so health and doctor show why it waits (PR A final review, minor 2)."""
    if install.lease_file is None:
        _say_once(
            memory,
            release.version,
            "no_lease_file",
            "auto-update: no VaM lease file is known, so %s waits",
        )
        outcome: Outcome = ("held", "no_lease_file")
        record(outcome, lock_held=True)
        return outcome
    ops = install.ops if install.ops is not None else plugin_update._real_ops()
    alive = install.alive if install.alive is not None else pid_alive
    with plugin_update._vam_closed_under_lease(
        install.lease_file, install.requester, ops, lease.utc_now, alive
    ) as blocked:
        if blocked is not None:
            outcome = ("held", "vam_running") if blocked.vam_running else None
        else:
            last = _last_moment(install.try_out, ops=ops, sessions_now=sessions_now)
            guarded = replace(install, ops=ops, alive=alive, try_out=last)
            outcome = _apply_once(guarded, release)
        record(outcome, lock_held=True)
    return outcome


def _change_for(version: str, now: float, result: str, detail: str | None) -> Change:
    def change(state: AutoState) -> AutoState:
        if result == "held":
            last = state.last
            if last is not None and (last.version, last.result, last.reason) == (
                version,
                "held",
                detail,
            ):
                return state  # the same hold: not written again every pass
            return replace(state, last=Last(version, now, "held", reason=detail))
        if result == "failed":
            return replace(
                state,
                last=Last(version, now, "failed", error=detail),
                next_try_at=now + update_check.DAY_S,
            )
        return replace(state, last=Last(version, now, result), next_try_at=None)

    return change


def _with_memory(state: AutoState, memory: Memory, now: float) -> AutoState:
    """``state`` (read from the file) with what this hub last recorded when the file does not have
    it: the write failed, or the file was taken away or damaged (the review of Task 4, Important
    2). The file wins when its record is at least as new (another hub's, or this hub's own write
    that landed), unless this hub's last write failed, or the record is dated ahead of ``now`` by
    more than the clock slack (a clock that moved back, or a tampered file): either would let a
    failing release be retried every pass (the re-review of Task 4). The rolled-back list is the
    file's, with every version this hub read as rolled back before (``memory.rolled_back``)."""
    for version in state.rolled_back_from:  # read again: the newest again
        memory.rolled_back.pop(version, None)
        memory.rolled_back[version] = None
    while len(memory.rolled_back) > MAX_REMEMBERED_ROLLBACKS:
        del memory.rolled_back[next(iter(memory.rolled_back))]
    missing = tuple(sorted(set(memory.rolled_back).difference(state.rolled_back_from)))
    state = replace(state, rolled_back_from=state.rolled_back_from + missing)
    last = memory.last
    if last is None:
        return state
    file_last = state.last
    if (
        not memory.write_failed
        and file_last is not None
        and last.at <= file_last.at <= now + update_check.CLOCK_SLACK_S
    ):
        return state
    return replace(state, last=last, next_try_at=memory.next_try_at)


def _recorder(path: Path, version: str, now: float, memory: Memory) -> Recorder:
    def record(outcome: Outcome, *, lock_held: bool = False) -> None:
        if outcome is None:
            return
        result, detail = outcome
        if result == "held":
            logger.debug("auto-update: %s is held (%s)", version, detail)
        else:
            logger.info("auto-update: %s %s%s", version, result, f": {detail}" if detail else "")
        change = _change_for(version, now, result, detail)
        try:
            if lock_held:
                written = update_state_held(path, change)
            else:
                # After `update_apply.apply` let go of the update lock, which is not re-entrant.
                # The record (only the record) waits for it, so another updater taking it for a
                # moment does not lose what this pass did (the review of Task 4, minor 1).
                written = update_state(path, change, wait=update_apply.BUSY_WAIT_S)
        except Exception as exc:  # noqa: BLE001 - logged; the memory below still keeps it
            logger.warning(
                "auto-update: what it did with %s could not be recorded (%s); this hub "
                "remembers it until it stops",
                version,
                type(exc).__name__,
            )
            written = change(AutoState(last=memory.last, next_try_at=memory.next_try_at))
            memory.write_failed = True
        else:
            memory.write_failed = False
        memory.last, memory.next_try_at = written.last, written.next_try_at

    return record


class _Unreadable(Exception):
    """`auto-update.json` is there and could not be read (a Windows sharing violation while
    another hub or `doctor` reads it): the pass does nothing and records nothing."""


def _known(path: Path, memory: Memory, now: float) -> AutoState:
    """What the pass decides on: the file read STRICTLY (PR A final review, Important 1: read
    leniently, a brief sharing violation read as "no record" and auto re-applied a version the
    user rolled back from), with what this hub remembers (:func:`_with_memory`)."""
    try:
        state = _read_strict(path)
    except OSError as exc:
        _say_once(
            memory,
            str(path),
            "unreadable",
            f"auto-update: %s could not be read ({type(exc).__name__}); nothing is done until it "
            "can be",
        )
        raise _Unreadable from exc
    memory.said.discard((str(path), "unreadable"))  # readable again: a next episode is logged
    return _with_memory(state, memory, now)


def run_pass(
    env: Mapping[str, str],
    *,
    install: update_apply.Install | None,
    world_now: WorldNow,
    sessions_now: Callable[[], int],
    now: float,
    memory: Memory,
    config_path: Path | None = None,
) -> Decision | None:
    """One automatic pass (the module docstring). Returns what it decided, or None when it did
    nothing at all: no install, no answered check, `auto-update.json` unreadable, the update lock
    busy, or the VaM lease in another session's use. ``sessions_now`` is the live count of
    attached AI sessions, read again just before a switch to another attach protocol. Blocking:
    the runner runs it in a worker thread."""
    if install is None:
        return None
    settings = live_update_settings(env, config_path=config_path)
    if not settings.auto:
        return skip("off")
    check = update_check.read_state(update_check.state_path(env))
    if check.failed:
        return None  # ruling 2: only a release the latest check answered with
    release = update_check.release_from_state(check)
    if release is None:
        return None
    memory.current = release.version
    path = state_path(env)
    try:
        state = _known(path, memory, now)
    except _Unreadable:
        return None
    world = world_now(install)
    early = screen(settings, state, release, world, now)
    if early is not None:
        return _said_skip(memory, release.version, early)
    record = _recorder(path, release.version, now, memory)
    fetch = _Remembering(update_apply._fetch_of(install), _package_url(release))
    try:
        protocol = _protocol(release, fetch, memory.protocols)
    except UpdateError as exc:
        record(("failed", str(exc)))
        return failed("unverified_package")  # nothing was applied (review minor 3)
    decision = decide(settings, state, release, world, now, protocol)
    if decision.action == "held":
        record(("held", decision.reason))
        return decision
    if decision.action != "apply" or protocol is None:
        return decision
    # Important 1: another attach protocol was decided on the count read before the download;
    # it is read again at the last moment before the switch.
    attach_changes = protocol.attach != world.running_attach
    guard_sessions = sessions_now if attach_changes else None
    install = replace(install, fetch=fetch)
    if attach_changes:
        # An AI app can still attach after the flip and before the restart: the restart then
        # also waits until none is attached (`shared_hub.restart_when_idle`), or it would be cut
        # off into a daemon it cannot speak to. No detached restart to ask for: none is asked.
        install = replace(install, restart=install.restart_detached)
    try:
        # The update lock, without waiting (A8: busy means the next pass), for the apply and its
        # record. Inside it, the screen runs AGAIN on a strict read and a fresh world: a person's
        # rollback that finished between the read above and the lock is seen, and its version
        # left alone (PR A final review, Important 1b).
        with update_apply._one_at_a_time(install.env, wait=0):
            try:
                again = screen(
                    settings, _known(path, memory, now), release, world_now(install), now
                )
            except _Unreadable:
                return None
            if again is not None:
                return _said_skip(memory, release.version, again)
            if decision.lease:
                outcome = _apply_under_lease(
                    install, release, record, sessions_now=guard_sessions, memory=memory
                )
            else:
                # The same wire protocol: VaM may run. The hub switch restarts the shared hub once
                # idle, under attached AI apps too, on purpose (spec A5, D-046: their proxies hold
                # and attach again); safe only for an equal attach protocol, which
                # `guard_sessions` re-checks.
                last = _last_moment(install.try_out, ops=None, sessions_now=guard_sessions)
                outcome = _apply_once(replace(install, try_out=last), release)
                record(outcome, lock_held=True)
    except update_apply.UpdateBusy:
        logger.debug("auto-update: an update or rollback is running; the next pass tries again")
        return None
    if outcome is None:
        return None
    if outcome[0] == "held":
        # Held at the last moment (VaM started, an AI app attached): say what was recorded.
        return held(outcome[1] or "")
    return decision


# -- what health says about it (1.2 spec A7; plan Task 5) ----------------------------------------

#: Why auto-update applies nothing to an install that is not the release bundle (spec A1), by
#: `update_check.install_kind`: "<kind> installs update through <its channel>". Fixed hub words.
BLOCKED = {
    "source": "source installs update through git (git pull, then pip install -e .)",
    "mcpb": "mcpb installs update through Claude Desktop (install the new VaM MCP .mcpb there)",
    # Review round 3 of the 1.2.0 update wording, I1: not "uvx vam-mcp@latest" or "pip install
    # -U vam-mcp", which fetch from PyPI, where VaM MCP is not published.
    "package": "package installs update through a reinstall from the new release's source",
}
#: A switch of the hub to another attach protocol is in, and the restart into it waits for every
#: AI app to detach (`shared_hub.RESTART_DETACHED`; controller ruling 2 of Task 5).
RESTART_PENDING = (
    "the new version speaks another attach protocol, so the hub restarts into it once every AI "
    "app has disconnected: quit the AI apps using VaM MCP, then start them again"
)


#: Why auto holds on a record it cannot read (PR A residual 2), naming the damaged file
#: (``{name}``: :data:`STATE_NAME` or :data:`PENDING_NAME`, never anything read from it), the two
#: ways to clear it and what clearing costs (the residuals re-review). Fixed hub words.
STATE_UNREADABLE = (
    "{name} in the hub's state folder cannot be read, so auto-update applies nothing until it is "
    "cleared: a person updating or rolling back writes a clean record, or, to keep the version "
    "you have, fix or delete {name}. Clearing it either way forgets the versions only that file "
    "listed as rolled back, so auto-update may install one of them again: set auto_update = false "
    "first if that matters"
)


def _iso(epoch: float) -> str:
    return lease.iso(datetime.fromtimestamp(epoch, UTC))


def health_view(
    settings: UpdateSettings,
    state: AutoState,
    *,
    kind: str,
    now: float,
    config_file: Path | None = None,
    restart_pending: bool = False,
    release: Release | None = None,
) -> dict[str, Any] | None:
    """The `auto_update` block of `vam_health` (spec A7), or None when there is nothing to say:
    auto-update off, nothing recorded, the config file readable and no restart waiting.

    ``on``: the switch as the pass reads it NOW (``settings`` is `live_update_settings`).
    ``blocked``: why an install that is not the bundle gets nothing applied (only while on).
    ``config_error``: the config file could not be used, so its switches count as off: the file
    is named (``config_file``), never a value, and no switch is blamed (controller ruling 1).
    ``last``: what the last pass that acted did (`auto-update.json`, gated on read).
    ``next_try``: when a failure's wait ends, while the pass would still wait for it.
    ``restart_pending``: the hub is switched to another attach protocol and waits for the AI apps
    to disconnect (ruling 2, D-091).
    ``state_unreadable``: `auto-update.json` (or its pending note) is damaged, so auto holds
    until a person's change writes a clean one (only while on; PR A residual 2).
    ``other_source``: the release the daily check cached (``release``) is bound to another
    repository than this hub's release source, so auto applies nothing from it
    (:func:`other_source`; only while on). The repository passed `updater.valid_repo` on read.
    Versions that passed `parse_version`, times written by the hub, a `reason` from a fixed shape;
    an `error` is the hub's own words, cleaned and capped on the way in and out."""
    block: dict[str, Any] = {"on": settings.auto}
    if settings.auto and kind != "bundle":
        block["blocked"] = BLOCKED.get(kind, BLOCKED["package"])
    elsewhere = other_source(release) if settings.auto and release is not None else None
    if elsewhere is not None:
        block["other_source"] = (
            f"the release the update check found is bound to {elsewhere}, not to this hub's "
            f"release source {updater.RELEASE_SOURCE}, so auto-update applies nothing from it "
            "(run `vam-mcp update` to check again)"
        )
    if settings.auto and state.damaged:
        name = PENDING_NAME if state.damaged == PENDING_NAME else STATE_NAME
        block["state_unreadable"] = STATE_UNREADABLE.format(name=name)
    if settings.file_error and config_file is not None:
        block["config_error"] = (
            f"{config_file} could not be read, so the update settings it holds count as off "
            "until it is fixed (`vam-mcp doctor` says what is wrong with it)"
        )
    last = state.last
    if last is not None:
        shown: dict[str, Any] = {
            "version": last.version,
            "result": last.result,
            "at": _iso(last.at),
        }
        if last.error is not None:
            shown["error"] = strip_hidden(last.error)[:MAX_ERROR_CHARS]
        if last.reason is not None:
            shown["reason"] = last.reason
        block["last"] = shown
    wait = state.next_try_at
    if wait is not None and waiting(wait, now):  # the pass's own rule
        block["next_try"] = _iso(wait)
    if restart_pending:
        block["restart_pending"] = RESTART_PENDING
    return block if len(block) > 1 or settings.auto else None


async def run_auto_update(
    env: Mapping[str, str],
    *,
    install_factory: Callable[[], update_apply.Install | None],
    world_now: WorldNow,
    sessions_now: Callable[[], int],
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    wake: asyncio.Event | None = None,
) -> None:
    """The hub's background task: a pass a minute after the hub starts (the daily check's first
    delay), then one whenever ``wake`` is set (the daily check answered, the plugin applier
    ticked) and at least every `plugin_update.APPLY_POLL_S`. Each pass runs in a worker thread;
    nothing it does can reach the hub. The protocols read are remembered here, for the hub's
    lifetime; what must survive a restart is in the file."""
    memory = Memory()
    await sleep(update_check.FIRST_DELAY_S)
    while True:
        try:
            await asyncio.to_thread(
                run_pass,
                env,
                install=install_factory(),
                world_now=world_now,
                sessions_now=sessions_now,
                now=clock(),
                memory=memory,
            )
        except Exception as exc:  # noqa: BLE001 - auto-update is optional; the hub is not
            # The same failure every minute (an odd lease file, say) is logged once per release
            # and kind, then at debug (PR A final review, minor 4).
            key = (memory.current, f"pass failed: {type(exc).__name__}")
            level = logging.DEBUG if key in memory.said else logging.WARNING
            memory.said.add(key)
            logger.log(level, "auto-update: the pass failed", exc_info=True)
        await plugin_update._pause(sleep, plugin_update.APPLY_POLL_S, wake)
