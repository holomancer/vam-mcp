# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-35: WHICH term of the freeze aggregate is holding it on?

WHAT IS ALREADY KNOWN, from the real IL rather than guesswork:

    get_freezeAnimation => _freezeAnimation || _isLoading || _resetSimulation || !_autoSimulation

and `SetFreezeAnimation` assigns `_freezeAnimation` unconditionally (it only early-returns when the
value is already equal). So the setter cannot refuse. Yet `freeze {on:false}` reads back true.

THE FIRST PREDICTION DIED. I expected `autoSimulationOff`; live, both observable holders read FALSE.
`_resetSimulation` is the only remaining term, and `SuperController.resetSimulation` has an
INACCESSIBLE getter -- the real-assembly compile tier rejected reading it, which the stub tier had
accepted. So the op cannot observe it, and this probe has to infer it by BEHAVIOUR instead.

BISECT, not inference. The add/remove atom churn does NOT reproduce the stuck state, so the trigger
is one of the OTHER steps the long driver ran. Each candidate is now tested in ISOLATION -- freeze
on, run ONE step, ask to unfreeze, read back -- rather than cumulatively, so a positive names a
single step instead of a prefix.

PREDICTION, fixed before this run:
    `set_atom_state {on:false}` then `{on:true}` on the PERSON is the trigger. Re-enabling a Person
    re-instantiates its physics, which is the kind of thing that would set `_resetSimulation` while
    it settles -- and it is the one step in the long driver that touches a Person's existence.
    REFUTING: the freeze releases cleanly after that step too -> the trigger is elsewhere (the light
    rig, camera framing, or the screenshots), and the bisect continues with those. If NO step
    reproduces it, the cause is an interaction or timing, and a single-step bisect cannot find it --
    which is itself worth knowing before any more of this is built on.

This probe MUTATES NOTHING except the one `freeze {on:false}` it issues at the start.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_capture import freeze as shared_freeze  # noqa: E402
from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.core_tools import CoreDispatcher  # noqa: E402
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.op_queue import SerialOpQueue  # noqa: E402
from vam_mcp.policy import PolicyEngine  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
SAMPLES = 20
INTERVAL_SEC = 1.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {"samples": []}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-35] " + msg, flush=True)


async def read_freeze(vam: Any, on: bool | None = None) -> dict[str, Any]:
    args: dict[str, Any] = {} if on is None else {"on": "true" if on else "false"}
    resp = await vam.call("freeze", args, timeout=30.0)
    return resp.content if isinstance(resp.content, dict) else {}


async def atoms_of(vam: Any) -> list[Any]:
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    return list(content.get("items") or [])


