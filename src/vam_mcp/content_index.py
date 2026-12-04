# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-16: find installed content on disk, so a package uid is something an agent can DERIVE.

WHY THIS EXISTS. `wear_item` and `mount_package` both require a package uid and an item path, and
until now NOTHING in the tool surface produced one -- `list_atoms` enumerates atoms already in the
scene, which is a different universe from packages on disk. An agent handed the published tool list
could not dress a character at all without a human pasting in a uid. Discovery is what closes that.

THREE DESIGN DECISIONS, each with a reason that is not obvious:

1. IT READS THE .var FILES, NOT VPB's DATABASE. The sibling project queries VPB's private SQLite
   index, which is far less work -- but DECISIONS.md records that core content-load "stays
   native/VPB-independent" and that VPB is "NOT a hard dependency", and discovery is core surface:
   it is the thing that makes wear_item callable. Binding it to a third party's undocumented schema
   would mean vam-mcp cannot find content unless the user happens to run that third party's tool.

2. IT WORKS WITH VaM CLOSED. Scanning archives locally means an agent can plan a scene before the
   game is even launched, and it needs no plugin deploy. It also sees content VaM has NOT registered
   -- which is the entire point, because unregistered content is exactly what mount_package exists
   to reach, and an in-VaM enumeration would be blind to it.

3. IT REPORTS WHETHER A MOUNT IS NEEDED. A package under AddonPackages is already addressable; one
   held anywhere else (an on-demand store) is not, and must be mounted before it can be worn. That
   single bit is the difference between a wear that works and one that silently drops, so discovery
   answers it rather than leaving the caller to find out the hard way.

MEASURED, not assumed -- 120 real packages sampled from this install:
  * A wearable item is the `.vam` file. `.vab`/`.vaj` are its binary+json siblings and `.vap` in the
    same tree is a PRESET, not a wearable. Returning a .vap as if it were wearable would hand back
    an answer that cannot work, which is worse than returning nothing.
  * A morph is the `.vmi`; `.vmb` is its binary pair and `.dsf` its source.
  * 3.4% of entry names contain NON-ASCII characters (CJK brackets, accents). Paths are text, not
    ASCII. This source file stays ASCII; the DATA it handles does not have to be.

