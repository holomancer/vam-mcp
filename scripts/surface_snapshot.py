# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The published tool SURFACE as one JSON fixture: P2-3's acceptance gate, step 1.

P2-3 restructures `core_tools.py` (about 6,000 lines) into one record per tool and the C# dispatch
into an op registry. The owner's gate (00-plan.md, "P2-3 acceptance gate"): it is a PURE MOVE, so
BEFORE anything moves the whole surface is committed as a fixture, and after the move a test asserts
the regenerated snapshot is byte-identical. An intended change goes in a later, separate PR.

What it records -- FACTS read by name, never a record's layout, so P2-3's new record type can match:
- every published tool (hub and first-party adapter, in the PUBLISHED ORDER): its definition as a
  client sees it, its annotations, its behaviour facts (`CORE_FACTS` / `IRREVERSIBLE_FACTS`; every
  record field is either one of these or declared not one, and a test enforces that), its hint
  reason, and its irreversible pairing;
- every module-level TABLE in `vam_mcp` that names tools (path-scoped, client-gated,
  batch-excluded, capture paths ...), found by scanning, so a dropped guard shows; P2-3 folds these
  into records, and its PR must keep a reader that reproduces them;
- the agent instructions sent on initialize;
- the wire ops the C# dispatch handles, the ones the hub sends, and the bridge's batchable list.

A target resolver (a callable) is recorded by module and name; what it RETURNS for each tool is
step 3 of the gate (per-tool canonical calls), not this snapshot.

Usage:  python scripts/surface_snapshot.py [--check]
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import functools
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

import vam_mcp.app  # noqa: E402,F401 - imports the hub's modules, so their tables can be scanned
from scripts.tool_catalogue import adapter_tool_definitions  # noqa: E402
from scripts.wire_ops import batchable_ops, hub_ops, plugin_ops  # noqa: E402
from vam_mcp import core_tools  # noqa: E402
from vam_mcp.annotations import TOOL_HINTS, tool_annotations  # noqa: E402
from vam_mcp.models import ToolDefinition  # noqa: E402
from vam_mcp.router import _COMMIT_SUFFIX, hub_tool_definitions  # noqa: E402
from vam_mcp.tools import merges  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "surface-snapshot.json"

#: The behaviour of a core tool, by name. Every `CoreToolSpec` field is here or in `CORE_NOT_FACTS`.
CORE_FACTS: tuple[str, ...] = (
    "wire_tool",
    "op_class",
    "declared",
    "writes",
    "audio_gated",
    "required",
    "optional",
    "slow_read",
    "target_storable_arg",
    "target_storable_literal",
    "target_param_literal",
    "target_param_arg",
    "fixed_args",
    "target_resolver",
    "default_budget_s",
)
CORE_NOT_FACTS: dict[str, str] = {"mcp_name": "the snapshot's key"}
IRREVERSIBLE_FACTS: tuple[str, ...] = (
    "wire_tool",
    "required",
    "optional",
    "arg_schema",
    "exactly_one_of",
)
IRREVERSIBLE_NOT_FACTS: dict[str, str] = {"mcp_name": "the snapshot's key"}


def _marker_resolver(args: Mapping[str, Any]) -> Any:
    """A stand-in target resolver, so a test can show a swapped resolver changes the snapshot."""
    raise NotImplementedError


def _plain(value: Any) -> Any:
    """A JSON-stable form that never makes two different values look alike: enums carry their type,
    callables their module and name, and anything without a stable identity is refused."""
    if isinstance(value, enum.Enum):
        return f"{type(value).__qualname__}.{value.name}={value.value}"
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise TypeError("a mapping with non-string keys has no stable JSON form")
        return {k: _plain(v) for k, v in sorted(value.items())}
    if isinstance(value, (set, frozenset)):
        return sorted(_plain(v) for v in value)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, functools.partial) or getattr(value, "__name__", "") == "<lambda>":
        raise TypeError(f"{value!r} has no stable name to record")
    if callable(value):
        return f"<callable {value.__module__}:{value.__qualname__}>"
    return value


def _safe(value: Any) -> Any:
    """`_plain`, or the type name when a table value has no stable form (a handler, say)."""
    try:
        return _plain(value)
    except TypeError:
        return f"<{type(value).__name__}>"


def published_tools() -> list[ToolDefinition]:
    return [*hub_tool_definitions(), *adapter_tool_definitions()]


def published_names() -> set[str]:
    return {d.name for d in published_tools()}


