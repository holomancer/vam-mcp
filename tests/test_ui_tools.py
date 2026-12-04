# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The five UI tools share one wire op, so the MODE must be pinned by the table."""

from __future__ import annotations

from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.budget import MAX_DESCRIPTION_CHARS
from vam_mcp.core_tools import (
    _CONTENT_SCOPED,
    _PATH_SCOPED,
    _UI_AUDIO_GUARDED_TOOLS,
    CORE_TOOLS,
    CoreDispatcher,
    CoreToolError,
    _ui_audio_state_match,
    batch_read_rejection,
    batchable_core_reads,
    core_tool_definitions,
    validate_args,
)
from vam_mcp.errors import D011Category, OpClass
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.tools.ui import _UI_ACTIVATE_SCHEMA, _UI_TREE_SCHEMA
from vam_mcp.transport import VamResponse

NOW = 1000.0


def _core_description(name: str) -> str:
    """The PUBLISHED description for one core tool -- read from `core_tool_definitions()`, the same
    list the server hands a client, so a test cannot pass against a description nobody ships."""
    for definition in core_tool_definitions():
        if definition.name == name:
            return definition.description
    raise AssertionError(f"{name} is not published")


UI_TOOLS = {
    "vam_core_ui_tree": "tree",
    "vam_core_ui_activate": "activate",
    "vam_core_ui_close": "close",
    "vam_core_ui_click": "click",
    "vam_core_ui_set": "set",
}


@pytest.mark.parametrize(("name", "mode"), sorted(UI_TOOLS.items()))
def test_each_ui_tool_PINS_its_mode_so_a_caller_cannot_choose(name: str, mode: str) -> None:
    # If mode were a caller argument, one tool could impersonate another and the permission
    # class on the table would mean nothing.
    spec = CORE_TOOLS[name]
    assert spec.wire_tool == "ui"
    assert spec.fixed_args["mode"] == mode
    assert "mode" not in spec.required
    assert "mode" not in spec.optional


def test_ui_file_is_its_own_wire_op_and_takes_mode_like_every_tool() -> None:
    # Argument rename (2026-11-19): as `ui` mode `file` it needed a SECOND selector (`action`);
    # its own op frees `mode` for the operation, the name every other tool uses for it.
    spec = CORE_TOOLS["vam_core_ui_file"]
    assert spec.wire_tool == "ui_file"
    assert dict(spec.fixed_args) == {}
    assert spec.required == ("mode",)


def _definitions() -> list[Any]:
    return core_tool_definitions()


def test_reads_do_not_write_and_actions_do() -> None:
    assert CORE_TOOLS["vam_core_ui_tree"].writes is False
    assert CORE_TOOLS["vam_core_ui_activate"].writes is False
    assert CORE_TOOLS["vam_core_ui_close"].writes is False
    for name in ("vam_core_ui_click", "vam_core_ui_set", "vam_core_ui_file"):
        assert CORE_TOOLS[name].writes is True, name


def test_click_requires_the_recorded_label_not_just_a_ref() -> None:
    # The label is half the ref's identity -- it is what catches a recycled widget. Making it
    # optional would quietly reintroduce the bug the design exists to prevent.
    assert "label" in CORE_TOOLS["vam_core_ui_click"].required


def test_set_requires_the_recorded_label_too() -> None:
    # 'set' reuses click's exact recycling guard (ValidateUiActionTarget), so it needs the same
    # protection -- a widget uncriticisable for click is uncriticisable for set for the same
    # reason.
    assert "label" in CORE_TOOLS["vam_core_ui_set"].required


def test_declared_permission_matches_the_design_table() -> None:
    # tree/activate: read. click/set/file: mutate (write) -- destructive-looking widgets escalate
    # per-call via 'confirm', not via a whole-tool destructive class.
    assert CORE_TOOLS["vam_core_ui_tree"].declared is PermissionClass.READ
    assert CORE_TOOLS["vam_core_ui_activate"].declared is PermissionClass.READ
    assert CORE_TOOLS["vam_core_ui_close"].declared is PermissionClass.READ
    for name in ("vam_core_ui_click", "vam_core_ui_set", "vam_core_ui_file"):
        assert CORE_TOOLS[name].declared is PermissionClass.MUTATE, name


def test_activate_is_read_class_not_slow() -> None:
    # The bridge method returns as soon as SetActiveUI/SetMainMenuTab run; the ~0.5s tab-reassert
    # coroutine it starts is fire-and-forget AFTER the reply, so it never holds the hub's wait the
    # way a genuinely multi-frame op does.
    assert CORE_TOOLS["vam_core_ui_activate"].op_class is OpClass.READ


def test_click_set_and_file_take_a_confirm_argument() -> None:
    # This is the hub-side half of the destructive-label gate (Task 6 built the bridge-side half
    # only, since the tools did not exist yet): a caller must be ABLE to pass confirm:true through
    # the published tool, or the bridge's confirm_required refusal has no way to be satisfied.
    for name in ("vam_core_ui_click", "vam_core_ui_set", "vam_core_ui_file"):
        assert "confirm" in CORE_TOOLS[name].optional, name


