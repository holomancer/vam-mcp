# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""LIVE acceptance harness policy (P1-21): golden diffs, black-frame guard, drift, flakiness.

The live tier is where "it worked" is *proved* rather than asserted, and the failure modes this
guards are ones that have actually bitten in the sibling project:

* **black-frame / black-skin guard** -- a Person rendered with no real-time light comes out a BLACK
  SILHOUETTE while every API call reports success. A screenshot check that only compares "did we get
  an image" passes that happily, so luminance is checked explicitly and a (near-)black frame
  AUTO-FAILS (SPEC NFR-7 / the black-skin lesson).
* **golden diff** -- a rendered view is compared to a stored golden within a tolerance, so silent
  visual regressions are caught by effect rather than by a success flag.
* **vision soft-gate** -- a model's opinion of a frame FLAGS but never BLOCKS (it is advisory; a
  false negative must not fail the build).
* **mock drift** -- the mock transport is only useful while it still matches real VaM. Recorded
  responses are re-captured against the real thing and any divergence FAILS, so the headless tier
  cannot quietly drift away from reality.
* **flakiness N/N** -- async content-load and scene-load recovery must pass every run, not most
  runs; a single failure in the required streak fails the gate.

Pure policy over INJECTED samples: pixels arrive as plain numeric sequences (the live adapter
decodes an actual screenshot and hands them in), so this whole module runs on hosted CI with no
image library and no VaM. ASCII-only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from vam_mcp.errors import _is_true

#: Below this mean luminance (0-255) a frame is treated as black/unlit -- the black-skin signature.
DEFAULT_MIN_MEAN_LUMINANCE = 12.0
#: A frame whose BRIGHTEST pixel is still this dark rendered nothing at all.
DEFAULT_MIN_PEAK_LUMINANCE = 40.0
#: Max normalized mean-absolute difference (0-1) a golden comparison tolerates.
DEFAULT_GOLDEN_TOLERANCE = 0.02
#: Consecutive passing runs a flakiness-sensitive check must achieve (SPEC: 20/20).
DEFAULT_REQUIRED_STREAK = 20


@dataclass(frozen=True)
class WriteVerdict:
    """The outcome of a settle-then-reverify write (P1-25). ``reverted`` is the dangerous case."""

    applied: bool
    reverted: bool
    reason: str = ""
    settled_value: object = None


def verify_write(
    requested: object, immediate: object, settled: object, *, tol: float = 1e-3
) -> WriteVerdict:
    """Judge a write by its SETTLED value, not its immediate read-back.

    **Read-back is not proof.** A controller write can read back EXACTLY right and then be pulled
    back by physics (a neighbouring controller still pinning the chain), or be held by a *paused*
    AnimationPattern that keeps driving its controller. Both report success at the moment of the
    write and are only visible after a settle. So the caller re-reads after a settle window and
    passes both samples here: matching-then-reverted is reported as ``reverted``, never as applied.
    """
    took = _close(requested, immediate, tol)
    held = _close(requested, settled, tol)
    if held:
        return WriteVerdict(True, False, "applied and held", settled)
    if took:
        return WriteVerdict(
            False,
            True,
            "read back correctly then REVERTED after settle -- a driver (physics chain, paused "
            "AnimationPattern, or another owner) is holding this target",
            settled,
        )
    return WriteVerdict(False, False, "the write never took effect", settled)


def _close(a: object, b: object, tol: float) -> bool:
    try:
        return abs(float(a) - float(b)) <= tol  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(a) == str(b)


@dataclass(frozen=True)
class LuminanceStats:
    mean: float
    peak: float
    samples: int


@dataclass(frozen=True)
class CheckResult:
    """A harness verdict. ``blocking`` False = advisory (the vision gate flags, never fails)."""

    passed: bool
    reason: str = ""
    score: float | None = None
    blocking: bool = True


def luminance_stats(pixels: Sequence[float]) -> LuminanceStats:
    """Mean/peak luminance over an injected greyscale sample (0-255 per pixel)."""
    if not pixels:
        return LuminanceStats(0.0, 0.0, 0)
    return LuminanceStats(sum(pixels) / len(pixels), max(pixels), len(pixels))


def black_frame_guard(
    pixels: Sequence[float],
    *,
    min_mean: float = DEFAULT_MIN_MEAN_LUMINANCE,
    min_peak: float = DEFAULT_MIN_PEAK_LUMINANCE,
) -> CheckResult:
    """AUTO-FAIL a black/unlit frame -- the black-skin failure that reports success everywhere else.

    An EMPTY sample also fails: "no pixels" is never evidence that a render succeeded.
    """
    stats = luminance_stats(pixels)
    if stats.samples == 0:
        return CheckResult(False, "no pixels sampled; a render cannot be verified", 0.0)
    if stats.mean < min_mean:
        return CheckResult(
            False,
            f"frame is effectively black (mean luminance {stats.mean:.1f} < {min_mean}); "
            "the subject is probably unlit (black-skin signature)",
            stats.mean,
        )
    if stats.peak < min_peak:
        return CheckResult(
            False,
            f"frame has no bright pixels (peak {stats.peak:.1f} < {min_peak}); nothing rendered",
            stats.peak,
        )
    return CheckResult(True, "frame is lit", stats.mean)


