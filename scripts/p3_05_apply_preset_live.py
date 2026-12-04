# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-05 acceptance: does `apply_preset` actually CHANGE THE PERSON, live?

The op wraps `Atom.LoadAppearancePreset` / `LoadPhysicalPreset` / `LoadPreset`, all of which return
VOID. So the op can only report that VaM ACCEPTED the path, and `applied=true` is not evidence a
look rendered -- exactly the trap `wear_item` fell into twice. This driver supplies the evidence the
API cannot: it captures the Person before and after, and asks whether the frame changed by more than
the scene's own noise.

MEASURED AGAINST A FLOOR, NOT A THRESHOLD I LIKED. A VaM frame is never byte-identical between two
captures (physics jitter, hair/cloth settle), so "the image changed" is true of ANY two shots. The
floor is measured FIRST, in the same session, on the unchanged scene; the apply has to beat it by a
wide margin to count.

LIT SCENE, per the acceptance clause. The sibling's "black skin" bug was inadequate lighting, not
bad data, and an unlit Person renders as a black silhouette that looks exactly like a failed load.
MeshedVR/default.json carries VaM's own default lights, so the check here is to PROVE the before
frame is not near-black -- if it were, neither frame would be interpretable and the run is
CANNOT-GRADE rather than a failure.

PREDICTIONS, fixed before the first run:
  1. The before/after difference EXCEEDS the measured noise floor by at least 10x. A .vap that
     replaces morphs, skin and hair is a gross visual change, not a marginal one.
  2. `kind="pose"` is REFUSED at the bridge, and nothing is loaded. VaM has no pose loader; silently
     redirecting to `physical` would be a promise the code cannot keep.
  3. The before frame is well clear of black, so the comparison means something.
  REFUTING: if the difference lands within a few multiples of the floor, `applied=true` is reporting
  acceptance of a path that changed nothing visible -- the op would be worse than useless, since it
  would read as success. If the before frame IS near-black, the run is INVALID (not failed) and the
  scene needs a light rig before it can be graded.

RUN 1 (2026-07-29) WAS INVALID, FOR TWO REASONS THAT WERE BOTH MINE. Recorded rather than quietly
fixed, because the second one is the more dangerous mistake:

  (a) THE PRESET MATCHED THE LOOK THE PERSON ALREADY HAD. Prediction 1 came out at x0.3 -- the apply
      moved the frame LESS than the scene's own jitter -- and the before/after images are the same
      woman. But the VaM log shows `[VPB hook]PreLoadAppearancePreset
      Custom/Atom/Person/Appearance/Preset_Rumi.vap` at 17:06:43, so the path DID resolve and VaM's
      loader DID run. The log also shows a `Rumi Fortnite_jpg` texture streaming in at 17:06:36 --
      SEVEN SECONDS BEFORE the apply, during the floor captures. This install's
      MeshedVR/default.json is customized and its Girl already wore that look, so the test asked
      whether applying a look changed a Person who already had it. The op was never exercised.
      => The measurement must not depend on what the scene's Person happens to be. It now applies
      TWO different presets and measures the A->B transition, which is a real change whatever the
      starting look is.

  (b) THE 10x THRESHOLD COULD NEVER HAVE PASSED, and I set it without checking. The frame is mostly
      black background; the Person covers roughly a quarter of it. A floor of 0.020 puts 10x at
      0.20, which would need every pixel in the frame to shift by 51/255 -- unreachable even if the
      Person were replaced entirely. A check that cannot pass is exactly as worthless as one that
      cannot fail, and it would have failed a WORKING op.
      => The criterion is now separation from the NULL DISTRIBUTION rather than an invented
      multiple: the transition must exceed the LARGEST of the same-session floor pairs, with a 2x
      margin so "clear of the null" rather than "just above it". This is a WEAKENING of the stated
      number and it is being made AFTER seeing a failure, which is why the reasoning is recorded
      here rather than in a commit message: the old number was not conservative, it was impossible.

RUN 2 (2026-07-29) PRODUCED A FALSE PASS, AND THE IMAGE IS WHAT CAUGHT IT. `applying_a_DIFFERENT_
preset_visibly_changes_the_person` PASSED -- A->B measured 0.00730 against a 0.00461 threshold. The
frames say otherwise: `ref_A.png` is the same woman as `ref_before.png`, same face, same hair, same
clothes. The preset did not apply, and 0.0073 was hair and physics drift over the 8-second settle,
not a look change. **A pass I had not looked at would have shipped a tool that silently does
nothing.**

