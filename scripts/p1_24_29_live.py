# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-24 + P1-29 LIVE: four bridge features that have only ever run headless.

`load_scene` now waits for the scene to commit, verifies the content against what the scene file
intended, recovers the gaps, and pre-flights CUA packages. Every bit of that is proven against a
STUB. A stub is fiction wherever the unit tier wrote it, and the riskiest fiction here is the scene
JSON shape: the parser was written from an assumed shape, so it could be confidently wrong.

WHAT WAS CHECKED OFFLINE FIRST, against 65 real scenes on this machine -- the shape is confirmed
(`atoms[].storables[] id=="geometry"` with `clothing[]`/`hair[]`, `enabled` as the STRING "false"),
and it turned up something the unit tests never covered: item ids come in TWO forms. 257 are
package-addressed (`Creator.Pack.1:/Custom/...`), 37 are BARE built-in names ("Tank Top", "Shorts",
"SimV2 Hair"). Every unit test used the addressed form only.

THE KNOWN ANSWER comes from an INDEPENDENT source: `MeshedVR/default.json` was parsed by a separate
python reader, not by the code under test. It declares 1 Person and 5 ENABLED items -- 3 bare and 2
addressed.

PREDICTIONS, fixed before the run:
  1. load_scene reports ready=true with waitedSec > 0.
     REFUTING: ready=false -- the settle gate never passes live and the whole clause-1 fix is wrong.
  2. contentCheck.checked=true and intended == 5.
     REFUTING: checked=false means the bridge cannot read the path the hub passes (live path
     resolution differs from the stub); intended != 5 means the parser disagrees with real scenes.
  3. present == 5, i.e. BOTH id forms resolve.
     REFUTING, and this is the one I expect might fail: if the bare built-in names do NOT resolve,
     `missing` will list them and the verification produces FALSE ALARMS on the most ordinary
     scenes -- which is exactly the failure mode I said destroys a signal. Graded as a REAL DEFECT,
     not a test artefact.
  4. The CUA pre-flight fires on a scene referencing a non-enabled package, and `strict:true`
     REFUSES without loading.
     REFUTING: no cuaRisk, or the scene loads anyway.

DELIBERATELY NOT DONE: loading the CUA scene for real. The failure it guards is a NATIVE crash, and
`strict:true` proves the guard without gambling a session on re-observing a crash the sibling has
already documented.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.errors import _is_true
from vam_mcp.transport import TransportError

EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")

DEFAULT_SCENE = "Saves/scene/MeshedVR/default.json"
CUA_SCENE = "Saves/scene/vammcp_cua_probe.json"
#: In AllPackages (VPB's on-demand store), so it is NOT an enabled package -- whichever state the
#: guard reports, it must consider it risky.
DISABLED_PKG = "BlenderB_Rodriguez.Cortana_-_Halo4.3"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p1-24/29] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


def expected_from_file() -> dict[str, Any]:
    """Parse the scene with an INDEPENDENT reader -- never the code under test."""
    raw = json.loads((VAM_ROOT / DEFAULT_SCENE).read_text(encoding="utf-8"))
    bare: list[str] = []
    addressed: list[str] = []
    persons = 0
    for atom in raw.get("atoms", []):
        if atom.get("type") == "Person":
            persons += 1
        for st in atom.get("storables", []):
            if st.get("id") != "geometry":
                continue
            for item in (st.get("clothing") or []) + (st.get("hair") or []):
                if str(item.get("enabled", "true")) == "false":
                    continue
                (addressed if ":/" in str(item.get("id", "")) else bare).append(item.get("id"))
    return {
        "persons": persons,
        "bare": bare,
        "addressed": addressed,
        "intended": len(bare) + len(addressed),
    }


