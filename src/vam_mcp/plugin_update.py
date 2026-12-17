# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The plugin DLL's half of the update channel: stage, apply, roll back (update-channel spec 7.2).

STAGED, NEVER SWAPPED LIVE. The hub downloads `VamMcpBridge.dll` (sha256 required, the release's
own digest), checks that the DLL's own `[BepInPlugin]` version is the release's, and writes it to
`<VaM>/vam-mcp/staged/` with `pending.json` (`{"version", "sha256"}`) beside it. That folder is
outside everything BepInEx scans, so a staged DLL is never loaded.

APPLIED ONLY WHILE VaM IS CLOSED, UNDER THE LEASE. For launch the plan's live rename gate (Task 9)
and its preloader patcher are dropped: the installed DLL is replaced only when no VaM.exe runs
(the process table `vam_process` reads; one it cannot read counts as "running"), with the VaM lease
taken, VaM checked again under it, and the lease given back. AGENTS.md's deploy rule, made code.
VaM running, or the lease held or queued for by anyone else, leaves the update staged: that is an
answer, not an error.

RE-CHECKED WHEN APPLIED. The staged bytes are hashed again against `pending.json` (VPB's
apply-time gap, closed), and their own version read again. A staged file that changed, shrank or
went is discarded and nothing else is touched.

THE OLD BYTES ARE KEPT OUTSIDE `BepInEx/plugins`, in `<VaM>/vam-mcp/previous/` with their sha256,
so a rollback puts back exactly what was there. Any failure between the backup and the record puts
the old DLL back.

WHAT A MESSAGE MAY SAY. Versions that passed `updater.parse_version` and fixed words. Never a URL,
never a transport's exception text, never a path from outside this module's own folder names.

THE HUB DOES IT BY ITSELF when it can: at start, every minute while something is staged, and at
once when VaM's link drops (:func:`run_applier`; a failure that repeats is tried less often), and
just before `vam_process` launches VaM. A person can do it from a terminal: `vam-mcp update
--apply` / `--rollback`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from vam_mcp import lease
from vam_mcp.bundle import command_line
from vam_mcp.configure import MIN_PLUGIN_DLL_BYTES, PE_MAGIC, plugin_dll_path
from vam_mcp.private_files import PrivateFiles
from vam_mcp.procs import pid_alive
from vam_mcp.updater import (
    ASSET_NAME,
    MAX_ASSET_BYTES,
    Fetch,
    Release,
    UpdateError,
    declared_sha256,
    download_verified,
    installed_plugin_version,
    is_newer,
    plain_version,
    plugin_version_of,
)
from vam_mcp.vam_process import ProcessOps

logger = logging.getLogger(__name__)

#: `<VaM>/vam-mcp`: the update channel's folder. Not `claude_mcp` (the link token's, private) and
#: not under `Saves` (agents write there).
FOLDER = "vam-mcp"
STAGED = "staged"
PREVIOUS = "previous"
PENDING_NAME = "pending.json"
BACKUP_NAME = "backup.json"
APPLIED_NAME = "applied.json"
#: Written by the bridge in Awake (bepinex/UpdateNotice.cs): `{"version": "<its own>"}`.
LOADED_NAME = "loaded.json"

#: How often the hub looks for a staged update to apply. One file check while nothing is staged.
APPLY_POLL_S = 60.0
#: A VaM that started after the swap and has run this long without the new build writing its
#: marker did not load it. The bridge writes the marker in Awake, when BepInEx's chainloader loads
#: plugins, which is early in VaM's ~60 s start; two minutes leaves room for a slow disk.
LOAD_GRACE_S = 120.0

_SHA256_HEX = re.compile(r"[0-9a-f]{64}", re.ASCII)

State = Literal["applied", "staged", "unchanged"]


class PluginUpdateError(UpdateError):
    """The plugin update could not be staged, applied or rolled back. Fixed wording only."""


@dataclass(frozen=True)
class PluginApply:
    """What one stage, apply or rollback did.

    ``restart_vam``: VaM is running, so the change can only land once it is closed (and it takes
    effect at the next start). ``backup``: where the replaced DLL's exact bytes were kept.
    """

    version: str
    state: State
    restart_vam: bool
    backup: Path | None
    reason: str


@dataclass(frozen=True)
class _Record:
    version: str
    sha256: str


# -- where things are ----------------------------------------------------------------------------


def update_dir(vam_root: Path) -> Path:
    return vam_root / FOLDER


def staged_dll(vam_root: Path) -> Path:
    return update_dir(vam_root) / STAGED / ASSET_NAME


def pending_path(vam_root: Path) -> Path:
    return update_dir(vam_root) / STAGED / PENDING_NAME


def previous_dll(vam_root: Path) -> Path:
    return update_dir(vam_root) / PREVIOUS / ASSET_NAME


def backup_path(vam_root: Path) -> Path:
    return update_dir(vam_root) / PREVIOUS / BACKUP_NAME


def applied_path(vam_root: Path) -> Path:
    return update_dir(vam_root) / APPLIED_NAME


