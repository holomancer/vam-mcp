# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Final review 2026-11-18: a scene VaM cannot find is refused BEFORE anything happens.

Task eval T12 found VaM's Load failing silently on a bare scene name, and the plugin now refuses
such a path. But the refusal came at commit, after the hub had minted a token and taken an
auto-checkpoint (which can prune the oldest kept one) -- while the reply said "Nothing was
changed". The hub now asks the plugin's `file_exists` (VaM's own resolver) at preview, and again
at commit before the checkpoint.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _rig(exists: dict[str, Any]) -> tuple[CoreDispatcher, list[str]]:
    t = MockVamTransport()
    calls: list[str] = []

    async def file_exists(a: dict[str, object]) -> VamResponse:
        calls.append(f"file_exists:{a.get('path')}")
        if exists.get("unknown"):
            return VamResponse(ok=False, error="unknown tool: file_exists", category="not_found")
        return VamResponse(ok=True, content={"path": a.get("path"), "exists": str(exists["v"])})

    async def checkpoint(_a: dict[str, object]) -> VamResponse:
        calls.append("checkpoint")
        return VamResponse(ok=True, content={"checkpoint": "Saves/vam_mcp/checkpoints/a.json"})

    async def load(_a: dict[str, object]) -> VamResponse:
        calls.append("load_scene")
        return VamResponse(ok=True, content={"loaded": "x"})

    t.on_call("file_exists", file_exists)
    t.on_call("checkpoint", checkpoint)
    t.on_call("load_scene", load)
    queue = SerialOpQueue()
    queue.start()

    async def scene_hash() -> str:
        return "H1"

    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
    )
    return disp, calls


async def test_a_missing_scene_gets_no_token() -> None:
    disp, calls = _rig({"v": "false"})
    r = await disp.preview_irreversible("p", "vam_core_load_scene", {"path": "GothTrad"})
    assert not r.ok
    assert r.category == "not_found"
    assert "Saves/scene/" in (r.error or "")
    assert "commit_token" not in (r.content or {})
    assert calls == ["file_exists:GothTrad"]


async def test_a_scene_gone_by_the_commit_is_refused_before_the_checkpoint() -> None:
    state: dict[str, Any] = {"v": "true"}
    disp, calls = _rig(state)
    args = {"path": "Saves/scene/A.json"}
    prev = await disp.preview_irreversible("p", "vam_core_load_scene", args)
    assert prev.ok, prev.error
    state["v"] = "false"  # deleted between the two calls
    r = await disp.commit_irreversible(
        "p", "c", "vam_core_load_scene", args, str(prev.content["commit_token"])
    )
    assert not r.ok
    assert r.category == "not_found"
    assert "checkpoint" not in calls
    assert "load_scene" not in calls


async def test_an_existing_scene_loads_as_before() -> None:
    disp, calls = _rig({"v": "true"})
    args = {"path": "Creator.Pkg.1:/Saves/scene/A.json"}
    prev = await disp.preview_irreversible("p", "vam_core_load_scene", args)
    assert prev.ok, prev.error
    r = await disp.commit_irreversible(
        "p", "c", "vam_core_load_scene", args, str(prev.content["commit_token"])
    )
    assert r.ok, r.error
    assert calls[-2:] == ["checkpoint", "load_scene"]


async def test_a_new_scene_has_no_file_to_check() -> None:
    disp, calls = _rig({"v": "false"})
    r = await disp.preview_irreversible("p", "vam_core_load_scene", {"new": True})
    assert r.ok, r.error
    assert calls == []


async def test_a_plugin_that_cannot_answer_does_not_block_the_load() -> None:
    # A plugin that cannot answer file_exists. Not knowing is not "missing": the plugin's check at
    # load time still refuses a path VaM cannot find.
    disp, calls = _rig({"unknown": True})
    r = await disp.preview_irreversible("p", "vam_core_load_scene", {"path": "Saves/scene/A.json"})
    assert r.ok, r.error


def test_the_scene_argument_says_what_a_path_is_and_what_the_check_does() -> None:
    # Live 2026-11-18: the T12 agent passed a bare name; the argument had no description at all.
    # The existence check makes VPB register a package scene's package (live: an on-demand
    # register and a package refresh), so the description says so.
    published = {t.name: t for t in hub_tool_definitions()}
    text = published["vam_core_load_scene"].input_schema["properties"]["path"]["description"]
    assert "Saves/scene/" in text
    assert ":/Saves/scene/" in text
    assert "VPB" in text
