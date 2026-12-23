# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Audio sources: reading their state, changing the output.

One record per tool: its dispatch spec and its published definition. Assembled by
core_tools' loader. The tools' schemas are defined here too, above the records; pieces
several areas share are in schema_parts.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from vam_mcp.tools.plugins import _INVOKE_BINDING_SCHEMA
from vam_mcp.tools.posing import _MOTION_SCHEMA
from vam_mcp.tools.record import SCOPE_CAPABLE, ToolRecord
from vam_mcp.tools.schema_parts import (
    _O_BOOL,
    _O_NUM,
    _O_STR,
    _STORABLE_ATOM_PROP,
    _STORABLE_SCOPE_PROP,
    _out,
)
from vam_mcp.tools.ui import _UI_CLICK_SCHEMA, _UI_SET_SCHEMA

#: One `storable` description for every audio mode: the merged schema
#: would otherwise carry each mode's own wording, over the discoverability budget.
_AUDIO_STORABLE_PROP: dict[str, Any] = {
    "type": "string",
    "description": "The audio storable (e.g. HeadAudioSource), voice plugin or trigger holder; "
    "vam_core_audio_info lists them",
}


_AUDIO_CONFIRM_PROP: dict[str, Any] = {
    "type": "boolean",
    "description": "true when the control or command reads destructive (as the ordinary tool)",
}


def _audio_variant(schema: Mapping[str, Any]) -> dict[str, Any]:
    """`schema` with the audio modes' shared `storable` / `confirm` wording."""
    props = dict(schema["properties"])
    if "storable" in props:
        props["storable"] = _AUDIO_STORABLE_PROP
    if "confirm" in props:
        props["confirm"] = _AUDIO_CONFIRM_PROP
    return {**schema, "properties": props}


#: vam_core_audio_output mode 'ramp': the motion driver's PARAM drive,
#: started only (status and stop are the ordinary vam_core_motion, which touch what start chose).
_AUDIO_RAMP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{
            k: _MOTION_SCHEMA["properties"][k]
            for k in ("atom", "storable", "param", "profile", "seconds")
        },
        "restore": {
            "type": "boolean",
            "description": "put the volume back on stop (default false: a fade stays faded)",
        },
    },
    "required": ["storable", "param", "profile"],
    "additionalProperties": False,
}


#: `vam_core_audio_import`. One argument: the sound file on this computer.
_AUDIO_IMPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "file": {
            "type": "string",
            "description": (
                "A .wav, .mp3 or .ogg file on this computer (full path), e.g. "
                "'D:/Sounds/moan_01.wav'. It is copied into Saves/vam_mcp/audio/."
            ),
        },
    },
    "required": ["file"],
    "additionalProperties": False,
}


#: The bridge's audio_import reply plus the hub's two fields (`file`, `copied`).
_AUDIO_IMPORT_OUTPUT = _out(
    uid=_O_STR,
    displayName=_O_STR,
    category=_O_STR,
    path=_O_STR,
    ready=_O_BOOL,
    already=_O_BOOL,
    lengthSeconds=_O_NUM,
    seconds=_O_NUM,
    meansWhat=_O_STR,
    file=_O_STR,
    copied=_O_BOOL,
)


_AUDIO_INFO_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid whose audio state to read"},
        "includeClips": {
            "type": "boolean",
            "description": (
                "Include the scene's clip library (default true). That list is what you need to "
                "wire an audio trigger without playing anything to find out what exists."
            ),
        },
        "clipCategory": {
            "type": "string",
            "description": (
                "List the uids of ONE built-in clip category (e.g. 'FemaleMoan'). Without it, "
                "VaM's built-in library (~330 clips) is summarised: categories and total."
            ),
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_AUDIO_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": _STORABLE_ATOM_PROP,
        "scope": _STORABLE_SCOPE_PROP,
        "storable": {
            "type": "string",
            "description": "The audio storable: an AudioSource (e.g. HeadAudioSource) or a voice "
            "plugin's (plugin#N_...); vam_core_audio_info lists them",
        },
        "param": {"type": "string", "description": "The mute, volume or audio-device param"},
        "value": {"description": "New value (number or true/false); verified by read-back"},
    },
    "required": ["storable", "param", "value"],
    "additionalProperties": False,
}


