# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-23: does remove-then-re-wear hold up, and does the RECOVERY PATH ever actually run?

Two questions, and only the first has been answered before. The last run wore the item 4 of 4 times
(up from 1 of 4), so the user-visible defect is fixed. But every wear reported
`recoveryAttempted=false`: the package stayed registered the whole session, so the recovery -- the
thing that was fixed -- never executed in the wear path. A run where the bug cannot occur cannot
verify the fix for it, which is why P3-23 is still open despite a green result.

WHAT IS NEW HERE. `RebuildPackageEntries` now reports `recoveryPathSource`
(registration | vpb | remembered), so when recovery DOES fire we can finally tell whether the
remembered-path fallback did the work or was simply never needed -- previously a success looked
identical either way. Trial 1 of the last run showed `removeRegistered=false` with recovery
attempted, so the condition occurs naturally at roughly 1 in 4; this run takes 12 trials so it has a
real chance to appear rather than relying on luck at n=4.

THE PREDICTION, fixed before running:
  PRIMARY   -- 12 of 12 re-wears report status "worn". REFUTING CASE: any `item_not_found` means the
               P3-23 fix is incomplete, and that outranks everything else here.
  SECONDARY -- in at least one trial the recovery fires (`recoveryAttempted=true`) during a
               REMOVE or a WEAR, and reports a `recoveryPathSource`.

HOW A NULL RESULT WILL BE GRADED, decided in advance so it cannot be talked up afterwards: if the
recovery never fires in 12 trials, the secondary question is **NOT OBSERVED**, not "passed". The
run would then have re-confirmed the behaviour while again failing to exercise the fix, and P3-23
stays open. That is a real outcome, not a failure of the code under test, so it is reported as a
finding rather than graded as a failing check.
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

EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"

PKG = "AmineKunai.Vanel_Dress.1"
ITEM = PKG + ":/Custom/Clothing/Female/AmineKunai/Amine Vanel Dress/Amine Vanel Dress.vam"

TRIALS = 12
SETTLE_SECONDS = 3.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-23] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


def slim(content: Any) -> dict[str, Any]:
    """The recovery-relevant fields, kept whatever the outcome -- a report trimmed to the success
    fields is how the first P3-06 run lost the evidence that explained it."""
    if not isinstance(content, dict):
        return {"raw": str(content)[:200]}
    keys = (
        "status",
        "worn",
        "registered",
        "entriesBeforeRecovery",
        "entryCount",
        "recoveryAttempted",
        "recoveryPath",
        "recoveryPathSource",
        "recoveryError",
        "recovered",
        "registrationRestored",
        "failures",
    )
    return {k: content.get(k) for k in keys if content.get(k) is not None}


async def wear(vam: Any, person: str, worn: bool) -> dict[str, Any]:
    resp = await vam.call(
        "wear_item",
        {"atom": person, "item": ITEM, "package": PKG, "kind": "clothing", "worn": worn},
        timeout=120.0,
    )
    out = slim(resp.content)
    out["ok"] = resp.ok
    if resp.error:
        out["error"] = str(resp.error)[:200]
    return out


async def is_worn(vam: Any, person: str) -> bool:
    resp = await vam.call(
        "content-status",
        {"items": [{"atom": person, "item": ITEM, "kind": "clothing"}]},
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

    atoms = await vam.call("list_atoms", {"type": "Person"}, timeout=30.0)
    items = (atoms.content or {}).get("items") if atoms.ok else None
    if not items:
        chk("scene_has_a_person", False, str(atoms.content)[:200])
        return
    person = items[0]["id"]
    chk("scene_has_a_person", True, {"person": person})

    rows: list[dict[str, Any]] = []
    for i in range(TRIALS):
        say(f"trial {i}: wear")
        w = await wear(vam, person, True)
        await asyncio.sleep(SETTLE_SECONDS)
        worn_seen = await is_worn(vam, person)

        say(f"trial {i}: remove")
        r = await wear(vam, person, False)
        await asyncio.sleep(1.0)

        rows.append(
            {
                "trial": i,
                "wear": w,
                "wearStatus": w.get("status"),
                "wearConfirmedByContentStatus": worn_seen,
                "remove": r,
                "removeStatus": r.get("status"),
            }
        )
        say(f"trial {i}: wear={w.get('status')} confirmed={worn_seen} remove={r.get('status')}")

    OUT["data"]["rows"] = rows

    worn_ok = [r for r in rows if r["wearStatus"] == "worn" and r["wearConfirmedByContentStatus"]]
    not_found = [r for r in rows if r["wearStatus"] == "item_not_found"]
    chk(
        "every_re_wear_SUCCEEDED",
        len(worn_ok) == TRIALS,
        {
            "worn": len(worn_ok),
            "of": TRIALS,
            "item_not_found": len(not_found),
            "note": "an item_not_found is the ORIGINAL P3-23 defect returning",
        },
    )

    # THE SECONDARY QUESTION. Graded as a FINDING, not a check: the recovery firing is a condition
    # of the environment, not something the code under test controls, so a run where it never
    # happens is NOT OBSERVED rather than failed.
    fired = [
        {
            "trial": r["trial"],
            "phase": phase,
            **{
                k: r[phase].get(k)
                for k in ("recoveryPathSource", "recoveryPath", "recoveryError", "recovered")
            },
        }
        for r in rows
        for phase in ("wear", "remove")
        if _is_true(r[phase].get("recoveryAttempted"))
    ]
    OUT["data"]["recoveryFirings"] = fired
    OUT["data"]["recoverySummary"] = {
        "firings": len(fired),
        "sources": sorted({str(f.get("recoveryPathSource")) for f in fired}),
        "verdict": (
            "OBSERVED -- the recovery path actually ran, and the source is recorded"
            if fired
            else "NOT OBSERVED -- the recovery never fired in "
            + str(TRIALS)
            + " trials, so this run re-confirms the behaviour WITHOUT exercising the fix. P3-23 "
            "stays open; forcing the condition is P3-25."
        ),
    }
    say(OUT["data"]["recoverySummary"]["verdict"])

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
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 1500.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-23-rewear-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT.get("data", {}).get("recoverySummary", {}), indent=2), flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
