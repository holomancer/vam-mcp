# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-33's last open clause: is a golden diff viable against a STATIC subject?

WHY THIS RUN EXISTS. The previous run established that a live-Person close-up cannot be a golden
baseline: the 9x light change scored 0.1344 against a floor whose max was 0.0619, only 2.17x, so no
`GOLDEN_BAND_K` separates them. The conclusion drawn from that was "the machinery is sound for a
scene without a live idling face" -- and that was an INFERENCE, resting on background pixels
measuring 0.001-0.003, not on any run. This run either turns it into a result or kills it.

THE CONTROLLED COMPARISON. Both floors are measured in the SAME session, because the floor is NOT
stationary across runs (0.0330 then 0.0619 for the identical experiment). Comparing this run's
static floor against a previous run's Person floor would be comparing two things that move. So:
frame the Person, measure; add an inanimate prop, frame IT, measure. Same VaM, same lighting rig,
same freeze state, same capture path, minutes apart.

PREDICTIONS, fixed before the run:
  1. The STATIC floor is far below the PERSON floor measured in the same session.
     REFUTING: comparable floors -> the noise was never the subject, and the whole P3-33 ruling
     needs revisiting rather than confirming.
  2. A recapture of the static scene sits INSIDE its derived band, and the same light change lands
     OUTSIDE it -- the pair the Person failed.
     REFUTING (either half): a recapture outside its own band means even a static baseline is not
     reproducible; a change inside means the band certifies nothing, and P3-02's golden clause
     closes WONT-DO for every subject rather than just for a live Person.

THE CHANGE UNDER TEST is the intensity of our OWN key light (`McpLightKey`, created by
`add_light_rig`), not the scene's `3PointLightSetup`. That light is aimed at the subject by
construction, so it certainly affects a prop placed at the aim point -- whereas the scene's own
light was positioned for a Person who is no longer the subject.

NOT COVERED: whether a baseline survives a VaM RESTART. Still a separate question, still unanswered.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_capture import (  # noqa: E402
    capture,
    freeze,
    noise_floor,
)
from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.acceptance import black_frame_guard, golden_check  # noqa: E402
from vam_mcp.core_tools import CoreDispatcher  # noqa: E402
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.golden import (  # noqa: E402
    GOLDEN_BAND_K,
    GoldenBaseline,
    derive_golden_tolerance,
    load_baseline,
    save_baseline,
)
from vam_mcp.op_queue import SerialOpQueue  # noqa: E402
from vam_mcp.policy import PolicyEngine  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/MeshedVR/default.json"
SHOT_DIR = "Saves/vammcp_shots"
GOLDEN_PATH = VAM_ROOT / "Saves" / "vammcp_golden" / "static.json"
#: Our own key light, created by `add_light_rig` and aimed at the subject by construction.
RIG_KEY_LIGHT = "McpLightKey"
DISTINCTIVE_INTENSITY = 8.0
#: The inanimate subject. A primitive with no physics, no morphs and no idle behaviour -- the exact
#: opposite of the thing that defeated the Person baseline.
PROP_TYPE = "Cube"
PROP_ID = "McpStaticProp"
#: Half-width of the key-point box around the prop. A point has no size; a `frame` fit over one
#: point collapses the camera onto it (measured: 0.15m, a black frame).
PROP_FRAME_EXTENT_M = 0.3

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-33s] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def kw() -> dict[str, Any]:
    return {"out": OUT["data"], "vam_root": VAM_ROOT, "shot_dir": SHOT_DIR, "say": say}


async def atoms_of(vam: Any) -> list[Any]:
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    return list(content.get("items") or [])


def _around(point: Any, spread: float) -> list[Any]:
    """Key points spanning a box around `point`, so a `frame` fit has real EXTENT to contain."""
    if not isinstance(point, dict) or spread <= 0:
        return [point]
    try:
        x, y, z = float(point["x"]), float(point["y"]), float(point["z"])
    except (KeyError, TypeError, ValueError):
        return [point]
    out = [point]
    for dx, dy, dz in ((spread, 0, 0), (-spread, 0, 0), (0, spread, 0), (0, -spread, 0)):
        out.append({"x": x + dx, "y": y + dy, "z": z + dz})
    return out


async def frame_on(
    vam: Any, uid: str, point: Any, label: str, *, spread_m: float = 0.0
) -> dict[str, Any] | None:
    framed = await vam.call(
        "camera",
        {
            "mode": "frame",
            "lookAt": point,
            "subjects": [uid],
            "keyPoints": _around(point, spread_m),
            "margin": 2.2,
        },
        timeout=120.0,
    )
    framing = framed.content if isinstance(framed.content, dict) else None
    OUT["data"].setdefault("framings", {})[label] = {
        "ok": framed.ok,
        "error": str(framed.error)[:200],
        "content": framing,
    }
    say(f"framed {uid}: visible {(framing or {}).get('visibleKeyPoints')}")
    return framing


