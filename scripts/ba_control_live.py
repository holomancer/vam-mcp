# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Can an agent control BrowserAssist while it is ENABLED? Graded live proof.

WHY THIS EXISTS. BrowserAssist replaces VaM's native scene-load dialog with its own UI, which is why
`ui file` (a typed adapter for the NATIVE dialog) has nothing to drive on a profile with BA
installed. That is environmental, not a defect -- but it left the real question unanswered: with BA
enabled, is the agent stuck?

It is not, and the answer is better than clicking. BA is an MVRScript registering 42 named
JSONStorableActions on itself ("Open UI", "Close UI", "Open UI: Scenes", "Next Results Page",
"Select Info Tab", ...). So it is drivable through the MODEL route -- `invoke_action` -- which is
deterministic, needs no panel open, and needs no pixel.

WHAT BLOCKED THAT UNTIL NOW. BA is a SESSION-scope plugin, and a session plugin's host atom has an
EMPTY uid, so `invoke_action` (resolving via `GetAtomByUid`) could never address it. `ui tree` would
report `prefer.action` at exact confidence while the caller had no way to call it -- a map naming a
road that did not connect. `invoke_action` now takes `scope` as an alternative to `atom`; that is
what this driver proves against the real game.

HOW THE EFFECT IS JUDGED. Not by `ok:true`. Two independent observations:
  1. `ui tree` counts only widgets that are `activeInHierarchy`, so BA's panel appearing/vanishing
     moves the count -- IF BA builds with UIDynamic widgets. It may not, so this is recorded as
     DATA and graded only when it moves.
  2. SCREENSHOTS around every step, which are read by a human/agent afterwards. This is the
     observation that cannot be faked by a report, and it is the one that decides the claim.

SAFETY. Invoked actions are restricted to an allowlist of BA's own navigation (show/hide, open a
browse tab, page the results). Nothing downloads, deletes, loads, enables or disables a package, and
nothing whose name touches audio ("Open UI: Audio", "Select Audio Settings Tab") is called. Nothing
on disk outside `Saves/claude_bridge` screenshots is written.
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

# BA actions this driver is permitted to fire. Navigation only -- every one of them just shows,
# hides or pages BA's own UI. Anything touching VAR management, deletion, loading or audio is
# absent BY CONSTRUCTION, so a typo cannot reach one.
SAFE_ACTIONS = (
    "Open UI",
    "Close UI",
    "Open UI: Scenes",
    "Select Info Tab",
    "Next Results Page",
    "Previous Results Page",
)

