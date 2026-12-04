"""P1-09 path/scope gating: Windows-hardened canonicalization + Saves/-scope + hard exclusions."""

from __future__ import annotations

import importlib
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.paths import (
    ContentScope,
    PathScopeError,
    WriteScope,
    hub_store_dir,
    is_link,
    looks_absolute,
)


@pytest.fixture
def vam_root(tmp_path: Path) -> Path:
    (tmp_path / "Saves" / "scene").mkdir(parents=True)
    (tmp_path / "AddonPackages").mkdir()
    (tmp_path / "BepInEx" / "plugins").mkdir(parents=True)
    return tmp_path


@pytest.fixture
def scope(vam_root: Path) -> WriteScope:
    return WriteScope(vam_root=vam_root)


# --- accepted paths ----------------------------------------------------------------------------


def test_valid_saves_relative_path_is_accepted(scope: WriteScope, vam_root: Path) -> None:
    resolved = scope.validate("Saves/scene/mine.json")
    assert resolved == (vam_root / "Saves" / "scene" / "mine.json").resolve()


def test_backslash_saves_path_is_accepted(scope: WriteScope, vam_root: Path) -> None:
    # Windows-style separators normalize to the same in-scope path.
    resolved = scope.validate("Saves\\scene\\mine.json")
    assert resolved == (vam_root / "Saves" / "scene" / "mine.json").resolve()


def test_absolute_in_scope_path_is_accepted(scope: WriteScope, vam_root: Path) -> None:
    target = vam_root / "Saves" / "scene" / "x.json"
    assert scope.validate(str(target)) == target.resolve()


# --- dangerous lexical forms -------------------------------------------------------------------


def test_empty_path_is_rejected(scope: WriteScope) -> None:
    with pytest.raises(PathScopeError):
        scope.validate("   ")


@pytest.mark.parametrize(
    "bad",
    [
        "\\\\server\\share\\x",  # UNC
        "\\\\?\\C:\\Saves\\x",  # \\?\ device namespace
        "\\\\.\\PhysicalDrive0",  # \\.\ device namespace
        "//server/share/x",  # forward-slash UNC
    ],
)
def test_unc_and_device_paths_are_rejected(scope: WriteScope, bad: str) -> None:
    with pytest.raises(PathScopeError):
        scope.validate(bad)


@pytest.mark.parametrize(
    "bad",
    [
        "Saves/scene/mine.json:hidden",  # ADS on a relative path
        "C:/Saves/scene/x:stream",  # ADS on a drive path
    ],
)
def test_alternate_data_streams_are_rejected(scope: WriteScope, bad: str) -> None:
    with pytest.raises(PathScopeError):
        scope.validate(bad)


def test_drive_relative_path_is_rejected(scope: WriteScope) -> None:
    with pytest.raises(PathScopeError):
        scope.validate("C:Saves")  # no separator after the drive -> drive-CWD-relative


def test_short_name_component_is_rejected(scope: WriteScope) -> None:
    with pytest.raises(PathScopeError):
        scope.validate("Saves/PROGRA~1/x.json")


@pytest.mark.parametrize(
    "bad",
    [
        "Saves/scene/CON.json",  # reserved name + extension still maps to the device
        "Saves/NUL",
        "Saves/COM1",
        "Saves/scene/LPT1.txt",
        "Saves/PRN.",  # trailing dot is stripped by Windows -> still PRN
    ],
)
def test_reserved_dos_device_names_are_rejected(scope: WriteScope, bad: str) -> None:
    # A reserved device stem opens the device (discard/console/port), not a file in Saves.
    with pytest.raises(PathScopeError):
        scope.validate(bad)


