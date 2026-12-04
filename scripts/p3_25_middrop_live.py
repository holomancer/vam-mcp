# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-25: stage a catalog drop WHILE `wear_item` is holding, and see whether the retry rescues it.

THE GAP THIS CLOSES. `wear_item` holds an item for a few seconds and RETRIES if the package drops
out of VaM's catalog mid-hold. Both halves are proven separately -- the re-mount ran live in P3-16,
the detection is offline-proven and mutation-checked -- but the two COMBINED have never run against
real VaM, because four live sessions produced zero spontaneous drops. An untested rescue path is a
rescue path that may not work, and this one stands between a caller and the failure that made P3-06
flaky for five runs.

WHY IT NEEDED A NEW OP. The op queue holds the single VaM lane for the duration of an op, so a drop
issued as a second hub call cannot interleave with the hold -- by design, and that design is right.
`unregister_package` therefore ACKS IMMEDIATELY and fires from the plugin's OWN coroutine, inside
VaM, while wear_item is still holding. It is gated behind `testing.allowUnregisterPackage` and is
never an MCP tool.

PREDICTIONS, fixed before the first run:
  1. With the flag ARMED, the scheduled drop lands mid-hold and `wear_item` reports
     `droppedAfterApply=true` -- the DETECTION half firing against real VaM for the first time.
  2. The retry then re-mounts and the final status is "worn" -- the RESCUE half, combined.
  3. `package_status` confirms the package is resolved and usable again afterwards, so the recovery
     is verified BY EFFECT rather than from the report's own say-so.
  REFUTING: if the drop lands and the item ends NOT worn, the retry does not work and P3-06's
  flakiness has no rescue -- which is a far more useful result than another clean run.

HOW A NULL RESULT IS GRADED, decided in advance: if the drop never lands inside the hold window
(timing is a race by nature), that is NOT OBSERVED rather than a pass. The run would have failed to
create the condition, exactly as spike B once did, and saying so beats reporting a wear that was
never in danger.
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

PKG = "AmineKunai.Vanel_Dress.1"
ITEM = PKG + ":/Custom/Clothing/Female/AmineKunai/Amine Vanel Dress/Amine Vanel Dress.vam"

#: SWEEP THE DELAY RATHER THAN GUESS IT. Run 1 fired at a flat +1.5s and staged NOTHING: every wear
#: completed in ONE attempt with the package still intact, and the drop landed AFTER the call
#: returned (packageAfter resolved=false, droppedAfterApply=false). So the hold is shorter than
#: assumed on the happy path, and a single delay is a guess dressed as a setting. These bracket the
#: early part of the call; the run records each wear's DURATION so the next attempt can aim rather
#: than sweep again.
DROP_DELAYS = [0.15, 0.3, 0.6, 1.0]

TRIALS = len(DROP_DELAYS)

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}, "trials": []}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-25] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append(
        {"check": name, "passed": bool(passed), "gradeable": True, "detail": detail}
    )
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def not_observed(name: str, why: str, detail: Any = "") -> None:
    """The condition never occurred. NOT a pass and NOT a failure of the code under test."""
    OUT["checks"].append(
        {"check": name, "passed": False, "gradeable": False, "why": why, "detail": detail}
    )
    say("NOT-OBSERVED " + name + " -- " + why)


def slim(content: Any) -> dict[str, Any]:
    if not isinstance(content, dict):
        return {"raw": str(content)[:200]}
    keys = (
        "status",
        "worn",
        "registered",
        "droppedAfterApply",
        "entriesBeforeRecovery",
        "entryCount",
        "attempts",
        "recoveryAttempted",
        "recoveryPath",
        "recoveryPathSource",
        "recoveryError",
        "recovered",
        "registrationRestored",
        "failures",
    )
    return {k: content.get(k) for k in keys if content.get(k) is not None}


