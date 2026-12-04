# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One-off move (2026-11-19, the owner's "hard to maintain, move"): cut every tool schema (input
`_*_SCHEMA`, output `_*_OUTPUT`) and the helpers they need out of core_tools.py into the record
module that publishes the tool; pieces several areas share go to tools/schema_parts.py.

AST spans, each with the comment block directly above it. Already applied: run it only against the
pre-move source (git checkout 9a8c755 -- src tests scripts). The review of the move found three
schema pieces this script's name patterns missed (`_audio_variant`, `_AUDIO_CONFIRM_PROP`,
`_AUTO_CHECKPOINT_ARG`); they were moved by hand, and tests/test_schema_homes.py now catches that
class.

Usage: python scripts/move_tool_schemas.py <repo>   (rewrites files in place; prints a report)
"""

from __future__ import annotations

import ast
import builtins
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(sys.argv[1])
SRC = ROOT / "src" / "vam_mcp"
CORE = SRC / "core_tools.py"
TOOLS = SRC / "tools"
RECORD_MODULES = [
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
]
PARTS = "schema_parts"
#: A schema more than one record module publishes lives with the module that owns the concept.
OWNER = {
    "_INVOKE_BINDING_SCHEMA": "plugins",
    "_UI_CLICK_SCHEMA": "ui",
    "_UI_SET_SCHEMA": "ui",
}
#: Never moved: logic (a schema only names it in a comment).
KEEP = {"_SCOPE_VALUES", "_validate_scope_and_atom"}

core_src = CORE.read_text(encoding="utf-8")
if "_ADD_ATOM_SCHEMA" not in core_src:
    raise SystemExit("core_tools.py is already split: run this against 9a8c755")
core_lines = core_src.splitlines(keepends=True)
core_tree = ast.parse(core_src)


def bound_names(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        return [node.name]
    return []


def loaded(node: ast.AST) -> set[str]:
    """Free names: loads minus names bound inside the node (comprehension targets, parameters)."""
    loads = {
        n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    local: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.comprehension):
            local |= {t.id for t in ast.walk(n.target) if isinstance(t, ast.Name)}
        elif isinstance(n, ast.arg):
            local.add(n.arg)
    return loads - local


# top-level nodes by name (a name bound twice keeps every node: _VEC3)
nodes: dict[str, list[ast.stmt]] = defaultdict(list)
for node in core_tree.body:
    for n in bound_names(node):
        nodes[n].append(node)

# core_tools' imports: name -> "from X import name" source module
core_imports: dict[str, str] = {}
for node in core_tree.body:
    if isinstance(node, ast.ImportFrom) and node.module and node.col_offset == 0:
        for a in node.names:
            core_imports[a.asname or a.name] = node.module

seeds = {n for n in nodes if re.fullmatch(r"_[A-Z0-9_]*SCHEMA", n)}
seeds |= {n for n in nodes if re.fullmatch(r"_?[A-Z0-9_]*_OUTPUT", n)}

# closure over top-level names the moved nodes load
moved: set[str] = set()
frontier = set(seeds)
while frontier:
    n = frontier.pop()
    if n in moved or n in KEEP:
        continue
    moved.add(n)
    for node in nodes[n]:
        for r in loaded(node):
            if r in nodes and r not in moved:
                frontier.add(r)

moved_nodes = {id(nd) for n in moved for nd in nodes[n]}

# what remaining core code still loads
core_remaining_loads: set[str] = set()
for node in core_tree.body:
    if id(node) not in moved_nodes:
        core_remaining_loads |= loaded(node)
core_needs = moved & core_remaining_loads

# users of each name in each record module (any occurrence outside the module's own text of it)
mod_text = {m: (TOOLS / f"{m}.py").read_text(encoding="utf-8") for m in RECORD_MODULES}


def users_in_modules(name: str) -> set[str]:
    pat = re.compile(r"\b" + re.escape(name) + r"\b")
    return {m for m, t in mod_text.items() if pat.search(t)}


# references between moved names
refs = {n: {r for nd in nodes[n] for r in loaded(nd)} & moved for n in moved}
referrers: dict[str, set[str]] = defaultdict(set)
for n, rs in refs.items():
    for r in rs:
        referrers[r].add(n)

home: dict[str, str] = {}
for n in sorted(moved):
    if n in OWNER:
        home[n] = OWNER[n]
        continue
    us = users_in_modules(n)
    if len(us) == 1 and n not in core_needs and (n in seeds):
        home[n] = us.pop()

# iterate: helpers / unused-by-modules names follow their referrers
for _ in range(20):
    changed = False
    for n in sorted(moved):
        if n in home:
            continue
        direct = users_in_modules(n)
        via = {home.get(r) for r in referrers[n]}
        if None in via:
            continue  # wait for referrers to resolve
        places = direct | via
        if n in core_needs or len(places) != 1:
            home[n] = PARTS
        else:
            home[n] = places.pop()
        changed = True
    if not changed:
        break
unresolved = moved - set(home)
assert not unresolved, unresolved

# free names of moved nodes not provided by moved set / builtins
need_import: dict[str, dict[str, set[str]]] = defaultdict(
    lambda: defaultdict(set)
)  # dest -> module -> names
problems = []
for n in moved:
    dest = home[n]
    for nd in nodes[n]:
        for r in loaded(nd):
            if r in moved:
                if home[r] != dest:
                    src_mod = f"vam_mcp.tools.{home[r]}"
                    need_import[dest][src_mod].add(r)
            elif r in core_imports:
                need_import[dest][core_imports[r]].add(r)
            elif hasattr(builtins, r):
                pass
            elif r in nodes:
                problems.append(f"{n} -> {r} (core top-level, kept)")
            else:
                problems.append(f"{n} -> {r} (unknown)")
    # annotations
    for nd in nodes[n]:
        if isinstance(nd, ast.AnnAssign):
            for r in loaded(nd.annotation):
                if r in core_imports:
                    need_import[dest][core_imports[r]].add(r)
if problems:
    print("PROBLEMS:", *sorted(set(problems)), sep="\n  ")
    sys.exit(1)

# cycle check between record modules
sib = {
    d: {m.rsplit(".", 1)[1] for m in mods if m.startswith("vam_mcp.tools.")} - {PARTS}
    for d, mods in need_import.items()
}
for d, ss in sib.items():
    for s in ss:
        assert d not in sib.get(s, set()), f"cycle {d} <-> {s}"
assert not sib.get(PARTS), f"schema_parts must be a leaf: {sib.get(PARTS)}"


# ---- cut spans (with attached comment lines) -------------------------------------------------
def span(nd: ast.stmt) -> tuple[int, int]:
    """0-based [start, end) line span including the comment block directly above."""
    start = nd.lineno - 1
    while start > 0 and core_lines[start - 1].lstrip().startswith("#"):
        start -= 1
    return start, nd.end_lineno  # type: ignore[return-value]


blocks: dict[str, list[tuple[int, str]]] = defaultdict(list)  # dest -> [(order, text)]
cut: set[int] = set()
seen_text: dict[str, str] = {}
for n in moved:
    for i, nd in enumerate(nodes[n]):
        s, e = span(nd)
        text = "".join(core_lines[s:e])
        cut.update(range(s, e))
        body = ast.dump(getattr(nd, "value", nd))
        if i > 0:  # a second binding (_VEC3): the same VALUE; keep the first (it is annotated)
            assert body == seen_text[n], f"{n} bound twice, differently"
            continue
        seen_text[n] = body
        blocks[home[n]].append((s, text))

new_core = [ln for i, ln in enumerate(core_lines) if i not in cut]
core_out = "".join(new_core)
core_out = re.sub(r"\n{4,}", "\n\n\n", core_out)

# core imports back what its remaining code needs
back: dict[str, set[str]] = defaultdict(set)
for n in core_needs:
    back[f"vam_mcp.tools.{home[n]}"].add(n)
if back:
    anchor = "from vam_mcp.tools import merges as _merges\n"
    assert core_out.count(anchor) == 1
    extra = "".join(f"from {m} import {', '.join(sorted(ns))}\n" for m, ns in sorted(back.items()))
    core_out = core_out.replace(anchor, anchor + extra, 1)
CORE.write_text(core_out, encoding="utf-8", newline="\n")


def import_lines(dest: str) -> str:
    out = []
    for m, ns in sorted(need_import[dest].items()):
        out.append(f"from {m} import (\n" + "".join(f"    {x},\n" for x in sorted(ns)) + ")\n")
    return "".join(out)


# ---- schema_parts ------------------------------------------------------------------------------
parts_doc = (
    "# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n"
    '"""Schema pieces more than one tool area shares, and the limits the executor also reads.\n\n'
    "A tool's own schema lives in its record module (src/vam_mcp/tools/<area>.py). This module is a\n"  # noqa: E501 (the text written, verbatim)
    "leaf: it imports nothing from core_tools or the record modules, so any of them can import it.\n"  # noqa: E501
    '"""\n\n'
    "from __future__ import annotations\n\n"
)
parts_body = "\n\n".join(t.rstrip("\n") + "\n" for _, t in sorted(blocks[PARTS]))
(TOOLS / f"{PARTS}.py").write_text(
    parts_doc + import_lines(PARTS) + "\n\n" + parts_body, encoding="utf-8", newline="\n"
)

