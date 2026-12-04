# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P7-08: `vam_core_joint_limits` -- VaM's real joint ranges, read-only.

The ranges live on Unity ConfigurableJoints, not storables, so no other tool can reach them. The
bridge reads them the way Stopper.Contortionist (Hub 37058, CC BY) does: the Person's
`rescale2/PhysicsModel` subtree, never atom.rigidbodies (controller DRIVE joints are not anatomy).
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_core_tools import _counting, _make
from vam_mcp.core_tools import CORE_TOOLS, CoreToolError, batchable_core_reads
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing import MockVamTransport

TOOL = "vam_core_joint_limits"


def test_published_as_a_READ_over_its_own_wire_op() -> None:
    spec = CORE_TOOLS[TOOL]
    assert spec.wire_tool == "joint_limits"
    assert spec.op_class is OpClass.READ
    assert spec.writes is False
    published = {d.name: d for d in hub_tool_definitions()}[TOOL]
    assert published.permission is PermissionClass.READ
    text = published.description.lower()
    assert "degrees" in text and "own axes" in text  # the units and frame a caller must know
    # One synchronous pass: batchable, so two people's ranges come back from one instant. The
    # bridge side of this parity is pinned by test_batch_read's hub/bridge check.
    assert TOOL in batchable_core_reads()


async def _dispatch(args: dict[str, Any]) -> list[dict[str, Any]]:
    t = MockVamTransport()
    calls = _counting(t, "joint_limits", content={"count": 0, "joints": []})
    disp, queue = _make(t)
    try:
        await disp.dispatch("p", "c", TOOL, args)
    finally:
        await queue.aclose()
    return calls


async def test_atom_and_filter_reach_the_wire() -> None:
    calls = await _dispatch({"atom": "Person", "keyword": "index"})
    assert calls == [{"atom": "Person", "keyword": "index"}]


@pytest.mark.parametrize("args", [{}, {"atom": "Person", "limit": 5}])
async def test_a_malformed_call_is_refused(args: dict[str, Any]) -> None:
    with pytest.raises(CoreToolError):
        await _dispatch(args)
