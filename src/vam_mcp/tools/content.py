# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core tool records: Installed content: packages, clothing and hair, morphs, presets.

One record per tool (pre-launch spec 6a): its dispatch spec and its published
definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.
The tools' schemas are defined here too, above the records (the schema move,
2026-11-19); pieces several areas share are in schema_parts.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from vam_mcp.policy import WriteTarget
from vam_mcp.tools.record import CONTENT_SCOPED, ToolRecord

_WORN_ITEMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Person atom uid, e.g. 'Person'"},
        "kind": {
            "type": "string",
            "enum": ["clothing", "hair", "both"],
            "description": "Which catalog to report (default both).",
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


_REMOVE_ALL_WORN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {"type": "string", "description": "Person atom uid, e.g. 'Person'"},
        "kind": {
            "type": "string",
            "enum": ["clothing", "hair", "both"],
            "description": "What to take off (default both).",
        },
        "includeNonReal": {
            "type": "boolean",
            "description": (
                "Also strip items VaM does not count as 'real' clothing (default false). The "
                "default exists because an outfit change should take off the OUTFIT, not whatever "
                "else the character model carries in the clothing catalog."
            ),
        },
    },
    "required": ["atom"],
    "additionalProperties": False,
}


#: Refusal audit phase 6b (#40): the gate for a package the user disabled, shown in the prompt.
_ENABLE_ARG: dict[str, Any] = {
    "type": "boolean",
    "description": (
        "true to use a package the user disabled: it is enabled as VaM's own Enable does (its "
        ".disabled marker is removed, so it stays enabled for good). Without it such a package "
        "is refused."
    ),
}


_WEAR_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "enable": _ENABLE_ARG,
        "atom": {"type": "string", "description": "Person atom uid, e.g. 'Person'"},
        "item": {
            "type": "string",
            "description": (
                "A package item's full path, e.g. 'Creator.Pack.1:/Custom/Clothing/Female/x/y.vam' "
                "(its package is mounted as part of this call -- do not mount first), a BUILT-IN "
                "item's catalog uid ('SimV2 Hair'), or a toggle name ('hair:SimV2 Hair', as "
                "vam_core_describe_atom lists on 'geometry'; its prefix sets kind)."
            ),
        },
        "kind": {
            "type": "string",
            "enum": ["clothing", "hair"],
            "description": "Which catalog the item lives in (default clothing).",
        },
        "worn": {
            "type": "boolean",
            "description": "True to put it on (default), false to take it off.",
        },
        "timeout": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 120,
            "description": (
                "Seconds to wait for the mesh to load (default 15). Raise it for a big item."
            ),
        },
    },
    "required": ["atom", "item"],
    "additionalProperties": False,
}


#: G-037 item 5: the most packages one batch mount takes. Mirrored by the bridge's MaxMountBatch
#: (bepinex/MountBatchOps.cs); tests/test_mount_batch.py pins the two together.
MAX_MOUNT_BATCH = 32
#: The whole-batch budget the hub fills in per package when the caller sends no timeout, capped at
#: the op's 60 s maximum. The bridge's own fallback is the same figure (MountBatchPerPackageSec).
MOUNT_BATCH_PER_PACKAGE_S = 8.0
MOUNT_TIMEOUT_MAX_S = 60.0

