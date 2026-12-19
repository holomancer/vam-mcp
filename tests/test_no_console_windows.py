# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""No flashing console windows.

On Windows a process with NO console that starts a console program gets a NEW, visible console
window for it. A shared hub daemon without a console would open one for the venv launcher's child
interpreter, and for every icacls / netstat / tasklist it runs. So the daemon is spawned with
CREATE_NO_WINDOW (a console that is never shown, which its children inherit), and those tools run
with CREATE_NO_WINDOW too.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import auth, procs, shared_hub

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


def test_every_child_gets_no_window() -> None:
    assert procs.no_window_kwargs() == {"creationflags": CREATE_NO_WINDOW}


def _capture(monkeypatch: pytest.MonkeyPatch, module: Any, name: str) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def fake(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, name, fake)
    return seen


def test_icacls_runs_without_a_window(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = _capture(monkeypatch, auth, "run")
    monkeypatch.setenv("USERNAME", "someone")
    auth.restrict_to_owner(tmp_path)
    assert seen and seen[0].get("creationflags", 0) & CREATE_NO_WINDOW


def test_the_port_owner_lookup_runs_without_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch, shared_hub, "run")
    shared_hub.port_owner(8760)
    assert seen and all(k.get("creationflags", 0) & CREATE_NO_WINDOW for k in seen)


def test_the_daemon_gets_a_HIDDEN_console_not_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    flags: list[int] = []

    def fake_popen(argv: Any, **kwargs: Any) -> Any:
        flags.append(kwargs.get("creationflags", 0))
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    shared_hub.spawn_daemon({}, tmp_path / "hub.log")
    assert flags[0] & CREATE_NO_WINDOW
    assert not flags[0] & DETACHED_PROCESS
