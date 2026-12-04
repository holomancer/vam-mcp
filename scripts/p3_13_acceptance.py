# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-13 acceptance: a morph name from find_morphs must actually WORK in set_param.

THE CLAIM, and it is the only part of P3-13 that offline work cannot settle: `paramName` is read
off the registered storable rather than guessed from the display name, so passing it to set_param
resolves AND changes the body. A unit test can prove the op reports the field; only VaM can prove
the field is the one that resolves.

THE PREDICTION, fixed before running: set_param accepts the paramName verbatim, and driving the
morph to its maximum changes thousands of pixels against the ~0.005 noise floor the stability
pre-check establishes. THE REFUTING CASES, named up front so neither can be explained away after:
  * set_param REJECTS the name -> the round trip is broken and the tool is unusable as published;
  * the render does not move -> the name resolved to something that does not affect the body,
    which is the same failure wearing a friendlier face.

WHY A NEGATIVE CONTROL. A render diff alone cannot tell "the morph did that" from "something else
in the scene moved". So the morph is driven back to zero afterwards and the frame must RETURN to
the original -- a change that reverses when the cause is removed is attributable to the cause in a
way a one-way diff never is.

set_param verifies itself by READ-BACK, which is exactly the self-fulfilling check this project has
been burned by. Its own report is therefore recorded but never used as the evidence; the pixels are.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from scripts.p3_06_wear_live import SHOTS, VAM_ROOT, body, diff_mask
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

#: Declared before any data was seen. A body morph at full strength reshapes the silhouette; this
#: only asserts "the body visibly changed" and is never tuned to a result.
VISIBLE_PIXELS = 500

