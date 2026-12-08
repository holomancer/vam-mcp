# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Test helper: VaM's saved prefs.json, with the two Hub switches set (D-086)."""

from __future__ import annotations

import json
from pathlib import Path


def write_hub_prefs(vam_root: Path, *, hub: bool = True, downloader: bool = True) -> None:
    """Write `<VaM root>/prefs.json` the way VaM does: boolean values as strings."""
    vam_root.mkdir(parents=True, exist_ok=True)
    body = {
        "firstTimeUser": "false",
        "enableHub": "true" if hub else "false",
        "enableHubDownloader": "true" if downloader else "false",
    }
    (vam_root / "prefs.json").write_text(json.dumps(body, indent=3), encoding="utf-8")
