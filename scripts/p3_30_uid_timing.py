# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-30: WHEN does a Person atom's uid change, and is our settle gate to blame?

THE OBSERVATION. In the 2026-07-28 batch a Person uid resolved right after `load_scene` returned as
`Person`; minutes later that uid was dead and the live Person was `Girl`. I recorded two candidate
causes and refused to pick one: (a) `load_scene`'s settle gate returns before atom uids are final --
a real gap in P1-24 clause 1 -- or (b) an artefact of re-running the driver against an instance that
had already loaded the scene.

WHAT CHANGED BEFORE THIS RUN, and it inverts the framing. `Saves/scene/MeshedVR/default.json`
declares its Person as **`Person`**, and its 18 atoms match the live set exactly. So the uid I
called "stale" was the CORRECT one, straight out of the file, and **`Girl` appears nowhere in that
scene**. Something renames the atom AFTER the file is read. That makes this a question about VaM's
behaviour, not only about our gate.

THE KNOWN ANSWER comes from an INDEPENDENT source: the scene file itself, parsed separately, says
the Person is `Person` and the scene has 18 atoms.

PREDICTIONS, fixed before the run:
  1. On a COLD launch, the FIRST `list_atoms` after `ready` shows the Person as `Person`, and a
     later sample shows `Girl` -- i.e. the rename happens on a clock we can see.
     REFUTING: it is `Girl` in the very first sample. That would mean the rename completes BEFORE
     `ready`, our settle gate is not implicated at all, and the earlier `Person` reading came from
     somewhere else entirely -- which I would have to explain rather than wave at.
     I am genuinely unsure which way this goes; that is why it is being measured.
  2. After `load_scene` RETURNS, the atom set is NOT yet final -- a sample seconds later differs.
     REFUTING: the set is constant across the whole window, which would clear P1-24's settle gate
     and make the original observation a warm-instance artefact (candidate (b)).
  3. The scene's ATOM COUNT live matches the file's 18 (plus nothing) once settled.
     REFUTING: a different count means we are not looking at the scene we think we are, and every
     other reading here is suspect.

NOT ANSWERED BY THIS RUN: *why* VaM renames the atom. This measures WHEN, which is what decides
whether P1-24 has a defect. The mechanism is a separate question and will be recorded as open.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
SCENE = "Saves/scene/MeshedVR/default.json"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-30] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def expected_from_file() -> dict[str, Any]:
    """The scene file, parsed independently of anything under test."""
    raw = json.loads((VAM_ROOT / SCENE).read_text(encoding="utf-8"))
    atoms = raw.get("atoms", [])
    return {
        "persons": [a.get("id") for a in atoms if a.get("type") == "Person"],
        "atomCount": len(atoms),
    }


async def sample(vam: Any, t0: float) -> dict[str, Any]:
    """One (elapsed, person uid, atom count) reading."""
    resp = await vam.call("list_atoms", {}, timeout=30.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    items = content.get("items") or []
    persons = [str(a.get("id")) for a in items if str(a.get("type")) == "Person"]
    return {
        "t": round(time.monotonic() - t0, 2),
        "persons": persons,
        "atomCount": int(content.get("total") or len(items)),
    }


async def watch(vam: Any, t0: float, seconds: float, label: str) -> list[dict[str, Any]]:
    """Sample on a clock, printing progress so the run is never a silent wait."""
    out: list[dict[str, Any]] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        row = await sample(vam, t0)
        out.append(row)
        say(f"  {label} t={row['t']}s persons={row['persons']} atoms={row['atomCount']}")
        await asyncio.sleep(1.0)
    return out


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
    t0 = time.monotonic()
    say("VaM reported ready (cold launch, scene loaded by VDS -- no load_scene called yet)")

    expected = expected_from_file()
    OUT["data"]["expectedFromFile"] = expected
    say(f"known answer from the file: persons={expected['persons']} atoms={expected['atomCount']}")

    # --- PHASE A: watch a COLD instance with NO load_scene of our own -------------------------
    cold = await watch(vam, t0, 20.0, "cold")
    OUT["data"]["coldSamples"] = cold
    first = cold[0] if cold else {"persons": []}
    last_cold = cold[-1] if cold else {"persons": []}

    chk(
        "the_FIRST_sample_after_ready_matches_the_scene_FILE",
        first.get("persons") == expected["persons"],
        {
            "first": first.get("persons"),
            "file": expected["persons"],
            "meaning": "if these differ, the rename completes BEFORE ready and our gate is not "
            "implicated",
        },
    )
    changed_cold = first.get("persons") != last_cold.get("persons")
    OUT["data"]["renamedWithoutAnyLoadScene"] = changed_cold
    chk(
        "the_uid_is_STABLE_on_a_cold_instance_we_never_touched",
        not changed_cold,
        {
            "first": first.get("persons"),
            "last": last_cold.get("persons"),
            "meaning": "a change here happens with NO load_scene of ours, so it cannot be our "
            "settle gate",
        },
    )

    # --- PHASE B: now call load_scene and watch again -----------------------------------------
    say("calling load_scene " + SCENE)
    resp = await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    # Record the WHOLE reply. Picking out four keys meant the P3-31 verification could not report
    # uidSettleSec / uidStable -- the fix's own instrumentation was invisible in its own evidence.
    OUT["data"]["loadScene"] = {"ok": resp.ok, "content": content}
    say(f"load_scene returned ready={content.get('ready')} waited={content.get('waitedSec')}")

    after = await watch(vam, t0, 20.0, "post-load")
    OUT["data"]["postLoadSamples"] = after
    first_after = after[0] if after else {"persons": []}
    last_after = after[-1] if after else {"persons": []}

    chk(
        "the_atom_set_is_FINAL_when_load_scene_RETURNS",
        first_after.get("persons") == last_after.get("persons"),
        {
            "immediatelyAfterReturn": first_after.get("persons"),
            "twentySecondsLater": last_after.get("persons"),
            "meaning": "a change AFTER the gate passed is a real P1-24 clause-1 defect: an agent "
            "holding a uid across a load holds a stale handle",
        },
    )
    chk(
        "the_live_atom_COUNT_matches_the_file",
        int(last_after.get("atomCount") or -1) == expected["atomCount"],
        {"live": last_after.get("atomCount"), "file": expected["atomCount"]},
    )

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        if started["once"]:
            say("ignoring a reconnect")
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
        await asyncio.wait_for(DONE.wait(), 900.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-30-uid-timing-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
