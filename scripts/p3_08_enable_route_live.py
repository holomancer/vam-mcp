# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-08's last clause: stage a REAL catalog drop, then diagnose and repair it.

THE CLAUSE: "a broken scene is diagnosed + repaired (missing dep fetched/ENABLED via the guardrailed
Hub-install path + refresh + verify by effect)".

WHY IT COULD NOT BE RUN UNTIL NOW. `repair_scene` and its recovery have been built and live-proven
since P3-08, but only against a break the driver could actually CREATE -- and two staging attempts
failed for reasons that were facts about the tool rather than bugs:
  * removing a worn item does NOT stage a catalog drop. `VerifySceneContent` asks
    `FindDynamicItem(...) != null` -- is the item in the Person's CATALOG -- and an item that is
    catalogued but not worn is a different condition the check is right not to conflate;
  * `MeshedVR/default.json` declares clothing by BARE DISPLAY NAME, so nothing there is removable
    by address at all.
P3-25's `unregister_package` closes that gap: it drops the package from FileManager's index AND
rebuilds the Person's catalog, which is what makes the drop visible to the layer the check reads.

WHAT THIS RUN DOES **NOT** COVER, said plainly rather than implied: the FETCH half. A package that
is not installed is reported by the recovery as `package_not_installed` and deliberately not
downloaded -- network inside Unity's main thread would freeze VaM. Fetching is
`vam_core_install_package`, a separate IRREVERSIBLE hub tool gated on the scene actually referencing
the package (P2-21), and it is unit-proven there. This driver proves the ENABLE route.

PREDICTIONS, fixed before the first run:
  1. Baseline: the loaded scene diagnoses HEALTHY with zero missing items.
  2. After dropping one item's package, `diagnose_scene` reports that item MISSING -- the break
     actually registers, which is what every earlier attempt failed to achieve.
  3. `repair_scene` closes the gap, and the item is active again BY EFFECT: `package_status` says
     resolved+usable and `content-status` says active.
  4. A second diagnose returns to baseline, so the signal TRACKS the world rather than latching.
  REFUTING: if repair reports success while content-status still says inactive, the report is
  lying and that outranks every other result here.

HOW A NULL RESULT IS GRADED, decided in advance: if the drop does not make anything MISSING, the
staging failed again and the run is INVALID -- NOT-OBSERVED, not a pass. A repair of a scene that
was never broken proves nothing.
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

#: Its clothing is ADDRESSED (`Creator.Pack.1:/Custom/Clothing/...`), which the default scene's is
#: not -- that was run 1's finding and it is why this scene is named here.
SCENE = "Saves/scene/GothTrad.json"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-08] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append(
        {"check": name, "passed": bool(passed), "gradeable": True, "detail": detail}
    )
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def not_observed(name: str, why: str, detail: Any = "") -> None:
    """The condition never occurred: NOT a pass, and NOT a failure of the code under test."""
    OUT["checks"].append(
        {"check": name, "passed": False, "gradeable": False, "why": why, "detail": detail}
    )
    say("NOT-OBSERVED " + name + " -- " + why)


def declared_clothing() -> list[str]:
    """Addressed clothing ids the scene FILE declares, read straight off disk."""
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
                cid = str(row.get("id") or "")
                if ":/" in cid:
                    items.append(cid)
    return items


