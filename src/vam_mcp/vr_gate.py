# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VR safety gate: never move a headset a human is wearing.

Desktop and VR are NOT the same risk surface. In desktop mode the camera is a window; in VR the
"camera" IS the user's head, so an agent moving the navigation rig yanks a person's viewpoint --
motion sickness at best, a fall hazard at worst. The rules:

1. **Nav-rig gating** -- while VR is active, any op that moves the navigation rig / player viewpoint
   needs the user's consent, which is the client's prompt on the separate `vam_core_camera_vr` tool.
   Ops that only move the *scene* camera or read state are unaffected. The camera op in `core_tools`
   passes only READ and NAV_RIG; SCENE_CAMERA is the kind for an op that moves
   only the scene camera.
2. **Auto-reset-view guarantee** -- a camera op that moves the view is followed by a restore of the
   pre-op view, so the agent does not leave the user's view moved. In VR only `vam_core_camera_vr`
   may opt out (its client prompt, showing auto_reset:false, is the consent); on desktop it is the
   default and MAY be opted out for a deliberate camera composition. The restore itself is done by
   the camera op in `core_tools`, which sends the bridge a `camera` reset afterwards, also when the
   op failed.
3. **Frame budget** -- refuses an op whose caller passes an `estimated_frame_ms` over the budget:
   dropping frames in a headset is itself a comfort hazard. No tool passes one today, so nothing is
   refused for frame time.

Pure policy (no VaM, no Unity): the camera op in `core_tools` supplies ``vr_active`` from the
runtime and calls :func:`gate_view_op` before dispatching. Testable with zero VaM. ASCII-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from vam_mcp.errors import ErrorCategory

#: A VR frame must land inside the headset's cadence; a camera op estimated to exceed this budget is
#: refused in VR (90 Hz = 11.1 ms; allow a small margin for the compositor).
DEFAULT_VR_FRAME_BUDGET_MS = 11.0
#: Desktop has no comfort hazard, so the budget only informs (never blocks) outside VR.


class ViewOpKind(StrEnum):
    """What a camera/view op actually moves -- the axis the VR gate cares about."""

    READ = "read"  # query the view; moves nothing
    SCENE_CAMERA = "scene_camera"  # moves a scene camera / render view, NOT the player
    NAV_RIG = "nav_rig"  # moves the navigation rig = the USER's viewpoint (VR hazard)


@dataclass(frozen=True)
class VrDecision:
    allowed: bool
    category: ErrorCategory | None = None
    reason: str = ""
    #: True when the caller MUST restore the pre-op view afterwards (in VR, unless the VR tool
    #: was asked not to).
    require_auto_reset: bool = False


def gate_view_op(
    kind: ViewOpKind,
    *,
    vr_active: bool,
    vr_consent: bool = False,
    auto_reset: bool = True,
    estimated_frame_ms: float | None = None,
    frame_budget_ms: float = DEFAULT_VR_FRAME_BUDGET_MS,
) -> VrDecision:
    """Gate a camera/view op for VR safety. Fail-closed on every VR hazard.

    ``vr_consent`` is the user's consent to move their viewpoint in VR: true only for the
    separate `vam_core_camera_vr` tool, which the user's client can ask about by name.
    ``auto_reset`` may be waived outside VR, and in VR only with ``vr_consent`` (the VR tool,
    whose prompt shows it): any other caller asking to skip it in VR is refused, not overridden.
    """
    if not vr_active:
        # Desktop: nothing to make a human sick. auto_reset stays the caller's choice.
        return VrDecision(True, None, "desktop mode", require_auto_reset=auto_reset)

    if not auto_reset and not vr_consent:
        return VrDecision(
            False,
            ErrorCategory.PERMISSION_DENIED,
            "in VR the view is put back after every call; to leave the user's view moved, use "
            "vam_core_camera_vr with auto_reset:false, which the user's client can ask them about",
        )

    if kind is ViewOpKind.NAV_RIG and not vr_consent:
        return VrDecision(
            False,
            ErrorCategory.PERMISSION_DENIED,
            "moving the view in VR moves the user's head; use vam_core_camera_vr, which the "
            "user's client can ask them about, and only when they asked for it",
            require_auto_reset=True,
        )

    if estimated_frame_ms is not None and estimated_frame_ms > frame_budget_ms:
        return VrDecision(
            False,
            ErrorCategory.PERMISSION_DENIED,
            f"estimated {estimated_frame_ms:.1f}ms exceeds the {frame_budget_ms:.1f}ms VR frame "
            "budget; dropping headset frames is a comfort hazard",
            require_auto_reset=auto_reset,
        )

    return VrDecision(True, None, f"{kind.value} allowed in VR", require_auto_reset=auto_reset)


@dataclass
class ViewRestore:
    """Records a pre-op view so the agent never leaves the user's viewpoint moved (rule 2).

    For a view op that restores in Python; the hub's camera op restores through the bridge instead
    (see rule 2).

    Usage: ``capture`` before the op, ``restore`` after -- ALWAYS, including on failure (the caller
    puts it in a ``finally``). ``restored`` reports whether the guarantee was honoured, so a live
    test can assert it rather than trusting the caller.
    """

    before: object | None = None
    restored: bool = False

    def capture(self, view: object) -> None:
        self.before = view
        self.restored = False

    def restore(self) -> object | None:
        """Return the view to hand back to VaM (``None`` when nothing was captured)."""
        if self.before is None:
            return None
        self.restored = True
        return self.before