Keep this file ASCII.
"""

from __future__ import annotations

import json
import os
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vam_mcp.paths import is_link
from vam_mcp.untrusted_text import neutralize

#: Content kinds an agent can search for. Deliberately a small, outcome-shaped vocabulary rather
#: than one bucket per file extension: a caller wants "hair", not ".vam under Custom/Hair".
KIND_CLOTHING = "clothing"
KIND_HAIR = "hair"
KIND_MORPH = "morph"
KIND_LOOK = "look"
KIND_POSE = "pose"
KIND_SCENE = "scene"
KIND_PLUGIN = "plugin"
KIND_SUBSCENE = "subscene"
KIND_ASSET = "asset"
#: Loose image files under Custom/Atom/Person/Textures (older installs put skins there). Only the
#: loose scan uses it: inside a .var a texture is part of a look, not something to search for.
KIND_TEXTURE = "texture"

ALL_KINDS: tuple[str, ...] = (
    KIND_CLOTHING,
    KIND_HAIR,
    KIND_MORPH,
    KIND_LOOK,
    KIND_POSE,
    KIND_SCENE,
    KIND_PLUGIN,
    KIND_SUBSCENE,
    KIND_ASSET,
    KIND_TEXTURE,
)

#: Largest meta.json this will read. A .var is downloaded content, so its declared sizes are
#: not trustworthy input; see scan_var.
MAX_META_BYTES = 4 * 1024 * 1024

#: The kinds `wear_item` can actually put on a body. Discovery knows this so it can say so.
WEARABLE_KINDS: frozenset[str] = frozenset({KIND_CLOTHING, KIND_HAIR})


@dataclass(frozen=True)
class ContentItem:
    """One addressable piece of content inside a package."""

    kind: str
    #: The FULL reference, exactly as wear_item/mount_package want it:
    #: ``Creator.Package.1:/Custom/Clothing/Female/X/X.vam``. Handing back anything that needs
    #: further assembly is how a discovery tool ends up unusable.
    ref: str
    package: str
    path: str
    name: str
    gender: str = ""
    creator: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "ref": self.ref,
            "package": self.package,
            "name": self.name,
            "wearable": self.kind in WEARABLE_KINDS,
        }
        if self.gender:
            out["gender"] = self.gender
        if self.creator:
            out["creator"] = self.creator
        return out


@dataclass
class PackageInfo:
    """A .var on disk: its identity, where it lives, and what is inside it."""

    uid: str
    var_path: str
    #: True when the package sits under AddonPackages, i.e. VaM indexes it at startup and its
    #: content is addressable without a mount. False means a mount is required first.
    addressable: bool
    size: int = 0
    mtime: float = 0.0
    creator: str = ""
    package_name: str = ""
    version: str = ""
    license: str = ""
    description: str = ""
    dependencies: tuple[str, ...] = ()
    items: tuple[ContentItem, ...] = ()
    #: True when a sibling ``<name>.var.disabled`` marker exists. VaM's own VarPackage.Enabled
    #: setter WRITES that marker (IL-confirmed, and the bridge plugin already reads it), so a
    #: package can be sitting in AddonPackages and still be switched off. Tracked separately from
    #: `addressable` so describe_package can say WHICH of the two reasons applies.
    disabled_by_marker: bool = False
    #: Set when the archive could not be read. A corrupt or truncated .var is common enough in a
    #: large library that it must be REPORTED and skipped, never allowed to abort a whole scan.
    error: str = ""
    #: True when this package's author-written meta.json text READS LIKE AN INSTRUCTION (P2-25).
    #: PROVENANCE for the agent, not a verdict and not a filter -- the text is still returned,
    #: because dropping it would lose real content and prove nothing about a determined author.
    text_flagged: bool = False

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.items:
            out[item.kind] = out.get(item.kind, 0) + 1
        return out


def package_uid_from_filename(var_path: str) -> str:
    """``.../Creator.Package.3.var`` -> ``Creator.Package.3``.

    The FILENAME is the authority, not meta.json: VaM addresses a package by the name on disk, and
    meta.json's creatorName/packageName can disagree with it (a renamed or re-uploaded file). Using
    meta.json here would produce uids that look right and resolve to nothing.
    """
    # BOTH separators, on any host. `os.path.basename` splits on the HOST's only, so on POSIX a
    # Windows path like r"C:\x\Creator.Pack.12.var" is ONE filename and the uid came back as
    # "C:\x\Creator.Pack.12" -- which matches no package. VaM is Windows-only, so a backslash path
    # is the normal case here, and the index is also read by tests running on Linux.
    base = var_path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return base[:-4] if base.lower().endswith(".var") else base


def _display_name(path: str) -> str:
    """The item's own name, without extension -- what a human asked for by name."""
    return os.path.splitext(os.path.basename(path))[0]


def _gender_of(parts: Sequence[str]) -> str:
    for part in parts:
        low = part.lower()
        if low == "female":
            return "female"
        if low == "male":
            return "male"
    return ""


