# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""An install or an audio import never copies vam-mcp's own private files.

Guarding only where a copy LANDS is not enough: installing `<VaM>/claude_mcp` with
`into: "Custom/Mine"` would copy `bridge_info.json`, the link token, into Custom. Most cases here
run the real tool on real files in a temporary VaM folder, with a fake token; a refusal must change
nothing in the VaM folder and put the token in no reply and no log.
"""

from __future__ import annotations

import ctypes
import io
import json
import logging
import os
import re
import string
import struct
import subprocess
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.test_legacy_install_tool import SCENE, _make
from vam_mcp import hub_install, legacy_install, private_files, shared_hub
from vam_mcp.errors import ErrorCategory
from vam_mcp.transport import VamResponse

TOKEN = "fake-token-0123456789"
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + TOKEN.encode()
CLEAN_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 32
#: The hub's real environment reader (tests/conftest.py replaces it for every other test).
REAL_ENV = private_files._env


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:  # stored: the token stays readable
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _package(note: str) -> bytes:
    meta = json.dumps({"creatorName": "A", "packageName": "B", "note": note})
    return _zip({"meta.json": meta, "Custom/x.txt": note})


def _preset(note: str) -> bytes:
    return _zip({"mine.vap": note})


def _write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return path


@dataclass
class Rig:
    """A VaM folder and the hub's own folders, each private file holding the fake token."""

    tmp: Path
    vam: Path
    call: Callable[[dict[str, Any]], Any]
    audio: Callable[[str], Any]
    sent: Callable[[], list[str]]
    log: pytest.LogCaptureFixture

    @property
    def store(self) -> Path:
        return self.vam / "claude_mcp"

    @property
    def elsewhere(self) -> Path:
        folder = self.tmp / "downloads"
        folder.mkdir(exist_ok=True)
        return folder

    def snapshot(self) -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in self.vam.rglob("*") if p.is_file()}

    async def refused(self, source: object, *, names: str, audio: bool = False, **args: Any) -> str:
        """The call is refused, naming the place; nothing is written; the token is nowhere."""
        before = self.snapshot()
        self.log.set_level(logging.DEBUG)
        if audio:
            reply: VamResponse = await self.audio(str(source))
        else:
            reply = await self.call({"file": str(source), **args})
        assert not reply.ok, f"installed {source}: {reply.content}"
        assert self.snapshot() == before, "something was written into the VaM folder"
        assert TOKEN not in f"{reply.error} {reply.content}"
        assert TOKEN not in self.log.text
        assert self.sent() == []
        assert reply.category == ErrorCategory.BAD_REQUEST
        assert "private files" in str(reply.error), reply.error
        assert names in str(reply.error), reply.error
        return str(reply.error)

    async def installed(self, source: object, **args: Any) -> VamResponse:
        reply: VamResponse = await self.call({"file": str(source), **args})
        assert reply.ok, reply.error
        return reply


@pytest.fixture
async def rig(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Any:
    local, roaming = tmp_path / "local", tmp_path / "roaming"
    state, operator = tmp_path / "state", tmp_path / "operator"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv(shared_hub.ENV_STATE_DIR, str(state))
    monkeypatch.setenv("VAM_MCP_TRUST_FILE", str(operator / "grants.json"))
    monkeypatch.setenv("VAM_MCP_CONFIG", str(operator / "hub.toml"))
    monkeypatch.setattr(private_files, "_env", REAL_ENV)
    disp, queue, transport, vam, _hub = _make(tmp_path)
    for path in (
        vam / "claude_mcp" / "bridge_info.json",
        vam / "claude_mcp" / "bridge_info.json.tmp",
        vam / "claude_mcp" / "bridge_info.backup",
        vam / "BepInEx" / "config" / "vam.mcp.bridge.cfg",
        vam / "BepInEx" / "config" / "vam.mcp.bridge.cfg.tmp",
        state / "hub-8760.json",
        state / "deeper" / "old.json",
        local / "vam-mcp" / "hub-8760.json",
        roaming / "Claude" / "claude_desktop_config.json",
        operator / "grants.json",
        operator / "grants.json.lock",
        operator / "trust-pending.json",
        operator / "hub.toml",
    ):
        _write(path, TOKEN)
    _write(vam / "claude_mcp" / "bridge_info.json", json.dumps({"token": TOKEN}))
    _write(vam / "BepInEx" / "config" / "vam.mcp.bridge.cfg", f"[bridge]\ntoken = {TOKEN}\n")
    hub_state = {
        "pid": 1,
        "vam_port": 8760,
        "client_port": 1,
        "started": 0.0,
        "fingerprint": "",
        "version": "0.0.1",
        "attach": 1,
    }
    _write(state / "hub-8760.json", json.dumps({**hub_state, "token": TOKEN}))
    _write(vam / "claude_mcp" / "old.zip", _preset(TOKEN))
    _write(vam / "claude_mcp" / "A.B.1.var", _package(TOKEN))
    _write(vam / "claude_mcp" / "renamed.zip", _package(TOKEN))
    _write(vam / "claude_mcp" / "sound.wav", WAV)
    _write(vam / "Saves" / "scene" / "Mine" / "scene.json", SCENE)

    def sent() -> list[str]:
        return [tool for tool, _args in transport.sent_frames]

    try:
        yield Rig(
            tmp_path,
            vam,
            lambda args: disp.install_hub_package("p", "c", args),
            lambda file: disp.audio_import("p", "c", {"file": file}),
            sent,
            caplog,
        )
    finally:
        await queue.aclose()


INTO: dict[str, Any] = {"into": "Custom/Mine"}


class _CountUnknown:
    """A stat result whose link count is 0, as a drive that keeps none reports it."""

    st_nlink = 0

    def __init__(self, st: os.stat_result) -> None:
        self._st = st

    def __getattr__(self, name: str) -> Any:
        return getattr(self._st, name)


# --- other spellings of one place ----------------------------------------------------------------


def _junction(link: Path, target: Path) -> Path:
    winapi: Any = __import__("_winapi")
    winapi.CreateJunction(str(target), str(link))
    return link


def _symlink(link: Path, target: Path) -> Path:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"this account may not make symlinks: {exc}")
    return link


def _short(path: Path) -> str:
    buf = ctypes.create_unicode_buffer(1024)
    kernel32: Any = getattr(ctypes, "windll").kernel32  # noqa: B009
    assert kernel32.GetShortPathNameW(str(path), buf, len(buf))
    if "~" not in buf.value:
        pytest.skip("8.3 names are off on this drive")
    return buf.value


Runner = Callable[..., Any]


def _taken_letters(run: Runner) -> set[str]:
    """Letters in use: what Python sees, and every letter `subst` or `net use` lists (a
    remembered network drive that is disconnected does not exist for os.path.exists)."""
    taken = {p[0].upper() for p in os.listdrives()} if hasattr(os, "listdrives") else set()
    for argv in (["subst"], ["net", "use"]):
        try:
            done = run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        taken |= {m.upper() for m in re.findall(r"\b([A-Za-z]):", done.stdout or "")}
    return taken


