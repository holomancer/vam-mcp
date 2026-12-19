# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Code and tests hold no Windows user-profile path.

A path pasted from a local run can carry one in. The code, scripts, tests, plugins and examples
folders are scanned (SCANNED) for a profile folder named `User`; the docs are not.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve()

PROFILE_PATH = re.compile(r"Users[/\\]+" + "User" + r"[/\\]")

SCANNED = ("src", "scripts", "bepinex", "tests", "plugins", "examples")


def _tracked() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--", *SCANNED],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    return [ROOT / line for line in out.stdout.splitlines() if line.strip()]


def test_no_tracked_code_or_test_holds_a_user_profile_path() -> None:
    hits: list[str] = []
    for path in _tracked():
        if path.resolve() == SELF or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if PROFILE_PATH.search(text):
            hits.append(f"{path.relative_to(ROOT).as_posix()}: user-profile path")
    assert hits == [], "\n".join(hits)
