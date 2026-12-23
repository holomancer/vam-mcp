# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The scene family of live smoke checks.

The fake answers in shapes recorded from a live run
(tests/fixtures/smoke/live-shapes-scene.json) and keeps REAL files on disk, because the
scene checks are judged by them. These checks replace the open scene, so the user's scene is saved
FIRST (a timestamped copy that is never deleted), the family works on VaM's New scene plus a Cube,
and the last check loads the user's copy back whenever anything was replaced. A mistake here could
lose the user's only copy of an unsaved scene, so most tests below pin one part of that protection.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.tools.merges import dispatched, member_names

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_scene", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_scene"] = smoke
_spec.loader.exec_module(smoke)

SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-scene.json").read_text(encoding="utf-8")
)
Vec = tuple[float, float, float]
USER_ATOMS: dict[str, Vec] = {"CoreControl": (0.0, 0.0, 1.5), "Person": (0.0, 0.0, 0.0)}
USER_SCENE_NAME = "Saves/scene/my-scene.json"
NEW_SCENE: dict[str, Vec] = {"CoreControl": (0.0, 0.0, 0.0)}
STAMP = "20261116_120000_000000"
COPY = f"{smoke.USER_COPY_DIR}/user-scene-{STAMP}.json"
RUN_DIR = f"{smoke.SCENE_DIR}/run-{STAMP}"
SMOKE = f"{RUN_DIR}/smoke-scene.json"
FAMILY = [*smoke.SCENE_SETUP, *smoke.SCENE_CHECKS]


def _xyz(v: Vec) -> dict[str, str]:
    return {"x": f"{v[0]:g}", "y": f"{v[1]:g}", "z": f"{v[2]:g}"}


