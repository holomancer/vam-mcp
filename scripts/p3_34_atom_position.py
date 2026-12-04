# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-34: `add_atom` and `list_atoms` disagree about where an atom IS. Which one is right?

MEASURED TWICE, 2026-07-28: a Cube added with `position` at a Person's head was reported by
`add_atom` at (-0.007, 1.541, -0.001) -- the position it had just SET, via
`atom.mainController.transform` -- while `list_atoms` reported (0.6, 0.25, -1), the atom ROOT at its
untouched spawn point. A camera framed on the `list_atoms` value aimed at empty space and produced a
black frame.

READ FIRST, DON'T FORCE THEM EQUAL. `list_atoms` reports `atom.transform.position` -- the Atom
GameObject's own transform, a CONTAINER origin. `add_atom` and the `transform` op both go through
`atom.mainController`, the FreeControllerV3 that actually carries the movable body. Those are
genuinely different things, and for a Person the divergence is already documented and CORRECT: the
atom root sits at the FEET, which is why `headPosition` exists at all. So the question is not "which
is buggy" but "which one can an agent ACT on, and does the tool say which it is".

Both observables are readable with EXISTING ops -- `transform` with no `controller` returns
`atom.mainController` -- so this measures the design question without changing the plugin.

RESULT (first run, before any fix): BOTH predictions CONFIRMED. Person root-vs-control gap
2.7e-07 -- the same point. Cube add-vs-control 0.0, add-vs-listRoot **3.30 metres**. So
`list_atoms` was reporting the container root, which coincides with the controller for a
scene-loaded atom and is metres away for a freshly-added one. `list_atoms` now reports the
mainController, and the third check below is INVERTED to assert the fixed behaviour.

PREDICTIONS, fixed before the first run:
  1. For the freshly-added CUBE, `list_atoms.position` DIFFERS from `add_atom.position`, while
     `add_atom.position` and the `transform` op AGREE with each other (both read the
     mainController).
  2. For the scene-loaded PERSON, `list_atoms.position` AGREES with the `transform` op -- a Person
     placed by a scene has its root and its control put down together.
  REFUTING (either): if the PERSON also diverges, `list_atoms.position` is the wrong observable for
  EVERY atom and the fix is broader than a note about freshly-added ones. If the CUBE agrees, the
  original measurement was a transient and there is nothing to fix -- which would also mean the
  black frame had a different cause and P3-32's framing conclusion needs re-reading.

