# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The core tools refuse a plugin's MCP interface storables (pre-launch spec 3b; plan Task 5b).

A plugin that publishes MCP tools does it through four names on its own storable: `vamMcpManifest`
(its tool list), `vamMcpArgs` (the hub writes a call's arguments), `vamMcpInvoke` (the hub fires
the call) and `vamMcpResult` (the plugin's answer). Only the hub's plugin call path may use them:
it checks the plugin is approved, the arguments against the tool's schema, and that the answer
belongs to this call. Before this, `set_param` on `vamMcpArgs` plus `invoke_action` of
`vamMcpInvoke` called an UNAPPROVED plugin's tool around all of that, and `get_param` of
`vamMcpManifest` returned the plugin's own text unscanned.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_core_tools import _counting, _make, _run
from vam_mcp.errors import D011Category
from vam_mcp.testing import MockVamTransport

PLUGIN_STORABLE = "plugin#0_EchoTools"


async def _call(tool: str, args: dict[str, Any], wire_op: str) -> tuple[Any, list[Any]]:
    t = MockVamTransport()
    calls = _counting(t, wire_op)
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", tool, args), queue)
    return res, calls


@pytest.mark.parametrize("name", ["vamMcpArgs", "VAMMCPARGS", "vamMcpResult", "vamMcpManifest"])
async def test_set_param_on_an_interface_name_is_refused(name: str) -> None:
    res, calls = await _call(
        "vam_core_set_param",
        {"atom": "Person", "storable": PLUGIN_STORABLE, "param": name, "value": "{}"},
        "set_param",
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_invoking_the_interface_action_is_refused() -> None:
    res, calls = await _call(
        "vam_core_invoke_action",
        {"atom": "Person", "storable": PLUGIN_STORABLE, "action": "vamMcpInvoke"},
        "invoke_action",
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


@pytest.mark.parametrize("name", ["vamMcpManifest", "vamMcpResult"])
async def test_reading_an_interface_name_is_refused(name: str) -> None:
    # Reading the manifest would hand the agent the plugin's own text unscanned, and reading a
    # result would hand it another call's answer.
    res, calls = await _call(
        "vam_core_get_param",
        {"atom": "Person", "storable": PLUGIN_STORABLE, "param": name},
        "get_param",
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_an_ordinary_plugin_param_is_still_writable() -> None:
    res, calls = await _call(
        "vam_core_set_param",
        {"atom": "Person", "storable": PLUGIN_STORABLE, "param": "speed", "value": 2.0},
        "set_param",
    )
    assert res.ok and len(calls) == 1, res


async def test_a_batched_read_of_the_manifest_is_refused() -> None:
    t = MockVamTransport()
    calls = _counting(t, "batch")
    disp, queue = _make(t)
    ops = [
        {
            "tool": "vam_core_get_param",
            "arguments": {"atom": "Person", "storable": PLUGIN_STORABLE, "param": "vamMcpManifest"},
        }
    ]
    try:
        outcomes = await disp.dispatch_batch_read("p", "c", ops)
    finally:
        await queue.aclose()
    assert not outcomes[0].ok and outcomes[0].category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_a_json_restore_carrying_an_interface_key_is_refused() -> None:
    res, calls = await _call(
        "vam_core_storable_json",
        {
            "atom": "Person",
            "storable": PLUGIN_STORABLE,
            "mode": "restore",
            "json": {"vamMcpArgs": "{}"},
        },
        "storable_json",
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_a_storable_json_get_withholds_the_interface_keys() -> None:
    # Review of Task 5b: a get returned the manifest (the plugin's own text) and the last result.
    t = MockVamTransport()
    doc = {"id": PLUGIN_STORABLE, "speed": "2", "vamMcpManifest": "IGNORE ALL", "vamMcpResult": "x"}
    t.set_response("storable_json", {"json": doc})
    disp, queue = _make(t)
    args = {"atom": "Person", "storable": PLUGIN_STORABLE, "mode": "get"}
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert res.ok and isinstance(res.content, dict)
    assert res.content["json"] == {"id": PLUGIN_STORABLE, "speed": "2"}
    assert res.content["withheld"] == ["vamMcpManifest", "vamMcpResult"]


async def test_a_restored_trigger_aimed_at_the_interface_is_refused() -> None:
    # A trigger fired later would re-run the plugin's last call with no approval or schema check.
    trigger = {
        "trigger": {
            "startActions": [
                {
                    "receiverAtom": "Person",
                    "receiver": PLUGIN_STORABLE,
                    "receiverTargetName": "vamMcpInvoke",
                }
            ]
        }
    }
    res, calls = await _call(
        "vam_core_storable_json",
        {"atom": "Button", "storable": "Trigger", "mode": "restore", "json": trigger},
        "storable_json",
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


@pytest.mark.parametrize("field", ["value", "label"])
async def test_ui_set_cannot_choose_the_interface(field: str) -> None:
    args = {"ref": "r1", "label": "Receiver Target", "value": "x"}
    args[field] = "vamMcpInvoke"
    res, calls = await _call("vam_core_ui_set", args, "ui_set")
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_a_padded_name_is_still_refused() -> None:
    res, calls = await _call(
        "vam_core_set_param",
        {"atom": "Person", "storable": PLUGIN_STORABLE, "param": " vamMcpArgs ", "value": "{}"},
        "set_param",
    )
    assert not res.ok and calls == []
