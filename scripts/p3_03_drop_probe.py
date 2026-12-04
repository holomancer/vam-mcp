# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Does a PACKAGE REFRESH cause on-demand content to disappear? A paired, within-session test.

THE OPEN QUESTION. Across three P3-06 runs an item loaded and then vanished within seconds, and the
only correlate was a VPB package scan advancing in the background. Three observations is not an
experiment, and the scan was never the manipulated variable -- so the mechanism stayed a hypothesis.

THE INSTRUMENT. `FileManager.lastPackageRefreshTime` is a public property that `Refresh()` sets as
its FINAL act (IL-confirmed), and `Refresh()` is the thing that unregisters every package outside
AddonPackages -- which is exactly what an on-demand mount is. So the cause is directly observable
rather than inferred: read it before and after a wear and see whether a refresh landed IN THAT
WINDOW. `ping` now reports it.

THE DESIGN, and why it is paired rather than a 2x2. A VPB scan cannot be started on demand, so
"scan on/off" is not assignable. But a scan runs early in a session and finishes, so repeating the
SAME wear on the SAME item across one session sweeps the condition naturally, and every trial is
self-controlled: each one records whether the refresh clock moved during its own window. The
prediction, stated before running: an item survives EXACTLY when no refresh landed during its trial.
If drops occur with a still clock, or survivals occur across a moved clock, the hypothesis is dead.

Threshold-free: the statistic is a 2x2 count of (refresh moved) x (item survived). No bar to tune.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.errors import _is_true
from vam_mcp.transport import TransportError

VAM_ROOT = Path(r"C:\Games\VaMX")
EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"

PKG = "AmineKunai.Vanel_Dress.1"
ITEM = PKG + ":/Custom/Clothing/Female/AmineKunai/Amine Vanel Dress/Amine Vanel Dress.vam"
PERSON = "Mia"

#: Trials, and the gap between them. Enough to span a startup scan finishing.
TRIALS = 4
GAP_SECONDS = 10.0
#: How long after the wear to re-check. The observed drops happened within seconds.
SETTLE_SECONDS = 6.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


async def refresh_stamp(vam: Any) -> str:
    resp = await vam.call("ping", {}, timeout=15.0)
    if resp.ok and isinstance(resp.content, dict):
        return str(resp.content.get("lastPackageRefreshUtc", ""))
    return ""


