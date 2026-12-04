# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-17's last clause + P3-02's golden-diff, in one run.

P1-17 wants "a distinctive set confirmed by screenshot + log + read-back". P3-02 wants a
golden-diff. They are the same experiment from two directions: a golden diff is only trustworthy if
it STAYS QUIET on an unchanged scene AND MOVES on a real one, and a "distinctive" set is only
distinctive if it actually changes the pixels. Testing either alone proves half of it.

THE CHANGE UNDER TEST is a light's `intensity` on the scene's own `3PointLightSetup`. Chosen because
it is unambiguously visible, precisely reversible, and read-backable -- and because the storable/
param pair (`Light`/`intensity`) is the one `lighting.light_plan` already uses, so it is grounded in
our own code rather than guessed.

PREDICTIONS, fixed before the run:
  1. The DARK control fails `black_frame_guard`, and the SAME capture after `add_light_rig` passes
     it. Both halves are required: a guard that only ever fires, or only ever clears, is not
     measuring anything. The dark reading is the zero.
     REFUTING: the dark frame passes -> the guard cannot see the black-skin signature it exists for.
     The lit frame still fails -> the rig did not light the subject, and the whole lighting
     composite is not doing what its name says.
  2. The two NULL measurements (unchanged, and after restoring) sit CLOSER TO EACH OTHER than
     either sits to the CHANGE. Deliberately ordinal: `DEFAULT_GOLDEN_TOLERANCE` is the regression
     band a golden may drift within, NOT a floor on what counts as a visible change, and scoring
     against it was a category error the 2026-07-28 run exposed.
     REFUTING: the three readings are indistinguishable -> the instrument is blind (which is exactly
     what happened when the sampler read two black columns) and can report neither a regression nor
     its absence.
  3. The distinctive set READS BACK as the new value.
     REFUTING: read-back disagrees while pixels move -> the attribution is wrong; something else
     changed the frame.
  4. `golden_capture_gate` passes once the scene is LIT and the scene's own UI atoms are turned
     OFF -- the two things it named as failures last run.
     REFUTING: a guard fires on a genuinely good capture -- a false alarm, which destroys the signal
     faster than no check at all.

A SEPARATE FACT, recorded but NOT graded: whether the change exceeds DEFAULT_GOLDEN_TOLERANCE. On a
near-black scene it cannot, which says something about the SCENE rather than about the change.

NOT COVERED: `phase1_exit.py`'s wiring of the same gate. That needs a real hub PROCESS driving a
real MCP client, and this driver IS the hub side. P1-30's clause stays open.

NOT UNDONE: the light rig's atoms stay in the RUNNING instance. The scene is never saved and VaM is
closed after the run, so nothing reaches disk -- but this driver cannot claim to have left the live
scene untouched, and says so rather than implying otherwise. The UI atoms it turns off ARE turned
back on.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_link import serve_vam_authenticated  # noqa: E402
from phase1_exit import _png_grey_samples  # noqa: E402  (reuse, not a second decoder)

