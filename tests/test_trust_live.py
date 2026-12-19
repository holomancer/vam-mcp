# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The trust FILE is a live human channel.

A person can grant or revoke from a terminal (`vam-mcp trust`) while the hub runs. The hub is a
shared daemon, so a restart would hit every session: it picks the change up from the file instead.
It merges its own changes into the file, because writing back the copy it loaded at startup would
silently UNDO a CLI grant. `vam-mcp trust pending` shows the hash to opt in with, and without
`VAM_MCP_TRUST_FILE` the file lives in the hub's state folder.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import anyio
import pytest

from tests.test_plugin_identity import SUBJECT, _row
from vam_mcp import runtime
from vam_mcp.app import HubApp, build_hub
from vam_mcp.cli import run_cli
from vam_mcp.discovery import diff_manifests
from vam_mcp.hub_events import apply_hub_event
from vam_mcp.operator_config import ENV_SELF_PROVISION
from vam_mcp.shared_hub import ENV_STATE_DIR
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import PluginManifestRegistered, ProviderStalled
from vam_mcp.trust import TrustStore
from vam_mcp.trust_persistence import (
    ENV_TRUST_FILE,
    PENDING_FILE_NAME,
    load_trust,
    resolve_trust_path,
    save_trust,
)


def _app(path: Path) -> HubApp:
    return build_hub(
        MockVamTransport(), env={ENV_TRUST_FILE: str(path)}, now=lambda: 0.0, start_queue=False
    )


def _register(app: HubApp, **row: Any) -> PluginManifestRegistered:
    (event,) = diff_manifests([_row(**row)]).events
    assert isinstance(event, PluginManifestRegistered)
    apply_hub_event(event, app.registry, app.trust)
    return event


def _hash(app: HubApp, pid: str) -> str:
    resolver = app.dispatcher.provider_content_hash
    assert resolver is not None
    return resolver(pid)


def _cli_grant(path: Path, subject: str, digest: str) -> None:
    """What `vam-mcp trust opt-in` does: a separate process editing the FILE."""
    store = load_trust(path)
    store.opt_in(subject, digest)
    save_trust(store, path)
    # mtime resolution on some filesystems is coarse; make the change unmistakable.
    stamp = path.stat().st_mtime_ns + 10_000_000
    os.utime(path, ns=(stamp, stamp))


class TestTheDefaultPath:
    def test_an_explicit_file_wins(self, tmp_path: Path) -> None:
        env = {ENV_TRUST_FILE: str(tmp_path / "mine.json"), ENV_STATE_DIR: str(tmp_path / "s")}
        assert resolve_trust_path(env) == tmp_path / "mine.json"

    def test_otherwise_it_lives_in_the_hubs_state_dir(self, tmp_path: Path) -> None:
        assert resolve_trust_path({ENV_STATE_DIR: str(tmp_path)}) == tmp_path / "trust.json"


