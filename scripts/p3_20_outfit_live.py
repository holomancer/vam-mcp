# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-20 acceptance: can an agent take a dressed Person OUT of an outfit and BACK, judged by render?

The clause names three things the surface lacked: seeing what is ALREADY worn, taking it all off,
and material control richer than one 'Diffuse Color'. This drives all three end to end against a
real outfit, and every claim is checked twice -- once by the op's own report, once by an
INDEPENDENT re-listing or a frame.

WHY GothTrad.json: its Person carries nine ADDRESSED clothing items, so an item can be named and
re-worn. MeshedVR/default.json declares its clothing by bare DISPLAY NAME, which is not addressable
-- a strip would be provable there but the re-dress would not.

WHY kind="clothing" FOR THE STRIP, not "both": it makes the run discriminating in a way "take
everything off" is not. If `kind` were ignored the hair would go too, and BOTH the re-listing and
the frame would show it. A full strip cannot distinguish a working `kind` from an ignored one.

PREDICTIONS, fixed before the first run:
  1. `worn_items` lists SEVERAL clothing items and reports materialStorables for at least one --
     the recolour targets an agent cannot otherwise discover. If it lists none while the render
     shows a dressed woman, the op is reading the wrong signal and the capability is not there.
  2. The strip moves the frame by much more than the scene's own noise, and `wornAfter` counted
     from a RE-READ agrees with an independent `worn_items` call. If the number agrees but the
     frame does not move, remove_all_worn is reporting a strip that did not render.
  3. The HAIR SURVIVES a kind="clothing" strip -- still listed, still visible. Refuting: if the
     hair goes, `kind` is decorative and the tool cannot do the most common outfit change.
  4. A named item can be put back on and is then listed again by `worn_items`.
  5. Recolouring through a materialStorable that `worn_items` HANDED BACK visibly changes the
     frame. This is the material half of the clause: if the ids are not actionable, reporting them
     is worse than saying nothing, because an agent will act on them.
  6. `restore` of the checkpoint taken first brings the ORIGINAL worn set back, uid for uid.

  ON THE FRAME THRESHOLDS: separation from the null distribution -- the largest same-session floor
  pair -- with a 3x margin, NOT an invented multiple of the mean. P3-05 recorded why: a 10x-of-mean
  threshold there was arithmetically unreachable and would have failed a working op. 3x is chosen
  because no prior measurement of THIS change magnitude exists to derive a bigger one from; the
  achieved ratio is reported so the next run can raise it from data. Per that same precedent, a
  result landing in the 3-5x band is to be read as UNPROVEN rather than passed, and the images
  looked at.

  THE RESTORE IS GRADED BY STATE, NOT BY THE FRAME. A scene reload re-settles hair, cloth and
  physics, so "the frame came back" has no threshold I can justify in advance. The worn-set
  comparison is exact and cannot be fudged; the frame diff is recorded as evidence beside it.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_capture import capture, noise_floor  # noqa: E402
from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.acceptance import image_difference  # noqa: E402
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.lighting import light_plan  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/GothTrad.json"
SHOT_DIR = "Saves/claude_mcp_shots/p3_20"
CHECKPOINT_DIR = "Saves/vam_mcp/checkpoints"

#: Margin over the LARGEST same-session floor pair. See the module docstring on why 3x and why a
#: 3-5x result is unproven rather than passing.
FLOOR_MARGIN = 3.0

#: Readability floor, on the 99th PERCENTILE of the frame's grey samples rather than the mean.
#:
#: RUN 2 FAILED ON A MEAN AND THE IMAGE REFUTED IT. `ref_dressed.png` shows a fully lit woman --
#: corset, plaid skirt, fishnets, all clearly readable -- while the mean grey read 5.99, under the
#: mean-based floor of 12 that the sibling driver uses. The mean was not measuring lighting. This
#: scene has NO ENVIRONMENT: the background is pure black and the subject covers about 8% of the
#: frame, so a well-lit Person cannot move a whole-frame mean much above single digits. Measured on
#: this frame: p50=0, p90=0, p95=53, p99=128, max=171.
#:
#: So the statistic is the p99, which asks the question actually worth asking -- is there a lit
#: SUBJECT in frame -- and separates cleanly: 128 here against a threshold of 60, while a genuinely
#: unlit Person (the black-silhouette failure this guards against) has no bright pixels at all and
#: lands near zero. The mean-based gate is left alone in the sibling driver, whose scene has an
#: environment filling the frame; this is a different scene needing a different statistic, not a
#: weakened one.
SUBJECT_LEVEL = 60.0

