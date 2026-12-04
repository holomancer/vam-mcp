# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-42 root-cause probe: WHERE does a preset storable actually say its store folder is?

The live run refused with "storable 'AppearancePresets' does not expose VaM's
'loadPresetWithPathUrl' folder". The IL says PresetManagerControl.Init CONSTRUCTS a JSONStorableUrl
named loadPresetWithPathUrl with `pm.GetStoreFolderPath(true)` as its suggestedPath -- but
constructing is not registering, and `GetUrlJSONParam` only sees REGISTERED params. So the reading
was right about the value and wrong about the reachability.

This asks the running game rather than the assembly: what url / string params does a real
AppearancePresets storable expose, and what are their values? MEASURE, do not defend the guess.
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
OUT: dict[str, Any] = {"data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-42-probe] " + msg, flush=True)


def body_of(resp: Any) -> dict[str, Any]:
    return resp.content if isinstance(resp.content, dict) else {}


async def run(vam: Any) -> None:
    for _ in range(200):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            break
        await asyncio.sleep(1.0)
    say("ready")

    atoms = body_of(await vam.call("list_atoms", {}, timeout=60.0))
    person = next(
        (str(a.get("id")) for a in (atoms.get("items") or []) if str(a.get("type")) == "Person"), ""
    )
    OUT["data"]["person"] = person
    say("person = " + person)

    for category in ("url", "string", "chooser", "action"):
        resp = await vam.call(
            "describe_atom",
            {
                "atom": person,
                "storable": "AppearancePresets",
                "category": category,
                "limit": 200,
            },
            timeout=60.0,
        )
        OUT["data"]["describe_" + category] = body_of(resp) if resp.ok else str(resp.error)[:400]
        say(f"--- {category} ---")
        say(json.dumps(OUT["data"]["describe_" + category], default=str)[:2500])

    DONE.set()


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        if started["once"]:
            return
        started["once"] = True
        try:
            await run(vam)
        except BaseException as exc:  # noqa: BLE001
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
    out_path = EVIDENCE / "p3-42-url-probe-2026-07-31.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    say("evidence -> " + str(out_path))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
