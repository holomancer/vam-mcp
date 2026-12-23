# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Live check: `list_atoms` and `describe_atom` answer inside a batch frame.

The unit tests cover the hub's side: the argument checks and page bounds both tools get from
`PAGED_READS`, batched or not. Only the running bridge can show that it runs them in a batch, so
this asks for both IN ONE FRAME, alongside `list_body_parts`: atom positions plus a body's geometry
at ONE INSTANT, the mixed read a batch is for.

Nothing in the scene is created, moved, written or invoked. But when no scene is open, or the open
one has no Person, it loads VaM's stock default scene in its place, and unsaved changes are lost.
The result goes to `live-evidence/batch-paged-reads.json`.

Stop the shared hub first (`python -m vam_mcp hub stop`): this script serves the bridge port itself.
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

EVIDENCE = ROOT / "live-evidence"
#: Loaded when a scene with a Person is needed. It ships with VaM.
STOCK_SCENE = "Saves/scene/MeshedVR/default.json"
OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[batch-live] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def body(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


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
            say("no scene loaded -- loading the stock scene so there are atoms to read")
            await vam.call("load_scene", {"path": STOCK_SCENE}, timeout=400.0)
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


async def find_person(vam: Any) -> str | None:
    """The Person's uid, asked for BY TYPE: a Person can have any name."""
    resp = await vam.call("list_atoms", {"type": "Person", "offset": 0, "limit": 50}, timeout=60.0)
    for item in body(resp).get("items") or []:
        if isinstance(item, dict) and item.get("id"):
            return str(item["id"])
    return None


async def run(vam: Any) -> None:
    await wait_ready(vam)
    say("VaM ready")

    # Who is in the scene? (Also the single-call reference the batch member is compared against.)
    single = await vam.call("list_atoms", {"offset": 0, "limit": 50}, timeout=60.0)
    items = body(single).get("items") or []
    atom_ids = [str(i.get("id")) for i in items if isinstance(i, dict)]
    person = await find_person(vam)
    OUT["data"]["atoms"] = atom_ids
    say(f"atoms: {atom_ids}")
    if person is None:
        # A frame without a Person cannot show the mixed read, so load a scene that has one rather
        # than check the easy half only.
        say("no Person atom -- loading the stock scene, which has one")
        await vam.call("load_scene", {"path": STOCK_SCENE}, timeout=400.0)
        await wait_ready(vam)
        single = await vam.call("list_atoms", {"offset": 0, "limit": 50}, timeout=60.0)
        items = body(single).get("items") or []
        atom_ids = [str(i.get("id")) for i in items if isinstance(i, dict)]
        person = await find_person(vam)
        OUT["data"]["atoms"] = atom_ids
        say(f"atoms after load: {atom_ids}")
    if not chk("the_scene_HAS_atoms_so_this_run_can_mean_something", bool(atom_ids)):
        return
    chk(
        "a_PERSON_is_present_so_the_frame_mixes_atoms_and_body_parts",
        person is not None,
        {"atoms": atom_ids},
    )

    # THE FRAME: three DIFFERENT reads, one round trip.
    ops: list[dict[str, Any]] = [
        {"tool": "list_atoms", "arguments": {"offset": 0, "limit": 50}},
        {
            "tool": "describe_atom",
            "arguments": {"atom": person or atom_ids[0], "category": "float", "limit": 5},
        },
    ]
    if person:
        ops.append({"tool": "list_body_parts", "arguments": {"atom": person}})

    frame = await vam.call("batch", {"ops": ops}, timeout=120.0)
    entries = body(frame).get("ops") or []
    results = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        idx = int(str(entry.get("index", -1)))
        results[idx] = entry.get("result") or {}
    OUT["data"]["frame"] = {
        "requested": [o["tool"] for o in ops],
        "returned": len(entries),
        "ok": frame.ok,
        "error": str(frame.error)[:200],
    }
    say(f"frame: ok={frame.ok} ops={len(ops)} returned={len(entries)}")

    chk(
        "the_BRIDGE_accepts_a_frame_carrying_list_atoms_AND_describe_atom",
        frame.ok and len(entries) == len(ops),
        OUT["data"]["frame"],
    )

    for idx, tool in enumerate(o["tool"] for o in ops):
        result = results.get(idx) or {}
        ok = _is_true(result.get("ok"))
        content = result.get("content") if isinstance(result.get("content"), dict) else {}
        count = len(content.get("items") or content.get("parts") or [])
        OUT["data"][f"member_{idx}_{tool}"] = {
            "ok": ok,
            "count": count,
            "error": str(result.get("error") or "")[:200],
        }
        chk(
            f"the_batched_{tool}_RETURNED_DATA_not_a_not_batchable_refusal",
            ok and count > 0,
            OUT["data"][f"member_{idx}_{tool}"],
        )

    # The batched list_atoms must agree with the single call taken moments earlier -- same scene,
    # same answer. A frame that returns a DIFFERENT set is not reading what the caller asked for.
    batched_ids = [
        str(i.get("id"))
        for i in ((results.get(0) or {}).get("content") or {}).get("items") or []
        if isinstance(i, dict)
    ]
    OUT["data"]["idsMatch"] = {"single": atom_ids, "batched": batched_ids}
    chk(
        "the_batched_list_atoms_agrees_with_the_single_call",
        batched_ids == atom_ids,
        OUT["data"]["idsMatch"],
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
    out_path = EVIDENCE / "batch-paged-reads.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
