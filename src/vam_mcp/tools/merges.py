# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Merged tools (pre-launch spec 6b, Task 10): one published tool with a `mode`, over its members.

A merged tool is a published ALIAS. Its `mode` picks a MEMBER: an ordinary core record (dispatch
spec, tables, gating) that is no longer published and cannot be called by its own name. The router
resolves the alias at its one chokepoint (`HubRouter.route_scanned`) and `batch_read` per op, so
everything keyed on a tool's name -- the Task 9 tables, the dispatcher's special cases, the lease,
the untrusted-text scan, the wire fixtures -- sees the member, unchanged. That is how a merge
cannot drop a table membership or a guard.

Members must share their MCP hints (the same-weight rule, tests/test_tool_merges.py): a client that
asks before a destructive tool must never meet one that is a read in one mode and a delete in
another.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vam_mcp.models import ToolDefinition
    from vam_mcp.tools.record import ToolRecord

C = "vam_core_"


@dataclass(frozen=True)
class Merge:
    """A merged tool: its published name, title and description; `modes` (mode -> member); and
    `fixed` (mode -> arguments the hub sets for that mode, hidden from the published schema and
    refused from a caller -- how two modes reach ONE member with different arguments, e.g. a
    member's own `mode` argument)."""

    name: str
    title: str
    description: str
    modes: Mapping[str, str]
    fixed: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


class ModeError(ValueError):
    """A merged tool called without a valid `mode`, or with an argument its mode fixes."""


@dataclass(frozen=True)
class Resolved:
    """A merged call resolved: the member to dispatch, its arguments, and the mode asked."""

    member: str
    arguments: dict[str, Any]
    merged: str
    mode: str

    @property
    def label(self) -> str:
        return f"{self.merged} (mode {self.mode!r})"


