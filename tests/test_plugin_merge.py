"""vam_core_plugin (pre-launch spec 6b, Task 10 step 6): add or reload a plugin.

One merged tool over add_plugin (mode add) and reload_plugin (mode reload): both run a plugin's
code and share their hints. remove_plugin stays separate (it runs no code, so it is not
open-world). Every mode must send the bridge exactly the frame its old tool sent, take the lease,
be refused by a batch, and re-sweep the loaded plugins after it succeeds (Phase 5 E-1), exactly as
the old tools did.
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
PLUGIN = C + "plugin"
URL = "Probe.Pack.1:/Custom/Scripts/Probe/Second.cslist"

#: mode -> (old tool, its wire op, a valid call's arguments, minus mode)
CALLS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "add": (C + "add_plugin", "add_plugin", {"scope": "atom", "atom": "Person", "url": URL}),
    "reload": (
        C + "reload_plugin",
        "reload_plugin",
        {"scope": "atom", "atom": "Person", "uid": "plugin#0", "timeout": 2},
    ),
}


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"added": "true", "reloaded": "true"})

    for _old, op, _a in CALLS.values():
        t.on_call(op, ok)
    return build_hub(t, env={}), t


def _frames(t: MockVamTransport, op: str) -> list[Any]:
    return [f for f in t.sent_frames if f[0] == op]


def test_plugin_is_published_with_add_and_reload_and_its_members_are_not() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    assert PLUGIN in defs
    assert not {old for old, _op, _a in CALLS.values()} & set(defs)
    schema = defs[PLUGIN].input_schema
    assert schema["properties"]["mode"]["enum"] == list(CALLS)
    assert schema["required"] == ["mode", "scope"]
    assert schema["properties"]["url"]["description"].startswith("(mode add)")
    assert schema["properties"]["uid"]["description"].startswith("(mode reload)")
    assert C + "remove_plugin" in defs  # runs no code, so not open-world: stays its own tool


def test_the_merge_is_declared() -> None:
    assert dict(MERGES[PLUGIN].modes) == {m: old for m, (old, _op, _a) in CALLS.items()}


@pytest.mark.parametrize("mode", list(CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, op, args = CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", PLUGIN, {"mode": mode, **args})
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert _frames(t, op) and _frames(t, op) == _frames(t2, op)


@pytest.mark.parametrize(
    ("mode", "extra"), [("reload", {"url": URL}), ("add", {"uid": "plugin#0"})]
)
async def test_an_argument_of_the_other_mode_is_refused_before_vam(
    mode: str, extra: dict[str, Any]
) -> None:
    _old, _op, args = CALLS[mode]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", PLUGIN, {"mode": mode, **args, **extra})
    assert err.value.category == "bad_request" and f"'{mode}'" in str(err.value)
    assert t.sent_frames == []


@pytest.mark.parametrize("old", sorted({old for old, _op, _a in CALLS.values()}))
async def test_a_members_own_name_is_refused(old: str) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, {"scope": "session", "uid": "plugin#0"})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


async def test_both_modes_take_the_lease_directly_and_through_vam_invoke() -> None:
    hub, _t = _hub()
    needs = hub.router._needs_lease
    for mode, (old, _op, args) in CALLS.items():
        assert needs(old, args) is True, mode
        assert needs(PLUGIN, {"mode": mode, **args}) is True, mode
        assert needs("vam_invoke", {"name": PLUGIN, "arguments": {"mode": mode, **args}}) is True


async def test_a_batch_refuses_plugin_naming_the_merged_tool() -> None:
    hub, _t = _hub()
    ops = [{"tool": PLUGIN, "arguments": {"mode": "reload", "scope": "session", "uid": "p"}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert PLUGIN in str(err.value) and C + "reload_plugin" not in str(err.value)


@pytest.mark.parametrize("mode", list(CALLS))
async def test_a_merged_call_re_sweeps_the_plugins_after_it_succeeds(mode: str) -> None:
    # Phase 5 E-1: the loaded plugins may differ after an add or reload, so discovery re-sweeps.
    # The router keys that on the MEMBER's name; the merged call must still reach it.
    _old, _op, args = CALLS[mode]
    hub, _t = _hub()
    swept: list[int] = []

    async def sweep() -> None:
        swept.append(1)

    hub.router.after_plugins_changed = sweep
    await hub.router.route_scanned("p", "c", PLUGIN, {"mode": mode, **args})
    assert swept == [1]


def test_the_description_keeps_what_each_old_tool_promised() -> None:
    text = {d.name: d for d in hub_tool_definitions()}[PLUGIN].description
    # add: success means compiled and running; checkpoint first; session scope outlives scenes.
    assert "running, not merely listed" in text
    assert "vam_core_checkpoint" in text and "Session scope" in text
    # reload: the green Reload button, waits for NEW controllers, a compile error -> reloaded:false.
    assert "Reload button" in text and "reloaded:false" in text


@pytest.mark.parametrize("mode", list(CALLS))
async def test_a_timeout_out_of_range_is_refused_alike_in_both_modes(mode: str) -> None:
    # Review of step 6 (M-1): add refused timeout 100, reload forwarded it and the bridge silently
    # clamped it to 30 -- one argument, two behaviours. Both now refuse, and the published schema
    # is one plain bounded number (no anyOf).
    _old, _op, args = CALLS[mode]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", PLUGIN, {"mode": mode, **args, "timeout": 100})
    assert "maximum of 30" in str(err.value) and t.sent_frames == []
    timeout = {d.name: d for d in hub_tool_definitions()}[PLUGIN].input_schema["properties"][
        "timeout"
    ]
    assert "anyOf" not in timeout and (timeout["minimum"], timeout["maximum"]) == (0.5, 30)


def test_the_first_sentence_says_what_the_tool_does() -> None:
    # Review of step 6 (M-4): the first sentence is TOOLS.md's Purpose column -- "Run a plugin's
    # code." named neither adding nor reloading.
    text = {d.name: d for d in hub_tool_definitions()}[PLUGIN].description
    first = text.split(". ", 1)[0].lower()
    assert "add" in first and "reload" in first
    assert "change scene state" in text and "no script controller" in text


async def test_a_bridge_refusal_names_the_merged_tool_and_mode_not_the_wire_op() -> None:
    # D-073: the bridge names no op; the hub puts the merged tool and the mode in front.
    t = MockVamTransport()

    async def refuse(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=False,
            content=None,
            error="no plugin 'plugin#9' on 'Person'. Nothing reloaded.",
            category="not_found",
        )

    t.on_call("reload_plugin", refuse)
    hub = build_hub(t, env={})
    _old, _op, args = CALLS["reload"]
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", PLUGIN, {"mode": "reload", **args})
    text = str(err.value)
    assert "vam_core_plugin (mode 'reload'): no plugin 'plugin#9'" in text
    assert "reload_plugin:" not in text
