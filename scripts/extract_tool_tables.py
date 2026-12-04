# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One-off move for pre-launch spec 6a, Task 9 step 2b: per-tool table memberships into the records.

Six hand-kept tables in core_tools.py list core tools by name. This moves each membership onto the
tool's record (`ToolRecord.tables`, and `ToolRecord.batch_excluded` for the batch exclusion with
its published reason), together with the comment that stood beside the member in the table, and
makes core_tools build the tables from the records at the end of the module. Each table's own
rule (its header comment) stays where it was, above a bare annotation.

`vam_core_overwrite_scene` is an irreversible op with no record yet (step 2c); its `_PATH_SCOPED`
membership stays an explicit literal until then.

Kept in the repository for review: re-run it against bc2c9d1 to reproduce the move.

Usage: python scripts/extract_tool_tables.py
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "src" / "vam_mcp" / "core_tools.py"
TOOLS = REPO / "src" / "vam_mcp" / "tools"

#: core_tools table -> (record table constant, how the loader builds it)
TABLES: dict[str, tuple[str, str]] = {
    "_PATH_SCOPED": ("PATH_SCOPED", "set"),
    "_CAPTURE_PATH_TOOLS": ("CAPTURE_PATH", "set"),
    "_CONTENT_SCOPED": ("CONTENT_SCOPED", "set"),
    "_SCOPE_CAPABLE_TOOLS": ("SCOPE_CAPABLE", "set"),
    "_POINT_LIST_TOOLS": ("POINT_LIST", "tuple"),
    "_BATCH_READ_EXCLUDED": ("", "reasons"),
}
#: Members with no record yet (step 2c), kept as literals: table -> names.
NO_RECORD = {"_PATH_SCOPED": ("vam_core_overwrite_scene",)}
#: A comment above a GROUP of members moves with the first; the others get a pointer to it.
EXTRA_NOTES: dict[str, tuple[str, ...]] = {
    "vam_core_invoke_binding": (
        "# In _SCOPE_CAPABLE_TOOLS: with vam_core_bindings (P4-29; see its record above).",
    ),
    "vam_core_add_plugin": (
        "# In _SCOPE_CAPABLE_TOOLS: the plugin-management trio (see vam_core_list_plugins).",
    ),
    "vam_core_remove_plugin": (
        "# In _SCOPE_CAPABLE_TOOLS: the plugin-management trio (see vam_core_list_plugins).",
    ),
}
#: Pointers that named a place the move changed: (file, old, new), each matching exactly once.
POST_FIXES: tuple[tuple[str, str, str], ...] = (
    (
        "plugins.py",
        "# P4-29: EXACTLY the get_transform case above.",
        "# P4-29: EXACTLY the get_transform case.",
    ),
    (
        "ui.py",
        "# Task 9: both are OpClass.READ / writes=False at the HUB",
        "# Task 9: ui_* are OpClass.READ / writes=False at the HUB",
    ),
    (
        "scene.py",
        "why it is in `_PATH_SCOPED` (core_tools.py).",
        "why its record declares PATH_SCOPED.",
    ),
    (
        "core_tools.py",
        "This entry remains the OUTER layer",
        "Its entry remains the OUTER layer",
    ),
    (
        "core_tools.py",
        "#: So the read is excluded HERE, with the reason,",
        "#: So the read is excluded hub-side, with the reason,",
    ),
)


def _post_fix(path: Path, text: str) -> str:
    for name, old, new in POST_FIXES:
        if name == path.name:
            assert text.count(old) == 1, (name, old)
            text = text.replace(old, new)
    return text


def _segment(lines: list[str], node: ast.AST) -> str:
    assert node.end_lineno is not None and node.end_col_offset is not None
    part = lines[node.lineno - 1 : node.end_lineno]
    part[-1] = part[-1][: node.end_col_offset]
    part[0] = part[0][node.col_offset :]
    return "\n".join(part)


def _comments_before(lines: list[str], line: int, floor: int) -> list[str]:
    """Comment lines directly above 1-based `line`, down to (not including) line `floor`, each
    at its original width (it moves from 8 spaces deep to 4, so it only gets shorter)."""
    out: list[str] = []
    n = line - 1
    while n > floor and lines[n - 1].strip().startswith("#"):
        out.insert(0, lines[n - 1].strip())
        n -= 1
    return out


