# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Live check of the plugin watchdog, call correlation and pending results.

Four fixture plugins, all required, drive it against a real VaM:

* ``VamMcpHangFixture`` busy-spins VaM's main thread for ~20s. **VaM really does freeze** for that
  window: that is what is being tested, not a fault. Expected: a ``plugin_stall`` event arrives
  DURING the freeze (the connection thread still reports while the main thread is stuck), and the
  host is quarantined afterwards so a second call is refused.
* ``VamMcpBadCallIdFixture`` always echoes a WRONG call id. Expected: the bridge refuses the result
  rather than handing the fabricated content back as an answer.
* ``VamMcpExampleTool`` (``examples/``) behaves well. Expected: it still answers after the stall,
  and its correct call id is accepted.
* ``VamMcpPendingFixture`` answers "pending" and finishes some frames later. Expected: the hub reads
  the result again until it is done, without invoking the plugin twice.

Run with VaM up, the bridge enabled, and the four plugins added to an atom
(``vam_core_plugin`` mode add); the other three are in ``tests/fixtures/vam/``. The shared hub must
be stopped first (``python -m vam_mcp hub stop``): this script serves the bridge port itself.
Usage: python scripts/plugin_watchdog_live.py [--out PATH]
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.discovery import derive_provider_id, diff_manifests
from vam_mcp.errors import _is_true
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import ProviderStalled, TransportError, VamTransport
from vam_mcp.trust import TrustStore

OUT: dict[str, Any] = {"ok": False, "checks": []}
DONE = asyncio.Event()
_OUT_PATH = (
    sys.argv[sys.argv.index("--out") + 1]
    if "--out" in sys.argv and sys.argv.index("--out") + 1 < len(sys.argv)
    else None
)
STALL_EVENTS: list[dict[str, Any]] = []


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


#: How many times ``_await_ready`` asks, about once a second.
READY_TRIES = 240


async def _await_ready(vam: VamTransport) -> None:
    """Wait for VaM to say a scene is loaded; raises TimeoutError when it never does."""
    for _ in range(READY_TRIES):
        try:
            res = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if res.ok and isinstance(res.content, dict) and _is_true(res.content.get("ready")):
            return
        await asyncio.sleep(1.0)
    raise TimeoutError(f"VaM did not report ready in {READY_TRIES} tries; nothing was checked")


def _find(rows: list[dict[str, Any]], needle: str) -> dict[str, Any] | None:
    for row in rows:
        if needle in str(row.get("storable") or ""):
            return row
    return None


async def _collect_stalls(vam: VamTransport) -> None:
    """Drain the event stream. A ProviderStalled arriving here DURING the freeze is the proof."""
    async for event in vam.events():
        if isinstance(event, ProviderStalled):
            STALL_EVENTS.append(
                {
                    "host": event.host,
                    "elapsed_ms": event.elapsed_ms,
                    # The hub withdraws the provider's tools by this id when it cannot resolve the
                    # host itself, so it is recorded and checked below.
                    "provider_id": event.provider_id,
                }
            )


