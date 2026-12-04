# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
r"""Every module compiles without a SyntaxWarning.

An invalid escape in a plain string (``"C:\Games"`` -- ``\G`` is not an escape) is only a
SyntaxWarning today, printed once at import and easy to miss in CI noise; Python has announced it
will become a SyntaxError. One sat in ``configure.py`` unnoticed for weeks. This turns the warning
into a failure for every module, so the next one is caught where it is written.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src" / "vam_mcp"
MODULES = sorted(SRC.rglob("*.py"))


def test_there_are_modules_to_check() -> None:
    assert len(MODULES) > 10  # a wrong path must not make the check vacuous


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_the_module_compiles_without_a_syntax_warning(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(source, str(path), "exec")
