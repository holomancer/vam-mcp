# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""LIVE Phase-2 evidence: discover the real example plugin and CALL it through the trust boundary.

Run this with VaM up and the in-VaM bridge enabled; drive the scene setup (spawn the atom, add the
example plugin) with the sibling ``vamctl live-*`` toolchain rather than by hand, so the setup path
is the one a user actually uses. Prints a JSON verdict; exit 0 only if every check passed.

Usage: python scripts/p2_live.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.discovery import diff_manifests
from vam_mcp.errors import D011Category, _is_true
from vam_mcp.models import PermissionClass, ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import TransportError, VamTransport
from vam_mcp.trust import TrustStore

OUT: dict[str, Any] = {"ok": False, "checks": []}
DONE = asyncio.Event()
#: Set by --expect-oversize. The P2-13 check runs ONLY when the hostile fixture was deliberately
#: loaded, so a normal run cannot silently claim to have exercised the size cap.
EXPECT_OVERSIZE = "--expect-oversize" in sys.argv
#: Set by --out PATH. Writes the raw checks[] JSON so the evidence is a reviewable ARTIFACT rather
#: than a table re-typed into a doc by the same party that ran the test (QA review MAJOR-4).
_OUT_PATH = (
    sys.argv[sys.argv.index("--out") + 1]
    if "--out" in sys.argv and sys.argv.index("--out") + 1 < len(sys.argv)
    else None
)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


async def _await_ready(vam: VamTransport) -> None:
    """Poll until the scene has SETTLED.

    A ping timeout is expected here, not fatal: VaM's load freezes the main thread for many
    seconds at a time, so a TransportError means "still loading".
    """
    for _ in range(240):
        try:
            res = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if res.ok and isinstance(res.content, dict) and _is_true(res.content.get("ready")):
            return
        await asyncio.sleep(1.0)


async def _session_get_set(vam: VamTransport, prov: Any) -> None:
    """Read AND write a session-scope plugin's ordinary config storable through the generic ops.

    This is the gap P1-26 actually named: `get`/`set`/`state` resolve by atom uid, and a session
    plugin's host atom has an EMPTY uid, so these were structurally unreachable. `pluginLabel` is an
    ordinary MVRScript param -- deliberately NOT one of the four ABI members, so this exercises the
    generic surface rather than re-testing the ABI path.
    """
    route = {
        "atom": prov.atom,
        "storable": prov.storable,
        "scope": prov.scope,
        "param": "pluginLabel",
    }
    got = await vam.call("get_param", route, timeout=15.0)
    chk("session_scope_generic_get", got.ok, {"value": str(got.content)[:120], "error": got.error})

    stamp = "vam-mcp-" + uuid.uuid4().hex[:8]
    put = await vam.call("set_param", {**route, "value": stamp}, timeout=15.0)
    # set_param returns the READ-BACK value, so this is verification by effect, not a success flag.
    chk(
        "session_scope_generic_set",
        put.ok and str(put.content) == stamp,
        {"wrote": stamp, "read_back": str(put.content)[:120], "error": put.error},
    )