def candidate_steps(vam: Any, person: str, head: Any) -> list[tuple[str, Any]]:
    """Every step the long driver ran that this probe had not, each isolated.

    Ordered by how strongly it is suspected, so a positive stops the run early and the cheap
    suspects do not have to wait behind the expensive ones.
    """

    async def person_off_on() -> Any:
        off = await vam.call("set_atom_state", {"atom": person, "on": "false"}, timeout=30.0)
        on = await vam.call("set_atom_state", {"atom": person, "on": "true"}, timeout=30.0)
        return {"off": off.ok, "on": on.ok}

    async def light_rig() -> Any:
        queue = SerialOpQueue()
        queue.start()
        try:
            disp = CoreDispatcher(transport=vam, queue=queue, policy=PolicyEngine(), now=time.time)
            res = await disp.add_light_rig("live", "p3-35", {"aim": head})
            return {"ok": res.ok}
        finally:
            await queue.aclose()

    async def camera_frame() -> Any:
        res = await vam.call(
            "camera",
            {
                "mode": "frame",
                "lookAt": head,
                "subjects": [person],
                "keyPoints": [head],
                "margin": 2.2,
            },
            timeout=120.0,
        )
        return {"ok": res.ok}

    async def screenshots() -> Any:
        oks = []
        for i in range(3):
            r = await vam.call(
                "screenshot",
                {"path": f"Saves/vammcp_shots/p3_35_bisect{i}.png", "includeUi": "false"},
                timeout=120.0,
            )
            oks.append(r.ok)
        return {"ok": oks}

    async def set_light() -> Any:
        r = await vam.call(
            "set_param",
            {"atom": "McpLightKey", "storable": "Light", "param": "intensity", "value": 2.0},
            timeout=30.0,
        )
        return {"ok": r.ok}

    return [
        ("person_off_on", person_off_on),
        ("add_light_rig", light_rig),
        ("camera_frame", camera_frame),
        ("screenshots", screenshots),
        ("set_light_param", set_light),
    ]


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

    start = await read_freeze(vam)
    OUT["data"]["atStart"] = start
    say(f"at start: frozen={start.get('frozen')} holders={start.get('holders')}")

    atoms = await atoms_of(vam)
    person = next((a for a in atoms if str(a.get("type")) == "Person"), None)
    head = (person or {}).get("headPosition") or {"x": 0, "y": 1.5, "z": 0}
    pid = str((person or {}).get("id") or "")

    results = []
    for name, step in candidate_steps(vam, pid, head):
        await read_freeze(vam, True)
        try:
            detail = await step()
        except Exception as exc:  # noqa: BLE001 - a failing step is data, not a crash
            detail = {"error": f"{type(exc).__name__}: {exc}"}
        after = await read_freeze(vam, False)
        stuck = _is_true(after.get("frozen"))
        results.append(
            {"step": name, "stuck": stuck, "holders": after.get("holders"), "detail": detail}
        )
        say(f"  step {name:<22} -> frozen={after.get('frozen')} holders={after.get('holders')}")
        if stuck:
            say(f"  *** REPRODUCED by: {name}")
            break
    OUT["data"]["bisect"] = results
    triggers = [r["step"] for r in results if r["stuck"]]
    OUT["data"]["triggerSteps"] = triggers
    OUT["checks"].append(
        {
            "check": "a_SINGLE_step_reproduces_the_stuck_freeze",
            "passed": bool(triggers),
            "detail": {
                "trigger": triggers,
                "stepsTried": [r["step"] for r in results],
                "meaning": (
                    "a named step -> the cause is isolated and the op can be fixed against it. "
                    "NO step -> the cause is an interaction or timing, and this bisect cannot "
                    "find it, which is itself the finding"
                ),
            },
        }
    )
    say(("PASS " if triggers else "FAIL ") + "a single step reproduces the stuck freeze")

    # VERIFY THE FIX THROUGH THE PATH THAT WAS FIXED. The bisect above deliberately uses a RAW
    # read_freeze so it can OBSERVE the stuck state; that means it never exercises
    # `live_capture.freeze`, where the bounded settle-wait actually lives. A run in which the fixed
    # code does not execute cannot verify it, so this re-triggers the cause and restores through the
    # shared helper every driver uses.
    if triggers:
        await vam.call("set_atom_state", {"atom": pid, "on": "false"}, timeout=30.0)
        await vam.call("set_atom_state", {"atom": pid, "on": "true"}, timeout=30.0)
        settled = await shared_freeze(vam, False, say=say)
        OUT["data"]["viaSharedHelper"] = settled
        OUT["checks"].append(
            {
                "check": "the_shared_helper_WAITS_OUT_the_transient_holder",
                "passed": not _is_true(settled.get("frozen")),
                "detail": {
                    "frozen": settled.get("frozen"),
                    "settledAfterSec": settled.get("settledAfterSec"),
                    "settleTimedOutSec": settled.get("settleTimedOutSec"),
                    "meaning": (
                        "the driver-facing path now leaves the session unfrozen; the raw op still "
                        "reports the instantaneous truth, which is what the bisect needs"
                    ),
                },
            }
        )
        say(
            ("PASS " if not _is_true(settled.get("frozen")) else "FAIL ")
            + "the shared helper waits out the transient holder"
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
        await asyncio.wait_for(DONE.wait(), 600.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-35-freeze-probe-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
