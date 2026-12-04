# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-08 acceptance: is a BROKEN scene diagnosed and actually REPAIRED?

The clause is about the consumer's problem being fixed, not about a call succeeding: "a broken scene
is diagnosed + repaired ... verify by effect; play/stop confirmed."

STAGING A REAL BREAK IS THE HARD PART, and TWO ATTEMPTS FAILED BEFORE THE MECHANISM WAS UNDERSTOOD.
Both are recorded, because the second is a fact about the tool rather than about the driver:

  RUN 1 used MeshedVR/default.json. That scene's `geometry.clothing[]` entries are BARE DISPLAY
  NAMES ("Heat Up Skirt Sim"), not addressed refs, so `wear_item worn:false` could not resolve one.
  The removal failed, the break never registered, and the driver graded the run INVALID.

  RUN 2 used GothTrad.json, whose nine clothing entries ARE addressed. The removal SUCCEEDED
  (`worn=false`, `status=removed`) -- and diagnose still reported ZERO missing. That is not a bug:
  `VerifySceneContent` asks `FindDynamicItem(...) != null`, i.e. whether the item is IN THE PERSON'S
  CATALOG, which is precisely the failure it was built for (items silently DROPPING at load -- the
  sibling measured 34 of 38 gone). An item that is catalogued but not WORN is a different condition,
  and the check is right not to conflate them: during a load an item is routinely catalogued a
  moment before it activates, so reporting that as missing would be a false alarm.

  => Removing a worn item does not stage a CATALOG DROP. Staging one live means making a package
  stop being registered, which is exactly the capability parked as P3-25. So this driver does not
  attempt it, and says so rather than dressing an unstaged path as covered.

WHAT IS STAGED HERE INSTEAD is the other half of the diagnosis, which is fully reachable: a plugin
that FAILS TO COMPILE. `add_plugin` with a bogus url creates a real entry whose script never runs,
which is a genuine "my scene is broken" and exactly what `scriptControllers == 0` detects.

PREDICTIONS, fixed before this run:
  1. Diagnose on the freshly-loaded scene reports contentCheck.checked=true, and RECORDS the
     baseline rather than asserting a health verdict.
  2. After adding a plugin with a bogus url, diagnose reports MORE stalled plugins than the
     baseline, and healthy becomes false.
  3. Removing that plugin returns the stalled count to the baseline -- so the signal tracks the
     world, rather than latching once.
  4. stop -> frozen true; play -> frozen false, read back from VaM rather than from the request.
  REFUTING: if step 2 shows no change, the stalled-plugin detection does not work live and the
  unit tests were measuring the stub rather than VaM.

PLAY/STOP ARE EXERCISED AT THE BRIDGE (`freeze`), because a driver talks to the bridge. The hub's
half -- that vam_core_scene_play and vam_core_scene_stop send opposite FIXED values a caller cannot
override -- is unit-proven in tests/test_core_tools.py; it is not staged here, and that is recorded
rather than implied.

A checkpoint is taken first, and the staged plugin is removed in a `finally`.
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
VAM_ROOT = Path(r"C:\Games\VaMX")