This driver ADDS one Cube and REMOVES it in a `finally`. It changes nothing else.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
SCENE = "Saves/scene/MeshedVR/default.json"
PROP_ID = "McpPosProbe"
#: Deliberately far from any plausible spawn point, so "it happens to match" cannot be luck.
PROP_POS = {"x": 2.5, "y": 1.75, "z": -3.25}
#: Distance under which two readings count as the same point. Generous: the question is metres-scale
#: divergence, not sub-centimetre precision.
SAME_POINT_M = 0.05

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-34] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def dist(a: Any, b: Any) -> float | None:
    """Metres between two wire vectors, or None when either is missing/unparseable."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return None
    try:
        return (sum((float(a[k]) - float(b[k])) ** 2 for k in ("x", "y", "z"))) ** 0.5
    except (KeyError, TypeError, ValueError):
        return None


async def list_position(vam: Any, uid: str) -> Any:
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    row = next(
        (a for a in (content.get("items") or []) if str(a.get("id")) == uid),
        None,
    )
    return (row or {}).get("position"), row


async def controller_position(vam: Any, uid: str) -> Any:
    """The mainController's position.

    `transform` with NO `controller` returns `atom.mainController` -- see TransformOps.cs.
    """
    resp = await vam.call("transform", {"atom": uid}, timeout=30.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    return content.get("position"), {"ok": resp.ok, "controller": content.get("controller")}


async def run(vam: Any) -> None:
    for _ in range(300):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            break
        await asyncio.sleep(1.0)
    say("VaM ready; loading " + SCENE)
    await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)

    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    person = next((a for a in (content.get("items") or []) if str(a.get("type")) == "Person"), None)
    if person is None:
        chk("CANNOT_GRADE_no_Person_in_the_scene", False, {})
        DONE.set()
        return
    pid = str(person.get("id"))

    # --- the SCENE-LOADED atom -----------------------------------------------------------
    p_root, _ = await list_position(vam, pid)
    p_ctrl, p_meta = await controller_position(vam, pid)
    p_gap = dist(p_root, p_ctrl)
    OUT["data"]["person"] = {
        "id": pid,
        "listAtomsPosition": p_root,
        "mainControllerPosition": p_ctrl,
        "headPosition": person.get("headPosition"),
        "gapMeters": p_gap,
        "transformMeta": p_meta,
    }
    say(f"person {pid}: root-vs-control gap = {p_gap}")

    added = False
    try:
        # --- the FRESHLY-ADDED atom ------------------------------------------------------
        add = await vam.call(
            "add_atom", {"type": "Cube", "id": PROP_ID, "position": PROP_POS}, timeout=120.0
        )
        add_content = add.content if isinstance(add.content, dict) else {}
        if not add.ok:
            chk(
                "CANNOT_GRADE_the_probe_atom_could_not_be_created",
                False,
                {"error": str(add.error)[:300]},
            )
            OUT["ok"] = False
            return
        added = True
        uid = str(add_content.get("created") or PROP_ID)
        c_root, c_row = await list_position(vam, uid)
        c_ctrl, c_meta = await controller_position(vam, uid)
        OUT["data"]["cube"] = {
            "id": uid,
            "requestedPosition": PROP_POS,
            "addAtomPosition": add_content.get("position"),
            "listAtomsPosition": c_root,
            "mainControllerPosition": c_ctrl,
            "transformMeta": c_meta,
            "listRow": c_row,
        }
        gap_add_ctrl = dist(add_content.get("position"), c_ctrl)
        gap_add_root = dist(add_content.get("position"), c_root)
        gap_req_ctrl = dist(PROP_POS, c_ctrl)
        OUT["data"]["cubeGaps"] = {
            "addVsController": gap_add_ctrl,
            "addVsListRoot": gap_add_root,
            "requestedVsController": gap_req_ctrl,
        }
        say(f"cube: add-vs-control {gap_add_ctrl}, add-vs-listRoot {gap_add_root}")

        chk(
            "add_atom_and_the_transform_op_AGREE_they_both_read_the_mainController",
            gap_add_ctrl is not None and gap_add_ctrl < SAME_POINT_M,
            {
                "gapMeters": gap_add_ctrl,
                "meaning": (
                    "if these disagree, the position add_atom reports is not where it put it"
                ),
            },
        )
        chk(
            "the_controller_really_went_WHERE_IT_WAS_ASKED",
            gap_req_ctrl is not None and gap_req_ctrl < SAME_POINT_M,
            {"gapMeters": gap_req_ctrl, "requested": PROP_POS},
        )
        # INVERTED AFTER THE FIX. This check first encoded the DEFECT -- it PASSED when the two
        # disagreed, which is exactly what the first run measured (3.30 m apart). Now that
        # `list_atoms` reports the mainController, the same measurement must come out the other way,
        # and the pre-fix number stays in the detail so a regression is legible rather than silent.
        chk(
            "list_atoms_AGREES_with_add_atom_for_a_freshly_added_atom",
            gap_add_root is not None and gap_add_root < SAME_POINT_M,
            {
                "gapMeters": gap_add_root,
                "listPosition": c_root,
                "preFixGapMeters": 3.304920573932148,
                "meaning": (
                    "before the fix these were 3.30m apart -- an agent that added an atom and "
                    "located it via list_atoms framed empty space and captured a black frame"
                ),
            },
        )
        chk(
            "a_SCENE_LOADED_atom_does_NOT_show_the_same_divergence",
            p_gap is not None and p_gap < SAME_POINT_M,
            {
                "gapMeters": p_gap,
                "meaning": (
                    "if the Person diverges too, list_atoms.position is the wrong observable for "
                    "EVERY atom and the fix is broader than a note about freshly-added ones"
                ),
                "WEAKENED_BY_THE_FIX": (
                    "this check was meaningful BEFORE the fix, when the two readings came from "
                    "genuinely different sources and agreed to 2.7e-07. Now that list_atoms also "
                    "reads the mainController it compares a value with itself and reads exactly "
                    "0.0 -- it CANNOT fail, so it is no longer evidence of anything. Kept only "
                    "because a future change that reverted list_atoms to the root would make it "
                    "discriminating again"
                ),
            },
        )
    finally:
        if added:
            rm = await vam.call("remove_atom", {"atom": PROP_ID}, timeout=60.0)
            OUT["data"]["removed"] = {"ok": rm.ok, "error": str(rm.error)[:200]}

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        if started["once"]:
            return
        started["once"] = True
        try:
            await run(vam)
        except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
            import traceback

            OUT["error"] = f"{type(exc).__name__}: {exc}"
            OUT["traceback"] = traceback.format_exc()[-1200:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 900.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-34-atom-position-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
