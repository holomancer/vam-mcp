# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Task 13 item 2: `vam_core_audio_import` brings a sound file into VaM so a scene can use it.

The hub copies the user's file into the write scope (Saves/vam_mcp/audio/), never over a different
file, then asks the bridge to put it in the scene's clip library (`audio_import {path}`). Every
refusal happens before anything is written or sent.
"""

from __future__ import annotations

import _winapi
from pathlib import Path
from typing import Any

import pytest

import vam_mcp.audio_import as audio_import
from vam_mcp.audio_import import (
    AudioClashError,
    AudioImportError,
    place_audio_file,
)
from vam_mcp.core_tools import CoreDispatcher, CoreToolError
from vam_mcp.errors import D011Category
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope, is_link
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
OGG = b"OggS\x00\x02" + b"\x00" * 32
MP3_ID3 = b"ID3\x04\x00\x00" + b"\x00" * 32
MP3_SYNC = b"\xff\xfb\x90\x64" + b"\x00" * 32


def _vam(tmp_path: Path) -> Path:
    vam = tmp_path / "VaM"
    for sub in ("Custom", "Saves", "AddonPackages"):
        (vam / sub).mkdir(parents=True, exist_ok=True)
    return vam


def _source(tmp_path: Path, name: str, data: bytes) -> Path:
    src = tmp_path / "incoming" / name
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(data)
    return src


def _audio_dir(vam: Path) -> Path:
    return vam / "Saves" / "vam_mcp" / "audio"


# --- placement ------------------------------------------------------------------------------------


def test_a_wav_is_copied_into_the_write_scope_and_the_original_stays(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    src = _source(tmp_path, "moan_01.wav", WAV)
    placed = place_audio_file(src, scope=WriteScope(vam))
    assert placed.path == "Saves/vam_mcp/audio/moan_01.wav"
    assert placed.already is False and placed.size == len(WAV)
    assert (_audio_dir(vam) / "moan_01.wav").read_bytes() == WAV
    assert src.read_bytes() == WAV


@pytest.mark.parametrize(
    ("name", "data"),
    [("a.ogg", OGG), ("b.mp3", MP3_ID3), ("c.mp3", MP3_SYNC), ("D.WAV", WAV)],
)
def test_every_sound_kind_VaM_plays_is_accepted(tmp_path: Path, name: str, data: bytes) -> None:
    placed = place_audio_file(_source(tmp_path, name, data), scope=WriteScope(_vam(tmp_path)))
    # The extension is lower-cased in the copy (review M-9).
    assert placed.path.endswith("/" + Path(name).stem + Path(name).suffix.lower())


def test_the_same_file_again_writes_nothing(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    src = _source(tmp_path, "moan_01.wav", WAV)
    place_audio_file(src, scope=WriteScope(vam))
    again = place_audio_file(src, scope=WriteScope(vam))
    assert again.already is True and again.path == "Saves/vam_mcp/audio/moan_01.wav"


def test_a_DIFFERENT_file_of_the_same_name_is_refused_and_the_old_one_kept(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    other = _source(tmp_path / "other", "moan_01.wav", WAV + b"\x01")
    with pytest.raises(AudioClashError, match="moan_01.wav"):
        place_audio_file(other, scope=WriteScope(vam))
    assert (_audio_dir(vam) / "moan_01.wav").read_bytes() == WAV


@pytest.mark.parametrize(
    "raw",
    ["moan.wav", "incoming\\moan.wav", "\\\\server\\share\\moan.wav", "//server/share/moan.wav"],
)
def test_a_relative_or_network_path_is_refused_before_anything_is_read(
    tmp_path: Path, raw: str
) -> None:
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError):
        place_audio_file(Path(raw), scope=WriteScope(vam))
    assert not _audio_dir(vam).exists()


@pytest.mark.parametrize("name", ["notes.txt", "moan.wav.exe", "moan", "moan.flac"])
def test_only_wav_mp3_and_ogg_are_taken(tmp_path: Path, name: str) -> None:
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError, match=r"\.wav, \.mp3 or \.ogg"):
        place_audio_file(_source(tmp_path, name, WAV), scope=WriteScope(vam))
    assert not _audio_dir(vam).exists()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("moan.wav", b"this is not a sound file at all, just text...."),
        ("moan.wav", OGG),  # an ogg wearing a .wav name
        ("moan.ogg", WAV),
        ("moan.mp3", b"\x00\x00\x00\x00" + b"\x00" * 32),
        ("moan.wav", b""),
    ],
)
def test_a_file_whose_bytes_are_not_that_kind_of_sound_is_refused(
    tmp_path: Path, name: str, data: bytes
) -> None:
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError, match="not a"):
        place_audio_file(_source(tmp_path, name, data), scope=WriteScope(vam))
    assert not (_audio_dir(vam) / name).exists()


def test_a_file_over_the_size_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audio_import, "MAX_AUDIO_BYTES", 16)
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError, match="limit"):
        place_audio_file(_source(tmp_path, "moan.wav", WAV), scope=WriteScope(vam))
    assert not (_audio_dir(vam) / "moan.wav").exists()


def test_a_folder_and_a_missing_file_are_refused(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    folder = tmp_path / "incoming" / "pack.wav"
    folder.mkdir(parents=True)
    with pytest.raises(AudioImportError, match="folder"):
        place_audio_file(folder, scope=WriteScope(vam))
    with pytest.raises(FileNotFoundError):
        place_audio_file(tmp_path / "incoming" / "gone.wav", scope=WriteScope(vam))


def test_a_name_Windows_opens_as_a_DEVICE_is_refused_by_the_write_scope(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError):
        place_audio_file(_source(tmp_path, "CON.wav", WAV), scope=WriteScope(vam))


# --- the tool, through the dispatcher -------------------------------------------------------------

BRIDGE_OK = {
    "uid": "moan_01.wav",
    "displayName": "moan_01.wav",
    "category": "web",
    "path": "Saves/vam_mcp/audio/moan_01.wav",
    "ready": "true",
    "already": "false",
    "seconds": "0.4",
}


def _dispatcher(
    vam: Path | None, registry: Any = None
) -> tuple[CoreDispatcher, MockVamTransport, SerialOpQueue]:
    queue = SerialOpQueue()
    queue.start()
    transport = MockVamTransport()
    transport.set_response("audio_import", BRIDGE_OK)
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        write_scope=WriteScope(vam) if vam is not None else None,
        registry=registry,
    )
    return disp, transport, queue


async def _import(disp: CoreDispatcher, args: dict[str, Any]) -> VamResponse:
    return await disp.audio_import("p", "c", args)


def _frames(transport: MockVamTransport) -> list[tuple[str, dict[str, Any]]]:
    return [f for f in transport.sent_frames if f[0] == "audio_import"]


@pytest.mark.asyncio
async def test_the_tool_copies_then_asks_the_bridge_with_the_Saves_path(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    src = _source(tmp_path, "moan_01.wav", WAV)
    disp, transport, queue = _dispatcher(vam)
    try:
        res = await _import(disp, {"file": str(src)})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert _frames(transport) == [("audio_import", {"path": "Saves/vam_mcp/audio/moan_01.wav"})]
    assert isinstance(res.content, dict)
    assert res.content["uid"] == "moan_01.wav" and res.content["copied"] is True
    assert res.content["file"] == str(src)
    assert (_audio_dir(vam) / "moan_01.wav").read_bytes() == WAV


@pytest.mark.asyncio
async def test_a_second_import_of_the_same_file_says_it_did_not_copy(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    src = _source(tmp_path, "moan_01.wav", WAV)
    disp, transport, queue = _dispatcher(vam)
    try:
        await _import(disp, {"file": str(src)})
        res = await _import(disp, {"file": str(src)})
    finally:
        await queue.aclose()
    assert res.ok and isinstance(res.content, dict) and res.content["copied"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "data", "category"),
    [
        ("notes.txt", b"hello", D011Category.BAD_REQUEST),
        ("moan.wav", b"plain text, not a sound", D011Category.BAD_REQUEST),
    ],
)
async def test_a_refused_file_never_reaches_the_bridge(
    tmp_path: Path, name: str, data: bytes, category: D011Category
) -> None:
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, name, data))})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == category.value
    assert _frames(transport) == []


@pytest.mark.asyncio
async def test_a_name_clash_is_a_precondition_failure_and_nothing_is_sent(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)
    try:
        await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
        other = _source(tmp_path / "other", "moan_01.wav", WAV + b"\x01")
        res = await _import(disp, {"file": str(other)})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.PRECONDITION_FAILED.value
    assert len(_frames(transport)) == 1  # only the first import


@pytest.mark.asyncio
async def test_a_missing_file_is_not_found(tmp_path: Path) -> None:
    disp, transport, queue = _dispatcher(_vam(tmp_path))
    try:
        res = await _import(disp, {"file": str(tmp_path / "gone.wav")})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.NOT_FOUND.value
    assert _frames(transport) == []


@pytest.mark.asyncio
async def test_the_bridges_refusal_comes_back_as_it_is(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)
    transport.set_response("audio_import", None, ok=False)
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert not res.ok
    # The copy stays: it is a valid file in the write scope, and a retry reuses it.
    assert (_audio_dir(vam) / "moan_01.wav").exists()


@pytest.mark.asyncio
async def test_no_known_VaM_install_is_refused_rather_than_guessed(tmp_path: Path) -> None:
    disp, transport, queue = _dispatcher(None)
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert _frames(transport) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{}, {"file": ""}, {"file": "C:\\x.wav", "path": "Saves/x.wav"}])
async def test_a_call_without_exactly_a_file_is_a_caller_error(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    disp, transport, queue = _dispatcher(_vam(tmp_path))
    try:
        with pytest.raises(CoreToolError):
            await _import(disp, args)
    finally:
        await queue.aclose()
    assert _frames(transport) == []


# --- the published tool, through the real server --------------------------------------------------


def test_the_tool_is_published_as_a_write_that_takes_a_file() -> None:
    from vam_mcp.models import PermissionClass
    from vam_mcp.router import hub_tool_definitions

    tool = {d.name: d for d in hub_tool_definitions()}["vam_core_audio_import"]
    assert tool.permission == PermissionClass.MUTATE
    assert tool.input_schema["required"] == ["file"]
    assert tool.input_schema.get("additionalProperties") is False


@pytest.mark.asyncio
async def test_a_call_through_the_server_reaches_the_bridge(tmp_path: Path) -> None:
    from vam_mcp.models import ProviderKind
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.server import build_gated_server
    from vam_mcp.testing.mcp_connect import connect

    vam = _vam(tmp_path)
    src = _source(tmp_path, "moan_01.wav", WAV)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    disp, transport, queue = _dispatcher(vam, registry)
    server = build_gated_server(HubRouter(disp, registry), principal="p", client_id="c")
    try:
        async with connect(server) as client:
            res = await client.call_tool("vam_core_audio_import", {"file": str(src)})
    finally:
        await queue.aclose()
    assert res.is_error is False, res.content
    assert _frames(transport) == [("audio_import", {"path": "Saves/vam_mcp/audio/moan_01.wav"})]
    assert res.structured_content["ready"] is True  # typed by the published output schema


# --- sweep audio-import-hub: the survivors' tests ---------------------------------------------


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("moan.wav", b"RIFF\x24\x00\x00\x00AVI LIST" + bytes(32)),  # RIFF, but a video
        ("moan.mp3", b"\xff\x00\x00\x00" + bytes(32)),  # 0xFF without the frame sync bits
    ],
)
def test_a_near_miss_header_is_still_refused(tmp_path: Path, name: str, data: bytes) -> None:
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError, match="not a"):
        place_audio_file(_source(tmp_path, name, data), scope=WriteScope(vam))


def test_an_audio_folder_that_is_a_junction_out_of_Saves_is_refused(tmp_path: Path) -> None:
    # The write scope resolves the destination: a junction an ordinary user can build (no
    # privilege needed) must not carry the copy out of Saves/.
    vam = _vam(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (vam / "Saves" / "vam_mcp").mkdir()
    _winapi.CreateJunction(str(outside), str(_audio_dir(vam)))
    with pytest.raises(AudioImportError, match="cannot be written"):
        place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    assert list(outside.iterdir()) == []


@pytest.mark.asyncio
async def test_the_bridge_op_is_authorized_as_a_WRITE(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp.models import PermissionClass

    seen: list[PermissionClass] = []
    real = CoreDispatcher._authorize_op

    def spy(self: Any, principal: str, **kw: Any) -> Any:
        seen.append(kw["declared"])
        return real(self, principal, **kw)

    monkeypatch.setattr(CoreDispatcher, "_authorize_op", spy)
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert res.ok and seen == [PermissionClass.MUTATE]


# --- review of item 2 -----------------------------------------------------------------------------


def test_a_stale_part_file_is_neither_used_nor_deleted(tmp_path: Path) -> None:
    # I-2: the temp name is the call's own; a leftover .part from anyone else is not ours.
    vam = _vam(tmp_path)
    _audio_dir(vam).mkdir(parents=True)
    stale = _audio_dir(vam) / "moan_01.wav.part"
    stale.write_bytes(b"someone else's")
    placed = place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    assert placed.already is False
    assert stale.read_bytes() == b"someone else's"
    assert (_audio_dir(vam) / "moan_01.wav").read_bytes() == WAV


def test_losing_a_race_for_the_name_is_a_clash_and_deletes_only_our_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # I-2: another import placed a different file of this name between our check and our move.
    vam = _vam(tmp_path)
    _audio_dir(vam).mkdir(parents=True)
    theirs = _audio_dir(vam) / ".moan_01.wav.theirs.part"
    theirs.write_bytes(b"in flight")
    real_move = audio_import._move_no_replace

    def other_wins(tmp: Path, target: Path) -> None:
        target.write_bytes(b"the other file")
        real_move(tmp, target)

    monkeypatch.setattr(audio_import, "_move_no_replace", other_wins)
    with pytest.raises(AudioClashError, match="appeared"):
        place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    left = sorted(p.name for p in _audio_dir(vam).iterdir())
    assert left == [".moan_01.wav.theirs.part", "moan_01.wav"]
    assert (_audio_dir(vam) / "moan_01.wav").read_bytes() == b"the other file"


def test_a_utf16_text_file_named_mp3_is_refused(tmp_path: Path) -> None:
    # M-2: FF FE (a UTF-16 byte-order mark) passed the old one-byte frame-sync test.
    with pytest.raises(AudioImportError, match="not a"):
        place_audio_file(
            _source(tmp_path, "notes.mp3", "hello".encode("utf-16")),
            scope=WriteScope(_vam(tmp_path)),
        )


@pytest.mark.parametrize("name", ["moan #1.wav", "moan%20.wav"])
def test_a_name_a_url_would_cut_short_is_refused(tmp_path: Path, name: str) -> None:
    # M-10: VaM loads the clip through a file:// URL; '#' and '%' change what it names ('?' cannot
    # be in a Windows file name at all).
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError, match="URL"):
        place_audio_file(_source(tmp_path, name, WAV), scope=WriteScope(vam))


def test_an_uppercase_extension_is_lowered_in_the_copy(tmp_path: Path) -> None:
    # M-9: VaM's loader tests the extension case-sensitively.
    vam = _vam(tmp_path)
    placed = place_audio_file(_source(tmp_path, "Moan.WAV", WAV), scope=WriteScope(vam))
    assert placed.path == "Saves/vam_mcp/audio/Moan.wav"
    assert (_audio_dir(vam) / "Moan.wav").read_bytes() == WAV


def test_an_audio_folder_that_is_a_link_INSIDE_Saves_is_refused_too(tmp_path: Path) -> None:
    # M-1: an in-scope link passes the write scope, and the copy would land somewhere other than
    # the path reported. Links are refused outright.
    vam = _vam(tmp_path)
    elsewhere = vam / "Saves" / "elsewhere"
    elsewhere.mkdir()
    (vam / "Saves" / "vam_mcp").mkdir()
    _winapi.CreateJunction(str(elsewhere), str(_audio_dir(vam)))
    with pytest.raises(AudioImportError, match="link"):
        place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    assert list(elsewhere.iterdir()) == []


def test_a_link_made_AFTER_the_first_check_is_refused_by_the_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # G-053 (c): the folders did not exist at the first check, so only the check after the mkdir
    # sees a junction someone made meanwhile; without it the copy lands through the junction.
    vam = _vam(tmp_path)
    elsewhere = vam / "Saves" / "elsewhere"
    elsewhere.mkdir()
    real_read = audio_import._read_source

    def read_then_link(source: Path, private: Any) -> bytes:
        _winapi.CreateJunction(str(elsewhere), str(vam / "Saves" / "vam_mcp"))
        return real_read(source, private)

    monkeypatch.setattr(audio_import, "_read_source", read_then_link)
    with pytest.raises(AudioImportError, match="link"):
        place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    assert not (elsewhere / "audio" / "moan_01.wav").exists()


def test_a_folder_at_the_copy_name_is_a_write_failure(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    (_audio_dir(vam) / "moan_01.wav").mkdir(parents=True)
    with pytest.raises(audio_import.AudioWriteError):
        place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))


@pytest.mark.asyncio
async def test_a_disk_failure_is_an_internal_error_not_the_callers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(path: Path, data: bytes) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(audio_import, "_write_new_file", full)
    disp, transport, queue = _dispatcher(_vam(tmp_path))
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.INTERNAL.value
    assert _frames(transport) == []


@pytest.mark.asyncio
async def test_nothing_is_written_while_the_human_STOP_is_on(tmp_path: Path) -> None:
    # I-3: the copy happens inside the queued work, so a stop refuses it before any write.
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)
    queue.hard_stop()
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.HARD_STOP_ACTIVE.value
    assert not _audio_dir(vam).exists()
    assert _frames(transport) == []


@pytest.mark.asyncio
async def test_a_name_taken_in_the_library_removes_the_fresh_copy(tmp_path: Path) -> None:
    # M-7: the bridge refused (another file holds that clip name in the scene); the copy we just
    # made would otherwise sit there for good, blocking the name.
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)

    async def taken(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(
            ok=False, category=D011Category.PRECONDITION_FAILED.value, error="name taken"
        )

    transport.on_call("audio_import", taken)
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.PRECONDITION_FAILED.value
    assert isinstance(res.content, dict)
    assert res.content["path"] == "Saves/vam_mcp/audio/moan_01.wav"
    assert res.content["copied"] is True and res.content["copyRemoved"] is True
    assert not (_audio_dir(vam) / "moan_01.wav").exists()


@pytest.mark.asyncio
async def test_another_bridge_failure_keeps_the_copy_and_says_where_it_is(tmp_path: Path) -> None:
    vam = _vam(tmp_path)
    disp, transport, queue = _dispatcher(vam)

    async def broken(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=False, category=D011Category.PROVIDER_ERROR.value, error="no decode")

    transport.on_call("audio_import", broken)
    try:
        res = await _import(disp, {"file": str(_source(tmp_path, "moan_01.wav", WAV))})
    finally:
        await queue.aclose()
    assert not res.ok and isinstance(res.content, dict)
    assert res.content["path"] == "Saves/vam_mcp/audio/moan_01.wav"
    assert res.content["copied"] is True and res.content["copyRemoved"] is False
    assert (_audio_dir(vam) / "moan_01.wav").exists()


# --- sweep of the review fixes: the survivors' tests ------------------------------------------


def test_a_different_file_of_the_SAME_SIZE_is_still_a_clash(tmp_path: Path) -> None:
    # The size check short-cuts only a mismatch; equal sizes must still compare the bytes.
    vam = _vam(tmp_path)
    place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    same_size = WAV[:-1] + b"\x01"
    with pytest.raises(AudioClashError):
        place_audio_file(
            _source(tmp_path / "other", "moan_01.wav", same_size), scope=WriteScope(vam)
        )
    assert (_audio_dir(vam) / "moan_01.wav").read_bytes() == WAV


def test_a_temp_name_already_taken_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only a temp file THIS call created is ever deleted, even if its name was somehow taken.
    import uuid

    class Fixed:
        hex = "f" * 32

    monkeypatch.setattr(uuid, "uuid4", lambda: Fixed())
    vam = _vam(tmp_path)
    _audio_dir(vam).mkdir(parents=True)
    taken = _audio_dir(vam) / f".moan_01.wav.{'f' * 32}.part"
    taken.write_bytes(b"not ours")
    with pytest.raises(AudioClashError):
        place_audio_file(_source(tmp_path, "moan_01.wav", WAV), scope=WriteScope(vam))
    assert taken.read_bytes() == b"not ours"
    assert not (_audio_dir(vam) / "moan_01.wav").exists()


def test_audio_import_keeps_refusing_a_share(tmp_path: Path) -> None:
    # Refusal audit phase 5 (#27 KEPT, review C1): audio_import is not client-gated, so a share
    # stays refused; the refusal points at copying the file.
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError, match="copy it to this computer") as caught:
        place_audio_file(Path(r"\\nas\music\x.mp3"), scope=WriteScope(vam))
    assert "network: true" not in str(caught.value)  # this tool has no such argument


def test_a_mapped_share_refusal_from_audio_import_does_not_offer_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The mapped-drive / link refusal is worded for the tool that has no network argument too.
    import vam_mcp.hub_install as hi

    monkeypatch.setattr(hi, "_remote_reason", lambda text: "network drive")
    vam = _vam(tmp_path)
    with pytest.raises(AudioImportError) as caught:
        place_audio_file(tmp_path / "x.wav", scope=WriteScope(vam))
    assert "network: true" not in str(caught.value) and "copy it" in str(caught.value)


def test_a_sound_under_a_short_named_folder_is_imported(tmp_path: Path) -> None:
    # CI 2026-12-01: %TEMP% on the runner is C:\Users\RUNNER~1\..., and any user whose Windows
    # name is over 8 characters has one like it. Nothing was sent to VaM for a file there.
    vam = _vam(tmp_path)
    src = tmp_path / "RUNNER~1" / "moan_01.wav"
    src.parent.mkdir()
    src.write_bytes(WAV)
    assert place_audio_file(src, scope=WriteScope(vam)).path == "Saves/vam_mcp/audio/moan_01.wav"


# --- review of #301, Minor 1: is_link raises where is_symlink() answered False -------------------

_BAD_NAMES = [
    "a*b.wav",
    "a|b.wav",
    "a<b.wav",
    'a"b.wav',
    "a\tb.wav",
    "a\0b.wav",
    "x" * 300 + ".wav",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _BAD_NAMES, ids=lambda n: ascii(n[:8]))
async def test_a_name_Windows_rejects_is_a_bad_request(tmp_path: Path, name: str) -> None:
    # It was INTERNAL "could not read <the user's file>": the DESTINATION check had raised, and
    # only once the audio folder exists (before that, the missing folder answers first).
    vam = _vam(tmp_path)
    _audio_dir(vam).mkdir(parents=True)
    disp, transport, queue = _dispatcher(vam)
    try:
        res = await _import(disp, {"file": str(tmp_path / "incoming") + "\\" + name})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.BAD_REQUEST.value, res.error
    assert "name" in str(res.error) and "could not" not in str(res.error)
    assert _frames(transport) == [] and list(_audio_dir(vam).iterdir()) == []


@pytest.mark.parametrize("length", [255, 256])
def test_the_name_length_limit_is_Windows_own(tmp_path: Path, length: int) -> None:
    # 255 passes the name check and is then simply not there; 256 is refused for its name.
    vam = _vam(tmp_path)
    name = "x" * (length - 4) + ".wav"
    expected = FileNotFoundError if length == 255 else AudioImportError
    with pytest.raises(expected):
        place_audio_file(tmp_path / name, scope=WriteScope(vam))


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["vam_mcp", "audio", "moan_01.wav"])
async def test_a_destination_that_cannot_be_checked_is_named_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    # Fail CLOSED, and name the folder that failed: the user's own file was never the trouble.
    real = is_link

    def denied(path: Path) -> bool:
        if path.name == which:
            raise PermissionError(13, "Access is denied")
        return real(path)

    monkeypatch.setattr(audio_import, "is_link", denied)
    vam = _vam(tmp_path)
    src = _source(tmp_path, "moan_01.wav", WAV)
    disp, transport, queue = _dispatcher(vam)
    try:
        res = await _import(disp, {"file": str(src)})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.INTERNAL.value
    said = {"vam_mcp": "Saves/vam_mcp", "audio": "Saves/vam_mcp/audio"}.get(
        which, "Saves/vam_mcp/audio/moan_01.wav"
    )
    assert f"could not check {said}:" in str(res.error)
    assert str(src) not in str(res.error)
    assert _frames(transport) == [] and not (vam / "Saves" / "vam_mcp").exists()
