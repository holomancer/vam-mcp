# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A commit may leave out the preview's auxiliary arguments; they are taken from the token. Two
things must still be stated, so the client's prompt shows the person what they approve: the
TARGET (the scene, the atom, the checkpoint, the path), which must be the previewed one, and an
option that changes what is approved (`autoCheckpoint: false`, `merge: true`).

An agent that had to repeat every preview argument exactly would trip over it: a commit that left
out `recover: false` would be refused as `wrong_op`.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher, CoreToolError
from vam_mcp.errors import ErrorCategory
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0
SCENE = "Saves/scene/Creator/default.json"
OTHER = "Saves/scene/Creator/other.json"


async def _hash() -> str:
    return "scene-hash-1"


def _make() -> tuple[CoreDispatcher, SerialOpQueue, MockVamTransport]:
    queue = SerialOpQueue()
    queue.start()
    transport = MockVamTransport()
    transport.set_response("load_scene", {"loaded": True})
    transport.set_response("remove_atom", {"removed": "Cube"})
    transport.set_response("checkpoint", {"checkpoint": "auto.json"})
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        commit_tokens=CommitTokenStore(),
        scene_hash=_hash,
    )
    return disp, queue, transport


async def _preview(disp: CoreDispatcher, op: str, args: dict[str, Any], who: str = "p") -> str:
    res = await disp.preview_irreversible(who, op, dict(args))
    assert res.ok and isinstance(res.content, dict), res.error
    return str(res.content["commit_token"])


async def _commit(
    disp: CoreDispatcher, op: str, args: dict[str, Any], token: str, who: str = "p"
) -> VamResponse:
    return await disp.commit_irreversible(who, "c", op, dict(args), token)


def _sent(transport: MockVamTransport, op: str) -> list[dict[str, Any]]:
    return [a for t, a in transport.sent_frames if t == op]


def _changes(transport: MockVamTransport) -> list[tuple[str, Any]]:
    """Every frame but the read-only `file_exists` the preview asks."""
    return [(t, a) for t, a in transport.sent_frames if t != "file_exists"]


@pytest.mark.asyncio
async def test_a_commit_naming_only_the_target_runs_with_the_previewed_options() -> None:
    disp, queue, transport = _make()
    try:
        preview = {"path": SCENE, "recover": False, "strict": True, "timeout": 90}
        token = await _preview(disp, "vam_core_load_scene", preview)
        res = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, token)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert _sent(transport, "load_scene") == [
        {"path": SCENE, "recover": False, "strict": True, "timeout": 90}
    ]
    assert isinstance(res.content, dict)
    assert res.content["argumentsFromPreview"] == ["recover", "strict", "timeout"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "preview", "commit", "says"),
    [
        (
            "vam_core_load_scene",
            {"path": SCENE, "autoCheckpoint": False},
            {"path": SCENE},
            "autoCheckpoint:false",
        ),
        (
            "vam_core_restore",
            {"checkpoint": "Saves/vam_mcp/checkpoints/x.json", "autoCheckpoint": False},
            {"checkpoint": "Saves/vam_mcp/checkpoints/x.json"},
            "autoCheckpoint:false",
        ),
        ("vam_core_load_scene", {"path": SCENE, "merge": True}, {"path": SCENE}, "merge:true"),
    ],
)
async def test_an_option_that_changes_what_is_approved_must_be_SHOWN_on_the_commit(
    op: str, preview: dict[str, Any], commit: dict[str, Any], says: str
) -> None:
    # The client's prompt is the human gate. A commit that hid the
    # preview's "no undo checkpoint" or "merge, not replace" would be approved as something else.
    disp, queue, transport = _make()
    transport.set_response("restore", {"restored": True})
    try:
        token = await _preview(disp, op, preview)
        hidden = await _commit(disp, op, commit, token)
        shown = await _commit(disp, op, preview, token)  # the token was not spent by the refusal
    finally:
        await queue.aclose()
    assert not hidden.ok and says in (hidden.error or "")
    assert shown.ok, shown.error
    if preview.get("autoCheckpoint") is False:
        assert _sent(transport, "checkpoint") == []  # no undo point: as previewed, as shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preview", "lent"),
    [
        ({"path": SCENE, "autoCheckpoint": True}, ["autoCheckpoint"]),
        ({"path": SCENE, "merge": False}, ["merge"]),
        ({"path": SCENE, "new": False}, ["new"]),  # the sibling option is not chosen
    ],
)
async def test_an_option_at_its_safe_default_is_lent(
    preview: dict[str, Any], lent: list[str]
) -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, "vam_core_load_scene", preview)
        res = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, token)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert isinstance(res.content, dict) and res.content["argumentsFromPreview"] == lent


