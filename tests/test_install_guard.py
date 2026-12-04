"""P1-23 Hub install guardrail: destructive-arm + HITL + provenance + disabled-by-default.

HASH VERIFICATION IS GONE by decision (D-021): the Hub API publishes no hash, so requiring one
refused every real install. The scan hook is now OPTIONAL and defaults to off -- VaM scans
nothing, and matching the platform is the settled position. Both are asserted below rather than
merely removed, so a silent re-introduction breaks a test."""

from __future__ import annotations

from vam_mcp.errors import D011Category
from vam_mcp.install_guard import (
    InstallDecision,
    InstallDenial,
    InstallLedger,
    InstallRequest,
    authorize_install,
)

REQ = InstallRequest(
    package_id="Creator.Package.1",
    source="https://hub.example/api/pkg/123",
    expected_size=2048,
)


def _authorize(**over: object) -> InstallDecision:
    kwargs: dict[str, object] = {
        "actual_size": REQ.expected_size,
    }
    kwargs.update(over)
    return authorize_install(REQ, **kwargs)  # type: ignore[arg-type]


# --- authorize_install -------------------------------------------------------------------------


def test_a_fully_verified_install_is_authorized() -> None:
    decision = _authorize()
    assert decision.allowed
    assert decision.denial is None


def test_a_size_mismatch_vs_the_api_is_rejected() -> None:
    decision = _authorize(actual_size=REQ.expected_size + 1)
    assert not decision.allowed
    assert decision.denial is InstallDenial.SIZE_MISMATCH
    assert decision.category is D011Category.PERMISSION_DENIED


# INVERTED from "a hash mismatch is rejected". D-021 removed hash verification because the Hub API
# publishes none; this pins that the guard no longer has a hash concept at all, so re-adding one
# (and with it the never-satisfiable NO_PROVENANCE refusal) breaks a test instead of silently
# re-blocking every Hub install.
def test_the_guard_has_NO_hash_concept_at_all() -> None:
    assert not hasattr(REQ, "expected_sha256")
    assert not hasattr(InstallDenial, "HASH_MISMATCH")
    # The real API's field set, verified live 2026-07-28: no hash of any kind to check against.
    assert "sha256" not in {f for f in vars(REQ)}


def test_the_scan_is_OPTIONAL_and_omitting_it_still_authorizes() -> None:
    # We ship no scanner (D-021): VaM scans nothing, and this project does not exceed it.
    decision = _authorize()
    assert decision.allowed


def test_a_caller_supplied_scan_STILL_gates_the_install() -> None:
    # The seam is kept for downstream integrators, so it has to actually work when used.
    decision = _authorize(scan=lambda: False)
    assert not decision.allowed
    assert decision.denial is InstallDenial.SCAN_FAILED


def test_a_response_with_NO_declared_size_fails_closed() -> None:
    # Narrowed by D-021: the only provenance left is size, and the Hub API ALWAYS declares one, so a
    # missing/zero size means a malformed response (or not the API's) and is still worth refusing.
    no_size = InstallRequest("Pkg.1", "src", 0)
    d = authorize_install(no_size, actual_size=0)
    assert d.denial is InstallDenial.NO_PROVENANCE


# --- disabled-by-default ledger ----------------------------------------------------------------


def test_a_freshly_installed_package_is_inert_until_enabled() -> None:
    ledger = InstallLedger()
    ledger.record_installed("Creator.Package.1")
    assert ledger.is_installed("Creator.Package.1")
    assert not ledger.is_enabled("Creator.Package.1")  # disabled by default
    assert ledger.enable("Creator.Package.1")
    assert ledger.is_enabled("Creator.Package.1")


def test_enabling_a_never_installed_package_is_refused() -> None:
    ledger = InstallLedger()
    assert not ledger.enable("Ghost.Pkg.1")
    assert not ledger.is_enabled("Ghost.Pkg.1")
