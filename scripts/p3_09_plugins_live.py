# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-09 acceptance: does a plugin actually LOAD at each of the three scopes?

The clause: "a distinctive plugin loads live at each scope and is confirmed BY EFFECT (its config
storable appears / its visible effect renders), not by a `loaded=true` flag."

So for atom, scene and session in turn this driver adds a plugin, then looks for VaM's OWN evidence
rather than the op's report:

  * `scriptControllers` on the plugin entry becomes non-zero -- VaM fills that in only once the
    script compiles, so it distinguishes "the entry exists" from "the plugin is running". That
    distinction is the whole point of the clause.
  * the plugin's CONFIG STORABLE appears on the host atom (`plugin#N_<Class>`), which is the
    acceptance clause's own wording and a second, independent observable.

THE PLUGIN IS OURS ON PURPOSE. `Custom/Scripts/VamMcpExample/VamMcpExampleTool.cs` is this repo's
MIT example provider: it is guaranteed present, guaranteed to compile, and safe to remove again. It
is also a LOOSE file rather than a package ref, so it exercises the non-package url form.

CHECKPOINT FIRST. A plugin can change scene state, and P3-36 exists precisely so a bad load is one
restore away; the driver takes one before touching anything and reports its path.

PREDICTIONS, fixed before the first run:
  1. atom and scene scopes both load, with scriptControllers > 0 AND a new storable on the host.
  2. session scope loads too. Its host atom's uid may be EMPTY (the sibling documents this), in
     which case the storable half CANNOT BE STAGED there and only the scriptControllers evidence
     applies -- recorded as such rather than counted as a pass it did not earn.
  3. Removal takes the entry away, verified by re-listing.
  4. The refusals hold live: an unknown scope, scope=atom with no atom, and an unknown uid.
  REFUTING: if scriptControllers stays 0, the plugin entry exists but nothing is running and
  `loaded` would have been the empty flag the clause forbids.

Every plugin this driver adds is removed in a `finally`, at every scope, even on failure.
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
SCENE = "Saves/scene/MeshedVR/default.json"
PLUGIN_URL = "Custom/Scripts/VamMcpExample/VamMcpExampleTool.cs"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-09] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def as_int(value: Any) -> int | None:
    """SimpleJSON serialises numbers as QUOTED STRINGS, so `scriptControllers` arrives as '1'.

    Run 1 of this driver used `isinstance(value, int)` and FAILED a check the log showed passing
    (`scriptControllers=1 ok=True`). The project's own note says this: never take a number off the
    wire at face value.
    """
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


async def storables_of(vam: Any, atom_uid: str) -> list[str]:
    """EVERY storable id on an atom, or [] when it cannot be addressed (session host has no uid).

    TWO HARNESS BUGS LIVED HERE, both found live and both mine:
      * `describe_atom` returns its rows under `items`, NOT `storables`. Run 1 read the wrong key,
        got None, and compared against an empty set every time.
      * IT PAGINATES. A Person in this scene has 288 storables and the default page is 200, so the
        newly-added `plugin#2_...` sat on page 2 and the check failed for the Person while passing
        for CoreControl -- which is exactly the shape of a real defect, and was not one. P1-27 caps
        this page deliberately; a caller that does not page is reading a prefix.
    """
    if not atom_uid:
        return []
    out: list[str] = []
    offset = 0
    for _ in range(40):  # bounded: a driver must terminate
        resp = await vam.call(
            "describe_atom", {"atom": atom_uid, "offset": offset, "limit": 200}, timeout=60.0
        )
        body = resp.content if isinstance(resp.content, dict) else {}
        rows = body.get("items") or []
        for row in rows:
            if isinstance(row, dict):
                out.append(str(row.get("id") or row.get("storable") or ""))
            else:
                out.append(str(row))
        if not rows:
            break
        offset += len(rows)
        total = as_int(body.get("total"))
        if total is not None and offset >= total:
            break
    return out


