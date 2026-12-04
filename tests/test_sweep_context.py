# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The enclosing function/method of a sweep anchor -- so drift is caught offline.

An anchor can still match exactly once after a refactor while landing in DIFFERENT code
(2026-11-15, ui-session-panel). Each mutation records the function it was written for
(`within`); test_sweep_anchors checks the anchor still lands there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import sweep_context as sc

PY = """\
import os

LIMIT = 3


def outer(a):
    x = 1

    async def inner(b):
        return b + 1

    return x


class Box:
    def method(self) -> int:
        return 7


def helper():
    return 0


TABLE = {
    "a": 1,
}
"""

CS = """\
namespace VamMcp
{
    public partial class VamMcpBridge
    {
        static readonly int Limit = 3;

        JSONNode SetParam(JSONNode args)
        {
            if (args == null) return null;
            return Ok();
        }

        internal static bool IsPackageHead(string head)
        {
            foreach (string s in head.Split('.')) if (s.Length == 0) return false;
            return true;
        }

        string Pick(bool flag)
        {
            string chosen = flag
                ? UiFileRelativeTo(a, b)
                : UiFileFileName(a);
            return chosen;
        }

        void AddPlainWidgets<T>(IEnumerable<T> found) where T : Component
        {
            int added = 0;
        }

        Dictionary<int, Component> SnapshotUi(int limit)
        {
            var map = new Dictionary<int, Component>();
        }
    }
}
"""


@pytest.mark.parametrize(
    ("needle", "expected"),
    [
        ("x = 1", "outer"),
        ("return b + 1", "inner"),
        # Review I1: the TRUE enclosing scope (ast), not the nearest header above -- code after a
        # closure belongs to the outer function.
        ("return x", "outer"),
        ("return 7", "method"),
        # Module level: the assignment the anchor sits in, not a function that happens to precede.
        ("LIMIT = 3", "LIMIT"),
        ('"a": 1', "TABLE"),
        ("def helper", "helper"),  # an anchor STARTING on a header belongs to that header
        ("import os", "<module>"),
    ],
)
def test_python_enclosing(tmp_path: Path, needle: str, expected: str) -> None:
    f = tmp_path / "m.py"
    f.write_text(PY, encoding="utf-8")
    assert sc.enclosing(f, PY.index(needle)) == expected


@pytest.mark.parametrize(
    ("needle", "expected"),
    [
        ("if (args == null)", "SetParam"),
        ("return Ok();", "SetParam"),
        ("if (s.Length == 0)", "IsPackageHead"),
        ("static readonly int Limit", "VamMcpBridge"),
        # Review M2: a ternary continuation line "? Name(" is a call, not a header.
        ("return chosen;", "Pick"),
        # Review M3: a generic method, and a return type with a space inside its generic args.
        ("int added = 0;", "AddPlainWidgets"),
        ("var map = new Dictionary", "SnapshotUi"),
        ("string Pick(bool flag)", "Pick"),  # an anchor starting on its header belongs to it
    ],
)
def test_csharp_enclosing(tmp_path: Path, needle: str, expected: str) -> None:
    f = tmp_path / "m.cs"
    f.write_text(CS, encoding="utf-8")
    assert sc.enclosing(f, CS.index(needle)) == expected


def test_csharp_control_statements_are_not_headers() -> None:
    statements = (
        "if (x)",
        "foreach (var a in b)",
        "return Foo(x);",
        "var y = Make(z);",
        "using (var w = new W())",
        "catch (Exception e)",
        "lock (gate)",
        # Sweep survivors: lines that ONLY the statement filter / the ';' rule refuse.
        "return MakeResult(",  # a call split over lines: type-like word, name, '('
        "throw BuildError(",
    )
    declarations = ("void Foo(int x);", "extern int Bar(string s);")
    for declaration in declarations:  # no body: an interface or extern method
        line = "        " + declaration
        assert sc.header_name(line) is None, line
    for statement in statements:
        line = "            " + statement
        assert sc.header_name(line) is None, line


def test_other_files_have_no_enclosing_context(tmp_path: Path) -> None:
    f = tmp_path / "x.json"
    f.write_text('{"a": 1}', encoding="utf-8")
    assert sc.enclosing(f, 2) == "<file>"