def classify(entry: str) -> tuple[str, str] | None:
    """Map an archive entry to ``(kind, gender)``, or None if it is not addressable content.

    Grounded in a 120-package sample of this install rather than recalled convention. Only the
    ENTRY THAT IS THE THING is classified: the `.vam` for a wearable and the `.vmi` for a morph, so
    that a three-file clothing item yields ONE result instead of three near-duplicates a caller then
    has to tell apart.
    """
    if not entry or entry.endswith("/"):
        return None
    norm = entry.replace("\\", "/").lstrip("/")
    parts = norm.split("/")
    if len(parts) < 2:
        return None
    ext = os.path.splitext(norm)[1].lower()
    low = norm.lower()

    # Wearables. The .vam is the item; .vab/.vaj are its siblings and .vap is a preset.
    if low.startswith("custom/clothing/") and ext == ".vam":
        return KIND_CLOTHING, _gender_of(parts)
    if low.startswith("custom/hair/") and ext == ".vam":
        return KIND_HAIR, _gender_of(parts)

    # Morphs: the .vmi carries the metadata; .vmb is binary and .dsf is the DAZ source.
    if low.startswith("custom/atom/person/morphs/") and ext == ".vmi":
        return KIND_MORPH, _gender_of(parts)

    # Person presets, separated by their subtree because they are NOT interchangeable.
    if low.startswith("custom/atom/person/appearance/") and ext == ".vap":
        return KIND_LOOK, _gender_of(parts)
    if low.startswith("custom/atom/person/pose/") and ext == ".vap":
        return KIND_POSE, _gender_of(parts)

    if low.startswith("saves/scene/") and ext == ".json":
        return KIND_SCENE, ""
    if low.startswith("custom/subscene/") and ext == ".json":
        return KIND_SUBSCENE, ""
    # A plugin is entered through its .cslist when the author shipped one, else a bare .cs. Both
    # are classified here; scan_var then DROPS the component .cs files that sit beside a .cslist,
    # because those are not separately loadable. See _drop_component_scripts.
    if low.startswith("custom/scripts/") and ext in (".cslist", ".cs"):
        return KIND_PLUGIN, ""
    if low.startswith("custom/assets/") and ext == ".assetbundle":
        return KIND_ASSET, ""
    return None


def _drop_component_scripts(items: Sequence[ContentItem]) -> list[ContentItem]:
    """Remove the .cs files that sit beside a .cslist in the same directory.

    MEASURED on the real library: classifying every .cs produced 17,111 "plugins", the large
    majority of which are COMPONENTS of multi-file plugins and cannot be loaded on their own. A
    caller searching for a plugin would have waded through them to find the one entry point. When a
    directory has a .cslist, that .cslist IS the plugin; a directory with no .cslist is the
    single-file case, where the .cs is genuinely the entry point and must be kept.
    """
    cslist_dirs = {
        os.path.dirname(i.path)
        for i in items
        if i.kind == KIND_PLUGIN and i.path.lower().endswith(".cslist")
    }
    kept: list[ContentItem] = []
    for item in items:
        if (
            item.kind == KIND_PLUGIN
            and item.path.lower().endswith(".cs")
            and os.path.dirname(item.path) in cslist_dirs
        ):
            continue
        kept.append(item)
    return kept


#: Caps for text a package author controls. `meta.json` has NO length limit on disk, and
#: `vam_describe_package` publishes `description` verbatim -- so without a cap one hostile package
#: could push an arbitrary amount of text into an agent's context through a single describe call.
#: MEASURED across a real 4,888-package library (2,967 carry a description): median 75 chars,
#: p95 331, p99 721, MAX 4,011 (`AlienAxeMan.Tracker_Controller.2`), and only FOUR over 2,048.
#: The first guess at this constant WAS 2,048, which would have silently truncated those four --
#: including `Datel.MouseControlOverhaul` and `WgSoup.WindControl++`, both content the user has
#: installed. 8,192 leaves ~2x headroom over the largest real description while still bounding what
#: one hostile package can push into a context window through a single describe call.
MAX_META_DESCRIPTION = 8192
MAX_META_FIELD = 256


