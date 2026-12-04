# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One-off move for pre-launch spec 6a: cut every core tool out of core_tools.py into a record.

Each tool's ``CoreToolSpec(...)`` (its CORE_TOOLS entry) and ``ToolDefinition(...)`` (its entry in
core_tool_definitions) are SLICED out of the source by syntax-tree line range -- comments included,
so the design history in them moves with them -- and written, unchanged apart from indentation,
into one ``ToolRecord`` per tool in ``src/vam_mcp/tools/<area>.py``. core_tools.py then builds
CORE_TOOLS and core_tool_definitions() from the records, in the orders recorded here. Kept in the
repository so the review can re-run it against the pre-move source and compare.

Usage: python scripts/extract_tool_records.py      (rewrites core_tools.py and src/vam_mcp/tools/)
"""

from __future__ import annotations

import ast
import builtins
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "src" / "vam_mcp" / "core_tools.py"
TOOLS = REPO / "src" / "vam_mcp" / "tools"

#: Which file each tool's record goes in (grouped by what an agent uses it for).
AREAS: dict[str, tuple[str, ...]] = {
    "params": (
        "get_param",
        "set_param",
        "storable_json",
        "invoke_action",
        "batch_read",
        "describe_atom",
    ),
    "audio": ("audio_output", "audio_info"),
    "atoms": ("list_atoms", "add_atom", "set_atom_state", "command", "get_state", "vam_log"),
    "content": (
        "install_package",
        "find_morphs",
        "worn_items",
        "remove_all_worn",
        "wear_item",
        "mount_package",
        "apply_preset",
    ),
    "capture": (
        "camera",
        "camera_vr",
        "add_light_rig",
        "markers",
        "pixel_probe",
        "zoom_shot",
        "screenshot",
        "mesh_delta",
    ),
    "scene": (
        "diagnose_scene",
        "repair_scene",
        "scene_play",
        "scene_stop",
        "game_mode",
        "checkpoint",
        "save_scene",
        "save_look",
    ),
    "plugins": (
        "bindings",
        "invoke_binding",
        "list_plugins",
        "add_plugin",
        "remove_plugin",
        "reload_plugin",
        "press_button",
    ),
    "posing": (
        "link_controller",
        "motion",
        "list_body_parts",
        "joint_limits",
        "pose_snapshot",
        "pose_apply",
        "get_transform",
        "set_transform",
    ),
    "sampling": ("sample", "wait_until_stable", "wait_until", "watch_hold"),
    "ui": ("ui_tree", "ui_activate", "ui_close", "ui_scroll", "ui_click", "ui_set", "ui_file"),
}
#: Comments that pointed at a place in core_tools.py and would be wrong in a record file:
#: tool -> ((old text, new text), ...). Each must match exactly once.
COMMENT_FIXES: dict[str, tuple[tuple[str, str], ...]] = {
    "vam_core_save_scene": (("in `_PATH_SCOPED` below.", "in `_PATH_SCOPED` (core_tools.py)."),),
    "vam_core_ui_click": (
        ("every other non-audio_gated writer in this table", "every other non-audio_gated writer"),
    ),
}
AREA_DOCS = {
    "params": "Reading and writing storables, params and actions.",
    "audio": "Audio sources: reading their state, changing the output.",
    "atoms": "Atoms, VaM's own commands, its state and its log.",
    "content": "Installed content: packages, clothing and hair, morphs, presets.",
    "capture": "The camera, lights, markers, pixels and images.",
    "scene": "Scenes: saving, checking, repairing, and VaM's play/edit modes.",
    "plugins": "Plugins, their Keybindings commands, and scene buttons.",
    "posing": "Controllers, poses, links and scripted motion.",
    "sampling": "Watching a value over time.",
    "ui": "VaM's and plugins' UI panels, widgets and the file dialog.",
}


def _segment(lines: list[str], node: ast.expr) -> str:
    """A node's exact source: from its first line to its last column (no trailing comma)."""
    assert node.end_lineno is not None and node.end_col_offset is not None
    part = lines[node.lineno - 1 : node.end_lineno]
    part[-1] = part[-1][: node.end_col_offset]
    return "\n".join(part)


