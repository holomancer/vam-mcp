# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-03 live acceptance: does mounting an on-demand package make its content RESOLVABLE?

THE MEASUREMENT, and why it is this one. The op's own report (`mounted`, `entryCount`) is read from
VaM's package index -- which is the thing the op MUTATES. Grading it by that alone would be grading
the code against itself. So the observable here is a DIFFERENT one, on the other side of the
mechanism: `content-status` asks the Person's own `geometry` storable whether it now carries a
`clothing:<item>` bool param. That param is what VaM's UI flips to wear an item and what a future
add (P3-06) will set, so its presence is the real "this content is addressable now" signal, and
nothing in the mount path writes it directly.

DESIGN. One package at a time, and for each one the CONTROL IS CAPTURED FIRST, before anything is
mutated for it -- a control taken afterwards would be contaminated by the very mount it is meant to
baseline. A package whose control already reads found=true was ALREADY indexed, so it can prove
nothing about mounting; it is EXCLUDED and reported as excluded, never quietly counted as a pass.

Threshold-free. There is no bar to tune: every eligible package must go false -> true. The direction
is predicted in advance, so a count is the whole statistic.

MOUNT-DROP. Each mount re-enters VaM's package index while earlier mounts are live, and the failure
this task exists to prevent is one mount destroying another (a bare FileManager.Refresh unregisters
every package outside AddonPackages). A per-package check cannot see that, because it looks only at
the package just mounted. So after all of them, EVERY item is re-checked in one final sweep: any
earlier package that has gone back to found=false was dropped.

Run with VaM already up and a scene containing a Person (ClaudeGate1.json).
    python scripts/p3_03_mount_live.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import _is_true
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import build_gated_server
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import TransportError
from vam_mcp.trust import TrustStore

VAM_ROOT = Path(r"C:\Games\VaMX")
ADDON = VAM_ROOT / "AddonPackages"
ON_DEMAND = VAM_ROOT / "AllPackages"
EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"

#: How many packages to mount. Enough that one lucky package cannot carry the result, small enough
#: that the whole batch fits in one VaM session.
SAMPLE = 10
#: Skip anything large: the point is the index mechanism, not streaming megabytes of textures.
MAX_VAR_BYTES = 8 * 1024 * 1024
MIN_VAR_BYTES = 40 * 1024

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


