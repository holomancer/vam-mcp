# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-36 acceptance: does a checkpoint actually roll the scene BACK?

The clause is specific: "a distinctive, deliberately-reversible change is made, checkpointed BEFORE
and restored AFTER, and the restore is confirmed BY EFFECT (read-back of the changed value AND a
capture), not by a `restored=true` flag. Both directions: a restore with no checkpoint must REFUSE
rather than silently no-op."

So this driver does exactly that, and both halves of "by effect":

    checkpoint -> make a DISTINCTIVE change (scale the Person up, which is unmissable in a frame)
    -> CONFIRM it took (read-back + a capture that differs)
    -> restore -> read back AND capture again

THE MIDDLE CONFIRMATION IS LOAD-BEARING. Without proving the change landed, a restore that did
nothing would read identically to a perfect one, and the final check could not fail -- the same
defect that made run 1 of P3-05 useless and the same reason P3-15's round-trip confirms the move
before restoring.

WHY SCALE. It is a single float with a large, whole-body visual consequence, so one number and one
image measure the same event -- and it is trivially reversible, which the clause asks for. A
clothing or preset change would drag in asset streaming and make a slow restore look like a failed
one.

PREDICTIONS, fixed before the first run:
  1. The checkpoint reports a path under Saves/vam_mcp/checkpoints and the file exists.
  2. After restore, the scaled parameter is back to its original value, AND the frame is much closer
     to the pre-change capture than the scaled one was. Both, because either alone is weaker: the
     value could be restored while the render lags, or the frame could coincidentally match.
  3. Restoring a checkpoint that does not exist REFUSES and changes nothing.
  4. Restoring a path outside the checkpoint directory REFUSES -- restore must not become a second
     unscoped scene-load.
  REFUTING: if the value returns but the frame does not, `restore` is reloading state without the
  scene catching up, and reporting success would be premature. If neither returns, the restore did
  nothing and `ok` was an empty flag.

A restore RELOADS THE SCENE, so it is slow by nature; the driver reuses load_scene's settle gate via
the bridge and does not add a delay of its own.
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

from live_capture import capture, noise_floor  # noqa: E402
from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.acceptance import image_difference  # noqa: E402
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/MeshedVR/default.json"
SHOT_DIR = "Saves/claude_mcp_shots/p3_36"
CHECKPOINT_DIR = "Saves/vam_mcp/checkpoints"

PROBE_STORABLE = "rescaleObject"
PROBE_PARAM = "scale"
#: Big enough to be unmissable in a frame; still a legal scale.
SCALED_TO = 1.6

