# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-03: persist the trust store, so an opt-in is not silently lost on every restart.

THE GAP THIS CLOSES. `DECISIONS.md` D-005/D-007 say a plugin opt-in is "persisted... tied to the
signed `.var` identity", and `trust.py` says "the daemon persists it" -- but nothing did. Trust was
in-memory only, so every hub restart quietly put the human-approval gate back up. That is not a
fail-safe inconvenience: a user re-prompted daily for a decision they already made learns to click
through, which erodes the one control standing between them and the first malicious plugin call.

WHY A SEPARATE MODULE, and it is the same reasoning `operator_config.py` records. `trust.py`'s
docstring promises "Pure logic + in-memory store", exactly as `policy.py` promises "no I/O". Reading
and writing a file is I/O, so a loader living there would break a property that module advertises
and that its tests rely on. The state crosses the boundary through `TrustStore.snapshot` /
`TrustStore.restore`, which stay pure.

FAILURE DIRECTION, decided deliberately and NOT the same in both directions:

  * a MISSING file is normal -- first run -- and yields an EMPTY store, not an error;
  * a file that exists but cannot be read as written FAILS LOUD, matching `operator_config`. It is
    tempting to swallow the error and start empty, since an empty store grants nothing and is
    therefore "safe". That is the wrong call: starting empty after a corrupt read looks identical to
    a first run, so a user whose grants silently vanished would simply re-approve everything --
    which is the very habit this task exists to prevent. Worse, the same silence would hide a
    TAMPERED file. Loud, and let the caller decide.

  * `restore` is WHOLESALE, so a half-parsed file can never leave a partially-trusted store. Either
    every entry loads or none does.

WHAT IS PERSISTED, and what deliberately is NOT. The opt-ins and the P2-12 injection flags are
saved. The flags matter as much as the grants: `opt_in` REFUSES without an explicit acknowledgement
when a provider's tools tripped the flag, so a reload that dropped the flags would silently turn a
required acknowledgement into no acknowledgement -- a weakening, not a reset. The P2-10 stall
quarantine is NOT here: it is session-scoped by design in `trust.py`, and making it durable is a
behaviour change that should be argued on its own, not smuggled in under "persistence".
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from vam_mcp.trust import TrustError, TrustStore

#: Where the daemon keeps the trust file. Operator-controlled, like every other safety input --
#: read from the process environment, never from a tool argument, so nothing an agent can say
#: chooses which grants get loaded.
ENV_TRUST_FILE = "VAM_MCP_TRUST_FILE"

#: Phase 5 E-2: the hub's list of discovered, un-granted plugins -- what `vam-mcp trust pending`
#: prints -- written beside the trust file. The hub's only route for the hash to reach a human used
#: to be its daemon log.
PENDING_FILE_NAME = "trust-pending.json"

#: Bumped only if the on-disk shape changes incompatibly. An unknown version FAILS rather than being
#: interpreted under today's rules -- guessing at the meaning of a grant is not acceptable.
TRUST_FILE_VERSION = 1


class TrustPersistenceError(RuntimeError):
    """A trust file exists but could not be read as written."""


class TrustLockBusy(TrustPersistenceError):
    """Another writer (the hub, or a human's CLI) holds the trust file's lock."""


#: A lock older than this is from a writer that died holding it; it is broken rather than obeyed.
TRUST_LOCK_STALE_SEC = 30.0


