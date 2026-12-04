# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""MCP tool annotations: what a client is told about each tool's WORST case.

Audit 2026-11-12 (P0-1; reports 01 I1, 02 C1, 04 I1). The server emitted no annotations, so the
spec defaults applied to every tool: not read-only, DESTRUCTIVE, OPEN-WORLD. A client therefore saw
`vam_core_get_param` exactly as it saw `vam_core_remove_atom_commit`, and could neither run reads in
parallel nor auto-approve them.

PM-2 (2026-11-15, D-047: the client is the gate). The hints come from ONE derivation from the
permission class, then a reviewed per-tool table, `TOOL_HINTS`, that gives every first-party tool
the REASON its hints are right and may make them MORE cautious where the class describes a tool's
usual effect but not its worst one (`vam_invoke` calls any tool, commits included; a clicked
button can load a scene). Caution only: an entry may never make a tool look safer than its class
(tests/test_annotation_audit.py). Hints are HINTS -- the spec says a client must not trust them for
security -- but they are what Claude Desktop groups its permission prompts by.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass

import mcp.types as types

from vam_mcp.core_tools import STATE_CHANGING_READS
from vam_mcp.models import PermissionClass, ProviderKind, ToolDefinition
from vam_mcp.tools import merges as _merges

__all__ = ["COMMIT_SUFFIX", "TOOL_HINTS", "HintEntry", "derived_hints", "tool_annotations"]

#: The two-call commit suffix (D-022): `X` mints a token and changes nothing; `X_commit` acts.
COMMIT_SUFFIX = "_commit"

#: First-party tools that reach outside the machine. Only the Hub install downloads anything.
_OPEN_WORLD_FIRST_PARTY = frozenset({"vam_core_install_package"})


@dataclass(frozen=True)
class HintEntry:
    """Why one tool's hints are right; a field set here overrides the derived hint (None: keep)."""

    reason: str
    read_only: bool | None = None
    destructive: bool | None = None
    idempotent: bool | None = None
    open_world: bool | None = None


_READ = "reads only; changes nothing in VaM or on disk"


def _r(what: str) -> HintEntry:
    return HintEntry(f"{_READ}: {what}")


def _edit(what: str, *, idempotent: bool | None = None) -> HintEntry:
    """A write whose worst case IS its usual effect: one change, read back, undone by another."""
    return HintEntry(f"an edit, undone by another call: {what}", idempotent=idempotent)


def _loses(what: str, *, open_world: bool | None = None) -> HintEntry:
    """A write whose worst case loses something no call puts back. `open_world`: it can also run
    code or a trigger that reaches the network (VaM's in-game browser, a Hub download)."""
    return HintEntry(
        f"worst case loses data: {what}", read_only=False, destructive=True, open_world=open_world
    )


