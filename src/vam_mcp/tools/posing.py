# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Controllers, poses, links and scripted motion.

One record per tool: its dispatch spec and its published definition. Assembled by
core_tools' loader. The tools' schemas are defined here too, above the records; pieces
several areas share are in schema_parts.py.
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

_LINK_CONTROLLER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "The atom whose controller is linked."},
        "controller": {
            "type": "string",
            "description": "Controller name, e.g. 'rHandControl' (or 'rHand').",
        },
        "mode": {
            "type": "string",
            "enum": ["parent", "physics", "lookat", "unlink"],
            "description": (
                "parent = ParentLink/ParentLink, physics = PhysicsLink/PhysicsLink, "
                "lookat = rotation LookAt (position unchanged), unlink = clear the target "
                "and reset only link states to On."
            ),
        },
        "to": {
            "type": "string",
            "description": (
                "Target 'Atom:rigidbody' (required unless unlink). A wrong name is refused with "
                "the atom's rigidbody names."
            ),
        },
        "positionState": {
            "type": "string",
            "description": "Override the mode's position state (VaM's PositionState names).",
        },
        "rotationState": {
            "type": "string",
            "description": "Override the mode's rotation state (VaM's RotationState names).",
        },
    },
    "required": ["atom", "controller", "mode"],
    "additionalProperties": False,
}


#: `vam_core_motion`'s replies: `start` (started...) and `status`/`stop` (running...) share one
#: schema. `engagement` is a flag on start and the window report on status.
_MOTION_OUTPUT = _out(
    started=_O_BOOL,
    target=_O_STR,
    profile=_O_STR,
    seconds=_O_NUM,
    restore=_O_BOOL,
    startPosition=_O_XYZ,
    startValue=_O_NUM,
    engagement={**ENGAGEMENT_WINDOW_OUTPUT, "type": ["boolean", "object"]},
    meansWhat=_O_STR,
    running=_O_BOOL,
    noDriver=_O_BOOL,
    stopReason=_O_STR,
    elapsed=_O_NUM,
    ticks=_O_INT,
    rateHz=_O_NUM,
    lastValue=_O_NUM,
    maxOverride=_O_NUM,
    clamped=_O_INT,
    restored=_O_BOOL,
    restoring=_O_BOOL,
)


_GET_TRANSFORM_OUTPUT = _out(
    atom=_O_STR,
    controller=_O_STR,
    position=_O_XYZ,
    rotation=_O_XYZ,
    positionState=_O_STR,
    rotationState=_O_STR,
    freeToMove=_O_BOOL,
    possessed=_O_BOOL,
    # "atom:rigidbody", or a bare rigidbody name no atom owns (VR rig: CenterEye, motion
    # controllers, trackers), or "" for no link.
    linkTo=_O_STR,
)


_SET_TRANSFORM_OUTPUT = _out(
    atom=_O_STR,
    controller=_O_STR,
    requested=_O_XYZ,
    achieved=_O_XYZ,
    rotation=_O_XYZ,
    driftFromTargetM=_O_NUM,
    physicsFrozen=_O_BOOL,
    held=_O_BOOL,
    movedFromM=_O_NUM,
    bodyMovedM=_O_NUM,
    commandedM=_O_NUM,
    achievedFraction=_O_NUM,
    positionState=_O_STR,
    rotationState=_O_STR,
    deltaSpace=_O_STR,
    targetStored=_O_BOOL,
    targetAchievedFraction=_O_NUM,
    deltaPositionWorld=_O_XYZ,
    shortfallWarning=_O_STR,
    note=_O_STR,
    # The absolute pose the move replaced, and whether vam_core_undo can put it back.
    before=_out(position=_O_XYZ, rotation=_O_XYZ),
    undo=_out(recorded=_O_BOOL, id=_O_INT, depth=_O_INT, droppedOldest=_O_INT, note=_O_STR),
)