def _free_letter(run: Runner = subprocess.run) -> str:
    taken = _taken_letters(run)
    for letter in reversed(string.ascii_uppercase):
        if letter not in taken and not os.path.exists(f"{letter}:\\"):
            return letter
    pytest.skip("no free drive letter")


class _Drives:
    """The drive letters a test made. Only those are ever removed again."""

    def __init__(self, run: Runner = subprocess.run) -> None:
        self.run = run
        self.made: list[str] = []

    def make(self, letter: str, argv: list[str]) -> bool:
        self.made.append(letter)  # first: a command that timed out may still have made it
        try:
            done = self.run(
                argv, check=False, capture_output=True, stdin=subprocess.DEVNULL, timeout=30
            )
        except subprocess.TimeoutExpired:
            return False  # it may be there: it stays recorded, so it is removed
        except (OSError, subprocess.SubprocessError):
            self.made.remove(letter)  # it never ran
            return False
        if done.returncode != 0:
            self.made.remove(letter)  # it failed (the letter may be someone else's): not ours
            return False
        return True

    def remove_all(self, argv: Callable[[str], list[str]]) -> None:
        for letter in self.made:
            try:
                self.run(
                    argv(letter),
                    check=False,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=30,
                )
            except (OSError, subprocess.SubprocessError):
                pass  # nothing there to remove is fine


@pytest.fixture
def drive() -> Iterator[Callable[[Path], str]]:
    """A subst drive, removed whatever happens; never one this test did not make."""
    drives = _Drives()

    def subst(folder: Path) -> str:
        letter = _free_letter()
        if not drives.make(letter, ["subst", f"{letter}:", str(folder)]):
            pytest.skip(f"subst could not make {letter}:")
        return f"{letter}:\\"

    try:
        yield subst
    finally:
        drives.remove_all(lambda letter: ["subst", f"{letter}:", "/D"])


def _share(path: Path) -> str:
    """The same file through this computer's own administrative share, read over SMB."""
    text = str(path)
    unc = "\\\\localhost\\" + text[0] + "$" + text[2:]
    if not os.path.exists(unc):
        pytest.skip("this account cannot read its own drive share")
    return unc


@pytest.fixture
def mapped() -> Iterator[Callable[[Path], str]]:
    """A drive mapped to this computer's own share, removed whatever happens; never one this test
    did not make."""
    drives = _Drives()

    def net_use(path: Path) -> str:
        text = str(path)
        _share(path)
        letter = _free_letter()
        share = f"\\\\localhost\\{text[0]}$"
        if not drives.make(letter, ["net", "use", f"{letter}:", share, "/persistent:no"]):
            pytest.skip("this account cannot map a drive")
        return f"{letter}:{text[2:]}"

    try:
        yield net_use
    finally:
        drives.remove_all(lambda letter: ["net", "use", f"{letter}:", "/delete", "/y"])


class _FakeRun:
    """Stands in for subprocess.run: answers `subst` and `net use` listings, and makes a drive
    command succeed, fail or time out."""

    def __init__(self, make: str = "ok") -> None:
        self.make = make
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_kw: Any) -> Any:
        self.calls.append(list(argv))
        if argv == ["subst"]:
            out = "Y:\\: => C:\\somewhere\r\n"
        elif argv == ["net", "use"]:
            out = "Status  Local  Remote\r\nUnavailable  Z:  \\\\nas\\pkgs\r\n"
        elif self.make == "timeout":
            raise subprocess.TimeoutExpired(argv, 30)
        else:
            return subprocess.CompletedProcess(argv, 0 if self.make == "ok" else 1, "", "")
        return subprocess.CompletedProcess(argv, 0, out, "")


class TestTheDriveHelpersNeverTouchAnotherDrive:
    def test_a_letter_net_use_or_subst_lists_is_not_free(self) -> None:
        letter = _free_letter(_FakeRun())
        assert letter not in ("Z", "Y")

    def test_a_drive_the_command_did_not_make_is_never_removed(self) -> None:
        run = _FakeRun(make="taken")
        drives = _Drives(run)
        assert drives.make("Q", ["subst", "Q:", "C:\\x"]) is False
        drives.remove_all(lambda letter: ["subst", f"{letter}:", "/D"])
        assert ["subst", "Q:", "/D"] not in run.calls

    def test_a_drive_whose_command_timed_out_is_removed(self) -> None:
        run = _FakeRun(make="timeout")
        drives = _Drives(run)
        assert drives.make("Q", ["subst", "Q:", "C:\\x"]) is False
        drives.remove_all(lambda letter: ["subst", f"{letter}:", "/D"])
        assert ["subst", "Q:", "/D"] in run.calls

    def test_a_drive_made_is_removed(self) -> None:
        run = _FakeRun()
        drives = _Drives(run)
        assert drives.make("Q", ["subst", "Q:", "C:\\x"]) is True
        drives.remove_all(lambda letter: ["subst", f"{letter}:", "/D"])
        assert ["subst", "Q:", "/D"] in run.calls


# --- every lane, the plain spelling ---------------------------------------------------------------


class TestEveryLane:
    async def test_the_folder_lane(self, rig: Rig) -> None:
        await rig.refused(rig.store, names="claude_mcp", **INTO)

    async def test_the_archive_lane(self, rig: Rig) -> None:
        await rig.refused(rig.store / "old.zip", names="claude_mcp", **INTO)

    async def test_the_var_lane(self, rig: Rig) -> None:
        await rig.refused(rig.store / "A.B.1.var", names="claude_mcp")

    async def test_the_renamed_var_lane_is_not_even_read(self, rig: Rig) -> None:
        error = await rig.refused(rig.store / "renamed.zip", names="claude_mcp")
        assert "A.B" not in error  # its meta.json was not opened

    async def test_the_renamed_var_lane_with_a_version(self, rig: Rig) -> None:
        await rig.refused(rig.store / "renamed.zip", names="claude_mcp", version=3)

    def test_the_renamed_var_lane_called_directly(self, rig: Rig) -> None:
        with pytest.raises(hub_install.HubInstallError, match="private files"):
            hub_install.install_renamed_var(
                rig.store / "renamed.zip", 3, addon_dir=rig.vam / "AddonPackages"
            )

    async def test_the_audio_lane(self, rig: Rig) -> None:
        await rig.refused(rig.store / "sound.wav", names="claude_mcp", audio=True)