def test_activate_atom_scope_requires_storable_in_the_schema() -> None:
    # Atom scope targets ONE named plugin's panel, not the atom's general plugins area -- there is
    # no atom-wide tab the way session/scene have one.
    spec = CORE_TOOLS["vam_core_ui_activate"]
    assert "storable" in spec.optional  # conditionally required, allowed for every scope
    assert "atom" in spec.optional


def test_activate_tells_agents_storable_opens_a_session_or_scene_plugins_own_panel() -> None:
    # G-013: the schema used to say 'storable' was IGNORED for session/scene, so an agent could
    # only ever open the plugin LIST there -- each plugin's own panel stayed closed
    # (activeWidgets: 0). The bridge now honours it; the published text must say so, or nobody
    # will pass it.
    storable = _UI_ACTIVATE_SCHEMA["properties"]["storable"]["description"]
    assert "ignored" not in storable.lower()
    assert "session" in storable and "scene" in storable
    described = _core_description("vam_core_ui_panel")  # ui_activate is its mode open
    assert "own panel" in described and "list" in described.lower()


def test_ui_close_takes_a_scope_and_optionally_narrows_to_an_atom_or_one_plugin() -> None:
    # User, 2026-11-11: the MCP must close panels as well as open them. Scope alone closes every
    # open plugin panel in it; storable narrows to one; atom narrows atom scope.
    spec = CORE_TOOLS["vam_core_ui_close"]
    assert spec.required == ("scope",)
    assert set(spec.optional) == {"atom", "storable"}
    # Non-empty: batch_read_rejection returns "" for a batchable tool, never None (review of
    # Task 10 step 5, M-3).
    assert batch_read_rejection("vam_core_ui_close")
    described = _core_description("vam_core_ui_panel")  # ui_close is its mode close
    assert "CloseUI" in described or "Close button" in described


def test_tree_and_click_say_vams_own_buttons_are_reachable() -> None:
    # G-015: VaM's chrome (Open Custom UI..., Reload, a panel's Close, menu tabs) is plain Unity
    # Buttons; the tree lists them now, and an agent must know it can.
    assert "vam's own" in _core_description("vam_core_ui_tree").lower()
    click = _core_description("vam_core_ui_click").lower()
    assert "vam's own" in click
    # A click reports what changed ON SCREEN, not only in params.
    assert "uichange" in click


def test_click_takes_an_optional_context_for_identical_looking_rows() -> None:
    # VaM's plugin list shows 24 rows that all read "Open Custom UI..."; ui_tree reports each
    # row's plugin as `context`, and click re-checks it when given so a recycled row is refused.
    spec = CORE_TOOLS["vam_core_ui_click"]
    assert "context" in spec.optional
    assert "context" not in spec.required
    schema = next(d.input_schema for d in core_tool_definitions() if d.name == "vam_core_ui_click")
    assert schema["properties"]["context"]["type"] == "string"


def test_activate_says_it_closes_other_open_panels_in_that_scope() -> None:
    # VaM's OpenUI touches only one panel, so a panel left open is drawn over the new one. The
    # bridge closes the others first; an agent must be told, because it changes what is on screen.
    assert "close first" in _core_description("vam_core_ui_panel").lower()


def test_the_label_argument_says_an_unlabelled_widget_goes_through_set_param() -> None:
    # G-013 (b): click/set refuse a widget whose tree label is "" (every guard keys on the
    # label). The caller must learn the working route from the schema, not by trial.
    for name in ("vam_core_ui_click", "vam_core_ui_set"):
        schema = next(d.input_schema for d in core_tool_definitions() if d.name == name)
        label = schema["properties"]["label"]["description"]
        assert "no label" in label and "vam_core_set_param" in label, name


# === P4-27 item 1: `ui tree` owner scoping (scope/atom/storable) ================================


def test_ui_tree_scope_atom_storable_are_optional_not_required() -> None:
    # The owner filter narrows, it does not gate: ui_tree must remain valid with none of these
    # three given -- the pre-P4-27 default behaviour (every on-screen widget, ownerless menus
    # included) must still be reachable with an empty call.
    spec = CORE_TOOLS["vam_core_ui_tree"]
    assert "scope" in spec.optional
    assert "atom" in spec.optional
    assert "storable" in spec.optional
    assert "scope" not in spec.required
    assert "atom" not in spec.required
    assert "storable" not in spec.required