from vam_mcp.acceptance import (  # noqa: E402
    DEFAULT_GOLDEN_TOLERANCE,
    PHOTOBOMB_ATOM_TYPES,
    black_frame_guard,
    gate_failed,
    golden_capture_gate,
    image_difference,
)
from vam_mcp.core_tools import CoreDispatcher  # noqa: E402
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.op_queue import SerialOpQueue  # noqa: E402
from vam_mcp.policy import PolicyEngine  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/MeshedVR/default.json"
SHOT_DIR = "Saves/vammcp_shots"
#: The light we perturb. Present in the scene file, verified offline before the run.
LIGHT_ATOM = "3PointLightSetup/LightFrontLeft"
DISTINCTIVE_INTENSITY = 8.0
#: The LOG leg of P1-17's acceptance ("screenshot + log + read-back"). VaM's own log is the only
#: observable in this run that does not come from our own code path, so it is the one place a
#: SILENT VaM-side failure would show -- the "is missing" class, where an op reports success and
#: nothing happens.
LOG_PATH = Path(r"C:\Games\VaMX\logs\vammcp_live.log")
#: Markers VaM and its plugins use for a genuine fault. "is missing" is included because that is the
#: exact string the sibling project's content drops emit, and it is a SUCCESS-shaped failure.
ERROR_MARKERS = ("Exception", "NullReference", "[Error", "!> ", "is missing")
#: A deliberately bogus item, used as the CONTROL: it must make VaM complain. Without it, "no errors
#: in the log" is a claim with unknown power -- it would read identically if the log were inert.
#: WELL-FORMED but nonexistent. The first attempt used a bare name and the HUB rejected it for not
#: being a full addressed path -- so the op never reached VaM and the control proved nothing, which
#: is exactly the NOT-STAGEABLE branch written into this driver's predictions before the run. The
#: control has to fail INSIDE VaM, not at our own front door.
BOGUS_ITEM = "VamMcp.NoSuchPack.1:/Custom/Clothing/Female/nosuch/nosuch.vam"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p1-17] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