def _meta_fields(meta: dict[str, Any]) -> dict[str, Any]:
    """Read the author-controlled fields out of meta.json -- NEUTRALISED (P2-25).

    THIS IS UNTRUSTED INPUT ON THE SAME FOOTING AS A PLUGIN MANIFEST. It is written by whoever
    built the `.var`, and it reaches an agent verbatim: `vam_describe_package` publishes
    `description`, `creator` and `license`, and `vam_find_content` publishes each item's `name` and
    `creator`. That path was TRACED before this was written rather than assumed -- the honest
    alternative outcome was "it never leaves the index", and it turned out not to be the case.

    Neutralised HERE, at ingestion, rather than at each tool: the index and its on-disk cache then
    hold clean text, so a reply added later cannot reintroduce the raw string by reading a field
    nobody remembered was untrusted.

    `metaTextFlagged` is PROVENANCE, not a verdict -- see `untrusted_text` for why the token list is
    defence in depth and not the boundary.
    """
    deps = meta.get("dependencies")
    dep_names = tuple(sorted(deps)) if isinstance(deps, dict) else ()
    creator, f1 = neutralize(meta.get("creatorName") or "", MAX_META_FIELD)
    package_name, f2 = neutralize(meta.get("packageName") or "", MAX_META_FIELD)
    licence, f3 = neutralize(meta.get("licenseType") or "", MAX_META_FIELD)
    description, f4 = neutralize(meta.get("description") or "", MAX_META_DESCRIPTION)
    return {
        "creator": creator,
        "package_name": package_name,
        "license": licence,
        "description": description,
        "dependencies": dep_names,
        "text_flagged": f1 or f2 or f3 or f4,
    }


def scan_var(var_path: str, *, addressable: bool) -> PackageInfo:
    """Read ONE package: meta.json plus its classified contents.

    Only the zip CENTRAL DIRECTORY and the small meta.json are read -- never the payload -- which is
    what keeps a 100 GB library scannable (measured ~11 ms per package).
    """
    uid = package_uid_from_filename(var_path)
    try:
        stat = os.stat(var_path)
        size, mtime = stat.st_size, stat.st_mtime
    except OSError as exc:
        return PackageInfo(uid=uid, var_path=var_path, addressable=addressable, error=str(exc))

    # A package disabled IN PLACE is not addressable no matter which folder it sits in. VaM's own
    # VarPackage.Enabled setter writes this marker, so an AddonPackages package the user switched
    # off in the VaM UI would otherwise be reported as ready to use when it is not.
    disabled = os.path.exists(var_path + ".disabled")
    info = PackageInfo(
        uid=uid,
        var_path=var_path,
        addressable=addressable and not disabled,
        size=size,
        mtime=mtime,
        disabled_by_marker=disabled,
    )
    try:
        with zipfile.ZipFile(var_path) as archive:
            names = archive.namelist()
            meta: dict[str, Any] = {}
            try:
                with archive.open("meta.json") as handle:
                    # CAPPED. .var files are downloaded from the internet, so an archive with a
                    # multi-gigabyte meta.json would otherwise be read entirely into memory during
                    # an ordinary library scan. Real ones are a few KB.
                    raw_meta = handle.read(MAX_META_BYTES + 1)
                if len(raw_meta) > MAX_META_BYTES:
                    raise ValueError("meta.json is implausibly large")
                parsed = json.loads(raw_meta.decode("utf-8", "replace"))
                if isinstance(parsed, dict):
                    meta = parsed
            except (KeyError, ValueError):
                # A package with no readable meta.json still has usable CONTENT, so it is indexed
                # anyway. Refusing it would hide real items over missing prose.
                meta = {}
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        info.error = f"{type(exc).__name__}: {exc}"
        return info

    fields = _meta_fields(meta)
    info.creator = fields["creator"]
    info.package_name = fields["package_name"]
    info.license = fields["license"]
    info.description = fields["description"]
    info.dependencies = fields["dependencies"]
    info.text_flagged = bool(fields["text_flagged"])
    info.version = uid.rsplit(".", 1)[-1] if "." in uid else ""

    items: list[ContentItem] = []
    for entry in names:
        classified = classify(entry)
        if classified is None:
            continue
        kind, gender = classified
        path = entry.replace("\\", "/").lstrip("/")
        items.append(
            ContentItem(
                kind=kind,
                ref=f"{uid}:/{path}",
                package=uid,
                path=path,
                name=_display_name(path),
                gender=gender,
                creator=info.creator,
            )
        )
    info.items = tuple(_drop_component_scripts(items))
    return info