def loaded_path(vam_root: Path) -> Path:
    return update_dir(vam_root) / LOADED_NAME


# -- small, checked file helpers -------------------------------------------------------------------


def _write_atomic(path: Path, data: bytes) -> None:
    """A unique temp file beside ``path``, then a replace: a reader sees the old file or the new
    one, never half of one. The one writer this module uses, so a test can guard it.

    G-068: the bytes are flushed and fsync'd BEFORE the replace. Without it a power cut can leave
    NTFS with the rename but not the data: a broken `VamMcpBridge.dll` under the right name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _remove(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def _record_bytes(record: _Record, **extra: float) -> bytes:
    doc: dict[str, object] = {"version": record.version, "sha256": record.sha256, **extra}
    return json.dumps(doc).encode("utf-8")


def _read_record(path: Path) -> _Record | None:
    """``{"version", "sha256"}`` from ``path``; None when there is no file. Raises
    :class:`ValueError` for a file that is there but is not one (the caller words it)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError("not an object")
    version, digest = doc.get("version"), doc.get("sha256")
    plain = plain_version(version) if isinstance(version, str) else None
    if plain is None or not isinstance(digest, str) or not _SHA256_HEX.fullmatch(digest):
        raise ValueError("not a version and a sha256")
    return _Record(plain, digest)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_dll(data: bytes, version: str | None, what: str) -> None:
    """A plausible plugin assembly whose own version is ``version`` (any, for None)."""
    if not data.startswith(PE_MAGIC) or len(data) < MIN_PLUGIN_DLL_BYTES:
        raise PluginUpdateError(f"{what} is not a plausible {ASSET_NAME}")
    if version is None:
        return
    own = plain_version(plugin_version_of(data) or "")
    if own is None:
        raise PluginUpdateError(f"{what} carries no version of its own")
    if own != version:
        raise PluginUpdateError(f"{what} says it is version {own}, not {version}")


def _scan(vam_root: Path, data: bytes, what: str) -> None:
    """D-071: every byte an install places is read for a live link token first."""
    PrivateFiles(vam_root, PluginUpdateError).scan(io.BytesIO(data), what)


def _discard_staged(vam_root: Path) -> None:
    """Best effort, never a raise (review of #310, I1): it runs after a swap that already
    succeeded, and a file another program holds open (antivirus, a preview pane) must not turn
    that into a failure. The record goes first: without it the DLL is never applied, and a staged
    copy left behind is overwritten by the next staging."""
    for path in (pending_path(vam_root), staged_dll(vam_root)):
        try:
            _remove(path)
        except OSError as exc:
            logger.warning(
                "plugin update: could not remove the staged %s (%s)", path.name, type(exc).__name__
            )


def _installed(vam_root: Path) -> tuple[bool, str | None]:
    """(is a plugin installed, its plain version or None when it cannot be read)."""
    try:
        raw = installed_plugin_version(vam_root)
    except UpdateError:
        return True, None
    if raw is None:
        return False, None
    return True, plain_version(raw)


# -- staging -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PluginDownload:
    """The release's DLL, downloaded and verified (its digest, its own version, no link token),
    and not yet written anywhere."""

    version: str
    data: bytes
    sha256: str


def stage_plugin(vam_root: Path, release: Release, fetch: Fetch) -> PluginApply:
    """Download the release's DLL, verified, and stage it for the next time VaM is closed.

    Stages nothing when no plugin is installed (`vam-mcp configure` installs one), when the
    installed one's version cannot be read or compared, or when the release is not newer.
    """
    got = download_plugin(vam_root, release, fetch)
    return got if isinstance(got, PluginApply) else stage_download(vam_root, got)


def download_plugin(vam_root: Path, release: Release, fetch: Fetch) -> PluginDownload | PluginApply:
    """The release's DLL, downloaded and verified but written nowhere; or, when nothing is to be
    staged (see :func:`stage_plugin`), the "unchanged" answer saying why. `vam_mcp_update`
    downloads both halves before it switches either (update_apply.apply)."""
    version = plain_version(release.version)
    if version is None:
        raise PluginUpdateError("the release's version is not a plain version number")
    installed, current = _installed(vam_root)
    if not installed:
        return PluginApply(
            version,
            "unchanged",
            False,
            None,
            f"no plugin is installed; `{command_line('configure')}` does that",
        )
    if current is None:
        return PluginApply(
            version,
            "unchanged",
            False,
            None,
            f"the installed plugin's version cannot be read, so release {version} is not staged",
        )
    if is_newer(current, version) is not True:
        return PluginApply(
            version,
            "unchanged",
            False,
            None,
            f"the installed plugin is {current}; release {version} is not newer",
        )
    asset = release.assets.get(ASSET_NAME)
    if asset is None:
        raise PluginUpdateError(f"release {version} publishes no {ASSET_NAME}")
    if declared_sha256(asset) is None:
        raise PluginUpdateError(
            f"release {version} publishes no sha256 digest for {ASSET_NAME}, so it cannot be "
            "verified and is not downloaded"
        )
    try:
        data = download_verified(asset, fetch)
    except UpdateError:
        # The transport's own words (a URL, a server's text) never reach a message.
        raise PluginUpdateError(
            f"{ASSET_NAME} for release {version} could not be downloaded and verified against "
            "its published sha256; nothing was staged"
        ) from None
    _check_dll(data, version, f"the downloaded {ASSET_NAME}")
    _scan(vam_root, data, f"the downloaded {ASSET_NAME}")
    return PluginDownload(version, data, _sha(data))


