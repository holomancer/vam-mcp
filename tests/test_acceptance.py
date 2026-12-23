"""Live acceptance harness: golden diffs green, black frame auto-fails, bad framing fails."""

from __future__ import annotations

import pytest

from vam_mcp.acceptance import (
    CheckResult,
    black_frame_guard,
    gate_failed,
    golden_check,
    image_difference,
    luminance_stats,
)

LIT = [120.0] * 100  # a normally-lit frame
BLACK = [0.0] * 100  # the black-skin signature
DIM = [5.0] * 100  # technically non-zero but effectively unlit


# --- black-frame / black-skin guard ---------------------------------------------------------------


def test_a_black_frame_auto_fails() -> None:
    # A black frame must auto-fail, not pass as "we got an image".
    r = black_frame_guard(BLACK)
    assert not r.passed and "black" in r.reason


def test_a_dim_unlit_frame_fails_too() -> None:
    assert not black_frame_guard(DIM).passed


def test_a_lit_frame_passes() -> None:
    assert black_frame_guard(LIT).passed


def test_no_pixels_is_never_evidence_of_a_render() -> None:
    r = black_frame_guard([])
    assert not r.passed and "no pixels" in r.reason


def test_a_frame_with_no_bright_pixels_fails_on_peak() -> None:
    # Mean is fine but nothing is actually bright -> nothing rendered.
    mostly_mid = [20.0] * 100
    r = black_frame_guard(mostly_mid, min_mean=10.0, min_peak=40.0)
    assert not r.passed and "bright" in r.reason


def test_luminance_stats_are_reported() -> None:
    s = luminance_stats([0.0, 100.0, 200.0])
    assert s.samples == 3 and s.peak == 200.0 and s.mean == pytest.approx(100.0)


# --- golden diff ----------------------------------------------------------------------------------


def test_identical_frames_match_the_golden() -> None:
    r = golden_check(LIT, LIT)
    assert r.passed and r.score == pytest.approx(0.0)


def test_a_small_change_stays_within_tolerance() -> None:
    slightly = [121.0] * 100  # ~0.4% of the 255 range
    assert golden_check(slightly, LIT).passed


def test_a_large_change_fails_the_golden() -> None:
    r = golden_check([250.0] * 100, LIT)
    assert not r.passed and "tolerance" in r.reason


def test_a_black_frame_cannot_pass_by_matching_a_black_golden() -> None:
    # Without the black guard running FIRST, black-vs-black would score a perfect match.
    r = golden_check(BLACK, BLACK)
    assert not r.passed and "black" in r.reason


def test_a_size_mismatch_is_a_harness_error_not_a_score() -> None:
    with pytest.raises(ValueError):
        image_difference([1.0, 2.0], [1.0])
    r = golden_check(LIT, [120.0] * 50)
    assert not r.passed and "mismatch" in r.reason


def test_image_difference_is_normalized() -> None:
    assert image_difference([0.0], [255.0]) == pytest.approx(1.0)
    assert image_difference([], []) == 0.0


# --- the gate ------------------------------------------------------------------------------------


def test_an_advisory_failure_does_not_fail_the_gate() -> None:
    assert not gate_failed([CheckResult(False, "looks wrong", blocking=False)])


def test_a_blocking_failure_does_fail_the_gate() -> None:
    assert gate_failed([black_frame_guard(BLACK)])


def test_a_clean_set_passes_the_gate() -> None:
    assert not gate_failed([black_frame_guard(LIT), golden_check(LIT, LIT)])


def test_check_result_defaults_to_blocking() -> None:
    assert CheckResult(True).blocking is True


# --- harness realism -------------------------------------------------------------------------