class TestTheHubReadsTheFileLive:
    def test_a_CLI_grant_takes_effect_without_a_restart_and_is_announced(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "trust.json"
        app = _app(path)
        event = _register(app)
        changed: list[int] = []
        app.trust.on_change = lambda: changed.append(1)

        _cli_grant(path, SUBJECT, _hash(app, event.provider_id))
        app.refresh_trust()
        assert app.trust.is_opted_in(SUBJECT, _hash(app, event.provider_id))
        assert changed == [1]  # clients are told their list changed

    def test_an_unchanged_file_is_not_re_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "trust.json"
        save_trust(TrustStore(), path)
        app = _app(path)
        reads: list[Path] = []
        import vam_mcp.app as app_module
        from vam_mcp import trust_persistence

        def counting(p: Path) -> TrustStore:
            reads.append(p)
            return trust_persistence.load_trust(p)

        monkeypatch.setattr(app_module, "load_trust", counting)
        app.refresh_trust()
        app.refresh_trust()
        assert reads == []

    def test_a_corrupt_file_keeps_the_current_grants(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        app = _app(path)
        event = _register(app)
        _cli_grant(path, SUBJECT, _hash(app, event.provider_id))
        app.refresh_trust()
        path.write_text("{ half a file", encoding="utf-8")
        stamp = path.stat().st_mtime_ns + 20_000_000
        os.utime(path, ns=(stamp, stamp))
        app.refresh_trust()  # never raises
        assert app.trust.is_opted_in(SUBJECT, _hash(app, event.provider_id))


class TestTheHubNeverClobbersTheHuman:
    def test_a_hub_save_keeps_a_grant_the_CLI_made_while_it_ran(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        app = _app(path)
        stalled = _register(app, url="Other.Plugin.3:/Custom/Scripts/X.cs")
        # Captured NOW: once the stall withdraws the provider its hash resolves to "", and an
        # assertion on "" would pass whatever happened to the grant.
        stalled_hash = _hash(app, stalled.provider_id)
        app.trust.opt_in(stalled.subject, stalled_hash)
        app.persist_trust()
        echo = _register(app)
        _cli_grant(path, SUBJECT, _hash(app, echo.provider_id))  # the human, out of band

        apply_hub_event(
            ProviderStalled("", host=stalled.host_key, elapsed_ms=15000), app.registry, app.trust
        )
        app.persist_trust()  # the runtime does this after every trust-affecting event

        on_disk = load_trust(path)
        assert on_disk.is_opted_in(SUBJECT, _hash(app, echo.provider_id))  # the CLI grant stayed
        assert not on_disk.is_opted_in(stalled.subject, stalled_hash)  # the stall's purge stuck

    def test_a_CLI_revocation_of_a_grant_the_hub_LOADED_takes_effect(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        seed = TrustStore()
        seed.opt_in(SUBJECT, "a" * 64)
        save_trust(seed, path)
        app = _app(path)  # loads the grant at startup
        assert app.trust.is_opted_in(SUBJECT, "a" * 64)

        store = load_trust(path)  # the human, out of band
        store.opt_out(SUBJECT)
        save_trust(store, path)
        stamp = path.stat().st_mtime_ns + 10_000_000
        os.utime(path, ns=(stamp, stamp))

        app.refresh_trust()
        assert not app.trust.is_opted_in(SUBJECT, "a" * 64)


class TestThePendingList:
    def test_the_hub_lists_what_a_human_can_opt_in_and_how(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        app = _app(path)
        event = _register(app)
        app.write_pending()
        pending = json.loads((tmp_path / PENDING_FILE_NAME).read_text(encoding="utf-8"))
        (entry,) = pending["pending"]
        assert entry["subject"] == SUBJECT
        assert entry["version"] == "12"
        assert entry["hash"] == _hash(app, event.provider_id)
        assert entry["tools"] == ["echo_upper"]
        assert entry["flagged"] == []

    def test_a_granted_subject_is_not_pending(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        app = _app(path)
        event = _register(app)
        app.trust.opt_in(SUBJECT, _hash(app, event.provider_id))
        app.write_pending()
        pending = json.loads((tmp_path / PENDING_FILE_NAME).read_text(encoding="utf-8"))
        assert pending["pending"] == []


class TestTheCli:
    def test_trust_pending_prints_the_exact_command(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = tmp_path / "trust.json"
        app = _app(path)
        event = _register(app)
        app.write_pending()
        assert run_cli(["trust", "pending", "--file", str(path)]) == 0
        out = capsys.readouterr().out
        assert f"vam-mcp trust opt-in {SUBJECT} --hash {_hash(app, event.provider_id)}" in out

    def test_it_finds_the_default_file_and_says_the_change_is_live(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(ENV_TRUST_FILE, raising=False)
        monkeypatch.setenv(ENV_STATE_DIR, str(tmp_path))
        assert run_cli(["trust", "opt-in", SUBJECT, "--hash", "a" * 64]) == 0
        assert load_trust(tmp_path / "trust.json").is_opted_in(SUBJECT, "a" * 64)
        out = capsys.readouterr().out
        assert "within seconds" in out and "next starts" not in out


async def test_a_RUNNING_hub_applies_a_CLI_grant_within_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through `running_hub`, with the DEFAULT path: no env var naming the trust file at all."""

    class FakeServer:
        sockets = ()

        def close(self) -> None: ...

        async def wait_closed(self) -> None: ...

    async def fake_serve_vam(handler: Any, **kwargs: Any) -> FakeServer:
        return FakeServer()

    monkeypatch.setattr(runtime, "serve_vam", fake_serve_vam)
    monkeypatch.setattr(runtime, "attach_coordination", lambda _hub, _env: None)
    monkeypatch.setattr(runtime, "TRUST_WATCH_SEC", 0.05)
    env = {ENV_SELF_PROVISION: "false", ENV_STATE_DIR: str(tmp_path)}

    async with runtime.running_hub(env=env, port=0) as running:
        app = running.hub
        assert app.trust_path == str(tmp_path / "trust.json")
        event = _register(app)
        _cli_grant(tmp_path / "trust.json", SUBJECT, _hash(app, event.provider_id))
        with anyio.fail_after(5):
            while not app.trust.is_opted_in(SUBJECT, _hash(app, event.provider_id)):
                await asyncio.sleep(0.02)


# --- the file channel under failure and contention ---------------------------------------------


def test_a_FAILED_save_keeps_the_revocation_so_the_grant_cannot_come_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The hub forgets its unsaved changes only once the file holds them. Forgotten before a save
    # that then fails (a read-only file, or Windows refusing os.replace while the CLI has the file
    # open), the stall's revocation would be lost and the next reload would bring the grant back.
    import vam_mcp.app as app_module

    path = tmp_path / "trust.json"
    app = _app(path)
    event = _register(app)
    digest = _hash(app, event.provider_id)
    _cli_grant(path, SUBJECT, digest)
    app.refresh_trust()
    assert app.trust.is_opted_in(SUBJECT, digest)

    from vam_mcp import trust_persistence

    real_save = trust_persistence.save_trust

    def refuse(*_a: Any, **_k: Any) -> None:
        raise PermissionError("trust.json is open in another process")

    monkeypatch.setattr(app_module, "save_trust", refuse)
    apply_hub_event(
        ProviderStalled("", host=event.host_key, elapsed_ms=15000), app.registry, app.trust
    )
    assert app.persist_trust() is False  # said so, did not raise into the event pump
    monkeypatch.setattr(app_module, "save_trust", real_save)

    _cli_grant(path, "Unrelated.Pack:Custom/Scripts/U.cs#U", "b" * 64)  # any human edit
    app.refresh_trust()
    assert not app.trust.is_opted_in(SUBJECT, digest)  # not resurrected
    assert not load_trust(path).is_opted_in(SUBJECT, digest)  # and the purge reached the file


def test_a_save_with_nothing_to_change_does_not_rewrite_the_file(tmp_path: Path) -> None:
    # The hub syncs after every registration; a needless rewrite only widens the race with the CLI.
    path = tmp_path / "trust.json"
    save_trust(TrustStore(), path)
    app = _app(path)
    # The FILE ID, not the mtime: a rewrite goes through os.replace (a new file), and Windows
    # file times are only as fine as the ~16 ms clock tick, so an mtime check can pass anyway.
    before = path.stat().st_ino
    app.persist_trust()
    assert path.stat().st_ino == before


def test_a_change_inside_one_mtime_tick_is_still_seen(tmp_path: Path) -> None:
    # mtime alone misses a write in the same tick (FAT, network shares), so the hub also compares
    # the size.
    path = tmp_path / "trust.json"
    save_trust(TrustStore(), path)
    app = _app(path)
    stamp = path.stat().st_mtime_ns
    store = load_trust(path)
    store.opt_in(SUBJECT, "c" * 64)
    save_trust(store, path)
    os.utime(path, ns=(stamp, stamp))  # same mtime as the hub last saw
    app.refresh_trust()
    assert app.trust.is_opted_in(SUBJECT, "c" * 64)


class TestTheFileLock:
    def test_a_held_lock_refuses_a_second_writer(self, tmp_path: Path) -> None:
        from vam_mcp.trust_persistence import TrustLockBusy, trust_file_lock

        path = tmp_path / "trust.json"
        with trust_file_lock(path), pytest.raises(TrustLockBusy):
            with trust_file_lock(path, timeout=0.1):
                pass
        with trust_file_lock(path, timeout=0.1):  # released afterwards
            pass

    def test_a_STALE_lock_from_a_dead_writer_is_broken(self, tmp_path: Path) -> None:
        from vam_mcp.trust_persistence import trust_file_lock

        path = tmp_path / "trust.json"
        lock = path.with_name("trust.json.lock")
        lock.write_text("12345", encoding="utf-8")
        old = lock.stat().st_mtime_ns - 120 * 10**9
        os.utime(lock, ns=(old, old))
        with trust_file_lock(path, timeout=0.5):
            pass

    def test_the_hub_does_not_write_while_the_CLI_holds_the_lock(self, tmp_path: Path) -> None:
        from vam_mcp.trust_persistence import trust_file_lock

        path = tmp_path / "trust.json"
        app = _app(path)
        event = _register(app)
        app.trust.opt_in(SUBJECT, _hash(app, event.provider_id))
        with trust_file_lock(path):
            assert app.persist_trust() is False  # waited briefly, then gave up
        assert app.persist_trust() is True  # the journal was kept, so it lands now
        assert load_trust(path).is_opted_in(SUBJECT, _hash(app, event.provider_id))

    def test_the_CLI_refuses_while_the_hub_holds_the_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import vam_mcp.cli as cli_module
        from vam_mcp.trust_persistence import trust_file_lock

        monkeypatch.setattr(cli_module, "CLI_LOCK_TIMEOUT_SEC", 0.1)
        path = tmp_path / "trust.json"
        with trust_file_lock(path):
            code = run_cli(["trust", "opt-in", SUBJECT, "--hash", "a" * 64, "--file", str(path)])
        assert code == 1
        assert "busy" in capsys.readouterr().out
        assert not load_trust(path).is_opted_in(SUBJECT, "a" * 64)

    def test_each_writer_uses_its_OWN_temporary_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import vam_mcp.trust_persistence as tp

        temps: list[str] = []
        real = os.replace

        def spy(src: Any, dst: Any) -> None:
            temps.append(str(src))
            real(src, dst)

        monkeypatch.setattr(os, "replace", spy)
        tp.save_trust(TrustStore(), tmp_path / "trust.json")
        tp.save_trust(TrustStore(), tmp_path / "trust.json")
        assert len(temps) == 2 and temps[0] != temps[1]


def test_no_test_env_can_resolve_to_the_users_REAL_trust_file() -> None:
    # Guards the conftest fixture that isolates the state dir: a test's bare `env={...}` and the
    # process env must both land in an isolated dir, never the user's real state dir.
    real_dirs = {Path.home() / "AppData" / "Local" / "vam-mcp", Path.home() / ".local" / "state"}
    for env in ({}, {ENV_SELF_PROVISION: "false"}, None):
        resolved = resolve_trust_path(env).resolve()
        assert not any(resolved.is_relative_to(d.resolve()) for d in real_dirs), resolved
