# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Task 13 item 2 (pre-launch spec section 10): bring a sound file into VaM so a scene can use it.

The hub half of `vam_core_audio_import`. A sound file the user has anywhere on this computer is
COPIED into the write scope, ``Saves/vam_mcp/audio/<its name>``, and only that copy is handed to
VaM (the bridge's ``audio_import`` op puts it in the scene's clip library). So the scene ends up
pointing at a file inside VaM's own folder, and every write lands where every other agent write
lands ("write-scoped like other paths").

The rules, all checked before anything is written:

* a full local path (``check_local_path``: no network share, no relative path);
* a ``.wav``, ``.mp3`` or ``.ogg`` file -- the formats VaM's clip library loads. The copy's
  extension is lower-cased, because VaM's loader tests it case-sensitively;
* no ``#``, ``%`` or ``?`` in the name: VaM loads the clip through a ``file://`` URL, where those
  characters end or change the path; and no name Windows itself refuses;
* first bytes that look like that kind of sound. A SANITY CHECK against an obviously wrong file,
  not a security boundary: VaM's own decoder is the real test, and the bridge reports what it
  decoded (a clip with no length is refused there);
* at most :data:`MAX_AUDIO_BYTES`;
* the destination passes the write scope (which refuses names Windows opens as a device), and no
  folder on the way to it, nor the file itself, is a link or junction -- even one inside Saves/,
  since the copy would then land somewhere other than the path reported;
* never over a DIFFERENT file: VaM keys a clip by its file name alone, so two files with one name
  would be the same clip. The same bytes already there is fine and writes nothing.