def _block(table: str, comments: list[str]) -> list[str]:
    """A moved comment block, headed by the table it explains a membership of."""
    return [f"# In {table}:", *comments] if comments else []


def _inline_comment(lines: list[str], node: ast.AST) -> list[str]:
    assert node.end_lineno is not None and node.end_col_offset is not None
    rest = lines[node.end_lineno - 1][node.end_col_offset :]
    m = re.search(r"#.*$", rest)
    return [m.group(0).strip()] if m else []


def _table_nodes(tree: ast.Module) -> dict[str, ast.stmt]:
    found: dict[str, ast.stmt] = {}
    for node in tree.body:
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            target = node.targets[0].id
        if target in TABLES:
            found[target] = node
    return found


def _elements(value: ast.expr) -> list[ast.expr]:
    if isinstance(value, ast.Call):  # frozenset({...}) / frozenset(...)
        value = value.args[0]
    if isinstance(value, (ast.Set, ast.Tuple, ast.List)):
        return list(value.elts)
    raise AssertionError(f"unexpected table shape: {ast.dump(value)[:80]}")


def main() -> None:
    src = CORE.read_text(encoding="utf-8")
    lines = src.split("\n")
    tree = ast.parse(src)
    nodes = _table_nodes(tree)
    split = any(
        isinstance(n, ast.AnnAssign)
        and n.value is None
        and isinstance(n.target, ast.Name)
        and n.target.id in TABLES
        for n in tree.body
    )
    if split or set(nodes) != set(TABLES):
        raise SystemExit(
            "core_tools.py is already split (its tables come from the records): run this against"
            " bc2c9d1: git checkout bc2c9d1 -- src/vam_mcp/core_tools.py and every"
            " src/vam_mcp/tools/<area>.py (not record.py or __init__.py, which this step changed)."
        )

    # tool -> {"tables": [CONST...], "comments": [...], "reason": source | None}
    member: dict[str, dict[str, list[str]]] = {}
    for table, node in nodes.items():
        const, kind = TABLES[table]
        value = node.value
        assert value is not None
        if kind == "reasons":
            assert isinstance(value, ast.Dict)
            floor = value.lineno
            for key, val in zip(value.keys, value.values, strict=True):
                assert isinstance(key, ast.Constant) and isinstance(key.value, str)
                entry = member.setdefault(key.value, {"tables": [], "comments": [], "reason": []})
                comments = _comments_before(lines, key.lineno, floor)
                entry["comments"] += _block(table, comments)
                # The reason's own source lines, at their original depth (8 spaces).
                assert val.end_lineno is not None
                entry["reason"] = lines[val.lineno - 1 : val.end_lineno]
                assert val.end_lineno is not None
                floor = val.end_lineno
            continue
        floor = value.lineno
        for el in _elements(value):
            assert isinstance(el, ast.Constant) and isinstance(el.value, str)
            name = el.value
            assert el.end_lineno is not None
            if name in NO_RECORD.get(table, ()):
                floor = el.end_lineno
                continue
            entry = member.setdefault(name, {"tables": [], "comments": [], "reason": []})
            entry["tables"].append(const)
            moved = _comments_before(lines, el.lineno, floor) + _inline_comment(lines, el)
            entry["comments"] += _block(table, moved)
            floor = el.end_lineno

    # --- the record files --------------------------------------------------------------------
    written: list[Path] = []
    placed: set[str] = set()
    for path in sorted(TOOLS.glob("*.py")):
        if path.stem in {"__init__", "record", "orders"}:
            continue
        text = path.read_text(encoding="utf-8")
        used: set[str] = set()
        for name, entry in member.items():
            header = f"    # --- {name} "
            if header not in text:
                continue
            at = text.index(header)
            app = re.compile(r"    out\.append\(ToolRecord\((spec|None), definition\)\)\n")
            m = app.search(text, at)
            assert m is not None, name
            args = [m.group(1), "definition"]
            if entry["tables"]:
                consts = sorted(entry["tables"])
                used |= set(consts)
                args.append("tables=frozenset({" + ", ".join(consts) + "})")
            reason = ""
            if entry["reason"]:
                # Bound to a local first, so the published text keeps its original depth.
                body = "\n".join(entry["reason"]).rstrip()
                reason = "    batch_excluded = (\n" + body + "\n    )\n"
                args.append("batch_excluded=batch_excluded")
            notes = [*entry["comments"], *EXTRA_NOTES.get(name, ())]
            comments = "".join(f"    {c}\n" for c in notes)
            new = comments + reason + "    out.append(ToolRecord(" + ", ".join(args) + "))\n"
            text = text[: m.start()] + new + text[m.end() :]
            placed.add(name)
        if used:
            old = "from vam_mcp.tools.record import ToolRecord\n"
            assert text.count(old) == 1, path
            names = ", ".join(sorted(used | {"ToolRecord"}))
            text = text.replace(old, f"from vam_mcp.tools.record import {names}\n")
        path.write_bytes(_post_fix(path, text).encode("utf-8"))
        written.append(path)
    missing = set(member) - placed
    assert not missing, f"no record for {sorted(missing)}"

    # --- core_tools.py: the tables become the loader's ---------------------------------------
    new_lines = list(lines)
    for table, node in sorted(nodes.items(), key=lambda kv: -kv[1].lineno):
        assert node.end_lineno is not None
        kind = TABLES[table][1]
        annotation = {
            "set": "frozenset[str]",
            "tuple": "tuple[str, ...]",
            "reasons": "dict[str, str]",
        }[kind]
        new_lines[node.lineno - 1 : node.end_lineno] = [
            "#: Built at the END of this module from the records (tools/<area>.py),",
            f"#: `{TABLES[table][0] or 'batch_excluded'}`. Unbound until then ON PURPOSE: a read"
            " before the",
            "#: records are loaded raises NameError, where an empty table would silently drop the",
            "#: guard.",
            f"{table}: {annotation}",
        ]
    loader = [
        "",
        "# --- the per-tool tables, from the records (Task 9 step 2b) ----------------------------",
        "# Each table's rule is documented where it is declared above; each MEMBERSHIP is on",
        "# the tool's own record, with its reason.",
        "from vam_mcp.tools import batch_excluded as _record_batch_excluded  # noqa: E402",
        "from vam_mcp.tools import table as _record_table  # noqa: E402",
        "from vam_mcp.tools import table_in_order as _record_table_in_order  # noqa: E402",
        "from vam_mcp.tools.record import (  # noqa: E402",
        "    CAPTURE_PATH,",
        "    CONTENT_SCOPED,",
        "    PATH_SCOPED,",
        "    POINT_LIST,",
        "    SCOPE_CAPABLE,",
        ")",
        "",
        "# vam_core_overwrite_scene is a two-call op with no record yet (step 2c): listed here.",
        '_PATH_SCOPED = _record_table(PATH_SCOPED) | {"vam_core_overwrite_scene"}',
        "_CAPTURE_PATH_TOOLS = _record_table(CAPTURE_PATH)",
        "_CONTENT_SCOPED = _record_table(CONTENT_SCOPED)",
        "_SCOPE_CAPABLE_TOOLS = _record_table(SCOPE_CAPABLE)",
        "_POINT_LIST_TOOLS = _record_table_in_order(POINT_LIST)",
        "_BATCH_READ_EXCLUDED = _record_batch_excluded()",
        "",
    ]
    while new_lines and new_lines[-1] == "":
        new_lines.pop()
    new_lines += loader
    CORE.write_bytes(_post_fix(CORE, "\n".join(new_lines)).encode("utf-8"))
    written.append(CORE)

    ruff = [sys.executable, "-m", "ruff"]
    subprocess.run([*ruff, "format", "--quiet", *map(str, written)], check=True)
    subprocess.run([*ruff, "check", "--fix", "--quiet", *map(str, written)], check=True)
    subprocess.run([*ruff, "format", "--quiet", *map(str, written)], check=True)
    print(
        f"moved {sum(len(e['tables']) for e in member.values())} memberships and "
        f"{sum(1 for e in member.values() if e['reason'])} batch exclusions onto "
        f"{len(member)} records"
    )


if __name__ == "__main__":
    main()
