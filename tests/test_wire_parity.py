# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P0-6 (02 Architecture): every wire op the hub sends exists in the plugin's
dispatch, and every op the plugin dispatches is one the hub sends -- or is DECLARED internal here,
with the reason.

Both directions are derived, never restated (keep drift guards symmetric):
- the PLUGIN side is read from the bridge's op registry in `bepinex/OpRegistry.cs` and the VPB
  adapter's own guard in `bepinex/VpbTagOps.cs`;
- the HUB side is read from the tool table (`wire_tool`) plus an AST scan of `src/vam_mcp` for every
  literal op name passed to `transport.call(...)` or assigned to `wire_tool`.

A hub op the plugin lacks is a tool that can only ever answer "unknown tool" in a live VaM (the
unit tier's mock answers anything). A plugin op the hub never sends is untested surface: the 02
review found three (`camera_fx`, removed in P0-15, and the two fixtures declared below).
"""

from __future__ import annotations

from scripts.wire_ops import (  # noqa: F401
    ROOT,
    SRC,
    VPB_OPS,
    batchable_ops,
    hub_ops,
    plugin_ops,
)

#: Plugin ops the hub deliberately never sends. Each needs a reason a reviewer can check.
DECLARED_INTERNAL: dict[str, str] = {
    "engagement": (
        "P1-14 (a): the implementation behind sample's metric 'engagement' (D-039 -- no dedicated "
        "tool). The bridge's SampleOp routes to it; the direct op is the unit tier's seam for the "
        "single reading, and it is off the batch allow-list"
    ),
    "package_status": (
        "read-only diagnostic (does VaM resolve this package?) used by the live install check "
        "scripts/p2_07_install_live.py; candidate for get_state (P1-10)"
    ),
    "unregister_package": (
        "P3-25 test fixture for the dropped-package path; refused unless armed in the plugin's "
        "config (see ContentOps.cs)"
    ),
}


def test_the_readers_see_a_plausible_surface() -> None:
    # Validate the instruments before trusting a diff between them: a broken regex reading zero
    # cases would make both checks below pass vacuously.
    plugin, hub = plugin_ops(), hub_ops()
    assert {"ping", "get_param", "set_param", "batch", "manifests", "ui"} <= plugin
    assert {"ping", "get_param", "set_param", "batch", "plugin-call", "content-status"} <= hub
    assert any(op.startswith("vam_adapter_vpb_") for op in plugin)
    assert len(plugin) >= 50 and len(hub) >= 45


def test_every_op_the_hub_sends_exists_in_the_plugin() -> None:
    missing = hub_ops() - plugin_ops()
    assert not missing, f"the hub sends ops the plugin cannot dispatch: {sorted(missing)}"


def test_every_plugin_op_is_sent_by_the_hub_or_declared_internal() -> None:
    unused = plugin_ops() - hub_ops() - set(DECLARED_INTERNAL)
    assert not unused, (
        f"plugin ops nothing in the hub sends: {sorted(unused)}. Publish them, delete them, or "
        "declare them in DECLARED_INTERNAL with the reason"
    )


def test_a_declared_internal_op_still_exists_and_is_still_unsent() -> None:
    # The allow-list must not rot: an entry for a deleted op, or for one the hub now sends, is a
    # stale exemption that would hide the next real gap.
    plugin, hub = plugin_ops(), hub_ops()
    for op in DECLARED_INTERNAL:
        assert op in plugin, f"{op} is declared internal but the plugin no longer has it"
        assert op not in hub, f"{op} is declared internal but the hub now sends it"


def test_the_batchable_reader_ignores_names_that_stand_only_in_comments() -> None:
    # The old BatchableTools list explained in comments why `engagement` and `transform` were NOT
    # on it, and a reader that harvested every quoted name counted both (#199). The reader now
    # takes the op registry's batch flags (OpRegistry.cs), where a comment can never count;
    # OpRegistryTests pins the bridge side.
    ops = batchable_ops()
    assert "transform" not in ops and "engagement" not in ops and "batch" not in ops
    assert {"ping", "get_param", "set_param", "list_body_parts", "joint_limits"} <= set(ops)
    assert len(ops) == len(set(ops)) == 20  # + last_load (2026-11-20, a read)