@contextlib.contextmanager
def trust_file_lock(path: str | os.PathLike[str], *, timeout: float = 2.0) -> Iterator[None]:
    """Hold `<trust file>.lock` around a read-modify-write (review of E-1/E-2, I5).

    Two processes write the trust file: the hub (a stall's revocation, injection flags) and the
    human's CLI (grants). Without a lock, either could load, the other save, and the first save
    over it -- silently losing a grant, or writing a revoked one back. An O_EXCL lock file works the
    same on Windows and POSIX; a stale one (its writer died) is broken after
    ``TRUST_LOCK_STALE_SEC``.
    """
    target = Path(path)
    lock = target.with_name(target.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue  # released between the two calls: try again at once
            if age > TRUST_LOCK_STALE_SEC:
                with contextlib.suppress(OSError):
                    lock.unlink()
                continue
            if time.monotonic() >= deadline:
                raise TrustLockBusy(f"{lock} is held by another writer") from None
            time.sleep(0.02)
            continue
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        finally:
            os.close(fd)
        break
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def save_trust(store: TrustStore, path: str | os.PathLike[str]) -> None:
    """Write the store's grants and flags to `path`.

    ATOMIC: written to a temporary file in the same directory and then replaced, because a crash
    partway through a direct write would leave a truncated file -- which `load_trust` would then
    (correctly) refuse, costing the user every grant they had.
    """
    target = Path(path)
    payload = {"version": TRUST_FILE_VERSION, **store.snapshot()}
    target.parent.mkdir(parents=True, exist_ok=True)
    # A temp name of its OWN: the hub and the CLI used one shared `trust.json.tmp`, so two writers
    # could clobber each other's half-written temp (review of E-1/E-2, I5).
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
    os.replace(tmp, target)


def load_trust(path: str | os.PathLike[str]) -> TrustStore:
    """Rebuild a store from `path`; an ABSENT file gives an empty store, a BAD one raises.

    The asymmetry is the security decision, not an oversight -- see the module docstring. Note the
    empty store this returns for a missing file grants nothing, so the first-run path is safe by
    construction rather than by trust in the caller.
    """
    target = Path(path)
    if not target.exists():
        return TrustStore()

    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise TrustPersistenceError(f"trust file {target} could not be read: {exc}") from exc

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise TrustPersistenceError(f"trust file {target} is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise TrustPersistenceError(f"trust file {target} must contain a JSON object")

    version = data.get("version")
    if version != TRUST_FILE_VERSION:
        raise TrustPersistenceError(
            f"trust file {target} has version {version!r}, expected {TRUST_FILE_VERSION} -- "
            "refusing to interpret unknown grants under today's rules"
        )

    store = TrustStore()
    try:
        store.restore(data)
    except TrustError as exc:
        raise TrustPersistenceError(f"trust file {target} is malformed: {exc}") from exc
    return store


def resolve_trust_path(env: Mapping[str, str] | None = None) -> Path:
    """The trust file the HUMAN channel uses: the operator's, else `<state dir>/trust.json`.

    Phase 5 E-2: with no default, persistence was off unless `VAM_MCP_TRUST_FILE` was set (and
    `configure` never set it), so the CLI refused and every grant vanished on restart. The default
    sits beside the hub's attach file and log. Used by the PRODUCTION entry points (`running_hub`,
    the CLI) -- `build_hub` itself still takes only an explicit path, so a test that builds a hub
    can never land on a real user's file by accident.
    """
    explicit = trust_path_from_env(dict(os.environ if env is None else env))
    if explicit is not None:
        return explicit
    from vam_mcp.shared_hub import state_dir  # local: shared_hub imports the whole hub

    return state_dir(env) / "trust.json"


def write_pending(path: str | os.PathLike[str], entries: list[dict[str, Any]]) -> None:
    """Write the pending list (``{"version": 1, "pending": entries}``) beside the trust file."""
    target = Path(path).with_name(PENDING_FILE_NAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "pending": entries}, handle, indent=2, sort_keys=True)
    os.replace(tmp, target)


def trust_path_from_env(env: dict[str, str] | None = None) -> Path | None:
    """The operator's configured trust-file path, or None when they have not set one.

    None means "do not persist", which keeps today's in-memory behaviour available rather than
    forcing a file on an operator who has not asked for one.
    """
    source = os.environ if env is None else env
    value = (source.get(ENV_TRUST_FILE) or "").strip()
    return Path(value) if value else None