def stage_download(vam_root: Path, download: PluginDownload) -> PluginApply:
    """Write a verified download to `<VaM>/vam-mcp/staged/` with its record."""
    record = _Record(download.version, download.sha256)
    _remove(pending_path(vam_root))  # never a record that names the wrong bytes, even mid-way
    try:
        _write_atomic(staged_dll(vam_root), download.data)
        _write_atomic(pending_path(vam_root), _record_bytes(record))
    except OSError:
        _discard_staged(vam_root)
        raise PluginUpdateError(
            f"VaM MCP's plugin {download.version} could not be staged in the VaM folder; nothing "
            "was changed. Check that the VaM folder can be written"
        ) from None
    return PluginApply(
        download.version,
        "staged",
        False,
        None,
        f"VaM MCP's plugin {download.version} is downloaded and verified; it is installed while "
        "VaM is closed",
    )


# -- VaM closed, under the lease -------------------------------------------------------------------


@dataclass(frozen=True)
class _Blocked:
    reason: str
    vam_running: bool


def _vam_running(ops: ProcessOps) -> bool:
    """True also when the process table cannot be read: never guess that VaM is closed."""
    try:
        return bool(ops.vam_pids())
    except Exception:  # noqa: BLE001 - fail closed
        return True


@contextlib.contextmanager
def _vam_closed_under_lease(
    lease_file: Path,
    requester: lease.Requester,
    ops: ProcessOps,
    now: lease.Clock,
    alive: lease.PidAlive,
) -> Iterator[_Blocked | None]:
    """Yields None with the lease held and VaM closed (checked again under it), else why not.

    A lease this requester already held is kept; one it took is given back. Anyone else's hold or
    queue, and the user's own hold even once it lapsed, is respected without queueing behind it."""
    from vam_mcp.vam_process import _others_using

    if _vam_running(ops):
        yield _Blocked("VaM is running", True)
        return
    try:
        busy = _others_using(
            lease.read_doc(lease_file), requester.session, now, alive, holder_may_ignore_queue=True
        )
    except lease.LeaseError:
        busy = "the VaM lease could not be read"
    if busy:
        yield _Blocked("another session is using VaM (the lease is held or queued for)", False)
        return
    try:
        got = _take_lease(lease_file, requester, now, alive)
    except lease.LeaseError:
        yield _Blocked("the VaM lease could not be taken right now", False)
        return
    if not got.granted:
        with contextlib.suppress(lease.LeaseError):
            _give_back(lease_file, requester.session)  # never left queued behind someone
        yield _Blocked("another session is using VaM (the lease is held or queued for)", False)
        return
    try:
        if _vam_running(ops):
            yield _Blocked("VaM is running", True)
        else:
            yield None
    finally:
        if got.taken:
            with contextlib.suppress(lease.LeaseError):
                _give_back(lease_file, requester.session)


def _take_lease(
    lease_file: Path, requester: lease.Requester, now: lease.Clock, alive: lease.PidAlive
) -> lease.AcquireResult:
    """The one place the update takes the lease (a seam: tests refuse a real install's)."""
    return lease.acquire(lease_file, requester, now=now, alive=alive)


def _give_back(lease_file: Path, session: str) -> None:
    """The one place the update gives the lease back (and leaves a queue it joined)."""
    lease.release(lease_file, session)


def _replace_plugin(vam_root: Path, data: bytes, record: _Record | None) -> None:
    """Write ``data`` as the installed plugin and read it back; on ANY failure put the old bytes
    back. With ``record``, `applied.json` is written inside the same guard."""
    plugin = plugin_dll_path(vam_root)
    try:
        before: bytes | None = plugin.read_bytes()
    except FileNotFoundError:
        before = None
    try:
        applied_before: bytes | None = applied_path(vam_root).read_bytes()
    except OSError:
        applied_before = None
    try:
        _write_atomic(plugin, data)
        if plugin.read_bytes() != data:
            raise OSError("read back different")
        if record is not None:
            _write_atomic(applied_path(vam_root), _record_bytes(record, applied_at=time.time()))
    except Exception:
        with contextlib.suppress(OSError):
            if before is None:
                _remove(plugin)
            else:
                _write_atomic(plugin, before)
        # The old plugin is back, so the record of the update that installed it is too (review of
        # #310, M2): removing it made a later rollback call that plugin "not ours".
        with contextlib.suppress(OSError):
            if applied_before is None:
                _remove(applied_path(vam_root))
            else:
                _write_atomic(applied_path(vam_root), applied_before)
        raise PluginUpdateError(
            f"could not write the new {ASSET_NAME} into BepInEx/plugins; the previous plugin was "
            "put back. Check that the VaM folder can be written"
        ) from None


