# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-06 live acceptance: does wearing an item put it ON THE BODY, and can it be recoloured?

THE MEASUREMENT. The op's own `worn` flag is read from VaM's storable graph -- the thing the op
manipulates -- so grading by it alone grades the code against itself. Two independent observables
instead, on the other side of the mechanism:

  * `content-status` asks the Person's geometry whether the item's toggle exists AND is ACTIVE.
  * THE RENDERED PIXELS. A garment is thousands of pixels of visible change on the body. This is the
    observable a human would use, and the only one that can tell "VaM says it is worn" from "it is
    actually on screen".

DESIGN, and why each control is here:
  * NEGATIVE CONTROL first: an item that exists nowhere must report NOT worn. If the observable
    cannot say no, nothing after it means anything (P3-03 run 1 was lost to exactly that).
  * The BEFORE capture is taken before anything is touched, with the camera already placed, so the
    only difference between the two frames is the garment.
  * LOCALISATION: a background strip is measured too. A camera nudge or a lighting change would move
    the whole frame; a dress moves the body and leaves the background alone. Without this, "lots of
    pixels changed" would not distinguish the two.
  * The RECOLOUR A/B compares the SAME pixels -- the mask of pixels the garment changed -- between
    default and recoloured, so albedo, geometry, camera and lighting all cancel and only the colour
    param differs. Graded by a SIGN TEST over that mask: no magnitude bar to tune.

Run with VaM already up and a scene containing a Person (ClaudeGate1.json).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from scripts.pngread import pixel, read_rgb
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
SHOTS = VAM_ROOT / "Saves" / "vam_mcp" / "shots"
EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"

PKG = "AmineKunai.Vanel_Dress.1"
ITEM = PKG + ":/Custom/Clothing/Female/AmineKunai/Amine Vanel Dress/Amine Vanel Dress.vam"
BOGUS = "Zzz.NoSuchPackage.9:/Custom/Clothing/Female/Zzz/Nope/Nope.vam"

#: A pixel counts as CHANGED when any channel moves by more than this. Declared here, before any
#: data was seen, and used only to BUILD THE MASK -- never as a pass/fail bar.
CHANGE_DELTA = 24

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


def text_of(result: Any) -> str:
    return "".join(getattr(b, "text", "") for b in result.content if hasattr(b, "text"))


def body(result: Any) -> Any:
    if result.is_error:
        return {"isError": True, "raw": text_of(result)[:400]}
    try:
        return json.loads(text_of(result))
    except json.JSONDecodeError:
        return text_of(result)


async def status(vam: Any, person: str, item: str) -> dict[str, Any]:
    """The Person's own view: is there a toggle for this item, and is it ON?

    `found`/`active` MUST go through _is_true -- VaM's SimpleJSON sends every scalar as a quoted
    string, and bool("false") is True in Python.
    """
    resp = await vam.call(
        "content-status",
        {"items": [{"atom": person, "item": item, "kind": "clothing"}]},
        timeout=20.0,
    )
    if not resp.ok or not isinstance(resp.content, dict):
        return {"error": resp.error or "content-status failed"}
    row = dict((resp.content.get("results") or [{}])[0])
    return {
        "found": _is_true(row.get("found")),
        "active": _is_true(row.get("active")),
        "reason": row.get("reason", ""),
    }


