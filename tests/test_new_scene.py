# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""load_scene {new: true}: VaM's own NewScene(), as an argument of load_scene.

Not a tool of its own, because it throws away the open scene exactly as a load does: it inherits the
two-call gate, the destructive class and the auto-checkpoint without a second copy of any of them.
Exactly one of `path` / `new`, refused hub-side before a token is ever minted.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.core_tools import IRREVERSIBLE_OPS, CoreToolError, _validate_irreversible
from vam_mcp.router import hub_tool_definitions

NAME = "vam_core_load_scene"


@pytest.mark.parametrize(
    "args",
    [
        {"new": True},
        {"path": "Saves/scene/A.json"},
        {"path": "Saves/scene/A.json", "merge": True},
    ],
)
def test_exactly_one_of_path_or_new_is_accepted(args: dict[str, Any]) -> None:
    _validate_irreversible(NAME, args)


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"new": False},
        {"path": ""},
        {"new": True, "path": "Saves/scene/A.json"},
    ],
)
def test_neither_or_both_is_refused_before_a_token(args: dict[str, Any]) -> None:
    with pytest.raises(CoreToolError, match="exactly one of"):
        _validate_irreversible(NAME, args)


def test_the_published_schema_offers_new_and_names_the_rule() -> None:
    published = {t.name: t for t in hub_tool_definitions()}
    props = published[NAME].input_schema["properties"]
    assert props["new"]["type"] == "boolean"
    assert "NewScene" in props["new"]["description"]
    assert IRREVERSIBLE_OPS[NAME].exactly_one_of == ("path", "new")


async def test_a_new_scene_is_auto_checkpointed_like_any_load() -> None:
    # It throws the open scene away exactly as a load does, so the auto-checkpoint must run first,
    # inherited by being an argument of load_scene.
    from vam_mcp.commit_token import CommitTokenStore
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.testing.mock_transport import MockVamTransport

    t = MockVamTransport()
    t.set_response("checkpoint", {"checkpoint": "Saves/claude_mcp/auto.json"})
    t.set_response("load_scene", {"loaded": "(VaM's new scene)", "new": True})
    queue = SerialOpQueue()
    queue.start()
    policy = PolicyEngine()

    async def scene_hash() -> str:
        return "H"

    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=policy,
        now=lambda: 1000.0,
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
    )
    try:
        prev = await disp.preview_irreversible("p", NAME, {"new": True})
        assert prev.ok, prev.error
        token = str(prev.content["commit_token"])
        res = await disp.commit_irreversible("p", "c", NAME, {"new": True}, token)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert [tool for tool, _ in t.sent_frames] == ["checkpoint", "load_scene"]
    assert t.sent_frames[-1][1]["new"] is True
