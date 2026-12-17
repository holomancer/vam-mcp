# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-012 / D-037: VPB's gallery user tags, as a first-party ADAPTER (``vam_adapter_vpb_*``).

SPEC section 19's adapter: wrap an open-source BepInEx co-plugin, published under the reserved
first-party id ``vpb`` and only when the plugin is actually loaded. P3-07 built this registration
for a VPB capability that turned out to have no observable effect and withdrew it; this capability
does have one -- a row in VPB's tag database -- so the plumbing is revived for it.

WHY NOT THE UPSTREAM CONTRACT. ``docs/VPB-INTEGRATION-PROMPT.md`` asked VPB to host a
``VamMcpIntegration`` class. VPB's half was never written, and it could not have published anyway: a
VPB-hosted integration derives provider id ``vpb``, which ``discovery`` refuses as RESERVED.

WHAT GATES THE TOOLS. ``ping``'s ``vpb.tags.available`` -- the bridge binds VPB's internal tag store
by reflection and reports what failed to bind. ``vpb.present`` is VPB's ON-DEMAND LOADER and says
nothing about the tag store, so it is not consulted. Absent fields mean absent: inferring presence
from silence would publish tools whose ops cannot work.

THE KIND IS ASSIGNED HERE, by the hub, from the arrival channel. A relayed manifest can never reach
it: ``ProviderRegistry.apply_event`` forces PLUGIN for everything that arrives over the wire.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from vam_mcp.errors import _is_true
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import VamTransport

logger = logging.getLogger(__name__)

#: Tools are published as ``vam_adapter_vpb_<local name>`` (tags, tag_edit); each MODE is sent
#: to the bridge as its old op, ``vam_adapter_vpb_<op>`` (see MODES and _OPS).
PROVIDER_ID = "vpb"

_ITEM = {
    "type": "string",
    "description": (
        "A package item address: 'Creator.Package.<version>:/path/inside.ext', as "
        "vam_find_content returns it. A concrete version, not .latest; loose files are not "
        "supported."
    ),
}
_TAGS = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "minItems": 1,
    "maxItems": 8,
    "description": "1 to 8 tag names. Case-insensitive, as VPB's own tag sets are.",
}
_CATEGORY = {
    "type": "string",
    "description": (
        "A VPB gallery category (tab) title, spelled exactly as VPB shows it (e.g. 'Scenes', "
        "'Appearance'); never a tag category. vam_adapter_vpb_tags mode list_tags reports the "
        "valid ones under 'categories'. A tag shows only in "
        "the tab it is filed under, so use the item's own type tab ('Scenes' for a scene, "
        "'Appearance' for a look). EVERYTHING is a separate view with its own tags. 'All' lists "
        "packages, not items, so vam_adapter_vpb_tag_edit mode add_tags refuses it."
    ),
}
#: D-080: one tag (rename_tag, delete_tag); `tags` stays the 1-8 list.
_TAG = {
    "type": "string",
    "minLength": 1,
    "description": "One tag name (case-insensitive; VPB stores tags lowercase).",
}
#: D-080: the new name of a tag (rename_tag) or of a tag category (rename_tag_category). One shape
#: for both, so the merged schema has no anyOf; the bridge checks each one's own limit.
_NEW_NAME = {
    "type": "string",
    "minLength": 1,
    "description": (
        "The new name: a tag's (rename_tag: lowercased, at most 512 characters) or a tag "
        "category's (rename_tag_category: case kept, at most 64)."
    ),
}
_INTO = {
    "type": "string",
    "minLength": 1,
    "description": "The tag to merge into: created if missing; it keeps its own tag category.",
}
#: G-090 / D-078: a TAG category (VPB's named, coloured group of tags). Its own argument name:
#: `category` already means the gallery TAB in these tools, and one name keeps one meaning.
_TAG_CATEGORY = {
    "type": "string",
    "minLength": 1,
    "maxLength": 64,
    "description": (
        "A VPB tag CATEGORY: a named, coloured group of tags (not the gallery tab, which is "
        "'category'). Names keep their case and match exactly, case included; "
        "vam_adapter_vpb_tags mode list_tag_categories lists them."
    ),
}
_COLOR = {
    "type": "string",
    "pattern": "^#[0-9A-Fa-f]{6}$",
    "description": (
        "#RRGGBB. create_tag_category: optional (default VPB's own new-category colour, "
        "#4C6B8C); set_tag_category_color: the new colour."
    ),
}
_ONLY = "Only present when VPB is installed."


