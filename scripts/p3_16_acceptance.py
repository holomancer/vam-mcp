# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-16 acceptance: go from "I want a pair of heels" to a WORN item, using only published tools.

THE CLAIM UNDER TEST is narrow and it is the only part of P3-16 that offline work cannot settle:
a `ref` produced by `vam_find_content` is accepted by `wear_item` UNCHANGED, and the item actually
appears on the body. Everything else about the index is already proven headless; what a unit test
cannot prove is that the string we synthesise is the string VaM wants.

THE PREDICTION, fixed before running: for each candidate, wear_item accepts the ref verbatim and
the render changes by thousands of pixels against the ~0.005 noise floor a stability pre-check
establishes. The REFUTING case is specific and worth naming: `status=item_not_found` would mean the
refs are well-formed but wrong, which is the failure mode that would make the whole tool useless
while every offline test still passed.

THREE CANDIDATES, not one. A single failure would be ambiguous -- a systematically wrong ref format
and one broken package look identical at n=1. Three separates them: all failing means the format is
wrong; one failing means that package is.

MOUNT PATH PREFERRED. Candidates with needsMount=true are chosen first, because that is the path
that has to work for the ~half of this library VaM has not registered, and it exercises the mount
that wear_item performs on the caller's behalf.

FRAMED ON THE FEET. Heels occupy a tiny part of a full-body frame, and a hip-framed shot cannot
show them at all -- that exact mistake once "validated" a strapon that was really the skirt's own
hardware. The camera is aimed at the Person's atom origin, which in VaM is at the FEET.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from scripts.p3_06_wear_live import SHOTS, VAM_ROOT, body, diff_mask, status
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
CANDIDATES = 3
#: Declared before any data was seen. A garment is thousands of pixels; this only asserts
#: "something appeared", and is never tuned to a result.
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
            # --- STEP 1: the agent's own starting point. No uid is known to this script. ---
            found = body(
                await client.call_tool(
                    "vam_find_content",
                    {
                        "kind": "clothing",
                        "gender": "female",
                        "keyword": "heel",
                        "limit": 40,
                    },
                )
            )
            if not isinstance(found, dict) or not found.get("items"):
                chk("discovery_returned_candidates", False, found)
                return
            OUT["data"]["searchTotal"] = found.get("total")
            OUT["data"]["packagesIndexed"] = found.get("packagesIndexed")
            chk(
                "discovery_returned_candidates",
                True,
                {"total": found.get("total"), "indexed": found.get("packagesIndexed")},
            )

            # Mount-path candidates first: that is the half of the library VaM has not registered.
            items = [i for i in found["items"] if i.get("wearable")]
            items.sort(key=lambda i: 0 if i.get("needsMount") else 1)
            chosen = items[:CANDIDATES]
            OUT["data"]["chosen"] = [
                {"ref": i["ref"], "needsMount": i.get("needsMount")} for i in chosen
            ]

            atoms = body(await client.call_tool("vam_core_list_atoms", {"type": "Person"}))
            if not isinstance(atoms, dict) or not atoms.get("items"):
                chk("scene_has_a_person", False, atoms)
                return
            person = atoms["items"][0]["id"]
            feet = atoms["items"][0]["position"]  # a Person's atom origin is at the FEET
            chk("scene_has_a_person", True, {"person": person, "feet": feet})

            # Frame ON THE FEET, and PROVE it before grading anything.
            #
            # Run 1 used mode="frame" with subjects=[person], which fit the WHOLE BODY and left the
            # feet out of shot entirely. Every render check then measured a region that could not
            # show a heel no matter what happened, so three "failures" meant nothing -- the exact
            # experiment-did-not-reproduce-the-target error, and the same framing mistake that once
            # "validated" a strapon that was really the skirt's own hardware.
            #
            # Two changes. mode="place" puts the camera at an explicit spot near the floor, so no
            # fitting heuristic can quietly re-frame on the body. And the op's OWN per-keypoint
            # visibility report becomes a GUARD: if the ankles are not visible, this run refuses to
            # grade the render rather than reporting a meaningless number.
            ankle = {"x": feet["x"], "y": feet["y"] + 0.10, "z": feet["z"]}
            foot_points = [
                ankle,
                {"x": feet["x"] + 0.18, "y": feet["y"] + 0.04, "z": feet["z"]},
                {"x": feet["x"] - 0.18, "y": feet["y"] + 0.04, "z": feet["z"]},
            ]
            cam = body(
                await client.call_tool(
                    "vam_core_camera",
                    {
                        "mode": "place",
                        "position": {
                            "x": feet["x"] + 0.55,
                            "y": feet["y"] + 0.38,
                            "z": feet["z"] + 0.80,
                        },
                        "lookAt": ankle,
                        "subjects": [person],
                        "keyPoints": foot_points,
                        # WITHOUT THIS THE CAMERA SNAPS STRAIGHT BACK. auto_reset defaults to
                        # TRUE (core_tools.py:1518) so the pre-op view is restored as soon as the
                        # op returns -- run 2 placed the camera, certified 2 of 3 ankle points
                        # visible AT THE PLACED POSITION, and then photographed the ORIGINAL torso
                        # framing. The guard was certifying a view that no longer existed.
                        "auto_reset": False,
                    },
                )
            )
            visible = int((cam or {}).get("visibleKeyPoints") or 0)
            OUT["data"]["camera"] = {
                "visibleKeyPoints": visible,
                "allVisible": (cam or {}).get("allVisible"),
            }
            feet_in_shot = chk(
                "the_FEET_are_actually_IN_SHOT_before_any_render_is_graded",
                visible >= 2,
                OUT["data"]["camera"],
            )

            async def shoot(name: str) -> str:
                path = SHOTS / name
                body(
                    await client.call_tool(
                        "vam_core_screenshot",
                        {"path": str(path), "includeUi": True, "scale": 1.0, "settle": 20},
                    )
                )
                return str(path)

            async def settle(tag: str) -> float:
                worst = 1.0
                for _ in range(10):
                    a = await shoot(f"p316_{tag}_a.png")
                    b = await shoot(f"p316_{tag}_b.png")
                    d = diff_mask(a, b)
                    if d is None:
                        return 1.0
                    worst = d["maskFraction"]
                    if worst < 0.01:
                        return worst
                    await asyncio.sleep(10.0)
                return worst

            # The stability pre-check: proves the frame is steady AND that the diff CAN report a
            # near-zero, so a later small number means "nothing happened" rather than "the metric
            # never moves".
            OUT["data"]["stability"] = await settle("stability")

            rows: list[dict[str, Any]] = []
            for index, item in enumerate(chosen):
                ref = item["ref"]
                # Take it off first, so this is a real wear rather than a no-op.
                await client.call_tool(
                    "vam_core_wear_item",
                    {"atom": person, "item": ref, "worn": False, "timeout": 20},
                )
                await settle(f"pre{index}")
                before = await shoot(f"p316_before{index}.png")

                report = body(
                    await client.call_tool(
                        # THE REF IS PASSED VERBATIM. Any massaging here would test this script
                        # rather than the tool contract.
                        "vam_core_wear_item",
                        {"atom": person, "item": ref, "timeout": 60},
                    )
                )
                await settle(f"post{index}")
                after = await shoot(f"p316_after{index}.png")

                cat = await status(vam, person, ref)
                d = diff_mask(before, after)
                pixels = d["maskPixels"] if d else -1
                if d:
                    d.pop("_mask", None)

                rows.append(
                    {
                        "index": index,
                        "ref": ref,
                        "needsMount": item.get("needsMount"),
                        "opWorn": _is_true((report or {}).get("worn")),
                        "catalogWorn": bool(cat.get("active")),
                        "renderWorn": pixels >= VISIBLE_PIXELS,
                        "status": (report or {}).get("status"),
                        "verifiedBy": (report or {}).get("verifiedBy"),
                        "droppedAfterApply": (report or {}).get("droppedAfterApply"),
                        "attempts": (report or {}).get("attempts"),
                        "registered": (report or {}).get("registered"),
                        "usedVpb": (report or {}).get("usedVpb"),
                        "maskPixels": pixels,
                        "failures": (report or {}).get("failures"),
                        "rawReport": (
                            None
                            if isinstance(report, dict) and report.get("status")
                            else str(report)[:400]
                        ),
                        "afterShot": after,
                    }
                )
                OUT["data"]["candidates"] = rows

            accepted = [r for r in rows if r["status"] != "item_not_found"]
            worn = [r for r in rows if r["opWorn"] and r["catalogWorn"] and r["renderWorn"]]
            OUT["data"]["summary"] = {
                "tried": len(rows),
                "refAccepted": len(accepted),
                "actuallyWorn": len(worn),
                "notFound": [r["ref"] for r in rows if r["status"] == "item_not_found"],
            }

            # THE CONTRACT CLAIM, graded first: the ref format is right. A wear can still fail for
            # package-specific reasons, and that is a different (lesser) problem.
            chk(
                "every_discovered_ref_is_ACCEPTED_by_wear_item",
                len(accepted) == len(rows),
                OUT["data"]["summary"],
            )
            # THE OUTCOME CLAIM: it actually goes on the body. Graded ONLY if the camera could
            # see the feet -- a render check on a frame that cannot show the item is not a FAILED
            # check, it is an ABSENT one, and recording it as a failure is the more misleading of
            # the two.
            if feet_in_shot:
                chk(
                    "at_least_one_discovered_item_is_ACTUALLY_WORN",
                    len(worn) >= 1,
                    OUT["data"]["summary"],
                )
                mounted = [r for r in worn if r["needsMount"]]
                chk(
                    "a_needsMount_item_wore_successfully",
                    len(mounted) >= 1,
                    {"mountPathWins": [r["ref"] for r in mounted]},
                )
            else:
                OUT["data"]["renderGradingSkipped"] = (
                    "the feet were not in shot, so the render diff could not have shown a heel"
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
    print("[p3-16-acc] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 2400.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-16-acceptance-2026-07-27.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:5000], flush=True)
    print(f"[p3-16-acc] evidence -> {out_path}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
