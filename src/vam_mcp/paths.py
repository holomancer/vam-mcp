# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
r"""Path/scope gating for agent writes - Windows-hardened (P1-09, D-005 sec 12 / sec 15.1 R-B).

Every agent-initiated write must land inside the one writable scope (``<vam_root>/Saves``) and
nowhere else. ``os.path.realpath`` alone is insufficient on Windows (Security NEW-6), so
``WriteScope.validate`` rejects the dangerous *forms* lexically first - UNC / ``\\?\`` device paths,
alternate data streams (``file:stream``), 8.3 short names (``PROGRA~1``), drive-relative (``C:foo``)
and explicit ``..`` - then resolves (collapsing ``..`` and following any symlink) and prefix-checks
against the writable root with case-insensitive matching. A symlink or junction that points out of
the scope fails the post-resolve prefix check. Two hard exclusions on top (R-B): the
``AddonPackages`` and ``BepInEx`` trees are never writable (a session-plugin/autoload write =
persistence), and the bridge/token/audit store is relocated OUT of ``Saves/`` via ``hub_store_dir``
so the agent can neither tamper with the token nor delete the audit log.

Pure validation - no file I/O of its own (only ``resolve`` touches the fs to canonicalize). The
actual write must still refuse to write through a link at the I/O boundary, to close the
validate->write TOCTOU (SPEC NEW-6): the writers create with ``O_CREAT | O_EXCL``, which fails on
any existing path, a link or junction included (``hub_install._write_new_file``). Windows only
(D-072).
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

#: Path segments that are NEVER agent-writable, even under a misconfigured root (R-B). Lowercased;
#: matched against every segment of the resolved path as defense-in-depth behind the scope check.
#: R-B also names the Scripts-autoload paths, but under the real Saves-only scope those live under
#: ``vam_root/Custom`` (outside Saves), already blocked by ``_check_scope``; the exact autoload
#: segment is confirmed in the P1-06 live pass (over-excluding "scripts" would false-deny a folder).
DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = ("addonpackages", "bepinex")
#: The hub's own folder under the writable root (final security review M3). An agent-chosen write
#: there could replace a checkpoint the next restore trusts or plant an install record a later
#: uninstall acts on, so only the hub's own writers may name it (``validate(..., hub_owned=True)``).
HUB_OWNED_SUBDIR = "vam_mcp"

#: Reserved Windows DOS device names - a component with one of these stems opens the DEVICE, not a
#: file in Saves (``CON``=console, ``NUL``=discard, ``COM1``/``LPT1``=ports), redirecting the write
#: off-filesystem. The stem is the part before the first dot, so ``CON.json`` maps to ``CON`` too.
#: Every name Windows opens as a DEVICE rather than a file (Microsoft, "Naming Files, Paths, and
#: Namespaces"; the same set as Python's `ntpath.isreserved`): the console pair CONIN$/CONOUT$ and
#: the superscript COM/LPT digits too (P3-4 sweep: a write to `Saves/COM<sup1>.png` reached a
#: device). Escaped, because the source stays ASCII.
_SUPERSCRIPT_DIGITS = "¹²³"
_RESERVED_DOS_NAMES: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
    | {f"com{d}" for d in _SUPERSCRIPT_DIGITS}
    | {f"lpt{d}" for d in _SUPERSCRIPT_DIGITS}
)

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SEP_SPLIT = re.compile(r"[\\/]+")
#: An 8.3 short-name component carries ``~`` + a digit (``PROGRA~1``); reject rather than try to
#: expand a not-yet-existing target (VaM scene/preset names never contain this form).
_SHORT_NAME_RE = re.compile(r"~\d")


#: Characters Windows refuses in a file name (NUL aside, which callers test for themselves).
FORBIDDEN_NAME_CHARS = frozenset('<>"|?*') | {chr(c) for c in range(1, 32)}
#: The longest file or folder name Windows takes.
MAX_NAME_LENGTH = 255

#: Windows reparse tags that make a path point somewhere else (symbolic link, junction). Other
#: reparse points -- OneDrive placeholders, deduplicated files -- are ordinary files to us.
_LINK_TAGS = frozenset({0xA000000C, 0xA0000003})


class PathScopeError(ValueError):
    """A write path that escapes the agent-writable scope or hits a hard-excluded location."""


def is_link(path: Path) -> bool:
    """A symbolic link or a junction (a Windows mount point), read without following it. A path that
    does not exist is not one; a path that cannot be read raises OSError, for the caller to judge.

    Read from the reparse tag, never `Path.is_junction` or `os.path.isjunction`: those exist only
    from Python 3.12, and a check that is quietly skipped on 3.11 let audio_import follow a junction
    there (CI, 2026-12-01). Both checks stay: S_ISLNK answers for a symlink (its tag does too, a
    second guard), the tag alone for a junction (a junction is not S_ISLNK).
    """
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if not getattr(st, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
        return False
    return getattr(st, "st_reparse_tag", 0) in _LINK_TAGS


#: Separator in a VaM package ref: ``Creator.Pack.1:/Custom/Atom/Person/Appearance/X.vap``.
PACKAGE_REF_SEP = ":/"


def is_package_ref(raw: str) -> bool:
    """Public name for :func:`_is_package_ref` (a "Creator.Pack.1:/..." address)."""
    return _is_package_ref(raw)


def _is_package_ref(raw: str) -> bool:
    r"""Is ``raw`` a package ref rather than a Windows absolute path?

    **The separator alone is not enough, and assuming it was let a path escape.** ``C:/Users/x``
    CONTAINS ``:/``, so a bare ``PACKAGE_REF_SEP in raw`` test parses it as a ref to a package named
    ``C`` -- which then skips the install-root check entirely, because a package ref is resolved
    inside the package index and needs no filesystem confinement. Caught by the first test written
    against it (a read of ``C:/Users/someone/.ssh/id_rsa`` was accepted).

    A drive letter is exactly one alphabetic character; a VaM package uid is
    ``Creator.Package.version`` and never is. That single-character test is the whole discriminator,
    plus a separator check so ``some/dir:/x`` cannot pose as one either.
    """
    head, sep, _ = raw.partition(PACKAGE_REF_SEP)
    if not sep:
        return False
    if len(head) == 1 and head.isalpha():
        return False  # a drive letter, so this is C:/... not a package ref
    return "/" not in head and "\\" not in head


def _reject_dangerous_form(raw: str, *, short_folders: bool = False) -> None:
    """Reject the dangerous path FORMS lexically, before any resolution.

    ``short_folders`` admits an 8.3 name (``RUNNER~1``) for a FOLDER on the way, never for the last
    name. Only for reading the user's own file: a write or an install-scoped read compares names.

    Shared by :class:`WriteScope` and :class:`ContentScope`: these forms are dangerous regardless of
    which scope the path is later checked against, and a read confined to the install root needs the
    same lexical pass a write does.
    """
    # UNC / device namespace: two leading separators (\\server, \\?\, \\.\, //server).
    if raw.startswith(("\\\\", "//")):
        raise PathScopeError(f"UNC/device path not allowed: {raw!r}")
    # Alternate data stream: a colon anywhere except the drive-letter separator.
    after_drive = _DRIVE_RE.sub("", raw, count=1)
    if ":" in after_drive:
        raise PathScopeError(f"alternate data stream / stray colon not allowed: {raw!r}")
    # Drive-relative (C:foo, no separator after the drive) - resolves against the drive's CWD.
    drive = _DRIVE_RE.match(raw)
    if drive and len(raw) > 2 and raw[2] not in "\\/":
        raise PathScopeError(f"drive-relative path not allowed: {raw!r}")
    segments = _SEP_SPLIT.split(raw.replace("\\", "/"))
    last = max((i for i, seg in enumerate(segments) if seg), default=0)  # past a trailing slash
    for index, seg in enumerate(segments):
        if seg == "..":
            raise PathScopeError(f"parent traversal not allowed: {raw!r}")
        # Second review, MINOR 3: Windows strips a name's trailing dots and spaces, so `vam_mcp.`
        # opens `vam_mcp` -- past every name check made on the string (the hub-owned folder, the
        # hard exclusions) while that folder does not exist yet. A drive (`C:`) is not a name.
        if seg.endswith((".", " ")) and not _DRIVE_RE.fullmatch(seg):
            raise PathScopeError(f"a trailing dot or space in a name is not allowed: {seg!r}")
        short_ok = short_folders and index < last
        if _SHORT_NAME_RE.search(seg) and not short_ok:
            raise PathScopeError(f"8.3 short-name component not allowed: {seg!r}")
        # A reserved DOS device stem opens the device, not a file (a trailing dot is stripped).
        if seg.split(".", 1)[0].strip().rstrip(".").lower() in _RESERVED_DOS_NAMES:
            raise PathScopeError(f"reserved DOS device name not allowed: {seg!r}")


def looks_absolute(raw: str) -> bool:
    r"""Is `raw` an absolute path in EITHER platform's terms, decided lexically?

    `Path.is_absolute()` answers for the HOST, and both directions leak:

    * on POSIX, `Path("C:/Windows/System32/config/SAM").is_absolute()` is **False**, so a Windows
      drive path was joined UNDER the install root and sailed through the escape check as an
      ordinary relative name;
    * on Windows, `Path("/etc/passwd").is_absolute()` is **False** too (it is drive-relative there).

    VaM is Windows-only, so the paths arriving here are Windows paths -- but the hub is pure Python
    and its tests run on Linux, and a confinement check that means something different depending on
    where it runs is not a confinement check. Deciding lexically makes the answer the same
    everywhere: a drive letter followed by a separator, or a leading separator of either kind.
    """
    text = raw.strip()
    if not text:
        return False
    if _DRIVE_RE.match(text):
        return True
    return text[0] in "\\/"


def _resolve_against(vam_root: Path, raw: str) -> Path:
    p = Path(raw.replace("\\", "/"))
    # NOT `p.is_absolute()`: see looks_absolute. An absolute path we cannot resolve on this host
    # (a Windows drive path on POSIX) still must not be treated as install-relative -- anchoring it
    # to the filesystem root is what keeps the escape check able to SEE it.
    if looks_absolute(raw) and not p.is_absolute():
        return Path("/", *[part for part in p.parts if part not in ("/", "\\")]).resolve()
    target = p if p.is_absolute() else (vam_root / p)
    return target.resolve()


def hub_store_dir(vam_root: Path) -> Path:
    """Where bridge-info / token / audit live - a sibling of ``Saves/``, OUTSIDE the scope (R-B).

    The prototype put these under ``Saves/claude_bridge/``, letting the agent tamper with the token
    or delete the audit log. Relocating them here means ``WriteScope.validate`` structurally refuses
    any agent write to them (they are not under the writable root).
    """
    return (vam_root / "claude_mcp").resolve()


@dataclass(frozen=True)
class ContentScope:
    """Confinement for a path naming CONTENT VaM should READ (P3-05's preset path).

    **WriteScope is the wrong gate for this, and that is the whole reason this type exists.** P3-05
    originally specified "scope the non-package shape through WriteScope", which was written before
    anyone checked where presets live. Two independent reasons it cannot work:

    * ``WriteScope`` admits only ``<vam_root>/Saves``, but appearance presets live in
      ``<vam_root>/Custom/Atom/Person/Appearance`` -- verified on the real install, which holds a
      ``.vap`` there and none under ``Saves``. Scoping a preset read through the write scope would
      deny the STANDARD location and leave the tool able to load almost nothing.
    * ``_reject_dangerous_lexical`` rejects any colon after a drive letter as an alternate data
      stream, so every ``Creator.Pack.1:/...`` package ref would be refused as malformed.

    So the boundary here is the INSTALL ROOT, not the writable scope: a read may address any content
    VaM itself ships or has installed, and may not address the rest of the disk. That is a real
    confinement (no ``C:/Users/...`` reads) without pretending a read is a write.

    A package ref is passed through: everything after ``:/`` is resolved by VaM inside the mounted
    package index, so it addresses package contents rather than the filesystem. The in-package
    remainder is still checked for ``..`` -- cheap, and it costs nothing to not rely on VaM's
    resolver being traversal-safe.

    ``validate`` returns the string to FORWARD, deliberately un-resolved: VaM's FileManager
    understands install-relative paths and package refs, and handing it a resolved absolute path
    would change what it receives.
    """

    vam_root: Path
    #: What the outside-the-install refusal tells the user to do instead; ``None`` = the preset
    #: wording (VaM refuses a preset from outside its folder).
    outside_hint: str | None = None

    def validate(self, candidate: str) -> str:
        raw = str(candidate).strip()
        if not raw:
            raise PathScopeError("empty path")
        if _is_package_ref(raw):
            package, _, inner = raw.partition(PACKAGE_REF_SEP)
            if not package.strip():
                raise PathScopeError(f"package ref has no package uid: {raw!r}")
            for seg in _SEP_SPLIT.split(inner.replace("\\", "/")):
                if seg == "..":
                    raise PathScopeError(f"parent traversal not allowed in a package ref: {raw!r}")
            return raw
        # A bare path: reuse the write scope's lexical rejections (UNC/device, ADS, drive-relative,
        # traversal, 8.3, DOS device names), then confine to the install root instead of Saves.
        _reject_dangerous_form(raw)
        resolved = _resolve_against(self.vam_root, raw)
        root = os.path.normcase(str(self.vam_root.resolve()))
        target = os.path.normcase(str(resolved))
        if not target.startswith(root + os.sep):
            # Refusal audit phase 2 (#26, KEEP): VaM itself refuses a preset from outside its
            # folder ("non-secure path", live probe 2026-11-18); D-053 rule 3 names the route.
            hint = self.outside_hint or (
                "VaM itself refuses "
                "a preset from outside its folder; copy the file into the install (for a look, "
                "Custom/Atom/Person/Appearance/) or install its package, then give that path"
            )
            raise PathScopeError(
                f"path escapes the VaM install {self.vam_root}: {resolved}. {hint}"
            )
        return raw


@dataclass(frozen=True)
class WriteScope:
    """The single writable scope (``<vam_root>/Saves``) plus the hard-excluded trees."""

    vam_root: Path
    writable_subdir: str = "Saves"
    excluded_dirs: tuple[str, ...] = DEFAULT_EXCLUDED_DIRS

    @property
    def writable_root(self) -> Path:
        return (self.vam_root / self.writable_subdir).resolve()

    @property
    def hub_owned_root(self) -> Path:
        """``Saves/vam_mcp``: checkpoints, install records, imported audio, default screenshots."""
        return self.writable_root / HUB_OWNED_SUBDIR

    def validate(self, candidate: str, *, hub_owned: bool = False) -> Path:
        """Return the resolved, in-scope path for ``candidate`` (``vam_root``-relative or absolute).

        Raises :class:`PathScopeError` on any dangerous form, scope escape, or hard-excluded target.
        ``hub_owned=True`` admits the hub's own folder (``Saves/vam_mcp``) and is for the hub's OWN
        writers and readers only, never a path an agent chose (final security review M3).
        """
        raw = str(candidate).strip()
        if not raw:
            raise PathScopeError("empty path")
        self._reject_dangerous_lexical(raw)
        resolved = self._resolve(raw)
        self._check_scope(resolved)
        self._check_excluded(resolved)
        if not hub_owned:
            self._check_hub_owned(resolved)
        return resolved

    def _check_hub_owned(self, resolved: Path) -> None:
        # On the RESOLVED path, so a junction or symlink into the folder is caught too. Lowercased
        # on every platform, like _check_excluded: a case variant must not slip past it.
        own = str(self.hub_owned_root).lower()
        target = str(resolved).lower()
        if target == own or target.startswith(own + os.sep):
            raise PathScopeError(
                f"Saves/{HUB_OWNED_SUBDIR} is VaM MCP's own folder (checkpoints, install records, "
                f"imported audio): choose another folder under Saves: {resolved}"
            )

    def _reject_dangerous_lexical(self, raw: str) -> None:
        _reject_dangerous_form(raw)

    def _resolve(self, raw: str) -> Path:
        return _resolve_against(self.vam_root, raw)

    def _check_scope(self, resolved: Path) -> None:
        # Require the target STRICTLY under the root (root + sep), so the writable dir itself is not
        # a valid write target (a write always names a file beneath it) and a sibling like Saves2
        # cannot prefix-match Saves.
        root = os.path.normcase(str(self.writable_root))
        target = os.path.normcase(str(resolved))
        if not target.startswith(root + os.sep):
            raise PathScopeError(
                f"path escapes the writable scope {self.writable_root}: {resolved}"
            )

    def _check_excluded(self, resolved: Path) -> None:
        # Case-insensitive on every platform: these are fixed VaM dir names, and a case-variant must
        # not slip past a security exclusion even on a case-sensitive fs.
        excluded = {d.lower() for d in self.excluded_dirs}
        segments = {s.lower() for s in _SEP_SPLIT.split(str(resolved))}
        hit = segments & excluded
        if hit:
            raise PathScopeError(f"path hits a hard-excluded dir {sorted(hit)}: {resolved}")