async def pkg_status(vam: Any, uid: str) -> dict[str, Any]:
    resp = await vam.call("package_status", {"package": uid}, timeout=30.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    rows = body.get("packages") or [{}]
    return rows[0] if rows else {}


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

    atoms = await vam.call("list_atoms", {"type": "Person"}, timeout=30.0)
    items = (atoms.content or {}).get("items") if atoms.ok else None
    if not items:
        # VaM's default startup scene has no Person, and requiring the operator to load one first
        # would make the driver depend on scene state it can create itself in one call.
        say("no Person in the scene -- adding one")
        add = await vam.call("add_atom", {"type": "Person", "id": "P325Subject"}, timeout=180.0)
        add_body = add.content if isinstance(add.content, dict) else {}
        created = str(add_body.get("created") or "")
        if not created:
            chk("a_Person_is_available_to_dress", False, str(add.content)[:300])
            DONE.set()
            return
        await asyncio.sleep(3.0)
        items = [{"id": created}]
    person = items[0]["id"]
    chk("a_Person_is_available_to_dress", True, {"person": person})

    # THE FIXTURE MUST BE ARMED, and a refusal here is a setup problem rather than a result. Saying
    # so beats running four trials that could never have staged anything.
    probe = await vam.call(
        "unregister_package", {"package": PKG, "afterSec": "0", "atom": person}, timeout=30.0
    )
    OUT["data"]["armProbe"] = {"ok": probe.ok, "error": str(probe.error or "")[:200]}
    if not probe.ok:
        chk(
            "the_unregister_FIXTURE_is_armed_in_the_BepInEx_config",
            False,
            OUT["data"]["armProbe"],
        )
        DONE.set()
        return
    chk("the_unregister_FIXTURE_is_armed_in_the_BepInEx_config", True, {})
    await asyncio.sleep(1.0)

    dropped_any = False
    worn_after_drop = 0
    drops = 0

    for i in range(TRIALS):
        # Start from a known state: package present and item not worn.
        await vam.call("mount_package", {"package": PKG}, timeout=60.0)
        await vam.call(
            "wear_item",
            {"atom": person, "item": ITEM, "package": PKG, "kind": "clothing", "worn": False},
            timeout=120.0,
        )
        await asyncio.sleep(1.0)
        before = await pkg_status(vam, PKG)

        delay = DROP_DELAYS[i]
        say(f"trial {i}: scheduling drop at +{delay}s, then wearing")
        sched = await vam.call(
            "unregister_package",
            # SCOPED to the Person under test: a rebuild of every Person in the scene would make an
            # observed drop harder to attribute to this staging rather than to a side effect.
            {"package": PKG, "afterSec": str(delay), "atom": person},
            timeout=30.0,
        )
        t0 = time.monotonic()
        wear = await vam.call(
            "wear_item",
            {"atom": person, "item": ITEM, "package": PKG, "kind": "clothing", "worn": True},
            timeout=180.0,
        )
        wear_sec = time.monotonic() - t0
        report = slim(wear.content)
        after = await pkg_status(vam, PKG)

        row = {
            "trial": i,
            "dropAfterSec": delay,
            "wearSeconds": round(wear_sec, 3),
            "scheduled": bool(sched.ok),
            "packageBefore": before,
            "wear": report,
            "wearOk": bool(wear.ok),
            "packageAfter": after,
        }
        OUT["trials"].append(row)
        drop_seen = _is_true(report.get("droppedAfterApply"))
        if drop_seen:
            drops += 1
            dropped_any = True
            if str(report.get("status", "")).lower() == "worn":
                worn_after_drop += 1
        say(
            f"trial {i}: delay={delay}s wear={wear_sec:.2f}s dropped={drop_seen} "
            f"status={report.get('status')} recovery={report.get('recoveryAttempted')} "
            f"usableAfter={after.get('usable')}"
        )
        await asyncio.sleep(1.0)

    OUT["data"]["summary"] = {
        "trials": TRIALS,
        "delaysTried": DROP_DELAYS,
        "wearSeconds": [r.get("wearSeconds") for r in OUT["trials"]],
        "dropsObserved": drops,
        "wornDespiteDrop": worn_after_drop,
    }

    if not dropped_any:
        not_observed(
            "a_mid_hold_DROP_was_staged",
            "the scheduled drop never landed inside the hold window",
            OUT["data"]["summary"],
        )
        not_observed(
            "the_RETRY_rescued_the_wear",
            "no drop occurred, so the rescue path was never entered",
            OUT["data"]["summary"],
        )
    else:
        chk("a_mid_hold_DROP_was_staged", True, OUT["data"]["summary"])
        chk(
            "the_RETRY_rescued_the_wear_EVERY_time_the_drop_landed",
            worn_after_drop == drops,
            OUT["data"]["summary"],
        )

    # BY EFFECT, not from the report: leave the package usable, and prove it.
    await vam.call("mount_package", {"package": PKG}, timeout=60.0)
    final = await pkg_status(vam, PKG)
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
        await asyncio.wait_for(DONE.wait(), 900.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-25-middrop-2026-07-31.json"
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