_MOUNT_PACKAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "enable": _ENABLE_ARG,
        "package": {
            "type": "string",
            "description": (
                "Package uid, e.g. 'Creator.Pack.1' or 'Creator.Pack.latest'. A full content path "
                "('Creator.Pack.1:/Custom/Clothing/...') is accepted and trimmed to the package."
            ),
        },
        "packages": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "maxItems": MAX_MOUNT_BATCH,
            "description": (
                "OR several package uids in one call (package-level; timeout covers the whole "
                "batch). Each is re-read at the end: usableAtEnd / status 'dropped' say if a later "
                "mount undid it. [] only re-syncs every Person's catalogs."
            ),
        },
        "verifyItem": {
            "type": "string",
            "description": (
                "STRONGLY RECOMMENDED. Full addressed path of an item the package should provide, "
                "e.g. 'Creator.Pack.1:/Custom/Clothing/Female/x/y.vam' (a morph: its .vmi path, "
                "with kind 'morph'). Without it, success means "
                "only that the package contributed file entries -- which has been measured live to "
                "be true while the content was still unusable. With it, mounted=true means a real "
                "item appeared in a Person's catalog, and 'resolvedUid' gives the id to address it "
                "by (often NOT the path you passed)."
            ),
        },
        "kind": {
            "type": "string",
            "enum": ["clothing", "hair", "morph"],
            "description": (
                "Where verifyItem should appear (default clothing); 'morph' = a Person's morph "
                "banks, and the reply gives the paramName set_param takes on 'geometry'."
            ),
        },
        "timeout": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 60,
            "description": (
                "Seconds to keep retrying (default 8; for 'packages', 8 per package up to 60, for "
                "the whole batch). The mount is asynchronous."
            ),
        },
        "atom": {
            "type": "string",
            "description": (
                "Restrict the catalog rebuild to one Person atom. Omit to rebuild every Person's, "
                "which is what you want unless a scene is large enough for the cost to matter."
            ),
        },
    },
    "required": [],
    "additionalProperties": False,
}


_APPLY_PRESET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "atom": {
            "type": "string",
            "description": "Atom uid to apply the preset to, e.g. 'Person'. Or use scope.",
        },
        "scope": {
            "type": "string",
            "enum": ["session"],
            "description": (
                "'session' names VaM's session preset manager instead of an atom: omit 'path' "
                "to discover it, give one to load a session-plugin preset (its plugins load with "
                "their settings). Not with atom/kind/storable."
            ),
        },
        "path": {
            "type": "string",
            "description": (
                "Full path of the .vap preset -- a package ref "
                "('Creator.Looks.1:/Custom/Atom/Person/Appearance/Mia.vap') or install-relative "
                "('Custom/Atom/Person/Appearance/Mia.vap'). Must stay inside the VaM install. "
                "OMIT to DISCOVER instead: the reply lists which preset storables this atom has. "
                "If the package is not mounted, run vam_core_mount_package first."
            ),
        },
        "kind": {
            "type": "string",
            "enum": [
                "appearance",
                "pose",
                "clothing",
                "hair",
                "skin",
                "morph",
                "animation",
                "plugin",
                "general",
                "full",
                "breastphysics",
                "glutephysics",
            ],
            "description": (
                "Which preset store to load into. appearance (default) is the LOOK; general/full "
                "replaces physics and controller state too; 'plugin' loads a plugin preset, its "
                "plugins with their settings. A plugin-carrying load reports the plugins it "
                "added or removed. Plugins can add stores no kind names -- use 'storable' for "
                "those, and omit 'path' to list them."
            ),
        },
        "storable": {
            "type": "string",
            "description": (
                "Preset storable id, overriding 'kind'. For stores no kind covers, e.g. one added "
                "by a plugin. Omit 'path' to see which ids this atom has."
            ),
        },
        "merge": {
            "type": "boolean",
            "description": (
                "Overlay the preset onto the current state instead of replacing it (VaM's own "
                "merge-load). Default false."
            ),
        },
    },
    "required": [],
    "additionalProperties": False,
}


#: D-045: the install is ONE call, given exactly one SOURCE (package, resource or file) plus, with
#: `file`, its options `version` and `network` (refusal audit phase 5); the executor enforces one
#: source. There is deliberately NO `purchased` argument.
_INSTALL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "package": {
            "type": "string",
            "description": "A Hub package, e.g. 'Creator.Name' or 'Creator.Name.3'.",
        },
        "resource": {
            "type": "string",
            "description": "OR a Hub resource id (the number in its page address), e.g. '18012'.",
        },
        "file": {
            "type": "string",
            "description": (
                "OR a .var, .vac, .zip or folder on this computer (full path), e.g. "
                "'D:/Downloads/X.3.var'."
            ),
        },
        "network": {
            "type": "boolean",
            "description": (
                "With 'file': true to read it from a network share (Windows offers your "
                "credentials to that server)."
            ),
        },
        "into": {
            "type": "string",
            "description": (
                "For an archive with no Custom/ or Saves/ folders of its own (a zip of loose "
                "presets): the folder under Custom/ or Saves/ to put its files in."
            ),
        },
        "replace": {
            "type": "boolean",
            "description": (
                "true to replace a DIFFERENT installed copy: the old file is moved to "
                "Saves/vam_mcp/replaced/, never deleted."
            ),
        },
        "dependencies": {
            "type": "boolean",
            "default": True,
            "description": (
                "With 'package' or 'resource': false to install the package alone. Default "
                "true: also installs the dependencies the Hub lists that are missing, and the "
                "reply says what each one did (paid or off-Hub ones are skipped and named)."
            ),
        },
        "version": {
            "type": "integer",
            "minimum": 1,
            "description": (
                "With 'file': the version of a .var saved under another name (the reply asks "
                "for it); it installs as Creator.Package.<version>.var."
            ),
        },
    },
    "required": [],
    "minProperties": 1,
    "additionalProperties": False,
}