@dataclass(frozen=True)
class VpbTagCapability:
    """What the running VaM reports about VPB's tag store."""

    available: bool
    missing: tuple[str, ...] = field(default_factory=tuple)
    version: str = ""


def detect(ping_content: Mapping[str, Any] | None) -> VpbTagCapability:
    """Read the tag capability out of a ``ping`` payload. Fail closed on anything unexpected."""
    if not isinstance(ping_content, Mapping):
        return VpbTagCapability(available=False)
    vpb = ping_content.get("vpb")
    if not isinstance(vpb, Mapping):
        return VpbTagCapability(available=False)
    version = vpb.get("version")
    tags = vpb.get("tags")
    if not isinstance(tags, Mapping):
        return VpbTagCapability(available=False, version=str(version or ""))
    raw_missing = tags.get("missing")
    missing = tuple(str(m) for m in raw_missing) if isinstance(raw_missing, list | tuple) else ()
    return VpbTagCapability(
        available=_is_true(tags.get("available")),
        missing=missing,
        version=str(version) if isinstance(version, str) else "",
    )


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


#: The wire op of each old tool (``vam_adapter_vpb_<op>``): the bridge still dispatches on these, so
#: the deployed DLL keeps working (Task 10 step 10). Each op keeps its OWN schema, checked per mode.
_OPS: dict[str, dict[str, Any]] = {
    "list_tags": _schema({}, []),
    "get_item_tags": _schema({"item": _ITEM}, ["item"]),
    "find_tagged": _schema(
        {
            "tags": _TAGS,
            "match": {
                "type": "string",
                "enum": ["all", "any"],
                "description": "Items carrying ALL the tags (default) or ANY of them.",
            },
            "category": _CATEGORY,
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        },
        ["tags"],
    ),
    "add_item_tags": _schema(
        {"item": _ITEM, "category": _CATEGORY, "tags": _TAGS}, ["item", "category", "tags"]
    ),
    "remove_item_tags": _schema(
        {"item": _ITEM, "category": _CATEGORY, "tags": _TAGS}, ["item", "category", "tags"]
    ),
    # G-090 / D-078: VPB's tag categories. `tags` keeps the 1-8 shape above, so the merged schema
    # stays free of anyOf; VPB's own batch call sets them in one transaction.
    "list_tag_categories": _schema({}, []),
    "create_tag_category": _schema(
        {"tagCategory": _TAG_CATEGORY, "color": _COLOR}, ["tagCategory"]
    ),
    "set_tag_category": _schema(
        {"tags": _TAGS, "tagCategory": _TAG_CATEGORY}, ["tags", "tagCategory"]
    ),
    "clear_tag_category": _schema({"tags": _TAGS}, ["tags"]),
    # D-080: the rest of VPB's own tag and category edits; a new mode's op is its mode name.
    "rename_tag": _schema({"tag": _TAG, "newName": _NEW_NAME}, ["tag", "newName"]),
    "rename_tag_category": _schema(
        {"tagCategory": _TAG_CATEGORY, "newName": _NEW_NAME}, ["tagCategory", "newName"]
    ),
    "set_tag_category_color": _schema(
        {"tagCategory": _TAG_CATEGORY, "color": _COLOR}, ["tagCategory", "color"]
    ),
    "delete_tag": _schema({"tag": _TAG}, ["tag"]),
    "delete_tag_category": _schema({"tagCategory": _TAG_CATEGORY}, ["tagCategory"]),
    "merge_tags": _schema({"tags": _TAGS, "into": _INTO}, ["tags", "into"]),
}

