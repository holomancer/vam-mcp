# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P05-6: a recorded stdio transcript -- the SDK 2.x migration's regression gate.

The migration (plan Phase 2) rewrites the server's handlers. The unit tests drive the server
in-process through the SDK's own client, which the migration rewrites too, so a change in what
actually goes over the wire could pass every one of them. This test drives the REAL entry point
(`python -m vam_mcp hub stdio`) as a subprocess, writes raw JSON-RPC lines, and compares the
protocol-level answers to a committed golden file. No VaM is attached, so every answer is
deterministic; only reads and deliberately malformed calls are sent, so nothing is written.

Volatile parts (ids of processes, timestamps, the tool catalogue's growth) are normalised away; the
SHAPE is what the migration must preserve. Regenerate deliberately with
`VAM_MCP_UPDATE_GOLDEN=1 pytest tests/test_stdio_transcript.py` and review the diff.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

GOLDEN = Path(__file__).resolve().parent / "golden" / "stdio_transcript.json"

#: The requests, in order. Each is (label, method, params). Notifications have no label.
SCRIPT: list[tuple[str, str, dict[str, Any]]] = [
    (
        "initialize",
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "transcript", "version": "0"},
        },
    ),
    ("", "notifications/initialized", {}),
    ("tools/list", "tools/list", {}),
    ("prompts/list", "prompts/list", {}),
    ("prompts/get", "prompts/get", {"name": "vam_usage_guide"}),
    ("resources/list", "resources/list", {}),
    # P2-1 deferred minor: the recording never READ a resource or asked for an unknown name, so a
    # change in those wire answers (an error code, a masked message) could pass unnoticed.
    ("resources/read", "resources/read", {"uri": "vam://hub/capabilities"}),
    ("resources/read: unknown", "resources/read", {"uri": "vam://hub/nope"}),
    ("prompts/get: unknown", "prompts/get", {"name": "vam_no_such_prompt"}),
    ("call: unknown tool", "tools/call", {"name": "vam_core_nope", "arguments": {}}),
    (
        "call: bad argument type",
        "tools/call",
        {"name": "vam_core_vam_log", "arguments": {"limit": "lots"}},
    ),
    (
        # On SDK 1.x the direct call above is answered by the SDK's own input check; SDK 2.x drops
        # it. vam_invoke reaches the HUB's validator (P0-11) on both, so this is the stable one.
        "call: bad argument via vam_invoke",
        "tools/call",
        {
            "name": "vam_invoke",
            "arguments": {"name": "vam_core_vam_log", "arguments": {"limit": "lots"}},
        },
    ),
    (
        "call: read with VaM absent",
        "tools/call",
        {"name": "vam_core_get_param", "arguments": {"atom": "A", "storable": "S", "param": "p"}},
    ),
    ("call: health", "tools/call", {"name": "vam_health", "arguments": {}}),
]


def _normalise(label: str, msg: dict[str, Any]) -> dict[str, Any]:
    """Keep what a protocol migration must preserve; drop what legitimately changes."""
    if "error" in msg:
        return {"error": {"code": msg["error"].get("code"), "message": msg["error"].get("message")}}
    result = msg.get("result", {})
    if label == "initialize":
        return {
            "protocolVersion": result.get("protocolVersion"),
            "capabilities": result.get("capabilities"),
            "serverInfo.name": result.get("serverInfo", {}).get("name"),
            "instructions": bool(result.get("instructions")),
        }
    if label == "tools/list":
        tools = result.get("tools", [])
        by_name = {t["name"]: t for t in tools}
        sample = {k: v for k, v in by_name["vam_core_get_param"].items() if k != "description"}
        return {
            "keys": sorted({k for t in tools for k in t}),
            "annotationKeys": sorted({k for t in tools for k in (t.get("annotations") or {})}),
            "allHaveAnnotations": all(t.get("annotations") for t in tools),
            "vam_core_get_param": sample,
            "atLeast70": len(tools) >= 70,
        }
    if label == "resources/read":
        contents = result.get("contents", [])
        body = json.loads(contents[0]["text"]) if contents else {}
        return {
            "uris": [c.get("uri") for c in contents],
            "mimeTypes": [c.get("mimeType") for c in contents],
            "jsonKeys": sorted(body) if isinstance(body, dict) else None,
        }
    if label == "prompts/get":
        msgs = result.get("messages", [])
        return {"roles": [m["role"] for m in msgs], "types": [m["content"]["type"] for m in msgs]}
    if label.startswith("call:"):
        content = result.get("content", [])
        text = content[0].get("text", "") if content else ""
        out: dict[str, Any] = {"isError": result.get("isError", False)}
        out["types"] = [c.get("type") for c in content]
        # P1-1 (a): structured content is part of the contract the SDK migration must keep. Its
        # KEYS (values can be run-specific) -- so dropping it, or renaming a field, shows here.
        structured = result.get("structuredContent")
        out["structuredKeys"] = sorted(structured) if isinstance(structured, dict) else None
        if label == "call: health":
            out["keys"] = sorted(json.loads(text).keys())
            out["vam_connected"] = json.loads(text).get("vam_connected")
        else:
            out["text"] = text
        return out
    return dict(result)


def _run_transcript(tmp_path: Path) -> list[dict[str, Any]]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("VAM_MCP_"):
            del env[key]
    env.update(
        {
            "VAM_MCP_PORT": "0",  # ephemeral: never collide with a running shared hub
            "VAM_MCP_SELF_PROVISION": "false",  # never write into a real VaM install
            "VAM_MCP_TRUST_FILE": str(tmp_path / "trust.json"),
            "VAM_MCP_STATE_DIR": str(tmp_path / "state"),
            "VAM_MCP_LEASE_FILE": str(tmp_path / "lease.json"),
        }
    )
    # SEQUENTIAL: send one request, read until its reply, then the next. Writing everything and
    # closing stdin lets the server shut down with tool calls still in flight (seen: replies
    # dropped). A watchdog kills the process so a hang fails the test instead of the suite.
    proc = subprocess.Popen(
        [sys.executable, "-m", "vam_mcp", "hub", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    watchdog = threading.Timer(60.0, proc.kill)
    watchdog.start()
    replies: dict[int, dict[str, Any]] = {}
    try:
        assert proc.stdin is not None and proc.stdout is not None
        for i, (label, method, params) in enumerate(SCRIPT):
            doc: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
            if label:
                doc["id"] = i
            proc.stdin.write(json.dumps(doc) + "\n")
            proc.stdin.flush()
            while label and i not in replies:
                raw = proc.stdout.readline()
                if not raw:
                    break  # the server exited; the assert below reports which reply is missing
                msg = json.loads(raw)
                if "id" in msg:
                    replies[msg["id"]] = msg
        proc.stdin.close()
        proc.wait(timeout=30)
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
    stderr = proc.stderr.read() if proc.stderr is not None else ""
    out = []
    for i, (label, _method, _params) in enumerate(SCRIPT):
        if not label:
            continue
        assert i in replies, f"no reply to {label!r}; stderr tail: {stderr[-1500:]}"
        out.append({"request": label, "response": _normalise(label, replies[i])})
    return out


def test_the_stdio_transcript_matches_the_recording(tmp_path: Path) -> None:
    got = _run_transcript(tmp_path)
    if os.environ.get("VAM_MCP_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(
            json.dumps(got, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        pytest.skip("golden transcript rewritten; review the diff")
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert got == want
