# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Atoms, VaM's own commands, its state and its log.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.tools.record import ToolRecord, TwoCallRecord
from vam_mcp.tools.schema_parts import (
    _O_BOOL,
    _O_STR,
    _VEC3,
    LIST_ATOMS_DEFAULT_PAGE,
    LIST_ATOMS_MAX_PAGE,
    _out,
)

_ADD_ATOM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {
            "type": "string",
            "description": (
                "Atom type, e.g. 'Person', 'InvisibleLight', 'Cube'. An unknown type fails "
                "with the available list rather than a bare refusal."
            ),
        },
        "id": {
            "type": "string",
            "description": (
                "Desired uid. If taken, a suffix is added and idWasAdjusted is set -- address the "
                "atom by the returned 'created' value, never by the id you asked for."
            ),
        },
        "position": {
            **_VEC3,
            "description": "Optional world position for the atom's main controller.",
        },
    },
    "required": ["type"],
    "additionalProperties": False,
}


_ATOM_STATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Atom uid"},
        "on": {
            "type": "boolean",
            "description": "Enable/disable the atom. THIS is what stops it rendering.",
        },
        "hidden": {
            "type": "boolean",
            "description": (
                "Hide it from VaM's ATOM LIST (the selector UI). It does NOT stop the atom "
                "rendering -- measured live, and Atom.hidden resolves to SyncHiddenAtoms, which "
                "only maintains uid lists. Use 'on' to make something disappear."
            ),
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_GET_STATE_OUTPUT = _out(
    gameMode=_O_STR,
    frozen=_O_BOOL,
    autoSimulation=_O_BOOL,
    # G-037 item 7: present only while autoSimulation is off -- the readable holder (worldUi /
    # pauseSetting / internal) and the route that clears it (a scene load, for the world UI).
    physicsPaused=_out(by=_O_STR, fix=_O_STR, also=_O_STR),
    loading=_O_BOOL,
    ready=_O_BOOL,
    scene=_O_STR,
    activeUI=_O_STR,
    mainMenuTab=_O_STR,
    fileBrowserOpen=_O_BOOL,
    showHiddenAtoms=_O_BOOL,
    selectMode=_O_STR,  # G-018: the sphere pick VaM is waiting on ("Off" when none)
    selection=_out(atom=_O_STR, controller=_O_STR),
    openPanels={"type": "array"},
    # G-028: VaM's NATIVE possession slots -> "atom:controller" held (a bare controller name if it
    # has no atom), "" for none, "unavailable" if this VaM build lacks the slot. Embody marks
    # controllers possessed but fills no slot, and VaM keeps the head slot after a pose cuts the
    # link: pair a slot with get_transform's possessed/linkTo.
    possession=_out(
        head=_O_STR,
        leftHand=_O_STR,
        rightHand=_O_STR,
        leapLeftHand=_O_STR,
        leapRightHand=_O_STR,
        **{f"tracker{i}": _O_STR for i in range(1, 9)},
    ),
)


_LIST_ATOMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "description": "Only atoms of this type (e.g. 'Person')"},
        "keyword": {"type": "string", "description": "Only atoms whose uid contains this"},
        "offset": {"type": "integer", "minimum": 0, "description": "Page start (default 0)"},
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": LIST_ATOMS_MAX_PAGE,
            "description": (
                f"Page size (default {LIST_ATOMS_DEFAULT_PAGE}, max {LIST_ATOMS_MAX_PAGE})"
            ),
        },
    },
    "additionalProperties": False,
}


