# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The posing family of live smoke checks.

The fake answers in shapes recorded from a live run
(tests/fixtures/smoke/live-shapes-posing-2026-11-16.json): a stock Person added beside the one in
VaM's New scene, its lHand driven by pose_apply, a Cube parented to that hand, and a sine motion on
the Cube. The checks judge by a reader other than the tool they exercise: anatomy positions from
list_body_parts, handle positions from get_transform, atom positions from list_atoms. Only joint
limits have no second reader, so that check judges what can be seen: plausible angles, and joints
whose two bodies are neighbours. Each check must FAIL when the tool reports success but the effect
did not happen.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import itertools
import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_posing", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_posing"] = smoke
_spec.loader.exec_module(smoke)

SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-posing-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
Vec = tuple[float, float, float]


def _v(d: dict[str, Any]) -> Vec:
    return (float(d["x"]), float(d["y"]), float(d["z"]))


def _d(v: Vec) -> dict[str, str]:
    return {"x": f"{v[0]:g}", "y": f"{v[1]:g}", "z": f"{v[2]:g}"}


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


async def _no_sleep(_s: float) -> None:
    return None


class PoseVaM:
    """A Person whose lHand body follows its controller's target (2 cm short, as live), a Cube that
    follows the hand while parent-linked, and one motion driver; all in the live reply shapes."""

    def __init__(self) -> None:
        self.atoms: dict[str, Vec] = {"SmokeCube": (3.0, 1.2, 1.0)}
        self.person_root: Vec | None = None
        self.hand_target: Vec = (-2.641384, 1.456092, 1.078563)
        self.hand_body: Vec = (-2.66, 1.44, 1.08)
        self.link_to = ""
        self.link_offset: Vec = (0.0, 0.0, 0.0)
        self.motion: dict[str, Any] | None = None
        #: Single faults, each breaking exactly one thing a check judges (named in the tests).
        self.faults: set[str] = set()
        self.posed = False
        self.person_uid = ""
        self.calls: list[str] = []

    # --- helpers ------------------------------------------------------------------------------
    def _settle_hand(self) -> None:
        if "body_stuck" not in self.faults:
            short = (0.2, 0.0, 0.0) if "falls_short" in self.faults else (0.0, 0.0, 0.0)
            self.hand_body = _add(self.hand_target, _add((-0.014645, -0.01771, 0.003747), short))
        if self.link_to:
            offset = self.link_offset
            if "carried_wrong_way" in self.faults:
                # The hand's rotation swings the Cube the other way (a long lever arm, live).
                offset = _add(offset, (0.0, -0.6, 0.6))
            self.atoms["SmokeCube"] = _add(self.hand_body, offset)

    def _parts(self) -> list[dict[str, Any]]:
        assert self.person_root is not None
        root = self.person_root
        rows = [
            ("control", root),
            ("lHandControl", self.hand_target),
            ("lHand", self.hand_body),
            ("lForeArm", _add(self.hand_body, (0.12, -0.15, -0.1))),
            (
                "lElbowControl",
                # A tie that lists FIRST but recomputes a hair farther, as the fixture's own reply
                # does (live ~1e-6; here 3e-5, which survives the fake's 6-digit rounding).
                _add(
                    self.hand_body,
                    (0.12 + (3e-5 if "rounded_tie" in self.faults else 0.0), -0.15, -0.1),
                ),
            ),
            ("lShldr", _add(self.hand_body, (0.3, -0.1, -0.2))),
            ("pelvis", _add(root, (0.0, 1.0, 0.0))),
            ("hip", _add(root, (0.0, 1.06, 0.0))),
        ]
        if "joint_pairs_far" in self.faults:
            rows[3] = ("lForeArm", _add(self.hand_body, (1.5, 0.0, 0.0)))
        if "already_there" in self.faults and not self.posed:
            rows[2] = ("lHand", (-2.38, 1.7, 1.3))  # already beside the target before the pose
        if "no_forearm" in self.faults:
            rows = [r for r in rows if r[0] != "lForeArm"]
        return [{"name": n, "position": _d(p), "rotation": _d((0, 0, 0))} for n, p in rows]

    # --- the tools -----------------------------------------------------------------------------
    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append(name)
        if name == "vam_core_get_state":
            state = SHAPES[
                "vam_core_get_state#new_scene"
                if "no_physics" not in self.faults
                else "vam_core_get_state#no_scene"
            ]
            state = dict(state)
            if "frozen_only" in self.faults:
                state.update(frozen=True, autoSimulation=True)
            if "autosim_off_only" in self.faults:
                state.update(frozen=False, autoSimulation=False)
            return False, state
        if name == "vam_core_add_atom":
            if "no_physics" in self.faults:
                return False, {"created": args["id"], "type": args["type"]}
            created = args["id"]
            adjusted = created in self.atoms or "adjusted_id" in self.faults
            if adjusted:
                created = f"{created}#2"
            self.person_root = _v(args["position"])
            if "placed_elsewhere" in self.faults:
                self.person_root = _add(self.person_root, (1.0, 0.0, 0.0))
            if "unlisted" not in self.faults:
                self.atoms[created] = self.person_root
            self.person_uid = created
            return False, {
                "created": created,
                "requestedId": args["id"],
                "idWasAdjusted": "true" if adjusted else "false",
                "type": args["type"],
                "positioned": "true",
            }
        if name == "vam_core_list_atoms":
            if "atoms_unreadable" in self.faults:
                return True, "[not_connected; retriable] VaM is not connected"
            kw = args.get("keyword", "")
            items = [
                {
                    "id": a,
                    "type": "Cube" if a == "SmokeCube" else "Person",
                    "position": dict(zip("xyz", p, strict=True)),
                }
                for a, p in self.atoms.items()
                if kw in a
            ]
            return False, {"items": items, "total": len(items)}
        if name in ("vam_core_remove_atom", "vam_core_remove_atom_commit"):
            if name == "vam_core_remove_atom":
                return False, {
                    "commit_token": "tok",
                    "op": name,
                    "arguments": {"atom": args["atom"]},
                }
            self.atoms.pop(args["atom"], None)
            if args["atom"] == "SmokePerson":
                self.person_root = None
            return False, {"removed": args["atom"]}
        if self.person_root is None and str(args.get("atom", "")).startswith("SmokePerson"):
            return True, "[not_found; not retriable] no atom 'SmokePerson'"
        if name == "vam_core_pose_apply":
            if "raise_during_link" in self.faults and self.link_to:
                raise RuntimeError("transport dropped")
            self.posed = True
            row = args["controllers"][0]
            wanted = _v(row["position"])
            lowering = wanted[1] < self.hand_target[1]
            if not ("lower_fails" in self.faults and lowering):
                skew = (0.01, 0.0, 0.0) if "target_skew" in self.faults else (0.0, 0.0, 0.0)
                self.hand_target = _add(wanted, skew)
            self._settle_hand()
            reply = copy.deepcopy(SHAPES["vam_core_pose_apply"])
            if "not_applied" in self.faults:
                reply["applied"] = "0"
            reply["controllers"][0]["position"] = _d(self.hand_target)
            reply["controllers"][0]["requested"] = _d(self.hand_target)
            reply["controllers"][0]["body"]["position"] = _d(self.hand_body)
            return False, reply
        if name == "vam_core_pose_snapshot":
            reply = copy.deepcopy(SHAPES["vam_core_pose_snapshot"])  # physics running, live
            reply["atom"] = args["atom"]
            for c in reply["controllers"]:
                if c["controller"] == "lHandControl":
                    target = (
                        _add(self.hand_target, (0.3, 0, 0))
                        if "snapshot_lies" in self.faults
                        else self.hand_target
                    )
                    c["position"] = _d(target)
                    body = self.hand_body
                    if "snapshot_body_lies" in self.faults:
                        body = _add(body, (0.05, 0.0, 0.0))
                    c["body"]["position"] = _d(body)
            return False, reply
        if name == "vam_core_get_transform":
            atom = args["atom"]
            if atom == "SmokeCube":
                if "transform_unreadable" in self.faults:
                    return True, "[not_connected; retriable] VaM is not connected"
                linked = bool(self.link_to)
                return False, {
                    "atom": atom,
                    "controller": "control",
                    "position": dict(zip("xyz", self.atoms["SmokeCube"], strict=True)),
                    "positionState": "ParentLink" if linked else "On",
                    "linkTo": self.link_to,
                }
            handle = self.hand_target
            if "handle_lies" in self.faults:
                handle = _add(handle, (0.1, 0.0, 0.0))
            return False, {
                "atom": atom,
                "controller": args.get("controller", "control"),
                "position": dict(zip("xyz", handle, strict=True)),
                "positionState": "On",
            }
        if name == "vam_core_list_body_parts":
            parts = self._parts()
            if args.get("keyword"):
                parts = [p for p in parts if args["keyword"].lower() in p["name"].lower()]
            listing: dict[str, Any] = {
                "atom": args["atom"],
                "total": str(len(parts)),
                "scanned": "68",
                "parts": parts,
            }
            if "near" in args:
                pt = _v(args["near"])
                for p in parts:
                    scale = 2.0 if "distance_lies" in self.faults else 1.0
                    p["distance"] = f"{scale * math.dist(_v(p['position']), pt):g}"
                if "rounded_tie" in self.faults:
                    # Live, both tied parts REPORT one distance (0.234009415) though their rounded
                    # positions recompute ~1e-6 apart.
                    tie = {p["name"]: p for p in parts}
                    tie["lElbowControl"]["distance"] = tie["lForeArm"]["distance"]
                if "page_unsorted" in self.faults:
                    parts = parts[: args.get("limit", 40)]
                order = {"lElbowControl": 0, "lForeArm": 1} if "rounded_tie" in self.faults else {}
                parts.sort(key=lambda p: (float(p["distance"]), order.get(p["name"], 0)))
                nearest = parts[: args.get("limit", 40)]
                if "near_lies" in self.faults:
                    nearest.reverse()  # the right parts, in the wrong order
                listing["parts"] = nearest
            return False, listing
        if name == "vam_core_joint_limits":
            reply = copy.deepcopy(SHAPES["vam_core_joint_limits"])
            if "no_joints" in self.faults:
                reply["joints"] = []
            for j in reply["joints"]:
                lim = j["limitsDeg"]
                if "bad_limits" in self.faults and j["body"] == "pelvis":
                    lim["lowX"], lim["highX"] = "90", "10"
                if "neg_y" in self.faults and j["body"] == "lHand":
                    lim["y"] = "-5"
                if "neg_z" in self.faults and j["body"] == "lHand":
                    lim["z"] = "-5"
                if "radian_limits" in self.faults:
                    for k in lim:
                        lim[k] = f"{float(lim[k]) / 57.3:.3f}"
                if "out_of_range" in self.faults and j["body"] == "pelvis":
                    lim["highX"] = "400"
                if "hand_range_empty" in self.faults and j["body"] == "lHand":
                    lim["lowX"], lim["highX"] = "0", "0"
            # The live count is the full 85; the fixture keeps a few rows, so count what is sent.
            reply["count"] = str(len(reply["joints"]) + (1 if "count_off" in self.faults else 0))
            return False, reply
        if name == "vam_core_link_controller":
            if args["mode"] == "unlink":
                if "unlink_fails" not in self.faults:
                    self.link_to = ""
                return False, copy.deepcopy(SHAPES["vam_core_link_controller#unlink"])
            if "link_fails" not in self.faults:
                self.link_to = args["to"]
                self.link_offset = _sub(self.atoms["SmokeCube"], self.hand_body)
            reply = copy.deepcopy(SHAPES["vam_core_link_controller#parent"])
            reply["linkTo"] = args["to"]
            return False, reply
        if name == "vam_core_set_transform":
            if "place_fails" in self.faults:
                return True, "[bad_request; not retriable] cannot move it"
            offset = (0.5, 0.0, 0.0) if "place_off" in self.faults else (0.0, 0.0, 0.0)
            self.atoms[args["atom"]] = _add(_v(args["position"]), offset)
            return False, {"atom": args["atom"], "controller": args["controller"]}
        if name == "vam_core_motion":
            return self._motion(args)
        return True, f"unexpected {name}"

    def _motion(self, args: dict[str, Any]) -> tuple[bool, Any]:
        action = args["mode"]
        if action == "start":
            start = self.atoms["SmokeCube"]
            self.motion = {"start": start, "ticks": 0, "running": True, "restored": False}
            reply = copy.deepcopy(SHAPES["vam_core_motion#start"])
            reply["startPosition"] = dict(zip("xyz", start, strict=True))
            if "not_started" in self.faults:
                reply["started"] = False
            return "start_errs" in self.faults, reply
        assert self.motion is not None
        if action == "stop":
            self.motion["running"] = False
            reply = copy.deepcopy(SHAPES["vam_core_motion#stop"])
            return "stop_errs" in self.faults, reply
        # status: each poll advances the driver one step
        if self.motion["running"]:
            self.motion["ticks"] += 1
            if "motion_still" not in self.faults:
                x = self.motion["start"][0] + 0.15 * math.sin(self.motion["ticks"] / 3)
                y = self.motion["start"][1] + (0.05 if "off_axis" in self.faults else 0.0)
                z = self.motion["start"][2] + (0.05 if "off_axis_z" in self.faults else 0.0)
                self.atoms["SmokeCube"] = (x, y, z)
            reply = copy.deepcopy(SHAPES["vam_core_motion#status"])
            reply["ticks"] = self.motion["ticks"]
            return False, reply
        if "no_restore" not in self.faults and "restore_lies" not in self.faults:
            self.atoms["SmokeCube"] = self.motion["start"]
        if "no_restore" not in self.faults and "restored_flag_false" not in self.faults:
            self.motion["restored"] = True
        reply = copy.deepcopy(SHAPES["vam_core_motion#restored"])
        reply["restored"] = self.motion["restored"]
        if "restored_string" in self.faults:
            self.atoms["SmokeCube"] = self.motion["start"]
            reply["restored"] = "false"  # a string: truthy, and not the JSON true VaM sends
        return False, reply