#: The motion driver's arguments.
_MOTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["start", "status", "stop"]},
        "atom": {"type": "string", "description": "start: the atom holding the target."},
        "controller": {
            "type": "string",
            "description": "start: drive this controller (positionState On) along 'axis'.",
        },
        "axis": {
            "type": "object",
            "description": (
                "start: direction of travel {x,y,z}; the profile value is metres along it."
            ),
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "z": {"type": "number"},
            },
            "required": ["x", "y", "z"],
        },
        "space": {
            "type": "string",
            "enum": ["world", "local"],
            "description": "start: axis in world (default) or the controller's frame at start.",
        },
        "storable": {
            "type": "string",
            "description": "start: instead of a controller, a float param's storable.",
        },
        "param": {
            "type": "string",
            "description": "start: the float param; value = start + profile value.",
        },
        "profile": {
            "type": "object",
            "description": (
                "start: keyframes {points:[{t,v}]}; sine {amplitude, hz, phase?, center?}; riding "
                "{seed, minStroke, maxStroke, minSpeed, maxSpeed, pauseChance?, maxPause?, "
                "center?} -- eased strokes, zero velocity at every reversal, reproducible by seed."
            ),
            "properties": {"kind": {"type": "string", "enum": ["keyframes", "sine", "riding"]}},
            "required": ["kind"],
        },
        "seconds": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 120,
            "description": "start: run length (keyframes default to their last t).",
        },
        "restore": {
            "type": "boolean",
            "description": (
                "start: put the target back when the run finishes or is stopped (default true)."
            ),
        },
        "engagement": {
            "type": "object",
            "description": (
                "start: also measure engagement every tick {male, receiver, opening?, landmark?, "
                "captureRadius?}; status/stop report the window (as sample's engagement metric)."
            ),
        },
    },
    "required": ["mode"],
    "additionalProperties": False,
}


_JOINT_LIMITS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid (a Person)."},
        "keyword": {"type": "string", "description": "Only bodies whose name contains this."},
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_POSE_SNAPSHOT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"atom": {"type": "string", "description": "Atom uid (usually a Person)."}},
    "required": ["atom"],
    "additionalProperties": False,
}