# ---- record modules: drop moved names from the lazy core imports; add module-level imports -----
lazy_moves: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
for m in RECORD_MODULES:
    path = TOOLS / f"{m}.py"
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    edits = []
    for nd in ast.walk(tree):
        if isinstance(nd, ast.ImportFrom) and nd.module == "vam_mcp.core_tools":
            keep = [a for a in nd.names if a.name not in moved]
            for a in nd.names:
                if a.name in moved and home[a.name] != m:
                    lazy_moves[m][f"vam_mcp.tools.{home[a.name]}"].add(a.name)
            ind = " " * nd.col_offset
            if keep:
                new = (
                    f"{ind}from vam_mcp.core_tools import (\n"
                    + "".join(f"{ind}    {a.name},\n" for a in keep)
                    + f"{ind})\n"
                )
            else:
                new = ""
            edits.append((nd.lineno - 1, nd.end_lineno, new))
    for s, e, new in sorted(edits, reverse=True):
        lines[s:e] = [new] if new else []
    text = "".join(lines)
    for mod, ns in lazy_moves[m].items():
        need_import[m][mod] |= ns
    if blocks.get(m) or need_import.get(m):
        defs = "\n\n".join(t.rstrip("\n") + "\n" for _, t in sorted(blocks.get(m, [])))
        anchor = re.search(r"^def (records|two_call_records)\(", text, re.M)
        assert anchor, m
        head, tail = text[: anchor.start()], text[anchor.start() :]
        head = head.rstrip("\n") + "\n" + import_lines(m) + "\n\n" + defs + ("\n\n" if defs else "")
        text = head + tail
    path.write_text(text, encoding="utf-8", newline="\n")