def _ctx(vam: PoseVaM) -> dict[str, Any]:
    return {"vam_root": ".", "atom": "SmokeCube", "sleep": _no_sleep}


async def _family(vam: PoseVaM, ctx: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for fn in smoke.POSING_CHECKS:
        out[fn.__name__] = await fn(vam.call, ctx)
    return out


def run_family(vam: PoseVaM) -> dict[str, dict[str, Any]]:
    return asyncio.run(_family(vam, _ctx(vam)))


def passed(results: dict[str, dict[str, Any]]) -> dict[str, bool]:
    return {k: v["passed"] for k, v in results.items()}


# --- the honest run ------------------------------------------------------------------------------


def test_every_posing_check_PASSES_against_a_working_vam() -> None:
    vam = PoseVaM()
    got = passed(run_family(vam))
    assert all(got.values()), got
    assert "SmokePerson" not in vam.atoms  # removed at the end


def test_the_posing_family_runs_in_this_order() -> None:
    names = [fn.__name__ for fn in smoke.POSING_CHECKS]
    assert names[0] == "check_add_person" and names[-1] == "check_remove_person"
    assert all(fn in smoke.CHECKS for fn in smoke.POSING_CHECKS)


# --- physics must be running ---------------------------------------------------------------------


def test_no_running_physics_FAILS_and_adds_nothing() -> None:
    vam = PoseVaM()
    vam.faults.add("no_physics")
    got = run_family(vam)
    assert not any(r["passed"] for r in got.values())
    assert "vam_core_add_atom" not in vam.calls and "vam_core_pose_apply" not in vam.calls


def test_the_fixture_shows_why_physics_matters() -> None:
    frozen = SHAPES["vam_core_pose_snapshot#frozen"]["controllers"]
    hand = next(c for c in frozen if c["controller"] == "lHandControl")
    assert float(hand["targetToBodyM"]) > 2.0  # the body never followed the root


# --- each check fails when the effect is missing -------------------------------------------------


def test_a_hand_body_that_did_not_follow_its_target_FAILS_pose_apply() -> None:
    vam = PoseVaM()
    vam.faults.add("body_stuck")
    got = passed(run_family(vam))
    assert got["check_pose_apply"] is False


def test_a_snapshot_whose_target_disagrees_with_get_transform_FAILS() -> None:
    vam = PoseVaM()
    vam.faults.add("snapshot_lies")
    assert passed(run_family(vam))["check_pose_apply"] is False


def test_a_near_ranking_out_of_order_FAILS() -> None:
    vam = PoseVaM()
    vam.faults.add("near_lies")
    assert passed(run_family(vam))["check_list_body_parts"] is False


def test_joint_pairs_that_are_not_neighbours_FAIL() -> None:
    vam = PoseVaM()
    vam.faults.add("joint_pairs_far")
    assert passed(run_family(vam))["check_joint_limits"] is False


def test_a_link_that_did_not_take_FAILS() -> None:
    vam = PoseVaM()
    vam.faults.add("link_fails")
    assert passed(run_family(vam))["check_link_controller"] is False


def test_an_unlink_that_did_not_take_FAILS() -> None:
    vam = PoseVaM()
    vam.faults.add("unlink_fails")
    assert passed(run_family(vam))["check_link_controller"] is False


def test_a_motion_that_never_moved_FAILS() -> None:
    vam = PoseVaM()
    vam.faults.add("motion_still")
    assert passed(run_family(vam))["check_motion"] is False


def test_a_motion_that_did_not_restore_FAILS() -> None:
    vam = PoseVaM()
    vam.faults.add("no_restore")
    assert passed(run_family(vam))["check_motion"] is False


def test_a_remove_that_did_not_take_FAILS() -> None:
    vam = PoseVaM()
    real = vam.call

    async def sticky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_remove_atom_commit":
            return False, {"removed": args["atom"]}
        return await real(name, args)

    async def go() -> dict[str, dict[str, Any]]:
        ctx = _ctx(vam)
        out = {}
        for fn in smoke.POSING_CHECKS:
            out[fn.__name__] = await fn(sticky, ctx)
        return out

    assert passed(asyncio.run(go()))["check_remove_person"] is False


@pytest.mark.parametrize(
    "tool",
    [
        "vam_core_add_atom",
        "vam_core_pose_apply",
        "vam_core_pose_snapshot",
        "vam_core_list_body_parts",
        "vam_core_joint_limits",
        "vam_core_link_controller",
        "vam_core_motion",
        "vam_core_remove_atom",
        "vam_core_remove_atom_commit",
    ],
)
def test_a_tool_reporting_an_error_FAILS_its_check(tool: str) -> None:
    vam = PoseVaM()
    real = vam.call

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        return (True if name == tool else err), data

    async def go() -> dict[str, bool]:
        ctx = _ctx(vam)
        out = {}
        for fn in smoke.POSING_CHECKS:
            out[fn.__name__] = (await fn(erring, ctx))["passed"]
        return out

    got = asyncio.run(go())
    owners = [
        n for n, fn in ((f.__name__, f) for f in smoke.POSING_CHECKS) if tool in smoke.COVERS[n]
    ]
    assert owners, tool
    assert not any(got[n] for n in owners), got


def test_a_check_without_its_person_FAILS_and_acts_on_nothing() -> None:
    vam = PoseVaM()
    needs_person = [f for f in smoke.POSING_CHECKS[1:-1] if f is not smoke.check_motion]
    for fn in needs_person:
        vam.calls.clear()
        result = asyncio.run(fn(vam.call, _ctx(vam)))
        assert result["passed"] is False, fn.__name__
        assert not {"vam_core_pose_apply", "vam_core_link_controller", "vam_core_motion"} & set(
            vam.calls
        ), fn.__name__


def test_motion_is_stopped_even_when_a_read_raises() -> None:
    vam = PoseVaM()
    asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))
    real = vam.call
    state = {"n": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_get_transform" and vam.motion is not None:
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("transport dropped")
        return await real(name, args)

    ctx = {**_ctx(vam), "person": "SmokePerson"}
    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_motion(flaky, ctx))
    assert vam.motion is not None and vam.motion["running"] is False


