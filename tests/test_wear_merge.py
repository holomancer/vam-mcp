"""vam_core_wear (pre-launch spec 6b, Task 10 step 7): put on, take off, or strip everything.

One merged tool over wear_item (mode item: one item on or off) and remove_all_worn (mode
remove_all: every clothing and/or hair item). Both change what a Person wears and share their
hints. Every mode must send the bridge exactly the frame its old tool sent, take the lease, be
refused by a batch, and keep each member's own arguments to its mode.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import CoreToolError, unpublished_refusal
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools.merges import MERGES
from vam_mcp.transport import VamResponse

C = "vam_core_"
WEAR = C + "wear"
ITEM = "Probe.Pack.1:/Custom/Clothing/Female/Probe/probe.vam"

#: mode -> (old tool, its wire op, a valid call's arguments, minus mode)
CALLS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "item": (
        C + "wear_item",
        "wear_item",
        {"atom": "Person", "item": ITEM, "kind": "hair", "worn": False, "timeout": 20},
    ),
    "remove_all": (
        C + "remove_all_worn",
        "remove_all_worn",
        {"atom": "Person", "kind": "both", "includeNonReal": True},
    ),
}


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"worn": "false", "wornAfter": "0"})

    for _old, op, _a in CALLS.values():
        t.on_call(op, ok)
    return build_hub(t, env={}), t


def _frames(t: MockVamTransport, op: str) -> list[Any]:
    return [f for f in t.sent_frames if f[0] == op]


def test_wear_is_published_with_item_and_remove_all_and_its_members_are_not() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    assert WEAR in defs
    assert not {old for old, _op, _a in CALLS.values()} & set(defs)
    schema = defs[WEAR].input_schema
    assert schema["properties"]["mode"]["enum"] == list(CALLS)
    assert schema["required"] == ["mode", "atom"]
    assert schema["properties"]["item"]["description"].startswith("(mode item)")
    assert schema["properties"]["includeNonReal"]["description"].startswith("(mode remove_all)")
    kind = schema["properties"]["kind"]
    assert "anyOf" not in kind and kind["enum"] == ["clothing", "hair", "both"]


def test_the_merge_is_declared() -> None:
    assert dict(MERGES[WEAR].modes) == {m: old for m, (old, _op, _a) in CALLS.items()}


@pytest.mark.parametrize("mode", list(CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, op, args = CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", WEAR, {"mode": mode, **args})
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert _frames(t, op) and _frames(t, op) == _frames(t2, op)


@pytest.mark.parametrize(
    ("mode", "extra"),
    [
        ("remove_all", {"item": ITEM}),
        ("remove_all", {"worn": True}),
        ("item", {"includeNonReal": True}),
    ],
)
async def test_an_argument_of_the_other_mode_is_refused_before_vam(
    mode: str, extra: dict[str, Any]
) -> None:
    _old, _op, args = CALLS[mode]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", WEAR, {"mode": mode, **args, **extra})
    assert err.value.category == "bad_request" and f"'{mode}'" in str(err.value)
    assert t.sent_frames == []


async def test_kind_both_is_refused_for_one_item() -> None:
    # One enum on the published surface, but mode item's own schema takes clothing|hair only.
    _old, _op, args = CALLS["item"]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", WEAR, {"mode": "item", **args, "kind": "both"})
    # Review of step 7 (M-5): the refusal itself, not a substring an unrelated refusal also has.
    assert err.value.category == "bad_request"
    assert "kind: 'both' is not one of" in str(err.value) and t.sent_frames == []


@pytest.mark.parametrize("old", sorted({old for old, _op, _a in CALLS.values()}))
async def test_a_members_own_name_is_refused(old: str) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, {"atom": "Person", "item": ITEM})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


async def test_both_modes_take_the_lease_directly_and_through_vam_invoke() -> None:
    hub, _t = _hub()
    needs = hub.router._needs_lease
    for mode, (old, _op, args) in CALLS.items():
        assert needs(old, args) is True, mode
        assert needs(WEAR, {"mode": mode, **args}) is True, mode
        assert needs("vam_invoke", {"name": WEAR, "arguments": {"mode": mode, **args}}) is True


async def test_a_batch_refuses_wear_naming_the_merged_tool() -> None:
    hub, _t = _hub()
    ops = [{"tool": WEAR, "arguments": {"mode": "remove_all", "atom": "Person"}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert WEAR in str(err.value) and C + "remove_all_worn" not in str(err.value)


async def test_a_bridge_refusal_names_the_merged_tool_and_mode() -> None:
    # The bridge's own prefix ("wear_item requires ...", "remove_all_worn: ...") is a wire op the
    # agent cannot call; it reads as the merged label.
    for mode, message in (
        ("item", "wear_item requires a full addressed 'item' path like X"),
        ("remove_all", "remove_all_worn: atom 'Person' has no 'geometry' storable."),
    ):
        _old, op, args = CALLS[mode]
        t = MockVamTransport()

        async def refuse(_args: dict[str, Any], message: str = message) -> VamResponse:
            return VamResponse(ok=False, content=None, error=message, category="bad_request")

        t.on_call(op, refuse)
        hub = build_hub(t, env={})
        with pytest.raises(HubToolError) as err:
            await hub.router.route_scanned("p", "c", WEAR, {"mode": mode, **args})
        assert str(err.value).startswith(f"{WEAR} (mode '{mode}')"), str(err.value)


def test_the_description_keeps_what_each_old_tool_promised() -> None:
    text = {d.name: d for d in hub_tool_definitions()}[WEAR].description
    first = text.split(". ", 1)[0].lower()
    assert "wear" in first and "all" in first
    # item: mounts the package itself, worn only after the MESH loaded, recolour targets.
    assert "do NOT mount" in text and "MESH" in text and "subStorables" in text
    # Review of step 7: the REPLY's worn means the mesh loaded (M-1), not when to pass worn; a
    # load timeout is worth retrying (M-2).
    assert "reply worn=true means the MESH loaded" in text and "load_timeout is retryable" in text
    # remove_all: material tuning is lost (checkpoint first), LOCKED items stay (stillWorn).
    assert "vam_core_checkpoint" in text and "stillWorn" in text
    # Review of step 7 (I-1): remove_all takes the HAIR too unless told otherwise -- the old
    # "Pass kind to strip clothing but keep hair" is the sentence that stops it.
    assert "kind defaults to both" in text and "kind:'clothing' to keep hair" in text


def test_find_content_points_at_the_merged_tool() -> None:
    text = {d.name: d for d in hub_tool_definitions()}["vam_find_content"].description
    assert "wear_item" not in text and WEAR in text


def test_the_careful_page_names_no_retired_tool() -> None:
    # Review of step 7 (M-3): the reason read "... as remove_all_worn does".
    from scripts import permission_profiles as pp

    reasons = dict(pp.ask_reasons(pp.published_tools()))
    assert "remove_all_worn" not in reasons[WEAR] and "wear_item" not in reasons[WEAR]


def test_the_recording_refuses_kind_both_for_mode_item() -> None:
    # Review of step 7 (M-4): the one call the single published enum lets through a strict
    # client -- refused by the member's schema, now recorded like any other case.
    import json
    from pathlib import Path

    cases = json.loads(
        (
            Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "dispatch" / f"{WEAR}.json"
        ).read_text(encoding="utf-8")
    )["cases"]
    case = cases["enum:kind=both"]
    assert case["frames"] == [] and "'both' is not one of" in case["errors"][0]["message"]
