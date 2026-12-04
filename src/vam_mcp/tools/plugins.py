# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Plugins, their Keybindings commands, and scene buttons.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.tools.record import SCOPE_CAPABLE, ToolRecord
from vam_mcp.tools.schema_parts import SCOPE_VALUES

#: Shared by the three plugin tools -- one definition so the scopes cannot drift apart.
_PLUGIN_SCOPE_PROP: dict[str, Any] = {
    "type": "string",
    "enum": list(SCOPE_VALUES),
    "description": (
        "atom = the named atom's plugins; scene = CoreControl's; session = the "
        "SessionPluginManager's (persists across scene loads)."
    ),
}


_PLUGIN_ATOM_PROP: dict[str, Any] = {
    "type": "string",
    "description": (
        "Atom uid. REQUIRED for scope=atom; passing it alongside scope=scene/session is REFUSED "
        "as ambiguous (it used to be silently ignored)."
    ),
}


_LIST_PLUGINS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"scope": _PLUGIN_SCOPE_PROP, "atom": _PLUGIN_ATOM_PROP},
    "required": ["scope"],
    "additionalProperties": False,
}


_ADD_PLUGIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": _PLUGIN_SCOPE_PROP,
        "atom": _PLUGIN_ATOM_PROP,
        "url": {
            "type": "string",
            "description": (
                "Full plugin path, e.g. "
                "'Creator.Pack.1:/Custom/Scripts/Creator/Thing/Thing.cslist' (.cs/.cslist/.dll). "
                "A .latest/.minN version is PINNED to the one VaM would load (the newest "
                "enabled; the reply's pinnedFrom says so), because VaM does not resolve .latest "
                "inside a multi-file .cslist."
            ),
        },
        "timeout": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 30,
            "description": "Seconds to wait for the script to compile (default 5, max 30).",
        },
    },
    "required": ["scope", "url"],
    "additionalProperties": False,
}


_REMOVE_PLUGIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": _PLUGIN_SCOPE_PROP,
        "atom": _PLUGIN_ATOM_PROP,
        "uid": {
            "type": "string",
            "description": "Plugin uid from vam_core_list_plugins, e.g. 'plugin#0'.",
        },
    },
    "required": ["scope", "uid"],
    "additionalProperties": False,
}


_RELOAD_PLUGIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": _PLUGIN_SCOPE_PROP,
        "atom": _PLUGIN_ATOM_PROP,
        "uid": {
            "type": "string",
            "description": "Plugin uid from vam_core_list_plugins, e.g. 'plugin#0'.",
        },
        "timeout": {
            # Bounded like add_plugin's (the bridge clamps both to [0.5, 30]): out of range is
            # refused, not silently changed (review of Task 10 step 6, M-1).
            "type": "number",
            "minimum": 0.5,
            "maximum": 30,
            "description": "Seconds to wait for the recompile (default 5, max 30).",
        },
    },
    "required": ["scope", "uid"],
    "additionalProperties": False,
}


_PRESS_BUTTON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "The UIButton atom's uid (from list_atoms)."},
    },
    "required": ["atom"],
    "additionalProperties": False,
}


#: P4-29. `scope`/`atom` reuse the plugin vocabulary verbatim -- the same words `list_plugins`
#: takes, because they name the same three hosts. `storable` is the id `vam_core_list_plugins`
#: reports under `storables`.
_BINDINGS_TARGET_PROPS: dict[str, Any] = {
    "scope": _PLUGIN_SCOPE_PROP,
    "atom": _PLUGIN_ATOM_PROP,
    "storable": {
        "type": "string",
        "description": (
            "Storable id from vam_core_list_plugins 'storables', e.g. "
            "'plugin#0_JayJayWon.BrowserAssist'. Optional when listing (omit to sweep the host); "
            "REQUIRED to invoke."
        ),
    },
}


_BINDINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": dict(_BINDINGS_TARGET_PROPS),
    "additionalProperties": False,
}


