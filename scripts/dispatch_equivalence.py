# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Dispatch equivalence: what every tool sends VaM and returns, recorded BEFORE the table moves.

Pre-launch spec 6a (the gate the owner set on 2026-11-13). Moving ``core_tools.py`` into one
declarative record per tool must change nothing an agent or VaM can see. The surface snapshot pins
what is PUBLISHED; this pins what each tool DOES. For every published tool it records, from today's
code, these cases:

* ``probe:<label>`` -- every wire-fixture probe (a two-call op's preview and commit included), the
  bridge answering from its RECORDED replies;
* ``enum:<arg>=<value>`` -- every value of every string-enum argument the probes do not already
  use (every camera mode, command, link mode, ui_file action, scope ...). A non-atom ``scope``
  drops ``atom``, so the empty-uid route is recorded too;
* ``missing:<arg>`` -- each required argument left out;
* ``bad:<arg>`` -- one argument of each declared JSON type given a value of the wrong type;
* ``refused`` -- the default probe with every bridge reply turned into a refusal (the camera's
  never reaches the camera op: its refused ``gpu_info`` reads as VR and the VR gate refuses
  first; its own bridge-refusal mapping is pinned by the ``path:``/``enum:`` cases' frames);
* ``lease_held`` -- the default probe while another session holds the lease;
* ``invalid:<what>`` -- a SCHEMA-VALID call a hand-written validator refuses (the table
  ``INVALID`` below, reviewed by hand, plus ``atom`` together with ``scope`` on every
  scope-capable tool);
* ``denied:<param|storable>`` -- each writing tool aimed at a target the policy denies;
* ``audio:<what>`` -- output state through the wrong tool, and non-output state through the right
  one;
* ``path:<what>`` -- a path outside Saves for every path-scoped tool, and a non-image name for
  every capture tool;
* ``gated:<tool>`` (on ``vam_invoke``) and ``excluded:<tool>`` (on ``vam_core_batch_read``) --
  each client-gated tool through vam_invoke, and each batch-excluded read in a batch;
* ``steps:<what>`` -- calls that only mean something after another one: mesh_delta before then
  after, a plugin's approve then revoke, VaM's launch then close (against a fake process table).

Each case records the frames sent to VaM with their timeouts (set by the op class), every
authorization the dispatcher made (the write target, the audio gate, the deny decision), the
results, and every error in full (type, whole message, category, details). Values that change
between runs are masked, and only these: the recording process's own pid (by value), a commit
token (after checking it is a non-empty string), ISO timestamps, the probe hub's temporary root
and other temporary directories.

``tests/test_dispatch_equivalence.py`` replays every RECORDED case and requires exactly what was
recorded. Tools that never message VaM (install, content search, lease, process, health) are
compared on their result against the same fakes.

Usage:
    python scripts/dispatch_equivalence.py --record   # write tests/fixtures/dispatch/
    python scripts/dispatch_equivalence.py --check    # exit 1 if any case differs
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "tests" / "fixtures" / "dispatch"

_spec = importlib.util.spec_from_file_location(
    "wire_fixtures", REPO / "scripts" / "wire_fixtures.py"
)
assert _spec is not None and _spec.loader is not None
wire: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("wire_fixtures", wire)
_spec.loader.exec_module(wire)

import vam_mcp  # noqa: E402
from vam_mcp import core_tools  # noqa: E402
from vam_mcp.hub_events import apply_hub_event  # noqa: E402
from vam_mcp.plugin_discovery import PluginDiscovery  # noqa: E402
from vam_mcp.router import CLIENT_GATED_TOOLS, hub_tool_definitions  # noqa: E402
from vam_mcp.tools import merges, records  # noqa: E402
from vam_mcp.transport import VamResponse  # noqa: E402

#: A refusal every bridge frame gets in the `refused` case.
REFUSAL = "[not_found; not retriable] dispatch equivalence: the probe world refuses this"
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z?")
_TMP = re.compile(r"[A-Za-z]:[\\/][^\"'\s]*?[\\/]tmp[A-Za-z0-9_]+")
#: Stands for the fingerprint of the plugin waiting for approval (only known once it is staged).
WAITING = "<waiting plugin>"

_PERSON = {"atom": "Person"}
_LEVEL = {"atom": "Person", "storable": "Probe", "param": "level"}

#: Schema-VALID calls that a hand-written validator refuses before any frame: one per validator the
#: move relocates. Reviewed by hand, not generated -- each is a rule someone wrote down.
#: (tool, what, arguments)
NAN = float("nan")
INVALID: tuple[tuple[str, str, dict[str, Any]], ...] = (
    # validate_args: the non-empty string arguments
    ("vam_core_get_param", "empty-atom", {**_LEVEL, "atom": ""}),
    ("vam_core_get_param", "empty-storable", {**_LEVEL, "storable": ""}),
    # validate_args: VaM's controller-state enums, on set_param and link_controller
    (
        "vam_core_set_param",
        "controller-state",
        {"atom": "Person", "storable": "hipControl", "param": "positionState", "value": "Bogus"},
    ),
    (
        "vam_core_link_controller",
        "controller-state",
        {
            **_PERSON,
            "controller": "rHandControl",
            "mode": "parent",
            "to": "Button:object",
            "positionState": "Bogus",
        },
    ),
    # validate_args: finite numbers (NaN is a JSON-schema "number")
    ("vam_core_watch", "sample:nan-seconds", {"mode": "sample", **_LEVEL, "seconds": NAN}),
    (
        "vam_core_watch",
        "until:nan-seconds",
        {"mode": "until", **_LEVEL, "op": "gt", "value": 0.5, "seconds": NAN},
    ),
    ("vam_core_load_scene", "nan-timeout", {"path": "Saves/scene/probe.json", "timeout": NAN}),
    # vam_process: the one-per-type rule gives keepLogs/hz the string/number slots (spec
    # 2026-11-20), so launch's path and wait's timeout keep their own wrong-type cases here
    ("vam_process", "bad:path:launch", {"mode": "launch", "path": 12345}),
    ("vam_process", "bad:timeout:wait", {"mode": "wait", "timeout": "soon"}),
    # the irreversible ops' exactly_one_of
    ("vam_core_load_scene", "scene-and-new", {"path": "Saves/scene/probe.json", "new": True}),
    ("vam_core_load_scene", "neither-scene-nor-new", {}),
    # watch mode hold's own argument prep
    (
        "vam_core_watch",
        "hold:param-with-xyz-expected",
        {"mode": "hold", **_LEVEL, "expected": {"x": 0, "y": 1, "z": 0}, "tolerance": 0.01},
    ),
    # Task 10: a merged tool's schema requires only what EVERY mode does; each mode's own required
    # arguments, and an argument another mode takes, are refused by the member's validation.
    ("vam_core_watch", "until:missing-op", {"mode": "until", **_LEVEL, "value": 0.5}),
    ("vam_core_watch", "until:missing-value", {"mode": "until", **_LEVEL, "op": "gt"}),
    ("vam_core_watch", "stable:missing-tolerance", {"mode": "stable", **_LEVEL}),
    (
        "vam_core_watch",
        "hold:missing-expected",
        {"mode": "hold", "atom": "Person", "controller": "hipControl", "tolerance": 0.01},
    ),
    (
        "vam_core_watch",
        "hold:missing-tolerance",
        {
            "mode": "hold",
            "atom": "Person",
            "controller": "hipControl",
            "expected": {"x": 0, "y": 1, "z": 0},
        },
    ),
    (
        "vam_core_watch",
        "sample:argument-of-hold",
        {"mode": "sample", **_LEVEL, "expected": {"x": 0, "y": 1, "z": 0}},
    ),
    ("vam_core_watch", "unknown-mode", {"mode": "window", **_LEVEL}),
)


@dataclass(frozen=True)
class Case:
    """One recorded case. `calls` run in order in ONE fresh probe world."""

    tool: str
    name: str
    calls: tuple[tuple[str, dict[str, Any]], ...]
    #: Whose recorded bridge replies answer the frames: (fixture, label).
    replies: tuple[str, str] = ("", "default")
    refuse: bool = False
    lease_held: bool = False
    #: "plugin waiting": a third-party plugin is discovered (not approved) before the calls;
    #: "vam installed": the probe root holds a VaM.exe (launched only by the fake process table).
    setup: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def definition(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("tool")
        d.pop("name")
        d.pop("extra")
        d["calls"] = [[t, a] for t, a in self.calls]
        d["replies"] = list(self.replies)
        return d


def case_from(tool: str, name: str, definition: dict[str, Any]) -> Case:
    """A recorded case back as a Case, so the test replays what was RECORDED."""
    return Case(
        tool=tool,
        name=name,
        calls=tuple((t, a) for t, a in definition["calls"]),
        replies=(definition["replies"][0], definition["replies"][1]),
        refuse=definition["refuse"],
        lease_held=definition["lease_held"],
        setup=definition["setup"],
    )


def _wrong(spec: dict[str, Any]) -> Any:
    """A value of the wrong type for this argument's declared type."""
    kind = _kind(spec)
    return 12345 if kind == "string" else "not-a-" + kind


def _kind(spec: dict[str, Any]) -> str:
    kind = spec.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    return str(kind or "value")


def _default(name: str) -> dict[str, Any]:
    tools = {t.name: t for t in hub_tool_definitions()}
    return dict(wire._probes_of(tools[name])[0][1])


def _one(tool: str, name: str, args: dict[str, Any], **kw: Any) -> Case:
    return Case(tool, name, ((tool, args),), **kw)


def _base_for(
    name: str, probes: list[tuple[str, dict[str, Any]]], prop: str
) -> tuple[dict[str, Any], tuple[str, str]]:
    """The probe an enum case starts from: the default, except on a MERGED tool (Task 10), where
    it is the first probe whose mode takes `prop` -- an `op` value tried on mode sample would
    only record the refusal of an argument that mode does not take."""
    merge = merges.MERGES.get(name)
    if merge is not None:
        found = records()
        for label, args in probes:
            member = merge.modes.get(str(args.get("mode")))
            if member and prop in found[member].definition.input_schema.get("properties", {}):
                return dict(args), (name, label)
    return dict(probes[0][1]), (name, "default")


def _other_modes_taking(
    name: str, probes: list[tuple[str, dict[str, Any]]], prop: str, first: tuple[str, str]
) -> list[tuple[str, dict[str, Any], str]]:
    """(probe label, probe args, mode) for each mode of a merged tool, after the one `first`
    already covers, whose member takes `prop` -- one probe per mode."""
    merge = merges.MERGES.get(name)
    if merge is None or prop == "mode":  # the merged tool's own mode is what the probes vary
        return []
    found = records()
    seen = {str(dict(probes).get(first[1], {}).get("mode"))}
    out = []
    for label, args in probes:
        mode = str(args.get("mode"))
        member = merge.modes.get(mode)
        if mode in seen or member is None:
            continue
        seen.add(mode)
        if prop in found[member].definition.input_schema.get("properties", {}):
            out.append((label, dict(args), mode))
    return out


def _tool_cases(tool: Any) -> list[Case]:
    out: list[Case] = []
    probes = wire._probes_of(tool)
    for label, args in probes:
        out.append(_one(tool.name, f"probe:{label}", dict(args), replies=(tool.name, label)))
    default = dict(probes[0][1])
    base = (tool.name, "default")
    schema = tool.input_schema or {}
    props: dict[str, Any] = schema.get("properties", {})
    for prop in sorted(props):
        values = props[prop].get("enum")
        if not values or not all(isinstance(v, str) for v in values):
            continue
        enum_default, enum_base = _base_for(tool.name, probes, prop)
        # A merged tool: skip only values a probe of the SAME mode already sends (step 7 review
        # M-4 -- remove_all's kind:both hid item's refused kind:both). `mode` itself keeps the
        # old rule: every mode has its own probe.
        same = (
            [a for _, a in probes if a.get("mode") == enum_default.get("mode")]
            if tool.name in merges.MERGES and prop != "mode"
            else [a for _, a in probes]
        )
        # Built on another mode's probe (the default mode does not take `prop`): name that mode, or
        # a bare name reads as the default mode's case (step 9: save_look's scope, watch's op).
        base_mode = enum_default.get("mode") if tool.name in merges.MERGES else None
        suffix = f":{base_mode}" if base_mode not in (None, default.get("mode")) else ""
        for value in values:
            if any(a.get(prop) == value for a in same):
                continue
            args = {**enum_default, prop: value}
            if prop == "scope" and value != "atom":
                args.pop("atom", None)
            out.append(_one(tool.name, f"enum:{prop}={value}{suffix}", args, replies=enum_base))
        # A merged tool (Task 10): every FURTHER mode whose member takes the property gets its own
        # enum cases too (ui_close had its own scope cases before it became ui_panel's close).
        for label, margs, mode in _other_modes_taking(tool.name, probes, prop, enum_base):
            for value in values:
                if margs.get(prop) == value:
                    continue
                args = {**margs, prop: value}
                if prop == "scope" and value != "atom":
                    args.pop("atom", None)
                out.append(
                    _one(tool.name, f"enum:{prop}={value}:{mode}", args, replies=(tool.name, label))
                )
    required = list(schema.get("required", []))
    member = merges.member_for(tool.name, default)
    if member != tool.name:
        # The merged schema requires only what EVERY mode needs; the default mode's member keeps
        # its own required arguments (add_plugin's url -- step 6 found missing:url dropped).
        own = records()[member].definition.input_schema.get("required", [])
        required += [arg for arg in own if arg not in required]
    for arg in required:
        if arg in default:
            dropped = {k: v for k, v in default.items() if k != arg}
            out.append(_one(tool.name, f"missing:{arg}", dropped, replies=base))
    seen: set[str] = set()
    # A merged tool's default mode is checked on ITS member's own arguments: another mode's
    # argument is refused as unknown, not as wrong-typed, and would displace the member's own case
    # of that kind (step 7 found mode item recorded on includeNonReal instead of worn).
    mine = (
        set(records()[member].definition.input_schema.get("properties", {}))
        if member != tool.name
        else set(props)
    )
    if "mode" in props:
        # The selector `mode` gets its own wrong-type case, OUTSIDE the one-per-type rule: as a
        # string sorted first it took screenshot's bad:path slot (step 8), and since the argument
        # rename (2026-11-19) it sorts AFTER atom/color/label/fingerprint, which took ITS slot on
        # motion, storable_json, markers, vam_lease and vam_trust_plugin (review of the rename).
        args = {**default, "mode": _wrong(props["mode"])}
        out.append(_one(tool.name, "bad:mode", args, replies=base))
    for prop in sorted(p for p in props if p in mine and p != "mode"):
        kind = _kind(props[prop])
        if kind in seen:
            continue
        seen.add(kind)
        args = {**default, prop: _wrong(props[prop])}
        out.append(_one(tool.name, f"bad:{prop}", args, replies=base))
    out.append(_one(tool.name, "refused", default, replies=base, refuse=True))
    out.append(_one(tool.name, "lease_held", default, replies=base, lease_held=True))
    if tool.name in merges.MERGES:
        # A merged tool's modes can differ in whether they need the lease (watch: reads; a future
        # group may mix): every mode's probe, leased.
        for label, args in probes[1:]:
            out.append(
                _one(
                    tool.name,
                    f"lease_held:{label}",
                    dict(args),
                    replies=(tool.name, label),
                    lease_held=True,
                )
            )
        out += _other_mode_cases(tool.name, probes)
    return out


def _other_mode_cases(name: str, probes: list[tuple[str, dict[str, Any]]]) -> list[Case]:
    """A merged tool's FURTHER modes (one probe each, after the default's): each member's own
    missing-argument, wrong-type and bridge-refusal cases, as it had them before the merge
    (ui_close's bad:atom, missing:scope, refused -- review of step 5, M-1). ':<mode>' names them."""
    merge = merges.MERGES[name]
    found = records()
    first = str(probes[0][1].get("mode"))
    seen = {first}
    out: list[Case] = []
    for label, margs in probes:
        mode = str(margs.get("mode"))
        member = merge.modes.get(mode)
        if mode in seen or member is None:
            continue
        seen.add(mode)
        schema = found[member].definition.input_schema
        props: dict[str, Any] = schema.get("properties", {})
        base = (name, label)
        for arg in schema.get("required", []):
            if arg in margs and arg != "mode":
                dropped = {k: v for k, v in margs.items() if k != arg}
                out.append(_one(name, f"missing:{arg}:{mode}", dropped, replies=base))
        kinds: set[str] = set()
        for prop in sorted(props):
            kind = _kind(props[prop])
            if prop == "mode" or kind in kinds:
                continue
            kinds.add(kind)
            args = {**margs, prop: _wrong(props[prop])}
            out.append(_one(name, f"bad:{prop}:{mode}", args, replies=base))
        out.append(_one(name, f"refused:{mode}", dict(margs), replies=base, refuse=True))
    return out


def _call_for(name: str) -> tuple[str, str, dict[str, Any]]:
    """(tool to call, case-name suffix, default arguments) for a core tool. A merged tool's member
    (Task 10) is not callable by name: it is called as its merged tool with that mode's probe
    arguments, and its cases are recorded under the merged tool with ':<mode>' appended, so every
    per-name loop below keeps covering it."""
    found = merges.modes_of(name)
    if found is None:
        return name, "", _default(name)
    merged, modes = found
    tools = {t.name: t for t in hub_tool_definitions()}
    probes = wire._probes_of(tools[merged])
    default_mode = probes[0][1].get("mode")
    for _label, args in probes:
        mode = args.get("mode")
        if mode in modes:
            # The default mode's cases are named bare, as _tool_cases names them (review M-2).
            suffix = "" if mode == default_mode else f":{mode}"
            return merged, suffix, dict(args)
    raise KeyError(f"{name}: no probe for any of its modes {modes} on {merged}")


def _own_props(name: str) -> dict[str, Any]:
    """A core tool's own input properties (a member's from its unpublished record)."""
    published = {t.name: t for t in hub_tool_definitions()}
    tool = published.get(name) or records()[name].definition
    props: dict[str, Any] = (tool.input_schema or {}).get("properties", {})
    return props


def _denied_cases() -> list[Case]:
    """Each writing tool whose target the CALLER names, aimed at a target the policy denies."""
    out: list[Case] = []
    for name, spec in sorted(core_tools.CORE_TOOLS.items()):
        if not spec.writes or spec.target_resolver is not None:
            continue
        props = _own_props(name)
        tool, suffix, default = _call_for(name)
        # Only PARAM names are denied now: the one storable rule ("claude_bridge") was narrowed to
        # the exact param `bridgeToken` (refusal audit phase 6a, #15), so a tool that names only
        # a storable has no denied target to aim at.
        if spec.target_param_literal is None and spec.target_param_arg in props:
            args = {**default, spec.target_param_arg: "vamMcpInvoke"}
            out.append(_one(tool, f"denied:param{suffix}", args))
    return out


def _table_cases() -> list[Case]:
    out: list[Case] = []
    for tool, what, args in INVALID:
        out.append(_one(tool, f"invalid:{what}", args))
    for name in sorted(core_tools._SCOPE_CAPABLE_TOOLS):
        tool, suffix, default = _call_for(name)
        args = {**default, "atom": "Person", "scope": "session"}
        out.append(_one(tool, f"invalid:atom-and-scope{suffix}", args))
    out += _denied_cases()
    out.append(
        _one(
            "vam_core_set_param",
            "audio:output-state",
            {"atom": "Person", "storable": "HeadAudioSource", "param": "volume", "value": 0.2},
        )
    )
    out.append(
        _one(
            "vam_core_audio_output",
            "audio:not-output-state",
            {"mode": "param", **_LEVEL, "value": 0.2},
        )
    )
    for name in sorted(core_tools._PATH_SCOPED | core_tools._CONTENT_SCOPED):
        tool, suffix, default = _call_for(name)
        if name in ("vam_core_camera", "vam_core_camera_vr"):
            default["mode"] = "view-set"
        args = {**default, "path": "../outside.png"}
        # A content path is confined to the install, a write path to Saves: the same traversal
        # is refused by both (review of refusal-audit phase 3: keep ui_file and apply_preset here).
        out.append(_one(tool, f"path:outside-saves{suffix}", args))
    for name in sorted(core_tools._CAPTURE_PATH_TOOLS):
        tool, suffix, default = _call_for(name)
        if name in ("vam_core_camera", "vam_core_camera_vr"):
            default["mode"] = "view-set"
        args = {**default, "path": "Saves/scene/probe.json"}
        out.append(_one(tool, f"path:not-an-image{suffix}", args))
    hub_names = {t.name for t in hub_tool_definitions()}
    for name in sorted(CLIENT_GATED_TOOLS):
        # D-080: a client-gated ADAPTER tool (VPB's tag_delete) has no hub probe; vam_invoke
        # refuses a gated name before its arguments are looked at, so one valid call stands in.
        default = _default(name) if name in hub_names else {"mode": "delete_tag", "tag": "probe"}
        args = {"name": name, "arguments": default}
        out.append(_one("vam_invoke", f"gated:{name}", args))
    for name in sorted(core_tools._BATCH_READ_EXCLUDED):
        tool, suffix, default = _call_for(name)
        args = {"ops": [{"tool": tool, "arguments": default}]}
        out.append(_one("vam_core_batch_read", f"excluded:{tool}{suffix}", args))
    near = {"atom": "Person", "nearBodyPart": "hip", "radius": 0.5}
    out.append(
        Case(
            "vam_core_mesh_delta",
            "steps:before-after",
            (
                ("vam_core_mesh_delta", {**near, "phase": "before"}),
                ("vam_core_mesh_delta", {**near, "phase": "after"}),
            ),
        )
    )
    out.append(
        Case(
            "vam_trust_plugin",
            "steps:approve-revoke",
            (
                ("vam_trust_list", {}),
                ("vam_trust_plugin", {"mode": "approve", "fingerprint": WAITING}),
                ("vam_trust_list", {}),
                ("vam_trust_plugin", {"mode": "revoke", "fingerprint": WAITING}),
            ),
            replies=("sender_plugin_call", "approved plugin tool"),
            setup="plugin waiting",
        )
    )
    out.append(
        Case(
            "vam_process",
            "steps:launch-close",
            (
                ("vam_lease", {"mode": "acquire", "label": "dispatch equivalence"}),
                ("vam_process", {"mode": "launch"}),
                ("vam_process", {"mode": "status"}),
                ("vam_process", {"mode": "close"}),
            ),
            setup="vam installed",
        )
    )
    return out


def cases() -> list[Case]:
    """Every case, generated from today's probes, schemas and tables."""
    out: list[Case] = []
    for tool in sorted(hub_tool_definitions(), key=lambda t: t.name):
        if tool.name.endswith("_commit"):
            continue  # driven by its preview's probes
        out += _tool_cases(tool)
    out += _table_cases()
    names = [(c.tool, c.name) for c in out]
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, f"two cases share a name: {dupes}"
    return out


def _sorted(value: Any) -> Any:
    """Keys in sorted order, all the way down: a refusal can print an argument dict."""
    if isinstance(value, dict):
        return {k: _sorted(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        return [_sorted(v) for v in value]
    return value


def _error(tool: str, exc: BaseException) -> dict[str, Any]:
    category = getattr(exc, "category", None)
    return {
        "tool": tool,
        "type": type(exc).__name__,
        "message": str(exc),
        "category": getattr(category, "value", category),
        "details": getattr(exc, "details", None),
    }


async def _stage_waiting_plugin(app: Any) -> None:
    """A third-party plugin discovered the production way, and not approved (WireWorld's
    plugin#1_Echo, as the sender_plugin_call fixture records it)."""
    events: list[Any] = []

    def post(event: Any) -> bool:
        events.append(event)
        return True

    def set_routes(routes: dict[str, dict[str, dict[str, str]]]) -> None:
        app.dispatcher.plugin_routes = {**app.dispatcher.plugin_routes, **routes}

    discovery = PluginDiscovery(
        app.dispatcher.transport, post=post, set_routes=set_routes, is_registered=lambda _p: False
    )
    await discovery.sweep(force=True)
    for event in events:
        apply_hub_event(event, app.registry, app.trust)


def run_case(case: Case) -> dict[str, Any]:
    """Run one case in a fresh probe world: what it sent, decided, returned and raised."""
    results: list[Any] = []
    errors: list[Any] = []
    authorizations: list[Any] = []
    roots: list[str] = []
    staged: list[str] = []

    async def call(app: Any, tool: str, args: dict[str, Any]) -> None:
        args = _sorted(args)  # the order a fixture stores, so a replay passes the same
        if WAITING in args.values():
            if not staged:  # the plugin that was waiting when first asked; kept for later calls
                listing = await app.router.route("probe", "probe", "vam_trust_list", {})
                waiting = listing.get("waiting", []) if isinstance(listing, dict) else []
                staged.append(waiting[0]["fingerprint"] if waiting else "none-waiting")
            args = {k: (staged[0] if v == WAITING else v) for k, v in args.items()}
        try:
            result = await app.router.route("probe", "probe", tool, dict(args))
        except Exception as exc:
            errors.append(_error(tool, exc))
            raise
        results.append({"tool": tool, "result": result})
        if isinstance(result, dict) and "commit_token" in result:
            await call(app, tool + "_commit", {**args, "commit_token": result["commit_token"]})

    async def act(app: Any) -> None:
        roots.append(str(app.dispatcher.write_scope.vam_root))
        if case.setup == "plugin waiting":
            await _stage_waiting_plugin(app)
        if case.setup == "vam installed":
            (app.dispatcher.write_scope.vam_root / "VaM.exe").write_bytes(b"")
        if case.lease_held:
            wire.bind_probe_session(app, "other")  # another attached session
            held = {"mode": "acquire", "label": "another session"}
            await app.router.route("other", "other", "vam_lease", held)
        for tool, args in case.calls:
            await call(app, tool, dict(args))

    real_authorize = core_tools.CoreDispatcher._authorize_op

    def spy(self: Any, principal: str, **kw: Any) -> Any:
        eff, denial = real_authorize(self, principal, **kw)
        target = kw["target"]
        authorizations.append(
            {
                "target": None if target is None else [target.storable, target.param],
                "audio_gated": kw["audio_gated"],
                "audio_output_tool": kw.get("audio_output_tool", False),
                "declared": kw["declared"].value,
                "effective": eff.value,
                "denied": None
                if denial is None
                else {"category": denial.category, "error": denial.error},
            }
        )
        return eff, denial

    fixture, label = case.replies
    recorded = [] if case.refuse else wire.load_replies(fixture or case.tool).get(label, [])
    # From the class __dict__: the staticmethod itself, so restoring it does not make it a method.
    real_bootstrap = wire._WireTransport.__dict__["_bootstrap"]
    real_load = wire.load_replies
    if case.refuse:
        wire._WireTransport._bootstrap = staticmethod(
            lambda _t: VamResponse(ok=False, error=REFUSAL, category="not_found")
        )
    wire.load_replies = lambda _name: {label: recorded}
    core_tools.CoreDispatcher._authorize_op = spy  # type: ignore[method-assign]
    try:
        outcome = wire.run_probe(case.tool, label, act, strict=False)
    finally:
        core_tools.CoreDispatcher._authorize_op = real_authorize  # type: ignore[method-assign]
        wire.load_replies = real_load
        wire._WireTransport._bootstrap = real_bootstrap
    doc = {
        "frames": outcome["frames"],
        "timeouts": outcome["timeouts"],
        "authorizations": authorizations,
        "outcome": outcome["outcome"],
        "results": results,
        "errors": errors,
    }
    return _mask(json.loads(json.dumps(doc, default=str)), roots)


def _mask(value: Any, roots: list[str]) -> Any:
    if isinstance(value, dict):
        return {
            k: (_token(v) if k == "commit_token" else _mask(v, roots)) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask(v, roots) for v in value]
    if isinstance(value, int) and not isinstance(value, bool) and value == os.getpid():
        return "<self-pid>"
    if isinstance(value, str):
        if value == vam_mcp.__version__:
            return "<version>"  # a release must not re-record every fixture that reports it
        text = value
        for root in roots:
            text = text.replace(root, "<ROOT>").replace(root.replace("\\", "/"), "<ROOT>")
        text = _TMP.sub("<TMP>", text)
        if "<ROOT>" in text or "<TMP>" in text:
            text = text.replace("\\", "/")  # the same path on every OS
        return _ISO.sub("<TIME>", text)
    return value


def _token(value: Any) -> str:
    """A commit token changes every run (it carries a clock); its SHAPE must not."""
    return "<token>" if isinstance(value, str) and value else f"<NOT A TOKEN: {value!r}>"


def record_all() -> dict[str, dict[str, Any]]:
    docs: dict[str, dict[str, Any]] = {}
    for case in cases():
        doc = docs.setdefault(case.tool, {"tool": case.tool, "cases": {}})
        doc["cases"][case.name] = {"definition": case.definition(), **run_case(case)}
    return docs


def _write(docs: dict[str, dict[str, Any]]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for path in OUT.glob("*.json"):
        if path.stem not in docs:
            path.unlink()
    for tool, doc in docs.items():
        # Bytes, not text: write_text would write CRLF on Windows and mark every fixture changed.
        text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
        (OUT / f"{tool}.json").write_bytes(text.encode("utf-8"))


def _stale(docs: dict[str, dict[str, Any]]) -> list[str]:
    bad = []
    on_disk = {p.stem for p in OUT.glob("*.json")}
    for tool, doc in docs.items():
        path = OUT / f"{tool}.json"
        if not path.exists() or json.loads(path.read_text(encoding="utf-8")) != json.loads(
            json.dumps(doc, sort_keys=True)
        ):
            bad.append(tool)
    return bad + sorted(on_disk - set(docs))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--record", action="store_true")
    group.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    docs = record_all()
    if a.record:
        again = record_all()
        unstable = [
            t
            for t in docs
            if json.dumps(docs[t], sort_keys=True) != json.dumps(again[t], sort_keys=True)
        ]
        if unstable:
            print(f"unstable between runs (mask more): {unstable}")
            return 1
        _write(docs)
        print(f"recorded {sum(len(d['cases']) for d in docs.values())} cases for {len(docs)} tools")
        return 0
    stale = _stale(docs)
    if stale:
        print(f"dispatch equivalence differs for: {stale}")
        return 1
    print(f"dispatch equivalence holds ({len(docs)} tools)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