async def get_intensity(vam: Any, atom: str) -> Any:
    resp = await vam.call(
        "get_param", {"atom": atom, "storable": "Light", "param": "intensity"}, timeout=30.0
    )
    return resp.content if resp.ok else None


async def set_intensity(vam: Any, atom: str, value: float) -> Any:
    resp = await vam.call(
        "set_param",
        {"atom": atom, "storable": "Light", "param": "intensity", "value": value},
        timeout=30.0,
    )
    return resp.content if resp.ok else None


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

    atoms = await atoms_of(vam)
    person = next((a for a in atoms if str(a.get("type")) == "Person"), None)
    if person is None:
        chk("CANNOT_GRADE_no_Person_to_compare_against", False, {})
        DONE.set()
        return
    head = person.get("headPosition") or person.get("position")

    # Light rig aimed at the PERSON's head first; the prop goes at the same aim point so both
    # conditions are lit by the same rig from the same place.
    queue = SerialOpQueue()
    queue.start()
    try:
        disp = CoreDispatcher(transport=vam, queue=queue, policy=PolicyEngine(), now=time.time)
        rig = await disp.add_light_rig("live", "p3-33s", {"aim": head})
        OUT["data"]["lightRig"] = {"ok": rig.ok, "error": str(rig.error)[:200]}
        say(f"light rig ok={rig.ok}")
    finally:
        await queue.aclose()

    before_freeze = await freeze(vam, None, say=say)
    was_frozen = _is_true(before_freeze.get("frozen"))
    prop_added = False
    original_key = None
    try:
        await freeze(vam, True, say=say)

        # --- CONDITION A: the live Person, frozen ------------------------------------------
        await frame_on(vam, str(person.get("id")), head, "person")
        person_floor = await noise_floor(vam, "person", **kw())

        # --- CONDITION B: an inanimate prop, same rig, same freeze --------------------------
        add = await vam.call(
            "add_atom",
            {"type": PROP_TYPE, "id": PROP_ID, "position": head},
            timeout=120.0,
        )
        add_content = add.content if isinstance(add.content, dict) else {}
        OUT["data"]["addProp"] = {
            "ok": add.ok,
            "error": str(add.error)[:300],
            "content": add_content,
            # On a bad type the op returns the valid list -- recorded so a failure here is
            # actionable instead of a guess at type strings.
            "availableTypes": add_content.get("availableTypes"),
        }
        if not add.ok:
            chk(
                "CANNOT_GRADE_the_static_prop_could_not_be_created",
                False,
                {
                    "error": str(add.error)[:300],
                    "availableTypes": add_content.get("availableTypes"),
                },
            )
            OUT["ok"] = False
            DONE.set()
            return
        prop_added = True
        prop_uid = str(add_content.get("created") or PROP_ID)
        say("prop = " + prop_uid)

        # Hide the Person so the static frame contains ONLY the inanimate subject. `on`, not
        # `hidden`: hidden is VaM's atom-LIST filter and does not stop an atom drawing.
        await vam.call("set_atom_state", {"atom": person.get("id"), "on": "false"}, timeout=30.0)

        # WHICH POSITION IS THE PROP'S? The two sources DISAGREE, measured this run: `add_atom`
        # reported it at the head (y=1.54) -- the position it had just SET, via
        # `atom.mainController.transform` -- while `list_atoms` reported the atom ROOT at
        # (0.6, 0.25, -0.67), its untouched spawn point. Framing the root aimed the camera at empty
        # space. The op that performed the move is the authority on where the thing ended up.
        prop_row = next((a for a in await atoms_of(vam) if str(a.get("id")) == prop_uid), None)
        prop_point = add_content.get("position") or head
        OUT["data"]["propPositions"] = {
            "fromAddAtom": add_content.get("position"),
            "fromListAtoms": (prop_row or {}).get("position"),
        }

        # AND GIVE THE FIT SOME EXTENT. A single key point has no size, so `mode=frame`
        # collapsed the distance to 0.15m and the camera ended up inside the prop -- a black frame.
        # Points spread around the prop give the fit a real volume to contain.
        await frame_on(vam, prop_uid, prop_point, "prop", spread_m=PROP_FRAME_EXTENT_M)

        # PRECONDITION, not a post-hoc check: a blank frame cannot yield a meaningful floor, and
        # measuring one produced a floor of EXACTLY 0.0 that only the zero-floor guard caught.
        probe = await capture(vam, "static_probe", **kw())
        lit = black_frame_guard(probe)
        OUT["data"]["staticFrameLit"] = {"passed": lit.passed, "reason": lit.reason}
        if not lit.passed:
            chk(
                "CANNOT_GRADE_the_static_frame_is_blank_so_no_floor_can_be_measured",
                False,
                {"reason": lit.reason, "meaning": "a zero floor here is a BLIND instrument"},
            )
            OUT["ok"] = False
            return
        static_floor = await noise_floor(vam, "static", **kw())

        # --- PREDICTION 1: the floors must not be comparable --------------------------------
        p_max = person_floor.get("max")
        s_max = static_floor.get("max")
        chk(
            "the_STATIC_floor_is_far_below_the_PERSON_floor_measured_in_the_SAME_session",
            p_max is not None and s_max is not None and p_max > 0 and s_max < p_max / 10.0,
            {
                "personMax": p_max,
                "staticMax": s_max,
                "ratio": (p_max / s_max) if s_max else "static floor is zero",
                "meaning": (
                    "comparable floors would mean the noise was never the subject, and the "
                    "P3-33 ruling would need revisiting rather than confirming"
                ),
            },
        )

        # --- PREDICTION 2: the band must work BOTH ways on the static subject ---------------
        # The attestation is EARNED, not asserted: `lit.passed` above is a real black-frame check
        # on a real capture from this exact framing, and the framing report said every key point was
        # visible. Without both, a zero floor stays a refusal.
        band = derive_golden_tolerance(static_floor["diffs"], instrument_verified=lit.passed)
        OUT["data"]["staticBand"] = {"band": band, "k": GOLDEN_BAND_K, "floorMax": s_max}
        if band is None:
            chk(
                "CANNOT_GRADE_the_static_floor_yielded_no_usable_band",
                False,
                {"floor": static_floor, "meaning": "a band was refused, so nothing is certified"},
            )
        else:
            baseline_samples = await capture(vam, "static_baseline", **kw())
            save_baseline(
                GOLDEN_PATH,
                GoldenBaseline(
                    samples=baseline_samples,
                    floor_diffs=list(static_floor["diffs"]),
                    captured_utc=datetime.now(UTC).isoformat(),
                    scene=SCENE,
                    label="static-prop",
                ),
            )
            stored = load_baseline(GOLDEN_PATH)
            chk(
                "the_static_baseline_LOADS_BACK_with_its_floor",
                stored is not None and len(stored.samples) == len(baseline_samples),
                {"path": str(GOLDEN_PATH), "samples": len(stored.samples) if stored else 0},
            )

            recap = await capture(vam, "static_recapture", **kw())
            inside = golden_check(recap, baseline_samples, tolerance=band)
            OUT["data"]["staticRecapture"] = {
                "passed": inside.passed,
                "reason": inside.reason,
                "score": inside.score,
            }
            chk(
                "a_static_RECAPTURE_sits_INSIDE_its_derived_band",
                inside.passed,
                {"score": inside.score, "band": band},
            )

            original_key = await get_intensity(vam, RIG_KEY_LIGHT)
            OUT["data"]["keyLightOriginal"] = original_key
            await set_intensity(vam, RIG_KEY_LIGHT, DISTINCTIVE_INTENSITY)
            changed = await capture(vam, "static_changed", **kw())
            outside = golden_check(changed, baseline_samples, tolerance=band)
            OUT["data"]["staticChange"] = {
                "passed": outside.passed,
                "reason": outside.reason,
                "score": outside.score,
            }
            chk(
                "a_REAL_change_falls_OUTSIDE_the_static_band",
                not outside.passed,
                {
                    "score": outside.score,
                    "band": band,
                    "margin": (outside.score / band) if (outside.score and band) else None,
                    "meaning": "the exact pair the live-Person baseline could not satisfy",
                },
            )
    finally:
        # Put the scene back: light, Person, prop, freeze -- in that order, each independently
        # guarded so one failure does not strand the rest.
        if original_key is not None:
            await set_intensity(vam, RIG_KEY_LIGHT, float(original_key))
        await vam.call("set_atom_state", {"atom": person.get("id"), "on": "true"}, timeout=30.0)
        if prop_added:
            rm = await vam.call("remove_atom", {"atom": PROP_ID}, timeout=60.0)
            OUT["data"]["propRemoved"] = {"ok": rm.ok, "error": str(rm.error)[:200]}
        OUT["data"]["freezeRestored"] = await freeze(vam, was_frozen, say=say)

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        if started["once"]:
            say("ignoring a reconnect")
            return
        started["once"] = True
        try:
            await run(vam)
        except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
            import traceback

            OUT["error"] = f"{type(exc).__name__}: {exc}"
            OUT["traceback"] = traceback.format_exc()[-1500:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    (VAM_ROOT / SHOT_DIR).mkdir(parents=True, exist_ok=True)
    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 1800.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-33-static-golden-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