@pytest.mark.parametrize("bad", ["Saves/scene/CON .json", "Saves/NUL .txt", "Saves/AUX "])
def test_a_device_name_PADDED_with_a_space_is_still_a_device(scope: WriteScope, bad: str) -> None:
    # Windows drops trailing spaces from the stem, so "CON .json" opens the console just as
    # "CON.json" does (`ntpath.isreserved` agrees). P3-4 sweep: dropping the `.strip()` survived.
    with pytest.raises(PathScopeError, match="reserved DOS device"):
        scope.validate(bad)


@pytest.mark.parametrize(
    "bad",
    [
        "Saves/CONIN$",
        "Saves/conout$.json",
        "Saves/COM¹.png",
        "Saves/scene/LPT².json",
        "Saves/lpt³",
    ],
)
def test_the_OTHER_reserved_device_names_are_refused_too(scope: WriteScope, bad: str) -> None:
    # P3-4 sweep found the console pair and the superscript COM/LPT digits missing; Windows opens
    # all of them as devices (Python's ntpath.isreserved agrees).
    with pytest.raises(PathScopeError):
        scope.validate(bad)


def test_the_reserved_list_matches_pythons_own_where_it_has_one() -> None:
    import ntpath

    from vam_mcp.paths import _RESERVED_DOS_NAMES

    isreserved = getattr(ntpath, "isreserved", None)  # Python 3.13+
    if isreserved is None:
        pytest.skip("ntpath.isreserved needs Python 3.13+")
    for name in _RESERVED_DOS_NAMES:
        assert isreserved(name), name
    for base in ("CONIN$", "CONOUT$", "COM¹", "LPT³", "NUL", "COM9"):
        assert base.lower() in _RESERVED_DOS_NAMES


def test_a_file_named_like_a_device_with_more_stem_is_allowed(scope: WriteScope) -> None:
    # Only the exact reserved stems are devices; "console.json"/"comrade" are ordinary files.
    assert scope.validate("Saves/scene/console.json").name == "console.json"
    assert scope.validate("Saves/comrade.txt").name == "comrade.txt"


def test_the_writable_root_itself_is_not_a_valid_write_target(scope: WriteScope) -> None:
    # F3: a write always names a file beneath the scope, never the Saves dir itself.
    with pytest.raises(PathScopeError):
        scope.validate("Saves")


@pytest.mark.parametrize(
    "bad",
    [
        "Saves/../AddonPackages/evil.var",
        "Saves/scene/../../BepInEx/plugins/evil.dll",
        "../outside.txt",
    ],
)
def test_parent_traversal_is_rejected(scope: WriteScope, bad: str) -> None:
    with pytest.raises(PathScopeError):
        scope.validate(bad)


@pytest.mark.parametrize("bad", ["Saves/scene/../x.json", "Saves/a/../../Saves/x.json"])
def test_traversal_is_refused_even_when_it_RESOLVES_back_inside_the_scope(
    scope: WriteScope, bad: str
) -> None:
    # The callers validate, then forward the RAW string to VaM, never the resolved path (and
    # ContentScope returns the raw string by design). So the meaning of `..` must not depend on
    # how THIS host resolves it -- VaM joins it against its own base. Every escape test above ends
    # outside Saves, where the scope check refuses it anyway; P3-4 sweep: deleting the lexical
    # `..` refusal survived the whole suite.
    with pytest.raises(PathScopeError, match="parent traversal"):
        scope.validate(bad)