class SceneVaM:
    """Live atoms, scene files on disk, checkpoints, loads, freeze, mode and stalled plugins."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.atoms: dict[str, Vec] = dict(USER_ATOMS)
        self.plugins: dict[str, str] = {}
        self.scene = USER_SCENE_NAME
        self.flag = False  # the freeze flag scene_stop/scene_play set
        self.auto_sim = True
        self.loading = False
        self.mode = "edit"
        self.auto_freeze_edit = False
        self.physics_on_after_new = False
        self.faults: set[str] = set()
        self.calls: list[str] = []
        self.loads: list[str] = []
        self.mode_calls = 0
        self.tokens = 0
        self.checkpoints = 0
        # The scene's clip library, saved in a checkpoint like the atoms.
        self.clips: set[str] = {"user_clip.wav"}
        self.clip_snapshots: dict[str, set[str]] = {}

    def ctx(self) -> dict[str, Any]:
        return {"vam_root": str(self.root), "stamp": STAMP}

    @property
    def frozen(self) -> bool:
        return self.flag or self.loading or not self.auto_sim

    @property
    def stalled(self) -> list[str]:
        return [u for u in self.plugins.values() if "Nobody." in u]

    # --- scene files ---------------------------------------------------------------------------
    def _doc(self) -> dict[str, Any]:
        atoms: list[dict[str, Any]] = []
        for uid, pos in self.atoms.items():
            storables: list[dict[str, Any]] = [{"id": "control", "position": _xyz(pos)}]
            if uid == "CoreControl" and self.plugins:
                storables.append({"id": "PluginManager", "plugins": dict(self.plugins)})
            atoms.append({"id": uid, "storables": storables})
        return {"atoms": atoms}

    def _write(self, rel: str) -> None:
        smoke_file = rel.endswith("smoke-scene.json")
        if "save_writes_nothing" in self.faults and smoke_file:
            return
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = self._doc()
        if "copy_missing_atom" in self.faults and "user-copies" in rel:
            doc["atoms"] = [a for a in doc["atoms"] if a["id"] != "Person"]
        if "save_wrong_position" in self.faults and smoke_file:
            for a in doc["atoms"]:
                if a["id"] == smoke.SCENE_CUBE:
                    x, y, z = self.atoms[smoke.SCENE_CUBE]
                    a["storables"][0]["position"] = _xyz((x + 1.0, y, z))
        if "save_stale_position" in self.faults:
            for a in doc["atoms"]:
                if a["id"] == smoke.SCENE_CUBE:
                    a["storables"][0]["position"] = _xyz(smoke.SCENE_CUBE_AT)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def _load(self, rel: str) -> None:
        doc = json.loads((self.root / rel).read_text(encoding="utf-8"))
        self.atoms, self.plugins = {}, {}
        for a in doc["atoms"]:
            pos: Vec = (0.0, 0.0, 0.0)
            for st in a.get("storables", []):
                if not isinstance(st, dict):
                    continue
                if st.get("id") == "control":
                    p = st["position"]
                    pos = (float(p["x"]), float(p["y"]), float(p["z"]))
                if st.get("id") == "PluginManager":
                    self.plugins = dict(st.get("plugins", {}))
            self.atoms[a["id"]] = pos
        self.scene = rel

    def _preview(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.tokens += 1
        return False, {"commit_token": f"t{self.tokens}", "op": name, "arguments": args}

    def _loaded(self, rel: str, ready: bool = True, stable: bool = True) -> dict[str, Any]:
        return {
            "loaded": rel,
            "ready": "true" if ready else "false",
            "sceneName": rel,
            "uidStable": "true" if stable else "false",
        }

    def _freeze_reply(self) -> dict[str, Any]:
        return {
            "frozen": "true" if self.frozen else "false",
            "queried": "false",
            "holders": {
                "isLoading": "true" if self.loading else "false",
                "autoSimulationOff": "false" if self.auto_sim else "true",
            },
            "flagMasked": "true" if (self.loading or not self.auto_sim) else "false",
            "holdersComplete": "false",
        }

    def _audio_import(self, args: dict[str, Any]) -> tuple[bool, Any]:
        """The hub copies the file into Saves/vam_mcp/audio/; VaM adds the clip by file name."""
        source = Path(args["file"])
        dest = self.root / smoke.AUDIO_IMPORT_DIR / source.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        copied = not dest.exists()  # the hub never writes over a file already there
        if copied:
            dest.write_bytes(source.read_bytes())
        if "import_not_listed" not in self.faults:
            self.clips.add(source.name)
        reply = {"uid": source.name, "ready": True, "copied": copied, "already": not copied}
        return False, reply

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        # The checks call vam_core_set_mode with a mode; this fake answers as the member the hub
        # resolves it to, because its behaviour is keyed by the members' names.
        if name in member_names():  # a member's own name is refused, as the hub refuses it
            self.calls.append(name)
            return True, f"[not_found; not retriable] {unpublished_refusal(name)}"
        name, args = dispatched(name, args)
        self.calls.append(name)
        if name == "vam_core_list_atoms":
            after_put_back = any("user-copies" in x for x in self.loads)
            if "cube_listing_unreadable" in self.faults and after_put_back and args.get("keyword"):
                return True, "[not_connected; retriable] VaM is not connected"
            kw = str(args.get("keyword", "")).lower()
            ids = sorted(a for a in self.atoms if kw in a.lower())
            offset = int(args.get("offset", 0) or 0)
            limit = int(args.get("limit", 0) or 0) or 100
            page = ids[offset : offset + min(limit, 100)]
            items = [
                {"id": a, "position": dict(zip("xyz", self.atoms[a], strict=True))} for a in page
            ]
            return False, {"items": items, "total": len(ids), "returned": len(items)}
        if name == "vam_core_add_atom":
            p = args["position"]
            self.atoms[args["id"]] = (float(p["x"]), float(p["y"]), float(p["z"]))
            return "add_errs_but_adds" in self.faults, {"created": args["id"]}
        if name == "vam_core_set_transform":
            if "move_ignored" not in self.faults:
                p = args["position"]
                self.atoms[args["atom"]] = (float(p["x"]), float(p["y"]), float(p["z"]))
            return "move_errs_but_moves" in self.faults, {"atom": args["atom"]}
        if name == "vam_core_save_scene":
            return self._save(args["path"])
        if name in (
            "vam_core_overwrite_scene",
            "vam_core_restore",
            "vam_core_load_scene",
            "vam_core_remove_atom",
        ):
            return self._preview(name, args)
        if name == "vam_core_remove_atom_commit":
            if args["atom"] not in self.atoms:
                return True, "[item_missing; not retriable] no such atom"
            del self.atoms[args["atom"]]
            return False, {"removed": args["atom"]}
        if name == "vam_core_overwrite_scene_commit":
            if "overwrite_noop" not in self.faults:
                self._write(args["path"])
            reply = copy.deepcopy(SHAPES["vam_core_overwrite_scene_commit"])
            if "overwrite_says_not_replaced" in self.faults:
                reply["replaced"] = "false"
            return False, reply
        if name == "vam_core_checkpoint":
            if "checkpoint_errs" in self.faults:
                return True, "[internal; not retriable] checkpoint failed"
            self.checkpoints += 1
            rel = f"{smoke.CHECKPOINT_DIR}/smoke_{self.checkpoints}.json"
            if "checkpoint_path_outside" in self.faults:
                rel = USER_SCENE_NAME
            elif "checkpoint_no_file" not in self.faults:
                self._write(rel)
                self._prune()
            self.clip_snapshots[rel] = set(self.clips)
            reply = copy.deepcopy(SHAPES["vam_core_checkpoint"])
            reply["checkpoint"] = rel
            return False, reply
        if name == "vam_core_restore_commit":
            if "restore_noop" not in self.faults:
                self._load(args["checkpoint"])
                self.clips = set(self.clip_snapshots.get(args["checkpoint"], self.clips))
            reply = copy.deepcopy(SHAPES["vam_core_restore_commit"])
            if "restore_not_ready" in self.faults:
                reply["ready"] = "false"
            return False, reply
        if name == "vam_core_load_scene_commit":
            return self._load_commit(args)
        if name == "vam_core_audio_info":
            clips = [{"uid": u} for u in sorted(self.clips)]
            return False, {"sources": [], "sceneClips": {"clips": clips}}
        if name == "vam_core_audio_import":
            return self._audio_import(args)
        if name == "vam_core_get_state":
            return False, {
                "frozen": self.frozen,
                "gameMode": self.mode,
                "autoSimulation": self.auto_sim,
                "loading": self.loading,
                "scene": self.scene,
            }
        if name in ("vam_core_scene_stop", "vam_core_scene_play"):
            stop = name == "vam_core_scene_stop"
            if "stop_noop_while_loading" in self.faults:
                # The stop does nothing, but a load in progress holds the freeze: get_state reads
                # frozen, which says nothing about the stop.
                self.loading = stop
                if stop:
                    return False, self._freeze_reply()
            if f"{'stop' if stop else 'play'}_noop" not in self.faults:
                self.flag = stop
            return False, self._freeze_reply()
        if name == "vam_core_game_mode":
            return self._game_mode(args["mode"])
        if name in ("vam_core_diagnose_scene", "vam_core_repair_scene"):
            return self._verdict(name)
        return True, f"unexpected {name}"

    def _save(self, rel: str) -> tuple[bool, Any]:
        exists = (self.root / rel).exists()
        if exists and "second_save_other_error" in self.faults:
            return True, "[indeterminate; retriable] the bridge timed out"
        if exists and "second_save_overwrites" not in self.faults:
            return True, SHAPES["vam_core_save_scene#exists"]
        user_copy = "user-copies" in rel
        if user_copy and "copy_save_errs" in self.faults:
            return True, "[indeterminate; not retriable] could not write"
        self._write(rel)
        reply = copy.deepcopy(SHAPES["vam_core_save_scene"])
        if user_copy and "copy_dropped" in self.faults:
            reply["droppedStorables"] = ["Person/SomePlugin"]
        if user_copy and "copy_hook_errors" in self.faults:
            reply["saveHooks"]["afterErrors"] = ["a plugin's save hook threw"]
        smoke_file = rel.endswith("smoke-scene.json")
        return smoke_file and "save_errs_but_writes" in self.faults, reply

    def _load_commit(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args.get("new"):
            self.loads.append("<new>")
            if "new_noop" not in self.faults:
                self.atoms, self.plugins, self.scene = dict(NEW_SCENE), {}, ""
            if "new_masks_freeze" in self.faults:
                self.auto_sim = False
            if self.physics_on_after_new:
                self.auto_sim = True
            return False, self._loaded("", ready="new_not_ready" not in self.faults)
        rel = args["path"]
        self.loads.append(rel)
        if "user-copies" in rel:
            if "putback_fails" in self.faults:
                return True, "[indeterminate; not retriable] load failed"
            if "putback_noop" in self.faults:
                return False, self._loaded(rel)  # says ready, but nothing changed
            self._load(rel)
            if "putback_drops_atom" in self.faults:
                del self.atoms["Person"]
            if "putback_keeps_cube" in self.faults:
                self.atoms[smoke.SCENE_CUBE] = smoke.SCENE_CUBE_AT
            if "putback_still_loading" in self.faults:
                self.loading = True
            if "putback_wrong_name" in self.faults:
                self.scene = "Saves/scene/something-else.json"
            return "putback_errs_but_loads" in self.faults, self._loaded(
                rel,
                ready="putback_not_ready" not in self.faults,
                stable="putback_uid_unstable" not in self.faults,
            )
        if "load_noop" not in self.faults:
            self._load(rel)
        if "load_cube_elsewhere" in self.faults and smoke.SCENE_CUBE in self.atoms:
            x, y, z = self.atoms[smoke.SCENE_CUBE]
            self.atoms[smoke.SCENE_CUBE] = (x + 1.0, y, z)
        fault = "load_broken_not_ready" if "broken" in rel else "load_not_ready"
        return False, self._loaded(rel, ready=fault not in self.faults)

    def _game_mode(self, mode: str) -> tuple[bool, Any]:
        self.mode_calls += 1
        back = self.mode_calls == 2
        before = self.frozen
        if "mode_noop" not in self.faults and not (back and "mode_no_return" in self.faults):
            self.mode = mode
            if self.auto_freeze_edit:
                self.flag = mode == "edit"
        err = (back and "mode_back_errs" in self.faults) or (
            not back and "mode_errs_but_switches" in self.faults
        )
        return err, {
            "mode": mode,
            "frozenBefore": "true" if before else "false",
            "frozenAfter": "true" if self.frozen else "false",
        }

    def _prune(self) -> None:
        folder = self.root / smoke.CHECKPOINT_DIR
        files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
        for f in files[: max(0, len(files) - smoke.CHECKPOINTS_KEPT)]:
            f.unlink()

    def _verdict(self, name: str) -> tuple[bool, Any]:
        reason = "its file does not exist -- usually its package is not installed"
        if "diagnose_wrong_reason" in self.faults:
            reason = "its file exists but no script is running"
        rows = [
            {"atom": "CoreControl", "scope": "scene", "uid": uid, "url": u, "reason": reason}
            for uid, u in self.plugins.items()
            if "Nobody." in u
        ]
        not_loaded: list[dict[str, Any]] = []
        if "diagnose_double_reports" in self.faults:
            not_loaded = [dict(r) for r in rows]
        if "diagnose_misses_plugin" in self.faults:
            rows = []
        healthy = not self.stalled
        if name == "vam_core_diagnose_scene":
            seen = healthy
            if "diagnose_blind" in self.faults:
                seen = True
            if "diagnose_always_sick" in self.faults:
                seen = False
            return False, {
                "plugins": rows,
                "pluginsNotLoaded": not_loaded,
                "healthy": "true" if seen else "false",
            }
        fixed = healthy or "repair_lies" in self.faults
        return False, {
            "plugins": rows,
            "fixed": "true" if fixed else "false",
            "contentFixed": "true",
        }


def run_family(vam: SceneVaM, ctx: dict[str, Any] | None = None) -> dict[str, bool]:
    results = asyncio.run(smoke.run_these(vam.call, ctx or vam.ctx(), FAMILY))
    return {r["fn"]: r["passed"] for r in results}


def copies(root: Path) -> list[str]:
    folder = root / smoke.USER_COPY_DIR
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


REPLACING = {
    "vam_core_load_scene_commit",
    "vam_core_restore_commit",
    "vam_core_overwrite_scene_commit",
    "vam_core_remove_atom_commit",
    "vam_core_add_atom",
    "vam_core_set_transform",
    "vam_core_checkpoint",
    "vam_core_scene_stop",
    "vam_core_scene_play",
    "vam_core_game_mode",
    "vam_core_repair_scene",
}


@pytest.fixture(autouse=True)
def _own_temp_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # The audio check writes its clip to the system temp folder under the run's time stamp, so two
    # test processes sharing that folder can take each other's file.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path_factory.mktemp("temp")))


# --- the honest run ---------------------------------------------------------------------------


def test_every_scene_check_PASSES_and_the_users_scene_comes_back(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    got = run_family(vam)
    assert all(got.values()), got
    assert vam.atoms == USER_ATOMS  # the user's scene is back, without the smoke Cube
    assert not (tmp_path / RUN_DIR).exists()  # every smoke file deleted
    assert copies(tmp_path) == [Path(COPY).name]  # the user's copy is KEPT
    assert not list((tmp_path / smoke.CHECKPOINT_DIR).glob("*.json"))
    assert (vam.mode, vam.flag) == ("edit", False)


def test_the_users_scene_is_saved_before_anything_changes_and_put_back_last() -> None:
    assert smoke.CHECKS[0] is smoke.check_health
    assert smoke.CHECKS[1] is smoke.check_user_scene_saved
    assert smoke.CHECKS[-len(smoke.SCENE_CHECKS) :] == smoke.SCENE_CHECKS
    assert smoke.CHECKS[-1] is smoke.check_put_back_user_scene


# --- the run itself opens VaM's New scene, right after the user's copy ---------------------------


def test_the_new_scene_is_opened_right_after_the_users_copy() -> None:
    # On a scene with something at the smoke Person's spot, add_person refuses it ("the spot is not
    # clear") and the checks that need the Person fail too. The families are placed for the New
    # scene, so the run opens it.
    assert smoke.CHECKS[2] is smoke.check_new_scene_first
    assert smoke.SCENE_SETUP == [smoke.check_user_scene_saved, smoke.check_new_scene_first]


def test_the_new_scene_check_PASSES_and_leaves_the_new_scene_open(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    ctx = vam.ctx()
    results = asyncio.run(smoke.run_these(vam.call, ctx, list(smoke.SCENE_SETUP)))
    assert [r["passed"] for r in results] == [True, True], results
    assert vam.atoms == NEW_SCENE  # the user's atoms are gone, and so is the marker
    assert vam.loads == ["<new>"]
    assert ctx["scene_touched"] is True  # so the put-back runs whatever happens next


@pytest.mark.parametrize("fault", ["new_noop", "new_not_ready", "add_errs_but_adds"])
def test_a_new_scene_that_did_not_visibly_open_FAILS(tmp_path: Path, fault: str) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add(fault)
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), list(smoke.SCENE_SETUP)))
    assert results[1]["passed"] is False


def test_a_new_scene_still_loading_FAILS(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    real = vam.call

    async def loading(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_core_load_scene_commit":
            vam.loading = True
        return err, data

    results = asyncio.run(smoke.run_these(loading, vam.ctx(), list(smoke.SCENE_SETUP)))
    assert results[1]["passed"] is False


def _new_scene_result(vam: SceneVaM, call: Any) -> dict[str, Any]:
    ctx = vam.ctx()
    asyncio.run(smoke.check_user_scene_saved(vam.call, ctx))
    result: dict[str, Any] = asyncio.run(smoke.check_new_scene_first(call, ctx))
    return result


@pytest.mark.parametrize(
    "fault",
    [
        "add_ignored",  # add_atom says created, but nothing was listed: no before-state
        "state_unreadable",  # get_state could not be read after the load
        "named_after_load",  # the load ended on a scene with a file name: not the New scene
        "commit_errs_but_loads",  # the commit reported an error
        "unnamed_noop",  # the user's scene had no name and the load did nothing: only the marker
    ],
)
def test_each_part_of_the_new_scene_judge_can_FAIL_it(tmp_path: Path, fault: str) -> None:
    vam = SceneVaM(tmp_path)
    if fault == "unnamed_noop":
        vam.scene = ""
        vam.faults.add("new_noop")
    real = vam.call

    async def faulty(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if fault == "add_ignored" and name == "vam_core_add_atom":
            return False, {"created": args["id"]}
        if fault == "state_unreadable" and name == "vam_core_get_state" and vam.loads:
            return True, "[not_connected; retriable] VaM is not connected"
        err, data = await real(name, args)
        if name == "vam_core_load_scene_commit":
            if fault == "named_after_load":
                vam.scene = "Saves/scene/other.json"
            if fault == "commit_errs_but_loads":
                err = True
        return err, data

    assert _new_scene_result(vam, faulty)["passed"] is False


def test_a_marker_that_appears_after_the_copy_FAILS_and_replaces_nothing(tmp_path: Path) -> None:
    # The copy refuses a marker already there (below); this is the check's own guard, for one
    # that appears between the copy and the New scene.
    vam = SceneVaM(tmp_path)
    ctx = vam.ctx()
    assert asyncio.run(smoke.check_user_scene_saved(vam.call, ctx))["passed"] is True
    vam.atoms[smoke.NEW_SCENE_MARKER] = (0.0, -2.0, 0.0)
    vam.calls.clear()
    result = asyncio.run(smoke.check_new_scene_first(vam.call, ctx))
    assert result["passed"] is False
    assert not REPLACING & set(vam.calls)


def test_the_scene_family_still_arms_the_put_back_when_the_new_scene_was_refused(
    tmp_path: Path,
) -> None:
    # The New-scene check refused before changing anything, so it armed nothing: the scene
    # family's own first replacement must arm the put-back, or the user is left on the New scene.
    vam = SceneVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_user_scene_saved(vam.call, ctx))
    vam.atoms[smoke.NEW_SCENE_MARKER] = (0.0, -2.0, 0.0)
    results = asyncio.run(
        smoke.run_these(vam.call, ctx, [smoke.check_new_scene_first, *smoke.SCENE_CHECKS])
    )
    assert results[0]["passed"] is False
    assert [x for x in vam.loads if "user-copies" in x] == [COPY]
    assert vam.atoms == USER_ATOMS


def test_a_marker_in_the_open_scene_stops_the_copy_and_says_where_the_users_copy_is(
    tmp_path: Path,
) -> None:
    # A marker an aborted run left in the user's scene must not be saved into their copy, or every
    # later run on that copy would refuse to open the New scene.
    vam = SceneVaM(tmp_path)
    vam.atoms[smoke.NEW_SCENE_MARKER] = (0.0, -2.0, 0.0)
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), FAMILY))
    first = results[0]
    assert first["passed"] is False and smoke.USER_COPY_DIR in first["observer"]
    assert smoke.NEW_SCENE_MARKER in first["observer"]
    assert "vam_core_save_scene" not in vam.calls
    assert not REPLACING & set(vam.calls)


@pytest.mark.parametrize("fault", ["new_noop", "preview_errs"])
def test_the_marker_never_outlives_the_new_scene_check(tmp_path: Path, fault: str) -> None:
    # Whatever the load did, the marker is removed before the check returns: nothing of the run's is
    # left in the scene.
    vam = SceneVaM(tmp_path)
    if fault == "new_noop":
        vam.faults.add(fault)
    real = vam.call

    async def faulty(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if fault == "preview_errs" and name == "vam_core_load_scene":
            return True, "[indeterminate; retriable] the bridge timed out"
        return await real(name, args)

    result = _new_scene_result(vam, faulty)
    assert result["passed"] is False
    assert smoke.NEW_SCENE_MARKER not in vam.atoms
    # Judged by a listing after the removal, not by the removal's own reply.
    assert result["after"]["markerRemoved"] == "removed"


def test_a_removal_that_did_not_take_is_reported_as_still_there(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add("new_noop")
    real = vam.call

    async def stuck(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_remove_atom_commit":
            return False, {"removed": args["atom"]}  # says removed, removes nothing
        return await real(name, args)

    result = _new_scene_result(vam, stuck)
    assert result["after"]["markerRemoved"] == "still there"


def test_a_marker_nobody_could_list_is_reported_unknown(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    real = vam.call

    async def blind(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_list_atoms" and args.get("keyword") and vam.loads:
            return True, "[not_connected; retriable] VaM is not connected"
        return await real(name, args)

    result = _new_scene_result(vam, blind)
    assert result["passed"] is False
    assert result["after"]["markerRemoved"] == "unknown"


def test_a_new_scene_check_that_passes_removes_nothing(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    result = _new_scene_result(vam, vam.call)
    assert result["passed"] is True
    assert "vam_core_remove_atom_commit" not in vam.calls
    assert result["after"]["markerRemoved"] is None


def test_the_new_scene_is_not_opened_without_the_users_copy(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    result = asyncio.run(smoke.check_new_scene_first(vam.call, vam.ctx()))
    assert result["passed"] is False
    assert vam.calls == []


def test_the_users_scene_comes_back_after_a_failed_new_scene(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add("new_not_ready")
    ctx = vam.ctx()
    asyncio.run(smoke.run_these(vam.call, ctx, list(smoke.SCENE_SETUP)))
    put_back = asyncio.run(smoke.check_put_back_user_scene(vam.call, ctx))
    assert put_back["passed"] is True
    assert vam.atoms == USER_ATOMS


def test_the_user_scene_is_loaded_once_and_the_family_works_on_the_new_scene(
    tmp_path: Path,
) -> None:
    # The smoke scene is VaM's New scene plus a Cube, so diagnose judges a scene we built. A user
    # scene with its own stalled plugin must not fail the family.
    vam = SceneVaM(tmp_path)
    vam.plugins = {"plugin#0": "Nobody.UsersOwnMissingPlugin.1:/x.cs"}
    got = run_family(vam)
    assert all(got.values()), got
    assert vam.loads[0] == "<new>"
    assert [x for x in vam.loads if "user-copies" in x] == [COPY]
    assert vam.plugins == {"plugin#0": "Nobody.UsersOwnMissingPlugin.1:/x.cs"}


def test_a_scene_with_more_than_one_page_of_atoms_comes_back_whole(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    for i in range(120):
        vam.atoms[f"A{i:03d}"] = (0.0, 0.0, 0.0)
    want = dict(vam.atoms)
    assert all(run_family(vam).values())
    assert vam.atoms == want


# --- the user's copy -----------------------------------------------------------------------------


def test_copies_from_earlier_runs_are_never_deleted(tmp_path: Path) -> None:
    folder = tmp_path / smoke.USER_COPY_DIR
    folder.mkdir(parents=True)
    (folder / "user-scene-20261115_010101_000000.json").write_text("OLD", encoding="utf-8")
    loose = tmp_path / smoke.SCENE_DIR / "user-scene-before-smoke.json"
    loose.write_text("LOOSE", encoding="utf-8")
    assert all(run_family(SceneVaM(tmp_path)).values())
    assert (folder / "user-scene-20261115_010101_000000.json").read_text(encoding="utf-8") == "OLD"
    assert loose.read_text(encoding="utf-8") == "LOOSE"


@pytest.mark.parametrize(
    "fault", ["copy_save_errs", "copy_dropped", "copy_hook_errors", "copy_missing_atom"]
)
def test_a_copy_that_is_not_whole_replaces_nothing(tmp_path: Path, fault: str) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add(fault)
    got = run_family(vam)
    assert not any(got.values()), got
    assert not REPLACING & set(vam.calls)
    assert vam.atoms == USER_ATOMS


def test_a_smoke_cube_left_by_an_earlier_run_stops_the_family(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    vam.atoms[smoke.SCENE_CUBE] = smoke.SCENE_CUBE_AT
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), FAMILY))
    first = results[0]
    assert first["passed"] is False and smoke.USER_COPY_DIR in first["observer"]
    assert "vam_core_save_scene" not in vam.calls
    assert not REPLACING & set(vam.calls)


def test_the_put_back_reports_the_open_scene_and_where_its_copy_is(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), FAMILY))
    note = smoke.scene_note(results)
    assert USER_SCENE_NAME in note and COPY in note


# --- the put-back --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fault",
    [
        "putback_fails",
        "putback_noop",
        "putback_not_ready",
        "putback_uid_unstable",
        "putback_errs_but_loads",
        "putback_keeps_cube",
        "putback_drops_atom",
        "cube_listing_unreadable",
        "putback_still_loading",
        "putback_wrong_name",
    ],
)
def test_the_put_back_FAILS_unless_the_users_scene_is_visibly_back(
    tmp_path: Path, fault: str
) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add(fault)
    got = run_family(vam)
    assert got["check_put_back_user_scene"] is False
    assert copies(tmp_path) == [Path(COPY).name]


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("putback_drops_atom", "check_put_back_user_scene"),
        ("copy_missing_atom", "check_user_scene_saved"),
    ],
)
def test_an_atom_missing_on_page_two_is_caught(tmp_path: Path, fault: str, check: str) -> None:
    # 120 atoms sort before "Person", so it is on the second page of list_atoms.
    vam = SceneVaM(tmp_path)
    for i in range(120):
        vam.atoms[f"A{i:03d}"] = (0.0, 0.0, 0.0)
    vam.faults.add(fault)
    assert run_family(vam)[check] is False


def test_an_empty_listing_and_an_empty_copy_is_not_a_good_copy(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    vam.atoms = {}
    result = asyncio.run(smoke.check_user_scene_saved(vam.call, vam.ctx()))
    assert result["passed"] is False


def test_a_scene_still_loading_is_not_back_even_when_the_user_was_frozen(tmp_path: Path) -> None:
    # The user had frozen their scene, so "frozen" after the load looks right -- but it is the
    # load that holds it.
    vam = SceneVaM(tmp_path)
    vam.flag = True
    vam.faults.add("putback_still_loading")
    assert run_family(vam)["check_put_back_user_scene"] is False


def test_a_noop_put_back_is_caught_on_a_scene_of_many_pages(tmp_path: Path) -> None:
    # With 100+ atoms sorting before the Cube, page one alone would hide it.
    vam = SceneVaM(tmp_path)
    for i in range(120):
        vam.atoms[f"A{i:03d}"] = (0.0, 0.0, 0.0)
    vam.faults.add("putback_noop")
    assert run_family(vam)["check_put_back_user_scene"] is False


@pytest.mark.parametrize("fault", ["save_writes_nothing", "new_noop"])
def test_the_users_scene_comes_back_after_a_scene_check_gives_up(
    tmp_path: Path, fault: str
) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add(fault)
    got = run_family(vam)
    assert got["check_put_back_user_scene"] is True
    assert vam.atoms == USER_ATOMS


@pytest.mark.parametrize("raising", ["vam_core_diagnose_scene", "vam_core_add_atom"])
def test_the_users_scene_comes_back_after_a_scene_check_raises(
    tmp_path: Path, raising: str
) -> None:
    vam = SceneVaM(tmp_path)

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == raising:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    results = asyncio.run(smoke.run_these(flaky, vam.ctx(), FAMILY))
    assert results[-1]["passed"] is True
    assert vam.atoms == USER_ATOMS
    assert not (tmp_path / RUN_DIR).exists()


def test_with_nothing_replaced_the_put_back_loads_nothing(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    ctx = vam.ctx()
    result = asyncio.run(smoke.check_put_back_user_scene(vam.call, ctx))
    assert result["passed"] is False  # nothing was tested: not a pass
    assert not REPLACING & set(vam.calls)


# --- mode and freeze -----------------------------------------------------------------------------


@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("mode", ["play", "edit"])
def test_the_users_mode_and_freeze_are_put_back(tmp_path: Path, flag: bool, mode: str) -> None:
    vam = SceneVaM(tmp_path)
    vam.flag, vam.mode = flag, mode
    assert all(run_family(vam).values())
    assert (vam.flag, vam.mode) == (flag, mode)


def test_auto_freeze_on_edit_does_not_leave_the_user_frozen(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    vam.auto_freeze_edit = True
    vam.mode, vam.flag = "edit", False
    assert all(run_family(vam).values())
    assert (vam.mode, vam.flag) == ("edit", False)


def test_a_masked_freeze_leaves_the_users_flag_alone(tmp_path: Path) -> None:
    # Physics off holds the freeze: the flag cannot be read, so it is not "put back" either way.
    vam = SceneVaM(tmp_path)
    vam.auto_sim, vam.flag = False, False
    run_family(vam)
    assert vam.flag is False


def test_a_freeze_the_user_never_set_is_not_invented(tmp_path: Path) -> None:
    # Physics was off at the start (the freeze reads true but says nothing about the flag), and is
    # on by the put-back: the flag must not be set from that unreadable "true".
    vam = SceneVaM(tmp_path)
    vam.auto_sim, vam.flag = False, False
    vam.physics_on_after_new = True
    run_family(vam)
    assert vam.flag is False


def test_a_masked_freeze_on_the_smoke_scene_is_not_testable(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add("new_masks_freeze")
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), FAMILY))
    stop = next(r for r in results if r["fn"] == "check_set_mode_freeze")
    assert stop["passed"] is False and stop["after"]["notTestable"] is True


# --- checkpoints ---------------------------------------------------------------------------------


def test_with_a_full_checkpoint_folder_no_checkpoint_is_taken(tmp_path: Path) -> None:
    folder = tmp_path / smoke.CHECKPOINT_DIR
    folder.mkdir(parents=True)
    for i in range(smoke.CHECKPOINTS_KEPT):
        (folder / f"user_{i:02d}.json").write_text("{}", encoding="utf-8")
    vam = SceneVaM(tmp_path)
    got = run_family(vam)
    assert got["check_checkpoint_restore"] is False
    assert "vam_core_checkpoint" not in vam.calls
    assert len(list(folder.glob("user_*.json"))) == smoke.CHECKPOINTS_KEPT
    assert got["check_put_back_user_scene"] is True


def test_a_checkpoint_path_outside_our_own_is_never_deleted(tmp_path: Path) -> None:
    theirs = tmp_path / USER_SCENE_NAME
    theirs.parent.mkdir(parents=True)
    theirs.write_text("THEIRS", encoding="utf-8")
    vam = SceneVaM(tmp_path)
    vam.faults.add("checkpoint_path_outside")
    run_family(vam)
    assert theirs.read_text(encoding="utf-8") == "THEIRS"


@pytest.mark.parametrize(
    ("path", "ours"),
    [
        ("Saves/vam_mcp/checkpoints/smoke_20261116_1.json", True),
        ("Saves/vam_mcp/checkpoints/auto-before-load_1.json", False),
        ("Saves/vam_mcp/checkpoints/smoke_/../../scene/x.json", False),
        ("Saves/vam_mcp/checkpoints/smoke_x/y.json", False),
        ("Saves/vam_mcp/checkpoints/smoke_x.vap", False),
        ("Saves/scene/smoke_x.json", False),
    ],
)
def test_only_our_own_checkpoint_counts_as_ours(path: str, ours: bool) -> None:
    assert smoke._our_checkpoint(path) is ours


# --- the broken copy -----------------------------------------------------------------------------


def test_the_broken_copy_takes_the_next_free_plugin_slot_and_leaves_the_input_alone() -> None:
    doc = {
        "atoms": [
            {
                "id": "CoreControl",
                "storables": [
                    "not a storable",
                    {"id": "PluginManager", "plugins": {"plugin#0": "Real.Plugin.1:/x.cs"}},
                    {"id": "plugin#0_Real", "setting": "1"},
                ],
            }
        ]
    }
    original = copy.deepcopy(doc)
    broken = smoke._broken_copy(doc)
    assert doc == original
    pm = broken["atoms"][0]["storables"][1]
    assert pm["plugins"] == {"plugin#0": "Real.Plugin.1:/x.cs", "plugin#1": smoke.STALLED_PLUGIN}
    assert broken["atoms"][0]["storables"][2] == {"id": "plugin#0_Real", "setting": "1"}


def test_the_broken_copy_adds_a_plugin_manager_when_there_is_none() -> None:
    broken = smoke._broken_copy({"atoms": [{"id": "CoreControl"}]})
    assert broken["atoms"][0]["storables"] == [
        {"id": "PluginManager", "plugins": {"plugin#0": smoke.STALLED_PLUGIN}}
    ]
    assert smoke._broken_copy({"atoms": [{"id": "Person"}]}) is None


# --- each fault fails its check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("new_not_ready", "check_save_scene"),
        ("save_writes_nothing", "check_save_scene"),
        ("save_stale_position", "check_overwrite_scene"),
        ("second_save_overwrites", "check_save_scene"),
        ("overwrite_noop", "check_overwrite_scene"),
        ("move_ignored", "check_overwrite_scene"),
        ("move_ignored", "check_checkpoint_restore"),
        ("checkpoint_no_file", "check_checkpoint_restore"),
        ("restore_noop", "check_checkpoint_restore"),
        ("restore_not_ready", "check_checkpoint_restore"),
        ("stop_noop", "check_set_mode_freeze"),
        ("play_noop", "check_set_mode_freeze"),
        ("mode_noop", "check_set_mode_play_edit"),
        ("load_noop", "check_load_diagnose_repair"),
        ("load_not_ready", "check_load_diagnose_repair"),
        ("load_broken_not_ready", "check_load_diagnose_repair"),
        ("add_errs_but_adds", "check_save_scene"),
        ("move_errs_but_moves", "check_overwrite_scene"),
        ("move_errs_but_moves", "check_checkpoint_restore"),
        ("stop_noop_while_loading", "check_set_mode_freeze"),
        ("diagnose_blind", "check_load_diagnose_repair"),
        ("diagnose_misses_plugin", "check_load_diagnose_repair"),
        ("diagnose_wrong_reason", "check_load_diagnose_repair"),
        ("diagnose_double_reports", "check_load_diagnose_repair"),
        ("repair_lies", "check_load_diagnose_repair"),
        ("save_errs_but_writes", "check_save_scene"),
        ("second_save_other_error", "check_save_scene"),
        ("overwrite_says_not_replaced", "check_overwrite_scene"),
        ("mode_no_return", "check_set_mode_play_edit"),
        ("mode_back_errs", "check_set_mode_play_edit"),
        ("mode_errs_but_switches", "check_set_mode_play_edit"),
        ("save_wrong_position", "check_save_scene"),
        ("load_cube_elsewhere", "check_load_diagnose_repair"),
        ("diagnose_always_sick", "check_load_diagnose_repair"),
        # The clip never shows in the library; a restore that leaves it there.
        ("import_not_listed", "check_audio_import"),
        ("restore_noop", "check_audio_import"),
        ("restore_not_ready", "check_audio_import"),
        ("checkpoint_no_file", "check_audio_import"),
    ],
)
def test_a_single_fault_FAILS_its_check(tmp_path: Path, fault: str, check: str) -> None:
    vam = SceneVaM(tmp_path)
    vam.faults.add(fault)
    got = run_family(vam)
    assert got[check] is False
    assert vam.atoms == USER_ATOMS  # the user's scene still comes back
    # ...and the put-back passes, unless the fault breaks a tool it uses itself: a scene_play that
    # does nothing cannot unfreeze the user's scene either.
    assert got["check_put_back_user_scene"] is (fault != "play_noop")


@pytest.mark.parametrize(
    "tool",
    [
        "vam_core_save_scene",  # vam_core_save mode scene: erring keys on the member
        "vam_core_overwrite_scene_commit",
        "vam_core_checkpoint",
        "vam_core_restore_commit",
        "vam_core_scene_stop",
        "vam_core_scene_play",
        "vam_core_game_mode",
        "vam_core_load_scene_commit",
        "vam_core_diagnose_scene",
        "vam_core_repair_scene",
    ],
)
def test_a_tool_reporting_an_error_FAILS_its_check(tmp_path: Path, tool: str) -> None:
    vam = SceneVaM(tmp_path)
    real = vam.call

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        return (True if dispatched(name, args)[0] == tool else err), data

    results = asyncio.run(smoke.run_these(erring, vam.ctx(), FAMILY))
    got = {r["fn"]: r["passed"] for r in results}
    owners = [
        n
        for n in got
        if n != "check_put_back_user_scene"
        and (
            n in MEMBER_CHECKS.get(tool, ())
            or tool in smoke.COVERS[n]
            or tool.removesuffix("_commit") in smoke.COVERS[n]
        )
    ]
    assert owners, tool
    assert not any(got[n] for n in owners), (tool, got)


#: A merged tool's member is covered as the merged tool; the check that CALLS it owns it.
MEMBER_CHECKS = {
    "vam_core_scene_stop": ("check_set_mode_freeze",),
    "vam_core_scene_play": ("check_set_mode_freeze",),
    "vam_core_game_mode": ("check_set_mode_play_edit",),
    "vam_core_save_scene": ("check_user_scene_saved", "check_save_scene"),
}


@pytest.mark.parametrize("check", [fn.__name__ for fn in smoke.SCENE_CHECKS])
def test_a_scene_check_changes_nothing_when_the_users_scene_was_not_saved(
    tmp_path: Path, check: str
) -> None:
    # Earlier smoke files exist and the Cube is live -- only the missing save stops the check.
    vam = SceneVaM(tmp_path)
    vam.atoms[smoke.SCENE_CUBE] = smoke.SCENE_CUBE_AT
    vam._write(SMOKE)
    vam.calls.clear()
    ctx = {**vam.ctx(), "scene_touched": True}
    result = asyncio.run(getattr(smoke, check)(vam.call, ctx))
    assert not REPLACING & set(vam.calls), check
    assert result["passed"] is False


# --- opting out, and a run that is aborted -------------------------------------------------------


def test_no_scene_runs_nothing_that_saves_or_replaces_the_scene() -> None:
    chosen = smoke.checks_for({"no_scene": True})
    assert not set(FAMILY) & set(chosen)
    assert smoke.checks_for({}) == smoke.CHECKS


def test_an_aborted_run_still_puts_the_users_scene_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The user's scene is replaced from the third check on, so a run that stops mid-way (Ctrl-C, a
    # cancelled task) must still load their copy back.
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    real = vam.call

    async def interrupted(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_checkpoint":
            raise KeyboardInterrupt
        return await real(name, args)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(smoke.run_checks(interrupted, vam.ctx()))
    assert vam.atoms == USER_ATOMS
    assert [x for x in vam.loads if "user-copies" in x] == [COPY]
    # No evidence file is written on an abort, so the outcome is said on stderr.
    err = capsys.readouterr().err
    assert f"PASS: the user's scene was put back from {tmp_path / COPY}" in err


def test_an_aborted_run_whose_put_back_failed_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    vam.faults.add("putback_fails")
    real = vam.call

    async def interrupted(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_checkpoint":
            raise KeyboardInterrupt
        return await real(name, args)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(smoke.run_checks(interrupted, vam.ctx()))
    err = capsys.readouterr().err
    assert f"FAIL: the user's scene was NOT put back; load {tmp_path / COPY}" in err


def test_an_aborted_run_whose_put_back_raised_says_so_and_keeps_the_first_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The session died, so the put-back itself raises. The user still learns their scene was not put
    # back and where the copy is, and the abort's own error is the one that propagates (not the
    # put-back's).
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    real = vam.call
    aborted: list[bool] = []

    async def dying(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if aborted:
            raise RuntimeError("the session is gone")
        if name == "vam_core_checkpoint":
            aborted.append(True)
            raise KeyboardInterrupt
        return await real(name, args)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(smoke.run_checks(dying, vam.ctx()))
    err = capsys.readouterr().err
    assert f"FAIL: the user's scene was NOT put back; load {tmp_path / COPY}" in err
    assert "the session is gone" in err


def test_a_cancelled_run_still_puts_the_users_scene_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Under asyncio.run a real Ctrl-C reaches the run as a CancelledError in its task, not as a
    # KeyboardInterrupt raised by a call. Cancel the task while a call is waiting.
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    real = vam.call

    async def main() -> None:
        waiting = asyncio.Event()

        async def slow(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
            if name == "vam_core_checkpoint" and not waiting.is_set():
                waiting.set()
                await asyncio.sleep(3600)
            return await real(name, args)

        task = asyncio.create_task(smoke.run_checks(slow, vam.ctx()))
        await waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert vam.atoms == USER_ATOMS
    assert [x for x in vam.loads if "user-copies" in x] == [COPY]
    err = capsys.readouterr().err
    assert f"PASS: the user's scene was put back from {tmp_path / COPY}" in err


def test_a_finished_run_puts_the_users_scene_back_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    asyncio.run(smoke.run_checks(vam.call, vam.ctx()))
    assert [x for x in vam.loads if "user-copies" in x] == [COPY]


def test_a_run_that_replaced_nothing_puts_nothing_back_when_aborted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    real = vam.call

    async def interrupted(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_save":  # the user's copy: the first save, before any change
            raise KeyboardInterrupt
        return await real(name, args)

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(smoke.run_checks(interrupted, vam.ctx()))
    assert vam.loads == []


def test_the_copy_is_named_as_soon_as_it_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Said on stderr BEFORE anything is replaced, so an aborted run has told the user where it is.
    monkeypatch.setattr(smoke, "CHECKS", [smoke.check_health, *FAMILY])
    vam = SceneVaM(tmp_path)
    real = vam.call
    seen: list[str] = []

    async def watching(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_add_atom" and not seen:
            seen.append(capsys.readouterr().err)
        return await real(name, args)

    asyncio.run(smoke.run_checks(watching, vam.ctx()))
    # Absolute: the copy's own path is relative to VaM's root, not to where the run was started.
    assert seen and str(tmp_path / COPY) in seen[0]


def test_the_cli_takes_no_scene() -> None:
    args = smoke.parse_args(["--no-scene"])
    assert args.no_scene is True
    assert smoke.parse_args([]).no_scene is False


def test_the_docstring_says_the_run_replaces_the_open_scene() -> None:
    doc = smoke.__doc__ or ""
    assert "--no-scene" in doc and "REPLACES the open scene" in doc


def test_only_this_runs_own_smoke_folder_is_removed(tmp_path: Path) -> None:
    outside = tmp_path / "Saves" / "run-evil"
    outside.mkdir(parents=True)
    smoke._remove_run_dir({"vam_root": str(tmp_path), "stamp": "x/../../run-evil"})
    assert outside.exists()
    other = tmp_path / smoke.SCENE_DIR / "user-copies"
    other.mkdir(parents=True)
    smoke._remove_run_dir({"vam_root": str(tmp_path), "stamp": "x/../user-copies"})
    assert other.exists()


def test_the_note_names_an_unsaved_scene_in_words() -> None:
    results = [
        {
            "check": "the user's scene put back",
            "before": {"openSceneBefore": ""},
            "after": {"copyKeptAt": COPY},
        }
    ]
    note = smoke.scene_note(results)
    assert "''" not in note and "an unsaved scene" in note and COPY in note


def test_the_audio_check_never_deletes_a_copy_it_did_not_make(tmp_path: Path) -> None:
    # A file already at the copy's name is the user's (or an earlier run's); the import reports
    # copied=false and the check must leave the file alone.
    vam = SceneVaM(tmp_path)
    there = tmp_path / smoke.AUDIO_IMPORT_DIR / f"vam_mcp_smoke_{STAMP}.wav"
    there.parent.mkdir(parents=True)
    there.write_bytes(b"not ours")
    got = run_family(vam)
    assert got["check_audio_import"] is False  # copied=false: the run proves nothing new
    assert there.read_bytes() == b"not ours"


def test_the_audio_check_removes_the_copy_it_made(tmp_path: Path) -> None:
    vam = SceneVaM(tmp_path)
    got = run_family(vam)
    assert got["check_audio_import"] is True
    assert not (tmp_path / smoke.AUDIO_IMPORT_DIR / f"vam_mcp_smoke_{STAMP}.wav").exists()


def test_no_checkpoint_means_no_import(tmp_path: Path) -> None:
    # Without a checkpoint the clip could not be taken out of the scene again, so nothing is
    # imported.
    vam = SceneVaM(tmp_path)
    vam.faults.add("checkpoint_errs")
    got = run_family(vam)
    assert got["check_audio_import"] is False
    assert "vam_core_audio_import" not in vam.calls
