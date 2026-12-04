# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-33's last open clause: does a stored golden baseline survive a VaM RESTART?

WHAT IS ALREADY ESTABLISHED. Within one session a static subject renders byte-identically: the
static floor measured EXACTLY 0.0 across six pairs, a recapture minutes later scored 0.0 (inside its
zero-width band), and the same light change scored 0.0610 (outside). That is the whole reason golden
diffs were ruled viable for static baselines. But every one of those readings came from a SINGLE VaM
process. A golden that only holds while the game stays open is a much narrower thing than a golden.

THE BASELINE UNDER TEST was written by `p3_33_static_golden.py` in an EARLIER VaM process
(`Saves/vammcp_golden/static.json`, captured 2026-07-28T19:59Z, 3200 samples, floor all zeros ->
band 0.0). VaM has been stopped and restarted several times since. Nothing here re-captures it.

PREDICTION, fixed before the run:
    A frozen inanimate prop is deterministic across restarts, so the recapture is byte-identical to
    the stored samples and scores 0.0 -- inside its zero-width band.
    REFUTING: any non-zero diff means a stored golden does NOT survive a restart. That would close
    P3-02's golden clause far more narrowly than the within-session result suggested -- golden diffs
    would be a within-session regression tool only -- and it would need saying plainly rather than
    softening the earlier claim.

THIS RUN CAN BE INVALID RATHER THAN FAILED, and the difference matters. The comparison is only
meaningful if the scene, the prop and the framing are REPRODUCED. So each of those is checked as a
PRECONDITION against what the baseline run used, and a mismatch is reported as INVALID -- a golden
compared against a differently-composed shot proves nothing about restarts.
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

from live_capture import (  # noqa: E402
    capture,
    freeze,
)
from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.acceptance import (  # noqa: E402
    black_frame_guard,
    golden_check,
    image_difference,
)
from vam_mcp.core_tools import CoreDispatcher  # noqa: E402
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.golden import derive_golden_tolerance, load_baseline  # noqa: E402
from vam_mcp.op_queue import SerialOpQueue  # noqa: E402
from vam_mcp.policy import PolicyEngine  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/MeshedVR/default.json"
SHOT_DIR = "Saves/vammcp_shots"
GOLDEN_PATH = VAM_ROOT / "Saves" / "vammcp_golden" / "static.json"
PROP_TYPE = "Cube"
PROP_ID = "McpStaticProp"
#: Must match `p3_33_static_golden.py` exactly -- a different framing is a different picture.
PROP_FRAME_EXTENT_M = 0.3
FRAME_MARGIN = 2.2
#: Bound on the settle loop. Exceeding it means the scene never settles -- a reportable
#: observation, not something to wait harder for.
MAX_SETTLE_CAPTURES = 8

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-33r] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def invalid(reason: str, detail: Any) -> None:
    """Grade the run INVALID: the comparison could not be set up, so it proves nothing."""
    OUT["invalid"] = {"reason": reason, "detail": detail}
    say("INVALID: " + reason)


def kw() -> dict[str, Any]:
    return {"out": OUT["data"], "vam_root": VAM_ROOT, "shot_dir": SHOT_DIR, "say": say}


def around(point: Any, spread: float) -> list[Any]:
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


