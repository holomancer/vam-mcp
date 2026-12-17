# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The bundled hub updates itself, and rolls back (update-channel spec 7.2, plan Task 7).

HOW AN UPDATE RUNS, in this order, and why:

1. Only in the release bundle, and only the bundle THIS hub runs from (`find_bundle` of its own
   interpreter): two VaM installs each carry one, and an update touches only its own (Review
   Focus 4). Anywhere else it refuses and says what to run instead (`update_check.how_to_update`).
2. Only a release newer than the version `current.json` names.
3. The folders it writes are checked BEFORE anything is downloaded: a VaM folder under Program
   Files cannot be written, and the user hears that, with the folder's name, rather than after a
   15 MB download (Review Focus 1).
4. `vam-mcp-autoupdate-<v>.zip` is downloaded and checked against the release's size and sha256
   (`updater.download_verified`); an asset without a digest is never downloaded.
5. It is unpacked into `app/<v>.partial`, every entry checked first (no `..`, no absolute path or
   drive, no stream, no device name, no link, at most 300 MB declared and written), then renamed
   to `app/<v>`. A half-unpacked folder from an earlier try is replaced, never reused. A complete
   `app/<v>` already there (apply, roll back, apply again) is set aside and put back if the
   rename fails, or, when a live process holds it, kept as it is and tried out (G-071).
6. The new version is STARTED (`boot.py --boot-try <v> --version`) and must print its own version
   before `current.json` names it: antivirus can remove a file after unpacking (Review Focus 5). A
   version that does not start is removed again, so `boot.py`'s fallback to the newest complete
   folder cannot pick it either.
7. `current.json` is flipped atomically, remembering the version before (a rollback's target).
   On any failure before this, it is byte-identical to what it was.
8. An apply then prunes the version folders nothing needs: kept are the new current, the previous
   one, the version this process runs and every version a live process runs from by its in-use
   marker (G-076, :func:`prune`, `bundle.live_versions`).

The running daemon carries on with the old version until it restarts
(`shared_hub.restart_when_idle`): when no call runs and no VaM lease is held.

BOTH HALVES, ONE UPDATE (plan Task 12). :func:`check`, :func:`apply` and :func:`rollback` are what
the `vam_mcp_update` tool and `vam-mcp update --apply` / `--rollback` run. An apply takes only the
latest release, downloads and verifies BOTH halves (the package here, the DLL in `plugin_update`)
before it switches either, then switches the hub (and asks the shared hub to restart into it once
idle, `shared_hub.request_restart`) and the plugin (swapped now if VaM is closed, else staged for
the hub's applier). Outside the bundle the hub half says what to run for that install and the
plugin is still updated. One update or rollback runs at a time per user.

THE RELEASE'S PROTOCOL (1.2 spec A5, F2). Every release from 1.2.0 names its wire and attach
protocol in `protocol.json` inside the update package (:func:`release_protocol`). An apply reads
it from the VERIFIED package before anything is switched. A hub that does not update itself
refuses a plugin that speaks another wire protocol than it does (:class:`ProtocolMismatch`,
"update the hub first"): that plugin could never link to it. So does a bundle asked for the
plugin half alone while its hub is behind. Then the package is downloaded only to read that
file, and never unpacked; a hub at or above the release is not asked (it speaks the release's
wire). A bundle applying both halves applies such a release (a plugin staged while VaM runs is
covered by the update-only link) and the reply says `"protocol": {"wire", "changed"}`. A
release that names no protocol (1.0.0 to 1.1.0, or an unreadable file) counts as the same
protocol for a person's apply; only auto-update is conservative about it.

WHAT A MESSAGE MAY SAY: hub-written words, local folders, and versions that passed
`updater.parse_version`. Never the network's text: no URL, no transport error, nothing a server
sent (spec 7.5).

PRIVATE FILES (D-071) are about copying a file a CALLER names; nothing here does. The bytes come
from a digest-verified download and land in the bundle's own `app/` folder.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import msvcrt
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vam_mcp import lease, plugin_update
from vam_mcp.auth import WIRE_PROTOCOL
from vam_mcp.bundle import (
    Bundle,
    find_bundle,
    live_versions,
    read_current,
    read_previous,
    running_version,
    set_current,
)
from vam_mcp.procs import no_window_kwargs
from vam_mcp.updater import (
    ASSET_NAME,
    DEFAULT_REPO,
    Fetch,
    NoRelease,
    Release,
    UpdateError,
    declared_sha256,
    download_verified,
    fetch_latest,
    is_newer,
    parse_version,
    plain_version,
    release_fetch,
)
from vam_mcp.vam_process import ProcessOps

logger = logging.getLogger(__name__)

#: The auto-update package, which only the updater downloads (build_bundle.py names it).
APP_ASSET = "vam-mcp-autoupdate-{version}.zip"
#: The most an update package may unpack to, declared and as written. The real one is about 45 MB.
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
#: The most entries an update package may hold. The real one has a few thousand.
MAX_ENTRIES = 50_000
#: How long a new version gets to print its version when tried out.
TRY_OUT_TIMEOUT_S = 60.0
_CHUNK = 1024 * 1024
_PARTIAL = ".partial"
#: A folder being removed: renamed to this first, so its version name is gone at once.
_REMOVING = ".removing-"
#: An earlier folder of the version being unpacked, set aside until the new one is in its place.
_REPLACING = ".replacing-"
#: Windows' reserved device names (with any extension), which no entry may be called.
_DEVICES = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", re.IGNORECASE)
#: What reading a damaged zip member can raise besides OSError.
_UNREADABLE = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError)
#: The update package's entry naming the release's protocols (scripts/build_bundle.py writes it).
PROTOCOL_FILE = "protocol.json"
#: The most `protocol.json` may hold; the real one is about 30 bytes.
MAX_PROTOCOL_BYTES = 4 * 1024
#: A rollback's record in `auto-update.json` is tried this many times, this far apart (about 2 s
#: in all: a Windows sharing violation while another hub or `doctor` reads it is brief), before
#: the versions it left go into the pending note beside it (PR A residual 1).
RECORD_TRIES = 5
RECORD_PAUSE_S = 0.5
_sleep = time.sleep  # a seam: the tests count the pauses instead of waiting them out
#: A wire protocol a release may name: short and plain, so it can be repeated in a message.
_WIRE = re.compile(r"[0-9A-Za-z._-]{1,20}", re.ASCII)
#: The largest attach protocol a release may name.
_MAX_ATTACH = 2**31 - 1


class ApplyError(UpdateError):
    """An update or rollback was refused or failed; the message says why, in hub words only."""


class ProtocolMismatch(ApplyError):
    """Spec F2: the plugin half would speak another wire protocol than this hub, which cannot
    update itself, so the plugin would never link to it. Nothing was changed."""

    #: What the in-VaM update controls show for it (the `updateResult` vocabulary).
    result = "hub_first"


@dataclass(frozen=True)
class ReleaseProtocol:
    """The protocols a release's code speaks: ``wire`` (hub <-> VaM's plugin, `auth.WIRE_PROTOCOL`)
    and ``attach`` (AI app's proxy <-> the shared hub, `shared_hub.ATTACH_PROTOCOL`)."""

    wire: str
    attach: int


def release_protocol(app_zip: bytes) -> ReleaseProtocol | None:
    """The protocols the update package ``app_zip`` names in its top-level `protocol.json`; None
    when it names none it can be trusted for: no such file (releases 1.0.0 to 1.1.0), not a zip,
    over :data:`MAX_PROTOCOL_BYTES` (declared or read), not UTF-8 JSON, not an object, ``wire`` not
    a plain string of 1 to 20 letters, digits, dots, dashes or underscores, ``attach`` not a
    non-negative int (a bool is not one). Never raises: the bytes passed a digest check, but a
    hostile or broken file must read as "nothing", never crash an apply."""
    try:
        with zipfile.ZipFile(io.BytesIO(app_zip)) as archive:
            info = archive.getinfo(PROTOCOL_FILE)
            if info.file_size > MAX_PROTOCOL_BYTES:
                return None
            with archive.open(info) as member:
                # A header can lie about the size, so the read is capped too. Three guards
                # overlap here: the declared size above, this cap, and zipfile's own stop at the
                # declared size (its CRC check then fails). A mutant removing any ONE of them
                # survives the 5 KiB and the lying-header tests; that is the point of the overlap.
                raw = member.read(MAX_PROTOCOL_BYTES + 1)
    except Exception:  # noqa: BLE001 - a hostile member must read as "nothing", never raise
        # Review of Task 1, finding 1: a list of zip errors was not enough. A ZIP_LZMA member with
        # bad filter properties raised `_lzma.LZMAError`, and each decompressor has its own; the
        # promise is "never raises", so anything reading the member raises reads as no protocol.
        return None
    if len(raw) > MAX_PROTOCOL_BYTES:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict):
        return None
    wire, attach = doc.get("wire"), doc.get("attach")
    if not isinstance(wire, str) or _WIRE.fullmatch(wire) is None:
        return None
    if type(attach) is not int or not 0 <= attach <= _MAX_ATTACH:
        return None
    return ReleaseProtocol(wire=wire, attach=attach)


