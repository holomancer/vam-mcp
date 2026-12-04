# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Is EVERY path to an audio target `audio_gated` -- and, since D-048, does each one route audio
OUTPUT state to `vam_core_audio_output`?

D-048 (2026-11-15) SUPERSEDES points 2-4 below: the target-deny's audio rule, the AUDIO-class arm
for audio targets and D-029's direction check are gone. Audio output state (mute, unmute, volume, a
device) is written ONLY by `vam_core_audio_output`; every other gated route refuses it with a
pointer, and the user's MCP client gates the audio tool. Point 1 (every free-target writer is
gated) still holds, and now matters more: a gated route is one that can refuse.

(History, P3-45:)

The clause is precise: "establish -- by reading the tool table, not by assuming -- whether every
path to the audio master is `audio_gated`. If it is, the target-deny can hand direction policy to
`gate_audio`; if it is not, the gap is closed FIRST or the deny stays and D-029's volume-reduction
allowance is recorded as not-yet-reachable."

READING THE TABLE ANSWERED IT, AND CORRECTED THE PARTIAL THAT ASKED THE QUESTION.

1. EVERY PATH THAT CAN NAME AN AUDIO TARGET IS GATED. `gate_audio` keys on a (storable, param)
   pair, so a tool can only reach an arbitrary audio target if BOTH halves come from the caller.
   Exactly three core tools do -- `set_param`, `invoke_action` and (P1-14 b) `motion`, whose
   float-param drive names a free target -- and all three declare `audio_gated=True`. The
   other twelve writers pin their param to a LITERAL tool token
   ("wear_item", "add_atom", "transform", ...), so their target can never be
   ("HeadAudioSource", "volume"). The irreversible ops carry NO target at all. The generic `invoke`
   path gates any non-read call with a keyable target and fails an opaque plugin target closed to
   the AUDIO class. That is computed below rather than listed, so a future tool that can name an
   arbitrary target and forgets the flag fails this test.

2. THE PARTIAL NAMED THE WRONG LAYER, and measuring found it. It recorded that "a provable
   REDUCTION is still refused end to end" BECAUSE OF the target-deny. The deny fires on `unmute`,
   on a param literally named `mastervolume`, and on `volume` when the STORABLE contains "master" --
   and on nothing else. It never touches an ordinary per-source volume.

   (Historical: at the time, an "arm" gate refused a per-source volume; the arm was removed on
   2026-11-15, and audio output state now goes only through vam_core_audio_output.) The point
   stands -- the remainder insisted on reading rather than assuming.

3. SO THE CLAUSE'S CONDITION HOLDS, AND ACTING ON IT WOULD STILL BUY NOTHING. Every path that can
   name an audio target is gated (point 1), so the deny COULD hand direction policy to
   `gate_audio`. But the deny runs FIRST, and P3-43 established VaM has no master volume at all:
   no "Master Volume"/"MasterVolume" literal in Assembly-CSharp, no public audio member on
   `UserPreferences`. The master D-029 protects is the OS/DEVICE level -- the user's own mute and
   disabled devices -- which no VaM storable can reach.

   D-029's volume-reduction allowance is therefore recorded as NOT-YET-REACHABLE, as the clause's
   second branch anticipated -- but for a better reason than it guessed: not because a deny blocks
   a reachable master, because there is no master in VaM to reduce. The only way to reach that
   branch is a THIRD-PARTY plugin inventing a master-named param, which is precisely the case the
   deny should keep refusing. THE DENY STAYS. `unmute` is not moot under any reading -- D-029 hard-
   blocks it forever, armed or not.

4. AND A PER-SOURCE VOLUME MOVES FREELY ONCE THE OPERATOR ARMS AUDIO, in either direction. That is
   correct rather than a hole: turning one Person's voice up cannot exceed the user's own OS
   volume, which is the output state the rule protects. The direction check exists for the master.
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
from vam_mcp.errors import D011Category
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


# --- 1. the clause's actual question, answered FROM THE TABLE ------------------------------------