_AUDIO_ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": _STORABLE_ATOM_PROP,
        "scope": _STORABLE_SCOPE_PROP,
        "storable": _AUDIO_STORABLE_PROP,
        "action": {"type": "string", "description": "The output action, e.g. Unmute"},
        "value": {"description": "The action's argument, when it takes one"},
    },
    "required": ["storable", "action"],
    "additionalProperties": False,
}


#: vam_core_audio_output mode 'trigger': a storable_json restore
#: that may write trigger actions aimed at audio output state, and must write at least one.
_AUDIO_TRIGGER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": _STORABLE_ATOM_PROP,
        "scope": _STORABLE_SCOPE_PROP,
        "storable": _AUDIO_STORABLE_PROP,
        "json": {
            "type": "object",
            "description": "The keys to restore: a trigger whose actions change sound",
        },
    },
    "required": ["storable", "json"],
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The audio tools' records, in this file's order."""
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

    # --- vam_core_audio_output -------------------------------------------------------------------
    # Audio OUTPUT state (mute, unmute, volume, an audio device) has its OWN tool,
    # so a client can gate "change my sound" apart from every other write. The SAME wire op as
    # set_param; `_authorize_op` lets only this tool write output state, and refuses it anything
    # else.
    spec = CoreToolSpec(
        "vam_core_audio_param",
        "set_param",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=True,
        required=("storable", "param", "value"),
        optional=("atom", "scope"),
    )
    definition = ToolDefinition(
        name="vam_core_audio_param",
        title="Change audio output",
        description=(
            "Mute or unmute audio, set a volume, or enable an audio device, on an atom's audio "
            "source or a voice plugin. The only tool that sets these directly (a scene, preset, "
            "plugin or button can still change them): set_param refuses them, so your "
            "client can gate this one on its own. Read back; vam_core_audio_info reads the "
            "current state first."
        ),
        input_schema=_audio_variant(_AUDIO_OUTPUT_SCHEMA),
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _SCOPE_CAPABLE_TOOLS:
    # It takes set_param's arguments, so set_param's scope and atom checks apply.
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_audio_action: vam_core_audio_output mode 'action' ---
    # An output-state ACTION ("Unmute", "Toggle Mute") has no other route: invoke_action
    # refuses it and the param mode cannot fire an action. The same wire op as invoke_action; the
    # audio inversion requires the action to BE output state.
    spec = CoreToolSpec(
        "vam_core_audio_action",
        "invoke_action",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=True,
        required=("storable", "action"),
        optional=("atom", "scope", "value"),
        target_storable_arg="storable",
        target_param_arg="action",
    )
    definition = ToolDefinition(
        name="vam_core_audio_action",
        title="Fire an audio output action",
        description=(
            "Fire an action that changes audio output (Unmute, Toggle Mute) on an audio storable "
            "or a voice plugin."
        ),
        input_schema=_AUDIO_ACTION_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- modes binding / ui / click ---------------------------------------------------------
    # A plugin's sound COMMAND ("Volume Up", "Toggle Mute") and a sound control that exists only
    # in a panel (a "Mute All" button, a voice plugin's volume slider) have no other route: the
    # ordinary tools refuse them by name or label. These reuse those tools' wire ops and argument
    # shapes; the hub requires the name or label to be sound (the same word matcher those tools
    # refuse on) and does not tell the bridge to block it.
    spec = CoreToolSpec(
        "vam_core_audio_binding",
        "bindings",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=True,
        required=("storable", "name"),
        optional=("atom", "scope", "confirm"),
        target_storable_literal="bindings",
        target_param_arg="name",
    )
    definition = ToolDefinition(
        name="vam_core_audio_binding",
        title="Run a sound command",
        description="Run a plugin's sound command (Volume Up, Toggle Mute) from its bindings.",
        input_schema=_audio_variant(_INVOKE_BINDING_SCHEMA),
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    spec = CoreToolSpec(
        "vam_core_audio_ui",
        "ui",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("ref", "label", "value"),
        optional=("confirm", "current", "row"),
        target_storable_literal="ui",
        target_param_literal="set",
        fixed_args={"mode": "set"},
    )
    definition = ToolDefinition(
        name="vam_core_audio_ui",
        title="Set a sound control in a panel",
        description="Set a sound control (a volume slider, a mute toggle) in a panel.",
        input_schema=_audio_variant(_UI_SET_SCHEMA),
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    spec = CoreToolSpec(
        "vam_core_audio_click",
        "ui",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("ref", "label"),
        optional=("confirm", "context", "open", "value", "row"),
        target_storable_literal="ui",
        target_param_literal="click",
        fixed_args={"mode": "click"},
    )
    definition = ToolDefinition(
        name="vam_core_audio_click",
        title="Press a sound button in a panel",
        description="Press a sound button (Mute All, Unmute) in a VaM or plugin panel.",
        input_schema=_audio_variant(_UI_CLICK_SCHEMA),
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- mode ramp: fade a volume over time ------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_audio_ramp",
        "motion",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=True,
        required=("storable", "param", "profile"),
        optional=("atom", "seconds", "restore"),
        target_resolver=_motion_target,
        fixed_args={"mode": "start"},
    )
    definition = ToolDefinition(
        name="vam_core_audio_ramp",
        title="Ramp a volume over time",
        description="Ramp a volume over time with the motion driver (vam_core_motion stops it).",
        input_schema=_audio_variant(_AUDIO_RAMP_SCHEMA),
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- mode trigger: write a trigger aimed at sound --------------------------------------
    # The agent can fire what it writes (a button, a collision trigger, a playing Timeline), so
    # writing one IS changing output state: it lives in the gated tool, not in storable_json.
    spec = CoreToolSpec(
        "vam_core_audio_trigger",
        "storable_json",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("storable", "json"),
        optional=("atom", "scope"),
        target_storable_arg="storable",
        target_param_literal="__json__",
        fixed_args={"mode": "restore"},
    )
    definition = ToolDefinition(
        name="vam_core_audio_trigger",
        title="Write a trigger that changes sound",
        description="Write a trigger whose actions change sound (mute, a volume).",
        input_schema=_AUDIO_TRIGGER_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_audio_info ---------------------------------------------------------------------
    # READ-ONLY BY CONSTRUCTION, and the declaration here is one of three independent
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
    spec = CoreToolSpec(
        "vam_core_audio_info",
        "audio_info",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=("includeClips", "clipCategory"),
    )
    definition = ToolDefinition(
        name="vam_core_audio_info",
        title="Read audio state",
        description=(
            "READ an atom's audio: its sources (volume, pitch, loop, muted, playing, current "
            "clip, time / clipLength), any plugin audio config such as a VAMMoan-class voice, "
            "and the scene's "
            "and VaM's built-in clip libraries (the uids invoke_action plays). Use it to wire "
            "an audio trigger WITHOUT playing anything to find "
            "out what exists. Reads only -- it never plays, stops, mutes or re-volumes."
        ),
        input_schema=_AUDIO_INFO_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_audio_import -------------------------------------------------------------------
    # Hub-handled (router -> CoreDispatcher.audio_import): the
    # hub copies the file into the write scope first, then sends the bridge's audio_import op.
    definition = ToolDefinition(
        name="vam_core_audio_import",
        title="Import a sound file",
        description=(
            "Add a .wav, .mp3 or .ogg file on this computer to the open scene's audio "
            "library, so the scene can play it. It is copied into Saves/vam_mcp/audio/ (never "
            "over a different file) and loaded by VaM. Play it with vam_core_invoke_action "
            "(PlayNow, value = the returned uid). Saved with the scene."
        ),
        input_schema=_AUDIO_IMPORT_SCHEMA,
        output_schema=_AUDIO_IMPORT_OUTPUT,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(None, definition))
    return out