def _walk_once(base: str, *, confine: bool) -> Iterator[tuple[str, list[str]]]:
    """`os.walk(base)` that never enters one real folder twice: `(dirpath, filenames)`.

    os.walk follows a Windows junction on every Python (measured on 3.11, 3.12 and 3.14,
    2026-12-01), so one pointing back at its own parent listed each file 64 times (G-051). With
    `confine`, a folder whose real path leaves `base` is not entered either (review M6).

    Review of #307: a directory SYMLINK is never entered (os.walk does not follow one), so it
    claims nothing: marking its target seen hid the real folder when the link was listed first.
    A JUNCTION is entered only after every real folder has been walked, so a folder reached both
    ways is listed by its real spelling.
    """
    base_real = os.path.normcase(os.path.realpath(base))
    seen = {base_real}
    junctions: list[str] = []

    def claim(path: str) -> bool:
        real = os.path.normcase(os.path.realpath(path))
        if real in seen or (confine and not real.startswith(base_real + os.sep)):
            return False
        seen.add(real)
        return True

    def walk(top: str) -> Iterator[tuple[str, list[str]]]:
        for dirpath, dirnames, filenames in os.walk(top):
            keep: list[str] = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                if os.path.islink(full):
                    continue  # never entered, so never claims its target
                if _is_junction(full):
                    junctions.append(full)  # after the real folders
                    continue
                if claim(full):
                    keep.append(d)
            dirnames[:] = keep
            yield dirpath, filenames

    yield from walk(base)
    while junctions:
        junction = junctions.pop(0)
        if claim(junction):
            yield from walk(junction)


def _is_junction(path: str) -> bool:
    """A junction (or another link `paths.is_link` knows); one that cannot be read is a folder."""
    try:
        return is_link(Path(path))
    except OSError:
        return False


def _var_files(root: str) -> Iterator[str]:
    # Not confined: a junction out of AddonPackages is how users keep packages on another drive.
    for dirpath, filenames in _walk_once(root, confine=False):
        for filename in filenames:
            if filename.lower().endswith(".var"):
                yield os.path.join(dirpath, filename)


