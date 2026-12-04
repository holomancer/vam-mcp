# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Reading and writing storables, params and actions.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.tools.record import SCOPE_CAPABLE, ToolRecord
from vam_mcp.tools.schema_parts import (
    _STORABLE_ATOM_PROP,
    _STORABLE_SCOPE_PROP,
    DESCRIBE_DEFAULT_PAGE,
    DESCRIBE_MAX_PAGE,
    MAX_BATCH_OPS,
)

_BATCH_READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ops": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_BATCH_OPS,
            "description": (
                f"Up to {MAX_BATCH_OPS} READ calls to run in ONE round trip, each "
                '{"tool": "vam_core_...", "arguments": {...}}. Results come back per op, in order.'
            ),
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "description": "A read-only vam_core_* tool name."},
                    "arguments": {"type": "object", "description": "That tool's own arguments."},
                },
                "required": ["tool"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["ops"],
    "additionalProperties": False,
}


_INVOKE_ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": _STORABLE_ATOM_PROP,
        "scope": _STORABLE_SCOPE_PROP,
        "storable": {"type": "string", "description": "Storable id hosting the action"},
        "action": {
            "type": "string",
            "description": (
                "Action name. OMIT to DISCOVER: the reply lists this storable's actions per "
                "registry. Every storable has VaM's built-in SaveToStore1/RestoreAllFromStore1 "
                "family."
            ),
        },
        "value": {
            "type": "string",
            "description": (
                "Required for a string-chooser action, and REFUSED for a no-argument one rather "
                "than ignored."
            ),
        },
    },
    "required": ["storable"],
    "additionalProperties": False,
}


_GET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": _STORABLE_ATOM_PROP,
        "scope": _STORABLE_SCOPE_PROP,
        "storable": {"type": "string", "description": "JSONStorable id on the atom"},
        "param": {"type": "string", "description": "Float/bool/string param name"},
    },
    "required": ["storable", "param"],
    "additionalProperties": False,
}


_SET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": _STORABLE_ATOM_PROP,
        "scope": _STORABLE_SCOPE_PROP,
        "storable": {"type": "string", "description": "JSONStorable id on the atom"},
        "param": {"type": "string", "description": "Float/bool/string param name"},
        # P2-23: "verified by read-back" is now TRUE rather than aspirational -- a write
        # that changes nothing returns readback_mismatch instead of ok. Booleans are named
        # explicitly because the value is untyped here, and 0/no now read as false.
        "value": {
            "description": "New value (number, true/false, string, {x,y,z} for a vector3 -- all "
            "three -- or a colour as '#RRGGBB', 'r,g,b' or the {h,s,v} get_param returns); "
            "verified by read-back -- a write that does not take returns readback_mismatch. The "
            "reply's 'before' is the value replaced, and 'undo' says whether vam_core_undo can "
            "put it back"
        },
    },
    "required": ["storable", "param", "value"],
    "additionalProperties": False,
}


#: G-034 (spec 2026-11-28-undo-design.md): the partner of set_param / set_transform.
_UNDO_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {
            "type": "string",
            "enum": ["revert", "list", "discard"],
            "description": (
                "revert (default): put this session's newest recorded change back, and drop it "
                "from the stack only once VaM reads the before-state back. list: the stack, "
                "newest first. discard: drop the newest entry without touching VaM (the way past "
                "one that cannot be reverted)."
            ),
        },
        "force": {
            "type": "boolean",
            "description": (
                "revert only: revert even though the target changed since the change was made "
                "(by another session, the user, an animation or physics). A scene load or a "
                "removed atom still refuses."
            ),
        },
    },
    "additionalProperties": False,
}


_DESCRIBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {
            "type": "string",
            "description": (
                "Atom uid to introspect. Required unless scope is 'session'/'scene'; giving both "
                "is refused as ambiguous."
            ),
        },
        "scope": _STORABLE_SCOPE_PROP,
        "storable": {"type": "string", "description": "Narrow to one JSONStorable id"},
        "category": {
            "type": "string",
            "description": (
                "Narrow to a param category: float, bool, string, action, url, color, chooser, "
                "vector3. url/color/chooser/vector3 are how you FIND settable texture, tint, "
                "enum and vector (hair 'wind', cloth 'force') params -- the default listing "
                "omits them."
            ),
        },
        "keyword": {
            "type": "string",
            "description": (
                "Narrow to names containing this substring. Without 'storable' it ALSO searches "
                "every storable's PARAM names and returns {storable, param} pairs (e.g. 'freeze' "
                "finds AtomControl.freezePhysics)."
            ),
        },
        "offset": {"type": "integer", "minimum": 0, "description": "Page start (default 0)"},
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": DESCRIBE_MAX_PAGE,
            "description": f"Page size (default {DESCRIBE_DEFAULT_PAGE}, max {DESCRIBE_MAX_PAGE})",
        },
    },
    # `atom` is deliberately NOT schema-required: scope='session' targets a host whose uid is the
    # empty string, so a schema demanding an atom would make that unreachable. The conditional rule
    # ("atom, unless a host-selecting scope") lives in core_tools' `_validate_scope_and_atom`,
    # because JSON Schema cannot express it and a flat `required` can only over- or under-demand.
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The params tools' records, in this file's order."""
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

    # --- vam_core_get_param ----------------------------------------------------------------------
    # `atom` moved OUT of `required` (P4-27 follow-up): `scope='session'`/`'scene'` is the
    # alternative address for a plugin storable that has no atom uid to name (a session plugin's
    # host atom uid is EMPTY). `required`/`optional` cannot express "one of atom or scope" -- that
    # shape is enforced by `_validate_scope_and_atom`, called from `validate_args` for every tool in
    # `_SCOPE_CAPABLE_TOOLS`. This does NOT weaken validation: 'atom' is still mandatory whenever
    # scope is 'atom' (the default), which is the overwhelmingly common case; it is optional ONLY
    # alongside a host-selecting scope, and even then giving 'atom' too is refused as ambiguous
    # rather than ignored.
    spec = CoreToolSpec(
        "vam_core_get_param",
        "get_param",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("storable", "param"),
        optional=("atom", "scope"),
    )
    definition = ToolDefinition(
        name="vam_core_get_param",
        title="Get parameter",
        description=(
            "Read a JSONStorable param from an atom: float/bool/string/enum/url, a colour "
            "(hsv + rgb), or a vector3 as {x,y,z}. To set a KNOWN value, call vam_core_set_param "
            "directly: it reads it back itself. One read cannot say whether a physics-driven "
            "float has settled or a write held: use vam_core_watch."
        ),
        input_schema=_GET_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_set_param ----------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_set_param",
        "set_param",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=True,
        required=("storable", "param", "value"),
        optional=("atom", "scope"),
    )
    definition = ToolDefinition(
        name="vam_core_set_param",
        title="Set parameter",
        description=(
            "Set a JSONStorable param (float/bool/string/ENUM/url, colour '#RRGGBB', 'r,g,b' or "
            "{h,s,v}, vector3 {x,y,z}), verified by read-back. positionState/rotationState: On, "
            "Off, Following, Hold, Lock, Comply, ParentLink, PhysicsLink (rotation: LookAt). "
            "Contact = transform + Comply/On, NEVER ParentLink between Persons. Past its range a "
            "float says rangeWidened/clamped. vam_core_undo puts the before back."
        ),
        input_schema=_SET_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_undo ---------------------------------------------------------------------------
    # G-034: composed by the hub (CoreDispatcher.undo), so no CoreToolSpec: a revert is the
    # recorded change's own tool, sent through dispatch with every gate a direct call meets.
    definition = ToolDefinition(
        name="vam_core_undo",
        title="Undo the last change",
        description=(
            "Take back this session's newest set_param or moving set_transform (a vam-mcp call "
            "from the same Claude session shares the stack), verified by read-back, a widened "
            "range too. Refused, nothing written, after a "
            "scene load, an atom removal, or if the target changed (force:true reverts "
            "anyway). mode list shows the stack, discard drops the newest. Wear, plugins, "
            "presets and poses: vam_core_checkpoint."
        ),
        input_schema=_UNDO_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(None, definition))

    # --- vam_core_storable_json ------------------------------------------------------------------
    # P1-5 (b) (audit 03 rank 2): a storable's WHOLE JSON, get + restore. A restore's every
    # top-level key is authorized as its own target in `dispatch` (`_authorize_storable_json`).
    spec = CoreToolSpec(
        "vam_core_storable_json",
        "storable_json",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("mode", "storable"),
        optional=("atom", "scope", "json", "resetMissing"),
        target_storable_arg="storable",
        target_param_literal="__json__",
    )
    definition = ToolDefinition(
        name="vam_core_storable_json",
        title="Read or restore a storable's whole JSON",
        description=(
            "Get a storable's WHOLE JSON, or restore some keys, for what is not a param "
            "(triggers, Timeline data, AnimationPattern steps). Restore re-reads: a key "
            "that did not take is named (complete:false); a nested value stored differently "
            "(often a default VaM omits) is notCompared, with path. Omitted keys stay unless "
            "resetMissing:true. Keys meet set_param's guards; a PluginManager restore names its "
            "plugins."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["get", "restore"]},
                "atom": _STORABLE_ATOM_PROP,
                "scope": _STORABLE_SCOPE_PROP,
                "storable": {"type": "string", "description": "JSONStorable id on the atom"},
                "json": {
                    "type": "object",
                    "description": "restore: the keys to set, e.g. from a previous get",
                },
                "resetMissing": {
                    "type": "boolean",
                    "description": "restore: also reset keys NOT given (VaM's default; off)",
                },
            },
            "required": ["mode", "storable"],
            "additionalProperties": False,
        },
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_invoke_action ------------------------------------------------------------------
    # P3-15. The native-action primitive. AUDIO_GATED=TRUE, unlike every other tool here: an action
    # is the one core op whose NAME alone cannot tell you whether it makes a sound, so it meets the
    # audio routing in `_authorize_op` (ledger #6, D-048): an output-state action is refused with a
    # pointer. P1-13 (a): the bridge PLAYS audio-clip actions (playback is an ordinary control).
    #
    # It is deliberately NOT a general invoke-anything primitive (SPEC.md:761): the bridge refuses
    # the two FILE-PATH registries, so a path can only reach VaM through load_scene or apply_preset,
    # which scope it. That is why this tool has no `package_arg` -- it cannot load content.
    spec = CoreToolSpec(
        "vam_core_invoke_action",
        "invoke_action",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=True,
        required=("storable",),
        # `atom` moved to optional alongside `scope` for the same reason as get_param/set_param
        # above: a SESSION-scope plugin's action was previously unreachable (`ui tree` could name
        # the route via `prefer.action` and this tool had no way to take it, because the plugin's
        # host atom has an empty uid). `action` stays optional -- omitting it is the DISCOVERY call.
        optional=("atom", "scope", "action", "value"),
        target_storable_arg="storable",
        # The write target's param is the ACTION NAME, supplied per call rather than as a literal --
        # so a deny rule can name an individual action, not just the storable that hosts it.
        # NOTE: the target key is (storable, action) ONLY -- 'atom'/'scope' never enter it, so
        # scope-based addressing changes WHICH ATOM a call reaches but produces the exact same
        # target-deny/audio-gate key as the equivalent atom-addressed call. See _write_target.
        target_param_arg="action",
    )
    definition = ToolDefinition(
        name="vam_core_invoke_action",
        title="Invoke a native action on a storable",
        description=(
            "Fire a VaM action by name, such as SaveToStore1. OMIT action to list what a storable "
            "can do. invoked=true means it RAN, not what it achieved: verify by reading the param "
            "it changes. An audio-clip action (PlayNow...) takes value = a clip uid from "
            "vam_core_audio_info. A file-path action (a plugin's 'load from file') takes value = "
            "a file in the VaM install or a package address."
        ),
        input_schema=_INVOKE_ACTION_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_batch_read ---------------------------------------------------------------------
    definition = ToolDefinition(
        name="vam_core_batch_read",
        title="Read several things in one round trip",
        description=(
            "Run up to 8 DIFFERENT read tools in ONE round trip. Use it to sample a MOVING "
            "system: two atoms' body parts and a morph filter describe one instant only if "
            "taken together. Per-call round trips cap you near 1 Hz; batching reaches 8+ Hz. "
            "READ-ONLY -- mutating tools are refused, so issue writes individually. Each op is "
            "authorised separately and gets its own ok/error back."
        ),
        input_schema=_BATCH_READ_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(None, definition))

    # --- vam_core_describe_atom ------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_describe_atom",
        "describe_atom",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("atom", "scope", "storable", "category", "keyword", "offset", "limit"),
    )
    definition = ToolDefinition(
        name="vam_core_describe_atom",
        title="Describe atom",
        description=(
            "Find which storable holds a param, and its exact name, before get_param/set_param: "
            "lists an atom's storables/params. No filter lists the storables; 'storable' lists "
            "its params; a keyword without 'storable' searches every storable's params. One "
            "bounded, paginated page -- never a full dump (a Person has ~10k morphs)."
        ),
        input_schema=_DESCRIBE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out
