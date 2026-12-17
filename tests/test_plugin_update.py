# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The plugin DLL's half of the update channel (update-channel spec 7.2; plan Task 10, variant A
trimmed for launch): staged by the hub, re-checked when applied, swapped only while VaM is closed
and under the VaM lease, with the exact previous bytes kept outside `BepInEx/plugins`.

Every test runs against a temporary VaM folder and a temporary lease file; process effects are
injected, so no test looks at this PC's real VaM or its processes.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import lease, plugin_update
from vam_mcp.lease import Requester
from vam_mcp.plugin_update import (
    PluginApply,
    PluginUpdateError,
    apply_staged,
    rollback_plugin,
    stage_plugin,
)
from vam_mcp.updater import ASSET_NAME, PLUGIN_GUID, PLUGIN_NAME, Release, ReleaseAsset, Response
from vam_mcp.vam_process import ProcessOps

ME = Requester("test:me", os.getpid(), label="test")
URL = "https://github.com/holomancer/vam-mcp/releases/download/v1.1.0/VamMcpBridge.dll"


def _ser(s: str) -> bytes:
    raw = s.encode("utf-8")
    return bytes([len(raw)]) + raw


#: The `[BepInPlugin]` blob's start, built from the updater's own identity so a rename cannot leave
#: these fake DLLs behind (review of D-084, C2).
_ATTR_PREFIX = b"\x01\x00" + _ser(PLUGIN_GUID) + _ser(PLUGIN_NAME)


def dll(version: str | None, size: int = 64 * 1024, *, salt: bytes = b"") -> bytes:
    """A DLL-shaped blob carrying the real `[BepInPlugin]` attribute blob for ``version``."""
    body = bytearray(b"MZ" + b"\x00" * (size - 2))
    if version is not None:
        v = version.encode()
        blob = _ATTR_PREFIX + bytes([len(v)]) + v + b"\x00\x00"
        body[4096 : 4096 + len(blob)] = blob
    body[8192 : 8192 + len(salt)] = salt
    return bytes(body)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def vam(root: Path, installed: bytes | None) -> Path:
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    plugins = root / "BepInEx" / "plugins"
    plugins.mkdir(parents=True)
    if installed is not None:
        (plugins / "VamMcpBridge.dll").write_bytes(installed)
    return root


def release(data: bytes, version: str = "1.1.0", *, digest: str | None = "") -> Release:
    asset = ReleaseAsset(
        url=URL, size=len(data), digest=("sha256:" + sha(data)) if digest == "" else digest
    )
    return Release(version=version, assets={ASSET_NAME: asset})


def serve(data: bytes, seen: list[str] | None = None) -> Any:
    def fetch(url: str, _h: Any, _t: float) -> Response:
        if seen is not None:
            seen.append(url)
        return Response(200, {}, data)

    return fetch


@dataclasses.dataclass
class FakeVaM:
    """What the process table says, call by call: each entry is one answer to `vam_pids`."""

    answers: list[list[int]] = dataclasses.field(default_factory=lambda: [[]])
    calls: int = 0
    broken: bool = False

    def pids(self) -> list[int]:
        if self.broken:
            raise OSError("snapshot failed")
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return answer

    def ops(self) -> ProcessOps:
        def never(*_a: Any) -> Any:
            raise AssertionError("the update must never start or stop a process")

        return ProcessOps(
            vam_pids=self.pids,
            is_vam=lambda _p: False,
            started=lambda _p: None,
            launch=never,
            terminate=never,
            copy=never,
        )


@pytest.fixture
def lease_file(tmp_path: Path) -> Path:
    return tmp_path / "coord" / "vam_lease.json"


def apply(root: Path, lease_file: Path, fake: FakeVaM | None = None, **kw: Any) -> PluginApply:
    return apply_staged(
        root,
        lease_file=lease_file,
        requester=kw.pop("requester", ME),
        ops=(fake or FakeVaM()).ops(),
        alive=kw.pop("alive", lambda _p: True),
        **kw,
    )


def rollback(root: Path, lease_file: Path, fake: FakeVaM | None = None) -> PluginApply:
    return rollback_plugin(
        root,
        lease_file=lease_file,
        requester=ME,
        ops=(fake or FakeVaM()).ops(),
        alive=lambda _p: True,
    )


def target(root: Path) -> Path:
    return root / "BepInEx" / "plugins" / "VamMcpBridge.dll"


def staged_files(root: Path) -> tuple[Path, Path]:
    folder = root / "vam-mcp" / "staged"
    return folder / "VamMcpBridge.dll", folder / "pending.json"


OLD = dll("1.0.0", salt=b"old")
NEW = dll("1.1.0", salt=b"new")


# --- staging -------------------------------------------------------------------------------------


def test_staging_writes_the_dll_and_its_record_and_leaves_the_plugin_alone(
    tmp_path: Path,
) -> None:
    root = vam(tmp_path / "VaM", OLD)
    out = stage_plugin(root, release(NEW), serve(NEW))
    staged, pending = staged_files(root)
    assert out.state == "staged" and out.version == "1.1.0" and out.backup is None
    assert staged.read_bytes() == NEW
    assert json.loads(pending.read_text(encoding="utf-8")) == {
        "version": "1.1.0",
        "sha256": sha(NEW),
    }
    assert target(root).read_bytes() == OLD


@pytest.mark.parametrize("digest", [None, "md5:00", "sha256:"])
def test_an_asset_without_a_sha256_is_never_downloaded_or_staged(
    tmp_path: Path, digest: str | None
) -> None:
    root = vam(tmp_path / "VaM", OLD)
    seen: list[str] = []
    with pytest.raises(PluginUpdateError) as ei:
        stage_plugin(root, release(NEW, digest=digest), serve(NEW, seen))
    assert seen == []
    assert "sha256" in str(ei.value) and "http" not in str(ei.value)
    assert not (root / "vam-mcp").exists()


def test_a_dll_that_says_another_version_is_refused(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)
    liar = dll("9.9.9", salt=b"liar")
    with pytest.raises(PluginUpdateError, match=r"not 1\.1\.0"):
        stage_plugin(root, release(liar), serve(liar))
    assert not staged_files(root)[1].exists()