def _facts(tool: ToolDefinition) -> dict[str, Any]:
    name = tool.name
    if name in core_tools.CORE_TOOLS:
        spec = core_tools.CORE_TOOLS[name]
        return {"kind": "core", **{f: _plain(getattr(spec, f)) for f in CORE_FACTS}}
    if name in core_tools.IRREVERSIBLE_OPS:
        ispec = core_tools.IRREVERSIBLE_OPS[name]
        facts = {f: _plain(getattr(ispec, f)) for f in IRREVERSIBLE_FACTS}
        return {"kind": "irreversible-preview", **facts}
    if (
        name.endswith(_COMMIT_SUFFIX)
        and name[: -len(_COMMIT_SUFFIX)] in core_tools.IRREVERSIBLE_OPS
    ):
        return {"kind": "irreversible-commit", "preview": name[: -len(_COMMIT_SUFFIX)]}
    return {"kind": tool.kind.value}


def _import_every_module() -> None:
    """The scan must see the SAME modules in every process (a test run imports more than the
    script does), so import every `vam_mcp` module first. `__main__` would run the server."""
    import importlib
    import pkgutil

    import vam_mcp

    for info in pkgutil.walk_packages(vam_mcp.__path__, "vam_mcp."):
        if not info.name.endswith("__main__"):
            importlib.import_module(info.name)


def tool_tables(published: set[str]) -> dict[str, Any]:
    """Every module-level collection in `vam_mcp` that names a published tool, by `module.NAME`.
    The tool records themselves are skipped (their facts are recorded per tool)."""
    _import_every_module()
    from vam_mcp.tools import orders

    # The record orders are the records too: the tool list itself pins them.
    skip = {
        id(core_tools.CORE_TOOLS),
        id(core_tools.IRREVERSIBLE_OPS),
        id(TOOL_HINTS),
        id(orders.PUBLISHED_ORDER),
        id(orders.TWO_CALL_ORDER),
    }
    found: dict[int, tuple[str, Any]] = {}
    for module_name in sorted(m for m in sys.modules if m == "vam_mcp" or m.startswith("vam_mcp.")):
        module = sys.modules[module_name]
        for attr, value in sorted(vars(module).items()):
            # Only UPPER_CASE tables are the surface. A lowercase module dict is runtime state: the
            # router's validator cache, keyed by tool name, made the snapshot unserialisable once
            # filled (Task 13 follow-up and its review).
            if not attr.lstrip("_").isupper():
                continue
            if id(value) in skip or not isinstance(value, (set, frozenset, tuple, list, Mapping)):
                continue
            keys = list(value.keys()) if isinstance(value, Mapping) else list(value)
            if not keys or not all(isinstance(k, str) for k in keys):
                continue
            # A table keyed only by merged-away members (IMAGE_TOOLS: screenshot, zoom_shot) is
            # still the surface: a member is what the hub dispatches (review of Task 10 step 8).
            if not (published | merges.member_names()) & set(keys):
                continue
            label = f"{module_name}.{attr}"
            if id(value) not in found or label < found[id(value)][0]:
                if isinstance(value, Mapping):
                    rendered: Any = {k: _safe(v) for k, v in sorted(value.items())}
                else:
                    rendered = sorted(keys) if isinstance(value, (set, frozenset)) else list(keys)
                found[id(value)] = (label, rendered)
    return dict(sorted(found.values()))


def _instructions() -> str:
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.models import ProviderKind
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.server import build_instructions
    from vam_mcp.testing.mock_transport import MockVamTransport
    from vam_mcp.trust import TrustStore

    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    dispatcher = CoreDispatcher(
        transport=MockVamTransport(),
        queue=SerialOpQueue(),
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
    )
    return build_instructions(HubRouter(dispatcher, registry))


def snapshot(defs: Sequence[ToolDefinition] | None = None) -> dict[str, Any]:
    tools = list(published_tools() if defs is None else defs)
    published = {d.name for d in tools}
    entries = {}
    for tool in tools:
        hints = tool_annotations(tool, published)
        entry = TOOL_HINTS.get(tool.name)
        entries[tool.name] = {
            "definition": _plain(tool),
            "annotations": hints.model_dump(mode="json", exclude_none=True),
            "hint_reason": entry.reason if entry is not None else None,
            "facts": _facts(tool),
        }
    return {
        "published_order": [d.name for d in tools],
        "tools": entries,
        "core_records_without_a_published_tool": sorted(set(core_tools.CORE_TOOLS) - published),
        "tool_tables": tool_tables(published),
        "instructions": _instructions(),
        "wire_ops_plugin_dispatches": sorted(plugin_ops()),
        "wire_ops_hub_sends": sorted(hub_ops()),
        "wire_ops_batchable": batchable_ops(),
    }


def render(data: Mapping[str, Any]) -> str:
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the fixture differs")
    args = parser.parse_args(argv)
    text = render(snapshot())
    if args.check:
        current = FIXTURE.read_text(encoding="utf-8") if FIXTURE.exists() else ""
        if current != text:
            print(f"{FIXTURE.relative_to(ROOT)} differs from the surface the code publishes")
            return 1
        print("--- surface snapshot OK: byte-identical ---")
        return 0
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {FIXTURE.relative_to(ROOT)} ({len(text)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
