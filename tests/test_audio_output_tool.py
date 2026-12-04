# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""PM-3a (D-048): audio OUTPUT state -- mute, unmute, volume, an audio device -- has ONE tool.

D-047: the MCP client is the gate, and a client gates whole tools (Claude Code by name only). So a
decision a user should make on its own -- "may an agent change my sound?" -- needs its own tool,
and no other tool may make the same change, or a client's setting on it could be walked around
through set_param. The server no longer refuses an unmute or a louder volume itself: the user's
setting on `vam_core_audio_output` is the rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_core_tools import _counting, _make, _run
from vam_mcp.annotations import tool_annotations
from vam_mcp.core_tools import CORE_TOOLS
from vam_mcp.errors import D011Category
from vam_mcp.operator_config import build_policy
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

TOOL = "vam_core_audio_output"
#: Refusal audit phase 4b: TOOL is a merged tool; the dispatcher sees its members.
PARAM = "vam_core_audio_param"
ACTION = "vam_core_audio_action"


def _rig() -> tuple[Any, Any, list[dict[str, object]]]:
    t = MockVamTransport()
    calls = _counting(t, "set_param", content={"value": 0.5, "ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    return disp, queue, calls


@pytest.mark.parametrize(
    ("storable", "param", "value"),
    [
        ("HeadAudioSource", "volume", 1.0),  # LOUDER: no server refusal, the client decides
        ("HeadAudioSource", "mute", False),  # UN-mute, likewise
        ("HeadAudioSource", "mute", True),
        ("plugin#0_VAMMoan", "Voice volume", 0.2),
    ],
)
async def test_the_audio_tool_changes_output_state(
    storable: str, param: str, value: object
) -> None:
    disp, queue, calls = _rig()
    args = {"atom": "Goth", "storable": storable, "param": param, "value": value}
    res = await _run(disp.dispatch("p", "c", PARAM, args), queue)
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["param"] == param and calls[0]["value"] == value


async def test_set_param_REFUSES_output_state_and_names_the_audio_tool() -> None:
    # One boundary, one tool: a client's "ask" on the audio tool must not be walked around.
    disp, queue, calls = _rig()
    args = {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume", "value": 1.0}
    res = await _run(disp.dispatch("p", "c", "vam_core_set_param", args), queue)
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert TOOL in (res.error or "") and calls == []


async def test_set_param_still_writes_a_VOLUME_morph() -> None:
    # "Breast Volume" is a morph on `geometry`, not sound: no redirect.
    disp, queue, calls = _rig()
    args = {"atom": "Goth", "storable": "geometry", "param": "Breast Volume", "value": 0.5}
    res = await _run(disp.dispatch("p", "c", "vam_core_set_param", args), queue)
    assert res.ok, res.error
    assert len(calls) == 1


async def test_the_audio_tool_refuses_what_is_NOT_output_state() -> None:
    disp, queue, calls = _rig()
    args = {"atom": "Goth", "storable": "HeadAudioSource", "param": "pitch", "value": 1.2}
    res = await _run(disp.dispatch("p", "c", PARAM, args), queue)
    assert not res.ok and res.category == D011Category.BAD_REQUEST.value
    assert "vam_core_set_param" in (res.error or "") and calls == []


async def test_a_storable_json_restore_cannot_carry_output_state() -> None:
    t = MockVamTransport()
    calls = _counting(t, "storable_json", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "HeadAudioSource",
        "mode": "restore",
        "json": {"id": "HeadAudioSource", "volume": "1"},
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and TOOL in (res.error or "") and calls == []


async def test_a_pose_cannot_carry_output_state() -> None:
    t = MockVamTransport()
    calls = _counting(t, "pose_apply", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "controllers": [],
        "params": [{"storable": "HeadAudioSource", "param": "mute", "value": False}],
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_pose_apply", args), queue)
    assert not res.ok and TOOL in (res.error or "") and calls == []


# Refusal audit phase 4 (#45, INFORM): a restore or pose that carries output state AND other keys
# applies the rest and says which audio keys it left to vam_core_audio_output. Only-audio stays a
# refusal (above): there is nothing else to do.


async def test_a_restore_with_one_audio_key_applies_the_rest_and_reports_it() -> None:
    t = MockVamTransport()
    calls = _counting(t, "storable_json", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "HeadAudioSource",
        "mode": "restore",
        "json": {"id": "HeadAudioSource", "pitch": "1.1", "volume": "1"},
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert res.ok, res.error
    assert len(calls) == 1
    assert calls[0]["json"] == {"id": "HeadAudioSource", "pitch": "1.1"}
    assert isinstance(res.content, dict)
    assert res.content["skippedAudioOutput"] == ["HeadAudioSource.volume"]
    assert TOOL in res.content["skippedAudioOutputNote"]


async def test_a_FAILED_restore_does_not_report_a_skip() -> None:
    t = MockVamTransport()

    async def handler(args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=False, content={"why": "x"}, error="restore failed", category="provider_error"
        )

    t.on_call("storable_json", handler)
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "HeadAudioSource",
        "mode": "restore",
        "json": {"id": "HeadAudioSource", "pitch": "1.1", "volume": "1"},
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok
    assert not (isinstance(res.content, dict) and "skippedAudioOutput" in res.content)


@pytest.mark.parametrize("extra", [{"ground": {}}, {"freeze": True}, {}])
async def test_a_pose_of_ONLY_audio_params_is_refused_whatever_else_it_says(
    extra: dict[str, Any],
) -> None:
    # Review of phase 4, minor 7: grounding or freezing alone is not "the rest of the pose".
    t = MockVamTransport()
    calls = _counting(t, "pose_apply", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "controllers": [],
        "params": [{"storable": "HeadAudioSource", "param": "mute", "value": False}],
        **extra,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_pose_apply", args), queue)
    assert not res.ok and calls == []


async def test_a_pose_with_one_audio_param_applies_the_rest_and_reports_it() -> None:
    t = MockVamTransport()
    calls = _counting(t, "pose_apply", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "controllers": [],
        "params": [
            {"storable": "HeadAudioSource", "param": "mute", "value": False},
            {"storable": "geometry", "param": "Breast Volume", "value": 0.4},
        ],
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_pose_apply", args), queue)
    assert res.ok, res.error
    assert len(calls) == 1
    sent = calls[0]["params"]
    assert isinstance(sent, list)
    assert [e["param"] for e in sent] == ["Breast Volume"]
    assert isinstance(res.content, dict)
    assert res.content["skippedAudioOutput"] == ["HeadAudioSource.mute"]


def test_it_is_published_and_hinted_so_a_careful_client_asks() -> None:
    from vam_mcp.router import hub_tool_definitions

    defs = {d.name: d for d in hub_tool_definitions()}
    tool = defs[TOOL]
    assert tool.input_schema["required"] == ["mode"]  # no OTHER argument every mode requires
    assert CORE_TOOLS[PARAM].wire_tool == CORE_TOOLS["vam_core_set_param"].wire_tool
    a = tool_annotations(tool, set(defs))
    # Destructive, so a careful client asks; not idempotent, since an action mode toggles.
    assert (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint) == (
        False,
        True,
        False,
        True,
    )


@pytest.mark.parametrize(
    "args",
    [
        {"storable": "HeadAudioSource", "param": "volume", "value": 1.0},  # neither atom nor scope
        {"atom": "Goth", "scope": "session", "storable": "S", "param": "volume", "value": 1.0},
        {"scope": "bogus", "storable": "HeadAudioSource", "param": "volume", "value": 1.0},
    ],
)
async def test_it_validates_atom_and_scope_exactly_as_set_param_does(args: dict[str, Any]) -> None:
    # Review I3: the bridge's ambiguity refusal must stay a backstop, not the check.
    from vam_mcp.core_tools import CoreToolError

    disp, queue, calls = _rig()
    try:
        for tool in ("vam_core_set_param", TOOL):
            with pytest.raises(CoreToolError):
                await disp.dispatch("p", "c", tool, dict(args))
    finally:
        await queue.aclose()
    assert calls == []


def test_every_tool_with_set_params_argument_shape_is_scope_checked() -> None:
    from vam_mcp.core_tools import _SCOPE_CAPABLE_TOOLS

    shape = set(CORE_TOOLS["vam_core_set_param"].required) | set(
        CORE_TOOLS["vam_core_set_param"].optional
    )
    same = {
        n
        for n, s in CORE_TOOLS.items()
        if "scope" in s.optional and set(s.required) | set(s.optional) == shape
    }
    assert same and same <= _SCOPE_CAPABLE_TOOLS, same - _SCOPE_CAPABLE_TOOLS


async def _restore(json_payload: dict[str, Any], **extra: Any) -> Any:
    t = MockVamTransport()
    calls = _counting(t, "storable_json", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "HeadAudioSource",
        "mode": "restore",
        "json": json_payload,
    }
    args.update(extra)
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    return res, calls


async def test_a_RESET_of_an_audio_storable_is_refused() -> None:
    # Review I4: resetMissing resets every key NOT given -- a volume and a mute included.
    res, calls = await _restore({"id": "HeadAudioSource", "pitch": "1"}, resetMissing=True)
    assert not res.ok and TOOL in (res.error or "") and calls == []


async def test_a_plain_restore_of_an_audio_storables_PITCH_still_works() -> None:
    res, calls = await _restore({"id": "HeadAudioSource", "pitch": "1"})
    assert res.ok, res.error
    assert len(calls) == 1


async def test_a_TRIGGER_whose_action_targets_output_state_is_refused() -> None:
    # Review I5(b): an agent could write a trigger that sets a volume, then fire it. Refusal audit
    # phase 4 tried allowing it (#47); the review showed the agent CAN fire it itself (a button
    # press, an atom moved into a CollisionTrigger, a playing Timeline), so it stays refused until
    # vam_core_audio_output can author triggers (phase 4b).
    trigger = {
        "id": "Trigger",
        "trigger": {
            "startActions": [
                {
                    "receiverAtom": "Goth",
                    "receiver": "HeadAudioSource",
                    "receiverTargetName": "volume",
                    "floatValue": "1",
                }
            ]
        },
    }
    t = MockVamTransport()
    calls = _counting(t, "storable_json", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {"atom": "Btn", "storable": "Trigger", "mode": "restore", "json": trigger}
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and TOOL in (res.error or "") and calls == []


async def test_a_BATCH_of_the_audio_tool_is_not_refused_as_a_non_audio_route() -> None:
    # Review M6: the batched path must pass the same flag as the single call.
    t = MockVamTransport()
    sent = _counting(t, "set_param", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    calls = [
        {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume", "value": v}
        for v in (0.2, 0.3)
    ]
    try:
        results = await disp.dispatch_batch("p", "c", PARAM, calls)
    finally:
        await queue.aclose()
    assert all(r.ok for r in results), [r.error for r in results]
    assert [c["value"] for c in sent] == [0.2, 0.3]


async def test_the_refusal_names_the_audio_tool_and_its_mode() -> None:
    # Review I6, then refusal audit phase 4b: the pointer names the mode that does it.
    disp, queue, _calls = _rig()
    args = {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume", "value": 1.0}
    res = await _run(disp.dispatch("p", "c", "vam_core_set_param", args), queue)
    assert "vam_core_audio_output (mode 'param')" in (res.error or "")


@pytest.mark.parametrize("target", [TOOL, "vam_core_install_package"])
async def test_vam_invoke_REFUSES_the_tools_a_client_gates_by_name(target: str) -> None:
    # PM-3 review I-1: a client rule on vam_core_audio_output (Claude Code gates by NAME only)
    # must not be walked around by calling it through vam_invoke.
    from vam_mcp.models import ProviderKind
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter, HubToolError

    disp, queue, calls = _rig()
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    router = HubRouter(disp, registry)
    args = {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume", "value": 1.0}
    try:
        with pytest.raises(HubToolError) as exc:
            await router.route("p", "c", "vam_invoke", {"name": target, "arguments": args})
    finally:
        await queue.aclose()
    assert "directly" in str(exc.value) and calls == []


def _plugin_store(t: MockVamTransport, current: dict[str, Any]) -> list[dict[str, Any]]:
    """storable_json on a mock: `get` answers with `current`; every RESTORE is recorded."""
    restores: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        if args.get("mode") == "get":
            return VamResponse(ok=True, content={"storable": args["storable"], "json": current})
        restores.append(args)
        return VamResponse(ok=True, content={"ok": True})

    t.on_call("storable_json", handler)
    return restores


@pytest.mark.parametrize("storable", ["plugin#0_MacGruber.LifeXXL", "HeadAudioSource"])
@pytest.mark.parametrize("reset", [True, "true", "1", "yes", 1])
async def test_a_RESET_of_a_storable_holding_output_state_is_refused(
    storable: str, reset: object
) -> None:
    # PM-3 review I-2: a plugin's volume is output state whatever its storable is called.
    # M-8: every spelling the bridge reads true. Refusal audit phase 4 (#48): only a storable
    # that HOLDS an output-state param (or is a sound storable) -- read first, not guessed.
    t = MockVamTransport()
    calls = _plugin_store(t, {"id": storable, "breathVolume": "0.5", "other": "1"})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": storable,
        "mode": "restore",
        "json": {"id": storable, "other": "1"},
        "resetMissing": reset,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and TOOL in (res.error or "") and calls == []


async def test_a_RESET_of_ANY_storable_holding_a_mute_is_refused() -> None:
    # Review of phase 4, I3: not only plugin# and sound storables -- a reset restores defaults,
    # and a mute's default is usually "not muted".
    t = MockVamTransport()
    calls = _plugin_store(t, {"id": "Trigger", "isMuted": "true", "label": "x"})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Btn",
        "storable": "Trigger",
        "mode": "restore",
        "json": {"id": "Trigger", "label": "y"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and TOOL in (res.error or "") and calls == []


async def test_a_RESET_after_audio_keys_were_taken_out_is_refused() -> None:
    # Review of phase 4, I3: splitting out `mute` and then resetting what was not given would
    # reset that mute -- the opposite of "left as it was".
    t = MockVamTransport()
    calls = _plugin_store(t, {"id": "Panel", "label": "x"})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Btn",
        "storable": "Panel",
        "mode": "restore",
        "json": {"id": "Panel", "label": "y", "mute": "false"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and TOOL in (res.error or "") and calls == []


async def test_the_reset_check_reads_a_SESSION_storable_by_its_scope() -> None:
    t = MockVamTransport()
    seen: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        seen.append(args)
        if args.get("mode") == "get":
            return VamResponse(ok=True, content={"json": {"id": "plugin#0_X", "speed": "1"}})
        return VamResponse(ok=True, content={"ok": True})

    t.on_call("storable_json", handler)
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "scope": "session",
        "storable": "plugin#0_X",
        "mode": "restore",
        "json": {"id": "plugin#0_X", "speed": "2"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert res.ok, res.error
    assert seen[0]["mode"] == "get" and seen[0]["scope"] == "session"


async def test_a_reset_check_that_RAISES_refuses() -> None:
    t = MockVamTransport()
    calls: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        if args.get("mode") == "get":
            raise ConnectionError("link dropped")
        calls.append(args)
        return VamResponse(ok=True, content={"ok": True})

    t.on_call("storable_json", handler)
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "plugin#0_X",
        "mode": "restore",
        "json": {"id": "plugin#0_X", "speed": "2"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and calls == []


async def test_a_RESET_of_a_plugin_with_no_sound_settings_goes_ahead() -> None:
    # Refusal audit phase 4 (#48): "reset Embody's settings to defaults" -- no volume, no mute.
    t = MockVamTransport()
    calls = _plugin_store(t, {"id": "plugin#0_Embody", "speed": "1", "enabled": "true"})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "plugin#0_Embody",
        "mode": "restore",
        "json": {"id": "plugin#0_Embody", "speed": "2"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert res.ok, res.error
    assert len(calls) == 1


async def test_a_RESET_of_a_plugin_whose_settings_cannot_be_read_is_refused() -> None:
    # Fail closed: without its keys, a reset might restore a volume nobody can see.
    t = MockVamTransport()
    calls: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        if args.get("mode") == "get":
            return VamResponse(ok=False, error="no such storable", category="not_found")
        calls.append(args)
        return VamResponse(ok=True, content={"ok": True})

    t.on_call("storable_json", handler)
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "plugin#0_Embody",
        "mode": "restore",
        "json": {"id": "plugin#0_Embody", "speed": "2"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and calls == []


async def test_ui_set_choosing_an_output_state_VALUE_in_a_labelled_popup_is_refused() -> None:
    # PM-3 review I-3: a trigger editor's "Receiver Target" popup set to `volume`, then the trigger
    # fired, changes output state without the audio tool. The CHOICE is read too.
    t = MockVamTransport()
    calls = _counting(t, "ui", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    try:
        refused = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "Receiver Target", "value": "volume"},
        )
        fine = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "Receiver Target", "value": "pitch"},
        )
    finally:
        await queue.aclose()
    assert not refused.ok and TOOL in (refused.error or "")
    assert fine.ok, fine.error
    assert len(calls) == 1


# --- Refusal audit phase 4 (#49): UI labels are matched by WORD, not substring -----------------
# One label list (tests/fixtures/ui_audio_labels.json) that the bridge's suite reads too, so the
# two guards cannot classify a label differently.

_LABELS = json.loads(
    (Path(__file__).parent / "fixtures" / "ui_audio_labels.json").read_text(encoding="utf-8")
)["labels"]


@pytest.mark.parametrize(("label", "matched"), sorted(_LABELS.items()))
def test_ui_audio_labels_match_the_shared_corpus(label: str, matched: str | None) -> None:
    from vam_mcp.core_tools import _ui_audio_state_match

    assert _ui_audio_state_match(label) == matched


# --- Refusal audit phase 4b: the audio tool has a mode for every way VaM changes output state ---
# #46/#50: an output-state ACTION ("Unmute"), BINDING ("Toggle Mute"), RAMP or UI control had no
# route at all; each is a mode of the one gated tool. A call says which (pre-release cleanup A,
# D3): none is a default.


def test_a_call_names_its_mode() -> None:
    from vam_mcp.tools.merges import resolve

    volume = {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume"}
    found = resolve(TOOL, {"mode": "param", **volume})
    assert found is not None and (found.member, found.arguments) == (PARAM, volume)
    found = resolve(TOOL, {"mode": "action", "storable": "HeadAudioSource", "action": "Unmute"})
    assert found is not None and found.member == ACTION


@pytest.mark.parametrize("mode", [{}, {"mode": None}])
def test_a_call_without_a_mode_is_refused(mode: dict[str, Any]) -> None:
    from vam_mcp.tools.merges import ModeError, dispatched, resolve

    args = {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume", "value": 1.0, **mode}
    with pytest.raises(ModeError, match="'mode' must be one of: param, action, binding"):
        resolve(TOOL, args)
    assert dispatched(TOOL, args) == (TOOL, args)  # and it stands for no member


def test_an_unknown_mode_is_still_refused() -> None:
    from vam_mcp.tools.merges import ModeError, resolve

    with pytest.raises(ModeError):
        resolve(TOOL, {"mode": "blast", "storable": "HeadAudioSource"})


def test_the_published_tool_requires_a_mode_and_claims_no_default() -> None:
    from vam_mcp.router import hub_tool_definitions

    tool = next(d for d in hub_tool_definitions() if d.name == TOOL)
    assert tool.input_schema["required"] == ["mode"]
    mode = tool.input_schema["properties"]["mode"]
    assert {"param", "action"} <= set(mode["enum"])
    for text in (tool.description, mode["description"]):
        assert "default" not in text.lower() and "omit" not in text.lower(), text


async def test_the_action_mode_fires_an_output_state_action() -> None:
    t = MockVamTransport()
    calls = _counting(t, "invoke_action", content={"invoked": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {"atom": "Goth", "storable": "HeadAudioSource", "action": "Unmute"}
    res = await _run(disp.dispatch("p", "c", ACTION, args), queue)
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["action"] == "Unmute"


async def test_the_action_mode_refuses_an_action_that_is_not_output_state() -> None:
    t = MockVamTransport()
    calls = _counting(t, "invoke_action", content={"invoked": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {"atom": "Goth", "storable": "HeadAudioSource", "action": "PlayNow"}
    res = await _run(disp.dispatch("p", "c", ACTION, args), queue)
    assert not res.ok and "vam_core_invoke_action" in (res.error or "") and calls == []


async def test_invoke_action_points_an_output_state_action_at_the_action_mode() -> None:
    t = MockVamTransport()
    calls = _counting(t, "invoke_action", content={"invoked": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {"atom": "Goth", "storable": "HeadAudioSource", "action": "Unmute"}
    res = await _run(disp.dispatch("p", "c", "vam_core_invoke_action", args), queue)
    assert not res.ok and calls == []
    assert "vam_core_audio_output (mode 'action')" in (res.error or "")


# --- Phase 4b step 3: binding, ui and click modes (#50, #49 UI-only sound controls) -------------

BINDING = "vam_core_audio_binding"
UI_SET = "vam_core_audio_ui"
UI_CLICK = "vam_core_audio_click"


async def _route(name: str, args: dict[str, Any], wire: str) -> tuple[Any, list[dict[str, object]]]:
    t = MockVamTransport()
    calls = _counting(t, wire, content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    res = await _run(disp.dispatch("p", "c", name, args), queue)
    return res, calls


async def test_the_binding_mode_runs_a_sound_command_without_the_block_flag() -> None:
    args = {"atom": "Goth", "storable": "plugin#0_Moan", "name": "Volume Up"}
    res, calls = await _route(BINDING, args, "bindings")
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["name"] == "Volume Up"
    assert not calls[0].get("blockAudioOutput")


async def test_the_binding_mode_refuses_a_command_that_is_not_sound() -> None:
    args = {"atom": "Goth", "storable": "plugin#0_Moan", "name": "Next Pose"}
    res, calls = await _route(BINDING, args, "bindings")
    assert not res.ok and "vam_core_invoke_binding" in (res.error or "") and calls == []


async def test_invoke_binding_points_a_sound_command_at_the_binding_mode() -> None:
    args = {"atom": "Goth", "storable": "plugin#0_Moan", "name": "Toggle Mute"}
    res, calls = await _route("vam_core_invoke_binding", args, "bindings")
    assert not res.ok and calls == []
    assert "vam_core_audio_output (mode 'binding')" in (res.error or "")


async def test_the_ui_mode_sets_a_sound_control_without_the_block_flag() -> None:
    args = {"ref": "ui_1", "label": "Breath Volume", "value": 0.3}
    res, calls = await _route(UI_SET, args, "ui")
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["mode"] == "set"
    assert not calls[0].get("blockAudioOutput")


async def test_the_ui_mode_refuses_a_control_that_is_not_sound() -> None:
    args = {"ref": "ui_1", "label": "Breast Volume", "value": 0.3}
    res, calls = await _route(UI_SET, args, "ui")
    assert not res.ok and "vam_core_ui_set" in (res.error or "") and calls == []


async def test_the_click_mode_presses_a_sound_button() -> None:
    args = {"ref": "ui_2", "label": "Mute All"}
    res, calls = await _route(UI_CLICK, args, "ui")
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["mode"] == "click"


async def test_ui_set_points_a_sound_control_at_the_ui_mode() -> None:
    args = {"ref": "ui_1", "label": "Master Volume", "value": 0.3}
    res, calls = await _route("vam_core_ui_set", args, "ui")
    assert not res.ok and calls == []
    assert "vam_core_audio_output (mode 'ui')" in (res.error or "")


async def test_ui_click_points_a_sound_button_at_the_click_mode() -> None:
    args = {"ref": "ui_2", "label": "Mute All"}
    res, calls = await _route("vam_core_ui_click", args, "ui")
    assert not res.ok and calls == []
    assert "vam_core_audio_output (mode 'click')" in (res.error or "")


# --- Phase 4b step 4: ramp mode (#46: "fade the music out over 3 seconds") ----------------------

RAMP = "vam_core_audio_ramp"
_FADE = {
    "atom": "Goth",
    "storable": "HeadAudioSource",
    "param": "volume",
    "profile": {"kind": "keyframes", "points": [{"t": 0, "v": 0}, {"t": 3, "v": -0.5}]},
}


async def test_the_ramp_mode_starts_a_volume_ramp() -> None:
    res, calls = await _route(RAMP, dict(_FADE), "motion")
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["mode"] == "start" and calls[0]["param"] == "volume"


async def test_the_ramp_mode_refuses_a_param_that_is_not_sound() -> None:
    args = {**_FADE, "storable": "geometry", "param": "Breast Volume"}
    res, calls = await _route(RAMP, args, "motion")
    assert not res.ok and "vam_core_motion" in (res.error or "") and calls == []


async def test_motion_points_a_volume_ramp_at_the_ramp_mode() -> None:
    res, calls = await _route("vam_core_motion", {**_FADE, "mode": "start"}, "motion")
    assert not res.ok and calls == []
    assert "vam_core_audio_output (mode 'ramp')" in (res.error or "")


# --- Phase 4b step 5: trigger mode (#47's route) ------------------------------------------------

TRIGGER = "vam_core_audio_trigger"
_SOUND_TRIGGER = {
    "trigger": {
        "startActions": [
            {
                "receiverAtom": "Goth",
                "receiver": "HeadAudioSource",
                "receiverTargetName": "volume",
                "floatValue": "0.2",
            }
        ]
    }
}


async def test_the_trigger_mode_writes_a_trigger_aimed_at_sound() -> None:
    args = {"atom": "Btn", "storable": "Trigger", "json": dict(_SOUND_TRIGGER)}
    res, calls = await _route(TRIGGER, args, "storable_json")
    assert res.ok, res.error
    assert len(calls) == 1 and calls[0]["mode"] == "restore"


async def test_the_trigger_mode_refuses_a_restore_with_no_sound_trigger() -> None:
    args = {"atom": "Btn", "storable": "Trigger", "json": {"label": "x"}}
    res, calls = await _route(TRIGGER, args, "storable_json")
    assert not res.ok and "vam_core_storable_json" in (res.error or "") and calls == []


async def test_storable_json_points_a_sound_trigger_at_the_trigger_mode() -> None:
    args = {"atom": "Btn", "storable": "Trigger", "mode": "restore", "json": dict(_SOUND_TRIGGER)}
    res, calls = await _route("vam_core_storable_json", args, "storable_json")
    assert not res.ok and calls == []
    assert "vam_core_audio_output (mode 'trigger')" in (res.error or "")


# --- Review of phase 4b ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("member", "args"),
    [
        (UI_SET, {"ref": "ui_1", "label": "Any Setting", "value": 1, "current": "mute"}),
        (UI_SET, {"ref": "ui_1", "label": "Any Setting", "value": "mute"}),
        (UI_CLICK, {"ref": "ui_2", "label": "Delete All", "row": "volume", "confirm": True}),
    ],
)
async def test_a_decoy_argument_does_not_make_a_control_sound(
    member: str, args: dict[str, Any]
) -> None:
    # Review I1: only the control's own LABEL says what it is; a decoy field must not launder
    # an ordinary set or click through the audio tool.
    res, calls = await _route(member, args, "ui")
    assert not res.ok and calls == []


async def test_an_unlabelled_dropdown_is_judged_by_the_bridge() -> None:
    # Review I3: the hub cannot see a dropdown's choices; the bridge can, so the hub passes it
    # on with requireAudioOutput and the bridge decides.
    args = {"ref": "ui_1", "label": "", "current": "Normal", "value": "Low"}
    res, calls = await _route(UI_SET, args, "ui")
    assert res.ok, res.error
    assert calls[0]["requireAudioOutput"] is True


async def test_the_ui_and_click_modes_always_ask_the_bridge_to_check() -> None:
    res, calls = await _route(UI_CLICK, {"ref": "ui_2", "label": "Mute All"}, "ui")
    assert res.ok, res.error
    assert calls[0]["requireAudioOutput"] is True


@pytest.mark.parametrize(
    "payload",
    [
        # One decoy action node outside any action list.
        {"plugins": {"plugin#0": "X.Y.1:/a.cs"}, "x": {"receiverTargetName": "mute"}},
        # Inside a trigger, but not in its action lists.
        {"trigger": {"startActions": [], "decoy": {"receiverTargetName": "mute"}}},
    ],
)
async def test_the_trigger_mode_takes_only_a_trigger(payload: dict[str, Any]) -> None:
    # Review I2: the trigger mode must not be a general restore.
    args = {"atom": "Btn", "storable": "PluginManager", "json": payload}
    res, calls = await _route(TRIGGER, args, "storable_json")
    assert not res.ok and calls == []


async def test_a_ramp_does_not_put_the_volume_back_unless_asked() -> None:
    # Review minor 4: motion's restore defaults to true, which raises a faded volume back.
    res, calls = await _route(RAMP, dict(_FADE), "motion")
    assert res.ok, res.error
    assert calls[0]["restore"] is False


async def test_the_action_mode_passes_a_value() -> None:
    args = {"atom": "Goth", "storable": "HeadAudioSource", "action": "Mute", "value": "true"}
    res, calls = await _route(ACTION, args, "invoke_action")
    assert res.ok, res.error
    assert calls[0]["value"] == "true"


def test_every_audio_mode_is_open_world_like_the_plugin_code_it_reaches() -> None:
    from vam_mcp.router import hub_tool_definitions

    defs = {d.name: d for d in hub_tool_definitions()}
    a = tool_annotations(defs[TOOL], set(defs))
    assert a.open_world_hint is True


def test_the_ramp_modes_restore_text_says_its_own_default() -> None:
    from vam_mcp.tools.audio import _AUDIO_RAMP_SCHEMA

    text = _AUDIO_RAMP_SCHEMA["properties"]["restore"]["description"]
    assert "default false" in text and "default true" not in text


async def test_the_trigger_mode_refuses_a_real_sound_trigger_with_a_smuggled_key() -> None:
    # Review of phase 4b, I2 (sweep survivor): a genuine sound trigger must not carry a
    # PluginManager's `plugins` (or any non-trigger key) through the audio tool.
    payload = {**_SOUND_TRIGGER, "plugins": {"plugin#0": "X.Y.1:/a.cs"}}
    args = {"atom": "Btn", "storable": "PluginManager", "json": payload}
    res, calls = await _route(TRIGGER, args, "storable_json")
    assert not res.ok and "'plugins' is not a trigger" in (res.error or "") and calls == []


async def test_the_resetMissing_refusal_names_the_mode_and_following_it_works() -> None:
    # Pre-release cleanup A, Task 5 (Task 2 m1): with audio_output's default mode gone, a pointer
    # that names the tool but no mode sends the agent into a second refusal. It says the mode, and
    # that mode, given to the tool, does the change the refusal sent the agent to make.
    t = MockVamTransport()
    store = _plugin_store(t, {"id": "HeadAudioSource", "volume": "0.5", "pitch": "1"})
    writes = _counting(t, "set_param", content={"value": 0.3, "ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "HeadAudioSource",
        "mode": "restore",
        "json": {"id": "HeadAudioSource", "pitch": "1"},
        "resetMissing": True,
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert not res.ok and store == []
    assert f"{TOOL} (mode 'param')" in (res.error or "")

    disp, queue = _make(t, policy=build_policy({}))  # _run closes a queue when its call ends
    followed = await _run(
        disp.dispatch(
            "p",
            "c",
            PARAM,
            {"atom": "Goth", "storable": "HeadAudioSource", "param": "volume", "value": 0.3},
        ),
        queue,
    )
    assert followed.ok, followed.error
    assert len(writes) == 1 and writes[0]["param"] == "volume"


async def test_the_skipped_audio_note_names_the_mode() -> None:
    t = MockVamTransport()
    _counting(t, "storable_json", content={"ok": True})
    disp, queue = _make(t, policy=build_policy({}))
    args = {
        "atom": "Goth",
        "storable": "HeadAudioSource",
        "mode": "restore",
        "json": {"id": "HeadAudioSource", "pitch": "1.1", "volume": "1"},
    }
    res = await _run(disp.dispatch("p", "c", "vam_core_storable_json", args), queue)
    assert isinstance(res.content, dict)
    assert f"{TOOL} (mode 'param')" in res.content["skippedAudioOutputNote"]
