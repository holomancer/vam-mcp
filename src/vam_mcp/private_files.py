# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""vam-mcp's own private files, and the one check that keeps an install from copying them (D-071).

An install and an audio import copy a file the caller names into the VaM folder. They guarded where
the copy LANDS and not where it came from, so `<VaM>/claude_mcp` as the source put the link token
in `Custom` (G-052). Every lane that opens a caller's file now asks here, twice:

* :meth:`PrivateFiles.check` on the path, before anything is written;
* :meth:`PrivateFiles.open` on the file it actually opened, so a folder swapped for a junction
  between the two is caught as well.

A place is recognised by where a path really LEADS, never by how it is spelt: the final path Windows
gives (case, 8.3 names, junctions, symlinks and subst drives are gone from it), and the identity of
the file and of every folder above it (volume and file id), which also answers for a hard link and
for this computer's own disk read through a share. What cannot be resolved is refused.

A path is not the only way a token travels: `vam-mcp configure --client-config` writes the pinned
one into any file, and `claude mcp add --env` into `~/.claude.json`. So :meth:`PrivateFiles.scan`
also reads every byte an install is about to place -- each file, each entry of an archive or a
folder after decompression, each member of a `.var` -- and refuses one that holds a token that is
LIVE now (:func:`_live_tokens`). A token no longer in use is not looked for: an old backup holds
nothing anyone can use.

Only what is listed in :func:`_places` is private. `Saves/vam_mcp` is not: it holds the user's own
content (replaced files, exports, checkpoints), which they may well install from.
"""

from __future__ import annotations

import contextlib
import ctypes
import lzma
import msvcrt
import os
import stat
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from vam_mcp.paths import hub_store_dir, is_link

#: A file or folder on its volume: (volume serial number, file id).
Identity = tuple[int, int]

#: A shorter token is not searched for: it would match ordinary text. vam-mcp mints 43 characters.
MIN_TOKEN_CHARS = 16
#: How much of a file is read at a time while it is searched for a token.
SCAN_CHUNK = 1024 * 1024
#: The most an archive or package may unpack to (spec section 5; the archive lane's cap too).
MAX_UNPACKED_BYTES = 4 * 1024**3
#: What reading a zip member can raise besides OSError: a bad CRC or header, an encrypted member,
#: a compression Python has no decoder for (Deflate64), a broken stream.
_UNREADABLE = (
    zipfile.BadZipFile,
    RuntimeError,
    # A RuntimeError already, so the sweep cannot tell it is listed (its mutant is left out);
    # named so the reader sees that Deflate64 is meant.
    NotImplementedError,
    zlib.error,
    EOFError,
    lzma.LZMAError,
)


@dataclass(frozen=True)
class _Place:
    """A whole private folder, or (``name``) one private file in a folder that is not: that file
    and the files named after it (``trust.json.lock``, ``trust.json.<pid>.tmp``)."""

    label: str
    folder: Path
    name: str | None = None

    def takes(self, name: str) -> bool:
        if self.name is None:
            return True
        low, own = os.path.normcase(name), os.path.normcase(self.name)
        return low == own or low.startswith(own + ".")


@dataclass(frozen=True)
class _Known:
    """A place as it is on disk right now: its folder's real path and identity."""

    place: _Place
    real: str
    identity: Identity | None


def _env() -> Mapping[str, str]:
    """The environment that says where the private files are (a seam: tests isolate it)."""
    return os.environ


