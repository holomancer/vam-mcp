"""vam_core_ui_panel (pre-launch spec 6b, Task 10 step 5): open or close a panel.

One merged tool over ui_activate (open) and ui_close (close). ui_scroll stays separate: it is not
idempotent (tests/test_tool_merges.py). Every mode must send the bridge exactly the frame its old
tool sent; both change what is ON SCREEN, so both take the lease (state-changing reads), directly
and through vam_invoke, and a batch refuses them.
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
PANEL = C + "ui_panel"

#: mode -> (old tool, a valid call's arguments, minus mode)
CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "open": (C + "ui_activate", {"scope": "atom", "atom": "Person", "storable": "plugin#0_P"}),
    "close": (C + "ui_close", {"scope": "atom", "atom": "Person", "storable": "plugin#0_P"}),
}


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"opened": "true", "closed": "true"})

    t.on_call("ui", ok)
    return build_hub(t, env={}), t


def test_ui_panel_is_published_with_open_and_close_and_its_members_are_not() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    assert PANEL in defs
    assert not {old for old, _a in CALLS.values()} & set(defs)
    schema = defs[PANEL].input_schema
    assert schema["properties"]["mode"]["enum"] == list(CALLS)
    assert schema["required"] == ["mode", "scope"]
    assert schema["properties"]["tab"]["description"].startswith("(mode open)")
    assert C + "ui_scroll" in defs  # not idempotent: stays its own tool


def test_the_merge_is_declared() -> None:
    assert dict(MERGES[PANEL].modes) == {m: old for m, (old, _a) in CALLS.items()}


@pytest.mark.parametrize("mode", list(CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, args = CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", PANEL, {"mode": mode, **args})
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert t.sent_frames[-1] == t2.sent_frames[-1]
    assert t.sent_frames[-1][0] == "ui"


async def test_tab_is_an_open_only_argument() -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned(
            "p", "c", PANEL, {"mode": "close", "scope": "menu", "tab": "TabUserPrefs"}
        )
    assert err.value.category == "bad_request" and "'close'" in str(err.value)
    assert t.sent_frames == []


@pytest.mark.parametrize("old", sorted({old for old, _a in CALLS.values()}))
async def test_a_members_own_name_is_refused(old: str) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, {"scope": "session"})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


async def test_both_modes_take_the_lease_directly_and_through_vam_invoke() -> None:
    # They only move what is ON SCREEN, but that is VaM's state another session is looking at.
    hub, _t = _hub()
    needs = hub.router._needs_lease
    for mode, (old, args) in CALLS.items():
        assert needs(old, args) is True, mode
        assert needs("vam_invoke", {"name": PANEL, "arguments": {"mode": mode, **args}}) is True


async def test_a_batch_refuses_ui_panel_naming_the_merged_tool() -> None:
    hub, _t = _hub()
    ops = [{"tool": PANEL, "arguments": {"mode": "open", "scope": "session"}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert PANEL in str(err.value) and C + "ui_activate" not in str(err.value)


def test_the_description_says_close_shuts_plugin_panels_only() -> None:
    # Review of step 5 (I-1): close is VaM's CloseUI on PLUGIN panels; an atom's built-in panel
    # (Clothing...) stays up and the reply is still ok with closed: []. Promising "close undoes
    # open" sends an agent away believing a panel is gone.
    text = {d.name: d for d in hub_tool_definitions()}[PANEL].description
    assert "plugin panels only" in text.lower()
    assert "built-in" in text and "closedOthers" in text and "refused" in text


async def test_a_batch_refusal_names_the_mode_without_nested_quotes() -> None:
    # Review of step 5 (M-7): "'vam_core_ui_panel (mode 'close')'".
    hub, _t = _hub()
    ops = [{"tool": PANEL, "arguments": {"mode": "close", "scope": "session"}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert f"'{PANEL} (mode" not in str(err.value)
    assert f"{PANEL} (mode 'close')" in str(err.value)
