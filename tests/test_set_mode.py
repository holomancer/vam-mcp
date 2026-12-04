"""vam_core_set_mode (pre-launch spec 6b, Task 10 step 4): freeze / unfreeze / Play / Edit.

One merged tool over scene_stop (freeze), scene_play (unfreeze) and game_mode, which takes its OWN
`mode` argument: it is reached as two modes, play_mode and edit_mode, each fixing that argument
(tools/merges.py Merge.fixed). Every mode must send the bridge exactly the frame its old tool sent,
and every mode takes the lease, directly and via vam_invoke: freeze is a creator's tool (stop
physics while making changes), not a safety stop (D-051, owner 2026-11-17).
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools.merges import MERGES, resolve
from vam_mcp.transport import VamResponse

C = "vam_core_"
SET_MODE = C + "set_mode"

#: mode -> (old tool, the old tool's arguments)
CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "freeze": (C + "scene_stop", {}),
    "unfreeze": (C + "scene_play", {}),
    "play_mode": (C + "game_mode", {"mode": "play"}),
    "edit_mode": (C + "game_mode", {"mode": "edit"}),
}


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"frozen": "true", "gameMode": "edit"})

    t.on_call("freeze", ok)
    t.on_call("game_mode", ok)
    return build_hub(t, env={}), t


def test_set_mode_is_published_with_four_modes_and_no_other_argument() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    assert SET_MODE in defs
    assert not {old for old, _a in CALLS.values()} & set(defs)
    schema = defs[SET_MODE].input_schema
    assert schema["properties"]["mode"]["enum"] == list(CALLS)
    # game_mode's own `mode` is FIXED per mode, so the published schema has nothing else.
    assert set(schema["properties"]) == {"mode"}
    assert schema["required"] == ["mode"]


def test_the_merge_is_declared_with_its_fixed_arguments() -> None:
    merge = MERGES[SET_MODE]
    assert dict(merge.modes) == {m: old for m, (old, _a) in CALLS.items()}
    assert merge.fixed == {"play_mode": {"mode": "play"}, "edit_mode": {"mode": "edit"}}


@pytest.mark.parametrize("mode", list(CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, args = CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", SET_MODE, {"mode": mode})
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert t.sent_frames[-1] == t2.sent_frames[-1]


def test_game_modes_own_mode_comes_from_the_merged_mode() -> None:
    got = resolve(SET_MODE, {"mode": "edit_mode"})
    assert got is not None and got.arguments == {"mode": "edit"}


async def test_an_extra_argument_is_refused_before_vam() -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", SET_MODE, {"mode": "freeze", "on": True})
    assert err.value.category == "bad_request"
    assert t.sent_frames == []


@pytest.mark.parametrize("old", sorted({old for old, _a in CALLS.values()}))
async def test_a_members_own_name_is_refused(old: str) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, {})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


async def test_every_mode_needs_the_lease_freeze_included() -> None:
    hub, _t = _hub()
    needs = hub.router._needs_lease
    for mode in CALLS:
        old, args = CALLS[mode]
        assert needs(old, args) is True, mode
        assert needs("vam_invoke", {"name": SET_MODE, "arguments": {"mode": mode}}) is True, mode


async def test_a_member_through_vam_invoke_neither_takes_nor_queues_for_the_lease(
    tmp_path: Any,
) -> None:
    # Review of step 4 (M-2): the lease was classified before the name was refused, so a caller
    # took a free lease, or queued behind a held one, and then got not_found.
    from tests.test_lease_gate import Rig
    from vam_mcp.lease import read_doc

    rig = Rig(tmp_path)
    try:
        rig.other_holds()
        with pytest.raises(HubToolError) as err:
            await rig.call("vam_invoke", {"name": C + "game_mode", "arguments": {"mode": "play"}})
        assert err.value.category == "not_found"
        assert read_doc(rig.path)["queue"] == []
        assert rig.calls == []
    finally:
        await rig.queue.aclose()


def test_every_mode_of_every_merged_tool_has_a_wire_probe() -> None:
    # Review of step 4 (inherited gap): a mode with no probe has no recorded frame to compare.
    import importlib

    # Loaded dynamically, as the other tests load it: the script is not type-checked as a module.
    wire: Any = importlib.import_module("scripts.wire_fixtures")

    defs = {d.name: d for d in hub_tool_definitions()}
    for name, merge in MERGES.items():
        probed = {str(args.get("mode")) for _label, args in wire._probes_of(defs[name])}
        assert probed == set(merge.modes), name
