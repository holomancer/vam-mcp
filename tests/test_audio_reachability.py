# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Is EVERY path to an audio target `audio_gated` -- and does each one route audio OUTPUT state to
`vam_core_audio_output`?

Audio output state (mute, unmute, volume, a device) is written ONLY by `vam_core_audio_output`;
every other gated route refuses it with a pointer, and the user's MCP client gates the audio tool.
The target-deny list has no audio rule. A gated route is one that can refuse, so:

1. EVERY PATH THAT CAN NAME AN AUDIO TARGET IS GATED. Routing keys on a (storable, param) pair,
   so a tool can only reach an arbitrary audio target if BOTH halves come from the caller.
   Exactly six core tools do -- the audio tool's three members (param, action, ramp),
   `set_param`, `invoke_action` and `motion`, whose float-param drive names a free target -- and
   all declare `audio_gated=True`. Every other writer pins its param to a LITERAL tool token
   ("wear_item", "add_atom", "transform", ...), so its target can never be
   ("HeadAudioSource", "volume"). The irreversible ops carry NO target at all. The generic
   `invoke` path gates any non-read call with a keyable target. That is computed below rather
   than listed, so a future tool that can name an arbitrary target and forgets the flag fails
   this test.

2. THE TARGET-DENY NEVER REFUSES AN AUDIO TARGET. It does not touch an ordinary per-source
   volume, `unmute` or a master-named param; routing refuses them (`set_param` points at the
   audio tool).

3. A PER-SOURCE VOLUME MOVES FREELY THROUGH THE AUDIO TOOL, in either direction. The server
   checks no direction: the user's MCP client setting on that tool is the rule.
