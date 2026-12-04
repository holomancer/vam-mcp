# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-06 acceptance: five wear/verify cycles in ONE session, graded on TWO separate claims.

These have been tangled through every previous run and they are not the same thing:

  CLAIM A (P3-24) -- THE REPORT IS HONEST. Whatever happens, the op's `worn` matches what the
  Person's catalog says AND what the render shows. A truthfully-reported failure passes this.

  CLAIM B (P3-06) -- WEARING ACTUALLY WORKS. All five cycles put the item on.

Claim A is the one that was broken: twice the op reported worn/complete/reverified=true while
content-status said not active and the render changed ~45 pixels out of a million. An op that cannot
tell success from failure is worse than one that fails, because the failure is silent. So A is
graded first and separately; if A fails, B's number means nothing.

THE PREDICTION, fixed before running: with wear_item now believing the live catalog rather than the
DAZDynamicItem, `worn` agrees with both independent observables on all five cycles. Any disagreement
is a FAILURE, not noise.

Two independent observables, neither of them the op's own state:
  * `content-status` -- the Person's geometry, queried fresh.
  * THE RENDERED PIXELS, diffed against a capture taken before the wear, with the scene proven
    still first and settled before every shot so nothing is photographed half-loaded.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from scripts.p3_06_wear_live import ITEM, SHOTS, VAM_ROOT, body, diff_mask, status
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

EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"
CYCLES = 5
#: A garment is thousands of pixels. Declared before any data was seen, and used only to say
#: "something appeared on the body" -- never tuned to a result.
VISIBLE_PIXELS = 500

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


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
            head = atoms["items"][0]["headPosition"]
            chk("scene_has_a_person", True, {"person": person})

            torso = {"x": head["x"], "y": head["y"] - 0.45, "z": head["z"]}
            body(
                await client.call_tool(
                    "vam_core_camera",
                    {
                        "mode": "frame",
                        "lookAt": torso,
                        "subjects": [person],
                        "keyPoints": [torso],
                        "yaw": 0.0,
                        "pitch": 0.0,
                        "autoSearch": True,
                    },
                )
            )

            async def shoot(name: str) -> str:
                path = SHOTS / name
                # includeUi held CONSTANT: hiding VaM's UI moves the desktop camera, and alternating
                # it once made two frames incomparable.
                body(
                    await client.call_tool(
                        "vam_core_screenshot",
                        {"path": str(path), "includeUi": True, "scale": 1.0, "settle": 20},
                    )
                )
                return str(path)

            async def settle(tag: str) -> float:
                """Wait until two back-to-back captures of the CURRENT scene agree."""
                worst = 1.0
                for _ in range(10):
                    a = await shoot(f"acc_{tag}_a.png")
                    b = await shoot(f"acc_{tag}_b.png")
                    d = diff_mask(a, b)
                    if d is None:
                        return 1.0
                    worst = d["maskFraction"]
                    if worst < 0.01:
                        return worst
                    await asyncio.sleep(10.0)
                return worst

            rows: list[dict[str, Any]] = []
            for i in range(CYCLES):
                # Reset: take it off, so each cycle is a real wear and not a no-op.
                await client.call_tool(
                    "vam_core_wear_item",
                    {"atom": person, "item": ITEM, "worn": False, "timeout": 20},
                )
                await settle(f"pre{i}")
                before_shot = await shoot(f"acc_before{i}.png")

                report = body(
                    await client.call_tool(
                        "vam_core_wear_item", {"atom": person, "item": ITEM, "timeout": 40}
                    )
                )
                await settle(f"post{i}")
                after_shot = await shoot(f"acc_after{i}.png")

                cat = await status(vam, person, ITEM)
                d = diff_mask(before_shot, after_shot)
                mask_pixels = d["maskPixels"] if d else -1
                if d:
                    d.pop("_mask", None)

                op_worn = _is_true((report or {}).get("worn"))
                cat_worn = bool(cat.get("active"))
                render_worn = mask_pixels >= VISIBLE_PIXELS
                rows.append(
                    {
                        "cycle": i,
                        "opWorn": op_worn,
                        "catalogWorn": cat_worn,
                        "renderWorn": render_worn,
                        "agree": op_worn == cat_worn == render_worn,
                        "status": (report or {}).get("status"),
                        "verifiedBy": (report or {}).get("verifiedBy"),
                        "catalogKnowsParam": (report or {}).get("catalogKnowsParam"),
                        "catalogAndItemAgree": (report or {}).get("catalogAndItemAgree"),
                        "itemObjectActive": (report or {}).get("itemObjectActive"),
                        "recoveryAttempted": (report or {}).get("recoveryAttempted"),
                        "recoveryPath": (report or {}).get("recoveryPath"),
                        # THE RETRY PATH. Both previous runs failed on cycle 0 and succeeded on 1-4,
                        # so these say whether the cold-start wear now survives because the hold
                        # caught a drop and the re-mount rescued it -- or whether it simply never
                        # dropped this time, which would mean the run did not reproduce the target
                        # and proves nothing about the mitigation.
                        "droppedAfterApply": (report or {}).get("droppedAfterApply"),
                        "retriedAfterDrop": (report or {}).get("retriedAfterDrop"),
                        "attempts": (report or {}).get("attempts"),
                        "heldForSec": (report or {}).get("heldForSec"),
                        "reverified": (report or {}).get("reverified"),
                        "maskPixels": mask_pixels,
                        "backgroundFraction": (d or {}).get("backgroundFraction"),
                        "failures": (report or {}).get("failures"),
                        # THE RAW REPORT when it is not the shape we expected. Cycle 0 of the first
                        # acceptance run failed with every named field None -- the call had errored
                        # and this driver kept only parsed fields, so the reason was thrown away.
                        # Same lesson as the drop probe: keep what identifies the failure, not just
                        # the fields of a success.
                        "rawReport": (
                            None
                            if isinstance(report, dict) and report.get("status")
                            else str(report)[:400]
                        ),
                        "afterShot": after_shot,
                    }
                )
                OUT["data"]["cycles"] = rows

            agreed = [r for r in rows if r["agree"]]
            worn = [r for r in rows if r["opWorn"] and r["catalogWorn"] and r["renderWorn"]]
            OUT["data"]["summary"] = {
                "cycles": len(rows),
                "reportAgreedWithReality": len(agreed),
                "actuallyWorn": len(worn),
                "disagreements": [r["cycle"] for r in rows if not r["agree"]],
            }

            # CLAIM A first: an op that cannot tell success from failure makes claim B meaningless.
            chk(
                "P3_24_the_report_AGREES_with_the_catalog_and_the_render",
                len(agreed) == len(rows),
                OUT["data"]["summary"],
            )
            # CLAIM B: and it actually works, every time.
            chk(
                "P3_06_the_item_is_ACTUALLY_WORN_on_every_cycle",
                len(worn) == len(rows),
                OUT["data"]["summary"],
            )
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
    print("[p3-06-acc] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 2400.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-06-acceptance-2026-07-27.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:5000], flush=True)
    print(f"[p3-06-acc] evidence -> {out_path}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