"""

from __future__ import annotations

import io
import os
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

from vam_mcp.hub_install import HubInstallError, _write_new_file, check_local_path
from vam_mcp.paths import (
    FORBIDDEN_NAME_CHARS,
    MAX_NAME_LENGTH,
    PathScopeError,
    WriteScope,
    is_link,
)
from vam_mcp.private_files import PrivateFiles

#: Where imported sound files go, relative to the VaM folder (inside the write scope).
AUDIO_DIR = "Saves/vam_mcp/audio"

#: A generous cap for one clip (a long uncompressed .wav is tens of MB). Read through one handle.
MAX_AUDIO_BYTES = 100 * 1024 * 1024

_KINDS = (".wav", ".mp3", ".ogg")

#: Characters that end or change a file:// URL's path (fragment, escape, query).
_URL_SPECIAL = ("#", "%", "?")


class AudioImportError(ValueError):
    """The file cannot be imported (its path, kind, size or content); nothing was written."""


class AudioClashError(AudioImportError):
    """A different file of that name is already imported; nothing was written."""


class AudioWriteError(AudioImportError):
    """The copy could not be written or checked on disk (not the caller's fault)."""


@dataclass(frozen=True)
class AudioPlacement:
    """Where the copy is, VaM-relative, and whether it was already there byte for byte."""

    path: str
    already: bool
    size: int


def _looks_like(kind: str, head: bytes) -> bool:
    """Do the first bytes say this is a ``kind`` sound file? (A sanity check; see the module.)"""
    if kind == ".wav":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if kind == ".ogg":
        return head[:4] == b"OggS"
    if head[:3] == b"ID3":
        return True
    # An MPEG audio frame header: 11 sync bits, a real version (not 01), Layer III (01), a bitrate
    # index that is neither free (0) nor bad (15), and a sample rate index that is not 3.
    if len(head) < 3 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0:
        return False
    version = (head[1] >> 3) & 0x3
    layer = (head[1] >> 1) & 0x3
    bitrate = head[2] >> 4
    rate = (head[2] >> 2) & 0x3
    return version != 1 and layer == 1 and bitrate not in (0, 15) and rate != 3


def _read_source(source: Path, private: PrivateFiles) -> bytes:
    if source.is_dir():
        raise AudioImportError(f"{source.name} is a folder, not a sound file")
    if not source.is_file():
        raise FileNotFoundError(str(source))
    with private.open(source) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise AudioImportError(f"{source.name} is not a regular file")
        # Bounded: at most one byte over the cap is read, and that is refused.
        data = handle.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise AudioImportError(f"{source.name} is over the {MAX_AUDIO_BYTES}-byte limit")
    return data


def _refuse_links(vam_root: Path, rel: str) -> None:
    """No link or junction on the way from Saves/ to the copy, nor the copy itself."""
    parts = rel.split("/")
    for depth in range(2, len(parts) + 1):  # Saves/vam_mcp, Saves/vam_mcp/audio, the file
        step = vam_root.joinpath(*parts[:depth])
        try:
            linked = is_link(step)
        except OSError as exc:
            # Fail closed, naming the DESTINATION: the caller reads any other OSError as the user's
            # own file (review of #301, Minor 1).
            raise AudioWriteError(
                f"could not check {'/'.join(parts[:depth])}: {exc.strerror or exc}; nothing was "
                "written"
            ) from exc
        if linked:
            raise AudioImportError(
                f"refusing {'/'.join(parts[:depth])}: it is a link or junction, so the copy would "
                "land somewhere other than the path reported"
            )


def _same_file(target: Path, data: bytes) -> bool:
    """Is ``data`` already at ``target``? Sizes first, so a big different file is never read."""
    try:
        if not stat.S_ISREG(target.stat().st_mode):
            raise AudioWriteError(f"{target.name} exists and is not a file")
        if target.stat().st_size != len(data):
            return False
        return target.read_bytes() == data
    except OSError as exc:
        raise AudioWriteError(f"could not read the existing {target.name}: {exc}") from exc


def _move_no_replace(tmp: Path, target: Path) -> None:
    """Move ``tmp`` to ``target``, failing with FileExistsError if anything is there (Windows'
    rename never replaces)."""
    os.rename(tmp, target)


def place_audio_file(source: Path, *, scope: WriteScope) -> AudioPlacement:
    """Copy ``source`` to ``Saves/vam_mcp/audio/<name>``, atomically and never over another file.

    A network share stays refused (refusal audit phase 5, #27 KEPT): this tool is not
    client-gated (the careful profile allows it, `vam_invoke` reaches it), so nothing the user
    controls would stand between injected text and Windows offering their credentials."""
    try:
        check_local_path(str(source), offer_network=False)
    except HubInstallError as exc:
        raise AudioImportError(str(exc)) from exc
    kind = source.suffix.lower()
    if kind not in _KINDS:
        raise AudioImportError(f"{source.name}: VaM's clip library takes a .wav, .mp3 or .ogg file")
    if any(c in source.name for c in _URL_SPECIAL):
        raise AudioImportError(
            f"{source.name}: VaM loads a clip through a file URL, where '#', '%' and '?' change "
            "the path; rename the file without them"
        )
    if len(source.name) > MAX_NAME_LENGTH or any(
        c == "\0" or c in FORBIDDEN_NAME_CHARS for c in source.name
    ):
        raise AudioImportError(
            f"{source.name[:60]!r}: Windows does not allow that file name (a character it refuses, "
            f"or more than {MAX_NAME_LENGTH} characters)"
        )
    # After the name checks, so a name Windows refuses is reported as that (D-071).
    private = PrivateFiles(scope.vam_root, AudioImportError)
    private.check(source)
    name = source.stem + kind
    rel = f"{AUDIO_DIR}/{name}"
    try:
        # The hub's own folder: this writer chose it, not the agent (review M3).
        target = scope.validate(rel, hub_owned=True)
    except PathScopeError as exc:
        raise AudioImportError(f"{name} cannot be written into the VaM folder: {exc}") from exc
    _refuse_links(scope.vam_root, rel)

    data = _read_source(source, private)
    private.scan(io.BytesIO(data), "that source")
    if not _looks_like(kind, data[:16]):
        raise AudioImportError(f"{source.name} is not a {kind} sound file (its first bytes say so)")

    if target.exists():
        if _same_file(target, data):
            return AudioPlacement(rel, already=True, size=len(data))
        raise AudioClashError(
            f"{rel} already holds a different file. VaM names a clip by its file name, so a "
            f"second {name} would be the same clip: rename the file and import it again"
        )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AudioWriteError(f"could not create {AUDIO_DIR}: {exc}") from exc
    _refuse_links(scope.vam_root, rel)  # again, now that the folders exist
    # ATOMIC and NO-REPLACE, as the package installer does: the copy never appears half-written at
    # the name VaM will load, and a file that appeared meanwhile is never replaced. The temp name is
    # this call's own, so a leftover or another import's temp file is never touched.
    tmp = target.with_name(f".{name}.{uuid.uuid4().hex}.part")
    created = False
    try:
        _write_new_file(tmp, data)
        created = True
        _move_no_replace(tmp, target)
    except FileExistsError as exc:
        raise AudioClashError(f"{rel} appeared while importing; nothing was changed") from exc
    except OSError as exc:
        raise AudioWriteError(f"could not write {rel}: {exc}") from exc
    finally:
        if created and tmp.exists():
            tmp.unlink()
    return AudioPlacement(rel, already=False, size=len(data))