class TestThePathIsCheckedBeforeTheFileIsOpened:
    """The check on the path stands on its own: here the one on the open file does nothing."""

    @pytest.fixture(autouse=True)
    def _unguarded_open(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            private_files.PrivateFiles, "open", lambda _s, path, *_a: path.open("rb")
        )

    async def test_the_folder_and_archive_lanes(self, rig: Rig) -> None:
        await rig.refused(rig.store, names="claude_mcp", **INTO)
        await rig.refused(rig.store / "old.zip", names="claude_mcp", **INTO)

    async def test_the_var_lanes(self, rig: Rig) -> None:
        await rig.refused(rig.store / "A.B.1.var", names="claude_mcp")
        await rig.refused(rig.store / "renamed.zip", names="claude_mcp", version=3)

    async def test_the_audio_lane(self, rig: Rig) -> None:
        await rig.refused(rig.store / "sound.wav", names="claude_mcp", audio=True)

    async def test_an_entry_of_a_folder_is_checked_before_anything_is_placed(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(legacy_install, "place", lambda *_a, **_k: pytest.fail("placing"))
        folder = rig.elsewhere / "nice"
        _write(folder / "a.vap", "clean")
        (folder / "deep").mkdir()
        os.link(rig.store / "bridge_info.json", folder / "deep" / "sub.vap")
        error = await rig.refused(folder, names="claude_mcp", **INTO)
        # The refusal names the entry, by its path in the folder.
        assert "'deep/sub.vap' in that source" in error

    async def test_an_entry_whose_link_count_is_unknown_is_checked_too(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A drive that keeps no link count reports 0: that is not "no other name".
        monkeypatch.setattr(legacy_install, "place", lambda *_a, **_k: pytest.fail("placing"))
        folder = rig.elsewhere / "nice"
        _write(folder / "a.vap", "clean")
        os.link(rig.store / "bridge_info.json", folder / "sub.vap")
        real_lstat = os.lstat

        def unknown_count(path: Any, *args: Any, **kwargs: Any) -> Any:
            st = real_lstat(path, *args, **kwargs)
            return _CountUnknown(st) if Path(path).name == "sub.vap" else st

        monkeypatch.setattr(os, "lstat", unknown_count)
        await rig.refused(folder, names="claude_mcp", **INTO)

    async def test_only_a_hard_linked_entry_is_checked_before_placing(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Checking every entry would be slow for nothing: a plain file in a folder that is not
        # private cannot be a private file; only another name for one (st_nlink > 1) can. Each file
        # is checked again when it is opened.
        checked: list[str] = []
        real = private_files.PrivateFiles.check

        def counting(self: Any, path: Path, *args: Any, **kwargs: Any) -> None:
            checked.append(path.name)
            real(self, path, *args, **kwargs)

        monkeypatch.setattr(private_files.PrivateFiles, "check", counting)
        folder = rig.elsewhere / "nice"
        for name in ("a.vap", "b.vap", "c.vap"):
            _write(folder / name, "clean")
        kept = _write(rig.elsewhere / "kept" / "d.vap", "clean")
        os.link(kept, folder / "d.vap")
        await rig.installed(folder, **INTO)
        assert sorted(checked) == ["d.vap", "nice"]


# --- every private place --------------------------------------------------------------------------


class TestEveryPrivatePlace:
    @pytest.mark.parametrize(
        ("folder", "names"),
        [
            ("VaM/claude_mcp", "claude_mcp"),
            ("VaM/BepInEx/config", "vam.mcp.bridge.cfg"),
            ("state", "state folder"),
            ("state/deeper", "state folder"),
            ("local/vam-mcp", "state folder"),
            ("operator", "trust file"),
            ("roaming/Claude", "client"),
        ],
    )
    async def test_its_folder_is_refused(self, rig: Rig, folder: str, names: str) -> None:
        await rig.refused(rig.tmp / folder, names=names, **INTO)

    @pytest.mark.parametrize(
        ("ancestor", "names"),
        [
            ("VaM", "claude_mcp"),
            ("VaM/BepInEx", "vam.mcp.bridge.cfg"),
            ("local", "state folder"),
            ("roaming", "client"),
        ],
    )
    async def test_a_folder_above_it_is_refused(self, rig: Rig, ancestor: str, names: str) -> None:
        await rig.refused(rig.tmp / ancestor, names=names, **INTO)

    @pytest.mark.parametrize(
        ("name", "names"),
        [
            ("grants.json", "trust file"),
            ("grants.json.lock", "trust file"),
            ("trust-pending.json", "trust file"),
            ("hub.toml", "config file"),
        ],
    )
    async def test_a_file_beside_other_files(self, rig: Rig, name: str, names: str) -> None:
        # Alone in its folder, so no other private file answers for it.
        for other in (rig.tmp / "operator").iterdir():
            if other.name != name:
                other.unlink()
        await rig.refused(rig.tmp / "operator", names=names, **INTO)

    @pytest.mark.parametrize("name", ["vam.mcp.bridge.cfg", "vam.mcp.bridge.cfg.tmp"])
    async def test_the_plugins_config_and_its_temp(self, rig: Rig, name: str) -> None:
        for other in (rig.vam / "BepInEx" / "config").iterdir():
            if other.name != name:
                other.unlink()
        await rig.refused(rig.vam / "BepInEx" / "config", names="vam.mcp.bridge.cfg", **INTO)

    async def test_a_folder_above_one_is_refused_before_it_is_listed(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The entry cap stops the listing of a big folder early, which would hide the reason.
        monkeypatch.setattr(legacy_install, "MAX_ENTRIES", 1)
        for n in range(4):
            _write(rig.vam / "Custom" / f"{n}.txt", "x")
        await rig.refused(rig.vam, names="claude_mcp", **INTO)

    async def test_an_audio_file_beside_the_config(self, rig: Rig) -> None:
        # A private FILE (not a folder) named directly: its own name and its temp's.
        target = _write(rig.tmp / "operator" / "hub.toml.wav", WAV)
        await rig.refused(target, names="config file", audio=True)


# --- every spelling -------------------------------------------------------------------------------


class TestEverySpelling:
    @pytest.mark.parametrize(
        "spell",
        [
            lambda p: str(p).upper(),
            lambda p: str(p) + "\\",
            lambda p: str(p).replace("\\", "/"),
            lambda p: str(p) + "/",
        ],
        ids=["case", "trailing-separator", "forward-slashes", "trailing-slash"],
    )
    async def test_written_another_way(self, rig: Rig, spell: Callable[[Path], str]) -> None:
        await rig.refused(spell(rig.store), names="claude_mcp", **INTO)

    async def test_a_short_folder_name(self, rig: Rig) -> None:
        source = _short(rig.store) + "\\old.zip"
        assert "~" in source.split("\\")[-2]  # claude_mcp itself is the short one
        await rig.refused(source, names="claude_mcp", **INTO)

    async def test_a_short_folder_name_above_a_folder_source(self, rig: Rig) -> None:
        await rig.refused(_short(rig.vam) + "\\claude_mcp", names="claude_mcp", **INTO)

    async def test_a_junction_to_it(self, rig: Rig) -> None:
        link = _junction(rig.elsewhere / "innocent", rig.store)
        await rig.refused(link, names="claude_mcp", **INTO)

    async def test_a_junction_above_it(self, rig: Rig) -> None:
        link = _junction(rig.elsewhere / "innocent", rig.vam)
        await rig.refused(link / "claude_mcp" / "old.zip", names="claude_mcp", **INTO)

    async def test_a_junction_to_a_folder_above_it(self, rig: Rig) -> None:
        link = _junction(rig.elsewhere / "innocent", rig.vam)
        await rig.refused(link, names="claude_mcp", **INTO)

    async def test_a_vam_folder_that_is_itself_reached_by_a_junction(self, rig: Rig) -> None:
        real = rig.tmp / "real store"
        rig.store.rename(real)
        _junction(rig.store, real)
        await rig.refused(real, names="claude_mcp", **INTO)

    async def test_a_symlink_to_the_folder(self, rig: Rig) -> None:
        link = _symlink(rig.elsewhere / "innocent", rig.store)
        await rig.refused(link, names="claude_mcp", **INTO)

    async def test_a_symlink_to_a_file(self, rig: Rig) -> None:
        link = _symlink(rig.elsewhere / "nice.zip", rig.store / "old.zip")
        await rig.refused(link, names="claude_mcp", **INTO)

    async def test_a_symlink_to_a_var(self, rig: Rig) -> None:
        link = _symlink(rig.elsewhere / "C.D.1.var", rig.store / "A.B.1.var")
        await rig.refused(link, names="claude_mcp")

    async def test_a_symlink_to_a_sound(self, rig: Rig) -> None:
        link = _symlink(rig.elsewhere / "nice.wav", rig.store / "sound.wav")
        await rig.refused(link, names="claude_mcp", audio=True)

    async def test_a_subst_drive(self, rig: Rig, drive: Callable[[Path], str]) -> None:
        await rig.refused(drive(rig.vam) + "claude_mcp", names="claude_mcp", **INTO)

    async def test_a_subst_drive_that_is_the_folder(
        self, rig: Rig, drive: Callable[[Path], str]
    ) -> None:
        await rig.refused(drive(rig.store) + "old.zip", names="claude_mcp", **INTO)

    async def test_this_computers_own_share(self, rig: Rig) -> None:
        # Its real path never becomes C:\...: only the file's identity shows what it is.
        await rig.refused(_share(rig.store), names="claude_mcp", network=True, **INTO)

    @pytest.mark.parametrize(
        ("was", "now"),
        [("\\\\localhost", "\\\\127.0.0.1"), ("\\\\localhost", "\\\\?\\UNC\\localhost")],
        ids=["address", "long-path-prefix"],
    )
    async def test_this_computers_own_share_spelt_another_way(
        self, rig: Rig, was: str, now: str
    ) -> None:
        source = _share(rig.store).replace(was, now)
        await rig.refused(source, names="claude_mcp", network=True, **INTO)

    async def test_this_computers_own_share_one_file(self, rig: Rig) -> None:
        source = _share(rig.store / "old.zip")
        await rig.refused(source, names="claude_mcp", network=True, **INTO)

    async def test_this_computers_own_share_a_file_made_later(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Not one of the files listed when the check began: its FOLDER's identity gives it away.
        monkeypatch.setattr(private_files, "_file_ids", lambda _where: {})
        source = _share(rig.store / "A.B.1.var")
        await rig.refused(source, names="claude_mcp", network=True)

    async def test_this_computers_own_share_a_private_file_in_a_shared_folder(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(private_files, "_file_ids", lambda _where: {})
        _write(rig.tmp / "operator" / "hub.toml.zip", _preset(TOKEN))
        source = _share(rig.tmp / "operator" / "hub.toml.zip")
        await rig.refused(source, names="config file", network=True, **INTO)

    @pytest.mark.parametrize("inside", ["", "claude_mcp"])
    async def test_this_computers_own_share_a_folder_is_seen_before_it_is_listed(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, inside: str
    ) -> None:
        monkeypatch.setattr(legacy_install, "_read_folder", lambda *_a: pytest.fail("listed"))
        await rig.refused(_share(rig.vam / inside), names="claude_mcp", network=True, **INTO)

    async def test_a_mapped_drive(self, rig: Rig, mapped: Callable[[Path], str]) -> None:
        await rig.refused(mapped(rig.store), names="claude_mcp", network=True, **INTO)

    @pytest.mark.parametrize(
        ("private", "names"),
        [
            ("VaM/claude_mcp/bridge_info.json", "claude_mcp"),
            ("state/hub-8760.json", "state folder"),
            ("state/deeper/old.json", "state folder"),
            ("VaM/BepInEx/config/vam.mcp.bridge.cfg", "vam.mcp.bridge.cfg"),
            ("operator/hub.toml", "config file"),
        ],
    )
    async def test_a_hard_link_in_an_innocent_folder(
        self, rig: Rig, private: str, names: str
    ) -> None:
        folder = rig.elsewhere / "nice"
        _write(folder / "a.vap", "clean")
        os.link(rig.tmp / private, folder / "b.vap")
        await rig.refused(folder, names=names, **INTO)

    async def test_a_hard_link_to_an_archive(self, rig: Rig) -> None:
        os.link(rig.store / "old.zip", rig.elsewhere / "nice.zip")
        await rig.refused(rig.elsewhere / "nice.zip", names="claude_mcp", **INTO)

    async def test_a_hard_link_to_a_var(self, rig: Rig) -> None:
        os.link(rig.store / "A.B.1.var", rig.elsewhere / "C.D.1.var")
        await rig.refused(rig.elsewhere / "C.D.1.var", names="claude_mcp")

    async def test_a_hard_link_to_a_sound(self, rig: Rig) -> None:
        os.link(rig.store / "sound.wav", rig.elsewhere / "nice.wav")
        await rig.refused(rig.elsewhere / "nice.wav", names="claude_mcp", audio=True)

    async def test_a_drive_with_no_file_identities_is_checked_by_path(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(private_files, "_identity", lambda _st: None)
        await rig.refused(rig.store, names="claude_mcp", **INTO)
        await rig.refused(rig.vam, names="claude_mcp", **INTO)
        await rig.refused(rig.tmp / "operator", names="trust file", **INTO)
        sound = _write(rig.tmp / "operator" / "hub.toml.wav", WAV)
        await rig.refused(sound, names="config file", audio=True)

    async def test_a_drive_with_no_file_identities_follows_links_too(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, drive: Callable[[Path], str]
    ) -> None:
        monkeypatch.setattr(private_files, "_identity", lambda _st: None)
        # The path's own check, alone: the open file's check would also see where it leads.
        monkeypatch.setattr(
            private_files.PrivateFiles, "open", lambda _s, path, *_a: path.open("rb")
        )
        link = _junction(rig.elsewhere / "innocent", rig.store)
        await rig.refused(link / "old.zip", names="claude_mcp", **INTO)
        await rig.refused(drive(rig.vam) + "claude_mcp", names="claude_mcp", **INTO)
        await rig.refused(_short(rig.store) + "\\old.zip", names="claude_mcp", **INTO)

    def test_a_private_folder_made_after_the_check_began_is_refused(self, rig: Rig) -> None:
        rig.store.rename(rig.tmp / "later")
        private = private_files.PrivateFiles(rig.vam, ValueError)
        (rig.tmp / "later").rename(rig.store)
        with pytest.raises(ValueError, match="claude_mcp"):
            private.check(rig.store / "old.zip")

    def test_a_private_file_made_after_the_check_began(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(private_files, "_identity", lambda _st: None)
        private = private_files.PrivateFiles(rig.vam, ValueError)
        later = _write(rig.tmp / "operator" / "hub.toml.zip", _preset(TOKEN))
        with pytest.raises(ValueError, match="config file"):
            private.check(later)

    @pytest.mark.parametrize("source", ["VaM", "VaM/claude_mcp", "operator"])
    async def test_a_drive_with_no_file_identities_refuses_a_folder_before_listing_it(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, source: str
    ) -> None:
        monkeypatch.setattr(private_files, "_identity", lambda _st: None)
        monkeypatch.setattr(legacy_install, "_read_folder", lambda *_a: pytest.fail("listed"))
        await rig.refused(rig.tmp / source, names="", **INTO)

    def test_case_is_not_part_of_a_spelling(self, rig: Rig) -> None:
        assert private_files._plain(str(rig.store).upper()) == private_files._plain(str(rig.store))

    def test_a_path_spelt_with_the_long_path_prefix_is_the_same_place(self, rig: Rig) -> None:
        plain = private_files._plain(str(rig.store))
        assert private_files._plain("\\\\?\\" + str(rig.store)) == plain
        share = "\\\\host\\share\\x"
        assert private_files._plain("\\\\?\\UNC\\host\\share\\x") == private_files._plain(share)


# --- a file swapped between the check and the read ------------------------------------------------


class TestSwappedAfterTheCheck:
    def _pair(self, rig: Rig, inside: str, clean: bytes) -> tuple[Path, Callable[[], None]]:
        """A clean file, and a swap that turns its folder into a junction to claude_mcp."""
        folder = rig.elsewhere / "sub"
        source = _write(folder / inside, clean)

        def swap() -> None:
            if folder.is_dir() and not (folder / "bridge_info.json").exists():
                folder.rename(rig.elsewhere / "sub-was")
                _junction(folder, rig.store)

        return source, swap

    async def test_an_entry_of_a_folder(self, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        clean = b"x" * len(TOKEN)
        _source, swap = self._pair(rig, "bridge_info.backup", clean)
        _write(rig.elsewhere / "a.vap", "clean")
        real = legacy_install.place

        def place(*args: Any, **kwargs: Any) -> Any:
            swap()
            return real(*args, **kwargs)

        monkeypatch.setattr(legacy_install, "place", place)
        await rig.refused(rig.elsewhere, names="claude_mcp", **INTO)

    async def test_a_var(self, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        source, swap = self._pair(rig, "A.B.1.var", _package("clean"))
        real = hub_install._safe_filename

        def safe(*args: Any, **kwargs: Any) -> Any:
            swap()
            return real(*args, **kwargs)

        monkeypatch.setattr(hub_install, "_safe_filename", safe)
        await rig.refused(source, names="claude_mcp")

    @pytest.mark.parametrize("lane", ["archive", "renamed", "renamed_named", "audio"])
    async def test_the_other_lanes(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str
    ) -> None:
        name, clean = {
            "archive": ("old.zip", _preset("clean")),
            "renamed": ("renamed.zip", _package("clean")),
            "renamed_named": ("renamed.zip", _package("clean")),
            "audio": ("sound.wav", CLEAN_WAV),
        }[lane]
        source, swap = self._pair(rig, name, clean)
        real = private_files.PrivateFiles.open

        def opened(self: private_files.PrivateFiles, path: Path) -> Any:
            swap()  # after every check on the path, just before the bytes are opened
            return real(self, path)

        monkeypatch.setattr(private_files.PrivateFiles, "open", opened)
        if lane == "audio":
            await rig.refused(source, names="claude_mcp", audio=True)
        elif lane == "archive":
            await rig.refused(source, names="claude_mcp", **INTO)
        elif lane == "renamed":
            await rig.refused(source, names="claude_mcp")
        else:
            with pytest.raises(hub_install.HubInstallError, match="claude_mcp"):
                hub_install.install_renamed_var(source, 3, addon_dir=rig.vam / "AddonPackages")

    def test_the_archive_lane_called_directly(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Through the tool, the renamed-.var probe opens the file first; here the archive lane's
        # own open is the one that meets the swap.
        source, swap = self._pair(rig, "old.zip", _preset("clean"))
        real = private_files.PrivateFiles.open

        def opened(self: private_files.PrivateFiles, path: Path) -> Any:
            swap()
            return real(self, path)

        monkeypatch.setattr(private_files.PrivateFiles, "open", opened)
        before = rig.snapshot()
        with pytest.raises(legacy_install.LegacyInstallError, match="claude_mcp"):
            legacy_install.install_archive(source, vam_root=rig.vam, into="Custom/Mine")
        assert rig.snapshot() == before

    def test_a_hard_link_swapped_in_is_known_by_the_open_file(self, rig: Rig) -> None:
        os.link(rig.store / "old.zip", rig.elsewhere / "nice.zip")
        private = private_files.PrivateFiles(rig.vam, ValueError)
        with pytest.raises(ValueError, match="claude_mcp"):
            private.open(rig.elsewhere / "nice.zip")

    def test_a_refused_file_is_closed_again(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[Any] = []
        real = Path.open

        def recording(path: Path, *args: Any, **kwargs: Any) -> Any:
            opened.append(real(path, *args, **kwargs))
            return opened[-1]

        monkeypatch.setattr(Path, "open", recording)
        private = private_files.PrivateFiles(rig.vam, ValueError)
        with pytest.raises(ValueError, match="claude_mcp"):
            private.open(rig.store / "old.zip")
        assert opened and all(stream.closed for stream in opened)


# --- fail closed ----------------------------------------------------------------------------------


class TestAPathThatCannotBeResolved:
    async def test_the_source(self, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        source = _write(rig.elsewhere / "nice" / "a.vap", "clean").parent
        real = private_files._real

        def broken(path: Path) -> str:
            if str(path) == str(source):
                raise PermissionError(5, "Access is denied")
            return real(path)

        monkeypatch.setattr(private_files, "_real", broken)
        error = await rig.refused(source, names="could not be", **INTO)
        # Which side failed, and no "Try again" for an error that does not clear by itself.
        assert "that source could not be read" in error
        assert "Try again" not in error

    async def test_a_private_place(self, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        source = _write(rig.elsewhere / "nice" / "a.vap", "clean").parent
        real = private_files._real

        def broken(path: Path) -> str:
            if path.name == "claude_mcp":
                raise PermissionError(5, "Access is denied")
            return real(path)

        monkeypatch.setattr(private_files, "_real", broken)
        error = await rig.refused(source, names="could not be", **INTO)
        assert "VaM MCP's own private files could not be read" in error
        assert "Try again" not in error

    async def test_a_file_in_use_says_to_try_again(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = _write(rig.elsewhere / "nice" / "a.vap", "clean").parent
        real = private_files._real

        def in_use(path: Path) -> str:
            if str(path) == str(source):
                raise PermissionError(13, "in use by another process", None, 32)
            return real(path)

        monkeypatch.setattr(private_files, "_real", in_use)
        error = await rig.refused(source, names="could not be", **INTO)
        assert "Try again" in error

    @pytest.mark.parametrize("what", ["_stat", "_final_path"])
    async def test_its_identity_or_the_open_file(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, what: str
    ) -> None:
        source = _write(rig.elsewhere / "nice" / "a.zip", _preset("clean"))

        def broken(*_args: object) -> Any:
            raise PermissionError(5, "Access is denied")

        monkeypatch.setattr(private_files, what, broken)
        await rig.refused(source, names="could not be", **INTO)

    async def test_a_private_folder_that_cannot_be_listed(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = _write(rig.elsewhere / "nice" / "a.vap", "clean").parent
        real = os.scandir

        def scandir(path: Any = ".") -> Any:
            if str(path).lower().endswith("claude_mcp"):
                raise PermissionError(5, "Access is denied")
            return real(path)

        monkeypatch.setattr(os, "scandir", scandir)
        await rig.refused(source, names="could not be", **INTO)

    def test_a_handle_with_no_path_raises(self) -> None:
        with pytest.raises(OSError):
            private_files._final_path(os.open("NUL", os.O_RDONLY))

    async def test_a_file_that_is_not_there_is_not_found(self, rig: Rig) -> None:
        for name in ("gone.zip", "A.B.2.var"):
            reply = await rig.call({"file": str(rig.elsewhere / name)})
            assert reply.category == ErrorCategory.NOT_FOUND


# --- every legitimate install works ---------------------------------------------------------------


class TestLegitimateInstalls:
    async def test_a_folder_anywhere_else(self, rig: Rig) -> None:
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        await rig.installed(rig.elsewhere / "nice", **INTO)
        assert (rig.vam / "Custom" / "Mine" / "a.vap").read_text() == "clean"

    async def test_each_kind_of_file(self, rig: Rig) -> None:
        await rig.installed(_write(rig.elsewhere / "a.zip", _preset("clean")), **INTO)
        await rig.installed(_write(rig.elsewhere / "C.D.1.var", _package("clean")))
        await rig.installed(_write(rig.elsewhere / "r.zip", _package("clean")), version=4)
        assert (rig.vam / "AddonPackages" / "A.B.4.var").exists()

    async def test_a_sound(self, rig: Rig) -> None:
        await rig.audio(str(_write(rig.elsewhere / "ok.wav", CLEAN_WAV)))
        assert (rig.vam / "Saves" / "vam_mcp" / "audio" / "ok.wav").exists()

    @pytest.mark.parametrize("inside", ["Saves/scene/Mine", "Custom/Person"])
    async def test_a_folder_of_the_users_own_inside_the_vam_folder(
        self, rig: Rig, inside: str
    ) -> None:
        _write(rig.vam / inside / "a.vap", "clean")
        source = rig.vam / inside
        if inside.startswith("Saves"):
            (source / "scene.json").unlink()
        await rig.installed(source, **INTO)
        assert (rig.vam / "Custom" / "Mine" / "a.vap").exists()

    async def test_a_replaced_package_is_put_back_from_vam_mcps_folder(self, rig: Rig) -> None:
        # Saves/vam_mcp is the user's own content (what replace:true kept, exports, checkpoints):
        # installing from it is how the old file comes back, so it is not a private place.
        kept = rig.vam / "Saves" / "vam_mcp" / "replaced" / "20261201-000000-abc" / "C.D.1.var"
        await rig.installed(_write(kept, _package("old")))
        assert (rig.vam / "AddonPackages" / "C.D.1.var").exists()

    @pytest.mark.parametrize(
        "name",
        [
            "VaM/claude_mcp_backup",
            "VaM/claude_mcp2",
            "VaM/BepInEx/plugins",
            "state2",
            "local/vam-mcp-old",
            "operator/looks",
            "roaming/Claude/looks",
        ],
    )
    async def test_a_folder_beside_a_private_place(self, rig: Rig, name: str) -> None:
        _write(rig.tmp / name / "a.vap", "clean")
        await rig.installed(rig.tmp / name, **INTO)

    @pytest.mark.parametrize("name", ["grants2.zip", "hub.tomlx.zip", "grants.zip"])
    async def test_a_file_beside_a_private_file(self, rig: Rig, name: str) -> None:
        await rig.installed(_write(rig.tmp / "operator" / name, _preset("clean")), **INTO)

    async def test_a_folder_named_after_a_private_file(self, rig: Rig) -> None:
        folder = rig.tmp / "operator" / "hub.toml.looks"
        _write(folder / "a.vap", "clean")
        await rig.installed(folder, **INTO)
        await rig.installed(_share(folder), network=True, into="Custom/Again")

    async def test_a_hard_linked_file_of_the_users_own(self, rig: Rig) -> None:
        # A mod manager links one copy of a package into several places.
        kept = _write(rig.elsewhere / "store" / "C.D.1.var", _package("clean"))
        os.link(kept, rig.elsewhere / "C.D.1.var")
        await rig.installed(rig.elsewhere / "C.D.1.var")

    async def test_a_junction_to_the_users_own_folder(self, rig: Rig) -> None:
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        await rig.installed(_junction(rig.tmp / "j", rig.elsewhere / "nice"), **INTO)

    @pytest.mark.parametrize("make", [_junction, _symlink])
    async def test_a_folder_a_private_folder_only_links_to(
        self, rig: Rig, make: Callable[[Path, Path], Path]
    ) -> None:
        # The link is in the state folder; what it leads to is the user's own.
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        make(rig.tmp / "state" / "link", rig.elsewhere / "nice")
        await rig.installed(rig.elsewhere / "nice", **INTO)

    async def test_a_file_a_private_folder_only_links_to(self, rig: Rig) -> None:
        # A symlink in claude_mcp to the user's own preset: the preset is still theirs.
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        _symlink(rig.store / "linked.vap", rig.elsewhere / "nice" / "a.vap")
        await rig.installed(rig.elsewhere / "nice", **INTO)
        assert (rig.vam / "Custom" / "Mine" / "a.vap").read_text() == "clean"

    async def test_a_usb_drive(self, rig: Rig, drive: Callable[[Path], str]) -> None:
        _write(rig.elsewhere / "stick" / "nice" / "a.vap", "clean")
        await rig.installed(drive(rig.elsewhere / "stick") + "nice", **INTO)

    async def test_a_share_the_caller_allowed(self, rig: Rig) -> None:
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        await rig.installed(_share(rig.elsewhere / "nice"), network=True, **INTO)

    async def test_a_drive_with_no_file_identities(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        monkeypatch.setattr(private_files, "_identity", lambda _st: None)
        await rig.installed(rig.elsewhere / "nice", **INTO)

    def test_no_identity_is_never_a_match(self) -> None:
        # Two files on a drive that gives no file ids both read 0: not the same file.
        stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        assert private_files._identity(stat) is None

    async def test_nothing_private_exists_yet(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in ("local", "roaming", "state", "operator", "VaM/claude_mcp", "VaM/BepInEx"):
            (rig.tmp / name).rename(rig.tmp / f"gone-{name.replace('/', '-')}")
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        monkeypatch.delenv("APPDATA")
        monkeypatch.delenv("LOCALAPPDATA")
        monkeypatch.setenv("USERPROFILE", str(rig.tmp / "home"))
        await rig.installed(rig.elsewhere / "nice", **INTO)

    async def test_a_blank_config_setting_is_the_default_place(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Without the operator's own files, the state folder holds both: its neighbours stay free.
        monkeypatch.delenv("VAM_MCP_TRUST_FILE")
        monkeypatch.delenv("VAM_MCP_CONFIG")
        for path in (rig.tmp / "operator").iterdir():  # no token: the content check passes
            path.write_text("clean")
        await rig.installed(rig.tmp / "operator", **INTO)


# --- a live token anywhere ------------------------------------------------------------------------

STALE = "stale-token-9876543210"


def _deflated(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _cursor(token: str) -> str:
    """A Cursor-style mcp.json, as `vam-mcp configure --client-config` writes one."""
    entry = {"command": "vam-mcp", "env": {"VAM_MCP_TOKEN": token}}
    return json.dumps({"mcpServers": {"vam-mcp": entry}}, indent=2)


def _claude(token: str) -> str:
    """~/.claude.json after `claude mcp add --env VAM_MCP_TOKEN=... --scope user vam-mcp`."""
    entry = {"type": "stdio", "command": "vam-mcp", "env": {"VAM_MCP_TOKEN": token}}
    return json.dumps({"projects": {"C:/work": {"mcpServers": {"vam-mcp": entry}}}})


def _package_with(name: str, text: str) -> bytes:
    meta = json.dumps({"creatorName": "A", "packageName": "B"})
    return _deflated({"meta.json": meta, f"Custom/{name}": text})


def _source(rig: Rig, lane: str, text: str) -> tuple[Path, dict[str, Any]]:
    """A source of ``lane`` whose placed bytes hold ``text``, and the call's other arguments."""
    home = rig.elsewhere / "home"
    if lane == "folder-cursor":
        _write(home / ".cursor" / "mcp.json", text)
        return home, dict(INTO)
    if lane == "folder-claude":
        _write(home / ".claude.json", text)
        return home, dict(INTO)
    if lane == "archive":
        return _write(rig.elsewhere / "configs.zip", _deflated({"mcp.json": text})), dict(INTO)
    if lane == "var":
        return _write(rig.elsewhere / "A.B.2.var", _package_with("mcp.json", text)), {}
    if lane == "renamed":
        return _write(rig.elsewhere / "download.zip", _package_with("mcp.json", text)), {
            "version": 2
        }
    if lane == "archive-var":
        inner = _package_with(".claude.json", text)
        return _write(rig.elsewhere / "bundle.zip", _deflated({"C.D.1.var": inner})), {}
    raise AssertionError(lane)


LANES = ["folder-cursor", "folder-claude", "archive", "var", "renamed", "archive-var"]


class TestALiveTokenAnywhere:
    async def _refused(self, rig: Rig, reply: VamResponse, before: dict[str, bytes]) -> None:
        assert not reply.ok, f"installed: {reply.content}"
        assert rig.snapshot() == before, "something was written into the VaM folder"
        assert TOKEN not in f"{reply.error} {reply.content}" and TOKEN not in rig.log.text
        assert rig.sent() == [] and reply.category == ErrorCategory.BAD_REQUEST
        assert "link token" in str(reply.error), reply.error

    @pytest.mark.parametrize("lane", LANES)
    @pytest.mark.parametrize("shape", [_cursor, _claude], ids=["cursor", "claude"])
    async def test_is_refused_in_every_lane(
        self, rig: Rig, lane: str, shape: Callable[[str], str]
    ) -> None:
        rig.log.set_level(logging.DEBUG)
        source, args = _source(rig, lane, shape(TOKEN))
        if lane in ("var", "renamed", "archive", "archive-var"):
            assert TOKEN.encode() not in source.read_bytes()  # only found after decompression
        before = rig.snapshot()
        await self._refused(rig, await rig.call({"file": str(source), **args}), before)

    async def test_a_live_token_in_a_sound_is_refused(self, rig: Rig) -> None:
        rig.log.set_level(logging.DEBUG)
        source = _write(rig.elsewhere / "nice.wav", CLEAN_WAV + _claude(TOKEN).encode())
        before = rig.snapshot()
        await self._refused(rig, await rig.audio(str(source)), before)

    @pytest.mark.parametrize("lane", LANES)
    async def test_a_stale_token_is_installed(self, rig: Rig, lane: str) -> None:
        source, args = _source(rig, lane, _cursor(STALE))
        await rig.installed(source, **args)

    async def test_a_stale_token_in_a_sound_is_imported(self, rig: Rig) -> None:
        source = _write(rig.elsewhere / "nice.wav", CLEAN_WAV + _claude(STALE).encode())
        await rig.audio(str(source))
        assert (rig.vam / "Saves" / "vam_mcp" / "audio" / "nice.wav").exists()

    @pytest.mark.parametrize("where", ["carrier", "plugin config", "hub state", "environment"])
    async def test_each_live_token_is_known(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, where: str
    ) -> None:
        # Only one source holds the live token; the others hold another.
        other = "other-token-5555555555"
        keep = {
            "carrier": rig.store / "bridge_info.json",
            "plugin config": rig.vam / "BepInEx" / "config" / "vam.mcp.bridge.cfg",
            "hub state": rig.tmp / "state" / "hub-8760.json",
        }
        for name, path in keep.items():
            if name != where:
                path.write_text(path.read_text().replace(TOKEN, other))
        if where == "environment":
            monkeypatch.setenv("VAM_MCP_TOKEN", TOKEN)
        source, args = _source(rig, "folder-cursor", _cursor(TOKEN))
        before = rig.snapshot()
        await self._refused(rig, await rig.call({"file": str(source), **args}), before)

    async def test_the_default_state_folders_hub_too(self, rig: Rig) -> None:
        # A hub the user runs with no VAM_MCP_STATE_DIR keeps its attach token there.
        live = "default-hub-token-424242"
        state = {
            "pid": 1,
            "vam_port": 8761,
            "client_port": 1,
            "started": 0.0,
            "fingerprint": "",
            "version": "0.0.1",
            "attach": 1,
        }
        _write(
            rig.tmp / "local" / "vam-mcp" / "hub-8761.json", json.dumps({**state, "token": live})
        )
        source, args = _source(rig, "archive", _cursor(live))
        before = rig.snapshot()
        reply = await rig.call({"file": str(source), **args})
        await self._refused(rig, reply, before)
        assert live not in f"{reply.error} {reply.content}"

    async def test_a_token_across_two_reads(self, rig: Rig) -> None:
        pad = "x" * (private_files.SCAN_CHUNK - len(TOKEN) // 2)
        source, args = _source(rig, "archive", pad + TOKEN)
        before = rig.snapshot()
        await self._refused(rig, await rig.call({"file": str(source), **args}), before)

    async def test_a_token_written_as_utf16(self, rig: Rig) -> None:
        home = rig.elsewhere / "home"
        _write(home / "notes.txt", _cursor(TOKEN).encode("utf-16"))
        before = rig.snapshot()
        await self._refused(rig, await rig.call({"file": str(home), **INTO}), before)

    async def test_no_live_token_readable_means_no_content_check(self, rig: Rig) -> None:
        for path in (
            rig.store / "bridge_info.json",
            rig.vam / "BepInEx" / "config" / "vam.mcp.bridge.cfg",
            rig.tmp / "state" / "hub-8760.json",
        ):
            path.unlink()
        # The path checks still apply.
        await rig.refused(rig.store, names="claude_mcp", **INTO)
        source, args = _source(rig, "folder-cursor", _cursor(TOKEN))
        await rig.installed(source, **args)

    async def test_a_short_pinned_token_is_not_searched_for(self, rig: Rig) -> None:
        short = "pin-12345"  # fewer than MIN_TOKEN_CHARS: it would match ordinary text
        for path in (rig.store / "bridge_info.json", rig.tmp / "state" / "hub-8760.json"):
            path.unlink()
        cfg = rig.vam / "BepInEx" / "config" / "vam.mcp.bridge.cfg"
        cfg.write_text(f"[bridge]\ntoken = {short}\n")
        source, args = _source(rig, "folder-cursor", _cursor(short))
        await rig.installed(source, **args)


# --- a package the scan cannot read, or that unpacks too far --------------------------------------


def _patched(raw: bytes, name: str, local_at: int, central_at: int, fmt: str, value: int) -> bytes:
    """``raw`` with one field of ``name``'s local and central zip headers set to ``value``."""
    data, encoded = bytearray(raw), name.encode()
    for sig, at, name_len_at, name_at in (
        (b"PK\x03\x04", local_at, 26, 30),
        (b"PK\x01\x02", central_at, 28, 46),
    ):
        pos = 0
        while (i := data.find(sig, pos)) >= 0:
            n = struct.unpack_from("<H", data, i + name_len_at)[0]
            if bytes(data[i + name_at : i + name_at + n]) == encoded:
                if fmt == "<H|":
                    old = struct.unpack_from("<H", data, i + at)[0]
                    struct.pack_into("<H", data, i + at, old | value)
                else:
                    struct.pack_into(fmt, data, i + at, value)
            pos = i + 4
    return bytes(data)


MEMBER = "Custom/x.bin"


def _broken(how: str) -> bytes:
    """A .var whose meta.json reads but whose other file the scan cannot: Deflate64 (Python has
    no decoder), encrypted, a stored file whose bytes do not match their CRC, or a broken zlib or
    LZMA stream."""
    meta = json.dumps({"creatorName": "A", "packageName": "B"})
    method = {"zlib": zipfile.ZIP_DEFLATED, "lzma": zipfile.ZIP_LZMA}.get(how, zipfile.ZIP_STORED)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("meta.json", meta)
        zf.writestr(MEMBER, "clean " * 50, compress_type=method)
    raw = buf.getvalue()
    if how in ("zlib", "lzma"):
        # Garbage where the member's compressed bytes start (zlib.error) or run (LZMAError).
        local = b"PK" + bytes([3, 4])
        at = raw.find(local, raw.find(local) + 4)
        name_len, extra_len = struct.unpack_from("<HH", raw, at + 26)
        start = at + 30 + name_len + extra_len + (0 if how == "zlib" else 8)
        return raw[:start] + bytes([255] * 4) + raw[start + 4 :]
    if how == "deflate64":
        return _patched(raw, MEMBER, 8, 10, "<H", 9)
    if how == "encrypted":
        return _patched(raw, MEMBER, 6, 8, "<H|", 1)
    at = raw.find(b"clean clean")
    return raw[:at] + b"X" + raw[at + 1 :]  # bad CRC


def _broken_source(rig: Rig, lane: str, how: str) -> tuple[Path, dict[str, Any]]:
    package = _broken(how)
    if lane == "var":
        return _write(rig.elsewhere / "A.B.3.var", package), {}
    if lane == "renamed":
        return _write(rig.elsewhere / "download.zip", package), {"version": 3}
    if lane == "archive-var":
        return _write(rig.elsewhere / "bundle.zip", _deflated({"A.B.3.var": package})), {}
    # A loose archive whose Custom/ file is the unreadable one.
    raw = package.replace(b"meta.json", b"Saves/x.t")
    return _write(rig.elsewhere / "loose.zip", raw), {}


class TestAPackageTheScanCannotRead:
    @pytest.mark.parametrize("how", ["deflate64", "encrypted", "bad-crc", "zlib", "lzma"])
    @pytest.mark.parametrize("lane", ["var", "renamed", "archive-var", "archive"])
    async def test_is_a_clean_refusal(self, rig: Rig, lane: str, how: str) -> None:
        source, args = _broken_source(rig, lane, how)
        before = rig.snapshot()
        reply = await rig.call({"file": str(source), **args})
        assert not reply.ok and reply.category == ErrorCategory.BAD_REQUEST.value, reply.error
        assert "could not be read" in str(reply.error), reply.error
        assert rig.snapshot() == before and rig.sent() == []

    @pytest.mark.parametrize("lane", ["var", "archive-var"])
    async def test_one_that_unpacks_too_far_is_refused_before_it_is_unpacked(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str
    ) -> None:
        monkeypatch.setattr(private_files, "MAX_UNPACKED_BYTES", 50_000)
        package = _package_with("big.bin", "0" * 100_000)
        source = (
            _write(rig.elsewhere / "A.B.4.var", package)
            if lane == "var"
            else _write(rig.elsewhere / "bundle.zip", _deflated({"A.B.4.var": package}))
        )
        opened: list[str] = []
        real_open = zipfile.ZipFile.open

        def tracking(self: zipfile.ZipFile, name: Any, *a: Any, **k: Any) -> Any:
            opened.append(getattr(name, "filename", name))
            return real_open(self, name, *a, **k)

        monkeypatch.setattr(zipfile.ZipFile, "open", tracking)
        before = rig.snapshot()
        reply = await rig.call({"file": str(source)})
        assert not reply.ok and reply.category == ErrorCategory.BAD_REQUEST.value, reply.error
        assert "unpack" in str(reply.error) and rig.snapshot() == before
        assert "Custom/big.bin" not in opened  # refused from the index, before decompressing

    async def test_a_file_that_grew_after_it_was_listed_is_not_read_past_its_size(
        self, rig: Rig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder = rig.elsewhere / "nice"
        grows = _write(folder / "a.vap", "clean")
        real = legacy_install.place

        def place(*args: Any, **kwargs: Any) -> Any:
            grows.write_text("clean" + "x" * 10_000)
            return real(*args, **kwargs)

        monkeypatch.setattr(legacy_install, "place", place)
        before = rig.snapshot()
        reply = await rig.call({"file": str(folder), **INTO})
        assert not reply.ok and "could not be read" in str(reply.error), reply.error
        assert rig.snapshot() == before


# --- a private file that is itself a link ---------------------------------------------------------


class TestANamedPrivateFileThatIsALink:
    async def test_protects_what_it_leads_to(self, rig: Rig) -> None:
        dot = rig.elsewhere / "dotfiles"
        target = _write(dot / "trust.json", "grants")
        grants = rig.tmp / "operator" / "grants.json"
        grants.unlink()
        _symlink(grants, target)
        await rig.refused(dot, names="trust file", **INTO)

    async def test_a_link_in_a_private_folder_does_not(self, rig: Rig) -> None:
        _write(rig.elsewhere / "nice" / "a.vap", "clean")
        _symlink(rig.tmp / "state" / "linked.vap", rig.elsewhere / "nice" / "a.vap")
        await rig.installed(rig.elsewhere / "nice", **INTO)
