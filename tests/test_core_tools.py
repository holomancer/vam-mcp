"""P1-17 slice 1: the vam_core_* dispatch surface (get/set) through the full safety gate stack.

Validates the COMPOSITION against the mock transport: arg validation, the audio chokepoint (ledger
#6), the single deny-first policy gate (ledger #1: Tier-0/1 target-deny + arm), reads bypassing the
write guards, and every op flowing through the serial queue. The live read-back acceptance is
deferred to the live queue.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import (
    CORE_TOOLS,
    IRREVERSIBLE_OPS,
    POSITION_STATES,
    ROTATION_STATES,
    CoreDispatcher,
    CoreToolError,
    CoreToolSpec,
    _write_target,
    core_tool_definitions,
    validate_args,
    validate_controller_state,
)
from vam_mcp.errors import D011Category, OpClass
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine, WriteTarget
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import hub_tool_definitions
from vam_mcp.stop import StopController
from vam_mcp.testing.mock_transport import MockVamTransport, plugin_result
from vam_mcp.tools.merges import MERGES, member_names, member_of
from vam_mcp.tools.schema_parts import DESCRIBE_MAX_PAGE
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore

NOW = 1000.0


#: A plugin's reply as the bridge returns it: the plugin-call ABI envelope, as a JSON string
#: (Task 11 unwraps it, and refuses one without a status).
#: A plugin's answer; `_counting` sends it as the bridge does, echoing the call's id (D-073).
PLUGIN_OK = {"status": "ok", "content": "ok"}


def _counting(
    transport: MockVamTransport, tool: str, content: object = "ok"
) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        calls.append(args)
        if tool == "plugin-call" and isinstance(content, dict) and "status" in content:
            return plugin_result(args, content)
        return VamResponse(ok=True, content=content)

    transport.on_call(tool, handler)
    return calls


def _make(
    transport: MockVamTransport,
    *,
    policy: PolicyEngine | None = None,
    stop: StopController | None = None,
) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue(stop=stop)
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


def _decl(local_name: str, perm: PermissionClass) -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local_name,
        title=local_name,
        description="d",
        input_schema={"type": "object"},
        declared_permission=perm,
    )


def _make_invoke(
    transport: MockVamTransport,
    registry: ProviderRegistry,
    trust: TrustStore,
    *,
    policy: PolicyEngine | None = None,
    content_hash: str = "h1",
) -> tuple[CoreDispatcher, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy or PolicyEngine(),
        now=lambda: NOW,
        registry=registry,
        trust=trust,
        provider_content_hash=lambda _pid: content_hash,
        # A plugin tool dispatches as the `plugin-call` ABI op against its host storable (P2-04).
        plugin_routes={
            "acme": {"Person": {"atom": "Person", "storable": "plugin#0_acme", "scope": "atom"}}
        },
    )
    return disp, queue


# --- tool-defs + arg validation -------------------------------------------------------------------


def test_core_tool_definitions_are_namespaced_core_with_accurate_class() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    # Every spec is published (describe_atom is extra), a merged tool's members through it.
    assert set(CORE_TOOLS) - member_names() <= set(defs)
    assert all(m in defs for m in MERGES)
    assert not member_names() & set(defs)
    assert "vam_core_describe_atom" in defs
    assert all(
        d.kind is ProviderKind.CORE and d.name.startswith("vam_core_") for d in defs.values()
    )
    assert defs["vam_core_get_param"].permission is PermissionClass.READ
    assert defs["vam_core_set_param"].permission is PermissionClass.MUTATE
    assert defs["vam_core_describe_atom"].permission is PermissionClass.READ


def test_validate_args_rejects_unknown_missing_and_empty() -> None:
    with pytest.raises(CoreToolError):
        validate_args("vam_core_nope", {})
    with pytest.raises(CoreToolError):  # missing value
        validate_args("vam_core_set_param", {"atom": "A", "storable": "S", "param": "p"})
    with pytest.raises(CoreToolError):  # empty atom
        validate_args("vam_core_get_param", {"atom": "  ", "storable": "S", "param": "p"})
    # a well-formed call resolves the spec
    assert (
        validate_args("vam_core_get_param", {"atom": "A", "storable": "S", "param": "p"}).writes
        is False
    )


async def test_dispatch_raises_on_malformed_args() -> None:
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError):
            await disp.dispatch("p", "c", "vam_core_set_param", {"atom": "A"})
    finally:
        await queue.aclose()


# --- happy paths through the queue ----------------------------------------------------------------


async def test_get_param_is_allowed_and_hits_the_transport() -> None:
    t = MockVamTransport()
    calls = _counting(t, "get_param", content="0.5")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_get_param",
            {"atom": "Person", "storable": "JawControl", "param": "x"},
        ),
        queue,
    )
    assert res.ok and res.content == "0.5" and len(calls) == 1


async def test_set_param_mutate_is_allowed() -> None:
    t = MockVamTransport()
    calls = _counting(t, "set_param", content="0.42")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_set_param",
            {"atom": "Person", "storable": "JawControl", "param": "targetRotationX", "value": 0.42},
        ),
        queue,
    )
    assert res.ok and res.content == "0.42" and len(calls) == 1


# --- deny-first policy gate (Tier-0/1 target-deny) ------------------------------------------------


async def test_set_param_root_of_trust_pref_is_denied_before_the_transport() -> None:
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_set_param",
            {
                "atom": "CoreControl",
                "storable": "AtomControl",
                "param": "enablePlugins",
                "value": True,
            },
        ),
        queue,
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []  # the root-of-trust write never reached VaM


async def test_read_bypasses_the_write_guards() -> None:
    # A READ of a root-of-trust pref is fine (reads are never write-denied nor audio-gated).
    t = MockVamTransport()
    calls = _counting(t, "get_param", content="true")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_get_param",
            {"atom": "CoreControl", "storable": "AtomControl", "param": "enablePlugins"},
        ),
        queue,
    )
    assert res.ok and len(calls) == 1


# --- audio chokepoint (ledger #6) -----------------------------------------------------------------


async def test_audio_PLAYBACK_needs_no_arm() -> None:
    # D-029 allowed firing a clip; D-048 removed the audio class reclassification that made a
    # library-default policy demand an arm for it. Playback is an ordinary control.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t, policy=PolicyEngine())
    args = {"atom": "Src", "storable": "AudioSource", "param": "playClip", "value": "clip1"}
    res = await _run(disp.dispatch("p", "c", "vam_core_set_param", args), queue)
    assert res.ok, res.error
    assert len(calls) == 1


async def test_set_param_on_MASTER_VOLUME_is_routed_to_the_audio_tool_even_when_armed() -> None:
    # D-048: no arm or class lets set_param change output state; the audio tool is the one route.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    policy = PolicyEngine()
    disp, queue = _make(t, policy=policy)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_set_param",
            {"atom": "A", "storable": "MasterAudio", "param": "masterVolume", "value": 1.0},
        ),
        queue,
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


# --- serial-queue composition ---------------------------------------------------------------------


async def test_a_hard_stopped_queue_refuses_the_op() -> None:
    t = MockVamTransport()
    calls = _counting(t, "get_param")
    stop = StopController()
    stop.human_stop()  # out-of-band human stop
    disp, queue = _make(t, stop=stop)
    res = await _run(
        disp.dispatch("p", "c", "vam_core_get_param", {"atom": "A", "storable": "S", "param": "p"}),
        queue,
    )
    assert not res.ok and res.category == D011Category.HARD_STOP_ACTIVE.value
    assert calls == []  # proves the op flowed through the queue (refused pre-dispatch)


# --- hardening from the composition review --------------------------------------------------------


def test_spec_invariant_forbids_a_mutating_non_write_or_audio_without_target() -> None:
    with pytest.raises(ValueError):  # a MUTATE that isn't a write would skip every write guard
        CoreToolSpec(
            "x",
            "x",
            OpClass.MUTATE,
            PermissionClass.MUTATE,
            writes=False,
            audio_gated=False,
            required=(),
        )
    with pytest.raises(ValueError):  # audio-gated but no write target to gate
        CoreToolSpec(
            "x",
            "x",
            OpClass.READ,
            PermissionClass.READ,
            writes=False,
            audio_gated=True,
            required=(),
        )


def test_validate_args_rejects_unexpected_keys() -> None:
    with pytest.raises(CoreToolError):
        validate_args(
            "vam_core_get_param", {"atom": "A", "storable": "S", "param": "p", "sneaky": 1}
        )


async def test_set_param_routes_unmute_and_device_reenable_to_the_audio_tool() -> None:
    # D-048: no arm lets set_param change output state; the refusal names the one tool that can.
    policy = PolicyEngine()
    for storable, param, value in (
        ("AudioMaster", "unmute", True),
        ("SoundDevice", "enableAudioDevice", True),
    ):
        t = MockVamTransport()
        calls = _counting(t, "set_param")
        disp, queue = _make(t, policy=policy)
        res = await _run(
            disp.dispatch(
                "p",
                "c",
                "vam_core_set_param",
                {"atom": "A", "storable": storable, "param": param, "value": value},
            ),
            queue,
        )
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert "vam_core_audio_output" in (res.error or "")
        assert calls == []


async def test_a_non_audio_mutate_is_not_routed_to_the_audio_tool() -> None:
    # An out-of-band AUDIO arm must not reclassify or gate a non-audio write.
    t = MockVamTransport()
    calls = _counting(t, "set_param", content="ok")
    policy = PolicyEngine()
    disp, queue = _make(t, policy=policy)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_set_param",
            {"atom": "P", "storable": "JawControl", "param": "targetRotationX", "value": 0.3},
        ),
        queue,
    )
    assert res.ok and len(calls) == 1


async def test_transport_timeout_and_disconnect_map_to_typed_denials() -> None:
    t = MockVamTransport()
    t.force_timeout("get_param")
    disp, queue = _make(t)
    timed_out = await _run(
        disp.dispatch("p", "c", "vam_core_get_param", {"atom": "A", "storable": "S", "param": "p"}),
        queue,
    )
    assert not timed_out.ok and timed_out.category == D011Category.TIMEOUT.value

    down = MockVamTransport()
    down.disconnect()
    disp2, queue2 = _make(down)
    gone = await _run(
        disp2.dispatch(
            "p", "c", "vam_core_get_param", {"atom": "A", "storable": "S", "param": "p"}
        ),
        queue2,
    )
    assert not gone.ok and gone.category == D011Category.VAM_NOT_CONNECTED.value


# --- screenshot: READ-class, but its PATH is scoped by P1-09 --------------------------------------


async def test_screenshot_requires_a_configured_write_scope() -> None:
    # An unconfigured guard must never mean "no guard".
    t = MockVamTransport()
    calls = _counting(t, "screenshot")
    disp, queue = _make(t)  # no write_scope
    res = await _run(
        disp.dispatch("p", "c", "vam_core_screenshot", {"path": "Saves/shot.png"}), queue
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_screenshot_path_is_scoped_and_escapes_are_refused(tmp_path: object) -> None:
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "screenshot", content={"path": "ok"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )
    try:
        good = await disp.dispatch(
            "p", "c", "vam_core_screenshot", {"path": str(root / "Saves" / "shot.png")}
        )
        assert good.ok and len(calls) == 1
        escape = await disp.dispatch(
            "p", "c", "vam_core_screenshot", {"path": str(root / "AddonPackages" / "evil.png")}
        )
        assert not escape.ok and escape.category == D011Category.PERMISSION_DENIED.value
        assert len(calls) == 1  # the escape never reached VaM
    finally:
        await queue.aclose()


@pytest.mark.parametrize("tool", ["vam_core_screenshot", "vam_core_zoom_shot"])
@pytest.mark.parametrize(
    "bad", ["Saves/scene/MyScene.json", "Saves/Person/look.vap", "Saves/x", "Saves/shot.png.json"]
)
async def test_a_capture_can_only_write_an_IMAGE(tmp_path: object, tool: str, bad: str) -> None:
    # PM-2 review C1: the bridge writes the capture with a bare WriteAllBytes, so a "screenshot"
    # to Saves/scene/MyScene.json replaced a saved scene with JPEG bytes -- the loss
    # overwrite_scene gates behind two calls. A capture path must name an image.
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "screenshot", content={"path": "ok"})
    zoom = _counting(t, "offscreen_capture", content={"path": "ok"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )
    args: dict[str, object] = {"path": str(root / bad)}
    if tool == "vam_core_zoom_shot":
        args["target"] = {"world": {"x": 0, "y": 1, "z": 0}}
    try:
        res = await disp.dispatch("p", "c", tool, args)
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value, res
        assert "image" in (res.error or "")
        assert calls == [] and zoom == []  # never reached VaM
        for good in ("Saves/a.png", "Saves/b.JPG", "Saves/c.jpeg"):
            args["path"] = str(root / good)
            ok = await disp.dispatch("p", "c", tool, args)
            assert ok.ok, (good, ok)
    finally:
        await queue.aclose()


async def test_screenshot_WITHOUT_a_path_saves_under_Saves_screenshots_vam_mcp(
    tmp_path: object,
) -> None:
    # Task eval 2026-11-13 (T03, T15): agents passed a path in their OWN working folder and were
    # refused by the write scope. An agent that only wants to SEE the shot should not have to guess
    # where it may write: with no path, the hub picks one under Saves/screenshots/vam-mcp/ --
    # inside the scope, so it still goes through the same scope check -- and the reply says which.
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(t, "screenshot", content={"path": "ok"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )
    try:
        first = await disp.dispatch("p", "c", "vam_core_screenshot", {})
        second = await disp.dispatch("p", "c", "vam_core_screenshot", {"scale": 1.0})
    finally:
        await queue.aclose()
    assert first.ok and second.ok, (first.error, second.error)
    paths = [str(c["path"]) for c in calls]
    assert all(pth.replace("\\", "/").startswith("Saves/screenshots/vam-mcp/") for pth in paths), (
        paths
    )
    assert all(pth.endswith(".jpg") for pth in paths)
    # Owner, 2026-11-14: "screenshots", not "shots" -- folder AND file names say what they are.
    assert all("/screenshot-" in pth.replace("\\", "/") for pth in paths), paths
    assert paths[0] != paths[1]  # two shots never overwrite each other


async def test_default_screenshots_are_CAPPED_and_only_the_hubs_own(tmp_path: object) -> None:
    # Review M5: nothing pruned Saves/screenshots/vam-mcp/; a default burst writes a strip plus N
    # frames per call (a forgotten 112 GB burst once filled a disk). The hub keeps its newest
    # SHOT_KEEP `screenshot-*` files there and never touches anything else.
    import os
    from pathlib import Path

    import vam_mcp.core_tools as ct
    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    shots = root / "Saves" / "screenshots" / "vam-mcp"
    shots.mkdir(parents=True)
    for i in range(ct.SHOT_KEEP + 15):
        f = shots / f"screenshot-old-{i:04d}.jpg"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
    mine = shots / "keep-me.jpg"  # not the hub's naming: never pruned
    mine.write_bytes(b"y")
    t = MockVamTransport()
    _counting(t, "screenshot", content={"path": "ok"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )  # fmt: skip
    try:
        res = await disp.dispatch("p", "c", "vam_core_screenshot", {})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    left = sorted(f.name for f in shots.glob("screenshot-*"))
    assert len(left) == ct.SHOT_KEEP - 1  # room for the shot being taken
    assert "screenshot-old-0000.jpg" not in left  # the OLDEST went first
    assert f"screenshot-old-{ct.SHOT_KEEP + 14:04d}.jpg" in left
    assert mine.exists()
    # Refusal audit phase 6b (S2): the reply says what was deleted and how to keep a shot.
    assert isinstance(res.content, dict)
    pruned = res.content["prunedScreenshots"]
    assert pruned["count"] == 16 and "path" in pruned["note"]


async def test_a_screenshot_that_prunes_nothing_says_nothing(tmp_path: object) -> None:
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves" / "screenshots" / "vam-mcp").mkdir(parents=True)
    t = MockVamTransport()
    _counting(t, "screenshot", content={"path": "ok"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )  # fmt: skip
    try:
        res = await disp.dispatch("p", "c", "vam_core_screenshot", {})
    finally:
        await queue.aclose()
    assert res.ok and isinstance(res.content, dict) and "prunedScreenshots" not in res.content


def test_the_screenshot_schema_makes_path_OPTIONAL_and_says_where_it_goes() -> None:
    # Task 10 step 8: published as vam_core_capture; mode view's path stays optional.
    schema = next(d.input_schema for d in hub_tool_definitions() if d.name == "vam_core_capture")
    assert "path" not in schema.get("required", [])
    assert "Saves/screenshots/vam-mcp" in schema["properties"]["path"]["description"]
    assert "path" not in CORE_TOOLS["vam_core_screenshot"].required


# --- apply_preset: a READ path, confined to the INSTALL not the writable scope (P3-05) ------------


async def test_apply_preset_requires_a_configured_scope() -> None:
    # Same fail-closed rule as screenshot: unconfigured must mean refuse, not "no guard".
    t = MockVamTransport()
    calls = _counting(t, "apply_preset")
    disp, queue = _make(t)  # no write_scope, so no install root to confine against
    res = await _run(
        disp.dispatch(
            "p", "c", "vam_core_apply_preset", {"atom": "Person", "path": "Custom/x.vap"}
        ),
        queue,
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_apply_preset_DISCOVERY_needs_no_path_and_is_not_scope_denied() -> None:
    # Omitting `path` asks the atom which preset stores it has. There is nothing to scope, so an
    # unconfigured scope must NOT block it -- the guard is on the path, not on the tool.
    t = MockVamTransport()
    calls = _counting(t, "apply_preset", content={"presetStorables": ["AppearancePresets"]})
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", "vam_core_apply_preset", {"atom": "Person"}), queue)
    assert res.ok
    assert len(calls) == 1


async def test_apply_preset_accepts_Custom_and_package_refs_but_refuses_an_escape(
    tmp_path: object,
) -> None:
    # The three cases that decide the tool is usable at all:
    #   Custom/... -- the STANDARD preset location, which the writable scope would have denied;
    #   Creator.Pack.1:/... -- a package ref, which the writable scope rejects as a stray colon;
    #   C:/Users/... -- an escape, which must be refused despite containing ":/".
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    (root / "Custom" / "Atom" / "Person" / "Appearance").mkdir(parents=True)
    t = MockVamTransport()
    calls = _counting(t, "apply_preset", content={"applied": True})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )
    try:
        local = await disp.dispatch(
            "p",
            "c",
            "vam_core_apply_preset",
            {"atom": "Person", "path": "Custom/Atom/Person/Appearance/Mia.vap"},
        )
        assert local.ok and len(calls) == 1

        ref = await disp.dispatch(
            "p",
            "c",
            "vam_core_apply_preset",
            {"atom": "Person", "path": "Creator.Looks.1:/Custom/Atom/Person/Appearance/Mia.vap"},
        )
        assert ref.ok and len(calls) == 2

        escape = await disp.dispatch(
            "p", "c", "vam_core_apply_preset", {"atom": "Person", "path": "C:/Users/x/.ssh/id_rsa"}
        )
        assert not escape.ok and escape.category == D011Category.PERMISSION_DENIED.value
        assert len(calls) == 2  # the escape never reached VaM
    finally:
        await queue.aclose()


# --- capture flags + the SLOW-but-non-mutating class (coroutine capture path) ---------------------


def test_screenshot_is_slow_class_but_still_a_read() -> None:
    # The capture is multi-frame in the bridge (settle -> WaitForEndOfFrame -> ReadPixels), so it
    # needs the SLOW lane tier; under READ a settling capture could be evicted mid-flight. It must
    # NOT acquire a write target on the way, or a read would start running the audio/Tier-0/1 gates.
    spec = CORE_TOOLS["vam_core_screenshot"]
    assert spec.op_class is OpClass.SLOW
    assert spec.declared is PermissionClass.READ
    assert spec.writes is False
    assert spec.audio_gated is False
    assert spec.slow_read is True
    assert _write_target(spec, {"path": "Saves/x.jpg"}) is None


def test_a_mutating_class_without_writes_still_raises() -> None:
    # slow_read is a NARROW escape hatch, not a hole: forgetting writes=True on a genuinely mutating
    # op never sets it, so that mistake still fails loudly at import time.
    with pytest.raises(ValueError, match="requires writes=True"):
        CoreToolSpec(
            "vam_core_bad",
            "bad",
            OpClass.MUTATE,
            PermissionClass.MUTATE,
            writes=False,
            audio_gated=False,
            required=(),
        )
    with pytest.raises(ValueError, match="requires writes=True"):
        CoreToolSpec(
            "vam_core_bad",
            "bad",
            OpClass.SLOW,
            PermissionClass.MUTATE,
            writes=False,
            audio_gated=False,
            required=(),
        )


def test_slow_read_cannot_be_combined_with_writes_or_a_non_slow_class() -> None:
    with pytest.raises(ValueError, match="drop writes=True"):
        CoreToolSpec(
            "vam_core_bad",
            "bad",
            OpClass.SLOW,
            PermissionClass.READ,
            writes=True,
            audio_gated=False,
            required=(),
            slow_read=True,
        )
    with pytest.raises(ValueError, match="only applies to OpClass.SLOW"):
        CoreToolSpec(
            "vam_core_bad",
            "bad",
            OpClass.READ,
            PermissionClass.READ,
            writes=False,
            audio_gated=False,
            required=(),
            slow_read=True,
        )


def test_capture_flags_are_accepted_and_unknown_args_still_rejected() -> None:
    ok = {
        "path": "Saves/shot.jpg",
        "includeUi": False,
        "settle": 8,
        "scale": 1.0,
        "quality": 90,
        "square": True,
        "size": 512,
    }
    assert validate_args("vam_core_screenshot", ok).wire_tool == "screenshot"
    # The union of required+optional is the ALLOWLIST, so a typo is refused rather than forwarded.
    with pytest.raises(CoreToolError, match="unexpected argument"):
        validate_args("vam_core_screenshot", {"path": "Saves/s.jpg", "includeUI": False})


async def test_capture_flags_reach_the_wire_unaltered(tmp_path: object) -> None:
    # The whole point of the flag set is that the BRIDGE sees it; a schema that accepts a flag and
    # then silently drops it before the transport call would pass a validate_args-only test.
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    calls = _counting(
        t, "screenshot", content={"path": "ok", "uiHidden": True, "blankFrame": False}
    )
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_screenshot",
            {"path": str(root / "Saves" / "shot.jpg"), "includeUi": False, "settle": 4},
        )
        assert res.ok, res.error
    finally:
        await queue.aclose()
    assert len(calls) == 1
    assert calls[0]["includeUi"] is False
    assert calls[0]["settle"] == 4
    # ...and the report comes BACK intact. The request direction alone would pass even if the gate
    # stack reshaped the response and dropped the very fields a caller must check (QA review
    # MINOR-5); this pins the round trip so a future response-rewrite has to break a test.
    assert isinstance(res.content, dict)
    assert res.content["uiHidden"] is True
    assert res.content["blankFrame"] is False


# --- P3-11 controller transform: the read/write split and the retargeted write gate --------------


def test_transform_read_and_write_are_separate_tools_with_different_classes() -> None:
    # One tool with optional write args would leave a caller unsure whether it read or moved, and
    # would force a read through the write gates.
    get_spec, set_spec = CORE_TOOLS["vam_core_get_transform"], CORE_TOOLS["vam_core_set_transform"]
    assert get_spec.op_class is OpClass.READ and get_spec.writes is False
    assert _write_target(get_spec, {"atom": "Person"}) is None
    assert set_spec.op_class is OpClass.SLOW and set_spec.writes is True
    assert set_spec.audio_gated is False  # moving a limb makes no sound


def test_play_and_stop_are_the_SAME_wire_op_with_opposite_FIXED_values() -> None:
    # Two named tools rather than one boolean, so an agent can never be unsure which it just did.
    play, stop = CORE_TOOLS["vam_core_scene_play"], CORE_TOOLS["vam_core_scene_stop"]
    assert play.wire_tool == stop.wire_tool == "freeze"
    assert play.fixed_args == {"on": "false"}
    assert stop.fixed_args == {"on": "true"}


def test_a_caller_CANNOT_turn_play_into_stop_by_passing_on() -> None:
    # The whole safety of two named tools rests on the value being the HUB's, not the caller's.
    # validate_args treats required+optional as the allowlist and `on` is in neither.
    with pytest.raises(CoreToolError):
        validate_args("vam_core_scene_play", {"on": "true"})
    with pytest.raises(CoreToolError):
        validate_args("vam_core_scene_stop", {"on": "false"})


def test_play_and_stop_carry_DISTINCT_write_targets_from_literals() -> None:
    # They take NO arguments, so there is nothing to read a target out of -- and inventing a fake
    # argument to satisfy the signature is what target_storable_literal exists to avoid. The params
    # differ so an operator can deny stopping without denying starting.
    assert _write_target(CORE_TOOLS["vam_core_scene_play"], {}) == WriteTarget(
        storable="scene", param="play"
    )
    assert _write_target(CORE_TOOLS["vam_core_scene_stop"], {}) == WriteTarget(
        storable="scene", param="stop"
    )


async def test_the_FIXED_value_actually_REACHES_THE_WIRE_for_play_and_stop() -> None:
    # The spec carrying fixed_args proves nothing about the DISPATCHER honouring them. This asserts
    # what VaM is actually asked to do -- the difference between a decision function and its caller.
    t = MockVamTransport()
    calls = _counting(t, "freeze", content={"frozen": False})
    disp, queue = _make(t)  # `_run` closes the queue, so both calls share one and close once
    try:
        await disp.dispatch("p", "c", "vam_core_scene_play", {})
        await disp.dispatch("p", "c", "vam_core_scene_stop", {})
    finally:
        await queue.aclose()
    assert [c.get("on") for c in calls] == ["false", "true"]


def test_diagnose_is_a_READ_and_repair_is_the_one_that_writes() -> None:
    # "Start here when it looks wrong" must be safe to call; only the fix mutates.
    diag = CORE_TOOLS["vam_core_diagnose_scene"]
    assert diag.op_class is OpClass.READ and diag.writes is False
    assert _write_target(diag, {}) is None
    repair = CORE_TOOLS["vam_core_repair_scene"]
    assert repair.op_class is OpClass.SLOW and repair.writes is True
    assert _write_target(repair, {"path": "Saves/scene/x.json"}) == WriteTarget(
        storable="Saves/scene/x.json", param="repair_scene"
    )


def test_diagnose_and_repair_default_to_the_LOADED_scene() -> None:
    # Both are callable with no arguments at all; the bridge falls back to LoadedSceneName.
    assert CORE_TOOLS["vam_core_diagnose_scene"].required == ()
    assert CORE_TOOLS["vam_core_repair_scene"].required == ()
    validate_args("vam_core_diagnose_scene", {})
    validate_args("vam_core_repair_scene", {})


def test_a_plugin_write_target_names_the_INDIVIDUAL_plugin() -> None:
    # So an operator can refuse ONE plugin rather than the whole capability.
    add = _write_target(
        CORE_TOOLS["vam_core_add_plugin"],
        {"scope": "scene", "url": "Creator.Pack.1:/Custom/Scripts/x/y.cslist"},
    )
    assert add == WriteTarget(
        storable="Creator.Pack.1:/Custom/Scripts/x/y.cslist", param="add_plugin"
    )
    rm = _write_target(CORE_TOOLS["vam_core_remove_plugin"], {"scope": "scene", "uid": "plugin#0"})
    assert rm == WriteTarget(storable="plugin#0", param="remove_plugin")


def test_listing_plugins_is_a_READ_and_carries_no_write_target() -> None:
    spec = CORE_TOOLS["vam_core_list_plugins"]
    assert spec.op_class is OpClass.READ and spec.writes is False
    assert _write_target(spec, {"scope": "scene"}) is None


def test_adding_a_plugin_is_SLOW_because_the_script_compiles_asynchronously() -> None:
    spec = CORE_TOOLS["vam_core_add_plugin"]
    assert spec.op_class is OpClass.SLOW and spec.writes is True
    # Removal is not slow: RemovePluginWithUID returns having done the work.
    assert CORE_TOOLS["vam_core_remove_plugin"].op_class is OpClass.MUTATE


def test_a_checkpoint_writes_a_file_but_mutates_no_scene_state() -> None:
    # Same shape as screenshot: SLOW because it is multi-frame, but it carries NO WriteTarget, so it
    # is never dragged through the audio/target gates. `slow_read` is the explicit opt-out that
    # keeps the mutating-class invariant honest.
    spec = CORE_TOOLS["vam_core_checkpoint"]
    assert spec.op_class is OpClass.SLOW and spec.slow_read is True
    assert spec.writes is False and spec.audio_gated is False
    assert _write_target(spec, {}) is None


def test_a_checkpoint_takes_NO_caller_supplied_path() -> None:
    # A path argument would make this "write a scene anywhere" and would need the whole WriteScope
    # apparatus. The bridge picks the filename inside its own directory; the label is sanitised.
    # `protect` names an EXISTING checkpoint the pruning must keep (a restore's own target); it is
    # never written to, so it is no destination -- the checkpoint still lands where the bridge says.
    spec = CORE_TOOLS["vam_core_checkpoint"]
    assert spec.required == ()
    assert set(spec.optional) == {"label", "protect"}
    with pytest.raises(CoreToolError):
        validate_args("vam_core_checkpoint", {"path": "Saves/anywhere.json"})


def test_RESTORE_is_gated_as_irreversible_but_CHECKPOINT_is_not() -> None:
    # A restore REPLACES the live scene, discarding everything unsaved -- the same destructiveness
    # that put load_scene in this class. Taking a checkpoint destroys nothing, so gating it the same
    # way would be friction with no safety behind it.
    assert "vam_core_restore" in IRREVERSIBLE_OPS
    assert IRREVERSIBLE_OPS["vam_core_restore"].wire_tool == "restore"
    assert IRREVERSIBLE_OPS["vam_core_restore"].required == ("checkpoint",)
    assert "vam_core_checkpoint" not in IRREVERSIBLE_OPS


def test_restore_publishes_the_two_call_pair() -> None:
    published = {d.name for d in hub_tool_definitions()}
    assert {"vam_core_restore", "vam_core_restore_commit"} <= published


def test_every_tool_DECLARES_the_permission_it_is_PUBLISHED_with() -> None:
    # Found by a P7-06 mutation sweep: a spec's `declared` class could drift from the published
    # definition's with every test still green, and the two decide different things (the spec's
    # gating vs what the client is told). Pinned for EVERY tool, so the next one cannot drift.
    published = {d.name: d.permission for d in hub_tool_definitions()}

    def as_published(name: str) -> str:  # a merged tool's member is published as the merged tool
        found = member_of(name)
        return name if found is None else found[0]

    drift = {
        name: (spec.declared, published.get(as_published(name)))
        for name, spec in CORE_TOOLS.items()
        if published.get(as_published(name)) is not spec.declared
    }
    assert drift == {}


def test_exactly_the_tools_whose_TARGET_NAME_is_caller_chosen_are_audio_gated() -> None:
    # These are the ops whose NAME cannot tell you whether they make a sound, so they run the
    # mandatory gate_audio chokepoint. Asserting the EXCLUSIVITY too, because a third tool joining
    # must be a deliberate decision, not a copy-paste.
    #
    # `vam_core_invoke_binding` (P4-29) is the deliberate addition: a Keybindings command is
    # addressed by a free-text name, so it can name an audio target exactly as an action can --
    # which is precisely what test_every_OTHER_writer_pins_its_param... refuses to let through
    # ungated.
    #
    # `vam_core_motion` (P1-14 b) is the second: its float-param drive names a free (storable,
    # param) target, a volume among them, so a ramp must meet the same AUDIO arm as set_param.
    # `vam_core_audio_output` (PM-3a, D-048) is the third: the one tool that may write audio
    # OUTPUT state, so it must see the target to refuse anything else.
    # Refusal audit phase 4b: vam_core_audio_output is a merged tool; its MEMBERS are gated.
    gated = {name for name, spec in CORE_TOOLS.items() if spec.audio_gated}
    assert gated == {
        "vam_core_audio_param",
        "vam_core_audio_action",
        "vam_core_audio_binding",
        "vam_core_audio_ramp",
        "vam_core_set_param",
        "vam_core_invoke_action",
        "vam_core_invoke_binding",
        "vam_core_motion",
    }


def test_invoke_actions_write_target_carries_the_ACTION_NAME_not_a_literal() -> None:
    # An operator must be able to deny ONE action rather than every action on its host storable, so
    # the target's param is the action name supplied per call.
    spec = CORE_TOOLS["vam_core_invoke_action"]
    target = _write_target(spec, {"atom": "P", "storable": "geometry", "action": "SaveToStore1"})
    assert target == WriteTarget(storable="geometry", param="SaveToStore1")


def test_invoke_actions_DISCOVERY_call_has_a_storable_target_and_no_param() -> None:
    # Omitting `action` is the discovery call. It must still carry a target (the storable is a real
    # deny key) but has no action to name -- and must not raise reaching for an absent argument.
    spec = CORE_TOOLS["vam_core_invoke_action"]
    target = _write_target(spec, {"atom": "P", "storable": "geometry"})
    assert target == WriteTarget(storable="geometry", param=None)


# --- scope as an alternative to atom (P4-27 follow-up: invoke_action/get_param/set_param) --------
#
# A SESSION plugin's host atom has an EMPTY uid (`bepinex/VamMcpBridge.cs`'s `ResolveAtom`), so
# `atom` can never name it -- `scope='session'`/`'scene'` is the only address that reaches it.
# `atom` moved out of `required` into `optional` on the CoreToolSpec table to make room for that;
# these tests are what proves the move did not just make `atom` silently unpassable-required.

_SCOPE_TOOLS_AND_ARGS: tuple[tuple[str, dict[str, object]], ...] = (
    ("vam_core_get_param", {"storable": "S", "param": "p"}),
    ("vam_core_set_param", {"storable": "S", "param": "p", "value": 1}),
    ("vam_core_invoke_action", {"storable": "S", "action": "a"}),
)


@pytest.mark.parametrize("name,rest", _SCOPE_TOOLS_AND_ARGS)
def test_scope_session_or_scene_needs_no_atom_at_all(name: str, rest: dict[str, object]) -> None:
    # The case that was IMPOSSIBLE before this fix: no way to express "no atom, just the session/
    # scene host" for these three tools.
    for scope in ("session", "scene"):
        spec = validate_args(name, {"scope": scope, **rest})
        assert spec.wire_tool in {"get_param", "set_param", "invoke_action"}


@pytest.mark.parametrize("name,rest", _SCOPE_TOOLS_AND_ARGS)
def test_atom_is_still_required_when_scope_is_atom_or_omitted(
    name: str, rest: dict[str, object]
) -> None:
    # `atom` moving to `optional` must not make it silently skippable in the ordinary case --
    # that is the overwhelmingly common call shape, and this is the "did not weaken validation"
    # half of the acceptance clause.
    with pytest.raises(CoreToolError, match="atom.*required|required.*atom"):
        validate_args(name, dict(rest))  # scope omitted (defaults to 'atom'), no atom given
    with pytest.raises(CoreToolError, match="atom.*required|required.*atom"):
        validate_args(name, {"scope": "atom", **rest})  # explicit scope='atom', still no atom
    # Blank/whitespace-only is refused too, same as the old required-string check used to do.
    with pytest.raises(CoreToolError):
        validate_args(name, {"atom": "   ", **rest})
    # The ordinary shape still works.
    assert validate_args(name, {"atom": "Person", **rest}) is not None


@pytest.mark.parametrize("name,rest", _SCOPE_TOOLS_AND_ARGS)
def test_atom_and_a_host_selecting_scope_together_is_refused_not_silently_resolved(
    name: str, rest: dict[str, object]
) -> None:
    # THE DELIBERATE DECISION: naming both is ambiguous (scope selects the host atom itself), so
    # it is refused rather than one silently winning -- the "picking would be right only by
    # accident" trap this project names as its own root cause elsewhere (fixed_args).
    for scope in ("session", "scene"):
        with pytest.raises(CoreToolError, match="ambiguous"):
            validate_args(name, {"atom": "Person", "scope": scope, **rest})
    # scope='atom' (the default) together with 'atom' is the ORDINARY case, not ambiguous.
    assert validate_args(name, {"atom": "Person", "scope": "atom", **rest}) is not None


@pytest.mark.parametrize("name,rest", _SCOPE_TOOLS_AND_ARGS)
def test_an_unrecognised_scope_value_is_refused(name: str, rest: dict[str, object]) -> None:
    with pytest.raises(CoreToolError, match="scope"):
        validate_args(name, {"atom": "Person", "scope": "global", **rest})


async def test_scope_session_reaches_the_wire_with_no_atom_argument_at_all() -> None:
    # End to end through the real dispatcher: the wire call VaM's bridge receives carries `scope`
    # and no `atom` key, matching the bridge's own `ResolveAtom` contract.
    t = MockVamTransport()
    calls = _counting(t, "invoke_action", content={"invoked": True})
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p", "c", "vam_core_invoke_action", {"scope": "session", "storable": "S", "action": "a"}
        ),
        queue,
    )
    assert res.ok, res.error
    assert len(calls) == 1
    assert calls[0].get("scope") == "session"
    assert "atom" not in calls[0]


async def test_scope_session_root_of_trust_pref_is_still_denied_before_the_transport() -> None:
    # SECURITY: the Tier-0/1 target-deny must not be bypassable by addressing the SAME storable via
    # scope instead of atom -- it keys on (storable, param) only, never on how the atom was named.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_set_param",
            {
                "scope": "session",
                "storable": "AtomControl",
                "param": "enablePlugins",
                "value": True,
            },
        ),
        queue,
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


def test_write_target_ignores_ATOM_and_SCOPE_entirely_the_security_property() -> None:
    # THE SECURITY PROOF (not just an assertion of intent): _write_target reads storable + the
    # target-param-arg only. Feeding it 'atom' vs 'scope'-shaped arguments for the SAME storable and
    # param/action produces the IDENTICAL WriteTarget -- so scope-based addressing changes WHICH
    # ATOM a call reaches, but cannot change the (storable, param) the deny-list and gate_audio see.
    atom_shaped = _write_target(
        CORE_TOOLS["vam_core_set_param"],
        {"atom": "Person", "storable": "HeadAudioSource", "param": "volume", "value": 1},
    )
    scope_shaped = _write_target(
        CORE_TOOLS["vam_core_set_param"],
        {"scope": "session", "storable": "HeadAudioSource", "param": "volume", "value": 1},
    )
    assert atom_shaped == scope_shaped == WriteTarget(storable="HeadAudioSource", param="volume")

    atom_action = _write_target(
        CORE_TOOLS["vam_core_invoke_action"],
        {"atom": "Person", "storable": "HeadAudioSource", "action": "PlayNow"},
    )
    scope_action = _write_target(
        CORE_TOOLS["vam_core_invoke_action"],
        {"scope": "scene", "storable": "HeadAudioSource", "action": "PlayNow"},
    )
    assert atom_action == scope_action == WriteTarget(storable="HeadAudioSource", param="PlayNow")


def test_a_move_carries_a_write_target_built_from_the_controller() -> None:
    # The Tier-0/1 target-deny needs a (storable, param). A FreeControllerV3 is neither, so the pair
    # is retargeted rather than faked with invented arguments.
    target = _write_target(
        CORE_TOOLS["vam_core_set_transform"], {"atom": "Person", "controller": "hipControl"}
    )
    assert target is not None
    assert target.storable == "hipControl"
    assert target.param == "transform"


def test_set_transform_requires_naming_the_controller() -> None:
    # Deliberately NOT optional on the write, though it is on the read: a mutation should say what
    # it is moving rather than defaulting to whichever controller VaM calls "main".
    with pytest.raises(CoreToolError, match="missing required argument"):
        validate_args("vam_core_set_transform", {"atom": "Person"})
    assert validate_args("vam_core_get_transform", {"atom": "Person"}).writes is False


async def test_a_move_reaches_the_wire_and_its_verdict_comes_back(tmp_path: object) -> None:
    t = MockVamTransport()
    calls = _counting(
        t,
        "transform",
        content={"held": False, "driftFromTargetM": "0.31", "note": "move the LINK TARGET"},
    )
    disp, queue = _make(t)
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_set_transform",
            {"atom": "Person", "controller": "hip", "position": {"x": 1.0, "y": 2.0, "z": 3.0}},
        )
        assert res.ok, res.error
    finally:
        await queue.aclose()
    assert len(calls) == 1
    assert calls[0]["position"] == {"x": 1.0, "y": 2.0, "z": 3.0}
    # held=false is a SUCCESSFUL call reporting an unsuccessful move. The distinction has to survive
    # the gate stack, or an agent cannot tell "the tool broke" from "the scene refused".
    assert isinstance(res.content, dict)
    assert res.content["held"] is False
    assert "LINK TARGET" in str(res.content["note"])


def test_both_transform_tools_are_published_with_the_right_permission() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    assert defs["vam_core_get_transform"].permission is PermissionClass.READ
    assert defs["vam_core_set_transform"].permission is PermissionClass.MUTATE


# --- P3-14 atom lifecycle ------------------------------------------------------------------------


def test_add_atom_is_slow_and_denies_on_the_atom_TYPE() -> None:
    # An add has no storable to key a target on, but the TYPE is the meaningful policy question:
    # "may this principal add a Person" is answerable; "which storable does an add touch" is not.
    spec = CORE_TOOLS["vam_core_add_atom"]
    assert spec.op_class is OpClass.SLOW and spec.writes is True
    target = _write_target(spec, {"type": "Person"})
    assert target is not None and target.storable == "Person" and target.param == "add_atom"


def test_atom_state_targets_the_atom() -> None:
    target = _write_target(CORE_TOOLS["vam_core_set_atom_state"], {"atom": "Person", "on": False})
    assert target is not None and target.storable == "Person"


async def test_add_atom_reaches_the_wire_and_the_adjusted_id_comes_back() -> None:
    # idWasAdjusted MUST survive to the caller: an agent that kept using its requested id after a
    # collision would be addressing the OLD atom while believing it had a new one.
    t = MockVamTransport()
    calls = _counting(t, "add_atom", content={"created": "Cube#2", "idWasAdjusted": True})
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch("p", "c", "vam_core_add_atom", {"type": "Cube", "id": "Cube"}), queue
    )
    assert res.ok and len(calls) == 1
    assert isinstance(res.content, dict)
    assert res.content["created"] == "Cube#2"
    assert res.content["idWasAdjusted"] is True


async def test_atom_state_forwards_a_false_without_losing_it() -> None:
    # `on: False` is the argument most likely to be dropped or mis-coerced on the way to the wire.
    t = MockVamTransport()
    calls = _counting(t, "set_atom_state", content={"on": False, "hidden": False})
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch("p", "c", "vam_core_set_atom_state", {"atom": "Cube", "on": False}), queue
    )
    assert res.ok and calls[0]["on"] is False


def test_both_atom_tools_are_published_as_mutations() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    assert defs["vam_core_add_atom"].permission is PermissionClass.MUTATE
    assert defs["vam_core_set_atom_state"].permission is PermissionClass.MUTATE


# --- P3-03 on-demand content mount ---------------------------------------------------------------


def test_mount_package_is_a_slow_mutation_targeted_on_the_package() -> None:
    # It changes no scene state, but it DOES change the process-wide index a later apply resolves
    # through -- so it carries a target and runs the same deny path as any other mutation.
    spec = CORE_TOOLS["vam_core_mount_package"]
    assert spec.op_class is OpClass.SLOW and spec.writes is True and spec.slow_read is False
    target = _write_target(spec, {"package": "Creator.Pack.1"})
    assert target is not None
    assert target.storable == "Creator.Pack.1" and target.param == "mount_package"


async def test_mount_package_reaches_the_wire_and_a_false_mount_survives_the_gates() -> None:
    # mounted=false is a SUCCESSFUL call reporting an unusable package. If that collapsed into a
    # generic ok, an agent would go on to add an item that cannot possibly appear.
    t = MockVamTransport()
    calls = _counting(
        t,
        "mount_package",
        content={"mounted": False, "entryCount": 0, "complete": False, "failures": ["no entries"]},
    )
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch("p", "c", "vam_core_mount_package", {"package": "Creator.Pack.1"}), queue
    )
    assert res.ok and len(calls) == 1
    assert calls[0]["package"] == "Creator.Pack.1"
    assert isinstance(res.content, dict)
    assert res.content["mounted"] is False
    assert res.content["complete"] is False


async def test_mount_package_rejects_an_argument_that_is_not_in_the_schema() -> None:
    # The allowlist is the point: an unknown argument must be refused, never quietly forwarded.
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError):
            await _run(
                disp.dispatch(
                    "p", "c", "vam_core_mount_package", {"package": "P.1", "force": True}
                ),
                queue,
            )
    finally:
        await queue.aclose()


def test_mount_package_is_published_as_a_mutation() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    assert defs["vam_core_mount_package"].permission is PermissionClass.MUTATE


# --- P3-06 wear item -----------------------------------------------------------------------------


def test_wear_item_is_a_slow_mutation_targeted_on_the_person() -> None:
    spec = CORE_TOOLS["vam_core_wear_item"]
    assert spec.op_class is OpClass.SLOW and spec.writes is True and spec.slow_read is False
    target = _write_target(spec, {"atom": "Person", "item": "P.1:/Custom/x.vam"})
    assert target is not None
    assert target.storable == "Person" and target.param == "wear_item"


async def test_a_wear_that_loaded_nothing_survives_the_gates_as_a_successful_call() -> None:
    # worn=false is a SUCCESSFUL call reporting that the mesh never arrived. If that collapsed into
    # a generic ok, an agent would photograph an empty body and call it dressed.
    t = MockVamTransport()
    calls = _counting(
        t,
        "wear_item",
        content={"worn": False, "status": "load_timeout", "retryable": True, "subStorables": []},
    )
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_wear_item",
            {"atom": "Person", "item": "P.1:/Custom/Clothing/Female/a/b.vam"},
        ),
        queue,
    )
    assert res.ok and len(calls) == 1
    assert calls[0]["item"] == "P.1:/Custom/Clothing/Female/a/b.vam"
    assert isinstance(res.content, dict)
    assert res.content["worn"] is False
    assert res.content["retryable"] is True


async def test_wear_item_forwards_a_false_worn_without_losing_it() -> None:
    # `worn: False` is the argument most likely to be dropped or coerced on the way to the wire --
    # and dropping it would silently turn "take it off" into "put it on".
    t = MockVamTransport()
    calls = _counting(t, "wear_item", content={"worn": False, "status": "removed"})
    disp, queue = _make(t)
    res = await _run(
        disp.dispatch(
            "p",
            "c",
            "vam_core_wear_item",
            {"atom": "Person", "item": "P.1:/Custom/Clothing/Female/a/b.vam", "worn": False},
        ),
        queue,
    )
    assert res.ok and calls[0]["worn"] is False


def test_wear_item_is_published_as_a_mutation() -> None:
    # Task 10 step 7: published as vam_core_wear (mode item); the member stays a MUTATE record.
    from vam_mcp.router import hub_tool_definitions
    from vam_mcp.tools import records

    defs = {d.name: d for d in hub_tool_definitions()}
    assert defs["vam_core_wear"].permission is PermissionClass.MUTATE
    assert records()["vam_core_wear_item"].definition.permission is PermissionClass.MUTATE


# --- composition: list_atoms output must be USABLE as another tool's input -----------------------


async def test_positions_come_back_as_numbers_so_tools_compose() -> None:
    # THE defect this exists for, found live: VaM's SimpleJSON sends every scalar as a quoted
    # string, so headPosition arrived as {"x": "0", "y": "1.62", ...}. Feeding that straight into a
    # tool whose schema says `number` -- the obvious agent move -- failed validation. It stayed
    # invisible because every driver here happened to call float() by hand first.
    t = MockVamTransport()
    t.set_response(
        "list_atoms",
        {
            "items": [
                {
                    "id": "Person",
                    "type": "Person",
                    "position": {"x": "0", "y": "0", "z": "0"},
                    "headPosition": {"x": "0", "y": "1.622025", "z": "-0.02025626"},
                }
            ],
            "total": 1,
        },
    )
    disp, queue = _make(t)
    res = await _run(disp.list_atoms("p", "c", {}), queue)
    assert res.ok
    assert isinstance(res.content, dict)
    head = res.content["items"][0]["headPosition"]
    assert head == {"x": 0.0, "y": 1.622025, "z": -0.02025626}
    assert all(isinstance(v, float) for v in head.values())


async def test_a_non_numeric_axis_is_left_alone_not_invented() -> None:
    # Normalising a known representation is not the same as guessing. Anything that does not parse
    # must survive untouched rather than becoming 0.0.
    t = MockVamTransport()
    t.set_response(
        "list_atoms",
        {"items": [{"id": "A", "position": {"x": "1", "y": "nan-ish", "z": None}}], "total": 1},
    )
    disp, queue = _make(t)
    res = await _run(disp.list_atoms("p", "c", {}), queue)
    assert isinstance(res.content, dict)
    pos = res.content["items"][0]["position"]
    assert pos["x"] == 1.0
    assert pos["y"] == "nan-ish"
    assert pos["z"] is None


# --- P3-10 light rig: a COMPOSITE that must keep every sub-op's gates ----------------------------


def _rig_disp(t: MockVamTransport) -> tuple[CoreDispatcher, SerialOpQueue]:
    t.set_response("add_atom", {"created": "McpLightKey"})
    t.set_response("set_param", "ok")
    t.set_response("transform", {"held": True})
    return _make(t)


async def test_the_rig_composes_add_param_and_aim_for_every_light() -> None:
    # The point of building this as a composite: if the primitives are the right shape it needs no
    # new bridge code at all. This asserts the composition actually happens.
    t = MockVamTransport()
    adds = _counting(t, "add_atom", content={"created": "L"})
    params = _counting(t, "set_param", content="ok")
    aims = _counting(t, "transform", content={"held": True})
    disp, queue = _make(t)
    res = await _run(disp.add_light_rig("p", "c", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}}), queue)
    assert res.ok, res.error
    assert len(adds) == 3  # three_point default
    assert len(aims) == 3  # every light is AIMED, not just placed
    # 8 per light: type/intensity/range/shadowStrength/shadowResolution/renderType/spotAngle
    # (all three are Spots) + color, which P3-12 made reachable. Spelled out rather than left as
    # a bare number, so a future change that drops one is a visible edit here rather than a
    # quietly adjusted total.
    assert len(params) == 3 * 8
    assert {p["param"] for p in params} == {
        "type",
        "intensity",
        "range",
        "shadowStrength",
        "shadowResolution",
        "renderType",
        "spotAngle",
        "color",
    }
    assert all(a["type"] == "InvisibleLight" for a in adds)


async def test_force_pixel_reaches_the_wire_for_every_light() -> None:
    # The setting that decides whether the rig works on someone else's machine. If it stops being
    # sent, nothing else in the response changes -- which is exactly why it needs its own test.
    t = MockVamTransport()
    params = _counting(t, "set_param", content="ok")
    _counting(t, "add_atom", content={"created": "L"})
    _counting(t, "transform", content={"held": True})
    disp, queue = _make(t)
    await _run(disp.add_light_rig("p", "c", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}}), queue)
    render_types = [p["value"] for p in params if p["param"] == "renderType"]
    assert render_types == ["ForcePixel"] * 3


async def test_a_partial_rig_is_reported_as_INCOMPLETE_not_as_success() -> None:
    # A rig where the lights landed but a parameter did not can LOOK lit and still be wrong. ok=True
    # (the lights are real and must be cleanable) but complete=False, with the failing stage named.
    t = MockVamTransport()
    _counting(t, "add_atom", content={"created": "L"})
    _counting(t, "transform", content={"held": True})

    async def failing_param(args: dict[str, object]) -> VamResponse:
        if args.get("param") == "renderType":
            return VamResponse(ok=False, content=None, error="nope", category="internal")
        return VamResponse(ok=True, content="ok")

    t.on_call("set_param", failing_param)
    disp, queue = _make(t)
    res = await _run(disp.add_light_rig("p", "c", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}}), queue)
    assert res.ok  # the lights exist
    assert isinstance(res.content, dict)
    assert res.content["complete"] is False
    assert any("renderType" in f["stage"] for f in res.content["failures"])


async def test_nothing_created_is_a_failure_not_a_partial() -> None:
    t = MockVamTransport()
    t.set_response("add_atom", None, ok=False)
    disp, queue = _make(t)
    res = await _run(disp.add_light_rig("p", "c", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}}), queue)
    assert not res.ok
    assert isinstance(res.content, dict) and res.content["created"] == []


async def test_the_colour_tint_is_applied_now_that_P3_12_landed() -> None:
    # P3-12 (JSONStorableColor) is not built, so the warm/cool tint cannot be applied. The response
    # says so rather than letting a caller assume the rig is fully realised.
    t = MockVamTransport()
    _rig_disp(t)
    disp, queue = _make(t)
    t.set_response("add_atom", {"created": "L"})
    t.set_response("set_param", "ok")
    t.set_response("transform", {"held": True})
    res = await _run(disp.add_light_rig("p", "c", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}}), queue)
    assert isinstance(res.content, dict)
    # Was False while JSONStorableColor was unbuilt; P3-12 landed it, so the rig really tints now.
    assert res.content["colorApplied"] is True


async def test_a_bad_aim_or_preset_is_a_caller_error() -> None:
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError, match="'aim' is required"):
            await disp.add_light_rig("p", "c", {})
        with pytest.raises(CoreToolError, match="unknown lighting preset"):
            await disp.add_light_rig("p", "c", {"aim": {"x": 0, "y": 1, "z": 0}, "preset": "noir"})
    finally:
        await queue.aclose()


# --- describe_atom introspection (P1-17: mandatory narrowing + pagination + budget guard) ---------


async def test_describe_atom_requires_an_atom() -> None:
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError):  # no atom
            await disp.describe_atom("p", "c", {"category": "morphs"})
    finally:
        await queue.aclose()


async def test_describe_atom_without_a_filter_lists_the_storables_and_says_how_to_narrow() -> None:
    # Refusal audit phase 6a (#64): "show me everything on this atom" gets the atom's storables
    # (the bridge's level-1 listing, paged) and how to go deeper -- never the ~10k-morph dump.
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": ["control", "geometry"], "total": 2})
    disp, queue = _make(t)
    try:
        res = await disp.describe_atom("p", "c", {"atom": "Person"})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    wire = t.sent_frames[-1][1]
    assert not set(wire) & {"storable", "category", "keyword"}
    assert isinstance(res.content, dict)
    assert res.content["items"] == ["control", "geometry"]
    assert "storable" in res.content["listed"] and "keyword" in res.content["listed"]


async def test_describe_atom_can_target_a_SESSION_plugin_which_has_no_atom_uid() -> None:
    # P4-29 residual. Every other storable-facing tool (get_param/set_param/invoke_action/bindings)
    # can address a session plugin by scope, because its host atom's uid is the EMPTY STRING and no
    # uid can name it. describe_atom could not -- so an agent could INVOKE BrowserAssist's commands
    # and had no way to introspect the 168 params behind them. The bridge's DescribeAtom already
    # honoured `scope`; only the hub's dispatch hard-required `atom`.
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def handler(args: dict[str, object]) -> VamResponse:
        seen.append(dict(args))
        return VamResponse(ok=True, content={"items": ["enabled"], "total": 1})

    t.on_call("describe_atom", handler)
    disp, queue = _make(t)
    res = await _run(
        disp.describe_atom(
            "p", "c", {"scope": "session", "storable": "plugin#0_JayJayWon.BrowserAssist"}
        ),
        queue,
    )
    assert res.ok, res.error
    # The scope must REACH THE WIRE. A hub that accepted it and dropped it would pass a test that
    # only checked `res.ok` -- the bridge would then resolve scope='atom' with no atom and refuse.
    assert seen and seen[0].get("scope") == "session"
    assert "atom" not in seen[0]


async def test_describe_atom_carries_PARAM_MATCHES_and_the_HONESTY_note_to_the_agent() -> None:
    # P7-10: a keyword at the atom level also returns {storable, param} pairs; the bridge's
    # storable/param match counts must reach the agent. And a pre-existing loss found on the way:
    # the hub's page envelope was REBUILT from items/total alone, so the bridge's P1-27 honesty
    # fields (complete:false + note -- "morphs resolve on demand, absence is not proof") never
    # arrived.
    t = MockVamTransport()

    async def handler(args: dict[str, object]) -> VamResponse:
        return VamResponse(
            ok=True,
            content={
                "items": ["AtomControl", {"storable": "AtomControl", "param": "freezePhysics"}],
                "total": 2,
                "storableMatches": 1,
                "paramMatches": 1,
                "complete": False,
                "note": "not exhaustive: " + "x" * 5000,
            },
        )

    t.on_call("describe_atom", handler)
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "Person", "keyword": "freeze"}), queue)
    assert res.ok, res.error
    c = res.content
    assert {"storable": "AtomControl", "param": "freezePhysics"} in c["items"]
    assert c["paramMatches"] == 1 and c["storableMatches"] == 1
    assert c["complete"] is False
    assert c["note"].startswith("not exhaustive")
    assert len(c["note"]) < 1000  # bridge text is capped like an item, never passed unbounded


async def test_describe_atom_caps_a_PLUGIN_CHOSEN_param_name_in_a_pair() -> None:
    # A {storable, param} pair carries a param name a third-party plugin chose: untrusted length.
    t = MockVamTransport()
    long_name = "p" * 5000

    async def handler(args: dict[str, object]) -> VamResponse:
        return VamResponse(
            ok=True, content={"items": [{"storable": "plugin#0_X", "param": long_name}], "total": 1}
        )

    t.on_call("describe_atom", handler)
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "Person", "keyword": "p"}), queue)
    assert res.ok, res.error
    pair = res.content["items"][0]
    assert len(pair["param"]) < 1000
    # Review of P7-10: a cut name is not a usable handle; say so instead of passing it off as one.
    assert pair["truncated"] is True


async def test_list_atoms_ids_are_NEVER_cut_by_the_describe_cap() -> None:
    # Review of P7-10: list_atoms pages share the describe page shaper, so the new dict capping
    # silently truncated a long atom id -- an unresolvable handle shown as a real one.
    t = MockVamTransport()
    long_id = "A" * 400
    t.set_response("list_atoms", {"items": [{"id": long_id, "type": "Person"}], "total": 1})
    disp, queue = _make(t)
    res = await _run(disp.list_atoms("p", "c", {}), queue)
    assert res.ok, res.error
    assert res.content["items"][0]["id"] == long_id


@pytest.mark.parametrize(
    ("bridge", "expected"),
    [
        ({"complete": "false"}, {"complete": False}),  # SimpleJSON's real wire form
        ({"complete": "true"}, {"complete": True}),
        ({"storableMatches": "3", "paramMatches": 4}, {"storableMatches": 3, "paramMatches": 4}),
        ({"searchMs": "12.5"}, {"searchMs": 12.5}),
    ],
)
async def test_describe_atom_passthrough_decodes_the_wire_forms(
    bridge: dict[str, object], expected: dict[str, object]
) -> None:
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": ["x"], "total": 1, **bridge})
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "P", "keyword": "x"}), queue)
    for key, value in expected.items():
        assert res.content[key] == value


async def test_describe_atom_omits_what_the_bridge_did_not_send_or_sent_garbled() -> None:
    # "Unreadable is never 0": a count that does not decode is left out, not reported as zero; a
    # storable-level page carries no match counts at all.
    t = MockVamTransport()
    t.set_response(
        "describe_atom",
        {"items": ["x"], "total": 1, "storableMatches": "lots", "complete": "maybe"},
    )
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "P", "keyword": "x"}), queue)
    assert "storableMatches" not in res.content
    assert "paramMatches" not in res.content
    assert "complete" not in res.content


def test_describe_atom_TELLS_agents_a_keyword_searches_param_names() -> None:
    desc = {d.name: d for d in hub_tool_definitions()}["vam_core_describe_atom"]
    assert "param" in desc.input_schema["properties"]["keyword"]["description"].lower()


async def test_describe_atom_refuses_atom_AND_scope_together_like_its_siblings() -> None:
    # Ambiguity is refused, never silently resolved -- the same rule (and the same shared validator)
    # get_param/set_param/invoke_action/bindings follow.
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError, match="ambiguous"):
            await disp.describe_atom(
                "p", "c", {"atom": "Person", "scope": "session", "storable": "plugin#0_X"}
            )
    finally:
        await queue.aclose()


def test_the_bindings_tools_are_scope_capable_at_the_HUB_not_only_at_the_bridge() -> None:
    # The live run reached the BRIDGE's ambiguity refusal, which means the hub was forwarding a
    # contradictory call rather than catching it. Every scope-capable tool refuses this before the
    # wire; these two were left out of that set when they were added.
    with pytest.raises(CoreToolError, match="ambiguous"):
        validate_args(
            "vam_core_invoke_binding",
            {"scope": "session", "atom": "Person", "storable": "s", "name": "n"},
        )
    with pytest.raises(CoreToolError, match="required"):
        validate_args("vam_core_bindings", {})  # scope defaults to 'atom', which needs an atom
    # ... and the legitimate shapes still pass
    validate_args("vam_core_bindings", {"scope": "session"})
    validate_args("vam_core_bindings", {"atom": "Person"})


async def test_vam_invoke_on_a_CORE_tool_goes_through_the_SAME_gated_dispatch() -> None:
    """`vam_invoke` forwards ANY name to `invoke()`, core names included -- and `invoke()` had its
    own second path with two defects a review seat found:

    * it sent `target_def.name` as the wire tool ("a first-party tool's name IS its wire op"), which
      is true of NO core tool -- every one is `vam_core_x` against a wire op `x`. So a core tool
      called this way reached the bridge as an op that does not exist.
    * the name-keyed audio guard lives in `dispatch` and was never consulted here, so
      `vam_core_invoke_binding{name: "Toggle Mute"}` walked past it. It failed anyway -- because of
      the routing bug above, not because anything refused it. A guard that holds by accident is not
      a guard.

    Both close the same way: a core name delegates to `dispatch`, which is the path the router uses
    for every other caller. One gated path, not two.
    """
    t = MockVamTransport()
    seen: list[str] = []

    async def spy(tool: str, args: dict[str, object]) -> VamResponse:
        seen.append(tool)
        return VamResponse(ok=True, content={})

    for wire in ("bindings", "vam_core_invoke_binding"):

        def route(args: dict[str, object], w: str = wire) -> Awaitable[VamResponse]:
            return spy(w, args)

        t.on_call(wire, route)
    disp, queue = _make(t)
    disp.registry = None  # invoke() needs a registry only for the PROVIDER path

    res = await _run(
        disp.invoke(
            "p",
            "c",
            "vam_core_invoke_binding",
            {"scope": "session", "storable": "plugin#5_MV", "name": "Toggle Mute"},
        ),
        queue,
    )
    assert not res.ok
    assert res.category == D011Category.PERMISSION_DENIED.value
    assert seen == []  # refused BEFORE the wire, on the guard rather than on a bad op name


async def test_vam_invoke_on_a_CORE_tool_reaches_the_RIGHT_wire_op() -> None:
    t = MockVamTransport()
    seen: list[str] = []

    async def spy(tool: str, args: dict[str, object]) -> VamResponse:
        seen.append(tool)
        return VamResponse(ok=True, content={"providers": [], "probed": 0})

    for wire in ("bindings", "vam_core_bindings"):

        def route(args: dict[str, object], w: str = wire) -> Awaitable[VamResponse]:
            return spy(w, args)

        t.on_call(wire, route)
    disp, queue = _make(t)
    disp.registry = None

    res = await _run(disp.invoke("p", "c", "vam_core_bindings", {"scope": "session"}), queue)
    assert res.ok, res.error
    assert seen == ["bindings"]  # NOT "vam_core_bindings", which is not an op the bridge has


def test_the_PLUGIN_tools_also_refuse_atom_alongside_a_host_scope() -> None:
    # The last inconsistency in this family. list_plugins/add_plugin/remove_plugin took `atom` and
    # SILENTLY IGNORED it for scope='scene'/'session' -- the exact behaviour
    # `_validate_scope_and_atom`'s docstring calls out as "right only by accident, with the caller
    # never told which one won". A caller who passes `atom: "Person"` with scope='session' believes
    # they are targeting the Person; nothing tells them otherwise, and for add_plugin/remove_plugin
    # that means loading or REMOVING a plugin somewhere they did not intend.
    for tool, extra in (
        ("vam_core_list_plugins", {}),
        ("vam_core_add_plugin", {"url": "Creator.Pack.1:/Custom/Scripts/x/x.cslist"}),
        ("vam_core_remove_plugin", {"uid": "plugin#0"}),
    ):
        with pytest.raises(CoreToolError, match="ambiguous"):
            validate_args(tool, {"scope": "session", "atom": "Person", **extra})
        # the legitimate shapes are untouched
        validate_args(tool, {"scope": "session", **extra})
        validate_args(tool, {"scope": "atom", "atom": "Person", **extra})


def test_the_PUBLISHED_describe_atom_schema_actually_offers_scope() -> None:
    # A capability the dispatch supports and the SCHEMA forbids is a capability no client can use:
    # the published schema is `additionalProperties: false`, so `scope` would be rejected before it
    # ever reached the code the tests above exercise. Reading it out of `core_tool_definitions()` --
    # the same list a client is handed -- is what keeps this from passing against a schema nobody
    # ships.
    schema = next(
        d.input_schema for d in core_tool_definitions() if d.name == "vam_core_describe_atom"
    )
    assert "scope" in schema["properties"]
    # `atom` must no longer be schema-REQUIRED, or scope='session' is unreachable; the shared
    # validator is what still demands it whenever scope is 'atom'.
    assert "atom" not in schema.get("required", [])


async def test_describe_atom_returns_a_bounded_paging_envelope() -> None:
    t = MockVamTransport()

    async def handler(args: dict[str, object]) -> VamResponse:
        offset, limit = int(str(args["offset"])), int(str(args["limit"]))
        items = [f"morph_{i}" for i in range(offset, offset + limit)]
        return VamResponse(ok=True, content={"items": items, "total": 500})

    t.on_call("describe_atom", handler)
    disp, queue = _make(t)
    res = await _run(
        disp.describe_atom(
            "p", "c", {"atom": "Person", "category": "morphs", "offset": 0, "limit": 50}
        ),
        queue,
    )
    assert res.ok
    content = res.content
    assert isinstance(content, dict)
    assert len(content["items"]) == 50
    assert content["total"] == 500 and content["offset"] == 0 and content["limit"] == 50
    assert content["has_more"] is True


async def test_describe_atom_caps_an_over_returning_vam_side() -> None:
    # Token-budget guarantee: if VaM ignores the page size and returns 10k, the agent sees <= MAX.
    t = MockVamTransport()

    async def flood(_args: dict[str, object]) -> VamResponse:
        return VamResponse(
            ok=True, content={"items": [f"m{i}" for i in range(10000)], "total": 10000}
        )

    t.on_call("describe_atom", flood)
    disp, queue = _make(t)
    res = await _run(
        disp.describe_atom("p", "c", {"atom": "Person", "category": "morphs", "limit": 10000}),
        queue,
    )
    assert res.ok
    content = res.content
    assert isinstance(content, dict)
    assert len(content["items"]) == DESCRIBE_MAX_PAGE  # hard-capped hub-side
    assert content["has_more"] is True
    assert len(json.dumps(content)) < 20000  # the serialized page stays small


async def test_describe_atom_forwards_pagination_and_computes_has_more() -> None:
    t = MockVamTransport()
    seen: dict[str, int] = {}

    async def handler(args: dict[str, object]) -> VamResponse:
        seen["offset"], seen["limit"] = int(str(args["offset"])), int(str(args["limit"]))
        items = [f"m{i}" for i in range(seen["offset"], min(seen["offset"] + seen["limit"], 120))]
        return VamResponse(ok=True, content={"items": items, "total": 120})

    t.on_call("describe_atom", handler)
    disp, queue = _make(t)
    res = await _run(
        disp.describe_atom("p", "c", {"atom": "P", "keyword": "eye", "offset": 100, "limit": 50}),
        queue,
    )
    assert res.ok
    assert seen == {"offset": 100, "limit": 50}  # forwarded to VaM verbatim
    content = res.content
    assert isinstance(content, dict)
    assert content["offset"] == 100 and content["has_more"] is False  # 100 + 20 == total 120


async def test_describe_atom_flows_through_the_queue() -> None:
    stop = StopController()
    stop.human_stop()
    t = MockVamTransport()
    calls = _counting(t, "describe_atom")
    disp, queue = _make(t, stop=stop)
    res = await _run(disp.describe_atom("p", "c", {"atom": "P", "category": "morphs"}), queue)
    assert not res.ok and res.category == D011Category.HARD_STOP_ACTIVE.value
    assert calls == []


async def test_describe_atom_caps_an_over_long_item() -> None:
    from vam_mcp.core_tools import DESCRIBE_MAX_ITEM_CHARS

    t = MockVamTransport()

    async def handler(_args: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content={"items": ["x" * 5000], "total": 1})

    t.on_call("describe_atom", handler)
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "P", "category": "morphs"}), queue)
    assert res.ok and isinstance(res.content, dict)
    assert len(res.content["items"][0]) <= DESCRIBE_MAX_ITEM_CHARS + 3  # truncated + "..."


# --- generic invoke (P1-17 slice 2: trust opt-in + flooring + the shared gate stack) --------------


async def test_invoke_without_registry_or_trust_raises() -> None:
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=MockVamTransport(), queue=queue, policy=PolicyEngine(), now=lambda: NOW
    )
    try:
        with pytest.raises(CoreToolError):
            await disp.invoke("p", "c", "vam_core_x", {})
    finally:
        await queue.aclose()


async def test_invoke_unknown_tool_raises() -> None:
    disp, queue = _make_invoke(MockVamTransport(), ProviderRegistry(), TrustStore())
    try:
        with pytest.raises(CoreToolError):
            await disp.invoke("p", "c", "vam_core_missing", {})
    finally:
        await queue.aclose()


async def test_invoke_a_core_tool_is_first_party_trusted_and_flows() -> None:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping", PermissionClass.READ)])
    t = MockVamTransport()
    calls = _counting(t, "vam_core_ping", content="pong")
    disp, queue = _make_invoke(t, reg, TrustStore())
    res = await _run(disp.invoke("p", "c", "vam_core_ping", {}), queue)
    assert res.ok and res.content == "pong" and len(calls) == 1


async def test_invoke_plugin_not_opted_in_is_denied_before_the_queue() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.MUTATE)])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    disp, queue = _make_invoke(t, reg, TrustStore())  # store empty -> not opted in
    res = await _run(
        disp.invoke("p", "c", "vam_plugin_acme_do", {"storable": "S", "action": "do"}), queue
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []  # a refused plugin consumed no lane slot


async def test_invoke_opted_in_plugin_runs_once_opted_in() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.READ)])  # declares READ
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    trust = TrustStore()
    trust.opt_in("acme", "h1")  # opted in for the hash the resolver returns
    policy = PolicyEngine()
    disp, queue = _make_invoke(t, reg, trust, policy=policy)
    args = {"storable": "S", "action": "do"}
    try:
        # A plugin READ is floored to DESTRUCTIVE (the client asks before it); with no arm any
        # more, an opted-in plugin's tool simply runs (pre-launch spec section 2).
        assert reg.get_tool("vam_plugin_acme_do").permission is PermissionClass.DESTRUCTIVE  # type: ignore[union-attr]
        allowed = await disp.invoke("p", "c", "vam_plugin_acme_do", args)
        assert allowed.ok and len(calls) == 1
    finally:
        await queue.aclose()


async def test_invoke_stale_plugin_opt_in_hash_is_refused() -> None:
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.MUTATE)])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    trust = TrustStore()
    trust.opt_in("acme", "OLD_HASH")  # opted in for a different version than the resolver reports
    disp, queue = _make_invoke(t, reg, trust, content_hash="NEW_HASH")
    res = await _run(
        disp.invoke("p", "c", "vam_plugin_acme_do", {"storable": "S", "action": "do"}), queue
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_invoke_of_a_PLAYBACK_action_runs_but_an_UNMUTE_is_routed() -> None:
    # D-048: a core invoke is routed like any keyed write. Firing a clip is an ordinary control;
    # an un-mute action is output state, refused with a pointer to the audio tool.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("trigger", PermissionClass.MUTATE)])
    t = MockVamTransport()
    calls = _counting(t, "vam_core_trigger", content="ok")
    disp, queue = _make_invoke(t, reg, TrustStore(), policy=PolicyEngine())
    try:
        played = await disp.invoke(
            "p", "c", "vam_core_trigger", {"storable": "AudioSource", "action": "playClip"}
        )
        assert played.ok, played.error
        unmuted = await disp.invoke(
            "p", "c", "vam_core_trigger", {"storable": "AudioSource", "action": "unmute"}
        )
        assert not unmuted.ok and "vam_core_audio_output" in (unmuted.error or "")
        assert len(calls) == 1
    finally:
        await queue.aclose()


async def test_an_opaque_plugin_call_is_not_audio_routed() -> None:
    # Audit 2026-11-12 (04-safety-model I4): the fail-closed-to-AUDIO rule for an opaque plugin call
    # belonged to D-029's audio block and went with it (D-048). A plugin call needs the destructive
    # floor's arm and nothing more.
    from vam_mcp.operator_config import build_policy

    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("speak", PermissionClass.MUTATE)])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    policy = build_policy({})
    disp, queue = _make_invoke(t, reg, trust, policy=policy)
    try:
        res = await disp.invoke("p", "c", "vam_plugin_acme_speak", {})
        assert res.ok, res.error
        assert len(calls) == 1
    finally:
        await queue.aclose()


async def test_invoke_cannot_dodge_target_deny_with_a_decoy_field() -> None:
    # A benign `action` must not shadow a root-of-trust `param`: each name-bearing arg is checked.
    reg = ProviderRegistry()
    reg.register("acme", ProviderKind.PLUGIN, [_decl("do", PermissionClass.MUTATE)])
    t = MockVamTransport()
    calls = _counting(t, "plugin-call", content=PLUGIN_OK)
    trust = TrustStore()
    trust.opt_in("acme", "h1")
    policy = PolicyEngine()
    disp, queue = _make_invoke(t, reg, trust, policy=policy)
    res = await _run(
        disp.invoke(
            "p",
            "c",
            "vam_plugin_acme_do",
            {"storable": "S", "action": "wiggle", "param": "enablePlugins"},
        ),
        queue,
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


# --- irreversible ops: the commit-token two-call (P1-10 composed into the dispatch) ---------------


def _make_irreversible(
    transport: MockVamTransport, *, policy: PolicyEngine | None = None
) -> tuple[CoreDispatcher, SerialOpQueue, dict[str, float], dict[str, str]]:
    clock = {"t": NOW}
    hashes = {"v": "H1"}
    queue = SerialOpQueue()
    queue.start()
    # P1-12: scene-replacing commits checkpoint first; give every rig a working one.
    transport.set_response("checkpoint", {"checkpoint": "Saves/claude_mcp/auto.json"})

    async def scene_hash() -> str:
        return hashes["v"]

    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy or PolicyEngine(),
        now=lambda: clock["t"],
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
    )
    return disp, queue, clock, hashes


def _plain_policy() -> PolicyEngine:
    return PolicyEngine()


async def _preview_token(
    disp: CoreDispatcher, principal: str, name: str, args: dict[str, str]
) -> str:
    prev = await disp.preview_irreversible(principal, name, args)
    assert prev.ok and isinstance(prev.content, dict)
    return str(prev.content["commit_token"])


async def test_irreversible_two_call_happy_path() -> None:
    t = MockVamTransport()
    calls = _counting(t, "load_scene", content="loaded")
    disp, queue, _clock, _hashes = _make_irreversible(t, policy=_plain_policy())
    try:
        token = await _preview_token(disp, "p", "vam_core_load_scene", {"path": "A.json"})
        res = await disp.commit_irreversible(
            "p", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert res.ok and res.content == "loaded" and len(calls) == 1
    finally:
        await queue.aclose()


async def test_commit_token_is_single_use() -> None:
    t = MockVamTransport()
    calls = _counting(t, "load_scene", content="ok")
    disp, queue, _c, _h = _make_irreversible(t, policy=_plain_policy())
    try:
        token = await _preview_token(disp, "p", "vam_core_load_scene", {"path": "A.json"})
        first = await disp.commit_irreversible(
            "p", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert first.ok
        replay = await disp.commit_irreversible(
            "p", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert not replay.ok and replay.category == D011Category.PERMISSION_DENIED.value
        assert len(calls) == 1  # the op ran exactly once
    finally:
        await queue.aclose()


async def test_commit_refused_when_scene_changed_since_preview() -> None:
    t = MockVamTransport()
    calls = _counting(t, "load_scene")
    disp, queue, _c, hashes = _make_irreversible(t, policy=_plain_policy())
    try:
        token = await _preview_token(disp, "p", "vam_core_load_scene", {"path": "A.json"})
        hashes["v"] = "H2"  # the scene mutated between preview and commit (effect TOCTOU)
        res = await disp.commit_irreversible(
            "p", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
        assert "stale_scene" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


async def test_commit_cross_principal_is_refused() -> None:
    t = MockVamTransport()
    calls = _counting(t, "load_scene")
    policy = _plain_policy()
    disp, queue, _c, _h = _make_irreversible(t, policy=policy)
    try:
        token = await _preview_token(disp, "p", "vam_core_load_scene", {"path": "A.json"})
        res = await disp.commit_irreversible(
            "q", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert not res.ok and "wrong_principal" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


async def test_commit_wrong_op_args_is_refused() -> None:
    t = MockVamTransport()
    calls = _counting(t, "load_scene")
    disp, queue, _c, _h = _make_irreversible(t, policy=_plain_policy())
    try:
        token = await _preview_token(disp, "p", "vam_core_load_scene", {"path": "A.json"})
        res = await disp.commit_irreversible(
            "p",
            "c",
            "vam_core_load_scene",
            {"path": "B.json"},
            token,  # different scene
        )
        assert not res.ok and "wrong_op" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


async def test_commit_expired_token_is_refused() -> None:
    t = MockVamTransport()
    calls = _counting(t, "load_scene")
    policy = _plain_policy()
    disp, queue, clock, _h = _make_irreversible(t, policy=policy)
    try:
        token = await _preview_token(disp, "p", "vam_core_load_scene", {"path": "A.json"})
        clock["t"] = NOW + 10_000  # well past the commit-token TTL
        res = await disp.commit_irreversible(
            "p", "c", "vam_core_load_scene", {"path": "A.json"}, token
        )
        assert not res.ok and "expired" in (res.error or "")
        assert calls == []
    finally:
        await queue.aclose()


async def test_irreversible_unknown_op_and_missing_deps_raise() -> None:
    disp, queue, _c, _h = _make_irreversible(MockVamTransport())
    try:
        with pytest.raises(CoreToolError):
            await disp.preview_irreversible("p", "vam_core_nope", {})
        with pytest.raises(CoreToolError):  # missing required 'scene'
            await disp.preview_irreversible("p", "vam_core_load_scene", {})
    finally:
        await queue.aclose()
    q2 = SerialOpQueue()
    q2.start()
    bare = CoreDispatcher(
        transport=MockVamTransport(), queue=q2, policy=PolicyEngine(), now=lambda: NOW
    )
    try:
        with pytest.raises(CoreToolError):  # no commit-token store / scene-hash resolver
            await bare.preview_irreversible("p", "vam_core_load_scene", {"path": "A.json"})
    finally:
        await q2.aclose()


# --- P2-09 batched op frames -----------------------------------------------------------------
#
# The hub's queue awaits each op to completion, so exactly one request is ever in flight. A batch
# coalesces TRANSPORT ONLY: every op is still authorized individually and still applied one at a
# time on VaM's main thread. These tests hold that line, and MEASURE the round-trip saving rather
# than asserting it.


def _param(index: int) -> dict[str, object]:
    return {"atom": "L", "storable": "Light", "param": f"p{index}", "value": index}


async def test_the_rig_now_costs_NINE_frames_carrying_the_SAME_thirty_ops() -> None:
    # THE MEASUREMENT. The known answer for the op count comes from light_plan -- an INDEPENDENT
    # source -- not from the batching code under test.
    from vam_mcp.lighting import DEFAULT_PRESET, light_plan

    plan = light_plan((0.0, 1.5, 0.0), DEFAULT_PRESET, 1.0)
    ops_expected = sum(1 + len(s.params) + 1 for s in plan)  # add + params + aim, per light

    t = MockVamTransport()
    _counting(t, "add_atom", content={"created": "L"})
    params = _counting(t, "set_param", content="ok")
    _counting(t, "transform", content={"held": True})
    disp, queue = _make(t)
    res = await _run(disp.add_light_rig("p", "c", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}}), queue)
    assert res.ok, res.error

    frames = t.sent_frames
    carried = sum(len(args.get("ops", [])) if tool == "batch" else 1 for tool, args in frames)
    # Round trips fell from 30 to 9 (3 add_atom + 3 batch + 3 transform)...
    assert len(frames) == 9, [tool for tool, _ in frames]
    # ...while the WORK did not shrink. Without this, an "optimisation" that silently dropped
    # parameters would look like a win.
    assert carried == ops_expected == 30
    assert len(params) == 24


async def test_a_batch_cannot_smuggle_an_AUDIO_OUTPUT_write_past_the_chokepoint() -> None:
    # THE security property. Authorization is per-op and happens BEFORE anything is sent, so an
    # output-state write inside a batch is refused (D-048: only the audio tool may) and never
    # reaches the wire -- while its neighbours in the same frame still go.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t, policy=PolicyEngine())
    try:
        results = await disp.dispatch_batch(
            "p",
            "c",
            "vam_core_set_param",
            [
                _param(1),
                {"atom": "Src", "storable": "AudioSource", "param": "volume", "value": 1.0},
                _param(2),
            ],
        )
    finally:
        await queue.aclose()

    assert [r.ok for r in results] == [True, False, True]
    assert results[1].category == D011Category.PERMISSION_DENIED.value
    assert "vam_core_audio_output" in (results[1].error or "")
    # It never reached VaM at all -- not merely "was reported as denied afterwards".
    assert [c["param"] for c in calls] == ["p1", "p2"]
    assert '"volume"' not in json.dumps(t.sent_frames, default=str)


async def test_each_result_maps_back_to_ITS_OWN_op() -> None:
    # Per-op results are the point: a caller must be able to tell WHICH of the N failed.
    t = MockVamTransport()

    async def handler(args: dict[str, object]) -> VamResponse:
        if args.get("param") == "p2":
            return VamResponse(ok=False, error="nope", category=D011Category.ITEM_MISSING.value)
        return VamResponse(ok=True, content="ok")

    t.on_call("set_param", handler)
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch(
            "p", "c", "vam_core_set_param", [_param(1), _param(2), _param(3)]
        )
    finally:
        await queue.aclose()

    assert [r.ok for r in results] == [True, False, True]
    assert results[1].category == D011Category.ITEM_MISSING.value
    assert results[1].error == "nope"


async def test_a_sequence_longer_than_the_cap_is_SPLIT_not_refused() -> None:
    # N ops take one queue slot but occupy the lane for N ops' work, so the cap keeps the queue's
    # round-robin meaningful. A caller should never have to know the cap exists.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch(
            "p", "c", "vam_core_set_param", [_param(i) for i in range(20)]
        )
    finally:
        await queue.aclose()

    assert len(results) == 20 and all(r.ok for r in results)
    assert len(calls) == 20  # every op still ran
    batches = [args for tool, args in t.sent_frames if tool == "batch"]
    assert [len(b["ops"]) for b in batches] == [8, 8, 4]


async def test_a_single_call_is_NOT_sent_as_a_batch() -> None:
    # One op is not a batch. Routing it through the ordinary path keeps the common case on exactly
    # the code every other caller uses.
    t = MockVamTransport()
    _counting(t, "set_param")
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch("p", "c", "vam_core_set_param", [_param(1)])
    finally:
        await queue.aclose()

    assert len(results) == 1 and results[0].ok
    assert [tool for tool, _ in t.sent_frames] == ["set_param"]


async def test_a_failed_FRAME_fails_every_op_it_carried() -> None:
    # If the frame itself dies, the caller's per-op bookkeeping must still work -- one aggregate
    # error would leave it unable to tell which of its ops to retry.
    t = MockVamTransport()
    _counting(t, "set_param")
    t.set_response("batch", content=None, ok=False)
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch("p", "c", "vam_core_set_param", [_param(1), _param(2)])
    finally:
        await queue.aclose()

    assert len(results) == 2 and not any(r.ok for r in results)


async def test_an_op_the_bridge_returned_no_result_for_is_an_INTERNAL_error() -> None:
    # A missing entry is a bridge/wire defect, not the op being rejected, and reporting it as a
    # normal op failure would send the caller to fix the wrong thing.
    t = MockVamTransport()
    t.set_response("batch", content={"count": 2, "okCount": 0, "ops": []})
    disp, queue = _make(t)
    try:
        results = await disp.dispatch_batch("p", "c", "vam_core_set_param", [_param(1), _param(2)])
    finally:
        await queue.aclose()

    assert [r.category for r in results] == [D011Category.INTERNAL.value] * 2


async def test_a_path_scoped_tool_is_refused_rather_than_half_supported() -> None:
    t = MockVamTransport()
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError):
            await disp.dispatch_batch(
                "p", "c", "vam_core_screenshot", [{"path": "a.jpg"}, {"path": "b.jpg"}]
            )
    finally:
        await queue.aclose()


def test_the_hub_and_bridge_batch_CAPS_agree() -> None:
    # TWO CLOCKS. The cap exists in two languages and they must be one number: if the bridge's were
    # LOWER, the hub would build frames the bridge refuses WHOLESALE and every op in them would fail
    # for a reason no test here would show. Read the C# constant rather than trusting the comment
    # that says they match.
    import re
    from pathlib import Path

    from vam_mcp.tools.schema_parts import MAX_BATCH_OPS

    source = Path(__file__).resolve().parent.parent / "bepinex" / "VamMcpBridge.cs"
    found = re.search(r"MaxBatchOps\s*=\s*(\d+)", source.read_text(encoding="utf-8"))
    assert found is not None, "MaxBatchOps is gone from the bridge; the hub cap now means nothing"
    assert int(found.group(1)) == MAX_BATCH_OPS


async def test_a_batch_DEADLINE_scales_with_the_work_in_the_frame() -> None:
    # P1-30c. A batch of 8 set_params was getting the same deadline a SINGLE set_param gets, so the
    # fuller the frame the likelier it was to be evicted -- batching would have made timeouts MORE
    # likely as it saved round trips. Compared against the ONE-op deadline the same path computes,
    # so the assertion cannot drift with the tier constants.
    from vam_mcp.errors import OpClass, caller_budget, transport_deadline

    one_op = transport_deadline(OpClass.MUTATE, caller_budget({}))
    t = MockVamTransport()
    _counting(t, "set_param")
    disp, queue = _make(t)
    try:
        await disp.dispatch_batch("p", "c", "vam_core_set_param", [_param(i) for i in range(4)])
    finally:
        await queue.aclose()

    batch_deadline = next(
        d for (tool, _), d in zip(t.sent_frames, t.sent_timeouts, strict=True) if tool == "batch"
    )
    assert batch_deadline == one_op * 4


async def test_a_batch_deadline_stays_under_the_hard_ceiling() -> None:
    # Scaling must not become a way to hold the SHARED lane indefinitely.
    from vam_mcp.errors import MAX_OP_SECONDS

    t = MockVamTransport()
    _counting(t, "set_param")
    disp, queue = _make(t)
    try:
        await disp.dispatch_batch("p", "c", "vam_core_set_param", [_param(i) for i in range(8)])
    finally:
        await queue.aclose()

    for (tool, _), d in zip(t.sent_frames, t.sent_timeouts, strict=True):
        if tool == "batch":
            assert d is not None and d <= MAX_OP_SECONDS


# --- P2-08 controller state: the docking substrate ---------------------------------------------
#
# `FreeControllerV3.Init()` registers `positionState`/`rotationState` as JSONStorableStringChoosers
# built from its own enums (IL-confirmed), so they are settable through the GENERIC surface and
# need no op of their own. These tests hold the values to what the real enums say.


class TestControllerState:
    def test_a_controller_state_write_goes_through_the_ORDINARY_set_param_path(self) -> None:
        # The whole point of the finding: no new op, no new tool. `Comply` is the state that
        # matters for docking, so it is the one exercised end-to-end.
        async def run() -> None:
            t = MockVamTransport()
            calls = _counting(t, "set_param", content="Comply")
            disp, queue = _make(t)
            try:
                res = await disp.dispatch(
                    "p",
                    "c",
                    "vam_core_set_param",
                    {
                        "atom": "Girl",
                        "storable": "hipControl",
                        "param": "positionState",
                        "value": "Comply",
                    },
                )
            finally:
                await queue.aclose()
            assert res.ok
            assert calls == [
                {
                    "atom": "Girl",
                    "storable": "hipControl",
                    "param": "positionState",
                    "value": "Comply",
                }
            ]

        asyncio.run(run())

    def test_LookAt_is_valid_for_ROTATION_but_not_POSITION(self) -> None:
        # The asymmetry is real in VaM's enums and is exactly the mistake a caller makes; VaM
        # answers it with a silent no-op that only a read-back would catch.
        validate_controller_state("rotationState", "LookAt")  # must not raise
        with pytest.raises(CoreToolError) as excinfo:
            validate_controller_state("positionState", "LookAt")
        assert "LookAt" in str(excinfo.value)

    def test_an_illegal_state_names_the_LEGAL_ones(self) -> None:
        # A mismatch says "it did not take"; naming the legal values says what to do instead.
        with pytest.raises(CoreToolError) as excinfo:
            validate_controller_state("positionState", "comply")  # wrong case
        message = str(excinfo.value)
        assert "Comply" in message and "Hold" in message

    def test_the_state_values_match_VaMs_REAL_enums(self) -> None:
        # Read off FreeControllerV3/PositionState and /RotationState via Cecil, not guessed. If VaM
        # ever changes them this is the line that should fail.
        assert POSITION_STATES == {
            "On",
            "Off",
            "Following",
            "Hold",
            "Lock",
            "ParentLink",
            "PhysicsLink",
            "Comply",
        }
        assert ROTATION_STATES == POSITION_STATES | {"LookAt"}

    def test_a_NON_state_param_is_left_alone(self) -> None:
        # The validator must not start policing every string param it sees.
        validate_controller_state("Diffuse Color", "#ff0000")

    def test_the_tool_DESCRIPTION_tells_an_agent_the_substrate_rule(self) -> None:
        # Discoverability is the point: an agent cannot infer that a controller carries these
        # params, nor that ParentLink is the wrong tool for two-body contact.
        spec = next(t for t in core_tool_definitions() if t.name == "vam_core_set_param")
        assert "positionState" in spec.description
        assert "Comply" in spec.description
        assert "NEVER ParentLink" in spec.description


async def test_an_illegal_controller_state_is_rejected_AT_THE_REAL_GATE() -> None:
    # A mutation that unwired validate_controller_state from validate_args SURVIVED, because every
    # other test called the validator directly and the one dispatch test used a legal value. So the
    # integration was never covered: an illegal state would have reached VaM unvalidated. This goes
    # through `dispatch` and also proves NOTHING reached the wire.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t)
    try:
        with pytest.raises(CoreToolError):
            await disp.dispatch(
                "p",
                "c",
                "vam_core_set_param",
                {
                    "atom": "Girl",
                    "storable": "hipControl",
                    "param": "positionState",
                    "value": "LookAt",  # rotation-only, so illegal here
                },
            )
    finally:
        await queue.aclose()
    assert calls == []
    assert t.sent_frames == []


class TestP320OutfitWorkflowSurface:
    """P3-20. The two outfit tools, and the gating decision that shaped them."""

    def test_worn_items_names_the_RECOLOUR_route_an_agent_cannot_infer(self) -> None:
        # The capability gap was discoverability, not plumbing: set_param already reaches
        # JSONStorableColor. An agent that is never told the storable ids exist cannot use it.
        spec = next(t for t in core_tool_definitions() if t.name == "vam_core_worn_items")
        assert "set_param" in spec.description
        assert "Diffuse Color" in spec.description
        # And it must steer away from the tool that looks right and is not.
        assert "describe_atom" in spec.description

    def test_remove_all_worn_NAMES_the_loss_it_causes_and_the_way_to_survive_it(self) -> None:
        # Task 10 step 7: the loss is named in the merged vam_core_wear's description.
        spec = next(t for t in hub_tool_definitions() if t.name == "vam_core_wear")
        assert "material tuning" in spec.description
        assert "checkpoint" in spec.description
        # A non-zero wornAfter on a SUCCESSFUL strip would otherwise read as a failure.
        assert "LOCKED" in spec.description

    def test_remove_all_worn_is_UNGATED_so_its_optional_args_stay_reachable(self) -> None:
        # The decision this pins, RE-MADE 2026-07-30 (P3-39) on one reason instead of two. The
        # schema argument is SPENT -- a gated op can carry optional arguments now -- so what holds
        # this open is only that `wear_item(worn=false)` is ungated and destroys the same thing one
        # item at a time: gating the batch while leaving the loop open is a gate in name only. The
        # test still earns its place, failing loudly if someone gates the tool without noticing the
        # args rather than letting them vanish quietly.
        assert "vam_core_remove_all_worn" not in IRREVERSIBLE_OPS
        from vam_mcp.tools import records

        published = {t.name: t for t in hub_tool_definitions()}
        schema = records()["vam_core_remove_all_worn"].definition.input_schema
        assert set(schema["properties"]) == {"atom", "kind", "includeNonReal"}
        assert schema["required"] == ["atom"]
        # Task 10 step 7: reached as vam_core_wear mode remove_all, its optional args published.
        assert {"kind", "includeNonReal"} <= set(
            published["vam_core_wear"].input_schema["properties"]
        )
        assert "vam_core_wear_commit" not in published

    def test_undressing_is_not_audio_gated_and_listing_writes_nothing(self) -> None:
        assert CORE_TOOLS["vam_core_remove_all_worn"].writes is True
        assert CORE_TOOLS["vam_core_remove_all_worn"].audio_gated is False
        assert CORE_TOOLS["vam_core_worn_items"].writes is False
        assert CORE_TOOLS["vam_core_worn_items"].declared is PermissionClass.READ


# --- P8-04: vam_core_reload_plugin ----------------------------------------------------------------


def test_reloading_a_plugin_is_a_SLOW_MUTATE_aimed_at_the_INDIVIDUAL_plugin() -> None:
    # SLOW: the recompile is asynchronous. MUTATE: it re-runs the plugin's code, as add_plugin does.
    spec = CORE_TOOLS["vam_core_reload_plugin"]
    assert spec.op_class is OpClass.SLOW and spec.writes is True
    assert spec.declared is PermissionClass.MUTATE

    target = _write_target(spec, {"scope": "scene", "uid": "plugin#0"})
    assert target == WriteTarget(storable="plugin#0", param="reload_plugin")


def test_reload_plugin_follows_the_plugin_trios_scope_rule() -> None:
    with pytest.raises(CoreToolError):
        validate_args("vam_core_reload_plugin", {"uid": "plugin#0"})
    with pytest.raises(CoreToolError, match="ambiguous"):
        validate_args(
            "vam_core_reload_plugin", {"scope": "session", "atom": "P", "uid": "plugin#0"}
        )
    validate_args("vam_core_reload_plugin", {"scope": "session", "uid": "plugin#0"})
    validate_args("vam_core_reload_plugin", {"scope": "atom", "atom": "P", "uid": "plugin#0"})


def test_the_PUBLISHED_reload_plugin_schema_offers_what_the_bridge_reads() -> None:
    # Task 10 step 6: reload is mode 'reload' of the published vam_core_plugin.
    from vam_mcp.router import hub_tool_definitions

    schema = next(d.input_schema for d in hub_tool_definitions() if d.name == "vam_core_plugin")
    assert {"scope", "atom", "uid", "timeout"} <= set(schema["properties"])
    assert schema["properties"]["uid"]["description"].startswith("(mode reload)")
    assert schema["required"] == ["mode", "scope"]
    # Review of step 6 (M-5): the member's own schema stays EXACT, so it cannot gain an argument
    # the bridge does not read without this failing.
    from vam_mcp.tools import records

    member = records()["vam_core_reload_plugin"].definition.input_schema
    assert set(member["properties"]) == {"scope", "atom", "uid", "timeout"}
    assert member["required"] == ["scope", "uid"]


async def test_reload_plugin_reaches_the_reload_plugin_wire_op() -> None:
    t = MockVamTransport()
    seen: list[str] = []

    async def spy(args: dict[str, object]) -> VamResponse:
        seen.append("reload_plugin")
        return VamResponse(ok=True, content={"reloaded": "true"})

    t.on_call("reload_plugin", spy)
    disp, queue = _make(t)
    disp.registry = None
    res = await _run(
        disp.dispatch("p", "c", "vam_core_reload_plugin", {"scope": "session", "uid": "plugin#0"}),
        queue,
    )
    assert res.ok, res.error
    assert seen == ["reload_plugin"]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "30", True, None])
def test_a_timeout_that_is_not_a_finite_number_is_refused_before_the_wire(bad: object) -> None:
    # Review P8-04 #2. The bridge's clamp passes NaN straight through, and vam_invoke skips the
    # MCP schema, so this check is the one that holds for every caller and every timeout tool.
    for name in ("vam_core_reload_plugin", "vam_core_add_plugin"):
        args: dict[str, object] = {"scope": "session", "timeout": bad}
        args["uid" if name == "vam_core_reload_plugin" else "url"] = "x"
        with pytest.raises(CoreToolError, match="timeout"):
            validate_args(name, args)
    validate_args("vam_core_reload_plugin", {"scope": "session", "uid": "x", "timeout": 5})


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "30", True, None])
def test_a_two_call_ops_timeout_that_is_not_a_finite_number_is_refused_too(bad: object) -> None:
    # Task 9 dispatch equivalence found it: the two-call ops validate their arguments on their own
    # path, which never had the finite-timeout check -- load_scene sent timeout=NaN to VaM.
    from vam_mcp.core_tools import IRREVERSIBLE_OPS, _validate_irreversible

    with_timeout = [n for n, s in IRREVERSIBLE_OPS.items() if "timeout" in s.optional]
    assert with_timeout, "no two-call op takes a timeout any more; drop this test"
    for name in with_timeout:
        spec = IRREVERSIBLE_OPS[name]
        args: dict[str, object] = {k: "Saves/scene/x.json" for k in spec.required}
        if spec.exactly_one_of:
            args[spec.exactly_one_of[0]] = "Saves/scene/x.json"
        _validate_irreversible(name, {**args, "timeout": 5})
        with pytest.raises(CoreToolError, match="timeout"):
            _validate_irreversible(name, {**args, "timeout": bad})


# --- P8-03: vam_core_link_controller ------------------------------------------------------------


def test_linking_a_controller_is_a_MUTATE_write_aimed_at_the_controller() -> None:
    spec = CORE_TOOLS["vam_core_link_controller"]
    assert spec.wire_tool == "link_controller"
    assert spec.op_class is OpClass.MUTATE and spec.writes is True
    assert spec.declared is PermissionClass.MUTATE
    target = _write_target(spec, {"atom": "P", "controller": "rHandControl", "mode": "unlink"})
    assert target == WriteTarget(storable="rHandControl", param="link_controller")


def test_the_PUBLISHED_link_controller_schema_offers_what_the_bridge_reads() -> None:
    schema = next(
        d.input_schema for d in core_tool_definitions() if d.name == "vam_core_link_controller"
    )
    assert set(schema["properties"]) == {
        "atom",
        "controller",
        "mode",
        "to",
        "positionState",
        "rotationState",
    }
    assert schema["required"] == ["atom", "controller", "mode"]
    assert schema["properties"]["mode"]["enum"] == ["parent", "physics", "lookat", "unlink"]


@pytest.mark.parametrize(("key", "value"), [("positionState", "LookAt"), ("rotationState", "Glue")])
def test_a_link_state_VaM_does_not_have_is_refused_naming_the_legal_ones(
    key: str, value: str
) -> None:
    args = {"atom": "P", "controller": "rHand", "mode": "parent", "to": "T:object", key: value}
    with pytest.raises(CoreToolError, match="ParentLink"):
        validate_args("vam_core_link_controller", args)
    validate_args(
        "vam_core_link_controller",
        {"atom": "P", "controller": "rHand", "mode": "parent", "to": "T:o", key: "On"},
    )


async def test_link_controller_reaches_the_link_controller_wire_op_unchanged() -> None:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def spy(args: dict[str, object]) -> VamResponse:
        seen.append(dict(args))
        return VamResponse(ok=True, content={"linkTo": "T:object"})

    t.on_call("link_controller", spy)
    disp, queue = _make(t)
    disp.registry = None
    call = {"atom": "P", "controller": "rHand", "mode": "parent", "to": "T:object"}
    res = await _run(disp.invoke("p", "c", "vam_core_link_controller", dict(call)), queue)
    assert res.ok, res.error
    assert len(seen) == 1
    assert {k: seen[0][k] for k in call} == call


# --- P8-06: exact-name find_morphs + package-morph mount verification ----------------------------


def _schema_of(name: str) -> dict[str, Any]:
    # A merged-away member (Task 10) keeps its own record; its schema still checks the call.
    from vam_mcp.tools import records

    found = [d.input_schema for d in core_tool_definitions() if d.name == name]
    return found[0] if found else records()[name].definition.input_schema


def test_find_morphs_offers_EXACT_and_forwards_it() -> None:
    props = _schema_of("vam_core_find_morphs")["properties"]
    assert props["exact"]["type"] == "boolean"
    validate_args("vam_core_find_morphs", {"atom": "P", "keyword": "Brow Height", "exact": True})


def test_find_morphs_takes_an_OFFSET_to_page_every_match() -> None:
    # P1-13 (d), G-008: a full pass over ~5,400 morphs needs paging; the cap alone cannot do it.
    props = _schema_of("vam_core_find_morphs")["properties"]
    assert props["offset"] == {
        "type": "integer",
        "minimum": 0,
        "description": props["offset"]["description"],
    }
    # Accepted by the hub's allowlist (it was an unknown argument before). The SIGN is enforced by
    # the schema for a schema-honouring client and by the bridge for any other (C#:
    # ANegativeOFFSETIsRefused) -- validate_args checks names and required-ness, not minimums.
    validate_args("vam_core_find_morphs", {"atom": "P", "offset": 100})


async def test_a_VECTOR3_value_reaches_the_bridge_as_an_xyz_OBJECT() -> None:
    # P1-13 (b). The bridge's Vector3 branch requires a JSON object; if the hub flattened the value
    # to a string on the way (it is untyped in the schema), every Vector3 set would be refused.
    t = MockVamTransport()
    t.set_response("set_param", {"x": 0.5, "y": 0.0, "z": -1.0})
    disp, queue = _make(t)
    wind = {"x": 0.5, "y": 0.0, "z": -1.0}
    res = await _run(
        disp.invoke(
            "p",
            "c",
            "vam_core_set_param",
            {"atom": "Mia", "storable": "rearHairSim", "param": "wind", "value": wind},
        ),
        queue,
    )
    assert res.ok, res.error
    assert t.sent_frames[-1][0] == "set_param"
    assert t.sent_frames[-1][1]["value"] == wind


def test_vector3_is_DISCOVERABLE_and_DOCUMENTED() -> None:
    # A settable kind nobody can find is not a capability (the P3-12 lesson for url/colour).
    category = _schema_of("vam_core_describe_atom")["properties"]["category"]["description"]
    assert "vector3" in category
    value = _schema_of("vam_core_set_param")["properties"]["value"]["description"]
    assert "{x,y,z}" in value


@pytest.mark.parametrize("tool", ["vam_core_apply_preset", "vam_core_save_look"])
def test_preset_tools_take_SESSION_scope_instead_of_an_atom(tool: str) -> None:
    # P1-13 (c). The session host's uid is EMPTY, so `atom` could never name it; scope can.
    schema = _schema_of(tool)
    assert schema["properties"]["scope"]["enum"] == ["session"]
    assert "atom" not in schema["required"]
    extra = {"name": "Possession"} if tool == "vam_core_save_look" else {}
    validate_args(tool, {"scope": "session", **extra})


async def test_a_SESSION_preset_apply_has_a_deny_target_and_reaches_the_wire() -> None:
    # `_write_target` keyed the deny on `atom`, which a session call does not have -- it must not
    # crash, and must still give the operator something to deny ("session").
    t = MockVamTransport()
    t.set_response("apply_preset", {"presetStorables": ["PluginManagerPresets"]})
    disp, queue = _make(t)
    # Discovery (no path), so no install scope is needed to reach the wire.
    res = await _run(disp.invoke("p", "c", "vam_core_apply_preset", {"scope": "session"}), queue)
    assert res.ok, res.error
    assert t.sent_frames[-1][1]["scope"] == "session"
    spec = CORE_TOOLS["vam_core_apply_preset"]
    target = _write_target(spec, {"scope": "session", "path": "Custom/PluginPresets/Preset_P.vap"})
    assert target is not None and target.storable == "session"
    # ...and an atom-addressed call keeps the atom as its key.
    atom_target = _write_target(spec, {"atom": "Person", "path": "Custom/x.vap"})
    assert atom_target is not None and atom_target.storable == "Person"


def test_mount_package_can_verify_a_MORPH() -> None:
    props = _schema_of("vam_core_mount_package")["properties"]
    assert props["kind"]["enum"] == ["clothing", "hair", "morph"]
    assert ".vmi" in props["verifyItem"]["description"]


# --- P8-10: vam_core_press_button ---------------------------------------------------------------


def test_pressing_a_button_is_a_MUTATE_write_aimed_at_the_atom() -> None:
    # D-035 (user ruling, 2026-10-15): MUTATE, like invoke_action. VaM is a sandbox; what a
    # trigger can reach is bounded by the user's own system audio and VaM's URL whitelist.
    spec = CORE_TOOLS["vam_core_press_button"]
    assert spec.wire_tool == "press_button"
    assert spec.op_class is OpClass.MUTATE and spec.writes is True
    assert spec.declared is PermissionClass.MUTATE
    target = _write_target(spec, {"atom": "Btn"})
    assert target == WriteTarget(storable="Btn", param="press_button")


def test_the_PUBLISHED_press_button_schema_takes_only_the_atom() -> None:
    schema = next(
        d.input_schema for d in core_tool_definitions() if d.name == "vam_core_press_button"
    )
    assert set(schema["properties"]) == {"atom"}
    assert schema["required"] == ["atom"]
    with pytest.raises(CoreToolError):
        validate_args("vam_core_press_button", {})


async def test_press_button_reaches_the_press_button_wire_op_unchanged() -> None:
    t = MockVamTransport()
    seen: list[dict[str, object]] = []

    async def spy(args: dict[str, object]) -> VamResponse:
        seen.append(dict(args))
        return VamResponse(ok=True, content={"pressed": "true"})

    t.on_call("press_button", spy)
    disp, queue = _make(t)
    disp.registry = None
    try:
        # D-035: no arm needed -- the same footing as invoke_action.
        res = await disp.invoke("p", "c", "vam_core_press_button", {"atom": "Btn"})
        assert res.ok, res.error
        assert seen == [{"atom": "Btn"}]
    finally:
        await queue.aclose()


# --- D-048: audio output state has ONE route, vam_core_audio_output (2026-11-15) ----------------


def _production_policy(**env: str) -> PolicyEngine:
    # The hub builds its policy through build_policy; a test on PolicyEngine() alone would prove
    # the library default (blocked), not what ships.
    from vam_mcp.operator_config import build_policy

    return build_policy(dict(env))


@pytest.mark.parametrize(
    ("storable", "param", "value"),
    [
        ("MasterAudio", "masterVolume", 1.0),  # a RAISE: the client decides, not the server
        ("AudioMaster", "unmute", True),
        ("SoundDevice", "enableAudioDevice", True),
    ],
)
async def test_d048_output_state_reaches_VaM_through_the_audio_tool_ONLY(
    storable: str, param: str, value: object
) -> None:
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t, policy=_production_policy())
    args = {"atom": "A", "storable": storable, "param": param, "value": value}
    try:
        refused = await disp.dispatch("p", "c", "vam_core_set_param", dict(args))
        assert not refused.ok and "vam_core_audio_output" in (refused.error or "")
        assert calls == []
        done = await disp.dispatch("p", "c", "vam_core_audio_param", dict(args))
        assert done.ok, done.error
        assert len(calls) == 1
    finally:
        await queue.aclose()


async def test_d048_a_stale_BLOCK_switch_in_the_environment_changes_nothing() -> None:
    # VAM_MCP_BLOCK_AUDIO_OUTPUT (D-038) is gone: a leftover line must not quietly mean something.
    t = MockVamTransport()
    calls = _counting(t, "set_param")
    disp, queue = _make(t, policy=_production_policy(VAM_MCP_BLOCK_AUDIO_OUTPUT="true"))
    args = {"atom": "A", "storable": "MasterAudio", "param": "masterVolume", "value": 0.9}
    res = await _run(disp.dispatch("p", "c", "vam_core_audio_param", args), queue)
    assert res.ok, res.error
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("tool", "args", "wire"),
    [
        ("vam_core_ui_click", {"ref": "ui_1", "label": "Save"}, "ui"),
        ("vam_core_ui_set", {"ref": "ui_1", "label": "Speed", "value": 1}, "ui"),
        (
            "vam_core_invoke_binding",
            {"atom": "A", "storable": "plugin#0_X", "name": "Next"},
            "bindings",
        ),
    ],
)
async def test_d048_the_bridge_is_ALWAYS_told_so_its_own_guard_applies(
    tool: str, args: dict[str, object], wire: str
) -> None:
    # The bridge's copy of the label guard reads what the hub cannot (an unlabelled dropdown's
    # choices). Since D-048 the guard is a pointer, not an operator block, so it always applies.
    t = MockVamTransport()
    calls = _counting(t, wire)
    disp, queue = _make(t, policy=_production_policy())
    res = await _run(disp.dispatch("p", "c", tool, dict(args)), queue)
    assert res.ok, res.error
    assert calls and calls[0].get("blockAudioOutput") is True


@pytest.mark.parametrize("label", ["Mute", "Master Volume"])
async def test_d048_a_ui_click_on_an_audio_OUTPUT_control_points_at_the_audio_tool(
    label: str,
) -> None:
    t = MockVamTransport()
    calls = _counting(t, "ui")
    disp, queue = _make(t, policy=_production_policy())
    res = await _run(
        disp.dispatch("p", "c", "vam_core_ui_click", {"ref": "ui_1", "label": label}), queue
    )
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert "vam_core_audio_output" in (res.error or "")
    assert calls == []


async def test_invoke_action_is_NOT_told_to_block_clips() -> None:
    # D-038's AudioClip-kind refusal on invoke_action was a PLAYBACK block, which went with it.
    t = MockVamTransport()
    calls = _counting(t, "invoke_action", content={"invoked": True})
    disp, queue = _make(t, policy=_production_policy())
    args = {"atom": "P", "storable": "plugin#0_Talker", "action": "Say", "value": "hi.wav"}
    res = await _run(disp.dispatch("p", "c", "vam_core_invoke_action", args), queue)
    assert res.ok, res.error
    assert calls and "blockAudioOutput" not in calls[0]


def test_save_and_overwrite_say_they_run_vams_save_hooks() -> None:
    # G-027: an agent choosing between save_scene and checkpoint (or reading a saved file) needs
    # to know a save runs plugins' save hooks, as VaM's own Save does, and a checkpoint does not.
    from vam_mcp.router import hub_tool_definitions

    by_name = {d.name: d.description for d in hub_tool_definitions()}
    # Task 10 step 9: save_scene is vam_core_save mode scene.
    for name in ("vam_core_save", "vam_core_overwrite_scene"):
        assert "save hooks" in by_name[name], name
    # ...and a checkpoint says it runs NONE (it snapshots the live state, for restore).
    assert "no plugin save hooks" in by_name["vam_core_checkpoint"]


def test_get_transform_and_get_state_say_they_read_possession() -> None:
    # G-028: "did a pose load end the possession or only cut the link?" -- an agent has to know
    # these two reads answer it.
    from vam_mcp.router import hub_tool_definitions

    by_name = {d.name: d for d in hub_tool_definitions()}
    transform = by_name["vam_core_get_transform"]
    assert "possessed" in transform.description and "linkTo" in transform.description
    assert transform.output_schema is not None
    assert transform.output_schema["properties"]["possessed"]["type"] == "boolean"
    state = by_name["vam_core_get_state"]
    assert "possession" in state.description
    assert state.output_schema is not None
    slots = state.output_schema["properties"]["possession"]["properties"]
    assert {"head", "leftHand", "rightHand", "tracker1", "tracker8"} <= set(slots)


def test_the_possession_slot_keys_match_between_the_bridge_and_the_hub_schema() -> None:
    # G-028 review 5(d): the drift test only scans content["..."] keys, and the slot keys live in
    # Slot("...") calls -- so renaming one on either side would pass. Compare them directly.
    import re
    from pathlib import Path

    from vam_mcp.tools.atoms import _GET_STATE_OUTPUT

    src = (Path(__file__).resolve().parents[1] / "bepinex" / "StateOps.cs").read_text(
        encoding="utf-8"
    )
    bridge = set(re.findall(r'Slot\("(\w+)",', src))
    hub = set(_GET_STATE_OUTPUT["properties"]["possession"]["properties"])
    assert bridge and bridge == hub


def test_the_screenshot_path_description_says_only_images_are_written() -> None:
    # Live 2026-11-15: the hub refuses a non-image capture path (PM-2 review C1), but the schema
    # still said "anything else JPG" -- an agent reading it would pick a path that is refused.
    from vam_mcp.tools import records

    text = records()["vam_core_screenshot"].definition.input_schema["properties"]["path"][
        "description"
    ]
    assert "anything else JPG" not in text
    assert ".jpg" in text and "refused" in text


async def test_a_capture_reply_also_says_where_the_file_is_on_disk(tmp_path: object) -> None:
    # Refusal audit phase 3 (#20, KEEP the scope): a capture stays under Saves/, and the reply
    # gives the ABSOLUTE path so the person can open the file without knowing the install folder.
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()
    _counting(t, "screenshot", content={"path": "Saves/shot.png", "strip": "Saves/strip.png"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )  # fmt: skip
    try:
        res = await disp.dispatch("p", "c", "vam_core_screenshot", {"path": "Saves/shot.png"})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert isinstance(res.content, dict)
    assert Path(res.content["absolutePath"]) == (root / "Saves" / "shot.png").resolve()
    assert Path(res.content["absoluteStrip"]) == (root / "Saves" / "strip.png").resolve()
    assert res.content["path"] == "Saves/shot.png"  # the relative one is unchanged


async def test_a_default_screenshot_reports_its_absolute_path_in_the_hubs_folder(
    tmp_path: object,
) -> None:
    # The hub's default shots live in Saves/screenshots/vam-mcp (owner, 2026-12-13).
    from pathlib import Path

    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    (root / "Saves").mkdir()
    t = MockVamTransport()

    async def echo(args: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content={"path": args["path"]})

    t.on_call("screenshot", echo)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )  # fmt: skip
    try:
        res = await disp.dispatch("p", "c", "vam_core_screenshot", {})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert isinstance(res.content, dict)
    absolute = Path(res.content["absolutePath"])
    assert absolute.parent == (root / "Saves" / "screenshots" / "vam-mcp").resolve()


# --- refusal audit phase 6b: S6 (cut items said) and S7 (a clamped limit said) --------------------


async def test_a_cut_string_item_is_said_like_a_cut_pair() -> None:
    import vam_mcp.core_tools as ct

    long = "p" * (ct.DESCRIBE_MAX_ITEM_CHARS + 50)
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": ["short", long], "total": 2})
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "Person", "keyword": "p"}), queue)
    assert res.ok and isinstance(res.content, dict)
    assert res.content["cutItems"]["count"] == 1


async def test_an_uncut_page_says_nothing_about_cuts() -> None:
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": ["short"], "total": 1})
    disp, queue = _make(t)
    res = await _run(disp.describe_atom("p", "c", {"atom": "Person", "keyword": "s"}), queue)
    assert isinstance(res.content, dict) and "cutItems" not in res.content


async def test_a_clamped_limit_is_said() -> None:
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": [], "total": 0})
    disp, queue = _make(t)
    res = await _run(
        disp.describe_atom("p", "c", {"atom": "Person", "keyword": "x", "limit": 5000}), queue
    )
    assert isinstance(res.content, dict)
    assert res.content["limitClamped"] == {"asked": 5000, "max": DESCRIBE_MAX_PAGE}


async def test_a_limit_within_bounds_says_nothing() -> None:
    t = MockVamTransport()
    t.set_response("describe_atom", {"items": [], "total": 0})
    disp, queue = _make(t)
    res = await _run(
        disp.describe_atom("p", "c", {"atom": "Person", "keyword": "x", "limit": 10}), queue
    )
    assert isinstance(res.content, dict) and "limitClamped" not in res.content


# --- refusal audit phase 6b (#40): enable reaches the bridge on mount and wear --------------------


@pytest.mark.parametrize(
    ("tool", "wire", "args"),
    [
        ("vam_core_mount_package", "mount_package", {"package": "A.B.1", "enable": True}),
        (
            "vam_core_wear_item",
            "wear_item",
            {"atom": "Person", "item": "A.B.1:/Custom/Clothing/x.vam", "enable": True},
        ),
    ],
)
async def test_enable_reaches_the_bridge(tool: str, wire: str, args: dict[str, Any]) -> None:
    t = MockVamTransport()
    t.set_response(wire, {"ok": True})
    disp, queue = _make(t)
    try:
        res = await disp.dispatch("p", "c", tool, args)
    finally:
        await queue.aclose()
    assert res.ok, res.error
    sent = [a for name, a in t.sent_frames if name == wire]
    assert sent and sent[-1]["enable"] is True


def test_the_enable_argument_says_it_is_permanent() -> None:
    from vam_mcp.router import hub_tool_definitions

    schemas = {d.name: d.input_schema for d in hub_tool_definitions()}
    for name in ("vam_core_mount_package", "vam_core_wear"):  # wear: the merged, published name
        desc = schemas[name]["properties"]["enable"]["description"]
        assert "disabled" in desc and "for good" in desc


async def test_a_failed_screenshot_still_says_what_it_pruned(tmp_path: object) -> None:
    # Review of phase 6b, M10: the prune runs before the capture.
    import os
    from pathlib import Path

    import vam_mcp.core_tools as ct
    from vam_mcp.paths import WriteScope

    root = Path(str(tmp_path))
    shots = root / "Saves" / "screenshots" / "vam-mcp"
    shots.mkdir(parents=True)
    for i in range(ct.SHOT_KEEP + 3):
        f = shots / f"screenshot-old-{i:04d}.jpg"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
    t = MockVamTransport()
    t.set_response("screenshot", {"error": "GPU lost"}, ok=False)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )  # fmt: skip
    try:
        res = await disp.dispatch("p", "c", "vam_core_screenshot", {})
    finally:
        await queue.aclose()
    assert not res.ok and "deleted 4" in (res.error or "")
