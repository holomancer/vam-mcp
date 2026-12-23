"""The VR safety gate's rules (`vr_gate.py`), as pure decisions.

The camera op in `core_tools` applies them and does the restore itself.
"""

from __future__ import annotations

from vam_mcp.errors import ErrorCategory
from vam_mcp.vr_gate import ViewOpKind, gate_view_op

# --- nav-rig gating -------------------------------------------------------------------------------


def test_nav_rig_move_in_vr_needs_the_vr_tool() -> None:
    # THE hazard: the nav rig IS the user's head in VR. Consent is a call to the separate VR camera
    # tool, which the user's client can gate by name, so the refusal names it.
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True)
    assert not d.allowed and d.category is ErrorCategory.PERMISSION_DENIED
    assert "vam_core_camera_vr" in d.reason
    granted = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True, vr_consent=True)
    assert granted.allowed and granted.require_auto_reset


def test_nav_rig_move_on_desktop_is_unrestricted() -> None:
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=False)
    assert d.allowed and d.category is None


def test_reads_are_not_nav_rig_gated_in_vr() -> None:
    # Reading the view does not move the user, so no consent is needed.
    d = gate_view_op(ViewOpKind.READ, vr_active=True)
    assert d.allowed
    assert d.require_auto_reset  # the caller must put back any view it moved


# --- auto-reset-view guarantee --------------------------------------------------------------------


def test_auto_reset_cannot_be_waived_in_vr_without_the_vr_tool() -> None:
    d = gate_view_op(ViewOpKind.READ, vr_active=True, auto_reset=False)
    assert not d.allowed and d.category is ErrorCategory.PERMISSION_DENIED
    assert "vam_core_camera_vr" in d.reason


def test_the_vr_tool_may_leave_the_view_moved() -> None:
    # A user can ask to be moved and left there. The call to vam_core_camera_vr is the consent, and
    # it says auto_reset:false, so a client that asks can show it.
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=True, vr_consent=True, auto_reset=False)
    assert d.allowed and d.require_auto_reset is False


def test_auto_reset_may_be_waived_on_desktop() -> None:
    d = gate_view_op(ViewOpKind.NAV_RIG, vr_active=False, auto_reset=False)
    assert d.allowed and d.require_auto_reset is False  # a deliberate desktop composition


def test_every_allowed_vr_op_requires_the_restore_by_default() -> None:
    for kind, consent in (
        (ViewOpKind.READ, False),
        (ViewOpKind.NAV_RIG, True),
    ):
        d = gate_view_op(kind, vr_active=True, vr_consent=consent)
        assert d.allowed and d.require_auto_reset, kind
