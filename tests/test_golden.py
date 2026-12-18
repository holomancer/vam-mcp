"""P3-33: the derived golden band, and the three ways it must REFUSE to produce one.

The measurement that forced this: two captures of an untouched VaM scene differ by more than the
fixed 0.02 tolerance (0.057 unfrozen, 0.033 frozen), and 100% of that sits on subject pixels. A band
sized for a breathing face is far too loose for a static scene, and vice versa -- so it belongs to
the baseline, not to the codebase.
"""

from __future__ import annotations

import json
from pathlib import Path

from vam_mcp.golden import (
    GOLDEN_BAND_K,
    MAX_USEFUL_BAND,
    GoldenBaseline,
    derive_golden_tolerance,
    load_baseline,
    save_baseline,
)


def _baseline(**over: object) -> GoldenBaseline:
    fields: dict[str, object] = {
        "samples": [1.0, 2.0, 3.0],
        "floor_diffs": [0.01, 0.02, 0.03],
        "captured_utc": "2026-07-28T00:00:00Z",
        "scene": "Saves/scene/MeshedVR/default.json",
        "label": "head",
    }
    fields.update(over)
    return GoldenBaseline(**fields)  # type: ignore[arg-type]


class TestDerivedBand:
    def test_the_band_is_k_times_the_WORST_observed_diff(self) -> None:
        # The max, not the mean: the max is already the worst of every pair, so a single bad frame
        # cannot hide inside it the way it would inside an average.
        band = derive_golden_tolerance([0.01, 0.02, 0.03])
        assert band is not None
        assert abs(band - GOLDEN_BAND_K * 0.03) < 1e-9

    def test_a_NOISY_baseline_gets_a_WIDER_band_than_a_still_one(self) -> None:
        still = derive_golden_tolerance([0.001, 0.002])
        noisy = derive_golden_tolerance([0.03, 0.033])
        assert still is not None and noisy is not None
        assert noisy > still
        # And the still scene ends up TIGHTER than the fixed constant ever was -- which is the other
        # half of the point: 0.02 hides real regressions on a static scene.
        assert still < 0.02

    def test_ONE_pair_is_not_a_distribution_and_yields_NO_band(self) -> None:
        assert derive_golden_tolerance([0.02]) is None
        assert derive_golden_tolerance([]) is None

    def test_an_UNATTESTED_zero_floor_is_treated_as_a_BLIND_instrument(self) -> None:
        # Exactly the signature of the sampler that read two black columns of every frame and
        # reported 0.0 diffs as good news. Fail CLOSED: a caller who has not checked gets nothing.
        assert derive_golden_tolerance([0.0, 0.0, 0.0]) is None

    def test_an_ATTESTED_zero_floor_becomes_a_ZERO_WIDTH_band(self) -> None:
        # The other real reading of the same number, measured live: a frozen inanimate subject
        # renders byte-identically. There the zero is the STRONGEST result available -- exact
        # reproducibility -- and the honest band is zero-width, not a refusal.
        band = derive_golden_tolerance([0.0, 0.0, 0.0], instrument_verified=True)
        assert band == 0.0

    def test_attestation_does_NOT_rescue_a_single_sample(self) -> None:
        # The zero case is the only thing the attestation unlocks; it is not a general override.
        assert derive_golden_tolerance([0.0], instrument_verified=True) is None
        assert derive_golden_tolerance([0.9, 0.9], instrument_verified=True) is None

    def test_a_baseline_too_NOISY_to_certify_anything_is_refused(self) -> None:
        assert derive_golden_tolerance([MAX_USEFUL_BAND, MAX_USEFUL_BAND]) is None


