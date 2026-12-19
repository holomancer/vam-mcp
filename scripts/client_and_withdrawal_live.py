# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The LAST TWO Phase 2 exit criteria, live: a real MCP client, and provider withdrawal.

Everything else in Phase 2 has been proven by driving the dispatcher. That is not the same as
proving an MCP CLIENT sees the right catalog, and it says nothing about what happens when a plugin
goes away. Both are exercised here against a real VaM:

1. **A real MCP client session.** ``build_gated_server`` + the SDK's in-memory client, over the
   PRODUCTION hub wiring (``app.build_hub``). The third-party tool must be ABSENT from
   ``list_tools`` before the human opt-in, PRESENT after, and callable only after -- checked through
   ``client.call_tool``, not through internal APIs. The opt-in is the one a person's agent makes:
   ``vam_trust_list``, then ``vam_trust_plugin`` with the fingerprint it showed (D-052).
2. **Withdrawal.** The plugin is removed from VaM with ``vam_core_remove_plugin`` through the
   same real MCP client (the path a user's agent takes), the sweep is re-run, and the
   disappearance must produce a ``ProviderUnregistered`` that withdraws the tools. The grant then
   follows D-042: an IDENTIFIED provider (a package or local script) keeps it, so a scene change
   does not erase the user's approval; an unidentified one (keyed to its slot) loses it.

G-039 (2026-11-27): this driver used to opt in with ``trust.opt_in(provider_id, "hash1")`` over a
hand-wired dispatcher hashing everything to "hash1". Since D-042 the gate reads the SUBJECT and the
real version+surface hash, so that grant matched nothing and 3 of its 12 checks failed live. It now
builds no key of its own: the production hub, the production approval tools.
``tests/test_client_and_withdrawal_live.py`` runs ``run()`` against a fake VaM, so drift fails
offline.

Run with VaM up, the bridge enabled, and the example plugin added to atom ``Girl``. This driver IS
the VaM link (it listens on 8760 itself), so the shared hub must be stopped first
(``python -m vam_mcp hub stop``), and no session may respawn it during the run.
Usage: python scripts/client_and_withdrawal_live.py [--out PATH]
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.app import build_hub
from vam_mcp.discovery import diff_manifests
from vam_mcp.errors import _is_true
from vam_mcp.hub_events import apply_hub_event
from vam_mcp.models import ProviderKind, namespace_prefix
from vam_mcp.server import build_gated_server
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import TransportError, VamTransport

#: The hub's environment: EMPTY, so no operator setting -- above all a VAM_MCP_TRUST_FILE -- is read
#: or written by an acceptance run (D-042: only the production entry points set a trust file).
HUB_ENV: dict[str, str] = {}

OUT: dict[str, Any] = {"ok": False, "checks": []}
DONE = asyncio.Event()
_OUT_PATH = (
    sys.argv[sys.argv.index("--out") + 1]
    if "--out" in sys.argv and sys.argv.index("--out") + 1 < len(sys.argv)
    else None
)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


async def _await_ready(vam: VamTransport) -> None:
    for _ in range(240):
        try:
            res = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if res.ok and isinstance(res.content, dict) and _is_true(res.content.get("ready")):
            return
        await asyncio.sleep(1.0)


async def _sweep(vam: VamTransport) -> list[dict[str, Any]]:
    res = await vam.call("manifests", {}, timeout=30.0)
    content = res.content if isinstance(res.content, dict) else {}
    rows = content.get("providers") or []
    return [r for r in rows if isinstance(r, dict)]


def _text(result: Any) -> str:
    return "".join(getattr(b, "text", "") for b in result.content if hasattr(b, "text"))


async def _approve(client: Any, local_name: str) -> dict[str, Any]:
    """Approve the example plugin through ``vam_trust_list`` + ``vam_trust_plugin``.

    The waiting entry is the one listing the tool's LOCAL name; its fingerprint is what the
    approval names, so the grant binds to exactly what the list showed.
    """
    listed = await client.call_tool("vam_trust_list", {})
    if listed.is_error:
        return {"error": _text(listed)[:300]}
    waiting = json.loads(_text(listed)).get("waiting", [])
    entry = next(
        (w for w in waiting if any(t.get("name") == local_name for t in w.get("tools", []))),
        None,
    )
    if entry is None:
        return {"error": "the example plugin is not waiting for approval", "waiting": waiting}
    arguments: dict[str, Any] = {"mode": "approve", "fingerprint": entry["fingerprint"]}
    if entry.get("flaggedToolCount"):
        arguments["acknowledgeFlagged"] = True
    approved = await client.call_tool("vam_trust_plugin", arguments)
    return {
        "fingerprint": entry["fingerprint"],
        "isError": approved.is_error,
        "reply": _text(approved)[:300],
    }


async def run(vam: VamTransport) -> None:
    await _await_ready(vam)

    rows = await _sweep(vam)
    disc = diff_manifests(rows)
    prov = next((p for p in disc.providers.values() if "VamMcpExampleTool" in p.storable), None)
    chk("example_plugin_discovered", prov is not None, {"ids": list(disc.providers)})
    if prov is None:
        DONE.set()
        return

    hub = build_hub(vam, env=HUB_ENV, plugin_routes={prov.provider_id: prov.routes})
    for event in disc.events:
        apply_hub_event(event, hub.registry, hub.trust)
    reg = hub.registry
    server = build_gated_server(hub.router, principal="p", client_id="c")
    tool_name = next(t.name for t in reg.list_tools() if t.provider_id == prov.provider_id)
    local_name = tool_name.removeprefix(namespace_prefix(ProviderKind.PLUGIN, prov.provider_id))
    # The key the GATE reads (router.is_tool_visible / CoreDispatcher.invoke), taken from the
    # production resolver -- never rebuilt here, which is how G-039 drifted.
    hash_of = hub.dispatcher.provider_content_hash
    assert hash_of is not None
    subject, digest = reg.subject_of(prov.provider_id), hash_of(prov.provider_id)
    identified = reg.is_identified(prov.provider_id)

    try:
        async with connect(server) as client:
            # --- CRITERION 1: a real MCP client, through the real protocol -----------------------
            before = {t.name for t in (await client.list_tools()).tools}
            chk(
                "third_party_tool_hidden_before_opt_in",
                tool_name not in before and "vam_health" in before,
                {"hidden": tool_name not in before, "meta_present": "vam_health" in before},
            )

            denied = await client.call_tool(tool_name, {"text": "hi"})
            chk(
                "mcp_call_refused_before_opt_in",
                bool(denied.is_error),
                {"isError": denied.is_error},
            )

            # The HUMAN step, as a person's agent takes it: list, then approve what was shown.
            approval = await _approve(client, local_name)

            after = {t.name for t in (await client.list_tools()).tools}
            chk(
                "third_party_tool_visible_after_opt_in",
                tool_name in after and hub.trust.is_opted_in(subject, digest),
                {"tool": tool_name, "approval": approval},
            )

            called = await client.call_tool(tool_name, {"text": "exit-criteria"})
            text = "".join(getattr(b, "text", "") for b in called.content if hasattr(b, "text"))
            chk(
                "mcp_client_called_the_plugin_end_to_end",
                (not called.is_error) and "EXIT-CRITERIA" in text.upper(),
                {"isError": called.is_error, "text": text[:300]},
            )

            # --- P1-31: an agent must be able to DISCOVER the scene's atoms ------------------
            listed = await client.call_tool("vam_core_list_atoms", {})
            ltext = "".join(getattr(b, "text", "") for b in listed.content if hasattr(b, "text"))
            chk(
                "list_atoms_enumerates_the_scene",
                (not listed.is_error) and '"id"' in ltext and "Girl" in ltext,
                {"isError": listed.is_error, "text": ltext[:300]},
            )
            typed = await client.call_tool("vam_core_list_atoms", {"type": "Person"})
            ttext = "".join(getattr(b, "text", "") for b in typed.content if hasattr(b, "text"))
            chk(
                "list_atoms_type_filter_narrows",
                (not typed.is_error) and "Girl" in ttext and "WindowCamera" not in ttext,
                {"text": ttext[:300]},
            )

            # --- CRITERION 2: withdrawal ---------------------------------------------------------
            # Remove the plugin the way a user's agent does: the core tool, through this driver's
            # own real MCP client. (G-032: this used to shell out to the sibling vamctl. It cannot
            # use `vam-mcp call` instead, because this driver IS the VaM link -- it serves the
            # bridge port itself -- so the shared hub that command reaches is not connected.)
            # The plugin UID is the prefix of its storable id ("plugin#2_Ns.Class" -> "plugin#2").
            # Deriving it beats hardcoding an index.
            plugin_uid = prov.storable.split("_", 1)[0]
            removed = await client.call_tool(
                "vam_core_remove_plugin",
                {"scope": "atom", "atom": prov.atom, "uid": plugin_uid},
            )
            rtext = "".join(getattr(b, "text", "") for b in removed.content if hasattr(b, "text"))
            chk(
                "plugin_removed_in_vam",
                not removed.is_error,
                {"isError": removed.is_error, "text": rtext[:300]},
            )

            await asyncio.sleep(1.0)
            rows2 = await _sweep(vam)
            gone = not any("VamMcpExampleTool" in str(r.get("storable")) for r in rows2)
            chk("sweep_no_longer_returns_it", gone, {"hosts": [r.get("storable") for r in rows2]})

            # The reconciliation: a provider present last sweep and absent now must WITHDRAW.
            disc2 = diff_manifests(rows2, previous=disc.providers)
            withdrawn = [e for e in disc2.events if type(e).__name__ == "ProviderUnregistered"]
            chk(
                "withdrawal_produced_a_ProviderUnregistered",
                any(e.provider_id == prov.provider_id for e in withdrawn),
                {"events": [type(e).__name__ for e in disc2.events]},
            )
            for event in disc2.events:
                apply_hub_event(event, hub.registry, hub.trust)

            # D-042: an identified provider keeps its grant across a withdrawal (a scene change is
            # one); an unidentified one, keyed to a slot another plugin may take, loses it.
            kept = hub.trust.is_opted_in(subject, digest)
            chk(
                "tools_withdrawn_and_grant_kept_only_when_identified",
                reg.get_tool(tool_name) is None and kept is identified,
                {
                    "tool_gone": reg.get_tool(tool_name) is None,
                    "identified": identified,
                    "grant_kept": kept,
                },
            )

            final = {t.name for t in (await client.list_tools()).tools}
            chk(
                "mcp_catalog_reflects_the_withdrawal",
                tool_name not in final,
                {"still_listed": tool_name in final},
            )
    finally:
        await hub.queue.aclose()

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
    print("[exit] listening on 8760", flush=True)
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
