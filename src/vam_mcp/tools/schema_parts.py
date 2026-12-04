# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Schema pieces more than one tool area shares, and the limits the executor also reads.

A tool's own schema lives in its record module (src/vam_mcp/tools/<area>.py). This module is a
leaf: it imports nothing from core_tools or the record modules, so any of them can import it.
"""

from __future__ import annotations

from typing import Any

#: The three plugin/storable HOSTS a `scope` names, in the order the schemas list them. One
#: definition: the storable tools' enum, the plugin tools' enum and core_tools' scope validation
#: all read it, so they cannot drift apart now that they live in three files.
SCOPE_VALUES: tuple[str, ...] = ("atom", "scene", "session")

#: Mirrors ``VamMcpBridge.MaxBatchOps``. A batch takes ONE queue slot but occupies the lane for N
#: ops' work, so it caps at the hub's per-client admission cap -- exactly one client's fair share,
#: which is what keeps the queue's round-robin meaningful. Longer sequences are SPLIT across frames
#: rather than refused, so a caller never has to know the cap exists.
MAX_BATCH_OPS = 8


#: G-017: `fov` means ONE thing on the whole surface -- a VERTICAL field of view in degrees -- with
#: ONE range: vam_core_camera sets the desktop view's, the zoom capture renders its own shot at it.
#: 1 keeps zoom's old minimum (a strong telephoto); 120 covers the 95 the gap asked for and current
#: headsets' vertical FOV, short of a fisheye. Unity accepts (0, 180). Mirrors CameraOps.cs
#: MinFovDeg/MaxFovDeg (tests/test_camera_fov.py pins the two together).
FOV_DEGREES_MIN = 1
FOV_DEGREES_MAX = 120


def fov_schema(description: str) -> dict[str, Any]:
    """A `fov` property: the shared meaning and range, with the tool's own description."""
    return {
        "type": "number",
        "minimum": FOV_DEGREES_MIN,
        "maximum": FOV_DEGREES_MAX,
        "description": description,
    }


_VEC3: dict[str, Any] = {
    "type": "object",
    "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"}},
    "required": ["x", "y", "z"],
    "additionalProperties": False,
}


#: P1-1 (c): FIELD-LEVEL output schemas for the verify-heavy tools. The bridge sends every primitive
#: as a quoted string; the hub types exactly the fields declared here (output_types.coerce) and the
#: SDK enforces the schema, so a declared field that will not parse fails loudly instead of lying.
#: Fields not declared stay as sent; no field is `required`, because a reply legitimately omits what
#: it did not measure (absent, never 0).
_O_NUM: dict[str, Any] = {"type": "number"}


_O_INT: dict[str, Any] = {"type": "integer"}


_O_BOOL: dict[str, Any] = {"type": "boolean"}


_O_STR: dict[str, Any] = {"type": "string"}


def _out(**props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props}


_O_XYZ = _out(x=_O_NUM, y=_O_NUM, z=_O_NUM)


#: P1-1 (c) follow-up: the engagement WINDOW report (EngagementWindow.Report in the bridge), typed
#: so an agent gets `pullOuts: 2`, not SimpleJSON's `"2"`. Shared by `sample`'s `window` and
#: `motion`'s status `engagement`; tests/test_typed_output.py derives the keys from the C#.
ENGAGEMENT_WINDOW_OUTPUT = _out(
    windowSeconds=_O_NUM,
    readSeconds=_O_NUM,
    unreadableSeconds=_O_NUM,
    engagedSeconds=_O_NUM,
    engagedFraction=_O_NUM,
    pullOuts=_O_INT,
    entries=_O_INT,
    flickers=_O_INT,
    debounceSeconds=_O_NUM,
    unconfirmedChangeAtEnd=_O_BOOL,
    depthMin=_O_NUM,
    depthMax=_O_NUM,
    reversals={"type": "array", "items": _out(kind=_O_STR, depth=_O_NUM, atSeconds=_O_NUM)},
    reversalCount=_O_INT,
    reversalsTruncated=_O_BOOL,
    reversalMinM=_O_NUM,
    ladderTime={
        "type": "array",
        "items": _out(name=_O_STR, activeSeconds=_O_NUM, activeFraction=_O_NUM),
    },
)


#: Shared by the storable-addressing tools (invoke_action/get_param/set_param -- follow-up to
#: P4-27): 'atom' cannot name a SESSION plugin's host at all, because that atom's uid is EMPTY, so
#: `scope` is the alternative address for that case (and for 'scene', CoreControl's storables).
#: Reuses the SAME wording pattern as `_PLUGIN_SCOPE_PROP`/`_PLUGIN_ATOM_PROP` in tools/plugins.py
#: (the plugin-management tools already ship this exact scope vocabulary) rather than inventing a
#: second one.
#:
#: 'atom' AND a host-selecting scope together are REFUSED, not one silently winning -- see
#: `_validate_scope_and_atom` (core_tools.py).
_STORABLE_SCOPE_PROP: dict[str, Any] = {
    "type": "string",
    "enum": list(SCOPE_VALUES),
    "description": (
        "atom (default) = the storable lives on 'atom'; scene = CoreControl's; session = the "
        "SessionPluginManager's -- the ONLY way to reach a session-scope plugin's storable, which "
        "has no atom uid to name. Give 'atom' OR scope='session'/'scene', never both."
    ),
}


_STORABLE_ATOM_PROP: dict[str, Any] = {
    "type": "string",
    "description": (
        "Atom uid, e.g. 'Person'. REQUIRED unless scope is 'session' or 'scene' (which name the "
        "host atom themselves); refused if given TOGETHER with either."
    ),
}


# describe_atom introspection bounds (SPEC sec 16): a Person has ~10k morphs, so a full dump would
# blow the token budget. Without a filter only the atom's storables are listed (refusal audit
# 6a, #64), and every page is hard-capped -- both are
# enforced hub-side so even a misbehaving VaM side can't over-return (P1-16 hardens the CI budget).
DESCRIBE_DEFAULT_PAGE = 50


DESCRIBE_MAX_PAGE = 200


# P1-31 list_atoms bounds. A scene holds tens of atoms, not thousands, so the page can be larger
# than describe_atom's -- but it is still capped hub-side so a misbehaving VaM cannot over-return.
LIST_ATOMS_DEFAULT_PAGE = 100


LIST_ATOMS_MAX_PAGE = 500


#: G-035 (spec 2026-11-28 person-export): the folder name the hub turns into
#: Saves/vam_mcp/exports/<name>; the bridge checks the same rule (VamMcpBridge.ExportNameOk). It
#: may not END with a dot: Windows strips one, so the folder would not be the name.
EXPORT_NAME_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9_-])?$"