def test_ui_tree_scope_enum_matches_activates_own() -> None:
    # The two owner-facing UI tools should read consistently to a caller switching between them --
    # a scope value one accepts and the other does not would be a silent trap.
    tree_scope = _UI_TREE_SCHEMA["properties"]["scope"]["enum"]
    activate_scope = _UI_ACTIVATE_SCHEMA["properties"]["scope"]["enum"]
    assert tree_scope == ["session", "scene", "atom"]
    # P1-6 (b): activate (and close) ALSO take "menu" -- VaM's own main menu, not a plugin-owner
    # scope; ui_tree already lists VaM's chrome when given no scope. The owner scopes stay shared.
    assert activate_scope == [*tree_scope, "menu"]


async def test_ui_tree_forwards_scope_atom_and_storable_to_the_wire() -> None:
    # The hub-side half of the fix: the three owner arguments must actually reach the bridge's
    # 'ui' wire op alongside the pinned mode, or the schema addition would be decorative.
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_tree",
            {"scope": "atom", "atom": "Person", "storable": "plugin#0_Thing"},
        ),
        queue,
    )
    assert res.ok, res.error
    assert len(calls) == 1
    assert calls[0]["mode"] == "tree"
    assert calls[0]["scope"] == "atom"
    assert calls[0]["atom"] == "Person"
    assert calls[0]["storable"] == "plugin#0_Thing"


async def test_ui_tree_still_works_with_no_owner_arguments_at_all() -> None:
    # The default call shape (vam_core_ui_tree{}) is the exact one BACKLOG.md's P4-27 flags as
    # "has never run against a real VaM" -- the hub-side contract for it must not regress once
    # scope/atom/storable exist as optional extras: no owner key reaches the wire unasked.
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", "vam_core_ui_tree", {}), queue)
    assert res.ok, res.error
    assert len(calls) == 1
    assert "scope" not in calls[0]
    assert "atom" not in calls[0]
    assert "storable" not in calls[0]


def test_ui_tree_and_activate_are_excluded_from_batching() -> None:
    # 'ui' is not batchable at the bridge (its op registry's batch flag, OpRegistry.cs) for any
    # mode, so neither would actually run inside a batch_read frame -- and activate has an
    # on-screen side effect besides, which is not what a batch of READS is for.
    reads = batchable_core_reads()
    assert "vam_core_ui_tree" not in reads
    # ui_activate is ui_panel's mode open since Task 10: the list names members by their merged
    # tool and mode, so check that form (the member name can never appear -- review M-3).
    assert not [r for r in reads if r.startswith("vam_core_ui_panel")]
    assert batch_read_rejection("vam_core_ui_tree")
    assert batch_read_rejection("vam_core_ui_activate")


# === Fix round 1 (review findings on the initial submission) ====================================
#
# Both findings below are closed with the SAME shape: a guard that runs inside `CoreDispatcher.
# dispatch()`, BEFORE the wire, using something only the hub -- not the bridge -- has in hand
# (the caller's raw arguments) before the op is ever sent. Covered two ways: a pure check on the
# helper/table (fast, deterministic), and an end-to-end `dispatch()` proof that the refusal
# actually happens BEFORE the transport is touched (a mock counts wire calls).


def _counting(
    transport: MockVamTransport, tool: str, content: object = "ok"
) -> list[dict[str, object]]:
    """Registers a handler on `tool` that records every call it receives and answers ok=True.

    Reused, not reinvented: the exact shape `tests/test_save_scene.py` already uses to prove a
    guard fired BEFORE the wire (zero calls recorded), not merely that the reply came back denied.
    """
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        calls.append(args)
        return VamResponse(ok=True, content=content)

    transport.on_call(tool, handler)
    return calls


def _make(
    transport: MockVamTransport, *, write_scope: WriteScope | None = None
) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=write_scope,
    )
    return disp, queue


async def _run(coro: Awaitable[VamResponse], queue: SerialOpQueue) -> VamResponse:
    try:
        return await coro
    finally:
        await queue.aclose()


# --- Finding 1 (CRITICAL): the audio-label guard on ui_click/ui_set -----------------------------


@pytest.mark.parametrize(
    ("label", "expected_match"),
    [
        ("Unmute", "mute"),
        ("Mute", "mute"),  # direction is unprovable from a label either way -- both refused
        ("Master Volume", "volume"),
        ("Voice Volume", "volume"),
        ("Speaker Test", "speaker"),
        ("Audio Device", "audio device"),
        ("Output Device", "output device"),
        ("Output-Device", "output device"),  # hyphen folds to a space
        ("Sound Device Settings", "sound device"),
        ("OUTPUT DEVICE", "output device"),  # case-insensitive
        # Final whole-branch review: VaM's OWN control is labelled exactly "Audio Output", and it
        # matched NONE of the four device phrasings above -- a real output-state control walking
        # straight past a guard written for it.
        ("Audio Output", "audio output"),
        ("Audio Output Device", "audio output"),  # order: the first pattern named wins
    ],
)
def test_ui_audio_state_match_catches_output_state_words(label: str, expected_match: str) -> None:
    assert _ui_audio_state_match(label) == expected_match


