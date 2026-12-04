# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The capture family of live smoke checks (pre-launch spec section 8).

The fake answers in the shapes the smoke HARNESS saw live on 2026-11-16
(tests/fixtures/smoke/live-shapes-capture-2026-11-16.json). The camera, markers and pixel_probe are
judged against each other through the RENDERED frame and camera get: a placed camera must go where
it was sent, show a magenta marker at the point it looks at (and not beside it), black once the
marker is cleared, and reset must put the user's view back exactly. zoom_shot is judged by the file
on disk, by aiming at the head list_body_parts reports, and by the user's camera NOT moving.
mesh_delta is judged by list_body_parts: the hand's surface moves about as far as the hand, and the
foot's region does not move while the hand comes back down.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.tools.merges import dispatched, member_names

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_capture", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_capture"] = smoke
_spec.loader.exec_module(smoke)

SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-capture-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
Vec = tuple[float, float, float]
#: The user's own view (position, forward), as camera get read it live.
USER_VIEW: tuple[Vec, Vec] = ((0.1499486, 1.6, 1.503927), (0.02544834, -0.2342945, -0.9718328))
OLD_VIEW: tuple[Vec, Vec] = ((5.0, 1.6, 5.0), (0.0, 0.0, -1.0))
HEAD: Vec = (-1.98723423, 1.59727073, 0.975431144)


def _v(d: dict[str, Any]) -> Vec:
    return (float(d["x"]), float(d["y"]), float(d["z"]))


def _d(v: Vec) -> dict[str, str]:
    return {"x": f"{v[0]:g}", "y": f"{v[1]:g}", "z": f"{v[2]:g}"}


def _unit(v: Vec) -> Vec:
    n = math.hypot(*v)
    return (v[0] / n, v[1] / n, v[2] / n)


async def _no_sleep(_s: float) -> None:
    return None


