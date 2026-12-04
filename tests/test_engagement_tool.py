# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-14 (a), G-009: the engagement reading, published as `vam_core_watch` mode 'sample''s metric
`engagement` (vam_core_sample until Task 10 merged the watch tools; the member keeps its name).

D-039 ("the engagement reading is a metric of sample") governs the SHAPE: no dedicated tool -- the
male is sample's `atom`, the receiver its `atomB`, and the bridge runs the engagement window
(EngagementOps.cs; formula, landmarks and the window analysis are pinned by the C# tier; spec in
docs/superpowers/specs/ engagement-reading-design). Here: the hub surface -- no extra tools, the
metric's arguments reach the wire, and the wait tools cannot be pointed at it.
"""

from __future__ import annotations

import pytest

from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher, CoreToolError, core_tool_definitions
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.tools import records
from vam_mcp.transport import VamResponse

SAMPLE = "vam_core_sample"
WATCH = "vam_core_watch"
METRIC_ARGS = {"metric", "opening", "landmark", "captureRadius", "debounceSeconds", "reversalMin"}


def test_there_is_no_dedicated_engagement_tool() -> None:
    published = {d.name for d in core_tool_definitions()}
    assert not {n for n in published if "engagement" in n}
    assert not {n for n in CORE_TOOLS if "engagement" in n}


def test_sample_offers_the_engagement_metric_and_its_arguments() -> None:
    d = next(t for t in core_tool_definitions() if t.name == WATCH)
    props = d.input_schema["properties"]
    assert METRIC_ARGS <= set(props)
    assert props["metric"]["enum"] == ["engagement"]
    assert props["opening"]["enum"] == ["vagina", "mouth"]
    # The metric's own description carries the contract: who is atom, who is atomB, what comes back.
    desc = props["metric"]["description"]
    for word in ("atomB", "receiver", "pull-out", "reversal", "ToySerialController"):
        assert word in desc
    assert desc.startswith("(mode sample)")  # the merged schema says which mode takes it
    assert METRIC_ARGS <= set(CORE_TOOLS[SAMPLE].optional)


@pytest.mark.parametrize("tool", ["vam_core_wait_until_stable", "vam_core_wait_until"])
def test_the_wait_tools_do_not_take_the_metric(tool: str) -> None:
    # One scalar per wait; the engagement window is many readings. The bridge refuses it too.
    assert "metric" not in CORE_TOOLS[tool].optional
    assert "metric" not in records()[tool].definition.input_schema["properties"]


async def _dispatch(tool: str, args: dict[str, object]) -> list[dict[str, object]]:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(a: dict[str, object]) -> VamResponse:
        seen.append(a)
        return VamResponse(ok=True, content={"mode": "window"})

    t.on_call("sample", handler)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0)
    try:
        res = await disp.dispatch("p", "c", tool, args)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    return seen


async def test_the_metric_and_its_arguments_reach_the_sample_wire_op() -> None:
    args: dict[str, object] = {
        "atom": "Man",
        "atomB": "Her",
        "metric": "engagement",
        "landmark": "LGlute",
        "captureRadius": 0.02,
        "debounceSeconds": 0.3,
        "reversalMin": 0.005,
        "seconds": 5,
    }
    seen = await _dispatch(SAMPLE, args)
    assert seen == [{**args, "untilStable": "false"}]


@pytest.mark.parametrize(
    "arg",
    [
        "seconds",
        "hz",
        "settleWindow",
        "noiseFloor",
        "captureRadius",
        "debounceSeconds",
        "reversalMin",
    ],
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
async def test_a_non_finite_sampler_number_is_refused_at_the_hub(arg: str, bad: float) -> None:
    # Review finding 6: vam_invoke skips the MCP schema, and a NaN window length never ended the
    # bridge's loop. The bridge refuses it too; the hub refuses it before the queue.
    args: dict[str, object] = {"atom": "Man", "atomB": "Her", "metric": "engagement", arg: bad}
    tool = SAMPLE if arg != "settleWindow" else "vam_core_wait_until_stable"
    if tool != SAMPLE:
        args = {"atom": "Man", "bodyPartA": "a", "bodyPartB": "b", "tolerance": 0.001, arg: bad}
    with pytest.raises(CoreToolError, match=arg):
        await _dispatch(tool, args)


async def test_a_wait_tool_refuses_a_smuggled_metric() -> None:
    with pytest.raises(CoreToolError, match="metric"):
        await _dispatch(
            "vam_core_wait_until_stable",
            {"atom": "Man", "atomB": "Her", "metric": "engagement", "tolerance": 0.001},
        )