@pytest.mark.parametrize(
    "label",
    [
        "Open Settings",
        "Delete scene",
        "Play Ambient Sound",  # firing a clip needs no arm -- must NOT be caught
        "Play",
        "Autoplay Animation",
        "Enable Plugins",
        "",
        None,
        123,  # a non-string label must not crash the guard
    ],
)
def test_ui_audio_state_match_does_not_catch_everything(label: object) -> None:
    # The word list is deliberately narrow: OUTPUT STATE (mute/volume/device), never "makes sound
    # at all". Banning "play" would refuse legitimate playback controls for no safety gain.
    assert _ui_audio_state_match(label) is None


async def test_ui_click_refuses_a_mute_labelled_widget_before_the_wire() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p", "c", "vam_core_ui_click", {"ref": "ui_1", "label": "Unmute", "confirm": True}
        ),
        queue,
    )
    assert not res.ok
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert "Unmute" in (res.error or "")
    assert calls == []  # refused BEFORE the wire -- the click never fired


async def test_ui_set_refuses_a_volume_labelled_widget_before_the_wire() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "Master Volume", "value": 0.1},
        ),
        queue,
    )
    assert not res.ok
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert "Master Volume" in (res.error or "")
    assert calls == []
    # The refusal must not IMPLY audio work is impossible -- it points somewhere real.
    # Refusal audit phase 4b: the pointer is the audio tool's mode that sets this control.
    assert "vam_core_audio_output (mode 'ui')" in (res.error or "")


async def test_ui_click_still_reaches_the_wire_for_an_ordinary_or_play_labelled_widget() -> None:
    # The flip side of the guard: it must not become a blanket write-block on click/set.
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    ordinary = await disp.dispatch(
        "p", "c", "vam_core_ui_click", {"ref": "ui_1", "label": "Open Settings"}
    )
    play = await disp.dispatch(
        "p", "c", "vam_core_ui_click", {"ref": "ui_2", "label": "Play Ambient Sound"}
    )
    await queue.aclose()
    assert ordinary.ok, ordinary.error
    assert play.ok, play.error
    assert len(calls) == 2


def test_the_audio_label_guard_covers_every_tool_whose_target_is_a_caller_chosen_NAME() -> None:
    # tree/activate/file take no widget label at all (file's destructive gate is Finding 2's
    # unconditional path-scope check, not a label match) -- this pins the guard to exactly the
    # tools whose write target is a free-text name the caller chose, and NAMES THE FIELD each one
    # carries it in. `vam_core_invoke_binding` joined them in P4-29: a Keybindings command is
    # addressed purely by its name, and MasterVolume-class plugins publish commands like
    # "Toggle Mute" that no param-keyed gate would ever see.
    assert _UI_AUDIO_GUARDED_TOOLS == {
        "vam_core_ui_click": "label",
        "vam_core_ui_set": "label",
        "vam_core_invoke_binding": "name",
    }


async def test_invoke_binding_refuses_an_audio_named_command_before_the_wire() -> None:
    t = MockVamTransport()
    calls = _counting(t, "bindings")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_invoke_binding",
            {"scope": "session", "storable": "plugin#5_MV", "name": "Toggle Mute"},
        ),
        queue,
    )
    assert not res.ok
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert "Toggle Mute" in (res.error or "")
    assert calls == []  # refused BEFORE the wire -- the command never ran


async def test_invoke_binding_reaches_the_wire_for_an_ordinary_command() -> None:
    # The guard must not become a blanket block on the tool it protects.
    t = MockVamTransport()
    calls = _counting(t, "bindings")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_invoke_binding",
            {"scope": "session", "storable": "plugin#0_BA", "name": "Open UI: Scenes"},
        ),
        queue,
    )
    assert res.ok, res.error
    assert len(calls) == 1


def test_listing_bindings_CANNOT_invoke_one_because_name_is_not_in_its_allowlist() -> None:
    # The read tool and the write tool share ONE bridge op, so the read must be structurally unable
    # to reach the write path -- not merely uninterested in it. `required`/`optional` is an
    # ALLOWLIST: an unlisted argument is rejected outright, never forwarded to the wire. That is
    # what makes the READ/MUTATE split real rather than advisory.
    assert validate_args("vam_core_bindings", {"scope": "session"}).wire_tool == "bindings"
    with pytest.raises(CoreToolError, match="unexpected argument"):
        validate_args("vam_core_bindings", {"scope": "session", "name": "Open UI"})


def test_listing_bindings_is_a_READ_and_invoking_one_is_a_MUTATE() -> None:
    # Collapsing these into one tool would put a discovery call behind a mutating permission --
    # every caller who only wants to SEE what a plugin publishes would need write rights.
    assert CORE_TOOLS["vam_core_bindings"].declared is PermissionClass.READ
    assert not CORE_TOOLS["vam_core_bindings"].writes
    assert CORE_TOOLS["vam_core_invoke_binding"].declared is PermissionClass.MUTATE
    assert CORE_TOOLS["vam_core_invoke_binding"].writes


