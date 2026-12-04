# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Found live 2026-11-20: `vam_core_repair_scene {timeout: 300}` came back serial_queue_timeout.

The schema allowed 300 s (and the bridge defaulted to 300), but the hub caps any op at
MAX_OP_SECONDS (180) -- and with NO timeout it waited only the SLOW tier (30 s) while the bridge
spent up to 300. So a repair that used its budget was abandoned while VaM was still working. The
repair budget is now the lane's own ceiling less the margin (160 s): schema maximum and default,
the bridge's default and cap (pinned to the C# constant), and the deadline the hub assumes when the
caller sends none.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher
from vam_mcp.errors import MAX_OP_SECONDS, OP_DEADLINE_MARGIN_SECONDS, REPAIR_BUDGET_MAX_S
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.tools.scene import _REPAIR_SCENE_SCHEMA

ROOT = Path(__file__).resolve().parents[1]


def test_the_repair_budget_fits_the_lane_ceiling() -> None:
    assert REPAIR_BUDGET_MAX_S == MAX_OP_SECONDS - OP_DEADLINE_MARGIN_SECONDS
    prop = _REPAIR_SCENE_SCHEMA["properties"]["timeout"]
    assert prop["maximum"] == REPAIR_BUDGET_MAX_S
    assert f"default {REPAIR_BUDGET_MAX_S:g}" in prop["description"]


def test_the_bridge_default_and_cap_are_the_same_budget() -> None:
    src = (ROOT / "bepinex" / "VamMcpBridge.cs").read_text(encoding="utf-8")
    m = re.search(r"const float RepairSceneTimeoutSec = (\d+)f;", src)
    assert m is not None
    assert float(m.group(1)) == REPAIR_BUDGET_MAX_S


async def _deadline(arguments: dict[str, object]) -> float | None:
    t = MockVamTransport()
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=ProviderRegistry(),
    )
    try:
        await disp.dispatch("p", "c", "vam_core_repair_scene", arguments)
    finally:
        await queue.aclose()
    return next(
        d
        for (tool, _), d in zip(t.sent_frames, t.sent_timeouts, strict=True)
        if tool == "repair_scene"
    )


async def test_with_no_timeout_the_hub_waits_out_the_bridges_default() -> None:
    d = await _deadline({})
    assert d is not None and d >= REPAIR_BUDGET_MAX_S + OP_DEADLINE_MARGIN_SECONDS


def test_the_spec_declares_its_default_budget() -> None:
    assert CORE_TOOLS["vam_core_repair_scene"].default_budget_s == REPAIR_BUDGET_MAX_S


async def test_a_short_timeout_keeps_a_short_deadline() -> None:
    # The default budget is for a caller who sent NONE: one who asked for 10 s still gets a hub
    # deadline sized to it, so a bridge that never answers is reported soon, not at 180 s.
    d = await _deadline({"timeout": 10})
    assert d is not None and d < REPAIR_BUDGET_MAX_S


def test_a_default_budget_must_leave_the_hubs_margin() -> None:
    # Review M2: a default past MAX_OP_SECONDS - margin would recreate this bug silently, since
    # transport_deadline clamps the hub's wait while the bridge spends the whole default.
    spec = CORE_TOOLS["vam_core_repair_scene"]
    with pytest.raises(ValueError, match="default_budget_s"):
        dataclasses.replace(spec, default_budget_s=REPAIR_BUDGET_MAX_S + 1)
    dataclasses.replace(spec, default_budget_s=REPAIR_BUDGET_MAX_S)  # the edge itself is fine
