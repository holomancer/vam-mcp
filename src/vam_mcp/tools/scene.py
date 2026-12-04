# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Scenes: saving, checking, repairing, and VaM's play/edit modes.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.errors import REPAIR_BUDGET_MAX_S
from vam_mcp.tools.record import PATH_SCOPED, ToolRecord, TwoCallRecord
from vam_mcp.tools.schema_parts import EXPORT_NAME_PATTERN

_SCENE_ARG_PROP: dict[str, Any] = {
    "type": "string",
    "description": (
        "Scene file to compare the live state against. Defaults to the scene VaM currently has "
        "loaded, which is what you want unless you are checking against a different file."
    ),
}


_DIAGNOSE_SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"path": _SCENE_ARG_PROP},
    "required": [],
    "additionalProperties": False,
}


_REPAIR_SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": _SCENE_ARG_PROP,
        "timeout": {
            "type": "number",
            "minimum": 1,
            # The shared lane's ceiling less the hub's margin (found live 2026-11-20: 300 was
            # allowed, and the hub abandoned the repair at its 180 s ceiling).
            "maximum": REPAIR_BUDGET_MAX_S,
            "description": (
                f"Seconds the whole repair may take, checks included (default "
                f"{REPAIR_BUDGET_MAX_S:g}, the most). An item still timed out after it: "
                "run it again."
            ),
        },
    },
    "required": [],
    "additionalProperties": False,
}


#: play/stop take NO arguments -- the hub supplies the value, which is what makes the two tools
#: unambiguous. A caller passing `on` is rejected by validate_args.
_NO_ARGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "required": [],
    "additionalProperties": False,
}


_CHECKPOINT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "label": {
            "type": "string",
            "description": (
                "Short name for the checkpoint, e.g. 'before-outfit'. Stripped to letters, digits, "
                "- and _ . A labelled checkpoint is kept apart from the 20 unlabelled/automatic "
                "ones "
                "(up to 100). The bridge picks the filename; you cannot choose the path."
            ),
        },
        "protect": {
            "type": "string",
            "description": (
                "An existing checkpoint (as vam_core_restore lists it) that the oldest-first "
                "pruning must keep. Set automatically when a restore checkpoints first, so "
                "restoring the oldest checkpoint does not delete it."
            ),
        },
    },
    "required": [],
    "additionalProperties": False,
}


_SAVE_SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "Destination under the agent-writable scope, ending in .json -- e.g. "
                "'Saves/scene/MyScene.json'. REFUSED if the file already exists: this tool never "
                "overwrites. To replace an existing scene use vam_core_overwrite_scene, which is a "
                "two-call preview/commit."
            ),
        },
    },
    "required": ["path"],
    "additionalProperties": False,
}


