# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Every published tool has a live smoke check, or a stated reason it has none (pre-launch spec 8).

`scripts/live_smoke.py` checks declare the tools they exercise with `@covers(...)`. A tool that
must never be driven by a smoke run (it would act on the user's own lease, VR headset, audio or
installs) carries a reason in `NO_SMOKE`. Tools whose checks are not written yet are listed, by
family, in `PENDING`, so the gap is visible rather than silent; the release gate requires it empty.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.router import CLIENT_GATED_TOOLS, hub_tool_definitions
from vam_mcp.tools.merges import MERGES

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_smoke.py"
_spec = importlib.util.spec_from_file_location("live_smoke_cov", SCRIPT)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_cov"] = smoke
_spec.loader.exec_module(smoke)

PUBLISHED = {t.name for t in hub_tool_definitions()}


def _covered() -> set[str]:
    return {tool for fn in smoke.CHECKS for tool in smoke.COVERS.get(fn.__name__, ())}


def test_every_published_tool_is_covered_explained_or_pending() -> None:
    missing = PUBLISHED - _covered() - set(smoke.NO_SMOKE) - set(smoke.PENDING)
    assert not missing, f"no smoke check, reason or pending entry for: {sorted(missing)}"


def test_the_three_lists_do_not_overlap() -> None:
    covered, reasons, pending = _covered(), set(smoke.NO_SMOKE), set(smoke.PENDING)
    overlap = (covered & reasons) | (covered & pending) | (reasons & pending)
    assert not overlap, f"listed in more than one of covered/NO_SMOKE/PENDING: {sorted(overlap)}"


def test_every_listed_name_is_a_published_tool() -> None:
    named = _covered() | set(smoke.NO_SMOKE) | set(smoke.PENDING)
    assert named <= PUBLISHED, f"not published: {sorted(named - PUBLISHED)}"


def test_every_reason_and_pending_entry_says_something() -> None:
    assert all(len(v.strip()) > 10 for v in smoke.NO_SMOKE.values())
    assert all(v.strip() for v in smoke.PENDING.values())


def test_every_check_declares_what_it_covers() -> None:
    assert all(smoke.COVERS.get(fn.__name__) for fn in smoke.CHECKS)


#: The content family's item: the recording context writes a .var that holds it.
REC_PACKAGE = "Rec.Pkg.1"
REC_ITEM = f"{REC_PACKAGE}:/Custom/Clothing/Female/rec.vam"


