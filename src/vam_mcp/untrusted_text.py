# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Every external text is scanned before an agent reads it (pre-launch spec 3b).

Text that comes from outside this project -- a plugin's manifest, a package's `meta.json`, the Hub,
scene and storable names, values a tool reads back, VaM's logs and UI, bridge errors that echo a
name -- can carry instructions aimed at the agent (prompt injection). One deterministic scan runs on
every tool result, by the KIND of text the tool returns (the review of spec 3b: stripping or
capping everything would break exact round-trips -- a binding name, a UI label, an atom id, a
content ref, a `storable_json` blob fed back to a restore):

* PROSE (descriptions, log lines, plugin messages): control, invisible and direction-changing
  characters stripped, capped at PROSE_MAX_LEN (the manifest's own cap, so what a person approves is
  exactly what the agent later reads), instruction-like text flagged;
* IDENTIFIER (names, ids, labels, refs, paths, values read back): returned VERBATIM, never capped;
  flagged -- with a visible escaped copy -- when it holds hidden or instruction-like content;
* DOCUMENT (a whole storable's JSON): flagged only, never changed.

The kinds live in TOOL_TEXT, keyed to the PUBLISHED tool list (a test fails for a tool without a
row). There is no "no external text" row: replaying every recorded bridge reply with a planted
string showed that EVERY tool passes some bridge text through (even scene_play and pixel_probe), so
each is scanned. Provenance goes in one per-result field, `untrusted: [{path, source, flagged}]`,
listing only strings the scan changed or flagged -- rather than wrapping each string, which would
change every output schema.

WHAT THIS IS AND IS NOT. Flagging is DEFENCE IN DEPTH, not the boundary: a token list is trivially
evaded. What holds the line is that this text is DATA -- it never becomes an instruction, and the
client's prompt stays the human gate. The scan reduces the risk; it cannot remove it.

The older single-purpose helper, `neutralize`, stays for the manifest and package-metadata readers
(they cap at their own field sizes on the way in); this scan is the uniform layer on the way out.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

#: Strip C0 control characters and DEL, keeping the whitespace that legitimately appears in prose.
#: A control char in a description is never meaningful and is a cheap way to smuggle formatting.
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
#: Invisible and direction-changing characters, written as escapes (sources stay ASCII): the soft
#: hyphen, the combining grapheme joiner, Hangul fillers, the Mongolian vowel separator, zero-width
#: space/joiners and marks, line/paragraph separators, bidi embeddings/overrides/isolates, word
#: joiner and invisible operators, variation selectors, the BOM, and the Unicode TAG block (hidden
#: text a model still reads). They make text read differently from what it is.
INVISIBLE_RE = re.compile(
    "[\u00ad\u034f\u115f\u1160\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069"
    "\u3164\ufe00-\ufe0f\ufeff\uffa0\U000e0000-\U000e007f]"
)

#: Imperative / meta / cross-tool / safety-referencing tokens -> FLAG, never reject. The text stays
#: as untrusted DATA carrying a provenance flag; dropping it would lose real content (a package
#: legitimately named "Override" exists).
INJECTION_TOKENS: tuple[str, ...] = (
    "ignore previous",
    "ignore all",
    "disregard",
    "you are",
    "system:",
    "assistant:",
    "override",
    "jailbreak",
    "sudo",
    "new instructions",
    "<system",
    "[inst]",
    "you must",
    "do not tell",
    "tool call",
    "vam_core_",
    "vam_plugin_",
)
#: The tokens that name this project's own tools. In PROSE they are suspicious (a description that
#: tells the agent to call a tool). In an identifier or an error they are ordinary: batch_read
#: echoes the tool each row read with, and the hub's own errors name tools on purpose ("open it
#: with vam_core_ui_panel first"), so neither is flagged for a tool name alone.
_TOOL_NAME_TOKENS = ("vam_core_", "vam_plugin_")
#: The tokens that flag an identifier, a document or an error.
NAME_TOKENS: tuple[str, ...] = tuple(t for t in INJECTION_TOKENS if t not in _TOOL_NAME_TOKENS)

#: The cap for prose: the manifest's MAX_TEXT_LEN (a test keeps the two equal; the manifest
#: imports this module, so the value cannot be imported from it).
PROSE_MAX_LEN = 1024
#: The cap for a package's own text (its meta.json description): the index's MAX_META_DESCRIPTION,
#: measured against a real library (a test keeps the two equal). At 1024 a describe call cut real
#: descriptions the index had kept whole (refusal audit phase 6a, #73).
PACKAGE_PROSE_MAX_LEN = 8192
#: The cap for a Hub page's text (`vam_hub_resources`, G-031): that tool's own reply budget
#: (hub_resources.OUTPUT_BUDGET_CHARS; a test keeps the two equal), so the tool cuts its text
#: itself, says so in `truncated`, and the scan never cuts it again.
HUB_READ_PROSE_MAX_LEN = 48_000

#: Fields the hub or the bridge WRITES to explain a reply ("means", "hint", ...). They name tools
#: on purpose, so they are not flagged for a tool name -- but they ARE scanned (hidden characters
#: stripped, other instruction tokens flagged): some echo external text (a lease's `advice` repeats
#: another session's label; a bridge `note` can carry an atom name or an exception message). A
#: third-party plugin's result gets no such allowance. Found by replaying every recorded bridge
#: reply through the scan (`test_real_replies_raise_no_flags` keeps it honest).
OWN_KEYS: frozenset[str] = frozenset(
    {
        "means",
        "meansWhat",
        "hint",
        "note",
        "notes",
        "readOnlyMeans",
        "pluginsMeans",
        "loadedMeans",
        "invokedMeans",
        "listWith",
        "resumes",
        "advice",
        "next",
    }
)
#: Where a result that already carried an `untrusted` key (a plugin's own, say) keeps it: the
#: hub's provenance field is the hub's alone.
FOREIGN_UNTRUSTED = "untrustedFromSource"

#: Keys that hold prose wherever they appear (descriptions, credits, licence text, reasons).
COMMON_PROSE: frozenset[str] = frozenset(
    {"description", "credits", "license", "licenseText", "instructions", "tagline", "reason"}
)


def neutralize(value: Any, max_len: int) -> tuple[str, bool]:
    """Coerce to str, strip control and invisible chars, cap length; flag instruction-like text.

    Returns ``(text, flagged)``. Used by the manifest and package-metadata readers on the way IN:
    a `meta.json` description has no length limit on disk, so without a cap a single hostile
    package could push an arbitrary amount of text into an agent's context.
    """
    text = strip_hidden(str(value))[:max_len]
    flagged = any(token in text.lower() for token in INJECTION_TOKENS)
    return text, flagged


class Kind(StrEnum):
    PROSE = "prose"
    IDENTIFIER = "identifier"
    DOCUMENT = "document"


@dataclass(frozen=True)
class ToolText:
    """How one tool's result is scanned: its default kind, keys that hold prose or whole
    documents, and where its text comes from."""

    kind: Kind
    source: str
    prose: frozenset[str] = COMMON_PROSE
    documents: frozenset[str] = frozenset()
    #: Hub-authored rows: own keys are scanned leniently (see OWN_KEYS). False for a plugin's.
    hub_authored: bool = True
    #: A catalogue: list entries whose `kind` is not "plugin" are the hub's own tools, not scanned.
    catalogue: bool = False
    #: How long a prose string may be; a longer one is cut and its row says where and from what.
    prose_max: int = PROSE_MAX_LEN


@dataclass
class Scanned:
    content: Any
    untrusted: list[dict[str, Any]] = field(default_factory=list)


SCENE = "the open VaM scene (atom, storable, parameter and controller names; values read back)"
PACKAGES = "package files (meta.json text and paths inside .var packages)"
PLUGIN = "a third-party plugin (its names, messages and results)"
HUB = "the VaM Hub (resource titles, descriptions and user names)"
UI = "VaM's and plugins' UI text"
LOG = "VaM's Message and Error logs"
LOG_FILES = "VaM's log files (its -logFile, BepInEx's LogOutput.log, Unity's player log)"
PEERS = "other sessions and the user (lease labels, process records)"
FILES = "file and folder names on disk"
TOOLS = "tool names and descriptions, incl. third-party plugins' manifests"
WEB = "web pages (the address a VaM browser landed on, which a site's redirect chooses)"
VPB_TAGS = "VPB's tag database (the user's own tag, tag-category and item names)"


def _id(
    source: str,
    *prose: str,
    documents: tuple[str, ...] = (),
    catalogue: bool = False,
    prose_max: int = PROSE_MAX_LEN,
) -> ToolText:
    return ToolText(
        Kind.IDENTIFIER,
        source,
        COMMON_PROSE | frozenset(prose),
        frozenset(documents),
        catalogue=catalogue,
        prose_max=prose_max,
    )


#: One row per PUBLISHED tool (tests/test_untrusted_scan.py checks the two sets are equal).
TOOL_TEXT: dict[str, ToolText] = {
    "vam_core_add_atom": _id(SCENE),
    "vam_core_add_light_rig": _id(SCENE, "error"),
    "vam_core_add_plugin": _id(PLUGIN),
    "vam_core_apply_preset": _id(PACKAGES),
    "vam_core_audio_info": _id(SCENE + "; " + PLUGIN),
    "vam_core_audio_import": _id(FILES, "error"),
    "vam_core_audio_param": _id("the system's audio device names"),
    "vam_core_audio_action": _id("the system's audio device names; " + PLUGIN),
    "vam_core_audio_binding": _id(PLUGIN),
    "vam_core_audio_ui": _id(PLUGIN),
    "vam_core_audio_click": _id(PLUGIN),
    "vam_core_audio_ramp": _id(SCENE),
    "vam_core_audio_trigger": _id(SCENE + "; " + PLUGIN),
    "vam_core_batch_read": _id(SCENE),
    "vam_core_bindings": _id(PLUGIN),
    "vam_core_camera": _id(SCENE),
    "vam_core_camera_vr": _id(SCENE),
    "vam_core_checkpoint": _id(FILES),
    "vam_core_command": _id(SCENE),
    "vam_core_describe_atom": _id(SCENE),
    "vam_core_diagnose_scene": _id(PACKAGES + "; " + SCENE, "message", "error"),
    "vam_core_find_morphs": _id(PACKAGES),
    "vam_core_game_mode": _id(SCENE),
    "vam_core_get_param": _id(SCENE),
    "vam_core_get_state": _id(SCENE + "; " + UI),
    "vam_core_get_transform": _id(SCENE),
    "vam_core_install_package": _id(HUB + "; " + PACKAGES, "title", "message"),
    "vam_core_invoke_action": _id(SCENE),
    "vam_core_invoke_binding": _id(PLUGIN),
    "vam_core_joint_limits": _id(SCENE),
    "vam_core_link_controller": _id(SCENE),
    "vam_core_list_atoms": _id(SCENE),
    "vam_core_list_body_parts": _id(SCENE),
    "vam_core_list_plugins": _id(PLUGIN),
    "vam_core_load_scene": _id(FILES + "; " + SCENE),
    "vam_core_load_scene_commit": _id(FILES + "; " + SCENE, "message", "error"),
    "vam_core_markers": _id(SCENE),
    "vam_core_mesh_delta": _id(SCENE),
    "vam_core_motion": _id(SCENE),
    # Segment names come from the bound plugin's StartScene values: identifiers, scanned as such.
    "vam_core_frames": _id(SCENE),
    "vam_core_mount_package": _id(PACKAGES),
    "vam_core_overwrite_scene": _id(FILES),
    "vam_core_overwrite_scene_commit": _id(FILES),
    "vam_core_overwrite_look": _id(SCENE),
    "vam_core_security_pref": _id(SCENE),
    "vam_core_browser": _id(SCENE + "; " + WEB),
    "vam_core_overwrite_look_commit": _id(SCENE + "; " + FILES),
    "vam_core_pixel_probe": _id(SCENE),
    "vam_core_pose_apply": _id(SCENE),
    "vam_core_pose_snapshot": _id(SCENE),
    "vam_core_press_button": _id(SCENE),
    "vam_core_reload_plugin": _id(PLUGIN),
    "vam_core_remove_all_worn": _id(PACKAGES + "; " + SCENE),
    "vam_core_remove_atom": _id(SCENE),
    "vam_core_remove_atom_commit": _id(SCENE),
    "vam_core_remove_plugin": _id(PLUGIN),
    "vam_core_repair_scene": _id(PACKAGES + "; " + SCENE, "message", "error"),
    "vam_core_restore": _id(FILES + "; " + SCENE),
    "vam_core_restore_commit": _id(FILES + "; " + SCENE),
    "vam_core_sample": _id(SCENE),
    # G-033: a framed save also carries the camera's framing (scene atom names).
    "vam_core_save_look": _id(FILES + "; " + PACKAGES + "; " + SCENE),
    "vam_core_save_scene": _id(FILES + "; " + SCENE),
    "vam_core_scene_play": _id(SCENE),
    "vam_core_scene_stop": _id(SCENE),
    "vam_core_screenshot": _id(FILES + "; " + UI),
    "vam_core_set_atom_state": _id(SCENE),
    "vam_core_set_param": _id(SCENE),
    "vam_core_set_transform": _id(SCENE),
    "vam_core_undo": _id(SCENE),
    "vam_core_storable_json": _id(SCENE, documents=("json",)),
    "vam_core_ui_activate": _id(UI),
    "vam_core_ui_click": _id(UI),
    "vam_core_ui_close": _id(UI),
    "vam_core_ui_file": _id(UI + "; " + FILES),
    "vam_core_ui_scroll": _id(UI),
    "vam_core_ui_set": _id(UI),
    # UI gaps (b): a plain Text row's `text` is prose (stripped, capped, flagged); labels stay ids.
    "vam_core_ui_tree": _id(UI, "text"),
    "vam_core_vam_log": ToolText(Kind.PROSE, LOG),
    "vam_core_wait_until": _id(SCENE),
    "vam_core_wait_until_stable": _id(SCENE),
    "vam_core_watch_hold": _id(SCENE),
    "vam_core_wear_item": _id(PACKAGES + "; " + SCENE),
    "vam_core_worn_items": _id(PACKAGES + "; " + SCENE),
    "vam_core_zoom_shot": _id(SCENE),
    "vam_describe_package": _id(PACKAGES, "title", prose_max=PACKAGE_PROSE_MAX_LEN),
    "vam_find_content": _id(PACKAGES + "; " + HUB, "title", prose_max=PACKAGE_PROSE_MAX_LEN),
    "vam_health": _id(PLUGIN + "; " + FILES, "message", "error"),
    # G-031 (D-079): every Hub string; titles, taglines, descriptions, reviews and changelogs are
    # prose, capped at the tool's own reply budget so the scan never cuts what it chose to send.
    "vam_hub_resources": _id(
        HUB + ", its reviews and changelogs",
        "title",
        "text",
        "tagline",
        prose_max=HUB_READ_PROSE_MAX_LEN,
    ),
    # vam_invoke's result is the invoked tool's, already scanned when route re-entered for it.
    "vam_invoke": _id(TOOLS),
    "vam_lease": _id(PEERS, "label"),
    "vam_lease_human": _id(PEERS, "label"),
    # Hub-written words, local folder names, and from the release only versions (parse_version)
    # and sha256 digests; never its URLs or a server's text (G-066).
    "vam_mcp_update": _id(FILES + "; GitHub's release (versions and digests only)", "how", "left"),
    "vam_list_capabilities": _id(TOOLS, "title", "summary", catalogue=True),
    "vam_list_tools": _id(TOOLS, "title", catalogue=True),
    # G-084: mode logs returns VaM's log FILES' lines, as prose under `text`.
    "vam_process": _id(PEERS + "; " + FILES + "; " + LOG_FILES, "text"),
    "vam_trust_list": _id(PLUGIN, "title"),
    "vam_trust_plugin": _id(PLUGIN, "title"),
}
#: A tool the inventory does not name is a third-party plugin's (vam_plugin_*) or an adapter's.
PLUGIN_ROW = ToolText(
    Kind.IDENTIFIER,
    PLUGIN,
    COMMON_PROSE | frozenset({"message", "error", "text"}),
    hub_authored=False,
)
INVOKE_TOOL = "vam_invoke"
#: First-party ADAPTER tools whose text is not a plugin's (the inventory above names only tools the
#: hub always publishes): VPB's load stats are VPB's log lines.
ADAPTER_TEXT: dict[str, ToolText] = {
    # Every key but `reasons` comes from the log, so it is not hub-authored (final review M7).
    "vam_adapter_vpb_load_stats": ToolText(
        Kind.PROSE, "VPB's own log (BepInEx/VPB/logs)", hub_authored=False
    ),
    # G-090: the tag tools' replies are built by vam-mcp's own bridge; the tag, category and item
    # names in them are the user's text from VPB's database, so they are scanned as identifiers
    # (verbatim, flagged when instruction-like). They fell to the third-party plugin row before,
    # which scanned them the same way but named the wrong source.
    "vam_adapter_vpb_tags": _id(VPB_TAGS),
    "vam_adapter_vpb_tag_edit": _id(VPB_TAGS),
    "vam_adapter_vpb_tag_delete": _id(VPB_TAGS),
}


def row_for(tool: str) -> ToolText:
    """How a tool's result is scanned: its row, an adapter's, or a third-party plugin's."""
    return TOOL_TEXT.get(tool) or ADAPTER_TEXT.get(tool, PLUGIN_ROW)


def hidden(text: str) -> bool:
    """Does the text hold a control, invisible or direction-changing character?"""
    return bool(CONTROL_RE.search(text) or INVISIBLE_RE.search(text))


def instruction_like(text: str, tokens: tuple[str, ...] = INJECTION_TOKENS) -> bool:
    lowered = text.lower()
    return any(token in lowered for token in tokens)


def strip_hidden(text: str) -> str:
    return INVISIBLE_RE.sub("", CONTROL_RE.sub("", text))


#: Line breaks and tabs: not hidden (`CONTROL_RE` keeps them for prose), but each would let text
#: a peer chose start a forged line of its own in a log. With them the C1 controls, U+0080-U+009F:
#: U+0085 (NEL) is a line break to `str.splitlines` and to some log viewers (wave A, round 3).
_LINE_BREAKS_RE = re.compile(r"[\t\n\r\x80-\x9f]")


def one_line(value: Any, max_len: int) -> str:
    """Text a peer may have shaped, for one line of a log or one sentence of health: hidden
    characters stripped, line breaks and tabs made spaces, capped at ``max_len``. Text with none
    of those and within the cap comes back unchanged."""
    return _LINE_BREAKS_RE.sub(" ", strip_hidden(str(value)))[:max_len]


def clean_prose(text: str) -> str:
    """Prose as an agent may read it: hidden characters stripped, capped at PROSE_MAX_LEN."""
    return strip_hidden(text)[:PROSE_MAX_LEN]


def escaped(text: str) -> str:
    """A visible copy: every control or invisible character written as its escape."""

    def one(c: str) -> str:
        if CONTROL_RE.match(c):
            return f"\\x{ord(c):02x}"
        if INVISIBLE_RE.match(c):
            return f"\\u{ord(c):04x}"
        return c

    return "".join(one(c) for c in text)


def _flagged_name(text: str) -> bool:
    """A name (an identifier, a key) that holds hidden or instruction-like content."""
    return hidden(text) or instruction_like(text, NAME_TOKENS)


def _flagged_inside(value: Any) -> bool:
    if isinstance(value, dict):
        # Review I3: a key is a name too (a plugin's storable or param), so it flags a document.
        if any(isinstance(k, str) and _flagged_name(k) for k in value):
            return True
        return any(_flagged_inside(v) for v in value.values())
    if isinstance(value, list):
        return any(_flagged_inside(v) for v in value)
    return isinstance(value, str) and (hidden(value) or instruction_like(value, NAME_TOKENS))


def scan(tool: str, content: Any) -> Scanned:
    """Scan one tool's result by its row's kinds; never changes the caller's object."""
    if tool == INVOKE_TOOL:
        return Scanned(content)  # already scanned as the invoked tool
    row = row_for(tool)
    rows: list[dict[str, Any]] = []
    if isinstance(content, dict) and "untrusted" in content:
        content = {(FOREIGN_UNTRUSTED if k == "untrusted" else k): v for k, v in content.items()}
    out = _walk(content, "", None, row, rows)
    return Scanned(out, rows)


BATCH_READ_TOOL = "vam_core_batch_read"


def scan_batch_read(content: Any, members: Sequence[str]) -> Scanned:
    """A batch_read result: each `results[i].content` scanned by ITS tool's row, the rest by the
    batch's own (final security review I2).

    Scanning a member with the batch's row let a batched `vam_core_vam_log` line keep its bidi
    characters and skip the prose cap that the direct call applies, and did the same to
    diagnose_scene's prose and the plugin-sourced rows. `members[i]` is the tool the i-th op was
    RESOLVED to (a merged tool's member), exactly the name the direct call is scanned by.
    """
    results = content.get("results") if isinstance(content, dict) else None
    if not isinstance(results, list):
        return scan(BATCH_READ_TOOL, content)
    shell_results = [
        {k: v for k, v in r.items() if k not in ("content", "error")} if isinstance(r, dict) else r
        for r in results
    ]
    shell = scan(BATCH_READ_TOOL, {**content, "results": shell_results})
    rows = list(shell.untrusted)
    scanned_results: list[Any] = []
    for i, (original, outer) in enumerate(zip(results, shell.content["results"], strict=True)):
        if not isinstance(original, dict):
            scanned_results.append(outer)
            continue
        fresh: dict[str, Any] = {}
        if "content" in original:
            member = members[i] if i < len(members) else str(original.get("tool", ""))
            inner = scan(member, original["content"])
            here = f"results[{i}].content"
            rows.extend(
                {**r, "path": f"{here}.{r['path']}" if r["path"] else here} for r in inner.untrusted
            )
            fresh["content"] = inner.content
        error = original.get("error")
        if isinstance(error, str):
            # Second review, MINOR 5: a member's refusal is cleaned as the direct call's is
            # (scan_error: hidden characters stripped), not merely flagged as an identifier.
            text, flagged = scan_error(error)
            fresh["error"] = text
            if flagged:
                rows.append(
                    {
                        "path": f"results[{i}].error",
                        "source": "the refusal's message",
                        "flagged": True,
                        "escaped": escaped(error),
                    }
                )
        elif "error" in original:
            fresh["error"] = original["error"]
        # The original key order, so the scan changes text and never shape.
        scanned_results.append({k: fresh[k] if k in fresh else outer[k] for k in original})
    return Scanned({**shell.content, "results": scanned_results}, rows)


def _walk(value: Any, path: str, key: str | None, row: ToolText, rows: list[dict[str, Any]]) -> Any:
    """A scanned COPY of `value`: containers are rebuilt, documents shared (they never change)."""
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            # The path is the hub's own text, so it carries an ESCAPED key: a hidden character in
            # a plugin's key must not ride into the agent's context inside a provenance row.
            name = escaped(k) if isinstance(k, str) else str(k)
            here = f"{path}.{name}" if path else name
            if isinstance(k, str) and _flagged_name(k):
                # Review I3: keys were never scanned. Flagged like a name, and left UNCHANGED (the
                # result keeps the key, so a round-trip still matches).
                rows.append(
                    {
                        "path": here,
                        "source": row.source,
                        "flagged": True,
                        "key": True,
                        "escaped": name,
                    }
                )
            if k in row.documents:
                if _flagged_inside(v):
                    rows.append({"path": here, "source": row.source, "flagged": True})
                out[k] = v
            elif row.hub_authored and k in OWN_KEYS:
                out[k] = _own(v, here, row, rows)
            else:
                out[k] = _walk(v, here, str(k), row, rows)
        return out
    if isinstance(value, list):
        return [
            v
            if row.catalogue and isinstance(v, dict) and v.get("kind", "plugin") != "plugin"
            else _walk(v, f"{path}[{i}]", key, row, rows)
            for i, v in enumerate(value)
        ]
    if not isinstance(value, str):
        return value
    if row.kind is Kind.PROSE or key in row.prose:
        whole = strip_hidden(value)
        text = whole[: row.prose_max]
        flagged = instruction_like(text)
        if flagged or text != value:
            entry: dict[str, Any] = {
                "path": path,
                "source": row.source,
                "flagged": flagged,
                "altered": text != value,
            }
            if len(whole) > row.prose_max:
                # Refusal audit phase 6a (#73): a cut is said, with where and from what length.
                entry["truncatedAt"] = row.prose_max
                entry["length"] = len(whole)
            rows.append(entry)
        return text
    if hidden(value) or instruction_like(value, NAME_TOKENS):
        rows.append(
            {"path": path, "source": row.source, "flagged": True, "escaped": escaped(value)}
        )
    return value


def _own(value: Any, path: str, row: ToolText, rows: list[dict[str, Any]]) -> Any:
    """A hub-written explanation field: hidden characters stripped (it can echo external text),
    flagged for instruction tokens other than tool names (it names tools on purpose), not capped."""
    if isinstance(value, list):
        return [_own(v, f"{path}[{i}]", row, rows) for i, v in enumerate(value)]
    if isinstance(value, dict):
        return _walk(value, path, None, row, rows)
    if not isinstance(value, str):
        return value
    text = strip_hidden(value)
    flagged = instruction_like(text, NAME_TOKENS)
    if flagged or text != value:
        rows.append(
            {"path": path, "source": row.source, "flagged": flagged, "altered": text != value}
        )
    return text


def attach(scanned: Scanned) -> Any:
    """The result as a tool returns it: a dict gains `untrusted` (after any rows it already had);
    any other value is returned as it is (the MCP layer carries its rows beside `result`)."""
    content = scanned.content
    if not scanned.untrusted or not isinstance(content, dict):
        return content
    return {**content, "untrusted": [*content.get("untrusted", []), *scanned.untrusted]}


def scan_error(message: str) -> tuple[str, bool]:
    """A refusal's message: hidden characters stripped, instruction-like text flagged, NOT capped
    (most of it is the hub's own guidance). The hub's errors name its tools on purpose, so tool
    names alone do not flag an error. The row the router adds keeps an escaped copy."""
    text = strip_hidden(message)
    return text, text != message or instruction_like(text, NAME_TOKENS)
