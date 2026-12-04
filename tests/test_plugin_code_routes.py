# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Plugin presets and plugin stacks load, and the reply says which plugins changed.

History: the final security review (I1) refused two named routes to plugin code -- a
`storable_json` restore of a PluginManager's `plugins`, and an `apply_preset` load of a plugin or
session preset -- pointing at `vam_core_plugin`. The refusal audit (owner, 2026-11-18) found that
this blocked the user's own request with no route left: `vam_core_plugin add` loads a script with
DEFAULT settings, so a plugin preset could not be loaded with its settings at all, while a general
preset carrying the same plugins, or a scene load, ran them anyway. Both tools are destructive-
hinted, so the user's client asks before each (D-052). The refusal is gone; what stays is telling
the user exactly which plugins the call added or removed (INFORM).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.test_core_tools import NOW, _counting, _make
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

PLUGIN_URL = "Creator.Pack.1:/Custom/Scripts/Creator/Thing.cs"
OTHER_URL = "Other.Pack.2:/Custom/Scripts/Other/Old.dll"


class Plugins:
    """list_plugins as the bridge answers it, with a list that a load may change."""

    def __init__(
        self,
        before: list[str],
        after: list[str],
        fail: str = "",
        fail_before: bool = False,
        result: VamResponse | None = None,
    ) -> None:
        self.before, self.after, self.fail = before, after, fail
        self.fail_before = fail_before
        self.result = result
        self.loaded = False
        self.reads: list[dict[str, Any]] = []

    async def list_plugins(self, args: dict[str, Any]) -> VamResponse:
        self.reads.append(dict(args))
        if self.fail or (self.fail_before and not self.loaded):
            return VamResponse(ok=False, error=self.fail or "not ready", category="indeterminate")
        urls = self.after if self.loaded else self.before
        rows = [{"uid": f"plugin#{i}", "url": u} for i, u in enumerate(urls)]
        return VamResponse(ok=True, content={"plugins": rows})

    async def load(self, _args: dict[str, Any]) -> VamResponse:
        self.loaded = True
        return self.result or VamResponse(ok=True, content={"applied": True})


def _rig(tmp_path: Path, plugins: Plugins, op: str) -> tuple[CoreDispatcher, SerialOpQueue]:
    (tmp_path / "Saves").mkdir(exist_ok=True)
    t = MockVamTransport()
    t.on_call("list_plugins", plugins.list_plugins)
    t.on_call(op, plugins.load)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=tmp_path),
    )
    return disp, queue


