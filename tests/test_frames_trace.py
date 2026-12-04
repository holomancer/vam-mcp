# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-036 (spec 2026-11-27 frame-trace), Task 3: `vam_core_frames start {trace}` on the hub.

The hub checks the nested `trace` (exactly source + target, only on start), NAMES the CSV itself
under Saves/vam_mcp/traces/ (an agent never chooses where the bridge writes), keeps its newest 20
after a start the bridge ACCEPTED, and says where the file is on disk. Only VaM is a mock.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.budget import MAX_DESCRIPTION_CHARS
from vam_mcp.core_tools import TRACE_KEEP, CoreDispatcher, CoreToolError
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

TRACE = {"source": "[CameraRig]:LeftHand", "target": "Person:hip"}
NAME = re.compile(r"^Saves/vam_mcp/traces/trace-\d{8}-\d{6}-\d{3}-\d+\.csv$")


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.vam = tmp_path / "VaM"
        (self.vam / "Saves").mkdir(parents=True)
        self.sent: list[dict[str, Any]] = []
        self.reply: VamResponse | None = None
        self.transport = MockVamTransport()

        async def frames(args: dict[str, Any]) -> VamResponse:
            self.sent.append(args)
            if self.reply is not None:
                return self.reply
            trace = args.get("trace")
            content: dict[str, Any] = {"running": args.get("mode") == "start"}
            if isinstance(trace, dict):
                content["trace"] = {"path": trace["path"], "written": False}
            return VamResponse(ok=True, content=content)

        self.transport.on_call("frames", frames)
        self.queue = SerialOpQueue()
        self.queue.start()
        self.disp = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=ProviderRegistry(),
            write_scope=WriteScope(vam_root=self.vam),
        )

    async def call(self, args: dict[str, Any]) -> VamResponse:
        return await self.disp.dispatch("p", "c", "vam_core_frames", args)

    def traces_dir(self) -> Path:
        return self.vam / "Saves" / "vam_mcp" / "traces"

    def stage_old(self, n: int) -> None:
        d = self.traces_dir()
        d.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            f = d / f"trace-20261101-000000-000-{i}.csv"
            f.write_text("x")
            os.utime(f, (1000 + i, 1000 + i))
        (d / "other.csv").write_text("mine")


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


def _definition() -> Any:
    return [d for d in hub_tool_definitions() if d.name == "vam_core_frames"][0]


def test_the_schema_takes_a_strict_trace_object() -> None:
    trace = _definition().input_schema["properties"]["trace"]
    assert trace["type"] == "object"
    assert set(trace["properties"]) == {"source", "target"}
    assert set(trace["required"]) == {"source", "target"}
    assert trace["additionalProperties"] is False
    for key in ("source", "target"):
        assert trace["properties"][key]["minLength"] == 1
        assert trace["properties"][key]["maxLength"] == 256


def test_the_description_mentions_trace_and_fits() -> None:
    d = _definition().description
    assert len(d) <= MAX_DESCRIPTION_CHARS
    assert "trace" in d
    assert "CSV" in d


async def test_the_hub_names_the_trace_file(rig: Rig) -> None:
    resp = await rig.call({"mode": "start", "trace": dict(TRACE)})
    assert resp.ok, resp.error
    sent = rig.sent[0]["trace"]
    assert sent["source"] == TRACE["source"]
    assert sent["target"] == TRACE["target"]
    assert NAME.match(sent["path"]), sent["path"]
    second = await rig.call({"mode": "start", "trace": dict(TRACE)})
    assert second.ok
    assert rig.sent[1]["trace"]["path"] != sent["path"]


@pytest.mark.parametrize(
    "trace",
    [
        {**TRACE, "path": "Saves/scene/mine.csv"},
        {**TRACE, "extra": "x"},
        {"source": "Person:hip"},
        "Person:hip",
        ["Person:hip", "Person:hip"],
    ],
)
async def test_a_caller_cannot_name_the_trace_file(rig: Rig, trace: Any) -> None:
    with pytest.raises(CoreToolError):
        await rig.call({"mode": "start", "trace": trace})
    assert rig.sent == []


@pytest.mark.parametrize("mode", ["status", "stop"])
async def test_trace_only_with_start(rig: Rig, mode: str) -> None:
    with pytest.raises(CoreToolError, match="start"):
        await rig.call({"mode": mode, "trace": dict(TRACE)})
    assert rig.sent == []


@pytest.mark.parametrize("value", ["", "   ", "x" * 257, 5, None])
async def test_empty_or_long_endpoint_refused(rig: Rig, value: Any) -> None:
    with pytest.raises(CoreToolError):
        await rig.call({"mode": "start", "trace": {**TRACE, "target": value}})
    assert rig.sent == []


async def test_a_256_char_endpoint_is_accepted(rig: Rig) -> None:
    resp = await rig.call({"mode": "start", "trace": {**TRACE, "target": "x" * 256}})
    assert resp.ok


async def test_old_traces_are_pruned_after_an_accepted_start(rig: Rig) -> None:
    rig.stage_old(25)
    resp = await rig.call({"mode": "start", "trace": dict(TRACE)})
    assert resp.ok
    own = {p.name for p in rig.traces_dir().glob("trace-*.csv")}
    assert TRACE_KEEP == 20
    assert own == {f"trace-20261101-000000-000-{i}.csv" for i in range(6, 25)}  # six oldest went
    assert (rig.traces_dir() / "other.csv").read_text() == "mine"
    assert resp.content["trace"]["prunedTraces"] == 6


async def test_a_refused_start_prunes_nothing(rig: Rig) -> None:
    rig.stage_old(25)
    # The refusal carries a trace object, as a report-shaped refusal could: only `ok` keeps the
    # prune from running (the sweep's survivor, killed here).
    rig.reply = VamResponse(
        ok=False,
        content={"trace": {"path": "Saves/vam_mcp/traces/trace-x.csv"}},
        error="frames: trace source not found",
        category="not_found",
    )
    resp = await rig.call({"mode": "start", "trace": dict(TRACE)})
    assert not resp.ok
    assert len(list(rig.traces_dir().glob("trace-*.csv"))) == 25


async def test_a_plain_start_prunes_nothing_and_sends_no_trace(rig: Rig) -> None:
    rig.stage_old(25)
    resp = await rig.call({"mode": "start"})
    assert resp.ok
    assert "trace" not in rig.sent[0]
    assert len(list(rig.traces_dir().glob("trace-*.csv"))) == 25


async def test_the_reply_carries_the_absolute_path(rig: Rig) -> None:
    resp = await rig.call({"mode": "start", "trace": dict(TRACE)})
    rel = rig.sent[0]["trace"]["path"]
    expected = (rig.vam / rel).resolve()
    assert Path(resp.content["trace"]["absolutePath"]) == expected
    rig.reply = VamResponse(ok=True, content={"running": False, "trace": {"path": rel}})
    stopped = await rig.call({"mode": "stop"})
    assert Path(stopped.content["trace"]["absolutePath"]) == expected


async def test_a_reply_path_outside_the_scope_gets_no_absolute_path(rig: Rig) -> None:
    rig.reply = VamResponse(ok=True, content={"trace": {"path": "../../etc/x.csv"}})
    resp = await rig.call({"mode": "status"})
    assert "absolutePath" not in resp.content["trace"]
