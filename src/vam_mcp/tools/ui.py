# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: VaM's and plugins' UI panels, widgets and the file dialog.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.tools.record import CONTENT_SCOPED, ToolRecord

_UI_TREE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "keyword": {
            "type": "string",
            "description": (
                "Only widgets whose label contains this (case-insensitive). A dropdown with NO "
                "label matches on its current value instead, so it can be found by what it shows."
            ),
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "description": (
                "Max widgets to return (default 40). 'total' is always the real count, even when "
                "the page is truncated."
            ),
        },
        # P4-27 item 1. All three are optional and AND together (narrow, never conflict): the
        # bridge filters its owner-candidate list to matches BEFORE scanning for widgets, so a
        # scoped call is cheaper, not just narrower. Omitting all three keeps the pre-P4-27
        # behaviour -- every on-screen widget, including ones with no owner at all (VaM's own
        # menus), which can never match an owner field once one is given.
        "scope": {
            "type": "string",
            "enum": ["session", "scene", "atom"],
            "description": (
                "Only widgets owned by a plugin at this scope. Composes with 'atom'/'storable'. "
                "Omit all three to see EVERY on-screen widget, incl. VaM's own (ownerless) menus."
            ),
        },
        "atom": {
            "type": "string",
            "description": (
                "Only widgets owned by a plugin on this atom (uid), or plain rows built under "
                "it (their hostAtom). Composes with 'scope'/'storable'."
            ),
        },
        "storable": {
            "type": "string",
            "description": (
                "Only widgets owned by this plugin storable id, e.g. 'plugin#0_MyPlugin' (from "
                "vam_core_list_plugins). Composes with 'scope'/'atom' -- the same storable id can "
                "recur across different atoms, so pair it with 'atom' to pick one."
            ),
        },
        # UI gaps (b)/(c), 2026-11-20 (MacGruber's Benchmark shows its results as plain Text).
        "includeText": {
            "type": "boolean",
            "description": (
                "Also list plain UI Text (read-only rows: type 'Text', 'text', no ref), leaving "
                "out a listed widget's own caption. Rows then come in hierarchy order. Default "
                "false."
            ),
        },
        "hierarchy": {
            "type": "string",
            "description": (
                "Only rows under a place containing this (case-insensitive), e.g. 'Results/'; "
                "matched against EVERY named ancestor. A plain row's 'hierarchy' shows the root "
                "canvas, '...' where ancestors are left out, the 4 nearest, then its own "
                "GameObject name. A plugin widget (it has 'owner') has none."
            ),
        },
    },
    "additionalProperties": False,
}


_UI_ACTIVATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["session", "scene", "atom", "menu"],
            "description": (
                "session/scene open VaM's own plugin-manager tab (with 'storable', also that "
                "plugin's own panel). atom (needs 'atom') opens the atom's built-in panels, or "
                "with 'storable' ONE plugin's own panel. menu opens any main-menu 'tab'."
            ),
        },
        "tab": {
            "type": "string",
            "description": (
                "menu: e.g. TabUserPrefs. atom (no storable): a built-in panel tab, e.g. "
                "'Clothing' -- the reply lists the atom's tabs. Checked with VaM."
            ),
        },
        "atom": {
            "type": "string",
            "description": "Atom uid. REQUIRED for scope=atom; ignored for scene/session.",
        },
        "storable": {
            "type": "string",
            "description": (
                "A plugin's storable id, e.g. 'plugin#0_MyPlugin' (from vam_core_list_plugins): "
                "open that plugin's own panel. Omit for the tab's plugin list (session/scene) "
                "or the atom's built-in panels (atom)."
            ),
        },
    },
    "required": ["scope"],
    "additionalProperties": False,
}


_UI_SCROLL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ref": {
            "type": "string",
            "description": (
                "A widget ref from vam_core_ui_tree. Alone: scroll so that widget is at the top "
                "of the view. With 'to': scroll the scroll view it sits in."
            ),
        },
        "to": {
            "type": "string",
            "enum": ["top", "bottom", "up", "down"],
            "description": "Where to scroll: top, bottom, or about a view up or down.",
        },
        "label": {
            "type": "string",
            "description": "With 'ref': its label from the tree, re-checked so a recycled ref is "
            "refused.",
        },
        "scope": {
            "type": "string",
            "enum": ["session", "scene", "atom"],
            "description": "With 'storable' (no 'ref'): which plugins' panel.",
        },
        "atom": {"type": "string", "description": "Atom uid, for an atom plugin's panel."},
        "storable": {
            "type": "string",
            "description": "With no 'ref': the OPEN panel's plugin storable (and 'to').",
        },
    },
    "additionalProperties": False,
}