@pytest.mark.asyncio
async def test_a_new_scene_commit_takes_the_previewed_timeout() -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, "vam_core_load_scene", {"new": True, "timeout": 5})
        res = await _commit(disp, "vam_core_load_scene", {"new": True}, token)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert _sent(transport, "load_scene") == [{"new": True, "timeout": 5}]


@pytest.mark.asyncio
async def test_an_overwrite_commit_has_nothing_to_lend(tmp_path: Any) -> None:
    from vam_mcp.paths import WriteScope

    (tmp_path / "Saves" / "scene").mkdir(parents=True)
    disp, queue, transport = _make()
    transport.set_response("overwrite_scene", {"replaced": True})
    disp.write_scope = WriteScope(tmp_path)
    args = {"path": "Saves/scene/a.json"}
    try:
        token = await _preview(disp, "vam_core_overwrite_scene", args)
        res = await _commit(disp, "vam_core_overwrite_scene", args, token)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert isinstance(res.content, dict) and "argumentsFromPreview" not in res.content


@pytest.mark.asyncio
async def test_a_token_from_ANOTHER_ops_preview_lends_nothing_and_is_refused() -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, "vam_core_remove_atom", {"atom": "Cube"})
        res = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, token)
    finally:
        await queue.aclose()
    assert not res.ok and "wrong_op" in (res.error or "")
    assert _changes(transport) == []


def test_the_wrong_op_hint_does_not_ask_for_every_argument() -> None:
    # The hint must not describe a contract where every argument is repeated.
    from vam_mcp.commit_token import CommitDenial, CommitTokenError

    text = str(CommitTokenError(CommitDenial.WRONG_OP))
    assert "exactly the preview's arguments" not in text
    assert "leave out" in text


def test_the_stored_arguments_are_a_copy_of_what_the_preview_passed() -> None:
    # The preview reply hands the same dict back to the caller.
    args = {"path": SCENE, "strict": True}
    store = CommitTokenStore(ttl=60)
    token = store.issue("p", "h", "op", NOW, arguments=args)
    args["strict"] = False
    assert store.preview_arguments(token, "p", NOW) == {"path": SCENE, "strict": True}


@pytest.mark.asyncio
async def test_repeating_every_argument_still_works_and_reports_nothing_inherited() -> None:
    disp, queue, transport = _make()
    args = {"path": SCENE, "recover": False}
    try:
        token = await _preview(disp, "vam_core_load_scene", args)
        res = await _commit(disp, "vam_core_load_scene", args, token)
    finally:
        await queue.aclose()
    assert res.ok and isinstance(res.content, dict)
    assert "argumentsFromPreview" not in res.content


@pytest.mark.asyncio
async def test_an_option_GIVEN_differently_at_commit_is_still_refused() -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, "vam_core_load_scene", {"path": SCENE, "strict": True})
        res = await _commit(disp, "vam_core_load_scene", {"path": SCENE, "strict": False}, token)
    finally:
        await queue.aclose()
    assert not res.ok and res.category == ErrorCategory.PERMISSION_DENIED.value
    assert "wrong_op" in (res.error or "")
    assert _sent(transport, "load_scene") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "preview", "commit"),
    [
        ("vam_core_load_scene", {"path": SCENE}, {}),
        ("vam_core_load_scene", {"new": True}, {}),
        ("vam_core_remove_atom", {"atom": "Cube"}, {}),
    ],
)
async def test_the_TARGET_is_never_taken_from_the_token(
    op: str, preview: dict[str, Any], commit: dict[str, Any]
) -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, op, preview)
        with pytest.raises(CoreToolError):
            await _commit(disp, op, commit, token)
    finally:
        await queue.aclose()
    assert _changes(transport) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "preview", "commit"),
    [
        ("vam_core_load_scene", {"path": SCENE}, {"path": OTHER}),
        ("vam_core_load_scene", {"path": SCENE}, {"new": True}),
        ("vam_core_remove_atom", {"atom": "Cube"}, {"atom": "Person"}),
    ],
)
async def test_a_DIFFERENT_target_is_refused(
    op: str, preview: dict[str, Any], commit: dict[str, Any]
) -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, op, preview)
        res = await _commit(disp, op, commit, token)
    finally:
        await queue.aclose()
    assert not res.ok and "wrong_op" in (res.error or "")
    assert _changes(transport) == []


@pytest.mark.asyncio
async def test_another_sessions_token_lends_it_no_arguments() -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(
            disp, "vam_core_load_scene", {"path": SCENE, "autoCheckpoint": False}, who="a"
        )
        res = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, token, who="b")
    finally:
        await queue.aclose()
    assert not res.ok and "wrong_principal" in (res.error or "")
    assert _changes(transport) == []


