# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Install older VaM content: ``.vac`` scene bundles and loose ``Custom/``/``Saves/`` archives.

Pre-launch spec section 5. Before ``.var`` packages (VaM 1.19) content was shared as a ``.vac`` (a
zip VaM's "Save Scene Legacy Package" writes: one scene ``.json`` at the top and every file it uses
stored flat beside it) or as a loose archive meant to be dropped onto the VaM folder. Both still
turn up on the Hub and on disk.

VaM can install a ``.vac`` itself by loading it, but its unpacking accepts absolute paths and
overwrites silently, and a load replaces the open scene. So this module unpacks both forms itself,
under rules stricter than VaM's:

* **classify by content, never by extension** (:func:`plan_install`);
* **refuse the whole archive** if any entry name is unsafe (absolute, drive letter, UNC, ``..``,
  NUL, ``:``, a character Windows forbids, reserved Windows name, 8.3 short name, trailing dot or
  space, too long), is a link, lands inside vam-mcp's own ``Saves/vam_mcp/``, collides with
  another entry, or the archive is too big -- the entry count is read BEFORE the archive's index;
* **write nothing until everything has passed**, then create each file exclusively, streaming it,
  and remove what this install wrote (files, folders, record) if any later step fails;
* **never overwrite**: an identical file is skipped, a different one refuses the install;
* **record every file written** under ``Saves/vam_mcp/installs/`` so an install can be undone by
  hand, and name every piece of plugin code it brought in.

A ``.var`` found inside goes through the ``.var`` lane's own checks (:mod:`vam_mcp.hub_install`).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import stat
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from vam_mcp import hub_install
from vam_mcp.hub_install import (
    HubInstallError,
    InstallClashError,
    _place_var,
    _safe_filename,
    _write_all,
    verify_var_payload,
)
from vam_mcp.paths import (
    FORBIDDEN_NAME_CHARS,
    PathScopeError,
    _reject_dangerous_form,
    is_link,
)
from vam_mcp.private_files import MAX_UNPACKED_BYTES, PrivateFiles

#: Zip-bomb caps (spec section 5).
MAX_ENTRIES = 20_000
#: The archive's central directory (its index) is refused above this, before it is parsed: the
#: index alone can hold millions of tiny records, each costing memory to parse.
MAX_INDEX_BYTES = 64 * 1024 * 1024
#: A top-level JSON larger than this is not read to decide whether it is a scene.
MAX_SCENE_PROBE_BYTES = 64 * 1024 * 1024
#: Windows refuses a path longer than this unless long paths are enabled; refused at planning.
MAX_TARGET_CHARS = 240
#: The most names of any one kind a reply lists (the counts are always complete).
MAX_LISTED = 50

#: The folders an install may write into, relative to the VaM folder.
ALLOWED_ROOTS = ("Custom", "Saves", "AddonPackages")
#: vam-mcp's own checkpoints and install records live here; an archive never writes into it.
OWN_FOLDER = ("saves", "vam_mcp")
RECORD_DIR = ("Saves", "vam_mcp", "installs")