_SAVE_LOOK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {
            "type": "string",
            "description": "Person atom uid to store the preset FROM. Or use scope.",
        },
        "scope": {
            "type": "string",
            "enum": ["session"],
            "description": (
                "'session' stores the SESSION plugins as a session-plugin preset, instead of an "
                "atom. Not with atom/kind/storable."
            ),
        },
        "name": {
            "type": "string",
            "description": (
                "Preset NAME, not a path -- letters, digits, space, - and _ only. VaM chooses the "
                "directory; you cannot. REFUSED if a preset of that name already exists: "
                "vam_core_overwrite_look replaces one."
            ),
        },
        "kind": {
            "type": "string",
            "description": (
                "Which preset store: appearance (default -- the look), general/full, plugin, pose, "
                "clothing, hair, skin, morph. appearance and morph are already NEUTRAL: VaM leaves "
                "out every pose-control morph (fingers, hands, expressions), keeping shape morphs; "
                "full keeps them, as it includes the pose."
            ),
        },
        "storable": {
            "type": "string",
            "description": "Preset storable id, overriding 'kind' (e.g. 'AppearancePresets').",
        },
        "thumbnail": {
            "type": "boolean",
            "description": (
                "Capture the preset's Preset_<name>.jpg from the CURRENT view (default true). It "
                "does not compose the shot (frame:true does), so frame the Person first. Set "
                "false to skip it."
            ),
        },
        # G-040 finding 6 (vamctl live-save-look --physical): VaM's own preset-panel toggle.
        "includePhysical": {
            "type": "boolean",
            "description": (
                "Appearance presets only: store the physical params too (VaM's own "
                "includePhysical toggle on the preset panel, set for this store and put back "
                "after). Omitted: as the panel has it. The reply reports includePhysical and "
                "includeAppearance as stored."
            ),
        },
        # G-033 ruling 8: the hub composes camera frame -> save -> camera reset.
        "frame": {
            "type": "boolean",
            "description": (
                "Frame the thumbnail first (default false = the current view): the atom from its "
                "front, head to upper thigh with crown headroom, at fov 40 (vam_core_camera "
                "subject + shot full + topFrac 0.58 + facing subject); the user's view and fov "
                "are put back after. An occluded front is swept for a clear yaw; a framing that "
                "cannot see her head stores nothing. Reply: framing (+ framingWarning when not "
                "all visible). Needs atom; refused in VR."
            ),
        },
        # G-033 part 2 (live L1, vamctl's --settle): the framing's companions, only with frame.
        "ignore": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "With frame: atoms whose colliders do not block the framing (a room whose walls "
                "render see-through), as vam_core_camera's ignore."
            ),
        },
        "subjects": {
            "type": "array",
            "items": {"type": "string"},
            "description": "With frame: more atoms that never block the framing (e.g. a partner).",
        },
        "settle": {
            "type": "number",
            "minimum": 0,
            "maximum": 30,
            "description": (
                "With frame: seconds to wait after framing, before the save, so cloth and hair "
                "drape (default 0)."
            ),
        },
        "liftLighting": {
            "type": "boolean",
            "description": (
                "With frame (default true): raise the scene's global lighting to at least "
                "1.5 / 1.1 (CoreControl GlobalLighting master / diffuse) for the shot, put back "
                "after; false skips it. Reply: lightingLift."
            ),
        },
    },
    "required": ["name"],
    "additionalProperties": False,
}


#: The in-VaM budget: default and cap (the hub waits budget + OP_DEADLINE_MARGIN_SECONDS, under
#: MAX_OP_SECONDS). The bridge clamps to the same range (ExportMin/Max/DefaultBudgetSec).
EXPORT_BUDGET_DEFAULT_S = 120.0
EXPORT_BUDGET_MIN_S = 10.0
EXPORT_BUDGET_MAX_S = 160.0

_MORPH_NAME: dict[str, Any] = {"type": "string", "minLength": 1, "maxLength": 512}

_EXPORT_PERSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "The Person atom uid to export."},
        "name": {
            "type": "string",
            "pattern": EXPORT_NAME_PATTERN,
            "description": (
                "Folder name: the export goes to Saves/vam_mcp/exports/<name>/ (reply: "
                "absolutePath). Letters, digits, _ - . only. REFUSED if it exists: an export "
                "never overwrites."
            ),
        },
        "rest": {
            "type": "boolean",
            "description": (
                "Zero every active pose-control morph (VaM's own isPoseControl: hand poses, "
                "expressions) for the export, so the body is the REST shape. Put back after."
            ),
        },
        "zero": {
            "type": "array",
            "items": _MORPH_NAME,
            "maxItems": 512,
            "description": "More morphs (name or uid) to zero for the export; put back after.",
        },
        "shapes": {
            "type": "object",
            "maxProperties": 128,
            "additionalProperties": {
                "type": "object",
                "minProperties": 1,
                "maxProperties": 64,
                "additionalProperties": {"type": "number"},
            },
            "description": (
                "{shape: {morph: value}}: each shape is set, snapped and put back, and stored in "
                "shapes.json as a rest delta (i/d) and a skinned delta (pi/pd, which also holds "
                "bone motion, e.g. a jaw). A name shared by two morphs is refused (use the uid)."
            ),
        },
        "props": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 256},
            "maxItems": 32,
            "description": "Atom uids to export in world space as props (hair/hat CUAs).",
        },
        "linkedProps": {
            "type": "boolean",
            "description": (
                "Also export every non-Person atom linked to one of this Person's bodies (a CUA "
                "on her head). Default true."
            ),
        },
        "textures": {"type": "boolean", "description": "Write the textures as PNG (default true)."},
        "stillFace": {
            "type": "boolean",
            "description": (
                "Hold VaM's own face animation for the export (auto expressions, auto jaw, "
                "blinks; put back after). Default true. The eyes still follow the camera: place "
                "it first for a repeatable face (export.json records it)."
            ),
        },
        "timeout": {
            "type": "number",
            "minimum": EXPORT_BUDGET_MIN_S,
            "maximum": EXPORT_BUDGET_MAX_S,
            "description": "In-VaM budget, s (default 120). It ends early, restored, past it.",
        },
    },
    "required": ["atom", "name"],
    "additionalProperties": False,
}