@dataclass(frozen=True)
class HubApply:
    """What an apply or a rollback did: ``version`` is current now, ``previous`` was."""

    version: str
    previous: str
    restart: str


#: Starts ``version`` of ``bundle`` and raises ApplyError unless it runs.
TryOut = Callable[[Bundle, str], None]


def _restart_text(version: str) -> str:
    return (
        f"VaM MCP {version} is current: every hub started from now on runs it, and the running "
        "hub moves to it when it restarts"
    )


def _outside_bundle() -> ApplyError:
    from vam_mcp.update_check import how_to_update, install_kind

    how = how_to_update(install_kind(), hub_behind=True, plugin_behind=False)
    return ApplyError(
        "this VaM MCP is not the self-contained release, so it does not update itself: " + how
    )


# -- unpacking ------------------------------------------------------------------------------------


def _parts(name: str) -> list[str]:
    """An entry's path parts, or ApplyError for one that could leave the folder."""
    refused = ApplyError(
        "refusing the update package: an entry is not a plain path inside its folder; "
        "nothing was written"
    )
    if not name or any(ord(c) < 32 for c in name) or name.startswith(("/", "\\")):
        raise refused
    parts = re.split(r"[\\/]", name)
    if parts[-1] == "":
        parts.pop()  # a folder entry
    if not parts:
        raise refused
    for part in parts:
        if part in ("", ".", "..") or ":" in part or part != part.rstrip(". "):
            raise refused
        if _DEVICES.fullmatch(part):
            raise refused
    return parts


def _plan(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, list[str]]]:
    """Every file entry and where it goes, all checked before anything is written."""
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ApplyError(
            f"refusing the update package: over {MAX_ENTRIES} entries; nothing was written"
        )
    plan: list[tuple[zipfile.ZipInfo, list[str]]] = []
    seen: set[str] = set()
    total = 0
    for info in infos:
        parts = _parts(info.filename)
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ApplyError("refusing the update package: it holds a link; nothing was written")
        key = "/".join(parts).lower()
        if key in seen:
            raise ApplyError(
                "refusing the update package: an entry is there twice; nothing was written"
            )
        seen.add(key)
        if info.is_dir():
            continue
        total += info.file_size
        plan.append((info, parts))
    if total > MAX_UNPACKED_BYTES:
        raise ApplyError(
            f"refusing the update package: it would unpack to {total} bytes, over the "
            f"{MAX_UNPACKED_BYTES}-byte limit; nothing was written"
        )
    for needed in ("vam_mcp/__init__.py", "vam_mcp/__main__.py"):
        if needed not in seen:
            raise ApplyError(
                f"the update package is not a VaM MCP app (no {needed}); nothing was written"
            )
    return plan


def _remove(folder: Path) -> bool:
    """Remove ``folder``; True when its name is gone. Renamed aside first, so its version name is
    gone at once even if a file in it cannot be deleted yet; what is left behind is no version
    (`boot.py` skips it, and the next :func:`prune` sweeps it).

    G-071: when it cannot even be renamed aside (a live process holds a file in it), it is LEFT AS
    IT IS. Deleting in place removed every file but the held ones: a gutted folder that `boot.py`
    still took for a complete version."""
    if not folder.exists():
        return True
    aside = folder.with_name(f"{_REMOVING}{folder.name}-{secrets.token_hex(4)}")
    try:
        folder.rename(aside)
    except OSError:
        return False
    shutil.rmtree(aside, ignore_errors=True)
    return True


def _complete(folder: Path) -> bool:
    """Has ``folder`` the files `boot.py` takes for a complete version?"""
    package = folder / "vam_mcp"
    return all((package / name).is_file() for name in ("__init__.py", "__main__.py"))


def _put_in_place(partial: Path, target: Path) -> None:
    """Rename the unpacked ``partial`` to ``target`` (G-071).

    A folder already at ``target`` is an earlier apply's that was never named current, or the
    one a rollback left (apply 1.1, roll back, apply 1.1 again), which live proxies may run from.
    It is renamed aside, never deleted first, and put back if the final rename fails, so a failed
    apply cannot lose it. When it cannot be renamed aside at all, a live process holds a file in
    it: a complete one is kept and used as it is (the try-out then decides whether it runs), and
    an incomplete one refuses the apply."""
    if not target.exists():
        partial.rename(target)
        return
    aside = target.with_name(f"{_REPLACING}{target.name}-{secrets.token_hex(4)}")
    try:
        target.rename(aside)
    except OSError:
        if not _complete(target):
            raise
        logger.info("update: %s is in use, so it is kept and tried out as it is", target)
        _remove(partial)
        return
    try:
        partial.rename(target)
    except OSError:
        try:
            aside.rename(target)
        except OSError:
            logger.warning("update: %s could not be put back from %s", target, aside)
        raise
    _remove(aside)