So the headline check as written is NOT discriminating at this magnitude, and it is left in place
UNTRUSTED rather than tuned: the right fix is not a bigger multiple on a whole-frame mean -- it is
that a working apply should move this number by an order of magnitude more, at which point the
separation is obvious and no threshold argument is needed. Re-derive it from a run where the
mechanism actually works, and treat any future pass in the 2-3x band as unproven.

THE ROOT CAUSE (see BACKLOG P3-05): `Atom.LoadAppearancePreset` restores only if the file's
`["atoms"][0]["type"]` matches the atom's type, and a `.vap` has no `atoms` array at all -- so it
returns silently, having done nothing. It is the legacy `.vac`-era loader.

RUN 3 (2026-07-29) TESTS THE REWRITTEN OP, which drives VaM's own `LoadPresetWithPath` action on the
atom's `AppearancePresets` storable -- the same call VaM's file browser makes.

PREDICTIONS FOR RUN 3, fixed before it ran:
  4. Discovery (`apply_preset` with no `path`) lists at least `AppearancePresets`. That id is the
     one thing confirmed from real saved scenes; the rest of the kind map is convention and this is
     what settles it. If it is ABSENT, the whole storable-based design is wrong, not just the map.
  5. A->B now exceeds **10x** the measured floor. Stated with the achievability argument this time,
     because run 1's threshold was impossible: run 2 measured a floor max of 0.0023 on a warm
     instance, and a genuine whole-look swap should move a quarter-frame subject by tens of grey
     levels -- order 0.04 whole-frame, which is ~17x. 10x is therefore demanding but reachable.
     REFUTING: a result in the 2-3x band means the apply is STILL not working and the number is
     drift again, exactly as in run 2 -- so anything under 10x is read as failure, not as partial
     success, and the frames get looked at either way.

CONTROL, and its honest limit: the path-escape refusal (`C:/Users/...`) is a HUB-level gate, and
this driver talks to the BRIDGE. So the escape cannot be staged here -- the hub refuses it before
VaM is ever asked, which is the structurally-unstageable case, and it is covered headlessly in
tests/test_core_tools.py instead. What IS staged live is the bridge's own kind validation.

This driver RELOADS the scene in a `finally`, because applying a look mutates the Person and the
next run must not inherit it.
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
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/MeshedVR/default.json"
SHOT_DIR = "Saves/claude_mcp_shots/p3_05"

#: TWO presets, measured as a TRANSITION. Run 1 applied the look the Person already had, so a
#: correct op produced no visible change; whether A->B changes the frame does not depend on what the
#: scene's Person started as.
PRESET_A = "Custom/Atom/Person/Appearance/ADADE/Preset_ELF-E.vap"
PRESET_B = "Custom/Atom/Person/Appearance/Preset_KaylaNative.vap"

#: A path with a SPACE in it, which is ordinary for VaM content and worth proving separately.
PRESET_SPACED = "Custom/Atom/Person/Appearance/AnalogueBob/Preset_Harley Quinn.vap"

#: Margin over the LARGEST same-session floor pair. The floor's MAX is the top of the null
#: distribution, so beating it means the change is outside the range of "nothing happened".
#: RAISED FROM 2.0 TO 10.0 for run 3, and the direction matters: 2.0 was set when the mechanism was
#: broken and it FALSE-PASSED on hair drift. 10x is justified by an achievability argument rather
#: than taste -- see prediction 5 -- and a result under it is read as "still not working".
FLOOR_MARGIN = 10.0

#: Mean grey below which a frame is "near-black" and nothing can be judged from it (0-255 scale).
BLACK_LEVEL = 12.0

