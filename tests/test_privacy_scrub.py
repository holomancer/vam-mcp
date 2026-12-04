# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Code and tests name no personal account: no old GitHub login, no Windows user-profile path.

Final review (2026-11-18): a C# test used the owner's old GitHub login as a plugin's creator
name, a dated live probe hard-coded the owner's home folder, and an evidence file kept a crash
path under it. Code, scripts and tests are scanned here; the remaining evidence records and the
audit are the owner's to decide on and are not.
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
SCRUBBED_EVIDENCE = ("docs/evidence/vam-crash-2026-07-26-ab-run.json",)


def _tracked() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--", *SCANNED, *SCRUBBED_EVIDENCE],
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
