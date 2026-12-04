# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One-off move for pre-launch spec 6a, Task 9 step 2c: the two-call ops become records.

The four irreversible preview/commit ops were declared in two places: their spec in
``core_tools.IRREVERSIBLE_OPS`` and the effect text both published tools use in
``router._IRREVERSIBLE_EFFECTS``. This moves each op's spec (with the comments above it) and its
effect onto one ``TwoCallRecord`` in its area file (load_scene, restore and overwrite_scene in
``tools/scene.py``; remove_atom in ``tools/atoms.py``), records their order in
``tools/orders.TWO_CALL_ORDER``, gives ``overwrite_scene`` its ``_PATH_SCOPED`` membership on its
record (it was the one member listed by hand), and makes core_tools and the router build both
tables from the records.

Kept in the repository for review: re-run it against 2b57e83 to reproduce the move (check out
core_tools.py, router.py, orders.py, atoms.py and scene.py from 2b57e83 first; not record.py or
__init__.py, which this step changed by hand).

Usage: python scripts/extract_two_call_records.py
"""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "src" / "vam_mcp" / "core_tools.py"
ROUTER = REPO / "src" / "vam_mcp" / "router.py"
TOOLS = REPO / "src" / "vam_mcp" / "tools"
AREA = {
    "vam_core_load_scene": "scene",
    "vam_core_remove_atom": "atoms",
    "vam_core_restore": "scene",
    "vam_core_overwrite_scene": "scene",
}
#: overwrite_scene's path-scope membership: a pointer (the rationale is the _PATH_SCOPED rule).
OVERWRITE_NOTE = (
    "# In _PATH_SCOPED: the rule above _PATH_SCOPED in core_tools.py says why an irreversible op",
    "# belongs there.",
)


def _assign(tree: ast.Module, name: str) -> ast.AnnAssign | ast.Assign:
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == name:
                return node
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == name:
                return node
    raise SystemExit(f"{name} not found: run this against 2b57e83")


def _segment(lines: list[str], node: ast.AST) -> str:
    assert node.end_lineno is not None and node.end_col_offset is not None
    part = lines[node.lineno - 1 : node.end_lineno]
    part[-1] = part[-1][: node.end_col_offset]
    part[0] = part[0][node.col_offset :]
    return "\n".join(part)


def _comments_before(lines: list[str], line: int, floor: int) -> list[str]:
    out: list[str] = []
    n = line - 1
    while n > floor and lines[n - 1].strip().startswith("#"):
        out.insert(0, lines[n - 1].strip())
        n -= 1
    return out


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def main() -> None:
    core_src = CORE.read_text(encoding="utf-8")
    core_lines = core_src.split("\n")
    core_tree = ast.parse(core_src)
    ops = _assign(core_tree, "IRREVERSIBLE_OPS")
    if not isinstance(ops.value, ast.Dict) or not ops.value.keys:
        raise SystemExit("core_tools.py is already split: run this against 2b57e83")
    router_src = ROUTER.read_text(encoding="utf-8")
    router_lines = router_src.split("\n")
    effects_node = _assign(ast.parse(router_src), "_IRREVERSIBLE_EFFECTS")
    assert isinstance(effects_node.value, ast.Dict)

    effects: dict[str, str] = {}
    for key, val in zip(effects_node.value.keys, effects_node.value.values, strict=True):
        assert isinstance(key, ast.Constant) and isinstance(key.value, str)
        # The value's own source (its exact columns: a one-line entry shares a line with its key).
        effects[key.value] = textwrap.dedent(_segment(router_lines, val))

    order: list[str] = []
    per_area: dict[str, list[str]] = {"scene": [], "atoms": []}
    used: dict[str, set[str]] = {"scene": set(), "atoms": set()}
    floor = ops.value.lineno
    for key, val in zip(ops.value.keys, ops.value.values, strict=True):
        assert isinstance(key, ast.Constant) and isinstance(val, ast.Call)
        name = key.value
        order.append(name)
        area = AREA[name]
        comments = _comments_before(core_lines, key.lineno, floor)
        assert val.end_lineno is not None
        floor = val.end_lineno
        wire = val.args[1]
        assert isinstance(wire, ast.Constant)
        spec_src = textwrap.indent(textwrap.dedent(_segment(core_lines, val)), "    ").lstrip()
        # Wrapped in parentheses: a multi-line effect is an implicit concatenation.
        effect = "\n".join(ln.strip() for ln in effects[wire.value].split("\n"))
        effect_src = "    effect = (\n" + textwrap.indent(effect, "        ") + "\n    )"
        parts = [f"    # --- {name} (two-call) " + "-" * max(3, 76 - len(name))]
        parts += [f"    {c}" for c in comments]
        parts.append(f"    spec = {spec_src}")
        parts.append(effect_src)
        if name == "vam_core_overwrite_scene":
            parts += [f"    {c}" for c in OVERWRITE_NOTE]
            parts.append(
                "    out.append(TwoCallRecord(spec, effect, tables=frozenset({PATH_SCOPED})))"
            )
        else:
            parts.append("    out.append(TwoCallRecord(spec, effect))")
        per_area[area].append("\n".join(parts))
        used[area] |= _names(val)
    assert set(order) == set(AREA), order

    core_names = {
        t.id
        for n in core_tree.body
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        for t in ([n.target] if isinstance(n, ast.AnnAssign) else n.targets)
        if isinstance(t, ast.Name)
    } | {n.name for n in core_tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
    written: list[Path] = []
    for area, bodies in per_area.items():
        path = TOOLS / f"{area}.py"
        text = path.read_text(encoding="utf-8")
        imported = sorted(n for n in used[area] if n in core_names)
        imports = (
            "    from vam_mcp.core_tools import (\n"
            + "".join(f"        {n},\n" for n in imported)
            + "    )\n"
        )
        func = (
            "\n\ndef two_call_records() -> list[TwoCallRecord]:\n"
            f'    """The {area} area\'s two-call (preview + commit) ops, in file order."""\n'
            "    # Imported here, not at module level, for the same reason as records() above.\n"
            + imports
            + "\n    out: list[TwoCallRecord] = []\n\n"
            + "\n\n".join(bodies)
            + "\n    return out\n"
        )
        text = text.rstrip("\n") + "\n" + func
        import_line = next(
            ln for ln in text.split("\n") if ln.startswith("from vam_mcp.tools.record import")
        )
        names = {n.strip() for n in import_line.split("import", 1)[1].split(",")}
        names |= {"TwoCallRecord"} | ({"PATH_SCOPED"} if area == "scene" else set())
        text = text.replace(
            import_line, "from vam_mcp.tools.record import " + ", ".join(sorted(names)), 1
        )
        path.write_bytes(text.encode("utf-8"))
        written.append(path)

    orders = TOOLS / "orders.py"
    text = orders.read_text(encoding="utf-8").rstrip("\n")
    text += (
        "\n\n#: The two-call ops, in the order the router publishes their previews and commits.\n"
        "TWO_CALL_ORDER: tuple[str, ...] = (\n" + "".join(f'    "{n}",\n' for n in order) + ")\n"
    )
    orders.write_bytes(text.encode("utf-8"))
    written.append(orders)

    # core_tools: the literal becomes the loader's; overwrite_scene leaves the hand-kept literal.
    assert ops.end_lineno is not None
    # The comment after the last entry is about the CLASS (what was weighed and left out of it):
    # it stays at the declaration.
    last = ops.value.values[-1]
    assert last.end_lineno is not None
    trailing = [
        "#: " + ln.strip()[1:].strip()
        for ln in core_lines[last.end_lineno : ops.end_lineno - 1]
        if ln.strip().startswith("#")
    ]
    new_core = list(core_lines)
    new_core[ops.lineno - 1 : ops.end_lineno] = [
        "#: Built at the END of this module from the two-call records (tools/scene.py, atoms.py).",
        "#: Unbound until then ON PURPOSE, like the per-tool tables.",
        "#:",
        *trailing,
        "IRREVERSIBLE_OPS: dict[str, IrreversibleOpSpec]",
    ]
    text = "\n".join(new_core)
    old_rule = (
        "#: ``vam_core_overwrite_scene`` is an IRREVERSIBLE op, not a ``CoreToolSpec``, and it is"
        " in here on\n#: purpose: the scope check is keyed on the TOOL NAME, and"
        " :meth:`CoreDispatcher._scope_path` is\n"
    )
    new_rule = (
        "#: ``vam_core_overwrite_scene`` is an IRREVERSIBLE op, not a ``CoreToolSpec``; its"
        " record\n"
        "#: declares this on purpose: the scope check is keyed on the TOOL NAME, and\n"
        "#: :meth:`CoreDispatcher._scope_path` is\n"
    )
    assert text.count(old_rule) == 1, "the _PATH_SCOPED rule"
    text = text.replace(old_rule, new_rule)
    old_lit = '_PATH_SCOPED = _record_table(PATH_SCOPED) | {"vam_core_overwrite_scene"}'
    assert text.count(old_lit) == 1
    text = text.replace(old_lit, "_PATH_SCOPED = _record_table(PATH_SCOPED)")
    old_note = (
        "# vam_core_overwrite_scene is a two-call op with no record yet (step 2c): listed here.\n"
    )
    assert text.count(old_note) == 1
    text = text.replace(old_note, "")
    text = text.rstrip("\n") + (
        "\nfrom vam_mcp.tools import irreversible_ops as _record_irreversible_ops  # noqa: E402\n"
        "\nIRREVERSIBLE_OPS = _record_irreversible_ops()\n"
    )
    CORE.write_bytes(text.encode("utf-8"))
    written.append(CORE)

    # router: the effect texts come from the records.
    assert effects_node.end_lineno is not None
    new_router = list(router_lines)
    first = effects_node.lineno - 1
    while new_router[first - 1].strip().startswith("#"):
        first -= 1  # the old comment above it (P0-3) is replaced by the one below
    new_router[first : effects_node.end_lineno] = [
        "#: P0-3: what each irreversible op DESTROYS, stated identically on its preview and its",
        "#: commit so an agent knows exactly what it is confirming. Keyed by wire op; built from",
        "#: the two-call records (tools/scene.py, atoms.py), where each op's spec and effect are",
        "#: declared together.",
        "_IRREVERSIBLE_EFFECTS: dict[str, str] = _two_call_effects()",
    ]
    text = "\n".join(new_router)
    anchor = "from vam_mcp.core_tools import ("
    assert text.count(anchor) == 1
    text = text.replace(
        anchor, "from vam_mcp.tools import two_call_effects as _two_call_effects\n" + anchor
    )
    ROUTER.write_bytes(text.encode("utf-8"))
    written.append(ROUTER)

    ruff = [sys.executable, "-m", "ruff"]
    subprocess.run([*ruff, "format", "--quiet", *map(str, written)], check=True)
    subprocess.run([*ruff, "check", "--fix", "--quiet", *map(str, written)], check=True)
    subprocess.run([*ruff, "format", "--quiet", *map(str, written)], check=True)
    print(f"moved {len(order)} two-call ops onto records ({', '.join(order)})")


if __name__ == "__main__":
    main()