def _mount_target(arguments: Mapping[str, Any]) -> WriteTarget:
    """The write target of a mount: (package, "mount_package") for one package; a batch names the
    batch, and each of its packages is authorised as its own target by the dispatcher."""
    if "packages" in arguments:
        return WriteTarget(storable="mount_package:packages", param="mount_package")
    return WriteTarget(storable=mount_target_uid(arguments.get("package")), param="mount_package")


def mount_target_uid(raw: object) -> str:
    """The package a mount argument names: the bridge trims a content path to its package, so the
    deny list must see that same uid (review M4), never the path form."""
    return str(raw).split(":/", 1)[0]


def records() -> list[ToolRecord]:
    """The content tools' records, in this file's order."""
    # Imported here, not at module level: core_tools imports this module while it
    # is being built, and every name below already exists by then (its loader runs
    # last). A module-level import would make importing this file first circular.
    from vam_mcp.core_tools import (
        CORE_PROVIDER_ID,
        INSTALL_PERMISSION,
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

    # --- vam_core_install_package ----------------------------------------------------------------
    definition = ToolDefinition(
        name="vam_core_install_package",
        title="Install VaM content",
        description=(
            "Install VaM content: 'package' (a Hub .var by name), 'resource' (a Hub resource "
            "id, including older .vac/.zip ones) or 'file' (.var, .vac, .zip or folder here). "
            "One call also installs the Hub's missing dependencies (several packages; "
            "dependencies:false for none). Needs Package Downloader on. Never overwrites a "
            "different file; logs every file under Saves/vam_mcp/installs. Lists plugin code "
            "it adds."
        ),
        input_schema=_INSTALL_SCHEMA,
        permission=INSTALL_PERMISSION,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(None, definition))

    # --- vam_core_find_morphs --------------------------------------------------------------------
    # P3-13. A bounded morph SEARCH, deliberately not an enumeration: P1-27 settled that
    # describe_atom must report complete:false for `geometry` rather than dumping ~10k morphs at an
    # agent, and this is the other half of that answer. READ -- it changes nothing.
    spec = CoreToolSpec(
        "vam_core_find_morphs",
        "find_morphs",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=("keyword", "region", "activeOnly", "limit", "exact", "offset"),
    )
    definition = ToolDefinition(
        name="vam_core_find_morphs",
        title="Find morphs",
        description=(
            "Search a Person's morphs by name or region and get the 'paramName' to pass to "
            "set_param on the 'geometry' storable -- taken from the registered param, not "
            "guessed, so it resolves. Bounded: 'matched' is the full total; narrow the keyword "
            "or page with offset (resume at 'nextOffset', absent on the last page). Reports "
            "builtIn vs packaged, and 'settable' false when a morph has no param yet."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "atom": {"type": "string", "description": "Person atom uid."},
                "keyword": {
                    "type": "string",
                    "description": (
                        "Substring of the morph name or uid (case-insensitive); the whole "
                        "name or uid with exact."
                    ),
                },
                "region": {
                    "type": "string",
                    "description": "Substring of the region, e.g. 'face', 'legs', 'torso'.",
                },
                "activeOnly": {
                    "type": "boolean",
                    "description": "Only morphs actually applied (value away from zero).",
                },
                "exact": {
                    "type": "boolean",
                    "description": (
                        "Match the WHOLE name or uid, not a substring; also reaches a package "
                        "morph VaM has not loaded yet (exact case). Names are not unique: the "
                        "first indexed may answer -- check the reply's uid."
                    ),
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Skip this many matches (bank order). A full pass is consistent only "
                        "while no package morph loads mid-pass."
                    ),
                },
            },
            "required": ["atom"],
            "additionalProperties": False,
        },
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_worn_items ---------------------------------------------------------------------
    # P3-20. The other half of `wear_item`: you cannot dress someone without seeing what they have
    # on. READ -- it changes nothing -- but NOT cheap enough to be OpClass.READ by reflex: it walks
    # the whole available catalog, which is thousands of entries on a real install.
    spec = CoreToolSpec(
        "vam_core_worn_items",
        "worn_items",
        OpClass.READ,
        PermissionClass.READ,
        writes=False,
        audio_gated=False,
        required=("atom",),
        optional=("kind",),
    )
    definition = ToolDefinition(
        name="vam_core_worn_items",
        title="List what a Person is wearing",
        description=(
            "List the clothing/hair a Person actually has ON, and its character (skin, UV set, "
            "gender), with the storable ids to RECOLOUR each item via vam_core_set_param "
            "('Diffuse Color'; Specular, Subsurface, gloss, alpha too). Start an outfit change "
            "here: vam_core_describe_atom will not tell you. Worn-ness comes from VaM's live "
            "catalog, which tracks the RENDER rather than a stale item flag."
        ),
        input_schema=_WORN_ITEMS_SCHEMA,
        permission=PermissionClass.READ,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_remove_all_worn ----------------------------------------------------------------
    # P3-20. NOT in IRREVERSIBLE_OPS, and that was weighed rather than skipped.
    #
    # What it destroys is more than the clothing list: per-item material tuning -- every colour,
    # gloss and texture swap a caller set through set_param -- lives on storables that go away with
    # the item. That argued for the two-call gate.
    #
    # RE-DECIDED 2026-07-30 (P3-39) ON ONE REASON INSTEAD OF TWO. The original note gave two, and
    # the second has since been REMOVED as a consideration: the irreversible class used to publish a
    # schema built from `required` alone, so gating would have made `kind` and `includeNonReal`
    # unpassable -- P3-39 fixed that, and a gated op can now carry optional arguments. The decision
    # therefore rests entirely on the FIRST reason, which is unaffected and still holds: its real
    # precedent is `wear_item(worn=false)`, ungated and destroying exactly the same thing one item
    # at a time. Gating the batch while leaving the loop open is a gate in name only (an agent that
    # wanted the outfit off would just loop), so it would add friction to the honest case without
    # preventing the harmful one. The loss stays named in the tool description, pointing at
    # checkpoint. If the loop is ever gated too, gate this WITH it; a review revisiting this should
    # know the schema argument is spent.
    spec = CoreToolSpec(
        "vam_core_remove_all_worn",
        "remove_all_worn",
        OpClass.MUTATE,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,  # undressing makes no sound
        required=("atom",),
        optional=("kind", "includeNonReal"),
        target_storable_arg="atom",
        target_param_literal="remove_all_worn",
    )
    definition = ToolDefinition(
        name="vam_core_remove_all_worn",
        title="Undress a Person",
        description=(
            "Take off ALL clothing and/or hair via VaM's own RemoveAll calls, verified by "
            "RE-READING the worn set. It also discards each item's MATERIAL tuning (colours, "
            "gloss, texture swaps), which only vam_core_checkpoint can bring back -- take one "
            "first if the look matters. Pass kind to strip clothing but keep hair. LOCKED "
            "items stay on by design, listed under stillWorn, so wornAfter can be non-zero."
        ),
        input_schema=_REMOVE_ALL_WORN_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_wear_item ----------------------------------------------------------------------
    # P3-06. Wearing MOUNTS the item's package as part of the same call -- deliberately, because
    # mounts were measured live to be NON-CUMULATIVE, so mounting a set of packages up front and
    # dressing afterwards loses all but the last. SLOW: the mount plus the asset load span seconds.
    spec = CoreToolSpec(
        "vam_core_wear_item",
        "wear_item",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,  # clothing makes no sound
        required=("atom", "item"),
        optional=("kind", "worn", "timeout", "enable"),
        target_storable_arg="atom",
        target_param_literal="wear_item",
    )
    definition = ToolDefinition(
        name="vam_core_wear_item",
        title="Put clothing or hair on a Person",
        description=(
            "Wear or remove a clothing/hair item. Mounts the item's package as part of the "
            "call, so do NOT mount separately first. worn=true only after the MESH actually "
            "loaded, not merely when the toggle was set. Returns subStorables -- the storable "
            "ids to recolour with via vam_core_set_param ('Diffuse Color', '#RRGGBB'). "
            "status=load_timeout is retryable; item_not_found is not."
        ),
        input_schema=_WEAR_ITEM_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_mount_package ------------------------------------------------------------------
    # G-037 item 5: 'package' OR 'packages' (validate_args enforces exactly one). The single
    # mount's target is its package, as before; a batch is authorised package by package in the
    # dispatcher, and its own target names the batch.
    spec = CoreToolSpec(
        "vam_core_mount_package",
        "mount_package",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,
        required=(),
        optional=("package", "packages", "atom", "verifyItem", "kind", "timeout", "enable"),
        target_resolver=_mount_target,
        # The audio-reachability rule: a writer pins its param so it can never NAME an audio
        # target (the resolver wins for the storable; this is the same literal it returns).
        target_param_literal="mount_package",
    )
    definition = ToolDefinition(
        name="vam_core_mount_package",
        title="Mount a package's content on demand",
        description=(
            "Make a package's content addressable in the RUNNING scene, no reload: on-demand or "
            "disabled content stays missing until mounted -- run this BEFORE adding clothing/"
            "hair/morphs from an unloaded package. ALWAYS PASS verifyItem: without it, "
            "mounted=true only means the package contributed file entries, measured live while "
            "the content was unusable. 'packages' mounts several (package-level)."
        ),
        input_schema=_MOUNT_PACKAGE_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition))

    # --- vam_core_apply_preset -------------------------------------------------------------------
    # P3-03. SLOW because the mount spans frames: an on-demand register lands asynchronously, and
    # the per-Person catalog rebuilds have to follow it rather than race it.
    #
    # It WRITES: it changes VaM's package index and rebuilds catalogs. Nothing about a scene's
    # content is mutated, but the process-wide state a later apply resolves through certainly is,
    # so it carries a target and runs the Tier-0/1 deny like any other mutation.
    # P3-05. One tool for every preset store VaM exposes rather than one per content type: they
    # differ only in WHICH storable's LoadPresetWithPath action runs, and budget.py's standing
    # advice is to compose rather than add an N+1th tool per kind. SLOW because a preset load spans
    # frames -- measured live at more than 8 seconds of texture streaming for a heavy look.
    spec = CoreToolSpec(
        "vam_core_apply_preset",
        "apply_preset",
        OpClass.SLOW,
        PermissionClass.MUTATE,
        writes=True,
        audio_gated=False,  # a preset load makes no sound
        # P1-13 (c): `atom` OR `scope:"session"` -- the session host's uid is empty, so only the
        # scope can name its preset manager. The bridge refuses neither-or-both.
        required=(),
        # `path` is OPTIONAL because omitting it is the DISCOVERY call -- it lists which preset
        # storables this atom actually has, which no fixed map can know (plugins add their own).
        optional=("atom", "scope", "path", "kind", "storable", "merge"),
        # Deny key: the atom, or "session" for a session-scope call (see _write_target).
        target_storable_arg="atom",
        target_param_literal="apply_preset",
    )
    definition = ToolDefinition(
        name="vam_core_apply_preset",
        title="Apply a preset (look, pose, clothing, hair...)",
        description=(
            "Load a .vap onto an atom through VaM's own preset action. kind=appearance "
            "(default) is the LOOK; general/full also replaces physics and controller state. "
            "OMIT path to list which preset stores the atom has. applied=true means VaM "
            "ACCEPTED the path -- NOT that it rendered: loading streams textures for many "
            "seconds, so verify with a screenshot of a LIT scene."
        ),
        input_schema=_APPLY_PRESET_SCHEMA,
        permission=PermissionClass.MUTATE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )
    out.append(ToolRecord(spec, definition, tables=frozenset({CONTENT_SCOPED})))
    return out