# --- single faults: each one breaks exactly one thing a check judges ----------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("frozen_only", "check_add_person"),
        ("autosim_off_only", "check_add_person"),
        ("placed_elsewhere", "check_add_person"),
        ("not_applied", "check_pose_apply"),
        ("target_skew", "check_pose_apply"),
        ("snapshot_body_lies", "check_pose_apply"),
        ("handle_lies", "check_pose_apply"),
        ("handle_lies", "check_list_body_parts"),
        ("distance_lies", "check_list_body_parts"),
        ("bad_limits", "check_joint_limits"),
        ("no_joints", "check_joint_limits"),
        ("no_forearm", "check_joint_limits"),
        ("lower_fails", "check_link_controller"),
        ("carried_wrong_way", "check_link_controller"),
        ("not_started", "check_motion"),
        ("start_errs", "check_motion"),
        ("stop_errs", "check_motion"),
        ("off_axis", "check_motion"),
        ("restored_flag_false", "check_motion"),
        ("restore_lies", "check_motion"),
    ],
)
def test_a_single_fault_FAILS_its_check(fault: str, check: str) -> None:
    vam = PoseVaM()
    vam.faults.add(fault)
    assert passed(run_family(vam))[check] is False


def test_a_person_already_there_FAILS_add_person_and_adds_nothing() -> None:
    # A Person left by an earlier run: VaM would add 'SmokePerson#2' on top of it.
    vam = PoseVaM()
    vam.atoms["SmokePerson"] = (-2.0, 0.0, 1.0)
    assert asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))["passed"] is False
    assert "vam_core_add_atom" not in vam.calls


