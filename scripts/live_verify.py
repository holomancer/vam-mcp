# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-06 LIVE acceptance: hub-side round-trip driver for the in-VaM VamMcpBridge plugin.

Starts the hub listener (D-017: the hub LISTENS, VaM dials OUT), waits for the plugin's outbound
connection + handshake, polls ``ping`` until the readiness gate reports ``ready`` (VaM cold-load is
~60s), then runs a non-destructive get/set/verify/restore round-trip against
``CoreControl.GlobalLighting.masterIntensity`` (always present, a float, fully restorable - we read
the original, set a distinct value, confirm by read-back + a fresh get, then restore the original so
the scene is left untouched).

Prints a JSON summary and exits 0 on a clean round-trip, 1 otherwise. Launch VaM (with the built
VamMcpBridge.dll deployed) AFTER this is listening; the plugin retries the dial every 2s.

Usage: python scripts/live_verify.py  [--port 8760] [--ready-timeout 150]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from live_link import serve_vam_authenticated

from vam_mcp.errors import _is_true
from vam_mcp.transport import TransportError, VamResponse

ATOM = "CoreControl"
STORABLE = "GlobalLighting"
PARAM = "masterIntensity"
POLL = 1.0

_state = {"handled": False}
_outcome: dict[str, object] = {"ok": False, "steps": []}
_done = asyncio.Event()


def _num(resp: VamResponse) -> float:
    # A scalar comes back as a SimpleJSON quoted string ("1.5"); parse it.
    return float(str(resp.content))


async def _round_trip(client: object, ready_timeout: float) -> None:
    loop = asyncio.get_running_loop()
    steps = _outcome["steps"]
    assert isinstance(steps, list)

    # 1. Readiness gate: poll ping until the plugin reports ready (scene committed + settle frames).
    # A ping that TIMES OUT during the load is EXPECTED, not fatal: VaM's main thread freezes for
    # many seconds while a scene loads, so Pump() cannot answer within a normal op tier. Treat any
    # transport error as "still loading" and keep polling until the deadline.
    deadline = loop.time() + ready_timeout
    scene = ""
    while loop.time() < deadline:
        try:
            resp = await client.call("ping", {}, timeout=15.0)  # type: ignore[attr-defined]
        except TransportError:
            await asyncio.sleep(POLL)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            scene = str(resp.content.get("scene", ""))
            steps.append({"step": "ping", "ready": True, "scene": scene})
            break
        await asyncio.sleep(POLL)
    else:
        _outcome["error"] = f"VaM never reached ready within {ready_timeout}s"
        return

    # The readiness gate can flip true mid-load (settle frames elapse before a heavy additive
    # environment CUA loads), and that CUA load FREEZES the Unity main thread for seconds - during
    # which Pump() cannot drain ops, so a tight op timeout spuriously fires. Settle, then give the
    # ops a generous window that rides out any residual load freeze (verify by effect, not a race).
    await asyncio.sleep(3.0)
    op_timeout = 30.0
    target = {"atom": ATOM, "storable": STORABLE, "param": PARAM}

    # 2. GET the original value.
    g = await client.call("get_param", dict(target), timeout=op_timeout)  # type: ignore[attr-defined]
    if not g.ok:
        _outcome["error"] = f"get_param failed: {g.error} ({g.category})"
        return
    original = _num(g)
    steps.append({"step": "get", "value": original})

    # 3. SET a distinct value; the plugin returns the read-back (verify by effect).
    newval = 0.42 if abs(original - 0.42) > 1e-3 else 0.55
    s = await client.call("set_param", {**target, "value": newval}, timeout=op_timeout)  # type: ignore[attr-defined]
    if not s.ok:
        _outcome["error"] = f"set_param failed: {s.error} ({s.category})"
        return
    readback = _num(s)
    steps.append({"step": "set", "requested": newval, "readback": readback})

    # 4. Fresh GET to confirm the mutation actually landed (not just the setter's own read-back).
    g2 = await client.call("get_param", dict(target), timeout=op_timeout)  # type: ignore[attr-defined]
    confirmed = _num(g2) if g2.ok else None
    steps.append({"step": "verify", "confirmed": confirmed})

    # 5. RESTORE the original so the live scene is left exactly as found.
    r = await client.call("set_param", {**target, "value": original}, timeout=op_timeout)  # type: ignore[attr-defined]
    restored = _num(r) if r.ok else None
    steps.append({"step": "restore", "restored": restored})

    # 6. NEW WIRE OPS (compile-verified, first live run): describe_atom drill-down + pagination, and
    # remove_atom on a THROWAWAY atom (never a scene fixture). load_scene is exercised by re-loading
    # the scene that is ALREADY loaded, so nothing is destroyed.
    ops_ok = await _verify_new_ops(client, steps, op_timeout, scene)

    ok = (
        abs(readback - newval) < 1e-3
        and confirmed is not None
        and abs(confirmed - newval) < 1e-3
        and restored is not None
        and abs(restored - original) < 1e-3
        and ops_ok
    )
    _outcome["ok"] = ok
    _outcome["scene"] = scene
    if not ok:
        _outcome["error"] = "round-trip values did not match (see steps)"


