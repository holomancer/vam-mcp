# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Task 10: LIVE validation of the `ui` wire op (tree/activate/click/set/file).

Tasks 2-9 built the whole `ui` control surface -- widget enumeration, the model-route `prefer` hint,
tab activation with a fire-and-forget re-assert coroutine, click with a recycled-widget safety core,
`set`'s storable-preferred routing (including a DOCUMENTED deviation for text fields, since the real
`UIDynamicTextField` has no `onEndEdit`-shaped member), and a typed `FileBrowser` adapter --
entirely against a hand-written C# stub. NOTHING in that surface had ever run against the real game
before this driver.

A LIVE-ONLY DISCOVERY THAT RESHAPED THIS DRIVER. The first run staged its fixture plugin at SESSION
scope and could not find any of its own widgets in `ui tree` at all, even after a successful
`ui activate scope=session`. Diagnosis (see the two throwaway `_ui_diag*.py` probes run during
development, not committed): this VaM profile already has 18 real session-scope plugins loaded, and
one of them (`JayJayWon.BrowserAssist`) occupies the entire visible TabSessionPlugins panel with its
own resource-browser overlay -- so ANY newly-added session plugin's widgets stay `activeInHierarchy
== false` (inactive, not merely scrolled off) regardless of tab selection. This is an environmental
fact about a real, in-use VaM profile that the offline stub never modelled, and it is exactly the
class of thing this task exists to surface. A second probe found that ATOM-scope `activate` (which,
unlike session/scene, does an explicit `customUI.gameObject.SetActive(true)` on the target plugin's
own panel) reliably makes a newly-added plugin's widgets reachable regardless of what else is
loaded. So: checks 1, 2, 4, 5, 6, 7 and 8 all drive ONE atom-scope fixture instance (which
simultaneously answers check 8, the atom-scope open question, as its own setup step). Check 3 (the
session-tab re-assert) still exercises REAL session scope, but observes a widget that was already
there (BrowserAssist's own panel, whose visibility genuinely depends on TabSessionPlugins staying
selected) rather than our own fixture, since ours is exactly the kind of widget this profile's
existing plugin ecosystem keeps invisible.

THE FIXTURE. Every widget this driver drives (other than check 3's observation) lives on
`tests/fixtures/vam/VamMcpUiFixture.cs`, a small MVRScript purpose-built for this task (deployed to
VaM's `Custom/Scripts/`, loaded live via `add_plugin` -- an ordinary MVRScript plugin, NOT the
BepInEx bridge DLL, so nothing about this touches the DLL the operator already built and deployed).
It has NO audio-related control anywhere. See that file's header for what each widget is for.

THE TEXT-FIELD QUESTION (see `grade_text_field` below). Task 7 found the real `UIDynamicTextField`
has no `InputField`/`onEndEdit` member and built a storable-preferred route instead: `ui set` looks
up the owner's `JSONStorableString` by the widget's CURRENT LABEL -- and for a text field, per
Task 2's own design, the label IS the widget's current text, not a stable name. The fixture's text
field starts with its text deliberately equal to its own registered param name ("TestText"), so the
FIRST `ui set` can resolve the storable route at all; after that edit the label no longer matches
the param name, and whether a SECOND `ui set` still reaches the storable is exactly what this
driver measures, live, rather than assumes.

NOTHING AUDIBLE, nothing left behind: every atom this driver creates is removed in a `finally`.
Per the task's constraints, this driver does NOT rebuild or redeploy the BepInEx bridge DLL and does
NOT launch/stop VaM -- it drives the instance that is already running.
"""

from __future__ import annotations

import asyncio
import json
import shutil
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
FIXTURE_SRC = ROOT / "tests" / "fixtures" / "vam" / "VamMcpUiFixture.cs"
FIXTURE_REL = "Custom/Scripts/VamMcpUiFixture/VamMcpUiFixture.cs"
FIXTURE_DST = VAM_ROOT / "Custom" / "Scripts" / "VamMcpUiFixture" / "VamMcpUiFixture.cs"
PERSON_ID = "P10UiFixturePerson"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()
CREATED_ATOMS: list[str] = []


def say(msg: str) -> None:
    print("[ui-live] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def body(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


#: Same pattern as scripts/p4_17_22_live.py: a VaM launched with no scene argument answers `ping`
#: with `ready:false` forever until something loads -- PRIME it rather than treat that as a hang.
PRIME_SCENE = "Saves/scene/GothTrad.json"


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
    # A default Person carries 300+ storables; the fixture's `plugin#N_VamMcpUiFixture....` name
    # sorts well past `describe_atom`'s default cap of 50, so ask for plenty.
    r = await vam.call("describe_atom", {"atom": atom_uid, "limit": 1000}, timeout=30.0)
    items = body(r).get("items") or []
    for it in items:
        if "VamMcpUiFixture" in str(it):
            return str(it)
    return None


