# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Watching a value over time.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.tools.record import ToolRecord
from vam_mcp.tools.schema_parts import (
    _O_BOOL,
    _O_INT,
    _O_NUM,
    _O_STR,
    _O_XYZ,
    _VEC3,
    ENGAGEMENT_WINDOW_OUTPUT,
    _out,
)

#: Shared by both temporal tools: the SOURCE selection is identical, only the question differs.
_SAMPLE_SOURCE_PROPS: dict[str, Any] = {
    "atom": {"type": "string", "description": "Atom uid holding the value"},
    "storable": {"type": "string", "description": "Storable id (with 'param', for a float param)"},
    "param": {"type": "string", "description": "Float param name to sample"},
    "bodyPartA": {
        "type": "string",
        "description": (
            "Instead of a param: sample the DISTANCE between two body parts. This is the "
            "contact-geometry question -- a gap that swings cannot be judged from one reading."
        ),
    },
    "bodyPartB": {"type": "string", "description": "The second body part."},
    "atomB": {"type": "string", "description": "Atom of bodyPartB (defaults to 'atom')."},
    "seconds": {
        "type": "number",
        "description": "Window length (default 3, capped at 20 -- it holds the serial lane).",
    },
    "hz": {"type": "number", "description": "Samples per second (default 20, max 90)."},
    "clock": {
        "type": "string",
        "enum": ["real", "sim"],
        "description": (
            "'real' (default) counts seconds on the wall clock; 'sim' counts SIMULATED seconds, "
            "which fall behind when VaM renders slowly (unfocused). Physics settles in sim time; "
            "check physicsSpeed in the reply."
        ),
    },
}


#: Task 13 (spec 10): one engagement READING, as EngagementOps.MeasureEngagement writes it; it
#: reaches an agent as `sample`'s `last` (metric engagement). Nothing in it is required: a clamped
#: reading has no depth fields, a caller-chosen landmark no canal or angleDeg.
#: tests/test_typed_output.py checks the keys and types against the C#.
ENGAGEMENT_READING_OUTPUT = _out(
    shaft=_out(
        base=_O_XYZ,
        up=_O_XYZ,
        tip=_O_XYZ,
        length=_O_NUM,
        radius=_O_NUM,
        segments={"type": "array", "items": _O_XYZ},
    ),
    opening=_out(kind=_O_STR, landmark=_O_STR, position=_O_XYZ, canal=_O_XYZ),
    alongShaft=_O_NUM,
    depth=_O_NUM,
    depthNorm=_O_NUM,
    lateral=_O_NUM,
    angleDeg=_O_NUM,
    captureRadius=_O_NUM,
    engaged=_O_BOOL,
    clamped=_O_STR,
    ladder={"type": "array", "items": _out(name=_O_STR, active=_O_BOOL)},
    ladderMissing={"type": "array", "items": _O_STR},
    ladderMeans=_O_STR,
    formula=_O_STR,
)


#: sample / wait_until_stable / wait_until share the sampler's reply (SamplingOps.cs).
#: watch_hold's reply (HoldOps.cs). Its shared fields (source, frames, tolerance, unreadableReads,
#: meansWhat) have the sampler's shapes, so vam_core_watch publishes one union every mode's reply
#: satisfies (tools/merges.py union_output). lastValue is a number or {x,y,z}: left untyped.
_WATCH_HOLD_OUTPUT = _out(
    source=_O_STR,
    frames=_O_INT,
    unreadableReads=_O_INT,
    badFrames=_O_INT,
    firstBadFrame=_O_INT,
    worstDrift=_O_NUM,
    tolerance=_O_NUM,
    held=_O_BOOL,
    meansWhat=_O_STR,
)