#: Seconds for cloth/hair to settle after a wardrobe change, before capturing. Wardrobe changes are
#: multi-frame: the mesh instantiates, then drapes.
SETTLE_SEC = 8.0

#: A colour no VaM outfit is by default, so a recolour cannot be confused with the item's own look.
RECOLOUR_TO = "#00ff00"

#: Garment keywords in rough order of how much of the frame they cover, most first. Used ONLY to
#: pick the fixture item whose re-wear and recolour are judged from a frame -- see the selection
#: comment in run() for why "not small" turned out to be the wrong rule.
BIG_GARMENTS = ("skirt", "dress", "gown", "corset", "coat", "top", "shirt", "pants", "suit")

#: Items too small for a frame diff to say anything about, whatever the tool does.
SMALL_ITEMS = ("piercing", "earring", "nail", "lash", "choker", "collar", "ring", "bracelet")

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-20] " + msg, flush=True)


def p99(samples: list[float]) -> float:
    """The 99th-percentile grey. See SUBJECT_LEVEL for why this and not the mean."""
    if not samples:
        return 0.0
    ordered = sorted(samples)
    return ordered[max(0, int(len(ordered) * 0.99) - 1)]


def colour_of(body: Any) -> str:
    """The readable colour out of a get_param reply.

    A COLOUR param does not answer with `value`. Probed live: `get_param` on 'Diffuse Color'
    returns {h, s, v, rgb} -- the HSV VaM stores plus a hex convenience. Run 4 read `value`, got
    None on both sides of the write, and reported "the recolour did not take" about a recolour that
    had moved the frame by 7.8x the noise floor. The tool was right and the driver was wrong.
    """
    if not isinstance(body, dict):
        return ""
    return str(body.get("rgb") or body.get("value") or "")


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