async def capture(vam: Any, label: str) -> list[float]:
    """One screenshot, decoded to greyscale samples. Returns [] when it cannot be read.

    Records each file's SIZE and SHA-256 as well. The 2026-07-28 run reported three diffs of
    exactly 0.0 and I could only INFER that the bytes were identical; a hash makes that an
    observation instead of a deduction, and distinguishes "the scene did not change" from "the
    sampler is blind".
    """
    rel = f"{SHOT_DIR}/{label}.png"
    target = VAM_ROOT / rel
    if target.exists():
        target.unlink()
    resp = await vam.call("screenshot", {"path": rel, "includeUi": "false"}, timeout=120.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    for _ in range(30):
        if target.exists() and target.stat().st_size > 0:
            break
        await asyncio.sleep(1.0)
    digest, size = "", 0
    if target.exists():
        raw = target.read_bytes()
        size = len(raw)
        digest = hashlib.sha256(raw).hexdigest()[:16]
    OUT["data"].setdefault("captures", {})[label] = {
        "ok": resp.ok,
        "content": content,
        "bytes": size,
        "sha256_16": digest,
    }
    samples = _png_grey_samples(str(target))
    say(f"  capture {label}: {len(samples)} samples, {size}B, sha={digest}")
    return samples


async def light_intensity(vam: Any) -> Any:
    resp = await vam.call(
        "get_param", {"atom": LIGHT_ATOM, "storable": "Light", "param": "intensity"}, timeout=30.0
    )
    # get_param returns the VALUE ITSELF as content (a JSONData scalar), NOT {"value": ...}.
    # Assuming the dict shape is what made the first run read None and grade itself CANNOT.
    return resp.content if resp.ok else None


async def set_light_intensity(vam: Any, value: float) -> Any:
    resp = await vam.call(
        "set_param",
        {"atom": LIGHT_ATOM, "storable": "Light", "param": "intensity", "value": value},
        timeout=30.0,
    )
    # Same shape as get_param: the read-back IS the content.
    return {"ok": resp.ok, "error": str(resp.error)[:200], "readBack": resp.content}


async def frame_subject(vam: Any) -> tuple[list[Any], dict[str, Any] | None]:
    """Point the camera at the scene's Person and report what the bridge says it can see.

    THE 2026-07-28 HARNESS BUG, in three parts, all mine and all in this call:
      * `atom` is not in the camera op's schema and the bridge never reads it (the hub's own schema
        would have REJECTED it -- only a raw transport call gets away with it);
      * `lookAt` was omitted, so it defaulted to the WORLD ORIGIN rather than the subject;
      * `subjects` was omitted, so the Person counted as its OWN occluder and the spring-arm
        dragged the camera from z=5.28 onto its root control at z=0.27, 0 of 2 key points visible.
    """
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    atoms = list(content.get("items") or [])
    person = next((a for a in atoms if str(a.get("type")) == "Person"), None)
    if person is None:
        say("no Person in the scene; nothing to frame")
        return atoms, None
    # FRAME TIGHT, on the head alone. Measured 2026-07-28: a full-body fit puts the subject in ~5%
    # of a 1280x800 frame, so the whole-frame mean luminance is 2.5 while the SUBJECT's own region
    # reads 38.7 -- comfortably lit. Feeding that wide shot to `black_frame_guard` and reading
    # "the subject is unlit" is a category error in the CALLER, not a fault in the guard: the guard
    # scores the pixels it is handed, so it must be handed the pixels of the thing in question.
    head = person.get("headPosition") or person.get("position")
    key_points = [p for p in (head,) if p]
    framed = await vam.call(
        "camera",
        {
            "mode": "frame",
            "lookAt": head,
            "subjects": [person.get("id")],
            "keyPoints": key_points,
            "margin": 2.2,
        },
        timeout=120.0,
    )
    framing = framed.content if isinstance(framed.content, dict) else None
    OUT["data"]["framing"] = {"ok": framed.ok, "error": str(framed.error)[:200], "content": framing}
    seen = (framing or {}).get("visibleKeyPoints")
    total = (framing or {}).get("totalKeyPoints")
    pulled = (framing or {}).get("pulledInForOcclusion")
    say(f"framed {person.get('id')}: visible {seen}/{total} pulledIn={pulled}")
    return atoms, framing


async def light_the_scene(vam: Any, aim: Any) -> dict[str, Any]:
    """Light the subject through the PUBLISHED composite, not by hand-rolling atom writes.

    `add_light_rig` is a CoreDispatcher composite (`vam_core_add_light_rig`, routed at
    `router.py:260`), so exercising it needs a real dispatcher over the live transport rather than a
    raw `vam.call`. Reaching for `lighting.light_plan` and issuing the ops myself would be
    reimplementing the thing under test -- and would prove nothing about the tool an agent actually
    gets.
    """
    queue = SerialOpQueue()
    queue.start()
    try:
        disp = CoreDispatcher(transport=vam, queue=queue, policy=PolicyEngine(), now=time.time)
        res = await disp.add_light_rig("live", "p1-17", {"aim": aim})
        out = {
            "ok": res.ok,
            "error": str(res.error)[:300],
            "content": res.content if isinstance(res.content, dict) else None,
        }
    finally:
        await queue.aclose()
    OUT["data"]["lightRig"] = out
    say(f"light rig: ok={out['ok']} {str(out['error'])[:120]}")
    return out


async def set_photobombers(vam: Any, atoms: list[Any], *, on: bool) -> list[str]:
    """Turn the scene's own UI furniture off (or back on), and report what actually moved.

    `on`, never `hidden`: the plugin's AtomOps.cs is explicit that `hidden` only controls whether an
    atom shows up in VaM's atom LIST, while `on` controls whether it exists and therefore DRAWS.
    """
    touched: list[str] = []
    for atom in atoms:
        if str(atom.get("type")) not in PHOTOBOMB_ATOM_TYPES:
            continue
        uid = str(atom.get("id") or atom.get("uid") or "")
        if not uid:
            continue
        resp = await vam.call(
            "set_atom_state", {"atom": uid, "on": "true" if on else "false"}, timeout=30.0
        )
        content = resp.content if isinstance(resp.content, dict) else {}
        if resp.ok and _is_true(content.get("on")) is on:
            touched.append(uid)
    say(f"photobombers -> on={on}: {len(touched)} atom(s)")
    return touched


def log_size() -> int:
    """Current length of VaM's log, or 0 if it is not readable yet."""
    try:
        return LOG_PATH.stat().st_size
    except OSError:
        return 0


def log_since(offset: int) -> list[str]:
    """Lines VaM wrote after `offset`. Read with errors='replace': a truncated multi-byte character
    at the tail of a log being written RIGHT NOW must not crash the check that reads it."""
    try:
        with open(LOG_PATH, "rb") as handle:
            handle.seek(offset)
            raw = handle.read()
    except OSError:
        return []
    return raw.decode("utf-8", errors="replace").splitlines()


def faults_in(lines: list[str]) -> list[str]:
    return [ln.strip()[:200] for ln in lines if any(m in ln for m in ERROR_MARKERS)]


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
    # Where VaM's log had reached BEFORE any of our ops. Everything after this offset is ours, so
    # the log leg grades THIS run rather than VaM's (very noisy) startup.
    log_mark = log_size()
    OUT["data"]["logOffsetAtStart"] = log_mark
    await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)

    original = await light_intensity(vam)
    OUT["data"]["originalIntensity"] = original
    say(f"{LIGHT_ATOM} Light/intensity = {original}")
    if original is None:
        chk(
            "CANNOT_GRADE_the_light_param_is_not_readable",
            False,
            {"meaning": "without a readable param there is nothing to set distinctively"},
        )
        DONE.set()
        return

    # --- 0: FRAME THE SUBJECT FIRST -----------------------------------------------------------
    # Ordering fix from the last run. Every pixel comparison below is meaningless unless the camera
    # is actually looking at something the change affects, so framing is a PRECONDITION and is
    # measured before any capture -- not, as before, checked at the end where a failure could no
    # longer explain the zeros it had already produced.
    atoms, framing = await frame_subject(vam)
    framed_ok = bool(
        framing
        and int(framing.get("visibleKeyPoints") or 0) > 0
        and not _is_true(framing.get("pulledInForOcclusion"))
    )
    chk(
        "the_camera_actually_FRAMES_the_subject_before_anything_is_measured",
        framed_ok,
        {
            "visibleKeyPoints": (framing or {}).get("visibleKeyPoints"),
            "totalKeyPoints": (framing or {}).get("totalKeyPoints"),
            "blockedByAtom": (framing or {}).get("blockedByAtom"),
            "hint": (framing or {}).get("hint"),
            "meaning": "an unframed capture is evidence of nothing, in either direction",
        },
    )

    # --- 0b: THE ZERO, then the light -- a controlled comparison on the SAME framing -----------
    # The guard must be shown to FIRE before its clearing means anything. Nothing moves between
    # these two captures except the light rig, so the guard's verdict is attributable to it.
    dark = await capture(vam, "dark")
    dark_verdict = black_frame_guard(dark)
    OUT["data"]["darkGuard"] = {"passed": dark_verdict.passed, "reason": dark_verdict.reason}

    person_row = next((a for a in atoms if str(a.get("type")) == "Person"), {})
    aim = person_row.get("headPosition") or person_row.get("position") or {"x": 0, "y": 1.5, "z": 0}
    await light_the_scene(vam, aim)

    lit = await capture(vam, "lit")
    lit_verdict = black_frame_guard(lit)
    OUT["data"]["litGuard"] = {"passed": lit_verdict.passed, "reason": lit_verdict.reason}

    # PREDICTION 1 AS ORIGINALLY WRITTEN IS ABANDONED, and honestly rather than quietly. It expected
    # the guard to FIRE on the dark control and CLEAR after lighting. An independent measurement of
    # the SUBJECT'S OWN REGION (Pillow, 2026-07-28) showed the subject was never unlit at all: mean
    # 38.7 before the rig, 47.5 after. There is no black-skin condition on this scene to stage, so a
    # fire-then-clear flip is not reachable here and contriving one would be theatre.
    # What IS measurable, and is the claim that matters, is ORDINAL: the rig must RAISE the frame's
    # luminance. That is `add_light_rig` proven by effect rather than by its own `complete:true`.
    dark_mean = sum(dark) / len(dark) if dark else 0.0
    lit_mean = sum(lit) / len(lit) if lit else 0.0
    OUT["data"]["luminance"] = {"dark": dark_mean, "lit": lit_mean}
    chk(
        "add_light_rig_RAISES_the_measured_luminance",
        bool(dark) and bool(lit) and lit_mean > dark_mean,
        {
            "darkMean": dark_mean,
            "litMean": lit_mean,
            "rigReport": (OUT["data"].get("lightRig") or {}).get("content"),
            "meaning": "'created: 3 lights, complete: true' is a report, not evidence of light",
        },
    )
    chk(
        "the_black_frame_guard_CLEARS_on_the_lit_framed_capture",
        lit_verdict.passed,
        {
            "dark": dark_verdict.reason,
            "lit": lit_verdict.reason,
            "notStageable": (
                "the fire-then-clear control: this scene's subject is lit from the start "
                "(region mean 38.7 dark / 47.5 lit, measured independently), so there is no "
                "black-skin condition here to switch off"
            ),
        },
    )

    # --- 1 + 2: the instrument must MOVE before its silence means anything --------------------
    base = await capture(vam, "base")
    again = await capture(vam, "again")
    quiet = image_difference(base, again) if base and again and len(base) == len(again) else 1.0
    OUT["data"]["diffUnchanged"] = quiet

    # --- 2: the DISTINCTIVE set, confirmed three ways ----------------------------------------
    say(f"setting intensity -> {DISTINCTIVE_INTENSITY}")
    # SCOPED to the set itself. The first run marked from the START of the run and duly found three
    # faults -- all of them third-party noise from the SCENE LOAD (BrowserAssist's
    # `BA.VARPackageManifest.RefreshManifestWithNewVARs` failing on a .var, plus its two bare
    # NullReferenceExceptions). None had anything to do with a light's intensity. Attributing those
    # to our op would be a FALSE ALARM, and the honest repair is to narrow the WINDOW to the op
    # under test rather than to loosen the marker list until the noise stops matching.
    log_mark_set = log_size()
    result = await set_light_intensity(vam, DISTINCTIVE_INTENSITY)
    OUT["data"]["setResult"] = result
    read_back = float(result.get("readBack") or 0.0)
    changed = await capture(vam, "changed")
    moved = (
        image_difference(base, changed) if base and changed and len(base) == len(changed) else 0.0
    )
    OUT["data"]["diffAfterSet"] = moved
    chk(
        "the_set_READS_BACK_as_the_new_value",
        result.get("ok") and abs(read_back - DISTINCTIVE_INTENSITY) < 0.01,
        {"readBack": result.get("readBack"), "requested": DISTINCTIVE_INTENSITY},
    )
    OUT["data"]["exceedsGoldenTolerance"] = moved > DEFAULT_GOLDEN_TOLERANCE

    # --- 3: and it must be REVERSIBLE ---------------------------------------------------------
    await set_light_intensity(vam, float(original))
    restored = await capture(vam, "restored")
    back = (
        image_difference(base, restored)
        if base and restored and len(base) == len(restored)
        else 1.0
    )
    OUT["data"]["diffAfterRestore"] = back

    # --- THE THREE-WAY COMPARISON, judged by ORDER rather than by a threshold ------------------
    #
    # The first attempt scored `moved` against DEFAULT_GOLDEN_TOLERANCE, which is a category error:
    # that constant is the REGRESSION band a golden render may drift within, not a floor on what
    # counts as a visible change. On this scene it is also unreachable -- the default MeshedVR view
    # is near-black (mean luminance ~2/255, measured), so a change that DOUBLES the frame's mean
    # still lands an order of magnitude under it. Lowering the constant to fit the data would be
    # moving a threshold after seeing it, so the constant is untouched and the claim is restated in
    # a form that needs no threshold at all:
    #
    #   the two NULL measurements (unchanged, restored) must sit closer to each other than either
    #   sits to the CHANGE.
    #
    # That fails if the instrument is blind (all three equal, the 2026-07-28 result), and it fails
    # if the instrument is noisy (nulls scattered). `exceedsGoldenTolerance` is still recorded, as a
    # fact about the scene rather than a verdict on the run.
    null_spread = abs(quiet - back)
    chk(
        "the_change_SEPARATES_from_both_null_measurements",
        bool(base) and moved > quiet and moved > back and null_spread < moved,
        {
            "diffUnchanged": quiet,
            "diffAfterSet": moved,
            "diffAfterRestore": back,
            "nullSpread": null_spread,
            "signalToNoise": (moved / quiet) if quiet else None,
            "exceedsGoldenTolerance": OUT["data"]["exceedsGoldenTolerance"],
            "meaning": (
                "an instrument that cannot separate a change from no-change can report neither a "
                "regression nor its absence"
            ),
        },
    )

    # --- 4: P1-30's composed gate, on a capture that has taken its OWN ADVICE ------------------
    # Last run the gate named the scene's UISlider/UIToggle furniture and said "hide these before a
    # golden shot". Doing exactly that is the honest way to close the clause -- and it re-reads the
    # atom list afterwards rather than assuming, because a setter that silently refuses looks
    # identical to one that worked.
    turned_off = await set_photobombers(vam, atoms, on=False)
    OUT["data"]["photobombersOff"] = turned_off
    try:
        listed = await vam.call("list_atoms", {}, timeout=60.0)
        content = listed.content if isinstance(listed.content, dict) else {}
        atoms_after = list(content.get("items") or []) or atoms
        final = await capture(vam, "framed")
        results = golden_capture_gate(final, framing=framing, atoms=atoms_after)
        OUT["data"]["gate"] = [{"passed": r.passed, "reason": r.reason} for r in results]
        chk(
            "the_composed_capture_gate_passes_on_a_GOOD_capture",
            bool(final) and not gate_failed(results),
            {"verdicts": OUT["data"]["gate"]},
        )
    finally:
        # Restore in a finally: a run that leaves the scene's own UI switched off has mutated state
        # it was only borrowing, whether or not the assertions above passed.
        OUT["data"]["photobombersRestored"] = await set_photobombers(vam, atoms, on=True)

    # --- 5: the LOG leg -- the third of "screenshot + log + read-back" ------------------------
    # ORDER MATTERS. The clean-window assertion is made BEFORE the control is staged, because the
    # control's whole job is to put a fault in the log; grading them in one window would make the
    # first check fail by construction.
    # Liveness uses the WHOLE run (did VaM write anything at all); the FAULT check uses the
    # narrow window around the set. Two different questions, two different windows.
    ours = log_since(log_mark)
    faults = faults_in(log_since(log_mark_set))
    OUT["data"]["log"] = {
        "path": str(LOG_PATH),
        "linesDuringRun": len(ours),
        "faults": faults[:10],
    }
    chk(
        "VaMs_OWN_LOG_grew_during_the_run_so_it_is_the_LIVE_file",
        len(ours) > 0,
        {
            "lines": len(ours),
            "meaning": (
                "a stale or wrong log would read as zero new lines, and every fault check below "
                "would then pass by reading nothing"
            ),
        },
    )
    # DEMOTED FROM A GRADED CHECK TO DIAGNOSTIC DATA, and this is a demotion made AFTER it failed,
    # so the reasoning is on the record rather than the outcome.
    #
    # THE EVIDENCE: two runs, the same op, opposite verdicts. Run A passed. Run B caught
    # `BA.VARPackageManifest.RefreshManifestWithNewVARs` failing on `FM69.StraponPlus.1.var` --
    # BrowserAssist's ASYNCHRONOUS package-manifest refresh, which has nothing to do with a light's
    # intensity and simply landed inside the window that time. Narrowing the window (already done)
    # reduced that exposure without removing it, because the noise is async and unrelated.
    #
    # WHY NOT JUST FIX THE CLAIM: the honest version would be "no fault ATTRIBUTABLE to our op" --
    # but VaM never names our op in a fault, so that check could never fail, and a pass that could
    # not have failed is not evidence. Combined with the control below being unstageable, the log
    # simply CANNOT corroborate this op class on this install. Grading it would generate false
    # alarms, and a false alarm destroys the signal faster than no check at all.
    #
    # The scan still RUNS and every fault is recorded, so a future reader sees exactly what was in
    # the log; it is just not scored as a verdict on our op.
    OUT["data"]["log"]["faultsAreUnattributed"] = True
    OUT["data"]["log"]["note"] = (
        "faults here are NOT attributed to the op under test: VaM does not name our op in a "
        "fault, and third-party async faults (BrowserAssist's manifest refresh) land in the "
        "window nondeterministically. Recorded, not graded."
    )
    say(f"  log faults during the set (UNATTRIBUTED, not graded): {len(faults)}")

    # THE CONTROL. A pass on "no faults" is worth nothing unless a fault WOULD have been seen.
    person = next((a for a in atoms if str(a.get("type")) == "Person"), None)
    if person is None:
        OUT["data"]["logControl"] = {"staged": False, "why": "no Person atom to address"}
        say("log control NOT STAGEABLE: no Person in the scene")
    else:
        before_control = log_size()
        bogus = await vam.call(
            "wear_item",
            {"atom": str(person.get("id")), "item": BOGUS_ITEM},
            timeout=60.0,
        )
        await asyncio.sleep(2.0)  # the item lookup logs asynchronously
        control_lines = log_since(before_control)
        control_faults = faults_in(control_lines)
        # RECORD THE FIELDS THAT CARRY THE OUTCOME, not just the envelope. The first run logged
        # only `opOk: true` and I read that as "the op claims success for a fictional item" --
        # filed as P3-37, and WRONG. `wear_item` reports a miss in its CONTENT
        # (`status=item_not_found`, `worn=false`, plus a diagnostic naming gender/path/package as
        # the likely causes) and the published tool description tells agents to read exactly those.
        # An evidence file that shows only the envelope manufactures a defect that is not there.
        bogus_content = bogus.content if isinstance(bogus.content, dict) else {}
        OUT["data"]["logControl"] = {
            "staged": True,
            "opOk": bogus.ok,
            "opError": str(bogus.error)[:200],
            "status": bogus_content.get("status"),
            "worn": bogus_content.get("worn"),
            "failures": (bogus_content.get("failures") or [])[:3],
            "linesAfter": len(control_lines),
            "faults": control_faults[:5],
        }
        chk(
            "the_op_REPORTS_the_miss_in_its_CONTENT_even_though_the_envelope_is_ok",
            str(bogus_content.get("status")) == "item_not_found"
            and not _is_true(bogus_content.get("worn")),
            {
                "status": bogus_content.get("status"),
                "worn": bogus_content.get("worn"),
                "meaning": (
                    "the transport envelope is ok because the op RAN and produced a structured "
                    "answer; the answer itself says the item was not found. Reading only `ok` is "
                    "what made me file P3-37 against behaviour that is documented and tested"
                ),
            },
        )
        # NOT A GRADED CHECK -- a RECORDED FACT, because the expectation behind it turned out to
        # be false BY DESIGN and reading the code is what settled it. A bogus item never reaches
        # the point where VaM could complain: `WearItemCo` resolves the item against the Person's
        # own catalog, finds nothing, and returns `status=item_not_found` itself. So VaM logs
        # nothing, and NO bogus-item control can ever put a fault in the log for this op.
        #
        # Consequence, stated where it will be found: the "no VaM-side fault" check above has
        # UNPROVEN discriminating power for THIS op class. It is kept because it costs nothing and
        # would catch the "is missing" class of drop on ops that DO reach VaM -- but it is not
        # evidence that this particular op was fault-free, and it must not be read as such.
        OUT["data"]["logControlVerdict"] = {
            "stageable": False,
            "why": (
                "the bridge resolves the item against the Person's catalog and reports "
                "item_not_found itself, so VaM is never asked and never logs"
            ),
            "faultsSeen": control_faults[:5],
        }
        say("log control NOT STAGEABLE: the bridge catches the miss before VaM sees it")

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
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p1-17-distinctive-set-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
