# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Print tools' replies EXACTLY as the live smoke harness sees them.

A smoke check reads the TEXT of a tool result, parsed as JSON. Another MCP client can show the same
call differently (a bare value displayed as {"result": value}, for one), so a check written from
what a chat client displayed can read the wrong shape. Ground a check's fields with this script
before writing it, and record what it prints in tests/fixtures/smoke/. Replies are parsed by the
harness's own `parse_result`, so the two cannot drift apart.

What it prints has the replies' shapes and made-up times, process ids, VaM and home folders and
package names (`scrub`). Read it before you commit it: a creator's, scene's or look's name outside a
package id is still the real one. `--raw` prints the real values.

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
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from vam_mcp.configure import resolve_vam_root  # noqa: E402

PROTOCOL_LISTING = "tools/list"
#: The first time a recording holds becomes this one; the rest keep their distance from it.
MADE_UP_START = datetime(2026, 1, 1, 10, tzinfo=UTC)
_ISO = re.compile(r"\b\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")
_SESSION = re.compile(r"\bclaude:(\d+)")
#: `Creator.Name` of a package, followed by its version.
_PACKAGE = re.compile(
    r"(?<![\w.-])([A-Za-z_][\w-]*\.[A-Za-z_][\w-]*)(?=\.(?:\d+|latest)(?!\w|\.\d))"
)
_PID_KEYS = ("pid", "launcher_pid")
_FILETIME_KEYS = ("started", "launcher_started")
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


def _ticks(moment: datetime) -> int:
    """A Windows FILETIME: 100 ns steps since 1601."""
    return (moment - _FILETIME_EPOCH) // timedelta(microseconds=1) * 10


def scrub(value: Any, vam_root: Path | None, seen: dict[str, Any] | None = None) -> Any:
    """A copy of a reply with made-up values. Shapes, order and intervals stay.

    Pass one `seen` to every reply of a recording, so a process or package keeps its made-up
    name."""
    seen = {} if seen is None else seen
    pids: dict[int, int] = seen.setdefault("pids", {})
    packages: dict[str, str] = seen.setdefault("packages", {})

    def pid(real: int) -> int:
        return pids.setdefault(real, 1001 + len(pids))

    def shift(real: datetime) -> datetime:
        offset: timedelta = seen.setdefault("offset", MADE_UP_START - real)
        return real + offset

    def moment(match: re.Match[str]) -> str:
        real = datetime.fromisoformat(match[0].replace("Z", "+00:00"))
        spec = "microseconds" if match[1] else "seconds"
        return shift(real).isoformat(timespec=spec).replace("+00:00", "Z")

    def text(s: str) -> str:
        for folder, fake in ((vam_root, "C:/VaM"), (Path.home(), "C:/Users/someone")):
            if folder is None:
                continue
            for sep in ("\\", "/"):
                real = folder.as_posix().replace("/", sep)
                made = fake.replace("/", sep)
                s = re.sub(re.escape(real), lambda _m, made=made: made, s, flags=re.IGNORECASE)
        s = _ISO.sub(moment, s)
        s = _SESSION.sub(lambda m: f"claude:{pid(int(m[1]))}", s)
        return _PACKAGE.sub(
            lambda m: packages.setdefault(m[1], f"Creator.Package{len(packages) + 1}"), s
        )

    def walk(item: Any, key: str = "") -> Any:
        if isinstance(item, dict):
            return {text(str(k)): walk(v, str(k)) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v, key) for v in item]
        if isinstance(item, str):
            return text(item)
        if isinstance(item, int) and key in _PID_KEYS:
            return pid(item)
        if isinstance(item, int) and key in _FILETIME_KEYS:
            real = _FILETIME_EPOCH + timedelta(microseconds=item // 10)
            return _ticks(shift(real)) + item % 10
        return item

    return walk(value)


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

    An opening status that is unknown (an error, not an object, or `readable: false`) has no holder,
    which is not the same as "free": the session may hold the lease, so the probe never releases.
    The known/unknown rule is the harness's own (`lease_status_known`), shared, not copied."""
    if err_before or not _harness().lease_status_known(before):
        return False
    you = after.get("you") if isinstance(after, dict) else None
    return _holder(before) is None and you is not None and _holder(after) == you


async def _probe(pairs: list[tuple[str, dict[str, Any]]], raw: bool) -> None:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    parse_result = _harness().parse_result
    vam_root = resolve_vam_root().root
    seen: dict[str, Any] = {}

    def show(record: dict[str, Any]) -> None:
        print(json.dumps(record if raw else scrub(record, vam_root, seen), indent=2))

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
                show({"tool": name, "arguments": arguments, "reply": reply})
                continue
            err, parsed = parse_result(await session.call_tool(name, arguments))
            show(
                {
                    "tool": name,
                    "arguments": arguments,
                    "isError": err,
                    "type": type(parsed).__name__,
                    "reply": parsed,
                }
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
    words = list(sys.argv[1:] if argv is None else argv)
    raw = "--raw" in words
    try:
        pairs = parse_args([w for w in words if w != "--raw"])
    except UsageError as exc:
        print(f"smoke_probe: {exc}\n{__doc__}", file=sys.stderr)
        return 2
    asyncio.run(_probe(pairs, raw))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