SAME_VALUE = 1e-4

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-36] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def read_scale(vam: Any, atom: str) -> float | None:
    resp = await vam.call(
        "get_param", {"atom": atom, "storable": PROBE_STORABLE, "param": PROBE_PARAM}, timeout=30.0
    )
    return as_float(resp.content) if resp.ok else None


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
    OUT["data"]["person"] = pid

    original = await read_scale(vam, pid)
    if original is None:
        chk("CANNOT_GRADE_the_probe_parameter_is_unreadable", False, {})
        DONE.set()
        return
    OUT["data"]["originalScale"] = original
    say(f"original {PROBE_STORABLE}.{PROBE_PARAM} = {original}")

    kw = {"out": OUT, "vam_root": VAM_ROOT, "shot_dir": SHOT_DIR, "say": say}
    restored_by_hand = False
    try:
        # --- the refusals, BEFORE anything is changed -------------------------------------------
        missing = await vam.call(
            "restore",
            {"checkpoint": CHECKPOINT_DIR + "/nope_20260101_000000_000.json"},
            timeout=120.0,
        )
        chk(
            "restoring_a_MISSING_checkpoint_REFUSES_rather_than_no_opping",
            not missing.ok and "Nothing was changed" in str(missing.error),
            {"error": str(missing.error)[:250]},
        )
        outside = await vam.call("restore", {"checkpoint": SCENE}, timeout=120.0)
        chk(
            "restoring_a_path_OUTSIDE_the_checkpoint_dir_REFUSES",
            not outside.ok and "not a checkpoint this tool wrote" in str(outside.error),
            {"error": str(outside.error)[:250]},
        )

        # --- 1. baseline capture + checkpoint ----------------------------------------------------
        floor = await noise_floor(vam, "before", **kw)
        before = await capture(vam, "ref_before", **kw)

        ckpt = await vam.call("checkpoint", {"label": "p3-36"}, timeout=120.0)
        body = ckpt.content if isinstance(ckpt.content, dict) else {}
        OUT["data"]["checkpoint"] = body
        rel = str(body.get("checkpoint") or "")
        say(f"checkpoint -> {rel} ({body.get('bytes')} bytes, {body.get('atoms')} atoms)")
        if not chk(
            "the_checkpoint_FILE_exists_on_disk",
            ckpt.ok and rel.startswith(CHECKPOINT_DIR + "/") and (VAM_ROOT / rel).exists(),
            {"reported": rel, "error": str(ckpt.error)[:200]},
        ):
            return
        if body.get("droppedStorables"):
            # Not a failure: it is the documented partial-undo case, and it must be VISIBLE.
            say("NOTE dropped storables: " + str(body.get("droppedStorables"))[:200])

        # --- 2. the distinctive, reversible change ----------------------------------------------
        await vam.call(
            "set_param",
            {"atom": pid, "storable": PROBE_STORABLE, "param": PROBE_PARAM, "value": SCALED_TO},
            timeout=30.0,
        )
        restored_by_hand = True
        await asyncio.sleep(3.0)
        scaled_value = await read_scale(vam, pid)
        scaled_shot = await capture(vam, "ref_scaled", **kw)
        change_diff = image_difference(before, scaled_shot)
        OUT["data"]["scaledValue"] = scaled_value
        OUT["data"]["diffBeforeToScaled"] = change_diff
        OUT["data"]["floorMax"] = floor["max"]
        say(f"scaled: value={scaled_value}, diff={change_diff:.5f}, floor {floor['max']:.5f}")

        # WITHOUT THIS THE FINAL CHECK COULD NOT FAIL: a change that never happened restores
        # perfectly by definition.
        if not chk(
            "the_change_DEMONSTRABLY_took_in_BOTH_value_and_frame",
            scaled_value is not None
            and abs(scaled_value - original) > SAME_VALUE
            and change_diff > floor["max"] * 2.0,
            {
                "original": original,
                "scaled": scaled_value,
                "frameDiff": change_diff,
                "floorMax": floor["max"],
            },
        ):
            return

        # --- 3. restore, and verify BY EFFECT ----------------------------------------------------
        rst = await vam.call("restore", {"checkpoint": rel}, timeout=400.0)
        OUT["data"]["restore"] = {"ok": rst.ok, "error": str(rst.error)[:250]}
        if not chk("the_restore_call_was_accepted", rst.ok, OUT["data"]["restore"]):
            return

        final_value = await read_scale(vam, pid)
        final_shot = await capture(vam, "ref_restored", **kw)
        back_diff = image_difference(before, final_shot)
        OUT["data"]["finalValue"] = final_value
        OUT["data"]["diffBeforeToRestored"] = back_diff
        say(f"restored: value={final_value}, frame-vs-before diff={back_diff:.5f}")

        value_back = final_value is not None and abs(final_value - original) <= SAME_VALUE
        if value_back:
            restored_by_hand = False
        chk(
            "the_VALUE_came_back_after_the_restore",
            value_back,
            {"original": original, "final": final_value, "tolerance": SAME_VALUE},
        )
        # The clause asks for a CAPTURE as well as a read-back, and they answer different questions:
        # the value could be restored while the render lags behind it.
        chk(
            "the_FRAME_came_back_too_closer_to_before_than_the_changed_frame_was",
            back_diff < change_diff / 2.0,
            {
                "diffBeforeToRestored": back_diff,
                "diffBeforeToScaled": change_diff,
                "meaning": (
                    "a value restored without the scene catching up would leave this near the "
                    "changed frame's distance"
                ),
            },
        )
    finally:
        if restored_by_hand:
            say("restore did not take -- putting the parameter back by hand")
            back = await vam.call(
                "set_param",
                {"atom": pid, "storable": PROBE_STORABLE, "param": PROBE_PARAM, "value": original},
                timeout=30.0,
            )
            OUT["data"]["manualRestore"] = {"ok": back.ok}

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
        await asyncio.wait_for(DONE.wait(), 1800.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-36-checkpoint-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