class TestSubjectInFrame:
    """A golden over an unframed shot is a vacuous measurement that can PASS."""

    def test_a_missing_framing_report_FAILS_CLOSED(self) -> None:
        from vam_mcp.acceptance import subject_in_frame_guard

        assert not subject_in_frame_guard(None).passed

    def test_zero_visible_key_points_is_NO_EVIDENCE(self) -> None:
        from vam_mcp.acceptance import subject_in_frame_guard

        result = subject_in_frame_guard({"visibleKeyPoints": "0", "allVisible": "false"})
        assert not result.passed
        assert "evidence of nothing" in result.reason

    def test_a_fully_framed_subject_PASSES(self) -> None:
        # The other direction of the gate: a guard that only ever fails would be dropped.
        from vam_mcp.acceptance import subject_in_frame_guard

        # Quoted strings, because that is how SimpleJSON hands booleans off the wire.
        assert subject_in_frame_guard({"visibleKeyPoints": "6", "allVisible": "true"}).passed

    def test_PARTIAL_framing_passes_but_is_reported(self) -> None:
        from vam_mcp.acceptance import subject_in_frame_guard

        result = subject_in_frame_guard({"visibleKeyPoints": "2", "allVisible": "false"})
        assert result.passed and result.score == 2.0


class TestPhotobombers:
    """Furniture that renders in frame turns a golden diff into a false-alarm generator."""

    def test_a_VISIBLE_photobomber_is_named(self) -> None:
        from vam_mcp.acceptance import photobomber_guard

        result = photobomber_guard(
            [{"id": "Girl", "type": "Person"}, {"id": "Pattern1", "type": "AnimationPattern"}]
        )
        assert not result.passed
        assert "Pattern1" in result.reason  # named, so it can actually be acted on

    def test_a_photobomber_that_is_merely_HIDDEN_still_counts_as_VISIBLE(self) -> None:
        # `hidden` is VaM's atom-LIST filter, not a renderer toggle. The plugin's own AtomOps.cs
        # says so in as many words: "`hidden` = does it appear in VaM's atom list. `on` = does it
        # exist in the scene, and therefore whether it draws. An agent wanting something to
        # disappear must use `on`." Clearing this guard on `hidden` would be a FALSE NEGATIVE in a
        # guard whose only job is to prevent false confidence -- the panel is still in the shot.
        from vam_mcp.acceptance import photobomber_guard

        result = photobomber_guard(
            [{"id": "Pattern1", "type": "AnimationPattern", "hidden": "true"}]
        )
        assert not result.passed
        assert "Pattern1" in result.reason

    def test_an_atom_turned_OFF_is_fine(self) -> None:
        from vam_mcp.acceptance import photobomber_guard

        assert photobomber_guard([{"id": "B", "type": "UIButton", "on": "false"}]).passed

    def test_a_photobomber_with_NO_state_fields_counts_as_VISIBLE(self) -> None:
        # VaM's default is on-and-not-hidden, so absent fields must not be read as "hidden".
        from vam_mcp.acceptance import photobomber_guard

        assert not photobomber_guard([{"id": "B", "type": "UIButton"}]).passed

    def test_the_real_default_scene_UI_atoms_are_the_ones_caught(self) -> None:
        # Grounded in a live `list_atoms` against VaM's own default scene, which really does return
        # UISlider/UIToggle/UIButton and a PlayerNavigationPanel alongside the Person.
        from vam_mcp.acceptance import photobomber_guard

        result = photobomber_guard(
            [
                {"id": "Girl", "type": "Person"},
                {"id": "3PointLightSetup/LightBackIntensity", "type": "UISlider"},
                {"id": "PlayerNavigationPanel", "type": "PlayerNavigationPanel"},
            ]
        )
        assert not result.passed
        assert "Girl" not in result.reason  # the SUBJECT is never a photobomber

    def test_an_EXPLICIT_hidden_false_is_still_VISIBLE(self) -> None:
        # A mutation that treated the mere PRESENCE of `hidden` as hidden would pass every other
        # case: they either omit the field or set it true, so only this one requires reading the
        # VALUE. "false" is the truthy-string trap in its natural habitat.
        from vam_mcp.acceptance import photobomber_guard

        assert not photobomber_guard(
            [{"id": "Pattern1", "type": "AnimationPattern", "hidden": "false"}]
        ).passed

    def test_a_missing_atom_list_FAILS_CLOSED(self) -> None:
        from vam_mcp.acceptance import photobomber_guard

        assert not photobomber_guard(None).passed