def diff_mask(before: str, after: str) -> dict[str, Any] | None:
    """Pixels the garment changed, plus the same count over a background strip."""
    a, b = read_rgb(before), read_rgb(after)
    if a is None or b is None:
        return None
    (aw, ah, arows), (bw, bh, brows) = a, b
    if (aw, ah) != (bw, bh):
        return None
    mask: list[tuple[int, int]] = []
    bg_changed = bg_total = 0
    bg_limit = max(1, aw // 10)  # leftmost 10% of columns == background in this framing
    for y in range(0, ah, 2):  # every other row: same statistic, half the work
        for x in range(0, aw, 2):
            ar, ag, ab = pixel(arows, x, y)
            br, bg_, bb = pixel(brows, x, y)
            changed = (
                abs(ar - br) > CHANGE_DELTA
                or abs(ag - bg_) > CHANGE_DELTA
                or abs(ab - bb) > CHANGE_DELTA
            )
            if x < bg_limit:
                bg_total += 1
                if changed:
                    bg_changed += 1
            elif changed:
                mask.append((x, y))
    sampled = (ah // 2 + 1) * (aw // 2 + 1)
    return {
        "width": aw,
        "height": ah,
        "maskPixels": len(mask),
        "sampledPixels": sampled,
        "maskFraction": round(len(mask) / max(1, sampled), 5),
        "backgroundChanged": bg_changed,
        "backgroundSampled": bg_total,
        "backgroundFraction": round(bg_changed / max(1, bg_total), 5),
        "_mask": mask,
    }


def redness_shift(before: str, after: str, mask: list[tuple[int, int]]) -> dict[str, Any] | None:
    """Sign test on REDNESS (R - max(G,B)) across the garment pixels only.

    Threshold-free by construction: the direction is predicted in advance (we set the colour to
    red), so the statistic is simply how many of the SAME pixels moved which way.
    """
    a, b = read_rgb(before), read_rgb(after)
    if a is None or b is None:
        return None
    (aw, ah, arows), (bw, bh, brows) = a, b
    if (aw, ah) != (bw, bh):
        return None
    redder = bluer = same = 0
    for x, y in mask:
        ar, ag, ab = pixel(arows, x, y)
        br, bg_, bb = pixel(brows, x, y)
        before_red = ar - max(ag, ab)
        after_red = br - max(bg_, bb)
        if after_red > before_red:
            redder += 1
        elif after_red < before_red:
            bluer += 1
        else:
            same += 1
    moved = redder + bluer
    # z for a fair-coin null: if the colour param did nothing, redder/bluer would split evenly.
    z = 0.0
    if moved > 0:
        z = (redder - moved / 2) / ((moved**0.5) / 2)
    return {"redder": redder, "lessRed": bluer, "unchanged": same, "moved": moved, "z": round(z, 1)}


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
            OUT["data"]["person"] = person
            chk("scene_has_a_person", True, {"person": person})

            # NEGATIVE CONTROL. If the observable cannot say no, stop -- everything after is void.
            neg = await status(vam, person, BOGUS)
            OUT["data"]["negativeControl"] = neg
            if not chk("the_observable_can_say_NOT_worn", not neg.get("found"), neg):
                return

            # Frame the TORSO, where a dress is, and leave the camera alone from here on so the
            # only thing that differs between captures is the garment.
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
                body(
                    await client.call_tool(
                        "vam_core_screenshot",
                        {
                            "path": str(path),
                            # HELD CONSTANT, and true rather than false, for a specific measured
                            # reason: hiding VaM's UI MOVES the desktop camera
                            # (SyncMonitorRigPosition). Run 1 asked for false on every capture, got
                            # it on some and not others, and the resulting camera shift made the
                            # frames incomparable -- 341k "changed" pixels that were mostly the
                            # scene sliding sideways. Whether the UI is in shot does not matter;
                            # whether it CHANGES between shots matters enormously.
                            "includeUi": True,
                            "scale": 1.0,
                            "settle": 20,  # let cloth drape before the shutter
                        },
                    )
                )
                return str(path)

            # STABILITY PRE-CHECK, and it is also the imaging path's NEGATIVE CONTROL.
            #
            # Two captures of an untouched scene must come back near-identical. If they do not,
            # something else is moving the frame -- run 1 was measured straight through a VPB
            # "Scanning VAR packages" pass over 4887 packages, with textures and state still
            # churning, and every later number inherited that. This asks the question directly
            # instead of sniffing a log for a proxy, and it proves the diff CAN report ~zero, which
            # nothing in run 1 established.
            # Retried rather than judged once: a VaM that is still warming up deserves the chance to
            # settle, and a scan that is nearly done will finish. Only a scene that NEVER goes quiet
            # is a reason to stop.
            async def settle(tag: str) -> tuple[dict[str, Any] | None, list[float]]:
                """Wait until two back-to-back captures of the CURRENT scene agree."""
                seen: list[float] = []
                result: dict[str, Any] | None = None
                for _ in range(12):
                    a = await shoot(f"p3_06_{tag}_a.png")
                    b = await shoot(f"p3_06_{tag}_b.png")
                    result = diff_mask(a, b)
                    if result is None:
                        return None, seen
                    result.pop("_mask", None)
                    seen.append(result["maskFraction"])
                    if result["maskFraction"] < 0.01:
                        break
                    await asyncio.sleep(15.0)
                return result, seen

            quiet, attempts = await settle("quiet")
            if quiet is None:
                chk("captures_decoded", False, "stability captures could not be decoded")
                return
            OUT["data"]["stability"] = quiet
            OUT["data"]["stabilityAttempts"] = attempts
            # A still scene against itself. Anything above a whisker means the apparatus is moving
            # and no A/B taken through it can be trusted.
            if not chk(
                "the_scene_is_QUIET_enough_to_measure",
                quiet is not None and quiet["maskFraction"] < 0.01,
                {"final": quiet, "attempts": attempts},
            ):
                OUT["data"]["abortReason"] = (
                    "two captures of an UNTOUCHED scene already differ, so the frame is not stable "
                    "-- most likely a VPB package scan or texture streaming is still running. "
                    "Re-run once VaM has settled; measuring through this produces confident "
                    "nonsense."
                )
                return

            before_status = await status(vam, person, ITEM)
            OUT["data"]["beforeStatus"] = before_status
            chk(
                "the_item_starts_NOT_worn",
                not before_status.get("active"),
                before_status,
            )
            shot_before = await shoot("p3_06_before.png")

            worn = body(
                await client.call_tool(
                    "vam_core_wear_item",
                    {"atom": person, "item": ITEM, "kind": "clothing", "timeout": 60},
                )
            )
            OUT["data"]["wearReport"] = worn
            # SETTLE AGAIN before photographing. worn=true is reported when the item's sub-storables
            # REGISTER, and run 2 proved that is EARLIER than the item being on screen -- the shot
            # taken straight afterwards showed a plain top while a later one showed the finished
            # dress. Waiting for the frame to stop changing is the honest way to photograph "the
            # item, loaded", and it is the same measurement the pre-check already trusts.
            after_quiet, after_attempts = await settle("postwear")
            OUT["data"]["postWearStability"] = after_quiet
            OUT["data"]["postWearAttempts"] = after_attempts
            chk(
                "the_scene_settled_AFTER_wearing_before_we_photographed_it",
                after_quiet is not None and after_quiet["maskFraction"] < 0.01,
                {"final": after_quiet, "attempts": after_attempts},
            )
            shot_after = await shoot("p3_06_after.png")

            after_status = await status(vam, person, ITEM)
            OUT["data"]["afterStatus"] = after_status
            chk(
                "the_PERSONS_OWN_catalog_says_the_item_is_active",
                bool(after_status.get("active")),
                after_status,
            )

            mask = diff_mask(shot_before, shot_after)
            if mask is None:
                chk("captures_decoded", False, {"before": shot_before, "after": shot_after})
                return
            garment = mask.pop("_mask")
            OUT["data"]["garmentDiff"] = mask
            chk("captures_decoded", True, {"size": [mask["width"], mask["height"]]})
            # A garment is thousands of pixels. The direction is not in doubt; the question is
            # whether ANY of the body changed.
            chk(
                "the_garment_is_VISIBLE_in_the_render",
                mask["maskPixels"] > 500,
                {"maskPixels": mask["maskPixels"], "maskFraction": mask["maskFraction"]},
            )
            # LOCALISED: a camera or lighting shift would move the background too.
            chk(
                "the_change_is_ON_THE_BODY_not_the_whole_frame",
                mask["backgroundFraction"] * 4 < mask["maskFraction"],
                {
                    "bodyFraction": mask["maskFraction"],
                    "backgroundFraction": mask["backgroundFraction"],
                },
            )

            # --- RECOLOUR A/B: only the colour param changes between these two frames -------------
            subs = (worn or {}).get("subStorables") or []
            targets = (worn or {}).get("recolourTargets") or []
            OUT["data"]["subStorables"] = subs
            OUT["data"]["recolourTargets"] = targets
            # Take the FIRST recolourTargets entry exactly as an agent would, rather than
            # re-filtering subStorables ourselves -- that tests the handoff, not our own cleverness.
            target = targets[0] if targets else None
            if not chk("the_wear_report_offers_a_recolour_target", target is not None, subs):
                return
            set_res = body(
                await client.call_tool(
                    "vam_core_set_param",
                    {
                        "atom": person,
                        "storable": target,
                        "param": "Diffuse Color",
                        "value": "#FF0000",
                    },
                )
            )
            OUT["data"]["recolourCall"] = set_res
            # Settle after the recolour too, for the same reason: a material change also takes
            # frames to land, and half of it would show up as noise in the sign test.
            red_quiet, red_attempts = await settle("postred")
            OUT["data"]["postRecolourStability"] = red_quiet
            OUT["data"]["postRecolourAttempts"] = red_attempts
            shot_red = await shoot("p3_06_red.png")
            shift = redness_shift(shot_after, shot_red, garment)
            OUT["data"]["rednessShift"] = shift
            if shift is None:
                chk("recolour_measured", False, "could not decode the recoloured capture")
                return
            # Threshold-free: the direction was predicted before the run, so a sign test settles it.
            chk(
                "the_recolour_REACHES_THE_RENDER",
                shift["moved"] > 0 and shift["z"] > 5,
                shift,
            )

            OUT["data"]["shots"] = {
                "before": shot_before,
                "after": shot_after,
                "red": shot_red,
            }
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
    print("[p3-06] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-06-wear-live-2026-07-27.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(OUT, f, indent=2, default=str)
    print(json.dumps(OUT, indent=2, default=str)[:5000], flush=True)
    print(f"[p3-06] evidence -> {out_path}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
