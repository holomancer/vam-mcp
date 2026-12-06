"""Merged tools (pre-launch spec 6b, Task 10): one published tool with a `mode`, over its members.

A merged tool is a published ALIAS: `mode` picks a member, whose record (dispatch spec, tables,
gating) runs unchanged. The members are no longer published and cannot be called by name. Every
old behaviour must be reachable through the merged tool, sending the bridge EXACTLY the frame the
old tool sent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import CoreToolError, core_tool_definitions, unpublished_refusal
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools import merges
from vam_mcp.tools.merges import MERGES, member_of, resolve
from vam_mcp.transport import VamResponse

C = "vam_core_"
WATCH = C + "watch"

#: mode -> (old tool, a valid call's arguments, minus mode)
WATCH_CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "sample": (C + "sample", {"atom": "Person", "storable": "s", "param": "x", "seconds": 1}),
    "until": (
        C + "wait_until",
        {"atom": "Person", "storable": "s", "param": "x", "op": "ge", "value": 1},
    ),
    "stable": (
        C + "wait_until_stable",
        {"atom": "Person", "storable": "s", "param": "x", "tolerance": 0.01},
    ),
    "hold": (
        C + "watch_hold",
        {
            "atom": "Person",
            "controller": "hipControl",
            "expected": {"x": 0, "y": 1, "z": 0},
            "tolerance": 0.01,
        },
    ),
}


def _published() -> dict[str, Any]:
    return {d.name: d for d in hub_tool_definitions()}


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"met": True, "held": True})

    t.on_call("sample", ok)
    return build_hub(t, env={}), t


# ----------------------------------------------------------------------------------- the surface
def test_watch_is_published_and_its_members_are_not() -> None:
    published = _published()
    assert WATCH in published
    for _mode, (old, _args) in WATCH_CALLS.items():
        assert old not in published
    assert WATCH in {d.name for d in core_tool_definitions()}


def test_watch_takes_a_required_mode_naming_each_member() -> None:
    schema = _published()[WATCH].input_schema
    assert schema["properties"]["mode"]["enum"] == list(WATCH_CALLS)
    assert schema["required"][0] == "mode"
    assert "atom" in schema["required"]  # every member requires it
    assert "op" not in schema["required"]  # only one member does
    assert schema["additionalProperties"] is False


def test_watch_schema_carries_every_members_property() -> None:
    from vam_mcp.tools import records

    found = records()
    props = _published()[WATCH].input_schema["properties"]
    for _mode, (old, _args) in WATCH_CALLS.items():
        assert set(found[old].definition.input_schema["properties"]) <= set(props)


def test_a_shared_property_says_which_mode_each_description_is_for() -> None:
    seconds = _published()[WATCH].input_schema["properties"]["seconds"]["description"]
    assert "until:" in seconds and "sample" in seconds


# ------------------------------------------------------------------------------------ resolution
def test_resolve_maps_mode_to_the_member_and_drops_mode() -> None:
    got = resolve(WATCH, {"mode": "until", "atom": "P"})
    assert got is not None
    assert (got.member, got.arguments, got.mode) == (C + "wait_until", {"atom": "P"}, "until")


def test_resolve_leaves_any_other_tool_alone() -> None:
    assert resolve(C + "get_param", {"atom": "P"}) is None
    assert merges.dispatched(C + "get_param", {"atom": "P"}) == (C + "get_param", {"atom": "P"})


@pytest.mark.parametrize("mode", [None, "", "window", 3])
def test_resolve_refuses_a_missing_or_unknown_mode_naming_the_valid_ones(mode: Any) -> None:
    args = {"atom": "P"} if mode is None else {"mode": mode, "atom": "P"}
    with pytest.raises(merges.ModeError, match="sample, until, stable, hold"):
        resolve(WATCH, args)


def test_member_of_names_the_merged_tool_and_mode() -> None:
    assert member_of(C + "watch_hold") == (WATCH, "hold")
    assert member_of(C + "get_param") is None


# --------------------------------------------------------------------- every old behaviour reached
@pytest.mark.parametrize("mode", list(WATCH_CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, args = WATCH_CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", WATCH, {"mode": mode, **args})
    via_merged = t.sent_frames[-1]
    # The old tool's own dispatch spec still exists, unpublished: what it sends is the reference.
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert via_merged == t2.sent_frames[-1]
    assert via_merged[0] == "sample"


async def test_vam_invoke_reaches_a_mode_too() -> None:
    hub, t = _hub()
    old, args = WATCH_CALLS["stable"]
    await hub.router.route_scanned(
        "p", "c", "vam_invoke", {"name": WATCH, "arguments": {"mode": "stable", **args}}
    )
    assert t.sent_frames[-1][1].get("untilStable") == "true"


# ------------------------------------------------------------------------- a member is refused
@pytest.mark.parametrize("mode", list(WATCH_CALLS))
async def test_a_members_own_name_is_refused(mode: str) -> None:
    old, args = WATCH_CALLS[mode]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, dict(args))
    assert str(err.value) == unpublished_refusal(old)
    assert err.value.category == "not_found"
    assert t.sent_frames == []


async def test_a_members_own_name_is_refused_through_vam_invoke_too() -> None:
    hub, t = _hub()
    old, args = WATCH_CALLS["sample"]
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", "vam_invoke", {"name": old, "arguments": args})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


# --------------------------------------------------------------------------------------- errors
async def test_a_members_argument_error_names_the_merged_tool_and_mode_not_the_old_name() -> None:
    hub, t = _hub()
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", WATCH, {"mode": "until", "atom": "Person"})
    text = str(err.value)
    assert WATCH in text and "until" in text
    assert C + "wait_until" not in text
    assert t.sent_frames == []


async def test_an_argument_of_another_mode_is_refused() -> None:
    hub, t = _hub()
    args = {"mode": "sample", "atom": "Person", "expected": {"x": 0, "y": 0, "z": 0}}
    with pytest.raises((HubToolError, CoreToolError), match="expected"):
        await hub.router.route_scanned("p", "c", WATCH, args)
    assert t.sent_frames == []


async def test_an_unknown_mode_is_a_bad_request() -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", WATCH, {"mode": "window", "atom": "Person"})
    assert err.value.category == "bad_request"
    assert t.sent_frames == []


# ---------------------------------------------------------------------------------------- batch
async def test_batch_read_refuses_a_members_own_name() -> None:
    hub, t = _hub()
    ops = [{"tool": C + "sample", "arguments": WATCH_CALLS["sample"][1]}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert str(err.value) == f"{C}batch_read: {unpublished_refusal(C + 'sample')}"
    assert t.sent_frames == []


async def test_batch_read_judges_a_merged_tool_by_its_member() -> None:
    # Every watch mode is a SLOW op, which a batch refuses; the refusal must say so for the merged
    # name, not call it unknown.
    hub, t = _hub()
    ops = [{"tool": WATCH, "arguments": {"mode": "sample", **WATCH_CALLS["sample"][1]}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    text = str(err.value)
    assert WATCH in text and "unknown" not in text.lower()
    assert C + "sample'" not in text


def test_merges_table_lists_watch_with_its_modes_in_order() -> None:
    assert dict(MERGES[WATCH].modes) == {m: old for m, (old, _a) in WATCH_CALLS.items()}


# ---------------------------------------------------------------------------------- output schema
def test_watch_publishes_one_output_schema_every_modes_reply_satisfies() -> None:
    import jsonschema

    schema = _published()[WATCH].output_schema
    assert schema is not None and "met" in schema["properties"]
    assert not schema.get("required")
    hold_reply = {
        "source": "Person/hipControl",
        "frames": 30,
        "badFrames": 0,
        "firstBadFrame": -1,
        "worstDrift": 0.001,
        "tolerance": 0.01,
        "lastValue": {"x": 0, "y": 1, "z": 0},
        "held": True,
        "meansWhat": "held",
    }
    jsonschema.validate(hold_reply, schema)
    jsonschema.validate({"mode": "window", "min": 0.1, "max": 0.2, "samples": 30}, schema)


def test_merging_output_schemas_that_clash_is_refused() -> None:
    a = {"type": "object", "properties": {"frames": {"type": "integer"}}}
    b = {"type": "object", "properties": {"frames": {"type": "string"}}}
    with pytest.raises(ValueError, match="'frames'"):
        merges.union_output({"a": a, "b": b})
    assert merges.union_output({"a": None, "b": None}) is None


# ----------------------------------------------------------------------------------------- lease
@pytest.mark.parametrize("mode", list(WATCH_CALLS))
async def test_a_merged_reads_member_needs_no_lease(mode: str) -> None:
    # Found by the dispatch-equivalence re-record: the lease rule classified a tool by the
    # PUBLISHED list, where a member no longer is, so it failed closed and treated every watch
    # read as a write that needs the lease.
    hub, _t = _hub()
    old, args = WATCH_CALLS[mode]
    assert hub.router._needs_lease(old, args) is False
    assert hub.router._needs_lease(WATCH, {"mode": mode, **args}) is False


async def test_a_wrong_type_in_a_mode_is_refused_by_the_members_schema_before_vam() -> None:
    # The member's own published schema checks a resolved call (the merged schema is the looser
    # union), and the refusal names the merged tool and mode.
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", WATCH, {"mode": "sample", "atom": 12345})
    assert err.value.category == "bad_request"
    assert f"{WATCH} (mode 'sample'): atom" in str(err.value)
    assert t.sent_frames == []


def test_a_merged_tool_whose_members_hints_differ_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vam_mcp import annotations

    changed = dict(annotations.TOOL_HINTS)
    entry = changed[C + "watch_hold"]
    changed[C + "watch_hold"] = type(entry)(entry.reason, idempotent=False)
    monkeypatch.setattr(annotations, "TOOL_HINTS", changed)
    watch = _published()[WATCH]
    names = set(_published())
    with pytest.raises(ValueError, match="hints differ"):
        annotations.tool_annotations(watch, names)


# ------------------------------------------------- the mechanism, for the merges still to come
#: set_mode's shape (review I-1): game_mode takes its OWN `mode`, so it is reached as two modes,
#: each fixing that argument; scene_stop is lease-exempt (review I-2).
FAKE = merges.Merge(
    C + "fake",
    "t",
    "d",
    {"stop": C + "scene_stop", "play": C + "game_mode", "edit": C + "game_mode"},
    fixed={"play": {"mode": "play"}, "edit": {"mode": "edit"}},
)


def test_a_mode_fixes_a_members_own_mode_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(merges.MERGES, FAKE.name, FAKE)
    got = resolve(FAKE.name, {"mode": "edit"})
    assert got is not None and (got.member, got.arguments) == (C + "game_mode", {"mode": "edit"})


def test_a_caller_cannot_set_an_argument_its_mode_fixes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = merges.Merge(C + "fake2", "t", "d", {"a": C + "get_param"}, fixed={"a": {"param": "p"}})
    monkeypatch.setitem(merges.MERGES, fake.name, fake)
    with pytest.raises(merges.ModeError, match="set by the mode itself"):
        resolve(fake.name, {"mode": "a", "param": "q"})


def test_a_member_argument_named_mode_that_its_mode_does_not_fix_is_refused() -> None:
    a = {"type": "object", "properties": {"mode": {"type": "string"}}, "required": ["mode"]}
    with pytest.raises(ValueError, match="takes its own 'mode'"):
        merges.union_schema({"play": a})
    with pytest.raises(ValueError, match="takes its own 'mode'"):
        merges.union_schema({"play": a, "edit": a}, {"play": {"mode": "play"}})


def test_a_fixed_argument_is_hidden_from_the_published_schema() -> None:
    a = {"type": "object", "properties": {"mode": {"type": "string"}, "x": {"type": "number"}}}
    schema = merges.union_schema(
        {"play": a, "edit": a}, {"play": {"mode": "p"}, "edit": {"mode": "e"}}
    )
    assert schema["properties"]["mode"]["enum"] == ["play", "edit"]
    assert set(schema["properties"]) == {"mode", "x"}


def test_a_property_whose_shape_differs_per_mode_is_published_as_any_of() -> None:
    # Review I-3: plugin (timeout), wear (kind) and capture (settle) differ; the member's own
    # schema still checks the resolved call exactly.
    a = {"type": "object", "properties": {"x": {"type": "string", "description": "A"}}}
    b = {"type": "object", "properties": {"x": {"type": "number", "description": "B"}}}
    prop = merges.union_schema({"a": a, "b": b})["properties"]["x"]
    assert prop["anyOf"] == [{"type": "string"}, {"type": "number"}]
    assert "a: A" in prop["description"] and "b: B" in prop["description"]


def test_the_mode_description_lists_each_modes_required_arguments() -> None:
    # Review M-4: the union's `required` cannot say what one mode needs; the description does.
    text = _published()[WATCH].input_schema["properties"]["mode"]["description"]
    assert "until: atom, op, value" in text and "hold: atom, expected, tolerance" in text


def test_differing_descriptions_are_separated() -> None:
    seconds = _published()[WATCH].input_schema["properties"]["seconds"]["description"]
    assert " | " in seconds


async def test_vam_invoke_of_a_merged_tool_classifies_the_lease_by_the_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review I-2: through vam_invoke, the lease is the MEMBER's, not the merged name's -- a mode
    # whose member only reads needs no lease, a writing mode does, an unresolvable one fails closed.
    # (A merge never mixes weights in practice -- the same-weight rule -- but the classification
    # must not depend on that.)
    mixed = merges.Merge(
        C + "fake_rw", "t", "d", {"read": C + "get_param", "write": C + "set_param"}
    )
    monkeypatch.setitem(merges.MERGES, mixed.name, mixed)
    hub, _t = _hub()
    read = {"name": mixed.name, "arguments": {"mode": "read"}}
    write = {"name": mixed.name, "arguments": {"mode": "write"}}
    assert hub.router._needs_lease("vam_invoke", read) is False
    assert hub.router._needs_lease("vam_invoke", write) is True
    assert hub.router._needs_lease("vam_invoke", {"name": mixed.name, "arguments": {}}) is True


async def test_vam_list_tools_does_not_know_a_members_own_name() -> None:
    hub, _t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", "vam_list_tools", {"name": C + "watch_hold"})
    assert str(err.value) == f"vam_list_tools: {unpublished_refusal(C + 'watch_hold')}"


def test_batch_reads_wire_name_hint_never_names_a_member() -> None:
    from vam_mcp.core_tools import batch_read_rejection

    # A published tool's wire name is a slip the batch can fix for the caller ...
    assert f"the tool is '{C}get_param'" in batch_read_rejection("get_param")
    # ... a member's would point at a name no call can use.
    for member in sorted(merges.member_names()):
        short = member.removeprefix(C)
        text = batch_read_rejection(short)
        assert text.startswith(f"unknown tool {short!r}. Batchable core reads: "), text
        assert not [m for m in merges.member_names() if m in text], text


def test_no_merged_member_is_batchable() -> None:
    # dispatch_batch_read checks a batched op's arguments under its MEMBER's name, which is right
    # only while no member gets past the batch gate. Final fix wave: this used to check
    # batchable_core_reads(), which names a member by its merged LABEL, so it could never fail.
    # The unlabelled table, and the gate itself.
    from vam_mcp.core_tools import batch_read_rejection, batchable_core_names

    assert not set(batchable_core_names()) & merges.member_names()
    for member in sorted(merges.member_names()):
        assert batch_read_rejection(member), f"{member} would be batchable"


def test_no_merge_joins_a_client_gated_or_grant_tool() -> None:
    # Review M-5: those are gated by NAME, so a merged name would walk around the gate. The one
    # exception keeps the gate whole: a merge whose OWN name is the gated one (refusal audit phase
    # 4b: vam_core_audio_output's modes), so the single name a client gates covers every mode.
    from vam_mcp.router import CLIENT_GATED_TOOLS

    for merge in MERGES.values():
        if merge.name in CLIENT_GATED_TOOLS:
            continue
        joined = {merge.name, *merge.modes.values()}
        assert not joined & set(CLIENT_GATED_TOOLS), merge.name


async def test_vam_invoke_cannot_reach_a_gated_merges_mode_by_any_name() -> None:
    # The gated name is refused before the merge resolves; a member's own is not published.
    from vam_mcp.router import CLIENT_GATED_TOOLS, HubToolError

    hub, _t = _hub()
    for merge in MERGES.values():
        if merge.name not in CLIENT_GATED_TOOLS:
            continue
        for name in (merge.name, *merge.modes.values()):
            with pytest.raises(HubToolError) as caught:
                await hub.router.route_scanned(
                    "p", "c", "vam_invoke", {"name": name, "arguments": {"mode": "action"}}
                )
            # The gate itself, not a schema error (review of phase 4b, minor 7).
            text = str(caught.value)
            assert "directly" in text or "no published tool" in text, text


def test_a_capture_merge_would_still_return_its_image() -> None:
    # Review I-4: images are keyed on the member the mode names.
    from vam_mcp.server import IMAGE_TOOLS

    capture = merges.Merge(C + "capture", "t", "d", {"shot": C + "screenshot"})
    assert merges.member_for(C + "screenshot", {}) in IMAGE_TOOLS
    original = dict(merges.MERGES)
    try:
        merges.MERGES[capture.name] = capture
        assert merges.member_for(capture.name, {"mode": "shot"}) in IMAGE_TOOLS
    finally:
        merges.MERGES.clear()
        merges.MERGES.update(original)


def test_a_merged_capture_mode_returns_its_image_inline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I-4, through the real _capture_images: keyed on the member the mode names.
    from types import SimpleNamespace

    from vam_mcp.paths import WriteScope
    from vam_mcp.server import _capture_images

    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    router: Any = SimpleNamespace(dispatcher=SimpleNamespace(write_scope=WriteScope(tmp_path)))
    capture = merges.Merge(C + "capture", "t", "d", {"shot": C + "screenshot"})
    monkeypatch.setitem(merges.MERGES, capture.name, capture)
    blocks = _capture_images(router, capture.name, {"mode": "shot"}, {"path": "Saves/shot.png"})
    assert blocks and any(getattr(b, "type", "") == "image" for b in blocks)


def test_batchable_reads_name_a_batchable_member_by_its_merged_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vam_mcp.core_tools import batchable_core_reads

    fake = merges.Merge(C + "fake3", "t", "d", {"read": C + "get_param"})
    monkeypatch.setitem(merges.MERGES, fake.name, fake)
    listed = batchable_core_reads()
    assert f"{fake.name} (mode 'read')" in listed and C + "get_param" not in listed


async def test_vam_invoke_of_unpublished_members_uses_their_own_declared_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review of step 4 (M-5): the mixed test above uses published members, so the unpublished
    # branch (a member's own declared class) needs members that ARE unpublished.
    mixed = merges.Merge(
        C + "fake_unpub", "t", "d", {"read": C + "sample", "write": C + "scene_play"}
    )
    monkeypatch.setitem(merges.MERGES, mixed.name, mixed)
    hub, _t = _hub()
    read = {"name": mixed.name, "arguments": {"mode": "read"}}
    write = {"name": mixed.name, "arguments": {"mode": "write"}}
    assert hub.router._needs_lease("vam_invoke", read) is False
    assert hub.router._needs_lease("vam_invoke", write) is True


def test_string_enums_that_differ_merge_into_ONE_enum_saying_each_modes_values() -> None:
    # Task 10 step 7: wear_item's kind is clothing|hair, remove_all_worn's adds both. anyOf is
    # avoided on the published surface (some clients and strict adapters reject it; review of
    # step 6, M-1): one enum of every value, each mode's description naming the values it takes.
    # The member's own schema still refuses a value its mode does not take.
    from vam_mcp.tools.merges import union_schema

    a = {
        "properties": {
            "kind": {"type": "string", "enum": ["clothing", "hair"], "description": "A."}
        }
    }
    b = {
        "properties": {
            "kind": {"type": "string", "enum": ["clothing", "hair", "both"], "description": "B."}
        }
    }
    kind = union_schema({"item": a, "remove_all": b})["properties"]["kind"]
    assert "anyOf" not in kind
    assert kind["type"] == "string" and kind["enum"] == ["clothing", "hair", "both"]
    assert "item: A. One of: clothing, hair." in kind["description"]
    assert "remove_all: B. One of: clothing, hair, both." in kind["description"]


def test_an_enum_with_more_than_type_and_enum_is_NOT_merged() -> None:
    # Review of step 7 (M-7): merging is only for plain string enums; an enum with a default (or
    # any other key) keeps its own shape under anyOf, so no mode's default is silently dropped.
    from vam_mcp.tools.merges import union_schema

    a = {"properties": {"k": {"type": "string", "enum": ["x"], "default": "x"}}}
    b = {"properties": {"k": {"type": "string", "enum": ["x", "y"]}}}
    k = union_schema({"one": a, "two": b})["properties"]["k"]
    assert "anyOf" in k and {"type": "string", "enum": ["x"], "default": "x"} in k["anyOf"]


def test_number_ranges_that_differ_merge_into_ONE_widest_range_saying_each_modes_range() -> None:
    # Task 10 step 8: screenshot's size is 16..4096, zoom_shot's 64..2048. No anyOf (some clients
    # reject it): one range covering both, each mode's description naming its own; the member's
    # schema still refuses a value outside ITS range.
    from vam_mcp.tools.merges import union_schema

    a = {
        "properties": {
            "n": {"type": "integer", "minimum": 16, "maximum": 4096, "description": "A."}
        }
    }
    b = {
        "properties": {
            "n": {"type": "integer", "minimum": 64, "maximum": 2048, "description": "B."}
        }
    }
    n = union_schema({"view": a, "zoom": b})["properties"]["n"]
    assert "anyOf" not in n
    assert (n["type"], n["minimum"], n["maximum"]) == ("integer", 16, 4096)
    assert "view: A. Range: 16..4096." in n["description"]
    assert "zoom: B. Range: 64..2048." in n["description"]


def test_ranges_of_different_types_or_extra_keys_are_NOT_merged() -> None:
    from vam_mcp.tools.merges import union_schema

    a = {"properties": {"n": {"type": "integer", "minimum": 1, "maximum": 9}}}
    b = {"properties": {"n": {"type": "number", "minimum": 1, "maximum": 9}}}
    assert "anyOf" in union_schema({"x": a, "y": b})["properties"]["n"]
    c = {"properties": {"n": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2}}}
    assert "anyOf" in union_schema({"x": a, "y": c})["properties"]["n"]


def test_no_agent_facing_string_names_a_retired_tool() -> None:
    # Review of step 8 (I-1): camera refusals, invoke_binding's verifyMeans and zoom_shot's own
    # errors still told the agent to "use vam_core_screenshot" -- a name it cannot call, outside
    # anything the rewording reaches. Any prose literal (with a space) in the hub or the bridge
    # that names a merged-away member fails here.
    import io
    import re
    import tokenize

    root = Path(__file__).resolve().parents[1]
    retired = sorted({m for g in MERGES.values() for m in g.modes.values()}, key=len, reverse=True)
    pat = re.compile(r"\b(" + "|".join(map(re.escape, retired)) + r")\b")
    hits: list[str] = []
    for f in sorted((root / "src" / "vam_mcp").rglob("*.py")):
        source = f.read_text(encoding="utf-8")
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.STRING and " " in tok.string and pat.search(tok.string):
                hits.append(f"{f.name}:{tok.start[0]}")
    literal = re.compile(r'"((?:[^"\\]|\\.)*)"')
    for f in sorted((root / "bepinex").glob("*.cs")):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip().startswith("//"):
                continue
            if any(" " in s and pat.search(s) for s in literal.findall(line)):
                hits.append(f"{f.name}:{i}")
    assert hits == []


def test_the_user_docs_name_no_retired_tool() -> None:
    # Review of step 8 (M-5): SECURITY.md told a user writing permission rules to target
    # vam_core_screenshot / vam_core_zoom_shot -- names that no longer exist.
    root = Path(__file__).resolve().parents[1]
    retired = {m for g in MERGES.values() for m in g.modes.values()}
    for doc in ("docs/DEVELOPMENT.md", "SECURITY.md"):
        text = (root / doc).read_text(encoding="utf-8")
        assert not [m for m in sorted(retired) if m in text], doc