async def worn(vam: Any, pid: str, kind: str | None = None) -> dict[str, Any]:
    """One `worn_items` call, normalised to {uids, rows, count}."""
    args: dict[str, Any] = {"atom": pid}
    if kind:
        args["kind"] = kind
    resp = await vam.call("worn_items", args, timeout=120.0)
    body = resp.content if isinstance(resp.content, dict) else {}
    rows = list(body.get("items") or [])
    return {
        "ok": resp.ok,
        "error": str(resp.error)[:200],
        "count": int(str(body.get("count") or 0)),
        "rows": rows,
        "uids": sorted(str(r.get("uid") or "") for r in rows),
        "clothing": sorted(str(r.get("uid")) for r in rows if r.get("kind") == "clothing"),
        "hair": sorted(str(r.get("uid")) for r in rows if r.get("kind") == "hair"),
        "signals": sorted({str(r.get("wornSignal")) for r in rows}),
    }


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
    say("VaM ready; loading " + SCENE)
    await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)

    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    person = next((a for a in (content.get("items") or []) if str(a.get("type")) == "Person"), None)
    if person is None:
        chk("CANNOT_GRADE_no_Person_in_the_scene", False, {})
        DONE.set()
        return
    pid = str(person.get("id"))
    OUT["data"]["person"] = pid
    say("person = " + pid)

    kw = {"out": OUT, "vam_root": VAM_ROOT, "shot_dir": SHOT_DIR, "say": say}

    # --- 0. the negative controls, BEFORE anything is mutated ---------------------------------
    # Run first for the reason P3-36 records: a refusal proven after a mutation cannot show the
    # refusal changed nothing.
    bad_kind = await vam.call("worn_items", {"atom": pid, "kind": "shoes"}, timeout=60.0)
    chk(
        "an_unknown_kind_is_REFUSED_rather_than_silently_treated_as_both",
        not bad_kind.ok,
        {"error": str(bad_kind.error)[:200]},
    )
    not_person = await vam.call("worn_items", {"atom": "NOPE_no_such_atom"}, timeout=60.0)
    chk(
        "an_atom_that_does_not_exist_is_REFUSED",
        not not_person.ok,
        {"error": str(not_person.error)[:200]},
    )

    # --- 1. SEE what is worn ------------------------------------------------------------------
    baseline = await worn(vam, pid)
    OUT["data"]["baseline"] = baseline
    say(
        f"baseline: {baseline['count']} worn ({len(baseline['clothing'])} clothing, "
        f"{len(baseline['hair'])} hair), signals={baseline['signals']}"
    )
    with_mats = [r for r in baseline["rows"] if r.get("materialStorables")]
    if not chk(
        "worn_items_LISTS_the_outfit_and_names_RECOLOUR_targets_for_it",
        baseline["ok"] and len(baseline["clothing"]) >= 2 and len(with_mats) >= 1,
        {
            "clothing": len(baseline["clothing"]),
            "hair": len(baseline["hair"]),
            "rowsWithMaterialStorables": len(with_mats),
            "sample": with_mats[0] if with_mats else None,
        },
    ):
        return

    # --- 1b. LIGHT THE SUBJECT -----------------------------------------------------------------
    # RUN 1 (2026-07-29) was CANNOT-GRADE: GothTrad.json renders at mean grey 5.9, well under the
    # readable floor, and the driver correctly refused to compare frames it could not read. That is
    # the scene, not the tools -- `worn_items` had already listed all ten items correctly.
    #
    # A probe against the warm instance then MEASURED the cheap fix and rejected it: lifting
    # CoreControl/GlobalLighting to masterIntensity 1.5 / diffuse 1.1 moved the frame only 5.98 ->
    # 10.0, still under the floor. That matches what the sibling project recorded -- scene GI is
    # uniform ambient and does not really light a Person -- so the ambient lift is not used here.
    #
    # The rig comes from `vam_mcp.lighting.light_plan`, IMPORTED rather than reinvented: it is the
    # same plan `add_light_rig` builds, including renderType=ForcePixel (without which a key light
    # silently degrades to vertex lighting). The hub composite itself is not reachable from here --
    # a driver speaks to the bridge, and add_light_rig is a CoreDispatcher method -- so its three
    # wire calls are mirrored, not its logic.
    # Captured BEFORE the rig so the rig's contribution is MEASURED, not asserted. Run 2 claimed
    # "the light rig made the scene readable" on no evidence at all -- the Person may have been lit
    # by the scene's own lights the whole time, and a check whose name credits the rig would have
    # been a claim I never tested.
    pre_rig = await capture(vam, "ref_pre_rig", **kw)
    OUT["data"]["preRigP99"] = p99(pre_rig)

    head = person.get("headPosition") or {}
    aim = (
        float(head.get("x", 0.0)),
        float(head.get("y", 1.4)),
        float(head.get("z", 0.0)),
    )
    OUT["data"]["lightAim"] = {"x": aim[0], "y": aim[1], "z": aim[2]}
    lit_uids: list[str] = []
    for spec in light_plan(aim):
        add = await vam.call(
            "add_atom",
            {
                "type": "InvisibleLight",
                "id": "P320Light" + spec.name,
                "position": {"x": spec.position[0], "y": spec.position[1], "z": spec.position[2]},
            },
            timeout=90.0,
        )
        add_body = add.content if isinstance(add.content, dict) else {}
        uid = str(add_body.get("created") or "")
        if not uid:
            say(f"  light {spec.name}: NOT created ({str(add.error)[:120]})")
            continue
        lit_uids.append(uid)
        for param, value in spec.params.items():
            await vam.call(
                "set_param",
                {"atom": uid, "storable": "Light", "param": param, "value": value},
                timeout=60.0,
            )
        await vam.call(
            "set_transform",
            {
                "atom": uid,
                "controller": "control",
                "rotation": {"x": spec.rotation[0], "y": spec.rotation[1], "z": spec.rotation[2]},
            },
            timeout=60.0,
        )
    OUT["data"]["lightRig"] = lit_uids
    say(f"light rig: {len(lit_uids)} lights aimed at {aim}")
    await asyncio.sleep(3.0)

    floor = await noise_floor(vam, "dressed", **kw)
    dressed = await capture(vam, "ref_dressed", **kw)
    bright = p99(dressed)
    OUT["data"]["dressedP99"] = bright
    OUT["data"]["dressedMeanGrey"] = (sum(dressed) / len(dressed)) if dressed else 0.0
    OUT["data"]["floorMax"] = floor["max"]
    OUT["data"]["rigContributionP99"] = bright - OUT["data"]["preRigP99"]
    say(
        f"readability: p99 {OUT['data']['preRigP99']:.0f} (pre-rig) -> {bright:.0f} (with "
        f"{len(lit_uids)} lights), mean grey {OUT['data']['dressedMeanGrey']:.1f}"
    )
    if bright < SUBJECT_LEVEL:
        chk(
            "CANNOT_GRADE_no_lit_SUBJECT_in_frame_so_nothing_can_be_read_from_it",
            False,
            {"p99": bright, "threshold": SUBJECT_LEVEL, "lights": len(lit_uids)},
        )
        OUT["invalid"] = "unlit subject"
        return
    chk(
        "there_is_a_LIT_SUBJECT_in_frame_so_the_comparisons_mean_something",
        True,
        {
            "p99": bright,
            "threshold": SUBJECT_LEVEL,
            "meanGreyWhichWouldMISREADThisAsUnlit": OUT["data"]["dressedMeanGrey"],
            "preRigP99": OUT["data"]["preRigP99"],
            "rigContribution": OUT["data"]["rigContributionP99"],
            "lights": len(lit_uids),
        },
    )

    # --- 2. checkpoint, so "and back" is provable ---------------------------------------------
    ckpt = await vam.call("checkpoint", {"label": "p3-20"}, timeout=120.0)
    ck_body = ckpt.content if isinstance(ckpt.content, dict) else {}
    rel = str(ck_body.get("checkpoint") or "")
    OUT["data"]["checkpoint"] = ck_body
    if not chk(
        "a_checkpoint_exists_to_come_BACK_to",
        ckpt.ok and rel.startswith(CHECKPOINT_DIR + "/") and (VAM_ROOT / rel).exists(),
        {"reported": rel, "error": str(ckpt.error)[:200]},
    ):
        return

    # --- 3. STRIP the clothing, keeping the hair ----------------------------------------------
    strip = await vam.call("remove_all_worn", {"atom": pid, "kind": "clothing"}, timeout=180.0)
    strip_body = strip.content if isinstance(strip.content, dict) else {}
    OUT["data"]["strip"] = strip_body
    say(
        f"strip: before={strip_body.get('wornBefore')} after={strip_body.get('wornAfter')} "
        f"removed={strip_body.get('removed')} stillWorn={len(strip_body.get('stillWorn') or [])}"
    )
    if not chk("the_strip_call_was_accepted", strip.ok, {"error": str(strip.error)[:200]}):
        return

    await asyncio.sleep(SETTLE_SEC)
    stripped_shot = await capture(vam, "ref_stripped", **kw)
    strip_diff = image_difference(dressed, stripped_shot)
    after = await worn(vam, pid)
    OUT["data"]["afterStrip"] = after
    OUT["data"]["diffDressedToStripped"] = strip_diff
    say(f"stripped: frame diff={strip_diff:.5f} vs floor max {floor['max']:.5f}")

    # The op's own arithmetic and an INDEPENDENT re-listing must agree. Either alone could be
    # self-consistent and wrong.
    chk(
        "the_strip_is_confirmed_by_an_INDEPENDENT_relisting_not_just_its_own_count",
        len(after["clothing"]) == 0
        and int(str(strip_body.get("wornAfter") or -1)) == 0
        and int(str(strip_body.get("removed") or 0)) == len(baseline["clothing"]),
        {
            "relistedClothing": len(after["clothing"]),
            "opWornAfter": strip_body.get("wornAfter"),
            "opRemoved": strip_body.get("removed"),
            "baselineClothing": len(baseline["clothing"]),
        },
    )
    chk(
        "the_strip_is_VISIBLE_in_the_render_not_only_in_the_report",
        strip_diff > (floor["max"] or 0.0) * FLOOR_MARGIN,
        {
            "diff": strip_diff,
            "floorMax": floor["max"],
            "ratio": (strip_diff / floor["max"]) if floor["max"] else None,
            "margin": FLOOR_MARGIN,
            "note": "a ratio in the 3-5x band is UNPROVEN -- look at the images",
        },
    )
    # Prediction 3. The whole point of the `kind` argument.
    chk(
        "kind_clothing_LEFT_THE_HAIR_ON",
        len(baseline["hair"]) > 0 and after["hair"] == baseline["hair"],
        {"before": baseline["hair"], "after": after["hair"]},
    )

    # --- 4. put a NAMED item back on -----------------------------------------------------------
    # WHICH item, and why it is chosen rather than taken in list order. The re-wear and recolour
    # checks are graded on a FRAME DIFF, so the subject has to be something the frame can show.
    # Run 1 listed this Person's outfit and the first entry alphabetically was "Belly Piercing
    # Basic 3" -- a handful of pixels. A frame threshold on that could not have passed however
    # perfectly the tools worked, which is the same unachievable-threshold trap P3-05 recorded.
    # So: prefer a GARMENT, fall back to list order, and record which rule fired.
    # RUN 3 SHOWED THE FIRST VERSION OF THIS RULE WAS NOT ENOUGH. It excluded piercings, which left
    # "Choker 01" first alphabetically -- a neck band. Recolouring it moved the frame by 0.00004,
    # under even the noise floor, and the check failed for a reason that says nothing about the
    # tool. Excluding small things is not the same as choosing a big one, so the rule now RANKS by
    # garment keyword and only falls back to exclusion.
    ordered = [c for kw in BIG_GARMENTS for c in baseline["clothing"] if kw in c.lower()]
    rest = [c for c in baseline["clothing"] if not any(w in c.lower() for w in SMALL_ITEMS)]
    item = (ordered or rest or baseline["clothing"])[0]
    OUT["data"]["itemChoice"] = {
        "chosen": item,
        "rule": "big-garment" if ordered else ("not-small" if rest else "first-listed"),
        "why": (
            "the re-wear and RECOLOUR checks are graded on a frame diff, so the subject has to be "
            "something the frame can show; this is a fixture choice, not tool behaviour"
        ),
        "candidates": ordered[:3],
    }
    OUT["data"]["reworn"] = item
    say("re-wearing " + item)
    wear = await vam.call(
        "wear_item", {"atom": pid, "item": item, "kind": "clothing", "timeout": 60.0}, timeout=180.0
    )
    wear_body = wear.content if isinstance(wear.content, dict) else {}
    OUT["data"]["wear"] = wear_body
    await asyncio.sleep(SETTLE_SEC)
    redressed = await worn(vam, pid)
    OUT["data"]["afterRewear"] = redressed
    row = next((r for r in redressed["rows"] if str(r.get("uid")) == item), None)
    chk(
        "a_NAMED_item_goes_back_on_and_worn_items_LISTS_it_again",
        wear.ok and row is not None,
        {"item": item, "wearStatus": wear_body.get("status"), "relisted": row is not None},
    )

    # --- 5. the MATERIAL half: are the reported ids ACTIONABLE? --------------------------------
    mats = [str(m) for m in ((row or {}).get("materialStorables") or [])]
    if mats:
        # TWO OBSERVABLES, because one cannot tell the two failure modes apart. Run 3 measured a
        # frame diff of 0.00004 on a choker and there was no way to say whether the colour had not
        # taken or the item was simply too small to see. The read-back answers the first question
        # and the frame answers the second.
        pre_colour = await capture(vam, "ref_before_recolour", **kw)
        was = await vam.call(
            "get_param",
            {"atom": pid, "storable": mats[0], "param": "Diffuse Color"},
            timeout=60.0,
        )
        was_body = was.content if isinstance(was.content, dict) else {}
        setr = await vam.call(
            "set_param",
            {"atom": pid, "storable": mats[0], "param": "Diffuse Color", "value": RECOLOUR_TO},
            timeout=60.0,
        )
        await asyncio.sleep(3.0)
        now = await vam.call(
            "get_param",
            {"atom": pid, "storable": mats[0], "param": "Diffuse Color"},
            timeout=60.0,
        )
        now_body = now.content if isinstance(now.content, dict) else {}
        post_colour = await capture(vam, "ref_recoloured", **kw)
        colour_diff = image_difference(pre_colour, post_colour)
        read_back_changed = colour_of(now_body) != colour_of(was_body)
        OUT["data"]["recolour"] = {
            "storable": mats[0],
            "ok": setr.ok,
            "error": str(setr.error)[:200],
            "diff": colour_diff,
            "before": colour_of(was_body),
            "after": colour_of(now_body),
        }
        say(
            f"recolour via {mats[0]}: {colour_of(was_body)} -> {colour_of(now_body)}, "
            f"frame diff={colour_diff:.5f}"
        )
        chk(
            "a_materialStorable_worn_items_REPORTED_actually_recolours_the_item",
            setr.ok and read_back_changed and colour_diff > (floor["max"] or 0.0) * FLOOR_MARGIN,
            {
                "storable": mats[0],
                "readBackChanged": read_back_changed,
                "before": colour_of(was_body),
                "after": colour_of(now_body),
                "diff": colour_diff,
                "floorMax": floor["max"],
                "ratio": (colour_diff / floor["max"]) if floor["max"] else None,
                "note": (
                    "read-back changed but frame did not => the item is too small to judge from a "
                    "frame, not a broken recolour; frame moved but read-back did not => the write "
                    "did something other than what it claimed"
                ),
            },
        )
    else:
        chk(
            "CANNOT_GRADE_the_reworn_item_reported_no_materialStorables_to_recolour",
            False,
            {"item": item, "row": row},
        )

    # --- 6. ...AND BACK ------------------------------------------------------------------------
    rst = await vam.call("restore", {"checkpoint": rel}, timeout=400.0)
    OUT["data"]["restore"] = {"ok": rst.ok, "error": str(rst.error)[:250]}
    if not chk("the_restore_call_was_accepted", rst.ok, OUT["data"]["restore"]):
        return
    await asyncio.sleep(SETTLE_SEC)

    # The atom uid can change across a scene reload, which is exactly why list_atoms exists.
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    person2 = next(
        (a for a in (content.get("items") or []) if str(a.get("type")) == "Person"), None
    )
    pid2 = str(person2.get("id")) if person2 else pid
    OUT["data"]["personAfterRestore"] = pid2

    final = await worn(vam, pid2)
    final_shot = await capture(vam, "ref_restored", **kw)
    OUT["data"]["afterRestore"] = final
    OUT["data"]["diffDressedToRestored"] = image_difference(dressed, final_shot)
    say(
        f"restored: {final['count']} worn; frame-vs-dressed "
        f"diff={OUT['data']['diffDressedToRestored']:.5f}"
    )
    chk(
        "restore_brings_the_ORIGINAL_worn_set_back_uid_for_uid",
        final["uids"] == baseline["uids"],
        {
            "baseline": baseline["uids"],
            "final": final["uids"],
            "frameDiffRecordedAsEvidenceNotAsAThreshold": OUT["data"]["diffDressedToRestored"],
        },
    )

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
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
        await asyncio.wait_for(DONE.wait(), 1800.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-20-outfit-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