# --- vam_core_ui_file's goto path is confined to the INSTALL (refusal audit phase 3) -----------
# It used to be WriteScope-confined (Finding 2: goto chooses where a later select writes). Phase 3
# (D-053, #24): navigating writes nothing, and the write is scoped where it happens -- the bridge's
# select checks the dialog's own target, and outside Saves it needs that file named as `target`.
# So goto may open any folder in the install (Custom/Atom/Person/Appearance, Custom/Scripts), as a
# read path is, and nothing outside it.


def test_ui_file_goto_is_a_content_read_not_a_write() -> None:
    assert "vam_core_ui_file" in _CONTENT_SCOPED
    assert "vam_core_ui_file" not in _PATH_SCOPED


async def test_ui_file_goto_requires_a_configured_write_scope() -> None:
    # Fail CLOSED, the same rule `save_scene`/`screenshot` already follow: an unconfigured scope
    # must never read as "no scope needed".
    t = MockVamTransport()
    calls = _counting(t, "ui_file")
    disp, queue = _make(t)  # no write_scope
    res = await _run(
        disp.dispatch("p", "c", "vam_core_ui_file", {"mode": "goto", "path": "Saves/scene"}),
        queue,
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_ui_file_goto_path_is_scoped_and_a_traversal_never_reaches_vam(
    tmp_path: Path,
) -> None:
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    (root / "AddonPackages").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "ui_file", content={"navigated": True})
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        good = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_file",
            {"mode": "goto", "path": str(root / "Saves" / "scene")},
        )
        assert good.ok, good.error
        custom = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_file",
            {"mode": "goto", "path": "Custom/Atom/Person/Appearance"},
        )
        assert custom.ok, custom.error
        assert len(calls) == 2

        # Outside the install, and a traversal out of it, never reach VaM.
        for escape_path in (str(root.parent / "elsewhere"), "Saves/../../outside"):
            escape = await disp.dispatch(
                "p", "c", "vam_core_ui_file", {"mode": "goto", "path": escape_path}
            )
            assert not escape.ok
            assert escape.category == D011Category.PERMISSION_DENIED.value
            if escape_path.startswith(str(root.parent)):
                # D-053 rule 3: the refusal names the route.
                assert "VaM's own dialogs" in (escape.error or "")
        assert len(calls) == 2
    finally:
        await queue.aclose()


async def test_ui_file_select_and_state_need_no_path_even_when_scoped(tmp_path: Path) -> None:
    """`path` is OPTIONAL on this tool (only 'goto' takes one), so a configured write_scope must
    not refuse 'select'/'state' with "empty path" for carrying none at all. THAT PREMISE IS RIGHT
    AND IS UNCHANGED.

    WHAT CHANGED IS THE CONCLUSION (final whole-branch review, CRITICAL C1). This test used to
    stop at "select passes the hub", which read as "select is scoped" -- and it is not, HERE.
    `_scope_path` short-circuits on a missing `path` key, and `select` sends none, so the hub has
    literally nothing to check on the one `ui file` call that WRITES. The assertion below pins
    that absence deliberately: it is the reason the real guard has to live where the browser's own
    `SelectedPath`/`CurrentPath` are readable (`UiFileSelect`, bepinex/UiFileOps.cs, which runs
    both through `ResolveUnderSaves`). Covered by
    `SelectIsREFUSEDWhenTheDialogSitsOUTSIDETheWritableScope` and
    `SelectIsREFUSEDWhenTheDIRECTORYIsOutsideScopeEvenIfTheSelectedFileIsNot` in
    tests/csharp/UiFileTests.cs. Widening THIS check instead (defaulting a missing key to `""`)
    would refuse every `state` call to close a gap that does not live here.
    """
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "ui_file")
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        state = await disp.dispatch("p", "c", "vam_core_ui_file", {"mode": "state"})
        select = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_file",
            {"mode": "select", "confirm": True, "target": "Custom/x.vap"},
        )
        assert state.ok, state.error
        assert select.ok, select.error
        assert len(calls) == 2
        # The hub had NO path to scope on either call -- so neither reply is evidence the write is
        # confined. The bridge-side guard is.
        assert all("path" not in call for call in calls)
    finally:
        await queue.aclose()


# === Final whole-branch review ==================================================================


def test_the_ui_tree_description_offers_only_the_EXACT_prefer_route(tmp_path: Path) -> None:
    # IMPORTANT I3. `prefer`'s fuzzy matcher was loose enough that the label "Set" matched the
    # param "Reset" (tightened bridge-side: >=4 chars AND a word boundary), and the description
    # then told the agent `prefer` names a better route "when one is confidently matched" -- so an
    # agent would take the fuzzy route and `invoke_action` would fire whatever it named. The
    # description must now grade the two differently: `exact` is a route, `fuzzy` is a hint.
    desc = _core_description("vam_core_ui_tree")
    assert "exact" in desc
    assert "fuzzy" in desc
    assert "verify" in desc.lower()