def _places(vam_root: Path) -> list[_Place]:
    """Every file vam-mcp keeps a secret or the user's grants in."""
    # Imported here: these modules import the hub, which imports the installers that import this.
    from vam_mcp import configure, shared_hub
    from vam_mcp.config_file import config_path
    from vam_mcp.trust_persistence import PENDING_FILE_NAME, resolve_trust_path

    env = _env()
    cfg = configure.bridge_cfg_path(vam_root)
    trust, config = resolve_trust_path(env), config_path(env)
    state = "the hub's state folder"
    places = [
        _Place("the link token's folder, claude_mcp in the VaM folder", hub_store_dir(vam_root)),
        _Place("the plugin's config, BepInEx/config/vam.mcp.bridge.cfg", cfg.parent, cfg.name),
        _Place(state, shared_hub.state_dir(env)),
        # Also when VAM_MCP_STATE_DIR names another: the user's other hubs keep theirs here.
        _Place(state, shared_hub.default_state_dir(env)),
        _Place("the trust file", trust.parent, trust.name),
        _Place("the trust file", trust.parent, PENDING_FILE_NAME),
        _Place("the hub's config file", config.parent, config.name),
    ]
    # `vam-mcp configure` writes the pinned link token there. No APPDATA: there is no such file.
    with contextlib.suppress(configure.ConfigureError):
        client = configure.default_client_config_path(env)
        places.append(_Place("the MCP client's config", client.parent, client.name))
    return places


def _live_tokens(vam_root: Path) -> list[bytes]:
    """Every link token in use now, as bytes to search for, in UTF-8 and UTF-16 (a file PowerShell
    5.1 wrote). Unreadable sources give none: the path checks still stand."""
    from vam_mcp import shared_hub
    from vam_mcp.link_diagnosis import _cfg_token, _provisioned_token
    from vam_mcp.runtime import token_from_env

    env = _env()
    found = [_provisioned_token(vam_root), _cfg_token(vam_root), token_from_env(env)]
    for folder in {shared_hub.state_dir(env), shared_hub.default_state_dir(env)}:
        with contextlib.suppress(OSError):
            for path in sorted(folder.glob("hub-*.json")):
                state = shared_hub.read_state(path)
                found.append(state.token if state is not None else None)
    tokens = {t.strip() for t in found if t and len(t.strip()) >= MIN_TOKEN_CHARS}
    return sorted(
        {form for t in tokens for form in (t.encode("utf-8"), t.encode("utf-16-le"))}, key=len
    )


def _real(path: Path) -> str:
    return os.path.realpath(path, strict=True)


def _stat(path: Path) -> os.stat_result:
    return os.stat(path)


def _identity(st: os.stat_result) -> Identity | None:
    """None where the drive gives no file ids: two unknown files are not the same file."""
    return (st.st_dev, st.st_ino) if st.st_ino else None


def _final_path(fd: int) -> str:
    """The real path of an OPEN file (GetFinalPathNameByHandleW), whatever its name leads to now."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    final = kernel32.GetFinalPathNameByHandleW
    final.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
    buf = ctypes.create_unicode_buffer(32768)
    size = final(msvcrt.get_osfhandle(fd), buf, len(buf), 0)
    if not 0 < size < len(buf):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.value


def _plain(real: str) -> str:
    """A real path in one spelling: no long-path prefix, lower case."""
    if real.startswith("\\\\?\\UNC\\"):
        real = "\\\\" + real[8:]
    elif real.startswith("\\\\?\\"):
        real = real[4:]
    return os.path.normcase(real)


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("\\") + "\\")


def _listing(place: _Place, folder: Path) -> Iterator[Path]:
    """The private files there now. Links are not followed; one that vanishes meanwhile is gone."""
    pending = [folder]
    while pending:
        try:
            with os.scandir(pending.pop()) as it:
                for item in it:
                    if place.name is None and is_link(Path(item.path)):
                        # In a private folder, what a link leads to is not private for being
                        # linked. A named private file that is a link is followed (below).
                        continue
                    if not item.is_dir():
                        if place.takes(item.name):
                            yield Path(item.path)
                    elif place.name is None:
                        pending.append(Path(item.path))
        except FileNotFoundError:
            continue


def _file_ids(files: list[tuple[str, Path]]) -> dict[Identity, str]:
    """Each private file's identity, so a hard link to one is known for what it is."""
    found: dict[Identity, str] = {}
    for label, path in files:
        with contextlib.suppress(FileNotFoundError):
            identity = _identity(_stat(path))
            if identity is not None:
                found[identity] = label
    return found