TOOL_HINTS: dict[str, HintEntry] = {
    # --- meta tools ---------------------------------------------------------------------------
    "vam_health": _r("connection, lease holder and fps"),
    "vam_list_capabilities": _r("which providers are present"),
    "vam_list_tools": _r("the live tool catalogue"),
    "vam_find_content": HintEntry(
        "reads installed content; may refresh the hub's OWN content-index cache under "
        "Saves/vam_mcp, which is not user data"
    ),
    "vam_describe_package": HintEntry(
        "reads one installed package's metadata; may refresh the hub's OWN content-index cache "
        "under Saves/vam_mcp"
    ),
    "vam_hub_resources": HintEntry(
        "reads the VaM Hub website (hub.virtamate.com only): open-world, and it changes nothing "
        "in VaM, on disk or on the Hub; the same call reads the same page again",
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=True,
    ),
    "vam_invoke": HintEntry(
        "calls ANY published tool by name -- irreversible commits and opted-in plugin tools "
        "included -- so it carries the worst case of what it can call",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_lease_human": HintEntry(
        "takes VaM for the user so every agent session waits (or gives it back), for hours: "
        "destructive so every client asks. Not idempotent: each 'on' tells every agent someone "
        "else used VaM and starts the time limit again",
        read_only=False,
        destructive=True,
        idempotent=False,
    ),
    "vam_trust_list": _r(
        "approved and waiting third-party plugins, by what VaM says they are, and a waiting "
        "plugin's tool names, titles and descriptions, scanned and flagged"
    ),
    "vam_core_security_pref": HintEntry(
        "changes one of VaM's own security settings (plugins, the Hub, the web "
        "browser) and saves it: it widens what plugins and the web can do, so destructive and "
        "open-world, and a client gates it by name. Setting the same value again changes nothing",
        read_only=False,
        destructive=True,
        idempotent=True,
        open_world=True,
    ),
    "vam_core_browser": HintEntry(
        "opens a page in a VaM browser atom, as typing it in the address bar does: it reaches "
        "the internet, so open-world, and a client gates it by name. Not destructive: it changes "
        "only which page the browser shows (the old address is one call away, though what was "
        "typed into the old page is not kept). Opening the same address again changes nothing",
        read_only=False,
        destructive=False,
        idempotent=True,
        open_world=True,
    ),
    "vam_trust_plugin": HintEntry(
        "approving lets a third-party plugin's code run as tools, and plugin code can do anything "
        "VaM can, the network included: destructive and open-world so every client asks. "
        "Approving or revoking the same plugin again changes nothing more. clear_quarantine "
        "lets a plugin that once froze VaM run again (what a VaM restart does)",
        read_only=False,
        destructive=True,
        idempotent=True,
        open_world=True,
    ),
    "vam_mcp_update": HintEntry(
        "apply downloads a VaM MCP release from GitHub (open-world) and replaces the hub's version "
        "and VaM's plugin DLL, keeping the previous for rollback: destructive so every client "
        "asks, with the version in its prompt. check only asks GitHub; rollback is offline",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_lease": HintEntry(
        "acquire/release change who may drive the shared VaM (other sessions queue), nothing in "
        "the scene; repeating either is a no-op",
        read_only=False,
        idempotent=True,
    ),
    "vam_process": HintEntry(
        "close kills VaM, so unsaved scene changes are lost; launch starts a process",
        read_only=False,
        destructive=True,
        idempotent=False,
    ),
    # --- core reads ---------------------------------------------------------------------------
    "vam_core_audio_info": _r("an atom's audio sources and VaM's audio state"),
    "vam_core_batch_read": _r("runs up to 8 batchable READ tools; anything else is refused"),
    "vam_core_bindings": _r("lists the Keybindings commands plugins publish"),
    "vam_core_describe_atom": _r("an atom's storables and params"),
    "vam_core_diagnose_scene": _r("compares the scene file with what is live"),
    "vam_core_find_morphs": _r("searches a Person's morphs"),
    "vam_core_get_param": _r("one param's current value"),
    "vam_core_get_state": _r("VaM's session state"),
    "vam_core_get_transform": _r("a controller's position and rotation"),
    "vam_core_joint_limits": _r("a Person's joint ranges"),
    "vam_core_list_atoms": _r("the scene's atoms"),
    "vam_core_list_body_parts": _r("an atom's body-part positions"),
    "vam_core_list_plugins": _r("the plugins on an atom, the scene or the session"),
    "vam_core_mesh_delta": _r("snapshots and compares an atom's skinned vertices"),
    "vam_core_pixel_probe": _r("colours of the finished frame"),
    "vam_core_pose_snapshot": _r("an atom's whole pose"),
    "vam_core_sample": _r("a value over a time window"),
    "vam_core_screenshot": HintEntry(
        "writes an IMAGE under the writable scope (images only, PM-2 review C1), replacing an "
        "earlier image at that path; a default-path shot also prunes the hub's own older default "
        "shots. Nothing in VaM changes, so not destructive -- but not read-only",
        read_only=False,
        idempotent=False,
    ),
    "vam_core_ui_tree": _r("the on-screen widgets"),
    "vam_core_vam_log": _r("VaM's Message and Error logs"),
    "vam_core_wait_until": _r("waits for a value to cross a threshold"),
    "vam_core_wait_until_stable": _r("waits for a value to settle"),
    "vam_core_watch_hold": _r("watches a target for N frames"),
    "vam_core_worn_items": _r("the clothing and hair a Person has on"),
    "vam_core_zoom_shot": HintEntry(
        "borrows VaM's screenshot camera and puts it back, never moving the user's view; writes "
        "an IMAGE, replacing an earlier image at that path (as mode view does)",
        read_only=False,
        idempotent=False,
    ),
    # --- screen / file writes that are READ for permission (STATE_CHANGING_READS) ---------------
    "vam_core_ui_activate": HintEntry(
        "changes what is on screen (opens a panel), nothing in the scene; opening an open panel "
        "again changes nothing",
        idempotent=True,
    ),
    "vam_core_ui_close": HintEntry(
        "changes what is on screen (closes panels), nothing in the scene; closing a closed panel "
        "changes nothing",
        idempotent=True,
    ),
    "vam_core_ui_scroll": HintEntry(
        "changes what is on screen (a panel's scroll position), nothing in the scene; a page "
        "up/down moves again on every call"
    ),
    "vam_core_save_scene": HintEntry(
        "writes a NEW scene file and refuses an existing name (overwrite_scene is the separate, "
        "destructive two-call op)"
    ),
    "vam_core_save_look": HintEntry(
        "writes a NEW .vap and refuses an existing preset name, so nothing is overwritten"
    ),
    "vam_core_export_person": HintEntry(
        "writes a NEW folder under Saves/vam_mcp/exports and refuses an existing name, so "
        "nothing is overwritten; the morphs and face params it changes for the capture are put "
        "back (notHeld lists any that were not; driven, those VaM itself moves every frame)"
    ),
    "vam_core_checkpoint": HintEntry(
        "writes a new snapshot for vam_core_restore, and keeps the newest 20 unnamed ones and "
        "100 labelled ones; the reply lists any it deleted. The oldest "
        "restore points beyond that are DELETED (PM-2 review I3). The live scene is untouched",
        read_only=False,
        destructive=True,
    ),
    # --- edits: the usual effect is the worst case ---------------------------------------------
    "vam_core_add_atom": _edit("creates an atom; remove_atom takes it away"),
    "vam_core_add_light_rig": _edit("creates light atoms; remove_atom takes them away"),
    "vam_core_add_plugin": _loses(
        "loads and RUNS a plugin's code, which can do anything VaM can; remove_plugin does not "
        "undo what it already did",
        open_world=True,
    ),
    "vam_core_camera": _edit(
        "moves the view, restored on return by default; a view-set capture writes images "
        "(images only), replacing earlier ones at that path"
    ),
    "vam_core_camera_vr": HintEntry(
        "moves the view while the user wears a headset, so it moves their head (restored on "
        "return unless auto_reset is false, which leaves it moved): destructive so a client can "
        "ask or deny it apart from ordinary camera work",
        read_only=False,
        destructive=True,
    ),
    "vam_core_command": _edit(
        "select, clear_selection, select_target, exit_isolate_edit, show_hidden_atoms, "
        "reset_physics, set_parent, rename_atom: each undone by another command"
    ),
    "vam_core_game_mode": _edit("Play or Edit mode, read back", idempotent=True),
    "vam_core_link_controller": _edit(
        "links or unlinks a controller; a repeat captures the CURRENT offset again, and unlink "
        "sets the states back to On (set_param restores others)"
    ),
    "vam_core_markers": _edit("draws marker spheres; each call adds more"),
    "vam_core_motion": _edit("moves a controller or param over time; each call moves again"),
    "vam_core_frames": _edit(
        "measures frame times, or traces a pose to a CSV in Saves/vam_mcp/traces (the hub keeps "
        "its newest 20); changes no scene state (segments wrap a plugin's callbacks for the run "
        "and give them back)"
    ),
    "vam_core_mount_package": _edit(
        "makes installed content addressable; mounting again changes nothing. With enable: true "
        "it also enables a package the user disabled (its .disabled marker is removed for good)",
        idempotent=True,
    ),
    "vam_core_pose_apply": _edit("sets a pose; pose_snapshot + pose_apply puts the old one back"),
    "vam_core_repair_scene": _loses(
        "re-mounts and re-applies a scene file's declared content over the live atoms (its own "
        "description says to checkpoint first), and the file can be any scene"
    ),
    "vam_core_scene_play": _edit("unfreezes animation", idempotent=True),
    "vam_core_scene_stop": _edit("freezes animation", idempotent=True),
    "vam_core_set_atom_state": _edit("turns an atom on/off or hides it", idempotent=True),
    "vam_core_undo": _edit(
        "puts ONE earlier value or pose back, guarded and read back; a set or another undo "
        "changes it again (list and discard touch only the hub's record)"
    ),
    "vam_core_set_param": _edit(
        "sets one param to an ABSOLUTE value, read back; setting it back restores it",
        idempotent=True,
    ),
    "vam_core_audio_param": HintEntry(
        "un-mutes, mutes or sets the volume of the user's sound -- the one change D-047/D-048 "
        "give their own tool so a client can deny or ask it apart from every edit; an absolute "
        "value, but marked NOT idempotent like its sibling modes (an action toggles), so the "
        "merged tool publishes one hint set (refusal audit phase 4b)",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    # Refusal audit phase 4b: every mode of vam_core_audio_output carries its hints (same weight),
    # open-world because binding and click reach plugin code, as invoke_binding / ui_click do.
    "vam_core_audio_binding": HintEntry(
        "runs a plugin command that changes the user's sound (Volume Up, Toggle Mute) -- a mode "
        "of the one tool D-048 gives sound changes",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_core_audio_ui": HintEntry(
        "sets a sound control in a panel -- a mode of the one tool D-048 gives sound changes",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_core_audio_click": HintEntry(
        "presses a sound button in a panel -- a mode of the one tool D-048 gives sound changes",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_core_audio_ramp": HintEntry(
        "fades the user's sound over time (the motion driver) -- a mode of the one tool D-048 "
        "gives sound changes",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_core_audio_trigger": HintEntry(
        "writes a trigger whose actions change the user's sound when fired -- a mode of the one "
        "tool D-048 gives sound changes",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_core_audio_action": HintEntry(
        "fires an action that changes the user's sound (Unmute, Toggle Mute) -- a mode of the "
        "one tool D-048 gives sound changes; a toggle flips again on a repeat",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=True,
    ),
    "vam_core_set_transform": _edit("moves a controller; a delta moves again on every call"),
    "vam_core_audio_import": HintEntry(
        "copies a sound file into Saves/vam_mcp/audio (never over a different file) and adds "
        "it to the open scene's clip library: additive, nothing is lost, and importing the "
        "same file again changes nothing. Reads a local file only, no network",
        read_only=False,
        destructive=False,
        idempotent=True,
        open_world=False,
    ),
    "vam_core_install_package": HintEntry(
        "downloads Hub content (open-world), or copies a file the user has, into AddonPackages, "
        "Custom/ or Saves/, never over a different file; a failed install removes what it wrote. "
        "Additive: delete the .var, or use the install record in Saves/vam_mcp/installs/ to "
        "remove an unpacked archive (D-045: one call, not destructive)"
    ),
    # --- worst case loses something -------------------------------------------------------------
    "vam_core_ui_file": _loses(
        "on a SAVE dialog 'select' overwrites a file; on a LOAD dialog it replaces the open scene"
    ),
    "vam_core_ui_click": _loses(
        "presses any VaM or plugin button, Delete / Load / Clear / Download included; the "
        "server's confirm gate knows destructive LABELS only",
        open_world=True,
    ),
    "vam_core_ui_set": _loses(
        "sets any widget VaM shows, its own menus and preferences included (which set_param "
        "cannot reach), and widgets the server's confirm gate treats as destructive"
    ),
    "vam_core_press_button": _loses(
        "fires a scene-authored trigger, which can do anything a trigger can: load a scene, "
        "remove atoms, navigate the in-game browser",
        open_world=True,
    ),
    "vam_core_invoke_action": _loses(
        "fires any registered action by name; a storable's actions include loads, clears, "
        "deletes and plugin code",
        open_world=True,
    ),
    "vam_core_invoke_binding": _loses(
        "fires any command a plugin publishes, whatever that command does",
        open_world=True,
    ),
    "vam_core_storable_json": _loses(
        "a restore overwrites a storable's keys (triggers, Timeline data) and keeps no copy; "
        "a PluginManager restore adds and runs the plugins it lists (the reply names them)"
    ),
    "vam_core_apply_preset": _loses(
        "replaces the atom's look (general/full: physics and controllers too) and keeps no "
        "copy; a preset that carries plugins adds and runs them, replacing the atom's (the "
        "reply names the plugins added and removed)"
    ),
    "vam_core_remove_all_worn": _loses("discards every removed item's material tuning"),
    "vam_core_wear_item": _loses("removing an item discards its material tuning"),
    "vam_core_remove_plugin": _loses("the plugin's live state and settings go with it"),
    "vam_core_reload_plugin": _loses(
        "VaM re-applies the plugin's saved settings, but its unsaved runtime state resets, and "
        "it re-runs the plugin's code",
        open_world=True,
    ),
    # --- the irreversible two-call pairs (derived: preview read-only, commit destructive) -------
    "vam_core_load_scene": HintEntry("PREVIEW: mints a commit token and changes nothing"),
    "vam_core_load_scene_commit": HintEntry("replaces the open scene; unsaved changes are lost"),
    "vam_core_overwrite_scene": HintEntry("PREVIEW: mints a commit token and changes nothing"),
    "vam_core_overwrite_scene_commit": HintEntry("saves over a scene file; the old one is gone"),
    "vam_core_overwrite_look": HintEntry("PREVIEW: mints a commit token and changes nothing"),
    "vam_core_overwrite_look_commit": HintEntry(
        "saves over a look preset; the old one is moved to Saves/vam_mcp/replaced/, not deleted"
    ),
    "vam_core_remove_atom": HintEntry("PREVIEW: mints a commit token and changes nothing"),
    "vam_core_remove_atom_commit": HintEntry("deletes an atom from the scene"),
    "vam_core_restore": HintEntry("PREVIEW: mints a commit token and changes nothing"),
    "vam_core_restore_commit": HintEntry("rolls the scene back, dropping every later change"),
    # --- VPB tag adapter -------------------------------------------------------------------------
    # D-080: the VPB tag tools split by RISK -- reads, reversible edits, irreversible deletes.
    "vam_adapter_vpb_tags": _r("VPB's tags, one item's tags, items carrying tags, tag categories"),
    "vam_adapter_vpb_load_stats": _r("VPB's own timings of recent scene loads, from its log"),
    "vam_adapter_vpb_tag_edit": HintEntry(
        "every mode is undone by another: add_tags / remove_tags, rename_tag back (categories are "
        "kept; a rename that would merge is refused), create_tag_category (tag_delete removes "
        "it), rename_tag_category back, set_tag_category_color back, set_tag_category / "
        "clear_tag_category; a new tag name is removed by tag_delete's delete_tag; repeating any "
        "mode changes nothing",
        idempotent=True,
    ),
    # Destructive from its class; client-gated, so the user's client asks for it by its own name.
    "vam_adapter_vpb_tag_delete": HintEntry(
        "deletes a VPB tag (and its item links) or a tag category (its tags keep, uncategorised), "
        "or merges tags into another, deleting them; no one call undoes it -- the reply lists the "
        "categories, colours and items to rebuild from"
    ),
}


def derived_hints(tool: ToolDefinition, published: set[str]) -> tuple[bool, bool, bool, bool]:
    """(read_only, destructive, idempotent, open_world) from the permission class alone.
    `published` is every published name, used to tell a two-call PREVIEW (its `_commit` sibling is
    published) from the commit itself."""
    is_preview = (tool.name + COMMIT_SUFFIX) in published
    third_party = tool.kind is ProviderKind.PLUGIN
    if is_preview and not third_party:
        # Mints a commit token, previews the effect, changes nothing (audit 01 M4).
        return True, False, False, False
    # STATE_CHANGING_READS: READ for permission, but they change the screen or write files (P0-5).
    read_only = (
        tool.permission is PermissionClass.READ
        and not third_party
        and tool.name not in STATE_CHANGING_READS
    )
    destructive = tool.permission is PermissionClass.DESTRUCTIVE or third_party
    open_world = (
        third_party
        or tool.permission is PermissionClass.NETWORK_EGRESS
        or tool.name in _OPEN_WORLD_FIRST_PARTY
    )
    return read_only, (False if read_only else destructive), read_only, open_world


@functools.cache
def _member_definitions() -> dict[str, ToolDefinition]:
    from vam_mcp.tools import records

    found = records()
    return {m: found[m].definition for m in _merges.member_names()}


def tool_annotations(tool: ToolDefinition, published: set[str]) -> types.ToolAnnotations:
    """The four hints for one published tool: derived, then its `TOOL_HINTS` entry. A third-party
    plugin tool never takes an entry (its name is the plugin's, and the floor is the point).

    A MERGED tool (tools/merges.py) has no entry of its own: it takes its members', whose reviewed
    entries stay here, and refuses to be published if they disagree (the same-weight rule)."""
    merge = _merges.MERGES.get(tool.name) if tool.kind is ProviderKind.CORE else None
    if merge is not None:
        members = _member_definitions()
        hints = [tool_annotations(members[m], published) for m in merge.modes.values()]
        if any(h != hints[0] for h in hints):
            raise ValueError(f"{tool.name}: its members' hints differ: {hints}")
        return hints[0]
    derived = derived_hints(tool, published)
    read_only, destructive, idempotent, open_world = derived
    entry = TOOL_HINTS.get(tool.name) if tool.kind is not ProviderKind.PLUGIN else None
    if entry is not None:
        read_only = read_only if entry.read_only is None else entry.read_only
        destructive = destructive if entry.destructive is None else entry.destructive
        idempotent = idempotent if entry.idempotent is None else entry.idempotent
        open_world = open_world if entry.open_world is None else entry.open_world
        # Caution only: an entry can never make a tool look safer than its class says.
        read_only = read_only and derived[0]
        destructive = destructive or derived[1]
        open_world = open_world or derived[3]
        if destructive:
            read_only = False  # caution wins: a destructive tool is never also "read-only"
    return types.ToolAnnotations(
        read_only_hint=read_only,
        destructive_hint=False if read_only else destructive,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )
