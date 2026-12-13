# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: The camera, lights, markers, pixels and images.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.tools.record import CAPTURE_PATH, PATH_SCOPED, POINT_LIST, ToolRecord
from vam_mcp.tools.schema_parts import _VEC3, fov_schema

_POINT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "A world point {world:{x,y,z}}, a body part {atom, bodyPart} (see list_body_parts), or -- "
        "for pixel_probe only -- a screen point {u, v} in 0..1 from the bottom-left."
    ),
    "properties": {
        "world": _VEC3,
        "atom": {"type": "string"},
        "bodyPart": {"type": "string"},
        "u": {"type": "number", "minimum": 0, "maximum": 1},
        "v": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}


_MARKERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["add", "clear"]},
        "points": {"type": "array", "items": _POINT_SCHEMA, "maxItems": 64},
        "size": {"type": "number", "description": "Sphere diameter, m (default 0.02)."},
        "color": {"type": "string", "description": "#RRGGBB (default magenta)."},
        "ttl": {"type": "number", "description": "Seconds until removed (default 120, max 600)."},
        "ids": {
            "type": "array",
            "items": {"type": "string", "maxLength": 32},
            "maxItems": 64,
            "description": (
                "clear: only these marker ids (from add); omit to clear all. The reply lists "
                "'gone' (expired or already cleared) apart from 'unknown' ids."
            ),
        },
    },
    "required": ["mode"],
    "additionalProperties": False,
}


_PIXEL_PROBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"points": {"type": "array", "items": _POINT_SCHEMA, "maxItems": 32}},
    "required": ["points"],
    "additionalProperties": False,
}


_MESH_DELTA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "A Person atom uid."},
        "phase": {
            "type": "string",
            "enum": ["before", "after"],
            "description": "'before' stores a snapshot; 'after' compares to it and clears it.",
        },
        "frame": {
            "type": "string",
            "description": "Body part whose frame vertices are compared in (default 'hip').",
        },
        "vertices": {
            "type": "array",
            "items": {"type": "integer", "minimum": 0},
            "description": "Only these vertex indices (after only).",
        },
        "nearBodyPart": {
            "type": "string",
            "description": (
                "(after only) Only vertices within 'radius' of this body part: near it BEFORE the "
                "change (where the part was then) or AFTER (where it is now). Skin the part ends "
                "up next to is in the region, so trust maxMovement/movedOver; count and "
                "meanMovement include it."
            ),
        },
        "radius": {"type": "number", "description": "m, above 0; default 0.05."},
        "threshold": {"type": "number", "description": "Counts as moved above this, m (0.001)."},
    },
    "required": ["atom", "phase"],
    "additionalProperties": False,
}


_ZOOM_SHOT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "Optional. Where under Saves/ to write the image: .png or .jpg/.jpeg, any other "
                "extension refused; omitted, the hub picks one in Saves/screenshots/vam-mcp/."
            ),
        },
        # A point WITHOUT u/v: a screen point is pixel_probe's, and zoom refuses it (review of
        # Task 10 step 8, M-3) -- the schema no longer offers what the call refuses.
        "target": {
            **_POINT_SCHEMA,
            "properties": {
                k: v for k, v in _POINT_SCHEMA["properties"].items() if k not in ("u", "v")
            },
            "description": "What to aim at: {world} or {atom, bodyPart}.",
        },
        # Bounded to what the bridge accepts (OffscreenOps.cs): out of range it silently reset
        # fov/size/quality to the default and clamped settle -- now refused instead (Task 10
        # step 8, as reload_plugin's timeout in step 6). G-017: fov is vam_core_camera's fov --
        # same meaning, same range (schema_parts.FOV_DEGREES_MIN/MAX).
        "fov": fov_schema(
            "Vertical field of view of the shot, degrees (default 15 = zoomed); the same meaning "
            "and range as vam_core_camera's fov. It never changes the user's view."
        ),
        "size": {
            "type": "integer",
            "minimum": 64,
            "maximum": 2048,
            "description": "Square image edge, px (default 768).",
        },
        "settle": {
            "type": "integer",
            "minimum": 1,
            "maximum": 30,
            "description": "Frames to render before reading (2).",
        },
        "quality": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "description": "JPEG quality (default 85).",
        },
    },
    "required": ["target"],
    "additionalProperties": False,
}