# ---- tests and scripts: import moved names from their home --------------------------------------
others = [
    p
    for p in list((ROOT / "tests").rglob("*.py"))
    + list((ROOT / "scripts").rglob("*.py"))
    + [p for p in SRC.rglob("*.py") if p.parent != TOOLS and p != CORE]
]
for path in others:
    text = path.read_text(encoding="utf-8")
    if "core_tools" not in text:
        continue
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    edits = []
    for nd in ast.walk(tree):
        if isinstance(nd, ast.ImportFrom) and nd.module == "vam_mcp.core_tools":
            hit = [a for a in nd.names if a.name in moved]
            if not hit:
                continue
            keep = [a for a in nd.names if a.name not in moved]
            ind = " " * nd.col_offset
            out = []
            if keep:
                out.append(
                    f"{ind}from vam_mcp.core_tools import "
                    + ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in keep)
                    + "\n"
                )
            by: dict[str, list[str]] = defaultdict(list)
            for a in hit:
                by[f"vam_mcp.tools.{home[a.name]}"].append(
                    a.name + (f" as {a.asname}" if a.asname else "")
                )
            for mod, ns in sorted(by.items()):
                out.append(f"{ind}from {mod} import {', '.join(ns)}\n")
            edits.append((nd.lineno - 1, nd.end_lineno, "".join(out)))
    if edits:
        for s, e, new in sorted(edits, reverse=True):
            lines[s:e] = [new]
        path.write_text("".join(lines), encoding="utf-8", newline="\n")
        print("rewrote imports in", path.relative_to(ROOT).as_posix())

# attribute uses like core_tools._X / core._X of moved names
for path in others:
    text = path.read_text(encoding="utf-8")
    for n in moved:
        if re.search(r"\b(core_tools|core|ct)\." + re.escape(n) + r"\b", text):
            print("ATTRIBUTE USE (fix by hand):", path.relative_to(ROOT).as_posix(), n)

print("moved", len(moved), "names")
for dest in sorted(set(home.values())):
    print(f"  {dest}: {sorted(n for n in moved if home[n] == dest)}")
print("core imports back:", {k: sorted(v) for k, v in back.items()})