def capture_evidence_guard(content: Mapping[str, object] | None) -> CheckResult:
    """Refuse to grade a capture the BRIDGE itself flagged as blank.

    ``vam_core_capture`` (mode view) returns ``ok=true`` for a blank frame, and that is correct --
    the file was written, so the op genuinely succeeded. What failed is the EVIDENCE: a backbuffer
    with no luminance variance (minimized or occluded window) tells you nothing about the scene.
    Without this guard the ``blankFrame`` field is advisory only, and an agent that does not happen
    to parse one key treats a flat image as a valid observation -- the same vacuous-measurement trap
    as grading a zero-pixel sample (QA review MAJOR-1).

    Fails CLOSED on a missing/None content block: no report is not evidence of a good capture.
    """
    if not isinstance(content, Mapping):
        return CheckResult(False, "capture returned no content block; nothing to verify", None)
    # VaM's SimpleJSON serializes booleans as QUOTED strings, so bool("false") would be True here.
    if _is_true(content.get("blankFrame")):
        return CheckResult(
            False,
            "the bridge flagged this capture as a blank frame (no luminance variance); "
            "the window was likely minimized or occluded. This is NO EVIDENCE either way -- "
            "do not read it as a dark scene",
            None,
        )
    return CheckResult(True, "capture reports a non-blank frame", None)


#: Atom types that RENDER something in a shot without being the subject (P1-30b). The sibling
#: watched AnimationPattern/AnimationStep draw a visible PINK PANEL and UI canvases photobomb a
#: capture; a live `list_atoms` on VaM's own default scene returns UIButton/UISlider/UIToggle and a
#: PlayerNavigationPanel, so this is not a hypothetical set.
PHOTOBOMB_ATOM_TYPES: frozenset[str] = frozenset(
    {
        "AnimationPattern",
        "AnimationStep",
        "UIButton",
        "UISlider",
        "UIToggle",
        "UIText",
        "PlayerNavigationPanel",
    }
)


def subject_in_frame_guard(report: Mapping[str, object] | None) -> CheckResult:
    """Refuse to grade a golden whose SUBJECT is not in frame (P1-30a).

    The sibling "validated" a strapon belt from a shot that actually showed the skirt's own
    hardware: the op succeeded, the image was fine, and it was evidence of nothing because the
    subject was never framed. A golden diff over such a frame is the same vacuous measurement as
    grading a zero-pixel sample -- and worse, it can PASS, because two wrongly-framed shots agree.

    The observable is the camera op's OWN framing report (`visibleKeyPoints`/`allVisible`), which is
    what the placement code actually computes, rather than a guess made from the pixels.

    Fails CLOSED on a missing report: an unframed claim is not a framed one.
    """
    if not isinstance(report, Mapping):
        return CheckResult(False, "no framing report; cannot confirm the subject is in frame", None)
    visible = report.get("visibleKeyPoints")
    try:
        count = int(str(visible))
    except (TypeError, ValueError):
        count = -1
    if _is_true(report.get("allVisible")):
        return CheckResult(True, "every subject key point is in frame", None)
    if count <= 0:
        return CheckResult(
            False,
            "the subject has NO key points in frame -- this shot is evidence of nothing, "
            "not evidence of a regression",
            None,
        )
    return CheckResult(
        True, f"{count} subject key point(s) in frame (partial framing)", float(count)
    )


def photobomber_guard(atoms: Sequence[Mapping[str, object]] | None) -> CheckResult:
    """Fail a golden shot while a known photobombing atom is still VISIBLE (P1-30b).

    An AnimationPattern draws a pink panel and a UI canvas floats in the view; either one changes
    the pixels without the SUBJECT changing at all, so a golden diff starts reporting regressions
    that are really just furniture -- and false alarms destroy the signal faster than no check.

    Visibility is read from the atom's own `on` field, off the wire, so `_is_true` does the reading
    -- SimpleJSON hands these back as the quoted strings "true"/"false".

    `hidden` deliberately does NOT clear this guard, though it used to. The plugin's own AtomOps.cs
    documents the distinction: ``hidden`` controls whether an atom appears in VaM's atom LIST -- it
    is a selector filter -- while ``on`` controls whether the atom exists in the scene and therefore
    whether it DRAWS. A merely-hidden AnimationPattern is still in the shot, so accepting `hidden`
    was a false negative in a guard whose only purpose is to prevent false confidence.
    """
    if atoms is None:
        return CheckResult(False, "no atom list; cannot confirm photobombers are hidden", None)
    offenders = []
    for atom in atoms:
        if not isinstance(atom, Mapping):
            continue
        if str(atom.get("type")) not in PHOTOBOMB_ATOM_TYPES:
            continue
        # An atom counts as visible unless `on` is explicitly false. An absent `on` means on, which
        # is VaM's default -- and `hidden` says nothing about whether it draws (see the docstring).
        if "on" in atom and not _is_true(atom.get("on")):
            continue
        offenders.append(str(atom.get("id") or atom.get("uid") or "?"))
    if offenders:
        return CheckResult(
            False,
            "hide these before a golden shot -- they render in frame without being the subject: "
            + ", ".join(sorted(offenders)),
            None,
        )
    return CheckResult(True, "no known photobomber is visible", None)