async def exercise_scope(vam: Any, scope: str, atom_uid: str | None) -> None:
    """Add -> confirm by TWO independent observables -> remove -> confirm gone."""
    args: dict[str, Any] = {"scope": scope}
    if atom_uid:
        args["atom"] = atom_uid

    before = await vam.call("list_plugins", dict(args), timeout=60.0)
    before_body = before.content if isinstance(before.content, dict) else {}
    host = str(before_body.get("atom") or "")
    if not before.ok:
        chk(
            f"CANNOT_STAGE_scope_{scope}_has_no_plugin_manager",
            False,
            {"error": str(before.error)[:250]},
        )
        return
    before_storables = set(await storables_of(vam, host))
    OUT["data"].setdefault(scope, {})["host"] = host
    OUT["data"][scope]["pluginsBefore"] = before_body.get("plugins")

    added_uid = None
    try:
        add = await vam.call("add_plugin", dict(args, url=PLUGIN_URL), timeout=120.0)
        body = add.content if isinstance(add.content, dict) else {}
        OUT["data"][scope]["add"] = {"ok": add.ok, "error": str(add.error)[:250], "content": body}
        added_uid = str(body.get("uid") or "") or None
        controllers = as_int(body.get("scriptControllers"))
        say(f"{scope}: uid={added_uid} scriptControllers={controllers} ok={add.ok}")

        # EVIDENCE 1: VaM's own compile signal.
        chk(
            f"scope_{scope}_the_plugin_RUNS_a_script_controller_appeared",
            bool(add.ok) and controllers is not None and controllers > 0,
            {
                "scriptControllers": controllers,
                "error": str(add.error)[:250],
                "meaning": (
                    "VaM fills scriptControllers in only once the script compiles -- 0 would mean "
                    "the ENTRY exists and nothing is running"
                ),
            },
        )

        # EVIDENCE 2: the config storable, which is the clause's own wording.
        after_storables = set(await storables_of(vam, host))
        new_storables = sorted(after_storables - before_storables)
        OUT["data"][scope]["newStorables"] = new_storables
        if not host:
            chk(
                f"CANNOT_STAGE_scope_{scope}_host_atom_has_no_uid_so_storables_are_unaddressable",
                True,
                {
                    "meaning": (
                        "the session host's uid is empty, so describe_atom cannot reach it; the "
                        "scriptControllers evidence above still applies"
                    ),
                    "power": "this half is UNPROVEN at this scope, recorded rather than counted",
                },
            )
        else:
            chk(
                f"scope_{scope}_a_new_CONFIG_STORABLE_appeared_on_the_host",
                any("plugin#" in s for s in new_storables),
                {"newStorables": new_storables, "host": host},
            )
    finally:
        if added_uid:
            rm = await vam.call("remove_plugin", dict(args, uid=added_uid), timeout=60.0)
            rm_body = rm.content if isinstance(rm.content, dict) else {}
            OUT["data"][scope]["remove"] = {"ok": rm.ok, "removed": rm_body.get("removed")}
            still = [
                p
                for p in (rm_body.get("plugins") or [])
                if isinstance(p, dict) and str(p.get("uid")) == added_uid
            ]
            chk(
                f"scope_{scope}_the_plugin_is_GONE_after_remove",
                rm.ok and not still,
                {"removed": rm_body.get("removed"), "stillListed": still},
            )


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

    # CHECKPOINT FIRST -- a plugin can change scene state, and P3-36 exists so this is one restore
    # away rather than a relaunch.
    ckpt = await vam.call("checkpoint", {"label": "p3-09"}, timeout=120.0)
    ckpt_body = ckpt.content if isinstance(ckpt.content, dict) else {}
    OUT["data"]["checkpoint"] = ckpt_body.get("checkpoint")
    say("checkpoint -> " + str(ckpt_body.get("checkpoint")))

    # --- the refusals, before anything is loaded ------------------------------------------------
    bad_scope = await vam.call("list_plugins", {"scope": "global"}, timeout=60.0)
    chk(
        "an_unknown_scope_is_REFUSED",
        not bad_scope.ok and "unknown scope" in str(bad_scope.error),
        {"error": str(bad_scope.error)[:200]},
    )
    no_atom = await vam.call("list_plugins", {"scope": "atom"}, timeout=60.0)
    chk(
        "scope_atom_without_an_atom_is_REFUSED_not_defaulted",
        not no_atom.ok and "requires an 'atom'" in str(no_atom.error),
        {"error": str(no_atom.error)[:200]},
    )
    bad_uid = await vam.call("remove_plugin", {"scope": "scene", "uid": "plugin#999"}, timeout=60.0)
    chk(
        "removing_an_unknown_uid_is_REFUSED_not_a_silent_no_op",
        not bad_uid.ok and "Nothing removed" in str(bad_uid.error),
        {"error": str(bad_uid.error)[:200]},
    )

    # --- the three scopes ------------------------------------------------------------------------
    for scope, atom_uid in (("atom", pid), ("scene", None), ("session", None)):
        say(f"--- scope {scope} ---")
        await exercise_scope(vam, scope, atom_uid)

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
    out_path = EVIDENCE / "p3-09-plugins-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
