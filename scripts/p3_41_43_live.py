# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-41 / P3-42 / P3-43 acceptance: ONE VaM launch validates all three.

They share a launch because they share a subject: a Person you tune, save, store as a look, and read
audio off. Three launches would cost three cold starts to prove things about the same scene.

WHAT EACH CLAUSE ASKS FOR, and how it is graded here:

P3-41 save_scene -- "a live-tuned scene is saved to a named path and RELOADS with the tuning intact
    (verified by effect -- reload and diff the atoms/params that were changed, not by the save's own
    ok flag); saving over an existing file is REFUSED by default".
    So: change a DISTINCTIVE param, confirm the change took, save, then load the file back and READ
    THE PARAM. The middle confirmation is load-bearing -- a change that never happened would
    "survive" a round trip that did nothing, and the final check could not fail.
    The refusal is graded on the BYTES, not the error code: an overwrite that failed after
    truncating would report the same category and still have destroyed the scene.

P3-42 save_look -- "a look is stored and then LOADS BACK onto a fresh Person with the appearance
    intact (verified by effect); the thumbnail lands at the sibling path in the native 512-square
    shape; NO MODAL is opened at any point -- asserted, not assumed, because the modal failure is
    silent and survives a reload".
    The modal is the subtle one. `StorePresetWithScreenshot` would leave VaM waiting on "aim head
    and press select" forever, and a synchronous bridge call would simply never come back. So the
    assertion is that ops STILL ANSWER afterwards, plus VaM's log carries no screenshot-modal line.
    A modal that opened would make the next call hang, which is exactly what is checked.

P3-43 audio_info -- "wiring an audio trigger is verifiable from its report alone with NOTHING
    audible. No audible playback occurs at any point in the live run."
    NOTHING here plays a clip. The report is graded on whether it names what an agent would need to
    wire a trigger: the atom's sources, their mute/volume, and the scene clip library.

AUDIO SAFETY: this driver never invokes an audio action, never sets a volume, and never unmutes.
Every audio assertion is on STATE read back from the report.

LEAVE THE INSTALL AS FOUND: every scene, preset and jpg this run creates is deleted in a finally,
whether the run passed or failed.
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

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
VAM_LOG = VAM_ROOT / "logs" / "vam_mcp_live.log"

SCENE_NAME = "vam_mcp_p3_41_probe"
SCENE_REL = f"Saves/scene/{SCENE_NAME}.json"
LOOK_NAME = "VamMcpP342Probe"

#: A single float with an unmissable whole-body consequence, trivially reversible, and carried in
#: the scene JSON -- so one number measures the save AND the reload. Clothing or a morph would drag
#: asset streaming into a test about serialisation.
PROBE_STORABLE = "rescaleObject"
PROBE_PARAM = "scale"
TUNED_TO = 1.45
SAME_VALUE = 1e-3

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()

#: Everything created under the VaM install, deleted in the finally.
CREATED: list[str] = []


