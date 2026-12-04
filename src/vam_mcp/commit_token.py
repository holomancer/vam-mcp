# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Dry-run/commit two-call token for irreversible ops (P1-10, D-005 Round-2, sec 15).

A destructive/irreversible op runs as two calls: a *dry-run* previews the effect and issues a
**commit token**; the follow-up *commit* presents that token. This is accident-prevention, NOT human
oversight (the same agent issues both calls), so the token is bound tightly enough that a *changed
situation* invalidates a stale preview:

* **single-use** - redeeming consumes it; a replay is rejected (the record is kept, marked consumed,
  until its TTL lapses, so a replay reads as REPLAYED rather than a bare UNKNOWN for audit clarity);
* **short-TTL** - a preview that sits too long expires (a slow decision is re-previewed, not run);
* **principal-bound** - only the principal (session) that previewed may commit (D-010);
* **op-bound** - a token authorizes exactly the previewed op identity, never a different one;
* **scene-state-hash-bound** - if the scene mutated between preview and commit the hash differs, so
  the commit is refused (the effect-level TOCTOU the two-call flow exists to close).

Pure/clock-injected (the caller passes ``now`` from a monotonic source and the scene hash), so it is
fully unit-testable with zero VaM. The token itself is a cryptographically-random unguessable id.

Caller contract (the module cannot enforce these): the ``op`` string must encode the op AND its full
target/params, or two distinct irreversible ops could share a token; and ``scene_state_hash`` closes
the TOCTOU only over the bytes it is given, so the caller must hash all runtime state the op depends
on. An A->B->A revert whose commit-time bytes equal the preview is intentionally still valid (the
previewed effect holds). See :meth:`CommitTokenStore.redeem` for the synchronous-call requirement
the P1-06 wiring must honor.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

#: How long a preview stays committable. The commit is the human's decision in their client's
#: prompt, and a careful read must not expire it (refusal audit phase 6a, #57: was 2 minutes).
#: The scene-state hash still refuses a commit if atoms were added, removed or renamed since the
#: preview (STALE_SCENE); it does NOT see a param, pose or clothing change on atoms that stayed
#: (app.resolve_scene_hash says why), and that residual is longer-lived at 15 minutes.
DEFAULT_COMMIT_TTL = 900.0  # 15 minutes
#: Hard ceiling so an override can never make a commit token long-lived.
MAX_COMMIT_TTL = 900.0  # 15 minutes


class CommitDenial(StrEnum):
    """Why a commit-token redemption was refused (all map to a refused commit)."""

    UNKNOWN = "unknown"  # no such token (never issued, or already pruned after expiry)
    EXPIRED = "expired"  # past its TTL
    REPLAYED = "replayed"  # already consumed (single-use)
    WRONG_PRINCIPAL = "wrong_principal"  # a different principal than previewed
    WRONG_OP = "wrong_op"  # a different op than previewed
    STALE_SCENE = "stale_scene"  # the scene mutated since the preview (effect TOCTOU)


#: What a denial means, for the agent reading it. P8-08: the P8-01 live run got a bare "wrong_op"
#: for a commit that added an argument the preview did not have, and it read as "wrong tool".
_DENIAL_HINTS: dict[CommitDenial, str] = {
    CommitDenial.WRONG_OP: (
        "the op or its arguments differ from the preview -- name the previewed target "
        "again, and leave out or repeat the other arguments exactly ('timeout' may differ)"
    ),
}


class CommitTokenError(RuntimeError):
    """A commit-token redemption was refused. ``reason`` carries the :class:`CommitDenial`."""

    def __init__(self, reason: CommitDenial) -> None:
        hint = _DENIAL_HINTS.get(reason)
        super().__init__(f"commit token refused: {reason.value}" + (f" ({hint})" if hint else ""))
        self.reason = reason


def scene_state_hash(payload: str | bytes) -> str:
    """A stable hash of scene state to bind a preview to; any mutation yields a different digest."""
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    return hashlib.sha256(data).hexdigest()


@dataclass
class _Record:
    principal: str
    scene_hash: str
    op: str
    expires_at: float
    consumed: bool = False
    #: Task 13 item 3: the preview's arguments, so a commit may leave out the auxiliary ones.
    arguments: dict[str, Any] = field(default_factory=dict)