MERGES: dict[str, Merge] = {
    m.name: m
    for m in (
        Merge(
            C + "watch",
            "Watch a value over time",
            "Watch a value over time, or check that a write HELD, instead of trusting one read of "
            "anything physics-driven: a float param, the distance between two body parts, or "
            "penetration (metric 'engagement'). mode sample: min/max/mean/range over a window. "
            "until: block until it meets op/value. stable: block until it stops moving. hold: "
            "after set_transform/set_param, check at END of frame that it held.",
            {
                "sample": C + "sample",
                "until": C + "wait_until",
                "stable": C + "wait_until_stable",
                "hold": C + "watch_hold",
            },
        ),
        Merge(
            C + "set_mode",
            "Freeze the scene or switch Play/Edit mode",
            "Freeze VaM while you edit or let it run again, or switch Play (viewer: no handles or "
            "menus) and Edit mode. freeze: stop physics and animation. unfreeze: resume them "
            "(check flagMasked; physicsPaused names what holds it and the route). play_mode / "
            "edit_mode: VaM's "
            "viewer vs editor UI -- not how to start or stop motion, though Edit can auto-freeze "
            "and Play unfreeze (frozenBefore/frozenAfter).",
            {
                "freeze": C + "scene_stop",
                "unfreeze": C + "scene_play",
                "play_mode": C + "game_mode",
                "edit_mode": C + "game_mode",
            },
            # game_mode takes its OWN `mode` ('play'/'edit'): fixed per merged mode.
            fixed={"play_mode": {"mode": "play"}, "edit_mode": {"mode": "edit"}},
        ),
        Merge(
            C + "ui_panel",
            "Open or close a panel",
            "Open or close a VaM panel; touches nothing in the scene. open: session/scene show "
            "the plugin list, or with 'storable' that plugin's own panel (others close first: "
            "closedOthers); atom: built-in panels ('tab') or one plugin's panel; menu: a "
            "main-menu 'tab'. A panel not showing is refused. close: plugin panels only, via "
            "CloseUI (reply: closed; built-in panels stay); scope menu closes the main "
            "menu.",
            {"open": C + "ui_activate", "close": C + "ui_close"},
        ),
        Merge(
            C + "plugin",
            "Add or reload a plugin",
            "Add a plugin (atom/scene/session) or reload one; both RUN its code. add: waits for "
            "the COMPILE (no script controller: refused): running, not merely listed; "
            "'conflicts': what it may fight or replace. vam_core_checkpoint first: it "
            "can change scene state. Session scope survives scene loads. reload: the Reload "
            "button, waits for NEW controllers; compile error = reloaded:false (vam_core_vam_log).",
            {"add": C + "add_plugin", "reload": C + "reload_plugin"},
        ),
        Merge(
            C + "wear",
            "Put clothing or hair on, or take it off",
            "Wear clothing/hair, or take ALL of it off. item: one on (worn:false: off); it "
            "mounts the package itself (do NOT mount first); reply worn=true means the MESH "
            "loaded; load_timeout is retryable; subStorables are recolour targets. remove_all: "
            "kind defaults to both, so pass kind:'clothing' to keep hair; LOCKED items stay "
            "(stillWorn). Removing loses material tuning: vam_core_checkpoint first.",
            {"item": C + "wear_item", "remove_all": C + "remove_all_worn"},
        ),
        Merge(
            C + "capture",
            "Capture an image of VaM",
            # G-017: view renders the LIVE view, so it inherits the camera's fov; zoom has its own.
            "Capture the view, or a zoomed shot of a point/body part, as an image in Saves/, "
            "returned inline (up to 2 MB), WITHOUT moving the user's camera. view: at the "
            "camera's fov (widen: vam_core_camera fov + auto_reset=false); "
            "includeUi=false hides VaM's OWN UI (uiHidden; plugin overlays remain); blankFrame: "
            "NO evidence. zoom: own fov; hudOffsetMeters/fromLive: menu shift; lost skin: "
            "REFUSED (use view).",
            {"view": C + "screenshot", "zoom": C + "zoom_shot"},
        ),
        Merge(
            C + "audio_output",
            "Change audio output",
            "Mute or unmute audio, set a volume, or enable an audio device: the ONLY tool that "
            "can, so the user's MCP client can ask them first. param: set the param, read back. "
            "action: fire Unmute etc. "
            "binding: a plugin's sound command. ui / click: a sound control in a panel. ramp: "
            "fade a volume (vam_core_motion stops it). trigger: write a trigger that changes "
            "sound. vam_core_audio_info reads the state.",
            {
                "param": C + "audio_param",
                "action": C + "audio_action",
                "binding": C + "audio_binding",
                "ui": C + "audio_ui",
                "click": C + "audio_click",
                "ramp": C + "audio_ramp",
                "trigger": C + "audio_trigger",
            },
        ),
        Merge(
            C + "save",
            "Save the scene or a look to a new file",
            "Save the scene, or a look or preset, to a NEW file; never overwrites. scene: "
            "to a path, loadable by vam_core_load_scene; runs plugins' save hooks "
            "(vam_core_overwrite_scene replaces a file; vam_core_checkpoint is a throwaway undo); "
            "droppedStorables = INCOMPLETE. look: any preset kind as a .vap under a NAME, for "
            "vam_core_apply_preset; thumbnail = CURRENT view: FRAME THE PERSON FIRST (or "
            "frame:true).",
            {"scene": C + "save_scene", "look": C + "save_look"},
        ),
    )
}


def modes_of(member: str) -> tuple[str, list[str]] | None:
    """(merged tool, its modes that reach `member`) for a member's name, else None."""
    for merge in MERGES.values():
        modes = [mode for mode, m in merge.modes.items() if m == member]
        if modes:
            return merge.name, modes
    return None


def member_of(name: str) -> tuple[str, str] | None:
    """(merged tool, the first mode that reaches it) for a member's name, else None."""
    found = modes_of(name)
    return None if found is None else (found[0], found[1][0])


def resolve(name: str, arguments: Mapping[str, Any]) -> Resolved | None:
    """A merged call -> its member, the arguments without `mode` and with the mode's fixed ones;
    None for any other tool. Raises ModeError for a missing or unknown `mode`, or for an argument
    the mode fixes (the hub sets it; a caller may not)."""
    merge = MERGES.get(name)
    if merge is None:
        return None
    mode = arguments.get("mode")
    if not isinstance(mode, str) or mode not in merge.modes:
        raise ModeError(f"{name}: 'mode' must be one of: {', '.join(merge.modes)} (got {mode!r})")
    fixed = dict(merge.fixed.get(mode, {}))
    rest = {k: v for k, v in arguments.items() if k != "mode"}
    clash = sorted(set(rest) & set(fixed))
    if clash:
        raise ModeError(f"{name} (mode {mode!r}): {clash} is set by the mode itself")
    return Resolved(merge.modes[mode], {**rest, **fixed}, merge.name, mode)


