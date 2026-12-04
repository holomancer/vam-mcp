# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-41 `save_scene` / `overwrite_scene`: the hub half of persisting a scene.

The SERIALISATION lives in the plugin and is tested there (`tests/csharp/SaveSceneTests.cs`), so
what is asserted here is what only the hub can decide: that a caller-named path is confined to the
agent-writable scope on EVERY route that can reach it, and that replacing an existing scene is a
different, gated op rather than an argument on the harmless one.

WHY THE SPLIT IS A SECURITY PROPERTY AND NOT A STYLE CHOICE. `_op_identity` binds a commit token to
the WIRE TOOL plus arguments. With one op and an `overwrite` flag, a token previewed for a plain
save would differ from an overwrite only by an argument the caller supplies -- and the whole point
of the two-call flow is that the caller cannot promote its own op. Two wire tools make that
unrepresentable.
"""

from __future__ import annotations

from collections.abc import Awaitable
from pathlib import Path

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import (
    CORE_TOOLS,
    IRREVERSIBLE_OPS,
    CoreDispatcher,
)
from vam_mcp.errors import D011Category, OpClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _counting(
    transport: MockVamTransport, tool: str, content: object = "ok"
) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        calls.append(args)
        return VamResponse(ok=True, content=content)

    transport.on_call(tool, handler)
    return calls


def _make(
    transport: MockVamTransport,
    *,
    write_scope: WriteScope | None = None,
    policy: PolicyEngine | None = None,
) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()

    async def scene_hash() -> str:
        return "H1"

    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy or PolicyEngine(),
        now=lambda: NOW,
        write_scope=write_scope,
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
    )
    return disp, queue


async def _run(coro: Awaitable[VamResponse], queue: SerialOpQueue) -> VamResponse:
    try:
        return await coro
    finally:
        await queue.aclose()


def _plain_policy() -> PolicyEngine:
    policy = PolicyEngine()
    return policy


# --- the plain save: a path-bearing tool, scoped like every other one ---------------------------


async def test_save_scene_requires_a_configured_write_scope() -> None:
    # Fail CLOSED. An unconfigured guard must never read as "no guard needed" -- this is the same
    # rule `screenshot` and `apply_preset` follow, and it is the branch a second copy of the check
    # would be most likely to lose.
    t = MockVamTransport()
    calls = _counting(t, "save_scene")
    disp, queue = _make(t)  # no write_scope
    res = await _run(
        disp.dispatch("p", "c", "vam_core_save_scene", {"path": "Saves/scene/A.json"}), queue
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_save_scene_path_is_scoped_and_an_escape_never_reaches_vam(tmp_path: Path) -> None:
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "save_scene", content={"scene": "Saves/scene/A.json"})
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        good = await disp.dispatch(
            "p", "c", "vam_core_save_scene", {"path": str(root / "Saves" / "A.json")}
        )
        assert good.ok and len(calls) == 1
        escape = await disp.dispatch(
            "p", "c", "vam_core_save_scene", {"path": str(root / "AddonPackages" / "evil.json")}
        )
        assert not escape.ok and escape.category == D011Category.PERMISSION_DENIED.value
        assert len(calls) == 1  # it was refused BEFORE the wire, not merely reported afterwards
    finally:
        await queue.aclose()


def test_save_scene_is_a_slow_read_and_carries_no_write_target() -> None:
    # It writes a FILE, not scene state. Declaring `writes=True` would fabricate a WriteTarget and
    # drag a non-mutation through the audio and Tier-0/1 gates; `slow_read` is the explicit opt-out
    # that keeps the mutating-class invariant's teeth. SLOW because serialising a heavy scene is
    # real work in the plugin, exactly as `checkpoint` is.
    spec = CORE_TOOLS["vam_core_save_scene"]
    assert spec.op_class is OpClass.SLOW
    assert spec.slow_read is True
    assert spec.writes is False
    assert spec.audio_gated is False
    assert spec.wire_tool == "save_scene"


# --- the overwrite: a DIFFERENT op, gated by the two-call flow -----------------------------------


def test_overwrite_is_a_separate_irreversible_op_with_its_own_wire_tool() -> None:
    # The design assertion. If these two ever collapsed into one wire tool with a flag, a commit
    # token minted for a harmless save would be redeemable for a destructive replace.
    assert "vam_core_save_scene" not in IRREVERSIBLE_OPS
    spec = IRREVERSIBLE_OPS["vam_core_overwrite_scene"]
    assert spec.wire_tool == "overwrite_scene"
    assert spec.required == ("path",)
    assert spec.wire_tool != CORE_TOOLS["vam_core_save_scene"].wire_tool


async def test_overwrite_PREVIEW_refuses_an_out_of_scope_path_and_mints_NO_token(
    tmp_path: Path,
) -> None:
    # A preview that succeeds is a promise the commit will be attempted. Handing back a token for a
    # path that is certain to be refused teaches the caller the wrong thing about what it may do --
    # and a minted token is a live credential, however useless.
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root), policy=_plain_policy())
    try:
        res = await disp.preview_irreversible(
            "p", "vam_core_overwrite_scene", {"path": str(root / "AddonPackages" / "evil.json")}
        )
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert not (isinstance(res.content, dict) and "commit_token" in res.content)
    finally:
        await queue.aclose()


async def test_overwrite_COMMIT_re_runs_the_scope_check(tmp_path: Path) -> None:
    # Checked at preview AND at commit. The token binds the arguments, so the PATH cannot have
    # changed -- but the scope can be reconfigured between the two calls, and the check that runs
    # immediately before the write is the one that governs.
    #
    # THE FIRST VERSION OF THIS TEST PASSED FOR THE WRONG REASON and a mutation deleting the
    # commit-side check SURVIVED it: it previewed on one dispatcher and committed on another, so
    # the refusal came from a token store that had never issued that token, not from the scope. The
    # SAME dispatcher is used here and only its scope is changed, so the check under test is the
    # only thing that can refuse.
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    args = {"path": str(root / "Saves" / "A.json")}

    t = MockVamTransport()
    calls = _counting(t, "overwrite_scene")
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root), policy=_plain_policy())
    try:
        prev = await disp.preview_irreversible("p", "vam_core_overwrite_scene", args)
        assert prev.ok and isinstance(prev.content, dict)
        token = str(prev.content["commit_token"])

        # The operator narrows the scope between the two calls.
        narrower = Path(str(tmp_path)) / "elsewhere"
        (narrower / "Saves").mkdir(parents=True)
        disp.write_scope = WriteScope(vam_root=narrower)

        res = await disp.commit_irreversible("p", "c", "vam_core_overwrite_scene", args, token)
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert calls == []
    finally:
        await queue.aclose()


# --- the published surface -----------------------------------------------------------------------


def test_both_tools_are_published_and_the_save_says_it_will_not_overwrite() -> None:
    # An agent that does not know the refusal exists will hit it as a mysterious failure and
    # probably retry the same call. The behaviour has to be in the description, not only in the
    # error it produces.
    from vam_mcp.tools import records

    save = records()["vam_core_save_scene"].definition
    assert "overwrite" in save.description.lower()
    assert save.input_schema["required"] == ["path"]
    assert save.input_schema["additionalProperties"] is False

    published = {d.name for d in hub_tool_definitions()}
    assert "vam_core_save" in published  # Task 10 step 9: save_scene is mode scene
    # The two-call pair, generated from the irreversible spec.
    assert "vam_core_overwrite_scene" in published
    assert "vam_core_overwrite_scene_commit" in published