@dataclass
class ContentIndex:
    """Every installed package, searchable, with an on-disk cache keyed by size+mtime."""

    packages: dict[str, PackageInfo] = field(default_factory=dict)
    #: Packages whose archive could not be read, kept so a scan can REPORT them rather than
    #: silently returning fewer results than the library actually holds.
    unreadable: tuple[str, ...] = ()
    #: Task eval 2026-11-13: LOOSE scene files under Saves/scene (not inside any package). Kept
    #: apart from `packages` so the package count stays a package count; re-listed on every
    #: ContentLibrary.ensure because, unlike a .var, a loose scene changes all the time.
    loose: tuple[ContentItem, ...] = ()

    def all_items(self) -> Iterator[ContentItem]:
        for pkg in self.packages.values():
            yield from pkg.items
        yield from self.loose

    def find(
        self,
        *,
        kind: str = "",
        match: str = "",
        gender: str = "",
        creator: str = "",
        addressable_only: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[ContentItem], int]:
        """Filter, then page. Returns ``(page, total_matches)``.

        The total is the count BEFORE paging, so a caller can tell "there are 400 of these, narrow
        your search" apart from "there are 3". Without it, a full page is indistinguishable from a
        truncated one.
        """
        needle = match.strip().lower()
        want_gender = gender.strip().lower()
        want_creator = creator.strip().lower()
        hits: list[ContentItem] = []
        # Loose files need no mount, so they count as addressable.
        sources: list[Sequence[ContentItem]] = [
            pkg.items
            for pkg in self.packages.values()
            if not (addressable_only and not pkg.addressable)
        ]
        sources.append(self.loose)
        for items in sources:
            for item in items:
                if kind and item.kind != kind:
                    continue
                # A gendered filter keeps UNGENDERED items out entirely: asking for female clothing
                # and receiving genderless scenes would be a filter that does not filter.
                if want_gender and item.gender != want_gender:
                    continue
                if want_creator and want_creator not in item.creator.lower():
                    continue
                if needle and needle not in item.name.lower() and needle not in item.path.lower():
                    continue
                hits.append(item)
        # Deterministic order, so paging is stable across calls and two identical searches cannot
        # return different pages.
        hits.sort(key=lambda i: (i.kind, i.name.lower(), i.ref))
        start = max(0, offset)
        return hits[start : start + max(0, limit)], len(hits)

    def resolve_package(self, package: str) -> PackageInfo | None:
        """Exact uid, else the HIGHEST installed version of a version-less name."""
        exact = self.packages.get(package)
        if exact is not None:
            return exact
        prefix = package + "."
        candidates = [p for uid, p in self.packages.items() if uid.startswith(prefix)]
        if not candidates:
            return None

        def version_key(pkg: PackageInfo) -> int:
            tail = pkg.uid.rsplit(".", 1)[-1]
            return int(tail) if tail.isdigit() else -1

        candidates.sort(key=version_key, reverse=True)
        return candidates[0]


def build_index(
    roots: Iterable[str],
    *,
    addressable_roots: Iterable[str] = (),
    cache: dict[str, Any] | None = None,
) -> tuple[ContentIndex, dict[str, Any]]:
    """Scan ``roots`` into an index, reusing ``cache`` for packages that have not changed.

    Returns the index and the NEW cache. The cache key is (path, size, mtime): a .var is immutable
    once published, so an unchanged file cannot have different contents, and re-reading 4,900
    archives on every call would make discovery unusably slow.
    """
    addressable = {os.path.normcase(os.path.abspath(r)) for r in addressable_roots}
    old = cache or {}
    new_cache: dict[str, Any] = {}
    index = ContentIndex()
    unreadable: list[str] = []

    for root in roots:
        if not os.path.isdir(root):
            continue
        root_abs = os.path.normcase(os.path.abspath(root))
        is_addressable = root_abs in addressable
        for var_path in _var_files(root):
            key = os.path.normcase(os.path.abspath(var_path))
            try:
                stat = os.stat(var_path)
            except OSError:
                continue
            cached = old.get(key)
            if (
                isinstance(cached, dict)
                and cached.get("size") == stat.st_size
                and cached.get("mtime") == stat.st_mtime
            ):
                info = _package_from_cache(cached, var_path, is_addressable)
            else:
                info = scan_var(var_path, addressable=is_addressable)
            if info.error:
                unreadable.append(info.uid)
            new_cache[key] = _package_to_cache(info)
            # A package present in BOTH stores is addressable if EITHER copy is: the enabled copy is
            # what VaM will resolve, so reporting "needs a mount" for it would send a caller through
            # a mount it does not need.
            existing = index.packages.get(info.uid)
            if existing is None or (info.addressable and not existing.addressable):
                index.packages[info.uid] = info
    index.unreadable = tuple(sorted(set(unreadable)))
    return index, new_cache


def _package_to_cache(info: PackageInfo) -> dict[str, Any]:
    return {
        "uid": info.uid,
        "size": info.size,
        "mtime": info.mtime,
        "creator": info.creator,
        "package_name": info.package_name,
        "version": info.version,
        "license": info.license,
        "description": info.description,
        "text_flagged": info.text_flagged,
        "dependencies": list(info.dependencies),
        "error": info.error,
        "disabled_by_marker": info.disabled_by_marker,
        "items": [
            {
                "kind": i.kind,
                "path": i.path,
                "name": i.name,
                "gender": i.gender,
            }
            for i in info.items
        ],
    }


