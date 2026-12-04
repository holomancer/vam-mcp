# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-39: a gated (two-call) op must be able to carry OPTIONAL arguments.

The published schema for an irreversible op is GENERATED, and it used to be generated from
`spec.required` alone with `additionalProperties: False` -- so an optional argument was unpassable.
That put the two-call gate and a tool's expressiveness in direct conflict, and it is part of why
P3-20 declined to gate `remove_all_worn`: gating would have silently dropped `kind` and
`includeNonReal`. A safety property decided by a schema-generation shortcut is a safety property
decided by accident.

The measured cost: the bridge's `load_scene` has always accepted `timeout`, `recover` and `strict`,
and the published tool could pass none of them. It went unnoticed because every live driver talks to
the bridge directly and bypasses the hub, so only a real MCP client ever paid for it.

AND THE SECOND HALF, which the clause did not ask for and the code needed anyway: the schema was the
ONLY thing constraining these arguments. `_validate_irreversible` checked that the required ones
were non-empty strings and never rejected an unknown one, so a client that ignored the schema (which
a client is free to do) had its extra arguments forwarded to the bridge. `validate_args` has always
treated required+optional as an allowlist for the core tools; that rule now applies here too.
"""

from __future__ import annotations

from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import IRREVERSIBLE_OPS, CoreDispatcher, CoreToolError
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing.mock_transport import MockVamTransport

NOW = 1000.0
SCENE = "Saves/scene/MeshedVR/default.json"


def _make() -> tuple[CoreDispatcher, SerialOpQueue, MockVamTransport]:
    queue = SerialOpQueue()
    queue.start()
    transport = MockVamTransport()
    transport.set_response("load_scene", {"loaded": True})
    transport.set_response("checkpoint", {"checkpoint": "auto.json"})  # P1-12
    policy = PolicyEngine()
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy,
        now=lambda: NOW,
        commit_tokens=CommitTokenStore(),
        scene_hash=_hash,
    )
    return disp, queue, transport


async def _hash() -> str:
    return "scene-hash-1"


class TestThePublishedSchemaCarriesOptionalArgs:
    def test_the_PREVIEW_schema_lists_every_optional_arg(self) -> None:
        published = {t.name: t for t in hub_tool_definitions()}
        schema = published["vam_core_load_scene"].input_schema
        assert set(schema["properties"]) == {
            "path",
            "new",  # P1-7 (c)
            "timeout",
            "recover",
            "strict",
            "merge",
            "autoCheckpoint",
        }
        # P1-7 (c): NOTHING is schema-required now -- it is exactly one of `scene` / `new`, which
        # JSON-schema `required` cannot express and `_validate_irreversible` enforces
        # (tests/test_new_scene.py). An optional arg listed as required would still be a bug.
        assert schema.get("required", []) == []

    def test_the_COMMIT_twin_accepts_THE_SAME_SET_plus_the_token(self) -> None:
        # A preview that accepts an argument the commit rejects would make the round trip impossible
        # for exactly the calls that need it -- the schema equivalent of a half-open gate.
        published = {t.name: t for t in hub_tool_definitions()}
        commit = published["vam_core_load_scene_commit"].input_schema
        assert set(commit["properties"]) == {
            "path",
            "new",  # P1-7 (c)
            "timeout",
            "recover",
            "strict",
            "merge",
            "autoCheckpoint",
            "commit_token",
        }
        assert set(commit["required"]) == {"commit_token"}

    def test_an_optional_arg_carries_its_REAL_type_not_string_by_default(self) -> None:
        # The old generator typed everything as a string. `timeout` is a number the plugin reads
        # with `.AsFloat`; declaring it a string would push the coercion onto the caller.
        published = {t.name: t for t in hub_tool_definitions()}
        props = published["vam_core_load_scene"].input_schema["properties"]
        assert props["timeout"]["type"] == "number"
        assert props["path"]["type"] == "string"  # unchanged default for anything undeclared
        # `recover`/`strict` were string enums for one iteration, because the plugin compared them
        # against literal "true"/"false"; P3-40 routed those reads through `_Truthy`, so they are
        # honest booleans now. REPLACED rather than deleted: the assertion moved with the
        # mechanism.
        assert props["recover"]["type"] == "boolean"
        assert props["strict"]["type"] == "boolean"
        assert "enum" not in props["recover"]

    def test_a_spec_with_NO_optional_args_is_unchanged(self) -> None:
        # The other three members have none, and this fix must not have widened them.
        published = {t.name: t for t in hub_tool_definitions()}
        assert set(published["vam_core_remove_atom"].input_schema["properties"]) == {"atom"}
        assert IRREVERSIBLE_OPS["vam_core_remove_atom"].optional == ()


class TestAnOptionalArgSurvivesTheROUND_TRIP:
    async def test_it_reaches_the_WIRE_through_preview_then_commit(self) -> None:
        # The acceptance criterion, and it must be measured at the far side: the argument has to
        # arrive at the bridge, not merely be accepted by the hub.
        disp, queue, transport = _make()
        args: dict[str, Any] = {"path": SCENE, "timeout": 240.0, "recover": "true"}
        try:
            preview = await disp.preview_irreversible("p", "vam_core_load_scene", args)
            body = preview.content if isinstance(preview.content, dict) else {}
            token = str(body["commit_token"])
            resp = await disp.commit_irreversible("p", "c", "vam_core_load_scene", args, token)
        finally:
            await queue.aclose()
        assert resp.ok, resp.error
        sent = [f for f in transport.sent_frames if f[0] == "load_scene"]
        assert sent, "load_scene never reached the wire"
        assert sent[-1][1]["timeout"] == 240.0
        assert sent[-1][1]["recover"] == "true"

    async def test_the_token_is_bound_to_the_OPTIONAL_args_too(self) -> None:
        # `_op_identity` binds the arguments that change WHAT happens, optional ones included: a
        # preview without `recover` cannot commit a load WITH it. Without this, an optional arg
        # would be a hole in the binding the token exists to provide.
        disp, queue, _ = _make()
        try:
            preview = await disp.preview_irreversible("p", "vam_core_load_scene", {"path": SCENE})
            body = preview.content if isinstance(preview.content, dict) else {}
            token = str(body["commit_token"])
            resp = await disp.commit_irreversible(
                "p", "c", "vam_core_load_scene", {"path": SCENE, "recover": "true"}, token
            )
        finally:
            await queue.aclose()
        assert not resp.ok  # WRONG_OP: the identity does not match

    async def test_TIMEOUT_is_not_part_of_the_identity_and_the_COMMITS_value_is_used(self) -> None:
        # Task eval 2026-11-13 (T12, T16): both agents previewed WITHOUT `timeout` and added it
        # to the commit -- natural, since the commit is the slow step -- and were refused wrong_op.
        # `timeout` says how long the hub WAITS, not what happens to the scene, so it is left out
        # of the identity, and the commit's own value is the one the wait uses.
        disp, queue, transport = _make()
        try:
            preview = await disp.preview_irreversible("p", "vam_core_load_scene", {"path": SCENE})
            body = preview.content if isinstance(preview.content, dict) else {}
            token = str(body["commit_token"])
            resp = await disp.commit_irreversible(
                "p", "c", "vam_core_load_scene", {"path": SCENE, "timeout": 180.0}, token
            )
        finally:
            await queue.aclose()
        assert resp.ok, resp.error
        sent = [f for f in transport.sent_frames if f[0] == "load_scene"]
        assert sent and sent[-1][1]["timeout"] == 180.0


class TestTheAllowlistIsEnforcedSERVER_SIDE:
    """The schema is advisory -- a client can ignore it. The server may not."""

    async def test_an_UNKNOWN_argument_is_REFUSED_at_preview(self) -> None:
        disp, queue, transport = _make()
        try:
            with pytest.raises(CoreToolError, match="unknown argument"):
                await disp.preview_irreversible(
                    "p", "vam_core_load_scene", {"path": SCENE, "sneaky": "payload"}
                )
        finally:
            await queue.aclose()
        assert transport.sent_frames == []  # and nothing reached the wire

    async def test_an_UNKNOWN_argument_is_REFUSED_at_commit_TOO(self) -> None:
        # Refusing only at preview would leave the commit path open to a client that skipped it.
        disp, queue, transport = _make()
        try:
            preview = await disp.preview_irreversible("p", "vam_core_load_scene", {"path": SCENE})
            body = preview.content if isinstance(preview.content, dict) else {}
            token = str(body["commit_token"])
            with pytest.raises(CoreToolError, match="unknown argument"):
                await disp.commit_irreversible(
                    "p", "c", "vam_core_load_scene", {"path": SCENE, "sneaky": "x"}, token
                )
        finally:
            await queue.aclose()
        assert [f for f in transport.sent_frames if f[0] == "load_scene"] == []

    async def test_the_error_NAMES_what_is_allowed(self) -> None:
        # A refusal an agent cannot act on just costs it another turn.
        disp, queue, _ = _make()
        try:
            with pytest.raises(CoreToolError, match="timeout"):
                await disp.preview_irreversible(
                    "p", "vam_core_load_scene", {"path": SCENE, "nope": 1}
                )
        finally:
            await queue.aclose()

    async def test_a_LEGITIMATE_optional_arg_is_NOT_refused(self) -> None:
        # Or the allowlist would just be a ban on everything but `scene`.
        disp, queue, _ = _make()
        try:
            preview = await disp.preview_irreversible(
                "p", "vam_core_load_scene", {"path": SCENE, "strict": "true"}
            )
        finally:
            await queue.aclose()
        assert preview.ok
