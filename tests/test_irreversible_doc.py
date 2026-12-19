# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The two-call spec's docstring describes the commit as it is.

There is no human "arm" before a commit: the user's MCP client is the only human gate. A docstring
that said a commit "re-checks the DESTRUCTIVE arm" would make a reader believe a second human
gate stands behind every commit.
"""

from __future__ import annotations

import re

from vam_mcp.core_tools import IrreversibleOpSpec


def test_the_commit_doc_names_no_arm() -> None:
    doc = IrreversibleOpSpec.__doc__ or ""
    assert not re.search(r"\barm\b", doc, re.IGNORECASE), doc
    assert "path scope" in doc