async def diagnose(vam: Any) -> dict[str, Any]:
    resp = await vam.call("diagnose_scene", {}, timeout=120.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    body["_ok"] = resp.ok
    return body


def missing_items(body: dict[str, Any]) -> list[str]:
    check = body.get("contentCheck") or {}
    return [str(m.get("item") or "") for m in (check.get("missing") or [])]


async def pkg_status(vam: Any, uid: str) -> dict[str, Any]:
    resp = await vam.call("package_status", {"package": uid}, timeout=30.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    rows = body.get("packages") or [{}]
    return rows[0] if rows else {}


async def item_active(vam: Any, person: str, item: str) -> bool:
    resp = await vam.call(
        "content-status",
        {"items": [{"atom": person, "item": item, "kind": "clothing"}]},
        timeout=30.0,
    )
    if not resp.ok or not isinstance(resp.content, dict):
        return False
    row = (resp.content.get("results") or [{}])[0]
    return _is_true(row.get("active"))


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
    say("VaM ready")

    declared = declared_clothing()
    OUT["data"]["declaredClothing"] = declared
    if not declared:
        chk("the_scene_declares_ADDRESSED_clothing_to_break", False, {"scene": SCENE})
        DONE.set()
        return
    chk("the_scene_declares_ADDRESSED_clothing_to_break", True, {"count": len(declared)})

    say(f"loading {SCENE}")
    await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)
    await asyncio.sleep(3.0)

    atoms = await vam.call("list_atoms", {"type": "Person"}, timeout=60.0)
    items = (atoms.content or {}).get("items") if atoms.ok else None
    if not items:
        chk("the_scene_loaded_a_Person", False, str(atoms.content)[:200])
        DONE.set()
        return
    person = items[0]["id"]
    chk("the_scene_loaded_a_Person", True, {"person": person})

    # --- 1. BASELINE -------------------------------------------------------------------------
    base = await diagnose(vam)
    base_missing = missing_items(base)
    OUT["data"]["baseline"] = {"missing": base_missing, "healthy": base.get("healthy")}
    say(f"baseline: missing={len(base_missing)} healthy={base.get('healthy')}")
    chk("the_loaded_scene_starts_with_NOTHING_missing", not base_missing, OUT["data"]["baseline"])

    # Break the item the scene actually rendered, not merely one it declared.
    target = ""
    for cid in declared:
        if await item_active(vam, person, cid):
            target = cid
            break
    if not target:
        not_observed(
            "an_ACTIVE_item_was_available_to_break",
            "no declared clothing is active, so there is nothing whose loss would register",
            {"declared": declared},
        )
        DONE.set()
        return
    pkg = target.split(":/", 1)[0]
    OUT["data"]["target"] = {"item": target, "package": pkg}
    say(f"target: {pkg}")

    restored = False
    try:
        # --- 2. STAGE THE BREAK ---------------------------------------------------------------
        before = await pkg_status(vam, pkg)
        drop = await vam.call(
            "unregister_package",
            {"package": pkg, "afterSec": "0", "atom": person},
            timeout=30.0,
        )
        OUT["data"]["drop"] = {"ok": drop.ok, "packageBefore": before}
        if not drop.ok:
            chk(
                "the_unregister_FIXTURE_is_armed_in_the_BepInEx_config",
                False,
                {"error": str(drop.error or "")[:200]},
            )
            DONE.set()
            return
        chk("the_unregister_FIXTURE_is_armed_in_the_BepInEx_config", True, {})
        await asyncio.sleep(3.0)

        after_drop = await pkg_status(vam, pkg)
        broken = await diagnose(vam)
        broken_missing = missing_items(broken)
        OUT["data"]["broken"] = {
            "packageAfterDrop": after_drop,
            "missing": broken_missing,
            "healthy": broken.get("healthy"),
        }
        say(f"after drop: missing={len(broken_missing)} healthy={broken.get('healthy')}")

        if target not in broken_missing:
            # THE STAGING FAILED AGAIN. A repair of a scene that was never broken proves nothing,
            # and this is exactly the outcome two earlier attempts produced.
            not_observed(
                "the_DROP_registers_as_a_MISSING_item_in_the_diagnosis",
                "the package was dropped but diagnose did not report the item missing",
                OUT["data"]["broken"],
            )
            not_observed(
                "REPAIR_closes_the_gap",
                "nothing was broken, so the repair had nothing to prove",
                {},
            )
            DONE.set()
            return
        chk("the_DROP_registers_as_a_MISSING_item_in_the_diagnosis", True, OUT["data"]["broken"])
        chk(
            "the_broken_scene_is_reported_UNHEALTHY",
            not _is_true(broken.get("healthy")),
            {"healthy": broken.get("healthy")},
        )

        # --- 3. REPAIR ------------------------------------------------------------------------
        rep = await vam.call("repair_scene", {"timeout": 180.0}, timeout=240.0)
        rep_body = rep.content if isinstance(rep.content, dict) else {}
        recovery = rep_body.get("recovery") or {}
        OUT["data"]["repair"] = {
            "ok": rep.ok,
            "attempted": recovery.get("attempted"),
            "recovered": recovery.get("recovered"),
            "packageNotInstalled": recovery.get("packageNotInstalled"),
            "complete": recovery.get("complete"),
            "items": recovery.get("items"),
        }
        say(f"repair: recovered={recovery.get('recovered')} complete={recovery.get('complete')}")
        await asyncio.sleep(3.0)

        # --- 4. VERIFY BY EFFECT, not from the repair's own report ----------------------------
        after_repair_pkg = await pkg_status(vam, pkg)
        active_again = await item_active(vam, person, target)
        healed = await diagnose(vam)
        healed_missing = missing_items(healed)
        OUT["data"]["afterRepair"] = {
            "packageStatus": after_repair_pkg,
            "itemActive": active_again,
            "missing": healed_missing,
            "healthy": healed.get("healthy"),
        }
        restored = _is_true(after_repair_pkg.get("usable"))
        say(f"after repair: active={active_again} missing={len(healed_missing)}")

        chk(
            "REPAIR_closes_the_gap",
            _is_true(recovery.get("complete")) and bool(rep.ok),
            OUT["data"]["repair"],
        )
        chk(
            "the_item_is_ACTIVE_again_BY_EFFECT_not_by_the_reports_say_so",
            active_again,
            OUT["data"]["afterRepair"],
        )
        chk(
            "a_second_diagnosis_returns_to_BASELINE_so_the_signal_TRACKS_the_world",
            target not in healed_missing,
            {"missing": healed_missing},
        )
    finally:
        # LEAVE THE INSTALL AS WE FOUND IT even if a check above failed.
        if not restored:
            say("cleanup: re-mounting the dropped package")
            await vam.call(
                "mount_package",
                {"package": OUT["data"].get("target", {}).get("package", "")},
                timeout=60.0,
            )
        final = await pkg_status(vam, OUT["data"].get("target", {}).get("package", ""))
        OUT["data"]["packageFinal"] = final
        chk("the_package_is_left_RESOLVED_and_USABLE", _is_true(final.get("usable")), final)

    OUT["ok"] = all(c["passed"] for c in OUT["checks"] if c.get("gradeable", True))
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
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-08-enable-route-2026-07-31.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        if not entry.get("gradeable", True):
            print("NOT-OBSERVED " + entry["check"] + " -- " + entry.get("why", ""), flush=True)
        else:
            print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