def test_a_person_that_was_never_listed_is_not_posed() -> None:
    vam = PoseVaM()
    vam.faults.add("unlisted")
    run_family(vam)
    assert "vam_core_pose_apply" not in vam.calls


def test_removing_a_person_that_is_not_there_FAILS() -> None:
    vam = PoseVaM()
    vam.person_root = (-2.0, 0.0, 1.0)  # the fake would answer for it, but list_atoms has none
    ctx = {**_ctx(vam), "person": "SmokePerson"}
    assert asyncio.run(smoke.check_remove_person(vam.call, ctx))["passed"] is False


def test_the_cube_is_linked_from_beside_the_hand() -> None:
    # A long lever arm turns the hand's small rotation into a large swing (live, a Cube 5.6 m away
    # swung 0.6 m sideways).
    vam = PoseVaM()
    asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))
    ctx = {**_ctx(vam), "person": "SmokePerson"}
    asyncio.run(smoke.check_link_controller(vam.call, ctx))
    i = vam.calls.index("vam_core_set_transform")
    assert i < vam.calls.index("vam_core_link_controller")


# --- ties, subtler faults, unreadable states and put-backs ---------------------------------------


def _with_person(vam: PoseVaM) -> dict[str, Any]:
    """Run check_add_person honestly, then hand back a ctx naming the Person."""
    ctx = _ctx(vam)
    assert asyncio.run(smoke.check_add_person(vam.call, ctx))["passed"] is True
    return ctx


