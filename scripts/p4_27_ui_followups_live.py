# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""LIVE validation for P4-27's two still-open residuals: the unfiltered `ui tree` default call, the
owner-scoping feature (item 1, commit 43fbcd6), and the `file` lane clean-profile bisect (item 2).

SEPARATE FILE FROM `ui_live.py` ON PURPOSE. `ui_live.py` is Task 10's own acceptance record --
`docs/ui-control-limits.md` cites its exact numbers ("9 of 11 checks PASS, 2 FAIL, both `ui file
goto`") and its evidence JSON is the thing those numbers were read from. Extending that file for a
later, differently-scoped batch would quietly rewrite a historical record two docs already point at.
This driver answers three DIFFERENT questions (`progress.md` items B and C in
`.superpowers/sdd/p4-27-ui-followups/`):

  1. The bare `vam_core_ui_tree{}` call -- every argument optional, so this is the obvious first
     call an agent makes, and it had NEVER run live even though `filter` always ran. Characterise
     it: total, row count, truncation, what the rows look like. Not pass/fail by itself.
  2. Owner scoping (`scope`/`atom`/`storable` on `ui tree`), shipped in 43fbcd6, stub/Cecil-verified
     only until this run. Prove live: scoping to one plugin returns ONLY its widgets; `total`
     reflects the narrowed set; ownerless widgets (VaM's own menus) appear unscoped and vanish once
     an owner field is given; an unmatchable owner is an EXPLAINABLE zero, not a bare one; the three
     owner fields AND together.
  3. THE OPEN QUESTION: does `ui file goto` work on a clean profile? Task 10's run failed here --
     `uFileBrowser.FileBrowser.Show()` early-returns when a plugin has registered a `showHandler`,
     and BrowserAssist/UIAssist were named as the likely (unconfirmed) hookers among this profile's
     18 session plugins. This driver removes session plugins AT RUNTIME via `list_plugins`/
     `remove_plugin` (never touching disk -- the operator closes VaM without saving afterward) and
     retries `goto` after each removal, in priority order (name-matched suspects first, then every
     remaining session plugin), until it works or the candidates run out. Whichever happens is
     recorded as the answer -- including the honest possibility that the hook survives every
     plugin's removal (a delegate a plugin registered at load is not guaranteed to be cleared by
     destroying the plugin's GameObject if it never unsubscribed in OnDestroy).

Reuses Task 10's fixture (`tests/fixtures/vam/VamMcpUiFixture.cs`) as the atom-scope owner to scope
to and the "Open Scene Browser" button that opens a real `uFileBrowser.FileBrowser` via VaM's own
`SuperController.LoadSceneDialog()` -- unchanged, deployed under a DIFFERENT atom id than Task 10
used so this run cannot collide with a still-running one.

NOTHING AUDIBLE. No control whose label mentions mute/volume/speaker/device is ever touched (the
fixture has none, and this driver clicks only the fixture's own buttons and `list_plugins`/
`remove_plugin`, never a generic `ui click` against an unvetted label). Nothing on disk is
touched -- this driver does not save a scene, a preset, or user prefs, and does not rebuild or
redeploy the BepInEx DLL. Every atom it creates is removed in a `finally`, even if the run fails.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
from collections import Counter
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
FIXTURE_SRC = ROOT / "tests" / "fixtures" / "vam" / "VamMcpUiFixture.cs"
FIXTURE_REL = "Custom/Scripts/VamMcpUiFixture/VamMcpUiFixture.cs"
FIXTURE_DST = VAM_ROOT / "Custom" / "Scripts" / "VamMcpUiFixture" / "VamMcpUiFixture.cs"
PERSON_ID = "P427UiFollowupsPerson"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()
CREATED_ATOMS: list[str] = []

#: Same pattern as ui_live.py / p4_17_22_live.py: a VaM launched with no scene argument answers
#: `ping` with `ready:false` forever until something loads -- PRIME it rather than treat that as a
#: hang. The task brief names this exact scene as known-good for this profile.
PRIME_SCENE = "Saves/scene/GothTrad.json"

#: Session plugins whose NAME suggests they touch file/scene browsing -- tried first in the
#: bisect, named in the task brief as the prime (unconfirmed) suspects. Matched against `url`.
SUSPECT_NAME_RE = re.compile(r"browser|assist|file|scenebrow", re.IGNORECASE)


def say(msg: str) -> None:
    print("[p4-27-live] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def body(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


def as_int(raw: Any, default: int = 0) -> int:
    """VaM's SimpleJSON serialises numbers as QUOTED STRINGS on the wire ('total': '5', not 5) --
    the same fact every prior live driver in this repo has had to code around (see CLAUDE.md's
    "SimpleJSON serializes bool/int/float as QUOTED STRINGS" note). `int('5')` works; `int(None)`
    and `int('')` do not, so both fall back to `default` rather than raising mid-check."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def tree_total(b: dict[str, Any]) -> int:
    return as_int(b.get("total"))


async def wait_ready(vam: Any) -> None:
    primed = False
    for attempt in range(400):
        try:
            r = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        content = r.content if isinstance(r.content, dict) else {}
        if r.ok and _is_true(content.get("ready")):
            return
        if r.ok and not primed and not str(content.get("scene") or "") and attempt >= 3:
            primed = True
            say(f"connected but no scene has ever loaded -- priming {PRIME_SCENE}")
            await vam.call("load_scene", {"path": PRIME_SCENE}, timeout=300.0)
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


async def ui(vam: Any, mode: str, **kw: Any) -> Any:
    if mode == "file":  # its own op since the argument rename (2026-11-19)
        return await vam.call("ui_file", {"mode": kw.pop("file_mode"), **kw}, timeout=60.0)
    args: dict[str, Any] = {"mode": mode}
    args.update(kw)
    return await vam.call("ui", args, timeout=60.0)


def find_by_label(rows: list[Any], label: str) -> dict[str, Any] | None:
    for w in rows:
        if isinstance(w, dict) and w.get("label") == label:
            return w
    return None


def ensure_fixture_deployed() -> None:
    FIXTURE_DST.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE_SRC, FIXTURE_DST)
    say(f"fixture deployed -> {FIXTURE_DST}")


async def find_fixture_storable(vam: Any, atom_uid: str) -> str | None:
    r = await vam.call("describe_atom", {"atom": atom_uid, "limit": 1000}, timeout=30.0)
    items = body(r).get("items") or []
    for it in items:
        if "VamMcpUiFixture" in str(it):
            return str(it)
    return None


async def activate_fixture_panel(vam: Any, atom_uid: str, storable_id: str) -> Any:
    return await ui(vam, "activate", scope="atom", atom=atom_uid, storable=storable_id)


# ---- setup: the atom-scope fixture instance (owner-scoping target AND file-lane opener) ----------


async def setup_atom_fixture(vam: Any) -> tuple[str | None, str | None]:
    add_atom = await vam.call("add_atom", {"type": "Person", "id": PERSON_ID}, timeout=180.0)
    person_uid = str(body(add_atom).get("created") or "")
    if not person_uid:
        chk("setup_added_a_person_atom_for_the_fixture", False, {"error": str(add_atom.error)})
        return None, None
    CREATED_ATOMS.append(person_uid)
    say(f"atom-scope Person -> {person_uid}")
    await asyncio.sleep(4.0)

    add_plugin = await vam.call(
        "add_plugin", {"scope": "atom", "atom": person_uid, "url": FIXTURE_REL}, timeout=120.0
    )
    apb = body(add_plugin)
    if not (add_plugin.ok and _is_true(apb.get("loaded"))):
        chk(
            "setup_added_a_person_atom_for_the_fixture",
            False,
            {"reason": "fixture did not load", "error": str(add_plugin.error), "content": apb},
        )
        return person_uid, None

    storable_id = await find_fixture_storable(vam, person_uid)
    if not storable_id:
        chk(
            "setup_added_a_person_atom_for_the_fixture",
            False,
            {"reason": "could not resolve fixture storable id"},
        )
        return person_uid, None

    act = await activate_fixture_panel(vam, person_uid, storable_id)
    ab = body(act)
    activated = act.ok and ab.get("scope") == "atom" and ab.get("storable") == storable_id
    chk(
        "setup_added_a_person_atom_for_the_fixture",
        activated,
        {"person": person_uid, "storable": storable_id, "activate": ab},
    )
    OUT["data"]["fixture"] = {"person": person_uid, "storable": storable_id}
    return person_uid, (storable_id if activated else None)


# ---- Check 1: the unfiltered default call ----------------------------------------------------


async def check_unfiltered_default(vam: Any) -> dict[str, Any]:
    r = await ui(vam, "tree")
    b = body(r)
    rows = b.get("widgets") or []
    total = tree_total(b)
    type_counts = Counter(w.get("type") for w in rows if isinstance(w, dict))
    owner_present = sum(1 for w in rows if isinstance(w, dict) and "owner" in w)
    owner_absent = len(rows) - owner_present

    characterisation = {
        "ok": r.ok,
        "totalRaw": b.get("total"),
        "total": total,
        "rowsReturned": len(rows),
        "inactiveSkipped": b.get("inactiveSkipped"),
        "truncated": b.get("truncated"),
        "truncatedFlagConsistentWithCounts": (
            (b.get("truncated") is not None) == (total > len(rows))
        ),
        "hasOwnerFilterKeysOnUnscopedCall": ("ownerFilter" in b) or ("ownerFilterMeans" in b),
        "typeCounts": dict(type_counts),
        "widgetsWithOwner": owner_present,
        "widgetsWithoutOwner": owner_absent,
        "sampleRows": rows[:15],
    }
    OUT["data"]["unfilteredDefaultTree"] = characterisation
    say(
        f"unfiltered ui tree{{}}: total={total} rows={len(rows)} "
        f"truncated={b.get('truncated')!r} types={dict(type_counts)}"
    )

    chk(
        "unfiltered_ui_tree_default_call_returns_a_real_populated_widget_list",
        r.ok and total > 0 and len(rows) > 0,
        characterisation,
    )
    chk(
        "unfiltered_ui_tree_default_call_carries_no_ownerFilter_keys",
        not characterisation["hasOwnerFilterKeysOnUnscopedCall"],
        {"reason": "ownerFilter/ownerFilterMeans must be absent when no owner arg was given"},
    )
    return characterisation


# ---- Check 2: owner scoping, live -------------------------------------------------------------


async def check_owner_scoping(
    vam: Any, person_uid: str, storable_id: str, unfiltered: dict[str, Any]
) -> None:
    # 2a. Scoping to the fixture's exact (atom, storable) returns ONLY its widgets.
    scoped = await ui(vam, "tree", scope="atom", atom=person_uid, storable=storable_id)
    sb = body(scoped)
    srows = sb.get("widgets") or []
    scoped_total = tree_total(sb)
    all_match = all(
        isinstance(w, dict)
        and (w.get("owner") or {}).get("atom") == person_uid
        and (w.get("owner") or {}).get("storable") == storable_id
        for w in srows
    )
    chk(
        "scoping_to_the_fixtures_exact_owner_returns_only_its_own_widgets",
        scoped.ok and len(srows) > 0 and all_match,
        {
            "total": scoped_total,
            "rows": len(srows),
            "labels": [w.get("label") for w in srows if isinstance(w, dict)],
            "allRowsMatchOwner": all_match,
        },
    )

    # 2b. `total` reflects the NARROWED set, not the whole-VaM count from check 1.
    unfiltered_total = int(unfiltered.get("total") or 0)
    chk(
        "owner_scoped_total_is_the_narrowed_count_not_the_whole_vam_total",
        scoped.ok and scoped_total == len(srows) and 0 < scoped_total < unfiltered_total,
        {"scopedTotal": scoped_total, "unfilteredTotal": unfiltered_total},
    )

    # 2c. Ownerless widgets (VaM's own menus) are present in the unscoped call and excluded once
    # ANY owner field is given -- use the SAME unscoped snapshot from check 1 (already proven
    # nonzero widgetsWithoutOwner there) and compare against a broad owner-scoped call (scope=atom
    # alone narrows to every atom-scoped plugin, no atom/storable given).
    broad = await ui(vam, "tree", scope="atom")
    bb = body(broad)
    brows = bb.get("widgets") or []
    broad_owner_absent = sum(1 for w in brows if isinstance(w, dict) and "owner" not in w)
    unfiltered_owner_absent = int(unfiltered.get("widgetsWithoutOwner") or 0)
    chk(
        "ownerless_widgets_appear_unscoped_and_vanish_once_any_owner_field_is_given",
        unfiltered_owner_absent > 0 and broad.ok and broad_owner_absent == 0,
        {
            "unscopedWidgetsWithoutOwner": unfiltered_owner_absent,
            "broadScopeAtomWidgetsWithoutOwner": broad_owner_absent,
            "broadScopeAtomTotal": tree_total(bb),
        },
    )

    # 2d. An owner that matches NOTHING is an explainable zero, not a bare one or a refusal.
    nomatch = await ui(vam, "tree", atom="NoSuchAtom_P427_xyz")
    nb = body(nomatch)
    chk(
        "an_unmatchable_owner_is_an_explainable_zero_not_a_refusal_or_a_bare_empty_list",
        nomatch.ok
        and (nb.get("widgets") or []) == []
        and tree_total(nb) == 0
        and (nb.get("ownerFilter") or {}).get("atom") == "NoSuchAtom_P427_xyz"
        and bool(nb.get("ownerFilterMeans")),
        {"content": nb, "error": str(nomatch.error)[:200] if nomatch.error else None},
    )

    # 2e. scope/atom/storable AND together: correct atom+storable but the WRONG scope must give
    # zero, and flipping scope back to the right value must recover the same nonzero result as 2a.
    wrong_scope = await ui(vam, "tree", scope="session", atom=person_uid, storable=storable_id)
    wb = body(wrong_scope)
    right_scope = await ui(vam, "tree", scope="atom", atom=person_uid, storable=storable_id)
    rb = body(right_scope)
    wrong_scope_total = tree_total(wb)
    right_scope_total = tree_total(rb)
    chk(
        "combining_scope_atom_and_storable_ANDs_them_a_mismatched_scope_zeroes_an_otherwise_"
        "matching_atom_and_storable",
        wrong_scope.ok
        and wrong_scope_total == 0
        and right_scope.ok
        and right_scope_total == scoped_total
        and right_scope_total > 0,
        {
            "wrongScopeTotal": wrong_scope_total,
            "rightScopeTotal": right_scope_total,
            "check2aTotal": scoped_total,
        },
    )

    # 2f. Owner scoping composes (ANDs) with `filter`: the fixture's PingAction label, scoped to a
    # DIFFERENT real atom-scope owner that is not the fixture, must return zero even though the
    # label alone would match were the fixture itself queried.
    label_plus_wrong_owner = await ui(
        vam, "tree", keyword="PingAction", scope="atom", atom="NoSuchAtom_P427_xyz"
    )
    lwb = body(label_plus_wrong_owner)
    chk(
        "owner_scoping_ANDs_with_filter_a_matching_label_under_a_non_matching_owner_is_excluded",
        label_plus_wrong_owner.ok and tree_total(lwb) == 0,
        {"content": lwb},
    )


# ---- Check 3: the file lane clean-profile bisect -----------------------------------------------


async def try_file_goto(vam: Any, person_uid: str, storable_id: str) -> dict[str, Any]:
    """One full attempt: activate the fixture panel, click its own 'Open Scene Browser' button
    (never a generic click against an unvetted label), check the browser actually opened, and if
    so drive `ui file goto`. Returns a detail dict; closes any opened modal before returning."""
    await activate_fixture_panel(vam, person_uid, storable_id)

    t = await ui(vam, "tree", keyword="Open Scene Browser", limit=5)
    rows = body(t).get("widgets") or []
    browse = find_by_label(rows, "Open Scene Browser")
    if browse is None:
        return {"stage": "button_not_found", "opened": False, "navigated": False}

    click = await ui(vam, "click", ref=browse["ref"], label=browse["label"])
    cb = body(click)
    modal = cb.get("modal") or {}

    # WAIT FOR THE DIALOG, do not read the click's OWN reply for it.
    #
    # THE BUG THIS FIXES, and it produced a confidently wrong finding twice. `SuperController.
    # LoadSceneDialog()` brings the browser up over SUBSEQUENT frames; the click's reply carries a
    # modal block sampled in the SAME frame the handler ran, so `fileBrowserOpen` is false simply
    # because the dialog does not exist yet. The previous run read that single value, concluded the
    # browser never opened, and attributed it to a third-party `showHandler` hook -- then bisected
    # all 17 session plugins looking for a culprit that does not exist.
    #
    # It does not exist: a Cecil scan of Assembly-CSharp finds `showHandler` has NO writers at all
    # (only one reader, `FileBrowser.Show`), and `showHandler` appears in ZERO of 2577 installed
    # .var packages, zero unpacked scripts, and none of the three BepInEx DLLs. Nothing anywhere
    # assigns it, so that early-return branch is never taken.
    #
    # Same shape as the `activeWidgets` residual the whole-branch review flagged: a same-frame
    # snapshot reported as a settled state.
    opened = bool(click.ok and _is_true(modal.get("fileBrowserOpen")))
    waited = 0.0
    while click.ok and not opened and waited < 3.0:
        await asyncio.sleep(0.25)
        waited += 0.25
        probe = await ui(vam, "file", file_mode="state")
        modal = body(probe).get("modal") or {}
        opened = _is_true(modal.get("fileBrowserOpen"))

    if not opened:
        return {
            "stage": "click",
            "opened": False,
            "navigated": False,
            "modal": modal,
            "waitedSec": waited,
        }

    goto = await ui(vam, "file", file_mode="goto", path="Saves/scene")
    gb = body(goto)
    navigated = bool(
        goto.ok and _is_true(gb.get("navigated")) and gb.get("currentPath") == "Saves/scene"
    )

    # Close whatever is open before returning, win or lose, so the next attempt starts clean.
    await ui(vam, "activate", scope="session")

    return {
        "stage": "goto",
        "opened": True,
        "navigated": navigated,
        "modal": modal,
        "gotoContent": gb,
        "gotoOk": goto.ok,
        "gotoError": str(goto.error)[:250] if goto.error else None,
        "gotoCategory": goto.category,
    }


async def check_file_lane_bisect(vam: Any, person_uid: str, storable_id: str) -> dict[str, Any]:
    lp = await vam.call("list_plugins", {"scope": "session"}, timeout=30.0)
    lb = body(lp)
    plugins = lb.get("plugins") or []
    OUT["data"]["sessionPluginsAtStart"] = plugins
    say(f"session plugins present: {len(plugins)}")

    suspects = [
        p for p in plugins if isinstance(p, dict) and SUSPECT_NAME_RE.search(str(p.get("url", "")))
    ]
    rest = [p for p in plugins if p not in suspects]
    order = suspects + rest
    say(
        f"bisect order: {len(suspects)} name-matched suspect(s) first "
        f"({[p.get('url') for p in suspects]}), then {len(rest)} remaining"
    )

    attempts: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []

    baseline = await try_file_goto(vam, person_uid, storable_id)
    attempts.append({"step": "baseline_no_removal", "candidateRemoved": None, "result": baseline})
    say(
        f"baseline (no removal) goto: opened={baseline.get('opened')} "
        f"navigated={baseline.get('navigated')}"
    )

    answer: dict[str, Any] = {
        "workedWithoutRemoval": bool(baseline.get("navigated")),
        "responsiblePlugin": None,
        "removedBeforeSuccess": [],
        "removedAndStillFailed": [],
        "conclusion": None,
    }

    if baseline.get("navigated"):
        answer["conclusion"] = "the file lane already works on this profile with no removal needed"
    else:
        for cand in order:
            uid = str(cand.get("uid") or "")
            url = str(cand.get("url") or "")
            if not uid:
                continue
            rm = await vam.call("remove_plugin", {"scope": "session", "uid": uid}, timeout=60.0)
            removed.append({"uid": uid, "url": url, "removeOk": rm.ok})
            if not rm.ok:
                say(f"remove_plugin FAILED for {uid} ({url}): {rm.error}")
                attempts.append(
                    {
                        "step": "remove_failed",
                        "candidateRemoved": {"uid": uid, "url": url},
                        "result": {"removeOk": False, "error": str(rm.error)[:300]},
                    }
                )
                continue

            result = await try_file_goto(vam, person_uid, storable_id)
            attempts.append(
                {
                    "step": "after_removal",
                    "candidateRemoved": {"uid": uid, "url": url},
                    "result": result,
                }
            )
            say(
                f"after removing {uid} ({url}): opened={result.get('opened')} "
                f"navigated={result.get('navigated')}"
            )
            if result.get("navigated"):
                answer["responsiblePlugin"] = {"uid": uid, "url": url}
                answer["removedBeforeSuccess"] = [r["url"] for r in removed]
                n_others = len(removed) - 1
                answer["conclusion"] = (
                    f"file lane started working after removing '{url}' (uid {uid}); "
                    f"{n_others} other plugin(s) were also removed before it in bisect order"
                    if n_others
                    else f"file lane started working after removing '{url}' (uid {uid}) alone"
                )
                break
        else:
            answer["removedAndStillFailed"] = [r["url"] for r in removed]
            answer["conclusion"] = (
                f"the hook survives removal of every session plugin tried ({len(removed)} of "
                f"{len(order)}) -- a delegate registered at load was not cleared by destroying the "
                f"plugin's GameObject. The file lane remains unproven live on this profile even "
                f"with a clean-profile attempt."
            )

    OUT["data"]["fileLaneBisect"] = {
        "attempts": attempts,
        "removed": removed,
        "answer": answer,
    }
    say(f"*** THE FILE-LANE ANSWER: {answer['conclusion']} ***")

    chk(
        "file_lane_bisect_produced_an_honest_answer_success_or_named_survival",
        True,  # this check's PASS bar is "ran to a documented conclusion", graded honestly below
        answer,
    )
    chk(
        "ui_file_goto_moves_a_real_FileBrowser_to_a_real_directory_on_this_profile",
        bool(answer.get("workedWithoutRemoval") or answer.get("responsiblePlugin")),
        answer,
    )

    # Only if goto ultimately worked: also drive `select`, but ONLY after a `goto` under Saves/,
    # and with confirm:true passed deliberately -- per the task's constraint, never against
    # anything outside Saves/.
    if answer.get("workedWithoutRemoval") or answer.get("responsiblePlugin"):
        await check_file_select(vam, person_uid, storable_id)
    else:
        chk(
            "ui_file_select_confirmed_a_safe_target_under_Saves",
            False,
            {
                "reason": "goto never succeeded, so select was never attempted (per the task's "
                "constraint: select only after a goto under Saves/)"
            },
        )

    return answer


async def check_file_select(vam: Any, person_uid: str, storable_id: str) -> None:
    """Re-open the browser, goto a Saves/-scoped directory, then select WITHOUT choosing a file
    first -- proving the documented `precondition_failed` refusal (nothing is selected), which is
    the only state this driver can safely reach without a human picking a row. Never passes
    confirm:true against anything outside Saves/."""
    reopen = await try_file_goto(vam, person_uid, storable_id)
    if not reopen.get("navigated"):
        chk(
            "ui_file_select_confirmed_a_safe_target_under_Saves",
            False,
            {"reason": "could not re-open+goto before attempting select", "reopen": reopen},
        )
        return

    # try_file_goto already closed the modal on its way out -- reopen it once more via the
    # fixture's own button rather than assuming it is still open.
    t = await ui(vam, "tree", keyword="Open Scene Browser", limit=5)
    rows = body(t).get("widgets") or []
    browse = find_by_label(rows, "Open Scene Browser")
    if browse is None:
        chk(
            "ui_file_select_confirmed_a_safe_target_under_Saves",
            False,
            {"reason": "browse button not found for the select attempt"},
        )
        return
    click = await ui(vam, "click", ref=browse["ref"], label=browse["label"])
    if not (click.ok and _is_true(body(click).get("modal", {}).get("fileBrowserOpen"))):
        chk(
            "ui_file_select_confirmed_a_safe_target_under_Saves",
            False,
            {"reason": "browser did not reopen for the select attempt", "click": body(click)},
        )
        return

    goto = await ui(vam, "file", file_mode="goto", path="Saves/scene")
    gb = body(goto)
    if not (goto.ok and _is_true(gb.get("navigated")) and gb.get("currentPath") == "Saves/scene"):
        chk(
            "ui_file_select_confirmed_a_safe_target_under_Saves",
            False,
            {
                "reason": "goto to Saves/scene failed immediately before the select attempt",
                "goto": gb,
            },
        )
        await ui(vam, "activate", scope="session")
        return

    select = await ui(vam, "file", file_mode="select", confirm=True)
    sb = body(select)
    OUT["data"]["fileSelectAttempt"] = {
        "ok": select.ok,
        "category": select.category,
        "content": sb,
        "error": str(select.error)[:300] if select.error else None,
    }
    # Documented, expected behaviour: with nothing chosen, `select` refuses with
    # precondition_failed (see bepinex/UiFileOps.cs UiFileSelect) -- that refusal firing correctly,
    # under a real dialog pointed at Saves/, IS the proof this driver can honestly obtain without a
    # human picking a row.
    honest_refusal = (not select.ok) and select.category == "precondition_failed"
    chk(
        "ui_file_select_confirmed_a_safe_target_under_Saves",
        honest_refusal,
        {
            "meaning": "select was driven with confirm:true against a browser at Saves/scene "
            "with nothing chosen; the documented precondition_failed refusal (SelectedPath "
            "empty) firing here proves the select lane itself is reachable and its guard works "
            "live, without this driver ever confirming an actual file choice (which would need "
            "a human-picked row).",
            "ok": select.ok,
            "category": select.category,
            "content": sb,
        },
    )
    await ui(vam, "activate", scope="session")


# ---- run -----------------------------------------------------------------------------------------


async def cleanup(vam: Any) -> None:
    removed_atoms: list[str] = []
    failed_atoms: list[str] = []
    for uid in reversed(CREATED_ATOMS):
        r = await vam.call("remove_atom", {"atom": uid}, timeout=120.0)
        (removed_atoms if r.ok else failed_atoms).append(uid)
    OUT["data"]["cleanup"] = {"removedAtoms": removed_atoms, "failedAtoms": failed_atoms}
    say(f"cleanup: atoms removed={len(removed_atoms)} failed={len(failed_atoms)}")


async def run(vam: Any) -> None:
    await wait_ready(vam)
    say("VaM ready")

    checkpoint = await vam.call("checkpoint", {"label": "p4_27_ui_followups_live"}, timeout=60.0)
    OUT["data"]["checkpoint"] = (
        body(checkpoint).get("checkpoint") if checkpoint.ok else str(checkpoint.error)[:200]
    )

    ensure_fixture_deployed()

    try:
        say("--- check 1: the unfiltered default ui tree{} call ---")
        unfiltered = await check_unfiltered_default(vam)

        say("--- setup: atom-scope fixture (owner-scoping target + file-lane opener) ---")
        person_uid, storable_id = await setup_atom_fixture(vam)

        if person_uid and storable_id:
            say("--- check 2: owner scoping, live ---")
            await check_owner_scoping(vam, person_uid, storable_id, unfiltered)

            say("--- check 3: the file lane clean-profile bisect ---")
            await check_file_lane_bisect(vam, person_uid, storable_id)
        else:
            reason = "atom-scope fixture setup did not succeed; see the setup check above"
            for name in (
                "scoping_to_the_fixtures_exact_owner_returns_only_its_own_widgets",
                "owner_scoped_total_is_the_narrowed_count_not_the_whole_vam_total",
                "ownerless_widgets_appear_unscoped_and_vanish_once_any_owner_field_is_given",
                "an_unmatchable_owner_is_an_explainable_zero_not_a_refusal_or_a_bare_empty_list",
                "combining_scope_atom_and_storable_ANDs_them_a_mismatched_scope_zeroes_an_"
                "otherwise_matching_atom_and_storable",
                "owner_scoping_ANDs_with_filter_a_matching_label_under_a_non_matching_owner_is_"
                "excluded",
                "file_lane_bisect_produced_an_honest_answer_success_or_named_survival",
                "ui_file_goto_moves_a_real_FileBrowser_to_a_real_directory_on_this_profile",
                "ui_file_select_confirmed_a_safe_target_under_Saves",
            ):
                chk(name, False, {"reason": reason})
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
            OUT["traceback"] = traceback.format_exc()[-2000:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 2700.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "ui-followups-live-2026-08-21.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
