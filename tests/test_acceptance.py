"""P1-21 LIVE acceptance harness: golden diffs green, black frame auto-fails, drift fails, 20/20."""

from __future__ import annotations

import pytest

from vam_mcp.acceptance import (
    DEFAULT_REQUIRED_STREAK,
    CheckResult,
    FlakinessTracker,
    MockDriftGuard,
    black_frame_guard,
    capture_evidence_guard,
    gate_failed,
    golden_check,
    image_difference,
    luminance_stats,
    vision_soft_gate,
)

LIT = [120.0] * 100  # a normally-lit frame
BLACK = [0.0] * 100  # the black-skin signature
DIM = [5.0] * 100  # technically non-zero but effectively unlit


# --- black-frame / black-skin guard ---------------------------------------------------------------


def test_a_black_frame_auto_fails() -> None:
    # THE P1-21 ACCEPTANCE: a black frame must auto-fail, not pass as "we got an image".
    r = black_frame_guard(BLACK)
    assert not r.passed and "black" in r.reason


def test_a_dim_unlit_frame_fails_too() -> None:
    assert not black_frame_guard(DIM).passed


def test_a_lit_frame_passes() -> None:
    assert black_frame_guard(LIT).passed


def test_no_pixels_is_never_evidence_of_a_render() -> None:
    r = black_frame_guard([])
    assert not r.passed and "no pixels" in r.reason


# --- capture evidence guard: blankFrame must have teeth, not just a doc string --------------------


def test_a_blank_frame_capture_refuses_to_be_graded() -> None:
    # The op returns ok=true (the file WAS written), so nothing upstream fails. This guard is the
    # thing that stops a flat image being read as a valid observation of the scene.
    r = capture_evidence_guard({"path": "Saves/x.jpg", "blankFrame": True})
    assert not r.passed and "NO EVIDENCE" in r.reason


def test_blank_frame_is_read_from_vam_string_booleans() -> None:
    # VaM's SimpleJSON emits quoted booleans, where a naive truth test reads "false" as True.
    assert not capture_evidence_guard({"blankFrame": "true"}).passed
    assert capture_evidence_guard({"blankFrame": "false"}).passed


def test_a_normal_capture_passes_the_evidence_guard() -> None:
    assert capture_evidence_guard({"path": "Saves/x.jpg", "blankFrame": False}).passed


def test_a_missing_content_block_fails_closed() -> None:
    # No report is not evidence of a good capture.
    assert not capture_evidence_guard(None).passed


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


# --- vision soft-gate (flag, never block) ---------------------------------------------------------


def test_the_vision_gate_flags_but_does_not_block() -> None:
    flagged = vision_soft_gate(True, "looks wrong")
    assert not flagged.passed and flagged.blocking is False
    # A flagged advisory alone must NOT fail the gate.
    assert not gate_failed([flagged])


def test_a_blocking_failure_does_fail_the_gate() -> None:
    assert gate_failed([black_frame_guard(BLACK), vision_soft_gate(False)])


def test_a_clean_set_passes_the_gate() -> None:
    assert not gate_failed(
        [black_frame_guard(LIT), golden_check(LIT, LIT), vision_soft_gate(False)]
    )


# --- mock drift -----------------------------------------------------------------------------------


def test_mock_drift_fails_on_a_changed_response() -> None:
    g = MockDriftGuard({"get_param": "0.5", "ping": "ready"})
    r = g.check({"get_param": "0.9", "ping": "ready"})
    assert not r.passed and "changed" in r.reason


def test_mock_drift_fails_on_a_missing_or_new_key() -> None:
    g = MockDriftGuard({"a": 1, "b": 2})
    assert not g.check({"a": 1}).passed  # missing
    assert not g.check({"a": 1, "b": 2, "c": 3}).passed  # new op appeared live


def test_a_matching_mock_passes() -> None:
    g = MockDriftGuard({"a": 1, "b": 2})
    assert g.check({"a": 1, "b": 2}).passed


# --- flakiness N/N --------------------------------------------------------------------------------


