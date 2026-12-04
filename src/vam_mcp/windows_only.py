# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""vam-mcp runs on Windows only (D-072, G-049): Virt-A-Mate is a Windows game, and CI runs on
Windows alone (D-070).

`runtime` asks this before it imports anything else of vam-mcp, so every way in -- the
`vam-mcp` command, `python -m vam_mcp`, the hub daemon it spawns -- refuses with this one message
on another OS, rather than failing later on a Windows-only module (msvcrt, ctypes.WinDLL).

This module imports nothing but `sys`, so it stays importable everywhere.
"""

from __future__ import annotations

import sys

#: The one message a non-Windows start gets.
MESSAGE = (
    "VaM MCP runs on Windows only, because Virt-A-Mate is a Windows game; this computer reports "
    "{platform!r}. Install and run VaM MCP on the Windows PC that runs VaM."
)


def refusal(platform: str | None = None) -> str | None:
    """The refusal for ``platform`` (default: this one), or None on Windows."""
    found = sys.platform if platform is None else platform
    return None if found == "win32" else "VaM MCP: " + MESSAGE.format(platform=found)


def require_windows(platform: str | None = None) -> None:
    """Exit cleanly, with :data:`MESSAGE` and status 2, off Windows."""
    why = refusal(platform)
    if why is not None:
        print(why, file=sys.stderr)
        raise SystemExit(2)
