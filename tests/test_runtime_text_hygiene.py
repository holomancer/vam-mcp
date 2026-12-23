# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Text that users and agents read carries reasons, never internal reference numbers.

Every published tool description, annotation hint, schema text and the server instructions, plus
every message string in the hub's source, is run through the repository hygiene check's patterns
for internal ids, private record names and process labels.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from scripts import surface_snapshot as ss
from scripts.hygiene_check import _PATTERN_RULES

SRC = Path(__file__).resolve().parents[1] / "src" / "vam_mcp"


def _hits(text: str) -> list[str]:
    return [f"{rule}: {m.group(0)}" for rule, pat in _PATTERN_RULES if (m := pat.search(text))]


def _strings(value: Any, where: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, f"{where}/{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, f"{where}[{index}]")


def test_the_published_surface_names_no_internal_reference() -> None:
    bad = [f"{where}: {hit}" for where, text in _strings(ss.snapshot()) for hit in _hits(text)]
    assert not bad, "\n".join(bad)


def test_the_server_instructions_name_no_internal_reference() -> None:
    assert _hits(ss._instructions()) == []


def test_the_instructions_pin_the_audio_rule_and_who_gates_it() -> None:
    text = ss._instructions()
    assert "set ONLY through vam_core_audio_output" in text
    assert "can still change them" in text
    assert "the user's MCP client can gate on its own" in text


def _message_strings() -> Iterator[tuple[str, int, str]]:
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
            ):
                yield path.name, node.lineno, node.value


def test_no_message_string_in_the_hub_names_an_internal_reference() -> None:
    bad = [
        f"{name}:{line}: {hit}" for name, line, text in _message_strings() for hit in _hits(text)
    ]
    assert not bad, "\n".join(bad)


_CS_STRING = re.compile(r'@?"(?:[^"\\]|\\.)*"')


def test_no_string_in_the_bridge_names_an_internal_reference() -> None:
    root = Path(__file__).resolve().parents[1] / "bepinex"
    bad: list[str] = []
    for path in sorted(root.glob("*.cs")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("//"):
                continue
            for match in _CS_STRING.finditer(line):
                bad.extend(f"{path.name}:{number}: {hit}" for hit in _hits(match.group(0)))
    assert not bad, "\n".join(bad)