class CaptureVaM:
    """The user's camera, a marker layer, the rendered frame at probed points, a zoom camera that
    writes files, and a Person whose hand and foot surfaces mesh_delta measures."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.view = USER_VIEW
        self.saved: tuple[Vec, Vec] | None = None
        self.looking_at: Vec | None = None
        self.markers: list[Vec] = []
        self.hand: Vec = (-2.41464, 1.682285, 1.303743)
        self.hand_target: Vec = (-2.4, 1.7, 1.3)
        self.snapshot: dict[str, Any] | None = None
        self.hand_moves_since_before = 0.0
        self.faults: set[str] = set()
        self.calls: list[str] = []
        self.world_probes = 0

    def ctx(self) -> dict[str, Any]:
        return {
            "vam_root": str(self.root),
            "atom": "SmokeCube",
            "person": "SmokePerson",
            "sleep": _no_sleep,
        }

    # --- the rendered frame at a probed point --------------------------------------------------
    def _colour(self, point: dict[str, Any]) -> dict[str, Any]:
        row: dict[str, Any] = {"input": point, "onScreen": "true", "px": ["1280", "800"]}
        world = point.get("world")
        if world is not None and self.looking_at is None:
            row["onScreen"] = "false"  # the user's own view looks elsewhere
            return row
        if world is not None:
            self.world_probes += 1
            n = self.world_probes  # 1 empty, 2 marker, 3 control, 4 cleared
            off = {"first_probe_offscreen": 1, "control_offscreen": 3, "last_probe_offscreen": 4}
            if any(f in self.faults and n == k for f, k in off.items()):
                row["onScreen"] = "false"  # live: an off-screen point is never given a colour
                return row
            if "first_probe_magenta" in self.faults and n == 1:
                row.update(rgb=["1", "0", "1"], luminance="0.413")
                return row
        if world is not None and "probe_centre" in self.faults and self.looking_at is not None:
            world = _d(self.looking_at)  # reads the screen centre whatever point it was given
        lit = (
            world is not None
            and any(math.dist(_v(world), m) < 0.15 for m in self.markers)
            and "marker_invisible" not in self.faults
        )
        rgb = ["1", "0", "1"] if lit else ["0", "0", "0"]
        if "probe_blind" in self.faults:
            rgb = ["0", "0", "0"]
        if "probe_always_magenta" in self.faults:
            rgb = ["1", "0", "1"]
        if lit and "marker_white" in self.faults:
            rgb = ["1", "1", "1"]
        if lit and "marker_red" in self.faults:
            rgb = ["1", "0", "0"]
        row.update(rgb=rgb, luminance="0.413" if rgb[0] == "1" else "0")
        return row

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        # The checks call vam_core_capture with a mode (Task 10); answer as the member.
        if name in member_names():  # a member's own name is refused, as the hub refuses it
            self.calls.append(name)
            return True, f"[not_found; not retriable] {unpublished_refusal(name)}"
        name, args = dispatched(name, args)
        self.calls.append(name)
        if name == "vam_core_get_state":
            return False, {"activeUI": "SelectedOptions", "autoSimulation": True, "frozen": False}
        if name == "vam_core_camera":
            return self._camera(args)
        if name == "vam_core_pixel_probe":
            return False, {"points": [self._colour(p) for p in args["points"]], "frame": "62205"}
        if name == "vam_core_markers":
            if args["mode"] == "add":
                self.markers += [_v(p["world"]) for p in args["points"]]
                reply = copy.deepcopy(SHAPES["vam_core_markers#add"])
                return "marker_add_errs" in self.faults, reply
            # As the bridge: ids clear only those (marker k is "m<k+1>", in add order); no ids, all.
            ids = args.get("ids")
            keep = (
                [m for i, m in enumerate(self.markers) if f"m{i + 1}" not in ids]
                if isinstance(ids, list)
                else []
            )
            n = len(self.markers) - len(keep)
            if "clear_fails" not in self.faults:
                self.markers = keep
            return False, {"cleared": str(n)}
        if name == "vam_core_zoom_shot":
            return self._zoom(args)
        if name == "vam_core_mesh_delta":
            return self._mesh(args)
        if name == "vam_core_pose_apply":
            wanted = _v(args["controllers"][0]["position"])
            lowering = wanted[1] < self.hand_target[1]
            if "hand_barely_moves" in self.faults and not lowering:
                wanted = (wanted[0], self.hand_target[1] + 0.02, wanted[2])
            if "hand_stuck" not in self.faults:
                old = self.hand
                self.hand_target = wanted
                self.hand = (wanted[0] - 0.0146, wanted[1] - 0.0177, wanted[2] + 0.0037)
                self.hand_moves_since_before += math.dist(old, self.hand)
            return lowering and "lower_errs" in self.faults, {"applied": "1", "settled": "true"}
        if name == "vam_core_pose_snapshot":
            return False, {
                "atom": args["atom"],
                "controllers": [{"controller": "lHandControl", "position": _d(self.hand_target)}],
            }
        if name == "vam_core_list_body_parts":
            parts = {"lHand": self.hand, "head": HEAD}
            wanted_name = args.get("keyword", "")
            rows = [{"name": n, "position": _d(p)} for n, p in parts.items() if wanted_name in n]
            return False, {"parts": rows}
        return True, f"unexpected {name}"

    def _camera(self, args: dict[str, Any]) -> tuple[bool, Any]:
        mode = args["mode"]
        if mode == "get":
            reply = copy.deepcopy(SHAPES["vam_core_camera#get"])
            reply["position"], reply["forward"] = _d(self.view[0]), _d(self.view[1])
            return False, reply
        if mode == "place":
            if "place_errs" in self.faults:
                return True, "[bad_request; not retriable] camera refused"
            if self.saved is None:
                self.saved = OLD_VIEW if "stale_snapshot" in self.faults else self.view
            target = _v(args["position"])
            look = _v(args["lookAt"])
            if "place_no_move" not in self.faults:
                at = (target[0] + 0.15, target[1], target[2])  # the HUD offset, as live
                if "place_lands_far" in self.faults:
                    at = (target[0] + 1.0, target[1], target[2])
                aim = (
                    look
                    if "place_misaimed" not in self.faults
                    else (look[0] + 2.0, look[1], look[2])
                )
                self.view = (at, _unit((aim[0] - at[0], aim[1] - at[1], aim[2] - at[2])))
            self.looking_at = look
            if args.get("auto_reset", True):
                self.view, self.looking_at, self.saved = self.saved, None, None
            return False, copy.deepcopy(SHAPES["vam_core_camera#place"])
        if self.saved is not None and "reset_fails" not in self.faults:
            self.view, self.looking_at = self.saved, None
            if "reset_keeps_turn" in self.faults:
                self.view = (self.saved[0], (1.0, 0.0, 0.0))
            self.saved = None
        return False, copy.deepcopy(SHAPES["vam_core_camera#reset"])

    def _zoom(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if "zoom_refused" in self.faults:
            return True, SHAPES["vam_core_zoom_shot#black"]
        if "zoom_moves_camera" in self.faults:
            self.view = ((1.0, 1.0, 1.0), (0.0, 0.0, 1.0))
        if "zoom_turns_camera" in self.faults:
            self.view = (self.view[0], (1.0, 0.0, 0.0))
        if "zoom_no_file" not in self.faults:
            out = self.root / args["path"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(
                b"\xff\xd8" + b"\0" * (50 if "zoom_tiny_file" in self.faults else 49890)
            )
        reply = copy.deepcopy(SHAPES["vam_core_zoom_shot"])
        aimed = HEAD if "zoom_misaimed" not in self.faults else (HEAD[0] + 0.1, HEAD[1], HEAD[2])
        reply["target"] = {"x": aimed[0], "y": aimed[1], "z": aimed[2]}
        # The canonical-viewpoint fields (#256), shaped by the hub like target.
        reply["from"] = {"x": 0.0, "y": 1.6, "z": 1.5}
        reply["fromLive"] = {"x": 0.0, "y": 1.6, "z": 1.5}
        if "zoom_list_vectors" in self.faults:
            reply["fromLive"] = ["0.15", "1.6", "1.5"]
        if "zoom_aim_error" in self.faults:
            reply["aimErrorDeg"] = "5"
        return False, reply

    def _mesh(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args["phase"] == "before":
            if "mesh_before_errs" in self.faults:
                return True, "[indeterminate; not retriable] no snapshot"
            self.snapshot = {"hand": self.hand}
            self.hand_moves_since_before = 0.0
            return False, copy.deepcopy(SHAPES["vam_core_mesh_delta#before"])
        if self.snapshot is None:
            if "lone_after_ok" in self.faults:
                return False, {"note": "no 'before' snapshot, reporting zero", "maxMovement": "0"}
            if "lone_after_other_error" in self.faults:
                return True, "[not_connected; retriable] VaM is not connected"
            return True, SHAPES["vam_core_mesh_delta#after_without_before"]
        moved = math.dist(self.hand, self.snapshot["hand"])
        self.snapshot = None
        if args.get("nearBodyPart") == "lHand":
            reply = copy.deepcopy(SHAPES["vam_core_mesh_delta#after_near"])
            max_move = moved * 1.19
            if "mesh_blind" in self.faults:
                max_move, reply["count"] = 0.0, "0"
            if "surface_short" in self.faults:
                max_move = 0.01
            if "surface_long" in self.faults:
                max_move = moved * 100
            if "near_ignored" in self.faults or "hand_region_whole" in self.faults:
                reply["count"] = "26471"
            reply["maxMovement"] = f"{max_move:g}"
            return False, reply
        reply = copy.deepcopy(SHAPES["vam_core_mesh_delta#after_still"])
        if "foot_follows_hand" in self.faults and self.hand_moves_since_before > 0:
            reply["maxMovement"] = "0.05"
        if "near_ignored" in self.faults or "foot_region_whole" in self.faults:
            reply["count"] = "26471"
        if "still_region_empty" in self.faults:
            reply["count"] = "0"
        return False, reply


def run(fn: Any, vam: CaptureVaM) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(fn(vam.call, vam.ctx()))
    return result


# --- the honest run ---------------------------------------------------------------------------


def test_every_capture_check_PASSES_against_a_working_vam(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)
    got = {fn.__name__: run(fn, vam)["passed"] for fn in smoke.CAPTURE_CHECKS}
    assert all(got.values()), got
    assert vam.view == USER_VIEW and vam.markers == [] and vam.snapshot is None


def test_capture_runs_while_the_posing_person_exists() -> None:
    order = [fn.__name__ for fn in smoke.CHECKS]
    for fn in smoke.CAPTURE_CHECKS:
        assert order.index("check_add_person") < order.index(fn.__name__)
        assert order.index(fn.__name__) < order.index("check_remove_person")


def test_the_fixture_shows_the_marker_and_the_black_background() -> None:
    lit = SHAPES["vam_core_pixel_probe#marker"]["points"][1]["rgb"]
    dark = SHAPES["vam_core_pixel_probe#cleared"]["points"][0]["rgb"]
    assert smoke._magenta(lit) and not smoke._magenta(dark)


# --- each fault fails its check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("place_errs", "check_camera_markers_pixels"),
        ("place_no_move", "check_camera_markers_pixels"),
        ("place_misaimed", "check_camera_markers_pixels"),
        ("probe_blind", "check_camera_markers_pixels"),
        ("probe_always_magenta", "check_camera_markers_pixels"),
        ("probe_centre", "check_camera_markers_pixels"),
        ("marker_invisible", "check_camera_markers_pixels"),
        ("marker_add_errs", "check_camera_markers_pixels"),
        ("marker_white", "check_camera_markers_pixels"),
        ("marker_red", "check_camera_markers_pixels"),
        ("clear_fails", "check_camera_markers_pixels"),
        ("reset_fails", "check_camera_markers_pixels"),
        ("reset_keeps_turn", "check_camera_markers_pixels"),
        ("stale_snapshot", "check_camera_markers_pixels"),
        ("zoom_refused", "check_zoom_shot"),
        ("zoom_list_vectors", "check_zoom_shot"),
        ("zoom_moves_camera", "check_zoom_shot"),
        ("zoom_turns_camera", "check_zoom_shot"),
        ("zoom_no_file", "check_zoom_shot"),
        ("zoom_tiny_file", "check_zoom_shot"),
        ("zoom_misaimed", "check_zoom_shot"),
        ("zoom_aim_error", "check_zoom_shot"),
        ("mesh_blind", "check_mesh_delta"),
        ("lone_after_ok", "check_mesh_delta"),
        ("lone_after_other_error", "check_mesh_delta"),
        ("hand_stuck", "check_mesh_delta"),
        ("surface_short", "check_mesh_delta"),
        ("surface_long", "check_mesh_delta"),
        ("near_ignored", "check_mesh_delta"),
        ("foot_follows_hand", "check_mesh_delta"),
        ("still_region_empty", "check_mesh_delta"),
        ("mesh_before_errs", "check_mesh_delta"),
        ("first_probe_offscreen", "check_camera_markers_pixels"),
        ("first_probe_magenta", "check_camera_markers_pixels"),
        ("control_offscreen", "check_camera_markers_pixels"),
        ("last_probe_offscreen", "check_camera_markers_pixels"),
        ("place_lands_far", "check_camera_markers_pixels"),
        ("lower_errs", "check_mesh_delta"),
        ("hand_region_whole", "check_mesh_delta"),
        ("foot_region_whole", "check_mesh_delta"),
        ("hand_barely_moves", "check_mesh_delta"),
    ],
)
def test_a_single_fault_FAILS_its_check(tmp_path: Path, fault: str, check: str) -> None:
    vam = CaptureVaM(tmp_path)
    vam.faults.add(fault)
    assert run(getattr(smoke, check), vam)["passed"] is False


def test_a_camera_that_snaps_back_is_caught(tmp_path: Path) -> None:
    # The check must place with auto_reset false: with VaM's default the probe sees the OLD view.
    vam = CaptureVaM(tmp_path)

    async def defaults(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_camera" and args.get("mode") == "place":
            args = {k: v for k, v in args.items() if k != "auto_reset"}
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    assert asyncio.run(smoke.check_camera_markers_pixels(defaults, vam.ctx()))["passed"] is False


def test_a_failed_place_adds_no_marker(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)
    vam.faults.add("place_errs")
    run(smoke.check_camera_markers_pixels, vam)
    assert "vam_core_markers" not in vam.calls


def test_the_marker_and_the_view_are_put_back_even_when_a_probe_raises(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)
    state = {"probes": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_pixel_probe":
            state["probes"] += 1
            if state["probes"] == 2:
                raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_camera_markers_pixels(flaky, vam.ctx()))
    assert vam.markers == [] and vam.view == USER_VIEW


def test_a_marker_whose_add_reply_was_lost_is_still_cleared(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)

    async def lossy(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        result: tuple[bool, Any] = await vam.call(name, args)
        if name == "vam_core_markers" and args.get("mode") == "add":
            raise RuntimeError("reply lost after the marker was drawn")
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_camera_markers_pixels(lossy, vam.ctx()))
    assert vam.markers == []


def test_the_hand_goes_back_and_no_before_is_left_pending_when_mesh_delta_raises(
    tmp_path: Path,
) -> None:
    vam = CaptureVaM(tmp_path)
    home = vam.hand_target

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        raised = vam.hand_target != home
        if name == "vam_core_list_body_parts" and vam.snapshot is not None and raised:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_mesh_delta(flaky, vam.ctx()))
    assert vam.hand_target == home
    assert vam.snapshot is None  # consumed: a later run's after can never pair with it


def test_the_hand_goes_back_to_where_it_WAS_not_where_posing_put_it(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)
    vam.hand_target = (-2.3, 1.6, 1.2)
    vam.hand = (-2.3146, 1.5823, 1.2037)
    assert run(smoke.check_mesh_delta, vam)["passed"] is True
    assert vam.hand_target == (-2.3, 1.6, 1.2)


def test_a_failed_before_raises_no_hand(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)
    vam.faults.add("mesh_before_errs")
    run(smoke.check_mesh_delta, vam)
    poses = [c for c in vam.calls if c == "vam_core_pose_apply"]
    assert len(poses) == 1  # only the put-back, to where the hand already is


def test_a_stale_zoom_file_does_not_pass_for_a_new_one(tmp_path: Path) -> None:
    vam = CaptureVaM(tmp_path)
    vam.faults.add("zoom_no_file")
    stale = tmp_path / smoke.ZOOM_PATH
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"\xff\xd8" + b"\0" * 49890)
    assert run(smoke.check_zoom_shot, vam)["passed"] is False


@pytest.mark.parametrize("check", ["check_zoom_shot", "check_mesh_delta"])
def test_a_check_without_its_person_FAILS_and_acts_on_nothing(tmp_path: Path, check: str) -> None:
    vam = CaptureVaM(tmp_path)
    ctx = {**vam.ctx(), "person": ""}
    assert asyncio.run(getattr(smoke, check)(vam.call, ctx))["passed"] is False
    assert not {"vam_core_zoom_shot", "vam_core_mesh_delta", "vam_core_pose_apply"} & set(vam.calls)


def test_an_unreadable_camera_before_state_moves_nothing(tmp_path: Path) -> None:
    for check in ("check_camera_markers_pixels", "check_zoom_shot"):
        vam = CaptureVaM(tmp_path / check)

        async def blind(name: str, args: dict[str, Any], real: Any = vam.call) -> tuple[bool, Any]:
            if name == "vam_core_camera" and args.get("mode") == "get":
                return True, "[not_connected; retriable] VaM is not connected"
            result: tuple[bool, Any] = await real(name, args)
            return result

        assert asyncio.run(getattr(smoke, check)(blind, vam.ctx()))["passed"] is False
        assert not {"vam_core_markers", "vam_core_zoom_shot"} & set(vam.calls), check
        assert vam.saved is None, check  # never placed


@pytest.mark.parametrize(
    "tool",
    [
        "vam_core_camera",
        "vam_core_markers",
        "vam_core_pixel_probe",
        "vam_core_capture",  # mode zoom (Task 10 step 8)
        "vam_core_mesh_delta",
    ],
)
def test_a_tool_reporting_an_error_FAILS_its_check(tmp_path: Path, tool: str) -> None:
    owners = [fn for fn in smoke.CAPTURE_CHECKS if tool in smoke.COVERS[fn.__name__]]
    assert owners
    for fn in owners:
        vam = CaptureVaM(tmp_path / fn.__name__)

        async def erring(name: str, args: dict[str, Any], real: Any = vam.call) -> tuple[bool, Any]:
            err, data = await real(name, args)
            return (True if name == tool else err), data  # the published name the check calls

        assert asyncio.run(fn(erring, vam.ctx()))["passed"] is False, (tool, fn.__name__)


def test_the_check_clears_only_its_OWN_marker(tmp_path: Path) -> None:
    # Review of the Task 13 follow-up: the check cleared EVERY marker, a peer session's too,
    # though `clear` now takes ids. It clears the id its add was given.
    vam = CaptureVaM(tmp_path)
    clears: list[dict[str, Any]] = []

    async def spy(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_markers" and args.get("mode") == "clear":
            clears.append(dict(args))
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    assert asyncio.run(smoke.check_camera_markers_pixels(spy, vam.ctx()))["passed"] is True
    added = SHAPES["vam_core_markers#add"]["markers"][0]["id"]
    assert clears == [{"mode": "clear", "ids": [added]}]