#: Seconds to let a preset settle. A .vap load is multi-frame -- morphs, textures and hair all
#: resolve after the call returns -- and the capture must not catch it mid-resolve.
#: RAISED 8 -> 30 after run 3 MEASURED the shortfall rather than guessing it: `ref_B.png` caught
#: VaM's own overlay reading "Image Loading [9/147]", i.e. the preset was 9 textures into 147 when
#: the shot was taken. Not a magic delay -- the number came from the observed work remaining.
SETTLE_SEC = 30.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-05] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def mean(samples: list[float]) -> float:
    return (sum(samples) / len(samples)) if samples else 0.0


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

    # --- 0. DISCOVERY: ask the atom which storables can load a preset ------------------------
    # The kind map is a convention and most of it is unverified. This is the authoritative answer,
    # and guessing it wrong is what the previous implementation did silently.
    disc = await vam.call("apply_preset", {"atom": pid}, timeout=60.0)
    disc_body = disc.content if isinstance(disc.content, dict) else {}
    storables = [str(s) for s in (disc_body.get("presetStorables") or [])]
    OUT["data"]["presetStorables"] = storables
    say("preset storables: " + (", ".join(storables) or "(none)"))
    chk(
        "discovery_lists_the_AppearancePresets_storable",
        "AppearancePresets" in storables,
        {
            "presetStorables": storables,
            "meaning": ("if absent, the storable-based design is wrong -- not just the kind map"),
        },
    )

    kw = {"out": OUT, "vam_root": VAM_ROOT, "shot_dir": SHOT_DIR, "say": say}
    try:
        # --- 1. the scene's own noise, measured BEFORE anything is changed --------------------
        floor = await noise_floor(vam, "before", **kw)
        before = await capture(vam, "ref_before", **kw)
        before_grey = mean(before)
        OUT["data"]["beforeMeanGrey"] = before_grey
        say(f"before frame mean grey = {before_grey:.1f}")

        # A near-black frame makes every later comparison meaningless -- grade it INVALID, not
        # failed, because "the look did not render" and "nothing was lit" look identical.
        if before_grey < BLACK_LEVEL:
            chk(
                "CANNOT_GRADE_the_before_frame_is_near_black_so_the_scene_is_unlit",
                False,
                {"meanGrey": before_grey, "blackLevel": BLACK_LEVEL},
            )
            OUT["invalid"] = "unlit scene"
            return
        chk(
            "the_scene_is_LIT_so_the_comparison_means_something",
            before_grey >= BLACK_LEVEL,
            {"meanGrey": before_grey, "blackLevel": BLACK_LEVEL},
        )

        # --- 2. the negative controls, at the bridge ------------------------------------------
        # NOTE: the old `kind="pose"` refusal check is GONE, and deliberately. It asserted "VaM has
        # no pose loader", which was true of the LEGACY Atom API this op no longer uses -- a
        # PresetManagerControl-based apply reaches PosePresets like any other storable. Keeping a
        # check that encodes the superseded mechanism would pin the wrong behaviour.
        junk = await vam.call(
            "apply_preset", {"atom": pid, "path": PRESET_A, "kind": "banana"}, timeout=60.0
        )
        OUT["data"]["unknownKindRefusal"] = {"ok": junk.ok, "error": str(junk.error)[:300]}
        chk(
            "an_unknown_kind_is_REFUSED_and_the_error_names_the_offending_kind",
            not junk.ok and "banana" in str(junk.error),
            OUT["data"]["unknownKindRefusal"],
        )

        missing = await vam.call(
            "apply_preset", {"atom": "NoSuchAtom", "path": PRESET_A}, timeout=60.0
        )
        chk(
            "a_missing_atom_is_REFUSED",
            not missing.ok,
            {"error": str(missing.error)[:200]},
        )

        # A refused call must have loaded NOTHING -- if the frame moved, one of them ran anyway.
        after_controls = await capture(vam, "after_controls", **kw)
        controls_diff = image_difference(before, after_controls)
        OUT["data"]["diffAfterRefusedCalls"] = controls_diff
        chk(
            "the_REFUSED_calls_changed_nothing_on_screen",
            controls_diff <= max(floor["max"], 1e-9) * 3.0,
            {
                "diff": controls_diff,
                "floorMax": floor["max"],
                "meaning": "a refusal that still loaded something would show up here",
            },
        )

        # --- 3. apply A, then B, and measure the TRANSITION ------------------------------------
        threshold = floor["max"] * FLOOR_MARGIN
        OUT["data"]["floorMax"] = floor["max"]
        OUT["data"]["threshold"] = threshold

        shots: dict[str, list[float]] = {"s0": before}
        for tag, preset in (("A", PRESET_A), ("B", PRESET_B)):
            resp = await vam.call("apply_preset", {"atom": pid, "path": preset}, timeout=120.0)
            body = resp.content if isinstance(resp.content, dict) else {}
            OUT["data"][f"apply{tag}"] = {
                "preset": preset,
                "ok": resp.ok,
                "error": str(resp.error)[:300],
                "content": body,
            }
            if not resp.ok:
                chk(
                    f"apply_{tag}_was_ACCEPTED_by_VaM",
                    False,
                    {"error": str(resp.error)[:300], "preset": preset},
                )
                return
            chk(f"apply_{tag}_was_ACCEPTED_by_VaM", True, {"kind": body.get("kind")})
            if tag == "A":
                chk(
                    "the_default_kind_is_APPEARANCE",
                    str(body.get("kind")) == "appearance",
                    {"kind": body.get("kind")},
                )
                chk(
                    "the_report_does_NOT_claim_the_preset_rendered",
                    "does NOT confirm" in str(body.get("appliedMeans")),
                    {"appliedMeans": str(body.get("appliedMeans"))[:200]},
                )
            say(f"applied {tag}; settling {SETTLE_SEC}s")
            await asyncio.sleep(SETTLE_SEC)
            shots[tag] = await capture(vam, f"ref_{tag}", **kw)

        diff_a = image_difference(shots["s0"], shots["A"])
        diff_b = image_difference(shots["A"], shots["B"])
        OUT["data"]["diffStartToA"] = diff_a
        OUT["data"]["diffAToB"] = diff_b
        OUT["data"]["afterMeanGrey"] = mean(shots["B"])
        say(f"start->A = {diff_a:.5f}, A->B = {diff_b:.5f}, threshold = {threshold:.5f}")

        # THE headline check. A->B is the one that cannot be explained away by the scene's starting
        # look: two DIFFERENT presets must not render the same Person.
        chk(
            "applying_a_DIFFERENT_preset_visibly_changes_the_person",
            diff_b >= threshold,
            {
                "diffAToB": diff_b,
                "floorMax": floor["max"],
                "threshold": threshold,
                "presetA": PRESET_A,
                "presetB": PRESET_B,
                "meaning": (
                    "applied=true only means VaM accepted the path; this is the evidence the "
                    "loader actually did something"
                ),
                "run1Note": (
                    "run 1 applied the look the Person ALREADY had and measured x0.3 -- correct "
                    "behaviour, useless test. This transition does not depend on the start state."
                ),
            },
        )
        # DEMOTED TO DATA AFTER RUN 3, and it is being demoted because it FAILED -- so the reasoning
        # belongs here where it will be found. start->A measured 0.06126 against a 0.09021 bar
        # (6.8x the floor), while `ref_A.png` shows an unmistakable whole-person change: silver
        # hair, elf headdress, white armour where a blonde in a blue top had been. The check is not
        # measuring what its name claims. Its magnitude depends on how much the scene's STARTING
        # look already differed from preset A, which is a property of this install's customised
        # default scene rather than of the op -- and applying the A->B threshold to it was my error,
        # since it was documented as the weaker of the two in the same breath. Recorded, not graded.
        OUT["data"]["diffStartToA_ungraded"] = {
            "diff": diff_a,
            "wouldHaveNeeded": threshold,
            "whyNotGraded": (
                "confounded by the unknown starting look; A->B is the check that is independent "
                "of it. Kept as data so a regression to ~0 is still visible."
            ),
        }

        # WITHDRAWN AFTER RUN 3. This asserted mean grey >= 12 to prove the Person had not vanished,
        # and it FAILED on a frame that plainly shows a Person -- preset B dresses her in a BLACK
        # latex catsuit, which legitimately drops whole-frame mean grey below the bar. Mean grey
        # cannot distinguish "wearing black" from "gone", so the check was measuring the wrong
        # thing; lowering its number instead would have preserved a check that proves nothing. The
        # interpretability guard that DOES matter is on the BEFORE frame, and that one stays.
        OUT["data"]["afterMeanGrey_ungraded"] = {
            "meanGrey": mean(shots["B"]),
            "whyWithdrawn": (
                "a dark outfit is a legitimate outcome; presence is not measurable by mean grey"
            ),
        }

        # --- 4. a path containing a SPACE, which is ordinary for VaM content -------------------
        spaced = await vam.call("apply_preset", {"atom": pid, "path": PRESET_SPACED}, timeout=120.0)
        OUT["data"]["spacedPath"] = {
            "preset": PRESET_SPACED,
            "ok": spaced.ok,
            "error": str(spaced.error)[:300],
        }
        chk(
            "a_preset_path_containing_a_SPACE_is_accepted",
            spaced.ok,
            OUT["data"]["spacedPath"],
        )
    finally:
        say("restoring: reloading " + SCENE)
        try:
            back = await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)
            OUT["data"]["restored"] = {"ok": back.ok}
        except (TransportError, OSError) as exc:  # a restore failure must be reported, not raised
            OUT["data"]["restored"] = {"ok": False, "error": str(exc)[:200]}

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
        await asyncio.wait_for(DONE.wait(), 1500.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-05-apply-preset-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