def write_cua_scene() -> None:
    """A minimal scene whose only atom is a CUA from a non-enabled package."""
    scene = {
        "atoms": [
            {
                "id": "ProbeBed",
                "type": "CustomUnityAsset",
                "storables": [
                    {
                        "id": "asset",
                        "assetUrl": DISABLED_PKG + ":/Custom/Assets/probe/bed.assetbundle",
                    }
                ],
            }
        ]
    }
    target = VAM_ROOT / CUA_SCENE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(scene, indent=1), encoding="utf-8")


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
    say("VaM ready")

    expected = expected_from_file()
    OUT["data"]["expectedFromFile"] = expected
    say(
        f"known answer from the file: intended={expected['intended']} "
        f"(bare={len(expected['bare'])}, addressed={len(expected['addressed'])})"
    )

    # --- 1..3: the real default scene ---------------------------------------------------
    say("load_scene " + DEFAULT_SCENE)
    resp = await vam.call("load_scene", {"path": DEFAULT_SCENE, "timeout": 240.0}, timeout=300.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    OUT["data"]["defaultScene"] = content
    say(f"ready={content.get('ready')} waited={content.get('waitedSec')}")

    chk(
        "the_load_WAITED_and_reported_ready",
        _is_true(content.get("ready")) and float(content.get("waitedSec") or 0) > 0,
        {
            "ready": content.get("ready"),
            "waitedSec": content.get("waitedSec"),
            "sceneName": content.get("sceneName"),
        },
    )

    check = content.get("contentCheck") or {}
    chk(
        "the_content_check_RAN",
        _is_true(check.get("checked")),
        {
            "checked": check.get("checked"),
            "note": check.get("note"),
            "meaning": "false means the bridge could not read the path the hub passed",
        },
    )

    chk(
        "intended_matches_the_INDEPENDENTLY_parsed_file",
        int(check.get("intended") or -1) == expected["intended"],
        {"reported": check.get("intended"), "expected": expected["intended"]},
    )

    missing = check.get("missing") or []
    missing_bare = [m for m in missing if ":/" not in str(m.get("item", ""))]
    OUT["data"]["missingBreakdown"] = {
        "total": len(missing),
        "bare": [m.get("item") for m in missing_bare],
        "addressed": [m.get("item") for m in missing if ":/" in str(m.get("item", ""))],
    }
    chk(
        "BOTH_id_forms_resolve_no_false_alarms",
        int(check.get("present") or -1) == expected["intended"],
        {
            "present": check.get("present"),
            "expected": expected["intended"],
            "missingBare": OUT["data"]["missingBreakdown"]["bare"],
            "meaning": "bare built-in names failing to resolve is a REAL DEFECT (false alarms on "
            "ordinary scenes), not a test artefact",
        },
    )

    # --- 4: the CUA guard, proven WITHOUT risking a crash --------------------------------
    say("load_scene " + CUA_SCENE + " with strict:true (must REFUSE)")
    before = await vam.call("ping", {}, timeout=15.0)
    scene_before = (before.content or {}).get("sceneName") if before.ok else None

    resp = await vam.call(
        "load_scene", {"path": CUA_SCENE, "strict": "true", "timeout": 30.0}, timeout=90.0
    )
    cua = resp.content if isinstance(resp.content, dict) else {}
    OUT["data"]["cuaScene"] = {"ok": resp.ok, "error": str(resp.error)[:200], "content": cua}
    risk = cua.get("cuaRisk") or {}
    say(f"refused={not resp.ok} risk_packages={len(risk.get('packages') or [])}")

    chk(
        "the_CUA_guard_FIRED_on_a_non_enabled_package",
        bool(risk.get("packages")),
        {"packages": risk.get("packages"), "summary": risk.get("summary")},
    )

    after = await vam.call("ping", {}, timeout=15.0)
    scene_after = (after.content or {}).get("sceneName") if after.ok else None
    chk(
        "strict_REFUSED_and_the_scene_did_NOT_load",
        (not resp.ok) and scene_before == scene_after,
        {
            "ok": resp.ok,
            "category": cua.get("category"),
            "sceneBefore": scene_before,
            "sceneAfter": scene_after,
            "meaning": "an unchanged loaded-scene name is the observable that no load happened",
        },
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
        finally:
            DONE.set()

    write_cua_scene()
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
    out_path = EVIDENCE / "p1-24-29-live-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
