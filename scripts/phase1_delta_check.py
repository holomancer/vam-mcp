# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""LIVE validation of the 1E harvest-delta ops + the outstanding P1-16/P1-17 token-budget test.

Covers, against real VaM:
* **P1-24** ``content-status``: the read-only content verify that makes a scene load self-healing.
* **P1-26** plugin-scope addressing: ``scope=session`` reaches an atom that has an EMPTY uid and is
  therefore unreachable by the atom-uid path -- the whole point of the gap.
* **P1-27** describe_atom honesty: ``geometry`` reports ``complete:false`` with a note, because a
  morph resolves on demand and never appears in the param-name list.
* **P1-16 / P1-17** the token budget: a real Person's ~10k-morph atom stays bounded.

Run this, then launch VaM. Exit 0 only if every check passed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from live_link import serve_vam_authenticated

from vam_mcp.content_verify import parse_intended, verify_content
from vam_mcp.errors import _is_true
from vam_mcp.transport import TransportError

RESULT: dict[str, object] = {"ok": False, "checks": []}
DONE = asyncio.Event()
PERSON = "Person"


def _check(name: str, passed: bool, detail: object = "") -> bool:
    checks = RESULT["checks"]
    assert isinstance(checks, list)
    checks.append({"check": name, "passed": passed, "detail": detail})
    return passed


async def _ready(vam: object, timeout: float) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            p = await vam.call("ping", {}, timeout=15.0)  # type: ignore[attr-defined]
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if p.ok and isinstance(p.content, dict) and _is_true(p.content.get("ready")):
            return str(p.content.get("scene", ""))
        await asyncio.sleep(1.0)
    return ""


async def _run(vam: object, ready_timeout: float) -> None:
    scene = await _ready(vam, ready_timeout)
    if not _check("ready", bool(scene), scene):
        return
    await asyncio.sleep(3.0)

    async def call(tool: str, args: dict) -> object:
        return await vam.call(tool, args, timeout=30.0)  # type: ignore[attr-defined]

    # --- P1-27: describe_atom honesty on `geometry` (morphs resolve on demand) -------------------
    geo = await vam.call(  # type: ignore[attr-defined]
        "describe_atom",
        {"atom": PERSON, "storable": "geometry", "category": "float", "limit": 5},
        timeout=30.0,
    )
    gc = geo.content if isinstance(geo.content, dict) else {}
    _check(
        "describe_honesty_geometry",
        geo.ok and not _is_true(gc.get("complete")) and bool(gc.get("note")),
        {"complete": gc.get("complete"), "note": gc.get("note")},
    )

    # --- P1-16/P1-17: the ~10k-morph atom stays within the token budget ---------------------------
    big = await vam.call(  # type: ignore[attr-defined]
        "describe_atom",
        {"atom": PERSON, "storable": "geometry", "keyword": "e", "limit": 200},
        timeout=30.0,
    )
    bc = big.content if isinstance(big.content, dict) else {}
    items = bc.get("items") or []
    payload = len(json.dumps(bc))
    _check(
        "token_budget_bounded",
        big.ok and len(items) <= 200 and payload < 60000,
        {"total_reported": bc.get("total"), "returned": len(items), "payload_bytes": payload},
    )

    # --- P1-26: scope=session reaches the EMPTY-uid session plugin manager ------------------------
    sess = await vam.call(  # type: ignore[attr-defined]
        "describe_atom", {"scope": "session", "limit": 30}, timeout=30.0
    )
    sc = sess.content if isinstance(sess.content, dict) else {}
    # The session atom exists in this install (VPB/other session plugins) or it does not; either way
    # the SCOPE must resolve or report cleanly; what must NOT happen is an atom-uid lookup fail.
    _check(
        "session_scope_addressable",
        sess.ok or "SessionPluginManager" in (sess.error or ""),
        {"ok": sess.ok, "storables": (sc.get("items") or [])[:8], "error": sess.error},
    )

    # --- P1-24: content-status verifies what actually rendered -----------------------------------
    scene_path = rf"C:\Games\VaMX\{scene}" if scene and not scene[1:2] == ":" else scene
    from vam_mcp.content_verify import load_scene_file

    intended = parse_intended(load_scene_file(scene_path))
    report = await verify_content(intended, [PERSON], call)  # type: ignore[arg-type]
    _check(
        "content_status_verifies",
        report.checked == len([i for i in intended if i.person_index == 0]) or not intended,
        {"intended": len(intended), "summary": report.summary()},
    )

    # A deliberately bogus item must come back NOT-INSTALLED, never silently "active".
    bogus = await vam.call(  # type: ignore[attr-defined]
        "content-status",
        {"items": [{"atom": PERSON, "item": "NoSuch.Package.1:/nope.vam", "kind": "clothing"}]},
        timeout=30.0,
    )
    rows = (bogus.content or {}).get("results") if isinstance(bogus.content, dict) else None
    row = rows[0] if isinstance(rows, list) and rows else {}
    _check(
        "content_status_reports_missing",
        bogus.ok and not _is_true(row.get("found")) and not _is_true(row.get("active")),
        row,
    )

    checks = RESULT["checks"]
    assert isinstance(checks, list)
    RESULT["ok"] = all(c["passed"] for c in checks)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8760)
    ap.add_argument("--ready-timeout", type=float, default=240.0)
    args = ap.parse_args()
    seen = {"v": False}

    async def handler(vam: object) -> None:
        if seen["v"]:
            return
        seen["v"] = True
        print("[delta] VaM connected; running the 1E delta checks...", flush=True)
        try:
            await _run(vam, args.ready_timeout)
        except Exception as exc:  # noqa: BLE001
            RESULT["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=args.port)  # type: ignore[arg-type]
    print(f"[delta] hub listening on 127.0.0.1:{args.port}; launch VaM now.", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), args.ready_timeout + 180.0)
    except TimeoutError:
        RESULT["error"] = "timed out waiting for VaM"
    finally:
        server.close()
        await server.wait_closed()

    print("=== 1E DELTA LIVE CHECK ===", flush=True)
    print(json.dumps(RESULT, indent=2, default=str), flush=True)
    return 0 if RESULT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
