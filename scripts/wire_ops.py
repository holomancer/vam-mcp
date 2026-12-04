# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Read the wire ops on both sides of the hub <-> plugin link from SOURCE (P0-6, P2-3 gate).

The PLUGIN side comes from the bridge's op registry in `bepinex/OpRegistry.cs` (each op's name and
batch flag) and the VPB adapter's own switch in `bepinex/VpbTagOps.cs`; the HUB side from the
tool table (`wire_tool`) plus an AST scan of `src/vam_mcp` for every literal op name passed to
`transport.call(...)` or assigned to `wire_tool`. Used by tests/test_wire_parity.py and by
scripts/surface_snapshot.py (it lived in the test until the snapshot needed it too).
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SRC = ROOT / "src" / "vam_mcp"
VPB_OPS = ROOT / "bepinex" / "VpbTagOps.cs"
REGISTRY = ROOT / "bepinex" / "OpRegistry.cs"


#: `new Op("name", batchable, handler)` -- one entry of the bridge's op registry.
#: `new Op("name", batchable, handler)` -- one entry of the bridge's op registry, however it is
#: wrapped across lines.
_OP_ENTRY = re.compile(r'new Op\(\s*"([^"]+)",\s*(true|false)\s*,')


def _registry() -> list[tuple[str, bool]]:
    """The bridge's op registry (`bepinex/OpRegistry.cs`): (wire name, batchable), in order."""
    text = REGISTRY.read_text(encoding="utf-8")
    found = [(name, flag == "true") for name, flag in _OP_ENTRY.findall(text)]
    # Every entry must be read: a shape this pattern misses would silently drop an op.
    assert len(found) == text.count("new Op("), "an op registry entry this reader cannot parse"
    return found


def plugin_ops() -> set[str]:
    ops = {name for name, _ in _registry()}
    vpb = VPB_OPS.read_text(encoding="utf-8")
    prefix = re.search(r'VpbToolPrefix\s*=\s*"([^"]+)"', vpb)
    assert prefix is not None
    # VpbTagDispatch strips the prefix and admits exactly the names in its `op != "..."` guard.
    start = vpb.index("JSONNode VpbTagDispatch(")
    guard = vpb[start : vpb.index("VpbTagBinding b", start)]
    vpb_ops = set(re.findall(r'op != "([^"]+)"', guard))
    return ops | {prefix.group(1) + c for c in vpb_ops}


def _literal_ops_in_source() -> set[str]:
    """Every string literal the hub passes as a wire op name, found by walking the AST."""
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                # `transport.call("op", ...)` and a passed-in `call("op", ...)` (content_verify).
                is_call = (isinstance(func, ast.Attribute) and func.attr == "call") or (
                    isinstance(func, ast.Name) and func.id == "call"
                )
                if is_call and node.args and isinstance(node.args[0], ast.Constant):
                    if isinstance(node.args[0].value, str):
                        found.add(node.args[0].value)
                for kw in node.keywords:
                    if kw.arg == "wire_tool" and isinstance(kw.value, ast.Constant):
                        if isinstance(kw.value.value, str):
                            found.add(kw.value.value)
            elif isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if "wire_tool" in names and isinstance(node.value, ast.Constant):
                    if isinstance(node.value.value, str):
                        found.add(node.value.value)
    return found


def hub_ops() -> set[str]:
    from vam_mcp import vpb_adapter
    from vam_mcp.core_tools import CORE_TOOLS, IRREVERSIBLE_OPS
    from vam_mcp.models import ProviderKind, namespace_prefix

    ops = {spec.wire_tool for spec in CORE_TOOLS.values()}
    ops |= {s.wire_tool for s in IRREVERSIBLE_OPS.values()}
    # An adapter tool travels under its QUALIFIED name; the plugin strips the prefix itself.
    # Task 10 step 10: the published tools are two merged ones; each mode is SENT as its old op.
    assert namespace_prefix(ProviderKind.ADAPTER, vpb_adapter.PROVIDER_ID) == "vam_adapter_vpb_"
    ops |= vpb_adapter.wire_ops()
    return ops | _literal_ops_in_source()


def batchable_ops() -> list[str]:
    """The ops the bridge lets a `batch` frame carry (registry entries flagged batchable), in
    declared order."""
    return [name for name, batchable in _registry() if batchable]