class TestBaselineStore:
    def test_a_saved_baseline_round_trips(self, tmp_path: Path) -> None:
        path = tmp_path / "golden.json"
        save_baseline(path, _baseline())
        got = load_baseline(path)
        assert got is not None
        assert got.samples == [1.0, 2.0, 3.0]
        assert got.floor_diffs == [0.01, 0.02, 0.03]
        assert got.label == "head"
        assert abs(got.floor_max - 0.03) < 1e-9

    def test_the_FLOOR_travels_with_the_baseline(self, tmp_path: Path) -> None:
        # Without this the band would have to be re-derived from whatever the CURRENT scene happens
        # to be doing, which is not the same measurement at all.
        path = tmp_path / "golden.json"
        save_baseline(path, _baseline(floor_diffs=[0.03, 0.033]))
        got = load_baseline(path)
        assert got is not None
        band = derive_golden_tolerance(got.floor_diffs)
        assert band is not None
        assert abs(band - GOLDEN_BAND_K * 0.033) < 1e-9

    def test_a_MISSING_baseline_is_None_not_an_error(self, tmp_path: Path) -> None:
        assert load_baseline(tmp_path / "nope.json") is None

    def test_a_MALFORMED_baseline_is_None_so_a_corrupt_file_is_not_permanently_fatal(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "golden.json"
        path.write_text("{not json", encoding="utf-8")
        assert load_baseline(path) is None

    def test_an_EMPTY_baseline_cannot_certify_and_is_refused(self, tmp_path: Path) -> None:
        # A comparison against no reference passes trivially, which is worse than having none.
        path = tmp_path / "golden.json"
        path.write_text(json.dumps({"samples": []}), encoding="utf-8")
        assert load_baseline(path) is None

    def test_the_write_is_ATOMIC_so_a_reader_never_sees_a_half_file(self, tmp_path: Path) -> None:
        path = tmp_path / "golden.json"
        save_baseline(path, _baseline())
        save_baseline(path, _baseline(samples=[9.0, 9.0]))
        got = load_baseline(path)
        assert got is not None and got.samples == [9.0, 9.0]
        # The temp file must not survive as litter that a later glob could pick up as a baseline.
        assert not list(tmp_path.glob("*.tmp"))


class TestBaselineIdentity:
    """A golden is only a golden FOR THE COMPOSITION IT WAS CAPTURED UNDER.

    Found live: `Saves/vammcp_golden/safety_model_live.json` carried label `frozen-head-closeup` --
    it was written by a different driver's composition (a frozen Person head close-up) and
    `safety_model_live` loaded it as its own golden without checking. The store RECORDED the label
    all along; no consumer VALIDATED it. Comparing a capture against a baseline of a different
    shot is a false-alarm generator, and false alarms destroy the signal faster than having no
    check.
    """

    def test_a_baseline_MATCHES_its_own_label_and_scene(self) -> None:
        b = _baseline(label="head", scene="Saves/scene/MeshedVR/default.json")
        assert b.matches(label="head", scene="Saves/scene/MeshedVR/default.json")

    def test_a_DIFFERENT_composition_is_refused(self) -> None:
        # The exact live case: right scene, wrong shot.
        b = _baseline(label="frozen-head-closeup", scene="Saves/scene/MeshedVR/default.json")
        assert not b.matches(label="phase1-exit", scene="Saves/scene/MeshedVR/default.json")

    def test_a_DIFFERENT_scene_is_refused_even_with_the_same_label(self) -> None:
        b = _baseline(label="head", scene="Saves/scene/MeshedVR/default.json")
        assert not b.matches(label="head", scene="Saves/scene/Other.json")

    def test_an_UNLABELLED_baseline_is_refused_even_by_an_UNLABELLED_caller(self) -> None:
        # THE FIRST VERSION OF THIS TEST WAS VACUOUS and a mutation proved it: it asked an
        # unlabelled baseline to match label="head", which is False from the equality alone, so
        # deleting the fail-closed guard changed nothing. The guard only bites when the CALLER also
        # has no expectation -- without it, empty == empty would read as a match and certify a
        # baseline that cannot say what it is of.
        b = _baseline(label="", scene="")
        assert not b.matches(label="", scene="")
        assert not b.matches(label="head", scene="Saves/scene/MeshedVR/default.json")