def test_the_fixtures_own_near_reply_is_not_misordered() -> None:
    # Live: lElbowControl and lForeArm tie at 0.234009415; rounded positions recompute them in the
    # wrong order by ~1e-6. A tie is not a misorder.
    reply = SHAPES["vam_core_list_body_parts#near"]
    point = _v(reply["near"])
    recomputed = [math.dist(_v(p["position"]), point) for p in reply["parts"]]
    assert recomputed[2] > recomputed[3]  # the rounding really does flip them
    assert all(a <= b + smoke.DISTANCE_TIE_M for a, b in itertools.pairwise(recomputed))


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("already_there", "check_pose_apply"),
        ("page_unsorted", "check_list_body_parts"),
        ("neg_y", "check_joint_limits"),
        ("neg_z", "check_joint_limits"),
        ("radian_limits", "check_joint_limits"),
        ("out_of_range", "check_joint_limits"),
        ("hand_range_empty", "check_joint_limits"),
        ("count_off", "check_joint_limits"),
        ("place_fails", "check_link_controller"),
        ("place_off", "check_link_controller"),
        ("off_axis_z", "check_motion"),
        ("restored_string", "check_motion"),
    ],
)
def test_a_subtler_fault_FAILS_its_check(fault: str, check: str) -> None:
    vam = PoseVaM()
    vam.faults.add(fault)
    assert passed(run_family(vam))[check] is False