def image_difference(a: Sequence[float], b: Sequence[float]) -> float:
    """Normalized mean absolute difference (0 = identical, 1 = maximally different).

    Raises ``ValueError`` on a size mismatch: comparing differently-shaped frames is a harness bug,
    not a visual regression, and must never be silently scored.
    """
    if len(a) != len(b):
        raise ValueError(f"sample size mismatch: {len(a)} vs {len(b)}")
    if not a:
        return 0.0
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / (len(a) * 255.0)


def golden_check(
    sample: Sequence[float],
    golden: Sequence[float],
    *,
    tolerance: float = DEFAULT_GOLDEN_TOLERANCE,
) -> CheckResult:
    """Compare a render to its golden within ``tolerance`` (also runs the black-frame guard first).

    The black guard runs FIRST because a black frame can otherwise "match" a black golden and pass.
    """
    black = black_frame_guard(sample)
    if not black.passed:
        return black
    try:
        score = image_difference(sample, golden)
    except ValueError as exc:
        return CheckResult(False, str(exc))
    if score > tolerance:
        return CheckResult(False, f"golden diff {score:.4f} exceeds tolerance {tolerance}", score)
    return CheckResult(True, "matches golden", score)


def golden_capture_gate(
    sample: Sequence[float],
    *,
    framing: Mapping[str, object] | None,
    atoms: Sequence[Mapping[str, object]] | None,
    golden: Sequence[float] | None = None,
    tolerance: float = DEFAULT_GOLDEN_TOLERANCE,
) -> list[CheckResult]:
    """Every precondition a capture must meet before its pixels mean anything (P1-30).

    ORDER MATTERS. The two framing checks run BEFORE any pixel comparison, because a golden diff
    over a shot that does not contain its subject can PASS -- two identically wrong frames agree
    perfectly. Grading pixels first would let a framing bug read as a clean run.

    Returns every verdict rather than the first failure, so one run says all of what is wrong.
    """
    results = [
        subject_in_frame_guard(framing),
        photobomber_guard(atoms),
        black_frame_guard(sample),
    ]
    if golden is not None:
        results.append(golden_check(sample, golden, tolerance=tolerance))
    return results


def vision_soft_gate(flagged: bool, note: str = "") -> CheckResult:
    """A model's opinion of a frame: FLAG only, never block (advisory by construction)."""
    if flagged:
        return CheckResult(False, note or "vision model flagged this frame", blocking=False)
    return CheckResult(True, "vision gate clean", blocking=False)


def gate_failed(results: Sequence[CheckResult]) -> bool:
    """True when any BLOCKING check failed; advisory failures never fail the gate."""
    return any((not r.passed) and r.blocking for r in results)


@dataclass
class MockDriftGuard:
    """Fails when the recorded mock responses no longer match real VaM (the mock-drift guard).

    The headless tier's value depends entirely on the mock resembling reality, so a re-capture
    against a live VaM must be diffed and any divergence FAILED -- never merged silently.
    """

    recorded: Mapping[str, object]

    def check(self, live: Mapping[str, object]) -> CheckResult:
        drifted = [k for k in self.recorded if k in live and live[k] != self.recorded[k]]
        missing = [k for k in self.recorded if k not in live]
        added = [k for k in live if k not in self.recorded]
        if drifted or missing or added:
            return CheckResult(
                False,
                f"mock drift: changed={sorted(drifted)} missing={sorted(missing)} "
                f"new={sorted(added)}",
            )
        return CheckResult(True, "mock matches live VaM")


@dataclass
class FlakinessTracker:
    """Requires N consecutive passing runs; ANY failure resets and fails the gate (SPEC 20/20)."""

    required: int = DEFAULT_REQUIRED_STREAK
    _streak: int = field(default=0, init=False)
    _failures: int = field(default=0, init=False)

    @property
    def streak(self) -> int:
        return self._streak

    @property
    def failures(self) -> int:
        return self._failures

    def record(self, passed: bool) -> None:
        if passed:
            self._streak += 1
        else:
            self._streak = 0
            self._failures += 1

    def result(self) -> CheckResult:
        if self._failures:
            return CheckResult(
                False,
                f"{self._failures} failure(s) in the run set; the required "
                f"{self.required}/{self.required} streak was broken",
                float(self._streak),
            )
        if self._streak < self.required:
            return CheckResult(
                False, f"only {self._streak}/{self.required} runs recorded", float(self._streak)
            )
        return CheckResult(True, f"{self._streak}/{self.required} clean", float(self._streak))