class TestSlowTierMembership:
    """Our tiers are checked against the reference list of slow ops (`REFERENCE_SLOW_OPS`)."""

    def test_every_shared_op_we_publish_is_tiered_SLOW(self) -> None:
        from vam_mcp.core_tools import CORE_TOOLS
        from vam_mcp.errors import REFERENCE_SLOW_OPS, OpClass

        # The list names ops hyphenated; ours are underscored, so compare on a normal form.
        slow = {name.replace("-", "_") for name in REFERENCE_SLOW_OPS}
        for spec in CORE_TOOLS.values():
            if spec.wire_tool in slow:
                assert spec.op_class is OpClass.SLOW, (
                    f"{spec.wire_tool} is on the slow list but we tier it "
                    f"{spec.op_class.name}; under-tiering EVICTS an op mid-flight"
                )

    def test_the_camera_op_is_slow_tiered(self) -> None:
        # `camera` has no CORE_TOOLS row (it is a dedicated method), so the loop above cannot see
        # it. Pinned explicitly so it cannot slip to a faster tier.
        import inspect

        from vam_mcp.core_tools import CoreDispatcher

        source = inspect.getsource(CoreDispatcher.camera)
        assert 'wire_tool="camera"' in source
        assert "op_class=OpClass.SLOW" in source


class TestGoldenCaptureGate:
    """The composition: framing is settled BEFORE any pixel is compared."""

    GOOD_FRAMING = {"visibleKeyPoints": "6", "allVisible": "true"}
    CLEAN_ATOMS = [{"id": "Girl", "type": "Person"}]

    def test_an_UNFRAMED_shot_fails_even_when_the_pixels_MATCH_the_golden(self) -> None:
        # The trap this exists for: two identically mis-framed shots agree perfectly, so a golden
        # diff alone reports a clean run. Same pixels both sides, and it must still fail.
        from vam_mcp.acceptance import gate_failed, golden_capture_gate

        pixels = [120.0] * 64
        results = golden_capture_gate(
            pixels,
            framing={"visibleKeyPoints": "0", "allVisible": "false"},
            atoms=self.CLEAN_ATOMS,
            golden=pixels,
        )
        assert gate_failed(results)

    def test_a_PHOTOBOMBED_shot_fails_even_when_the_pixels_match(self) -> None:
        from vam_mcp.acceptance import gate_failed, golden_capture_gate

        pixels = [120.0] * 64
        results = golden_capture_gate(
            pixels,
            framing=self.GOOD_FRAMING,
            atoms=[*self.CLEAN_ATOMS, {"id": "P1", "type": "AnimationPattern"}],
            golden=pixels,
        )
        assert gate_failed(results)

    def test_a_GOOD_capture_passes_every_guard(self) -> None:
        # The direction that keeps the gate usable: if it could never pass, it would be turned off.
        from vam_mcp.acceptance import gate_failed, golden_capture_gate

        pixels = [120.0] * 64
        results = golden_capture_gate(
            pixels, framing=self.GOOD_FRAMING, atoms=self.CLEAN_ATOMS, golden=pixels
        )
        assert not gate_failed(results)
        assert len(results) == 4  # subject, photobomb, black, golden

    def test_the_golden_comparison_is_OPTIONAL(self) -> None:
        # A live capture with no stored golden still gets its framing and black-frame guards.
        from vam_mcp.acceptance import golden_capture_gate

        results = golden_capture_gate(
            [120.0] * 64, framing=self.GOOD_FRAMING, atoms=self.CLEAN_ATOMS
        )
        assert len(results) == 3