def test_a_cube_that_could_not_be_placed_is_never_linked() -> None:
    for fault in ("place_fails", "place_off"):
        vam = PoseVaM()
        ctx = _with_person(vam)
        vam.faults.add(fault)
        vam.calls.clear()
        assert asyncio.run(smoke.check_link_controller(vam.call, ctx))["passed"] is False
        assert "vam_core_link_controller" not in vam.calls, fault


def test_a_crowded_spot_FAILS_add_person_and_adds_nothing() -> None:
    vam = PoseVaM()
    vam.atoms["Wall"] = (-2.3, 0.0, 1.2)
    result = asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))
    assert result["passed"] is False
    assert "vam_core_add_atom" not in vam.calls
    # The refusal points at the usual cause (a --no-scene run on a scene other than the New scene)
    # and names what is in the way.
    assert "--no-scene" in result["observer"] and result["before"] == {"near": ["Wall"]}


def test_an_unreadable_scene_FAILS_add_person_and_adds_nothing() -> None:
    vam = PoseVaM()
    vam.faults.add("atoms_unreadable")
    assert asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))["passed"] is False
    assert "vam_core_add_atom" not in vam.calls


def test_a_person_whose_post_add_read_failed_is_still_removed() -> None:
    # add_atom worked but the listing after it did not answer: the Person must not be left behind.
    vam = PoseVaM()
    ctx = _ctx(vam)
    real = vam.call
    state = {"added": False}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_add_atom":
            state["added"] = True
        elif name == "vam_core_list_atoms" and state["added"] and "removed" not in state:
            state["removed"] = False
            return True, "[not_connected; retriable] VaM is not connected"
        return await real(name, args)

    assert asyncio.run(smoke.check_add_person(flaky, ctx))["passed"] is False
    assert ctx.get("person_created") == "SmokePerson" and not ctx.get("person")
    assert asyncio.run(smoke.check_remove_person(vam.call, ctx))["passed"] is True
    assert "SmokePerson" not in vam.atoms