def test_every_tool_that_can_NAME_an_arbitrary_target_is_audio_gated() -> None:
    """The acceptance criterion, derived rather than listed.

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
    # P1-14 (b): the motion driver can drive ANY float param, so it is a free-target writer too --
    # caught by this test on first commit, and gated rather than exempted.
    # PM-3a (D-048): the audio output tool names a free target too, and is gated (it must refuse
    # anything that is not output state).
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
    # what they can address: a scene path, a checkpoint, an atom uid, a package. None is a
    # (storable, param) pair, so none can express an audio write. (A scene it LOADS may of course
    # contain audio -- that is content, governed by the destructive two-call flow, not a targeted
    # audio write.)
    for name, spec in IRREVERSIBLE_OPS.items():
        assert "storable" not in spec.required, name
        assert "param" not in spec.required, name


# --- 2. what the deny ACTUALLY refuses (the partial's claim, measured) ----------------------------


def test_a_PER_SOURCE_volume_is_NOT_target_denied() -> None:
    # THE CORRECTION. The partial attributed the refusal of a per-source volume to the target-deny.
    # The deny never fires on one at all. (At the time an arm gate stopped it; since D-048 the
    # routing in section 3 below does: set_param refuses it with a pointer to the audio tool.)
    deny = TargetDenyList()
    assert deny.denies(WriteTarget(storable="HeadAudioSource", param="volume")) is None
    assert deny.denies(WriteTarget(storable="Person#HeadAudioSource", param="Volume")) is None
    assert deny.denies(WriteTarget(storable="plugin#0_VAMMoan", param="Voice volume")) is None


def test_the_deny_no_longer_refuses_audio_at_all() -> None:
    # D-048: routing replaced the audio rule in the deny; nothing audio-shaped is denied there.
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
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert "vam_core_audio_output" in (res.error or "")
    assert sent == []


async def test_the_audio_tool_moves_a_volume_BOTH_ways_with_no_arm() -> None:
    # The client gates the tool; the server neither arms nor checks direction (D-048).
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


# --- 4. scope-based addressing cannot bypass any of the above (P4-27 follow-up) -------------------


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
    """The bridge refused VaM's audio-clip registry by KIND only while D-038's block was on. That
    was a PLAYBACK block, and playback is an ordinary control, so the hub no longer sends it."""
    t = MockVamTransport()
    t.set_response("invoke_action", {"invoked": True})
    disp, queue = _make(t, policy=PolicyEngine())
    args = {"atom": "P", "storable": "plugin#0_Talker", "action": "Say", "value": "hi.wav"}
    res = await _run(disp.invoke("p", "c", "vam_core_invoke_action", args), queue)
    assert res.ok, res.error
    assert "blockAudioOutput" not in t.sent_frames[-1][1]


async def test_an_UNLABELLED_dropdown_set_is_guarded_by_the_CHOICE() -> None:
    # G-021 loose end: ui_set may now set a dropdown with label "" (identified by `current`). The
    # hub's audio guard read only `label`, so a "Mute all" choice would have passed this layer.
    # With no label, it reads the value being chosen; a labelled set still reads its label.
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
    assert refused.category == D011Category.PERMISSION_DENIED.value
    assert "Mute all" in (refused.error or "")
    # PM-3 review I-3: a LABELLED set now reads its choice too (a trigger editor's popup set to an
    # output-state target), so this is refused as well.
    assert not allowed.ok and allowed.category == D011Category.PERMISSION_DENIED.value


async def test_an_UNLABELLED_set_FROM_an_audio_state_is_refused_at_the_hub_too() -> None:
    # Review I1: "Muted" -> "Normal" un-mutes, and "Normal" names nothing. The hub cannot see the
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
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert not [f for f in t.sent_frames if f[0] == "ui"]  # refused before the wire


async def test_an_UNLABELLED_set_identified_by_its_ROW_reads_the_row_at_the_hub_too() -> None:
    # G-026 review I1: a dropdown identified by its `row` has no label, and the row is the only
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
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert not [f for f in t.sent_frames if f[0] == "ui"]  # refused before the wire
