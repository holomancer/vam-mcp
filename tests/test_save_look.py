# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-42 `save_look`: the hub half of storing a preset.

The store mechanism -- and the modal it must never touch -- lives in the plugin and is tested there
(`tests/csharp/SaveLookTests.cs`). What is asserted here is the SHAPE of the published tool, and the
one property that shape has to guarantee: **there is no path argument**, so no caller can choose
where a .vap lands. That is why this tool needs no write-scope entry, and the test exists so nobody
later "fixes" the missing scope check by adding a path instead.
"""

from __future__ import annotations

from collections.abc import Awaitable

from vam_mcp.core_tools import (
    CORE_TOOLS,
    IRREVERSIBLE_OPS,
    CoreDispatcher,
    CoreToolError,
    validate_args,
)
from vam_mcp.errors import OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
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


def _make(transport: MockVamTransport) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=transport, queue=queue, policy=PolicyEngine(), now=lambda: NOW)
    return disp, queue


async def _run(coro: Awaitable[VamResponse], queue: SerialOpQueue) -> VamResponse:
    try:
        return await coro
    finally:
        await queue.aclose()


def test_save_look_takes_a_NAME_and_no_path_argument() -> None:
    # The security property, asserted rather than assumed. `save_scene` needs the WriteScope because
    # its caller names a destination; this tool cannot express one, which is strictly stronger. If a
    # `path` argument is ever added, this fails and whoever added it has to wire the scope check.
    spec = CORE_TOOLS["vam_core_save_look"]
    allowed = set(spec.required) | set(spec.optional)
    assert "path" not in allowed
    # P1-13 (c): `atom` became optional -- scope:"session" names the session preset manager,
    # whose host atom has no uid. The bridge refuses neither-or-both.
    assert spec.required == ("name",)
    assert {"atom", "scope"} <= set(spec.optional)

    from vam_mcp.core_tools import _PATH_SCOPED

    assert "vam_core_save_look" not in _PATH_SCOPED


def test_save_look_is_a_slow_read_with_no_write_target() -> None:
    # It writes a FILE and mutates no scene state -- the same honest encoding as `save_scene` and
    # `screenshot`. `writes=True` would fabricate a WriteTarget and drag a non-mutation through the
    # audio and Tier-0/1 gates.
    spec = CORE_TOOLS["vam_core_save_look"]
    assert spec.op_class is OpClass.SLOW
    assert spec.slow_read is True
    assert spec.writes is False
    assert spec.audio_gated is False
    assert spec.wire_tool == "save_look"


def test_an_undeclared_argument_is_REJECTED_not_forwarded() -> None:
    # required+optional is the ALLOWLIST. A caller must not be able to smuggle, say, a `path`
    # through to the bridge by simply including it.
    ok = validate_args(
        "vam_core_save_look", {"atom": "Person", "name": "Mia", "kind": "appearance"}
    )
    assert ok.wire_tool == "save_look"
    try:
        validate_args("vam_core_save_look", {"atom": "Person", "name": "Mia", "path": "anywhere"})
    except CoreToolError:
        pass
    else:  # pragma: no cover - the assertion below is the failure report
        raise AssertionError("an undeclared 'path' argument was accepted")


async def test_the_arguments_reach_the_wire_tool_unchanged() -> None:
    t = MockVamTransport()
    calls = _counting(t, "save_look", content={"preset": "Custom/x/Preset_Mia.vap"})
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch("p", "c", "vam_core_save_look", {"atom": "Person", "name": "Mia"}), queue
    )
    assert res.ok
    assert calls == [{"atom": "Person", "name": "Mia"}]


def test_it_is_not_an_irreversible_op_because_it_cannot_destroy_anything() -> None:
    # Deliberately NOT gated by the two-call flow: it refuses an existing preset outright, so there
    # is nothing for a confirmation ceremony to protect. `overwrite_scene` is in that class because
    # it replaces a file; this one never does.
    assert "vam_core_save_look" not in IRREVERSIBLE_OPS


def test_the_description_tells_an_agent_to_FRAME_FIRST_because_the_op_captures_now() -> None:
    # THIS TEST USED TO ASSERT THE OPPOSITE, and the reversal is the point. The first design had the
    # caller take the thumbnail with a second `screenshot` call; a live run refused every one of
    # them, because presets live under Custom/ and the screenshot op confines its path to Saves/.
    # save_look now writes the picture itself.
    #
    # What the description MUST still carry is the half of the old argument that was sound: this
    # captures the CURRENT view rather than composing one, so an agent that does not frame the
    # Person first gets whatever the camera happened to be looking at.
    # Task 10 step 9: the member's own record (published as vam_core_save mode look).
    from vam_mcp.tools import records

    save_look = records()["vam_core_save_look"].definition
    assert "FRAME THE PERSON FIRST" in save_look.description
    assert "thumbnail=false" in save_look.description
    assert save_look.permission is PermissionClass.READ
    assert save_look.input_schema["required"] == ["name"]  # atom OR scope (P1-13 c)
    assert save_look.input_schema["additionalProperties"] is False
    assert save_look.input_schema["properties"]["thumbnail"]["type"] == "boolean"


def test_the_kind_argument_tells_an_agent_which_presets_are_NEUTRAL() -> None:
    # Measured 2026-10-15 (docs/evidence/save-look-neutral-2026-10-15.json): VaM's own appearance
    # and morph presets leave out every pose-control morph (fingers, hands, expressions, breast
    # impact), while 'full' carries them. An agent asked for a neutral look must learn that the
    # DEFAULT already is one -- or it zeroes pose morphs by hand and rebuilds what VaM does.
    from vam_mcp.tools import records

    definition = records()["vam_core_save_look"].definition
    kind = definition.input_schema["properties"]["kind"]["description"]
    assert "pose" in kind.lower() and "neutral" in kind.lower()