# -- applying ------------------------------------------------------------------------------------


def _read_pending(vam_root: Path) -> _Record | None:
    try:
        return _read_record(pending_path(vam_root))
    except (OSError, ValueError):
        _discard_staged(vam_root)
        raise PluginUpdateError(
            "the staged update's record is damaged; it was discarded and nothing was changed"
        ) from None


def apply_staged(
    vam_root: Path,
    *,
    lease_file: Path,
    requester: lease.Requester,
    ops: ProcessOps | None = None,
    now: lease.Clock = lease.utc_now,
    alive: lease.PidAlive | None = None,
) -> PluginApply:
    """Install the staged DLL when VaM is closed and the lease can be had; otherwise leave it
    staged and say why. Nothing staged: "unchanged", without looking at a process."""
    record = _read_pending(vam_root)
    if record is None:
        return PluginApply("", "unchanged", False, None, "nothing is staged")
    process_ops = ops if ops is not None else _real_ops()
    with _vam_closed_under_lease(
        lease_file, requester, process_ops, now, alive if alive is not None else pid_alive
    ) as blocked:
        if blocked is not None:
            return PluginApply(
                record.version,
                "staged",
                blocked.vam_running,
                None,
                f"VaM MCP's plugin {record.version} stays staged: {blocked.reason}. It is "
                "installed once VaM is closed",
            )
        return _swap(vam_root, record)


def _swap(vam_root: Path, record: _Record) -> PluginApply:
    staged = staged_dll(vam_root)
    private = PrivateFiles(vam_root, PluginUpdateError)
    try:
        with private.open(staged) as f:
            data = f.read(MAX_ASSET_BYTES + 1)
    except FileNotFoundError:
        _discard_staged(vam_root)
        raise PluginUpdateError(
            f"the staged {ASSET_NAME} is missing; the staged update was discarded and nothing "
            "was changed"
        ) from None
    except OSError as exc:
        # Held open by another program (antivirus, a preview pane): kept, tried again later.
        raise PluginUpdateError(
            f"the staged {ASSET_NAME} could not be read ({type(exc).__name__}; another program "
            "may hold it open); it stays staged and nothing was changed"
        ) from None
    if _sha(data) != record.sha256:
        _discard_staged(vam_root)
        raise PluginUpdateError(
            f"the staged {ASSET_NAME} no longer matches the sha256 it was verified against; it "
            "was discarded and nothing was changed"
        )
    try:
        _check_dll(data, record.version, f"the staged {ASSET_NAME}")
        _scan(vam_root, data, f"the staged {ASSET_NAME}")
    except PluginUpdateError as exc:
        _discard_staged(vam_root)
        raise PluginUpdateError(f"{exc}; it was discarded and nothing was changed") from None
    plugin = plugin_dll_path(vam_root)
    if not plugin.parent.is_dir():
        raise PluginUpdateError(
            "this VaM folder has no BepInEx/plugins; install BepInEx 5 and run VaM once, then "
            "try again"
        )
    try:
        current: bytes | None = plugin.read_bytes()
    except FileNotFoundError:
        current = None
    if current == data:
        _discard_staged(vam_root)
        return PluginApply(
            record.version, "unchanged", False, None, "the installed plugin is already this build"
        )
    if current is not None:
        # Review I2: the plugin may have been replaced since staging (`vam-mcp configure`, a
        # copied build). Never a downgrade, and never over a plugin whose version is unknown.
        installed = plain_version(plugin_version_of(current) or "")
        if installed is None or is_newer(installed, record.version) is not True:
            _discard_staged(vam_root)
            said = installed if installed is not None else "of no readable version"
            return PluginApply(
                record.version,
                "unchanged",
                False,
                None,
                f"the installed plugin is {said}; the staged {record.version} is not newer, so "
                "it was discarded and nothing was changed",
            )
    backup: Path | None = None
    aside = _keep_previous(vam_root, current) if current is not None else None
    try:
        _replace_plugin(vam_root, data, record)
    except BaseException:
        _drop(aside)  # the earlier backup and its record stay as they were (review of #310, M2)
        raise
    if aside is not None:
        backup = _commit_previous(vam_root, aside)
    _discard_staged(vam_root)
    logger.info("plugin update: VaM MCP's plugin %s is installed", record.version)
    return PluginApply(
        record.version,
        "applied",
        False,
        backup,
        f"VaM MCP's plugin {record.version} is installed; VaM loads it at its next start",
    )


_NEXT = ".next"