# The capture flags, ported from the sibling's live-proven `live-shot` surface. `includeUi` is the
# one the user called out explicitly: BOTH modes must be available per call, because a shot meant
# for a human to read wants VaM's UI in it and a shot meant to be diffed must not have it.
_SCREENSHOT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "burst": {
            "type": "integer",
            "minimum": 1,
            "maximum": 16,
            "description": (
                "P6-06: capture this many consecutive frames (nothing frozen) and write them side "
                "by side as ONE strip at 'path', plus each frame beside it. For defects too fast "
                "to see in one frame. Default 1 = a plain screenshot."
            ),
        },
        "every": {
            "type": "integer",
            "minimum": 1,
            "maximum": 30,
            "description": "Frames between burst captures (default 1 = every frame).",
        },
        "path": {
            "type": "string",
            "description": (
                "Optional. Where to write it, under VaM's Saves/ folder (your own working "
                "folder is refused). Omit it and the hub saves under Saves/screenshots/vam-mcp/ "
                "and returns the path. It must be an image: .png is lossless PNG (quality "
                "ignored), .jpg/.jpeg is JPG; any other extension is refused."
            ),
        },
        "includeUi": {
            "type": "boolean",
            "description": (
                "Keep VaM's monitor UI in the shot (default true). False = clean plate, but note "
                "VaM MOVES the desktop camera when its UI hides, so a clean shot is framed "
                "slightly differently -- do not pixel-compare the two modes."
            ),
        },
        "settle": {
            "type": "integer",
            "minimum": 0,
            "maximum": 120,
            "description": "Frames to wait before capturing, so cloth/hair stop moving.",
        },
        "scale": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 1,
            "description": "Downscale factor (default 0.5). Use 1.0 when detail matters.",
        },
        "quality": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "description": "JPEG quality (default 55).",
        },
        "square": {
            "type": "boolean",
            "description": "Center-crop to a square (VaM's native preset-thumbnail shape).",
        },
        "size": {
            "type": "integer",
            "minimum": 16,
            "maximum": 4096,
            "description": "Square edge in px when square=true (default 512).",
        },
    },
    "additionalProperties": False,
}


