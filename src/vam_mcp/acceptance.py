# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""LIVE acceptance harness policy: black-frame guard, framing and photobombers.

The live tier is where "it worked" is *proved* rather than asserted. It guards against these
failures:

* **black-frame / black-skin guard** -- a Person rendered with no real-time light comes out a BLACK
  SILHOUETTE while every API call reports success. A screenshot check that only compares "did we get
  an image" passes that happily, so luminance is checked explicitly and a (near-)black frame
  AUTO-FAILS.

Pure policy over INJECTED samples: pixels arrive as plain numeric sequences (the live adapter
decodes an actual screenshot and hands them in), so this whole module runs on hosted CI with no
image library and no VaM. ASCII-only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from vam_mcp.errors import _is_true

#: Below this mean luminance (0-255) a frame is treated as black/unlit -- the black-skin signature.
DEFAULT_MIN_MEAN_LUMINANCE = 12.0
#: A frame whose BRIGHTEST pixel is still this dark rendered nothing at all.
DEFAULT_MIN_PEAK_LUMINANCE = 40.0


@dataclass(frozen=True)
class LuminanceStats:
    mean: float
    peak: float
    samples: int


@dataclass(frozen=True)
class CheckResult:
    """A harness verdict. ``blocking`` False = advisory: it flags, never fails."""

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


#: Atom types that RENDER something in a shot without being the subject. A watched
#: AnimationPattern/AnimationStep draws a visible PINK PANEL and UI canvases photobomb a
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
    """Refuse to grade a capture whose SUBJECT is not in frame.

    A strapon belt could be "validated" from a shot that actually showed the skirt's own
    hardware: the op succeeded, the image was fine, and it was evidence of nothing because the
    subject was never framed. Grading such a frame is the same vacuous measurement as grading a
    zero-pixel sample.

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
    """Fail a shot while a known photobombing atom is still VISIBLE.

    An AnimationPattern draws a pink panel and a UI canvas floats in the view; either one changes
    the pixels without the SUBJECT changing at all, so what the shot seems to show may be only
    furniture.

    Visibility is read from the atom's own `on` field, off the wire, so `_is_true` does the reading
    -- SimpleJSON hands these back as the quoted strings "true"/"false".

    `hidden` deliberately does NOT clear this guard. The plugin's own AtomOps.cs
    documents the distinction: ``hidden`` controls whether an atom appears in VaM's atom LIST -- it
    is a selector filter -- while ``on`` controls whether the atom exists in the scene and therefore
    whether it DRAWS. A merely-hidden AnimationPattern is still in the shot, so accepting `hidden`
    would be a false negative in a guard whose only purpose is to prevent false confidence.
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
            "hide these before the shot -- they render in frame without being the subject: "
            + ", ".join(sorted(offenders)),
            None,
        )
    return CheckResult(True, "no known photobomber is visible", None)


def capture_gate(
    sample: Sequence[float],
    *,
    framing: Mapping[str, object] | None,
    atoms: Sequence[Mapping[str, object]] | None,
) -> list[CheckResult]:
    """Every precondition a capture must meet before its pixels mean anything.

    Returns every verdict rather than the first failure, so one run says all of what is wrong.
    """
    return [
        subject_in_frame_guard(framing),
        photobomber_guard(atoms),
        black_frame_guard(sample),
    ]


def gate_failed(results: Sequence[CheckResult]) -> bool:
    """True when any BLOCKING check failed; advisory failures never fail the gate."""
    return any((not r.passed) and r.blocking for r in results)
