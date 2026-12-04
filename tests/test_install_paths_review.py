# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Final security review M4 and M5: the .var temp file, and network paths that do not look it.

M4. `_place_var` wrote through `<name>.var.part`. A file already at that name made the exclusive
create fail, and the `finally` then DELETED it: a file this install never created. The temp name is
now this call's own, and only a temp this call created is removed.

M5. `check_local_path` refused a network path only by its spelling (`\\\\server`, `//server`). A
mapped network drive (`Z:` on a share) or a symlink/junction leading to a share still made Windows
open SMB, offering the user's credentials. A path whose drive is remote, or that leads through a
link to a share, is refused now -- read from the links themselves, never by opening their targets.
"""

from __future__ import annotations

import _winapi
import os
import uuid
from pathlib import Path

import pytest

from tests.test_simple_installs import _var
from vam_mcp import hub_install
from vam_mcp.hub_install import HubInstallError, check_local_path

# --- M4 ------------------------------------------------------------------------------------------


def test_a_leftover_part_file_is_neither_deleted_nor_a_blocker(tmp_path: Path) -> None:
    addon = tmp_path / "AddonPackages"
    addon.mkdir()
    leftover = addon / "A.B.1.var.part"
    leftover.write_bytes(b"not ours")
    target, already, _moved = hub_install._place_var(addon, "A.B.1.var", _var())
    assert not already and target.read_bytes() == _var()
    assert leftover.read_bytes() == b"not ours"  # untouched


def test_a_failed_move_removes_only_its_own_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    addon = tmp_path / "AddonPackages"
    addon.mkdir()
    leftover = addon / "A.B.1.var.part"
    leftover.write_bytes(b"not ours")

    def broken_move(_src: object, _dst: object) -> None:
        raise OSError("disk went away")

    monkeypatch.setattr(os, "rename", broken_move)
    with pytest.raises(HubInstallError, match="could not write"):
        hub_install._place_var(addon, "A.B.1.var", _var())
    assert sorted(p.name for p in addon.iterdir()) == ["A.B.1.var.part"]
    assert leftover.read_bytes() == b"not ours"


def test_a_temp_name_collision_never_deletes_the_other_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even if the call's own temp name were taken (it is random, so only by force), the file there
    # is not this call's and must survive: only a temp this call CREATED is removed.
    addon = tmp_path / "AddonPackages"
    addon.mkdir()

    class Fixed:
        hex = "f" * 32

    monkeypatch.setattr(uuid, "uuid4", lambda: Fixed())
    taken = addon / f".A.B.1.var.{'f' * 32}.part"
    taken.write_bytes(b"not ours")
    with pytest.raises(HubInstallError):
        hub_install._place_var(addon, "A.B.1.var", _var())
    assert taken.read_bytes() == b"not ours"


def test_a_write_that_fails_part_way_leaves_no_part_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Second review, IMPORTANT 2: `created` turned True only after `_write_new_file` returned, so a
    # write that failed after the open (disk full on a big .var) left its temp in AddonPackages.
    addon = tmp_path / "AddonPackages"
    addon.mkdir()

    def disk_full(_fd: int, _data: bytes) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(hub_install, "_write_all", disk_full)
    with pytest.raises(HubInstallError, match="could not write"):
        hub_install._place_var(addon, "A.B.1.var", _var())
    assert list(addon.iterdir()) == []


def test_write_new_file_removes_its_own_file_when_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def disk_full(_fd: int, _data: bytes) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(hub_install, "_write_all", disk_full)
    target = tmp_path / "x.part"
    with pytest.raises(OSError):
        hub_install._write_new_file(target, b"data")
    assert not target.exists()


def test_a_junction_at_the_package_name_is_refused_as_a_link(tmp_path: Path) -> None:
    # G-053 (b): `is_symlink()` is False for a junction, so this came back as "could not read the
    # existing" (safe, but it named the wrong cause).
    addon = tmp_path / "AddonPackages"
    addon.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _winapi.CreateJunction(str(elsewhere), str(addon / "A.B.1.var"))
    with pytest.raises(HubInstallError, match="link or junction"):
        hub_install._place_var(addon, "A.B.1.var", _var())
    assert list(elsewhere.iterdir()) == []


# --- M5 ------------------------------------------------------------------------------------------


def test_a_mapped_network_drive_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def drive_type(root: str) -> int:
        seen.append(root)
        return hub_install.DRIVE_REMOTE if root.upper() == "Z:\\" else 3

    monkeypatch.setattr(hub_install, "_drive_type", drive_type)
    with pytest.raises(HubInstallError, match="network"):
        check_local_path("Z:\\packages\\A.B.1.var")
    assert seen and seen[0].upper() == "Z:\\"


@pytest.mark.parametrize(
    "target",
    ["\\\\server\\share\\pkgs", "\\\\?\\UNC\\server\\share\\pkgs", "//server/share/pkgs"],
)
def test_a_link_leading_to_a_share_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    link = tmp_path / "innocent"

    def link_target(path: str) -> str | None:
        return target if Path(path) == link else None

    monkeypatch.setattr(hub_install, "_link_target", link_target)
    with pytest.raises(HubInstallError, match="network"):
        check_local_path(str(link / "A.B.1.var"))


def test_a_link_leading_to_a_mapped_drive_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "innocent"
    monkeypatch.setattr(
        hub_install,
        "_drive_type",
        lambda root: hub_install.DRIVE_REMOTE if root.upper() == "Z:\\" else 3,
    )
    monkeypatch.setattr(
        hub_install, "_link_target", lambda p: "Z:\\pkgs" if Path(p) == link else None
    )
    with pytest.raises(HubInstallError, match="network"):
        check_local_path(str(link / "A.B.1.var"))


def test_a_real_junction_to_a_local_folder_still_passes(tmp_path: Path) -> None:
    import importlib
    from typing import Any

    winapi: Any = importlib.import_module("_winapi")
    real = tmp_path / "real"
    real.mkdir()
    winapi.CreateJunction(str(real), str(tmp_path / "j"))
    check_local_path(str(tmp_path / "j" / "A.B.1.var"))  # local: no refusal


def test_a_link_loop_is_refused_not_followed_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    loop = {a: str(b), b: str(a)}
    monkeypatch.setattr(hub_install, "_link_target", lambda p: loop.get(Path(p)))
    with pytest.raises(HubInstallError, match="links"):
        check_local_path(str(a / "A.B.1.var"))


#: Reparse tags: a symlink and a junction are NAME SURROGATES (bit 0x20000000); a cloud-file
#: placeholder (OneDrive) is not, and does not redirect where a name leads.
_SYMLINK_TAG = 0xA000000C
_CLOUD_TAG = 0x9000001A


def _fake_reparse(
    monkeypatch: pytest.MonkeyPatch, path: str, tag: int | None, readlink: str | None
) -> None:
    """`path` looks like a reparse point carrying `tag`; readlink answers `readlink` or fails."""
    import stat as stat_mod
    from types import SimpleNamespace

    real_lstat, real_readlink = os.lstat, os.readlink

    def lstat(p: object, *a: object, **k: object) -> object:
        if str(p) == path:
            fields: dict[str, object] = {"st_mode": stat_mod.S_IFDIR, "st_file_attributes": 0x400}
            if tag is not None:
                fields["st_reparse_tag"] = tag
            return SimpleNamespace(**fields)
        return real_lstat(p, *a, **k)  # type: ignore[arg-type]

    def fake_readlink(p: object, *a: object, **k: object) -> str:
        if str(p) == path:
            if readlink is None:
                raise OSError("the reparse data could not be read")
            return readlink
        return str(real_readlink(str(p)))

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "readlink", fake_readlink)


@pytest.mark.parametrize("tag", [_SYMLINK_TAG, None], ids=["name-surrogate", "tag-unknown"])
def test_an_unreadable_link_is_refused_not_treated_as_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: int | None
) -> None:
    # Second review, MINOR 4: when readlink failed on a reparse point, the path was LOCAL.
    link = str(tmp_path / "innocent")
    _fake_reparse(monkeypatch, link, tag, None)
    with pytest.raises(HubInstallError, match="link"):
        hub_install._link_target(link)


def test_a_cloud_placeholder_is_not_a_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A OneDrive placeholder is a reparse point that is NOT a name surrogate: it does not change
    # where a name leads, so refusing it would refuse every file in a synced Downloads folder.
    path = str(tmp_path / "Downloads")
    _fake_reparse(monkeypatch, path, _CLOUD_TAG, None)
    assert hub_install._link_target(path) is None


@pytest.mark.parametrize(
    "target",
    [
        "\\\\?\\GLOBALROOT\\Device\\Mup\\server\\share",
        "\\\\?\\GLOBALROOT\\Device\\LanmanRedirector\\server\\share",
        "\\??\\UNC\\server\\share",
        "\\\\?\\UNC\\server\\share",
    ],
)
def test_device_namespace_share_targets_are_remote(target: str) -> None:
    assert hub_install._remote_reason(target) is not None


def test_a_plain_local_path_passes(tmp_path: Path) -> None:
    check_local_path(str(tmp_path / "A.B.1.var"))


# --- CI 2026-12-01: %TEMP% is an 8.3 path for a Windows user name over 8 characters --------------


def _rooted(*parts: str) -> str:
    return "C:\\" + "\\".join(parts)


def test_a_source_under_a_short_named_folder_is_taken() -> None:
    # The runner's TEMP is C:\Users\RUNNER~1\...: a file there was refused for its folder's name.
    check_local_path(_rooted("Users", "RUNNER~1", "AppData", "moan.wav"))


@pytest.mark.parametrize("tail", ["SONG~1.WAV", "PACK~1"])
def test_a_short_name_as_the_files_OWN_name_is_still_refused(tail: str) -> None:
    # That name is what the copy would be called, so it must be the real one.
    with pytest.raises(HubInstallError, match="short-name"):
        check_local_path(_rooted("Users", "RUNNER~1", tail))
    with pytest.raises(HubInstallError, match="short-name"):
        check_local_path(_rooted("Users", "RUNNER~1", tail) + "/")


def test_a_link_under_a_short_named_folder_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Taking the name must not skip the link check: a share behind it stays refused.
    link = tmp_path / "RUNNER~1"
    monkeypatch.setattr(
        hub_install, "_link_target", lambda p: "//server/share" if Path(p) == link else None
    )
    with pytest.raises(HubInstallError, match="network"):
        check_local_path(str(link / "moan.wav"))


# --- review of #301, Minor 2: the form check runs on the LONG spelling too -----------------------


def _kernel_path(function: str, path: str) -> str:
    import ctypes
    from typing import Any

    kernel32: Any = getattr(ctypes, "WinDLL")("kernel32")  # noqa: B009
    buf = ctypes.create_unicode_buffer(32768)
    return buf.value if getattr(kernel32, function)(path, buf, len(buf)) else path


@pytest.mark.parametrize("name", ["odd folder.", "odd folder ", "aux.long folder name"])
def test_a_folder_refused_by_its_long_name_is_refused_by_its_short_one(
    tmp_path: Path, name: str
) -> None:
    # On a volume that keeps no 8.3 names the two spellings are one, and it is refused the same.
    made = "\\\\?\\" + str(tmp_path) + "\\" + name
    os.mkdir(made)
    try:
        short = _kernel_path("GetShortPathNameW", made)
        for spelling in (made, short):
            with pytest.raises(HubInstallError, match="refusing that path"):
                check_local_path(spelling[4:] + "\\moan.wav")
    finally:
        os.rmdir(made)


def test_an_ordinary_folder_is_taken_by_either_spelling(tmp_path: Path) -> None:
    folder = tmp_path / "an ordinary long folder name"
    folder.mkdir()
    check_local_path(str(folder / "moan.wav"))
    check_local_path(_kernel_path("GetShortPathNameW", str(folder)) + "\\moan.wav")


@pytest.mark.parametrize(
    ("error", "refused"),
    [(2, False), (3, False), (5, True), (123, True), (206, True), (0, True)],
)
def test_a_long_name_that_cannot_be_read_is_refused_unless_nothing_is_there(
    monkeypatch: pytest.MonkeyPatch, error: int, refused: bool
) -> None:
    monkeypatch.setattr(hub_install, "_get_long_path_name", lambda _p: ("", error))
    path = _rooted("Users", "RUNNER~1", "moan.wav")
    if refused:
        with pytest.raises(HubInstallError, match="long name"):
            check_local_path(path)
    else:
        check_local_path(path)


def test_the_remote_check_comes_before_the_long_name_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Asking Windows for a long name opens the folders on the way, so a share must be ruled out.
    asked: list[str] = []

    def ask(path: str) -> tuple[str, int]:
        asked.append(path)
        return path, 0

    link = tmp_path / "RUNNER~1"
    monkeypatch.setattr(hub_install, "_get_long_path_name", ask)
    monkeypatch.setattr(
        hub_install, "_link_target", lambda p: "//server/share" if Path(p) == link else None
    )
    with pytest.raises(HubInstallError, match="network"):
        check_local_path(str(link / "moan.wav"))
    assert asked == []


def test_a_path_with_no_short_name_asks_Windows_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ask(path: str) -> tuple[str, int]:
        raise AssertionError(f"asked for {path}")

    monkeypatch.setattr(hub_install, "_get_long_path_name", ask)
    check_local_path("C:\\Users\\someone\\moan.wav")


# --- G-049: the move that never replaces is Windows' own rename ----------------------------------


@pytest.mark.parametrize("which", ["hub_install", "audio_import"])
def test_the_no_replace_move_refuses_a_file_already_there(tmp_path: Path, which: str) -> None:
    # The POSIX hard-link-then-unlink went with G-049; what is left must still refuse, for real.
    from vam_mcp import audio_import

    move = hub_install.move_no_replace if which == "hub_install" else audio_import._move_no_replace
    src, dst = tmp_path / "new.part", tmp_path / "A.B.1.var"
    src.write_bytes(b"new")
    dst.write_bytes(b"theirs")
    with pytest.raises(FileExistsError):
        move(src, dst)
    assert dst.read_bytes() == b"theirs" and src.read_bytes() == b"new"
    dst.unlink()
    move(src, dst)
    assert dst.read_bytes() == b"new" and not src.exists()
