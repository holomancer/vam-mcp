# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The schema move (owner decision 2026-11-19, Task 9's deferred item): a tool's input schema lives
with its record in src/vam_mcp/tools/<area>.py, not in core_tools.py, so reading one tool means
reading one file. The published surface is unchanged (tests/fixtures/surface-snapshot.json)."""

from __future__ import annotations

import ast
import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "src" / "vam_mcp" / "core_tools.py"
RECORD_MODULES = (
    "atoms",
    "audio",
    "capture",
    "content",
    "params",
    "plugins",
    "posing",
    "sampling",
    "scene",
    "ui",
)


def _top_level_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_core_tools_defines_no_input_schema() -> None:
    # Whole schemas AND fragments (`_*_ARG`, `_*_PROP`, `_*_PROPS`): a fragment left behind is a
    # piece of some tool's schema that still has to be read in core_tools (review of the move).
    pattern = r"_[A-Z0-9_]*(SCHEMA|_ARG|_PROPS?)"
    schemas = sorted(n for n in _top_level_names(CORE) if re.fullmatch(pattern, n))
    assert schemas == [], f"schemas or schema fragments still defined in core_tools.py: {schemas}"


def test_core_tools_defines_no_output_schema() -> None:
    outputs = sorted(n for n in _top_level_names(CORE) if re.fullmatch(r"_?[A-Z0-9_]*_OUTPUT", n))
    assert outputs == [], f"output schemas still defined in core_tools.py: {outputs}"


def _published_schemas(name: str) -> list[tuple[str, object]]:
    """Every schema object a record module publishes: input, output and two-call arguments."""
    module = importlib.import_module(f"vam_mcp.tools.{name}")
    out: list[tuple[str, object]] = []
    for rec in module.records():
        d = rec.definition
        out.append((f"{d.name} input", d.input_schema))
        if d.output_schema is not None:
            out.append((f"{d.name} output", d.output_schema))
    for two in getattr(module, "two_call_records", list)():
        out += [(f"{two.spec.mcp_name} {k}", v) for k, v in two.spec.arg_schema.items()]
    return out


def test_no_published_schema_is_owned_by_core_tools() -> None:
    import vam_mcp.core_tools as core

    owned = {id(v) for v in vars(core).values() if isinstance(v, dict)}
    for name in RECORD_MODULES:
        for what, schema in _published_schemas(name):
            assert id(schema) not in owned, f"{what} is a core_tools object"


#: core_tools LOGIC a record may still call. Anything else a record imports from core_tools must
#: not be a dict (a schema) or a function (a schema builder, like the old `_audio_variant`).
_CORE_LOGIC_A_RECORD_MAY_CALL = frozenset({"_motion_target"})


@pytest.mark.parametrize("name", RECORD_MODULES)
def test_a_record_takes_no_schema_or_schema_builder_from_core_tools(name: str) -> None:
    import vam_mcp.core_tools as core

    tree = ast.parse((ROOT / "src" / "vam_mcp" / "tools" / f"{name}.py").read_text("utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "vam_mcp.core_tools":
            for alias in node.names:
                obj = getattr(core, alias.name)
                if alias.name in _CORE_LOGIC_A_RECORD_MAY_CALL:
                    continue
                assert not isinstance(obj, dict), f"{name}: {alias.name} is a schema in core_tools"
                assert isinstance(obj, type) or not callable(obj), (
                    f"{name}: {alias.name} is a function in core_tools (a schema builder?)"
                )


@pytest.mark.parametrize("name", [*RECORD_MODULES, "schema_parts"])
def test_each_record_module_imports_on_its_own(name: str) -> None:
    # A cycle can hide when the package is imported in the usual order; import each one first.
    # ...and build its records, which runs the lazy imports too.
    code = f"import vam_mcp.tools.{name} as m; getattr(m, 'records', list)()"
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")},
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]


def test_schema_parts_is_a_leaf() -> None:
    # It imports nothing from vam_mcp, so no cycle can form through it (comments may still name
    # core_tools; only the imports count).
    tree = ast.parse((ROOT / "src" / "vam_mcp" / "tools" / "schema_parts.py").read_text("utf-8"))
    imported = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)] + [
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    ]
    assert [m for m in imported if m.startswith("vam_mcp")] == []


def test_every_scope_enum_is_the_one_vocabulary() -> None:
    import vam_mcp.core_tools as core
    from vam_mcp.tools.plugins import _PLUGIN_SCOPE_PROP
    from vam_mcp.tools.schema_parts import _STORABLE_SCOPE_PROP, SCOPE_VALUES

    assert _PLUGIN_SCOPE_PROP["enum"] == _STORABLE_SCOPE_PROP["enum"] == list(SCOPE_VALUES)
    assert core._SCOPE_VALUES == frozenset(SCOPE_VALUES)
