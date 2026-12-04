# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-29 control: is the OBSERVABLE sound, or is the measuring stick broken?

Two live runs now show VPB returning true for `Testitou.cortana.3` while its declared dependency
`BlenderB_Rodriguez.Cortana_-_Halo4.3` never becomes addressable -- the second run with a CONFIRMED
per-Person catalog re-sync, which refuted the leading explanation.

Before withdrawing the adapter on that evidence, the measurement itself has to be checked.
Everything verified offline says the target is right: the dependency IS declared in the parent's
meta.json, the item path is the .var's only wearable, it is Female, and the package sits in
AllPackages -- exactly the on-demand case the tool exists for. What is NOT yet shown is that ANY
code path can make this item addressable in THIS install.

So: core `mount_package` on the DEPENDENCY, with the same before/after content-status.

THE PREDICTION, fixed before running:
  * core mount SUCCEEDS -> the observable is sound, the item is reachable, and VPB's `true`
    corresponds to nothing we can detect. The pre-stated consequence stands: WITHDRAW the adapter
    tool rather than ship a verdict nothing can confirm.
  * core mount ALSO FAILS -> the observable cannot see this item at all, BOTH VPB runs were invalid,
    and withdrawing would be a conclusion drawn from a broken measurement. Find a different
    observable instead.

The distinction is the whole point of the run, so it is graded as a FINDING either way rather than
as pass/fail -- neither outcome is a defect in the code under test.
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

DEP = "BlenderB_Rodriguez.Cortana_-_Halo4.3"
DEP_ITEM = DEP + ":/Custom/Clothing/Female/BlenderB_Rodriguez/Second Skin/Second Skin.vam"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-29] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


async def status(vam: Any, person: str) -> dict[str, Any]:
    resp = await vam.call(
        "content-status",
        {"items": [{"atom": person, "item": DEP_ITEM, "kind": "clothing"}]},
        timeout=30.0,
    )
    if not resp.ok or not isinstance(resp.content, dict):
        return {"found": False, "error": str(resp.error)[:200]}
    row = (resp.content.get("results") or [{}])[0]
    return {"found": _is_true(row.get("found")), "active": _is_true(row.get("active"))}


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

    before = await status(vam, person)
    OUT["data"]["before"] = before
    if not chk(
        "the_item_is_ABSENT_before_the_control",
        not before["found"],
        {"before": before, "note": "already present would make the control prove nothing"},
    ):
        return

    say("core mount_package on the DEPENDENCY")
    resp = await vam.call(
        "mount_package",
        {"package": DEP, "verifyItem": DEP_ITEM, "kind": "clothing", "timeout": 20.0},
        timeout=120.0,
    )
    report = resp.content if isinstance(resp.content, dict) else {}
    OUT["data"]["mount"] = {"ok": resp.ok, "error": resp.error, "content": report}
    say(f"mount ok={resp.ok} status={report.get('status')!r}")

    after = await status(vam, person)
    OUT["data"]["after"] = after
    OUT["data"]["verdict"] = {
        "coreMounted": _is_true(report.get("mounted")),
        "beforeFound": before["found"],
        "afterFound": after["found"],
        "meaning": (
            "core CAN make it addressable -- the observable is sound, so VPB's true corresponds "
            "to nothing detectable and the adapter tool should be WITHDRAWN"
            if after["found"]
            else "core CANNOT make it addressable either -- the observable is broken, BOTH VPB "
            "runs were invalid, and withdrawing on them would be unjustified"
        ),
    }
    chk("core_mount_package_CAN_make_the_item_addressable", after["found"], OUT["data"]["verdict"])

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
        await asyncio.wait_for(DONE.wait(), 900.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-29-control-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:3000], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
