# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-08's FETCH half: a scene whose dependency is NOT INSTALLED, diagnosed, fetched, repaired.

THE CLAUSE: "a broken scene is diagnosed + repaired (missing dep FETCHED/enabled via the guardrailed
Hub-install path + refresh + verify by effect)". The ENABLE half is proven
(`p3_08_enable_route_live.py`, 10/10). This is the other half, and it has never run as ONE flow.

WHY IT IS A COMPOSITION RATHER THAN A MISSING FEATURE. `RecoverMissingContent` deliberately does
NOT download: an absent package is reported `package_not_installed` and left alone, because an HTTP
fetch on Unity's main thread would freeze the whole application. Fetching lives in the HUB, and this
driver calls the guardrailed lane (`install_package` -> `authorize_install`) as P2-07's driver does.

WHAT THIS DOES NOT COVER, stated rather than implied: the MCP tool `vam_core_install_package` wraps
this lane in one call that adds the local-file option and a package refresh (pre-launch spec
section 4 removed its licence, scene-reference and deny-list rules). That wrapper is unit-proven in
tests/test_install_tool.py and tests/test_simple_installs.py and is NOT exercised here. This proves
the LANE inside a real repair flow.

HOW THE BREAK IS STAGED, and why it is done with VaM CLOSED. The package is MOVED ASIDE before
launch rather than deleted, so VaM starts with it genuinely absent -- no file-locking fight with a
running game over a .var it has open, and the user's original bytes are restored afterwards by the
caller, not by this driver.

PREDICTIONS, fixed before the first run:
  1. With the package absent, `diagnose_scene` reports its items MISSING.
  2. `repair_scene` reports `package_not_installed` for them -- it refuses to invent content, which
     is the behaviour that makes the fetch necessary rather than optional.
  3. The guardrailed lane downloads it, size-verified against the API declaration.
  4. After ONE batched refresh, `repair_scene` recovers, and the item is active BY EFFECT
     (`content-status`), with `package_status` resolved+usable.
  REFUTING: if step 2 reports anything else -- a plain failure, or a silent success -- the recovery
  is not distinguishing "you do not have this" from "we could not put it back", and that
  distinction is the whole reason the fetch route exists.

HOW A NULL RESULT IS GRADED, decided in advance: if the staging does not produce
`package_not_installed`, the run is NOT-OBSERVED rather than passed. A fetch that repaired a scene
which was never missing anything proves nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.hub_install import consent_opener, install_package, query_package  # noqa: E402
from vam_mcp.install_guard import InstallLedger  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
ADDON = VAM_ROOT / "AddonPackages"

SCENE = "Saves/scene/GothTrad.json"

#: OBSERVED, not guessed: the Hub serves exactly the version this scene references, 576 KB, CC BY.
#: Four of the scene's nine addressed clothing items come from it, so the break is unmistakable.
PACKAGE = "BooMoon.Piercings.2"
HUB_NAME = "BooMoon.Piercings.latest"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-08f] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append(
        {"check": name, "passed": bool(passed), "gradeable": True, "detail": detail}
    )
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def not_observed(name: str, why: str, detail: Any = "") -> None:
    OUT["checks"].append(
        {"check": name, "passed": False, "gradeable": False, "why": why, "detail": detail}
    )
    say("NOT-OBSERVED " + name + " -- " + why)