def _leading_comments(lines: list[str], first: int, floor: int) -> list[str]:
    """Comment lines directly above line `first` (1-based), not above `floor`."""
    out: list[str] = []
    n = first - 1
    while n > floor and lines[n - 1].strip().startswith("#"):
        out.insert(0, lines[n - 1])
        n -= 1
    return out


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def main() -> None:
    src = CORE.read_text(encoding="utf-8")
    lines = src.split("\n")
    tree = ast.parse(src)
    module_names: set[str] = set()
    origin: dict[str, str] = {}  # a name core_tools imports -> the module it comes from
    plain: set[str] = set()  # modules core_tools imports whole (`import json`)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                module_names |= _names(t)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module != "__future__":
            for a in node.names:
                module_names.add(a.asname or a.name)
                origin[a.asname or a.name] = node.module
        elif isinstance(node, ast.Import):
            for a in node.names:
                module_names.add((a.asname or a.name).split(".")[0])
                plain.add((a.asname or a.name).split(".")[0])

    # --- CORE_TOOLS: name -> (comments, CoreToolSpec source, used names) -------------------------
    specs: dict[str, tuple[list[str], str, set[str]]] = {}
    core_node = next(
        n
        for n in tree.body
        if isinstance(n, ast.AnnAssign)
        and isinstance(n.target, ast.Name)
        and n.target.id == "CORE_TOOLS"
    )
    if not isinstance(core_node.value, ast.Dict) or not core_node.value.keys:
        raise SystemExit(
            "core_tools.py is already split: CORE_TOOLS is not the hand-written table. Run this"
            " against the pre-move source (git checkout 651a92d -- src/vam_mcp/core_tools.py)."
        )
    floor = core_node.lineno
    for key, value in zip(core_node.value.keys, core_node.value.values, strict=True):
        assert isinstance(key, ast.Constant) and isinstance(value, ast.Call)
        name = key.value
        comments = _leading_comments(lines, key.lineno, floor)
        assert value.end_lineno is not None
        call = _segment(lines, value)
        call = call[call.index("CoreToolSpec(") :]
        specs[name] = (comments, call, _names(value))
        floor = value.end_lineno

    # --- core_tool_definitions(): name -> (comments, ToolDefinition source, used names) ----------
    defs: dict[str, tuple[list[str], str, set[str]]] = {}
    def_order: list[str] = []
    fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "core_tool_definitions"
    )
    ret = fn.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.List)
    floor = ret.lineno
    for el in ret.value.elts:
        assert isinstance(el, ast.Call) and el.end_lineno is not None
        name_kw = next(k for k in el.keywords if k.arg == "name")
        assert isinstance(name_kw.value, ast.Constant)
        name = name_kw.value.value
        comments = _leading_comments(lines, el.lineno, floor)
        defs[name] = (comments, _segment(lines, el), _names(el))
        def_order.append(name)
        floor = el.end_lineno

    placed = {f"vam_core_{t}" for ts in AREAS.values() for t in ts}
    assert placed == set(defs), (sorted(set(defs) - placed), sorted(placed - set(defs)))

    TOOLS.mkdir(exist_ok=True)
    written: list[Path] = []
    for area, tools in AREAS.items():
        used: set[str] = set()
        bodies: list[str] = []
        for short in tools:
            name = f"vam_core_{short}"
            d_comments, d_src, d_names = defs[name]
            used |= d_names
            # Spec and definition sit at their original depth, so moved comments keep their width.
            parts = [f"    # --- {name} " + "-" * max(3, 88 - len(name))]
            spec_arg = "None"
            if name in specs:
                s_comments, s_src, s_names = specs[name]
                used |= s_names
                parts += [textwrap.indent(textwrap.dedent(c), "    ") for c in s_comments]
                spec = textwrap.indent(textwrap.dedent(s_src), "    ").lstrip()
                parts.append(f"    spec = {spec}")
                spec_arg = "spec"
            parts += [textwrap.indent(textwrap.dedent(c), "    ") for c in d_comments]
            def_src = textwrap.indent(textwrap.dedent(d_src), "    ").lstrip()
            parts.append(f"    definition = {def_src}")
            parts.append(f"    out.append(ToolRecord({spec_arg}, definition))")
            body = "\n".join(parts)
            for old, new in COMMENT_FIXES.get(name, ()):
                assert body.count(old) == 1, (name, old)
                body = body.replace(old, new)
            bodies.append(body)
        names = sorted(n for n in used if n in module_names and not hasattr(builtins, n))
        by_module: dict[str, list[str]] = {}
        for n in names:
            if n not in plain:
                # Each name from where it is defined: core_tools does not re-export.
                by_module.setdefault(origin.get(n, "vam_mcp.core_tools"), []).append(n)
        imports = [f"    import {n}" for n in names if n in plain]
        for module, members in sorted(by_module.items()):
            imports.append(f"    from {module} import (")
            imports += [f"        {m}," for m in members]
            imports.append("    )")
        text = (
            "# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n"
            f'"""Core tool records: {AREA_DOCS[area]}\n\n'
            "One record per tool (pre-launch spec 6a): its dispatch spec and its published\n"
            "definition, moved verbatim from core_tools.py. Assembled by core_tools' loader.\n"
            '"""\n\n'
            "from __future__ import annotations\n\n"
            "from vam_mcp.tools.record import ToolRecord\n\n\n"
            "def records() -> list[ToolRecord]:\n"
            f'    """The {area} tools\' records, in this file\'s order."""\n'
            "    # Imported here, not at module level: core_tools imports this module while it\n"
            "    # is being built, and every name below already exists by then (its loader runs\n"
            "    # last). A module-level import would make importing this file first circular.\n"
            + "\n".join(imports)
            + "\n\n    out: list[ToolRecord] = []\n\n"
            + "\n\n".join(bodies)
            + "\n    return out\n"
        )
        path = TOOLS / f"{area}.py"
        path.write_bytes(text.encode("utf-8"))
        written.append(path)

    orders = (
        "# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0\n"
        '"""The published order of the core tools: the surface snapshot pins it."""\n\n'
        "from __future__ import annotations\n\n"
        "#: core_tool_definitions() order; CORE_TOOLS (the dispatch table) follows it too.\n"
        "PUBLISHED_ORDER: tuple[str, ...] = (\n"
        + "".join(f'    "{n}",\n' for n in def_order)
        + ")\n"
    )
    (TOOLS / "orders.py").write_bytes(orders.encode("utf-8"))

    # --- core_tools.py: the two hand-written tables become the loader's ---------------------------
    assert core_node.end_lineno is not None and fn.end_lineno is not None
    new_lines = list(lines)
    fn_doc_end = fn.body[0].end_lineno if isinstance(fn.body[0], ast.Expr) else fn.lineno
    assert fn_doc_end is not None
    new_lines[fn_doc_end : fn.end_lineno] = [
        "    from vam_mcp.tools import definitions",
        "",
        "    return definitions()",
    ]
    new_lines[core_node.lineno - 1 : core_node.end_lineno] = [
        "#: Every core tool's dispatch spec, by name: built from the per-tool records in",
        "#: src/vam_mcp/tools/ by the loader at the END of this module (pre-launch spec 6a).",
        "CORE_TOOLS: dict[str, CoreToolSpec] = {}",
    ]
    new_lines += [
        "",
        "",
        "# --- the loader: CORE_TOOLS from the per-tool records (pre-launch spec 6a) ----------",
        "# Last in the module: the records name the schemas, helpers and constants defined above.",
        "from vam_mcp.tools import specs as _record_specs  # noqa: E402",
        "",
        "CORE_TOOLS.update(_record_specs())",
        "",
    ]
    CORE.write_bytes("\n".join(new_lines).encode("utf-8"))  # LF on every OS
    written += [TOOLS / "orders.py", CORE]
    ruff = [sys.executable, "-m", "ruff"]
    subprocess.run([*ruff, "format", "--quiet", *map(str, written)], check=True)
    subprocess.run([*ruff, "check", "--fix", "--quiet", *map(str, written)], check=True)
    subprocess.run([*ruff, "format", "--quiet", *map(str, written)], check=True)
    print(f"moved {len(defs)} definitions and {len(specs)} specs into {len(AREAS)} record files")


if __name__ == "__main__":
    main()