_POSE_APPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid (usually a Person)."},
        "controllers": {
            "type": "array",
            "maxItems": 64,
            "description": "Targets applied together; empty with 'ground' re-grounds only.",
            "items": {
                "type": "object",
                "properties": {
                    "controller": {"type": "string"},
                    "position": {**_VEC3, "description": "{x,y,z} metres."},
                    "rotation": {**_VEC3, "description": "{x,y,z} euler degrees."},
                    "frame": {
                        "type": "string",
                        "enum": ["world", "atom"],
                        "description": "'atom' = relative to the root 'control' (default world).",
                    },
                    "positionState": {"type": "string", "description": "VaM state, e.g. On/Off."},
                    "rotationState": {"type": "string", "description": "VaM state, e.g. On/Off."},
                },
                "required": ["controller"],
                "additionalProperties": False,
            },
        },
        "params": {
            "type": "array",
            "maxItems": 128,
            "description": "Same-atom param writes (e.g. finger joints, degrees).",
            "items": {
                "type": "object",
                "properties": {
                    "storable": {"type": "string"},
                    "param": {"type": "string"},
                    "value": {"type": ["number", "string", "boolean"]},
                },
                "required": ["storable", "param", "value"],
                "additionalProperties": False,
            },
        },
        "freeze": {
            "type": "boolean",
            "description": "Freeze physics while writing (default true).",
        },
        "collisionOff": {
            "type": "boolean",
            "description": "Collision off while writing and settling (default true).",
        },
        "ground": {
            "type": "object",
            "properties": {"y": {"type": "number"}},
            "additionalProperties": False,
            "description": "Lift the root so the lowest foot/toe collider sits at y (default 0).",
        },
        "settleSeconds": {
            "type": "number",
            "minimum": 1,
            "maximum": 20,
            "description": (
                "Settle ceiling in SIMULATED seconds, 1..20 (default 5). Settled = 1 s in which no "
                "body moved 2 mm or turned 0.25 deg."
            ),
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_LIST_BODY_PARTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid whose body parts to read"},
        "keyword": {
            "type": "string",
            "description": "Only parts whose name contains this (case-insensitive).",
        },
        "near": {
            **_VEC3,
            "description": (
                "Rank parts by distance to this world point, nearest first, and report each "
                "'distance'. This is the contact query: 'what body part is here, and how far'."
            ),
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "description": "Max parts to return (default 40). 'total' is always the real count.",
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_GET_TRANSFORM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid, e.g. 'Person'"},
        "controller": {
            "type": "string",
            "description": (
                "Controller name, e.g. 'hip', 'lHand', 'head' (the 'Control' suffix is optional). "
                "Omit for the atom's main controller. An unknown name returns the available list."
            ),
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_SET_TRANSFORM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid, e.g. 'Person'"},
        "controller": {
            "type": "string",
            "description": "Controller to move, e.g. 'hip', 'lHand' ('Control' suffix optional).",
        },
        "position": {**_VEC3, "description": "Absolute world position."},
        "rotation": {**_VEC3, "description": "Absolute world rotation, Euler degrees."},
        "deltaPosition": {
            **_VEC3,
            "description": (
                "Relative offset, in the frame named by deltaSpace (WORLD by default). Other axes "
                "are left alone."
            ),
        },
        "deltaRotation": {**_VEC3, "description": "Relative rotation, Euler degrees."},
        "deltaSpace": {
            "type": "string",
            "enum": ["world", "atom", "controller"],
            "description": (
                "Frame for deltaPosition. 'world' (default) is scene axes. 'atom' is the PERSON's "
                "own frame -- use this for anatomical instructions like 'raise the feet' or 'move "
                "the leg outward', which are meaningless in world space on a rotated body. "
                "'controller' is the controller's own frame."
            ),
        },
    },
    "required": ["atom", "controller"],
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The posing tools' records, in this file's order."""
    # Imported here, not at module level: core_tools imports this module while it
    # is being built, and every name below already exists by then (its loader runs
    # last). A module-level import would make importing this file first circular.
    from vam_mcp.core_tools import (
        CORE_PROVIDER_ID,
        CoreToolSpec,
        _motion_target,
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

    # --- vam_core_link_controller ----------------------------------------------------------------
    # MUTATE like set_transform: a write to one controller. Synchronous on the bridge --
    # VaM's link setters build the joint inside the call, and the op reads the result back at once.
    spec = CoreToolSpec(
        "vam_core_link_controller",
        "link_controller",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("atom", "controller", "mode"),
        optional=("to", "positionState", "rotationState"),
        target_storable_arg="controller",
        target_param_literal="link_controller",
    )
    definition = ToolDefinition(
        name="vam_core_link_controller",
        title="Link a controller to a target",
        description=(
            "Link a controller to a target rigidbody ('Atom:rigidbody') with VaM's own setters "
            "-- a prop in a hand -- or unlink it. The link keeps the controller's CURRENT "
            "offset: position it first. A refusal changes nothing and lists the rigidbodies; "
            "the reply is VaM's read-back. Two-body CONTACT is a transform plus Comply/On, "
            "not ParentLink between two Persons."
        ),
        input_schema=_LINK_CONTROLLER_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_motion -------------------------------------------------------------------------
    # The frame-rate motion driver -- ONE tool, start/status/stop. MUTATE:
    # the call returns at once and the bridge drives on its physics tick, off the serial lane; a run
    # is capped at 120 s, under the lease TTL, so the lease the start call refreshed outlives the
    # driver.
    spec = CoreToolSpec(
        "vam_core_motion",
        "motion",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        # A param drive names a FREE (storable, param) target exactly like set_param -- a volume
        # among them -- so it meets the same audio routing as set_param (audio reachability): a
        # volume ramp is refused with a pointer to vam_core_audio_output.
        audio_gated=True,
        required=("mode",),
        optional=(
            "atom",
            "controller",
            "axis",
            "space",
            "storable",
            "param",
            "profile",
            "seconds",
            "restore",
            "engagement",
        ),
        target_resolver=_motion_target,
    )
    definition = ToolDefinition(
        name="vam_core_motion",
        title="Drive a controller or param smoothly",
        description=(
            "Move a controller along an axis, or a float param such as Timeline Scrubber, by a "
            "keyframe, sine or seeded 'riding' profile on VaM's physics tick -- smooth, not ~8 Hz "
            "steps. start returns at once; poll status; stop. One driver, max 120 s. Finishing or "
            "a stop restores the start state. A grab or possession (your hand is the brake), "
            "scene load, lease release or lost hub ends it and leaves it there."
        ),
        input_schema=_MOTION_SCHEMA,
        output_schema=_MOTION_OUTPUT,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_list_body_parts ----------------------------------------------------------------
    # The partner of get_transform: handles vs ANATOMY. get_transform reads a FreeControllerV3,
    # which sits at a JOINT CENTRE; this tool lists where each body part actually is. Without it,
    # a read gives a confidently wrong result -- two handles can sit 2mm apart while the bodies
    # are 784mm apart, on a scaled atom.
    #
    # NOT AN ERGONOMIC WRAPPER, which is the bar for adding a tool here: it exposes a VaM data
    # surface (`Atom.linkableRigidbodies`), and its absence produces SILENTLY WRONG output rather
    # than inconvenience.
    #
    # READ-class and cheap: one bounded array walk, no frame waits, no mutation. `near` makes it the
    # contact-geometry query ("what body part is at this point, and how far") rather than a dump.
    spec = CoreToolSpec(
        "vam_core_list_body_parts",
        "list_body_parts",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=("keyword", "near", "limit"),
    )
    definition = ToolDefinition(
        name="vam_core_list_body_parts",
        title="List body parts (anatomy positions)",
        description=(
            "Find where an atom's actual BODY PARTS are (VaM rigid bodies; a name ending in "
            "Control is a handle's own), for contact and anatomy: vam_core_get_transform returns "
            "a handle at a JOINT CENTRE, far from the body it drives; the gap grows with atom "
            "scale. Pass 'near' to rank by distance to a world point, giving 'distance'. Any atom "
            "with rigid bodies works (a Cube has two); none means unsupported=true."
        ),
        input_schema=_LIST_BODY_PARTS_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_joint_limits -------------------------------------------------------------------
    # VaM's real joint ranges. They live on Unity ConfigurableJoints, not storables, so no
    # other tool can reach them; read the way Stopper.Contortionist does (rescale2/PhysicsModel).
    spec = CoreToolSpec(
        "vam_core_joint_limits",
        "joint_limits",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=("keyword",),
    )
    definition = ToolDefinition(
        name="vam_core_joint_limits",
        title="Read joint limits",
        description=(
            "Read a Person's real joint ranges: each active body's natural joint -- "
            "LIVE limits in degrees about the joint's own axes from its rest orientation (X "
            "low/high, Y/Z symmetric), the axes, the connected body, Locked/Limited/Free per "
            "axis. Controller drive joints are never reported as limits. 'keyword' narrows by "
            "body."
        ),
        input_schema=_JOINT_LIMITS_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_pose_snapshot ------------------------------------------------------------------
    # A whole pose in one read -- every controller's target, states and hold springs, and
    # where the BODY it drives actually is. Synchronous and read-only.
    spec = CoreToolSpec(
        "vam_core_pose_snapshot",
        "pose_snapshot",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=(),
    )
    definition = ToolDefinition(
        name="vam_core_pose_snapshot",
        title="Snapshot a whole pose",
        description=(
            "Read an atom's whole pose in one call: every controller's TARGET position/rotation, "
            "position/rotation states and hold springs (spring/damper/maxForce), plus where "
            "the BODY it drives actually is and targetToBodyM, the gap between them. The "
            "target is not the pose: a spring need not reach it, and a frozen body "
            "(physicsFrozen) has not moved. The 'before' of any pose diff."
        ),
        input_schema=_POSE_SNAPSHOT_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_pose_apply ---------------------------------------------------------------------
    # A whole pose in ONE call -- one controller at a time lets the springs share the
    # mismatch out (a 15 deg lean came out -0.8 deg, live), so the pose is applied atomically in the
    # bridge. Every controller and param is authorized individually by the hub first
    # (`_authorize_pose_targets`); this spec's own target is the aggregate (atom, "pose").
    spec = CoreToolSpec(
        "vam_core_pose_apply",
        "pose_apply",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("atom",),
        optional=("controllers", "params", "freeze", "collisionOff", "ground", "settleSeconds"),
        target_storable_arg="atom",
        target_param_literal="pose",
    )
    definition = ToolDefinition(
        name="vam_core_pose_apply",
        title="Apply a whole pose",
        description=(
            "Apply many controller targets (+ states, + params: fingers, hold springs) to one "
            "atom "
            "in ONE step: freeze, root first, limbs, unfreeze, settle (1 s without a body "
            "moving), optional ground (verified). One controller at a time gives a WRONG pose. "
            "Animation is frozen SCENE-WIDE during the call (<=20 s). Rows show each target "
            "and "
            "where its body landed; 'restored' shows the states read back."
        ),
        input_schema=_POSE_APPLY_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_get_transform ------------------------------------------------------------------
    # The pose primitive. Split into two tools rather than one with optional write args:
    # a caller (human or agent) must never be unsure whether it just READ or just MOVED something,
    # and the two genuinely differ in class -- a read carries no target and must not run the write
    # gates, while a move must carry one so the Tier-0/1 deny applies.
    spec = CoreToolSpec(
        "vam_core_get_transform",
        "transform",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=("controller",),
    )
    definition = ToolDefinition(
        name="vam_core_get_transform",
        title="Read a controller's transform",
        description=(
            "Read a CONTROL HANDLE's world position/rotation (hip, hands, head, feet). It sits at "
            "a JOINT CENTRE, NOT where the body part is (the gap grows with atom scale): for "
            "anatomy use vam_core_list_body_parts. Also reports positionState, freeToMove "
            "(false: a move will NOT stay put), possessed and linkTo ('atom:rigidbody', '' for "
            "none). Whether a "
            "move HELD to the drawn frame: vam_core_watch mode hold."
        ),
        input_schema=_GET_TRANSFORM_SCHEMA,
        output_schema=_GET_TRANSFORM_OUTPUT,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    batch_excluded = (
        "its wire op 'transform' is shared with the multi-frame set_transform, so it cannot be "
        "admitted to a batch without also admitting an async write. Use "
        "'vam_core_list_body_parts', which is the right instrument for contact work anyway: a "
        "control handle sits at a joint centre, not on the body it drives"
    )
    out.append(ToolRecord(spec, definition, batch_excluded=batch_excluded))

    # --- vam_core_set_transform ------------------------------------------------------------------
    # SLOW because the bridge must let VaM's link/physics sync run and RE-READ before it can
    # honestly say whether the move held; multi-frame by necessity, not by choice.
    #
    # AND `held=true` STILL DOES NOT MEAN "ALIGNED", when the thing you aimed AT is itself
    # physics-driven. A target controller whose positionState is Off can move as
    # the mover approaches, so a gap that was just closed opens again.
    # The read-back is honest about where THIS controller ended up; it cannot know the target left.
    # The published description says so -- pin the target (positionState On) or iterate.
    spec = CoreToolSpec(
        "vam_core_set_transform",
        "transform",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,  # moving a controller produces no sound
        required=("atom", "controller"),
        optional=("position", "rotation", "deltaPosition", "deltaRotation", "deltaSpace"),
        target_storable_arg="controller",
        target_param_literal="transform",
    )
    definition = ToolDefinition(
        name="vam_core_set_transform",
        title="Move a controller",
        description=(
            "Move/rotate a controller absolutely or by a delta. Verifies BY EFFECT: 'held' + "
            "drift after physics reacts; held=false = overridden, read 'note' (a retry fails "
            "the same). A PHYSICS-DRIVEN TARGET (state Off) moves as you approach: set "
            "positionState On first. FROZEN atom: only the target is stored (targetStored, no "
            "'held'); the body moves on unfreeze. Replies before; vam_core_undo puts it back."
        ),
        input_schema=_SET_TRANSFORM_SCHEMA,
        output_schema=_SET_TRANSFORM_OUTPUT,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out