async def activate_fixture_panel(vam: Any, atom_uid: str, storable_id: str) -> Any:
    """The candidate sequence's own reply -- this IS check 8's answer the first time it runs."""
    return await ui(vam, "activate", scope="atom", atom=atom_uid, storable=storable_id)


# ---- Check 8 (also the setup step for 1,2,4,5,6,7): add a Person + the fixture, activate it -----


async def setup_atom_fixture(vam: Any) -> tuple[str | None, str | None]:
    add_atom = await vam.call("add_atom", {"type": "Person", "id": PERSON_ID}, timeout=180.0)
    person_uid = str(body(add_atom).get("created") or "")
    if not person_uid:
        chk(
            "atom_scope_activation_answer_recorded_honestly_success_or_named_refusal",
            False,
            {"reason": f"could not add a Person atom: {add_atom.error}"},
        )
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
            "atom_scope_activation_answer_recorded_honestly_success_or_named_refusal",
            False,
            {
                "reason": f"fixture did not load on the Person atom: {add_plugin.error}",
                "content": apb,
            },
        )
        return person_uid, None

    storable_id = await find_fixture_storable(vam, person_uid)
    OUT["data"]["atomScope"] = {"person": person_uid, "storable": storable_id}
    if not storable_id:
        chk(
            "atom_scope_activation_answer_recorded_honestly_success_or_named_refusal",
            False,
            {"reason": "could not resolve the fixture's storable id on the Person atom"},
        )
        return person_uid, None

    act = await activate_fixture_panel(vam, person_uid, storable_id)
    ab = body(act)
    succeeded = act.ok and ab.get("scope") == "atom" and ab.get("storable") == storable_id
    honest_refusal = (not act.ok) and act.category == "readback_mismatch"
    outcome = (
        "SUCCEEDED"
        if succeeded
        else ("REFUSED_readback_mismatch" if honest_refusal else "UNEXPECTED")
    )
    OUT["data"]["atomScopeAnswer"] = outcome
    say(f"*** THE ATOM-SCOPE ANSWER: {outcome} ***")
    chk(
        "atom_scope_activation_answer_recorded_honestly_success_or_named_refusal",
        succeeded or honest_refusal,
        {
            "answer": outcome,
            "ok": act.ok,
            "category": act.category,
            "content": ab,
            "error": str(act.error)[:400] if act.error else None,
        },
    )
    return person_uid, (storable_id if succeeded else None)


# ---- Checks 1 & 2: tree against a real panel + prefer's exact confidence ------------------------


async def grade_tree_and_prefer(vam: Any) -> None:
    r = await ui(vam, "tree", keyword="Ping", limit=20)
    b = body(r)
    rows = b.get("widgets") or []
    OUT["data"]["treeSample"] = rows
    chk(
        "ui_tree_against_a_real_plugin_panel_returns_widgets_with_real_labels",
        r.ok and any(isinstance(w, dict) and w.get("label") == "PingAction" for w in rows),
        {"total": b.get("total"), "labels": [w.get("label") for w in rows if isinstance(w, dict)]},
    )

    ping = find_by_label(rows, "PingAction")
    prefer = (ping or {}).get("prefer") or {}
    chk(
        "a_widget_whose_label_matches_a_registered_action_reports_exact_confidence",
        prefer.get("confidence") == "exact" and prefer.get("action") == "PingAction",
        {"prefer": prefer, "row": ping},
    )


# ---- Check 3: activate opens the session tab AND it stays open ~1s later ------------------------