_UI_CLOSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scope": {
            "type": "string",
            "enum": ["session", "scene", "atom", "menu"],
            "description": (
                "Which plugins' panels: session, scene, or atom (on-atom plugins). menu closes "
                "VaM's main menu itself, putting back the UI that was up before it opened."
            ),
        },
        "atom": {
            "type": "string",
            "description": "Atom uid: limits scope=atom to that atom's plugins.",
        },
        "storable": {
            "type": "string",
            "description": (
                "One plugin's storable id (from vam_core_list_plugins). Omit to close every open "
                "panel in the scope."
            ),
        },
    },
    "required": ["scope"],
    "additionalProperties": False,
}


#: Shared by click/set -- the recycling guard. VaM recycles UI GameObjects in virtualised lists,
#: so 'ref' alone can resolve to a DIFFERENT row than the one a caller read; 'label' is the
#: widget's CURRENT label re-checked against what was recorded, and it is what catches that.
_UI_REF_PROPS: dict[str, Any] = {
    "ref": {
        "type": "string",
        "description": "Widget ref from vam_core_ui_tree, e.g. 'ui_12345'.",
    },
    "label": {
        "type": "string",
        "description": (
            "REQUIRED, and re-checked against the widget's CURRENT label before anything fires: "
            "VaM recycles UI GameObjects in virtualised lists, so a resolvable ref can still mean "
            "a different row than the one this label was read from. A widget the tree lists "
            'with no label ("") is refused, since every guard keys on the label (drive its '
            "param with vam_core_set_param), except a dropdown: click it with open plus its "
            "'value' or 'row', or set it with its 'current' or 'row'."
        ),
    },
    "confirm": {
        "type": "boolean",
        "description": (
            "Required (true) when the label reads destructive (delete/remove/overwrite/save/"
            "reset/clear/erase/quit/exit/new scene/new empty/load, case-insensitive substring; "
            "'preset' is not 'reset'; a CLICK on 'Load ...' ending in an ellipsis opens a "
            "picker, so it passes and reports pickerOpened). "
            "Refused with confirm_required otherwise, and nothing fires."
        ),
    },
}


_UI_CLICK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **_UI_REF_PROPS,
        "context": {
            "type": "string",
            "description": (
                "The row's 'context' from vam_core_ui_tree (which plugin a look-alike button such "
                "as 'Open Custom UI...' acts on). When given it is re-checked, so a recycled row "
                "is refused rather than pressed."
            ),
        },
        "row": {
            "type": "string",
            "description": (
                "For a dropdown the tree lists with label \"\": its 'row' from vam_core_ui_tree "
                "(the label of the control before it in the same row, plus its position, e.g. "
                "'Tracker 3 #2'), re-checked in place of the missing label. Use it when the "
                "dropdown's value is empty; one that shows a value needs that value too."
            ),
        },
        "open": {
            "type": "boolean",
            "description": (
                "Dropdowns only: true shows the popup's list (for a screenshot), false hides it. "
                "Chooses nothing; to choose, use vam_core_ui_set."
            ),
        },
        "value": {
            "type": "string",
            "description": (
                'With open, for a dropdown the tree lists with label "": its current value from '
                "the tree, re-checked in place of the missing label."
            ),
        },
    },
    "required": ["ref", "label"],
    "additionalProperties": False,
}


_UI_SET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **_UI_REF_PROPS,
        "row": {
            "type": "string",
            "description": (
                "For a dropdown the tree lists with label \"\": its 'row' from vam_core_ui_tree "
                "(the label of the control before it in the same row, plus its position, e.g. "
                "'Tracker 3 #2'), re-checked in place of the missing label. Use it when the "
                "dropdown's value is empty; one that shows a value needs that value too."
            ),
        },
        "current": {
            "type": "string",
            "description": (
                'For a dropdown the tree lists with label "": its CURRENT value from the tree, '
                "re-checked in place of the missing label. With no label, the destructive check "
                "reads your choice, and the audio check reads every choice of the control."
            ),
        },
        "value": {
            "description": (
                "New value: true/false for a toggle, a number for a slider (clamped to its "
                "range, reported if so), a string for a text field or a popup choice, or a "
                "colour as '#RRGGBB' or 'r,g,b'."
            ),
        },
    },
    "required": ["ref", "label", "value"],
    "additionalProperties": False,
}