async def run(vam: VamTransport) -> None:
    await _await_ready(vam)

    # 1. DISCOVERY -- the sweep must find the real plugin. `scanned` is captured whether it passes
    # or fails: "0 providers" alone is unactionable, "0 providers from 0 managers" is not.
    swept = await vam.call("manifests", {}, timeout=30.0)
    content = swept.content if isinstance(swept.content, dict) else {}
    rows = content.get("providers") or []
    chk(
        "manifests_sweep",
        swept.ok and len(rows) >= 1,
        {
            "count": len(rows),
            "scanned": content.get("scanned"),
            "skipped": content.get("skipped"),
            "hosts": [
                (r.get("scope"), r.get("atom"), r.get("storable"), r.get("via")) for r in rows
            ],
        },
    )
    if not rows:
        DONE.set()
        return

    # P2-13, only when the hostile fixture is deliberately loaded. Gated behind an explicit flag so
    # it can never pass VACUOUSLY: a run without the fixture must not be able to claim the cap was
    # exercised (QA review MAJOR-3 -- P2-13 was previously marked done with no test at all).
    if EXPECT_OVERSIZE:
        skipped_rows = content.get("skipped") or []
        reasons = " ".join(str(r.get("reason") or "") for r in skipped_rows)
        chk(
            "oversize_manifest_refused_without_hiding_others",
            "exceeds" in reasons and len(rows) >= 1,
            {"skipped": skipped_rows, "still_discovered": len(rows)},
        )

    res = diff_manifests(rows)
    chk(
        "manifest_parsed",
        len(res.events) >= 1,
        {"skipped": res.skipped, "ids": list(res.providers)},
    )
    if not res.providers:
        DONE.set()
        return
    prov = next(iter(res.providers.values()))

    # P1-26's acceptance is literally "a session-scope plugin's config storable is readable AND
    # settable", which the ABI path alone does NOT demonstrate -- vamMcpArgs/Result are written by
    # `plugin-call`, not by the generic get/set surface (QA review MINOR-5). Exercise the generic
    # ops directly against a session host when one is present.
    if prov.scope == "session":
        await _session_get_set(vam, prov)

    # 2. REGISTRY -- a manifest cannot express trust: the registry forces PLUGIN kind (D-015) and
    # the declared `read` is floored to DESTRUCTIVE.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    reg.open_relay()
    for event in res.events:
        reg.apply_event(event)
    tools = [t for t in reg.list_tools() if t.provider_id != "core"]
    chk(
        "floored_to_plugin_destructive",
        bool(tools)
        and tools[0].kind is ProviderKind.PLUGIN
        and tools[0].permission is PermissionClass.DESTRUCTIVE,
        {
            "tool": tools[0].name if tools else None,
            "permission": tools[0].permission.value if tools else None,
        },
    )
    if not tools:
        DONE.set()
        return

    # 3. TRUST -- refused before the human opt-in, allowed after. Both halves matter: a gate only
    # proven in the allow direction is not proven at all.
    queue = SerialOpQueue()
    queue.start()
    policy = PolicyEngine()
    trust = TrustStore()
    dispatcher = CoreDispatcher(
        transport=vam,
        queue=queue,
        policy=policy,
        now=lambda: 1000.0,
        registry=reg,
        trust=trust,
        provider_content_hash=lambda _p: "hash1",
        plugin_routes={prov.provider_id: prov.routes},
    )
    # A NONCE, not a fixed "hi". `vamMcpResult` is a persistent storable that keeps its last value,
    # and this driver is re-run repeatedly against the SAME long-lived VaM instance -- so a constant
    # expected value ("HI") could be satisfied by a LEFTOVER result from an earlier run without the
    # plugin executing at all. A per-run nonce makes a stale value structurally unable to pass.
    nonce = "probe-" + uuid.uuid4().hex[:12]
    expected = nonce.upper()
    try:
        name = tools[0].name
        before = await dispatcher.invoke("p", "c", name, {"text": nonce})
        # The deny must be the RIGHT deny: a refusal for an unrelated reason (bad tool name, missing
        # arm, transport error) would also make `ok` false and would prove nothing about the opt-in.
        chk(
            "refused_before_opt_in",
            (not before.ok) and before.category == D011Category.PERMISSION_DENIED.value,
            {"category": before.category, "error": before.error},
        )
        # ...and the refusal must have stopped it BEFORE the plugin ran. If the deny leaked through,
        # the plugin would already hold this run's nonce, which the post-opt-in check cannot detect.
        leaked = await vam.call("get_param", {**prov.route, "param": "vamMcpResult"}, timeout=15.0)
        leaked_val = str(leaked.content or "")
        chk(
            "denied_call_never_reached_the_plugin",
            expected not in leaked_val,
            {"result_before_opt_in": leaked_val[:200]},
        )

        trust.opt_in(prov.provider_id, "hash1")  # the HUMAN step
        after = await dispatcher.invoke("p", "c", name, {"text": nonce})
        body: dict[str, Any] = {}
        if after.ok and isinstance(after.content, dict):
            body = json.loads(after.content.get("result") or "{}")
        chk(
            "called_through_trust_boundary",
            after.ok and body.get("content") == expected,
            {"ok": after.ok, "error": after.error, "expected": expected, "result": body},
        )
    finally:
        await queue.aclose()

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    async def handler(vam: VamTransport) -> None:
        try:
            await run(vam)
        except Exception as exc:  # noqa: BLE001 - a driver reports, it does not crash silently
            OUT["error"] = f"{type(exc).__name__}: {exc}"
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    print("[p2] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 400.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the in-VaM bridge to dial in"
    finally:
        server.close()
        await server.wait_closed()
    blob = json.dumps(OUT, indent=2, default=str)
    print(blob, flush=True)
    if _OUT_PATH:
        os.makedirs(os.path.dirname(os.path.abspath(_OUT_PATH)), exist_ok=True)
        with open(_OUT_PATH, "w", encoding="utf-8") as fh:
            fh.write(blob + "\n")
        print(f"[p2] evidence written to {_OUT_PATH}", flush=True)
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