_VAM_LOG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "which": {
            "type": "string",
            "enum": ["errors", "messages", "both"],
            "description": "Which log to read (default both).",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 500,
            "description": "Most lines returned per log, newest kept (default 50).",
        },
        "afterErrorCount": {
            "type": "integer",
            "minimum": 0,
            "description": "errorCount from an earlier read: return only errors logged since.",
        },
        "afterMessageCount": {
            "type": "integer",
            "minimum": 0,
            "description": "messageCount from an earlier read: return only messages logged since.",
        },
    },
    "required": [],
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The atoms tools' records, in this file's order."""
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

    # --- vam_core_list_atoms ---------------------------------------------------------------------
    # P4-26. Both are ordinary READS; what kept them out of the table was their bespoke dispatch,
    # not their nature. Their argument prep and response bounding now live in `PAGED_READS`, which
    # every path consults -- so having a spec here no longer means losing either guard.
    #
    # `required=()` for describe_atom is not a weakening: "an atom unless a host-selecting scope"
    # is a CONDITIONAL rule that a flat allowlist cannot express, enforced in
    # `_validate_scope_and_atom`; no filter lists storables only (`_describe_atom_wire_args`).
    spec = CoreToolSpec(
        "vam_core_list_atoms",
        "list_atoms",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("type", "keyword", "offset", "limit"),
    )
    definition = ToolDefinition(
        name="vam_core_list_atoms",
        title="List atoms",
        description=(
            "List the scene's atoms, paginated. Start here: every atom-scoped tool needs a "
            "uid, and VaM RENAMES atoms on scene load, so a name from a scene file is "
            "unreliable. Entries give {id, type, position, on, hidden}, plus headPosition "
            "for a Person. `position` is the main CONTROLLER -- the point you can move and "
            "frame; on a Person that is the FEET, so frame headPosition."
        ),
        input_schema=_LIST_ATOMS_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_add_atom -----------------------------------------------------------------------
    # P3-14. SLOW because it wraps VaM's own AddAtomByType coroutine AND then polls for the atom to
    # become resolvable -- the atom is not there when that coroutine returns.
    spec = CoreToolSpec(
        "vam_core_add_atom",
        "add_atom",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("type",),
        optional=("id", "position"),
        # The write target is the atom TYPE. Not a storable, but the meaningful thing to deny on:
        # "may this principal add a Person" is a real policy question, while "which storable does
        # an add touch" has no answer.
        target_storable_arg="type",
        target_param_literal="add_atom",
    )
    definition = ToolDefinition(
        name="vam_core_add_atom",
        title="Add an atom",
        description=(
            "Create an atom (Person, InvisibleLight, Cube, ...). Waits for it to actually "
            "exist and reports what it can SEE, never just the uid you asked for. If the id "
            "was taken it is suffixed and idWasAdjusted is set -- use 'created'. With a "
            "position it waits (max 3 s) for the body to stop moving; settled=false: still "
            "moving or physics paused, so a child parented now gets dragged."
        ),
        input_schema=_ADD_ATOM_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_set_atom_state -----------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_set_atom_state",
        "set_atom_state",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("atom",),
        optional=("on", "hidden"),
        target_storable_arg="atom",
        target_param_literal="atom_state",
    )
    definition = ToolDefinition(
        name="vam_core_set_atom_state",
        title="Enable or hide an atom",
        description=(
            "Turn an atom off or on ('on': this is what stops it rendering), or hide it from "
            "VaM's atom list ('hidden': it STILL renders). State is READ BACK from VaM rather "
            "than echoed; a 'note' appears if the change did not take."
        ),
        input_schema=_ATOM_STATE_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_command ------------------------------------------------------------------------
    # G-014. MUTATE like scene_stop, for the same reason plus one: it changes VaM's state, and
    # VaM's own setter can freeze or UNFREEZE animation on the way (auto-freeze on Edit). Both
    # halves of the target are literals, so no argument can aim the write anywhere else.
    # P1-7 + P1-4 (audit 03; D-039): ONE tool over an allow-list of VaM's own methods (selection,
    # isolate-edit exit, rename, re-parent), each verified by effect in the bridge. All reversible.
    spec = CoreToolSpec(
        "vam_core_command",
        "command",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("command",),
        optional=("atom", "controller", "name", "parent", "frames", "on"),
        target_storable_literal="scene",
        target_param_literal="command",
    )
    definition = ToolDefinition(
        name="vam_core_command",
        title="Run one of VaM's own commands",
        description=(
            "Run a VaM command and verify it took: select {atom, controller?} (camera stays), "
            "clear_selection, exit_isolate_edit, rename_atom {atom, name} (renamedTo is the "
            "real name), set_parent {atom, parent} ('' clears), reset_physics {frames} (VaM's "
            "pause/reset: physics holds, then resumes), show_hidden_atoms {on}, "
            "select_target {atom, controller} (answer VaM's sphere pick). Verify: "
            "vam_core_get_state."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "enum": [
                        "select",
                        "clear_selection",
                        "exit_isolate_edit",
                        "rename_atom",
                        "set_parent",
                        "reset_physics",
                        "show_hidden_atoms",
                        "select_target",
                    ],
                    "description": (
                        "select_target answers the sphere pick VaM is showing (get_state "
                        "selectMode, e.g. a plugin's possess-and-align) exactly as clicking "
                        "that sphere would, and reports modeBefore/modeAfter and "
                        "possessedBefore/possessed. Possess-and-align MOVES THE VIEW into that "
                        "head (VaM's own effect). Possess and two-stage picks are refused: VaM "
                        "completes them only by a VR controller grab."
                    ),
                },
                "atom": {"type": "string"},
                "frames": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 600,
                    "description": "reset_physics: frames to hold physics (default 30)",
                },
                "on": {"type": "boolean", "description": "show_hidden_atoms: the state wanted"},
                "controller": {
                    "type": "string",
                    "description": (
                        "select / select_target: e.g. 'head' or 'headControl'; select may "
                        "omit it for the main controller"
                    ),
                },
                "name": {"type": "string", "description": "rename_atom: the new name"},
                "parent": {"type": "string", "description": "set_parent: '' clears it"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_get_state ----------------------------------------------------------------------
    # VaM's own Message Log / Error Log (owner, 2026-11-12; audit 03 rank 5). A pure read of the two
    # strings VaM's panels display. The motivating case is a plugin reload whose compile error only
    # the Error Log shows.
    # P1-10 (audit 02 I3a; D-039): the missing "get" half of game_mode, scene_stop/play,
    # ui_activate/close and the selection, as ONE read.
    spec = CoreToolSpec(
        "vam_core_get_state",
        "get_state",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=(),
    )
    definition = ToolDefinition(
        name="vam_core_get_state",
        title="Read VaM's session state",
        description=(
            "READ VaM's session state: Play/Edit mode, frozen (+autoSimulation), "
            "loading/ready, the scene, the UI and menu tab, a file dialog, the selection, open "
            "plugin panels, "
            "and what VaM's NATIVE possession slots hold (head, hands, Leap hands, trackers; "
            "Embody fills none; pair with get_transform's possessed/linkTo). Checks the effect "
            "of set_mode and ui_panel."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        output_schema=_GET_STATE_OUTPUT,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_vam_log ------------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_vam_log",
        "vam_log",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("which", "limit", "afterErrorCount", "afterMessageCount"),
    )
    definition = ToolDefinition(
        name="vam_core_vam_log",
        title="Read VaM's message and error logs",
        description=(
            "READ VaM's own Message Log and Error Log -- the text the user sees in those "
            "panels -- newest last, with VaM's running counts. After a plugin reload, pass "
            "afterErrorCount from a read taken before it to see only new errors (e.g. a "
            "compile failure). Reads only; never clears either log. VaM closed or crashed: "
            "vam_process {mode: 'logs'} reads its log files."
        ),
        input_schema=_VAM_LOG_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_browser -----------------------------------------------------------------------
    # Refusal audit phase 2b (#14). A web page in a WebBrowser or WebPanel atom had NO route: the
    # bridge's url rule refuses a web address in every url param. This one tool opens one, through
    # VaM's own address param (BrowserGUI.url) after VaM's own two gates (the web browser setting,
    # the site whitelist), and is CLIENT-GATED (router.CLIENT_GATED_TOOLS) and a GRANT tool: the
    # user's client asks about the exact address, by this tool's name, every time.
    spec = CoreToolSpec(
        "vam_core_browser",
        "browser",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("atom", "url"),
        optional=(),
        target_storable_literal="BrowserGUI",
        target_param_literal="url",
    )
    definition = ToolDefinition(
        name="vam_core_browser",
        title="Open a web page in a VaM browser",
        description=(
            "Open a web page (https://...) or a page on this computer (file:///C:/...) in a "
            "WebBrowser or WebPanel atom, as typing it in that browser's address bar does. Only "
            "when the user asked for that page: their client asks every time. VaM's web browser "
            "setting and site list apply (checked on the real site); a blocked page changes "
            "nothing."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "atom": {
                    "type": "string",
                    "description": "the WebBrowser or WebPanel atom's uid",
                },
                "url": {
                    "type": "string",
                    "description": "the full address: https://..., http://... or file:///C:/...",
                },
            },
            "required": ["atom", "url"],
            "additionalProperties": False,
        },
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out


def two_call_records() -> list[TwoCallRecord]:
    """The atoms area's two-call (preview + commit) ops, in file order."""
    # Imported here, not at module level, for the same reason as records() above.
    from vam_mcp.core_tools import (
        IrreversibleOpSpec,
    )

    out: list[TwoCallRecord] = []

    # --- vam_core_remove_atom (two-call) --------------------------------------------------------
    spec = IrreversibleOpSpec("vam_core_remove_atom", "remove_atom", ("atom",))
    effect = "deletes an atom (a person or object) from the scene"
    out.append(TwoCallRecord(spec, effect))
    return out
