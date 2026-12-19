# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Code and tests name no personal account: no old GitHub login, no Windows user-profile path.

A fixture's creator name or a path pasted from a local run can carry one in. The code, scripts,
tests, plugins and examples folders are scanned (SCANNED); the docs are not.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve()

#: Built from parts so this file does not match itself.
OLD_LOGIN = "strut" + "63"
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


def test_no_tracked_code_or_test_names_a_personal_account() -> None:
    hits: list[str] = []
    for path in _tracked():
        if path.resolve() == SELF or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if OLD_LOGIN in text.lower():
            hits.append(f"{path.relative_to(ROOT).as_posix()}: old login")
        if PROFILE_PATH.search(text):
            hits.append(f"{path.relative_to(ROOT).as_posix()}: user-profile path")
    assert hits == [], "\n".join(hits)