_GAME_MODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {
            "type": "string",
            "enum": ["play", "edit"],
            "description": "The mode to switch to.",
        },
    },
    "required": ["mode"],
    "additionalProperties": False,
}


#: load_scene's and restore's `autoCheckpoint` (P1-12).
_AUTO_CHECKPOINT_ARG: dict[str, Any] = {
    "type": "boolean",
    "description": (
        "Checkpoint the open scene first so this can be undone (default true). The reply's "
        "autoCheckpoint names it; restore it to undo."
    ),
}


def records() -> list[ToolRecord]:
    """The scene tools' records, in this file's order."""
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

    # --- vam_core_diagnose_scene -----------------------------------------------------------------
    # P3-08, the consumer OUTCOME layer. These answer "my scene is broken" rather than exposing
    # another primitive, and they compose machinery that already exists: `load_scene` has carried
    # the intended-vs-rendered check and the gap recovery since P1-24, but only as a side effect of
    # LOADING -- so a scene that broke afterwards, or one loaded through VaM's own UI, had no way to
    # be checked or fixed.
    spec = CoreToolSpec(
        "vam_core_diagnose_scene",
        "diagnose_scene",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("path",),
    )
    definition = ToolDefinition(
        name="vam_core_diagnose_scene",
        title="Diagnose what is wrong with the scene",
        description=(
            "START HERE when a scene looks wrong. Reports clothing/hair and plugins the "
            "scene FILE declares that did not render or load, and loaded plugins that are "
            "not running; healthy=true means all are clean -- not that the scene looks right. "
            "'frozen' is reported too but is not a fault. Changes nothing; "
            "vam_core_repair_scene recovers missing content."
        ),
        input_schema=_DIAGNOSE_SCENE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_repair_scene -------------------------------------------------------------------
    # SLOW: the recovery re-mounts packages and waits for assets, exactly as a scene load does.
    spec = CoreToolSpec(
        "vam_core_repair_scene",
        "repair_scene",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=(),
        optional=("path", "timeout"),
        # The write target is the SCENE, which is what a repair rewrites the live state of. There is
        # no per-item target: a repair acts on whatever the file declares, not on a caller's list.
        target_storable_arg="path",
        target_param_literal="repair_scene",
        default_budget_s=REPAIR_BUDGET_MAX_S,
    )
    definition = ToolDefinition(
        name="vam_core_repair_scene",
        title="Repair missing scene content",
        description=(
            "Re-mount and re-apply content the scene declares but that is not rendering, then "
            "RE-CHECK. fixed=true means diagnose would now say healthy (a plugin that is "
            "stalled or not loaded keeps it false: repair cannot start one). Items still missing "
            "are usually a "
            "package that is not installed. Take a vam_core_checkpoint first."
        ),
        input_schema=_REPAIR_SCENE_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_scene_play ---------------------------------------------------------------------
    # NAMED vam_core_scene_play/stop, NOT the clause's vam_scene_play/stop: every core tool is
    # namespaced vam_core_ and a test asserts it. The clause's names predate that convention, and
    # the capability is identical -- consistency for the agent reading 36 tool names wins over the
    # exact string in a plan written earlier.
    # PLAY / STOP wrap the `freeze` op that has existed at the bridge since P3-35 and was never
    # published. Two named tools rather than one boolean: an agent picks by name, and "did I just
    # start or stop it" must never be a question. The reply carries `flagMasked` -- VaM's
    # freezeAnimation is an AGGREGATE (isLoading and autoSimulation also hold it), so a play that
    # sets the flag while the scene is still loading has NOT started animation, and says so.
    spec = CoreToolSpec(
        "vam_core_scene_play",
        "freeze",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=(),
        target_storable_literal="scene",
        target_param_literal="play",
        fixed_args={"on": "false"},
    )
    definition = ToolDefinition(
        name="vam_core_scene_play",
        title="Start scene animation",
        description=(
            "Unfreeze animation. Check flagMasked in the reply: VaM freeze is an AGGREGATE, "
            "so if the scene is still loading, animation stays frozen even though the flag was "
            "set -- 'frozen' is the truth, not your request."
        ),
        input_schema=_NO_ARGS_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_scene_stop ---------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_scene_stop",
        "freeze",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=(),
        target_storable_literal="scene",
        target_param_literal="stop",
        fixed_args={"on": "true"},
    )
    definition = ToolDefinition(
        name="vam_core_scene_stop",
        title="Stop scene animation",
        description=(
            "Freeze animation. Useful before a screenshot: a frozen scene is stable, which "
            "makes two captures comparable."
        ),
        input_schema=_NO_ARGS_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_game_mode ----------------------------------------------------------------------
    spec = CoreToolSpec(
        "vam_core_game_mode",
        "game_mode",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("mode",),
        target_storable_literal="scene",
        target_param_literal="gameMode",
    )
    definition = ToolDefinition(
        name="vam_core_game_mode",
        title="Switch Play / Edit mode",
        description=(
            "Switch VaM between Play and Edit mode (Edit shows extra toolbar columns and "
            "edit-only panels). Wraps VaM's own mode switch and reads it back. If VaM's "
            "auto-freeze-on-Edit is on, Edit freezes animation and Play can UNFREEZE it, "
            "undoing a scene_stop: the reply reports frozenBefore/frozenAfter."
        ),
        input_schema=_GAME_MODE_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_checkpoint ---------------------------------------------------------------------
    # P3-36. Shaped like `screenshot`, and for the same reason: it is multi-frame enough to deserve
    # the SLOW lane and it writes a FILE, but it changes no scene state -- so it carries no
    # WriteTarget and must not be dragged through the audio/target gates. `slow_read` is the
    # explicit opt-out that keeps the mutating-class invariant's teeth.
    #
    # NO PATH ARGUMENT, deliberately: the bridge chooses the filename inside its own checkpoint
    # directory. A caller-supplied path would make this a general "write a scene anywhere" tool and
    # would need the whole WriteScope apparatus; the label is sanitised to letters/digits/-/_ .
    spec = CoreToolSpec(
        "vam_core_checkpoint",
        "checkpoint",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=(),
        optional=("label", "protect"),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_checkpoint",
        title="Checkpoint the live scene",
        description=(
            "Snapshot the whole live scene, exactly as it is (no plugin save hooks run), to a "
            "file you can roll back to with vam_core_restore. Take one BEFORE anything hard to "
            "undo. Returns its path, plus 'droppedStorables' and a warning if a storable could "
            "not be serialized: a PARTIAL undo. For a cheap single-storable undo, "
            "vam_core_invoke_action SaveToStore1/RestoreAllFromStore1 is instant."
        ),
        input_schema=_CHECKPOINT_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_save_scene ---------------------------------------------------------------------
    # P3-41. The tool `checkpoint` deliberately is not: a caller-named destination. It shares
    # `checkpoint`'s serialisation exactly (one `TrySerializeScene` in the plugin, not two copies)
    # and differs only in where the bytes land -- which is the whole reason it needs the WriteScope
    # apparatus `checkpoint` avoided, and why its record declares PATH_SCOPED.
    #
    # SHAPED LIKE `screenshot`, and for the same reasons: SLOW because serialising a heavy scene is
    # real work, and `slow_read` because it changes NO scene state. It writes a FILE, and a file
    # write is confined by the write scope rather than by a WriteTarget -- inventing a target here
    # would drag a non-mutation through the audio and Tier-0/1 gates, which is what `slow_read`
    # exists to prevent.
    #
    # IT CANNOT OVERWRITE. That is enforced in the PLUGIN (`save_scene` refuses an existing path)
    # rather than by a hub-side existence check, because only the plugin can see the filesystem VaM
    # actually writes to, and a hub-side check would be a TOCTOU race in front of the real one.
    # Overwriting is a separate tool with a separate wire op -- see `vam_core_overwrite_scene`.
    spec = CoreToolSpec(
        "vam_core_save_scene",
        "save_scene",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("path",),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_save_scene",
        title="Save the live scene to a named file",
        description=(
            "Persist the live scene -- every tweak you made -- to a scene file you name, "
            "loadable with vam_core_load_scene. This is how work survives; vam_core_checkpoint "
            "is a throwaway undo point. REFUSES an existing path (vam_core_overwrite_scene "
            "replaces one). Runs plugins' save hooks, as VaM's own Save does. Reports "
            "'droppedStorables' if a storable could not be serialized: the file is then "
            "INCOMPLETE."
        ),
        input_schema=_SAVE_SCENE_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({PATH_SCOPED})))

    # --- vam_core_save_look ----------------------------------------------------------------------
    # P3-42. `apply_preset` loads and nothing stored, so a look an agent assembled lived only until
    # the scene changed. Same shape as `save_scene` -- SLOW because VaM serialises every storable on
    # the Person, `slow_read` because no SCENE state changes -- and the same no-overwrite rule.
    #
    # DELIBERATELY NOT IN `_PATH_SCOPED`, and that is the stronger position rather than a gap: this
    # tool has NO path argument at all. The caller supplies a preset NAME; the directory comes from
    # VaM's own `suggestedPath` on the storable. A path argument would have needed the write-scope
    # apparatus AND would have let a caller drop a .vap anywhere it permitted. Here that is not
    # expressible, and the plugin additionally sanitises the name to a leaf.
    spec = CoreToolSpec(
        "vam_core_save_look",
        "save_look",
        OpClass.SLOW,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("name",),
        # ignore / subjects / settle: the framed thumbnail's companions, the hub's (never sent).
        optional=(
            "atom",
            "scope",
            "kind",
            "storable",
            "thumbnail",
            "frame",
            "ignore",
            "subjects",
            "settle",
            "liftLighting",
            "includePhysical",
        ),
        slow_read=True,
    )
    definition = ToolDefinition(
        name="vam_core_save_look",
        title="Save a look as a preset",
        description=(
            "Store an atom's appearance (or another preset kind) as a .vap you can re-apply "
            "with vam_core_apply_preset. Give a NAME, never a path -- VaM picks the folder. "
            "REFUSES an existing name. It also writes the Preset_<name>.jpg thumbnail beside "
            "it from the CURRENT view, so FRAME THE PERSON FIRST; pass thumbnail=false to skip."
        ),
        input_schema=_SAVE_LOOK_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_export_person -------------------------------------------------------------------
    # G-035. MUTATE, not a slow read: it changes morphs (the rest zeroing, each shape) and the
    # face's own animation while it runs, then puts them back -- so it holds the lease. That is
    # also why it is its OWN tool and not a mode of the READ-class vam_core_save: a merge needs one
    # permission class (merges.merged_definition), so a client that lets `save` through unasked
    # never meets a morph-changing call under that name. Its write target is pinned (it writes no
    # param a caller names: the audio-reachability rule). The hub builds the path from `name`; no
    # caller ever sends one (core_tools._export_person_args).
    spec = CoreToolSpec(
        "vam_core_export_person",
        "export_person",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=("atom", "name"),
        optional=(
            "rest",
            "zero",
            "shapes",
            "props",
            "linkedProps",
            "textures",
            "stillFace",
            "timeout",
        ),
        target_storable_literal="geometry",
        target_param_literal="export",
        default_budget_s=EXPORT_BUDGET_DEFAULT_S,
    )
    definition = ToolDefinition(
        name="vam_core_export_person",
        title="Export a Person's finished body to files",
        description=(
            "Save a Person's finished body for use outside VaM to a NEW folder, "
            "Saves/vam_mcp/exports/<name>: mesh (rest + posed), skin weights, bones, worn "
            "clothing, linked props, textures (PNG) and expression shapes, as JSON. It changes "
            "morphs while it runs and puts them back (notHeld: any that did not go back; driven: "
            "morphs VaM itself moves every frame, such as physics and eyelids, listed apart)."
        ),
        input_schema=_EXPORT_PERSON_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))
    return out


def two_call_records() -> list[TwoCallRecord]:
    """The scene area's two-call (preview + commit) ops, in file order."""
    # Imported here, not at module level, for the same reason as records() above.
    from vam_mcp.core_tools import (
        IrreversibleOpSpec,
    )

    out: list[TwoCallRecord] = []

    # --- vam_core_load_scene (two-call) ---------------------------------------------------------
    # P3-39's first real consumer, and the MEASURE of what the old shortcut cost: the bridge's
    # `load_scene` has always accepted `timeout`, `recover` and `strict` (read at
    # `VamMcpBridge.cs` LoadScene), and the published tool could pass NONE of them. Nobody noticed
    # because every live driver talks to the bridge directly, bypassing the hub -- so the loss only
    # ever fell on a real MCP client.
    #
    # `timeout` is a NUMBER (the plugin reads `.AsFloat`). `recover`/`strict` are BOOLEANS as of
    # P3-40. They shipped as string enums for exactly one iteration, because the plugin compared
    # them against literal "true"/"false" and a real JSON boolean could have arrived as something
    # those comparisons rejected -- declaring what the other side reads beat declaring what looked
    # tidier. P3-40 routed both through `_Truthy` (which lowercases and accepts true/1/yes), so the
    # honest declaration and the tidy one are now the same thing.
    spec = IrreversibleOpSpec(
        "vam_core_load_scene",
        "load_scene",
        # P1-7 (c): `path` OR `new` -- see exactly_one_of below.
        (),
        optional=("path", "new", "timeout", "recover", "strict", "merge", "autoCheckpoint"),
        exactly_one_of=("path", "new"),
        arg_schema={
            # Task eval 2026-11-18 (T12): an agent passed a bare name, VaM skipped it silently.
            # The preview now checks the file exists; with VPB that check registers an on-demand
            # package (live: a package refresh), as the load would, so it is said here.
            "path": {
                "type": "string",
                "description": (
                    "The scene file: Saves/scene/X.json, or Creator.Package.1:/Saves/scene/X.json "
                    "in a package (vam_find_content kind:scene gives the ref). A missing file is "
                    "refused at the preview; with VPB that check makes the package available to "
                    "VaM, as the load would."
                ),
            },
            "new": {
                "type": "boolean",
                "description": (
                    "true: VaM's own NewScene() instead of a file -- VaM may load its embedded "
                    "default, so do not pass a path. Not with 'path' or 'merge'."
                ),
            },
            "timeout": {
                "type": "number",
                "minimum": 0.1,
                "description": (
                    "Seconds to wait for the scene to settle. A heavy scene needs minutes; the "
                    "plugin clamps this to its own ceiling."
                ),
            },
            "autoCheckpoint": _AUTO_CHECKPOINT_ARG,
            # P1-5 (a): VaM's LoadMerge, a mode of this op (D-039).
            "merge": {
                "type": "boolean",
                "description": (
                    "true: ADD the file's atoms to the open scene (VaM's merge-load) instead of "
                    "replacing it. Content recovery is skipped for a merge."
                ),
            },
            "recover": {
                "type": "boolean",
                "description": "Re-add clothing/hair that dropped during load (default true).",
            },
            "strict": {
                "type": "boolean",
                "description": "Fail the load if any declared content could not be recovered.",
            },
        },
    )
    effect = "replaces the whole open scene, and any unsaved changes are lost"
    out.append(TwoCallRecord(spec, effect))

    # --- vam_core_restore (two-call) ------------------------------------------------------------
    # P3-36. A restore REPLACES the live scene, discarding everything unsaved -- exactly the
    # destructiveness that put `load_scene` in this class, so it is gated the same way rather than
    # being treated as gentle because the word "restore" sounds like recovery. Taking a checkpoint
    # is NOT here: writing a file destroys nothing.
    spec = IrreversibleOpSpec(
        "vam_core_restore",
        "restore",
        ("checkpoint",),
        optional=("autoCheckpoint",),
        arg_schema={"autoCheckpoint": _AUTO_CHECKPOINT_ARG},
    )
    effect = "rolls the scene back to a checkpoint, dropping every change made since"
    out.append(TwoCallRecord(spec, effect))

    # --- vam_core_overwrite_scene (two-call) ----------------------------------------------------
    # P3-41. The ONLY way to write over an existing scene. `save_scene` refuses on an existing path
    # and always will: overwriting destroys work that is not ours, there is no undo, and "it was
    # only a test scene" is not a judgement a tool can make.
    #
    # A SEPARATE WIRE OP RATHER THAN `save_scene` WITH `overwrite=true`, because `_op_identity`
    # binds a commit token to the wire tool: with one op and a flag, a token minted for a harmless
    # save would be redeemable for a destructive overwrite by flipping an argument. Two ops make
    # that unrepresentable rather than merely disallowed.
    #
    # `path` still runs the WriteScope check -- see `_PATH_SCOPED`. The two-call flow governs
    # WHETHER the caller may destroy a file; the scope governs WHICH files can be destroyed, and an
    # irreversible op is exactly the wrong place to be missing the second one.
    spec = IrreversibleOpSpec("vam_core_overwrite_scene", "overwrite_scene", ("path",))
    effect = (
        "saves over an existing scene file on disk (running plugins' save hooks, as VaM's own "
        "Save does); the old file is gone"
    )
    # In _PATH_SCOPED: the rule above _PATH_SCOPED in core_tools.py says why an irreversible op
    # belongs there.
    out.append(TwoCallRecord(spec, effect, tables=frozenset({PATH_SCOPED})))

    # --- vam_core_overwrite_look (two-call) -----------------------------------------------------
    # Refusal audit phase 6b (#63): "update my saved look 'Mia'". save_look refuses an existing
    # name and there was no other route. Its own wire op, for the reason overwrite_scene has one:
    # a token minted for a harmless save must not be redeemable for a replace. The bridge keeps
    # the old .vap and thumbnail under Saves/vam_mcp/replaced/<time>/, so it is not lost.
    look_props = _SAVE_LOOK_SCHEMA["properties"]
    spec = IrreversibleOpSpec(
        "vam_core_overwrite_look",
        "overwrite_look",
        ("name",),
        # G-033 F12: the framed thumbnail and its companions, as on the save (the token binds them).
        optional=(
            "atom",
            "scope",
            "kind",
            "storable",
            "thumbnail",
            "frame",
            "ignore",
            "subjects",
            "settle",
            "liftLighting",
            "includePhysical",
        ),
        arg_schema={
            **{
                k: look_props[k]
                for k in (
                    "atom",
                    "scope",
                    "kind",
                    "storable",
                    "frame",
                    "ignore",
                    "subjects",
                    "settle",
                    "liftLighting",
                    "includePhysical",
                )
            },
            "name": {
                "type": "string",
                "description": (
                    "The existing preset's NAME, not a path -- letters, digits, space, - and _ "
                    "only. A name with no preset yet is simply saved."
                ),
            },
            "thumbnail": {
                "type": "boolean",
                "description": (
                    "Capture Preset_<name>.jpg from the CURRENT view (default true). false leaves "
                    "the replaced look with no thumbnail; the old one is kept aside with the .vap."
                ),
            },
        },
    )
    effect = (
        "saves an atom's look over an existing preset of that name; the old .vap and thumbnail "
        "are moved to Saves/vam_mcp/replaced/<time>/, not deleted"
    )
    out.append(TwoCallRecord(spec, effect))
    return out