def test_the_ui_file_description_no_longer_claims_a_verification_it_cannot_do(
    tmp_path: Path,
) -> None:
    # IMPORTANT I7. It asserted "verified by CurrentPath read-back, not just call success" -- a
    # mechanism the live run could not exercise even once, and one that CANNOT confirm a
    # navigation a plugin's `gotoDirectoryHandler` took over (VaM then never updates CurrentPath
    # at all -- see the IL in UiFileOps.cs). The claim is softened and the limits doc is named.
    desc = _core_description("vam_core_ui_file")
    assert "verified by CurrentPath read-back" not in desc
    assert "gotoDirectoryHandler" in desc
    assert "ui-control-limits" in desc


def test_the_ui_file_description_keeps_the_overwrite_warning_inside_budget() -> None:
    # P4-27 item 7. The warning that 'select' OVERWRITES on a SAVE dialog fell out of this
    # description at some point to stay under MAX_DESCRIPTION_CHARS -- the bridge refusal text and
    # the limits doc still carried it, so the agent only learned it on refusal rather than before
    # the call. Cut something else to fit it back in; the cap itself must not move (budget_check.py
    # already enforces MAX_DESCRIPTION_CHARS -- this pins the CONTENT, not just the length).
    desc = _core_description("vam_core_ui_file")
    assert "OVERWRITES" in desc
    assert "confirm:true" in desc
    assert len(desc) <= MAX_DESCRIPTION_CHARS


def test_ui_tree_description_warns_that_a_bare_call_shows_only_VaMs_own_chrome() -> None:
    """MEASURED LIVE 2026-08-21, on the first bare call ever made against a real VaM.

    `vam_core_ui_tree{}` returned total=52, 40 rows, and **not one row had a resolvable owner** --
    the whole default view was VaM's own chrome (a clock button, a "Keep Open" toggle, glyph
    buttons). That is CORRECT behaviour: no plugin panel was open, so no plugin widget was on
    screen. But every argument is optional, which makes the bare call the obvious first thing an
    agent tries, and nothing told it that a panel must be opened first.

    A tool whose most natural first call returns nothing useful, without saying why, teaches the
    caller that the tool does not work.
    """
    spec = [d for d in _definitions() if d.name == "vam_core_ui_tree"][0]
    lowered = spec.description.lower()
    assert "ui_panel" in lowered, (
        "the description must tell a caller to open a panel first; a bare call sees only VaM's "
        "own chrome, which reads as an empty or broken tool"
    )


# --- G-023: ui_file cancel / name / pick -------------------------------------------------------


@pytest.mark.parametrize("action", ["cancel", "name", "pick"])
def test_ui_file_schema_offers_the_g023_actions(action: str) -> None:
    # A peer session left VaM's file dialog open until it closed VaM: it could not type a save
    # name, pick a file, or cancel. The bridge now does all three (bepinex/UiFileOps.cs); the
    # schema must let a caller reach them, or the bridge work is unreachable.
    from vam_mcp.tools.ui import _UI_FILE_SCHEMA

    assert action in _UI_FILE_SCHEMA["properties"]["mode"]["enum"]


def test_ui_file_accepts_a_name_argument_end_to_end() -> None:
    # Schema AND the dispatcher's own optional-args table: one without the other drops `name`
    # before it reaches VaM (the schema allows it, the table never forwards it).
    from vam_mcp.tools.ui import _UI_FILE_SCHEMA

    assert _UI_FILE_SCHEMA["properties"]["name"]["type"] == "string"
    assert "name" in CORE_TOOLS["vam_core_ui_file"].optional
    validate_args("vam_core_ui_file", {"mode": "name", "name": "MyProfile"})


def test_the_ui_file_description_names_the_new_actions_inside_budget() -> None:
    desc = _core_description("vam_core_ui_file")
    for action in ("'cancel'", "'name'", "'pick'"):
        assert action in desc
    assert "OVERWRITES" in desc
    assert len(desc) <= MAX_DESCRIPTION_CHARS


async def test_ui_file_name_and_pick_forward_their_name_to_the_bridge() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui_file")
    disp, queue = _make(t)
    named = await disp.dispatch("p", "c", "vam_core_ui_file", {"mode": "name", "name": "MyProfile"})
    picked = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_file",
            {"mode": "pick", "name": "Old.json", "confirm": True},
        ),
        queue,
    )
    assert named.ok, named.error
    assert picked.ok, picked.error
    assert calls[0]["mode"] == "name" and calls[0]["name"] == "MyProfile"
    assert calls[1]["name"] == "Old.json" and calls[1]["confirm"] is True


# --- G-021: open a dropdown's list; find an unlabelled one by its value -------------------------