def test_twenty_of_twenty_passes() -> None:
    t = FlakinessTracker()
    for _ in range(DEFAULT_REQUIRED_STREAK):
        t.record(True)
    r = t.result()
    assert r.passed and t.streak == DEFAULT_REQUIRED_STREAK


def test_a_single_failure_breaks_the_streak_and_fails() -> None:
    t = FlakinessTracker(required=5)
    for i in range(5):
        t.record(i != 2)  # one failure in the middle
    for _ in range(5):
        t.record(True)  # even a later clean streak cannot erase it
    r = t.result()
    assert not r.passed and t.failures == 1


def test_an_incomplete_run_set_fails() -> None:
    t = FlakinessTracker(required=20)
    for _ in range(19):
        t.record(True)
    r = t.result()
    assert not r.passed and "only 19/20" in r.reason


def test_check_result_defaults_to_blocking() -> None:
    assert CheckResult(True).blocking is True


# --- P1-25: settle-then-reverify (read-back is NOT proof) -----------------------------------------


def test_a_write_that_holds_after_settle_is_applied() -> None:
    from vam_mcp.acceptance import verify_write

    v = verify_write(0.42, 0.42, 0.42)
    assert v.applied and not v.reverted


def test_a_write_that_reads_back_then_reverts_is_reported_as_reverted() -> None:
    # THE P1-25 CASE: the immediate read-back matched exactly, then physics (or a paused
    # AnimationPattern still holding the controller) pulled it back.
    from vam_mcp.acceptance import verify_write

    v = verify_write(0.42, 0.42, 0.10)
    assert not v.applied and v.reverted
    assert "REVERTED" in v.reason


def test_a_write_that_never_took_is_neither_applied_nor_reverted() -> None:
    from vam_mcp.acceptance import verify_write

    v = verify_write(0.42, 0.10, 0.10)
    assert not v.applied and not v.reverted


def test_verify_write_handles_non_numeric_values() -> None:
    from vam_mcp.acceptance import verify_write

    assert verify_write("on", "on", "on").applied
    assert verify_write("on", "on", "off").reverted


# --- P1-30: harness realism ------------------------------------------------------------------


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
        # disappear must use `on`." Clearing this guard on `hidden` was a FALSE NEGATIVE in a guard
        # whose only job is to prevent false confidence -- the panel is still in the shot.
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
        # A mutation that treated the mere PRESENCE of `hidden` as hidden survived until this
        # existed: every other case either omitted the field or set it true, so reading the VALUE
        # was never actually required. "false" is the truthy-string trap in its natural habitat.
        from vam_mcp.acceptance import photobomber_guard

        assert not photobomber_guard(
            [{"id": "Pattern1", "type": "AnimationPattern", "hidden": "false"}]
        ).passed

    def test_a_missing_atom_list_FAILS_CLOSED(self) -> None:
        from vam_mcp.acceptance import photobomber_guard

        assert not photobomber_guard(None).passed


class TestSlowTierMembership:
    """P1-30c: our tiers are checked against the sibling's empirically-measured slow set."""

    def test_every_shared_op_we_publish_is_tiered_SLOW(self) -> None:
        from vam_mcp.core_tools import CORE_TOOLS
        from vam_mcp.errors import SIBLING_MEASURED_SLOW_OPS, OpClass

        # The sibling names ops hyphenated; ours are underscored, so compare on a normal form.
        theirs = {name.replace("-", "_") for name in SIBLING_MEASURED_SLOW_OPS}
        for spec in CORE_TOOLS.values():
            if spec.wire_tool in theirs:
                assert spec.op_class is OpClass.SLOW, (
                    f"{spec.wire_tool} is in the sibling's measured slow set but we tier it "
                    f"{spec.op_class.name}; under-tiering EVICTS an op mid-flight"
                )

    def test_the_camera_op_is_slow_tiered(self) -> None:
        # `camera` has no CORE_TOOLS row (it is a dedicated method), so the loop above cannot see
        # it -- and it was MUTATE until P1-30c. Pinned explicitly for that reason.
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
