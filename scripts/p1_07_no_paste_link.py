# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-07(d): does a fresh install link with NO copy-paste, end to end?

THE CLAUSE, verbatim from the acceptance: "token auto-provisioned end-to-end". Everything else in
P1-07 has been done and tested headlessly for iterations; this is the one piece that has never run,
because every live driver in this repo IS the hub side (`serve_vam` directly) and so cannot exercise
`run_hub`'s provisioning tier at all.

WHAT MAKES THIS DIFFERENT: `run_hub` serves MCP over **stdio**, so the hub has to be a real
SUBPROCESS driven by a real MCP stdio client. That is the whole reason the clause sat unproven.

THE THREE TIERS in `run_hub`, and which one this exercises: an explicit `VAM_MCP_TOKEN` wins (tier
1); otherwise a known VaM root PROVISIONS a fresh token into `<root>/claude_mcp/bridge_info.json`
(tier 2); otherwise one is generated and logged (tier 3). This run sets `VAM_MCP_VAM_ROOT` and
deliberately does NOT set `VAM_MCP_TOKEN`, so tier 2 runs.

WHY THE TEST IS CLEAN WITHOUT TOUCHING THE INSTALL: the plugin prefers the provisioned token and
falls back to its BepInEx config value. That config's `token` is ALREADY BLANK on this machine
(checked as a precondition below), so the provisioned file is the ONLY thing that can authenticate
the link. Nothing needs to be edited, and nothing needs restoring -- which is a better test than one
that stages the state it wants to observe.

PREDICTIONS, fixed before the run:
  1. Starting the hub with a known VaM root and no token MINTS a fresh token into
     `claude_mcp/bridge_info.json`, and starting it a SECOND time mints a DIFFERENT one.
     REFUTING: no file, or the same token twice -- a generated secret that repeats is not fresh, and
     the "rotates every run" claim in `run_hub`'s own comment would be false.
  2. With ONLY that provisioned token available, VaM links: `vam_health` reports vam_connected, and
     a real tool call returns real scene data. Nothing is pasted at any point.
     REFUTING: the handshake is rejected -> the zero-copy-paste channel does not work end to end,
     and P1-07(d) is a genuine gap rather than merely unproven.

INVALID (not FAILED) if: the plugin's config token is NOT blank (the link could then be using it, so
the run proves nothing about provisioning), or the hub subprocess dies before VaM is launched.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402
from mcp.types import TextContent  # noqa: E402

from vam_mcp.auth import (  # noqa: E402
    BRIDGE_INFO_NAME,
    AuthError,
    hub_store_dir,
    read_bridge_info,
)
from vam_mcp.configure import ENV_VAM_ROOT, bridge_cfg_path  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
VAM_EXE = VAM_ROOT / "VaM.exe"
SCENE_ARG = "--vpb.vds.scene=Saves/scene/MeshedVR/default.json"
LOG = r"C:\Games\VaMX\logs\vammcp_live.log"
#: `read_bridge_info` takes the STORE DIR, not the file, and fails CLOSED with AuthError on a
#: missing or malformed file -- checked before writing this driver rather than after it failed.
STORE_DIR = hub_store_dir(VAM_ROOT)
BRIDGE_INFO = STORE_DIR / BRIDGE_INFO_NAME
#: Minimum entropy the acceptance names. `generate_token` is 256-bit url-safe; this is the floor.
MIN_TOKEN_CHARS = 22
LINK_TIMEOUT_SEC = 300.0
#: The link comes up long BEFORE the scene is loaded, so scene readiness gets its own budget.
SCENE_READY_TIMEOUT_SEC = 300.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}


def say(msg: str) -> None:
    print("[p1-07d] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def invalid(reason: str, detail: Any = "") -> None:
    OUT["invalid"] = {"reason": reason, "detail": detail}
    say("INVALID: " + reason)


def hub_env() -> dict[str, str]:
    """The env a real client would give the hub: a known VaM root, and NO pinned token."""
    env = dict(os.environ)
    env[ENV_VAM_ROOT] = str(VAM_ROOT)
    env.pop("VAM_MCP_TOKEN", None)
    return env


def hub_params() -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "vam_mcp"],
        env=hub_env(),
        cwd=str(ROOT),
    )


def config_token_is_blank() -> tuple[bool, str]:
    """Read the plugin's BepInEx config token WITHOUT writing anything."""
    path = bridge_cfg_path(VAM_ROOT)
    if not path.exists():
        return True, "(no config file)"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("token"):
            value = stripped.split("=", 1)[1].strip() if "=" in stripped else ""
            return (value == ""), value
    return True, "(no token key)"


def text_of(result: Any) -> str:
    block = result.content[0] if result.content else None
    return block.text if isinstance(block, TextContent) else ""


async def token_from_a_hub_start() -> str | None:
    """Start the hub, let it provision, read the token, stop it. Returns None on failure."""
    async with stdio_client(hub_params()) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            try:
                return read_bridge_info(STORE_DIR).token
            except AuthError:
                return None


