# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P0-1 (01 I1, 02 C1, 04 I1): every tool carries MCP tool annotations.

Without them the spec's defaults apply -- readOnlyHint false, destructiveHint TRUE, openWorldHint
TRUE -- so every tool, `vam_core_get_param` included, reached clients as a destructive, open-world
action. Clients use these hints: e.g. to run reads in parallel or auto-approve them. The hub already
knows each tool's real permission class; this test pins that it says so, through the REAL server.
"""

from __future__ import annotations

import pytest

from vam_mcp.annotations import tool_annotations
from vam_mcp.models import PermissionClass
from vam_mcp.router import hub_tool_definitions


def _defs() -> dict[str, object]:
    return {d.name: d for d in hub_tool_definitions()}


def _ann(name: str):  # type: ignore[no-untyped-def]
    defs = _defs()
    return tool_annotations(defs[name], set(defs))  # type: ignore[arg-type]


def test_a_read_is_read_only_idempotent_and_closed_world() -> None:
    a = _ann("vam_core_get_param")
    assert a.read_only_hint is True
    assert a.destructive_hint is False
    assert a.idempotent_hint is True
    assert a.open_world_hint is False


def test_an_ordinary_write_is_not_read_only_and_not_destructive() -> None:
    a = _ann("vam_core_set_param")
    assert a.read_only_hint is False
    assert a.destructive_hint is False
    assert a.open_world_hint is False


def test_an_irreversible_COMMIT_is_destructive() -> None:
    for name in (
        "vam_core_remove_atom_commit",
        "vam_core_load_scene_commit",
        "vam_core_overwrite_scene_commit",
    ):
        a = _ann(name)
        assert a.read_only_hint is False, name
        assert a.destructive_hint is True, name


def test_a_PREVIEW_changes_nothing_so_it_is_read_only() -> None:
    # The first half of a two-call commit only mints a token (audit 01 M4: it was classed
    # destructive though it changes nothing).
    for name in ("vam_core_remove_atom", "vam_core_load_scene", "vam_core_restore"):
        a = _ann(name)
        assert a.read_only_hint is True, name
        assert a.destructive_hint is False, name


@pytest.mark.parametrize(
    "name",
    [
        "vam_core_ui_panel",  # open / close (Task 10)
        "vam_core_save",  # scene / look (Task 10)
        # vam_core_checkpoint left this list in PM-2: it prunes restore points past the newest 20,
        # so it is destructive (tests/test_annotation_audit.py).
    ],
)
def test_a_state_changing_read_class_tool_is_not_claimed_read_only(name: str) -> None:
    # P0-5: they change the screen or write files, so readOnlyHint would be a false promise.
    a = _ann(name)
    assert a.read_only_hint is False, name
    assert a.destructive_hint is False, name


def test_only_the_hub_install_reaches_outside_the_machine() -> None:
    # D-045: ONE call that downloads -- open-world, and (additive, reversible) not destructive.
    install = _ann("vam_core_install_package")
    assert install.open_world_hint is True
    assert install.destructive_hint is False
    assert install.read_only_hint is False
    assert _ann("vam_core_load_scene_commit").open_world_hint is False


@pytest.mark.parametrize("name", sorted(_defs()))
def test_every_published_tool_has_all_four_hints(name: str) -> None:
    a = _ann(name)
    for hint in ("read_only_hint", "destructive_hint", "idempotent_hint", "open_world_hint"):
        assert getattr(a, hint) is not None, f"{name}: {hint} unset"


def test_a_third_party_plugin_tool_is_never_claimed_safe() -> None:
    # Plugins are floored to destructive (D-009); its manifest cannot buy a read-only hint.
    from vam_mcp.models import ProviderKind, ToolDefinition

    plugin = ToolDefinition(
        name="vam_plugin_acme_peek",
        title="Peek",
        description="d",
        input_schema={"type": "object"},
        permission=PermissionClass.DESTRUCTIVE,
        provider_id="acme",
        kind=ProviderKind.PLUGIN,
    )
    a = tool_annotations(plugin, {"vam_plugin_acme_peek"})
    assert a.read_only_hint is False
    assert a.destructive_hint is True
    assert a.open_world_hint is True  # third-party code: the hub cannot vouch for what it reaches


def test_a_plugin_tool_with_a_commit_SIBLING_is_not_read_as_a_safe_preview() -> None:
    # P3-4 sweep survivor: a first-party `x` beside `x_commit` is a two-call PREVIEW and so
    # read-only. A plugin names its own tools, so `load` + `load_commit` must not buy `load` a
    # read-only hint -- the destructive floor still applies.
    from vam_mcp.annotations import COMMIT_SUFFIX
    from vam_mcp.models import ProviderKind, ToolDefinition

    plugin = ToolDefinition(
        name="vam_plugin_acme_load",
        title="Load",
        description="d",
        input_schema={"type": "object"},
        permission=PermissionClass.DESTRUCTIVE,
        provider_id="acme",
        kind=ProviderKind.PLUGIN,
    )
    a = tool_annotations(plugin, {plugin.name, plugin.name + COMMIT_SUFFIX})
    assert (a.read_only_hint, a.destructive_hint, a.open_world_hint) == (False, True, True)


@pytest.mark.asyncio
async def test_annotations_reach_the_client_through_the_real_server() -> None:
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.models import ProviderKind
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.server import build_gated_server
    from vam_mcp.testing import MockVamTransport
    from vam_mcp.testing.mcp_connect import connect
    from vam_mcp.trust import TrustStore

    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    dispatcher = CoreDispatcher(
        transport=MockVamTransport(),
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
    )
    server = build_gated_server(HubRouter(dispatcher, registry), principal="p", client_id="c")
    try:
        async with connect(server) as client:
            listed = await client.list_tools()
    finally:
        await queue.aclose()

    by_name = {t.name: t for t in listed.tools}
    get = by_name["vam_core_get_param"].annotations
    assert get is not None and get.read_only_hint is True and get.destructive_hint is False
    rm = by_name["vam_core_remove_atom_commit"].annotations
    assert rm is not None and rm.destructive_hint is True
    assert all(t.annotations is not None for t in listed.tools)
