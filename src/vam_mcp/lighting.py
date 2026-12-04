# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-10 lighting: the rig recipe, as pure geometry.

WHY THIS EXISTS AS A TOOL AT ALL. A VaM Person is lit almost only by REAL-TIME lights. A CUA
environment's baked lightmaps light the ROOM but not the dynamic Person, so with low or zero scene
GI the Person renders a BLACK SILHOUETTE while every API call reports success. That was root-caused
and bisected in the sibling project (GI=0 with no lights -> silhouette; the same scene plus this rig
alone -> fully lit), and it is not knowledge an agent can be expected to have.

The two facts an agent would otherwise get wrong, both carried from that work:

* ``renderType = ForcePixel`` is LOAD-BEARING. Without it a key light silently downgrades to
  vertex lighting (or off) whenever Unity's pixel-light budget is exceeded -- so the rig "works"
  on one machine and produces a dark Person on another, with nothing in any response to say why.
* Lights are placed STATICALLY IN THE WORLD, not parented to the Person. A teardown of 158 real
  installed scenes found world-placed ``InvisibleLight`` atoms in 97% of them; parenting to the
  Person is a ~4% minority technique.

This module is deliberately pure -- offsets, angles and parameter lists, no I/O -- so the geometry
is unit-testable without VaM. The dispatcher turns a plan into add_atom + set_param + set_transform
calls, each of which keeps its own gates. ASCII-only.
"""

from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass, field
from typing import Any

#: A light's offset from the AIM POINT (the subject's head), plus its optics and HSV tint.
#: name, (dx, dy, dz), type, intensity, range, spotAngle, shadowStrength, (h, s, v)
_RigEntry = tuple[
    str, tuple[float, float, float], str, float, float, float, float, tuple[float, float, float]
]

#: Live-validated in the sibling: this exact rig took a Person from black silhouette to fully lit
#: with scene GI at zero, so the lighting is coming from these three and nothing else.
#:
#: The TINTS are the conventional warm-key / cool-fill split -- a warm key reads as sunlight or a
#: practical, a cooler fill and rim keep the shadows from going muddy. HSV is stored because that is
#: what VaM stores; the wire wants hex, and `hex_tint` does that conversion in one place.
THREE_POINT: tuple[_RigEntry, ...] = (
    # warm key, casts the main shadow
    ("Key", (1.2, 0.35, 1.6), "Spot", 1.3, 8.0, 60.0, 0.5, (0.08, 0.12, 1.0)),
    # cool-neutral fill, softens it, no shadow of its own
    ("Fill", (-1.4, 0.15, 1.3), "Spot", 0.55, 8.0, 80.0, 0.0, (0.60, 0.05, 1.0)),
    # cool back/rim, separates the subject from the set
    ("Rim", (-0.4, 0.65, -1.5), "Spot", 1.3, 6.0, 55.0, 0.0, (0.58, 0.06, 1.0)),
)

#: Key + Fill only. Real creators often prefer two lights because a third can wash out the shadow
#: the key is there to cast. Offered, but NOT the default: THREE_POINT is the variant with live
#: evidence behind it, and defaulting to the prettier-in-theory option over the proven one would be
#: choosing taste over measurement.
KEY_FILL: tuple[_RigEntry, ...] = THREE_POINT[:2]

PRESETS: dict[str, tuple[_RigEntry, ...]] = {"three_point": THREE_POINT, "key_fill": KEY_FILL}
DEFAULT_PRESET = "three_point"


def lookat_euler(
    frm: tuple[float, float, float], to: tuple[float, float, float]
) -> tuple[float, float, float]:
    """Unity-compatible (pitch, yaw, 0) Euler aiming a control's local +Z from ``frm`` at ``to``.

    Roll is always zero: a spot light has no meaningful roll, and leaving it free would make two
    rigs with identical geometry produce different-looking results.
    """
    dx, dy, dz = to[0] - frm[0], to[1] - frm[1], to[2] - frm[2]
    yaw = math.degrees(math.atan2(dx, dz))
    pitch = math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
    return (pitch, yaw, 0.0)


def hex_tint(hsv: tuple[float, float, float]) -> str:
    """HSV (VaM's storage form) -> ``#RRGGBB`` (what ``set_param``'s colour branch takes).

    One place, so a tint is never converted ad hoc at a call site. ``colorsys`` is the standard
    library's implementation rather than a hand-rolled one -- the bridge's own RGB<->HSV was
    hand-rolled deliberately (so the C# unit tier could execute it) and that is exactly the code a
    second independent implementation is useful for checking against.
    """
    h, s, v = hsv
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    ri, gi, bi = (round(min(max(c, 0.0), 1.0) * 255) for c in (r, g, b))
    return f"#{ri:02X}{gi:02X}{bi:02X}"


@dataclass(frozen=True)
class LightSpec:
    """One light: where it goes, where it points, and every parameter to set on it."""

    name: str
    position: tuple[float, float, float]
    rotation: tuple[float, float, float]
    params: dict[str, Any] = field(default_factory=dict)


def light_plan(
    aim: tuple[float, float, float], preset: str = DEFAULT_PRESET, scale: float = 1.0
) -> list[LightSpec]:
    """Build the rig for a subject whose head is at ``aim``.

    ``scale`` widens or tightens the whole rig around the subject -- useful for a large subject or a
    cramped room -- without changing its shape, so the lighting RATIO between key, fill and rim is
    preserved. Intensities are deliberately NOT scaled: the offsets move the lights, and a light's
    falloff already handles the rest.
    """
    if preset not in PRESETS:
        raise ValueError(f"unknown lighting preset {preset!r}; known: {sorted(PRESETS)}")
    if scale <= 0:
        raise ValueError(f"scale must be positive, got {scale}")

    plan: list[LightSpec] = []
    for name, off, ltype, intensity, rng, spot_angle, shadow, hsv in PRESETS[preset]:
        pos = (aim[0] + off[0] * scale, aim[1] + off[1] * scale, aim[2] + off[2] * scale)
        params: dict[str, Any] = {
            "type": ltype,
            "intensity": intensity,
            "range": rng,
            "shadowStrength": shadow,
            "shadowResolution": "High",
            # See the module docstring. Never make this configurable-by-default: an agent turning it
            # off would get a rig that works on their machine and fails silently on someone else's.
            "renderType": "ForcePixel",
        }
        if ltype == "Spot":
            params["spotAngle"] = spot_angle
        # P3-12 made this reachable. Sent as hex because that is what set_param's colour branch
        # takes; VaM stores HSV and converts back, so the round trip is lossy only in the 8-bit
        # quantisation, which is invisible at these low saturations.
        params["color"] = hex_tint(hsv)
        plan.append(
            LightSpec(name=name, position=pos, rotation=lookat_euler(pos, aim), params=params)
        )
    return plan