_SAMPLE_OUTPUT = _out(
    source=_O_STR,
    samples=_O_INT,
    seconds=_O_NUM,
    frames=_O_INT,
    clock=_O_STR,
    simSeconds=_O_NUM,
    focused=_O_BOOL,
    realCapReached=_O_BOOL,
    physicsSpeed=_O_NUM,
    fps=_O_NUM,
    simWarning=_O_STR,
    hzRequested=_O_NUM,
    achievedHz=_O_NUM,
    rateWarning=_O_STR,
    unreadableReads=_O_INT,
    min=_O_NUM,
    max=_O_NUM,
    mean=_O_NUM,
    stdDev=_O_NUM,
    range=_O_NUM,
    first=_O_NUM,
    # A number for a scalar sample; the FULL reading (an object) for metric 'engagement' -- typing
    # it as a number turned every engagement window into an error (review of P1-1 c, 2026-11-12).
    # Task 13: the reading's own fields are typed too (they reached the agent as quoted strings).
    last={**ENGAGEMENT_READING_OUTPUT, "type": ["number", "object"]},
    mode=_O_STR,
    window=ENGAGEMENT_WINDOW_OUTPUT,
    netChange=_O_NUM,
    noiseFloor=_O_NUM,
    secondsToStable=_O_NUM,
    stable=_O_BOOL,
    judged=_O_BOOL,
    tolerance=_O_NUM,
    settleWindow=_O_NUM,
    cappedTo=_O_NUM,
    timedOut=_O_BOOL,
    condition=_O_STR,
    met=_O_BOOL,
    reachedValue=_O_NUM,
    secondsToMet=_O_NUM,
    meansWhat=_O_STR,
)


#: P1-14 (a), D-039: the engagement metric's arguments -- sample ONLY, never the wait tools (the
#: window is many readings, not one scalar to wait on). The bridge runs EngagementOps' window.
_ENGAGEMENT_METRIC_PROPS: dict[str, Any] = {
    "metric": {
        "type": "string",
        "enum": ["engagement"],
        "description": (
            "Instead of a param or a distance: is the male in the opening, by "
            "ToySerialController's formula on VaM's own landmarks. atom = the male (the shaft), "
            "atomB = the receiver. Reports % engaged, pull-out count (debounced), min/max depth, "
            "depth at each stroke reversal, seconds per native trigger, and the last full reading "
            "(depth, lateral, angle)."
        ),
    },
    "opening": {
        "type": "string",
        "enum": ["vagina", "mouth"],
        "description": "metric engagement: which of the receiver's openings (default vagina).",
    },
    "landmark": {
        "type": "string",
        "description": (
            "metric engagement, instead of 'opening': a receiver body part (list_body_parts) used "
            "as the opening, e.g. for anal. Reported as caller-chosen; no canal angle or ladder."
        ),
    },
    "captureRadius": {
        "type": "number",
        "minimum": 0,
        "description": "metric engagement: engaged when lateral <= this (m); default shaft radius.",
    },
    "debounceSeconds": {
        "type": "number",
        "minimum": 0,
        "description": (
            "metric engagement: a drop-out shorter than this is a flicker, not a pull-out "
            "(default 0.15)."
        ),
    },
    "reversalMin": {
        "type": "number",
        "exclusiveMinimum": 0,
        "description": "metric engagement: depth change (m) that is a stroke reversal (0.003).",
    },
}


_SAMPLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **_SAMPLE_SOURCE_PROPS,
        **_ENGAGEMENT_METRIC_PROPS,
        "noiseFloor": {
            "type": "number",
            "description": (
                "A range at or below this is JITTER, reported as STILL rather than moving or "
                "oscillating (default 1e-5 in the value's own units: 10 um for a distance). Set it "
                "for other units, e.g. degrees."
            ),
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_WAIT_STABLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **_SAMPLE_SOURCE_PROPS,
        "tolerance": {
            "type": "number",
            "description": (
                "REQUIRED. Stable means the PEAK-TO-PEAK range over a trailing window is within "
                "this. Peak-to-peak, not a standard deviation: an oscillation with a steady mean "
                "has a small mean-error and a large swing, and the swing is what makes a single "
                "reading unreliable."
            ),
        },
        "settleWindow": {
            "type": "number",
            "description": (
                "Trailing window judged for stability, seconds (default 0.75). The whole window "
                "must ELAPSE under observation before 'stable' can be reported, so the earliest "
                "possible answer is one window after the call."
            ),
        },
    },
    "required": ["atom", "tolerance"],
    "additionalProperties": False,
}