"""

from __future__ import annotations

from collections.abc import Awaitable

import pytest

from vam_mcp.core_tools import (
    CORE_TOOLS,
    IRREVERSIBLE_OPS,
    CoreDispatcher,
    _write_target,
)
from vam_mcp.errors import ErrorCategory
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine, TargetDenyList, WriteTarget
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _make(
    transport: MockVamTransport, *, policy: PolicyEngine | None = None
) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport, queue=queue, policy=policy or PolicyEngine(), now=lambda: NOW
    )
    return disp, queue


async def _run(coro: Awaitable[VamResponse], queue: SerialOpQueue) -> VamResponse:
    try:
        return await coro
    finally:
        await queue.aclose()


# --- 1. every free-target writer is audio-gated, derived from the table --------------------------


def test_every_tool_that_can_NAME_an_arbitrary_target_is_audio_gated() -> None:
    """Derived from the table rather than listed.

    A tool reaches an arbitrary audio target only if the caller supplies BOTH the storable and the
    param -- anything with a literal param can only ever produce ("something", "wear_item"). So the
    set that must be gated is computable, and computing it means a NEW tool with a free target
    cannot ship ungated without failing here.
    """
    free_target = {
        name
        for name, spec in CORE_TOOLS.items()
        if spec.writes
        and spec.target_storable_literal is None
        and spec.target_param_literal is None
    }
    # The motion driver can drive ANY float param, so it is a free-target writer too, and gated
    # rather than exempted. The audio output tool names a free target too, and is gated (it must
    # refuse anything that is not output state).
    assert free_target == {
        "vam_core_audio_param",
        "vam_core_audio_action",
        "vam_core_audio_ramp",
        "vam_core_set_param",
        "vam_core_invoke_action",
        "vam_core_motion",
    }
    ungated = {name for name in free_target if not CORE_TOOLS[name].audio_gated}
    assert ungated == set(), f"these can name an audio target but skip gate_audio: {ungated}"


def test_every_OTHER_writer_pins_its_param_so_it_cannot_express_an_audio_write() -> None:
    # The other half of the argument. A pinned param means the WriteTarget is
    # ("<whatever>", "<tool name>") -- `detect_audio_effect` has nothing audio-shaped to match, so
    # these are not "ungated audio paths", they are not audio paths at all.
    for name, spec in CORE_TOOLS.items():
        if not spec.writes or spec.audio_gated:
            continue
        assert spec.target_param_literal is not None, (
            f"{name} writes, is not audio_gated, and does NOT pin its param -- it could name an "
            "audio target"
        )


def test_irreversible_ops_carry_no_target_at_all() -> None:
    # They are a separate table with no `audio_gated` field, which looks like a gap until you check
    # what they can address: a scene path, a checkpoint, an atom uid, a look. None is a
    # (storable, param) pair, so none can express an audio write. (A scene it LOADS may of course
    # contain audio -- that is content, governed by the destructive two-call flow, not a targeted
    # audio write.)
    #
    # The one `storable` is overwrite_look's: a clothing item's own storable, saved to a file.
    for name, spec in IRREVERSIBLE_OPS.items():
        named = {"storable", "param"} & (set(spec.required) | set(spec.optional))
        allowed = {"storable"} if name == "vam_core_overwrite_look" else set()
        assert named <= allowed, name


# --- 2. what the deny refuses ---------------------------------------------------------------------


def test_a_PER_SOURCE_volume_is_NOT_target_denied() -> None:
    # The target-deny never fires on a per-source volume; the routing in section 3 below refuses
    # it (set_param points at the audio tool).
    deny = TargetDenyList()
    assert deny.denies(WriteTarget(storable="HeadAudioSource", param="volume")) is None
    assert deny.denies(WriteTarget(storable="Person#HeadAudioSource", param="Volume")) is None
    assert deny.denies(WriteTarget(storable="plugin#0_VAMMoan", param="Voice volume")) is None


def test_the_deny_refuses_no_audio_target() -> None:
    # Routing handles audio; the deny has no audio rule, so nothing audio-shaped is denied there.
    deny = TargetDenyList()
    assert deny.denies(WriteTarget(storable="AudioSource", param="unmute")) is None
    assert deny.denies(WriteTarget(storable="anything", param="masterVolume")) is None
    assert deny.denies(WriteTarget(storable="MasterAudio", param="volume")) is None


# --- 3. end to end, through the real dispatcher --------------------------------------------------


def _volume_transport() -> tuple[MockVamTransport, list[dict[str, object]]]:
    t = MockVamTransport()
    sent: list[dict[str, object]] = []

    async def set_param(args: dict[str, object]) -> VamResponse:
        sent.append(args)
        return VamResponse(ok=True, content={"value": args.get("value")})

    t.on_call("set_param", set_param)
    return t, sent


async def _write(
    tool: str, storable: str, param: str, value: object, *, scope: str | None = None
) -> tuple[VamResponse, list[dict[str, object]]]:
    t, sent = _volume_transport()
    disp, queue = _make(t, policy=PolicyEngine())
    args: dict[str, object] = {"storable": storable, "param": param, "value": value}
    if scope is None:
        args["atom"] = "Person"
    else:
        args["scope"] = scope
    res = await _run(disp.dispatch("p", "c", tool, args), queue)
    return res, sent


@pytest.mark.parametrize(
    ("storable", "param", "value"),
    [
        ("HeadAudioSource", "volume", 0.2),
        ("MasterAudio", "volume", 0.1),
        ("AudioSource", "unmute", 1.0),
        ("plugin#0_VAMMoan", "Voice volume", 0.9),
    ],
)
async def test_set_param_REFUSES_output_state_with_a_pointer_and_sends_nothing(
    storable: str, param: str, value: float
) -> None:
    res, sent = await _write("vam_core_set_param", storable, param, value)
    assert not res.ok and res.category == ErrorCategory.PERMISSION_DENIED.value
    assert "vam_core_audio_output" in (res.error or "")
    assert sent == []


async def test_the_audio_tool_moves_a_volume_BOTH_ways() -> None:
    # The client gates the tool; the server checks no direction.
    down, sent_down = await _write("vam_core_audio_param", "HeadAudioSource", "volume", 0.2)
    assert down.ok, down.error
    assert sent_down and sent_down[0]["value"] == 0.2
    up, sent_up = await _write("vam_core_audio_param", "HeadAudioSource", "volume", 0.9)
    assert up.ok, up.error
    assert sent_up and sent_up[0]["value"] == 0.9


async def test_the_audio_tool_can_UNMUTE() -> None:
    res, sent = await _write("vam_core_audio_param", "AudioSource", "unmute", 1.0)
    assert res.ok, res.error
    assert len(sent) == 1


def test_set_param_and_invoke_action_really_do_produce_an_audio_shaped_target() -> None:
    # Guards the premise of the whole argument: if these stopped carrying the caller's storable and
    # param into the WriteTarget, everything above would keep passing while the gate saw nothing.
    assert _write_target(
        CORE_TOOLS["vam_core_set_param"],
        {"atom": "P", "storable": "HeadAudioSource", "param": "volume", "value": "1"},
    ) == WriteTarget(storable="HeadAudioSource", param="volume")
    assert _write_target(
        CORE_TOOLS["vam_core_invoke_action"],
        {"atom": "P", "storable": "HeadAudioSource", "action": "PlayNow"},
    ) == WriteTarget(storable="HeadAudioSource", param="PlayNow")


# --- 4. scope-based addressing cannot bypass any of the above -------------------------------------


@pytest.mark.parametrize(("param", "value"), [("volume", 0.2), ("unmute", True)])
async def test_a_SCOPE_addressed_output_write_is_routed_exactly_like_an_atom_addressed_one(
    param: str, value: object
) -> None:
    """SECURITY: addressing the SAME (storable, param) via `scope` instead of `atom` meets the
    identical routing -- it keys on (storable, param), never on how the host atom was named."""
    res, sent = await _write("vam_core_set_param", "HeadAudioSource", param, value, scope="session")
    assert not res.ok and "vam_core_audio_output" in (res.error or "")
    assert sent == []


# --- 5. the bridge: told for the label guards, never for invoke_action --------------------------


async def test_invoke_action_is_NOT_told_to_refuse_clip_actions() -> None:
    """Playing a clip is an ordinary control, so the hub does not ask the bridge to refuse VaM's
    audio-clip registry (`blockAudioOutput`)."""
    t = MockVamTransport()
    t.set_response("invoke_action", {"invoked": True})
    disp, queue = _make(t, policy=PolicyEngine())
    args = {"atom": "P", "storable": "plugin#0_Talker", "action": "Say", "value": "hi.wav"}
    res = await _run(disp.invoke("p", "c", "vam_core_invoke_action", args), queue)
    assert res.ok, res.error
    assert "blockAudioOutput" not in t.sent_frames[-1][1]


async def test_an_UNLABELLED_dropdown_set_is_guarded_by_the_CHOICE() -> None:
    # ui_set can set a dropdown with label "" (identified by `current`). With no label the hub's
    # audio guard reads the value being chosen, so a "Mute all" choice does not pass this layer;
    # a labelled set reads its choice too (a trigger editor's popup set to an output-state target).
    t = MockVamTransport()
    t.set_response("ui", {"ref": "ui_1", "value": "Mute all"})
    disp, queue = _make(t, policy=PolicyEngine())
    try:
        refused = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "", "current": "Normal", "value": "Mute all"},
        )
        allowed = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "Profile", "value": "Mute all"},
        )
    finally:
        await queue.aclose()
    assert not refused.ok
    assert refused.category == ErrorCategory.PERMISSION_DENIED.value
    assert "Mute all" in (refused.error or "")
    # The labelled set is refused as well.
    assert not allowed.ok and allowed.category == ErrorCategory.PERMISSION_DENIED.value


async def test_an_UNLABELLED_set_FROM_an_audio_state_is_refused_at_the_hub_too() -> None:
    # "Muted" -> "Normal" un-mutes, and "Normal" names nothing. The hub cannot see the
    # dropdown's choice list (the bridge reads all of it), but it can read `current`.
    t = MockVamTransport()
    disp, queue = _make(t, policy=PolicyEngine())
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "  ", "current": "Muted", "value": "Normal"},
        )
    finally:
        await queue.aclose()
    assert res.category == ErrorCategory.PERMISSION_DENIED.value
    assert not [f for f in t.sent_frames if f[0] == "ui"]  # refused before the wire


async def test_an_UNLABELLED_set_identified_by_its_ROW_reads_the_row_at_the_hub_too() -> None:
    # A dropdown identified by its `row` has no label, and the row is the only
    # NAME it has -- a dropdown in a "Volume" row is an audio control, whatever its choices say.
    t = MockVamTransport()
    disp, queue = _make(t, policy=PolicyEngine())
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "", "row": "Volume #1", "value": "High"},
        )
    finally:
        await queue.aclose()
    assert res.category == ErrorCategory.PERMISSION_DENIED.value
    assert not [f for f in t.sent_frames if f[0] == "ui"]  # refused before the wire
