"""The release zip serves the VaM folder it was extracted into (fresh-install test, finding 1).

With VAM_MCP_VAM_ROOT unset, a hub started by `<VaM>/vam-mcp/boot.py` used to run detection,
which only looks at fixed places (`C:/Games/VaMX`, ...). A zip extracted into `C:/Games/VAMX2`
then provisioned the OTHER install, and a lone install in a non-standard folder got none.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from vam_mcp.configure import ENV_VAM_ROOT, resolve_vam_root, self_provision


def _make_vam(path: Path) -> Path:
    (path / "VaM_Data").mkdir(parents=True)
    (path / "VaM.exe").write_bytes(b"")
    return path


def _make_bundle(parent: Path) -> Path:
    """A release-zip layout under `parent`; returns the bundled python.exe."""
    python_dir = parent / "vam-mcp" / "python"
    python_dir.mkdir(parents=True)
    (python_dir / "python314._pth").write_text("", encoding="utf-8")
    exe = python_dir / "python.exe"
    exe.write_bytes(b"")
    (parent / "vam-mcp" / "boot.py").write_text("", encoding="utf-8")
    (parent / "vam-mcp" / "app").mkdir()
    return exe


def test_the_bundle_serves_the_VaM_folder_it_sits_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_vam(tmp_path / "VAMX2")
    monkeypatch.setattr(sys, "executable", str(_make_bundle(home)))
    found = resolve_vam_root({}, exists=lambda p: p == home or p == Path("C:/Games/VaMX"))
    assert found.root == home


def test_the_setting_still_wins_over_the_bundle_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_vam(tmp_path / "VAMX2")
    other = _make_vam(tmp_path / "VaMX")
    monkeypatch.setattr(sys, "executable", str(_make_bundle(home)))
    assert resolve_vam_root({ENV_VAM_ROOT: str(other)}).root == other


def test_an_invalid_setting_still_refuses_even_inside_a_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_vam(tmp_path / "VAMX2")
    monkeypatch.setattr(sys, "executable", str(_make_bundle(home)))
    assert resolve_vam_root({ENV_VAM_ROOT: str(tmp_path / "NotVaM")}).root is None


def test_a_host_placeholder_setting_falls_to_the_bundle_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_vam(tmp_path / "VAMX2")
    monkeypatch.setattr(sys, "executable", str(_make_bundle(home)))
    assert resolve_vam_root({ENV_VAM_ROOT: "${user_config.vam_root}"}).root == home


def test_self_provisioning_writes_the_token_into_the_bundle_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_vam(tmp_path / "VAMX2")
    monkeypatch.setattr(sys, "executable", str(_make_bundle(home)))
    monkeypatch.delenv(ENV_VAM_ROOT, raising=False)
    written: list[Path] = []
    result = self_provision(
        "tok",
        port=8760,
        exists=lambda p: p == home or p == Path("C:/Games/VaMX"),
        read=lambda p: None,
        write=lambda p, text: written.append(p),
    )
    assert result.vam_root == home
    assert written and written[0].is_relative_to(home)


def test_a_bundle_outside_a_VaM_folder_falls_back_to_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "executable", str(_make_bundle(tmp_path / "Downloads")))
    detected = Path("C:/Games/VaMX")
    assert resolve_vam_root({}, exists=lambda p: p == detected).root == detected
