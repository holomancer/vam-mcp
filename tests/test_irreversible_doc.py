# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The two-call spec's docstring describes the commit as it is (final security review, M8).

It said a commit "re-checks the DESTRUCTIVE arm"; the arm was removed (D-052), and a reader
trusting the docstring would believe a second human gate still stands behind every commit.
"""

from __future__ import annotations

import re

from vam_mcp.core_tools import IrreversibleOpSpec


def test_the_commit_is_not_said_to_recheck_an_arm() -> None:
    doc = IrreversibleOpSpec.__doc__ or ""
    assert not re.search(r"\barm\b", doc, re.IGNORECASE), doc
    assert "path scope" in doc