def unpack_app(data: bytes, bundle: Bundle, version: str) -> Path:
    """Unpack an update package into `app/<version>` by way of `app/<version>.partial`; returns the
    folder. Every entry is checked before the first byte is written, and a failure removes what
    was written."""
    if plain_version(version) != version:
        raise ApplyError("refusing to unpack: the version is not a plain version number")
    if version == read_current(bundle):
        raise ApplyError(f"refusing to unpack over VaM MCP {version}: it is the current version")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ApplyError(
            f"the update package for {version} is not a zip; nothing was written"
        ) from exc
    with archive:
        plan = _plan(archive)
        target = bundle.app / version
        partial = bundle.app / f"{version}{_PARTIAL}"
        _remove(partial)  # an earlier try's half: replaced, never reused
        try:
            partial.mkdir(parents=True)
            written = 0
            for info, parts in plan:
                dest = partial.joinpath(*parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(dest, "xb") as out:
                    while chunk := source.read(_CHUNK):
                        written += len(chunk)
                        if written > MAX_UNPACKED_BYTES:
                            raise ApplyError(
                                "refusing the update package: it unpacks to more than the "
                                f"{MAX_UNPACKED_BYTES}-byte limit; nothing was kept"
                            )
                        out.write(chunk)
            _put_in_place(partial, target)
        except ApplyError:
            _remove(partial)
            raise
        except (OSError, *_UNREADABLE) as exc:
            _remove(partial)
            raise ApplyError(
                f"the update package for {version} could not be unpacked ({type(exc).__name__}); "
                "nothing was kept"
            ) from exc
    return target


# -- trying a version out -------------------------------------------------------------------------


def try_out(bundle: Bundle, version: str) -> None:
    """Start ``version`` through `boot.py --boot-try` and check it prints its own version."""
    argv = [str(bundle.python), str(bundle.boot), "--boot-try", version, "--version"]
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            timeout=TRY_OUT_TIMEOUT_S,
            cwd=str(bundle.root),
            check=False,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApplyError(
            f"VaM MCP {version} did not start when tried ({type(exc).__name__}); nothing was "
            "switched"
        ) from exc
    printed = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode != 0 or printed != f"vam-mcp {version}":
        raise ApplyError(
            f"VaM MCP {version} did not start when tried (exit code {done.returncode}); nothing "
            "was switched"
        )


# -- applying -------------------------------------------------------------------------------------


def _require_writable(bundle: Bundle) -> None:
    """Write and remove a file in each folder an update writes, or say which one cannot be."""
    for folder in (bundle.root, bundle.app):
        # Not tempfile.mkstemp: on Windows it takes a PermissionError for a name collision and
        # tries again, ten thousand times, in a folder the user may not write.
        probe = folder / f".write-check-{secrets.token_hex(8)}"
        try:
            fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            os.unlink(probe)
        except OSError as exc:
            raise ApplyError(
                f"VaM MCP cannot write to {folder} ({type(exc).__name__}), so it cannot update "
                "itself there; nothing was downloaded. Give your Windows user write access to the "
                "VaM folder (a VaM under Program Files has none), or extract the release zip "
                "into it yourself"
            ) from exc


def _running_version(bundle: Bundle) -> str:
    """The version `current.json` names, or (a damaged pointer) the one this hub runs."""
    import vam_mcp

    return read_current(bundle) or plain_version(vam_mcp.__version__) or vam_mcp.__version__


@dataclass(frozen=True)
class HubDownload:
    """A release's package, downloaded and verified, not yet unpacked. ``current`` is the version
    it replaces."""

    version: str
    current: str
    asset: str
    data: bytes
    sha256: str


def apply_hub(
    bundle: Bundle | None, release: Release, fetch: Fetch, *, try_out: TryOut = try_out
) -> HubApply:
    """Update the bundle this hub runs from to ``release`` (see the module docstring)."""
    if bundle is None:
        raise _outside_bundle()
    return install_hub(bundle, download_hub(bundle, release, fetch), try_out=try_out)


def download_hub(bundle: Bundle | None, release: Release, fetch: Fetch) -> HubDownload:
    """Steps 1 to 4 of the module docstring: everything but writing the new version."""
    if bundle is None:
        raise _outside_bundle()
    current = _running_version(bundle)
    latest = plain_version(release.version)
    if latest is None:
        raise ApplyError("the release's version is not a plain version number")
    if is_newer(current, latest) is not True:
        raise ApplyError(
            f"release {latest} is not newer than VaM MCP {current}; nothing was changed"
        )
    name = APP_ASSET.format(version=latest)
    asset = release.assets.get(name)
    if asset is None:
        raise ApplyError(f"release {latest} has no {name}; nothing was changed")
    if not (asset.digest or "").startswith("sha256:"):
        raise ApplyError(
            f"release {latest} publishes no sha256 digest for {name}, so it is not downloaded; "
            "nothing was changed"
        )
    _require_writable(bundle)
    try:
        data = download_verified(asset, fetch)
    except UpdateError:
        # G-066: fixed words, and no chained cause: the transport's text stays out of every log.
        raise ApplyError(
            f"{name} could not be downloaded, or did not match the size and sha256 release "
            f"{latest} lists; nothing was changed"
        ) from None
    return HubDownload(latest, current, name, data, hashlib.sha256(data).hexdigest())


def install_hub(bundle: Bundle, download: HubDownload, *, try_out: TryOut = try_out) -> HubApply:
    """Steps 5 to 7: unpack, try out, then name it current. A failure removes what it unpacked
    and leaves `current.json` as it was."""
    folder = unpack_app(download.data, bundle, download.version)
    current = download.current
    try:
        try_out(bundle, download.version)
        _switch(bundle, download.version, previous=current if parse_version(current) else None)
    except BaseException:
        _remove(folder)  # never named current: boot.py's fallback must not pick it either
        raise
    return HubApply(
        version=download.version, previous=current, restart=_restart_text(download.version)
    )


def _switch(bundle: Bundle, version: str, *, previous: str | None) -> None:
    """Flip `current.json`, or say why not as an ApplyError (it is then unchanged)."""
    try:
        set_current(bundle, version, previous=previous)
    except OSError as exc:
        raise ApplyError(
            f"VaM MCP {version} could not be named current: {bundle.current} could not be "
            f"replaced ({type(exc).__name__}; another program may hold it open). Nothing was "
            "switched; try again"
        ) from exc


def rollback_hub(bundle: Bundle | None, *, try_out: TryOut = try_out) -> HubApply:
    """Name the version before current again (a second rollback undoes the first)."""
    if bundle is None:
        raise _outside_bundle()
    current = _running_version(bundle)
    previous = read_previous(bundle)
    if previous is None or previous == current:
        raise ApplyError(f"there is no earlier version to roll back to from VaM MCP {current}")
    if not _complete(bundle.app / previous):
        raise ApplyError(
            f"VaM MCP {previous}'s folder is missing or incomplete, so there is nothing to roll "
            "back to; nothing was changed"
        )
    try_out(bundle, previous)
    _switch(bundle, previous, previous=current)
    return HubApply(version=previous, previous=current, restart=_restart_text(previous))


# -- pruning --------------------------------------------------------------------------------------


#: G-071's set-aside copy: `.replacing-<version>-<8 hex>`.
_SET_ASIDE = re.compile(r"\.replacing-(.+)-[0-9a-f]{8}", re.ASCII)


def _settle_set_aside(bundle: Bundle, keep: set[str]) -> None:
    """#312 review, minor 5: G-071 sets an existing `app/<v>` aside as `.replacing-<v>-*` while
    the new one is renamed in, and a crash (or a failed put-back) between the two leaves the copy
    there, about 45 MB, never swept. After a crash it may be the ONLY copy of that version, so:

    * swept when it is not: a complete `app/<v>` stands in its place, or nothing needs that
      version (it is not in ``keep``: current, previous, this process's, live-marked, in_use);
    * otherwise (a needed version whose folder is missing or incomplete) PUT BACK, when the copy
      itself is complete; a folder in its way that cannot be moved, or a copy that is not complete,
      is left for the next prune. Never deleted in place (:func:`_remove`)."""
    for aside in sorted(bundle.app.glob(f"{_REPLACING}*")):
        m = _SET_ASIDE.fullmatch(aside.name)
        if m is None or not aside.is_dir() or plain_version(m.group(1)) != m.group(1):
            continue
        version = m.group(1)
        target = bundle.app / version
        if _complete(target) or version not in keep:
            _remove(aside)
            continue
        if not _complete(aside) or (target.exists() and not _remove(target)):
            continue
        try:
            aside.rename(target)
        except OSError:
            logger.warning("update: %s could not be put back from %s", target, aside)
        else:
            logger.info("update: put %s back from the copy an interrupted update set aside", target)


def prune(bundle: Bundle, *, in_use: set[str]) -> list[str]:
    """Remove the version folders nothing needs; returns the versions removed, oldest first.

    Kept, always: the current version, the previous one (a rollback's target), the version THIS
    process runs, every version a live process runs from by its in-use marker (G-076 option b,
    `bundle.live_versions`: the daemon, an AI app's proxy that outlived two updates, a terminal),
    and every version in ``in_use``. A file lock is NOT protection, because a library a live
    process had loaded was deleted in the spike (spec 5.1). Stale markers are cleaned here.

    G-073: only a folder that is really gone is reported; one a live process holds is left whole
    (:func:`_remove`) and tried again by the next prune. What an earlier removal renamed aside but
    could not delete then (`.removing-*`, about 45 MB each) is swept first, and a copy an
    interrupted update set aside (`.replacing-*`) is swept or put back (:func:`_settle_set_aside`).
    """
    for leftover in bundle.app.glob(f"{_REMOVING}*"):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
    keep = {v for v in (read_current(bundle), read_previous(bundle)) if v is not None}
    keep |= _running_here(bundle) | live_versions(bundle)
    keep |= {v for v in in_use if plain_version(v) == v}
    _settle_set_aside(bundle, keep)
    removed = []
    for folder in sorted(bundle.app.iterdir(), key=lambda p: parse_version(p.name) or ()):
        name = folder.name
        if plain_version(name) != name or name in keep or not folder.is_dir():
            continue
        try:
            gone = _remove(folder)
        except OSError:
            gone = False
        if gone and not folder.exists():
            removed.append(name)
    return removed


# -- one update of both halves: `vam_mcp_update` and `vam-mcp update` -----------------------------

#: Which half an update or a rollback acts on.
PARTS: tuple[str, ...] = ("both", "hub", "plugin")
#: One update or rollback at a time per user (the state folder): the agent's tool and a terminal.
LOCK_NAME = "update-apply.lock"

_IN_PROCESS = threading.Lock()
#: How long an update or rollback waits for the lock before it says busy (#312 review, minor 4):
#: the hub's automatic plugin installer takes it for each pass, which ends well within this, and a
#: `vam_mcp_update` arriving during one was refused for nothing. Another update runs far longer
#: (a download), so past this it is refused, as before. The installer itself never waits.
BUSY_WAIT_S = 10.0
_BUSY_POLL_S = 0.05


class UpdateBusy(ApplyError):
    """Another update or rollback, or the automatic installer, holds the lock on ``lock``."""

    def __init__(self, lock: Path) -> None:
        super().__init__(
            "another VaM MCP update or rollback, or the hub's automatic plugin installer, is "
            f"running (it holds the lock on {lock}); nothing was changed. Try again once it has "
            "finished"
        )


class NotLatest(ApplyError):
    """The version asked for is not the latest release (or there is no release)."""


@dataclass(frozen=True)
class Install:
    """What an update acts on, and the effects it uses (tests inject them).

    ``bundle``: the release bundle this hub runs from, None when it is another kind of install
    (it then does not update itself). ``vam_root``: the VaM install this hub serves, None when it
    knows none. ``requester``: who the plugin swap takes the VaM lease as (the calling agent's
    session, so a lease it holds is kept). ``fetch`` is used only by a check and an apply, never by
    a rollback. ``restart`` asks the shared hub to restart once idle; True when one answered.
    ``restart_detached`` asks it to restart once idle AND no AI app is attached: the auto-update
    pass uses it for a release of another attach protocol, which an attached app cannot follow.
    """

    env: Mapping[str, str]
    bundle: Bundle | None
    vam_root: Path | None
    lease_file: Path | None
    requester: lease.Requester
    fetch: Fetch | None = None
    ops: ProcessOps | None = None
    alive: lease.PidAlive | None = None
    restart: Callable[[], bool] | None = None
    try_out: TryOut = try_out
    restart_detached: Callable[[], bool] | None = None
    repo: str = DEFAULT_REPO


@contextlib.contextmanager
def _one_at_a_time(env: Mapping[str, str], *, wait: float = 0.0) -> Iterator[None]:
    """One update or rollback at a time: in this process, and across processes (the hub's tool and
    a terminal's `vam-mcp update --apply`) through an OPERATING-SYSTEM lock on the lock file in the
    state folder, held on an open handle for the whole update. ``wait``: how long to wait for it
    (an update or rollback waits :data:`BUSY_WAIT_S`; the automatic installer does not wait).

    Review I3/M5: a pid written into the file was taken over by its staleness, which a reused pid
    defeats (a dead updater's number on a live process blocked updates for good), and the takeover
    could let two updaters run. A byte-range lock (`msvcrt.locking`) is released by Windows when
    its handle closes or its process dies, so nothing is ever stale and nothing is taken over. The
    file is never deleted: deleting it by name could delete a lock file another updater holds."""
    from vam_mcp.shared_hub import state_dir

    with holding_lock(state_dir(env) / LOCK_NAME, wait=wait):
        yield


@contextlib.contextmanager
def holding_lock(path: Path, *, wait: float = 0.0) -> Iterator[None]:
    """:func:`_one_at_a_time`'s lock, named by its file (``<state folder>/`` :data:`LOCK_NAME`):
    for a caller that knows the state folder by a file in it rather than by its environment
    (`auto_update.update_state`). Raises :class:`UpdateBusy` once ``wait`` is up."""
    deadline = time.monotonic() + wait
    if not (_IN_PROCESS.acquire(timeout=wait) if wait > 0 else _IN_PROCESS.acquire(blocking=False)):
        raise UpdateBusy(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
        try:
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise UpdateBusy(path) from None
                    time.sleep(_BUSY_POLL_S)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                with contextlib.suppress(OSError):
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)
    finally:
        _IN_PROCESS.release()


def _fetch_of(install: Install) -> Fetch:
    return install.fetch if install.fetch is not None else release_fetch()


def _latest(install: Install, fetch: Fetch) -> Release | None:
    """The latest release, or None when there is none yet. Its failures are fixed words."""
    try:
        release = fetch_latest(fetch, repo=install.repo)
    except NoRelease:
        return None
    if release is None:  # a 304 needs an ETag, and none was sent
        raise ApplyError("GitHub's answer could not be read; nothing was changed")
    return release


def _hub_version(install: Install) -> str:
    return hub_version(install.bundle)


def hub_version(bundle: Bundle | None) -> str:
    """The hub's version as an update judges it: in a bundle, the one `current.json` names (a
    switched hub waits only for its restart); otherwise this process's own."""
    import vam_mcp

    if bundle is not None:
        return _running_version(bundle)
    return plain_version(vam_mcp.__version__) or vam_mcp.__version__


@dataclass(frozen=True)
class Left:
    """What an apply of a release would still do, read from files only (never the network).

    ``hub``: the hub half would be downloaded and switched (behind, and this hub updates itself).
    ``hub_stuck``: the hub is behind and does not update itself (not the release bundle).
    ``plugin``: the plugin half would be downloaded (the installed plugin is behind, and that
    release is not the one staged). ``switched``: the hub half is done and waits only for the
    hub's restart (`current.json` names the release or a later one, while this process runs an
    older hub; VaM's news says "restarting"). ``plugin_waiting``: the plugin half is done and
    waits only for VaM (staged at the release, or installed while VaM runs the older build;
    VaM's news says "staged" or "applied")."""

    hub: bool
    hub_stuck: bool
    plugin: bool
    switched: bool
    plugin_waiting: bool

    @property
    def waiting(self) -> bool:
        """A half is done and waits only for a restart."""
        return self.switched or self.plugin_waiting

    @property
    def behind(self) -> bool:
        """Anything at all older than the release."""
        return self.hub or self.hub_stuck or self.plugin or self.waiting


def left_to_do(bundle: Bundle | None, vam_root: Path | None, version: str) -> Left:
    """:class:`Left` for release ``version``, judged as :func:`apply` judges the halves (the hub
    by :func:`hub_version`, the plugin by its installed DLL) plus what is already staged or
    switched, so a press that would only download it again is answered without doing so, and
    VaM's news (`update_check.update_news`) names what the hub waits for."""
    import vam_mcp
    from vam_mcp.update_check import installed_plugin

    hub_behind = is_newer(hub_version(bundle), version) is True
    switched = (
        bundle is not None
        and not hub_behind
        and is_newer(plain_version(vam_mcp.__version__) or vam_mcp.__version__, version) is True
    )
    plugin = False
    in_place = False
    if vam_root is not None:
        installed = installed_plugin(vam_root)
        if installed is not None and is_newer(installed, version) is True:
            if plugin_update.staged_version(vam_root) == version:
                in_place = True  # staged: installed once VaM closes
            else:
                plugin = True
        if plugin_update.installed_not_loaded(vam_root) == version:
            in_place = True  # installed, while this VaM still runs the older build
    return Left(
        hub=hub_behind and bundle is not None,
        hub_stuck=hub_behind and bundle is None,
        plugin=plugin,
        switched=switched,
        plugin_waiting=in_place,
    )


def _plugin_version(install: Install) -> str | None:
    from vam_mcp.update_check import installed_plugin

    return installed_plugin(install.vam_root)


def _hub_how() -> str:
    from vam_mcp.update_check import how_to_update, install_kind

    return how_to_update(install_kind(), hub_behind=True, plugin_behind=False)


def check(install: Install) -> dict[str, Any]:
    """The latest release and which half is behind it. Changes nothing, and asks GitHub once."""
    release = _latest(install, _fetch_of(install))
    hub, plugin = _hub_version(install), _plugin_version(install)
    if release is None:
        return {
            "mode": "check",
            "latest": None,
            "reason": "no public release yet",
            "hub": {"version": hub},
            "plugin": {"version": plugin},
        }
    latest = release.version
    hub_behind = is_newer(hub, latest) is True
    plugin_behind = plugin is not None and is_newer(plugin, latest) is True
    out: dict[str, Any] = {
        "mode": "check",
        "latest": latest,
        "hub": {"version": hub, "behind": hub_behind, "updatesItself": install.bundle is not None},
        "plugin": {"version": plugin, "behind": plugin_behind},
        "assets": {
            name: (
                None
                if (asset := release.assets.get(name)) is None
                else {"size": asset.size, "sha256": declared_sha256(asset)}
            )
            for name in (APP_ASSET.format(version=latest), ASSET_NAME)
        },
    }
    if hub_behind and install.bundle is None:
        out["hub"]["how"] = _hub_how()
    if hub_behind or plugin_behind:
        out["next"] = (
            f"tell the user {latest} is out; only if they ask for it, call vam_mcp_update with "
            f"mode apply and version {latest}"
        )
    return out


def apply(
    install: Install,
    version: str,
    parts: str = "both",
    *,
    release: Release | None = None,
    by_auto: bool = False,
    wait: float | None = None,
) -> dict[str, Any]:
    """Install ``version`` -- which must be the latest release -- for ``parts``.

    Both halves are downloaded and verified BEFORE either is switched: a failure there changes
    nothing. Then the hub is unpacked, tried out and named current (the daemon restarts into it
    once idle), and the plugin is staged and swapped in if VaM is closed. ``release``: one the
    caller already fetched (the CLI), so GitHub is asked once.

    ``by_auto``: the auto-update pass is applying it. Otherwise a person or agent asked for this
    version on purpose, so a rollback's record of it is dropped once the apply has run
    (1.2 spec A4, `auto_update.forget_rollback`): auto-update may apply it again.

    ``wait``: how long to wait for the update lock (default :data:`BUSY_WAIT_S`); the auto-update
    pass does not wait (1.2 spec A8), and :class:`UpdateBusy` means its next pass tries again."""
    _wanted(version, parts)  # a malformed ask is refused before the lock, as it always was
    with _one_at_a_time(install.env, wait=BUSY_WAIT_S if wait is None else wait):
        return apply_held(install, version, parts, release=release, by_auto=by_auto)


def apply_held(
    install: Install,
    version: str,
    parts: str = "both",
    *,
    release: Release | None = None,
    by_auto: bool = False,
) -> dict[str, Any]:
    """:func:`apply` for a caller that ALREADY holds the update lock (:func:`_one_at_a_time`), the
    lock :func:`apply` takes. The auto-update pass of another wire protocol takes it before the VaM
    lease, in the plugin applier's order (review of Task 4, minor 2). Never call it outside it."""
    want = _wanted(version, parts)
    fetch = _fetch_of(install)
    found = release if release is not None else _latest(install, fetch)
    if found is None:
        raise NotLatest("there is no public release yet; nothing was changed")
    if want != found.version:
        raise NotLatest(
            f"{want} is not the latest release, {found.version}; nothing was changed. Ask "
            f"the user about {found.version} before applying it"
        )
    out = _apply(install, found, parts, fetch)
    if not by_auto:
        _rollback_record(install.env, forget=(found.version,))
    return out


def _wanted(version: str, parts: str) -> str:
    """``version`` in its plain form, or ApplyError for a malformed version or parts."""
    want = plain_version(version)
    if want is None or parts not in PARTS:
        raise ApplyError("apply needs a plain version number and parts both, hub or plugin")
    return want


def _apply(install: Install, release: Release, parts: str, fetch: Fetch) -> dict[str, Any]:
    out: dict[str, Any] = {
        "mode": "apply",
        "version": release.version,
        "applied": [],
        "staged": [],
        "left": [],
        "verified": {},
    }
    # 1. Both halves downloaded and verified; nothing written yet but a write check.
    hub_download: HubDownload | None = None
    if parts in ("both", "hub"):
        hub_download, out["hub"] = _prepare_hub(install, release, fetch)
        if hub_download is not None:
            out["verified"][hub_download.asset] = f"sha256:{hub_download.sha256}"
        elif "how" in out["hub"]:
            out["left"].append(out["hub"]["how"])
    plugin_download: plugin_update.PluginDownload | None = None
    if parts in ("both", "plugin"):
        plugin_download, out["plugin"] = _prepare_plugin(install, release, fetch)
        if plugin_download is not None:
            out["verified"][ASSET_NAME] = f"sha256:{plugin_download.sha256}"
    # Spec F2: the release's protocol, read from its verified package before anything switches.
    # A plugin never outruns its hub, on ANY install kind (review of Task 1, finding 3): when
    # the plugin half would apply while the hub stays behind the release, the package is read
    # (downloaded only for that) and another wire protocol refuses the apply. A hub at or above
    # the release already speaks its wire, so then nothing is fetched (finding 2).
    protocol: ReleaseProtocol | None = None
    if hub_download is not None:
        protocol = release_protocol(hub_download.data)
    elif plugin_download is not None and is_newer(_hub_version(install), release.version) is True:
        protocol = _protocol_only(release, fetch)
        if protocol is not None and protocol.wire != WIRE_PROTOCOL:
            raise _protocol_mismatch(install, release.version, protocol.wire)
    if protocol is not None:
        out["protocol"] = {"wire": protocol.wire, "changed": protocol.wire != WIRE_PROTOCOL}
    # 2. Then switched: the hub (tried out before it is named current), then the plugin.
    switched_to: str | None = None
    if hub_download is not None:
        assert install.bundle is not None
        done = install_hub(install.bundle, hub_download, try_out=install.try_out)
        out["hub"] = {"state": "applied", "from": done.previous, "to": done.version}
        out["applied"].append(f"hub {done.version}")
        switched_to = done.version
        _prune_after_switch(install.bundle)
    if plugin_download is not None:
        out["plugin"] = _switch_plugin(install, plugin_download, out)
        hub = _hub_version(install)
        if parts == "plugin" and is_newer(hub, release.version) is True:
            # G-075, the mirror of the line below: the new plugin may not link to the old hub.
            fix = "apply parts hub too" if install.bundle is not None else _hub_how()
            out["left"].append(
                f"the hub is still VaM MCP {hub}: {fix}, or VaM may not connect to it with the "
                "new plugin"
            )
    elif parts == "hub" and hub_download is not None:
        plugin = _plugin_version(install)
        if plugin is not None and is_newer(plugin, release.version) is True:
            out["left"].append(
                f"VaM's plugin is still {plugin}: apply parts plugin too, or VaM may not connect "
                "to the new hub"
            )
    # 3. The restart, once and LAST (review M6): an idle daemon restarts within half a second,
    # and the new one's start-up applier would race a plugin half still to run here.
    if switched_to is not None:
        out["left"].insert(0, _after_hub(install, switched_to))
    if not out["applied"] and not out["staged"] and not out["left"]:
        out["left"].append("nothing: both halves are already at this version")
    return out


def _running_here(bundle: Bundle) -> set[str]:
    """The version THIS process runs (the `app/<v>` it was imported from, and its own version
    number): a live process started from it, so prune keeps it."""
    import vam_mcp

    found = {plain_version(vam_mcp.__version__), running_version(bundle)}
    return {v for v in found if v is not None}


def _prune_after_switch(bundle: Bundle) -> None:
    """G-076 (spec 7.2): after a switch, remove the version folders nothing needs (about 45 MB
    each). :func:`prune` keeps the new current, the previous one, the version this process runs
    and every version a live process runs from (its in-use marker). Never fails the apply: the
    switch is done, and a folder left now goes at the next prune."""
    try:
        removed = prune(bundle, in_use=set())
    except Exception:  # noqa: BLE001 - housekeeping after the switch
        logger.warning("update: the old version folders could not be pruned", exc_info=True)
        return
    if removed:
        logger.info("update: removed the version folders nothing needs: %s", ", ".join(removed))


def _prepare_hub(
    install: Install, release: Release, fetch: Fetch
) -> tuple[HubDownload | None, dict[str, Any]]:
    current = _hub_version(install)
    if is_newer(current, release.version) is not True:
        return None, {
            "state": "unchanged",
            "version": current,
            "reason": f"VaM MCP {current} is not older than {release.version}",
        }
    if install.bundle is None:
        return None, {
            "state": "not_applied",
            "version": current,
            "reason": (
                "this VaM MCP is not the self-contained release, so it does not update itself"
            ),
            "how": _hub_how(),
        }
    return download_hub(install.bundle, release, fetch), {"state": "verified"}


def _protocol_mismatch(install: Install, version: str, wire: str) -> ProtocolMismatch:
    """Spec F2's refusal: the plugin would speak ``wire`` to a hub that stays on another one."""
    if install.bundle is not None:
        why = "this update leaves the hub behind"
        first = f"apply {version} with parts both, which moves the hub too"
    else:
        why = "this hub does not update itself"
        first = f"{_hub_how()}; then update the plugin"
    return ProtocolMismatch(
        f"VaM MCP's plugin {version} speaks wire protocol {wire}, and this hub speaks "
        f"{WIRE_PROTOCOL} and {why}, so VaM could not connect to it with that plugin; nothing "
        f"was changed. Update the hub first: {first}"
    )


def _protocol_only(release: Release, fetch: Fetch) -> ReleaseProtocol | None:
    """Spec F2, when the hub half is not applied: the release's protocol, from its update
    package downloaded and verified only to read `protocol.json`, never unpacked. A release
    without the package, or without a digest for it (never downloaded,
    :func:`updater.download_verified`), names none. A package that fails its size or digest check
    refuses the apply: the release is not what it lists."""
    name = APP_ASSET.format(version=release.version)
    asset = release.assets.get(name)
    if asset is None or declared_sha256(asset) is None:
        return None
    try:
        data = download_verified(asset, fetch)
    except UpdateError:
        # G-066: fixed words, and no chained cause: the transport's text stays out of every log.
        raise ApplyError(
            f"{name} could not be downloaded, or did not match the size and sha256 release "
            f"{release.version} lists, so its protocol cannot be read; nothing was changed"
        ) from None
    return release_protocol(data)


def _prepare_plugin(
    install: Install, release: Release, fetch: Fetch
) -> tuple[plugin_update.PluginDownload | None, dict[str, Any]]:
    if install.vam_root is None:
        return None, {
            "state": "unchanged",
            "reason": "this hub knows no VaM install (set VAM_MCP_VAM_ROOT), so it cannot update "
            "the plugin",
        }
    got = plugin_update.download_plugin(install.vam_root, release, fetch)
    if isinstance(got, plugin_update.PluginApply):
        return None, {"state": "unchanged", "reason": got.reason}
    return got, {"state": "verified"}


def _switch_plugin(
    install: Install, download: plugin_update.PluginDownload, out: dict[str, Any]
) -> dict[str, Any]:
    root = install.vam_root
    assert root is not None
    try:
        plugin_update.stage_download(root, download)
        if install.lease_file is None:
            result = plugin_update.PluginApply(
                download.version,
                "staged",
                False,
                None,
                f"VaM MCP's plugin {download.version} is staged; the hub installs it once VaM is "
                "closed",
            )
        else:
            result = plugin_update.apply_staged(
                root,
                lease_file=install.lease_file,
                requester=install.requester,
                ops=install.ops,
                alive=install.alive,
            )
    except Exception as exc:  # noqa: BLE001 - any failure here is reported, never lost
        # Review of #310, I1: a plain OSError (a file another program holds) escaped here, and
        # with it the hub half's result and its restart. Fixed words for anything that is not
        # already ours; the detail goes to a debug line.
        if isinstance(exc, UpdateError):
            failed = UpdateError(str(exc))
        else:
            logger.debug("update: the plugin half failed", exc_info=True)
            failed = ApplyError(
                f"VaM MCP's plugin {download.version} could not be installed "
                f"({type(exc).__name__}); try again with VaM closed"
            )
        if not out["applied"]:
            if isinstance(exc, UpdateError):
                raise
            raise failed from None
        # The hub is already switched: say so, and what failed, rather than lose the first half.
        out["left"].append(f"the plugin was not updated: {failed}")
        return {"state": "failed", "reason": str(failed)}
    view: dict[str, Any] = {"state": result.state, "reason": result.reason}
    if result.state == "applied":
        out["applied"].append(f"plugin {result.version}")
        out["left"].append("start VaM: it loads the new plugin when it starts")
        if result.backup is not None:
            view["previousKept"] = str(result.backup)
    elif result.state == "staged":
        out["staged"].append(f"plugin {result.version}")
        out["left"].append(
            "close VaM: the hub installs the staged plugin once VaM is closed (within a minute), "
            "and VaM loads it at its next start"
            if result.restart_vam
            else "the staged plugin is installed once VaM is closed and no other session holds "
            "the VaM lease"
        )
    return view


def _after_hub(install: Install, version: str) -> str:
    """What is left once the hub's version was switched: the shared hub restarts into it by itself
    when it answered the request; otherwise a person restarts it."""
    asked = False
    if install.restart is not None:
        try:
            asked = bool(install.restart())
        except Exception:  # noqa: BLE001 - the switch is done; the restart is the next step
            logger.debug("update: the restart request failed", exc_info=True)
    return hub_restart_step(version, asked=asked)


def hub_restart_step(version: str, *, asked: bool, pending: bool = False) -> str:
    """What the hub's restart into ``version`` (switched in, plain) waits for: by itself once
    idle when the shared hub answered the request (``asked``), and once every AI app has
    disconnected when that restart waits for them (``pending``, D-091); otherwise a person
    restarts it. ONE wording for an apply's `left` and `vam_health`'s `update.how` (G8 of the
    1.2.0 live run, D-098). Hub-written text only."""
    if pending:
        from vam_mcp.auto_update import RESTART_PENDING

        return RESTART_PENDING
    if asked:
        return (
            f"nothing for the hub: it restarts into VaM MCP {version} by itself once no call is "
            "running and no VaM lease is held. An AI app that then says it needs a restart, "
            "restart it"
        )
    from vam_mcp.shared_hub import hub_stop_command

    return (
        f"restart the hub into VaM MCP {version}: run {hub_stop_command()}, then restart your AI "
        "app"
    )


def rollback(install: Install, parts: str = "both") -> dict[str, Any]:
    """Put back the hub version and the plugin the last update replaced. No network."""
    if parts not in PARTS:
        raise ApplyError("rollback needs parts both, hub or plugin")
    with _one_at_a_time(install.env, wait=BUSY_WAIT_S):
        out: dict[str, Any] = {"mode": "rollback", "rolledBack": [], "left": []}
        # 1.2 spec A4: the versions this rollback leaves are listed for auto-update never to
        # apply again, and the ones it lands on are not (a person chose them, also when they roll
        # back a rollback).
        left: list[str] = []
        landed: list[str] = []
        if parts in ("both", "hub"):
            out["hub"] = _rollback_hub(install, out)
            if out["hub"]["state"] == "rolled_back":
                left.append(out["hub"]["from"])
                landed.append(out["hub"]["to"])
        if parts in ("both", "plugin"):
            plugin_before = _plugin_left(install)
            out["plugin"] = _rollback_plugin(install, out)
            if out["plugin"]["state"] == "rolled_back":
                landed.append(out["plugin"]["to"])
                if plugin_before is not None:
                    left.append(plugin_before)
                else:
                    logger.warning(
                        "update: the plugin version it rolled back from is unknown, so nothing "
                        "was recorded for auto-update"
                    )
        noted = tuple(dict.fromkeys(left))
        if (noted or landed) and not _rollback_record(
            install.env, note=noted, forget=tuple(dict.fromkeys(landed))
        ):
            out["left"].extend(
                f"auto-update could not record that {v} was rolled back, so it may install {v} "
                "again; set auto_update = false to prevent that"
                for v in noted
            )
        hub = out.get("hub") or {}
        if hub.get("state") == "rolled_back":  # the restart, once and LAST (review M6)
            out["left"].insert(0, _after_hub(install, hub["to"]))
        if not out["rolledBack"]:
            out["left"].append("nothing was rolled back; each half says why")
        return out


def _plugin_left(install: Install) -> str | None:
    """The plugin version a rollback is about to leave: the installed DLL's, else the version the
    plugin applier's record says it installed (it is only read while that is what is installed).
    None when neither can be read."""
    version = _plugin_version(install)
    if version is not None or install.vam_root is None:
        return version
    try:
        return plugin_update.applied_version(install.vam_root)
    except Exception:  # noqa: BLE001 - "cannot tell" is the answer
        return None


def _rollback_record(
    env: Mapping[str, str], *, note: tuple[str, ...] = (), forget: tuple[str, ...] = ()
) -> bool:
    """List the versions a rollback left and take off the ones a person chose on purpose, in
    `auto-update.json` (1.2 spec A4), in one change. Called inside the update lock, after the
    switch, so it uses the held variant. Tried :data:`RECORD_TRIES` times; then the versions left
    are kept in the pending note beside the file, which the pass reads as rolled back and the next
    write that lands folds in (PR A residual 1: a rollback's note dropped once was undone by the
    pass after the rollback's own hub restart). False when the versions left could be kept in
    neither: that is logged and never fails the update or rollback that already happened."""
    from vam_mcp import auto_update  # here, not at the top: the auto-update pass imports this

    path = auto_update.state_path(env)
    failure = ""
    for attempt in range(RECORD_TRIES):
        if attempt:
            _sleep(RECORD_PAUSE_S)
        try:
            auto_update.update_state_held(
                path, lambda state: auto_update.with_rollbacks(state, note=note, forget=forget)
            )
        except Exception as exc:  # noqa: BLE001 - the switch is done; the record is housekeeping
            failure = type(exc).__name__
        else:
            return True
    logger.warning(
        "update: auto-update's record of rolled-back versions could not be updated (%s)", failure
    )
    return bool(note) and auto_update.note_pending(path, note)


def _rollback_hub(install: Install, out: dict[str, Any]) -> dict[str, Any]:
    if install.bundle is None:
        return {
            "state": "unchanged",
            "reason": "this VaM MCP is not the self-contained release, so it keeps no earlier "
            "version to go back to",
        }
    try:
        done = rollback_hub(install.bundle, try_out=install.try_out)
    except ApplyError as exc:
        return {"state": "unchanged", "reason": str(exc)}
    out["rolledBack"].append(f"hub {done.version}")
    return {"state": "rolled_back", "from": done.previous, "to": done.version}


def _rollback_plugin(install: Install, out: dict[str, Any]) -> dict[str, Any]:
    if install.vam_root is None or install.lease_file is None:
        return {"state": "unchanged", "reason": "this hub knows no VaM install"}
    try:
        result = plugin_update.rollback_plugin(
            install.vam_root,
            lease_file=install.lease_file,
            requester=install.requester,
            ops=install.ops,
            alive=install.alive,
        )
    except UpdateError as exc:
        return {"state": "failed", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - the hub half's result and restart must survive
        # Review of #310, I1's rollback mirror: a plain OSError (the kept copy held open by
        # another program) escaped here, after the hub had already been flipped back. Fixed
        # words; the detail goes to a debug line.
        logger.debug("update: the plugin rollback failed", exc_info=True)
        return {
            "state": "failed",
            "reason": (
                f"the previous plugin could not be put back ({type(exc).__name__}); try again "
                "with VaM closed"
            ),
        }
    if result.state != "applied":
        return {"state": "unchanged", "reason": result.reason}
    out["rolledBack"].append(f"plugin {result.version}")
    out["left"].append("start VaM: it loads the previous plugin when it starts")
    return {"state": "rolled_back", "to": result.version, "reason": result.reason}


def run(install: Install, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """`vam_mcp_update`'s three modes (the router checked the arguments' shape)."""
    mode = str(arguments.get("mode", ""))
    parts = str(arguments.get("parts", "both"))
    if mode == "check":
        return check(install)
    if mode == "apply":
        return apply(install, str(arguments.get("version", "")), parts)
    if mode == "rollback":
        return rollback(install, parts)
    raise ApplyError("mode must be check, apply or rollback")


def hub_runner(
    env: Mapping[str, str], *, vam_root: Path | None, lease_file: Path | None, port: int
) -> Callable[[Mapping[str, Any], lease.Requester | None], dict[str, Any]]:
    """The running hub's `vam_mcp_update`: its own bundle and VaM install, the calling session's
    lease identity, and a restart request to the shared hub on ``port``."""

    def run_one(arguments: Mapping[str, Any], requester: lease.Requester | None) -> dict[str, Any]:
        install = hub_install(
            env, vam_root=vam_root, lease_file=lease_file, port=port, requester=requester
        )
        return run(install, arguments)

    return run_one


def press_restart(
    env: Mapping[str, str], port: int, *, detached_pending: Callable[[], bool]
) -> Callable[[], bool]:
    """The restart a press in VaM asks for when the hub already switched (D-092): the apply's
    own request to the shared hub on ``port`` (:func:`hub_install`'s ``restart``), kept DETACHED
    while ``detached_pending`` says a detached one waits. The newest request decides (D-091), so
    a plain one would cut off the AI apps an auto-update meant to wait for. True when a daemon
    answered."""

    def ask() -> bool:
        from vam_mcp.shared_hub import request_restart

        return request_restart(env, port, until_detached=detached_pending())

    return ask


def hub_install(
    env: Mapping[str, str],
    *,
    vam_root: Path | None,
    lease_file: Path | None,
    port: int,
    requester: lease.Requester | None = None,
) -> Install:
    """What the running hub updates: its own bundle (None outside one) and VaM install, as
    ``requester`` on the lease (default the hub's own, `plugin_update.hub_requester`), with a
    restart request to the shared hub on ``port`` once the hub half is switched. Shared by
    `vam_mcp_update` (:func:`hub_runner`) and the auto-update pass."""

    def restart() -> bool:
        from vam_mcp.shared_hub import request_restart

        return request_restart(env, port)

    def restart_detached() -> bool:
        from vam_mcp.shared_hub import request_restart

        return request_restart(env, port, until_detached=True)

    return Install(
        env=env,
        bundle=find_bundle(),
        vam_root=vam_root,
        lease_file=lease_file,
        requester=requester if requester is not None else plugin_update.hub_requester(),
        restart=restart,
        restart_detached=restart_detached,
    )
