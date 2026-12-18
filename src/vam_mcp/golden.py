# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Golden baselines with a tolerance DERIVED from a measured noise floor (P3-33).

WHY A FIXED TOLERANCE DOES NOT WORK, measured rather than argued. Two captures of an UNTOUCHED VaM
scene differ by more than `DEFAULT_GOLDEN_TOLERANCE` (0.02): unfrozen the pairwise diffs ran to
0.0570, and with VaM's own animation freeze on they still ran to 0.0330. A per-pixel breakdown put
100% of that on SUBJECT pixels -- the Person breathes, blinks, and her hair sims -- while BACKGROUND
pixels were stable to 0.001-0.003. So the capture path, which is what a golden diff actually exists
to regression-test, is quiet; the constant is simply being asked to absorb a live subject as well.

Lowering the constant to fit that data is forbidden and would also be wrong in the other direction:
on a genuinely static scene 0.02 is far too LOOSE, hiding real regressions inside a band sized for
a breathing face. The band belongs to the BASELINE, not to the codebase.

THE PARAMETERS ARE FIXED HERE, IN WRITING, BEFORE THE MEASUREMENT THEY WILL BE APPLIED TO -- that
is the whole point of putting them in source rather than choosing them once the numbers are in.

`DEFAULT_GOLDEN_TOLERANCE` is deliberately untouched: it remains the floor-free default for callers
that have not measured anything.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Safety factor on the measured floor. Applied to the floor's MAX, not its mean: the max is already
#: the worst of every pair in the sample, so it is not a number a single bad frame can hide inside.
#: 3 leaves room for an unobserved worse sample without widening the band so far that a real change
#: disappears into it. Chosen on that reasoning, before measuring.
GOLDEN_BAND_K = 3.0

#: A band wider than this admits so much that it is not a check at all (the whole scale is 0-1, and
#: `image_difference` on unrelated frames lands well below 1). A baseline this noisy should be
#: REFUSED rather than quietly blessed with a meaningless band.
MAX_USEFUL_BAND = 0.5


@dataclass(frozen=True)
class GoldenBaseline:
    """A stored reference capture plus the noise floor measured at the moment it was taken.

    The floor travels WITH the baseline because it is a property of that scene and that framing --
    a still environment and a breathing close-up have nothing to say about each other's tolerances.
    """

    samples: list[float]
    floor_diffs: list[float]
    captured_utc: str
    scene: str
    label: str

    @property
    def floor_max(self) -> float:
        return max(self.floor_diffs) if self.floor_diffs else 0.0

    def matches(self, *, label: str, scene: str) -> bool:
        """Is this baseline a golden FOR THIS COMPOSITION?

        A stored baseline is addressed by PATH, so nothing stops one composition's golden being
        loaded by another. That happened: `safety_model_live.json` held a `frozen-head-closeup`
        captured by a different driver, and its consumer compared against it without checking. The
        fields were recorded from the start; what was missing was anyone asking.

        Fails CLOSED on an empty label or scene -- a baseline that cannot say what it is of cannot
        certify anything, and treating "unknown" as "matches" is how a false alarm gets blessed.
        """
        if not self.label or not self.scene:
            return False
        return self.label == label and self.scene == scene


def derive_golden_tolerance(
    floor_diffs: Sequence[float], *, instrument_verified: bool = False
) -> float | None:
    """`GOLDEN_BAND_K` x the worst observed same-scene diff, or None when that cannot be trusted.

    Returns None -- meaning CANNOT-GRADE, never "use a default" -- when:

    * **fewer than two diffs**: one pair is one sample, and a band drawn from it is an anecdote.
    * **a band wider than `MAX_USEFUL_BAND`**: the baseline is too noisy to certify anything.
    * **a floor of exactly zero, with no attestation that the instrument works.**

    THE ZERO CASE IS GENUINELY AMBIGUOUS, and both readings have now been observed on real runs.
    Every capture identical is the signature of a BLIND instrument -- a sampler that read two black
    columns of every frame produced exactly this, and its "0.0 diff" was graded as good news until
    the images were looked at. But a FROZEN INANIMATE subject also produces byte-identical captures,
    measured 2026-07-28, and there the zero is the strongest possible result: the render is exactly
    reproducible, so the honest band is zero-width -- any difference at all is a regression.

    The pixels alone cannot separate those. Only the caller knows whether the capture was
    established as lit and framed, so `instrument_verified` is that attestation, and it defaults to
    FALSE: a caller who has not checked gets the fail-closed refusal.
    """
    diffs = [float(d) for d in floor_diffs]
    if len(diffs) < 2:
        return None
    worst = max(diffs)
    if worst <= 0.0:
        return 0.0 if instrument_verified else None
    band = GOLDEN_BAND_K * worst
    if band > MAX_USEFUL_BAND:
        return None
    return band


def save_baseline(path: str | Path, baseline: GoldenBaseline) -> None:
    """Write a baseline atomically: a half-written golden is worse than a missing one.

    A truncated file would still parse as *a* baseline on the next run and quietly certify against
    whatever survived, so the temp-then-replace is not ceremony.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "samples": list(baseline.samples),
        "floorDiffs": list(baseline.floor_diffs),
        "capturedUtc": baseline.captured_utc,
        "scene": baseline.scene,
        "label": baseline.label,
    }
    tmp = target.with_suffix(target.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    tmp.replace(target)


def load_baseline(path: str | Path) -> GoldenBaseline | None:
    """Read a baseline, or None when there is not a usable one.

    A MALFORMED file returns None rather than raising: the caller's correct response is to capture a
    fresh baseline, and a crash there would make a corrupt file permanently fatal. A baseline with
    no samples is also None -- an empty reference cannot certify anything, and comparing against it
    would pass trivially.
    """
    target = Path(path)
    if not target.exists():
        return None
    try:
        with open(target, encoding="utf-8") as handle:
            raw: Any = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    samples = raw.get("samples")
    if not isinstance(samples, list) or not samples:
        return None
    floor = raw.get("floorDiffs")
    return GoldenBaseline(
        samples=[float(s) for s in samples],
        floor_diffs=[float(d) for d in floor] if isinstance(floor, list) else [],
        captured_utc=str(raw.get("capturedUtc", "")),
        scene=str(raw.get("scene", "")),
        label=str(raw.get("label", "")),
    )