async def grade_activate_reassert(vam: Any) -> None:
    act = await ui(vam, "activate", scope="session")
    ab = body(act)
    chk(
        "activate_opens_the_session_plugin_tab",
        act.ok and ab.get("tab") == "TabSessionPlugins",
        {"content": ab, "error": str(act.error)[:200] if act.error else None},
    )

    # Observe a widget that GENUINELY depends on TabSessionPlugins staying selected: a real,
    # already-loaded session plugin's own panel ("BrowserAssist"'s "Load Scene" button), not our
    # own fixture -- this profile's existing plugin ecosystem keeps a freshly-added session
    # plugin's widgets inactive regardless of tab state (see module docstring), so that would not
    # tell "re-assert held" apart from "nothing here was ever reachable at all". If the fresh
    # main-menu open's own default-tab init clobbers our SetMainMenuTab a few frames later, THIS
    # panel disappears too.
    t0 = await ui(vam, "tree", keyword="Load Scene", limit=5)
    rows0 = body(t0).get("widgets") or []
    present0 = any(w.get("active") for w in rows0 if isinstance(w, dict))

    await asyncio.sleep(1.0)

    t1 = await ui(vam, "tree", keyword="Load Scene", limit=5)
    rows1 = body(t1).get("widgets") or []
    present1 = any(w.get("active") for w in rows1 if isinstance(w, dict))

    chk(
        "the_session_plugin_tab_is_STILL_open_about_1s_later_with_no_reactivate_call_in_between",
        present0 and present1,
        {
            "presentImmediatelyAfterActivate": present0,
            "presentAboutOneSecondLater": present1,
            "observedVia": "a pre-existing real session plugin's own widget, not the fixture "
            "(see module docstring)",
        },
    )


# ---- Check 4: click a known-safe button, observedChange -----------------------------------------


async def grade_click(vam: Any) -> dict[str, str] | None:
    r = await ui(vam, "tree", keyword="PingAction", limit=5)
    rows = body(r).get("widgets") or []
    ping = find_by_label(rows, "PingAction")
    if ping is None:
        chk(
            "a_click_on_a_known_safe_button_fires_and_reports_observedChange",
            False,
            {"reason": "PingAction widget not found before the click"},
        )
        return None

    click = await ui(vam, "click", ref=ping["ref"], label=ping["label"])
    cb = body(click)
    observed = str(cb.get("observedChange") or "")
    chk(
        "a_click_on_a_known_safe_button_fires_and_reports_observedChange",
        click.ok and observed not in ("", "none") and "PingCount" in observed,
        {"content": cb, "error": str(click.error)[:200] if click.error else None},
    )
    return {"ref": ping["ref"], "label": ping["label"]}


# ---- Check 5: a ref held across a panel rebuild is refused as stale ----------------------------


async def grade_stale_ref_rebuild(
    vam: Any, held_ref: dict[str, str] | None, person_uid: str, old_storable: str
) -> str | None:
    """Rebuilds the atom-scope fixture instance; returns the NEW storable id (or None on failure)
    so later checks (6, 7) address the rebuilt panel rather than a destroyed one."""
    if held_ref is None:
        chk(
            "a_ref_held_across_a_panel_rebuild_is_refused_as_stale",
            False,
            {"reason": "no ref was captured by the earlier click check"},
        )
        return old_storable

    # A REAL rebuild: remove the atom-scope plugin instance and add a fresh one. The old customUI
    # GameObject the held ref points at is destroyed; the new instance gets a new one.
    old_uid = old_storable.split("_", 1)[0] if old_storable else ""
    rm = await vam.call(
        "remove_plugin", {"scope": "atom", "atom": person_uid, "uid": old_uid}, timeout=60.0
    )
    add = await vam.call(
        "add_plugin", {"scope": "atom", "atom": person_uid, "url": FIXTURE_REL}, timeout=120.0
    )
    ab = body(add)
    ok_add = add.ok and _is_true(ab.get("loaded"))
    new_storable = None
    if ok_add:
        new_storable = await find_fixture_storable(vam, person_uid)
        if new_storable:
            reactivate = await activate_fixture_panel(vam, person_uid, new_storable)
            say(f"atom plugin rebuilt -> {new_storable} (reactivate ok={reactivate.ok})")

    stale = await ui(vam, "click", ref=held_ref["ref"], label=held_ref["label"])
    chk(
        "a_ref_held_across_a_panel_rebuild_is_refused_as_stale",
        (not stale.ok) and stale.category == "stale_ref",
        {
            "removeOk": rm.ok,
            "rebuildAddOk": ok_add,
            "newStorable": new_storable,
            "category": stale.category,
            "error": str(stale.error)[:250] if stale.error else None,
        },
    )
    return new_storable or old_storable


# ---- Check 6: THE TEXT-FIELD QUESTION -----------------------------------------------------------


