"""P3-10 lighting geometry. Pure -- no VaM, no transport.

The properties worth pinning are the ones an agent cannot check for itself: that every light
actually POINTS AT the subject, and that the setting which silently degrades lighting on someone
else's machine is always present.
"""

from __future__ import annotations

import math

import pytest

from vam_mcp.lighting import (
    DEFAULT_PRESET,
    KEY_FILL,
    PRESETS,
    THREE_POINT,
    light_plan,
    lookat_euler,
)

AIM = (0.0, 1.5, 0.0)


def _forward(euler: tuple[float, float, float]) -> tuple[float, float, float]:
    """The world direction a control's local +Z points, given (pitch, yaw, 0)."""
    pitch, yaw, _ = (math.radians(v) for v in euler)
    return (
        math.cos(pitch) * math.sin(yaw),
        -math.sin(pitch),
        math.cos(pitch) * math.cos(yaw),
    )


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_light_actually_points_at_the_subject(preset: str) -> None:
    # The one thing that makes a rig a rig. Verified by reconstructing the forward vector from the
    # Euler and comparing it to the true direction -- not by trusting the formula that produced it.
    for spec in light_plan(AIM, preset):
        fwd = _forward(spec.rotation)
        to = tuple(AIM[i] - spec.position[i] for i in range(3))
        length = math.sqrt(sum(c * c for c in to))
        want = tuple(c / length for c in to)
        for got, expected in zip(fwd, want, strict=True):
            assert got == pytest.approx(expected, abs=1e-6), f"{spec.name} aims wrong"


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_force_pixel_is_on_every_light(preset: str) -> None:
    # Without it a key light silently downgrades to vertex lighting when Unity's pixel-light budget
    # is exceeded -- the rig then works on the author's machine and produces a dark Person on
    # someone else's, with nothing in any response to explain it.
    for spec in light_plan(AIM, preset):
        assert spec.params["renderType"] == "ForcePixel"


def test_lights_are_placed_away_from_the_subject_not_on_it() -> None:
    for spec in light_plan(AIM):
        dist = math.sqrt(sum((spec.position[i] - AIM[i]) ** 2 for i in range(3)))
        assert dist > 0.5, f"{spec.name} is on top of the subject"


def test_the_key_casts_a_shadow_and_the_others_do_not() -> None:
    # A rig where every light casts is a rig with no shadows -- they wash each other out. This is
    # the shape of the rig, not an incidental parameter.
    by_name = {s.name: s for s in light_plan(AIM, "three_point")}
    assert by_name["Key"].params["shadowStrength"] > 0
    assert by_name["Fill"].params["shadowStrength"] == 0
    assert by_name["Rim"].params["shadowStrength"] == 0


def test_the_default_is_the_variant_with_live_evidence() -> None:
    # key_fill is the option real creators often prefer, but three_point is the one bisected live
    # from black-silhouette to lit. Defaulting to the prettier-in-theory option over the proven one
    # would be choosing taste over measurement.
    assert DEFAULT_PRESET == "three_point"
    assert len(THREE_POINT) == 3
    assert len(KEY_FILL) == 2


def test_scale_moves_the_rig_without_changing_its_shape() -> None:
    near = light_plan(AIM, scale=1.0)
    far = light_plan(AIM, scale=2.0)
    for a, b in zip(near, far, strict=True):
        da = math.sqrt(sum((a.position[i] - AIM[i]) ** 2 for i in range(3)))
        db = math.sqrt(sum((b.position[i] - AIM[i]) ** 2 for i in range(3)))
        assert db == pytest.approx(da * 2.0, rel=1e-6)
        # The lighting RATIO must survive: scaling distance but not intensity is the point.
        assert a.params["intensity"] == b.params["intensity"]
        # And it must still aim at the subject from the new distance.
        assert b.rotation == pytest.approx(a.rotation, abs=1e-6)


def test_spot_angle_only_on_spots() -> None:
    for spec in light_plan(AIM):
        assert ("spotAngle" in spec.params) == (spec.params["type"] == "Spot")


def test_a_bad_preset_or_scale_is_refused_loudly() -> None:
    with pytest.raises(ValueError, match="unknown lighting preset"):
        light_plan(AIM, "cinematic")
    with pytest.raises(ValueError, match="scale must be positive"):
        light_plan(AIM, scale=0.0)


def test_lookat_is_exact_for_a_known_direction() -> None:
    # Straight along +X from the origin: yaw 90, no pitch.
    pitch, yaw, roll = lookat_euler((0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
    assert (pitch, yaw, roll) == pytest.approx((0.0, 90.0, 0.0), abs=1e-6)
    # Directly below: pitch looks down 90.
    pitch, yaw, roll = lookat_euler((0.0, 1.0, 0.0), (0.0, 0.0, 0.0))
    assert pitch == pytest.approx(90.0, abs=1e-6)
    assert roll == 0.0