def candidates(limit: int) -> list[dict[str, str]]:
    """Packages present ONLY in the on-demand store, each with a clothing item.

    Only-in-AllPackages is what makes them a valid test population: VaM's startup scan reads
    AddonPackages, so these are exactly the packages the running instance has NOT indexed.
    """
    if not ON_DEMAND.is_dir() or not ADDON.is_dir():
        return []
    indexed = {p.name for p in ADDON.glob("*.var")}
    picked: list[dict[str, str]] = []
    for path in sorted(ON_DEMAND.glob("*.var"), key=lambda p: p.stat().st_size):
        if path.name in indexed:
            continue
        size = path.stat().st_size
        if size > MAX_VAR_BYTES or size < MIN_VAR_BYTES:
            continue
        try:
            with zipfile.ZipFile(path) as z:
                items = [
                    n
                    for n in z.namelist()
                    if n.startswith("Custom/Clothing/") and n.endswith(".vam")
                ]
        except (OSError, zipfile.BadZipFile):
            continue
        if not items:
            continue
        uid = path.name[:-4]  # strip .var -> Creator.Name.version
        picked.append({"package": uid, "item": f"{uid}:/{items[0]}", "sizeKb": str(size // 1024)})
        if len(picked) >= limit:
            break
    return picked


def text_of(result: Any) -> str:
    return "".join(getattr(b, "text", "") for b in result.content if hasattr(b, "text"))


def body(result: Any) -> Any:
    if result.is_error:
        return {"isError": True, "raw": text_of(result)[:400]}
    try:
        return json.loads(text_of(result))
    except json.JSONDecodeError:
        return text_of(result)


async def _found(vam: Any, person: str, item: str, op_timeout: float = 20.0) -> Any:
    """Does the Person's geometry carry a clothing param for this item? The read-only observable.

    ``found`` MUST be read with ``_is_true``. VaM's SimpleJSON serialises every scalar as a QUOTED
    STRING, so this field arrives as ``"false"`` -- and ``bool("false")`` is ``True`` in Python.
    The 2026-07-27 run used a bare ``bool()`` and therefore recorded every package as already
    resolvable, which silently excluded the entire sample and measured nothing.
    """
    resp = await vam.call(
        "content-status",
        {"items": [{"atom": person, "item": item, "kind": "clothing"}]},
        timeout=op_timeout,
    )
    if not resp.ok or not isinstance(resp.content, dict):
        return {"error": resp.error or "content-status failed"}
    row = dict((resp.content.get("results") or [{}])[0])
    row["found"] = _is_true(row.get("found"))
    return row


async def _negative_control(vam: Any, person: str) -> dict[str, Any]:
    """Can the observable EVER say no?

    Without this the first run had no way to distinguish "everything was already resolvable" from
    "this measurement cannot return false", and it reported the former while the truth was the
    latter. A measurement that cannot fail is not a measurement.
    """
    bogus = "Zzz.NoSuchPackage.9:/Custom/Clothing/Female/Zzz/Nope/Nope.vam"
    row = await _found(vam, person, bogus)
    return {"item": bogus, "found": bool(row.get("found")), "reason": row.get("reason", "")}


async def run(vam: Any) -> None:
    for _ in range(300):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            OUT["data"]["scene"] = resp.content.get("scene", "")
            break
        await asyncio.sleep(1.0)

    picks = candidates(SAMPLE)
    OUT["data"]["candidates"] = picks
    if not chk("found_on_demand_packages_to_test", len(picks) >= 3, {"count": len(picks)}):
        DONE.set()
        return

    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    dispatcher = CoreDispatcher(
        transport=vam,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
        write_scope=WriteScope(vam_root=VAM_ROOT),
    )
    server = build_gated_server(HubRouter(dispatcher, registry), principal="p", client_id="c")

    try:
        async with connect(server) as client:
            atoms = body(await client.call_tool("vam_core_list_atoms", {"type": "Person"}))
            if not isinstance(atoms, dict) or not atoms.get("items"):
                chk("scene_has_a_person", False, atoms)
                return
            person = atoms["items"][0]["id"]
            OUT["data"]["person"] = person
            chk("scene_has_a_person", True, {"person": person})

            # NEGATIVE CONTROL FIRST. If the observable cannot say no, every later number is
            # meaningless and the run must stop rather than produce a confident nothing.
            neg = await _negative_control(vam, person)
            OUT["data"]["negativeControl"] = neg
            if not chk("the_observable_can_return_false", not neg["found"], neg):
                return

            rows: list[dict[str, Any]] = []
            for pick in picks:
                # CONTROL FIRST, before this package is touched in any way.
                before = await _found(vam, person, pick["item"])
                mount = body(
                    await client.call_tool(
                        "vam_core_mount_package",
                        {
                            "package": pick["package"],
                            # Verify by the ITEM. Live run 1 proved a package-level answer can say
                            # "mounted" while nothing became usable.
                            "verifyItem": pick["item"],
                            "kind": "clothing",
                        },
                    )
                )
                after = await _found(vam, person, pick["item"])
                rows.append(
                    {
                        "package": pick["package"],
                        "item": pick["item"],
                        "sizeKb": pick["sizeKb"],
                        "before_found": bool(before.get("found")),
                        "after_found": bool(after.get("found")),
                        "before_reason": before.get("reason", ""),
                        "status": (mount or {}).get("status"),
                        "mounted": (mount or {}).get("mounted"),
                        "entriesBefore": (mount or {}).get("entriesBeforeRecovery"),
                        "entryCount": (mount or {}).get("entryCount"),
                        # Captured so the NEXT run can tell the two non-durability mechanisms
                        # apart. If wasEnabled is false anywhere, VarPackage.Enabled was assigned,
                        # and that setter calls FileManager.Refresh() -- which would explain the
                        # drop. If every package was already enabled, the setter no-ops and the
                        # drop must come from somewhere else (VPB unmounting is the hypothesis).
                        "wasEnabled": (mount or {}).get("wasEnabled"),
                        "nowEnabled": (mount or {}).get("nowEnabled"),
                        "userDisabled": (mount or {}).get("userDisabled"),
                        "usedVpb": (mount or {}).get("usedVpb"),
                        "recovered": (mount or {}).get("recovered"),
                        "recoveryAttempted": (mount or {}).get("recoveryAttempted"),
                        "registered": (mount or {}).get("registered"),
                        "verifiedByItem": (mount or {}).get("verifiedByItem"),
                        "resolvedUid": (mount or {}).get("resolvedUid"),
                        "rounds": (mount or {}).get("rounds"),
                        "waitedSec": (mount or {}).get("waitedSec"),
                        "complete": (mount or {}).get("complete"),
                        "failures": (mount or {}).get("failures"),
                    }
                )
            OUT["data"]["rows"] = rows

            eligible = [r for r in rows if not r["before_found"]]
            excluded = [r for r in rows if r["before_found"]]
            OUT["data"]["excludedAlreadyIndexed"] = [r["package"] for r in excluded]
            converted = [r for r in eligible if r["after_found"]]

            chk(
                "every_control_started_unresolvable",
                len(eligible) >= 3,
                {"eligible": len(eligible), "excluded_already_indexed": len(excluded)},
            )
            # The whole result: a package VaM had not indexed becomes addressable. No threshold --
            # every eligible package is predicted to convert, so any miss is a real failure.
            chk(
                "mounting_makes_content_resolvable",
                len(eligible) > 0 and len(converted) == len(eligible),
                {
                    "converted": len(converted),
                    "eligible": len(eligible),
                    "misses": [r["package"] for r in eligible if not r["after_found"]],
                },
            )
            chk(
                "the_op_agreed_it_mounted",
                all(r["status"] == "mounted" for r in eligible),
                {"statuses": sorted({str(r["status"]) for r in eligible})},
            )

            # FINAL SWEEP: re-check everything. An earlier package that has reverted was dropped by
            # a later mount -- the exact regression this task exists to prevent.
            sweep = []
            for row in rows:
                again = await _found(vam, person, row["item"])
                sweep.append({"package": row["package"], "still_found": bool(again.get("found"))})
            OUT["data"]["finalSweep"] = sweep
            dropped = [
                s["package"]
                for s, r in zip(sweep, rows, strict=True)
                if r["after_found"] and not s["still_found"]
            ]
            chk("no_mount_drop_after_every_later_mount", not dropped, {"dropped": dropped})
    finally:
        await queue.aclose()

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
    print("[p3-03] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 900.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-03-mount-live-2026-07-27.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:6000], flush=True)
    print(f"[p3-03] evidence -> {out_path}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(asyncio.run(main()))
