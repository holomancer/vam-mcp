# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-33: is a golden diff viable against a VaM Person, and what makes it so?

THE MEASUREMENT THAT FORCED THIS. Two captures of an UNTOUCHED scene differ by 0.0286 -- above the
0.02 `DEFAULT_GOLDEN_TOLERANCE`. A golden comparison would therefore report a regression on a scene
nobody touched. Lowering the constant to fit is the forbidden move, so the question is WHY it moves.

THE KNOWN ANSWER, obtained offline from an INDEPENDENT decoder before writing this driver: a
per-pixel breakdown of those same two captures put **100% of the difference on SUBJECT pixels**
(mean |diff| 14.46) while BACKGROUND pixels were essentially perfectly stable (mean 0.0028, max 11
of 255). The capture path is not noisy. The Person is: she breathes, blinks, and her hair sims.

So this measures ONE variable -- VaM's own animation freeze -- with everything else held constant:
same scene, same framing, same lighting, same capture path, back-to-back.

PREDICTION, fixed before the run:
  Frozen, the unchanged-scene diff collapses toward the background's ~0.003 and lands well under
  0.02, while the distinctive light change stays far above it.
  REFUTING: the frozen floor stays above 0.02 -> `SetFreezeAnimation` does not stop hair/cloth sim
  or morph-driven breathing, stillness is not reachable this way, and the golden band must instead
  be DERIVED from the measured floor (k stated in advance) and recorded as a DECISION.

REPORTED AS A DISTRIBUTION, not a single reading. One pair is one sample; the earlier 0.0286 could
have been a lucky or unlucky draw. Every pairwise diff among N captures is reported for each
condition, so the two conditions are compared as populations.

THE BAND, and its SECOND prediction, also fixed before running. `GOLDEN_BAND_K` and the refusal
rules live in `vam_mcp/golden.py` and were written before any of these numbers existed:
  A recapture of the same untouched scene sits INSIDE the band derived from that scene's own floor,
  while the 8.0-intensity change falls OUTSIDE it.
  REFUTING (either half): a recapture outside its own band -> the floor is not stationary and a
  stored golden is not viable at all, which closes P3-02's golden clause as WONT-DO rather than
  leaving it open. A change INSIDE the band -> the band is so wide it certifies nothing.

This run WRITES the baseline `phase1_exit.py` reads, so the store gains a writer and a reader in the
same change -- the golden branch of `golden_capture_gate` had never executed in any run before now.

NOT COVERED: whether a stored golden survives a VaM RESTART. This run recaptures minutes later
within one session; a cold-start comparison is a different question and is not answered here.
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

from live_capture import (  # noqa: E402  (EXTRACTED, so both drivers measure identically)
    capture as _capture,
)
from live_capture import (  # noqa: E402
    freeze as _freeze,
)
from live_capture import (  # noqa: E402
    noise_floor as _noise_floor,
)
from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.acceptance import (  # noqa: E402
    DEFAULT_GOLDEN_TOLERANCE,
    golden_check,
    image_difference,
)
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
LIGHT_ATOM = "3PointLightSetup/LightFrontLeft"
DISTINCTIVE_INTENSITY = 8.0
#: Where THIS driver's baseline lands. It was originally `phase1_exit.json` so the store would gain
#: a writer and a reader together -- but that was the WRONG FILE: this composition is a frozen
#: Person head close-up, and `phase1_exit` shoots something else entirely. Live, `phase1_exit`
#: loaded this baseline as its own golden and would have compared against another shot had the
#: identity check not refused it. A baseline is addressed by PATH, so the path must be per
#: COMPOSITION, not per consumer.
GOLDEN_PATH = VAM_ROOT / "Saves" / "vammcp_golden" / "person_closeup.json"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-33] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def _kw() -> dict[str, Any]:
    return {"out": OUT["data"], "vam_root": VAM_ROOT, "shot_dir": SHOT_DIR, "say": say}


async def capture(vam: Any, label: str) -> list[float]:
    return await _capture(vam, label, **_kw())


async def noise_floor(vam: Any, tag: str) -> dict[str, Any]:
    return await _noise_floor(vam, tag, **_kw())