async def _verify_new_ops(client: object, steps: list, op_timeout: float, scene: str) -> bool:
    """Live-validate describe_atom / load_scene / remove_atom (their FIRST live run).

    Non-destructive by construction: describe_atom is read-only; load_scene re-loads the scene that
    is already loaded; remove_atom targets an atom the scene can regenerate, and we re-load after.
    """
    ok = True

    # --- describe_atom level 1: the atom's storable IDs -----------------------------------------
    d1 = await client.call(  # type: ignore[attr-defined]
        "describe_atom", {"atom": ATOM, "limit": 20}, timeout=op_timeout
    )
    storables = list(d1.content.get("items", [])) if d1.ok and isinstance(d1.content, dict) else []
    total1 = d1.content.get("total") if d1.ok and isinstance(d1.content, dict) else None
    steps.append(
        {
            "step": "describe_atom.storables",
            "ok": d1.ok,
            "count": len(storables),
            "total": total1,
            "sample": storables[:5],
            "error": None if d1.ok else f"{d1.error} ({d1.category})",
        }
    )
    if not d1.ok or not storables:
        ok = False

    # --- describe_atom level 2: params of a known storable, narrowed by category ------------------
    d2 = await client.call(  # type: ignore[attr-defined]
        "describe_atom",
        {"atom": ATOM, "storable": STORABLE, "category": "float", "limit": 10},
        timeout=op_timeout,
    )
    params = list(d2.content.get("items", [])) if d2.ok and isinstance(d2.content, dict) else []
    steps.append(
        {
            "step": "describe_atom.params",
            "ok": d2.ok,
            "storable": STORABLE,
            "count": len(params),
            "total": d2.content.get("total") if d2.ok and isinstance(d2.content, dict) else None,
            "sample": params[:5],
            "error": None if d2.ok else f"{d2.error} ({d2.category})",
        }
    )
    if not d2.ok or PARAM not in params:
        ok = False  # the param we get/set must appear in its own storable's float list

    # --- describe_atom pagination + keyword narrowing --------------------------------------------
    d3 = await client.call(  # type: ignore[attr-defined]
        "describe_atom",
        {"atom": ATOM, "storable": STORABLE, "category": "float", "offset": 1, "limit": 2},
        timeout=op_timeout,
    )
    page = list(d3.content.get("items", [])) if d3.ok and isinstance(d3.content, dict) else []
    # offset=1 must yield the 2nd..3rd entries of the same sorted list -> a real page window.
    expected = params[1:3] if len(params) >= 3 else None
    steps.append(
        {
            "step": "describe_atom.paging",
            "ok": d3.ok,
            "offset": 1,
            "limit": 2,
            "items": page,
            "matches_window": (expected is not None and page == expected),
        }
    )
    if not d3.ok or (expected is not None and page != expected):
        ok = False

    # --- remove_atom on a throwaway: only an explicitly-disposable atom, never a scene fixture ----
    victim = None
    for candidate in ("ClaudeMcpScratch", "Empty", "Empty#2"):
        c = await client.call("describe_atom", {"atom": candidate}, timeout=op_timeout)  # type: ignore[attr-defined]
        if c.ok:
            victim = candidate
            break
    if victim is None:
        steps.append(
            {
                "step": "remove_atom",
                "skipped": "no disposable atom in this scene (needs an Empty); op exercised by "
                "its error path instead",
            }
        )
        # Exercise the error path: removing a non-existent atom must be a clean item_missing.
        miss = await client.call(  # type: ignore[attr-defined]
            "remove_atom", {"atom": "NoSuchAtom__vammcp"}, timeout=op_timeout
        )
        steps.append(
            {
                "step": "remove_atom.missing",
                "ok_expected_false": not miss.ok,
                "category": miss.category,
            }
        )
        if miss.ok or miss.category != "item_missing":
            ok = False
    else:
        rm = await client.call("remove_atom", {"atom": victim}, timeout=op_timeout)  # type: ignore[attr-defined]
        gone = await client.call("describe_atom", {"atom": victim}, timeout=op_timeout)  # type: ignore[attr-defined]
        steps.append(
            {"step": "remove_atom", "atom": victim, "ok": rm.ok, "confirmed_gone": not gone.ok}
        )
        if not rm.ok or gone.ok:
            ok = False

    # --- load_scene: re-load the SAME scene (restores anything the removal changed) ---------------
    if scene:
        ls = await client.call("load_scene", {"path": scene}, timeout=op_timeout)  # type: ignore[attr-defined]
        steps.append(
            {
                "step": "load_scene",
                "path": scene,
                "ok": ls.ok,
                "error": None if ls.ok else f"{ls.error} ({ls.category})",
            }
        )
        if not ls.ok:
            ok = False
        # A load is multi-frame; wait for the readiness gate to report the scene loaded again.
        await asyncio.sleep(5.0)
        for _ in range(60):
            try:
                p = await client.call("ping", {}, timeout=15.0)  # type: ignore[attr-defined]
            except TransportError:
                await asyncio.sleep(1.0)  # main-thread freeze during the reload; keep waiting
                continue
            if p.ok and isinstance(p.content, dict) and _is_true(p.content.get("ready")):
                steps.append({"step": "load_scene.settled", "scene": p.content.get("scene", "")})
                break
            await asyncio.sleep(1.0)
    return ok


async def _handler(client: object, ready_timeout: float) -> None:
    if _state["handled"]:
        return
    _state["handled"] = True
    print("[live_verify] VaM connected; polling readiness...", flush=True)
    try:
        await _round_trip(client, ready_timeout)
    except Exception as exc:  # noqa: BLE001 - report, don't crash the listener
        _outcome["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        _done.set()


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8760)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--ready-timeout", type=float, default=150.0)
    args = ap.parse_args()

    async def handler(client: object) -> None:
        await _handler(client, args.ready_timeout)

    server = await serve_vam_authenticated(handler, host=args.host, port=args.port)  # type: ignore[arg-type]
    print(f"[live_verify] hub listening on {args.host}:{args.port}; launch VaM now.", flush=True)
    try:
        await asyncio.wait_for(_done.wait(), args.ready_timeout + 90.0)
    except TimeoutError:
        _outcome["error"] = "timed out waiting for VaM dial-in + round-trip"
    finally:
        server.close()
        await server.wait_closed()

    print("=== live_verify result ===", flush=True)
    print(json.dumps(_outcome, indent=2), flush=True)
    return 0 if _outcome.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