def _package_from_cache(raw: dict[str, Any], var_path: str, addressable: bool) -> PackageInfo:
    uid = str(raw.get("uid") or package_uid_from_filename(var_path))
    disabled = bool(raw.get("disabled_by_marker"))
    creator = str(raw.get("creator") or "")
    items = tuple(
        ContentItem(
            kind=str(entry.get("kind") or ""),
            ref=f"{uid}:/{entry.get('path')}",
            package=uid,
            path=str(entry.get("path") or ""),
            name=str(entry.get("name") or ""),
            gender=str(entry.get("gender") or ""),
            creator=creator,
        )
        for entry in raw.get("items") or []
        if isinstance(entry, dict)
    )
    return PackageInfo(
        uid=uid,
        var_path=var_path,
        addressable=addressable and not disabled,
        disabled_by_marker=disabled,
        size=int(raw.get("size") or 0),
        mtime=float(raw.get("mtime") or 0.0),
        creator=creator,
        package_name=str(raw.get("package_name") or ""),
        version=str(raw.get("version") or ""),
        license=str(raw.get("license") or ""),
        description=str(raw.get("description") or ""),
        text_flagged=bool(raw.get("text_flagged")),
        dependencies=tuple(raw.get("dependencies") or ()),
        items=items,
        error=str(raw.get("error") or ""),
    )


#: VaM's own package folder: everything here is indexed at startup and needs no mount.
ADDON_DIR = "AddonPackages"

#: Stores where a package can sit WITHOUT being addressable. `AllPackages` is where VPB relocates
#: packages it has disabled.
#:
#: Naming a third party's folder is NOT a dependency on it: nothing here reads VPB's database, API
#: or config, and on an install without VPB the folder simply does not exist and is skipped. That
#: is the same capability-detection stance the bridge takes -- recognise what is actually there,
#: never fork the code path on who put it there.
#:
#: Listed by name rather than discovered, because the scan must never follow a path a caller
#: supplied -- see ContentLibrary.
ON_DEMAND_DIRS: tuple[str, ...] = ("AllPackages",)


@dataclass
class ContentLibrary:
    """The installed library for ONE VaM root, scanned lazily and cached.

    SECURITY: the roots are DERIVED from the configured VaM root and a fixed list of folder names.
    No tool argument reaches this class, so no caller can point the scanner at an arbitrary
    directory -- discovery reads the user's VaM install or nothing at all.
    """

    vam_root: str
    cache_path: str = ""
    _index: ContentIndex | None = None
    #: The loose Custom/ scan, kept until an install invalidates it (review, Task 7): a long-time
    #: user's Custom/ can hold tens of thousands of files, too many to walk on every search.
    _loose_custom: tuple[ContentItem, ...] | None = None

    def roots(self) -> list[str]:
        return [os.path.join(self.vam_root, name) for name in (ADDON_DIR, *ON_DEMAND_DIRS)]

    def addressable_roots(self) -> list[str]:
        return [os.path.join(self.vam_root, ADDON_DIR)]

    def invalidate(self) -> None:
        """Forget the cached index so the next ensure() rescans (after an install, review M8)."""
        self._index = None
        self._loose_custom = None

    def _loose(self) -> tuple[ContentItem, ...]:
        """Loose scenes (re-listed every search: they change all the time) plus the cached loose
        Custom/ scan."""
        if self._loose_custom is None:
            self._loose_custom = scan_loose_custom(self.vam_root)
        return scan_loose_scenes(self.vam_root) + self._loose_custom

    def ensure(self, *, refresh: bool = False, loose: bool = True) -> ContentIndex:
        """Return the index, scanning only when needed.

        A first scan of a 100 GB library takes about a minute from cold disk; every later call is
        sub-second off the size+mtime cache. `refresh` re-scans, which is what a caller wants right
        after installing something new.
        """
        if self._index is not None and not refresh:
            if loose:  # only a SEARCH needs them (review M6)
                self._index.loose = self._loose()
            return self._index
        if refresh:
            self._loose_custom = None
        cache = load_cache(self.cache_path) if self.cache_path and not refresh else {}
        index, new_cache = build_index(
            self.roots(), addressable_roots=self.addressable_roots(), cache=cache
        )
        if self.cache_path:
            save_cache(self.cache_path, new_cache)
        self._index = index
        if loose:
            index.loose = self._loose()
        return index