def _keep_previous(vam_root: Path, current: bytes) -> tuple[Path, Path]:
    """The installed DLL's exact bytes, with their sha256, written BESIDE the kept backup
    (`previous/*.next`): they replace it only once the new plugin is in (:func:`_commit_previous`).
    Review of #310, M2: written over it first, a replace that then failed lost the way back to
    the version before."""
    _scan(vam_root, current, f"the installed {ASSET_NAME}")
    version = plain_version(plugin_version_of(current) or "") or "0"
    dll_next = previous_dll(vam_root).with_name(ASSET_NAME + _NEXT)
    record_next = backup_path(vam_root).with_name(BACKUP_NAME + _NEXT)
    try:
        _write_atomic(dll_next, current)
        if dll_next.read_bytes() != current:
            raise OSError("read back different")
        _write_atomic(record_next, _record_bytes(_Record(version, _sha(current))))
    except OSError:
        _drop((dll_next, record_next))
        raise PluginUpdateError(
            f"could not keep a copy of the installed {ASSET_NAME}, so nothing was changed. Check "
            "that the VaM folder can be written"
        ) from None
    return dll_next, record_next


def _commit_previous(vam_root: Path, aside: tuple[Path, Path]) -> Path:
    """The new plugin is in: the copy kept aside becomes THE backup, DLL first, then its record.
    Never a raise (the swap succeeded); a record left behind its DLL makes a rollback refuse on
    the sha256 rather than put the wrong bytes back."""
    dll_next, record_next = aside
    try:
        os.replace(dll_next, previous_dll(vam_root))
        os.replace(record_next, backup_path(vam_root))
    except OSError as exc:
        logger.warning(
            "plugin update: the previous plugin's copy could not be kept (%s)", type(exc).__name__
        )
    return previous_dll(vam_root)


def _drop(aside: tuple[Path, Path] | None) -> None:
    for path in aside or ():
        with contextlib.suppress(OSError):
            _remove(path)


# -- rolling back --------------------------------------------------------------------------------


def rollback_plugin(
    vam_root: Path,
    *,
    lease_file: Path,
    requester: lease.Requester,
    ops: ProcessOps | None = None,
    now: lease.Clock = lease.utc_now,
    alive: lease.PidAlive | None = None,
) -> PluginApply:
    """Put back the exact bytes the last apply replaced, under the same rule: VaM closed, the
    lease taken. A staged update is dropped too: the person asked for the old one back."""
    try:
        record = _read_record(backup_path(vam_root))
    except (OSError, ValueError):
        record = None
    if record is None or not previous_dll(vam_root).is_file():
        return PluginApply("", "unchanged", False, None, "no previous plugin is kept")
    process_ops = ops if ops is not None else _real_ops()
    with _vam_closed_under_lease(
        lease_file, requester, process_ops, now, alive if alive is not None else pid_alive
    ) as blocked:
        if blocked is not None:
            return PluginApply(
                record.version,
                "unchanged",
                blocked.vam_running,
                None,
                f"nothing was rolled back: {blocked.reason}. Try again once VaM is closed",
            )
        if _applied(vam_root) is None:  # under the lease: nothing installs meanwhile
            return _not_ours(record)
        data = previous_dll(vam_root).read_bytes()
        if _sha(data) != record.sha256:
            raise PluginUpdateError(
                f"the kept previous {ASSET_NAME} no longer matches its recorded sha256; nothing "
                "was changed"
            )
        _check_dll(data, None, f"the kept previous {ASSET_NAME}")
        _replace_plugin(vam_root, data, None)
        # Best effort, after the swap that already succeeded (review of #310, I1's rollback
        # mirror): a record left behind names a DLL no longer installed, which `_applied` reads
        # as stale and removes on its next look.
        try:
            _remove(applied_path(vam_root))
        except OSError as exc:
            logger.warning(
                "plugin update: could not remove the update record (%s)", type(exc).__name__
            )
        _discard_staged(vam_root)
    logger.info("plugin update: rolled back to VaM MCP's plugin %s", record.version)
    return PluginApply(
        record.version,
        "applied",
        False,
        None,
        f"VaM MCP's previous plugin {record.version} is back; VaM loads it at its next start",
    )


def _not_ours(record: _Record) -> PluginApply:
    """Review I1: the installed DLL is not the one the last update put there (it was installed
    another way since), so the kept copy is not written over it."""
    return PluginApply(
        record.version,
        "unchanged",
        False,
        None,
        "nothing was rolled back: the installed plugin is not the one the last update installed "
        "(it was replaced since), so the kept previous plugin is not put over it",
    )


# -- which build VaM loaded ----------------------------------------------------------------------

#: The epoch seconds each running VaM.exe started at. Raises when the process table cannot be read.
VamStarts = Callable[[], list[float]]


