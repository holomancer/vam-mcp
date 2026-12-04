"""P1-10 dry-run/commit token: single-use + TTL + principal- + op- + scene-hash-bound."""

from __future__ import annotations

import pytest

from vam_mcp.commit_token import (
    DEFAULT_COMMIT_TTL,
    MAX_COMMIT_TTL,
    CommitDenial,
    CommitTokenError,
    CommitTokenStore,
    scene_state_hash,
)

PRINCIPAL = "agent-1"
SCENE = "scene-hash-abc"
OP = "remove_atom:Person#1"
T0 = 1000.0


def _issue(store: CommitTokenStore, **kw: object) -> str:
    args = {"principal": PRINCIPAL, "scene_hash": SCENE, "op": OP, "now": T0}
    args.update(kw)
    return store.issue(**args)  # type: ignore[arg-type]


def test_issue_then_redeem_succeeds() -> None:
    store = CommitTokenStore()
    token = _issue(store)
    store.redeem(token, PRINCIPAL, SCENE, OP, T0)  # no raise == committed


def test_single_use_replay_is_rejected() -> None:
    store = CommitTokenStore()
    token = _issue(store)
    store.redeem(token, PRINCIPAL, SCENE, OP, T0)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0)
    assert exc.value.reason is CommitDenial.REPLAYED


def test_unknown_token_is_rejected() -> None:
    store = CommitTokenStore()
    with pytest.raises(CommitTokenError) as exc:
        store.redeem("never-issued", PRINCIPAL, SCENE, OP, T0)
    assert exc.value.reason is CommitDenial.UNKNOWN


def test_expired_token_is_rejected() -> None:
    store = CommitTokenStore(ttl=60.0)
    token = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0 + 61)
    assert exc.value.reason is CommitDenial.EXPIRED


def test_stale_scene_is_rejected() -> None:
    store = CommitTokenStore()
    token = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, "scene-hash-CHANGED", OP, T0)
    assert exc.value.reason is CommitDenial.STALE_SCENE


def test_cross_principal_is_rejected() -> None:
    store = CommitTokenStore()
    token = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, "agent-2", SCENE, OP, T0)
    assert exc.value.reason is CommitDenial.WRONG_PRINCIPAL


def test_wrong_op_is_rejected() -> None:
    store = CommitTokenStore()
    token = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, "remove_atom:Person#2", T0)
    assert exc.value.reason is CommitDenial.WRONG_OP


def test_binding_failure_does_not_consume_the_token() -> None:
    # A wrong-principal attempt must not burn the token; the real principal can still commit.
    store = CommitTokenStore()
    token = _issue(store)
    with pytest.raises(CommitTokenError):
        store.redeem(token, "attacker", SCENE, OP, T0)
    store.redeem(token, PRINCIPAL, SCENE, OP, T0)  # still valid


def test_ttl_override_is_clamped_to_the_ceiling() -> None:
    store = CommitTokenStore()
    token = _issue(store, ttl=10_000.0)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0 + MAX_COMMIT_TTL + 1)
    assert exc.value.reason is CommitDenial.EXPIRED
    # ...but still valid just under the ceiling.
    token2 = _issue(store, ttl=10_000.0)
    store.redeem(token2, PRINCIPAL, SCENE, OP, T0 + MAX_COMMIT_TTL - 1)


def test_tokens_are_unique_and_unguessable() -> None:
    store = CommitTokenStore()
    tokens = {_issue(store) for _ in range(50)}
    assert len(tokens) == 50  # no collisions
    assert all(len(t) >= 32 for t in tokens)  # token_urlsafe(32) -> ample entropy


def test_default_ttl_is_short() -> None:
    assert 0 < DEFAULT_COMMIT_TTL <= MAX_COMMIT_TTL


def test_scene_state_hash_is_stable_and_change_sensitive() -> None:
    assert scene_state_hash("abc") == scene_state_hash("abc")
    assert scene_state_hash("abc") == scene_state_hash(b"abc")  # str/bytes agree
    assert scene_state_hash("abc") != scene_state_hash("abc ")  # any mutation flips it


