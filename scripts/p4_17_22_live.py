# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""ONE launch, five pending live halves: P4-17, P4-18, P4-19, P4-20, P4-22 (+ P4-21's camera read).

They share a launch because they share a subject. Each was built headless while VaM was in use, so
none has ever run against the real game -- and every one of them was built from a REPORT of a live
failure, which makes "does it actually do that against VaM" the only question left.

WHAT EACH MUST SHOW:
  P4-17 list_body_parts  -- a real Person reports its linkable bodies with plausible positions;
                            `near` ranks by real distance; a NON-Person atom reports its OWN rigid
                            bodies without throwing (a Cube has two -- MEASURED, and it refuted the
                            tool description, which claimed non-Person meant unsupported).
  P4-18 deltaSpace       -- an `atom`-space delta on a YAWED body resolves to a different world
                            vector than the same delta in world space. That difference IS the bug.
  P4-19 malformed vector -- a list-shaped deltaPosition is REFUSED, not silently read back as ok.
  P4-19 achievedFraction -- commanded vs achieved is reported on a real move.
  P4-20 batch_read       -- three DIFFERENT reads return three results in ONE round trip, and it is
                            measurably faster than the same three sequentially.
  P4-21 camera get       -- reads the pose; subject-relative reports distance in subject heights.
  P4-22 sample           -- a real physics value sampled over time reports a range, and the reply
                            interprets it rather than handing back one number.

NOTHING AUDIBLE, and nothing is left behind: the probe atoms are removed in a finally.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()
CREATED: list[str] = []


