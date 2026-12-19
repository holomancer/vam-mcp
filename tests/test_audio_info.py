# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`audio_info`: the guardrail blocks OUTPUT, never INSPECTION.

The read itself is the plugin's job and is tested there (`tests/csharp/AudioInfoTests.cs`, where the
stubs record every mutation and the op is proved to make none). What is asserted here is that the
HUB cannot turn it into a write: it is declared READ with no write target, so it never enters the
mutation gates, and no argument a caller supplies can move it into them.

WHY THAT NEEDS ITS OWN TEST rather than trusting the spec fields. `CoreToolSpec` has three
independent switches -- `op_class`, `writes`, `audio_gated` -- and the combination is what decides
which gates run. A later edit that "made it consistent" by setting `writes=True` would silently give
a read a WriteTarget and put an inspection tool inside the write path it exists to stay out of.
"""

from __future__ import annotations

from collections.abc import Awaitable

from vam_mcp.core_tools import (
    CORE_TOOLS,
    IRREVERSIBLE_OPS,
    CoreDispatcher,
    CoreToolError,
    _write_target,
    core_tool_definitions,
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


def test_audio_info_is_declared_READ_and_carries_NO_write_target() -> None:
    # The declaration IS the gate wiring: no WriteTarget means it cannot enter the Tier-0/1 deny or
    # the audio routing at all, because those key on a target this op does not have.
    spec = CORE_TOOLS["vam_core_audio_info"]
    assert spec.op_class is OpClass.READ
    assert spec.declared is PermissionClass.READ
    assert spec.writes is False
    assert _write_target(spec, {"atom": "Person"}) is None


def test_audio_gated_is_FALSE_and_that_is_correct_rather_than_an_omission() -> None:
    # `audio_gated` marks a write whose free target may be audio output state, which
    # `_authorize_op` routes to `vam_core_audio_output`. A read has no value to route, and
    # `CoreToolSpec.__post_init__` refuses `audio_gated` without `writes=True`, so the
    # "safer-looking" combination is not even constructible. Asserted here so nobody reads the
    # False as a missing guard.
    spec = CORE_TOOLS["vam_core_audio_info"]
    assert spec.audio_gated is False

    import pytest

    from vam_mcp.core_tools import CoreToolSpec

    with pytest.raises(ValueError, match="audio_gated requires a write target"):
        CoreToolSpec(
            "vam_core_audio_info",
            "audio_info",
            OpClass.READ,
            PermissionClass.READ,
            writes=False,
            audio_gated=True,
            required=("atom",),
        )


def test_no_caller_argument_can_turn_the_read_into_a_write() -> None:
    # required+optional is the ALLOWLIST, enforced server-side. A caller cannot smuggle `value`,
    # `volume` or `param` through to the bridge and hope something downstream acts on it.
    ok = validate_args("vam_core_audio_info", {"atom": "Person", "includeClips": False})
    assert ok.wire_tool == "audio_info"
    for smuggled in ({"volume": 1.0}, {"value": "1"}, {"param": "mute"}, {"play": "clip"}):
        try:
            validate_args("vam_core_audio_info", {"atom": "Person", **smuggled})
        except CoreToolError:
            continue
        raise AssertionError(f"an undeclared argument was accepted: {smuggled}")


async def test_the_arguments_reach_the_wire_tool_unchanged() -> None:
    t = MockVamTransport()
    calls = _counting(t, "audio_info", content={"sources": []})
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", "vam_core_audio_info", {"atom": "Person"}), queue)
    assert res.ok
    assert calls == [{"atom": "Person"}]


def test_it_is_not_irreversible_and_not_path_scoped() -> None:
    # It destroys nothing and names no file, so neither apparatus applies. Stated so the absence is
    # a decision on the record rather than something that looks forgotten.
    from vam_mcp.core_tools import _CONTENT_SCOPED, _PATH_SCOPED

    assert "vam_core_audio_info" not in IRREVERSIBLE_OPS
    assert "vam_core_audio_info" not in _PATH_SCOPED
    assert "vam_core_audio_info" not in _CONTENT_SCOPED


def test_the_description_says_it_never_produces_sound() -> None:
    # An agent under a standing "nothing may become audible" constraint has to be able to tell,
    # from the tool list alone, that this one is safe to call.
    defs = {d.name: d for d in core_tool_definitions()}
    audio = defs["vam_core_audio_info"]
    assert audio.permission is PermissionClass.READ
    lowered = audio.description.lower()
    assert "never plays" in lowered
    assert "read" in lowered
    assert audio.input_schema["required"] == ["atom"]
    assert audio.input_schema["additionalProperties"] is False


def test_audio_info_takes_a_CLIP_CATEGORY_for_the_built_in_library() -> None:
    # VaM ships 332 built-in clips (measured live); the default summarises, a category lists.
    schema = next(
        d.input_schema for d in core_tool_definitions() if d.name == "vam_core_audio_info"
    )
    assert schema["properties"]["clipCategory"]["type"] == "string"
    validate_args("vam_core_audio_info", {"atom": "Person", "clipCategory": "FemaleMoan"})