async def run(vam: Any) -> None:
    baseline = load_baseline(GOLDEN_PATH)
    if baseline is None:
        invalid("no usable stored baseline", {"path": str(GOLDEN_PATH)})
        DONE.set()
        return
    band = derive_golden_tolerance(baseline.floor_diffs, instrument_verified=True)
    OUT["data"]["baseline"] = {
        "path": str(GOLDEN_PATH),
        "capturedUtc": baseline.captured_utc,
        "scene": baseline.scene,
        "label": baseline.label,
        "samples": len(baseline.samples),
        "floorDiffs": baseline.floor_diffs,
        "band": band,
    }
    say(f"baseline: {len(baseline.samples)} samples from {baseline.captured_utc}, band={band}")
    if band is None:
        invalid("the stored floor yields no usable band", {"floor": baseline.floor_diffs})
        DONE.set()
        return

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
        invalid("no Person in the reloaded scene", {})
        DONE.set()
        return
    head = person.get("headPosition") or person.get("position")
    OUT["data"]["head"] = head

    added = False
    # Bound BEFORE the try so the finally can always restore it -- a NameError-guarded restore
    # is a restore that silently does not happen.
    was_frozen = False
    try:
        # Reproduce the baseline run's composition, in the same order.
        queue = SerialOpQueue()
        queue.start()
        try:
            disp = CoreDispatcher(transport=vam, queue=queue, policy=PolicyEngine(), now=time.time)
            rig = await disp.add_light_rig("live", "p3-33r", {"aim": head})
            OUT["data"]["lightRig"] = {"ok": rig.ok, "error": str(rig.error)[:200]}
        finally:
            await queue.aclose()

        before = await freeze(vam, None, say=say)
        was_frozen = _is_true(before.get("frozen"))
        await freeze(vam, True, say=say)

        add = await vam.call(
            "add_atom", {"type": PROP_TYPE, "id": PROP_ID, "position": head}, timeout=120.0
        )
        add_content = add.content if isinstance(add.content, dict) else {}
        if not add.ok:
            invalid("the prop could not be created", {"error": str(add.error)[:300]})
            return
        added = True
        prop_uid = str(add_content.get("created") or PROP_ID)
        prop_point = add_content.get("position")
        OUT["data"]["propPosition"] = prop_point

        await vam.call("set_atom_state", {"atom": person.get("id"), "on": "false"}, timeout=30.0)

        framed = await vam.call(
            "camera",
            {
                "mode": "frame",
                "lookAt": prop_point,
                "subjects": [prop_uid],
                "keyPoints": around(prop_point, PROP_FRAME_EXTENT_M),
                "margin": FRAME_MARGIN,
            },
            timeout=120.0,
        )
        framing = framed.content if isinstance(framed.content, dict) else {}
        OUT["data"]["framing"] = framing

        # PRECONDITIONS. A golden compared against a differently-composed shot proves nothing about
        # restarts, so these decide INVALID-vs-graded before any pixel is looked at.
        # SETTLE ON A STABILITY CONDITION, not on a warm-up count.
        #
        # Attempt 1 used NO warm-up and measured a within-session diff of 0.0035 -- the same
        # magnitude as the cross-restart number, so the comparison was not like-for-like and the run
        # was INVALID for a reason that was mine. Attempt 2 applied the baseline run's fixed warm-up
        # of 2 and got 1.3393e-05 for BOTH the cross-restart and the within-session diff --
        # identical to sixteen digits, which is only possible if the stored baseline and this
        # session's control were the SAME image and the measurement shot was the odd one out. A
        # fixed count was still landing mid-settle.
        #
        # So: capture until two consecutive shots are EXACTLY equal, then compare that one, and
        # report how many it took so a scene that never settles is visible rather than absorbed.
        settled: list[float] = []
        prev: list[float] = []
        attempts = 0
        for attempts in range(1, MAX_SETTLE_CAPTURES + 1):
            shot_n = await capture(vam, f"restart_s{attempts}", **kw())
            if prev and len(prev) == len(shot_n) and image_difference(prev, shot_n) == 0.0:
                settled = shot_n
                break
            prev = shot_n
        OUT["data"]["settle"] = {"captures": attempts, "settled": bool(settled)}
        say(f"settled after {attempts} captures: {bool(settled)}")
        if not settled:
            invalid(
                "the composition never produced two identical consecutive captures",
                {"captures": attempts},
            )
            return
        shot = settled
        lit = black_frame_guard(shot)
        OUT["data"]["frameLit"] = {"passed": lit.passed, "reason": lit.reason}
        if not lit.passed:
            invalid("the recomposed frame is blank", {"reason": lit.reason})
            return
        if len(shot) != len(baseline.samples):
            invalid(
                "the capture has a different sample count than the baseline",
                {"now": len(shot), "baseline": len(baseline.samples)},
            )
            return
        if int(framing.get("visibleKeyPoints") or 0) < 1:
            invalid("the prop is not in frame", {"framing": framing})
            return

        # --- THE CONTROL, without which the headline number is unattributable ---------------
        # A non-zero cross-restart diff only implicates the RESTART if this exact composition is
        # deterministic WITHIN this session. Two back-to-back captures, nothing else touched.
        control = await capture(vam, "restart_control", **kw())
        within = image_difference(shot, control) if control and len(control) == len(shot) else None
        OUT["data"]["withinSessionControl"] = {"diff": within, "samples": len(control)}
        say(f"within-session control diff = {within}")
        chk(
            "the_same_composition_is_DETERMINISTIC_within_this_session",
            within is not None and within == 0.0,
            {
                "diff": within,
                "meaning": (
                    "if this is non-zero the composition is not deterministic at all and the "
                    "cross-restart number cannot be blamed on the restart"
                ),
            },
        )

        # --- THE ONE QUESTION -------------------------------------------------------------
        verdict = golden_check(shot, baseline.samples, tolerance=band)
        OUT["data"]["restartComparison"] = {
            "passed": verdict.passed,
            "reason": verdict.reason,
            "score": verdict.score,
            "band": band,
        }
        chk(
            "a_stored_baseline_still_MATCHES_after_a_VaM_RESTART",
            verdict.passed,
            {
                "score": verdict.score,
                "band": band,
                "baselineCapturedUtc": baseline.captured_utc,
                "meaning": (
                    "PASS: a golden survives a restart and is a real regression artifact. "
                    "FAIL: golden diffs are a WITHIN-SESSION tool only, and P3-02's clause closes "
                    "far more narrowly than the within-session result suggested"
                ),
            },
        )
    finally:
        await vam.call("set_atom_state", {"atom": person.get("id"), "on": "true"}, timeout=30.0)
        if added:
            rm = await vam.call("remove_atom", {"atom": PROP_ID}, timeout=60.0)
            OUT["data"]["removed"] = {"ok": rm.ok}
        OUT["data"]["freezeRestored"] = await freeze(vam, was_frozen, say=say)

    OUT["ok"] = bool(OUT["checks"]) and all(c["passed"] for c in OUT["checks"])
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

    (VAM_ROOT / SHOT_DIR).mkdir(parents=True, exist_ok=True)
    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-33-golden-restart-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    if OUT.get("invalid"):
        print("INVALID: " + str(OUT["invalid"]["reason"]), flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