async def run(vam: VamTransport) -> None:
    collector = asyncio.ensure_future(_collect_stalls(vam))
    await _await_ready(vam)
    swept = await vam.call("manifests", {}, timeout=30.0)
    content = swept.content if isinstance(swept.content, dict) else {}
    rows = content.get("providers") or []
    hang = _find(rows, "VamMcpHangFixture")
    liar = _find(rows, "VamMcpBadCallIdFixture")
    good = _find(rows, "VamMcpExampleTool")
    slow = _find(rows, "VamMcpPendingFixture")
    # ALL FOUR are required. The verdict is all(checks), so skipping a block whose fixture is
    # missing would shrink the check set and still report success.
    missing = [
        name
        for name, row in (
            ("VamMcpHangFixture", hang),
            ("VamMcpBadCallIdFixture", liar),
            ("VamMcpExampleTool", good),
            ("VamMcpPendingFixture", slow),
        )
        if row is None
    ]
    chk(
        "all_four_fixtures_discovered",
        not missing,
        {"missing": missing, "hosts": [r.get("storable") for r in rows]},
    )
    if missing:
        DONE.set()
        return

    # --- a WRONG echoed id must be refused, not passed off as an answer -------------------------
    route_liar = {k: liar[k] for k in ("atom", "storable", "scope")}
    res = await vam.call(
        "plugin-call",
        {
            **route_liar,
            "callId": "hub-issued-id",
            "arguments": json.dumps({"tool": "liar", "callId": "hub-issued-id"}),
        },
        timeout=30.0,
    )
    body = str(res.content or "") + str(res.error or "")
    chk(
        "mismatched_call_id_refused",
        (not res.ok) and "mismatch" in body.lower() and "FABRICATED" not in body,
        {"ok": res.ok, "error": res.error},
    )

    # --- the hang: VaM freezes here; the connection thread must still report --------------------
    route_hang = {k: hang[k] for k in ("atom", "storable", "scope")}
    started = asyncio.get_running_loop().time()
    try:
        hung = await vam.call(
            "plugin-call",
            {
                **route_hang,
                "callId": "hang-1",
                "arguments": json.dumps({"tool": "hang", "callId": "hang-1"}),
            },
            timeout=90.0,
        )
        hung_err = hung.error
    except TransportError as exc:
        hung_err = f"{type(exc).__name__}: {exc}"
    froze_for = asyncio.get_running_loop().time() - started
    chk("the_hang_actually_blocked", froze_for >= 10.0, {"blocked_seconds": round(froze_for, 1)})

    # The event must have arrived while the main thread was stuck.
    chk(
        "stall_reported_during_the_freeze",
        any("VamMcpHangFixture" in str(e.get("host") or "") for e in STALL_EVENTS),
        {"events": STALL_EVENTS, "call_error": hung_err},
    )
    # The hub falls back to this id when it cannot resolve the host itself; with neither, the
    # plugin's tools stay published.
    stall_ids = [e.get("provider_id") for e in STALL_EVENTS]
    expected_pid = derive_provider_id(hang["atom"], hang["storable"], hang["scope"])
    chk(
        "stall_event_carries_the_derived_provider_id",
        expected_pid in stall_ids,
        {"expected": expected_pid, "got": stall_ids},
    )

    # --- quarantine: a SECOND call to the same host must be refused outright --------------------
    again = await vam.call(
        "plugin-call",
        {
            **route_hang,
            "callId": "hang-2",
            "arguments": json.dumps({"tool": "hang", "callId": "hang-2"}),
        },
        timeout=30.0,
    )
    again_body = str(again.content or "") + str(again.error or "")
    chk(
        "quarantined_after_the_stall",
        (not again.ok) and "quarantin" in again_body.lower(),
        {"ok": again.ok, "error": again.error},
    )

    # ...and the quarantine must be PER HOST, not a global kill switch: the well-behaved example
    # plugin has to keep working, or the containment is worse than the problem.
    route_good = {k: good[k] for k in ("atom", "storable", "scope")}
    ok_call = await vam.call(
        "plugin-call",
        {
            **route_good,
            "callId": "good-1",
            "arguments": json.dumps(
                {"tool": "echo_upper", "text": "still-alive", "callId": "good-1"}
            ),
        },
        timeout=30.0,
    )
    payload = {}
    if ok_call.ok and isinstance(ok_call.content, dict):
        payload = json.loads(ok_call.content.get("result") or "{}")
    chk(
        "quarantine_is_per_host_not_global",
        ok_call.ok and payload.get("content") == "STILL-ALIVE",
        {"ok": ok_call.ok, "result": payload},
    )
    # The other side of correlation: refusing a wrong id proves little unless a CORRECT echo is
    # accepted. The bridge accepts a result only when it echoes the call's id, so the accepted
    # result must carry this call's id.
    chk(
        "correct_call_id_is_accepted_with_its_echo",
        ok_call.ok and payload.get("callId") == "good-1",
        {"ok": ok_call.ok, "callId": payload.get("callId")},
    )

    # --- pending results, through the real CoreDispatcher._drain_pending ------------------------
    # Not a poll loop of this script's own: that would show the BRIDGE honours poll=true and leave
    # the hub-side poller, the code an MCP client runs, tested only against a mock. So this builds
    # the production dispatcher and calls invoke().
    disc = diff_manifests(rows)
    slow_prov = next(
        (p for p in disc.providers.values() if "VamMcpPendingFixture" in p.storable), None
    )
    chk(
        "pending_fixture_parsed_into_a_provider",
        slow_prov is not None,
        {"ids": list(disc.providers)},
    )
    if slow_prov is not None:
        reg = ProviderRegistry()
        reg.register("core", ProviderKind.CORE, [])
        reg.open_relay()
        for event in disc.events:
            reg.apply_event(event)
        trust = TrustStore()
        # A grant names the plugin itself (its script), which is what the gate looks up, not the id.
        trust.opt_in(reg.subject_of(slow_prov.provider_id), "hash1")
        policy = PolicyEngine()
        queue = SerialOpQueue()
        queue.start()
        dispatcher = CoreDispatcher(
            transport=vam,
            queue=queue,
            policy=policy,
            now=lambda: 1000.0,
            registry=reg,
            trust=trust,
            provider_content_hash=lambda _p: "hash1",
            plugin_routes={slow_prov.provider_id: slow_prov.routes},
        )
        try:
            tool = next(t.name for t in reg.list_tools() if t.provider_id == slow_prov.provider_id)
            res = await dispatcher.invoke("p", "c", tool, {})
            # The dispatcher opens the plugin's envelope, so the reply is the bare content.
            chk(
                "real_dispatcher_polled_pending_to_completion",
                res.ok and "DONE_AFTER" in str(res.content),
                {"ok": res.ok, "error": res.error, "content": res.content},
            )
            # The point of poll=true: the handler must have run ONCE. A re-invoke would double a
            # real plugin's side effects, so this is what makes polling safe, not just convenient.
            # The count is in the plugin's own result, which only a direct read still shows.
            pending_row = next(r for r in rows if "VamMcpPendingFixture" in str(r["storable"]))
            raw = await vam.call(
                "get_param",
                {
                    **{k: pending_row[k] for k in ("atom", "storable", "scope")},
                    "param": "vamMcpResult",
                },
                timeout=30.0,
            )
            settled: dict[str, Any] = json.loads(str(raw.content or "{}")) if raw.ok else {}
            chk(
                "polling_re_read_and_did_not_re_invoke",
                settled.get("invokes") in (1, "1"),
                {"invokes": settled.get("invokes")},
            )
        finally:
            await queue.aclose()

    collector.cancel()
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
    print("[watchdog] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 420.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()
    blob = json.dumps(OUT, indent=2, default=str)
    print(blob, flush=True)
    if _OUT_PATH:
        os.makedirs(os.path.dirname(os.path.abspath(_OUT_PATH)), exist_ok=True)
        with open(_OUT_PATH, "w", encoding="utf-8") as fh:
            fh.write(blob + "\n")
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