def test_expiry_boundary_denies_at_now() -> None:
    # Deny-at-boundary, consistent with ArmingState.is_armed (`expires_at > now`): exactly at expiry
    # the token is spent.
    store = CommitTokenStore(ttl=60.0)
    token = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0 + 60.0)  # exactly at expiry -> denied
    assert exc.value.reason is CommitDenial.EXPIRED
    token2 = _issue(store)
    store.redeem(token2, PRINCIPAL, SCENE, OP, T0 + 59.999)  # just under -> ok


def test_zero_ttl_token_is_dead_on_arrival() -> None:
    store = CommitTokenStore()
    token = _issue(store, ttl=0.0)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0)
    assert exc.value.reason is CommitDenial.EXPIRED


def test_expiry_precedes_binding_checks_so_a_dead_token_leaks_nothing() -> None:
    # An expired token presented with a WRONG principal must read EXPIRED, not WRONG_PRINCIPAL.
    store = CommitTokenStore(ttl=60.0)
    token = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, "attacker", "changed-scene", "other-op", T0 + 61)
    assert exc.value.reason is CommitDenial.EXPIRED


def test_consumed_then_expired_reads_expired_not_replayed() -> None:
    store = CommitTokenStore(ttl=60.0)
    token = _issue(store)
    store.redeem(token, PRINCIPAL, SCENE, OP, T0)  # consume
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0 + 61)  # now past TTL
    assert exc.value.reason is CommitDenial.EXPIRED


def test_tokens_are_isolated_and_prune_sweeps_other_lapsed_records() -> None:
    # Redeeming/expiring one token must not disturb another; a later touch sweeps lapsed records.
    store = CommitTokenStore(ttl=60.0)
    short = store.issue(PRINCIPAL, SCENE, OP, T0, ttl=10.0)
    long = store.issue(PRINCIPAL, SCENE, "other-op", T0, ttl=60.0)
    # `short` has lapsed; redeeming `long` past short's TTL should sweep `short` (memory hygiene)...
    store.redeem(long, PRINCIPAL, SCENE, "other-op", T0 + 20.0)
    assert short not in store._records  # swept
    # ...and `long` is now consumed, not affected by short's expiry.
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(long, PRINCIPAL, SCENE, "other-op", T0 + 20.0)
    assert exc.value.reason is CommitDenial.REPLAYED


def test_expired_token_prunes_to_unknown_on_a_later_touch() -> None:
    # After expiry the record is dropped; a later redeem sees UNKNOWN, not EXPIRED.
    store = CommitTokenStore(ttl=60.0)
    token = _issue(store)
    with pytest.raises(CommitTokenError) as first:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0 + 61)
    assert first.value.reason is CommitDenial.EXPIRED
    with pytest.raises(CommitTokenError) as second:
        store.redeem(token, PRINCIPAL, SCENE, OP, T0 + 62)
    assert second.value.reason is CommitDenial.UNKNOWN


def test_a_wrong_op_refusal_says_the_ARGUMENTS_differ_not_just_wrong_op() -> None:
    # P8-08 (P8-01 live run): the token binds the op AND its exact arguments, so a commit that
    # added an argument the preview lacked was refused as a bare "wrong_op" -- read as "wrong tool".
    msg = str(CommitTokenError(CommitDenial.WRONG_OP))
    assert "wrong_op" in msg  # the code stays, for anything matching on it
    assert "arguments differ from the preview" in msg


def test_a_user_reading_the_prompt_for_ten_minutes_can_still_commit() -> None:
    # Refusal audit phase 6a (#57): the client's commit prompt is the human's decision; a slow
    # read must not expire it. STALE_SCENE still catches a scene that changed meanwhile.
    store = CommitTokenStore()
    store.redeem(_issue(store), PRINCIPAL, SCENE, OP, T0 + 600)
    late = _issue(store)
    with pytest.raises(CommitTokenError) as exc:
        store.redeem(late, PRINCIPAL, SCENE, OP, T0 + 15 * 60 + 1)
    assert exc.value.reason is CommitDenial.EXPIRED