def say(msg: str) -> None:
    print("[p4-17..22] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def body(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


def num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


#: A VaM launched with NO scene argument answers `ping` with `ready:false` and `scene:""` FOREVER --
#: the readiness gate fires on scene-loaded, and nothing ever loaded. That is not a hung VaM, and a
#: driver that dies with "VaM never reported ready" against a perfectly healthy game sends you
#: hunting the wrong fault (measured 2026-08-07: the game was at 78 FPS, benchmark complete, the
#: link authenticated and pinging). So PRIME it rather than demand a particular launch line.
PRIME_SCENE = "Saves/scene/GothTrad.json"


async def wait_ready(vam: Any) -> None:
    primed = False
    for attempt in range(400):
        try:
            r = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        content = r.content if isinstance(r.content, dict) else {}
        if r.ok and _is_true(content.get("ready")):
            return
        # Connected and answering, but no scene has ever loaded -> load one, once.
        if r.ok and not primed and not str(content.get("scene") or "") and attempt >= 3:
            primed = True
            say(f"connected but no scene has ever loaded -- priming {PRIME_SCENE}")
            await vam.call("load_scene", {"path": PRIME_SCENE}, timeout=300.0)
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


async def add_person(vam: Any, uid: str) -> str:
    add = await vam.call("add_atom", {"type": "Person", "id": uid}, timeout=180.0)
    created = str(body(add).get("created") or "")
    if not created:
        raise RuntimeError(f"could not add {uid}: {str(add.error)[:200]}")
    CREATED.append(created)
    say(f"Person -> {created}")
    return created


# ---- P4-17 -------------------------------------------------------------------------------------


async def grade_body_parts(vam: Any, person: str) -> None:
    r = await vam.call("list_body_parts", {"atom": person, "limit": 200}, timeout=60.0)
    b = body(r)
    OUT["data"]["bodyParts"] = {"total": b.get("total"), "scanned": b.get("scanned")}
    total = b.get("total") or 0
    say(f"list_body_parts: total={total} scanned={b.get('scanned')}")
    chk(
        "a_real_Person_reports_MANY_linkable_body_parts",
        r.ok and int(total) > 20,
        {"total": total, "reportedSource": b.get("source")},
    )
    parts = b.get("parts") or []
    named = {str(p.get("name")) for p in parts if isinstance(p, dict)}
    OUT["data"]["samplePartNames"] = sorted(named)[:12]
    chk(
        "the_parts_have_REAL_names_and_finite_positions",
        bool(named)
        and all(
            num((p.get("position") or {}).get("y")) is not None
            for p in parts[:10]
            if isinstance(p, dict)
        ),
        {"sample": sorted(named)[:8]},
    )

    # `near` must RANK. Ask for the part nearest the Person's own head position.
    head = next(
        (p for p in parts if isinstance(p, dict) and "head" in str(p.get("name", "")).lower()),
        None,
    )
    if head is not None:
        near = body(
            await vam.call(
                "list_body_parts",
                {"atom": person, "near": head.get("position"), "limit": 5},
                timeout=60.0,
            )
        )
        ranked = near.get("parts") or []
        first_d = num(ranked[0].get("distance")) if ranked else None
        last_d = num(ranked[-1].get("distance")) if len(ranked) > 1 else None
        OUT["data"]["nearRanking"] = [
            {"name": p.get("name"), "distance": p.get("distance")} for p in ranked
        ]
        chk(
            "NEAR_ranks_by_REAL_distance_nearest_first",
            first_d is not None and last_d is not None and first_d <= last_d,
            {"first": first_d, "last": last_d},
        )

    # THE UNVERIFIED CASE: a non-Person atom. This check ORIGINALLY asserted `unsupported`, because
    # the docs said non-Person atoms report it -- and the live run refuted that: a real Cube reports
    # TWO rigid bodies, "object" and "control". The code was right and the claim was wrong, so what
    # is asserted here now is what VaM actually does. (A failing check that turns out to be a wrong
    # EXPECTATION is still the check earning its keep; it is corrected, not deleted.)
    cube = await vam.call("add_atom", {"type": "Cube", "id": "P417Cube"}, timeout=120.0)
    cube_uid = str(body(cube).get("created") or "")
    if cube_uid:
        CREATED.append(cube_uid)
        cb = body(await vam.call("list_body_parts", {"atom": cube_uid}, timeout=60.0))
        OUT["data"]["nonPerson"] = cb
        names = [str(p.get("name")) for p in (cb.get("parts") or []) if isinstance(p, dict)]
        chk(
            "a_NON_PERSON_atom_reports_its_OWN_rigid_bodies_without_throwing",
            int(cb.get("total") or 0) > 0 and bool(names),
            {"total": cb.get("total"), "names": names},
        )


# ---- P4-18 / P4-19 -----------------------------------------------------------------------------


async def grade_transform(vam: Any, person: str) -> None:
    # Yaw the Person so world and body frames genuinely differ -- the whole point of deltaSpace.
    await vam.call(
        "transform",
        {"atom": person, "controller": "control", "rotation": {"x": 0, "y": 180, "z": 0}},
        timeout=60.0,
    )
    await asyncio.sleep(1.5)

    # P4-19: a LIST-shaped vector must be refused, not silently read back.
    bad = await vam.call(
        "transform",
        {"atom": person, "controller": "hipControl", "deltaPosition": [0, 0, -0.05]},
        timeout=60.0,
    )
    OUT["data"]["malformed"] = {"ok": bad.ok, "category": str(bad.category)}
    chk(
        "a_LIST_shaped_deltaPosition_is_REFUSED_not_reported_as_success",
        (not bad.ok) and "bad_request" == str(bad.category),
        {"category": str(bad.category), "error": str(bad.error)[:200]},
    )

    # P4-18: the same offset in WORLD and in ATOM space must resolve differently on a yawed body.
    world = body(
        await vam.call(
            "transform",
            {
                "atom": person,
                "controller": "hipControl",
                "deltaPosition": {"x": 0.05, "y": 0, "z": 0},
                "deltaSpace": "world",
            },
            timeout=120.0,
        )
    )
    atom_space = body(
        await vam.call(
            "transform",
            {
                "atom": person,
                "controller": "hipControl",
                "deltaPosition": {"x": 0.05, "y": 0, "z": 0},
                "deltaSpace": "atom",
            },
            timeout=120.0,
        )
    )
    wx = num((world.get("deltaPositionWorld") or {}).get("x"))
    ax = num((atom_space.get("deltaPositionWorld") or {}).get("x"))
    OUT["data"]["deltaSpace"] = {"worldReported": world.get("deltaSpace"), "atomWorldX": ax}
    chk(
        "WORLD_space_reports_no_reframing_and_ATOM_space_does",
        world.get("deltaSpace") == "world" and wx is None and ax is not None,
        {"worldDeltaSpace": world.get("deltaSpace"), "atomWorldX": ax},
    )
    chk(
        "on_a_180_yawed_body_an_ATOM_space_X_offset_resolves_to_NEGATIVE_world_X",
        ax is not None and ax < 0,
        {"atomWorldX": ax, "meaning": "the mirroring that produced the reported crossed legs"},
    )

    # P4-19: commanded vs achieved is reported.
    OUT["data"]["achieved"] = {
        "commandedM": atom_space.get("commandedM"),
        "achievedFraction": atom_space.get("achievedFraction"),
        "held": atom_space.get("held"),
        "positionState": atom_space.get("positionState"),
    }
    chk(
        "a_real_move_reports_COMMANDED_vs_ACHIEVED",
        num(atom_space.get("commandedM")) is not None
        and num(atom_space.get("achievedFraction")) is not None,
        OUT["data"]["achieved"],
    )


# ---- P4-20 -------------------------------------------------------------------------------------


async def grade_batch(vam: Any, person: str) -> None:
    ops = [
        {"tool": "list_body_parts", "arguments": {"atom": person, "limit": 5}},
        {"tool": "worn_items", "arguments": {"atom": person}},
        {"tool": "audio_info", "arguments": {"atom": person, "includeClips": False}},
    ]
    t0 = time.perf_counter()
    batched = await vam.call("batch", {"ops": ops}, timeout=120.0)
    batch_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    for op in ops:
        await vam.call(op["tool"], op["arguments"], timeout=120.0)
    serial_s = time.perf_counter() - t1

    results = (body(batched).get("ops") or []) if batched.ok else []
    OUT["data"]["batch"] = {
        "batchSeconds": round(batch_s, 4),
        "serialSeconds": round(serial_s, 4),
        "results": len(results),
    }
    say(f"batch {batch_s:.3f}s vs serial {serial_s:.3f}s for the same 3 reads")
    chk(
        "THREE_DIFFERENT_reads_return_THREE_results_from_ONE_frame",
        batched.ok and len(results) == 3,
        {"results": len(results), "error": str(batched.error)[:200]},
    )
    chk(
        "the_batched_frame_is_FASTER_than_the_same_reads_sequentially",
        batch_s < serial_s,
        OUT["data"]["batch"],
    )


# ---- P4-21 -------------------------------------------------------------------------------------


async def grade_camera(vam: Any, person: str) -> None:
    plain = body(await vam.call("camera", {"mode": "get"}, timeout=60.0))
    OUT["data"]["cameraGet"] = plain
    chk(
        "camera_mode_get_READS_the_current_pose",
        num((plain.get("position") or {}).get("y")) is not None
        and num(plain.get("fov")) is not None,
        {"position": plain.get("position"), "fov": plain.get("fov")},
    )

    rel = body(await vam.call("camera", {"mode": "get", "subject": person}, timeout=60.0)).get(
        "subjectRelative"
    )
    OUT["data"]["cameraSubjectRelative"] = rel
    height = num((rel or {}).get("subjectHeightM"))
    heights = num((rel or {}).get("distanceInHeights"))
    chk(
        "SUBJECT_RELATIVE_reports_a_MEASURED_height_and_distance_in_heights",
        rel is not None and height is not None and 0.5 < height < 3.0 and heights is not None,
        {"subjectHeightM": height, "distanceInHeights": heights},
    )


# ---- P4-22 -------------------------------------------------------------------------------------


async def grade_sampling(vam: Any, person: str) -> None:
    # A Person's own head height against the floor is a genuinely physics-driven value: it settles
    # after a change rather than snapping, which is exactly the class of reading that produced the
    # reported false conclusions.
    parts = (
        body(
            await vam.call(
                "list_body_parts", {"atom": person, "keyword": "head", "limit": 3}, timeout=60.0
            )
        ).get("parts")
        or []
    )
    part_name = str(parts[0].get("name")) if parts else "head"

    sample = body(
        await vam.call(
            "sample",
            {
                "atom": person,
                "bodyPartA": part_name,
                "bodyPartB": "lFoot",
                "seconds": 2.0,
                "hz": 30,
            },
            timeout=120.0,
        )
    )
    OUT["data"]["sample"] = sample
    say(
        f"sample: n={sample.get('samples')} mean={sample.get('mean')} range={sample.get('range')} "
        f"achieved={sample.get('achievedHz')}Hz over {sample.get('frames')} frames"
    )
    # NOT "more than N samples". A sample can only be taken on a frame, so the count depends on the
    # game's frame rate at that instant -- measured live between 12 and 83 fps on the same machine,
    # and a freshly spawned Person is the slow end. Asserting a raw count made a healthy op look
    # broken. What must hold is that a window is MANY readings rather than one, AND that a sparse
    # window says so instead of passing itself off as dense.
    n = int(sample.get("samples") or 0)
    achieved = num(sample.get("achievedHz"))
    warned = bool(str(sample.get("rateWarning") or ""))
    chk(
        "a_real_window_is_MANY_readings_and_a_SPARSE_one_admits_it",
        n > 5 and achieved is not None and (n > 20 or warned),
        {
            "samples": n,
            "frames": sample.get("frames"),
            "achievedHz": sample.get("achievedHz"),
            "rateWarning": str(sample.get("rateWarning") or "")[:120],
        },
    )
    chk(
        "the_reply_reports_the_SPREAD_and_INTERPRETS_it_rather_than_giving_one_number",
        num(sample.get("range")) is not None
        and num(sample.get("stdDev")) is not None
        and bool(sample.get("meansWhat")),
        {"range": sample.get("range"), "meansWhat": str(sample.get("meansWhat"))[:140]},
    )

    stable = body(
        await vam.call(
            "sample",
            {
                "atom": person,
                "bodyPartA": part_name,
                "bodyPartB": "lFoot",
                "seconds": 8.0,
                "hz": 30,
                "tolerance": 0.02,
                "untilStable": "true",
            },
            timeout=120.0,
        )
    )
    OUT["data"]["waitUntilStable"] = stable
    say(f"wait_until_stable: stable={stable.get('stable')} after {stable.get('seconds')}s")
    chk(
        "wait_until_stable_ANSWERS_and_says_whether_it_settled",
        "stable" in stable and num(stable.get("seconds")) is not None,
        {
            "stable": stable.get("stable"),
            "secondsToStable": stable.get("secondsToStable"),
            "timedOut": stable.get("timedOut"),
        },
    )
    # A standing Person is not moving, so it must settle EARLY rather than burn the whole window.
    if _is_true(stable.get("stable")):
        chk(
            "it_RETURNED_EARLY_rather_than_holding_the_lane_for_the_whole_window",
            (num(stable.get("seconds")) or 99) < 7.0,
            {"seconds": stable.get("seconds")},
        )


# ---- run ---------------------------------------------------------------------------------------


async def cleanup(vam: Any) -> None:
    removed, failed = [], []
    for uid in reversed(CREATED):
        r = await vam.call("remove_atom", {"atom": uid}, timeout=120.0)
        (removed if r.ok else failed).append(uid)
    OUT["data"]["cleanup"] = {"removed": removed, "failed": failed}
    say(f"cleanup: removed {len(removed)}, failed {len(failed)}")


async def run(vam: Any) -> None:
    await wait_ready(vam)
    say("VaM ready")
    try:
        person = await add_person(vam, "P417Probe")
        await asyncio.sleep(4.0)

        say("--- P4-17 list_body_parts ---")
        await grade_body_parts(vam, person)
        say("--- P4-18/19 transform ---")
        await grade_transform(vam, person)
        say("--- P4-20 batch_read ---")
        await grade_batch(vam, person)
        say("--- P4-21 camera get ---")
        await grade_camera(vam, person)
        say("--- P4-22 sampling ---")
        await grade_sampling(vam, person)
    finally:
        await cleanup(vam)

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
            OUT["traceback"] = traceback.format_exc()[-1500:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 2400.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p4-17-22-live-2026-07-31.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
