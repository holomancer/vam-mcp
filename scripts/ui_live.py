# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Live check of the `ui` op (tree, activate, click, set) and the `ui_file` op.

The C# tests run these ops against a hand-written stand-in for VaM's UI; this script runs them
against the real one. It drives the VaM that is already running and never launches or stops it.
Stop the shared hub first (`python -m vam_mcp hub stop`): this script serves the bridge port itself.

THE FIXTURE. All the widgets it drives, except in check 3, belong to
`tests/fixtures/vam/VamMcpUiFixture.cs`, a small plugin copied to VaM's `Custom/Scripts/` and added
with `add_plugin`. It has NO audio-related control anywhere. That file's header says what each
widget is for.

WHY THE FIXTURE SITS ON A PERSON. A session plugin's widgets can stay inactive whatever tab is
selected: another session plugin (BrowserAssist, for one) can cover the whole session-plugins panel
with its own. Activating a plugin at ATOM scope turns on that plugin's own panel
(`customUI.gameObject.SetActive(true)`), so its widgets are reachable whatever else is loaded.
Adding the Person and activating the fixture is check 8, and the setup for checks 1, 2 and 4 to 7.

CHECK 3 NEEDS BrowserAssist loaded as a session plugin. It checks that the session-plugins tab stays
selected, so it watches a widget whose visibility depends on that tab: BrowserAssist's "Load Scene".
CHECK 7 NEEDS THE OPPOSITE: it drives VaM's own file dialog, which never opens in a VaM started with
BrowserAssist. So no single run passes both.

THE TEXT FIELD (`grade_text_field`). `ui set` finds the string param behind a text field by the
widget's label, and a text field's label IS its current text. The fixture's field starts with the
text "TestText", its param's own name, so the FIRST set finds the param. After that the label no
longer matches, so a SECOND set must be refused (`readback_mismatch`) and leave the param alone.

NOTHING AUDIBLE. The Person is removed in a `finally`. A checkpoint, the copied fixture in
`Custom/Scripts/VamMcpUiFixture/` and `live-evidence/ui-live.json` stay. With no scene open it loads
VaM's stock default scene. The VaM folder is `VAM_MCP_VAM_ROOT`, else `C:\\Games\\VaMX`.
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

from live_link import VAM_ROOT_FOR_LINK, serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "live-evidence"
VAM_ROOT = VAM_ROOT_FOR_LINK
FIXTURE_SRC = ROOT / "tests" / "fixtures" / "vam" / "VamMcpUiFixture.cs"
FIXTURE_REL = "Custom/Scripts/VamMcpUiFixture/VamMcpUiFixture.cs"
FIXTURE_DST = VAM_ROOT / "Custom" / "Scripts" / "VamMcpUiFixture" / "VamMcpUiFixture.cs"
PERSON_ID = "UiFixturePerson"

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


#: A VaM launched with no scene argument answers `ping` with `ready:false` until something loads, so
#: this scene is loaded then. It ships with VaM.
PRIME_SCENE = "Saves/scene/MeshedVR/default.json"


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
            say(f"connected but no scene has loaded -- loading {PRIME_SCENE}")
            await vam.call("load_scene", {"path": PRIME_SCENE}, timeout=300.0)
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


async def ui(vam: Any, mode: str, **kw: Any) -> Any:
    if mode == "file":  # its own op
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
    """Open the fixture's own panel. The first call's reply is what check 8 grades."""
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
    say(f"atom-scope activation: {outcome}")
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

    # Watch a widget that depends on TabSessionPlugins staying selected: BrowserAssist's "Load
    # Scene" button, not a widget of the fixture (see the module docstring). Opening the main menu
    # runs its own default-tab setup, and if that replaced our SetMainMenuTab a few frames later,
    # this panel would disappear too.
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
            "observedVia": "BrowserAssist's own widget, not the fixture (see module docstring)",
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


# ---- Check 6: setting a text field twice --------------------------------------------------------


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

    # Step 1: the field's CURRENT TEXT equals its param's registered name ("TestText"), the one
    # state in which UiSetTextField, which calls GetStringJSONParam(label), finds the storable.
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

    # Step 2: read the tree again. If the widget shows the storable's value (the dynamicText binding
    # CreateTextField makes), its label is now "first-write", no longer the param's name. Find it by
    # what the tree says now.
    r2 = await ui(vam, "tree", keyword="write", limit=10)
    rows2 = body(r2).get("widgets") or []
    field2 = next(
        (w for w in rows2 if isinstance(w, dict) and w.get("type") == "UIDynamicTextField"), None
    )
    OUT["data"]["textFieldAfterFirstSet"] = field2

    if field2 is None:
        chk(
            "text_field_SECOND_set_is_REFUSED_and_the_param_keeps_the_first_value",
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
    OUT["data"]["textFieldSecondSet"] = {
        "labelUsed": field2.get("label"),
        "route": s2.get("route"),
        "widgetValueReported": s2.get("value"),
        "storableReadbackAfter": v2,
    }
    # With no param to be found by the label, the bridge can only change the text shown. That must
    # come back as a refusal, never as success, because the plugin does not see the new text.
    chk(
        "text_field_SECOND_set_is_REFUSED_and_the_param_keeps_the_first_value",
        (not set2.ok)
        and set2.category == "readback_mismatch"
        and s2.get("route") == "widget"
        and str(v2) == "first-write",
        {
            "labelUsedForSecondSet": field2.get("label"),
            "category": set2.category,
            "route": s2.get("route"),
            "storableReadback": v2,
            "meaning": (
                "ui set finds the param by the field's current text, which stops matching the "
                "param's name after the first edit. set_param with the param's name always works."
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

    checkpoint = await vam.call("checkpoint", {"label": "ui_live"}, timeout=60.0)
    OUT["data"]["checkpoint"] = (
        body(checkpoint).get("checkpoint") if checkpoint.ok else str(checkpoint.error)[:200]
    )

    ensure_fixture_deployed()

    try:
        say("--- check 3: ui activate opens the session-plugin tab + the re-assert coroutine ---")
        await grade_activate_reassert(vam)

        say("--- check 8, and the setup for the rest: add a Person + the fixture plugin ---")
        person_uid, storable_id = await setup_atom_fixture(vam)

        if person_uid and storable_id:
            say("--- checks 1 & 2: ui tree + prefer exact confidence (atom scope) ---")
            await grade_tree_and_prefer(vam)

            say("--- check 4: ui click + observedChange ---")
            held_ref = await grade_click(vam)

            say("--- check 5: a ref held across a panel rebuild ---")
            storable_id = await grade_stale_ref_rebuild(vam, held_ref, person_uid, storable_id)

            say("--- check 6: setting a text field twice ---")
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
    out_path = EVIDENCE / "ui-live.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
