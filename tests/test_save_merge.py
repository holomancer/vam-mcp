"""vam_core_save (pre-launch spec 6b, Task 10 step 9): persist the live state to a file.

One merged tool over save_scene (mode scene: the whole scene to a path you name) and save_look
(mode look: one atom's appearance, or another preset kind, as a .vap under a NAME; VaM picks the
folder). Both write a file that does not exist yet, never overwrite, and share their hints.
checkpoint stays separate: it deletes the oldest restore points, so it is destructive. Every mode
must send the bridge exactly the frame its old tool sent, keep save_scene's path scoping, take the
lease, and be refused by a batch.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import CoreToolError, unpublished_refusal
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools.merges import MERGES
from vam_mcp.transport import VamResponse

C = "vam_core_"
SAVE = C + "save"

#: A throwaway VaM root: build_hub would otherwise take the DETECTED install's write scope (None
#: on CI, the user's real Saves/ locally) -- the lesson of step 8's review, C-1.
_ROOT = Path(tempfile.mkdtemp(prefix="vam_save_merge_"))
(_ROOT / "Saves" / "scene").mkdir(parents=True, exist_ok=True)
# Review of step 9 (M-3): removed when the test process ends, not left in %TEMP%.
atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)

#: mode -> (old tool, its wire op, a valid call's arguments, minus mode)
CALLS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "scene": (C + "save_scene", "save_scene", {"path": "Saves/scene/probe-saved.json"}),
    "look": (
        C + "save_look",
        "save_look",
        {"atom": "Person", "name": "ProbeLook", "kind": "appearance", "thumbnail": False},
    ),
}


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"saved": "true", "path": args.get("path", "")})

    for _old, op, _a in CALLS.values():
        t.on_call(op, ok)
    return build_hub(t, env={}, write_scope=WriteScope(_ROOT)), t


def _frames(t: MockVamTransport, op: str) -> list[Any]:
    return [f for f in t.sent_frames if f[0] == op]


def test_save_is_published_with_scene_and_look_and_its_members_are_not() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    assert SAVE in defs
    assert not {old for old, _op, _a in CALLS.values()} & set(defs)
    schema = defs[SAVE].input_schema
    assert schema["properties"]["mode"]["enum"] == list(CALLS)
    assert schema["required"] == ["mode"]
    assert schema["properties"]["path"]["description"].startswith("(mode scene)")
    assert schema["properties"]["name"]["description"].startswith("(mode look)")
    assert C + "checkpoint" in defs  # destructive (prunes restore points): stays its own tool


def test_the_merge_is_declared() -> None:
    assert dict(MERGES[SAVE].modes) == {m: old for m, (old, _op, _a) in CALLS.items()}


@pytest.mark.parametrize("mode", list(CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, op, args = CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", SAVE, {"mode": mode, **args})
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert _frames(t, op) and _frames(t, op) == _frames(t2, op)


@pytest.mark.parametrize(
    ("mode", "extra"), [("scene", {"name": "X"}), ("look", {"path": "Saves/scene/x.json"})]
)
async def test_an_argument_of_the_other_mode_is_refused_before_vam(
    mode: str, extra: dict[str, Any]
) -> None:
    _old, _op, args = CALLS[mode]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", SAVE, {"mode": mode, **args, **extra})
    assert err.value.category == "bad_request" and f"'{mode}'" in str(err.value)
    assert t.sent_frames == []


async def test_mode_scene_keeps_its_path_scoping() -> None:
    hub, t = _hub()
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned(
            "p", "c", SAVE, {"mode": "scene", "path": "C:/Windows/evil.json"}
        )
    assert "escapes the writable scope" in str(err.value), str(err.value)
    assert t.sent_frames == []


@pytest.mark.parametrize("old", sorted({old for old, _op, _a in CALLS.values()}))
async def test_a_members_own_name_is_refused(old: str) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, {"name": "X", "path": "Saves/x.json"})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


async def test_each_mode_classifies_for_the_lease_as_its_old_tool_did() -> None:
    # Both are state-changing reads: they write a file another session would see.
    hub, _t = _hub()
    needs = hub.router._needs_lease
    for mode, (old, _op, args) in CALLS.items():
        assert needs(old, args) is True, mode
        assert needs(SAVE, {"mode": mode, **args}) is True, mode
        assert needs("vam_invoke", {"name": SAVE, "arguments": {"mode": mode, **args}}) is True


@pytest.mark.parametrize("mode", list(CALLS))
async def test_a_batch_refuses_save_naming_the_merged_tool(mode: str) -> None:
    # Review of step 9 (M-4): both modes, not only look.
    old, _op, args = CALLS[mode]
    hub, _t = _hub()
    ops = [{"tool": SAVE, "arguments": {"mode": mode, **args}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert SAVE in str(err.value) and old not in str(err.value)


async def test_a_bridge_refusal_names_the_merged_tool_and_mode() -> None:
    for mode, message in (
        ("scene", "save_scene: refusing to overwrite an existing file"),
        ("look", "save_look: a preset with that name already exists"),
    ):
        _old, op, args = CALLS[mode]
        t = MockVamTransport()

        async def refuse(_args: dict[str, Any], message: str = message) -> VamResponse:
            return VamResponse(ok=False, content=None, error=message, category="bad_request")

        t.on_call(op, refuse)
        hub = build_hub(t, env={}, write_scope=WriteScope(_ROOT))
        with pytest.raises(HubToolError) as err:
            await hub.router.route_scanned("p", "c", SAVE, {"mode": mode, **args})
        assert str(err.value).startswith(f"{SAVE} (mode '{mode}')"), str(err.value)


def test_the_description_keeps_what_each_old_tool_promised() -> None:
    text = {d.name: d for d in hub_tool_definitions()}[SAVE].description
    first = text.split(". ", 1)[0].lower()
    assert "scene" in first and "look" in first
    # scene: loadable with load_scene; never overwrites (overwrite_scene does); checkpoint is a
    # throwaway undo point; a dropped storable means an INCOMPLETE file.
    assert "vam_core_load_scene" in text and "vam_core_overwrite_scene" in text
    assert "vam_core_checkpoint" in text and "droppedStorables" in text
    # look: a NAME not a path, re-applied with apply_preset, the thumbnail is the CURRENT view.
    assert "NAME" in text and "vam_core_apply_preset" in text and "thumbnail" in text
    # G-027: a save runs plugins' save hooks (a checkpoint does not); and the look's thumbnail is
    # captured NOW, so the person must be framed first (both dropped in the first draft).
    assert "save hooks" in text and "FRAME THE PERSON FIRST" in text
    # Review of step 9: look saves ANY preset kind, not only a look (M-1); what overwrite_scene
    # replaces is said (M-2).
    assert "any preset kind" in text and "vam_core_overwrite_scene replaces a file" in text
