# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-01 spike B, the EYE TEST: does a capture look like what the user is seeing?

WHAT THIS IS NOT. The pixel question is already settled: with a real post-fx stack active, toggling
it moves ~2.8% of pixels against a ~0.6% frame-to-frame noise floor, so post-processing is
unambiguously inside the capture path. What a pixel count CANNOT answer is whether the frame looks
RIGHT -- colour, tone, exposure, depth-of-field falloff. That is an eye judgement and it belongs to
the user, so this driver's whole job is to put a good capture in front of them while VaM is showing
the same scene on their second monitor.

THE SCENE IS THE USER'S PICK: RizkyBizz "The Restroom (Remaster)" -- LUT, Bloom, DepthOfField,
Vignette, ChromaticAberration. DOF is the discriminator: it is a SCREEN-SPACE effect, so if the
capture path were reading the wrong surface, depth-of-field is where it breaks first and most
visibly.

CAPTURED AT FULL RESOLUTION AND HIGH QUALITY on purpose. The default capture is a 0.5x, q55 preview
tuned for cheap automated checks; judging colour and grain through a downscaled lossy preview would
be judging the preview. `includeUi=false` so VaM's own HUD does not sit on top of the frame.

VaM IS LEFT RUNNING. Every other driver in this repo closes it, but a side-by-side comparison needs
the game on screen -- that is the point of the test, not an oversight.

PRE-REGISTERED: this run produces EVIDENCE, not a verdict. There is no pass/fail here to compute;
the grade is the user's answer, and recording a green check for "the file was written" would be a
pass that could not have failed.
"""

from __future__ import annotations

import asyncio
import json
import os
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

PACKAGE = "RizkyBizz.the_restroom_(Remaster).1"
SCENE = PACKAGE + ":/Saves/scene/the restroom (Revamp).json"

#: Written under Saves/ because that is the write scope VaM and the bridge agree on.
SHOT_REL = "Saves/screenshots/spikeb_restroom.jpg"

OUT: dict[str, Any] = {"ok": False, "steps": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[spikeB] " + msg, flush=True)


def step(name: str, detail: Any = "") -> None:
    OUT["steps"].append({"step": name, "detail": detail})
    say(name)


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

    # SKIP when the scene is already up. Needed because `load_scene` does not return on this scene:
    # VPB logged SCENE_LOAD_TOTAL 51.5s and the game is rendering it, while the op sits in
    # RecoverMissingContent -- the per-item timeout multiplication recorded under P3-08, hit here a
    # second time in an unrelated scene. Capturing does not depend on that op finishing.
    if os.environ.get("SPIKEB_SKIP_LOAD") == "1":
        say("skipping mount+load -- the scene is already rendering")
        await capture(vam)
        return

    # The package lives in VPB's on-demand store, so mount it before asking VaM to load from it.
    mount = await vam.call("mount_package", {"package": PACKAGE}, timeout=120.0)
    mb = mount.content if isinstance(mount.content, dict) else {}
    OUT["data"]["mount"] = {"ok": mount.ok, "entryCount": mb.get("entryCount")}
    step("mounted the package", OUT["data"]["mount"])

    say(f"loading {SCENE}")
    load = await vam.call("load_scene", {"path": SCENE, "timeout": 120.0}, timeout=400.0)
    lb = load.content if isinstance(load.content, dict) else {}
    OUT["data"]["load"] = {
        "ok": load.ok,
        "ready": lb.get("ready"),
        "contentComplete": (lb.get("contentCheck") or {}).get("complete"),
        "missing": len((lb.get("contentCheck") or {}).get("missing") or []),
    }
    step("loaded the scene", OUT["data"]["load"])

    await capture(vam)
    DONE.set()


async def capture(vam: Any) -> None:
    # Let cloth, hair and post-fx settle before judging how it LOOKS. A frame grabbed mid-settle
    # would put the driver's impatience on trial rather than the capture path.
    await asyncio.sleep(8.0)

    shot = await vam.call(
        "screenshot",
        {"path": SHOT_REL, "includeUi": "false", "scale": "1.0", "quality": "95", "settle": "3"},
        timeout=180.0,
    )
    sb = shot.content if isinstance(shot.content, dict) else {}
    OUT["data"]["shot"] = {"ok": shot.ok, "content": sb}
    step("captured", OUT["data"]["shot"])

    full = VAM_ROOT / SHOT_REL
    OUT["data"]["shotPath"] = str(full)
    OUT["data"]["shotExists"] = full.exists()
    OUT["data"]["shotBytes"] = full.stat().st_size if full.exists() else 0
    say(f"shot: {full} exists={full.exists()} bytes={OUT['data']['shotBytes']}")

    # The frozen state matters for the comparison: a moving scene is harder to compare by eye, and
    # the user needs to know whether what they see is animating.
    OUT["ok"] = bool(shot.ok) and full.exists()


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
    out_path = EVIDENCE / "p3-01-spike-b-eyetest-2026-07-31.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