def test_remove_person_with_an_unreadable_after_state_FAILS() -> None:
    # The commit "worked" but removed nothing, and the next listing errs.
    vam = PoseVaM()
    ctx = _with_person(vam)
    real = vam.call
    state = {"committed": False}

    async def lying(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_remove_atom_commit":
            state["committed"] = True
            return False, {"removed": args["atom"]}
        if name == "vam_core_list_atoms" and state["committed"]:
            return True, "[not_connected; retriable] VaM is not connected"
        return await real(name, args)

    assert asyncio.run(smoke.check_remove_person(lying, ctx))["passed"] is False


def test_an_unreadable_hand_after_lowering_FAILS_the_link() -> None:
    # inf from an unread hand must never count as "the hand moved".
    vam = PoseVaM()
    ctx = _with_person(vam)
    real = vam.call
    state = {"unlinked": False}

    async def blind(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_link_controller" and args.get("mode") == "unlink":
            state["unlinked"] = True
        if name == "vam_core_list_body_parts" and state["unlinked"]:
            return True, "[not_connected; retriable] VaM is not connected"
        if name == "vam_core_pose_apply" and state["unlinked"]:
            return False, {"applied": "1"}  # the lowering silently does nothing
        return await real(name, args)

    assert asyncio.run(smoke.check_link_controller(blind, ctx))["passed"] is False


def test_link_before_state_unreadable_links_nothing() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    vam.faults.add("atoms_unreadable")
    vam.calls.clear()
    assert asyncio.run(smoke.check_link_controller(vam.call, ctx))["passed"] is False
    assert "vam_core_link_controller" not in vam.calls


def test_a_failure_inside_the_link_still_unlinks_and_lowers_the_hand() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    vam.faults.add("raise_during_link")
    real = vam.call
    seen: list[tuple[str, str]] = []

    async def watch(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        seen.append((name, str(args.get("mode", ""))))
        if name == "vam_core_link_controller" and args.get("mode") == "unlink":
            vam.faults.discard("raise_during_link")
        return await real(name, args)

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_link_controller(watch, ctx))
    assert ("vam_core_link_controller", "unlink") in seen
    unlink = seen.index(("vam_core_link_controller", "unlink"))
    assert ("vam_core_pose_apply", "") in seen[unlink:]  # the lowering ran after the unlink
    assert seen[-1] == ("vam_core_set_transform", "")  # and the Cube went back home last
    assert vam.link_to == ""


def test_motion_before_state_unreadable_drives_nothing() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    vam.faults.add("transform_unreadable")
    vam.calls.clear()
    assert asyncio.run(smoke.check_motion(vam.call, ctx))["passed"] is False
    assert "vam_core_motion" not in vam.calls


def test_motion_without_running_physics_drives_nothing() -> None:
    vam = PoseVaM()
    vam.faults.add("no_physics")
    assert asyncio.run(smoke.check_motion(vam.call, _ctx(vam)))["passed"] is False
    assert "vam_core_motion" not in vam.calls


def test_a_motion_that_did_not_start_is_not_polled() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    vam.faults.add("not_started")
    vam.calls.clear()
    assert asyncio.run(smoke.check_motion(vam.call, ctx))["passed"] is False
    statuses = [c for c in vam.calls if c == "vam_core_motion"]
    assert len(statuses) == 2  # start + the stop in the finally; no polling


def test_a_leftover_person_is_modelled_with_vams_id_suffix() -> None:
    vam = PoseVaM()
    vam.atoms["SmokePerson"] = (-2.0, 0.0, 1.0)
    _, reply = asyncio.run(
        vam.call(
            "vam_core_add_atom",
            {"type": "Person", "id": "SmokePerson", "position": {"x": 0, "y": 0, "z": 0}},
        )
    )
    assert reply["created"] == "SmokePerson#2" and reply["idWasAdjusted"] == "true"


def test_list_body_parts_ranks_around_the_handle_where_it_is() -> None:
    # If the pose never happened, the ranking still centres on the real handle.
    vam = PoseVaM()
    ctx = _with_person(vam)
    vam.calls.clear()
    asyncio.run(smoke.check_list_body_parts(vam.call, ctx))
    assert vam.calls[0] == "vam_core_get_transform"


# --- guards, each isolated -----------------------------------------------------------------------


def test_a_leftover_person_anywhere_FAILS_add_person_and_adds_nothing() -> None:
    # Not only on the spot: a leftover far away would still make VaM suffix the new id.
    vam = PoseVaM()
    vam.atoms["SmokePerson"] = (6.0, 0.0, 6.0)
    assert asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))["passed"] is False
    assert "vam_core_add_atom" not in vam.calls