def test_ui_click_schema_offers_open_and_a_value_recheck() -> None:
    schema = next(d.input_schema for d in core_tool_definitions() if d.name == "vam_core_ui_click")
    assert schema["properties"]["open"]["type"] == "boolean"
    assert schema["properties"]["value"]["type"] == "string"
    assert {"open", "value"} <= set(CORE_TOOLS["vam_core_ui_click"].optional)


def test_ui_click_and_tree_descriptions_say_how_to_reach_a_dropdown() -> None:
    click = _core_description("vam_core_ui_click")
    assert "open" in click
    assert len(click) <= MAX_DESCRIPTION_CHARS
    tree_filter = _UI_TREE_SCHEMA["properties"]["keyword"]["description"].lower()
    assert "value" in tree_filter


async def test_ui_click_forwards_open_and_value_to_the_bridge() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_click",
            {"ref": "ui_1", "label": "", "value": "Embody Full", "open": True},
        ),
        queue,
    )
    assert res.ok, res.error
    assert calls[0]["open"] is True
    assert calls[0]["value"] == "Embody Full"


# --- G-021 loose end: ui_set on an unlabelled dropdown, identified by its CURRENT value ---------


def test_ui_set_schema_offers_current_for_an_unlabelled_dropdown() -> None:
    schema = next(d.input_schema for d in core_tool_definitions() if d.name == "vam_core_ui_set")
    assert schema["properties"]["current"]["type"] == "string"
    assert "current" in CORE_TOOLS["vam_core_ui_set"].optional
    # `label` says where the exception is, for set as well as click.
    label_doc = schema["properties"]["label"]["description"]
    assert "current" in label_doc


async def test_ui_set_forwards_current_to_the_bridge() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "", "current": "Embody_Full", "value": "Embody_Lite"},
        ),
        queue,
    )
    assert res.ok, res.error
    assert calls[0]["current"] == "Embody_Full"
    assert calls[0]["value"] == "Embody_Lite"


def test_ui_set_current_doc_says_the_audio_check_reads_the_whole_control() -> None:
    # Review I1 changed the rule: with no label, the audio check reads the control's current value
    # and every choice (a "Muted" dropdown is refused either way), not only the choice being made.
    schema = next(d.input_schema for d in core_tool_definitions() if d.name == "vam_core_ui_set")
    doc = schema["properties"]["current"]["description"]
    assert "every choice" in doc


# --- G-026: an unlabelled dropdown whose value is EMPTY, identified by its ROW ------------------


def test_ui_set_and_click_schemas_offer_row_for_an_unlabelled_dropdown() -> None:
    for name in ("vam_core_ui_set", "vam_core_ui_click"):
        schema = next(d.input_schema for d in core_tool_definitions() if d.name == name)
        assert schema["properties"]["row"]["type"] == "string", name
        assert "row" in CORE_TOOLS[name].optional, name
        # The doc says WHERE the value comes from and WHEN it is needed (an empty value).
        doc = schema["properties"]["row"]["description"].lower()
        assert "vam_core_ui_tree" in doc and "empty" in doc, name


async def test_ui_set_forwards_row_to_the_bridge() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_set",
            {"ref": "ui_1", "label": "", "row": "Tracker 3 #2", "value": "pelvisControl"},
        ),
        queue,
    )
    assert res.ok, res.error
    assert calls[0]["row"] == "Tracker 3 #2"


async def test_ui_click_forwards_row_to_the_bridge() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_ui_click",
            {"ref": "ui_1", "label": "", "row": "Your body #1", "open": True},
        ),
        queue,
    )
    assert res.ok, res.error
    assert calls[0]["row"] == "Your body #1"
    assert calls[0]["open"] is True


# --- G-025: steer the file dialog into a PACKAGE through its own shortcut buttons --------------


def test_ui_file_offers_the_shortcut_action_and_says_how_to_find_one() -> None:
    schema = next(d.input_schema for d in core_tool_definitions() if d.name == "vam_core_ui_file")
    assert "shortcut" in schema["properties"]["mode"]["enum"]
    assert schema["properties"]["shortcut"]["type"] == "string"
    doc = schema["properties"]["mode"]["description"]
    assert "'shortcut'" in doc and "package" in doc.lower()


async def test_ui_file_shortcut_forwards_its_name_and_needs_no_write_scope(tmp_path: Path) -> None:
    # A shortcut is a button VaM itself offers, so there is no caller path to scope.
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "ui_file")
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_file",
            {"mode": "shortcut", "shortcut": "Holomancer.PossessionManager.1"},
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert calls[0]["shortcut"] == "Holomancer.PossessionManager.1"


# --- G-024: scroll a plugin panel ---------------------------------------------------------------


def test_ui_scroll_is_published_and_counted_as_changing_the_screen() -> None:
    from vam_mcp.core_tools import STATE_CHANGING_READS

    defs = {d.name: d for d in core_tool_definitions()}
    tool = defs["vam_core_ui_scroll"]
    props = tool.input_schema["properties"]
    assert set(props) >= {"ref", "to", "scope", "atom", "storable", "label"}
    assert props["to"]["enum"] == ["top", "bottom", "up", "down"]
    # Review of 85a4f59: the readback is same-frame only, and a widget is brought to the TOP,
    # clamped at the ends -- the description must not promise more.
    assert "clamped" in tool.description
    assert "vam_core_ui_scroll" in STATE_CHANGING_READS  # it moves what is on screen