#: The published tools, split by RISK (D-080): local name -> {mode: wire op}. `tags` reads;
#: `tag_edit` holds every change another call undoes; `tag_delete` every change none does (it is
#: DESTRUCTIVE and client-gated, so a client asks for it by its own name). Every mode is
#: <verb>_<object>, one verb list for tags and tag categories, and a mode whose object is a tag
#: category says `tag_category` (`category` alone is the gallery tab). The old mode names (list,
#: item, find, categories, add, remove, create_category, set_category, clear_category) are gone,
#: pre-release (D-069); their wire ops stay.
MODES: dict[str, dict[str, str]] = {
    "tags": {
        "list_tags": "list_tags",
        "get_item_tags": "get_item_tags",
        "find_items": "find_tagged",
        "list_tag_categories": "list_tag_categories",
    },
    "tag_edit": {
        "add_tags": "add_item_tags",
        "remove_tags": "remove_item_tags",
        "rename_tag": "rename_tag",
        "create_tag_category": "create_tag_category",
        "rename_tag_category": "rename_tag_category",
        "set_tag_category_color": "set_tag_category_color",
        "set_tag_category": "set_tag_category",
        "clear_tag_category": "clear_tag_category",
    },
    "tag_delete": {
        "delete_tag": "delete_tag",
        "delete_tag_category": "delete_tag_category",
        "merge_tags": "merge_tags",
    },
}
#: D-080: the irreversible tool, client-gated (router.CLIENT_GATED_TOOLS).
TAG_DELETE_TOOL = "vam_adapter_vpb_tag_delete"
_PREFIX = "vam_adapter_vpb_"
#: Spec 2026-11-20 scene-load-progress: VPB's own per-load timings, read HUB-side from its log (an
#: opt-in read -- core never parses VPB's log). Not a bridge op: the router serves it.
LOAD_STATS_TOOL = _PREFIX + "load_stats"
_LOAD_STATS_SCHEMA: dict[str, Any] = _schema(
    {
        "last": {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
            "description": "How many of the most recent loads (default 1).",
        },
        "path": {
            "type": "string",
            "description": "Only loads of this scene (as VaM names it, e.g. Saves/scene/X.json).",
        },
    },
    [],
)


def wire_ops() -> frozenset[str]:
    """Every op the adapter's modes send to the bridge (``vam_adapter_vpb_<op>``): none of them is
    a published name, so a refusal or hint must never name one."""
    return frozenset(_PREFIX + op for op in _OPS)


class ModeError(ValueError):
    """A merged VPB tool call whose mode, or whose arguments for that mode, are wrong."""


def tool_declarations() -> list[ToolDeclaration]:
    """The adapter's tools, by risk (D-080): reads, reversible edits, irreversible deletes; and
    VPB's own load timings."""
    from vam_mcp.tools.merges import union_schema  # here: merges is a sibling the hub imports

    return [
        ToolDeclaration(
            local_name="tags",
            title="Read VPB gallery tags",
            description=(
                "Read VPB's gallery user tags and tag categories. list_tags: every tag with its "
                "item count per gallery category, and the valid categories. get_item_tags: one "
                "package item's tags. find_items: items carrying the given tags (all, or any), "
                "paginated. list_tag_categories: each tag category (a named, coloured group) "
                "with its tags, and the tags in none. " + _ONLY
            ),
            input_schema=union_schema({m: _OPS[op] for m, op in MODES["tags"].items()}),
        ),
        ToolDeclaration(
            local_name="tag_edit",
            title="Edit VPB gallery tags and tag categories",
            description=(
                "Add, remove or rename VPB tags and tag categories; another mode undoes each; all "
                "read back. add_tags/remove_tags: on one item (a new name stays until "
                "vam_adapter_vpb_tag_delete removes it). rename_tag: a tag and its '<tag> ...' "
                "children, categories kept; refused onto an existing tag (a merge). Tag "
                "categories: create, rename, recolour, set or clear a tag's. " + _ONLY
            ),
            input_schema=union_schema({m: _OPS[op] for m, op in MODES["tag_edit"].items()}),
            declared_permission=PermissionClass.MUTATE,
        ),
        ToolDeclaration(
            local_name="tag_delete",
            title="Delete or merge VPB tags and tag categories",
            description=(
                "Remove VPB tags or tag categories for good; your MCP client asks you first (its "
                "own permission). delete_tag: a tag and every item link. delete_tag_category: a "
                "category (its tags stay, with none). merge_tags: tags into another, deleting "
                "them. Each returns what rebuilds it (category, colour, items; capped) and reads "
                "back that it is gone. " + _ONLY
            ),
            input_schema=union_schema({m: _OPS[op] for m, op in MODES["tag_delete"].items()}),
            declared_permission=PermissionClass.DESTRUCTIVE,
        ),
        ToolDeclaration(
            local_name="load_stats",
            title="VPB's own scene-load timings",
            description=(
                "Read VPB's own timings of recent scene loads from its newest log: total, end "
                "reason, lifecycle, end detection, settle, frames, memory, plugin-creation cost, "
                "and per-phase timings when VPB's [SceneLoad] ProfileScenePhases is on. last: how "
                "many loads (default 1); path: one scene's. VPB's own "
                "measure_performance (last_scene_load) reads the last load live. " + _ONLY
            ),
            input_schema=_LOAD_STATS_SCHEMA,
        ),
    ]