_UI_FILE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {
            "type": "string",
            "enum": ["goto", "select", "state", "cancel", "name", "pick", "shortcut"],
            "description": (
                "'goto' navigates to 'path'. 'shortcut' presses the dialog's PACKAGE shortcut "
                "'shortcut': the way INTO a .var. 'name' types 'name' into a SAVE dialog's name "
                "field. 'pick' clicks the file 'name' here (where a click loads, it confirms: "
                "confirm=true). 'select' presses confirm: ALWAYS confirm=true; on a SAVE dialog it "
                "writes the typed name and OVERWRITES. 'cancel' presses Cancel. 'state' reads "
                "CurrentPath/SelectedPath and lists the package shortcuts."
            ),
        },
        "shortcut": {
            "type": "string",
            "description": (
                "For mode=shortcut: a PACKAGE shortcut's text or package, as mode=state "
                "lists them (folders: use goto); ignored otherwise."
            ),
        },
        "name": {
            "type": "string",
            "description": (
                "A file NAME (no path separators or '..') for mode=name or mode=pick; "
                "ignored otherwise."
            ),
        },
        "path": {
            "type": "string",
            "description": "Directory to navigate to. REQUIRED for mode=goto; ignored otherwise.",
        },
        "confirm": {
            "type": "boolean",
            "description": (
                "REQUIRED (true) for mode=select, unconditionally, and for a pick that "
                "confirms -- see 'mode'."
            ),
        },
        "target": {
            "type": "string",
            "description": (
                "For select or a confirming pick OUTSIDE Saves/: the file it loads or writes, as "
                "the refusal names it, so your client shows it. A save stays in Saves/ or Custom/."
            ),
        },
    },
    "required": ["mode"],
    "additionalProperties": False,
}