async def is_worn(vam: Any) -> bool:
    """The Person's OWN catalog -- independent of whatever wear_item reported."""
    resp = await vam.call(
        "content-status",
        {"items": [{"atom": PERSON, "item": ITEM, "kind": "clothing"}]},
        timeout=20.0,
    )
    if not resp.ok or not isinstance(resp.content, dict):
        return False
    row = (resp.content.get("results") or [{}])[0]
    return _is_true(row.get("found")) and _is_true(row.get("active"))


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

    stamp0 = await refresh_stamp(vam)
    OUT["data"]["firstRefreshStamp"] = stamp0
    if not chk("the_refresh_clock_is_readable", bool(stamp0), {"stamp": stamp0}):
        DONE.set()
        return

    rows: list[dict[str, Any]] = []
    for i in range(TRIALS):
        before_stamp = await refresh_stamp(vam)
        # Take it OFF first, so every trial starts from the same state and each one is a real wear
        # rather than a no-op on an already-worn item.
        removal = await vam.call(
            "wear_item",
            {"atom": PERSON, "item": ITEM, "kind": "clothing", "worn": False, "timeout": 20},
            timeout=60.0,
        )
        # CAPTURED THIS TIME. The previous probe threw the removal's response away, so when the
        # package turned out to be UNREGISTERED by the next trial there was nothing to say what had
        # unregistered it. Still unknown; this is how it becomes knowable.
        removed = removal.content if removal.ok and isinstance(removal.content, dict) else {}
        resp = await vam.call(
            "wear_item",
            {"atom": PERSON, "item": ITEM, "kind": "clothing", "timeout": 30},
            timeout=90.0,
        )
        reported = resp.content if resp.ok and isinstance(resp.content, dict) else {}
        mid_stamp = await refresh_stamp(vam)
        await asyncio.sleep(SETTLE_SECONDS)
        survived = await is_worn(vam)
        after_stamp = await refresh_stamp(vam)

        rows.append(
            {
                "trial": i,
                "removeStatus": removed.get("status"),
                "removeRegistered": removed.get("registered"),
                "removeEntryCount": removed.get("entryCount"),
                "removeRecoveryAttempted": removed.get("recoveryAttempted"),
                "removeRecoveryError": removed.get("recoveryError"),
                "removeFailures": removed.get("failures"),
                "reportedWorn": _is_true(reported.get("worn")),
                "reportedStatus": reported.get("status"),
                "reverified": reported.get("reverified"),
                # The MOUNT diagnostics. The first run recorded only the verdict, so when trials
                # started failing with item_not_found there was nothing to say WHY the recovery had
                # not rescued them -- the question the next run has to answer.
                "registered": reported.get("registered"),
                "usedVpb": reported.get("usedVpb"),
                "entriesBeforeRecovery": reported.get("entriesBeforeRecovery"),
                "entryCount": reported.get("entryCount"),
                "recoveryAttempted": reported.get("recoveryAttempted"),
                "recoveryError": reported.get("recoveryError"),
                "recoveryPath": reported.get("recoveryPath"),
                "rounds": reported.get("rounds"),
                "failures": reported.get("failures"),
                "survived": survived,
                "refreshBefore": before_stamp,
                "refreshMid": mid_stamp,
                "refreshAfter": after_stamp,
                "refreshMovedDuringTrial": after_stamp != before_stamp,
            }
        )
        OUT["data"]["rows"] = rows
        if i < TRIALS - 1:
            await asyncio.sleep(GAP_SECONDS)

    moved_died = [r for r in rows if r["refreshMovedDuringTrial"] and not r["survived"]]
    moved_lived = [r for r in rows if r["refreshMovedDuringTrial"] and r["survived"]]
    still_died = [r for r in rows if not r["refreshMovedDuringTrial"] and not r["survived"]]
    still_lived = [r for r in rows if not r["refreshMovedDuringTrial"] and r["survived"]]
    table = {
        "refreshMoved_itemDied": len(moved_died),
        "refreshMoved_itemSurvived": len(moved_lived),
        "refreshStill_itemDied": len(still_died),
        "refreshStill_itemSurvived": len(still_lived),
    }
    OUT["data"]["contingency"] = table

    # Did the condition vary at all? Without both kinds of trial there is nothing to compare, and
    # the run is INCONCLUSIVE rather than supportive -- say so instead of reading a one-sided table
    # as a result.
    varied = (len(moved_died) + len(moved_lived)) > 0 and (len(still_died) + len(still_lived)) > 0
    chk("the_condition_actually_VARIED_across_trials", varied, table)

    # The prediction, made before the run: survival happens exactly when no refresh landed.
    chk(
        "an_item_survives_EXACTLY_when_no_refresh_landed_during_its_trial",
        varied and len(moved_lived) == 0 and len(still_died) == 0,
        table,
    )
    # And the honest counter-check: a drop with a STILL clock would refute the mechanism outright.
    chk(
        "no_item_died_while_the_refresh_clock_stood_still",
        len(still_died) == 0,
        {"counterExamples": [r["trial"] for r in still_died]},
    )

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    async def handler(vam: Any) -> None:
        try:
            await run(vam)
        except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
            import traceback

            OUT["error"] = f"{type(exc).__name__}: {exc}"
            OUT["traceback"] = traceback.format_exc()[-1500:]
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    print("[p3-03-drop] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 1800.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-03-drop-mechanism-2026-07-27.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:4000], flush=True)
    print(f"[p3-03-drop] evidence -> {out_path}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
