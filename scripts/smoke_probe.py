# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Print tools' replies EXACTLY as the live smoke harness sees them (pre-launch spec section 8).

A smoke check reads the TEXT of a tool result, parsed as JSON. Another MCP client can show the same
call differently (a bare value displayed as {"result": value}, for one), so a check written from
what a chat client displayed can read the wrong shape -- it happened once. Ground a check's fields
with this script before writing it, and record what it prints in tests/fixtures/smoke/. Replies
are parsed by the harness's own `parse_result`, so the two cannot drift apart.

Usage (reads need no lease; a write takes it implicitly when it is free):
    python scripts/smoke_probe.py vam_core_get_state '{}' vam_lease '{"mode": "status"}'
    python scripts/smoke_probe.py tools/list '{"names": ["vam_core_get_state"]}'
    (`tools/list` is the protocol listing: input schemas for the named tools, or every name.)

THE LEASE: the probe's MCP client shares the lease identity of the session that started it
(claude:<pid>). If the lease was free when the probe started and the probe's writes took it, the
probe releases it at the end; a lease the session already held is left held.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

PROTOCOL_LISTING = "tools/list"


class UsageError(ValueError):
    """The command line could not be read; the message says why."""


def parse_args(argv: list[str]) -> list[tuple[str, dict[str, Any]]]:
    """Pairs of (tool name, arguments object). Raises UsageError with a readable reason."""
    if not argv or len(argv) % 2:
        raise UsageError("give tool names and JSON argument objects in pairs")
    pairs = []
    for i in range(0, len(argv), 2):
        name, raw = argv[i], argv[i + 1]
        try:
            arguments = json.loads(raw)
        except ValueError as exc:
            raise UsageError(f"arguments for {name} are not JSON: {exc}") from exc
        if not isinstance(arguments, dict):
            raise UsageError(f"arguments for {name} must be a JSON object, got {raw}")
        names = arguments.get("names")
        if name == PROTOCOL_LISTING and names is not None:
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise UsageError('tools/list takes {"names": [<tool name>, ...]}')
        pairs.append((name, arguments))
    return pairs


def _harness() -> Any:
    """scripts/live_smoke.py, loaded by path (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "live_smoke", Path(__file__).with_name("live_smoke.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("live_smoke", module)
    spec.loader.exec_module(module)
    return module


def _holder(status: Any) -> Any:
    return (status.get("holder") or {}).get("session") if isinstance(status, dict) else None


def release_at_end(err_before: bool, before: Any, after: Any) -> bool:
    """Did the probe's writes take a lease that was FREE when it started? Only then release.

    G-046 (1): an opening status that is unknown (an error, not an object, or `readable: false`)
    has no holder, which is not "free" -- the session may hold the lease -- so it never releases.
    The known/unknown rule is the harness's own (`lease_status_known`), shared, not copied."""
    if err_before or not _harness().lease_status_known(before):
        return False
    you = after.get("you") if isinstance(after, dict) else None
    return _holder(before) is None and you is not None and _holder(after) == you


async def _probe(pairs: list[tuple[str, dict[str, Any]]]) -> None:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    parse_result = _harness().parse_result
    params = StdioServerParameters(command=sys.executable, args=["-m", "vam_mcp"])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        err_before, before = parse_result(await session.call_tool("vam_lease", {"mode": "status"}))
        for name, arguments in pairs:
            if name == PROTOCOL_LISTING:
                listed = (await session.list_tools()).tools
                wanted = set(arguments.get("names") or ())
                reply: Any = (
                    {t.name: t.input_schema for t in listed if t.name in wanted}
                    if wanted
                    else sorted(t.name for t in listed)
                )
                print(json.dumps({"tool": name, "arguments": arguments, "reply": reply}, indent=2))
                continue
            err, parsed = parse_result(await session.call_tool(name, arguments))
            print(
                json.dumps(
                    {
                        "tool": name,
                        "arguments": arguments,
                        "isError": err,
                        "type": type(parsed).__name__,
                        "reply": parsed,
                    },
                    indent=2,
                )
            )
        _, after = parse_result(await session.call_tool("vam_lease", {"mode": "status"}))
        if release_at_end(err_before, before, after):
            await session.call_tool("vam_lease", {"mode": "release"})
            print("smoke_probe: released the lease its writes took", file=sys.stderr)
        elif err_before or not _harness().lease_status_known(before):
            print(
                "smoke_probe: the lease status was unknown when the probe started, so the lease "
                "was left as it is (release it with vam_lease release if the probe took it)",
                file=sys.stderr,
            )


def main(argv: list[str] | None = None) -> int:
    try:
        pairs = parse_args(list(sys.argv[1:] if argv is None else argv))
    except UsageError as exc:
        print(f"smoke_probe: {exc}\n{__doc__}", file=sys.stderr)
        return 2
    asyncio.run(_probe(pairs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