async def freeze(vam: Any, on: bool | None) -> Any:
    return await _freeze(vam, on, say=say)


async def frame_subject(vam: Any) -> tuple[list[Any], dict[str, Any] | None]:
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    atoms = list(content.get("items") or [])
    person = next((a for a in atoms if str(a.get("type")) == "Person"), None)
    if person is None:
        return atoms, None
    head = person.get("headPosition") or person.get("position")
    framed = await vam.call(
        "camera",
        {
            "mode": "frame",
            "lookAt": head,
            "subjects": [person.get("id")],
            "keyPoints": [p for p in (head,) if p],
            "margin": 2.2,
        },
        timeout=120.0,
    )
    framing = framed.content if isinstance(framed.content, dict) else None
    OUT["data"]["framing"] = framing
    say(f"framed {person.get('id')}: visible {(framing or {}).get('visibleKeyPoints')}")
    return atoms, framing


async def set_intensity(vam: Any, value: float) -> Any:
    resp = await vam.call(
        "set_param",
        {"atom": LIGHT_ATOM, "storable": "Light", "param": "intensity", "value": value},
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

    original = await vam.call(
        "get_param", {"atom": LIGHT_ATOM, "storable": "Light", "param": "intensity"}, timeout=30.0
    )
    original_intensity = original.content if original.ok else None
    OUT["data"]["originalIntensity"] = original_intensity

    atoms, framing = await frame_subject(vam)
    person = next((a for a in atoms if str(a.get("type")) == "Person"), {})
    aim = person.get("headPosition") or person.get("position") or {"x": 0, "y": 1.5, "z": 0}

    # Light through the PUBLISHED composite, so the condition matches the acceptance harness's.
    queue = SerialOpQueue()
    queue.start()
    try:
        disp = CoreDispatcher(transport=vam, queue=queue, policy=PolicyEngine(), now=time.time)
        rig = await disp.add_light_rig("live", "p3-33", {"aim": aim})
        OUT["data"]["lightRig"] = {"ok": rig.ok, "error": str(rig.error)[:200]}
    finally:
        await queue.aclose()

    # The caller's freeze state is READ before anything touches it, so the restore below puts back
    # what was actually there rather than a guessed default.
    before = await freeze(vam, None)
    was_frozen = _is_true(before.get("frozen"))
    OUT["data"]["freezeWasOnBefore"] = was_frozen

    try:
        # --- CONDITION A: unfrozen (the status quo that measured 0.0286) --------------------
        await freeze(vam, False)
        await asyncio.sleep(2.0)
        unfrozen = await noise_floor(vam, "unfrozen")

        # --- CONDITION B: frozen. ONLY the freeze changes. ----------------------------------
        state = await freeze(vam, True)
        chk(
            "the_freeze_op_READS_BACK_as_frozen",
            _is_true(state.get("frozen")),
            {
                "reply": state,
                "meaning": "a setter that silently refuses looks like one that worked",
            },
        )
        await asyncio.sleep(2.0)
        frozen = await noise_floor(vam, "frozen")

        # --- the comparison, ordinal first -------------------------------------------------
        chk(
            "freezing_LOWERS_the_unchanged_scene_noise_floor",
            bool(frozen["max"] is not None and unfrozen["max"] is not None)
            and frozen["max"] < unfrozen["max"],
            {
                "unfrozen": {"mean": unfrozen["mean"], "max": unfrozen["max"]},
                "frozen": {"mean": frozen["mean"], "max": frozen["max"]},
                "meaning": "if it does not drop, freezing is not the variable that matters",
            },
        )
        # --- and the DECISION criterion, stated in the task before the run ------------------
        chk(
            "the_FROZEN_floor_fits_under_the_EXISTING_golden_tolerance",
            bool(frozen["max"] is not None) and frozen["max"] < DEFAULT_GOLDEN_TOLERANCE,
            {
                "frozenMax": frozen["max"],
                "tolerance": DEFAULT_GOLDEN_TOLERANCE,
                "meaning": (
                    "PASS: a golden diff is viable on a frozen subject with the constant "
                    "UNCHANGED. FAIL: stillness is not reachable this way and the band must be "
                    "derived from the measured floor instead"
                ),
            },
        )

        # --- the change must still be detectable WHILE FROZEN -------------------------------
        base = await capture(vam, "frozen_base")
        await set_intensity(vam, DISTINCTIVE_INTENSITY)
        changed = await capture(vam, "frozen_changed")
        moved = (
            image_difference(base, changed)
            if base and changed and len(base) == len(changed)
            else 0.0
        )
        OUT["data"]["frozenChangeDiff"] = moved
        chk(
            "a_REAL_change_still_registers_far_above_the_frozen_floor",
            bool(frozen["max"] is not None) and moved > DEFAULT_GOLDEN_TOLERANCE,
            {
                "changeDiff": moved,
                "frozenMax": frozen["max"],
                "separation": (moved / frozen["max"]) if frozen.get("max") else None,
                "meaning": "a floor low enough to be useless would also hide the change",
            },
        )
        # --- THE BAND, applied both ways against a STORED baseline --------------------------
        # `derive_golden_tolerance` and the store are new; this is their FIRST caller, and the
        # point of building them together. k and the refusal rules were fixed in golden.py before
        # any of these numbers existed.
        if original_intensity is not None:
            await set_intensity(vam, float(original_intensity))
        band = derive_golden_tolerance(frozen["diffs"])
        OUT["data"]["derivedBand"] = {"band": band, "k": GOLDEN_BAND_K, "floorMax": frozen["max"]}
        if band is None:
            chk(
                "CANNOT_GRADE_the_floor_would_not_yield_a_usable_band",
                False,
                {"floor": frozen, "meaning": "a band was refused, so nothing can be certified"},
            )
        else:
            baseline_samples = await capture(vam, "baseline")
            save_baseline(
                GOLDEN_PATH,
                GoldenBaseline(
                    samples=baseline_samples,
                    floor_diffs=list(frozen["diffs"]),
                    captured_utc=datetime.now(UTC).isoformat(),
                    scene=SCENE,
                    label="frozen-head-closeup",
                ),
            )
            stored = load_baseline(GOLDEN_PATH)
            chk(
                "the_saved_baseline_LOADS_BACK_with_its_floor",
                stored is not None
                and len(stored.samples) == len(baseline_samples)
                and derive_golden_tolerance(stored.floor_diffs) is not None,
                {
                    "path": str(GOLDEN_PATH),
                    "samples": len(stored.samples) if stored else 0,
                    "bandFromStoredFloor": derive_golden_tolerance(stored.floor_diffs)
                    if stored
                    else None,
                },
            )

            # INSIDE: a recapture of the same untouched scene must sit within its own band.
            recap = await capture(vam, "recapture")
            inside = golden_check(recap, baseline_samples, tolerance=band)
            OUT["data"]["recaptureVsBaseline"] = {
                "passed": inside.passed,
                "reason": inside.reason,
                "score": inside.score,
            }
            chk(
                "a_RECAPTURE_sits_INSIDE_the_derived_band",
                inside.passed,
                {
                    "score": inside.score,
                    "band": band,
                    "meaning": "if its own scene falls outside, a stored golden is not viable",
                },
            )

            # OUTSIDE: the distinctive change must break the same band, or the band is useless.
            await set_intensity(vam, DISTINCTIVE_INTENSITY)
            changed_shot = await capture(vam, "band_changed")
            outside = golden_check(changed_shot, baseline_samples, tolerance=band)
            if original_intensity is not None:
                await set_intensity(vam, float(original_intensity))
            OUT["data"]["changeVsBaseline"] = {
                "passed": outside.passed,
                "reason": outside.reason,
                "score": outside.score,
            }
            chk(
                "a_REAL_change_falls_OUTSIDE_the_derived_band",
                not outside.passed,
                {
                    "score": outside.score,
                    "band": band,
                    "margin": (outside.score / band) if outside.score else None,
                    "meaning": "a band that admits a 9x light change certifies nothing",
                },
            )
    finally:
        # Restore the freeze state the caller had. A run that leaves VaM frozen has broken the
        # user's session, whether or not its assertions passed.
        restored = await freeze(vam, was_frozen)
        OUT["data"]["freezeRestored"] = restored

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
    out_path = EVIDENCE / "p3-33-noise-floor-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