def running_version(vam_root: Path) -> str | None:
    """The version the bridge last said it loaded as (its marker), in plain form; None when there
    is no marker or it is not a version. The folder is the user's: read as untrusted."""
    try:
        doc = json.loads(loaded_path(vam_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = doc.get("version") if isinstance(doc, dict) else None
    return plain_version(version) if isinstance(version, str) else None


def running_now(
    vam_root: Path, *, attached: bool, vam_starts: VamStarts | None = None
) -> str | None:
    """`vam_health.versions.plugin_running` (G-069): the marker's version while the bridge is
    attached or a VaM.exe from THIS install runs (:func:`real_vam_starts`); None otherwise.

    The marker is never cleared, so read alone it names the build the LAST VaM loaded long after
    that VaM closed. A process table that cannot be read gives None: never a claim we cannot back.
    """
    version = running_version(vam_root)
    if version is None or attached:
        return version
    starts = vam_starts if vam_starts is not None else (lambda: real_vam_starts(vam_root))
    try:
        up = bool(starts())
    except Exception:  # noqa: BLE001 - "cannot tell" is not "running"
        return None
    return version if up else None


def _installed_is(vam_root: Path, record: _Record) -> bool:
    """Is the installed DLL exactly the bytes ``record`` names?"""
    try:
        return _sha(plugin_dll_path(vam_root).read_bytes()) == record.sha256
    except OSError:
        return False


def _applied(vam_root: Path) -> tuple[_Record, float] | None:
    """The last apply's record and when it was made, while the installed DLL is still the one it
    installed; None otherwise. A record whose DLL was replaced since (`vam-mcp configure`, a copied
    build) describes nothing installed: it is STALE, and is removed rather than read as "the
    update did not load" (review I1)."""
    try:
        record = _read_record(applied_path(vam_root))
        doc = json.loads(applied_path(vam_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    when = doc.get("applied_at") if isinstance(doc, dict) else None
    if record is None or isinstance(when, bool) or not isinstance(when, (int, float)):
        return None
    if not _installed_is(vam_root, record):
        with contextlib.suppress(OSError):
            _remove(applied_path(vam_root))
        return None
    return record, float(when)


def applied_version(vam_root: Path) -> str | None:
    """The version the last apply installed, while it is still what is installed; else None."""
    applied = _applied(vam_root)
    return applied[0].version if applied is not None else None


def forget_update(vam_root: Path) -> None:
    """The plugin was installed some other way (`vam-mcp configure`): the last apply's record and
    any staged update no longer describe it, so neither may act on it."""
    _remove(applied_path(vam_root))
    _discard_staged(vam_root)


def _process_image(pid: int) -> str | None:
    """A process's executable path (QueryFullProcessImageNameW); None when it cannot be read."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def real_vam_starts(
    vam_root: Path,
    *,
    ops: ProcessOps | None = None,
    image: Callable[[int], str | None] = _process_image,
) -> list[float]:
    """When each VaM.exe running FROM THIS INSTALL started (review I1: a VaM from another install
    says nothing about this one's update). A process whose path cannot be read is not counted:
    "cannot tell" is never "did not load"."""
    from vam_mcp.vam_memory import filetime_to_epoch

    process_ops = ops if ops is not None else _real_ops()
    root = os.path.normcase(os.path.realpath(vam_root)).rstrip("\\/") + os.sep
    out: list[float] = []
    for pid in process_ops.vam_pids():
        path = image(pid)
        if path is None or not os.path.normcase(os.path.realpath(path)).startswith(root):
            continue
        started = process_ops.started(pid)
        if started:
            out.append(filetime_to_epoch(started))
    return out


def did_not_load(vam_root: Path, *, vam_starts: VamStarts, now: float) -> str | None:
    """The applied version a VaM start did NOT load, or None.

    The new DLL writes the marker in Awake. So the marker still naming another version means it
    did not load -- once a VaM has started since the swap: the marker was written after it (by
    another build), or a VaM that started after it has been up :data:`LOAD_GRACE_S`. VaM not
    started since is not "did not load"; neither is a process table that cannot be read."""
    applied = _applied(vam_root)
    if applied is None:
        return None
    record, at = applied
    version = record.version
    running = running_version(vam_root)
    if running == version:
        return None
    try:
        marked = loaded_path(vam_root).stat().st_mtime
    except OSError:
        marked = None
    if marked is not None and running is None:
        # Review M1: a marker that is there but names no version was read mid-write (or is
        # damaged): its fresh mtime proves nothing about which build loaded. "Cannot tell".
        return None
    if marked is not None and marked > at:
        return version
    try:
        starts = vam_starts()
    except Exception:  # noqa: BLE001 - "cannot tell" is never "did not load"
        return None
    return version if any(at < s <= now - LOAD_GRACE_S for s in starts) else None


def installed_not_loaded(vam_root: Path) -> str | None:
    """The version the last apply installed while this VaM still runs an older build (VaM's
    news calls it "applied": it loads at VaM's next start); None otherwise."""
    applied = applied_version(vam_root)
    running = running_version(vam_root)
    if applied is not None and running is not None and is_newer(running, applied) is True:
        return applied
    return None


def staged_version(vam_root: Path) -> str | None:
    """The version staged and waiting for VaM to close (`pending.json`); None when none is, or
    its record cannot be read. What `vam_health` and VaM's news call "staged"."""
    try:
        pending = _read_record(pending_path(vam_root))
    except (OSError, ValueError):
        return None
    return pending.version if pending is not None else None


def update_status(
    vam_root: Path, *, vam_starts: VamStarts | None = None, now: float | None = None
) -> dict[str, str] | None:
    """The `plugin_update` block for `vam_health`: an update that did not load (with how to roll
    back), or one staged and waiting for VaM to close; None when there is neither. Versions that
    passed `parse_version`, and fixed words."""
    failed = did_not_load(
        vam_root,
        vam_starts=vam_starts if vam_starts is not None else (lambda: real_vam_starts(vam_root)),
        now=time.time() if now is None else now,
    )
    if failed is not None:
        return {
            "state": "failed",
            "version": failed,
            "how": (
                f"VaM started but did not load VaM MCP's plugin {failed}. With VaM closed, run "
                f"`{command_line('update', '--rollback')}` (or ask your AI app to roll VaM MCP "
                "back) to put the previous plugin back"
            ),
        }
    staged = staged_version(vam_root)
    if staged is not None:
        return {
            "state": "staged",
            "version": staged,
            "how": "it is installed once VaM is closed, and loads at VaM's next start",
        }
    return None


# -- the hub doing it by itself ------------------------------------------------------------------


def _real_ops() -> ProcessOps:
    from vam_mcp.vam_process import real_ops

    return real_ops()


def hub_requester() -> lease.Requester:
    """The hub's own identity on the lease while it installs a staged update."""
    pid = os.getpid()
    return lease.Requester(
        f"vam-mcp-update:{pid}", pid, label="VaM MCP: installing a plugin update"
    )


def apply_quietly(
    vam_root: Path,
    *,
    lease_file: Path,
    requester: lease.Requester,
    ops: ProcessOps | None = None,
    alive: lease.PidAlive | None = None,
    env: Mapping[str, str] | None = None,
) -> PluginApply | None:
    """:func:`apply_staged` for a hook that must never fail (`vam_process launch`'s last moment):
    an error is logged in fixed words (it already is fixed text) and gives None.

    #312 review, minor 3: under `update-apply.lock`, taken without waiting, in the same order as
    the applier (G-077): while `vam_mcp_update` or `vam-mcp update` runs, nothing is installed or
    discarded here, the launch goes on, and the log says nothing changed. ``env`` locates the
    state folder (default: the process's)."""
    from vam_mcp.update_apply import UpdateBusy, _one_at_a_time  # update_apply imports us

    if not pending_path(vam_root).exists():
        return None
    settings: Mapping[str, str] = dict(os.environ) if env is None else env
    try:
        with _one_at_a_time(settings):
            out, failure = _apply_reporting(
                vam_root, lease_file=lease_file, requester=requester, ops=ops, alive=alive
            )
            _note_installed(settings, out)
    except UpdateBusy:
        logger.info(
            "plugin update: an update or rollback is running, so the staged plugin was not "
            "installed before this launch; nothing was changed"
        )
        return None
    if failure is not None:
        logger.warning("plugin update: %s", failure)
    return out


def _note_installed(env: Mapping[str, str], out: PluginApply | None) -> None:
    """G7 of the 1.2.0 live run (D-097): once the applier (a pass, or the launch hook) installed a
    staged plugin, auto-update's record of that version says `applied`, not `staged`
    (`auto_update.note_plugin_installed`; any other record is left alone). The caller holds the
    update lock, as that write needs. Never fails the install it follows: a record that cannot be
    written is logged in fixed words, and the pass's own "already" holds for either result."""
    if out is None or out.state != "applied":
        return
    from vam_mcp import auto_update  # auto_update imports this module

    try:
        auto_update.note_plugin_installed(auto_update.state_path(env), out.version, now=time.time())
    except Exception as exc:  # noqa: BLE001 - the plugin is installed; only the record lags
        logger.warning(
            "plugin update: auto-update's record of %s could not be marked applied (%s)",
            out.version,
            type(exc).__name__,
        )


def _apply_reporting(
    vam_root: Path,
    *,
    lease_file: Path,
    requester: lease.Requester,
    ops: ProcessOps | None = None,
    alive: lease.PidAlive | None = None,
) -> tuple[PluginApply | None, str | None]:
    """:func:`apply_staged` that never raises: (its answer, None), or (None, why it failed in
    fixed words). Nothing staged: (None, None), after one file check."""
    if not pending_path(vam_root).exists():
        return None, None
    try:
        return apply_staged(
            vam_root, lease_file=lease_file, requester=requester, ops=ops, alive=alive
        ), None
    except UpdateError as exc:
        return None, str(exc)  # already fixed text
    except Exception as exc:  # noqa: BLE001 - a hook never breaks what it rides on
        return None, f"applying failed ({type(exc).__name__})"


#: G-070: after VaM's link drops, the applier looks again this often while that VaM is still
#: exiting (the bridge's socket closes before VaM.exe is gone) ...
EXIT_POLL_S = 2.0
#: ... for this long after the drop, then it is back to :data:`APPLY_POLL_S`.
EXIT_WAIT_S = 30.0
#: G-070: the longest wait between tries of a staged update that keeps failing the same way.
MAX_BACKOFF_S = 3600.0


@dataclass
class _Backoff:
    """G-070: a staged update that keeps failing the SAME way (BepInEx/plugins missing, a DLL
    another program holds) is tried again 1, 2, 4 ... minutes later, at most an hour, and logged
    once rather than every minute. It starts over on success, and when what is staged changes."""

    #: (the staged record's bytes, the failure's fixed words) of the last failure.
    key: tuple[bytes, str] | None = None
    failures: int = 0
    not_before: float = 0.0

    def reset(self) -> None:
        self.key, self.failures, self.not_before = None, 0, 0.0

    def due(self, staged: bytes, now: float) -> bool:
        if self.key is not None and self.key[0] != staged:
            self.reset()  # another update was staged meanwhile: it gets its own tries
        return now >= self.not_before

    def failed(self, staged: bytes, failure: str, now: float) -> bool:
        """Count a failure; True when it is a new one (to be logged)."""
        key = (staged, failure)
        new = key != self.key
        if new:
            self.key, self.failures = key, 0
        self.failures = min(self.failures + 1, 32)
        self.not_before = now + min(APPLY_POLL_S * 2 ** (self.failures - 1), MAX_BACKOFF_S)
        return new


def _staged_record(vam_root: Path) -> bytes | None:
    """What is staged, as the record's bytes (the backoff's key); None when nothing is."""
    try:
        return pending_path(vam_root).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return b""  # there but unreadable: apply_staged says why, and discards a damaged one


def _applier_pass(
    root: Path,
    lease_file: Path,
    requester: lease.Requester,
    ops: ProcessOps | None,
    env: Mapping[str, str],
    backoff: _Backoff,
    clock: Callable[[], float],
) -> PluginApply | None:
    """One automatic pass, under the update's own `update-apply.lock` (G-077): `vam_mcp_update`
    and `vam-mcp update --apply` stage under it, and a pass that ran meanwhile could discard what
    they had just staged. The lock is taken without waiting; while it is held the pass is skipped,
    touching nothing, and the next one tries again. A failure that repeats is backed off (G-070)."""
    from vam_mcp.update_apply import UpdateBusy, _one_at_a_time  # update_apply imports us

    staged = _staged_record(root)
    if staged is None:
        backoff.reset()
        return None
    if not backoff.due(staged, clock()):
        return None
    try:
        with _one_at_a_time(env):
            out, failure = _apply_reporting(
                root, lease_file=lease_file, requester=requester, ops=ops
            )
            _note_installed(env, out)
    except UpdateBusy:
        logger.debug("plugin update: an update or rollback is running; this pass is skipped")
        return None
    if failure is None:
        if out is not None and out.state != "staged":
            backoff.reset()  # installed, or settled as nothing to install
        return out
    if backoff.failed(staged, failure, clock()):
        logger.warning("plugin update: %s", failure)
    else:
        logger.debug(
            "plugin update: the same failure again (%d in a row); the next try waits longer",
            backoff.failures,
        )
    return None


async def _pause(
    sleep: Callable[[float], Awaitable[object]], seconds: float, wake: asyncio.Event | None
) -> bool:
    """``sleep(seconds)``, cut short when ``wake`` is set; True when it was. A raise from
    ``sleep`` (a test ending the loop) comes through."""
    if wake is None:
        await sleep(seconds)
        return False
    nap = asyncio.ensure_future(sleep(seconds))
    rung = asyncio.ensure_future(wake.wait())
    try:
        done, _ = await asyncio.wait({nap, rung}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (nap, rung):
            task.cancel()
    if nap in done:
        nap.result()
    woken = rung in done
    if woken:
        wake.clear()
    return woken


async def run_applier(
    target: Callable[[], tuple[Path, Path] | None],
    *,
    ops: ProcessOps | None = None,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    after: Callable[[Path], Awaitable[None]] | None = None,
    env: Mapping[str, str] | None = None,
    wake: asyncio.Event | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """The hub's background task: at start, then every :data:`APPLY_POLL_S`, install a staged
    update if VaM is closed. ``target`` gives (VaM root, lease file), or None when the hub knows
    no install. ``after`` runs at the end of each pass (the runtime tells VaM what is behind).
    ``env`` locates the state folder that holds `update-apply.lock` (default: the process's).

    G-070: ``wake`` (set by the runtime when VaM's link drops) starts a pass at once instead of up
    to a minute later, and while that VaM is still exiting it looks again every
    :data:`EXIT_POLL_S` for :data:`EXIT_WAIT_S`. A failure that repeats is tried less often
    (:class:`_Backoff`, on ``clock``). Each pass runs in a worker thread; nothing it does can reach
    the hub."""
    requester = hub_requester()
    settings: Mapping[str, str] = dict(os.environ) if env is None else env
    backoff = _Backoff()
    exiting_until = -1.0
    while True:
        delay = APPLY_POLL_S
        try:
            where = target()
            if where is not None:
                root, lease_file = where
                out = await asyncio.to_thread(
                    _applier_pass, root, lease_file, requester, ops, settings, backoff, clock
                )
                if out is not None and out.restart_vam and clock() < exiting_until:
                    delay = EXIT_POLL_S
                if after is not None:
                    await after(root)
        except Exception:  # noqa: BLE001 - the update is optional; the hub is not
            logger.warning("plugin update: the background check failed", exc_info=True)
        if await _pause(sleep, delay, wake):
            exiting_until = clock() + EXIT_WAIT_S