async def test_ui_scroll_forwards_its_arguments_to_the_bridge() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p", "c", "vam_core_ui_scroll", {"ref": "ui_7", "to": "bottom", "label": "Hands"}
        ),
        queue,
    )
    assert res.ok, res.error
    assert calls[0]["mode"] == "scroll"
    assert calls[0]["ref"] == "ui_7" and calls[0]["to"] == "bottom"
    assert calls[0]["label"] == "Hands"  # the recycled-ref re-check reaches the bridge


# --- Review of phase 3: goto into Saves is still held to the write scope -----------------------
# A typed save in a Saves folder needs no `target`, so where goto may LEAD inside Saves matters:
# not the hub's own folder (Saves/vam_mcp), not an excluded tree, and not out of Saves through a
# junction (WriteScope follows links; the bridge's check is lexical).


async def test_ui_file_goto_refuses_the_hubs_own_folder(tmp_path: Path) -> None:
    root = Path(str(tmp_path))
    (root / "Saves" / "vam_mcp" / "checkpoints").mkdir(parents=True)
    t = MockVamTransport()
    calls = _counting(t, "ui_file", content={"navigated": True})
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_ui_file", {"mode": "goto", "path": "Saves/vam_mcp/checkpoints"}
        )
    finally:
        await queue.aclose()
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_ui_file_goto_refuses_a_junction_out_of_saves(tmp_path: Path) -> None:
    import _winapi

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    (root / "BepInEx" / "plugins").mkdir(parents=True)
    try:
        _winapi.CreateJunction(str(root / "BepInEx" / "plugins"), str(root / "Saves" / "link"))
    except OSError as exc:  # pragma: no cover - a filesystem without junctions
        pytest.skip(f"cannot create a junction here: {exc}")
    t = MockVamTransport()
    calls = _counting(t, "ui_file", content={"navigated": True})
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_ui_file", {"mode": "goto", "path": "Saves/link"}
        )
    finally:
        await queue.aclose()
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_ui_file_goto_sends_a_package_to_its_shortcut(tmp_path: Path) -> None:
    # VaM's GotoDirectory cannot open a package; the dialog's package shortcut can.
    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "ui_file", content={"navigated": True})
    disp, queue = _make(t, write_scope=WriteScope(vam_root=root))
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_ui_file",
            {"mode": "goto", "path": "Creator.Pack.1:/Custom/Atom/Person/Appearance"},
        )
    finally:
        await queue.aclose()
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert "shortcut" in (res.error or "")
    assert calls == []


async def test_a_content_scoped_tool_cannot_be_batched(tmp_path: Path) -> None:
    # Review minor 6: the batch path never runs the content scope, so it must refuse the tool.
    t = MockVamTransport()
    disp, queue = _make(t, write_scope=WriteScope(vam_root=Path(str(tmp_path))))
    try:
        with pytest.raises(CoreToolError, match="cannot be batched"):
            await disp.dispatch_batch(
                "p", "c", "vam_core_ui_file", [{"mode": "state"}, {"mode": "state"}]
            )
    finally:
        await queue.aclose()


# --- UI gaps (b)/(c), 2026-11-20: plain Text rows and the hierarchy filter ----------------------


def test_ui_tree_include_text_and_hierarchy_are_optional() -> None:
    spec = CORE_TOOLS["vam_core_ui_tree"]
    assert {"includeText", "hierarchy"} <= set(spec.optional)
    props = _UI_TREE_SCHEMA["properties"]
    assert props["includeText"]["type"] == "boolean"
    assert props["hierarchy"]["type"] == "string"


def test_ui_tree_rejects_a_non_bool_include_text() -> None:
    from jsonschema import Draft202012Validator

    v = Draft202012Validator(_UI_TREE_SCHEMA)
    assert list(v.iter_errors({"includeText": "yes"}))
    assert not list(v.iter_errors({"includeText": True, "hierarchy": "Results/"}))


async def test_ui_tree_forwards_include_text_and_hierarchy_to_the_wire() -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch("p", "c", "vam_core_ui_tree", {"includeText": True, "hierarchy": "Results/"}),
        queue,
    )
    assert res.ok, res.error
    assert calls[0]["includeText"] is True
    assert calls[0]["hierarchy"] == "Results/"


def test_ui_tree_description_names_text_rows_and_the_hierarchy() -> None:
    spec = [d for d in _definitions() if d.name == "vam_core_ui_tree"][0]
    lowered = spec.description.lower()
    assert "includetext" in lowered and "hierarchy" in lowered
    assert len(spec.description) <= MAX_DESCRIPTION_CHARS
