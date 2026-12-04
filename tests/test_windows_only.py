# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-049 / D-072: vam-mcp runs on Windows only, and says so cleanly anywhere else.

The two real ways in are the `vam-mcp` console script (`vam_mcp.runtime:main`) and `python -m
vam_mcp` (which the hub daemon is spawned with too). Each is started here in a child interpreter
that reports another OS, so the refusal is seen exactly as a user would: one line, status 2, and no
traceback from a Windows-only module imported first.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from vam_mcp.windows_only import MESSAGE, refusal, require_windows

SRC = str(Path(__file__).resolve().parent.parent / "src")


def test_windows_is_not_refused() -> None:
    assert refusal("win32") is None
    require_windows("win32")


@pytest.mark.parametrize("platform", ["linux", "darwin", "cygwin"])
def test_any_other_os_gets_the_one_message(platform: str) -> None:
    assert refusal(platform) == "VaM MCP: " + MESSAGE.format(platform=platform)
    with pytest.raises(SystemExit) as stop:
        require_windows(platform)
    assert stop.value.code == 2


_ENTRIES = {
    "console script": "import vam_mcp.runtime as r; r.main(['--version'])",
    "python -m vam_mcp": "import runpy; runpy.run_module('vam_mcp', run_name='__main__')",
}


#: Modules that exist only on Windows: importable here, absent on the OS the test pretends to be.
_WINDOWS_ONLY_MODULES = ("msvcrt", "_winapi", "winreg", "_overlapped")


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_each_way_in_refuses_before_importing_anything_windows_only(
    entry: str, platform: str
) -> None:
    # The Windows-only modules are made unimportable too, so an import of any of them before the
    # refusal fails the test rather than quietly working on this Windows host.
    blocked = "".join(f"sys.modules[{m!r}] = None; " for m in _WINDOWS_ONLY_MODULES)
    code = f"import sys; sys.platform = {platform!r}; {blocked}" + _ENTRIES[entry]
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": SRC},
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 2, done.stderr
    assert done.stderr.strip() == "VaM MCP: " + MESSAGE.format(platform=platform)
    assert done.stdout == ""