async def grade_text_field(vam: Any, person_uid: str, storable_id: str | None) -> None:
    OUT["data"]["textFieldStorable"] = storable_id

    r = await ui(vam, "tree", keyword="TestText", limit=10)
    rows = body(r).get("widgets") or []
    field = next(
        (w for w in rows if isinstance(w, dict) and w.get("type") == "UIDynamicTextField"), None
    )
    if field is None:
        chk(
            "text_field_FIRST_set_when_the_label_still_matches_the_params_registered_name_"
            "routes_through_the_storable",
            False,
            {"reason": "TestText widget not found in a fresh tree read", "rows": rows},
        )
        return

    # Step 1: the fixture seeds its text field's CURRENT TEXT to equal its own registered param
    # name ("TestText") -- the one state in which Task 7's UiSetTextField (which resolves the
    # storable via GetStringJSONParam(label)) can resolve the storable route at all.
    set1 = await ui(vam, "set", ref=field["ref"], label=field["label"], value="first-write")
    s1 = body(set1)
    read1 = (
        await vam.call(
            "get_param",
            {"atom": person_uid, "storable": storable_id, "param": "TestText"},
            timeout=30.0,
        )
        if storable_id
        else None
    )
    v1 = None if read1 is None else read1.content
    chk(
        "text_field_FIRST_set_when_the_label_still_matches_the_params_registered_name_"
        "routes_through_the_storable",
        set1.ok and s1.get("route") == "storable" and str(v1) == "first-write",
        {
            "initialLabel": field.get("label"),
            "route": s1.get("route"),
            "value": s1.get("value"),
            "storableReadback": v1,
            "error": str(set1.error)[:200] if set1.error else None,
        },
    )

    # Step 2: re-read the tree. If the widget's own display really mirrors the storable (the
    # dynamicText binding CreateTextField wires up), a fresh caller now records label "first-write"
    # -- which no longer equals the param's registered name "TestText". Locate it by CURRENT state,
    # not by assuming what it will say.
    r2 = await ui(vam, "tree", keyword="write", limit=10)
    rows2 = body(r2).get("widgets") or []
    field2 = next(
        (w for w in rows2 if isinstance(w, dict) and w.get("type") == "UIDynamicTextField"), None
    )
    OUT["data"]["textFieldAfterFirstSet"] = field2

    if field2 is None:
        chk(
            "text_field_SECOND_set_ROUTE_and_whether_the_owning_storable_OBSERVED_the_change_"
            "is_recorded_honestly",
            False,
            {"reason": "could not locate the text field after the first set", "rows2": rows2},
        )
        return

    set2 = await ui(vam, "set", ref=field2["ref"], label=field2["label"], value="second-write")
    s2 = body(set2)
    read2 = (
        await vam.call(
            "get_param",
            {"atom": person_uid, "storable": storable_id, "param": "TestText"},
            timeout=30.0,
        )
        if storable_id
        else None
    )
    v2 = None if read2 is None else read2.content
    storable_observed_it = str(v2) == "second-write"
    OUT["data"]["textFieldSecondSet"] = {
        "labelUsed": field2.get("label"),
        "route": s2.get("route"),
        "widgetValueReported": s2.get("value"),
        "storableReadbackAfter": v2,
        "storableObservedTheChange": storable_observed_it,
    }
    # The call succeeding is the pass bar -- WHETHER the storable observed the change is the actual
    # answer to the text-field question, recorded as data either way, per the task's instruction not
    # to weaken or pre-judge this check.
    chk(
        "text_field_SECOND_set_ROUTE_and_whether_the_owning_storable_OBSERVED_the_change_"
        "is_recorded_honestly",
        set2.ok,
        {
            "labelUsedForSecondSet": field2.get("label"),
            "route": s2.get("route"),
            "storableObservedTheChange": storable_observed_it,
            "meaning": (
                "if route=='widget' and storableObservedTheChange is False: setting a text field's "
                "own .text does NOT notify its owning JSONStorableString live -- Task 7's storable-"
                "preferred route for TextField only engages when the widget's CURRENT text happens "
                "to equal the param's registered name, which stops holding after the very first "
                "edit made through any route (widget or storable)."
            ),
        },
    )


# ---- Check 7: `ui file goto`, including the failed-navigation path ------------------------------