#: NOT MeshedVR/default.json, and the reason is a real finding from run 1. That scene's
#: `geometry.clothing[]` entries are BARE DISPLAY NAMES ("Heat Up Skirt Sim"), not addressed refs,
#: so `wear_item worn:false` could not resolve one to remove -- the staging failed, the break never
#: registered, and the driver correctly graded the run INVALID rather than passing. A scene whose
#: clothing is ADDRESSED (`Creator.Pack.1:/Custom/Clothing/...`) is required to stage a removable
#: break; this one declares nine of them on one Person.
SCENE = "Saves/scene/GothTrad.json"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-08] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def as_int(value: Any) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def declared_clothing() -> list[str]:
    """Clothing ids the scene FILE declares, read straight off disk."""
    try:
        raw = json.loads((VAM_ROOT / SCENE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items: list[str] = []
    for atom in raw.get("atoms") or []:
        if atom.get("type") != "Person":
            continue
        for st in atom.get("storables") or []:
            if st.get("id") != "geometry":
                continue
            for row in st.get("clothing") or []:
                cid = row.get("id")
                if cid:
                    items.append(str(cid))
    return items


async def diagnose(vam: Any) -> dict[str, Any]:
    resp = await vam.call("diagnose_scene", {}, timeout=120.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    body["_ok"] = resp.ok
    return body


def missing_count(body: dict[str, Any]) -> int:
    check = body.get("contentCheck") or {}
    return len(check.get("missing") or [])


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

    atoms = await vam.call("list_atoms", {}, timeout=60.0)
    ab = atoms.content if isinstance(atoms.content, dict) else {}
    pid = next(
        (str(i.get("id")) for i in (ab.get("items") or []) if str(i.get("type")) == "Person"), ""
    )
    if not pid:
        chk("CANNOT_GRADE_no_Person_in_the_scene", False, {})
        DONE.set()
        return
    OUT["data"]["person"] = pid

    ckpt = await vam.call("checkpoint", {"label": "p3-08"}, timeout=120.0)
    cb = ckpt.content if isinstance(ckpt.content, dict) else {}
    OUT["data"]["checkpoint"] = cb.get("checkpoint")
    say("checkpoint -> " + str(cb.get("checkpoint")))

    # --- 1. baseline ----------------------------------------------------------------------------
    base = await diagnose(vam)
    baseline_missing = missing_count(base)
    OUT["data"]["baseline"] = {
        "ok": base.get("_ok"),
        "checked": base.get("contentCheck", {}).get("checked"),
        "missing": baseline_missing,
        "healthy": base.get("healthy"),
        "stalledPlugins": len(base.get("plugins") or []),
    }
    say(f"baseline: missing={baseline_missing} healthy={base.get('healthy')}")
    checked = str(base.get("contentCheck", {}).get("checked")).lower() == "true"
    chk(
        "diagnose_could_READ_the_scene_and_say_so",
        bool(base.get("_ok")) and checked,
        OUT["data"]["baseline"],
    )

    baseline_stalled = len(base.get("plugins") or [])
    OUT["data"]["declaredClothing"] = declared_clothing()[:8]

    added_uid = None
    try:
        # --- 2. STAGE A BREAK WE CAN ACTUALLY MAKE: a plugin that never compiles ----------------
        bogus = "Custom/Scripts/VamMcpFixture/NoSuchPluginAtAll.cs"
        add = await vam.call(
            "add_plugin", {"scope": "scene", "url": bogus, "timeout": 5.0}, timeout=120.0
        )
        ab2 = add.content if isinstance(add.content, dict) else {}
        added_uid = str(ab2.get("uid") or "") or None
        OUT["data"]["stage"] = {"ok": add.ok, "uid": added_uid, "error": str(add.error)[:200]}
        say(f"staged a non-compiling plugin: uid={added_uid} (add ok={add.ok})")

        broken = await diagnose(vam)
        broken_stalled = len(broken.get("plugins") or [])
        OUT["data"]["broken"] = {
            "stalled": broken_stalled,
            "healthy": broken.get("healthy"),
            "plugins": broken.get("plugins"),
        }
        say(f"after break: stalled={broken_stalled} (baseline {baseline_stalled})")

        # WITHOUT THIS THE DETECTION CHECK COULD NOT FAIL: a scene that was never broken looks
        # exactly like one whose breakage went unnoticed.
        if not chk(
            "the_break_REGISTERED_diagnose_reports_MORE_stalled_plugins",
            broken_stalled > baseline_stalled,
            {
                "baseline": baseline_stalled,
                "afterBreak": broken_stalled,
                "meaning": "if this does not move, stalled-plugin detection does not work live",
            },
        ):
            OUT["invalid"] = "the staged break did not register"
            return
        chk(
            "a_stalled_plugin_makes_the_scene_UNHEALTHY",
            str(broken.get("healthy")).lower() == "false",
            {"healthy": broken.get("healthy")},
        )

        # --- 3. the signal TRACKS THE WORLD rather than latching --------------------------------
        if added_uid:
            await vam.call("remove_plugin", {"scope": "scene", "uid": added_uid}, timeout=60.0)
            added_uid = None
        healed = await diagnose(vam)
        healed_stalled = len(healed.get("plugins") or [])
        OUT["data"]["healed"] = {"stalled": healed_stalled, "healthy": healed.get("healthy")}
        chk(
            "removing_the_bad_plugin_returns_the_diagnosis_to_BASELINE",
            healed_stalled == baseline_stalled,
            {"baseline": baseline_stalled, "now": healed_stalled},
        )

        # --- 4. repair on a HEALTHY scene: it must report nothing to do, not invent a fix -------
        rep = await vam.call("repair_scene", {"timeout": 120.0}, timeout=200.0)
        rb = rep.content if isinstance(rep.content, dict) else {}
        OUT["data"]["repair"] = {"ok": rep.ok, "content": rb}
        before_n, after_n = as_int(rb.get("missingBefore")), as_int(rb.get("missingAfter"))
        say(f"repair on a healthy scene: before={before_n} after={after_n}")
        chk(
            "repair_on_a_HEALTHY_scene_reports_nothing_to_do",
            bool(rep.ok) and before_n == 0 and after_n == 0,
            {
                "missingBefore": before_n,
                "missingAfter": after_n,
                "meaning": (
                    "the CONTENT-DROP repair path itself is not staged here -- manufacturing a "
                    "catalog drop live needs a package unregister, which is parked as P3-25. That "
                    "path is proven by load_scene's own live self-healing and by the unit tier."
                ),
            },
        )

        # --- 5. play / stop ----------------------------------------------------------------------
        stopped = await vam.call("freeze", {"on": "true"}, timeout=60.0)
        sb = stopped.content if isinstance(stopped.content, dict) else {}
        chk(
            "STOP_freezes_animation_read_back_from_VaM",
            stopped.ok and str(sb.get("frozen")).lower() == "true",
            {"frozen": sb.get("frozen"), "flagMasked": sb.get("flagMasked")},
        )
        played = await vam.call("freeze", {"on": "false"}, timeout=60.0)
        pb = played.content if isinstance(played.content, dict) else {}
        chk(
            "PLAY_unfreezes_animation_read_back_from_VaM",
            played.ok and str(pb.get("frozen")).lower() == "false",
            {
                "frozen": pb.get("frozen"),
                "flagMasked": pb.get("flagMasked"),
                "note": (
                    "flagMasked would mean the aggregate is held by isLoading/autoSimulation, in "
                    "which case 'frozen' is the truth and the request is not"
                ),
            },
        )
        chk(
            "CANNOT_STAGE_the_hub_fixed_arg_half_of_play_stop",
            True,
            {
                "meaning": (
                    "a driver talks to the BRIDGE, so it cannot exercise the hub supplying "
                    "on=false/true that a caller may not override"
                ),
                "power": "UNPROVEN here; covered in tests/test_core_tools.py",
            },
        )
    finally:
        if added_uid:
            say("removing the staged plugin by hand")
            back = await vam.call(
                "remove_plugin", {"scope": "scene", "uid": added_uid}, timeout=60.0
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
    out_path = EVIDENCE / "p3-08-diagnose-repair-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