_WAIT_UNTIL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **_SAMPLE_SOURCE_PROPS,
        "op": {
            "type": "string",
            "enum": ["lt", "le", "gt", "ge"],
            "description": "How the value must compare to 'value': <, <=, >, >=.",
        },
        "value": {"type": "number", "description": "The threshold."},
        "seconds": {
            "type": "number",
            "description": "Give up after this long (default 10, capped at 20).",
        },
    },
    "required": ["atom", "op", "value"],
    "additionalProperties": False,
}


_WATCH_HOLD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid"},
        "controller": {
            "type": "string",
            "description": "Watch this controller's WORLD POSITION (e.g. lHandControl).",
        },
        "storable": {"type": "string", "description": "Or a float param: its storable..."},
        "param": {"type": "string", "description": "...and its name."},
        "expected": {
            "description": "What you wrote: {x,y,z} for a controller, a number for a param.",
            "oneOf": [{"type": "number"}, _VEC3],
        },
        "tolerance": {"type": "number", "description": "Max allowed drift (m, or param units)."},
        "frames": {"type": "integer", "description": "Frames to watch (default 30, max 600)."},
    },
    "required": ["atom", "expected", "tolerance"],
    "additionalProperties": False,
}


#: Spec 2026-11-20 frame-stats: a start/status/stop collector inside VaM.
_FRAMES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["start", "status", "stop"]},
        "hitchMs": {
            "type": "number",
            "exclusiveMinimum": 0,
            "description": "start: a frame longer than this counts as a hitch (default 50).",
        },
        "maxSeconds": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 1200,
            "description": "start: the run stops itself after this many seconds (default 300).",
        },
        "segments": {
            "type": "object",
            "description": (
                "start: split the run where a plugin marks its own sections -- for MacGruber's "
                "Benchmark: atom 'BenchmarkCtrl' (seen live), storable "
                "'plugin#0_MacGruber.Benchmark', startParam 'StartScene', endAction 'EndScene'. "
                "Each section gets its own figures."
            ),
            "properties": {
                "atom": {"type": "string"},
                "storable": {"type": "string"},
                "startParam": {"type": "string"},
                "endAction": {"type": "string"},
            },
            "required": ["atom", "storable", "startParam", "endAction"],
            "additionalProperties": False,
        },
        # G-036 (spec 2026-11-27 frame-trace): the raw per-frame pose series, written as CSV.
        "trace": {
            "type": "object",
            "description": (
                "start: also record, at the end of every rendered frame, the world pose of source "
                "and target to a CSV the hub names (reply: trace.absolutePath; maxSeconds <= 300). "
                "Each is a VR device ('[CameraRig]:LeftHand', ':Tracker1'), a rigidbody "
                "('Person:hip' = the BODY) or a controller ('Person:hipControl' = the handle)."
            ),
            "properties": {
                "source": {"type": "string", "minLength": 1, "maxLength": 256},
                "target": {"type": "string", "minLength": 1, "maxLength": 256},
            },
            "required": ["source", "target"],
            "additionalProperties": False,
        },
    },
    "required": ["mode"],
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The sampling tools' records, in this file's order."""
    # Imported here, not at module level: core_tools imports this module while it
    # is being built, and every name below already exists by then (its loader runs
    # last). A module-level import would make importing this file first circular.
    from vam_mcp.core_tools import (
        CORE_PROVIDER_ID,
        CoreToolSpec,
    )
    from vam_mcp.errors import (
        OpClass,
    )
    from vam_mcp.models import (
        PermissionClass,
        ProviderKind,
        ToolDefinition,
    )

    out: list[ToolRecord] = []

    # --- vam_core_sample -------------------------------------------------------------------------
    # P3-43. READ-ONLY BY CONSTRUCTION, and the declaration here is one of three independent
    # proofs -- the others being `source_lint`'s ban on VaM's audio mutators across the whole
    # plugin, and the C# tier's mutation-recording stubs asserting nothing was touched.
    #
    # `audio_gated=False` is CORRECT and is not an omission: `audio_gated` runs the audio routing,
    # which judges a WRITE to an audio target. A read has no target and no direction to judge, and
    # `CoreToolSpec.__post_init__` in fact REFUSES `audio_gated` without `writes=True`. The
    # guardrail exists to stop OUTPUT; this op produces none.
    #
    # OpClass.READ rather than SLOW: it walks one atom's audio sources plus the scene clip
    # registry, both bounded, with no frame waits.
    # P4-17. THE SIBLING OF get_transform: handles vs ANATOMY. `transform` reads a
    # FreeControllerV3, which sits at a JOINT CENTRE; nothing in this surface could read where a
    # body part actually is. Measured live, that gap produced a confidently-wrong result -- two
    # handles 2mm apart while the bodies were 784mm apart, on a scene with a scale-4.94 atom.
    #
    # NOT AN ERGONOMIC WRAPPER, which is the bar for adding a tool here: it exposes a VaM data
    # surface (`Atom.linkableRigidbodies`) with no representation at all today, and its absence
    # produces SILENTLY WRONG output rather than inconvenience.
    #
    # READ-class and cheap: one bounded array walk, no frame waits, no mutation. `near` makes it the
    # contact-geometry query ("what body part is at this point, and how far") rather than a dump.
    # P4-22. TEMPORAL PRIMITIVES -- the highest-value gap a live session reported, and the reason is
    # that a SINGLE-SHOT read of a physics system is inherently unreliable. Two wrong conclusions
    # came from exactly that: a 16s point sample called slow convergence "no engagement", and a
    # value read once while swinging +/-1.3cm gave a different answer every time.
    #
    # TWO TOOLS OVER ONE WIRE OP, the scene_play/scene_stop pattern: "what is this DOING" and "tell
    # me when it has STOPPED" are different questions and a caller must never be unsure which it
    # asked. `fixed_args` pins the mode so the caller cannot get it wrong.
    #
    # SLOW + slow_read: multi-frame by construction, mutates nothing. It HOLDS the serial lane for
    # its whole duration, which is why the plugin caps it at 20s.
    spec = CoreToolSpec(
        "vam_core_sample",
        "sample",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=(
            "storable",
            "param",
            "bodyPartA",
            "bodyPartB",
            "atomB",
            "seconds",
            "hz",
            "noiseFloor",
            "clock",
            # P1-14 (a), D-039: the engagement reading is a METRIC of sample, not a tool of its own.
            # atom = the male, atomB = the receiver; the bridge runs the engagement window.
            "metric",
            "opening",
            "landmark",
            "captureRadius",
            "debounceSeconds",
            "reversalMin",
        ),
        slow_read=True,
        fixed_args={"untilStable": "false"},
    )
    definition = ToolDefinition(
        name="vam_core_sample",
        title="Sample a value over time",
        description=(
            "Watch a float param, the DISTANCE between two body parts, or penetration "
            "(metric 'engagement') over a window: min/max/mean/range plus what it MEANS "
            "(settled, oscillating, still moving). USE THIS INSTEAD OF A SINGLE READ on "
            "anything physics-driven: one number cannot tell 'settled' from 'swinging "
            "through'. Reads MID-frame; to check a write survives the frame, use watch_hold."
        ),
        input_schema=_SAMPLE_SCHEMA,
        output_schema=_SAMPLE_OUTPUT,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_wait_until_stable --------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_wait_until_stable",
        "sample",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom", "tolerance"),
        optional=(
            "storable",
            "param",
            "bodyPartA",
            "bodyPartB",
            "atomB",
            "seconds",
            "hz",
            "settleWindow",
            "clock",
        ),
        slow_read=True,
        fixed_args={"untilStable": "true"},
    )
    definition = ToolDefinition(
        name="vam_core_wait_until_stable",
        title="Wait until a value stops moving",
        description=(
            "Block until a float param, or the distance between two body parts, stops changing "
            "-- peak-to-peak within 'tolerance' over a trailing window -- then report. Returns "
            "EARLY once settled. If it never settles you get timedOut=true and are told not to "
            "treat the last reading as the value. Use before concluding anything from a "
            "measurement after a change."
        ),
        input_schema=_WAIT_STABLE_SCHEMA,
        output_schema=_SAMPLE_OUTPUT,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_wait_until ---------------------------------------------------------------------
    # P6-02: "hold until this value REACHES a threshold, or time out" -- the third question over the
    # sampler, after "what is it doing" and "has it stopped". Same machinery and the same rule that
    # a window with no readable sample is indeterminate, never a zero.
    spec = CoreToolSpec(
        "vam_core_wait_until",
        "sample",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom", "op", "value"),
        optional=(
            "storable",
            "param",
            "bodyPartA",
            "bodyPartB",
            "atomB",
            "seconds",
            "hz",
            "clock",
        ),
        slow_read=True,
        fixed_args={"untilStable": "false", "mode": "until"},
    )
    definition = ToolDefinition(
        name="vam_core_wait_until",
        title="Wait until a value reaches a threshold",
        description=(
            "Block until a float param, or the distance between two body parts, satisfies "
            "op/value (e.g. ge 0.05), then return EARLY with the value actually reached. If "
            "it never does: met=false, timedOut=true, and the last reading. A window with no "
            "readable sample is an error, never a zero."
        ),
        input_schema=_WAIT_UNTIL_SCHEMA,
        output_schema=_SAMPLE_OUTPUT,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_watch_hold ---------------------------------------------------------------------
    # P6-03: "did my write HOLD to the rendered frame?" -- read at END of frame, after animation,
    # IK and LateUpdate, for N frames; a count of bad frames, never an average.
    spec = CoreToolSpec(
        "vam_core_watch_hold",
        "sample",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom", "expected", "tolerance"),
        optional=("controller", "storable", "param", "frames"),
        slow_read=True,
        fixed_args={"untilStable": "false", "mode": "hold"},
    )
    definition = ToolDefinition(
        name="vam_core_watch_hold",
        title="Check a write holds to the rendered frame",
        description=(
            "After set_transform/set_param: watch the target at END of frame (after "
            "animation, IK, physics springs) for N frames and report badFrames, worstDrift "
            "and held. A write can read back correctly mid-frame and be overwritten before it "
            "is drawn; this is the check that sees it. One bad frame means held=false."
        ),
        input_schema=_WATCH_HOLD_SCHEMA,
        output_schema=_WATCH_HOLD_OUTPUT,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_frames ------------------------------------------------------------------------
    # Spec 2026-11-20 frame-stats: collects per rendered frame INSIDE VaM, off the serial lane, for
    # up to 20 minutes. MUTATE like vam_core_motion (a run binds VaM, and segments hook another
    # plugin's callbacks); status is a read; any session may stop it; a lease release ends it.
    spec = CoreToolSpec(
        "vam_core_frames",
        "frames",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("mode",),
        optional=("hitchMs", "maxSeconds", "segments", "trace"),
        target_storable_literal="frames",
        # It writes no VaM param (it observes; segments wrap callbacks), so its write target is
        # pinned: it cannot express an audio write (the audio-reachability rule).
        target_param_literal="collector",
    )
    definition = ToolDefinition(
        name="vam_core_frames",
        title="Measure frame times, or trace a pose, per frame",
        description=(
            "Start a per-frame collector inside VaM for up to 20 min; status gives running "
            "figures; stop gives p50/p95/p99, 1% low, hitch buckets, GC, the worst frames and "
            "PerfMon means. segments splits it by a plugin's own sections (MacGruber's Benchmark). "
            "trace writes a CSV of a VR device/body/controller's pose against a target, every "
            "frame (latency). Keep the lease alive with status calls."
        ),
        input_schema=_FRAMES_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out