@pytest.mark.parametrize(
    "args",
    [
        {"atom": "Person", "kind": "plugin"},
        {"atom": "Person", "storable": "PluginPresets"},
        {"scope": "session"},
        {"atom": "Person", "kind": "general"},
        {"atom": "Person", "kind": "full"},
    ],
    ids=["plugin-kind", "plugin-storable", "session", "general", "full"],
)
async def test_a_plugin_carrying_preset_loads_and_reports_what_changed(
    tmp_path: Path, args: dict[str, str]
) -> None:
    plugins = Plugins(before=[OTHER_URL], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_apply_preset", {**args, "path": "Custom/Atom/Person/P.vap"}
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert plugins.loaded
    # A replace (live 2026-11-18: BodyNet -> AltFuta) reports both sides.
    assert res.content["plugins"] == {"added": [PLUGIN_URL], "removed": [OTHER_URL]}
    expected = {"scope": "session"} if "scope" in args else {"scope": "atom", "atom": "Person"}
    assert plugins.reads == [expected, expected]


@pytest.mark.parametrize(
    "where",
    [{"atom": "Person"}, {"scope": "scene"}, {"scope": "session"}],
    ids=["atom", "scene", "session"],
)
async def test_a_PluginManager_restore_copies_a_plugin_stack_and_reports_it(
    tmp_path: Path, where: dict[str, str]
) -> None:
    plugins = Plugins(before=[], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "storable_json")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_storable_json",
            {
                **where,
                "storable": "PluginManager",
                "mode": "restore",
                "json": {"plugins": {"plugin#0": PLUGIN_URL}},
            },
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert plugins.loaded
    assert res.content["plugins"] == {"added": [PLUGIN_URL], "removed": []}
    # The plugins read are the ones the restore changes: the session's, the scene's or the atom's.
    read = {"scope": where["scope"]} if "scope" in where else {"scope": "atom", "atom": "Person"}
    assert plugins.reads == [read, read]


async def test_nothing_is_reported_when_the_plugins_did_not_change(tmp_path: Path) -> None:
    plugins = Plugins(before=[PLUGIN_URL], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_apply_preset",
            {"atom": "Person", "kind": "general", "path": "P.vap"},
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert "plugins" not in res.content


async def test_a_failed_plugin_read_never_fails_the_load(tmp_path: Path) -> None:
    plugins = Plugins(before=[], after=[], fail="SuperController not ready")
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_apply_preset", {"atom": "Person", "kind": "plugin", "path": "P.vap"}
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert plugins.loaded
    assert "plugins" not in res.content
    assert "SuperController not ready" in res.content["pluginsUnread"]


@pytest.mark.parametrize(
    "args",
    [
        {"atom": "Person", "path": "Custom/Atom/Person/Appearance/Mia.vap"},
        {"atom": "Person", "kind": "pose", "path": "Custom/Atom/Person/Pose/P.vap"},
        {"scope": "session"},
        {"atom": "Person", "kind": "plugin"},
    ],
    ids=["appearance", "pose", "session-discovery", "plugin-discovery"],
)
async def test_a_call_that_cannot_change_plugins_reads_none(
    tmp_path: Path, args: dict[str, str]
) -> None:
    plugins = Plugins(before=[], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch("p", "c", "vam_core_apply_preset", args)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert plugins.reads == []


async def test_an_ordinary_storable_restore_reads_no_plugins(tmp_path: Path) -> None:
    plugins = Plugins(before=[], after=[])
    disp, queue = _rig(tmp_path, plugins, "storable_json")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_storable_json",
            {
                "atom": "Person",
                "storable": "plugin#0_Thing",
                "mode": "restore",
                "json": {"x": "1"},
            },
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert plugins.reads == []


async def test_a_batch_of_PluginManager_restores_is_sent() -> None:
    t = MockVamTransport()
    calls = _counting(t, "batch")
    disp, queue = _make(t)
    restore = {
        "atom": "Person",
        "storable": "PluginManager",
        "mode": "restore",
        "json": {"plugins": {"plugin#0": PLUGIN_URL}},
    }
    try:
        await disp.dispatch_batch(
            "p", "c", "vam_core_storable_json", [restore, {**restore, "atom": "Other"}]
        )
    finally:
        await queue.aclose()
    assert len(calls) == 1


@pytest.mark.parametrize("storable", ["PluginPresets", "Preset"])
async def test_a_preset_load_through_invoke_action_reports_plugin_changes_too(
    tmp_path: Path, storable: str
) -> None:
    # Live 2026-11-18: invoke_action LoadPresetWithPath on PluginPresets loads a plugin preset (a
    # third route); it must say what changed like apply_preset does.
    plugins = Plugins(before=[OTHER_URL], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "invoke_action")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_invoke_action",
            {
                "atom": "Person",
                "storable": storable,
                "action": "LoadPresetWithPath",
                "value": "Custom/Atom/Person/Plugins/Preset_P.vap",
            },
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert res.content["plugins"] == {"added": [PLUGIN_URL], "removed": [OTHER_URL]}


async def test_an_ordinary_action_reads_no_plugins(tmp_path: Path) -> None:
    plugins = Plugins(before=[], after=[])
    disp, queue = _rig(tmp_path, plugins, "invoke_action")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_invoke_action",
            {"atom": "Person", "storable": "geometry", "action": "SaveToStore1"},
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert plugins.reads == []


async def test_a_second_copy_of_a_plugin_is_reported(tmp_path: Path) -> None:
    # Review: a list diff by membership called [X] -> [X, X] "nothing changed".
    plugins = Plugins(before=[PLUGIN_URL], after=[PLUGIN_URL, PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_apply_preset", {"atom": "Person", "kind": "plugin", "path": "P.vap"}
        )
    finally:
        await queue.aclose()
    assert res.content["plugins"] == {"added": [PLUGIN_URL], "removed": []}


async def test_a_failed_BEFORE_read_is_said_even_when_the_after_read_works(tmp_path: Path) -> None:
    plugins = Plugins(before=[], after=[PLUGIN_URL], fail_before=True)
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_apply_preset", {"atom": "Person", "kind": "plugin", "path": "P.vap"}
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert "plugins" not in res.content
    assert "not ready" in res.content["pluginsUnread"]


async def test_a_load_that_timed_out_still_reports_what_changed(tmp_path: Path) -> None:
    # Review: an indeterminate load may have acted; the user still learns what it did.
    timed_out = VamResponse(ok=False, error="timed out", category="indeterminate", content={})
    plugins = Plugins(before=[], after=[PLUGIN_URL], result=timed_out)
    disp, queue = _rig(tmp_path, plugins, "apply_preset")
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_apply_preset", {"atom": "Person", "kind": "plugin", "path": "P.vap"}
        )
    finally:
        await queue.aclose()
    assert not res.ok
    assert res.content["plugins"] == {"added": [PLUGIN_URL], "removed": []}


async def test_the_no_argument_LoadPreset_route_reports_too(tmp_path: Path) -> None:
    # Review: PresetManagerControl's LoadPreset loads whatever presetName names, no value.
    plugins = Plugins(before=[], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "invoke_action")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_invoke_action",
            {"atom": "Person", "storable": "PluginPresets", "action": "LoadPreset"},
        )
    finally:
        await queue.aclose()
    assert res.content["plugins"] == {"added": [PLUGIN_URL], "removed": []}


@pytest.mark.parametrize(
    "call",
    [
        (
            "vam_core_apply_preset",
            {"atom": "Person", "storable": "AppearancePresets", "path": "a.vap"},
        ),
        (
            "vam_core_invoke_action",
            {"atom": "Person", "storable": "AppearancePresets", "action": "LoadPreset"},
        ),
        (
            "vam_core_invoke_action",
            {"atom": "Person", "storable": "PluginPresets", "action": "SaveToStore1"},
        ),
        ("vam_core_apply_preset", {"kind": "plugin", "path": "P.vap"}),
    ],
    ids=["look-store", "look-action", "not-a-load", "no-atom"],
)
async def test_calls_that_cannot_change_plugins_cost_no_reads(
    tmp_path: Path, call: tuple[str, dict[str, str]]
) -> None:
    # Review: a look load paid two round trips for nothing; no atom read 'atom: None'.
    name, args = call
    plugins = Plugins(before=[], after=[PLUGIN_URL])
    disp, queue = _rig(tmp_path, plugins, "apply_preset" if "preset" in name else "invoke_action")
    try:
        await disp.dispatch("p", "c", name, args)
    finally:
        await queue.aclose()
    assert plugins.reads == []