async def grade_file_goto(vam: Any) -> None:
    r = await ui(vam, "tree", keyword="Browser", limit=10)
    rows = body(r).get("widgets") or []
    browse = find_by_label(rows, "Open Scene Browser")
    if browse is None:
        chk(
            "ui_file_goto_moves_a_real_FileBrowser_to_a_real_directory",
            False,
            {"reason": "'Open Scene Browser' button not found"},
        )
        chk(
            "ui_file_goto_to_a_nonexistent_directory_returns_readback_mismatch",
            False,
            {"reason": "no FileBrowser to test against"},
        )
        return

    click = await ui(vam, "click", ref=browse["ref"], label=browse["label"])
    cb = body(click)
    modal = cb.get("modal") or {}
    OUT["data"]["fileBrowserOpenedModal"] = modal
    opened = bool(click.ok and _is_true(modal.get("fileBrowserOpen")))
    if not opened:
        chk(
            "ui_file_goto_moves_a_real_FileBrowser_to_a_real_directory",
            False,
            {
                "clickOk": click.ok,
                "modal": modal,
                "error": str(click.error)[:200] if click.error else None,
            },
        )
        chk(
            "ui_file_goto_to_a_nonexistent_directory_returns_readback_mismatch",
            False,
            {"reason": "no FileBrowser opened to test against"},
        )
        return

    good = await ui(vam, "file", file_mode="goto", path="Saves/scene")
    gb = body(good)
    chk(
        "ui_file_goto_moves_a_real_FileBrowser_to_a_real_directory",
        good.ok and _is_true(gb.get("navigated")) and gb.get("currentPath") == "Saves/scene",
        {"content": gb, "error": str(good.error)[:200] if good.error else None},
    )

    bad = await ui(
        vam, "file", file_mode="goto", path="Saves/scene/DEFINITELY_NOT_A_REAL_DIR_xyz123"
    )
    bb = body(bad)
    chk(
        "ui_file_goto_to_a_nonexistent_directory_returns_readback_mismatch",
        (not bad.ok) and bad.category == "readback_mismatch",
        {
            "category": bad.category,
            "content": bb,
            "error": str(bad.error)[:250] if bad.error else None,
        },
    )

    # Best-effort cleanup: close the FileBrowser by returning to the session-plugin tab (the same
    # SetActiveUI("MainMenu") call `activate` already makes) rather than leaving a modal open.
    closed = await ui(vam, "activate", scope="session")
    OUT["data"]["fileBrowserClosedModal"] = body(closed).get("modal") if closed.ok else None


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

    checkpoint = await vam.call("checkpoint", {"label": "ui_live_2026_08_21"}, timeout=60.0)
    OUT["data"]["checkpoint"] = (
        body(checkpoint).get("checkpoint") if checkpoint.ok else str(checkpoint.error)[:200]
    )

    ensure_fixture_deployed()

    try:
        say("--- check 3: ui activate opens the session-plugin tab + the re-assert coroutine ---")
        await grade_activate_reassert(vam)

        say("--- atom-scope setup: add a Person + the fixture plugin (also answers check 8) ---")
        person_uid, storable_id = await setup_atom_fixture(vam)

        if person_uid and storable_id:
            say("--- checks 1 & 2: ui tree + prefer exact confidence (atom scope) ---")
            await grade_tree_and_prefer(vam)

            say("--- check 4: ui click + observedChange ---")
            held_ref = await grade_click(vam)

            say("--- check 5: a ref held across a panel rebuild ---")
            storable_id = await grade_stale_ref_rebuild(vam, held_ref, person_uid, storable_id)

            say("--- check 6: THE TEXT-FIELD QUESTION ---")
            await grade_text_field(vam, person_uid, storable_id)

            say("--- check 7: ui file goto, success and failure paths ---")
            await grade_file_goto(vam)
        else:
            reason = "atom-scope fixture setup did not succeed; see the atom-scope check above"
            for name in (
                "ui_tree_against_a_real_plugin_panel_returns_widgets_with_real_labels",
                "a_widget_whose_label_matches_a_registered_action_reports_exact_confidence",
                "a_click_on_a_known_safe_button_fires_and_reports_observedChange",
                "a_ref_held_across_a_panel_rebuild_is_refused_as_stale",
                "text_field_FIRST_set_when_the_label_still_matches_the_params_registered_name_"
                "routes_through_the_storable",
                "ui_file_goto_moves_a_real_FileBrowser_to_a_real_directory",
                "ui_file_goto_to_a_nonexistent_directory_returns_readback_mismatch",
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
        await asyncio.wait_for(DONE.wait(), 2400.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "ui-live-2026-08-21.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
