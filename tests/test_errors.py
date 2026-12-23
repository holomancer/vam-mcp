"""Op-result mapping to the closed error categories (fail-closed) + the timeout tiers."""

from __future__ import annotations

from vam_mcp.errors import (
    RETRIABLE,
    TIMEOUT_TIERS,
    ErrorCategory,
    OpClass,
    is_retriable,
    map_op_result,
)


def test_success_result_maps_to_ok() -> None:
    resp = map_op_result({"ok": True, "content": 0.7})
    assert resp.ok
    assert resp.content == 0.7
    assert resp.category is None


def test_each_known_category_maps_through() -> None:
    for category in ErrorCategory:
        resp = map_op_result({"ok": False, "error": "boom", "category": category.value})
        assert not resp.ok
        assert resp.category == category.value
        assert resp.error == "boom"


def test_unknown_category_fails_closed_to_internal() -> None:
    resp = map_op_result({"ok": False, "category": "totally_made_up"})
    assert not resp.ok
    assert resp.category == ErrorCategory.INTERNAL.value  # NOT silently ok


def test_failure_without_category_fails_closed_to_internal() -> None:
    resp = map_op_result({"ok": False, "error": "no category given"})
    assert not resp.ok
    assert resp.category == ErrorCategory.INTERNAL.value


def test_missing_ok_is_treated_as_failure() -> None:
    resp = map_op_result({})
    assert not resp.ok
    assert resp.category == ErrorCategory.INTERNAL.value


def test_retriable_categories() -> None:
    for c in ("queue_full", "rate_limited", "vam_not_connected", "vam_not_ready", "item_missing"):
        assert is_retriable(c), c
    for c in (
        "permission_denied",
        "indeterminate",
        "unrecoverable_hang",
        "timeout",
        "readback_mismatch",
        "stale_ref",
        "confirm_required",
    ):
        assert not is_retriable(c), c


def test_string_bool_ok_false_fails_closed() -> None:
    # SimpleJSON sends bools as quoted strings; bool("false") is True -> must NOT map to ok.
    resp = map_op_result({"ok": "false", "category": "permission_denied"})
    assert not resp.ok
    assert resp.category == "permission_denied"


def test_string_bool_ok_true_is_success() -> None:
    resp = map_op_result({"ok": "true", "content": 1})
    assert resp.ok
    assert resp.content == 1


def test_ok_true_with_failure_category_is_treated_as_failure() -> None:
    resp = map_op_result({"ok": True, "category": "permission_denied", "error": "no"})
    assert not resp.ok
    assert resp.category == "permission_denied"


def test_unknown_or_none_category_is_not_retriable() -> None:
    assert not is_retriable("totally_made_up")  # fail-closed
    assert not is_retriable(None)


def test_retriable_set_is_subset_of_known_categories() -> None:
    assert RETRIABLE <= set(ErrorCategory)


def test_timeout_tiers_cover_all_op_classes() -> None:
    for op_class in OpClass:
        assert op_class in TIMEOUT_TIERS
        assert TIMEOUT_TIERS[op_class] > 0
    # SLOW (multi-frame content-load) gets the longest window.
    assert (
        TIMEOUT_TIERS[OpClass.SLOW] >= TIMEOUT_TIERS[OpClass.MUTATE] >= TIMEOUT_TIERS[OpClass.READ]
    )


def test_a_lease_refusal_is_retriable() -> None:
    # `lease_held` sits beside the closed category enum and is retriable; the hub's error text and
    # structure ask THIS function, so there is one rule, not two.
    from vam_mcp.lease_gate import LEASE_HELD

    assert is_retriable(LEASE_HELD)
    assert is_retriable("lease_held")