def records() -> list[ToolRecord]:
    """The ui tools' records, in this file's order."""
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

    # --- vam_core_ui_tree ------------------------------------------------------------------------
    # Task 9 (2026-08-21): the five `ui` MCP tools, one wire op (`ui`, bepinex/UiOps.cs +
    # UiFileOps.cs) mode-dispatched. Split the SAME way vam_core_sample/vam_core_wait_until_stable
    # already are: one CoreToolSpec per mode, `fixed_args` pins it so `mode` is in NEITHER
    # `required` NOR `optional` -- those two tuples are the argument ALLOWLIST
    # (`validate_args`), so leaving `mode` reachable would let one tool impersonate another and
    # the permission class on the design table would mean nothing.
    #
    # `tree`/`activate` are READS (writes=False): neither mutates the SCENE -- `activate`'s own
    # effect is on-screen only (which tab/panel is showing). OpClass.READ for BOTH, deliberately
    # not SLOW: `activate`'s bridge method returns as soon as `SetActiveUI`/`SetMainMenuTab` run
    # (synchronous C# calls) -- the ~0.5s tab-reassert coroutine it starts with `StartCoroutine`
    # is fire-and-forget AFTER the reply is already on the wire, so it never holds the hub's wait
    # the way a genuinely multi-frame op (`screenshot`, `checkpoint`) does. This project's
    # OpClass is about how long the WIRE CALL holds the lane before answering, not about whether
    # a background effect continues after -- the sibling's `BridgeServer.SlowOps` (a plan
    # reference that does not exist in this repo) does not apply here for the same reason.
    spec = CoreToolSpec(
        "vam_core_ui_tree",
        "ui",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        # P4-27 item 1: 'scope'/'atom'/'storable' narrow the bridge's candidate list BEFORE it
        # scans for widgets (see UiOps.cs's FilterOwnerCandidates) -- all three are optional and
        # AND together, mirroring vam_core_ui_activate's own scope/atom/storable trio below.
        optional=("keyword", "limit", "scope", "atom", "storable", "includeText", "hierarchy"),
        fixed_args={"mode": "tree"},
    )
    definition = ToolDefinition(
        name="vam_core_ui_tree",
        title="List on-screen UI widgets",
        description=(
            "List on-screen widgets: plugins' panels and VaM's own buttons and toggles "
            "(Open Custom UI..., Reload, a panel's Close). A plugin panel must be OPEN: "
            "ui_panel opens it. Narrow with scope/atom/storable, keyword or hierarchy; "
            "includeText adds plain Text (read-only). Each row's 'prefer' GUESSES a route: "
            "take only 'exact'; 'fuzzy' is a hint to VERIFY -- invoke_action fires whatever a "
            "wrong guess named."
        ),
        input_schema=_UI_TREE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # In _BATCH_READ_EXCLUDED:
    # Task 9: ui_* are OpClass.READ / writes=False at the HUB, so without this they would be
    # DERIVED as batchable -- but the bridge's own batch allow-list (P2-09: the op registry's
    # batch flags, bepinex/OpRegistry.cs) does not include 'ui' at all, for any mode. Admitting
    # them here would send a batch member the bridge answers `not_batchable` for, rather than the
    # clear hub-level rejection (with the real alternatives) a caller gets from
    # `batch_read_rejection` today.
    batch_excluded = (
        "its wire op 'ui' is not on the bridge's own batch allow-list, so a batched call would "
        "come back 'not_batchable' from the bridge itself rather than running -- call it on its "
        "own; each call is already a single bounded, capped scan"
    )
    out.append(ToolRecord(spec, definition, batch_excluded=batch_excluded))

    # --- vam_core_ui_activate --------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_ui_activate",
        "ui",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("scope",),
        optional=("atom", "storable", "tab"),
        fixed_args={"mode": "activate"},
    )
    definition = ToolDefinition(
        name="vam_core_ui_activate",
        title="Activate a plugin panel",
        description=(
            "Show a panel (touches nothing in the scene). session/scene: VaM's plugin list; "
            "with 'storable', that plugin's own panel (it closes others in the scope first: "
            "closedOthers). atom: its built-in panels (Clothing, Hair...; 'tab' picks one); "
            "with 'storable', that plugin's panel on the Plugins tab. Verified BY EFFECT: a "
            "panel not showing is refused. "
            "Load a scene first."
        ),
        input_schema=_UI_ACTIVATE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    batch_excluded = (
        "'ui' is not on the bridge's batch allow-list, and opening a panel "
        "changes what is ON SCREEN rather than reading a value -- a batch's point is several "
        "DIFFERENT readings at one instant, and an action has no reading to contribute"
    )
    out.append(ToolRecord(spec, definition, batch_excluded=batch_excluded))

    # --- vam_core_ui_close -----------------------------------------------------------------------
    # The other half of activate (user, 2026-11-11). Same class for the same reason: it changes
    # only what is ON SCREEN -- VaM's own CloseUI, the panel's Close button -- never scene state.
    spec = CoreToolSpec(
        "vam_core_ui_close",
        "ui",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("scope",),
        optional=("atom", "storable"),
        fixed_args={"mode": "close"},
    )
    definition = ToolDefinition(
        name="vam_core_ui_close",
        title="Close a plugin panel",
        description=(
            "Close plugin panels through VaM's own CloseUI (what the panel's Close button "
            "does), touching nothing in the scene. 'storable' closes one plugin's panel; "
            "without it, every open panel in the scope closes ('atom' narrows atom scope). "
            "Reports 'closed'; a panel still open afterward is refused, not reported closed."
        ),
        input_schema=_UI_CLOSE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    batch_excluded = (
        "'ui' is not on the bridge's batch allow-list, and "
        "closing a panel changes what is on screen rather than reading a value"
    )
    out.append(ToolRecord(spec, definition, batch_excluded=batch_excluded))

    # --- vam_core_ui_scroll ----------------------------------------------------------------------
    # G-024. Same class as ui_close for the same reason: it moves only what is ON SCREEN (a plugin
    # panel's own scroll view), never scene state. In STATE_CHANGING_READS, so it takes the lease
    # and is not advertised read-only.
    spec = CoreToolSpec(
        "vam_core_ui_scroll",
        "ui",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("ref", "to", "label", "scope", "atom", "storable"),
        fixed_args={"mode": "scroll"},
    )
    definition = ToolDefinition(
        name="vam_core_ui_scroll",
        title="Scroll a plugin panel",
        description=(
            "Scroll a plugin panel's own scroll view, so a screen taller than the panel can be "
            "seen and captured: top, bottom, a page up/down, or a widget ref to the top of the "
            "view (clamped at the ends; widgetInView says if it is all visible). Changes only "
            "what is on screen. Reads the position back in the same frame (1 top, 0 bottom)."
        ),
        input_schema=_UI_SCROLL_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    batch_excluded = (
        "'ui' is not on the bridge's batch allow-list, and "
        "scrolling a panel changes what is on screen rather than reading a value"
    )
    out.append(ToolRecord(spec, definition, batch_excluded=batch_excluded))

    # --- vam_core_ui_click -----------------------------------------------------------------------
    # `click`/`set`/`file` are WRITES. The widget's real owning storable is resolved DYNAMICALLY
    # inside the bridge (the customUI ancestry walk) and is not knowable here at authorisation
    # time -- only 'ref'/'label' are, and both are caller-supplied free text. `target_storable_arg`/
    # `target_param_arg` were considered (keying the deny on the recorded label, so a button
    # literally reading "Enable Plugins" would still be caught) and DELIBERATELY REJECTED:
    # `tests/test_audio_reachability.py`'s
    # `test_every_OTHER_writer_pins_its_param_so_it_cannot_express_an_audio_write` is the project's
    # standing invariant that a non-audio_gated writer's PARAM must be a LITERAL, full stop -- a
    # free-text param (even one only meant for defense-in-depth) is exactly the shape that lets a
    # writer "express an audio write" the gate never sees. So both the storable AND the param are
    # pinned literals here, matching every other non-audio_gated writer
    # (`wear_item`/`add_atom`/`transform`/...).
    #
    # NOT audio_gated -- the same reasoning already recorded for vam_core_add_plugin: an opaque
    # widget's eventual effect has no stable (storable, param) pair to key the routing on before
    # it fires, so there is nothing to gate ON. THIS IS A REAL RESIDUAL RISK, wider than
    # add_plugin's (ledger #6 CONTENT-1): a UI click can press ANY reachable button, including one
    # that plays or unmutes audio, and nothing in this hub layer inspects the label for that the
    # way `UiLooksDestructive` inspects it for destructive words. Flagged in the task report as a
    # follow-up candidate (an audio-shaped label heuristic, mirroring Task 6's destructive one),
    # not built here -- it was not asked for and is a new mechanism, not a wiring task.
    spec = CoreToolSpec(
        "vam_core_ui_click",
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
        name="vam_core_ui_click",
        title="Click a UI widget",
        description=(
            "Press a button from vam_core_ui_tree (a plugin's or VaM's own). 'label' is "
            "REQUIRED: re-checked against the widget's CURRENT label, so a recycled "
            "ref refuses instead of pressing the wrong row. A destructive label "
            "(delete/remove...) needs confirm:true. open:true shows a dropdown's list "
            "without choosing. uiChange lists widgets that appeared or disappeared; "
            "observedChange adds the owner's params."
        ),
        input_schema=_UI_CLICK_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_ui_set -------------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_ui_set",
        "ui",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        # `value` is REQUIRED here even though the bridge does not hard-require it for every
        # widget type (a missing value silently reads as `false`/0/"" depending on the control) --
        # rejecting an ambiguous set at the hub is better than a widget quietly taking a value the
        # caller never intended.
        required=("ref", "label", "value"),
        # G-021 loose end: `current` identifies an UNLABELLED dropdown by its value from the tree.
        optional=("confirm", "current", "row"),
        target_storable_literal="ui",
        target_param_literal="set",
        fixed_args={"mode": "set"},
    )
    definition = ToolDefinition(
        name="vam_core_ui_set",
        title="Set a UI widget's value",
        description=(
            "Set a toggle/slider/text field/popup/colour picker from vam_core_ui_tree, VaM's "
            "own menus included. Same ref+label guard and confirm:true gate as ui_click. "
            "Prefers the owning JSONStorable (read back) over the raw control; 'route' says "
            "which, and a slider clamp is reported. A popup value must be one of its "
            "choices; a text field commits as pressing Enter does."
        ),
        input_schema=_UI_SET_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_ui_file ------------------------------------------------------------------------
    # `file` has no widget label at all, so this was never tempted toward a free-text param -- both
    # halves are pinned literals for the same reason as click/set above.
    spec = CoreToolSpec(
        "vam_core_ui_file",
        "ui_file",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("mode",),
        optional=("path", "confirm", "name", "shortcut", "target"),
        target_storable_literal="ui_file",
        target_param_literal="file",
    )
    definition = ToolDefinition(
        name="vam_core_ui_file",
        title="Drive VaM's file dialog",
        description=(
            "Drive VaM's own open/save FILE DIALOG: 'goto' a directory in the install; 'name' "
            "types a save name; 'pick' clicks a file by name; 'select' confirms (confirm:true; "
            "a SAVE OVERWRITES). Outside Saves/ name the file as 'target'; 'cancel'; 'state'. "
            "A plugin's gotoDirectoryHandler can hide goto's read-back. BrowserAssist "
            "replaces this dialog: docs/ui-control-limits.md."
        ),
        input_schema=_UI_FILE_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    # Refusal audit phase 3 (D-053, #24): goto navigates and writes nothing, so its path is a
    # CONTENT read confined to the install; the write is scoped where it happens, in the bridge's
    # select (which needs the file named as `target` outside Saves).
    out.append(ToolRecord(spec, definition, tables=frozenset({CONTENT_SCOPED})))
    return out