class PrivateFiles:
    """The check, for one call: ``error`` is the caller's own refusal type."""

    def __init__(self, vam_root: Path, error: type[Exception]) -> None:
        self._error = error
        self._vam_root = vam_root
        self._live: list[bytes] | None = None  # read when the first bytes are scanned
        self._known: list[_Known] = []
        #: What exists now, so a folder ABOVE it can be refused: by real path, and by identity.
        self._inside: list[tuple[str, str]] = []
        self._above: dict[Identity, str] = {}
        self._folder_ids: dict[Path, Identity | None] = {}
        files: list[tuple[str, Path]] = []
        with self._fail_closed("that source", source_side=False):
            for place in _places(vam_root):
                try:
                    real = _real(place.folder)
                except FileNotFoundError:
                    # Not there yet. It may be by the time a file is opened, so its path counts.
                    missing = os.path.realpath(place.folder)
                    self._known.append(_Known(place, _plain(missing), None))
                    continue
                here = Path(real)
                self._known.append(_Known(place, _plain(real), self._folder_id(here)))
                listed = list(_listing(place, here))
                files += [(place.label, path) for path in listed]
                holds = [here] if place.name is None else listed
                self._inside += [(place.label, _plain(str(path))) for path in holds]
                for folder in {parent for path in holds for parent in path.parents}:
                    identity = self._folder_id(folder)
                    if identity is not None:
                        self._above.setdefault(identity, place.label)
            self._files = _file_ids(files)

    def check(self, path: Path, what: str = "that source") -> None:
        """Refuse a source, or one entry of a folder source, that is private, is in a private
        place, or is a folder that holds one. A path with nothing there is left to the caller.
        ``what`` names it in the refusal: an entry by its path in the folder, never its content."""
        with self._fail_closed(what, source_side=True):
            try:
                real = _real(path)
            except FileNotFoundError:
                return
            self._judge(real, _stat(Path(real)), what)

    def open(self, path: Path, what: str = "that source") -> IO[bytes]:
        """Open ``path`` for reading, refused if the file that OPENED is private."""
        stream = path.open("rb")
        try:
            with self._fail_closed(what, source_side=True):
                self._judge(_final_path(stream.fileno()), os.fstat(stream.fileno()), what)
        except BaseException:
            stream.close()
            raise
        return stream

    def scan(self, stream: IO[bytes], what: str, size: int | None = None) -> None:
        """Refuse ``what`` if the bytes ``stream`` gives hold a live link token. Read in chunks,
        each searched together with the end of the one before, so a token across two is found;
        never more than ``size`` bytes, the size the source declared."""
        tokens = self._tokens()
        if not tokens:
            return
        keep = len(tokens[-1]) - 1
        tail = b""
        seen = 0
        with self._readable(what):
            while True:
                chunk = stream.read(SCAN_CHUNK)
                if not chunk:
                    return
                seen += len(chunk)
                if size is not None and seen > size:
                    raise self._unreadable(what, "it holds more than it said")
                window = tail + chunk
                if any(token in window for token in tokens):
                    raise self._error(
                        f"refusing {what}: it holds VaM MCP's link token. Nothing was written"
                    )
                tail = window[-keep:]

    def scan_entry(self, opener: Callable[[], IO[bytes]], what: str, size: int) -> None:
        """:meth:`scan` a file of an archive or folder, opened by ``opener``; a file that cannot
        be read (Deflate64, encrypted, a bad CRC) is refused as such."""
        if not self._tokens():
            return
        with self._readable(what), opener() as stream:
            self.scan(stream, what, size)

    def scan_package(self, data: bytes, what: str) -> None:
        """:meth:`scan` a ``.var``'s bytes, and each of its files as VaM will read them."""
        if not self._tokens():
            return
        import io

        self.scan(io.BytesIO(data), what)
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            return  # not a package: the lane refuses it for that
        with archive:
            members = [info for info in archive.infolist() if not info.is_dir()]
            total = sum(info.file_size for info in members)
            if total > MAX_UNPACKED_BYTES:  # the first decompression in the .var lanes
                raise self._error(
                    f"refusing {what}: it would unpack to {total} bytes, over the "
                    f"{MAX_UNPACKED_BYTES}-byte limit. Nothing was written"
                )
            for info in members:
                self.scan_entry(
                    lambda info=info: archive.open(info),  # type: ignore[misc]
                    what,
                    info.file_size,
                )

    def _unreadable(self, what: str, why: str) -> Exception:
        return self._error(
            f"refusing {what}: it could not be read to check it for VaM MCP's link token ({why}). "
            "Nothing was written"
        )

    @contextlib.contextmanager
    def _readable(self, what: str) -> Iterator[None]:
        try:
            yield
        except self._error:
            raise
        except _UNREADABLE as exc:
            raise self._unreadable(what, type(exc).__name__) from exc

    def _tokens(self) -> list[bytes]:
        if self._live is None:
            self._live = _live_tokens(self._vam_root)
        return self._live

    def _judge(self, real: str, st: os.stat_result, what: str) -> None:
        text, own = _plain(real), _identity(st)
        folder, name = os.path.split(text)
        is_file = not stat.S_ISDIR(st.st_mode)
        for known in self._known:
            if known.place.name is None:
                if _under(text, known.real):
                    self._refuse(known.place.label, what)
            elif is_file and folder == known.real and known.place.takes(name):
                self._refuse(known.place.label, what)
        for label, inside in self._inside:
            if _under(inside, text):
                self._refuse(label, what)
        # The same questions by identity, for a spelling whose real path is another one.
        if own is not None and own in self._files:
            self._refuse(self._files[own], what)
        if own is not None and own in self._above:
            self._refuse(self._above[own], what)
        parents = [self._folder_id(parent) for parent in Path(real).parents]
        for known in self._known:
            if known.identity is None:
                continue
            if known.place.name is None:
                if known.identity in (own, *parents):
                    self._refuse(known.place.label, what)
            elif is_file and known.identity == parents[0] and known.place.takes(name):
                self._refuse(known.place.label, what)

    def _folder_id(self, folder: Path) -> Identity | None:
        if folder not in self._folder_ids:
            self._folder_ids[folder] = _identity(_stat(folder))
        return self._folder_ids[folder]

    def _refuse(self, label: str, what: str) -> None:
        raise self._error(
            f"refusing {what}: it is, or holds, VaM MCP's own private files ({label}). "
            "Nothing was written. Give a file or folder that does not hold them"
        )

    @contextlib.contextmanager
    def _fail_closed(self, what: str, *, source_side: bool) -> Iterator[None]:
        """A check that cannot be made is a refusal, saying which side could not be read (G-058:
        the source, or one of vam-mcp's own places), and "Try again" only for an error that
        clears by itself: a file another program has open."""
        try:
            yield
        except self._error:
            raise
        except (OSError, ValueError) as exc:
            failed = (
                f"{what} could not be read to check it against VaM MCP's own private files"
                if source_side
                else f"VaM MCP's own private files could not be read to check {what} against"
            )
            again = ". Try again once it is closed" if _in_use(exc) else ""
            raise self._error(
                f"refusing {what}: {failed} ({type(exc).__name__}). Nothing was written{again}"
            ) from exc


#: ERROR_SHARING_VIOLATION and ERROR_LOCK_VIOLATION: another program has the file open.
_IN_USE = (32, 33)


def _in_use(exc: BaseException) -> bool:
    return getattr(exc, "winerror", None) in _IN_USE