def _recording_call(log: list[str], root: Path | None = None):  # type: ignore[no-untyped-def]
    placed: dict[str, Any] = {}
    worn = {"item": False}  # the content item, once wear_item put it on

    async def call(name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        log.append(name)
        if name == "vam_invoke":
            log.append(str(arguments.get("name", "")))
        if name in MERGES:  # a merged tool's mode, so per-mode coverage can be checked
            log.append(f"{name}:{arguments.get('mode')}")
        if name == "vam_core_storable_json" and arguments.get("mode") == "get":
            # A readable before-state, so every check goes on to call what it declares.
            return False, {"json": {"scale": "1", "holdPositionSpring": "5000"}}
        origin = {"x": 0, "y": 0, "z": 0}
        if name == "vam_core_get_state":
            return False, {
                "autoSimulation": True,
                "frozen": False,
                "gameMode": "edit",
                "openPanels": [],
                "fileBrowserOpen": False,
                "showHiddenAtoms": False,
                "selection": {"atom": "", "controller": ""},
            }
        if name == "vam_lease" and arguments.get("mode") == "status":
            return False, {"you": "proc:1", "holder": {"session": "proc:1"}}
        if name == "vam_core_vam_log":
            return False, {"messageCount": "1", "errorCount": "1", "messages": [], "errors": []}
        if name == "vam_core_audio_info":
            return False, {
                "sources": [{"name": "HeadAudioSource", "pitch": "1"}],
                "sceneClips": {"clips": []},
            }
        if name == "vam_core_get_param" and arguments.get("storable") == "HeadAudioSource":
            return False, 1.0
        if name == "vam_core_ui_tree":
            labels = ("PingAction", "TestToggle", "TestSlider", "TestText", "Open Scene Browser")
            rows = [{"ref": f"ui_{i}", "label": label} for i, label in enumerate(labels)]
            return False, {"widgets": rows}
        if name == "vam_core_add_atom" and arguments.get("type") == "UIButton":
            return False, {"created": arguments.get("id")}
        if name == "vam_core_set_transform":
            placed[str(arguments.get("atom"))] = arguments.get("position", origin)
            return False, {}
        if name == "vam_core_list_atoms":
            if arguments.get("keyword") in ("SmokeCube", "Smoke"):
                where = placed.get("SmokeCube", origin)
                return False, {"items": [{"id": "SmokeCube", "position": where}]}
            if arguments.get("keyword") == "SmokeSceneCube":
                return False, {"items": [{"id": "SmokeSceneCube", "position": origin}]}
            if not arguments.get("keyword"):
                # The smoke Cube, where the command and light checks find it.
                where = placed.get("SmokeCube", origin)
                return False, {"items": [{"id": "SmokeCube", "position": where}]}
            return False, {"items": []}  # an otherwise empty, readable scene
        if name == "vam_core_list_body_parts" and arguments.get("keyword"):
            return False, {"parts": [{"name": arguments["keyword"], "position": origin}]}
        if name == "vam_core_camera" and arguments.get("mode") == "get":
            return False, {
                "position": origin,
                "rotation": origin,
                "forward": {"x": 0, "y": 0, "z": 1},
            }
        if name in (
            "vam_core_load_scene",
            "vam_core_overwrite_scene",
            "vam_core_overwrite_look",
            "vam_core_restore",
        ):
            return False, {"commit_token": "tok"}  # a preview: the check goes on to commit
        if name == "vam_core_checkpoint":
            return False, {"checkpoint": "Saves/vam_mcp/checkpoints/recorded.json"}
        if name == "vam_core_motion" and arguments.get("mode") == "start":
            return False, {"started": True}  # a confirmed start, so the samplers run
        if name == "vam_core_frames" and arguments.get("mode") == "stop":
            return False, {
                "running": False,
                "stopReason": "stopped",
                "window": {"frames": "120", "p50Ms": "16.6"},
                "units": "totalTimeMs is its main-thread time, not the frame time",
            }
        if name == "vam_core_pixel_probe":
            return False, {"points": [{"onScreen": "true", "rgb": ["0", "0", "0"]}]}
        if name == "vam_core_pose_snapshot":
            return False, {"controllers": [{"controller": "lHandControl", "position": origin}]}
        if name == "vam_core_get_transform":
            return False, {"position": origin}
        if name == "vam_core_list_plugins":
            plugin_rows: list[dict[str, Any]] = [
                {"uid": "plugin#0", "url": "x", "scriptControllers": "1", "storables": []}
            ]
            return False, {"plugins": plugin_rows}
        if name == "vam_core_plugin" and arguments.get("mode") == "add":
            return False, {"uid": "plugin#0"}
        if name == "vam_find_content" and not arguments.get("keyword"):
            row = {"ref": REC_ITEM, "package": REC_PACKAGE, "wearable": True, "needsMount": False}
            return False, {"total": 1, "items": [row]}
        if name == "vam_find_content":
            return False, {"total": 0, "items": []}
        if name == "vam_describe_package":
            return False, {"items": [{"ref": REC_ITEM}], "totalItems": 1}
        if name == "vam_core_worn_items":
            uids = ["Tank Top", REC_ITEM] if worn["item"] else ["Tank Top"]
            return False, {"items": [{"uid": u, "kind": "clothing"} for u in uids]}
        if name == "vam_core_wear" and arguments.get("mode") == "item":
            worn["item"] = arguments.get("worn", True) is not False
            return False, {"worn": "true", "subStorables": ["recMaterial"]}
        if name == "vam_core_find_morphs":
            row = {"uid": "m", "paramName": "m", "settable": True, "min": 0, "max": 1, "value": 0}
            return False, {"morphs": [row]}
        if name == "vam_core_get_param" and arguments.get("storable") == "geometry":
            # A clothing toggle reads ON (so the look check goes on); a morph reads 0.
            return False, str(arguments.get("param", "")).startswith("clothing:") or 0
        if name == "vam_core_save" and arguments.get("mode") == "look" and root is not None:
            # A written preset naming what is worn, so the check goes on to strip and re-apply.
            rel = f"Custom/Atom/Person/Appearance/Preset_{arguments['name']}.vap"
            preset = root / rel
            preset.parent.mkdir(parents=True, exist_ok=True)
            ids = [{"id": "Tank Top"}, {"id": REC_ITEM}]
            doc = {"storables": [{"id": "geometry", "clothing": ids}]}
            preset.write_text(json.dumps(doc), encoding="utf-8")
            return False, {"preset": rel}
        return False, {}

    return call


async def _no_cli(_argv: list[str], _env: dict[str, str]) -> tuple[int, Any, str]:
    return 1, {}, ""


def _recording_ctx(tmp_path: Path) -> dict[str, Any]:
    """The run context, with every OS-facing reader stubbed: a unit test never runs tasklist."""

    async def no_tools() -> dict[str, Any]:
        return {}

    async def no_sleep(_seconds: float) -> None:
        return None

    # The scene family reads the files its earlier checks wrote: a smoke scene and a checkpoint.
    scene = tmp_path / "Saves" / "vam_mcp_smoke" / "run-recorded" / "smoke-scene.json"
    scene.parent.mkdir(parents=True, exist_ok=True)
    scene.write_text(
        '{"atoms":[{"id":"CoreControl","storables":[]},{"id":"SmokeSceneCube","storables":'
        '[{"id":"control","position":{"x":"2.5","y":"1","z":"2"}}]}]}',
        encoding="utf-8",
    )
    var = tmp_path / "AddonPackages" / f"{REC_PACKAGE}.var"
    var.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(var, "w") as z:
        z.writestr(REC_ITEM.split(":/", 1)[1], "{}")
    checkpoint = tmp_path / "Saves" / "vam_mcp" / "checkpoints" / "recorded.json"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_text("{}", encoding="utf-8")
    return {
        "vam_root": str(tmp_path),
        "user_scene": "Saves/vam_mcp_smoke/user-copies/user-scene-recorded.json",
        "user_atoms": [],
        "stamp": "recorded",
        "content_item": REC_ITEM,
        "plugin_uid": "plugin#0",
        "plugin_storable": "plugin#0_VamMcpSmoke.VamMcpSmokePlugin",
        "ui_uid": "plugin#1",
        "ui_storable": "plugin#1_VamMcpUiFixture.VamMcpUiFixture",
        "content_package": REC_PACKAGE,
        "scene_touched": True,  # so the put-back check makes its calls
        "atom": "SmokeCube",
        "person": "SmokePerson",
        "sleep": no_sleep,
        "list_tools": no_tools,
        "trust_path": str(tmp_path / "trust.json"),
        "os_vam_pids": lambda: set(),
        # G-032's CLI check: a unit test never spawns `python -m vam_mcp`.
        "run_cli": _no_cli,
    }


def test_every_check_calls_what_it_declares_and_nothing_excused(tmp_path: Path) -> None:
    for fn in smoke.CHECKS:
        called: list[str] = []
        asyncio.run(fn(_recording_call(called, tmp_path), _recording_ctx(tmp_path)))
        declared = set(smoke.COVERS[fn.__name__])
        assert declared <= set(called), f"{fn.__name__} declares {sorted(declared - set(called))}"
        excused = set(called) & set(smoke.NO_SMOKE)
        assert not excused, f"{fn.__name__} drives a NO_SMOKE tool: {sorted(excused)}"


def test_the_excused_tools_are_exactly_the_client_gated_ones() -> None:
    # Moving a tool into NO_SMOKE must be a deliberate, reviewed change to this test.
    # The smoke run covers the HUB's tools (PUBLISHED); a client-gated first-party ADAPTER tool
    # (D-080: vam_adapter_vpb_tag_delete) is live-checked by its adapter's own instrument
    # (scripts/vpb_tags_live.py), so it is outside this list rather than excused in it.
    assert set(smoke.NO_SMOKE) == set(CLIENT_GATED_TOOLS) & PUBLISHED
    assert set(CLIENT_GATED_TOOLS) - PUBLISHED == {"vam_adapter_vpb_tag_delete"}


def test_pending_names_a_known_family_and_only_shrinks() -> None:
    assert set(smoke.PENDING.values()) <= smoke.FAMILIES
    assert len(smoke.PENDING) <= smoke.PENDING_CEILING


def test_a_lease_that_was_not_granted_stops_the_run() -> None:
    assert smoke.lease_granted(False, {"granted": True})
    assert not smoke.lease_granted(False, {"granted": False, "position": 2})
    assert not smoke.lease_granted(True, {"granted": True})
    assert not smoke.lease_granted(False, "lease_held")


def test_no_harness_function_is_defined_twice() -> None:
    # A second family's helper silently replaced the first family's `_listing` once: every check
    # then called the wrong one. Python keeps the last definition without a word.
    import ast

    source = SCRIPT.read_text(encoding="utf-8")
    names = [
        n.name
        for n in ast.parse(source).body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    assert sorted({n for n in names if names.count(n) > 1}) == []


def _declared_modes() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for fn in smoke.CHECKS:
        for tool, modes in smoke.COVERS_MODES.get(fn.__name__, {}).items():
            out.setdefault(tool, set()).update(modes)
    return out


def test_every_mode_of_a_covered_merged_tool_is_driven_by_some_check() -> None:
    # Review of Task 10 step 6 (M-3): coverage counted NAMES, so check_reload_plugin could be
    # deleted -- or turned into a second add -- with the gate still green. Each mode of a merged
    # tool is now declared by the check that drives it.
    from vam_mcp.tools.merges import MERGES

    declared = _declared_modes()
    for name, merge in MERGES.items():
        if name in _covered():
            assert declared.get(name, set()) == set(merge.modes), name


def test_a_declared_mode_is_a_real_mode_of_a_tool_the_check_covers() -> None:
    from vam_mcp.tools.merges import MERGES

    for fn in smoke.CHECKS:
        for tool, modes in smoke.COVERS_MODES.get(fn.__name__, {}).items():
            assert tool in smoke.COVERS[fn.__name__], (fn.__name__, tool)
            assert set(modes) <= set(MERGES[tool].modes), (fn.__name__, tool, modes)


def test_every_check_calls_each_mode_it_declares(tmp_path: Path) -> None:
    for fn in smoke.CHECKS:
        called: list[str] = []
        asyncio.run(fn(_recording_call(called, tmp_path), _recording_ctx(tmp_path)))
        for tool, modes in smoke.COVERS_MODES.get(fn.__name__, {}).items():
            missing = {m for m in modes if f"{tool}:{m}" not in called}
            assert not missing, f"{fn.__name__} declares {tool} modes {sorted(missing)}"


def test_the_smoke_run_keeps_a_lease_its_caller_already_held() -> None:
    # Task 13 follow-up: every client started from one Claude session shares its lease identity
    # (claude:<pid>), so a smoke run's closing release dropped the CALLER's own hold. The run
    # releases only a lease it took.
    me = "claude:6296"
    held = {"holder": {"session": me}, "you": me}
    assert smoke.release_after_run(held) is False
    assert smoke.release_after_run({"holder": None, "you": me}) is True
    assert smoke.release_after_run({"holder": {"session": "claude:1"}, "you": me}) is True


def test_an_UNKNOWN_lease_status_is_never_ours_to_release() -> None:
    # G-046 (1): since G-045 (D-064) a status can say `readable: false` -- no holder is known, and
    # "no holder" there must not read as "free, so the run took it". An unparseable reply is no
    # better. Both used to release (Task 13 follow-up: "unknown: release, as before").
    me = "claude:6296"
    unreadable = {"path": "x", "readable": False, "reasons": {"file": "..."}, "you": me}
    assert smoke.release_after_run(unreadable) is False
    assert smoke.release_after_run("unreadable") is False


def test_a_status_with_no_session_on_either_side_releases() -> None:
    # Review: `bool(me)` -- an unknown caller identity never counts as "held by me".
    assert smoke.release_after_run({"holder": {"session": None}, "you": None}) is True
    assert smoke.release_after_run({"holder": {"session": "claude:1"}}) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("held_before", "released"), [(True, False), (False, True)])
async def test_the_run_releases_only_a_lease_it_took(held_before: bool, released: bool) -> None:
    me = "claude:6296"
    calls: list[dict[str, Any]] = []

    async def call(name: str, args: dict[str, Any]) -> tuple[bool, object]:
        calls.append(args)
        if args.get("mode") == "status":
            holder = {"session": me} if held_before else None
            return False, {"holder": holder, "you": me}
        return False, {"granted": True}

    async def body() -> list[dict[str, Any]]:
        return [{"check": "x"}]

    assert await smoke.under_the_lease(call, body) == [{"check": "x"}]
    assert ({"mode": "release"} in calls) is released


_UNREADABLE = {"path": "x", "readable": False, "reasons": {"file": "could not be read"}}


@pytest.mark.asyncio
async def test_an_unreadable_status_is_RETRIED_and_a_readable_one_then_decides() -> None:
    me = "claude:6296"
    calls: list[dict[str, Any]] = []
    views = [_UNREADABLE, _UNREADABLE, {"holder": None, "you": me}]

    async def call(name: str, args: dict[str, Any]) -> tuple[bool, object]:
        calls.append(args)
        if args.get("mode") == "status":
            return False, views.pop(0)
        return False, {"granted": True}

    async def body() -> list[dict[str, Any]]:
        return [{"check": "x"}]

    assert await smoke.under_the_lease(call, body, pause=0) == [{"check": "x"}]
    assert [c["mode"] for c in calls] == ["status", "status", "status", "acquire", "release"]


@pytest.mark.asyncio
async def test_a_status_that_STAYS_unreadable_runs_nothing_and_leaves_the_lease_alone() -> None:
    calls: list[dict[str, Any]] = []

    async def call(name: str, args: dict[str, Any]) -> tuple[bool, object]:
        calls.append(args)
        if args.get("mode") == "status":
            return False, _UNREADABLE
        return False, {"granted": True}

    ran: list[bool] = []

    async def body() -> list[dict[str, Any]]:
        ran.append(True)
        return []

    with pytest.raises(SystemExit, match="unreadable") as caught:
        await smoke.under_the_lease(call, body, pause=0)
    assert "left alone" in str(caught.value)
    assert ran == []
    assert {c["mode"] for c in calls} == {"status"}  # never acquired, never released
    assert len(calls) == smoke.LEASE_STATUS_TRIES


@pytest.mark.asyncio
async def test_an_ERROR_status_reply_is_unknown_too() -> None:
    # A refused status call (is_error) carries no holder either; it is not "free".
    calls: list[dict[str, Any]] = []

    async def call(name: str, args: dict[str, Any]) -> tuple[bool, object]:
        calls.append(args)
        if args.get("mode") == "status":
            return True, {"error": "boom"}
        return False, {"granted": True}

    async def body() -> list[dict[str, Any]]:
        return []

    with pytest.raises(SystemExit):
        await smoke.under_the_lease(call, body, pause=0)
    assert {c["mode"] for c in calls} == {"status"}


@pytest.mark.asyncio
async def test_a_failing_run_still_releases_the_lease_it_took() -> None:
    calls: list[dict[str, Any]] = []

    async def call(name: str, args: dict[str, Any]) -> tuple[bool, object]:
        calls.append(args)
        if args.get("mode") == "status":
            return False, {"holder": None, "you": "claude:1"}
        return False, {"granted": True}

    async def body() -> list[dict[str, Any]]:
        raise RuntimeError("a check blew up")

    with pytest.raises(RuntimeError):
        await smoke.under_the_lease(call, body)
    assert calls[-1] == {"mode": "release"}