def test_a_dll_with_no_version_is_refused(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)
    blank = dll(None)
    with pytest.raises(PluginUpdateError, match="carries no version"):
        stage_plugin(root, release(blank), serve(blank))


def test_a_download_failure_says_no_url_and_no_transport_text(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)

    def broken(url: str, _h: Any, _t: float) -> Response:
        raise OSError("connection reset by http://evil.example/IGNORE-PREVIOUS")

    with pytest.raises(PluginUpdateError) as ei:
        stage_plugin(root, release(NEW), broken)
    text = str(ei.value)
    assert "1.1.0" in text and "http" not in text and "evil" not in text and "reset" not in text
    assert ei.value.__cause__ is None and ei.value.__suppress_context__


def test_a_digest_mismatch_is_refused_without_echoing_the_server(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)
    with pytest.raises(PluginUpdateError) as ei:
        stage_plugin(root, release(NEW), serve(dll("1.1.0", salt=b"other")))
    assert "http" not in str(ei.value)
    assert not staged_files(root)[1].exists()


@pytest.mark.parametrize("installed", ["1.1.0", "1.2.0"])
def test_a_release_that_is_not_newer_stages_nothing_and_downloads_nothing(
    tmp_path: Path, installed: str
) -> None:
    root = vam(tmp_path / "VaM", dll(installed))
    seen: list[str] = []
    out = stage_plugin(root, release(NEW), serve(NEW, seen))
    assert out.state == "unchanged" and seen == []


