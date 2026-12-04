# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Where a sweep anchor lands: the function, method, class or table it sits in.

A mutation sweep's `find` can still match exactly once after a refactor while landing in
DIFFERENT code (2026-11-15: ui-session-panel's refusal anchor had drifted onto an unrelated
block). Each mutation may record `within`, the header it was written for; tests/
test_sweep_anchors.py checks the anchor still lands under it, so drift fails offline instead of
only when someone re-runs the sweep.

Python uses `ast`: the INNERMOST def/class whose lines contain the anchor (code after a closure
belongs to the outer function), and at module level the assignment it sits in (`CORE_TOOLS`), so a
1,850-line table is not credited to the helper defined above it. C# uses a line scan for the
nearest method/type header at or above the anchor's first line (no C# parser in the stdlib);
ternary continuations (`? Name(`) are calls, not headers. Other files get "<file>": no drift
protection there.

    python scripts/sweep_context.py --write    # fill `within` where missing, from today's code
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_CS_MODIFIERS = (
    r"(?:(?:public|private|internal|protected|static|override|virtual|sealed|abstract|async|"
    r"unsafe|extern|partial|new|readonly)\s+)*"
)
_CS_TYPE = re.compile(r"^\s*" + _CS_MODIFIERS + r"(?:class|struct|interface|enum)\s+(\w+)")
#: A return type may carry generic arguments with spaces ("Dictionary<int, Component>"), and the
#: method may be generic itself ("AddPlainWidgets<T>(").
_CS_METHOD = re.compile(
    r"^\s*" + _CS_MODIFIERS + r"[\w.]+(?:<[^()]*?>)?(?:\[\])?\??\s+(\w+)\s*(?:<[^()]*?>)?\s*\("
)
#: A C# line starting with one of these is a statement, never a member header.
_CS_STATEMENTS = frozenset(
    "if else for foreach while switch return using catch lock new var throw case do try yield "
    "await base this goto break continue default fixed checked unchecked".split()
)


def header_name(line: str) -> str | None:
    """The C# method/type a line declares, or None if it declares none.

    A continuation line ("? Name(...)", ": Base(...)", "+ x") or an assignment never matches:
    the type pattern cannot start with an operator, and the name must be followed by '('.
    """
    stripped = line.strip()
    first = re.split(r"[\s(]", stripped, maxsplit=1)[0] if stripped else ""
    # "return Make(" / "throw Fail(" split over lines would otherwise read as type + name + '('.
    if not stripped or first in _CS_STATEMENTS or stripped.startswith("//"):
        return None
    m = _CS_TYPE.match(line)
    if m:
        return m.group(1)
    m = _CS_METHOD.match(line)
    # A trailing ';' is a declaration without a body (an interface or extern method).
    if m and not stripped.endswith(";"):
        return m.group(1)
    return None


def _python_scope(text: str, line: int) -> str:
    """The innermost def/class containing `line`; at module level, the assignment it sits in."""
    tree = ast.parse(text)
    best: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            end = node.end_lineno or node.lineno
            if start <= line <= end and (best is None or node.lineno > best.lineno):
                best = node
    if best is not None:
        return best.name
    for stmt in tree.body:
        if stmt.lineno <= line <= (stmt.end_lineno or stmt.lineno):
            targets = (
                stmt.targets if isinstance(stmt, ast.Assign)
                else [stmt.target] if isinstance(stmt, ast.AnnAssign)
                else []
            )  # fmt: skip
            for target in targets:
                if isinstance(target, ast.Name):
                    return target.id
    return "<module>"


def enclosing(path: Path, offset: int) -> str:
    """Where `offset` sits in `path` (see the module docstring); '<module>' if nowhere named,
    '<file>' if the file is neither Python nor C#."""
    suffix = path.suffix.lower()
    if suffix not in (".py", ".cs"):
        return "<file>"
    text = path.read_text(encoding="utf-8")
    if suffix == ".py":
        return _python_scope(text, text.count("\n", 0, offset) + 1)
    # Up to the END of the anchor's first line, so an anchor starting on a header is under it.
    line_end = text.find("\n", offset)
    head = text[: len(text) if line_end < 0 else line_end]
    for line in reversed(head.splitlines()):
        name = header_name(line)
        if name is not None:
            return name
    return "<module>"


def write_missing(root: Path = ROOT) -> int:
    """Record `within` for every mutation that lacks it, from where its anchor lands today."""
    added = 0
    for sweep in sorted((root / "sweeps").glob("*.json")):
        spec = json.loads(sweep.read_text(encoding="utf-8"))
        changed = False
        for m in spec.get("mutations", []):
            if "within" in m:
                continue
            target = root / m["file"]
            text = target.read_text(encoding="utf-8")
            if text.count(m["find"]) != 1:
                raise SystemExit(f"{sweep.name}: '{m['name']}' anchor does not match once")
            m["within"] = enclosing(target, text.index(m["find"]))
            added += 1
            changed = True
        if changed:
            sweep.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8", newline="\n")
    return added


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="fill missing `within` fields")
    args = ap.parse_args(argv)
    if args.write:
        print(f"recorded `within` for {write_missing()} mutation(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