def dispatched(name: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The tool a call really dispatches to, and its arguments: a merged call's member, else the
    call itself (a merged call whose mode does not resolve keeps its own name; it is refused
    elsewhere)."""
    try:
        found = resolve(name, arguments)
    except ModeError:
        found = None
    return (name, dict(arguments)) if found is None else (found.member, found.arguments)


def member_for(name: str, arguments: Mapping[str, Any]) -> str:
    """The name half of `dispatched`."""
    return dispatched(name, arguments)[0]


def merged_label(member: str) -> str | None:
    """How a member is named to an agent: "vam_core_watch (mode 'until')"; None for a non-member."""
    return _label(member)


def _label(member: str) -> str | None:
    found = modes_of(member)
    if found is None:
        return None
    return f"{found[0]} (mode {' or '.join(repr(m) for m in found[1])})"


def _shape(prop: Mapping[str, Any]) -> str:
    return json.dumps({k: v for k, v in prop.items() if k != "description"}, sort_keys=True)


def _string_enums(shapes: Mapping[str, Mapping[str, Any]]) -> list[str] | None:
    """Every value, in first-seen order, when each shape is a plain string enum; else None."""
    values: list[str] = []
    for shape in shapes.values():
        if set(shape) != {"type", "enum"} or shape["type"] != "string":
            return None
        values += [v for v in shape["enum"] if v not in values]
    return values


def _number_range(shapes: Mapping[str, Mapping[str, Any]]) -> dict[str, Any] | None:
    """The widest range when each shape is a plain range of ONE numeric type (only type/minimum/
    maximum); else None. A bound some shape lacks is left off (that mode takes any value)."""
    types = {shape.get("type") for shape in shapes.values()}
    if len(types) != 1 or not types <= {"integer", "number"}:
        return None
    if any(not set(shape) <= {"type", "minimum", "maximum"} for shape in shapes.values()):
        return None
    out: dict[str, Any] = {"type": next(iter(types))}
    lows: list[float] = [shape["minimum"] for shape in shapes.values() if "minimum" in shape]
    highs: list[float] = [shape["maximum"] for shape in shapes.values() if "maximum" in shape]
    if len(lows) == len(shapes):  # a mode without a bound takes any value: none is published
        out["minimum"] = min(lows)
    if len(highs) == len(shapes):
        out["maximum"] = max(highs)
    return out


def union_schema(
    schemas: Mapping[str, Mapping[str, Any]],
    fixed: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The members' input schemas (mode -> schema) as one object schema with a required `mode`.

    A mode's FIXED arguments are left out (the hub sets them). A member argument named `mode` that
    its mode does not fix would collide with the merged `mode`: refused. A property several modes
    share keeps one shape when they agree; when they differ it is published as `anyOf` the shapes
    (the member's own schema still checks the resolved call exactly) -- except plain string enums,
    which merge into ONE enum whose per-mode description names each mode's values. Where
    descriptions differ, each says which mode it is for. Required: `mode`, plus what EVERY mode
    requires; the `mode` description lists each mode's own required arguments."""
    fixed = fixed or {}
    by_prop: dict[str, dict[str, Mapping[str, Any]]] = {}
    required: dict[str, list[str]] = {}
    for mode, schema in schemas.items():
        hidden = set(fixed.get(mode, {}))
        props = {p: s for p, s in schema.get("properties", {}).items() if p not in hidden}
        if "mode" in props:
            raise ValueError(
                f"cannot merge: mode {mode!r}'s member takes its own 'mode'; fix it per mode"
            )
        for prop, spec in props.items():
            by_prop.setdefault(prop, {})[mode] = spec
        required[mode] = [p for p in schema.get("required", []) if p not in hidden]
    needs = "; ".join(f"{m}: {', '.join(r) or 'nothing'}" for m, r in required.items())
    properties: dict[str, Any] = {
        "mode": {
            "type": "string",
            "enum": list(schemas),
            "description": "What to do; see the tool description."
            + (f" Required per mode: {needs}." if any(required.values()) else ""),
        }
    }
    for prop, per_mode in by_prop.items():
        shapes: dict[str, dict[str, Any]] = {}
        for spec in per_mode.values():
            shapes.setdefault(_shape(spec), {k: v for k, v in spec.items() if k != "description"})
        enums = _string_enums(shapes)
        widest = _number_range(shapes)
        if len(shapes) == 1:
            merged: dict[str, Any] = dict(next(iter(shapes.values())))
        elif enums is not None:
            # Differing string enums: ONE enum of every value, not anyOf (some clients reject it;
            # review of step 6, M-1). Each mode's description names the values it takes; the
            # member's own schema still refuses another mode's value.
            merged = {"type": "string", "enum": enums}
        elif widest is not None:
            # Differing ranges of one numeric type (step 8: screenshot size 16..4096, zoom
            # 64..2048):
            # ONE range covering all, each mode's description naming its own; the member's own
            # schema still refuses a value outside its range.
            merged = widest
        else:
            merged = {"anyOf": list(shapes.values())}
        texts: dict[str, list[str]] = {}
        for mode, spec in per_mode.items():
            text = str(spec.get("description", ""))
            if enums is not None and len(shapes) > 1:
                text = f"{text} One of: {', '.join(spec['enum'])}.".strip()
            elif widest is not None and len(shapes) > 1:
                low, high = spec.get("minimum", "any"), spec.get("maximum", "any")
                text = f"{text} Range: {low}..{high}.".strip()
            texts.setdefault(text, []).append(mode)
        if len(texts) == 1:
            text = next(iter(texts))
        else:
            text = " | ".join(f"{'/'.join(modes)}: {t}" for t, modes in texts.items() if t)
        if len(per_mode) < len(schemas):
            text = f"(mode {', '.join(per_mode)}) " + text
        if text:
            merged["description"] = text
        properties[prop] = merged
    common = [p for p in by_prop if all(p in required[m] for m in schemas)]
    return {
        "type": "object",
        "properties": properties,
        "required": ["mode", *common],
        "additionalProperties": False,
    }


def union_output(schemas: Mapping[str, Mapping[str, Any] | None]) -> dict[str, Any] | None:
    """One output schema EVERY mode's reply satisfies: the union of the members' declared
    properties, none required (a client checks each result against it, so a field one mode must
    return cannot be required of another). A property two members declare must have one shape;
    a member that declares none adds nothing. None when no member declares one."""
    declared = {name: s for name, s in schemas.items() if s is not None}
    if not declared:
        return None
    properties: dict[str, Any] = {}
    for name, schema in declared.items():
        for prop, spec in schema.get("properties", {}).items():
            if prop in properties and _shape(properties[prop]) != _shape(spec):
                raise ValueError(f"cannot merge outputs: property {prop!r} differs ({name})")
            properties.setdefault(prop, dict(spec))
    return {"type": "object", "properties": properties}


def merged_definition(merge: Merge, found: Mapping[str, ToolRecord]) -> ToolDefinition:
    """The published definition of `merge`, built from its members' records."""
    from vam_mcp.models import ToolDefinition

    members = [found[m].definition for m in dict.fromkeys(merge.modes.values())]
    first = members[0]
    for d in members:
        same = (d.permission, d.provider_id, d.kind)
        if same != (first.permission, first.provider_id, first.kind):
            raise ValueError(f"{merge.name}: {d.name} has a different permission or provider")
    return ToolDefinition(
        name=merge.name,
        title=merge.title,
        description=merge.description,
        input_schema=union_schema(
            {mode: found[m].definition.input_schema for mode, m in merge.modes.items()},
            merge.fixed,
        ),
        permission=first.permission,
        provider_id=first.provider_id,
        kind=first.kind,
        output_schema=union_output({d.name: d.output_schema for d in members}),
    )


def member_names() -> frozenset[str]:
    return frozenset(m for merge in MERGES.values() for m in merge.modes.values())