@pytest.mark.parametrize(
    "bad",
    [
        "\\\\attacker\\share\\x.png",  # UNC
        "//attacker/share/x.png",  # forward-slash UNC
        "C:Saves/scene/x.json",  # drive-relative
        "Saves/scene/../x.json",  # traversal
    ],
)
def test_the_dangerous_FORMS_are_refused_BEFORE_anything_is_resolved(
    vam_root: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    # Resolving is not free. `resolve()` on `\\attacker\share` makes Windows open an SMB session
    # to that host -- and send the user's NTLM credentials -- before any scope check can see where
    # the path landed; a drive-relative path resolves against a per-drive CWD this process does
    # not control. So these forms are refused LEXICALLY, and nothing reaches the resolver. P3-4
    # sweep: deleting the UNC check (and the drive-relative check) survived the whole suite,
    # because the scope check after resolution refused every case the tests tried.
    import vam_mcp.paths as paths

    def resolver_reached(*_args: object) -> Path:
        raise AssertionError(f"{bad!r} reached the resolver")

    monkeypatch.setattr(paths, "_resolve_against", resolver_reached)
    for gate in (WriteScope(vam_root=vam_root), ContentScope(vam_root=vam_root)):
        with pytest.raises(PathScopeError):
            gate.validate(bad)


def test_a_drive_relative_path_is_refused_even_when_the_CWD_puts_it_in_scope(
    scope: WriteScope, vam_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The consequence the lexical check exists for: with the process CWD at the install root (an
    # ordinary place to start a hub from), `C:Saves/...` resolves INSIDE the scope -- so only the
    # lexical refusal stands between it and a path whose meaning depends on the drive's CWD.
    monkeypatch.chdir(vam_root)
    with pytest.raises(PathScopeError, match="drive-relative"):
        scope.validate(f"{vam_root.drive}Saves/scene/x.json")


# --- scope + hard exclusions -------------------------------------------------------------------


def test_absolute_path_outside_scope_is_rejected(scope: WriteScope, tmp_path: Path) -> None:
    outside = tmp_path.parent / "elsewhere" / "x.txt"
    with pytest.raises(PathScopeError):
        scope.validate(str(outside))


@pytest.mark.parametrize("subdir", ["AddonPackages", "BepInEx"])
def test_write_into_addonpackages_or_bepinex_is_denied(
    scope: WriteScope, vam_root: Path, subdir: str
) -> None:
    # These sit OUTSIDE Saves/, so the scope check denies them (excluded-dir = belt-and-suspenders).
    with pytest.raises(PathScopeError):
        scope.validate(str(vam_root / subdir / "evil"))


def test_relative_addonpackages_is_denied(scope: WriteScope) -> None:
    # A vam_root-relative path that never enters Saves/.
    with pytest.raises(PathScopeError):
        scope.validate("AddonPackages/evil.var")


def test_excluded_dir_defense_even_when_under_the_writable_root(tmp_path: Path) -> None:
    # If the writable scope were the whole vam_root, the excluded-dir check still denies BepInEx/
    # AddonPackages (defense-in-depth), case-insensitively.
    #
    # P3-4 sweep: this root was `os.getcwd()`, which is the REPO, and the repo has a real
    # lowercase `bepinex/` directory. On Windows `resolve()` returns an existing directory's real
    # case, so "BEPINEX/evil" came back as ".../bepinex/evil" and the case-INSENSITIVE match was
    # never exercised: a case-sensitive exclusion survived the whole suite. A fresh root has no
    # such directory, so the case variant reaches the check as typed.
    root = tmp_path
    wide = WriteScope(vam_root=root, writable_subdir=".")
    for name in ("BepInEx", "BEPINEX", "addonpackages"):
        with pytest.raises(PathScopeError):
            wide.validate(f"{name}/evil")


def test_hub_store_dir_is_outside_the_writable_scope(scope: WriteScope, vam_root: Path) -> None:
    # R-B: bridge/token/audit must not be agent-writable.
    store = hub_store_dir(vam_root)
    assert store == (vam_root / "claude_mcp").resolve()
    with pytest.raises(PathScopeError):
        scope.validate(str(store / "token.json"))


def test_symlink_escape_is_rejected(scope: WriteScope, vam_root: Path, tmp_path: Path) -> None:
    outside = tmp_path.parent / "sym_outside"
    outside.mkdir(exist_ok=True)
    link = vam_root / "Saves" / "escape"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("insufficient privilege to create a symlink")
    # resolve() follows the symlink out of Saves/ -> the post-resolve scope check catches it.
    with pytest.raises(PathScopeError):
        scope.validate("Saves/escape/evil.txt")


def test_junction_escape_is_rejected(scope: WriteScope, vam_root: Path, tmp_path: Path) -> None:
    # The symlink test above SKIPS on a Windows account without the symlink privilege, but a
    # junction needs no privilege at all -- it is the escape an ordinary user can actually build.
    winapi: Any = importlib.import_module("_winapi")
    outside = tmp_path.parent / "junction_outside"
    outside.mkdir(exist_ok=True)
    link = vam_root / "Saves" / "jescape"
    winapi.CreateJunction(str(outside), str(link))
    with pytest.raises(PathScopeError):
        scope.validate("Saves/jescape/evil.txt")


# --- ContentScope: a READ path, confined to the install root (P3-05) ------------------------------
#
# WriteScope cannot express this. It admits only Saves/, but appearance presets live in
# Custom/Atom/Person/Appearance -- verified on the real install -- and its ADS check rejects every
# `Creator.Pack.1:/...` package ref as a stray colon. Scoping a preset read through it would have
# denied the standard location and every package ref, so the boundary here is the INSTALL ROOT.


@pytest.fixture
def content(vam_root: Path) -> ContentScope:
    (vam_root / "Custom" / "Atom" / "Person" / "Appearance").mkdir(parents=True)
    return ContentScope(vam_root=vam_root)


def test_the_STANDARD_preset_location_is_accepted(content: ContentScope) -> None:
    # The case WriteScope would have denied: Custom/ is outside Saves/, and it is where VaM
    # actually keeps appearance presets.
    got = content.validate("Custom/Atom/Person/Appearance/Mia.vap")
    assert got == "Custom/Atom/Person/Appearance/Mia.vap"


def test_a_package_ref_is_accepted_and_forwarded_UNCHANGED(content: ContentScope) -> None:
    # The colon is a package separator here, not an alternate data stream -- and the ref must reach
    # VaM verbatim, since resolving it to a filesystem path would change what VaM is asked to load.
    ref = "Creator.Looks.1:/Custom/Atom/Person/Appearance/Mia.vap"
    assert content.validate(ref) == ref


@pytest.mark.parametrize(
    ("raw", "absolute"),
    [
        # WINDOWS-SHAPED, and they must read as ABSOLUTE on every host. VaM is Windows-only, so
        # these are the paths a caller sends -- and on POSIX `Path("C:/Windows/...")` is NOT
        # absolute, so it was being joined UNDER the install root and sailed through the escape
        # check as an ordinary relative name. The gate then means something different depending on
        # where the hub runs, which is the one thing a confinement check must never do.
        ("C:/Windows/System32/config/SAM", True),
        ("d:/other/place.vap", True),
        (r"C:\Users\someone\.ssh\id_rsa", True),
        (r"\Windows\System32", True),
        # POSIX-shaped: the MIRROR of the same bug. On Windows `Path("/etc/passwd").is_absolute()`
        # is False (it is drive-relative there), so trusting the host's notion of "absolute" leaks
        # in both directions.
        ("/etc/passwd", True),
        # ...and an ordinary install-relative path stays relative, or the gate refuses everything.
        ("Custom/Atom/Person/Appearance/Mia.vap", False),
        ("Saves/scene/x.json", False),
        ("x.vap", False),
    ],
)
def test_absoluteness_is_decided_LEXICALLY_not_by_the_host_platform(
    raw: str, absolute: bool
) -> None:
    assert looks_absolute(raw) is absolute


def test_a_path_OUTSIDE_the_install_is_refused(content: ContentScope) -> None:
    # REGRESSION. The first version tested `PACKAGE_REF_SEP in raw`, and this exact path PASSED:
    # "C:/Users/..." contains ":/", so it parsed as a ref to a package named "C" and skipped the
    # install-root check altogether -- a package ref needs no filesystem confinement, so the escape
    # was total rather than partial. A drive letter is one alpha char and a package uid never is.
    with pytest.raises(PathScopeError):
        content.validate("C:/Users/someone/.ssh/id_rsa")


def test_the_outside_refusal_says_VaM_refuses_it_and_how_to_bring_it_in(
    content: ContentScope,
) -> None:
    # Refusal audit phase 2 (#26, KEEP): VaM itself refuses a preset from outside its folder
    # ("non-secure path", live probe 2026-11-18), so the refusal stays -- and D-053 rule 3 says it
    # must tell the user how to get the outcome.
    with pytest.raises(PathScopeError) as caught:
        content.validate("C:/Users/someone/Downloads/look.vap")
    message = str(caught.value)
    assert "VaM itself" in message
    assert "Custom/" in message


def test_a_DRIVE_LETTER_is_not_mistaken_for_a_package(content: ContentScope) -> None:
    for bad in ("C:/Windows/System32/config/SAM", "d:/other/place.vap"):
        with pytest.raises(PathScopeError):
            content.validate(bad)
    # ...while a real package uid, which is never one character, still resolves as a ref.
    ref = "Creator.Looks.1:/Custom/Atom/Person/Appearance/Mia.vap"
    assert content.validate(ref) == ref


def test_traversal_out_of_the_install_is_refused(content: ContentScope) -> None:
    with pytest.raises(PathScopeError):
        content.validate("Custom/../../secrets.vap")


def test_traversal_INSIDE_a_package_ref_is_refused(content: ContentScope) -> None:
    # Cheap, and it costs nothing to not rely on VaM's package resolver being traversal-safe.
    with pytest.raises(PathScopeError):
        content.validate("Creator.Looks.1:/Custom/../../../etc/passwd")


def test_a_package_ref_with_no_package_is_refused(content: ContentScope) -> None:
    with pytest.raises(PathScopeError):
        content.validate(":/Custom/Atom/Person/Appearance/Mia.vap")


def test_the_dangerous_FORMS_are_refused_for_reads_too(content: ContentScope) -> None:
    # A read gets the same lexical pass a write does: these forms are dangerous either way.
    for bad in (r"//server/share/x.vap", r"\\?\C:/x.vap", r"C:relative.vap", r"Custom/NUL"):
        with pytest.raises(PathScopeError):
            content.validate(bad)


def test_an_empty_path_is_refused(content: ContentScope) -> None:
    with pytest.raises(PathScopeError):
        content.validate("   ")


# --- is_link: one link check, the same on every Python ------------------------------------------


@pytest.mark.parametrize(
    ("tag", "linked"),
    [(0xA000000C, True), (0xA0000003, True), (0x9000601A, False), (0x80000013, False)],
)
def test_a_symlink_or_junction_tag_is_a_link_and_a_cloud_placeholder_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: int, linked: bool
) -> None:
    class FakeStat:
        st_mode = stat.S_IFREG
        st_file_attributes = 0x400
        st_reparse_tag = tag

    monkeypatch.setattr(os, "lstat", lambda _p: FakeStat())
    assert is_link(tmp_path / "x") is linked


def test_a_posix_symlink_mode_is_a_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeStat:
        st_mode = stat.S_IFLNK

    monkeypatch.setattr(os, "lstat", lambda _p: FakeStat())
    assert is_link(tmp_path / "x")


def test_a_missing_path_is_no_link_and_an_unreadable_one_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not is_link(tmp_path / "missing")

    def denied(_p: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "lstat", denied)
    with pytest.raises(PermissionError):
        is_link(tmp_path / "x")


def test_a_real_junction_is_a_link_on_every_python(tmp_path: Path) -> None:
    # CI 2026-12-01: audio_import asked Path.is_junction, which exists only from Python 3.12, so on
    # 3.11 (the floor) a junction inside Saves was followed.
    winapi: Any = importlib.import_module("_winapi")
    (tmp_path / "real").mkdir()
    winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "j"))
    assert is_link(tmp_path / "j")
    assert not is_link(tmp_path / "real")