def test_an_adjusted_id_FAILS_add_person() -> None:
    vam = PoseVaM()
    vam.faults.add("adjusted_id")
    assert asyncio.run(smoke.check_add_person(vam.call, _ctx(vam)))["passed"] is False


def test_a_body_that_approached_but_fell_short_FAILS_pose_apply() -> None:
    vam = PoseVaM()
    vam.faults.add("falls_short")
    assert passed(run_family(vam))["check_pose_apply"] is False


def test_pose_apply_with_an_unreadable_before_state_poses_nothing() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    real = vam.call

    async def blind(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_list_body_parts":
            return True, "[not_connected; retriable] VaM is not connected"
        return await real(name, args)

    vam.calls.clear()
    assert asyncio.run(smoke.check_pose_apply(blind, ctx))["passed"] is False
    assert "vam_core_pose_apply" not in vam.calls


def test_a_rounded_tie_PASSES_list_body_parts() -> None:
    # The live reply's own shape: tied parts recompute ~1e-6 out of order. That is not a defect.
    vam = PoseVaM()
    vam.faults.add("rounded_tie")
    assert passed(run_family(vam))["check_list_body_parts"] is True


def test_an_error_on_the_near_call_alone_FAILS_list_body_parts() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    asyncio.run(smoke.check_pose_apply(vam.call, ctx))
    real = vam.call

    async def near_errs(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        return (True if name == "vam_core_list_body_parts" and "near" in args else err), data

    assert asyncio.run(smoke.check_list_body_parts(near_errs, ctx))["passed"] is False


def test_link_with_an_unreadable_hand_before_links_nothing() -> None:
    vam = PoseVaM()
    ctx = _with_person(vam)
    real = vam.call

    async def blind(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_list_body_parts":
            return True, "[not_connected; retriable] VaM is not connected"
        return await real(name, args)

    vam.calls.clear()
    assert asyncio.run(smoke.check_link_controller(blind, ctx))["passed"] is False
    assert "vam_core_link_controller" not in vam.calls


def test_the_cube_goes_back_where_it_was_after_the_link() -> None:
    # Left where the hand carried it, the Cube is in the way when the next check raises the hand
    # (live, it stops the mesh_delta raise at 9.7 cm of 20 cm).
    vam = PoseVaM()
    ctx = _with_person(vam)
    home = vam.atoms["SmokeCube"]
    assert asyncio.run(smoke.check_link_controller(vam.call, ctx))["passed"] is True
    assert vam.atoms["SmokeCube"] == home
