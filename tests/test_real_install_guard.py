# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The test suite's guard for a real VaM install's link files (live finding 2026-11-18).

The old guard SNAPSHOTTED those files before every test and wrote the snapshot back if they had
changed. But the user's LIVE hub writes `claude_mcp/bridge_info.json` every time it starts: a hub
that started while the suite ran had its fresh token reverted ~85 ms later, and VaM was refused by
that hub until it restarted (two lockouts in one session). The trust-file guard had already
learned that a restore is itself unsafe. So the guard now PREVENTS a test's own write at the two
writers, and never puts bytes back.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.real_install_guard import guard_link_files, guard_plugin_files
from vam_mcp import auth, configure
from vam_mcp.auth import BridgeInfo


def _files(tmp_path: Path) -> tuple[Path, Path]:
    info = tmp_path / "claude_mcp" / "bridge_info.json"
    cfg = tmp_path / "BepInEx" / "config" / "vam.mcp.bridge.cfg"
    return info, cfg


def test_a_test_cannot_write_a_guarded_bridge_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    info, cfg = _files(tmp_path)
    guard_link_files(monkeypatch, [info, cfg])
    with pytest.raises(AssertionError, match="REAL VaM install"):
        auth.write_bridge_info(
            info.parent, BridgeInfo(host="127.0.0.1", port=8760, token="t", protocol="1")
        )
    assert not info.exists()


def test_a_test_cannot_write_a_guarded_bridge_cfg(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    info, cfg = _files(tmp_path)
    guard_link_files(monkeypatch, [info, cfg])
    with pytest.raises(AssertionError, match="REAL VaM install"):
        configure.write_bridge_cfg(cfg, "[bridge]\nport = 0\n")
    assert not cfg.exists()


def test_a_test_cannot_stage_or_swap_a_plugin_in_a_guarded_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The update channel installs a staged plugin by itself; a test hub that found this PC's VaM
    # must never get that far.
    from vam_mcp import plugin_update

    real, other = tmp_path / "VaMX", tmp_path / "Other"
    guard_plugin_files(monkeypatch, [real])
    with pytest.raises(AssertionError, match="REAL VaM install"):
        plugin_update._write_atomic(plugin_update.staged_dll(real), b"MZ")
    with pytest.raises(AssertionError, match="REAL VaM install"):
        plugin_update._remove(real / "BepInEx" / "plugins" / "VamMcpBridge.dll")
    assert not real.exists()
    plugin_update._write_atomic(plugin_update.staged_dll(other), b"MZ")
    assert plugin_update.staged_dll(other).read_bytes() == b"MZ"


def test_a_hit_the_hub_swallows_is_still_recorded_and_the_real_lease_is_never_taken(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Review M3: the applier's hook catches every exception, so a guard that only raised was
    # swallowed; and the lease beside a real install was not guarded at all. The guard records
    # each hit (conftest fails the test with them), and refuses the real lease.
    import hashlib
    import json

    from tests.test_plugin_update import NEW, FakeVaM
    from vam_mcp import plugin_update
    from vam_mcp.lease import lease_path

    real = tmp_path / "VaMX"
    staged = plugin_update.staged_dll(real)
    staged.parent.mkdir(parents=True)
    staged.write_bytes(NEW)
    record = {"version": "1.1.0", "sha256": hashlib.sha256(NEW).hexdigest()}
    plugin_update.pending_path(real).write_text(json.dumps(record), encoding="utf-8")
    hits = guard_plugin_files(monkeypatch, [real])
    lease_file = lease_path(real)
    out = plugin_update.apply_quietly(
        real,
        lease_file=lease_file,
        requester=plugin_update.hub_requester(),
        ops=FakeVaM().ops(),
        alive=lambda _p: True,
    )
    assert out is None, "the hook swallowed the refusal, as it does in the hub"
    assert hits and str(lease_file) in hits[0]
    assert not lease_file.exists()
    hits.clear()  # recorded on purpose here; conftest's own guard would fail this test otherwise


def test_other_files_are_written_as_usual(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    info, cfg = _files(tmp_path)
    guard_link_files(monkeypatch, [info, cfg])
    elsewhere = tmp_path / "other"
    auth.write_bridge_info(
        elsewhere, BridgeInfo(host="127.0.0.1", port=8760, token="t", protocol="1")
    )
    assert (elsewhere / "bridge_info.json").exists()


def test_a_change_made_by_ANOTHER_process_is_never_put_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The live hub writes a fresh token while a test runs: that write must survive the test.
    info, cfg = _files(tmp_path)
    info.parent.mkdir(parents=True)
    info.write_text('{"token": "old"}', encoding="utf-8")
    guard_link_files(monkeypatch, [info, cfg])
    info.write_text('{"token": "fresh"}', encoding="utf-8")  # not through the guarded writers
    monkeypatch.undo()  # the test ends
    assert info.read_text(encoding="utf-8") == '{"token": "fresh"}'