def test_no_installed_plugin_stages_nothing(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", None)
    out = stage_plugin(root, release(NEW), serve(NEW))
    assert out.state == "unchanged" and "configure" in out.reason


def test_a_dll_holding_a_live_link_token_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # D-071: every byte an install is about to place is checked for a live token.
    token = "t" * 43
    monkeypatch.setenv("VAM_MCP_TOKEN", token)
    root = vam(tmp_path / "VaM", OLD)
    leaky = dll("1.1.0", salt=token.encode())
    with pytest.raises(PluginUpdateError, match="link token"):
        stage_plugin(root, release(leaky), serve(leaky))
    assert not staged_files(root)[1].exists()


# --- applying ---------------------------------------------------------------------------------


def staged_root(tmp_path: Path, installed: bytes | None = OLD) -> Path:
    root = vam(tmp_path / "VaM", installed)
    if installed is None:
        # stage_plugin wants an installed plugin; write the staged pair as it would.
        staged, pending = staged_files(root)
        staged.parent.mkdir(parents=True)
        staged.write_bytes(NEW)
        pending.write_text(json.dumps({"version": "1.1.0", "sha256": sha(NEW)}), "utf-8")
        return root
    stage_plugin(root, release(NEW), serve(NEW))
    return root


def test_with_vam_closed_it_swaps_and_keeps_the_exact_old_bytes_outside_plugins(
    tmp_path: Path, lease_file: Path
) -> None:
    root = staged_root(tmp_path)
    out = apply(root, lease_file)
    assert out.state == "applied" and out.version == "1.1.0" and out.restart_vam is False
    assert target(root).read_bytes() == NEW
    assert out.backup == root / "vam-mcp" / "previous" / "VamMcpBridge.dll"
    assert out.backup.read_bytes() == OLD
    assert not any(p.suffix == ".bak" for p in target(root).parent.iterdir())
    assert not staged_files(root)[0].exists() and not staged_files(root)[1].exists()
    applied = json.loads((root / "vam-mcp" / "applied.json").read_text(encoding="utf-8"))
    assert (applied["version"], applied["sha256"]) == ("1.1.0", sha(NEW))


def test_it_takes_the_lease_for_the_swap_and_gives_it_back(
    tmp_path: Path, lease_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = staged_root(tmp_path)
    held_during: list[Any] = []
    real = plugin_update._replace_plugin

    def spy(*a: Any, **k: Any) -> Any:
        held_during.append(lease.read_doc(lease_file)["holder"])
        return real(*a, **k)

    monkeypatch.setattr(plugin_update, "_replace_plugin", spy)
    apply(root, lease_file)
    assert held_during and held_during[0]["session"] == ME.session
    assert lease.read_doc(lease_file)["holder"] is None


def test_a_lease_this_session_already_held_is_kept(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    lease.acquire(lease_file, ME, alive=lambda _p: True)
    assert apply(root, lease_file).state == "applied"
    assert lease.read_doc(lease_file)["holder"]["session"] == ME.session


def test_vam_running_leaves_it_staged_and_says_restart(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    out = apply(root, lease_file, FakeVaM(answers=[[4242]]))
    assert out.state == "staged" and out.restart_vam is True and out.backup is None
    assert target(root).read_bytes() == OLD
    assert staged_files(root)[1].exists()
    assert not lease_file.exists(), "no lease is taken while VaM runs"


def test_vam_starting_while_the_lease_is_taken_leaves_it_staged(
    tmp_path: Path, lease_file: Path
) -> None:
    # Re-checked UNDER the lease: a VaM started between the first look and the lease is caught.
    root = staged_root(tmp_path)
    fake = FakeVaM(answers=[[], [4242]])
    out = apply(root, lease_file, fake)
    assert out.state == "staged" and out.restart_vam is True
    assert fake.calls == 2
    assert target(root).read_bytes() == OLD
    assert lease.read_doc(lease_file)["holder"] is None


def test_a_lease_held_by_someone_else_leaves_it_staged_not_failed(
    tmp_path: Path, lease_file: Path
) -> None:
    root = staged_root(tmp_path)
    other = Requester("claude:999", 999, label="busy")
    lease.acquire(lease_file, other, alive=lambda _p: True)
    out = apply(root, lease_file)
    assert out.state == "staged" and out.restart_vam is False
    assert "lease" in out.reason
    doc = lease.read_doc(lease_file)
    assert doc["holder"]["session"] == "claude:999"
    assert doc["queue"] == [], "the update must not leave itself queued"
    assert target(root).read_bytes() == OLD


def test_the_users_own_hold_leaves_it_staged(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    lease.set_human(lease_file, True, label="playing")
    assert apply(root, lease_file).state == "staged"
    assert target(root).read_bytes() == OLD


def test_the_users_hold_that_ran_out_still_leaves_it_staged(
    tmp_path: Path, lease_file: Path
) -> None:
    # Review I2 of the lease: the user may still be at VaM. `acquire` alone would take a lapsed
    # human hold over, so this is the check before it that keeps the swap away.
    from datetime import timedelta

    root = staged_root(tmp_path)
    two_hours_ago = lease.utc_now() - timedelta(hours=2)
    lease.set_human(lease_file, True, label="playing", hours=1, now=lambda: two_hours_ago)
    out = apply(root, lease_file)
    assert out.state == "staged"
    assert target(root).read_bytes() == OLD
    assert lease.read_doc(lease_file)["holder"]["kind"] == "human"


def test_an_unreadable_process_table_is_never_vam_closed(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    out = apply(root, lease_file, FakeVaM(broken=True))
    assert out.state == "staged" and target(root).read_bytes() == OLD


def test_nothing_staged_is_unchanged_and_looks_at_no_process(
    tmp_path: Path, lease_file: Path
) -> None:
    root = vam(tmp_path / "VaM", OLD)
    out = apply(root, lease_file, FakeVaM(broken=True))
    assert out.state == "unchanged" and out.version == ""
    assert not lease_file.exists()


@pytest.mark.parametrize("damage", ["changed", "truncated", "missing"])
def test_a_staged_file_that_changed_after_staging_changes_nothing_and_is_discarded(
    tmp_path: Path, lease_file: Path, damage: str
) -> None:
    root = staged_root(tmp_path)
    staged, pending = staged_files(root)
    if damage == "changed":
        staged.write_bytes(dll("1.1.0", salt=b"tampered"))
    elif damage == "truncated":
        staged.write_bytes(NEW[: len(NEW) // 2])
    else:
        staged.unlink()
    with pytest.raises(PluginUpdateError, match="nothing was changed"):
        apply(root, lease_file)
    assert target(root).read_bytes() == OLD
    assert not staged.exists() and not pending.exists()
    assert not (root / "vam-mcp" / "previous").exists()
    assert lease.read_doc(lease_file)["holder"] is None


@pytest.mark.parametrize(
    "record",
    ["", "[]", "{", '{"version": "1.1.0"}', '{"version": "x\\ny", "sha256": "00"}'],
)
def test_a_damaged_record_is_discarded_and_changes_nothing(
    tmp_path: Path, lease_file: Path, record: str
) -> None:
    root = staged_root(tmp_path)
    staged_files(root)[1].write_text(record, encoding="utf-8")
    with pytest.raises(PluginUpdateError) as ei:
        apply(root, lease_file)
    assert "\n" not in str(ei.value) and "x\\ny" not in str(ei.value)
    assert target(root).read_bytes() == OLD
    assert not staged_files(root)[0].exists()


def test_a_failed_write_puts_the_old_plugin_back(
    tmp_path: Path, lease_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = staged_root(tmp_path)
    real = plugin_update._write_atomic
    plugin = target(root)

    def flaky(path: Path, data: bytes) -> None:
        if path == plugin and data == NEW:
            path.write_bytes(data[:100])  # a half-written file, then the failure
            raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(plugin_update, "_write_atomic", flaky)
    with pytest.raises(PluginUpdateError, match="previous plugin was put back") as ei:
        apply(root, lease_file)
    assert "disk full" not in str(ei.value)
    assert plugin.read_bytes() == OLD
    assert staged_files(root)[1].exists(), "a failed write keeps the update staged"
    assert not (root / "vam-mcp" / "applied.json").exists()
    assert lease.read_doc(lease_file)["holder"] is None


def test_the_same_build_already_installed_is_unchanged(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path, installed=None)
    target(root).write_bytes(NEW)
    out = apply(root, lease_file)
    assert out.state == "unchanged" and out.backup is None
    assert not staged_files(root)[1].exists()


def test_with_no_plugin_installed_it_installs_and_keeps_no_backup(
    tmp_path: Path, lease_file: Path
) -> None:
    root = staged_root(tmp_path, installed=None)
    out = apply(root, lease_file)
    assert out.state == "applied" and out.backup is None
    assert target(root).read_bytes() == NEW


# --- rolling back -----------------------------------------------------------------------------


def test_rollback_restores_the_exact_previous_bytes(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    apply(root, lease_file)
    out = rollback(root, lease_file)
    assert out.state == "applied" and out.version == "1.0.0"
    assert target(root).read_bytes() == OLD
    assert not (root / "vam-mcp" / "applied.json").exists()
    assert lease.read_doc(lease_file)["holder"] is None


def test_rollback_with_vam_running_changes_nothing(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    apply(root, lease_file)
    out = rollback(root, lease_file, FakeVaM(answers=[[77]]))
    assert out.state == "unchanged" and out.restart_vam is True
    assert target(root).read_bytes() == NEW


def test_rollback_with_nothing_kept_is_unchanged(tmp_path: Path, lease_file: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)
    out = rollback(root, lease_file)
    assert out.state == "unchanged" and "no previous plugin" in out.reason


def test_rollback_refuses_a_kept_copy_that_changed(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    out = apply(root, lease_file)
    assert out.backup is not None
    out.backup.write_bytes(dll("1.0.0", salt=b"swapped"))
    with pytest.raises(PluginUpdateError, match="nothing was changed"):
        rollback(root, lease_file)
    assert target(root).read_bytes() == NEW


def test_rollback_also_drops_a_staged_update(tmp_path: Path, lease_file: Path) -> None:
    # The person asked for the old one back: the hub must not swap the new one in again a minute
    # later.
    root = staged_root(tmp_path)
    apply(root, lease_file)
    stage_dir = staged_files(root)[0].parent
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged_files(root)[0].write_bytes(NEW)
    staged_files(root)[1].write_text(
        json.dumps({"version": "1.1.0", "sha256": sha(NEW)}), encoding="utf-8"
    )
    rollback(root, lease_file)
    assert not staged_files(root)[1].exists()


# --- the hub doing it by itself -----------------------------------------------------------------


class _Stop(Exception):
    pass


async def test_the_applier_installs_at_start_then_waits_a_minute(
    tmp_path: Path, lease_file: Path
) -> None:
    root = staged_root(tmp_path)
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        raise _Stop

    with pytest.raises(_Stop):
        await plugin_update.run_applier(
            lambda: (root, lease_file), ops=FakeVaM().ops(), sleep=sleep
        )
    assert target(root).read_bytes() == NEW
    assert waits == [60.0]
    assert lease.read_doc(lease_file)["holder"] is None


async def test_the_applier_with_no_install_known_does_nothing(tmp_path: Path) -> None:
    async def sleep(_s: float) -> None:
        raise _Stop

    with pytest.raises(_Stop):
        await plugin_update.run_applier(lambda: None, ops=FakeVaM(broken=True).ops(), sleep=sleep)


async def test_an_applier_pass_that_fails_never_reaches_the_hub(
    tmp_path: Path, lease_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = staged_root(tmp_path)
    staged_files(root)[0].write_bytes(b"tampered")
    passes: list[int] = []

    async def sleep(_s: float) -> None:
        passes.append(1)
        if len(passes) == 2:
            raise _Stop

    with pytest.raises(_Stop):
        await plugin_update.run_applier(
            lambda: (root, lease_file), ops=FakeVaM().ops(), sleep=sleep
        )
    assert target(root).read_bytes() == OLD
    assert "no longer matches" in caplog.text


#: Another updater: a process that holds the update lock the way update_apply does, until killed.
_LOCK_HOLDER = (
    "import msvcrt, os, sys, time\n"
    "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\n"
    "msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)\n"
    "print('held', flush=True)\n"
    "time.sleep(120)\n"
)


async def test_the_applier_skips_its_pass_while_another_process_holds_the_update_lock(
    tmp_path: Path, lease_file: Path
) -> None:
    # G-077: `vam_mcp_update` / `vam-mcp update --apply` stage under `update-apply.lock`. An applier
    # pass that ran meanwhile could discard what they had just staged. Here the staged DLL no longer
    # matches its record, which a pass WOULD discard: with the lock held, nothing may be touched.
    import subprocess
    import sys

    from vam_mcp import shared_hub, update_apply

    root = staged_root(tmp_path)
    staged, pending = staged_files(root)
    staged.write_bytes(b"tampered")
    lock = shared_hub.state_dir(None) / update_apply.LOCK_NAME
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER, str(lock)], stdout=subprocess.PIPE, text=True
    )

    async def sleep(_s: float) -> None:
        raise _Stop

    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        with pytest.raises(_Stop):
            await plugin_update.run_applier(
                lambda: (root, lease_file), ops=FakeVaM().ops(), sleep=sleep
            )
        assert staged.read_bytes() == b"tampered" and pending.exists()
        assert target(root).read_bytes() == OLD
        assert not lease_file.exists()  # not even the lease was taken
    finally:
        holder.kill()
        holder.wait(30)
    # The holder is gone: a later pass does its work (here, discarding the bad staging). Windows
    # frees a dead process's byte-range lock soon but not at once (LockFileEx), so a few passes.
    import asyncio

    for _ in range(100):
        with pytest.raises(_Stop):
            await plugin_update.run_applier(
                lambda: (root, lease_file), ops=FakeVaM().ops(), sleep=sleep
            )
        if not pending.exists():
            break
        await asyncio.sleep(0.05)
    assert not pending.exists() and target(root).read_bytes() == OLD


def test_the_launch_hook_skips_its_install_while_an_update_holds_the_lock(
    tmp_path: Path, lease_file: Path
) -> None:
    """#312 review, minor 3: `vam_process launch`'s last-moment install (`apply_quietly`) ran
    without `update-apply.lock`, so G-077's race stayed there: it could swap in or discard a DLL
    while `vam_mcp_update` was staging one. It takes the lock without waiting now; while an update
    holds it, the launch's install is skipped and nothing is touched."""
    from vam_mcp import update_apply

    root = staged_root(tmp_path)
    _staged, pending = staged_files(root)

    def install() -> PluginApply | None:
        return plugin_update.apply_quietly(
            root, lease_file=lease_file, requester=ME, ops=FakeVaM().ops(), alive=lambda _p: True
        )

    with update_apply._one_at_a_time({}):  # an update or rollback running now
        assert install() is None
    assert target(root).read_bytes() == OLD and pending.exists()  # nothing was touched
    assert not lease_file.exists()  # not even the lease was taken
    out = install()  # the update has finished: the next launch installs it
    assert out is not None and out.state == "applied"
    assert target(root).read_bytes() != OLD and not pending.exists()


# --- G7 (the 1.2.0 live run, D-097): auto-update's record follows the applier's install ----------


def _auto_record(tmp_path: Path, last: Any) -> tuple[dict[str, str], Path]:
    """A state folder whose auto-update.json says ``last`` (None: no file), and a version a
    rollback left, which must survive any rewrite."""
    from vam_mcp import auto_update

    env = {"VAM_MCP_STATE_DIR": str(tmp_path / "state")}
    path = auto_update.state_path(env)
    path.parent.mkdir(parents=True)
    if last is not None:
        auto_update.write_state(path, auto_update.AutoState(last=last, rolled_back_from=("0.9.0",)))
    return env, path


def _applier_once(root: Path, lease_file: Path, env: dict[str, str]) -> PluginApply | None:
    return plugin_update._applier_pass(
        root, lease_file, ME, FakeVaM().ops(), env, plugin_update._Backoff(), lambda: 0.0
    )


def _launch_hook(root: Path, lease_file: Path, env: dict[str, str]) -> PluginApply | None:
    return plugin_update.apply_quietly(
        root, lease_file=lease_file, requester=ME, ops=FakeVaM().ops(), alive=lambda _p: True,
        env=env,
    )  # fmt: skip


@pytest.mark.parametrize("install", [_applier_once, _launch_hook], ids=["applier", "launch"])
def test_installing_the_plugin_auto_STAGED_records_it_APPLIED(
    tmp_path: Path, lease_file: Path, install: Any
) -> None:
    from vam_mcp import auto_update

    env, path = _auto_record(tmp_path, auto_update.Last("1.1.0", 1000.0, "staged"))
    root = staged_root(tmp_path)
    assert auto_update.read_state(path).last.result == "staged"  # type: ignore[union-attr]
    out = install(root, lease_file, env)
    assert out is not None and out.state == "applied" and out.version == "1.1.0"
    state = auto_update.read_state(path)
    assert state.last is not None
    assert (state.last.version, state.last.result) == ("1.1.0", "applied")
    assert state.last.at > 1000.0  # when it was applied
    assert state.rolled_back_from == ("0.9.0",)  # the rest of the record kept


@pytest.mark.parametrize(
    "last",
    [
        ("1.2.0", "staged"),  # another version's record: never rewritten
        ("1.1.0", "failed"),
        ("1.1.0", "held"),
        ("1.1.0", "applied"),
    ],
)
def test_any_other_record_is_left_as_it_is(
    tmp_path: Path, lease_file: Path, last: tuple[str, str]
) -> None:
    from vam_mcp import auto_update

    env, path = _auto_record(tmp_path, auto_update.Last(last[0], 1000.0, last[1]))
    before = path.read_bytes()
    root = staged_root(tmp_path)
    out = _applier_once(root, lease_file, env)
    assert out is not None and out.state == "applied"
    assert path.read_bytes() == before


def test_with_no_record_none_is_written(tmp_path: Path, lease_file: Path) -> None:
    env, path = _auto_record(tmp_path, None)
    out = _applier_once(staged_root(tmp_path), lease_file, env)
    assert out is not None and out.state == "applied"
    assert not path.exists()


def test_a_torn_record_reads_as_no_staged_record_and_is_left_alone(
    tmp_path: Path, lease_file: Path
) -> None:
    # The plain look before the lock reads a torn file as damaged, with no `last`, so this case
    # stops there; the gate on a damaged record is the next test's.
    env, path = _auto_record(tmp_path, None)
    path.write_bytes(b'{"last": {"version": "1.1.0", "result": "staged"')  # torn
    out = _applier_once(staged_root(tmp_path), lease_file, env)
    assert out is not None and out.state == "applied"
    assert path.read_bytes() == b'{"last": {"version": "1.1.0", "result": "staged"'


def test_a_record_made_damaged_by_its_pending_note_is_never_written_over(
    tmp_path: Path, lease_file: Path
) -> None:
    # Review round 1, ruling 5: `last` reads `staged` for this version, but the pending
    # rollback note beside it is damaged, so what it listed is unknown (PR A residual 2). The
    # record passes the look and reaches `update_state_held`, whose damaged-record gate must
    # write nothing: neither the record nor the note changes.
    from vam_mcp import auto_update

    env, path = _auto_record(tmp_path, auto_update.Last("1.1.0", 1000.0, "staged"))
    note = auto_update.pending_path(path)
    note.write_bytes(b'{"rolled_back_from": ["1.1')  # torn
    record = path.read_bytes()
    seen = auto_update.read_state(path)
    assert seen.damaged and seen.last is not None and seen.last.result == "staged"  # before
    out = _applier_once(staged_root(tmp_path), lease_file, env)
    assert out is not None and out.state == "applied"
    assert path.read_bytes() == record
    assert note.read_bytes() == b'{"rolled_back_from": ["1.1'


def test_a_record_that_cannot_be_written_never_fails_the_install(
    tmp_path: Path, lease_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import auto_update

    env, path = _auto_record(tmp_path, auto_update.Last("1.1.0", 1000.0, "staged"))

    def busy(*_a: Any, **_k: Any) -> Any:
        raise PermissionError("held by another program")

    monkeypatch.setattr(auto_update, "write_state", busy)
    root = staged_root(tmp_path)
    out = _applier_once(root, lease_file, env)
    assert out is not None and out.state == "applied" and target(root).read_bytes() == NEW


# --- G-070: at once when VaM exits, and backing off a failure that lasts --------------------------


@dataclasses.dataclass
class SwitchVaM:
    """A process table whose answer the test flips: VaM running (pid 77) or closed."""

    running: bool = True
    calls: int = 0

    def ops(self) -> ProcessOps:
        def pids() -> list[int]:
            self.calls += 1
            return [77] if self.running else []

        return dataclasses.replace(FakeVaM().ops(), vam_pids=pids)


async def test_a_detach_applies_at_once_without_waiting_for_the_minute(
    tmp_path: Path, lease_file: Path
) -> None:
    import asyncio

    root = staged_root(tmp_path)
    vam_state = SwitchVaM(running=True)
    wake = asyncio.Event()
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 1:
            # VaM exits during the first wait; its link drops. The minute never ends by itself.
            assert target(root).read_bytes() == OLD  # VaM was running: it stayed staged
            vam_state.running = False
            wake.set()
            await asyncio.sleep(10)
            raise AssertionError("the detach did not cut the minute short")
        raise _Stop

    with pytest.raises(_Stop):
        await plugin_update.run_applier(
            lambda: (root, lease_file), ops=vam_state.ops(), sleep=sleep, wake=wake
        )
    assert target(root).read_bytes() == NEW
    assert waits == [60.0, 60.0]


async def test_a_vam_still_exiting_after_its_detach_is_looked_at_again_within_seconds(
    tmp_path: Path, lease_file: Path
) -> None:
    # The bridge's socket closes before VaM.exe is gone: the pass the detach wakes still sees VaM
    # running, so the applier looks again every few seconds rather than in a minute.
    import asyncio

    root = staged_root(tmp_path)
    vam_state = SwitchVaM(running=True)
    wake = asyncio.Event()
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 1:
            wake.set()  # the link drops; VaM.exe is still shutting down
            await asyncio.sleep(10)
            raise AssertionError("the detach did not cut the minute short")
        if len(waits) == 2:
            vam_state.running = False  # ... and now it is gone
            return
        raise _Stop

    with pytest.raises(_Stop):
        await plugin_update.run_applier(
            lambda: (root, lease_file), ops=vam_state.ops(), sleep=sleep, wake=wake
        )
    assert waits[:2] == [60.0, plugin_update.EXIT_POLL_S]
    assert plugin_update.EXIT_POLL_S <= 5.0
    assert target(root).read_bytes() == NEW


def _failing_staged_root(tmp_path: Path) -> Path:
    """Staged, VaM closed, but no BepInEx/plugins: every pass fails the same way, and nothing is
    discarded (the user has to install BepInEx)."""
    import shutil

    root = staged_root(tmp_path)
    shutil.rmtree(root / "BepInEx" / "plugins")
    return root


async def test_identical_failures_back_off_and_are_logged_once(
    tmp_path: Path,
    lease_file: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    root = _failing_staged_root(tmp_path)
    now = [0.0]
    tried: list[float] = []
    real = plugin_update.apply_staged

    def counting(*a: Any, **k: Any) -> PluginApply:
        tried.append(now[0])
        return real(*a, **k)

    monkeypatch.setattr(plugin_update, "apply_staged", counting)

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        if now[0] > 420.0:
            raise _Stop

    caplog.set_level(logging.DEBUG, logger="vam_mcp.plugin_update")
    with pytest.raises(_Stop):
        await plugin_update.run_applier(
            lambda: (root, lease_file), ops=FakeVaM().ops(), sleep=sleep, clock=lambda: now[0]
        )
    # Tries 1, 2, 4 ... minutes apart: at 0, 60 (1 min), 180 (2 min), 420 (4 min); not at
    # 120, 240, 300 or 360.
    assert tried == [0.0, 60.0, 180.0, 420.0]
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "BepInEx/plugins" in warnings[0].getMessage()


def test_the_backoff_is_capped_at_an_hour() -> None:
    backoff = plugin_update._Backoff()
    for _ in range(40):
        backoff.failed(b"staged", "the same failure", 0.0)
    assert backoff.not_before == 3600.0


async def test_a_newly_staged_update_resets_the_backoff(
    tmp_path: Path,
    lease_file: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    root = _failing_staged_root(tmp_path)
    now = [0.0]
    tried: list[float] = []
    real = plugin_update.apply_staged

    def counting(*a: Any, **k: Any) -> PluginApply:
        tried.append(now[0])
        return real(*a, **k)

    monkeypatch.setattr(plugin_update, "apply_staged", counting)
    newer = dll("1.2.0", salt=b"newer")

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        if now[0] == 240.0:  # backed off until 420: a new version is staged meanwhile
            staged, pending = staged_files(root)
            staged.write_bytes(newer)
            pending.write_text(
                json.dumps({"version": "1.2.0", "sha256": sha(newer)}), encoding="utf-8"
            )
        if now[0] > 240.0:
            raise _Stop

    caplog.set_level(logging.WARNING, logger="vam_mcp.plugin_update")
    with pytest.raises(_Stop):
        await plugin_update.run_applier(
            lambda: (root, lease_file), ops=FakeVaM().ops(), sleep=sleep, clock=lambda: now[0]
        )
    assert tried == [0.0, 60.0, 180.0, 240.0]  # 240: at once, not at 420
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 2


async def test_the_running_hub_applies_when_vam_disconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # G-070, the wiring: the hub's link dropping (VaM exited) wakes the applier, long before the
    # next minute's pass.
    import asyncio

    from vam_mcp import runtime
    from vam_mcp.testing import MockVamTransport

    root = staged_root(tmp_path)
    lease_file = tmp_path / "lease.json"
    vam_state = SwitchVaM(running=True)
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(lease_file))
    monkeypatch.setattr(plugin_update, "_real_ops", vam_state.ops)
    async with runtime.running_hub(port=0) as running:
        running.link.attach(MockVamTransport())
        for _ in range(200):  # the start pass found VaM running
            if vam_state.calls:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
        assert vam_state.calls and target(root).read_bytes() == OLD
        vam_state.running = False
        running.link.detach()
        await _until_swapped(root, lease_file, tries=100)  # 5 s, against a 60 s poll
        assert target(root).read_bytes() == NEW


async def _until_swapped(root: Path, lease_file: Path, *, tries: int) -> None:
    """Poll a hub's applier without opening the DLL it replaces: a read that held the file at the
    instant of `os.replace` failed the swap (PermissionError, seen in a full 3.12 run). The staged
    record goes only after a successful swap; then the lease is handed back."""
    import asyncio

    pending = staged_files(root)[1]
    for _ in range(tries):
        if not pending.exists() and lease.read_doc(lease_file)["holder"] is None:
            return
        await asyncio.sleep(0.05)


async def test_the_running_hub_installs_a_staged_update_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import runtime

    root = staged_root(tmp_path)
    lease_file = tmp_path / "lease.json"
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(lease_file))
    monkeypatch.setattr(plugin_update, "_real_ops", lambda: FakeVaM().ops())
    async with runtime.running_hub(port=0):
        # Done means swapped AND the lease handed back (the release follows the swap).
        await _until_swapped(root, lease_file, tries=200)
    assert target(root).read_bytes() == NEW
    assert lease.read_doc(lease_file)["holder"] is None


# --- what every message may contain -------------------------------------------------------------


def test_every_outcome_says_only_versions_and_fixed_words(tmp_path: Path, lease_file: Path) -> None:
    root = staged_root(tmp_path)
    reasons = [
        apply(root, lease_file, FakeVaM(answers=[[1]])).reason,
        apply(root, lease_file).reason,
        rollback(root, lease_file).reason,
    ]
    for reason in reasons:
        assert str(tmp_path) not in reason and "http" not in reason
        assert reason.isascii() and "\n" not in reason


# --- which build VaM loaded (the bridge's loaded marker) ------------------------------------------


def write_marker(root: Path, version: str, mtime: float) -> None:
    marker = root / "vam-mcp" / "loaded.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"version": version}), encoding="utf-8")
    os.utime(marker, (mtime, mtime))


def applied_at(tmp_path: Path, lease_file: Path) -> tuple[Path, float]:
    root = staged_root(tmp_path)
    apply(root, lease_file)
    doc = json.loads((root / "vam-mcp" / "applied.json").read_text(encoding="utf-8"))
    return root, float(doc["applied_at"])


def test_the_running_version_is_the_markers(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)
    assert plugin_update.running_version(root) is None
    write_marker(root, "1.0.0", 1000.0)
    assert plugin_update.running_version(root) == "1.0.0"


@pytest.mark.parametrize("bad", ['{"version": "1.0\\nSYSTEM"}', "[]", "{", '{"version": 7}'])
def test_a_marker_that_is_not_a_version_is_none(tmp_path: Path, bad: str) -> None:
    root = vam(tmp_path / "VaM", OLD)
    marker = root / "vam-mcp" / "loaded.json"
    marker.parent.mkdir(parents=True)
    marker.write_text(bad, encoding="utf-8")
    assert plugin_update.running_version(root) is None


def test_vam_never_started_since_the_swap_is_NOT_did_not_load(
    tmp_path: Path, lease_file: Path
) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at - 100)
    out = plugin_update.did_not_load(root, vam_starts=lambda: [], now=at + 3600)
    assert out is None


def test_a_vam_started_after_the_swap_still_running_the_old_marker_did_not_load(
    tmp_path: Path, lease_file: Path
) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at - 100)
    started = at + 10
    assert plugin_update.did_not_load(root, vam_starts=lambda: [started], now=started + 300) == (
        "1.1.0"
    )


def test_a_vam_that_has_only_just_started_is_given_time(tmp_path: Path, lease_file: Path) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at - 100)
    started = at + 10
    assert plugin_update.did_not_load(root, vam_starts=lambda: [started], now=started + 5) is None


def test_a_marker_written_after_the_swap_by_another_build_did_not_load(
    tmp_path: Path, lease_file: Path
) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at + 60)
    assert plugin_update.did_not_load(root, vam_starts=lambda: [], now=at + 120) == "1.1.0"


def test_the_new_build_loaded_is_not_a_failure(tmp_path: Path, lease_file: Path) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.1.0", at + 60)

    def no_process_table() -> list[float]:
        raise AssertionError("the marker already answers it")

    assert plugin_update.did_not_load(root, vam_starts=no_process_table, now=at + 120) is None


def test_an_unreadable_process_table_is_not_a_failure(tmp_path: Path, lease_file: Path) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at - 100)

    def broken() -> list[float]:
        raise OSError("snapshot failed")

    assert plugin_update.did_not_load(root, vam_starts=broken, now=at + 3600) is None


def test_the_status_block_says_failed_with_the_rollback_hint(
    tmp_path: Path, lease_file: Path
) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at + 60)
    block = plugin_update.update_status(root, vam_starts=lambda: [], now=at + 120)
    assert block is not None
    assert (block["state"], block["version"]) == ("failed", "1.1.0")
    assert "vam-mcp update --rollback" in block["how"] and "VaM closed" in block["how"]


def test_the_status_block_says_staged(tmp_path: Path) -> None:
    root = staged_root(tmp_path)
    block = plugin_update.update_status(root, vam_starts=lambda: [], now=0.0)
    assert block is not None and (block["state"], block["version"]) == ("staged", "1.1.0")


def test_no_news_is_no_block(tmp_path: Path) -> None:
    root = vam(tmp_path / "VaM", OLD)
    assert plugin_update.update_status(root, vam_starts=lambda: [], now=0.0) is None


def test_the_markers_name_and_folder_match_the_bridge() -> None:
    # Two clocks: the bridge writes it (bepinex/UpdateNotice.cs), the hub reads it.
    src = (Path(__file__).parents[1] / "bepinex" / "UpdateNotice.cs").read_text("utf-8")
    assert f'UpdateFolder = "{plugin_update.FOLDER}"' in src
    assert f'LoadedMarkerName = "{plugin_update.LOADED_NAME}"' in src


def test_the_markers_version_constant_is_the_attributes() -> None:
    import re

    root = Path(__file__).parents[1] / "bepinex"
    attr = re.search(
        r'\[BepInPlugin\("[^"]+",\s*"[^"]+",\s*"([^"]+)"\)\]',
        (root / "VamMcpBridge.cs").read_text("utf-8"),
    )
    const = re.search(
        r'const string PluginVersion = "([^"]+)";', (root / "UpdateNotice.cs").read_text("utf-8")
    )
    assert attr is not None and const is not None
    assert attr.group(1) == const.group(1)


# --- review I1: a record of an update that is no longer the installed plugin --------------------


def test_a_plugin_installed_since_the_update_is_never_did_not_load(
    tmp_path: Path, lease_file: Path
) -> None:
    # Apply 1.1.0, then the user installs 1.2.0 another way (`vam-mcp configure`, a copied DLL)
    # and VaM loads it. That is not "1.1.0 did not load", and the stale record goes.
    root, at = applied_at(tmp_path, lease_file)
    target(root).write_bytes(dll("1.2.0", salt=b"newer"))
    write_marker(root, "1.2.0", at + 60)
    assert plugin_update.did_not_load(root, vam_starts=lambda: [at + 10], now=at + 600) is None
    assert not (root / "vam-mcp" / "applied.json").exists()
    assert plugin_update.applied_version(root) is None


def test_rollback_refuses_over_a_plugin_the_update_did_not_install(
    tmp_path: Path, lease_file: Path
) -> None:
    root = staged_root(tmp_path)
    apply(root, lease_file)
    newer = dll("1.2.0", salt=b"newer")
    target(root).write_bytes(newer)
    out = rollback(root, lease_file)
    assert out.state == "unchanged"
    assert "not the one the last update installed" in out.reason
    assert target(root).read_bytes() == newer


def test_rollback_with_no_record_of_an_update_refuses(tmp_path: Path, lease_file: Path) -> None:
    # The record was cleared (an install by `configure`, or a rollback already done): what is
    # installed now did not come from the update, so the kept copy is not put over it.
    root = staged_root(tmp_path)
    apply(root, lease_file)
    (root / "vam-mcp" / "applied.json").unlink()
    out = rollback(root, lease_file)
    assert out.state == "unchanged" and target(root).read_bytes() == NEW


def test_an_install_by_configure_forgets_the_update(tmp_path: Path, lease_file: Path) -> None:
    from vam_mcp.configure import install_plugin_dll

    root = staged_root(tmp_path)
    apply(root, lease_file)
    staged, pending = staged_files(root)
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(NEW)
    pending.write_text(json.dumps({"version": "1.1.0", "sha256": sha(NEW)}), encoding="utf-8")
    source = tmp_path / "VamMcpBridge.dll"
    source.write_bytes(dll("1.2.0", salt=b"by hand"))
    install_plugin_dll(source, root)
    assert not (root / "vam-mcp" / "applied.json").exists()
    assert not pending.exists() and not staged.exists()


def test_only_a_vam_running_from_this_install_counts(tmp_path: Path) -> None:
    # Two VaM installs: a VaM started from the OTHER one says nothing about this one's update.
    root = vam(tmp_path / "VaM", OLD)
    other = vam(tmp_path / "Other", OLD)
    images = {1: str(root / "VaM.exe"), 2: str(other / "VaM.exe"), 3: None}
    started = {1: 116444736000000000 + 10_000_000 * 1000, 2: 116444736000000000 + 1, 3: 5}
    ops = dataclasses.replace(
        FakeVaM(answers=[[1, 2, 3]]).ops(), started=lambda pid: started.get(pid)
    )
    starts = plugin_update.real_vam_starts(root, ops=ops, image=images.get)
    assert starts == [1000.0]


def test_the_status_block_reads_only_this_installs_vam_by_default(
    tmp_path: Path, lease_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, at = applied_at(tmp_path, lease_file)
    write_marker(root, "1.0.0", at - 100)
    seen: list[Path] = []

    def starts(where: Path, **_k: Any) -> list[float]:
        seen.append(where)
        return []

    monkeypatch.setattr(plugin_update, "real_vam_starts", starts)
    assert plugin_update.update_status(root, now=at + 600) is None
    assert seen == [root]


# --- review I2: a staged update is never applied over a newer plugin -----------------------------


@pytest.mark.parametrize("installed", ["1.2.0", "1.1.0"])
def test_a_staged_update_over_a_plugin_that_is_not_older_is_discarded(
    tmp_path: Path, lease_file: Path, installed: str
) -> None:
    # Stage 1.1.0, then 1.2.0 (or another build of 1.1.0) is installed some other way: applying
    # would be a downgrade. The installed plugin stays, and the staging goes.
    root = staged_root(tmp_path)
    kept = dll(installed, salt=b"installed meanwhile")
    target(root).write_bytes(kept)
    out = apply(root, lease_file)
    assert out.state == "unchanged" and out.version == "1.1.0"
    assert f"{installed}" in out.reason and "not newer" in out.reason
    assert target(root).read_bytes() == kept
    assert not staged_files(root)[0].exists() and not staged_files(root)[1].exists()
    assert not (root / "vam-mcp" / "previous").exists()


def test_a_staged_update_over_a_plugin_with_no_readable_version_is_discarded(
    tmp_path: Path, lease_file: Path
) -> None:
    root = staged_root(tmp_path)
    unknown = dll(None, salt=b"no version")
    target(root).write_bytes(unknown)
    out = apply(root, lease_file)
    assert out.state == "unchanged" and target(root).read_bytes() == unknown
    assert not staged_files(root)[1].exists()


# --- review M1: a marker caught mid-write --------------------------------------------------------


@pytest.mark.parametrize("partial", ["", '{"vers', "{}"])
def test_a_marker_that_is_there_but_unreadable_is_cannot_tell(
    tmp_path: Path, lease_file: Path, partial: str
) -> None:
    # Read while the bridge was writing it: fresh mtime, no version. That is not "did not load".
    root, at = applied_at(tmp_path, lease_file)
    marker = root / "vam-mcp" / "loaded.json"
    marker.write_text(partial, encoding="utf-8")
    os.utime(marker, (at + 60, at + 60))
    assert plugin_update.did_not_load(root, vam_starts=lambda: [at + 10], now=at + 600) is None


def test_a_failed_second_update_keeps_the_first_ones_backup_and_record(
    tmp_path: Path, lease_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review of #310, M2: the backup of the installed DLL was written over the older one BEFORE
    # the replace, and a failed replace then deleted applied.json, so the user lost the way back
    # to 1.0.0 and a rollback said the installed plugin was "not ours".
    root = staged_root(tmp_path)
    assert apply(root, lease_file).state == "applied"  # 1.0.0 -> 1.1.0, 1.0.0 kept
    newer = dll("1.2.0", salt=b"newer")
    stage_plugin(root, release(newer, "1.2.0"), serve(newer))
    plugin = target(root)
    real = plugin_update._write_atomic

    def fails_on_the_plugin(path: Path, data: bytes) -> None:
        if path == plugin and data == newer:
            raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(plugin_update, "_write_atomic", fails_on_the_plugin)
    with pytest.raises(PluginUpdateError):
        apply(root, lease_file)
    monkeypatch.setattr(plugin_update, "_write_atomic", real)
    assert plugin.read_bytes() == NEW
    assert (root / "vam-mcp" / "previous" / "VamMcpBridge.dll").read_bytes() == OLD
    applied = json.loads((root / "vam-mcp" / "applied.json").read_text(encoding="utf-8"))
    assert applied["version"] == "1.1.0"
    # ... so the way back to 1.0.0 still works.
    assert rollback(root, lease_file).state == "applied" and plugin.read_bytes() == OLD


# --- G-068: an atomic write reaches the disk before its rename -----------------------------------


def test_an_atomic_write_is_flushed_and_synced_before_the_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # G-068: after a power cut NTFS can keep the rename but not the data, leaving a broken
    # VamMcpBridge.dll. The bytes are flushed and fsync'd BEFORE the replace names them.
    events: list[str] = []
    real_fdopen, real_fsync, real_replace = os.fdopen, os.fsync, os.replace

    class Recorded:
        def __init__(self, f: Any) -> None:
            self._f = f

        def __enter__(self) -> Recorded:
            return self

        def __exit__(self, *_exc: object) -> None:
            events.append("close")
            self._f.close()

        def write(self, data: bytes) -> int:
            events.append("write")
            return int(self._f.write(data))

        def flush(self) -> None:
            events.append("flush")
            self._f.flush()

        def fileno(self) -> int:
            return int(self._f.fileno())

    def fdopen(fd: int, *a: Any, **k: Any) -> Recorded:
        return Recorded(real_fdopen(fd, *a, **k))

    def fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def replace(src: Any, dst: Any) -> None:
        events.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fdopen", fdopen)
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    path = tmp_path / "out" / "VamMcpBridge.dll"
    plugin_update._write_atomic(path, NEW)
    monkeypatch.undo()
    assert events == ["write", "flush", "fsync", "close", "replace"]
    assert path.read_bytes() == NEW
