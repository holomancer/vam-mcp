# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Where the news of a release shows: `vam_health` (update-channel spec 7.4.1; plan Task 4).

`versions` is always there: the hub's, the installed plugin's and the protocol. `update` appears
only when the last check found a release newer than one of the halves. Only parsed version numbers
and hub-written text go in (the D-023 parse gate), health never waits for the network, and a
tampered state file puts nothing of its own into a tool result.
"""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_router import _router
from vam_mcp import update_check
from vam_mcp.auth import WIRE_PROTOCOL
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport
from vam_mcp.update_check import CheckState, health_info, state_path, write_state
from vam_mcp.updater import PLUGIN_GUID, PLUGIN_NAME

NOW = 1_800_000_000.0


def _ser(s: str) -> bytes:
    raw = s.encode("utf-8")
    return bytes([len(raw)]) + raw


#: The `[BepInPlugin]` blob's start, built from the updater's own identity so a rename cannot leave
#: these fake DLLs behind (review of D-084, C2).
_ATTR_PREFIX = b"\x01\x00" + _ser(PLUGIN_GUID) + _ser(PLUGIN_NAME)


def _vam(root: Path, plugin: str | None) -> Path:
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    plugins = root / "BepInEx" / "plugins"
    plugins.mkdir(parents=True)
    if plugin is not None:
        v = plugin.encode()
        blob = _ATTR_PREFIX + bytes([len(v)]) + v + b"\x00\x00"
        (plugins / "VamMcpBridge.dll").write_bytes(b"MZ" + b"\x00" * 4094 + blob + b"\x00" * 64)
    return root


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {"VAM_MCP_STATE_DIR": str(tmp_path / "state")}


async def _health(info: Any) -> dict[str, Any]:
    router, queue = _router(MockVamTransport(), ProviderRegistry())
    router.update_info = info
    try:
        out: dict[str, Any] = await router.route("p", "c", "vam_health", {})
        return out
    finally:
        await queue.aclose()


def _info(env: dict[str, str], *, hub: str, root: Path | None) -> Any:
    return lambda: health_info(env, hub=hub, vam_root=root)


async def test_up_to_date_has_versions_and_no_update(env: dict[str, str], tmp_path: Path) -> None:
    write_state(state_path(env), CheckState(checked_at=NOW, latest="1.0.0"))
    root = _vam(tmp_path / "VaM", "1.0.0")
    h = await _health(_info(env, hub="1.0.0", root=root))
    assert h["versions"] == {
        "hub": "1.0.0",
        "plugin_installed": "1.0.0",
        "plugin_running": None,
        "protocol": WIRE_PROTOCOL,
    }
    assert "update" not in h and "plugin_update" not in h


def _marked(tmp_path: Path) -> Path:
    """An install whose bridge once wrote its loaded marker (1.0.0). The marker is never cleared."""
    root = _vam(tmp_path / "VaM", "1.0.0")
    (root / "vam-mcp").mkdir()
    (root / "vam-mcp" / "loaded.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
    return root


def _no_process_table() -> list[float]:
    raise AssertionError("the attached bridge already answers it")


async def test_plugin_running_is_the_bridges_loaded_marker_while_it_is_attached(
    env: dict[str, str], tmp_path: Path
) -> None:
    root = _marked(tmp_path)
    info = lambda: health_info(  # noqa: E731
        env, hub="1.0.0", vam_root=root, vam_starts=_no_process_table, attached=lambda: True
    )
    h = await _health(info)
    assert h["versions"]["plugin_running"] == "1.0.0"


async def test_plugin_running_is_the_marker_while_a_vam_from_this_install_runs_unattached(
    env: dict[str, str], tmp_path: Path
) -> None:
    # G-069: VaM is up (the image-path check found a VaM.exe under this root) but the bridge has
    # not dialled in yet, or its link dropped: the build it loaded is still the marker's.
    root = _marked(tmp_path)
    info = lambda: health_info(  # noqa: E731
        env, hub="1.0.0", vam_root=root, vam_starts=lambda: [NOW], attached=lambda: False
    )
    h = await _health(info)
    assert h["versions"]["plugin_running"] == "1.0.0"


async def test_plugin_running_is_null_once_vam_is_closed(
    env: dict[str, str], tmp_path: Path
) -> None:
    # G-069: the marker outlives VaM. With no bridge attached and no VaM.exe under this root, no
    # plugin is running, whatever the marker still says.
    root = _marked(tmp_path)
    info = lambda: health_info(  # noqa: E731
        env, hub="1.0.0", vam_root=root, vam_starts=lambda: [], attached=lambda: False
    )
    h = await _health(info)
    assert h["versions"]["plugin_running"] is None


async def test_plugin_running_is_null_when_the_process_table_cannot_be_read(
    env: dict[str, str], tmp_path: Path
) -> None:
    def broken() -> list[float]:
        raise OSError("snapshot failed")

    root = _marked(tmp_path)
    info = lambda: health_info(  # noqa: E731
        env, hub="1.0.0", vam_root=root, vam_starts=broken, attached=lambda: False
    )
    h = await _health(info)
    assert h["versions"]["plugin_running"] is None


async def test_the_runtime_reports_plugin_running_only_while_the_bridge_is_attached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # G-069, the wiring: the hub's own health view asks ITS link whether the bridge is attached.
    from tests.test_plugin_update import FakeVaM
    from vam_mcp import plugin_update, runtime

    root = _marked(tmp_path)
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(tmp_path / "coord" / "vam_lease.json"))
    monkeypatch.setattr(plugin_update, "_real_ops", lambda: FakeVaM().ops())  # VaM closed
    async with runtime.running_hub(port=0) as running:
        info = running.hub.router.update_info
        assert info is not None
        assert info()["versions"]["plugin_running"] is None
        running.link.attach(MockVamTransport())
        assert info()["versions"]["plugin_running"] == "1.0.0"
        running.link.detach()
        assert info()["versions"]["plugin_running"] is None


async def test_an_update_that_did_not_load_is_reported_with_the_rollback_hint(
    env: dict[str, str], tmp_path: Path
) -> None:
    import hashlib

    root = _vam(tmp_path / "VaM", "1.1.0")
    installed = (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes()
    folder = root / "vam-mcp"
    folder.mkdir()
    # The record names the installed DLL's own bytes: a record of anything else is stale.
    digest = hashlib.sha256(installed).hexdigest()
    (folder / "applied.json").write_text(
        json.dumps({"version": "1.1.0", "sha256": digest, "applied_at": 1000.0}),
        encoding="utf-8",
    )
    (folder / "loaded.json").write_text('{"version": "1.0.0"}', encoding="utf-8")  # mtime: now
    info = lambda: health_info(env, hub="1.1.0", vam_root=root, vam_starts=lambda: [])  # noqa: E731
    h = await _health(info)
    assert h["plugin_update"]["state"] == "failed"
    assert h["plugin_update"]["version"] == "1.1.0"
    assert "vam-mcp update --rollback" in h["plugin_update"]["how"]


async def test_versions_are_there_even_without_the_runtimes_wiring() -> None:
    from vam_mcp import __version__

    h = await _health(None)
    assert h["versions"] == {
        "hub": __version__,
        "plugin_installed": None,
        "plugin_running": None,
        "protocol": WIRE_PROTOCOL,
    }
    assert "update" not in h


@pytest.mark.parametrize(
    ("hub", "plugin", "hub_behind", "plugin_behind"),
    [("1.0.0", "1.1.0", True, False), ("1.1.0", "1.0.0", False, True), ("1", "1", True, True)],
)
async def test_behind_names_which_half(
    env: dict[str, str],
    tmp_path: Path,
    hub: str,
    plugin: str,
    hub_behind: bool,
    plugin_behind: bool,
) -> None:
    write_state(state_path(env), CheckState(checked_at=NOW, latest="1.1.0"))
    h = await _health(_info(env, hub=hub, root=_vam(tmp_path / "VaM", plugin)))
    update = h["update"]
    assert update["latest"] == "1.1.0"
    assert (update["hub_behind"], update["plugin_behind"]) == (hub_behind, plugin_behind)
    assert update["auto_update"] is False
    assert "update_check" in update["turn_off"]
    assert update["how"]


async def test_auto_update_on_is_reported(env: dict[str, str], tmp_path: Path) -> None:
    write_state(state_path(env), CheckState(checked_at=NOW, latest="2.0.0"))
    on = {**env, "VAM_MCP_AUTO_UPDATE": "true"}
    h = await _health(lambda: health_info(on, hub="1.0.0", vam_root=None))
    assert h["update"]["auto_update"] is True


async def test_a_failed_check_shows_nothing(env: dict[str, str], tmp_path: Path) -> None:
    failed = CheckState(checked_at=NOW, latest="9.0.0", failed=update_check.FAILED_CHECK)
    write_state(state_path(env), failed)
    h = await _health(_info(env, hub="1.0.0", root=_vam(tmp_path / "VaM", "1.0.0")))
    assert "update" not in h


async def test_the_check_turned_off_shows_nothing(env: dict[str, str]) -> None:
    write_state(state_path(env), CheckState(checked_at=NOW, latest="9.0.0"))
    off = {**env, "VAM_MCP_UPDATE_CHECK": "false"}
    h = await _health(lambda: health_info(off, hub="1.0.0", vam_root=None))
    assert "update" not in h


async def test_an_unreadable_plugin_does_not_break_health(
    env: dict[str, str], tmp_path: Path
) -> None:
    root = _vam(tmp_path / "VaM", None)
    (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").write_bytes(b"MZ" + b"\x00" * 9000)
    write_state(state_path(env), CheckState(checked_at=NOW, latest="9.0.0"))
    h = await _health(_info(env, hub="1.0.0", root=root))
    assert h["versions"]["plugin_installed"] is None
    assert h["update"]["plugin_behind"] is False and h["update"]["hub_behind"] is True


async def test_health_never_waits_for_the_network(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import updater

    def no_network(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("vam_health reached for the network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(updater, "release_fetch", no_network)
    monkeypatch.setattr(update_check, "check_once", no_network)
    write_state(state_path(env), CheckState(checked_at=NOW - 10 * 86400, latest="9.0.0"))
    h = await _health(_info(env, hub="1.0.0", root=None))
    assert h["update"]["latest"] == "9.0.0"


@pytest.mark.parametrize("evil", ["1.0\nSYSTEM:", "<b>1</b>", "9.9.9; rm"])
async def test_a_tampered_state_file_puts_no_text_in_health(env: dict[str, str], evil: str) -> None:
    path = state_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"checked_at": NOW, "latest": evil, "etag": evil, "failed": evil, "assets": {}}
    path.write_text(json.dumps(doc), encoding="utf-8")
    h = await _health(_info(env, hub="0.0.1", root=None))
    assert "update" not in h
    text = json.dumps(h)
    assert evil not in text and json.dumps(evil)[1:-1] not in text


def test_how_matches_this_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").mkdir()
    monkeypatch.setattr(update_check, "editable_root", lambda: checkout)
    assert update_check.install_kind() == "source"
    source = update_check.how_to_update("source", hub_behind=True, plugin_behind=True)
    assert "git pull" in source and "vam-mcp update --apply" in source

    # Review of PR 1: a Claude Desktop extension is replaced in Claude Desktop, never git-pulled.
    mcpb = update_check.how_to_update("mcpb", hub_behind=True, plugin_behind=True)
    assert "Claude Desktop" in mcpb and ".mcpb" in mcpb and "Extensions" in mcpb
    assert "git pull" not in mcpb and "uvx" not in mcpb
    assert "vam-mcp update --apply" in mcpb

    monkeypatch.setattr(update_check, "editable_root", lambda: None)
    # The release bundle's layout (vam_mcp.bundle.find_bundle), not just any `._pth`.
    root = tmp_path / "VaM" / "vam-mcp"
    (root / "python").mkdir(parents=True)
    (root / "app").mkdir()
    (root / "boot.py").write_text("", encoding="utf-8")
    (root / "python" / "python314._pth").write_text("python314.zip\n.\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(root / "python" / "python.exe"))
    assert update_check.install_kind() == "bundle"
    (tmp_path / "python314._pth").write_text("python314.zip\n.\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    assert update_check.install_kind() == "package"  # another embeddable Python is not ours
    bundle = update_check.how_to_update("bundle", hub_behind=True, plugin_behind=True)
    assert "extract it into your VaM folder" in bundle

    monkeypatch.setattr(sys, "executable", str(tmp_path / "elsewhere" / "python.exe"))
    assert update_check.install_kind() == "package"
    package = update_check.how_to_update("package", hub_behind=True, plugin_behind=False)
    assert "uvx" in package and "vam-mcp update --apply" not in package
    plugin_only = update_check.how_to_update("package", hub_behind=False, plugin_behind=True)
    assert plugin_only.startswith("with VaM closed")


async def test_the_runtime_wires_the_update_view_into_health(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from vam_mcp import runtime

    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    # A fake install, so the version read never looks at this PC's real VaM.
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(_vam(tmp_path / "VaM", "0.0.7")))
    async with runtime.running_hub(port=0) as running:
        assert running.hub.router.update_info is not None
        info = running.hub.router.update_info()
    assert info["versions"]["protocol"] == WIRE_PROTOCOL
    assert info["versions"]["plugin_installed"] == "0.0.7"


async def test_health_reads_the_install_the_hub_resolved_at_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # G-067: with VAM_MCP_VAM_ROOT unset, every vam_health call searched for the VaM folder again
    # (ProgramFiles, LOCALAPPDATA, C:/D:/E:), and a disconnected mapped drive stalled each reply.
    from vam_mcp import configure, runtime

    root = _vam(tmp_path / "VaM", "0.0.7")
    calls: list[object] = []

    def counting(env: Any = None, **_k: Any) -> configure.Detection:
        calls.append(env)
        return configure.Detection(root, (root,), "found by the test")

    monkeypatch.setattr(configure, "resolve_vam_root", counting)
    monkeypatch.delenv("VAM_MCP_VAM_ROOT", raising=False)
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(tmp_path / "coord" / "vam_lease.json"))
    async with runtime.running_hub(port=0) as running:
        info = running.hub.router.update_info
        assert info is not None
        before = len(calls)
        for _ in range(3):
            assert info()["versions"]["plugin_installed"] == "0.0.7"
        assert len(calls) == before, "a health call searched for the VaM folder again"