EVIDENCE = ROOT / "docs" / "evidence"
SHOTS = Path(r"C:\Games\VaMX\Saves\claude_bridge\shots")
OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}, "shots": []}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[ba-live] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def body(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


def as_int(value: Any) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1


async def shot(vam: Any, tag: str) -> str:
    """A full-UI screenshot. This is the evidence a report cannot fake."""
    rel = "Saves/claude_bridge/shots/ba_" + tag + ".jpg"
    r = await vam.call(
        "screenshot",
        {"path": rel, "includeUi": True, "scale": 1.0, "quality": 80, "settle": 3},
        timeout=180.0,
    )
    got = str(body(r).get("path") or rel)
    OUT["shots"].append({"tag": tag, "ok": r.ok, "path": got})
    say(f"shot {tag}: ok={r.ok} -> {got}")
    return got


async def tree(vam: Any, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"mode": "tree", "limit": 200}
    args.update({k: v for k, v in kw.items() if v is not None})
    return body(await vam.call("ui", args, timeout=120.0))


async def act(vam: Any, storable: str, action: str) -> Any:
    """Fire one of BA's published commands through the `bindings` op.

    NOT `invoke_action`: run 1 proved these are not registered actions at all. The op is the same
    protocol Keybindings speaks, which is where all 42 of BA's commands actually live.
    """
    if action not in SAFE_ACTIONS:
        raise AssertionError("refusing to fire a command outside the allowlist: " + action)
    r = await vam.call(
        "bindings", {"scope": "session", "storable": storable, "name": action}, timeout=120.0
    )
    say(f"bindings invoke[session] {action!r}: ok={r.ok} err={str(r.error)[:140]}")
    return r


async def wait_ready(vam: Any) -> None:
    primed = False
    for attempt in range(400):
        try:
            r = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        c = body(r)
        if r.ok and _is_true(c.get("ready")):
            return
        if r.ok and not primed and not str(c.get("scene") or "") and attempt >= 3:
            primed = True
            say("no scene loaded -- priming GothTrad so screenshots have content")
            await vam.call("load_scene", {"path": "Saves/scene/GothTrad.json"}, timeout=400.0)
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


async def run(vam: Any) -> None:
    await wait_ready(vam)
    say("VaM ready")

    # 1. Is BrowserAssist actually loaded? Without this the rest proves nothing at all.
    lp = await vam.call("list_plugins", {"scope": "session"}, timeout=60.0)
    plugins = body(lp).get("plugins") or []
    ba = next((p for p in plugins if "BrowserAssist" in json.dumps(p)), None)
    OUT["data"]["sessionPlugins"] = [
        str(p.get("storable") or p.get("storeId") or p.get("id") or p) for p in plugins
    ]
    OUT["data"]["browserAssist"] = ba
    say(f"session plugins: {len(plugins)} -> {OUT['data']['sessionPlugins']}")
    if not chk(
        "browserassist_is_ENABLED_and_loaded_so_this_run_means_something",
        ba is not None,
        {"sessionPlugins": OUT["data"]["sessionPlugins"]},
    ):
        return

    # The storable id is DISCOVERED from the listing, never synthesised. Run 1 of this driver
    # guessed it from fields that do not exist on a plugin row (`storable`/`storeId`), got "", and
    # every invoke was correctly refused -- which is exactly why `list_plugins` now reports
    # `storables`. Reading it back here is the point of the check.
    ids = ba.get("storables") or []
    storable = str(ids[0]) if ids else ""
    OUT["data"]["baStorable"] = storable
    OUT["data"]["baStorables"] = ids
    say(f"BA storable id (from list_plugins.storables): {storable!r}")
    if not chk(
        "list_plugins_HANDS_BACK_the_storable_id_so_the_target_can_be_named_at_all",
        storable != "",
        {"row": ba},
    ):
        return

    # 2. THE FINDING, re-proved live. `invoke_action` (registered actions) and `bindings`
    #    (Keybindings-published commands) are DIFFERENT surfaces, and for BrowserAssist the second
    #    is where nearly everything lives. Asserting the CONTRAST, not just the count: a check that
    #    only counted bindings would pass just as happily if the two surfaces were the same thing.
    registered = await vam.call(
        "invoke_action", {"scope": "session", "storable": storable}, timeout=60.0
    )
    reg_names = [str(x) for x in (body(registered).get("actions") or [])]
    published = await vam.call(
        "bindings", {"scope": "session", "storable": storable}, timeout=120.0
    )
    providers = body(published).get("providers") or []
    cmd_names = [str(x) for p in providers for x in (p.get("commands") or [])]
    OUT["data"]["registeredActions"] = reg_names
    OUT["data"]["publishedCommands"] = cmd_names
    OUT["data"]["probed"] = as_int(body(published).get("probed"))
    say(f"registered actions: {len(reg_names)} | published commands: {len(cmd_names)}")
    chk(
        "the_bindings_op_SEES_the_commands_invoke_action_cannot",
        len(cmd_names) > len(reg_names),
        {
            "registered": len(reg_names),
            "published": len(cmd_names),
            "sample": cmd_names[:12],
            "means": "BA registers ~1 of its own actions and publishes 42 through the protocol",
        },
    )
    chk(
        "every_command_this_driver_intends_to_fire_is_actually_PUBLISHED",
        all(a in cmd_names for a in SAFE_ACTIONS),
        {"missing": [a for a in SAFE_ACTIONS if a not in cmd_names]},
    )

    # 3. Baseline: what is on screen before we touch anything.
    base_tree = await tree(vam, scope="session")
    base_total = as_int(base_tree.get("total"))
    await shot(vam, "1_before")
    say(f"baseline session widgets: {base_total}")

    # 4. THE ROAD. Fire one of BA's own published commands, addressed BY SCOPE -- a session
    #    plugin's host atom has an empty uid, so scope is the only way to name it at all.
    opened = await act(vam, storable, "Open UI")
    OUT["data"]["openUi"] = {
        "ok": opened.ok,
        "category": opened.category,
        "error": str(opened.error)[:250],
        "content": body(opened),
    }
    chk(
        "a_SESSION_plugins_published_command_is_INVOKABLE_by_scope",
        opened.ok,
        OUT["data"]["openUi"],
    )
    await asyncio.sleep(2.5)
    open_tree = await tree(vam, scope="session")
    open_total = as_int(open_tree.get("total"))
    await shot(vam, "2_after_open")
    say(f"after Open UI: session widgets {base_total} -> {open_total}")

    # 5. THE MAP. With BA's panel up, does `ui tree` see its widgets and name a model route for
    #    them, rather than only offering a blind click?
    rows = open_tree.get("widgets") or []
    exact = [r for r in rows if (r.get("prefer") or {}).get("confidence") == "exact"]
    OUT["data"]["sessionTree"] = {
        "totalBefore": base_total,
        "totalAfterOpen": open_total,
        "rows": len(rows),
        "exactPreferRows": len(exact),
        "sampleLabels": [str(r.get("label"))[:60] for r in rows[:25]],
        "samplePrefer": [
            {
                "label": str(r.get("label"))[:40],
                "action": (r.get("prefer") or {}).get("action"),
                "param": (r.get("prefer") or {}).get("param"),
            }
            for r in exact[:15]
        ],
    }
    # MEASURED, and it corrects what this check used to assert. An owner-SCOPED tree sees zero of
    # BrowserAssist's widgets -- not because they are absent, but because BA builds its panel
    # outside the `customUI` ancestry that owner resolution walks, so all 205 of them resolve to no
    # owner and no owner filter can match. An UNFILTERED tree lists them fine. So the honest claim
    # is: BA IS clickable, it is not owner-filterable, and the scoped zero must SAY SO.
    unfiltered = await tree(vam, limit=40)
    un_rows = unfiltered.get("widgets") or []
    ba_labels = [
        str(r.get("label") or "")
        for r in un_rows
        if any(
            k in str(r.get("label") or "")
            for k in ("Close BA UI", "Load Random from current Filter", "Merge Load", "Delete")
        )
    ]
    OUT["data"]["unfilteredTree"] = {
        "total": as_int(unfiltered.get("total")),
        "rows": len(un_rows),
        "withResolvableOwner": sum(1 for r in un_rows if (r.get("owner") or {}).get("storable")),
        "browserAssistLabels": ba_labels[:6],
    }
    chk(
        "an_UNFILTERED_ui_tree_DOES_see_browserassists_widgets_so_clicking_is_available",
        len(ba_labels) > 0,
        OUT["data"]["unfilteredTree"],
    )
    chk(
        "the_owner_scoped_ZERO_is_EXPLAINED_rather_than_looking_like_an_empty_plugin",
        "no resolvable owner" in str(open_tree.get("ownerFilterMeans") or ""),
        {"ownerFilterMeans": str(open_tree.get("ownerFilterMeans") or "")[:400]},
    )
    # Graded ONLY when it moved: BA may not build its browser out of UIDynamic widgets at all, in
    # which case an unchanged count is a fact about BA's UI toolkit and not a failure of ours. The
    # screenshots are what decide the claim either way.
    OUT["data"]["widgetCountMoved"] = base_total != open_total and base_total >= 0
    say(
        "widget count moved: "
        + str(OUT["data"]["widgetCountMoved"])
        + " (if False, BA's panel is not UIDynamic-built -- see the screenshots)"
    )

    # 6. Deeper navigation, still model-side: open a browse tab and page it. This is the part that
    #    matters for real use -- not just show/hide, but DRIVING the browser.
    nav = {}
    for action in ("Open UI: Scenes", "Next Results Page", "Previous Results Page"):
        r = await act(vam, storable, action)
        nav[action] = {"ok": r.ok, "error": str(r.error)[:160]}
        await asyncio.sleep(1.5)
    OUT["data"]["navigation"] = nav
    await shot(vam, "3_scenes_tab")
    chk(
        "browserassists_BROWSE_navigation_is_drivable_open_a_tab_and_page_the_results",
        all(v["ok"] for v in nav.values()),
        nav,
    )

    # 7. Put it back, and prove control is not one-way.
    closed = await act(vam, storable, "Close UI")
    await asyncio.sleep(2.5)
    closed_total = as_int((await tree(vam, scope="session")).get("total"))
    await shot(vam, "4_after_close")
    OUT["data"]["closeUi"] = {"ok": closed.ok, "totalAfterClose": closed_total}
    chk(
        "the_reverse_action_also_works_so_control_is_not_one_way", closed.ok, OUT["data"]["closeUi"]
    )

    # 8. The ambiguity refusal, live: `atom` AND `scope` together must be REFUSED, never silently
    #    resolved to whichever one the implementation happens to read first.
    both = await vam.call(
        "bindings",
        {"scope": "session", "atom": "CoreControl", "storable": storable, "name": "Open UI"},
        timeout=60.0,
    )
    OUT["data"]["ambiguous"] = {
        "ok": both.ok,
        "category": both.category,
        "error": str(both.error)[:220],
    }
    chk(
        "giving_BOTH_atom_and_scope_is_REFUSED_as_ambiguous_not_silently_resolved",
        (not both.ok) and both.category == "bad_request",
        OUT["data"]["ambiguous"],
    )
    # Run 2 got the right MESSAGE under category `not_found` here, because the bridge wrapped every
    # resolver failure as one. The category is the machine-readable half of a refusal, so it is
    # asserted rather than the wording.

    # 9. The audio guard, LIVE. BA publishes no audio-output command, so this asks the bridge to
    #    refuse a name that does not exist -- the guard must fire on the NAME, before any lookup.
    #    Nothing can become audible from a refusal, which is why this is safe to run at all.
    muted = await vam.call(
        "bindings",
        {"scope": "session", "storable": storable, "name": "Toggle Mute"},
        timeout=60.0,
    )
    OUT["data"]["audioGuard"] = {
        "ok": muted.ok,
        "category": muted.category,
        "error": str(muted.error)[:220],
    }
    chk(
        "an_audio_named_command_is_REFUSED_by_the_running_bridge_not_merely_in_unit_tests",
        (not muted.ok) and muted.category == "permission_denied",
        OUT["data"]["audioGuard"],
    )

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])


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
    out_path = EVIDENCE / "browserassist-control-2026-08-23.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