#: Where VaM keeps the user's own scene files.
LOOSE_SCENE_DIR = ("Saves", "scene")


def scan_loose_scenes(vam_root: str) -> tuple[ContentItem, ...]:
    """Every ``*.json`` under ``<vam_root>/Saves/scene`` as a scene item whose ``ref`` is the
    VaM-relative path with forward slashes (``Saves/scene/X.json``) -- exactly what load_scene
    takes. The root is derived from the configured VaM root only, never from a tool argument."""
    base = os.path.join(vam_root, *LOOSE_SCENE_DIR)
    found: list[ContentItem] = []
    # Review M6: a junction out of Saves/scene made files elsewhere on disk look like scenes with
    # a Saves/scene ref, so the walk is confined; symlinked files are skipped below.
    for dirpath, filenames in _walk_once(base, confine=True):
        for filename in filenames:
            if not filename.lower().endswith(".json"):
                continue
            if os.path.islink(os.path.join(dirpath, filename)):
                continue
            rel = os.path.relpath(os.path.join(dirpath, filename), vam_root).replace(os.sep, "/")
            found.append(
                ContentItem(
                    kind=KIND_SCENE,
                    ref=rel,
                    package="",
                    path=rel,
                    name=os.path.splitext(filename)[0],
                )
            )
    return tuple(found)


_TEXTURE_DIR = "custom/atom/person/textures/"
_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"})

#: Where loose (not packaged) content lives: older installs, and files a user dropped in by hand.
LOOSE_CUSTOM_DIR = "Custom"


def scan_loose_custom(vam_root: str) -> tuple[ContentItem, ...]:
    """Every addressable item under ``<vam_root>/Custom``, classified exactly as a package's are.

    The ``ref`` is the VaM-relative path with forward slashes (``Custom/Clothing/...``), which is
    how VaM itself names loose content. Pre-launch spec section 5: an older install lands here, so
    the search must find it. The root is derived from the configured VaM root only.
    """
    base = os.path.join(vam_root, LOOSE_CUSTOM_DIR)
    found: list[ContentItem] = []
    # Same rule as the scene scan. The file test below needs no junction check: a junction is a
    # folder.
    for dirpath, filenames in _walk_once(base, confine=True):
        for filename in filenames:
            full = os.path.join(dirpath, filename)
            if os.path.islink(full):
                continue
            rel = os.path.relpath(full, vam_root).replace(os.sep, "/")
            classified = classify(rel)
            if classified is None:
                if rel.lower().startswith(_TEXTURE_DIR) and (
                    os.path.splitext(filename)[1].lower() in _IMAGE_EXTENSIONS
                ):
                    classified = (KIND_TEXTURE, "")
                else:
                    continue
            kind, gender = classified
            found.append(
                ContentItem(
                    kind=kind,
                    ref=rel,
                    package="",
                    path=rel,
                    name=os.path.splitext(filename)[0],
                    gender=gender,
                )
            )
    return tuple(_drop_component_scripts(found))


def load_cache(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_cache(path: str, cache: dict[str, Any]) -> None:
    """Write the cache, tolerating a read-only or missing directory.

    A cache is an OPTIMISATION. If it cannot be written the next scan is merely slow, so a failure
    here must never turn a working search into an error.
    """
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(cache, handle)
    except OSError:
        return