_CAMERA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        # G-033: ONE meaning on every mode -- the atom this view is about.
        "subject": {
            "type": "string",
            "description": (
                "The atom this view is ABOUT. get: also report the pose relative to it (azimuth, "
                "elevation, distance in its MEASURED heights, which survives a rescale). A move: "
                "its colliders never block it (it joins subjects) and, without keyPoints, its BODY "
                "PARTS are the key points (never its handles): frame/view-set fit them with crown "
                "headroom (0.24 m x its own scale) and aim at the fitted box."
            ),
        },
        "shot": {
            "type": "string",
            "enum": ["full", "cowboy", "waist", "chest", "face"],
            "description": (
                "With subject: which part of the body the shot frames (default full; face is the "
                "portrait). Visibility is scored on those parts; headroom shrinks with the shot. "
                "Without subject, with subjects: frames them all together (parts named "
                "uid:part; framedSubjects). Not with keyPoints."
            ),
        },
        "topFrac": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 1,
            "description": (
                "frame/view-set with subject: keep only the top fraction of the shot, measured "
                "from the headroom down (0.58 = head to upper thigh, a look thumbnail), centred "
                "on the hip. Not with lookAt."
            ),
        },
        "controller": {
            "type": "string",
            "description": (
                "With subject: frame ONE controller's part at the body part list_body_parts names "
                "for it (lHandControl -> lHand). focusFrom: bodyPart, drivenBody (a body it "
                "drives that the list does not name) or handle; focusBody names it. No headroom."
            ),
        },
        "bodyPart": {
            "type": "string",
            "description": "With subject: frame ONE body part (vam_core_list_body_parts names).",
        },
        "facing": {
            "type": "string",
            "enum": ["world", "subject"],
            "description": (
                "world (default): yaw 0 = world +Z. subject: yaw 0 and the view-set names "
                "(front, back, ...) turn to the subject's front, from its shoulders "
                "(facingFallback: none found, world used). Not on place."
            ),
        },
        "mode": {
            "type": "string",
            "enum": ["get", "place", "orbit", "frame", "view-set", "pov", "scene-camera", "reset"],
            "description": (
                "pov: from viewer's eyes. scene-camera: from a WindowCamera atom. "
                "Positions in a reply: driftMeters and achievedCanonical (get: positionCanonical) "
                "are at VaM's canonical view, which screenshots render from; while VaM's menu is "
                "open the live view sits hudOffsetMeters away ('achieved' / 'position'). "
                "viewRestored: the view was put back after the call."
            ),
        },
        "angles": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 24,
            "description": (
                "view-set angles: front/back/left/right/front-left/front-right/back-left/"
                "back-right (the call's pitch), high/top/low (their own pitch 22/72/-15), or "
                "numbers '<yaw>' / '<yaw>/<pitch>' (e.g. '45/10', pitch -89..89). With facing "
                "subject, every yaw is from her front. Default front/left/right/back."
            ),
        },
        "position": dict(_VEC3, description="Camera world position (mode 'place')"),
        # G-033 part 2 (F6, F7, F9, F10).
        "thirds": {
            "type": "boolean",
            "description": (
                "frame/view-set with one subject: rule of thirds -- her head on the upper third "
                "(the fit grows to keep the crown in), lead room toward her front with facing "
                "subject. Parts pushed below the frame count in croppedParts."
            ),
        },
        "dof": {
            "type": "boolean",
            "description": (
                "Depth of field: focus VaM's own view effect on the subject's head (or the "
                "focused part, else the aim); reset puts the user's focus back (dofRestored). "
                "Refused when VaM's depth of field is off or missing, and in VR."
            ),
        },
        "aperture": {
            "type": "number",
            "minimum": 0,
            "maximum": 0.99,
            "description": (
                "With dof: how strongly out-of-focus areas blur, 0 to 0.99 (the blur grows fast "
                "near 1; VaM's effect is undefined from 1)."
            ),
        },
        "viewer": {
            "type": "string",
            "description": (
                "pov: the atom whose eyes the camera takes (0.12 m x its scale in front of its "
                "head part), looking at lookAt, else the subject's head, else its eyeTargetControl."
            ),
        },
        "sceneCamera": {
            "type": "string",
            "description": (
                "scene-camera: the WindowCamera atom to stand at (default the first one); it "
                "looks along its own forward, or at lookAt / the subject's head."
            ),
        },
        "lookAt": dict(
            _VEC3,
            description=(
                "World point to aim at. Omitted: the centre of keyPoints (the reply's "
                "lookAtSource says which); with no keyPoints either, the call is refused."
            ),
        ),
        "yaw": {"type": "number", "description": "Orbit yaw in degrees (world frame)"},
        "pitch": {"type": "number", "description": "Orbit pitch in degrees"},
        "distance": {
            "type": "number",
            "description": (
                "Metres from the aim, up to 1000: orbit's radius (default 1.6), or view-set's "
                "FIXED distance for every angle instead of the fit (not with margin or thirds). "
                "Not on frame, place, pov or scene-camera."
            ),
        },
        "autoSearch": {
            "type": "boolean",
            "description": (
                "Sweep yaw for a clear angle when the subject is occluded (orbit/frame; "
                "view-set: per angle, rows say autoSearched/searchSucceeded). The reply's "
                "pulledInForOcclusion means the camera moved in front of the nearest obstacle; "
                "noClearShot means no position on this line sees the subject. Not on place, pov "
                "or scene-camera."
            ),
        },
        # G-040 findings 1, 2, 4: one meaning on every move mode.
        "avoid": {
            "type": "boolean",
            "description": (
                "May the camera MOVE off the computed pose to see past obstacles: pull in "
                "(occlusion), step out of geometry (embedded), drop under a ceiling (ceiling; "
                "an ignored atom counts here when it also spans the aim). Default true; false on "
                "pov and scene-camera, which reproduce their own pose. false places exactly and "
                "still reports noClearShot, embedded and aboveCeiling. Every move says adjusted + "
                "adjustments [{reason, atom, collider, movedM, ceilingY}]."
            ),
        },
        "subjects": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Atom uids whose own colliders must NOT count as occluders (subject is added "
                "for you). Framing by keyPoints: PASS THE ATOM YOU FRAME, or it blocks itself "
                "(noClearShot, the reply names her). With shot and no subject: the atoms framed "
                "together."
            ),
        },
        "keyPoints": {
            "type": "array",
            "items": _VEC3,
            "description": "World points to score for visibility",
        },
        "ignore": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Atom uids whose colliders do NOT count as occluders -- for a room whose walls "
                "the render sees through (one-sided) but whose colliders still block the casts. "
                "The cost: a real blocker belonging to an ignored atom (furniture baked into the "
                "room) is not flagged either -- a point seen only past one says throughIgnored "
                "(ignoreHint). Its ceiling still keeps the camera in the room (see avoid). An "
                "unknown uid is refused."
            ),
        },
        # G-017: one meaning. This used to be "the FOV assumed for frame fitting (default 40)",
        # wrong whenever the camera rendered at anything else; now the fov the move SETS.
        "fov": fov_schema(
            "Vertical field of view, degrees, to SET on the desktop view with this move (VaM's own "
            "monitor FOV setting, 40 at start; the reply's fov is the read-back). frame/view-set "
            "fit with it, or with the current fov when omitted. auto_reset puts it back with the "
            "view (fovRestored); pass auto_reset=false to capture at it. Refused in VR (the "
            "headset sets it) and while VaM's world UI (scene browser, Hub) is open."
        ),
        "margin": {
            "type": "number",
            "minimum": 1.07,
            "maximum": 10,
            "description": (
                "frame/view-set fit room around the shot, 1.07 to 10 (default 1.25; below 1.07 "
                "the edge points fall in the 3% edge band that never counts as in frame)."
            ),
        },
        "radius": {"type": "number", "description": "Occlusion cast radius (metres)"},
        "path": {
            "type": "string",
            "description": (
                "CAPTURE inside the call, under Saves/. place/orbit/frame/pov/scene-camera: the "
                "placed view at path. view-set: one image per angle as <stem>_<angle>.jpg plus "
                "ONE strip of them at path (max 16 angles). Not on get/reset; refused in VR."
            ),
        },
        "includeUi": {
            "type": "boolean",
            "description": "With path: include VaM's UI in the captured frames (default true).",
        },
        "auto_reset": {
            "type": "boolean",
            "description": (
                "Restore the pre-op view when the call returns. DEFAULTS TO TRUE, so a "
                "screenshot taken after this call shows the OLD view unless you pass false. "
                "In VR only vam_core_camera_vr may pass false (the user's client asks them)."
            ),
        },
    },
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The capture tools' records, in this file's order."""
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

    # --- vam_core_camera -------------------------------------------------------------------------
    definition = ToolDefinition(
        name="vam_core_camera",
        title="Move the camera",
        description=(
            "Place/orbit/frame the camera and report per-point VISIBILITY; 'fov' sets the lens. "
            "'frame' fits every keyPoint; frame a PERSON by name with 'subject' (+ shot, "
            "facing:'subject'): crown headroom included. THE VIEW IS RESTORED ON RETURN unless "
            "auto_reset=false -- pass it to SCREENSHOT what you framed. 'view-set' scores N "
            "angles at once. 'get' READS the pose (+ 'subject': distance in its heights)."
        ),
        input_schema=_CAMERA_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _PATH_SCOPED:
    # P8-05: a view-set capture writes its strip + one image per angle beside `path`. The
    # camera tool is routed straight to `CoreDispatcher.camera`, not through `dispatch`, so
    # `camera()` calls `_scope_path` itself -- membership here alone would guard nothing.
    out.append(ToolRecord(None, definition, tables=frozenset({CAPTURE_PATH, PATH_SCOPED})))

    # --- vam_core_camera_vr ----------------------------------------------------------------------
    definition = ToolDefinition(
        name="vam_core_camera_vr",
        title="Move the camera while the user is in VR",
        description=(
            "Move the camera while the user is wearing a headset, instead of vam_core_camera: in "
            "VR the view IS their head, so the ordinary camera refuses to move it. Use only when "
            "the user asked. The view is restored on return unless auto_reset is false, which "
            "leaves the user's view where it was put (their client shows it); the frame budget "
            "still applies."
        ),
        input_schema=_CAMERA_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(None, definition, tables=frozenset({CAPTURE_PATH, PATH_SCOPED})))

    # --- vam_core_add_light_rig ------------------------------------------------------------------
    definition = ToolDefinition(
        name="vam_core_add_light_rig",
        title="Light a subject",
        description=(
            "Build a native light rig aimed at a subject (pass the head position from "
            "list_atoms). A VaM Person is lit almost only by real-time lights, so without one "
            "it can render as a BLACK SILHOUETTE while every call reports success. Reports "
            "'complete' plus per-light failures -- a partial rig can look lit and still be "
            "wrong. Key and fill are tinted warm and cool."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "aim": {**_VEC3, "description": "Subject's head position -- what to light."},
                "preset": {
                    "type": "string",
                    "enum": ["three_point", "key_fill"],
                    "description": (
                        "three_point (default; the variant proven live) or key_fill (two "
                        "lights -- a third can wash out the key's shadow)."
                    ),
                },
                "scale": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "description": "Widen/tighten the rig around the subject. Shape preserved.",
                },
                "idPrefix": {
                    "type": "string",
                    "description": "Atom id prefix (default McpLight).",
                },
            },
            "required": ["aim"],
            "additionalProperties": False,
        },
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(None, definition))

    # --- vam_core_markers ------------------------------------------------------------------------
    # P6-07: markers drawn on top of everything at a point a tool is using -- so a screenshot shows
    # WHICH landmark is in play (two plugins once disagreed by 9.5 cm). They change what the user
    # sees, so they are a WRITE: mutate class, and the VaM lease applies. No scene state changes:
    # markers are never saved, have no collider, and expire.
    spec = CoreToolSpec(
        "vam_core_markers",
        "markers",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("mode",),
        optional=("points", "size", "color", "ttl", "ids"),
        target_storable_literal="scene",
        target_param_literal="markers",
    )
    definition = ToolDefinition(
        name="vam_core_markers",
        title="Mark points in the scene",
        description=(
            "Draw small always-on-top spheres at world points or body parts (a body-part "
            "marker follows it), so a screenshot shows WHICH point a tool is using. No "
            "collider, never saved, expire after ttl; 'clear' removes all, or just 'ids'. "
            "drawsOnTop=false "
            "means they can be hidden inside a body -- then they prove nothing."
        ),
        input_schema=_MARKERS_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({POINT_LIST})))

    # --- vam_core_pixel_probe --------------------------------------------------------------------
    # P6-07: colours at a few screen points from the finished frame -- "is the skin black, is it
    # lit" without a whole image.
    spec = CoreToolSpec(
        "vam_core_pixel_probe",
        "pixel_probe",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("points",),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_pixel_probe",
        title="Read pixel colours",
        description=(
            "Read the colours (rgb + luminance) at a few points of the FINISHED frame: screen "
            "u/v, or world points/body parts projected through the view camera. A cheap 'is the "
            "skin black, is it lit' check without a whole image. Off-screen points say so and are "
            "never given a colour."
        ),
        input_schema=_PIXEL_PROBE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({POINT_LIST})))

    # --- vam_core_zoom_shot ----------------------------------------------------------------------
    # P6-05: a zoomed shot from the user's viewpoint without moving the user's camera -- VaM's own
    # in-pipeline screenshot camera, borrowed and restored. A capture: slow, changes no scene state.
    spec = CoreToolSpec(
        "vam_core_zoom_shot",
        "offscreen_capture",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        # 2026-12-13: `path` is optional, as for a screenshot (core_tools._DEFAULT_PATH_SHOTS).
        required=("target",),
        optional=("path", "fov", "size", "settle", "quality"),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_zoom_shot",
        title="Zoomed shot from the user's camera position",
        description=(
            "A zoomed image from the user's camera at VaM's menu-closed (canonical) rig, as a "
            "screenshot renders (hudOffsetMeters: how far an open menu shifts the live view), "
            "aimed at a point or body part, "
            "WITHOUT moving the user's camera (VaM's own screenshot camera is borrowed and "
            "restored). Best for checking contact. If the render loses the skin it is REFUSED "
            "with the evidence -- then use vam_core_capture mode view. The image is returned too."
        ),
        input_schema=_ZOOM_SHOT_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({CAPTURE_PATH, PATH_SCOPED})))

    # --- vam_core_screenshot ---------------------------------------------------------------------
    # A screenshot does not mutate SCENE state (so it is never audio/target gated), but it DOES
    # write a file -- so its path goes through the P1-09 WriteScope in `dispatch`. It is SLOW-class
    # because the capture is multi-frame in the bridge: settle frames, then WaitForEndOfFrame before
    # ReadPixels. Under the old READ tier a settling capture could be evicted mid-flight.
    spec = CoreToolSpec(
        "vam_core_screenshot",
        "screenshot",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        # Task eval 2026-11-13: `path` is OPTIONAL. Without it the hub picks one under
        # Saves/screenshots/vam-mcp/ (`_default_screenshot_path`), scope-checked like any path.
        required=(),
        optional=(
            "path",
            "includeUi",
            "settle",
            "scale",
            "quality",
            "square",
            "size",
            "burst",
            "every",
        ),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_screenshot",
        title="Screenshot",
        description=(
            "Capture the rendered view to a file under the writable scope (verify by effect). "
            "includeUi=false hides VaM's OWN UI -- third-party plugin overlays can remain, so "
            "uiHidden means 'VaM's UI is hidden', not 'no UI in frame'. Returns w/h/bytes/"
            "format plus blankFrame -- a blankFrame shot is NO evidence, not a dark scene. "
            "The image itself is returned too (up to 2 MB)."
        ),
        input_schema=_SCREENSHOT_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({CAPTURE_PATH, PATH_SCOPED})))

    # --- vam_core_mesh_delta ---------------------------------------------------------------------
    # P6-04: did a morph / fill / deformation move the VISIBLE SURFACE? Two calls (before, after)
    # over VaM's own skinned-vertex snapshot, compared in a body-local frame. Reads only.
    spec = CoreToolSpec(
        "vam_core_mesh_delta",
        "mesh_delta",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom", "phase"),
        optional=("frame", "vertices", "nearBodyPart", "radius", "threshold"),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_mesh_delta",
        title="Measure how far a Person's surface moved",
        description=(
            "Prove a morph/fill/deformation moved the VISIBLE surface. phase=before snapshots "
            "the skinned vertices; make the change; phase=after reports max/mean movement, the "
            "most-moved vertices and how many moved over 'threshold'. Body-local (hip), so "
            "moving the whole body does not count. No snapshot is an error, never zero."
        ),
        input_schema=_MESH_DELTA_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out
