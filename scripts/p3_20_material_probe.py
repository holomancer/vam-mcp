# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-20, second half: is material control RICHER THAN 'Diffuse Color' actually reachable?

The clause is explicit that diffuse alone is not enough -- "a recolour that touches only diffuse
reads flat next to the original, which also wants Specular/Subsurface and the gloss/alpha floats,
and texture swap via JSONStorableUrl". The main driver proves a diffuse recolour lands. This proves
the REST of that surface is reachable, and reachable BY COMPOSITION rather than by a new tool:

    worn_items -> materialStorables -> describe_atom(storable, category=color|float|url)
                                    -> set_param

No new plumbing is claimed. `set_param` was already proven live against JSONStorableColor and
JSONStorableUrl; what P3-20 adds is that an agent can FIND the storable and its params at all,
which it could not before -- describe_atom needs a storable id, and nothing told it which one.

PREDICTIONS, fixed before the run:
  1. A material storable that `worn_items` reported carries MORE than one colour param -- at
     minimum Specular alongside Diffuse. If only Diffuse exists, the clause's premise is wrong and
     the finding should say so rather than be quietly dropped.
  2. It carries float knobs of the gloss/alpha family.
  3. It carries URL params -- the texture-swap surface.
  4. Setting a NON-DIFFUSE colour param is accepted and reads back changed. This is the check that
     makes the claim "richer control works" rather than "richer control is listed".
  REFUTING: if describe_atom lists the params but a non-diffuse set is rejected or does not read
  back, then the discoverability is a signpost to a dead end, which is worse than no signpost.

RUNS AGAINST A WARM INSTANCE, deliberately: it is python-only, needs no VaM restart, and reuses the
scene the main driver left. It asserts nothing about the scene's own state beyond finding a Person
with something on.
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

#: Substrings identifying the families the clause names. Matched case-insensitively against param
#: names, because creators are not consistent about capitalisation.
GLOSS_ALPHA = ("gloss", "alpha", "specular", "shininess", "smooth")

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-20-mat] " + msg, flush=True)


def colour_of(body: Any) -> str:
    """The readable colour out of a get_param reply.

    A COLOUR param does not answer with `value`: probed live, `get_param` on 'Diffuse Color'
    returns {h, s, v, rgb}. Reading `value` yields None on both sides of a write and makes a
    working recolour look like a no-op.
    """
    if not isinstance(body, dict):
        return ""
    return str(body.get("rgb") or body.get("value") or "")


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


async def params(vam: Any, atom: str, storable: str, category: str) -> list[str]:
    """Every param name in one category on one storable, following pagination."""
    names: list[str] = []
    offset = 0
    for _ in range(20):
        resp = await vam.call(
            "describe_atom",
            {
                "atom": atom,
                "storable": storable,
                "category": category,
                "limit": 200,
                "offset": offset,
            },
            timeout=90.0,
        )
        body = resp.content if isinstance(resp.content, dict) else {}
        rows = list(body.get("items") or [])
        for row in rows:
            if isinstance(row, dict):
                names.append(str(row.get("name") or row.get("param") or row))
            else:
                names.append(str(row))
        if len(rows) < 200 or _is_true(body.get("complete")):
            break
        offset += len(rows)
    return names


async def run(vam: Any) -> None:
    for _ in range(120):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            break
        await asyncio.sleep(1.0)

    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    person = next((a for a in (content.get("items") or []) if str(a.get("type")) == "Person"), None)
    if person is None:
        chk("CANNOT_GRADE_no_Person_in_the_scene", False, {})
        return
    pid = str(person.get("id"))
    OUT["data"]["person"] = pid

    worn = await vam.call("worn_items", {"atom": pid, "kind": "clothing"}, timeout=120.0)
    body = worn.content if isinstance(worn.content, dict) else {}
    rows = [r for r in (body.get("items") or []) if r.get("materialStorables")]
    if not rows:
        chk(
            "CANNOT_GRADE_nothing_worn_carries_a_material_storable_to_probe",
            False,
            {"worn": body.get("count"), "note": "the scene must have a dressed Person"},
        )
        return
    row = rows[0]
    storable = str(row["materialStorables"][0])
    OUT["data"]["item"] = {"uid": row.get("uid"), "storable": storable}
    say(f"probing {storable} (from {row.get('displayName')})")

    colours = await params(vam, pid, storable, "color")
    floats = await params(vam, pid, storable, "float")
    urls = await params(vam, pid, storable, "url")
    OUT["data"]["params"] = {"color": colours, "float": floats, "url": urls}
    say(f"  colour params: {colours}")
    say(f"  float params ({len(floats)}): {floats[:12]}")
    say(f"  url params ({len(urls)}): {urls[:8]}")

    non_diffuse = [c for c in colours if "diffuse" not in c.lower()]
    chk(
        "the_material_storable_carries_MORE_colour_params_than_just_Diffuse",
        len(non_diffuse) >= 1,
        {"all": colours, "nonDiffuse": non_diffuse},
    )
    knobs = [f for f in floats if any(k in f.lower() for k in GLOSS_ALPHA)]
    chk(
        "it_carries_the_GLOSS_ALPHA_float_knobs_the_clause_names",
        len(knobs) >= 1,
        {"matched": knobs, "totalFloats": len(floats)},
    )
    chk(
        "it_carries_URL_params_so_TEXTURE_SWAP_is_reachable",
        len(urls) >= 1,
        {"urls": urls[:10], "count": len(urls)},
    )

    # --- the one that makes it a capability rather than a listing ------------------------------
    if not non_diffuse:
        return
    target = non_diffuse[0]
    before = await vam.call(
        "get_param", {"atom": pid, "storable": storable, "param": target}, timeout=60.0
    )
    before_body = before.content if isinstance(before.content, dict) else {}
    setr = await vam.call(
        "set_param",
        {"atom": pid, "storable": storable, "param": target, "value": "#ff00ff"},
        timeout=60.0,
    )
    after = await vam.call(
        "get_param", {"atom": pid, "storable": storable, "param": target}, timeout=60.0
    )
    after_body = after.content if isinstance(after.content, dict) else {}
    OUT["data"]["nonDiffuseWrite"] = {
        "param": target,
        "before": colour_of(before_body),
        "after": colour_of(after_body),
        "ok": setr.ok,
        "error": str(setr.error)[:200],
    }
    say(f"  {target}: {colour_of(before_body)} -> {colour_of(after_body)}")
    chk(
        "a_NON_DIFFUSE_colour_param_is_SETTABLE_and_reads_back_changed",
        setr.ok and colour_of(after_body) != colour_of(before_body),
        OUT["data"]["nonDiffuseWrite"],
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
            OUT["traceback"] = traceback.format_exc()[-1200:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 900.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-20-material-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
