"""P1-22 VR safety gate: VR-mode ops gated; the view is auto-restored after every camera op."""

from __future__ import annotations

from vam_mcp.errors import D011Category
from vam_mcp.vr_gate import (
    DEFAULT_VR_FRAME_BUDGET_MS,
    ViewOpKind,
    ViewRestore,
    gate_view_op,
)

# --- nav-rig gating -------------------------------------------------------------------------------


def test_nav_rig_move_in_vr_needs_the_vr_tool() -> None:
    # THE hazard: the nav rig IS the user's head in VR. Consent is the client's prompt on the
    # separate VR camera tool (pre-launch spec section 3), so the refusal names it.
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True)
    assert not d.allowed and d.category is D011Category.PERMISSION_DENIED
    assert "vam_core_camera_vr" in d.reason
    granted = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True, vr_consent=True)
    assert granted.allowed and granted.require_auto_reset


def test_nav_rig_move_on_desktop_is_unrestricted() -> None:
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=False)
    assert d.allowed and d.category is None


def test_scene_camera_and_reads_are_not_nav_rig_gated_in_vr() -> None:
    # Moving a scene camera or reading the view does not move the user, so no consent is needed.
    for kind in (ViewOpKind.SCENE_CAMERA, ViewOpKind.READ):
        d = gate_view_op(kind, vr_active=True)
        assert d.allowed, kind
        assert d.require_auto_reset  # still restored afterwards


# --- auto-reset-view guarantee --------------------------------------------------------------------


def test_auto_reset_cannot_be_waived_in_vr_without_the_vr_tool() -> None:
    d = gate_view_op(ViewOpKind.SCENE_CAMERA, vr_active=True, auto_reset=False)
    assert not d.allowed and d.category is D011Category.PERMISSION_DENIED
    assert "vam_core_camera_vr" in d.reason


def test_the_vr_tool_may_leave_the_view_moved() -> None:
    # Refusal audit phase 6a (#54): "teleport me next to her and leave me there". The client's
    # prompt on vam_core_camera_vr is the consent, and it shows auto_reset:false.
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True, vr_consent=True, auto_reset=False)
    assert d.allowed and d.require_auto_reset is False


def test_auto_reset_may_be_waived_on_desktop() -> None:
    d = gate_view_op(ViewOpKind.SCENE_CAMERA, vr_active=False, auto_reset=False)
    assert d.allowed and d.require_auto_reset is False  # a deliberate desktop composition


def test_every_allowed_vr_op_requires_the_restore() -> None:
    for kind, consent in (
        (ViewOpKind.READ, False),
        (ViewOpKind.SCENE_CAMERA, False),
        (ViewOpKind.NAV_RIG, True),
    ):
        d = gate_view_op(kind, vr_active=True, vr_consent=consent)
        assert d.allowed and d.require_auto_reset, kind


def test_view_restore_round_trip_reports_the_guarantee() -> None:
    r = ViewRestore()
    r.capture({"pos": [0, 1, 2]})
    assert r.restored is False  # not yet honoured
    assert r.restore() == {"pos": [0, 1, 2]}
    assert r.restored is True  # the guarantee is observable, not merely promised


def test_view_restore_without_a_capture_is_a_noop() -> None:
    r = ViewRestore()
    assert r.restore() is None and r.restored is False


# --- VR frame budget ------------------------------------------------------------------------------


def test_a_frame_budget_overrun_is_refused_in_vr() -> None:
    d = gate_view_op(
        ViewOpKind.SCENE_CAMERA, vr_active=True, estimated_frame_ms=DEFAULT_VR_FRAME_BUDGET_MS + 5
    )
    assert not d.allowed and d.category is D011Category.PERMISSION_DENIED
    assert "budget" in d.reason


def test_a_within_budget_vr_op_is_allowed() -> None:
    d = gate_view_op(
        ViewOpKind.SCENE_CAMERA, vr_active=True, estimated_frame_ms=DEFAULT_VR_FRAME_BUDGET_MS - 1
    )
    assert d.allowed


def test_the_frame_budget_does_not_block_on_desktop() -> None:
    d = gate_view_op(ViewOpKind.SCENE_CAMERA, vr_active=False, estimated_frame_ms=500.0)
    assert d.allowed  # no headset, no comfort hazard


def test_consent_does_not_bypass_the_frame_budget() -> None:
    # Consent covers moving the rig, not dropping frames -- they are independent hazards.
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True, vr_consent=True, estimated_frame_ms=100.0)
    assert not d.allowed and d.category is D011Category.PERMISSION_DENIED