_INVOKE_BINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": dict(
        _BINDINGS_TARGET_PROPS,
        name={
            "type": "string",
            "description": (
                "Command name exactly as vam_core_bindings reported it, e.g. 'Open UI: Scenes'. "
                "Matched case-sensitively."
            ),
        },
        confirm={
            "type": "boolean",
            "description": (
                "Required only for a destructive-looking name (delete/remove/overwrite/save/reset/"
                "clear/erase). Never satisfies the audio refusal."
            ),
        },
    ),
    "required": ["storable", "name"],
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The plugins tools' records, in this file's order."""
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

    # --- vam_core_bindings -----------------------------------------------------------------------
    # P4-29 -- the Keybindings actions-provider protocol, split across TWO tools over ONE bridge op.
    #
    # Why this exists at all: a plugin's registered actions are NOT the whole plugin. BrowserAssist
    # registers ONE action on its storable and publishes 42 more through
    # `OnBindingsListRequested`, where `vam_core_invoke_action` structurally cannot see them. The
    # same is true of Timeline, Embody and UIAssist.
    #
    # Why two tools and not one with an optional `name`: `required`/`optional` is an ALLOWLIST, so
    # leaving `name` off the READ tool makes it STRUCTURALLY unable to invoke anything -- a stronger
    # guarantee than a mode flag, and it keeps discovery at READ permission instead of dragging
    # every caller who merely wants to LOOK through a mutating class.
    spec = CoreToolSpec(
        "vam_core_bindings",
        "bindings",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("atom", "scope", "storable"),
    )
    definition = ToolDefinition(
        name="vam_core_bindings",
        title="List a plugin's Keybindings commands",
        description=(
            "List the commands a plugin publishes through the Keybindings plugin's "
            "actions-provider protocol (fire one with vam_core_invoke_binding) -- SEPARATE from "
            "vam_core_invoke_action's actions, and usually far more numerous. Omit 'storable' to "
            "sweep a host; only storables that ANSWER are listed. Read-only but not inert: it "
            "ASKS each plugin to build its list, so the answer reflects their state now."
        ),
        input_schema=_BINDINGS_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _BATCH_READ_EXCLUDED:
    # P4-29: EXACTLY the get_transform case. The listing and the invoke share the wire op
    # 'bindings', so putting it on the bridge's allow-list would admit the INVOKE to a batch -- and
    # an invoke inside a batch runs a plugin's arbitrary delegate under a frame's request id. The
    # read is cheap and standalone anyway; nothing about it wants a batch.
    # In _SCOPE_CAPABLE_TOOLS:
    # P4-29. Added after a live run reached the BRIDGE's ambiguity refusal -- which is proof the
    # hub had forwarded a contradictory call instead of catching it. The bridge refusing is the
    # backstop working, not the design.
    batch_excluded = (
        "its wire op 'bindings' is shared with vam_core_invoke_binding, so admitting it to a batch "
        "would admit a call that INVOKES a plugin command. (The listing runs plugin code too -- it "
        "asks each provider to build its list -- but building a list is bounded and side-effect "
        "free by the protocol's contract, where an invoke is arbitrary.) Call it on its own"
    )
    out.append(
        ToolRecord(
            spec, definition, tables=frozenset({SCOPE_CAPABLE}), batch_excluded=batch_excluded
        )
    )

    # --- vam_core_invoke_binding -----------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_invoke_binding",
        "bindings",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        # AUDIO-GATED, on the invariant's insistence rather than mine. The first draft set this
        # False, reasoning that a binding has no readable value so the audio check could prove
        # nothing -- and
        # `test_every_OTHER_writer_pins_its_param_so_it_cannot_express_an_audio_write` caught
        # it immediately: a writer with a CALLER-CHOSEN param and no audio gate is by definition
        # able to name an audio target. The reasoning was half right and the conclusion was wrong.
        # `is_output_state` keys on the NAME, so "Toggle Mute" is routed here exactly as
        # it is anywhere else; what the missing value really means is that a volume REDUCTION can
        # never be proven, i.e. the gate is STRICTER here, not inapplicable. The name-keyed guard in
        # `_UI_AUDIO_GUARDED_TOOLS` sits in front of it and catches the phrasings
        # `detect_audio_effect` does not (it keys on the storable, which is the literal "bindings").
        audio_gated=True,
        required=("storable", "name"),
        optional=("atom", "scope", "confirm"),
        # The write target is (bindings, <command name>), so a deny rule can name one command.
        target_storable_literal="bindings",
        target_param_arg="name",
    )
    definition = ToolDefinition(
        name="vam_core_invoke_binding",
        title="Run a plugin's published command",
        description=(
            "Fire one command from vam_core_bindings. 'storable' is REQUIRED: names collide "
            "across plugins ('Open UI' is published by several) and a bare name could run the "
            "wrong one. Returns invoked=true meaning it RAN, not what it achieved -- a binding "
            "is an opaque delegate with nothing to diff, so verify with a screenshot or a "
            "read. Destructive-looking names need confirm; audio names are refused outright."
        ),
        input_schema=_INVOKE_BINDING_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _SCOPE_CAPABLE_TOOLS: with vam_core_bindings (P4-29; see its record above).
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_list_plugins -------------------------------------------------------------------
    # P3-09. Three tools rather than one with an `action` argument: an agent picks by NAME, and a
    # caller must never be unsure whether it just listed or just loaded something.
    spec = CoreToolSpec(
        "vam_core_list_plugins",
        "list_plugins",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("scope",),
        optional=("atom",),
    )
    definition = ToolDefinition(
        name="vam_core_list_plugins",
        title="List plugins at a scope",
        description=(
            "List the MVRScript plugins on an atom, the scene (CoreControl) or the session, and "
            "whether each is running. Each row has uid, url, scriptControllers and storables; "
            "scriptControllers=0 means the ENTRY exists but the script is not running. "
            "'storables' are the ids invoke_action/get_param/set_param take -- the only route "
            "to a SESSION plugin, whose host atom has an empty uid."
        ),
        input_schema=_LIST_PLUGINS_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _SCOPE_CAPABLE_TOOLS:
    # The plugin-management trio, which used to take `atom` and SILENTLY IGNORE it for
    # scope='scene'/'session'. For list_plugins that is merely confusing; for add_plugin and
    # remove_plugin it means loading or REMOVING a plugin somewhere the caller did not intend,
    # with a successful-looking reply. `scope` is mandatory for these three, so the "missing
    # atom" half of the rule only ever fires for scope='atom' -- exactly as before.
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_add_plugin ---------------------------------------------------------------------
    # SLOW because VaM compiles the script asynchronously -- the op polls for a script controller to
    # appear rather than returning the moment the entry exists.
    #
    # AUDIO: a third-party plugin can certainly make sound, and no audio routing sees it. That
    # is the ledger #6 CONTENT-1 residual risk already recorded for opaque plugin code, not a new
    # hole: the gate keys on a (storable, param) target, and a plugin's FUTURE behaviour has no such
    # key. The control is that loading one is a MUTATE needing the same authorisation as any write.
    spec = CoreToolSpec(
        "vam_core_add_plugin",
        "add_plugin",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("scope", "url"),
        optional=("atom", "timeout"),
        # The URL is the write target the fixed deny list sees.
        target_storable_arg="url",
        target_param_literal="add_plugin",
    )
    definition = ToolDefinition(
        name="vam_core_add_plugin",
        title="Load a plugin at a scope",
        description=(
            "Load an MVRScript plugin via VaM's own CreatePlugin. Waits for the script to "
            "COMPILE and fails if no script controller appears -- so success means it is "
            "running, not merely listed. Checkpoint first (vam_core_checkpoint): a plugin can "
            "change scene state. Session scope survives scene loads."
        ),
        input_schema=_ADD_PLUGIN_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _SCOPE_CAPABLE_TOOLS: the plugin-management trio (see vam_core_list_plugins).
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_remove_plugin ------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_remove_plugin",
        "remove_plugin",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("scope", "uid"),
        optional=("atom",),
        target_storable_arg="uid",
        target_param_literal="remove_plugin",
    )
    definition = ToolDefinition(
        name="vam_core_remove_plugin",
        title="Remove a plugin",
        description=(
            "Remove a plugin by uid (from vam_core_list_plugins) and verify it is gone by "
            "re-reading the list. An unknown uid is refused rather than reported as a "
            "successful no-op."
        ),
        input_schema=_REMOVE_PLUGIN_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _SCOPE_CAPABLE_TOOLS: the plugin-management trio (see vam_core_list_plugins).
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_reload_plugin ------------------------------------------------------------------
    # P8-04. SLOW because the op polls for NEW script controllers (up to 30 s if the caller asks;
    # a package that needs the user's confirmation compiles only after they answer).
    # MUTATE because it re-runs the plugin's code, exactly as add_plugin does. No package_arg: it
    # reloads what is already loaded and names no new package.
    spec = CoreToolSpec(
        "vam_core_reload_plugin",
        "reload_plugin",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("scope", "uid"),
        optional=("atom", "timeout"),
        target_storable_arg="uid",
        target_param_literal="reload_plugin",
    )
    definition = ToolDefinition(
        name="vam_core_reload_plugin",
        title="Reload a plugin from disk",
        description=(
            "Reload a plugin from disk (VaM's own ReloadPluginWithUID -- the green Reload "
            "button) and WAIT for the recompile: success only when NEW script controllers "
            "appear. A compile error times out as reloaded:false; VaM logs the error."
        ),
        input_schema=_RELOAD_PLUGIN_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({SCOPE_CAPABLE})))

    # --- vam_core_press_button -------------------------------------------------------------------
    # P8-10. MUTATE, like invoke_action (D-035, user ruling 2026-10-15 -- it was UNSAFE per
    # SPEC 15). A trigger runs what the scene's author wired; VaM is the user's own sandbox, audio
    # is governed at the system level and browser URLs by VaM's own whitelist.
    spec = CoreToolSpec(
        "vam_core_press_button",
        "press_button",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("atom",),
        optional=(),
        target_storable_arg="atom",
        target_param_literal="press_button",
    )
    definition = ToolDefinition(
        name="vam_core_press_button",
        title="Press a UIButton atom",
        description=(
            "Press a scene UIButton atom, firing its authored trigger through VaM's own click "
            "path (invoke_action cannot). The trigger runs whatever the scene's author wired "
            "-- even a scene load. Refuses what a user could not click. Verify the trigger's "
            "EFFECT by reading what it changes."
        ),
        input_schema=_PRESS_BUTTON_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    # --- vam_core_security_pref -------------------------------------------------------------------
    # Refusal audit phase 6c (#12, #13). VaM's own security preferences (UserPreferences' bool
    # properties, Cecil-grounded; the setter is the user's own click and saves). Every other route
    # to them stays refused; this one is CLIENT-GATED (router.CLIENT_GATED_TOOLS): the user's client
    # asks about the exact preference and value by this tool's name, and vam_invoke refuses it.
    # target_param_literal, so the generic deny list (which refuses these names on every OTHER
    # tool) does not refuse the one tool made for them.
    spec = CoreToolSpec(
        "vam_core_security_pref",
        "security_pref",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("pref", "value"),
        optional=(),
        target_storable_literal="UserPreferences",
        target_param_literal="security_pref",
    )
    definition = ToolDefinition(
        name="vam_core_security_pref",
        title="Change one of VaM's security settings",
        description=(
            "Turn one of VaM's own security settings on or off (plugins, plugin network "
            "access, the Hub and its downloader, the web browser, non-whitelisted domains), as "
            "the user's click in VaM's preferences does; it is saved. Only when the user asked "
            "for that setting: it widens what plugins and the web can do. Their client asks "
            "every time."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "pref": {
                    "type": "string",
                    "enum": [
                        "enableWebBrowser",
                        "allowNonWhitelistDomains",
                        "enableWebBrowserProfile",
                        "enableWebMisc",
                        "enableHub",
                        "enableHubDownloader",
                        "enablePlugins",
                        "allowPluginsNetworkAccess",
                        "alwaysAllowPluginsDownloadedFromHub",
                    ],
                },
                "value": {"type": "boolean", "description": "true turns it on, false off"},
            },
            "required": ["pref", "value"],
            "additionalProperties": False,
        },
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out