#: Top-level folders that mark a loose archive (lower case). The old pre-1.19 ones are mapped.
_LOOSE_ROOTS = frozenset({"custom", "saves", "addonpackages", "textures", "import"})
#: Files dropped wherever they are: programs that VaM never runs.
_PROGRAM_EXTENSIONS = frozenset(
    {".exe", ".bat", ".cmd", ".ps1", ".msi", ".com", ".scr", ".vbs", ".sh", ".jar"}
)
#: Files VaM can run as plugins (a scene loads them by path; no per-package prompt).
_PLUGIN_EXTENSIONS = frozenset({".cs", ".cslist", ".dll"})
#: Files that may sit beside .var files in a ".var-only" archive and are simply dropped.
_DOC_EXTENSIONS = frozenset({".txt", ".md", ".pdf", ".jpg", ".jpeg", ".png", ".url", ".html"})
#: A dependency name worth passing on: Creator.Package.<version|latest|minN>.
_PACKAGE_UID = re.compile(r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.(\d+|latest|min\d+)$")

_DRIVE = re.compile(r"^[A-Za-z]:")
_CHUNK = 1024 * 1024


class LegacyInstallError(Exception):
    """The archive was refused; nothing was written (or what was written was removed again)."""


class ArchiveClashError(LegacyInstallError):
    """A DIFFERENT file is already at one of the archive's targets; nothing was written."""


@dataclass(frozen=True)
class ArchiveEntry:
    """One file in the archive. ``name`` is as stored (``/`` or ``\\`` separated); ``open`` gives a
    fresh binary stream of its bytes each time."""

    name: str
    size: int
    is_link: bool
    open: Callable[[], IO[bytes]]

    def read(self, limit: int | None = None) -> bytes:
        cap = self.size if limit is None else limit
        try:
            with self.open() as stream:
                return stream.read(cap + 1)
        except LegacyInstallError:
            raise
        except (zipfile.BadZipFile, RuntimeError, OSError, ValueError) as exc:
            raise LegacyInstallError(f"could not read {self.name!r}: {exc}") from exc


@dataclass
class InstallPlan:
    """What an install would do; built and fully checked before anything is written."""

    kind: str  # "scene_bundle" | "loose" | "vars_only" | "into"
    name: str
    files: list[tuple[str, ArchiveEntry]] = field(default_factory=list)
    vars: list[tuple[str, ArchiveEntry]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    plugin_code: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    unrecognised_dependencies: int = 0


@dataclass
class LegacyOutcome:
    plan: InstallPlan
    written: list[str]
    skipped: list[str]
    vars: list[str]
    record: str
    #: replace:true (refusal audit phase 5b, #33): where each replaced old file now is.
    moved_aside: list[str] = field(default_factory=list)


# --- reading a source -----------------------------------------------------------------------------


def _declared_index(stream: IO[bytes]) -> tuple[int, int]:
    """The entry count and index size an archive DECLARES, read from its end records alone.

    Read before ``zipfile`` parses the index, so a hostile index (millions of tiny records) is
    refused without the memory parsing it would cost. ``(-1, -1)`` when the end record is not
    found; ``zipfile`` then refuses the archive itself.
    """
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    tail = min(size, 65536 + 22)
    stream.seek(size - tail)
    data = stream.read(tail)
    at = data.rfind(b"PK\x05\x06")
    if at < 0 or at + 22 > len(data):
        return -1, -1
    count = int.from_bytes(data[at + 10 : at + 12], "little")
    index = int.from_bytes(data[at + 12 : at + 16], "little")
    if count == 0xFFFF or index == 0xFFFFFFFF:
        z64 = data.rfind(b"PK\x06\x06", 0, at)
        if z64 < 0 or z64 + 48 > len(data):
            return MAX_ENTRIES + 1, MAX_INDEX_BYTES + 1  # ZIP64 with no readable record: refuse
        count = int.from_bytes(data[z64 + 32 : z64 + 40], "little")
        index = int.from_bytes(data[z64 + 40 : z64 + 48], "little")
    stream.seek(0)
    return count, index


def _check_declared(stream: IO[bytes], name: str) -> None:
    count, index = _declared_index(stream)
    if count > MAX_ENTRIES:
        raise LegacyInstallError(
            f"refusing {name}: it declares {count} entries; the limit is {MAX_ENTRIES}"
        )
    if index > MAX_INDEX_BYTES:
        raise LegacyInstallError(f"refusing {name}: its index is {index} bytes, over the limit")


@contextlib.contextmanager
def read_source(
    source: Path, *, vam_root: Path, private: PrivateFiles | None = None
) -> Iterator[list[ArchiveEntry]]:
    """The entries of a zip archive (``.vac``/``.zip``) or a folder, readable inside the block.
    Refused if it is, or holds, one of vam-mcp's own private files (D-071)."""
    if private is None:
        private = PrivateFiles(vam_root, LegacyInstallError)
    private.check(source)
    if source.is_dir():
        yield _read_folder(source, private)
        return
    if not source.is_file():
        raise FileNotFoundError(str(source))
    with private.open(source) as stream:
        _check_declared(stream, source.name)
        try:
            archive = zipfile.ZipFile(stream)
        except (zipfile.BadZipFile, OSError) as exc:
            raise LegacyInstallError(
                f"{source.name} is not a zip archive or a folder: {exc}"
            ) from exc
        with archive:
            yield _zip_entries(archive)


@contextlib.contextmanager
def read_bytes_source(data: bytes, name: str) -> Iterator[list[ArchiveEntry]]:
    """The entries of a zip archive held in memory (a file fetched from the Hub)."""
    stream = io.BytesIO(data)
    _check_declared(stream, "the file")
    try:
        archive = zipfile.ZipFile(stream)
    except zipfile.BadZipFile as exc:
        raise LegacyInstallError(f"the file is not a zip archive: {exc}") from exc
    with archive:
        yield _zip_entries(archive)


def _zip_entries(archive: zipfile.ZipFile) -> list[ArchiveEntry]:
    entries = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        mode = info.external_attr >> 16

        def opener(info: zipfile.ZipInfo = info) -> IO[bytes]:
            return archive.open(info)

        entries.append(
            ArchiveEntry(
                name=info.filename,
                size=info.file_size,
                is_link=stat.S_ISLNK(mode),
                open=opener,
            )
        )
    return entries


def _is_link(path: Path) -> bool:
    """`paths.is_link`; a path that cannot be read is treated as no link (reading or placing it
    fails by itself)."""
    try:
        return is_link(path)
    except OSError:
        return False


class _FolderFile:
    """A file in a folder source, opened lazily; the size it had when listed is enforced."""

    def __init__(self, path: Path, private: PrivateFiles, what: str) -> None:
        self.path, self.private, self.what = path, private, what

    def __call__(self) -> IO[bytes]:
        return self.private.open(self.path, self.what)


def _read_folder(root: Path, private: PrivateFiles) -> list[ArchiveEntry]:
    entries: list[ArchiveEntry] = []
    stack = [root]
    while stack:
        folder = stack.pop()
        with os.scandir(folder) as it:
            for item in it:
                if len(entries) > MAX_ENTRIES:  # stop walking: the cap refuses it anyway
                    return entries
                path = Path(item.path)
                rel = path.relative_to(root).as_posix()
                if _is_link(path):
                    entries.append(ArchiveEntry(rel, 0, True, lambda: io.BytesIO(b"")))
                elif item.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif item.is_file(follow_symlinks=False):
                    what = f"{rel!r} in that source"
                    # G-058 (M1): the folder itself was checked, so a plain file in it cannot be
                    # a private file: only another name for one can (a hard link). The full check
                    # costs ~0.7 ms, so it runs for those alone, before anything is placed; the
                    # open-time check still runs on every file. A count of 0 (unknown) is checked.
                    st = os.lstat(path)
                    if st.st_nlink != 1:
                        private.check(path, what)
                    entries.append(
                        ArchiveEntry(rel, st.st_size, False, _FolderFile(path, private, what))
                    )
    return entries


# --- names ----------------------------------------------------------------------------------------


def _check_entry_name(raw: str) -> list[str]:
    """The entry's path segments, or a refusal naming why the name is unsafe."""
    if "\x00" in raw:
        raise LegacyInstallError(f"refusing the archive: an entry name holds a NUL: {raw!r}")
    if raw.startswith(("\\\\", "//")):
        raise LegacyInstallError(f"refusing the archive: {raw!r} is a UNC path")
    if _DRIVE.match(raw):
        raise LegacyInstallError(f"refusing the archive: {raw!r} names a drive letter")
    if raw.startswith(("/", "\\")):
        raise LegacyInstallError(f"refusing the archive: {raw!r} is an absolute path")
    if any(ch in FORBIDDEN_NAME_CHARS for ch in raw):
        raise LegacyInstallError(
            f"refusing the archive: {raw!r} has a character Windows does not allow in a name"
        )
    try:
        _reject_dangerous_form(raw)
    except PathScopeError as exc:
        raise LegacyInstallError(f"refusing the archive: {exc}") from exc
    parts = raw.replace("\\", "/").split("/")
    for seg in parts:
        if seg in ("", "."):
            raise LegacyInstallError(f"refusing the archive: {raw!r} has an empty path segment")
        # A second line: _reject_dangerous_form above already refuses a trailing dot or space
        # (paths.py), so no test can tell this one is missing; the sweep does not probe it.
        if seg != seg.rstrip(". "):
            raise LegacyInstallError(
                f"refusing the archive: {raw!r} has a segment with a trailing dot or space"
            )
    return parts


def safe_install_name(name: str, *, from_hub: bool = False) -> str:
    """The archive's name, as a scene folder and record name, or a refusal.

    The same rules as a ``.var`` file name: no separators, no Windows device or short name, no
    colon or other forbidden character, no trailing dot or space. A name the Hub sent is not
    echoed in the refusal (it is server-chosen text).
    """
    stem = name
    for suffix in (".vac", ".zip"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
    what = "the Hub's file name" if from_hub else f"the archive name {name!r}"
    bad = (
        not stem
        or len(stem) > 120
        or any(ch in stem for ch in "/\\\x00")
        or any(ch in FORBIDDEN_NAME_CHARS for ch in stem)
        or stem != stem.rstrip(". ")
        or stem in (".", "..")
    )
    if not bad:
        try:
            _reject_dangerous_form(stem)
        except PathScopeError as exc:
            detail = "" if from_hub else f" ({exc})"
            raise LegacyInstallError(f"refusing {what}: not a safe folder name{detail}") from exc
    if bad:
        raise LegacyInstallError(f"refusing {what}: not a safe folder name")
    return stem


# --- planning -------------------------------------------------------------------------------------


def _strip_wrapper(paths: list[list[str]]) -> list[list[str]]:
    """Drop ONE wrapper folder when every file sits under the same unrecognised top folder."""
    tops = {p[0] for p in paths}
    if (
        len(tops) == 1
        and all(len(p) > 1 for p in paths)
        and next(iter(tops)).lower() not in _LOOSE_ROOTS
    ):
        return [p[1:] for p in paths]
    return paths


def _json_doc(entry: ArchiveEntry) -> dict[str, Any]:
    if entry.size > MAX_SCENE_PROBE_BYTES:
        return {}
    try:
        doc = json.loads(entry.read().decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _is_scene(entry: ArchiveEntry) -> bool:
    return isinstance(_json_doc(entry).get("atoms"), list)


def _map_loose(parts: list[str]) -> str | None:
    """The modern target for a loose entry, or None to drop it (VaM's own old-folder table)."""
    low = [p.lower() for p in parts]
    if len(parts) < 2:
        return None
    if low[0] == "custom":
        return "/".join(["Custom", *parts[1:]])
    if low[0] == "saves":
        if len(parts) > 2 and low[1] == "scripts":
            return "/".join(["Custom", "Scripts", *parts[2:]])
        if len(parts) > 2 and low[1] == "assets":
            return "/".join(["Custom", "Assets", *parts[2:]])
        return "/".join(["Saves", *parts[1:]])
    if low[0] == "textures":
        return "/".join(["Custom", "Atom", "Person", "Textures", *parts[1:]])
    if low[0] == "import" and len(parts) > 2 and low[1] == "morphs":
        return "/".join(["Custom", "Atom", "Person", "Morphs", *parts[2:]])
    return None


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _var_name(name: str) -> str:
    """A ``.var`` entry's name with the suffix lower-cased (``X.VAR`` installs as ``X.var``)."""
    return name[:-4] + ".var" if _ext(name) == ".var" else name


def _add_loose(plan: InstallPlan, parts: list[str], entry: ArchiveEntry) -> None:
    source = "/".join(parts)
    mapped = _map_loose(parts)
    if mapped is None or _ext(mapped) in _PROGRAM_EXTENSIONS:
        plan.dropped.append(source)
        return
    target = mapped
    if _ext(target) == ".dll" and not target.lower().startswith("custom/scripts/"):
        plan.dropped.append(source)
        return
    plan.files.append((target, entry))


def check_into(into: str) -> list[str]:
    """The folder an ``into`` install writes to, as path segments: a folder UNDER ``Custom/`` or
    ``Saves/`` (refusal audit phase 5b, #35), never vam-mcp's own ``Saves/vam_mcp``."""
    raw = into.strip().replace("\\", "/").rstrip("/")
    rule = "'into' is a folder under Custom/ or Saves/, e.g. 'Custom/Atom/Person/Appearance/Mine'"
    if not raw:
        raise LegacyInstallError(f"{rule}; got an empty one")
    try:
        parts = _check_entry_name(raw)
    except LegacyInstallError as exc:
        reason = str(exc).removeprefix("refusing the archive: ")
        raise LegacyInstallError(f"{rule}; {reason}") from exc
    top = parts[0].lower()
    if top not in ("custom", "saves") or len(parts) < 2:
        raise LegacyInstallError(f"{rule}; got {into!r}")
    if top == "saves" and parts[1].lower() == OWN_FOLDER[1]:
        raise LegacyInstallError(f"{rule}; Saves/vam_mcp is VaM MCP's own folder")
    return ["Custom" if top == "custom" else "Saves", *parts[1:]]


def _add_into(plan: InstallPlan, into: list[str], parts: list[str], entry: ArchiveEntry) -> None:
    source = "/".join(parts)
    target = "/".join([*into, *parts])
    if _ext(target) in _PROGRAM_EXTENSIONS or (
        _ext(target) == ".dll" and not target.lower().startswith("custom/scripts/")
    ):
        plan.dropped.append(source)
        return
    plan.files.append((target, entry))


def plan_install(
    entries: list[ArchiveEntry], *, name: str, from_hub: bool = False, into: str | None = None
) -> InstallPlan:
    """Classify the archive and decide every target, refusing on ANY unsafe entry.

    ``into`` (refusal audit phase 5b, #35) places an archive that has no folders of its own (a zip
    of loose presets) under that folder; an archive that has its own folders keeps them.
    """
    into_parts = check_into(into) if into is not None else None
    if len(entries) > MAX_ENTRIES:
        raise LegacyInstallError(
            f"refusing the archive: it has {len(entries)} entries; the limit is {MAX_ENTRIES}"
        )
    total = sum(e.size for e in entries)
    if total > MAX_UNPACKED_BYTES:
        raise LegacyInstallError(
            f"refusing the archive: it would unpack to {total} bytes, over the "
            f"{MAX_UNPACKED_BYTES}-byte unpacked limit"
        )
    for entry in entries:
        if entry.is_link:
            raise LegacyInstallError(f"refusing the archive: {entry.name!r} is a link")
    if not entries:
        raise LegacyInstallError("refusing the archive: it holds no files")
    stem = safe_install_name(name, from_hub=from_hub)
    paths = _strip_wrapper([_check_entry_name(e.name) for e in entries])
    pairs = list(zip(paths, entries, strict=True))
    top_files = {p[0].lower(): e for p, e in pairs if len(p) == 1}
    meta = top_files.get("meta.json")
    scenes = [
        e for p, e in pairs if len(p) == 1 and _ext(p[0]) == ".json" and p[0].lower() != "meta.json"
    ]
    tops = {p[0].lower() for p in paths}

    if any(_is_scene(e) for e in scenes):
        plan = InstallPlan(kind="scene_bundle", name=stem)
        if meta is not None:
            _take_dependencies(plan, _json_doc(meta).get("dependencies"))
        for parts, entry in pairs:
            if len(parts) == 1 and parts[0].lower() == "meta.json":
                continue
            if _ext(parts[-1]) == ".var":
                plan.vars.append((_var_name(parts[-1]), entry))
            elif len(parts) > 1 and parts[0].lower() in _LOOSE_ROOTS:
                # Loose folders beside the scene go to their real homes, not into its folder.
                _add_loose(plan, parts, entry)
            elif _ext(parts[-1]) in _PROGRAM_EXTENSIONS:
                plan.dropped.append("/".join(parts))
            else:
                plan.files.append(("/".join(["Saves", "scene", stem, *parts]), entry))
    elif meta is not None and {"creatorname", "packagename"} <= {
        str(k).lower() for k in _json_doc(meta)
    }:
        raise LegacyInstallError(
            "this is a .var package saved under another name: resend with its version "
            "(version: N installs it as Creator.Package.N.var), or rename it by hand"
        )
    elif tops & _LOOSE_ROOTS:
        plan = InstallPlan(kind="loose", name=stem)
        for parts, entry in pairs:
            if _ext(parts[-1]) == ".var":
                plan.vars.append((_var_name(parts[-1]), entry))
            else:
                _add_loose(plan, parts, entry)
    elif any(_ext(p[-1]) == ".var" for p in paths) and all(
        _ext(p[-1]) == ".var" or (len(p) == 1 and _ext(p[0]) in _DOC_EXTENSIONS) for p in paths
    ):
        plan = InstallPlan(kind="vars_only", name=stem)
        for parts, entry in pairs:
            if _ext(parts[-1]) == ".var":
                plan.vars.append((_var_name(parts[-1]), entry))
            else:
                plan.dropped.append("/".join(parts))
    elif into_parts is not None:
        plan = InstallPlan(kind="into", name=stem)
        for parts, entry in pairs:
            if _ext(parts[-1]) == ".var":
                plan.vars.append((_var_name(parts[-1]), entry))
            else:
                _add_into(plan, into_parts, parts, entry)
    else:
        # Described by counts and file types, not names: names are archive-author text, and the
        # general scan for such text is Task 8b's (pre-launch spec 3b).
        files = [p for p in paths if len(p) == 1]
        folders = {p[0].lower() for p in paths if len(p) > 1}
        types = sorted({_ext(p[0]) or "(none)" for p in files})[:8]
        raise LegacyInstallError(
            "refusing the archive: it holds no scene, no Custom/Saves/AddonPackages folders and "
            f"no .var files; found {len(files)} file(s) at the top (types: "
            f"{', '.join(types) or 'none'}) and {len(folders)} other folder(s). To install its "
            "files anyway, resend with into: a folder under Custom/ or Saves/ (e.g. "
            "'Custom/Atom/Person/Appearance/Mine' for appearance presets)"
        )
    if into_parts is not None and plan.kind != "into":
        raise LegacyInstallError(
            f"this archive installs to its own folders (it is a {plan.kind.replace('_', ' ')}): "
            "resend without 'into'. Nothing was installed."
        )

    plan.plugin_code = [t for t, _e in plan.files if _ext(t) in _PLUGIN_EXTENSIONS]
    _refuse_own_folder_long_and_collisions(plan)
    return plan


def _take_dependencies(plan: InstallPlan, deps: object) -> None:
    """Pass on only names shaped like a package uid, capped; count the rest without echoing them
    (the list is creator-written text the agent is asked to act on)."""
    if not isinstance(deps, dict):
        return
    good = sorted(str(k) for k in deps if _PACKAGE_UID.fullmatch(str(k)))
    plan.dependencies = good[:MAX_LISTED]
    plan.unrecognised_dependencies = len(deps) - len(good)


def _refuse_own_folder_long_and_collisions(plan: InstallPlan) -> None:
    seen: dict[str, str] = {}
    targets = [t for t, _e in plan.files] + [f"AddonPackages/{n}" for n, _e in plan.vars]
    for target in targets:
        low = target.lower().split("/")
        if tuple(low[:2]) == OWN_FOLDER:
            raise LegacyInstallError(
                f"refusing the archive: {target!r} is inside VaM MCP's own folder (Saves/vam_mcp)"
            )
        if len(target) > MAX_TARGET_CHARS:
            raise LegacyInstallError(
                f"refusing the archive: a path is too long for Windows ({len(target)} characters)"
            )
        key = target.casefold()
        if key in seen:
            raise LegacyInstallError(
                f"refusing the archive: two entries land in the same place: {seen[key]!r} and "
                f"{target!r}"
            )
        seen[key] = target


# --- placing --------------------------------------------------------------------------------------


def _create_exclusive(path: Path, entry: ArchiveEntry) -> None:
    """Create ``path`` and stream the entry into it; never replace anything.

    ``O_CREAT | O_EXCL`` refuses an existing path (a file, a link, a reparse point), raising
    FileExistsError. The entry must produce exactly the size it declared.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_BINARY
    fd = os.open(path, flags, 0o600)
    try:
        written = 0
        with entry.open() as stream:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > entry.size:
                    break
                _write_all(fd, chunk)
        if written != entry.size:
            raise LegacyInstallError(f"{entry.name!r} changed while it was being installed")
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()
        raise
    os.close(fd)


def _same_content(path: Path, entry: ArchiveEntry) -> bool:
    """Whether the file at ``path`` already holds exactly the entry's bytes (compared in chunks)."""
    if not path.is_file() or path.stat().st_size != entry.size:
        return False
    with path.open("rb") as have, entry.open() as want:
        while True:
            a = have.read(_CHUNK)
            b = want.read(_CHUNK)
            if a != b:
                return False
            if not a:
                return True


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _check_target(vam_root: Path, target: str) -> Path:
    """The real path for ``target``, refused if it resolves outside its allowed folder."""
    first = target.split("/", 1)[0]
    if first not in ALLOWED_ROOTS:
        raise LegacyInstallError(f"refusing the archive: {target!r} is outside {ALLOWED_ROOTS}")
    path = vam_root / target
    real_root = (vam_root / first).resolve()
    real = path.resolve()
    if not _within(real, real_root):
        raise LegacyInstallError(
            f"refusing the archive: {target!r} would land outside the VaM folder"
        )
    if _within(real, (vam_root / "Saves" / "vam_mcp").resolve()):
        raise LegacyInstallError(
            f"refusing the archive: {target!r} is inside VaM MCP's own folder (Saves/vam_mcp)"
        )
    return path


def _make_folders(vam_root: Path, target: str, made: list[Path]) -> None:
    """Create the target's missing folders ONE level at a time, checking each new one is still
    inside its allowed folder (a junction swapped in mid-install cannot lead the next level out).
    Each folder this install created is added to ``made`` so a rollback can remove it."""
    parts = target.split("/")[:-1]
    current = vam_root / parts[0]
    if not current.exists():
        current.mkdir()
        made.append(current)
    real_root = current.resolve()
    for part in parts[1:]:
        current = current / part
        if not current.exists():
            current.mkdir()
            made.append(current)
        if _is_link(current) or not _within(current.resolve(), real_root):
            raise LegacyInstallError(
                f"refusing the archive: {target!r} would land outside the VaM folder"
            )


def install_archive(
    source: Path,
    *,
    vam_root: Path,
    name: str | None = None,
    replace: bool = False,
    into: str | None = None,
) -> LegacyOutcome:
    """Plan, check and place one archive or folder. Raises :class:`LegacyInstallError`."""
    private = PrivateFiles(vam_root, LegacyInstallError)
    with read_source(source, vam_root=vam_root, private=private) as entries:
        plan = plan_install(entries, name=name or source.name, into=into)
        return place(plan, vam_root=vam_root, source=str(source), replace=replace, private=private)


def install_archive_bytes(
    data: bytes,
    *,
    name: str,
    vam_root: Path,
    from_hub: bool = True,
    replace: bool = False,
    into: str | None = None,
) -> LegacyOutcome:
    """:func:`install_archive` for an archive held in memory, named by ``name``."""
    with read_bytes_source(data, name) as entries:
        plan = plan_install(entries, name=name, from_hub=from_hub, into=into)
        return place(
            plan,
            vam_root=vam_root,
            source="a file from the Hub" if from_hub else name,
            replace=replace,
        )


def place(
    plan: InstallPlan,
    *,
    vam_root: Path,
    source: str = "",
    replace: bool = False,
    private: PrivateFiles | None = None,
) -> LegacyOutcome:
    """Check every target, then write; nothing is kept unless every step succeeds.

    A DIFFERENT file already at a target is refused, unless ``replace`` (refusal audit phase 5b,
    #33): then each such file is MOVED to ``Saves/vam_mcp/replaced/<time>/<its path>`` before
    writing, and moved back if the install fails. A link at a target is always refused.
    """
    vam_root = Path(vam_root)
    todo: list[tuple[str, Path, ArchiveEntry]] = []
    skipped: list[str] = []
    clashes: list[str] = []
    links: list[str] = []
    # Different plain files a replace:true install moves aside: (path relative to vam_root, path).
    replaceable: list[tuple[str, Path]] = []
    for target, entry in plan.files:
        path = _check_target(vam_root, target)
        if _is_link(path):
            links.append(f"{target} (a link is there)")
        elif path.exists():
            if _same_content(path, entry):
                skipped.append(target)
            elif path.is_file():
                clashes.append(target)
                replaceable.append((target, hub_install.on_disk(path)))
                todo.append((target, path, entry))
            else:
                links.append(f"{target} (a folder is there)")
        else:
            todo.append((target, path, entry))

    addon = vam_root / "AddonPackages"
    var_todo: list[tuple[str, bytes]] = []
    for var_name, entry in plan.vars:
        if entry.size > hub_install.MAX_DOWNLOAD_BYTES:
            raise LegacyInstallError(
                f"refusing the archive: {var_name} is over the "
                f"{hub_install.MAX_DOWNLOAD_BYTES}-byte .var limit"
            )
        try:
            _safe_filename(var_name, from_hub=False)
            # Read ONCE: these exact bytes are checked and then written.
            data = entry.read(hub_install.MAX_DOWNLOAD_BYTES)
            if len(data) > hub_install.MAX_DOWNLOAD_BYTES:
                raise HubInstallError(f"{var_name} is over the .var size limit")
            verify_var_payload(data)
        except HubInstallError as exc:
            raise LegacyInstallError(f"refusing the archive: {var_name}: {exc}") from exc
        _check_target(vam_root, f"AddonPackages/{var_name}")
        existing = addon / var_name
        if _is_link(existing):
            links.append(f"AddonPackages/{var_name} (a link is there)")
            continue
        if existing.exists():
            if not existing.is_file():
                links.append(f"AddonPackages/{var_name} (a folder is there)")
                continue
            if existing.read_bytes() == data:
                skipped.append(f"AddonPackages/{var_name}")
                continue
            clashes.append(f"AddonPackages/{var_name}")
            replaceable.append((f"AddonPackages/{var_name}", hub_install.on_disk(existing)))
        var_todo.append((var_name, data))

    if links:
        also = (
            f" (Its different files, {', '.join(clashes[:MAX_LISTED])}, could be moved aside "
            "with replace: true.)"
            if clashes
            else ""
        )
        raise ArchiveClashError(
            "refusing the archive: a link or folder is where its files go: "
            + ", ".join(links[:MAX_LISTED])
            + ". VaM MCP never replaces a link or folder: move or remove it yourself, then "
            "resend. Nothing was written." + also
        )
    too_long = [
        rel
        for rel, _p in replaceable
        if len(rel) + hub_install.ASIDE_PREFIX_CHARS > MAX_TARGET_CHARS
    ]
    if replace and too_long:
        raise ArchiveClashError(
            "refusing the archive: the old "
            + ", ".join(too_long[:MAX_LISTED])
            + " has too long a path to keep under Saves/vam_mcp/replaced/: move or remove it "
            "yourself, then resend. Nothing was written."
        )
    if clashes and not replace:
        raise ArchiveClashError(
            "refusing the archive: it would overwrite different files already there: "
            + ", ".join(clashes[:MAX_LISTED])
            + ". Nothing was written. Resend with replace: true to move those files aside (they "
            "are kept under Saves/vam_mcp/replaced/) and install this archive."
        )

    if private is not None:
        # D-071: the bytes about to be placed, before any is written: a live link token in a
        # config written anywhere (`configure --client-config`, `claude mcp add --env`).
        for _target, _path, entry in todo:
            private.scan_entry(entry.open, f"{entry.name!r} in that source", entry.size)
        for var_name, data in var_todo:
            private.scan_package(data, f"{var_name} in that source")

    written: list[Path] = []
    made: list[Path] = []
    written_names: list[str] = []
    placed_vars: list[str] = []
    moved: list[tuple[Path, Path]] = []  # (original, where it went)
    aside_dir: Path | None = None
    try:
        if replaceable:
            try:
                aside_dir = hub_install.make_aside_dir(vam_root)
            except HubInstallError as exc:
                raise LegacyInstallError(f"refusing the archive: {exc}") from exc
        for rel, original in replaceable:
            assert aside_dir is not None
            aside = aside_dir.joinpath(*rel.split("/")[:-1], original.name)
            try:
                aside.parent.mkdir(parents=True, exist_ok=True)
                hub_install.move_no_replace(original, aside)
            except OSError as exc:
                raise LegacyInstallError(
                    f"could not move the old {rel} aside ({hub_install.why_move_failed(exc)}); "
                    "nothing of this install was kept"
                ) from exc
            moved.append((original, aside))
        for target, path, entry in todo:
            _make_folders(vam_root, target, made)
            try:
                _create_exclusive(path, entry)
            except FileExistsError as exc:
                raise LegacyInstallError(
                    f"{target!r} appeared while installing; nothing of this install was kept"
                ) from exc
            written.append(path)
            written_names.append(target)
        for var_name, data in var_todo:
            try:
                var_path, already, _moved = _place_var(addon, var_name, data)
            except InstallClashError as exc:
                # Checked above: a .var that is here now arrived while this install ran.
                raise LegacyInstallError(
                    f"{var_name} appeared while installing; nothing of this install was kept"
                ) from exc
            except HubInstallError as exc:
                raise LegacyInstallError(
                    f"{var_name}: {exc}; nothing of this install was kept"
                ) from exc
            if not already:
                written.append(var_path)
            placed_vars.append(var_name)
        record = _write_record(
            vam_root,
            plan,
            source=source,
            written=written_names,
            skipped=skipped,
            vars=placed_vars,
            moved_aside=[str(aside) for _o, aside in moved],
        )
    except BaseException as exc:
        for path in reversed(written):
            with contextlib.suppress(OSError):
                path.unlink()
        stranded: list[str] = []
        for original, aside in reversed(moved):
            try:
                hub_install.move_no_replace(aside, original)  # never over a new arrival
            except OSError:
                stranded.append(str(aside))
        if aside_dir is not None:
            _remove_empty_tree(aside_dir)
        for folder in reversed(made):
            with contextlib.suppress(OSError):
                folder.rmdir()
        if stranded and isinstance(exc, Exception):
            raise LegacyInstallError(
                f"{exc}; {len(stranded)} old file(s) could not be put back (something is now in "
                "their place) and are kept at: " + ", ".join(stranded[:MAX_LISTED])
            ) from exc
        raise
    return LegacyOutcome(
        plan=plan,
        written=written_names,
        skipped=skipped,
        vars=placed_vars,
        record=str(record),
        moved_aside=[str(aside) for _o, aside in moved],
    )


def _remove_empty_tree(top: Path) -> None:
    """Remove ``top`` and its sub-folders when they hold no files (a rolled-back aside folder)."""
    if not top.is_dir() or _is_link(top):
        return
    for folder in sorted((p for p in top.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        with contextlib.suppress(OSError):
            folder.rmdir()
    with contextlib.suppress(OSError):
        top.rmdir()


def _write_record(
    vam_root: Path,
    plan: InstallPlan,
    *,
    source: str,
    written: list[str],
    skipped: list[str],
    vars: list[str],
    moved_aside: list[str] | None = None,
) -> Path:
    folder = vam_root.joinpath(*RECORD_DIR)
    body: dict[str, Any] = {
        "name": plan.name,
        "kind": plan.kind,
        "source": source,
        "written": written,
        "skipped": skipped,
        "vars": vars,
        "dropped": plan.dropped,
        "pluginCode": plan.plugin_code,
        "dependencies": plan.dependencies,
    }
    if moved_aside:
        body["movedAside"] = moved_aside
    data = (json.dumps(body, indent=2) + "\n").encode("utf-8")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for n in range(1, 1000):
            path = folder / (f"{plan.name}.json" if n == 1 else f"{plan.name} ({n}).json")
            try:
                hub_install._write_new_file(path, data)
            except FileExistsError:
                continue
            return path
    except OSError as exc:
        raise LegacyInstallError(
            f"could not write the install record ({type(exc).__name__}); nothing of this install "
            "was kept"
        ) from exc
    raise LegacyInstallError(f"could not write an install record for {plan.name!r}")