@pytest.mark.asyncio
async def test_an_unknown_token_is_refused_as_unknown() -> None:
    disp, queue, transport = _make()
    try:
        res = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, "no-such-token")
    finally:
        await queue.aclose()
    assert not res.ok and "unknown" in (res.error or "")
    assert _changes(transport) == []


@pytest.mark.asyncio
async def test_a_used_token_lends_nothing_to_a_replay() -> None:
    disp, queue, transport = _make()
    try:
        token = await _preview(disp, "vam_core_load_scene", {"path": SCENE, "strict": True})
        first = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, token)
        again = await _commit(disp, "vam_core_load_scene", {"path": SCENE}, token)
    finally:
        await queue.aclose()
    assert first.ok and not again.ok and "replayed" in (again.error or "")
    assert len(_sent(transport, "load_scene")) == 1


@pytest.mark.asyncio
async def test_the_router_takes_a_commit_with_only_the_target_and_the_token() -> None:
    from vam_mcp.models import ProviderKind
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter

    disp, queue, transport = _make()
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    router = HubRouter(disp, registry)
    try:
        preview = await router.route(
            "p", "c", "vam_core_load_scene", {"path": SCENE, "recover": False}
        )
        token = preview["commit_token"]
        done = await router.route(
            "p", "c", "vam_core_load_scene_commit", {"path": SCENE, "commit_token": token}
        )
    finally:
        await queue.aclose()
    assert done["argumentsFromPreview"] == ["recover"]
    # The hub adds the load's id to the wire; the rest is exactly what was previewed.
    sent = _sent(transport, "load_scene")
    assert len(sent) == 1 and str(sent[0].pop("loadId")).startswith("load-")
    assert sent == [{"path": SCENE, "recover": False}]


def test_every_commit_tool_says_it_takes_the_previews_other_arguments() -> None:
    from vam_mcp.core_tools import IRREVERSIBLE_OPS
    from vam_mcp.router import hub_tool_definitions

    defs = {d.name: d for d in hub_tool_definitions()}
    for op in IRREVERSIBLE_OPS:
        text = defs[op + "_commit"].description
        assert "leave out" in text and "preview" in text, op


def test_a_commit_tool_names_only_the_options_it_takes() -> None:
    from vam_mcp.core_tools import IRREVERSIBLE_OPS
    from vam_mcp.router import hub_tool_definitions

    defs = {d.name: d for d in hub_tool_definitions()}
    for op in IRREVERSIBLE_OPS:
        tool = defs[op + "_commit"]
        takes = tool.input_schema["properties"]
        assert ("autoCheckpoint:false" in tool.description) == ("autoCheckpoint" in takes), op
        assert ("merge:true" in tool.description) == ("merge" in takes), op


# --- the store lends arguments only to the token's own live, unused commit ----------------------


def _store_with(args: dict[str, Any]) -> tuple[CommitTokenStore, str]:
    store = CommitTokenStore(ttl=60)
    return store, store.issue("p", "h", "op", NOW, arguments=args)


def test_the_store_lends_the_preview_arguments_to_their_principal() -> None:
    store, token = _store_with({"path": SCENE, "strict": True})
    assert store.preview_arguments(token, "p", NOW) == {"path": SCENE, "strict": True}


def test_the_store_lends_nothing_to_another_principal() -> None:
    store, token = _store_with({"autoCheckpoint": False})
    assert store.preview_arguments(token, "q", NOW) == {}


def test_the_store_lends_nothing_once_the_token_is_used_or_expired() -> None:
    store, token = _store_with({"autoCheckpoint": False})
    assert store.preview_arguments(token, "p", NOW + 61) == {}
    store2, token2 = _store_with({"autoCheckpoint": False})
    store2.redeem(token2, "p", "h", "op", NOW)
    assert store2.preview_arguments(token2, "p", NOW) == {}


def test_a_lent_copy_cannot_change_what_the_token_holds() -> None:
    store, token = _store_with({"strict": True})
    store.preview_arguments(token, "p", NOW)["strict"] = False
    assert store.preview_arguments(token, "p", NOW) == {"strict": True}


def test_the_server_instructions_tell_an_agent_what_a_commit_must_name() -> None:
    # The instructions are what every client reads before any tool.
    from vam_mcp.commit_token import CommitTokenStore as _Store
    from vam_mcp.models import ProviderKind
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.server import build_instructions

    queue = SerialOpQueue()
    disp = CoreDispatcher(
        transport=MockVamTransport(),
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        commit_tokens=_Store(),
        scene_hash=_hash,
    )
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    text = build_instructions(HubRouter(disp, registry))
    assert "names the target again" in text and "autoCheckpoint:false" in text