#: Tried in order. All are BODY morphs, so one torso framing serves every candidate -- and a body
#: morph at maximum is unmistakable, which keeps the measurement well clear of the noise floor.
#: The list exists because a morph that happens to be subtle would make a PASS uninformative, not
#: because any particular one is required.
CANDIDATES = ("breast size", "waist", "hip width", "belly", "body scale", "shoulders")

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    """Progress, flushed. Run 1 printed NOTHING between startup and the final dump, so when it
    was killed at the deadline there was no way to tell where it had got to -- a slow run and a
    hung one looked identical."""
    print("[p3-13] " + msg, flush=True)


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
            say("person resolved")
            person = atoms["items"][0]["id"]
            head = atoms["items"][0]["headPosition"]
            chk("scene_has_a_person", True, {"person": person})

            # --- THE CENSUS. Corroborates the built-ins-are-not-packaged claim against REAL data
            # rather than leaving it as an argument from the sibling's docs.
            say("census: querying all morphs")
            census = body(await client.call_tool("vam_core_find_morphs", {"atom": person}))
            sample = census.get("morphs") or []
            built_in = sum(1 for m in sample if _is_true(m.get("builtIn")))
            OUT["data"]["census"] = {
                "totalMorphsOnThisPerson": census.get("matched"),
                "sampleSize": len(sample),
                "builtInInSample": built_in,
                # SAMPLE, not a census of built-ins: the op caps at 100 by design, so this is the
                # built-in share of the first page, and is labelled that way rather than dressed up
                # as a total.
                "note": "builtInInSample is a SAMPLE of the first page, not a full count",
            }
            chk(
                "the_person_has_morphs_and_the_op_reports_a_bounded_page",
                bool(census.get("matched")) and len(sample) <= 100,
                OUT["data"]["census"],
            )

            # --- PICK A MORPH, preferring one whose effect is unmistakable.
            say("searching for a settable body morph")
            chosen: dict[str, Any] | None = None
            tried: list[dict[str, Any]] = []
            for query in CANDIDATES:
                found = body(
                    await client.call_tool(
                        "vam_core_find_morphs",
                        {"atom": person, "keyword": query, "limit": 25},
                    )
                )
                hits = [m for m in (found.get("morphs") or []) if _is_true(m.get("settable"))]
                tried.append(
                    {"query": query, "matched": found.get("matched"), "settable": len(hits)}
                )
                if hits:
                    chosen = hits[0]
                    break
            OUT["data"]["searchAttempts"] = tried
            if chosen is None:
                chk("found_a_settable_body_morph", False, tried)
                return
            OUT["data"]["chosen"] = chosen
            chk("found_a_settable_body_morph", True, chosen)

            param = chosen.get("paramName") or ""
            if not param:
                chk("the_chosen_morph_carries_a_paramName", False, chosen)
                return
            chk("the_chosen_morph_carries_a_paramName", True, {"paramName": param})

            # Frame on the TORSO, and keep it there: auto_reset defaults TRUE, which silently
            # restores the pre-op view and cost two live runs on P3-16.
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
                        "auto_reset": False,
                    },
                )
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
                for _ in range(6):
                    a = await shoot(f"p313_{tag}_a.png")
                    b = await shoot(f"p313_{tag}_b.png")
                    d = diff_mask(a, b)
                    if d is None:
                        return 1.0
                    worst = d["maskFraction"]
                    if worst < 0.01:
                        return worst
                    await asyncio.sleep(3.0)
                return worst

            say("settling before the baseline shot")
            stability = await settle("stability")
            OUT["data"]["stability"] = stability
            before = await shoot("p313_before.png")

            # --- DRIVE IT to the reported maximum, so the effect is as visible as it gets.
            target = chosen.get("max")
            try:
                value = float(target) if target is not None else 1.0
            except (TypeError, ValueError):
                value = 1.0
            OUT["data"]["value"] = value
            say("applying the morph")
            applied = await client.call_tool(
                "vam_core_set_param",
                {"atom": person, "storable": "geometry", "param": param, "value": value},
            )
            report = body(applied)
            OUT["data"]["setParamReport"] = (
                report if isinstance(report, dict) else str(report)[:400]
            )
            # ACCEPTANCE IS `not isError`, NOT "the body is a dict". Run 3 tested the latter
            # and recorded 78 consecutive failures for a call that had SUCCEEDED: set_param
            # returns the read-back VALUE ("1"), not an envelope, so the dict test measured
            # the response SHAPE while its name claimed it measured whether the name
            # resolved. The check now tests the thing it is named after.
            accepted = not applied.is_error
            # THE FIRST REFUTING CASE. If the name does not resolve, nothing below means anything.
            if not chk("set_param_ACCEPTS_the_discovered_paramName", accepted, report):
                return

            await settle("post")
            after = await shoot("p313_after.png")
            d_on = diff_mask(before, after)
            pixels_on = d_on["maskPixels"] if d_on else -1
            if d_on:
                d_on.pop("_mask", None)
            OUT["data"]["diffApplied"] = d_on

            # --- THE NEGATIVE CONTROL: drive it back and the frame must RETURN.
            await client.call_tool(
                "vam_core_set_param",
                {"atom": person, "storable": "geometry", "param": param, "value": 0.0},
            )
            say("resetting the morph to zero")
            await settle("reset")
            restored = await shoot("p313_restored.png")
            d_off = diff_mask(before, restored)
            pixels_off = d_off["maskPixels"] if d_off else -1
            if d_off:
                d_off.pop("_mask", None)
            OUT["data"]["diffRestored"] = d_off

            OUT["data"]["summary"] = {
                "paramName": param,
                "value": value,
                "pixelsWhenApplied": pixels_on,
                "pixelsAfterReset": pixels_off,
                "stability": stability,
            }
            # THE SECOND REFUTING CASE: a name that resolves but moves nothing.
            chk(
                "the_morph_VISIBLY_changes_the_body",
                pixels_on >= VISIBLE_PIXELS,
                OUT["data"]["summary"],
            )
            # ...and the change is ATTRIBUTABLE: it reverses when the morph is removed.
            chk(
                "the_change_REVERSES_when_the_morph_is_set_back_to_zero",
                pixels_off < pixels_on / 2,
                OUT["data"]["summary"],
            )
    finally:
        await queue.aclose()

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        # ONE PASS ONLY. Run 3 spun through this 78 times: an early `return` left DONE unset, the
        # connection closed, the in-VaM plugin redialled, and serve_vam started the whole run
        # again -- every pass appending to the SAME OUT dict, so the evidence was 78 tangled
        # copies of one failure. A reconnect is now ignored, and DONE is set on EVERY exit path so
        # a driver that gives up early still writes what it learned instead of spinning.
        if started["once"]:
            say("ignoring a reconnect: this run has already had its pass")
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
    print("[p3-13-acc] listening on 8760", flush=True)
    try:
        # STRICTLY SHORTER than the shell waiter that supervises this process. Run 1 had it the
        # other way round -- the driver allowed itself 2400s while the waiter closed VaM at 1800s --
        # so the supervisor killed the subject before it could write any evidence, and the run came
        # back INVALID rather than failed. That is the same two-clocks bug P3-22 fixed in the
        # product, committed here in the harness one iteration later: when two bounds govern one
        # operation, the outer must outlast the inner by a clear margin.
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-13-acceptance-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:5000], flush=True)
    print(f"[p3-13-acc] evidence -> {out_path}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