async def diagnose(vam: Any) -> dict[str, Any]:
    resp = await vam.call("diagnose_scene", {}, timeout=120.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    body["_ok"] = resp.ok
    return body


def missing_from(body: dict[str, Any], pkg: str) -> list[str]:
    check = body.get("contentCheck") or {}
    return [
        str(m.get("item") or "")
        for m in (check.get("missing") or [])
        if str(m.get("item") or "").startswith(pkg + ":/")
    ]


#: DELIBERATELY SMALL. Run 1 timed out because `RecoverMissingContent` passes the WHOLE timeout to
#: EACH missing item's mount: 4 absent items x 240s is ~16 min, so the argument bounds a STEP and
#: not the OPERATION. Recorded as a defect; here the driver keeps its own run bounded.
REPAIR_TIMEOUT = 20.0


async def repair(vam: Any) -> dict[str, Any]:
    resp = await vam.call("repair_scene", {"timeout": REPAIR_TIMEOUT}, timeout=300.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    rec = body.get("recovery") or {}
    rec["_ok"] = resp.ok
    return rec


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


def outcomes_for(rec: dict[str, Any], pkg: str) -> list[str]:
    out = []
    for row in rec.get("items") or []:
        if str(row.get("item") or "").startswith(pkg + ":/"):
            out.append(str(row.get("outcome") or ""))
    return out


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

    target = ADDON / (PACKAGE + ".var")
    OUT["data"]["packageFilePresentAtStart"] = target.exists()
    if target.exists():
        chk(
            "the_package_was_MOVED_ASIDE_before_launch_so_the_break_is_real",
            False,
            {"path": str(target)},
        )
        DONE.set()
        return
    chk("the_package_was_MOVED_ASIDE_before_launch_so_the_break_is_real", True, {})

    # SKIP THE LOAD when the scene is already up. Run 1 proved load_scene cannot return in time on
    # a scene with several absent items (same per-item timeout multiplication), and re-loading adds
    # nothing this driver is testing -- the break is the ABSENT PACKAGE, not the load path.
    if os.environ.get("P308_SKIP_LOAD") != "1":
        say(f"loading {SCENE}")
        await vam.call("load_scene", {"path": SCENE, "timeout": 60.0}, timeout=300.0)
        await asyncio.sleep(3.0)
    else:
        say("skipping load_scene -- the scene is already loaded")

    atoms = await vam.call("list_atoms", {"type": "Person"}, timeout=60.0)
    items = (atoms.content or {}).get("items") if atoms.ok else None
    if not items:
        chk("the_scene_loaded_a_Person", False, str(atoms.content)[:200])
        DONE.set()
        return
    person = items[0]["id"]
    chk("the_scene_loaded_a_Person", True, {"person": person})

    # --- 1. the break is VISIBLE -------------------------------------------------------------
    broken = await diagnose(vam)
    gone = missing_from(broken, PACKAGE)
    OUT["data"]["broken"] = {"missingFromPackage": gone, "healthy": broken.get("healthy")}
    say(f"diagnose: {len(gone)} item(s) missing from {PACKAGE}")
    if not gone:
        not_observed(
            "the_ABSENT_package_shows_up_as_MISSING_items",
            "the scene did not report the absent package's items as missing",
            OUT["data"]["broken"],
        )
        DONE.set()
        return
    chk("the_ABSENT_package_shows_up_as_MISSING_items", True, OUT["data"]["broken"])

    # --- 2. repair REFUSES to invent content, and says WHY ------------------------------------
    first = await repair(vam)
    first_outcomes = outcomes_for(first, PACKAGE)
    OUT["data"]["repairBeforeFetch"] = {
        "outcomes": first_outcomes,
        "packageNotInstalled": first.get("packageNotInstalled"),
        "complete": first.get("complete"),
    }
    say(f"repair (pre-fetch): outcomes={sorted(set(first_outcomes))}")
    if "package_not_installed" not in first_outcomes:
        not_observed(
            "repair_reports_PACKAGE_NOT_INSTALLED_rather_than_a_vague_failure",
            "the recovery did not distinguish 'you do not have this' from 'could not put it back'",
            OUT["data"]["repairBeforeFetch"],
        )
        DONE.set()
        return
    chk(
        "repair_reports_PACKAGE_NOT_INSTALLED_rather_than_a_vague_failure",
        True,
        OUT["data"]["repairBeforeFetch"],
    )

    # --- 3. FETCH through the guardrailed lane ------------------------------------------------
    opener = consent_opener()
    hub_pkg = query_package(HUB_NAME, opener=opener)
    if hub_pkg is None:
        chk("the_Hub_knows_this_package", False, {"package": HUB_NAME})
        DONE.set()
        return
    chk(
        "the_Hub_knows_this_package",
        True,
        {"filename": hub_pkg.filename, "size": hub_pkg.file_size},
    )

    ledger = InstallLedger()
    installed = install_package(
        hub_pkg,
        addon_dir=ADDON,
        opener=opener,
        ledger=ledger,
    )
    OUT["data"]["install"] = {
        "installed": installed.installed,
        "bytes": installed.downloaded_bytes,
        "declared": hub_pkg.file_size,
        "path": installed.path,
    }
    say(f"fetch: installed={installed.installed} bytes={installed.downloaded_bytes}")
    chk(
        "the_guardrailed_lane_FETCHED_it_at_the_DECLARED_size",
        installed.installed and installed.downloaded_bytes == hub_pkg.file_size,
        OUT["data"]["install"],
    )

    # --- 4. ONE batched refresh, then repair AGAIN --------------------------------------------
    ref = await vam.call("refresh_packages", {}, timeout=180.0)
    OUT["data"]["refresh"] = ref.content if isinstance(ref.content, dict) else {}
    await asyncio.sleep(2.0)

    second = await repair(vam)
    second_outcomes = outcomes_for(second, PACKAGE)
    await asyncio.sleep(3.0)

    after_pkg = await pkg_status(vam, PACKAGE)
    active = await item_active(vam, person, gone[0])
    healed = await diagnose(vam)
    still_gone = missing_from(healed, PACKAGE)
    OUT["data"]["afterFetch"] = {
        "outcomes": second_outcomes,
        "recovered": second.get("recovered"),
        "packageStatus": after_pkg,
        "itemActive": active,
        "stillMissing": still_gone,
    }
    say(f"repair (post-fetch): outcomes={sorted(set(second_outcomes))} active={active}")

    chk(
        "after_the_FETCH_the_repair_RECOVERS_the_items",
        bool(second_outcomes) and all(o == "recovered" for o in second_outcomes),
        OUT["data"]["afterFetch"],
    )
    chk(
        "the_item_is_ACTIVE_BY_EFFECT_not_by_the_reports_say_so",
        active,
        {"item": gone[0], "packageStatus": after_pkg},
    )
    chk(
        "a_second_diagnosis_shows_NOTHING_still_missing_from_that_package",
        not still_gone,
        {"stillMissing": still_gone},
    )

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
    out_path = EVIDENCE / "p3-08-fetch-route-2026-07-31.json"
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
