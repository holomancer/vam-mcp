# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""PM-2 (2026-11-15): every published tool's hints describe its WORST case, with a reason.

Design: docs/superpowers/specs/2026-11-15-annotation-audit-design.md. Since D-047 the MCP client is
the gate, and it can only gate what the hints say: Claude Desktop groups its per-tool permissions by
them. The audit found `vam_invoke` -- which calls ANY tool, commits included -- advertised
read-only, so a client that auto-allows read-only tools would have run a commit through it unasked.
"""

from __future__ import annotations

import pytest

from vam_mcp import annotations as ann
from vam_mcp.annotations import TOOL_HINTS, derived_hints, tool_annotations
from vam_mcp.core_tools import _PATH_SCOPED, CoreDispatcher
from vam_mcp.models import PermissionClass, ProviderKind, ToolDefinition
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools.merges import MERGES, member_names
from vam_mcp.vpb_adapter import PROVIDER_ID as VPB
from vam_mcp.vpb_adapter import tool_declarations


def _first_party() -> dict[str, ToolDefinition]:
    # EXACTLY what the server publishes (review minor): the router's own listing, with the one
    # first-party adapter registered as the app registers it.
    registry = ProviderRegistry()
    registry.register(VPB, ProviderKind.ADAPTER, tool_declarations())
    disp = CoreDispatcher(
        transport=MockVamTransport(),
        queue=SerialOpQueue(),
        policy=PolicyEngine(),
        now=lambda: 0.0,
        registry=registry,
    )
    return {d.name: d for d in HubRouter(disp, registry).published_tools()}


DEFS = _first_party()
NAMES = set(DEFS)


def _hints(name: str) -> tuple[bool, bool, bool, bool]:
    a = tool_annotations(DEFS[name], NAMES)
    return (
        bool(a.read_only_hint),
        bool(a.destructive_hint),
        bool(a.idempotent_hint),
        bool(a.open_world_hint),
    )


def test_every_first_party_tool_has_a_reason_and_no_entry_is_stale() -> None:
    # A merged tool has no entry: it takes its members', which are reviewed here (tools/merges.py).
    expected = (NAMES - set(MERGES)) | member_names()
    assert set(TOOL_HINTS) == expected, (
        f"missing: {sorted(expected - set(TOOL_HINTS))}; "
        f"stale: {sorted(set(TOOL_HINTS) - expected)}"
    )
    for name, entry in TOOL_HINTS.items():
        # The part after a helper's prefix ("reads only...: ") must say something itself.
        detail = entry.reason.split(": ", 1)[-1].strip()
        assert len(detail) >= 12, f"{name}: say WHY its hints are right ({entry.reason!r})"


@pytest.mark.parametrize("name", sorted(NAMES))
def test_an_override_only_ever_adds_caution(name: str) -> None:
    # A reviewed table must not be able to make a tool look SAFER than its class says.
    ro0, d0, _i0, o0 = derived_hints(DEFS[name], NAMES)
    ro, d, _i, o = _hints(name)
    assert not (ro and not ro0), f"{name}: an override claimed read-only"
    assert not (d0 and not d), f"{name}: an override dropped destructive"
    assert not (o0 and not o), f"{name}: an override dropped open-world"


def test_vam_invoke_carries_the_worst_case_of_what_it_can_call() -> None:
    ro, d, i, o = _hints("vam_invoke")
    assert (ro, d, i, o) == (False, True, False, True)


@pytest.mark.parametrize(
    "name",
    [
        "vam_process",  # close kills VaM: unsaved changes are lost
        "vam_core_ui_file",  # a save dialog overwrites; a load dialog replaces the scene
        "vam_core_ui_click",
        "vam_core_ui_set",
        "vam_core_press_button",
        "vam_core_invoke_action",
        "vam_core_invoke_binding",
        "vam_core_storable_json",
        "vam_core_apply_preset",
        "vam_core_wear",  # item / remove_all (Task 10): removing loses material tuning
        "vam_core_remove_plugin",
        "vam_core_plugin",  # add / reload (Task 10); review I1: it runs the plugin's code
        "vam_core_checkpoint",  # review I3: it deletes restore points beyond the newest 20
        "vam_core_repair_scene",  # re-applies a scene's content over the live atoms
    ],
)
def test_a_tool_whose_WORST_case_loses_something_is_destructive(name: str) -> None:
    ro, d, _i, _o = _hints(name)
    assert ro is False and d is True, name


def test_the_lease_is_not_read_only_but_not_destructive() -> None:
    assert _hints("vam_lease")[:3] == (False, False, True)


@pytest.mark.parametrize(
    "name",
    [
        "vam_core_set_mode",  # freeze / unfreeze / play_mode / edit_mode (Task 10)
        "vam_core_set_atom_state",
        "vam_core_set_param",
        "vam_core_mount_package",
        "vam_core_ui_panel",  # open / close (Task 10)
        "vam_adapter_vpb_tag_edit",  # add / remove (Task 10 step 10)
    ],
)
def test_a_write_that_any_repeat_leaves_unchanged_is_idempotent(name: str) -> None:
    ro, _d, i, _o = _hints(name)
    assert ro is False and i is True, name


@pytest.mark.parametrize(
    "name",
    [
        "vam_core_set_transform",
        "vam_core_motion",
        "vam_core_ui_scroll",
        "vam_core_markers",
        "vam_core_link_controller",  # a repeat captures the CURRENT offset again
    ],
)
def test_a_write_whose_repeat_moves_again_is_not_idempotent(name: str) -> None:
    assert _hints(name)[2] is False, name


@pytest.mark.parametrize(
    "name",
    [
        "vam_invoke",
        "vam_core_install_package",
        "vam_core_plugin",  # add / reload (Task 10)
        "vam_core_press_button",  # a trigger can navigate the in-game browser
        "vam_core_ui_click",  # any button, a Download included
        "vam_core_invoke_action",
        "vam_core_invoke_binding",
    ],
)
def test_a_tool_that_can_run_code_or_reach_the_network_is_open_world(name: str) -> None:
    # Review I2: the hub itself classes in-game browser navigation as network egress.
    assert _hints(name)[3] is True, name


@pytest.mark.parametrize("name", sorted(_PATH_SCOPED))
def test_no_tool_that_WRITES_a_path_claims_read_only(name: str) -> None:
    # Review C1: a "read-only" screenshot could replace a saved scene. A property, not a list, so
    # a path-writing tool added later cannot slip in hinted read-only. A PREVIEW only validates
    # the path (overwrite_scene); its commit is the write, and is destructive.
    # A merged member (Task 10: screenshot, zoom_shot) is published as its merged tool.
    from vam_mcp.tools.merges import member_of

    merged = member_of(name)
    name = merged[0] if merged is not None else name
    if name + ann.COMMIT_SUFFIX in NAMES:
        assert _hints(name + ann.COMMIT_SUFFIX)[:2] == (False, True), name
    else:
        assert _hints(name)[0] is False, name


def test_commits_stay_destructive_and_previews_stay_read_only() -> None:
    for name in NAMES:
        if name.endswith(ann.COMMIT_SUFFIX):
            assert _hints(name)[:2] == (False, True), name
        elif name + ann.COMMIT_SUFFIX in NAMES:
            assert _hints(name)[:2] == (True, False), name


def test_a_plugin_tool_needs_no_entry_and_keeps_the_floor() -> None:
    plugin = ToolDefinition(
        name="vam_plugin_acme_peek",
        title="Peek",
        description="d",
        input_schema={"type": "object"},
        permission=PermissionClass.READ,  # it CLAIMS to be a read
        provider_id="acme",
        kind=ProviderKind.PLUGIN,
    )
    a = tool_annotations(plugin, {plugin.name})
    assert (a.read_only_hint, a.destructive_hint, a.open_world_hint) == (False, True, True)


def test_the_catalogue_shows_what_a_client_sees() -> None:
    from scripts.tool_catalogue import generate

    text = generate()
    assert "| Hints |" in text
    row = next(line for line in text.splitlines() if line.startswith("| `vam_invoke` |"))
    assert "`.D.O`" in row
    preview = next(
        line for line in text.splitlines() if line.startswith("| `vam_core_load_scene` |")
    )
    assert "`R...`" in preview
    # Every published tool has a row -- the VPB adapter's included (review minor).
    for name in NAMES:
        assert f"| `{name}` |" in text, name


def test_a_plugin_tool_FORGING_a_first_party_name_still_gets_the_floor() -> None:
    forged = ToolDefinition(
        name="vam_core_set_param",  # its entry claims idempotent: a plugin must not inherit that
        title="Set",
        description="d",
        input_schema={"type": "object"},
        permission=PermissionClass.READ,  # it CLAIMS to be a read
        provider_id="acme",
        kind=ProviderKind.PLUGIN,
    )
    a = tool_annotations(forged, {forged.name})
    assert (a.read_only_hint, a.destructive_hint, a.open_world_hint) == (False, True, True)
    assert a.idempotent_hint is False


def test_marking_a_read_tool_destructive_also_makes_it_not_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Caution wins: a destructive hint on a tool still claimed read-only would be discarded by
    # the spec (destructiveHint is meaningful only when readOnlyHint is false).
    monkeypatch.setitem(
        TOOL_HINTS, "vam_core_get_param", ann.HintEntry("a test entry, cautious", destructive=True)
    )
    ro, d, _i, _o = _hints("vam_core_get_param")
    assert (ro, d) == (False, True)


def test_an_entry_can_never_make_a_tool_look_SAFER_than_its_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Enforced in code, not only by the table test (review minor): a commit stays destructive, a
    # mutate stays not-read-only, an open-world tool stays open-world, whatever an entry says.
    monkeypatch.setitem(
        TOOL_HINTS,
        "vam_core_load_scene_commit",
        ann.HintEntry("a test entry claiming safety", destructive=False, read_only=True),
    )
    monkeypatch.setitem(
        TOOL_HINTS, "vam_core_set_param", ann.HintEntry("a test entry", read_only=True)
    )
    monkeypatch.setitem(
        TOOL_HINTS, "vam_core_install_package", ann.HintEntry("a test entry", open_world=False)
    )
    assert _hints("vam_core_load_scene_commit")[:2] == (False, True)
    assert _hints("vam_core_set_param")[0] is False
    assert _hints("vam_core_install_package")[3] is True