class CommitTokenStore:
    """Issues + redeems single-use commit tokens (per-principal, op- and scene-hash-bound)."""

    def __init__(self, *, ttl: float = DEFAULT_COMMIT_TTL) -> None:
        self._ttl = ttl
        self._records: dict[str, _Record] = {}

    def issue(
        self,
        principal: str,
        scene_hash: str,
        op: str,
        now: float,
        *,
        ttl: float | None = None,
        arguments: dict[str, Any] | None = None,
    ) -> str:
        """Issue a commit token for a previewed op; returns the opaque single-use token id.

        ``arguments`` (the preview's) are kept so :meth:`preview_arguments` can lend the
        commit the ones it leaves out (Task 13 item 3)."""
        self._prune(now)
        effective_ttl = min(self._ttl if ttl is None else ttl, MAX_COMMIT_TTL)
        token = secrets.token_urlsafe(32)
        self._records[token] = _Record(
            principal, scene_hash, op, now + effective_ttl, arguments=dict(arguments or {})
        )
        return token

    def preview_arguments(self, token: str, principal: str, now: float) -> dict[str, Any]:
        """The arguments ``token`` was previewed with -- only for a live, unused token of THIS
        principal; {} otherwise, and the commit's own token check then says why. Never
        consumes, and never lends one session another session's arguments."""
        record = self._records.get(token)
        if (
            record is None
            or now >= record.expires_at
            or record.consumed
            or record.principal != principal
        ):
            return {}
        return dict(record.arguments)

    def check(self, token: str, principal: str, op: str, now: float) -> None:
        """Raise :class:`CommitTokenError` if :meth:`redeem` could not succeed; never consumes.

        For work that must happen before the redeem only when the commit can go ahead: the
        automatic checkpoint (which can prune an old checkpoint) must not run for a token that is
        unknown, expired, used, another session's or for a different operation. The scene check
        stays in :meth:`redeem`, which runs after the checkpoint on a freshly read scene hash.
        """
        record = self._records.get(token)
        if record is not None and now >= record.expires_at:
            raise CommitTokenError(CommitDenial.EXPIRED)
        if record is None:
            raise CommitTokenError(CommitDenial.UNKNOWN)
        if record.consumed:
            raise CommitTokenError(CommitDenial.REPLAYED)
        if record.principal != principal:
            raise CommitTokenError(CommitDenial.WRONG_PRINCIPAL)
        if record.op != op:
            raise CommitTokenError(CommitDenial.WRONG_OP)

    def redeem(self, token: str, principal: str, scene_hash: str, op: str, now: float) -> None:
        """Consume a commit token, or raise :class:`CommitTokenError` with the denial reason.

        The token is accident-prevention between two calls; the human gate is the user's MCP client,
        which asks before the commit tool runs (pre-launch spec section 2).

        MUST be called SYNCHRONOUSLY (no ``await`` between the consumed-check and the consume) - the
        single-use guarantee relies on the hub's single-thread model; never dispatch this via a
        thread/executor, or two concurrent redemptions could both pass the check and double-commit.

        Denials are checked expiry-first so a dead token never leaks its bindings; a binding failure
        (wrong principal/op/scene) does NOT consume the token, so a legitimate commit can still run.
        """
        record = self._records.get(token)
        if record is not None and now >= record.expires_at:
            self._prune(now)  # sweep this + other lapsed records
            raise CommitTokenError(CommitDenial.EXPIRED)
        if record is None:
            raise CommitTokenError(CommitDenial.UNKNOWN)
        if record.consumed:
            raise CommitTokenError(CommitDenial.REPLAYED)
        if record.principal != principal:
            raise CommitTokenError(CommitDenial.WRONG_PRINCIPAL)
        if record.op != op:
            raise CommitTokenError(CommitDenial.WRONG_OP)
        if record.scene_hash != scene_hash:
            raise CommitTokenError(CommitDenial.STALE_SCENE)
        record.consumed = True  # single-use: keep the record (marked) so a replay reads as REPLAYED
        self._prune(now)  # opportunistic sweep of other lapsed records

    def _prune(self, now: float) -> None:
        for token in [t for t, r in self._records.items() if now >= r.expires_at]:
            del self._records[token]
