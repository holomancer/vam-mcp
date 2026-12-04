# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-23 probe: does the read-back verdict behave against REAL VaM params?

WHY A LIVE PROBE FOR A [HEADLESS] TASK. The unit tier proves the verdict logic and the stub
can model a clamp -- but a MODELLED clamp is my guess about VaM wearing a stub's clothes. Real
`JSONStorableFloat`s are `constrained`, and the ADJUSTED verdict (the write landed, VaM narrowed
it) is the one outcome whose existence is a claim about VaM rather than about this code.
`phase1_exit.py` passed 24/24 with these changes, but it never CALLS set_param, so it proves no
regression in the surface and nothing about this path.

Two checks against `CoreControl`'s GlobalLighting, chosen because it is a plain float, present in
every scene, and trivially restorable:
  1. a set that should LAND reports ok and reads back the value asked for;
  2. a set FAR out of range must not become `readback_mismatch` -- either VaM stores it
     (verified) or clamps it (adjusted), and both are successes. A mismatch here would mean the
     check fires on ordinary clamping, which is what would get it switched off.

DELIBERATELY NOT CHECKED HERE: the bool `0`-means-false fix. Proving it live means flipping some
real toggle in the scene the user may be looking at, and its semantics are already pinned by the IL
(`WireBooleanTests`) against a faithful `AsBool` stub. Named rather than quietly skipped.

RESTORES EVERYTHING in a `finally`, including on failure: this pokes a live scene the user may be
looking at.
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

EVIDENCE = ROOT / "docs" / "evidence"
ATOM = "CoreControl"
STORABLE = "GlobalLighting"
FLOAT_PARAM = "masterIntensity"
LINK_TIMEOUT_SEC = 420.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}


def say(msg: str) -> None:
    print("[p2-23] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


async def probe(client: Any) -> None:
    async def call(op: str, **args: Any) -> dict[str, Any]:
        # `client.call` answers a VamResponse, not a dict. The first version of this probe took it
        # for a mapping and reported "could not read the param" for a read that plainly SUCCEEDED
        # (ok=True, content='0.1') -- a driver bug wearing the costume of a product bug.
        reply = await asyncio.wait_for(client.call(op, args), 60.0)
        if isinstance(reply, dict):
            return reply
        return {
            "ok": getattr(reply, "ok", None),
            "content": getattr(reply, "content", None),
            "error": getattr(reply, "error", None),
            "category": getattr(reply, "category", None),
        }

    ready = await call("ping")
    OUT["data"]["ping"] = {k: ready.get(k) for k in ("ok", "ready", "protocol")}

    original = await call("get_param", atom=ATOM, storable=STORABLE, param=FLOAT_PARAM)
    OUT["data"]["original"] = original
    if not original.get("ok"):
        chk("the_probe_could_read_its_target_param", False, original)
        return
    before = float(str(original.get("content")))
    OUT["data"]["beforeValue"] = before

    try:
        # 1. A value that should land exactly.
        want = round(before + 0.05, 4) if before < 1.0 else round(before - 0.05, 4)
        landed = await call(
            "set_param", atom=ATOM, storable=STORABLE, param=FLOAT_PARAM, value=want
        )
        got = None
        if landed.get("ok"):
            got = float(str(landed.get("content")))
        chk(
            "an_IN_RANGE_set_is_VERIFIED_and_reads_back_what_was_asked",
            bool(landed.get("ok")) and got is not None and abs(got - want) < 1e-3,
            {"requested": want, "reply": landed},
        )

        # 2. Far out of range. VaM either stores it or clamps it; NEITHER is a mismatch.
        absurd = 1000000.0
        clamped = await call(
            "set_param", atom=ATOM, storable=STORABLE, param=FLOAT_PARAM, value=absurd
        )
        chk(
            "an_OUT_OF_RANGE_set_is_NOT_reported_as_a_readback_mismatch",
            bool(clamped.get("ok")),
            {
                "requested": absurd,
                "reply": clamped,
                "meaning": "a clamp is VaM working correctly; calling it a failed write is the "
                "mistake that would get this check switched off",
            },
        )
        stored_after_absurd = await call(
            "get_param", atom=ATOM, storable=STORABLE, param=FLOAT_PARAM
        )
        OUT["data"]["afterAbsurd"] = stored_after_absurd
    finally:
        restore = await call(
            "set_param", atom=ATOM, storable=STORABLE, param=FLOAT_PARAM, value=before
        )
        OUT["data"]["restore"] = restore
        final = await call("get_param", atom=ATOM, storable=STORABLE, param=FLOAT_PARAM)
        OUT["data"]["finalValue"] = final.get("content")
        chk(
            "the_probe_LEFT_THE_SCENE_AS_IT_FOUND_IT",
            bool(restore.get("ok")) and abs(float(str(final.get("content"))) - before) < 1e-3,
            {"before": before, "final": final.get("content")},
        )


async def run() -> None:
    linked = asyncio.Event()

    async def handler(client: Any) -> None:
        try:
            await probe(client)
        except Exception as exc:  # noqa: BLE001 - an observation, not a crash
            import traceback

            OUT["error"] = f"{type(exc).__name__}: {exc}"
            OUT["traceback"] = traceback.format_exc()[-1500:]
            say("ERROR " + OUT["error"])
        finally:
            linked.set()

    server = await serve_vam_authenticated(handler)
    say("listening on 127.0.0.1:8760 -- waiting for the running VaM to re-dial")
    try:
        await asyncio.wait_for(linked.wait(), LINK_TIMEOUT_SEC)
    except TimeoutError:
        OUT["data"]["timedOut"] = True
        say("timed out waiting for VaM to dial in")
    finally:
        server.close()
        await server.wait_closed()

    OUT["ok"] = bool(OUT["checks"]) and all(c["passed"] for c in OUT["checks"])


async def main() -> int:
    await run()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p2-23-readback-probe-2026-07-30.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