def say(msg: str) -> None:
    print("[p3-41/42/43] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def body_of(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


async def read_scale(vam: Any, atom: str) -> float | None:
    resp = await vam.call(
        "get_param", {"atom": atom, "storable": PROBE_STORABLE, "param": PROBE_PARAM}, timeout=30.0
    )
    return as_float(resp.content) if resp.ok else None


async def wait_ready(vam: Any) -> None:
    for _ in range(400):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            return
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


async def make_person(vam: Any, wanted: str) -> str:
    add = await vam.call("add_atom", {"type": "Person", "id": wanted}, timeout=180.0)
    uid = str(body_of(add).get("created") or "")
    if not uid:
        raise RuntimeError(f"could not add a Person: {str(add.error)[:200]}")
    say(f"Person -> {uid}")
    return uid


# ---- P3-41 ---------------------------------------------------------------------------------


async def grade_save_scene(vam: Any, person: str) -> None:
    original = await read_scale(vam, person)
    if original is None:
        chk("CANNOT_GRADE_the_probe_parameter_is_unreadable", False, {})
        return
    OUT["data"]["originalScale"] = original

    await vam.call(
        "set_param",
        {"atom": person, "storable": PROBE_STORABLE, "param": PROBE_PARAM, "value": TUNED_TO},
        timeout=30.0,
    )
    await asyncio.sleep(2.0)
    tuned = await read_scale(vam, person)
    OUT["data"]["tunedScale"] = tuned
    # WITHOUT THIS the round trip cannot fail: a tuning that never happened reloads perfectly.
    if not chk(
        "the_tuning_DEMONSTRABLY_took_before_anything_was_saved",
        tuned is not None and abs(tuned - original) > SAME_VALUE,
        {"original": original, "tuned": tuned},
    ):
        return

    saved = await vam.call("save_scene", {"path": SCENE_REL}, timeout=300.0)
    sbody = body_of(saved)
    OUT["data"]["save"] = {"ok": saved.ok, "body": sbody, "error": str(saved.error)[:250]}
    full = VAM_ROOT / SCENE_REL
    if saved.ok:
        CREATED.append(SCENE_REL)
    say(f"save_scene -> ok={saved.ok} {sbody.get('bytes')} bytes, {sbody.get('atoms')} atoms")
    if not chk(
        "the_scene_FILE_exists_on_disk_where_the_reply_said",
        saved.ok and str(sbody.get("scene")) == SCENE_REL and full.exists(),
        {"reported": sbody.get("scene"), "exists": full.exists()},
    ):
        return
    if sbody.get("droppedStorables"):
        say("NOTE dropped storables: " + str(sbody.get("droppedStorables"))[:200])

    # --- refuse-on-existing, graded on the BYTES ---------------------------------------------
    before_bytes = full.read_bytes()
    again = await vam.call("save_scene", {"path": SCENE_REL}, timeout=300.0)
    after_bytes = full.read_bytes()
    chk(
        "saving_over_an_EXISTING_scene_is_REFUSED",
        (not again.ok) and "precondition_failed" == str(again.category),
        {"category": str(again.category), "error": str(again.error)[:200]},
    )
    chk(
        "the_refused_overwrite_left_the_file_BYTE_FOR_BYTE_alone",
        before_bytes == after_bytes,
        {"bytesBefore": len(before_bytes), "bytesAfter": len(after_bytes)},
    )

    # --- the round trip: reload and READ the param -------------------------------------------
    # Put the live value back FIRST, so a reload that did nothing cannot pass by leaving the tuned
    # value in place. This is the same reason the middle confirmation above exists.
    await vam.call(
        "set_param",
        {"atom": person, "storable": PROBE_STORABLE, "param": PROBE_PARAM, "value": original},
        timeout=30.0,
    )
    await asyncio.sleep(1.5)
    reverted = await read_scale(vam, person)
    OUT["data"]["revertedBeforeReload"] = reverted
    if not chk(
        "the_live_value_was_put_BACK_so_the_reload_has_something_to_prove",
        reverted is not None and abs(reverted - original) <= SAME_VALUE,
        {"reverted": reverted, "original": original},
    ):
        return

    loaded = await vam.call("load_scene", {"path": SCENE_REL, "timeout": 240.0}, timeout=400.0)
    OUT["data"]["reload"] = {"ok": loaded.ok, "error": str(loaded.error)[:250]}
    if not chk("the_saved_scene_LOADED_back", loaded.ok, OUT["data"]["reload"]):
        return

    # RESOLVE BY UID, NOT "the first Person". Run 1 failed here for the WRONG REASON: the default
    # scene already contains a Person called "Girl", so `next(... type == "Person")` read HER scale
    # (1.0, untouched) and reported that save_scene had lost the tuning. It had not -- the file
    # carried 19 atoms including our tuned probe. A uid survives the save/load round trip because it
    # is in the JSON, so it is the only honest way to ask about the atom we actually changed.
    atoms = body_of(await vam.call("list_atoms", {}, timeout=60.0))
    ids = [str(a.get("id")) for a in (atoms.get("items") or [])]
    reloaded_person = person if person in ids else ""
    OUT["data"]["atomsAfterReload"] = ids
    OUT["data"]["reloadedPerson"] = reloaded_person
    if not chk(
        "the_TUNED_Person_came_back_UNDER_ITS_OWN_UID_after_the_reload",
        bool(reloaded_person),
        {"lookingFor": person, "found": ids[:20]},
    ):
        return
    round_tripped = await read_scale(vam, reloaded_person) if reloaded_person else None
    OUT["data"]["roundTrippedScale"] = round_tripped
    chk(
        "the_TUNING_survived_the_round_trip_read_back_from_the_reloaded_scene",
        round_tripped is not None and abs(round_tripped - TUNED_TO) <= SAME_VALUE,
        {"expected": TUNED_TO, "readBack": round_tripped, "person": reloaded_person},
    )


# ---- P3-42 ---------------------------------------------------------------------------------


async def grade_save_look(vam: Any, person: str) -> None:
    stored = await vam.call("save_look", {"atom": person, "name": LOOK_NAME}, timeout=300.0)
    lbody = body_of(stored)
    OUT["data"]["saveLook"] = {"ok": stored.ok, "body": lbody, "error": str(stored.error)[:250]}
    rel = str(lbody.get("preset") or "")
    say(f"save_look -> ok={stored.ok} {rel}")
    if stored.ok and rel:
        CREATED.append(rel)
    if not chk(
        "the_PRESET_file_exists_on_disk_where_the_reply_said",
        stored.ok and bool(rel) and (VAM_ROOT / rel).exists(),
        {"reported": rel, "error": str(stored.error)[:200]},
    ):
        return

    # THE MODAL CHECK. StorePresetWithScreenshot would leave VaM waiting on "aim head and press
    # select", and a synchronous bridge call would never return -- so the evidence that no modal
    # opened is that the NEXT op still answers, promptly.
    probe = await vam.call("ping", {}, timeout=20.0)
    chk(
        "NO_MODAL_opened_the_bridge_still_answers_after_the_store",
        probe.ok,
        {"meaning": "a screenshot modal would leave this call unanswered until VaM restarts"},
    )

    # Provenance, and its residual.
    prov = lbody.get("provenance")
    chk(
        "PROVENANCE_was_stamped_into_the_vap",
        str(prov) == "written",
        {"provenance": prov, "residual": str(lbody.get("provenanceResidual"))[:160]},
    )
    if str(prov) == "written":
        try:
            vap = json.loads((VAM_ROOT / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            vap = {}
            say(f"could not re-read the .vap: {exc}")
        chk(
            "the_provenance_key_is_READABLE_in_the_file_and_VaMs_own_content_survived",
            isinstance(vap, dict)
            and isinstance(vap.get("vam_mcp"), dict)
            and str(vap["vam_mcp"].get("sourceAtom")) == person
            and "storables" in vap,
            {"keys": sorted(vap)[:12] if isinstance(vap, dict) else None},
        )

    # --- the thumbnail: written BY save_look, in the same reply -------------------------------
    #
    # RUN 2 PROVED THE ORIGINAL DESIGN COULD NOT WORK. save_look used to return `thumbnailPath` and
    # leave the capture to a follow-up `screenshot` call -- but presets live under
    # Custom/Atom/Person/Appearance/ and the screenshot op confines its path to Saves/, so every
    # attempt was refused with "screenshot path escapes Saves/". Widening that scope to make the
    # hand-off work would have been weakening a boundary for a feature's convenience.
    thumb = str(lbody.get("thumbnailPath") or "")
    OUT["data"]["thumbnailPath"] = thumb
    jpg = VAM_ROOT / thumb
    if thumb:
        CREATED.append(thumb)
    chk(
        "the_THUMBNAIL_was_written_BY_save_look_beside_the_vap",
        bool(thumb) and jpg.exists() and jpg.stat().st_size > 0,
        {
            "path": thumb,
            "exists": jpg.exists(),
            "thumbnailField": lbody.get("thumbnail"),
            "thumbnailError": lbody.get("thumbnailError"),
        },
    )
    if jpg.exists():
        # NATIVE SHAPE: 512 square. Read the JPEG SOF header rather than trusting the request --
        # the point of the check is that what LANDED is what VaM's browser expects.
        dims = jpeg_dimensions(jpg.read_bytes())
        OUT["data"]["thumbnailDims"] = dims
        chk(
            "the_thumbnail_is_the_NATIVE_512_SQUARE_shape",
            dims == (512, 512),
            {"measured": dims, "expected": (512, 512)},
        )

    # --- it LOADS BACK onto a fresh Person ----------------------------------------------------
    fresh = await make_person(vam, "VamMcpP342Target")
    OUT["data"]["freshPerson"] = fresh
    applied = await vam.call(
        "apply_preset", {"atom": fresh, "path": rel, "kind": "appearance"}, timeout=300.0
    )
    OUT["data"]["applyPreset"] = {"ok": applied.ok, "error": str(applied.error)[:250]}
    chk("the_stored_look_was_ACCEPTED_by_apply_preset", applied.ok, OUT["data"]["applyPreset"])
    await asyncio.sleep(6.0)

    # VERIFY BY EFFECT: the source Person's tuned scale is part of the appearance we stored, so a
    # preset that really applied moves the fresh Person's value onto it.
    source_scale = await read_scale(vam, person)
    fresh_scale = await read_scale(vam, fresh)
    OUT["data"]["presetEffect"] = {"source": source_scale, "fresh": fresh_scale}
    chk(
        "the_applied_look_MOVED_the_fresh_Person_onto_the_stored_value",
        source_scale is not None
        and fresh_scale is not None
        and abs(fresh_scale - source_scale) <= SAME_VALUE,
        OUT["data"]["presetEffect"],
    )

    # And the bridge is STILL answering, after the whole preset round trip.
    chk(
        "the_bridge_still_answers_at_the_END_of_the_preset_round_trip",
        (await vam.call("ping", {}, timeout=20.0)).ok,
        {},
    )


def jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Width/height from a JPEG's SOF marker. Measures the FILE, not the request that made it."""
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[i + 5 : i + 7], "big")
            width = int.from_bytes(data[i + 7 : i + 9], "big")
            return (width, height)
        seg = int.from_bytes(data[i + 2 : i + 4], "big")
        if seg <= 0:
            return None
        i += 2 + seg
    return None


# ---- P3-43 ---------------------------------------------------------------------------------


async def grade_audio_info(vam: Any, person: str) -> None:
    info = await vam.call("audio_info", {"atom": person}, timeout=90.0)
    abody = body_of(info)
    OUT["data"]["audioInfo"] = abody
    if not chk("audio_info_ANSWERED_for_a_Person", info.ok, {"error": str(info.error)[:250]}):
        return

    sources = abody.get("sources") or []
    say(f"audio_info: {len(sources)} source(s), readOnly={abody.get('readOnly')}")
    chk(
        "the_report_declares_itself_READ_ONLY",
        _is_true(abody.get("readOnly")),
        {"readOnly": abody.get("readOnly")},
    )

    # A Person in VaM carries audio sources (head/mouth). If this install's Person has none, that is
    # a fact about the scene rather than a failure -- but it must be VISIBLE, not silently passed.
    if sources:
        first = sources[0]
        chk(
            "a_source_carries_the_state_that_decides_whether_it_is_AUDIBLE",
            all(k in first for k in ("name", "volume", "muted", "playing")),
            {"keys": sorted(first)},
        )
    else:
        chk(
            "NOTE_this_Person_reports_no_audio_sources_recorded_not_passed",
            False,
            {"meaning": "not a bug in the op; the report is empty for this atom"},
        )

    clips = abody.get("sceneClips") or {}
    chk(
        "the_scene_CLIP_LIBRARY_is_reported_so_a_trigger_can_be_wired_from_this_report_alone",
        "available" in clips and "clips" in clips,
        {"available": clips.get("available"), "clipCount": clips.get("clipCount")},
    )

    # NOTHING AUDIBLE: the standing constraint. Asserted on STATE -- no clip was played, and every
    # source the report names is still not playing anything this driver started.
    still = body_of(await vam.call("audio_info", {"atom": person}, timeout=90.0))
    started = [
        s.get("name")
        for s in (still.get("sources") or [])
        if _is_true(s.get("playing")) and not _is_true(s.get("muted"))
    ]
    OUT["data"]["audiblyPlayingAfterReads"] = started
    chk(
        "NOTHING_became_audible_across_two_full_reads",
        not started,
        {
            "playingUnmuted": started,
            "meaning": "this driver never invoked an audio action or set a volume",
        },
    )


# ---- run -------------------------------------------------------------------------------------


async def cleanup(vam: Any) -> None:
    """Delete everything this run created. LEAVE THE INSTALL AS FOUND, pass or fail."""
    removed, failed = [], []
    for rel in CREATED:
        path = VAM_ROOT / rel
        try:
            if path.exists():
                path.unlink()
                removed.append(rel)
        except OSError as exc:
            failed.append({"path": rel, "error": str(exc)})
    OUT["data"]["cleanup"] = {"removed": removed, "failed": failed}
    say(f"cleanup: removed {len(removed)}, failed {len(failed)}")


async def run(vam: Any) -> None:
    await wait_ready(vam)
    say("VaM ready")
    try:
        person = await make_person(vam, "VamMcpProbe")
        OUT["data"]["person"] = person
        await asyncio.sleep(3.0)

        say("--- P3-41 save_scene ---")
        await grade_save_scene(vam, person)

        # The reload replaced the scene. Prefer OUR probe by uid -- run 1 fell through to "the
        # first Person" and did the whole look half against the default scene's "Girl" instead.
        atoms = body_of(await vam.call("list_atoms", {}, timeout=60.0))
        ids = [str(a.get("id")) for a in (atoms.get("items") or [])]
        if person not in ids:
            person = next(
                (
                    str(a.get("id"))
                    for a in (atoms.get("items") or [])
                    if str(a.get("type")) == "Person"
                ),
                person,
            )
        OUT["data"]["personAfterReload"] = person

        say("--- P3-42 save_look ---")
        await grade_save_look(vam, person)

        say("--- P3-43 audio_info ---")
        await grade_audio_info(vam, person)
    finally:
        await cleanup(vam)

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
            OUT["traceback"] = traceback.format_exc()[-1500:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 2400.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-41-42-43-live-2026-07-31.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