def _label(name: str, mode: str) -> str:
    return f"{name} (mode {mode!r})"


def resolve(name: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any], str] | None:
    """A merged VPB tool call -> (the old wire op, the arguments without `mode`, the mode); None for
    any other tool. Raises ModeError for a missing or unknown mode, or arguments that break that
    mode's own schema -- before anything reaches VaM."""
    modes = MODES.get(name[len(_PREFIX) :]) if name.startswith(_PREFIX) else None
    if modes is None:
        return None
    mode = arguments.get("mode")
    if not isinstance(mode, str) or mode not in modes:
        raise ModeError(f"{name}: 'mode' must be one of: {', '.join(modes)} (got {mode!r})")
    rest = {k: v for k, v in arguments.items() if k != "mode"}
    import jsonschema  # noqa: PLC0415 - only a merged VPB call pays for it

    error = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(_OPS[modes[mode]]).iter_errors(rest)
    )
    if error is not None:
        where = ".".join(str(p) for p in error.absolute_path) or "(arguments)"
        raise ModeError(f"{_label(name, mode)}: {where}: {error.message}")
    return _PREFIX + modes[mode], rest, mode


#: Said when an agent calls a VPB tool VPB is not there to serve.
_ONLY_WHILE = (
    "It is published only while VPB's tag store is bound in the running VaM "
    "(vam_list_capabilities shows whether it is)."
)


def merged_names() -> frozenset[str]:
    """The published names of the VPB tools, whether or not VPB is bound right now."""
    return frozenset(_PREFIX + local for local in MODES) | {LOAD_STATS_TOOL}


def unbound_refusal(name: str) -> str:
    """The refusal for calling a merged VPB tool while VPB is not bound (review of step 10,
    I-2): an unknown name would otherwise count as a write and queue for -- or take -- the lease."""
    return f"{name} is not available: {_ONLY_WHILE}"


async def sync_vpb_adapter(
    transport: VamTransport,
    registry: ProviderRegistry,
    *,
    attempts: int = 5,
    delay_s: float = 3.0,
) -> VpbTagCapability:
    """Ask the bridge whether VPB's tag store bound, and publish or withdraw the adapter to match.

    Runs once per VaM connection. A ping can fail while a heavy scene is still loading, so it
    retries; it never raises, because a failure here must not take down the connection pump.
    """
    capability = VpbTagCapability(available=False)
    for attempt in range(max(1, attempts)):
        try:
            resp = await transport.call("ping", {})
        except Exception as exc:  # noqa: BLE001 - any link failure just means "not yet"
            logger.debug("VPB tag sync: ping attempt %d failed: %s", attempt + 1, exc)
            if attempt + 1 < attempts:
                await asyncio.sleep(delay_s)
            continue
        content = resp.content if resp.ok and isinstance(resp.content, Mapping) else None
        capability = detect(content)
        break
    else:
        logger.info(
            "VPB tag sync: no ping answer after %d attempts; adapter not published", attempts
        )

    if capability.available:
        registry.register(PROVIDER_ID, ProviderKind.ADAPTER, tool_declarations(), replace=True)
        logger.info("VPB tag adapter published (VPB %s)", capability.version or "?")
    elif registry.has_provider(PROVIDER_ID):
        registry.unregister(PROVIDER_ID)
        logger.info(
            "VPB tag adapter withdrawn: %s",
            ", ".join(capability.missing) or "the tag store is not available",
        )
    return capability