async def run() -> None:
    # --- PRECONDITIONS ------------------------------------------------------------------
    blank, value = config_token_is_blank()
    OUT["data"]["configToken"] = {"blank": blank, "value": value[:8]}
    if not blank:
        invalid(
            "the plugin's config token is NOT blank, so a successful link would not prove "
            "provisioning worked",
            {"path": str(bridge_cfg_path(VAM_ROOT))},
        )
        return
    say("plugin config token is blank -- the provisioned file is the only possible source")

    OUT["data"]["bridgeInfoExistedBefore"] = BRIDGE_INFO.exists()
    if BRIDGE_INFO.exists():
        shutil.copy2(BRIDGE_INFO, BRIDGE_INFO.with_suffix(".pre_p1_07d"))

    # --- PREDICTION 1: provisioning mints a token, and a FRESH one each start -------------
    first = await token_from_a_hub_start()
    second = await token_from_a_hub_start()
    OUT["data"]["tokens"] = {
        "firstLen": len(first or ""),
        "secondLen": len(second or ""),
        "differ": bool(first and second and first != second),
    }
    chk(
        "starting_the_hub_PROVISIONS_a_token_into_the_file_the_plugin_reads",
        bool(first) and len(first or "") >= MIN_TOKEN_CHARS,
        {"path": str(BRIDGE_INFO), "chars": len(first or ""), "floor": MIN_TOKEN_CHARS},
    )
    chk(
        "each_hub_start_mints_a_DIFFERENT_token",
        bool(first and second and first != second),
        {
            "differ": bool(first and second and first != second),
            "meaning": "a generated secret that repeats across runs is not fresh",
        },
    )

    # --- PREDICTION 2: VaM links using ONLY that token ------------------------------------
    vam_proc: Any = None
    try:
        async with stdio_client(hub_params()) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                try:
                    live_chars = len(read_bridge_info(STORE_DIR).token)
                except AuthError:
                    live_chars = 0
                OUT["data"]["liveToken"] = {"chars": live_chars}
                tools = await session.list_tools()
                names = sorted(t.name for t in tools.tools)
                OUT["data"]["toolCount"] = len(names)
                chk(
                    "the_hub_SUBPROCESS_serves_the_real_MCP_surface_over_stdio",
                    len(names) > 0,
                    {"tools": len(names)},
                )

                say("launching VaM -- it must read the provisioned token itself")
                vam_proc = await asyncio.create_subprocess_exec(
                    str(VAM_EXE), "-vrmode", "None", "-logFile", LOG, SCENE_ARG
                )

                connected = False
                waited = 0.0
                started = time.monotonic()
                while time.monotonic() - started < LINK_TIMEOUT_SEC:
                    await asyncio.sleep(5.0)
                    waited = time.monotonic() - started
                    health = await session.call_tool("vam_health", {})
                    if health.is_error:
                        continue
                    try:
                        payload = json.loads(text_of(health))
                    except ValueError:
                        continue
                    if payload.get("vam_connected"):
                        connected = True
                        break
                OUT["data"]["link"] = {"connected": connected, "waitedSec": round(waited, 1)}
                chk(
                    "VaM_LINKS_using_only_the_provisioned_token_nothing_pasted",
                    connected,
                    {
                        "waitedSec": round(waited, 1),
                        "configTokenBlank": True,
                        "meaning": (
                            "the plugin had no config token, so the only credential available was "
                            "the file the hub wrote"
                        ),
                    },
                )

                if connected:
                    # SEPARATE CLOCK, and a bounded wait for a REASON THAT IS NOW KNOWN. The first
                    # run of this check failed at 0 atoms and the failure was MINE: `vam_connected`
                    # is `transport.connected`, the SOCKET alone, and the bridge dials out ~10s in
                    # while the scene needs ~60s more. So a tool call fired the instant the link
                    # came up asks a game that is still loading. `vam_health` exposes no
                    # scene-readiness field, so usability IS the observable -- poll the real tool.
                    ok = False
                    items: list[Any] = []
                    ready_started = time.monotonic()
                    ready_after = 0.0
                    while time.monotonic() - ready_started < SCENE_READY_TIMEOUT_SEC:
                        listed = await session.call_tool("vam_core_list_atoms", {})
                        if not listed.is_error:
                            try:
                                items = json.loads(text_of(listed)).get("items") or []
                            except ValueError:
                                items = []
                            if items:
                                ok = True
                                break
                        await asyncio.sleep(5.0)
                    ready_after = time.monotonic() - ready_started
                    OUT["data"]["listAtoms"] = {
                        "ok": ok,
                        "count": len(items),
                        "readySec": round(ready_after, 1),
                        "linkSec": round(waited, 1),
                        "note": (
                            "two clocks: the LINK came up at linkSec, the scene became usable "
                            "readySec later -- the first run conflated them and graded a loading "
                            "game as a product failure"
                        ),
                    }
                    chk(
                        "a_REAL_tool_call_returns_REAL_scene_data_through_the_hub_process",
                        ok and len(items) > 0,
                        {"atoms": len(items)},
                    )
    finally:
        if vam_proc is not None and vam_proc.returncode is None:
            vam_proc.terminate()
            try:
                await asyncio.wait_for(vam_proc.wait(), 30.0)
            except TimeoutError:
                vam_proc.kill()
        OUT["data"]["vamClosed"] = True

    OUT["ok"] = bool(OUT["checks"]) and all(c["passed"] for c in OUT["checks"])


async def main() -> int:
    try:
        await run()
    except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
        import traceback

        OUT["error"] = f"{type(exc).__name__}: {exc}"
        OUT["traceback"] = traceback.format_exc()[-1500:]
        say("ERROR " + OUT["error"])

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p1-07d-no-paste-link-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    if OUT.get("invalid"):
        print("INVALID: " + str(OUT["invalid"]["reason"]), flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
