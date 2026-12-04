# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Files that stay in the project's private repo (P3-2, `docs/publish-split.toml` there).

A test that also checks one of them runs in full in the private repo, and in the public repo skips
that part with the reason, rather than failing on a file the public repo does not carry.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def internal(path: Path) -> Path:
    """`path`, or skip the test: it is a private-repo file and this checkout does not have it."""
    if not path.exists():
        pytest.skip(f"{path.relative_to(ROOT).as_posix()} stays in the private repo")
    return path
