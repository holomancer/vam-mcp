# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-6 (b): the hub lets `scope: "menu"` through to the bridge for ui_activate (with a tab) and
ui_close -- the open/close pair for VaM's main menu itself."""

from __future__ import annotations

from typing import Any

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse


async def _dispatch(name: str, args: dict[str, Any]) -> tuple[Any, list[dict[str, object]]]:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(a: dict[str, object]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={})

    t.on_call("ui", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", name, args)
    finally:
        await queue.aclose()
    return res, seen


async def test_activate_menu_with_a_tab_reaches_the_bridge() -> None:
    res, seen = await _dispatch("vam_core_ui_activate", {"scope": "menu", "tab": "TabUserPrefs"})
    assert res.ok, res.error
    assert seen == [{"mode": "activate", "scope": "menu", "tab": "TabUserPrefs"}]


async def test_close_menu_reaches_the_bridge() -> None:
    res, seen = await _dispatch("vam_core_ui_close", {"scope": "menu"})
    assert res.ok, res.error
    assert seen and seen[0]["scope"] == "menu"


async def test_atom_scope_WITHOUT_a_storable_reaches_the_bridge_with_its_tab() -> None:
    # P1-6 (d): no storable = the atom's BUILT-IN panels; `tab` picks one ("Clothing").
    res, seen = await _dispatch(
        "vam_core_ui_activate", {"scope": "atom", "atom": "Person", "tab": "Clothing"}
    )
    assert res.ok, res.error
    assert seen[-1]["tab"] == "Clothing"
    assert "storable" not in seen[-1]


def test_the_schema_no_longer_says_atom_REQUIRES_a_storable() -> None:
    from vam_mcp.core_tools import core_tool_definitions

    d = next(t for t in core_tool_definitions() if t.name == "vam_core_ui_panel")
    props = d.input_schema["properties"]
    assert "built-in" in props["scope"]["description"]
    assert "atom" in props["tab"]["description"]
    assert "REQUIRED for scope=atom" not in props["storable"]["description"]
