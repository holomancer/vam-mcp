# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-084: read the last run's VaM log files with VaM closed (or crashed), read-only.

Every test builds a FAKE VaM root and a FAKE LocalLow folder under tmp_path. The crafted lines copy
the SHAPE of lines seen in real logs on the owner's PC (Unity 2018.1.9f2's native crash block,
Unity's managed exception lines, BepInEx's disk-log levels), with neutral placeholder names.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from vam_mcp import vam_logs

# --- crafted lines: the shape of real ones, neutral names ---

CRASH_BLOCK = [
    "Crash!!!",
    "SymInit: Symbol-SearchPath: '.;C:\\VaM;C:\\WINDOWS;', symOptions: 530, UserName: 'someone'",
    "OS-Version: 10.0.0",
    "C:\\VaM\\VaM.exe:VaM.exe (00007FF6D4550000), size: 671744 (result: 0), SymType: '-exported-'",
    "",
    "========== OUTPUTTING STACK TRACE ==================",
    "",
    "0x00007FFCFE6E3443 (mono) mono_unity_liveness_calculation_end",
    "0x000001888C0883EA (Mono JIT Code) Example.Plugin:Update ()",
    "",
    "========== END OF STACKTRACE ===========",
    "",
    "A crash has been intercepted by the crash handler. For call stack and other details, see the "
    "latest crash report generated in:",
    " * C:/Users/someone/AppData/Local/Temp/MeshedVR/VaM/Crashes",
]
EXCEPTION_LINES = [
    "NullReferenceException: Object reference not set to an instance of an object",
    "  at Example.ScenePlugin.Start () [0x00000] in <filename unknown>:0 ",
    "IOException: Sharing violation on path C:\\VaM\\Saves\\example.json",
]
BEPINEX_ERROR = "[Error  :ExamplePlugin] op 'ping' threw: System.NullReferenceException"
BEPINEX_FATAL = "[Fatal  :   BepInEx] Example fatal line"
ORDINARY = [
    "[Info   :   BepInEx] Loading [Example 1.0.0]",
    "Refresh Handlers took 911.8 ms",
    "[Warning:       VPB] example warning line",
]


def _write(path: Path, lines: list[str], *, crlf: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sep = "\r\n" if crlf else "\n"
    path.write_bytes((sep.join(lines) + sep).encode("utf-8"))
    return path


def _set_mtime(path: Path, epoch: float) -> None:
    os.utime(path, (epoch, epoch))


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    """A fake VaM root (with app.info naming MeshedVR / VaM, as the real one does) and LocalLow."""
    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM_Data" / "app.info").write_bytes(b"MeshedVR\nVaM")
    local_low = tmp_path / "LocalLow"
    local_low.mkdir()
    return root, local_low


def _launch(root: Path) -> Path:
    return root / "logs" / "vam_mcp_launch.log"


def _bepinex(root: Path) -> Path:
    return root / "BepInEx" / "LogOutput.log"


def _player(local_low: Path, name: str = "output_log.txt") -> Path:
    return local_low / "MeshedVR" / "VaM" / name


def _file(out: dict[str, Any], source: str) -> dict[str, Any]:
    found: list[dict[str, Any]] = [f for f in out["files"] if f["source"] == source]
    assert len(found) == 1, (source, [f["source"] for f in out["files"]])
    return found[0]


# --- the bounds, pinned as literals (never asserted against the constant under test) ---


def test_the_bounds_are_pinned() -> None:
    assert vam_logs.DEFAULT_LINES == 50
    assert vam_logs.MAX_LINES == 500
    assert vam_logs.TAIL_BYTES == 1024 * 1024
    assert vam_logs.MAX_MARKERS == 50


# --- sources and attribution ---


def test_every_source_is_read_and_each_line_is_attributed_to_its_file(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    _write(_launch(root), ["launch line"])
    _write(root / "logs" / "vam_mcp_launch.log.prev", ["previous launch line"])
    _write(_bepinex(root), ["bepinex line"])
    _write(_player(local_low), ["player line"])
    out = vam_logs.read_logs(root, local_low)
    sources = [f["source"] for f in out["files"]]
    # The order of relevance: vam_process's -logFile, its copy kept at the next launch, BepInEx,
    # then Unity's player log for a VaM the user launched.
    assert sources == ["launch", "launchPrevious", "bepinex", "unityPlayer"]
    expected = {
        "launch": "launch line",
        "launchPrevious": "previous launch line",
        "bepinex": "bepinex line",
        "unityPlayer": "player line",
    }
    for f in out["files"]:
        assert [ln["text"] for ln in f["lines"]] == [expected[f["source"]]]
    assert _file(out, "launch")["path"] == str(_launch(root))
    assert _file(out, "unityPlayer")["path"] == str(_player(local_low))


def test_each_file_reports_its_path_size_and_utc_mtime_and_the_newest_is_named(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    launch = _write(_launch(root), ["a", "b"])
    bep = _write(_bepinex(root), ["c"])
    player = _write(_player(local_low), ["d"])
    _set_mtime(launch, 1_800_000_000)  # 2027-01-15T08:00:00Z
    _set_mtime(bep, 1_800_000_100)
    _set_mtime(player, 1_700_000_000)  # an older, stale player log
    out = vam_logs.read_logs(root, local_low)
    f = _file(out, "launch")
    assert f["sizeBytes"] == launch.stat().st_size == 4
    assert f["modifiedUtc"] == "2027-01-15T08:00:00Z"
    assert out["newest"] == {
        "source": "bepinex",
        "path": str(bep),
        "modifiedUtc": "2027-01-15T08:01:40Z",
    }


def test_missing_files_are_listed_with_where_they_were_looked_for(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    _write(_bepinex(root), ["only this one"])
    out = vam_logs.read_logs(root, local_low)
    assert [f["source"] for f in out["files"]] == ["bepinex"]
    missing = {m["source"]: m for m in out["missing"]}
    assert missing["launch"]["path"] == str(_launch(root))
    assert set(missing) == {"launch", "launchPrevious", "unityPlayer"}
    # The player log is looked for in its folder; the reason names what was tried.
    assert missing["unityPlayer"]["path"] == str(local_low / "MeshedVR" / "VaM")
    assert "output_log.txt" in missing["unityPlayer"]["reason"]


def test_nothing_found_at_all_is_a_result_not_an_error(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    out = vam_logs.read_logs(root, local_low)
    assert out["files"] == [] and out["newest"] is None
    assert len(out["missing"]) == 4


def test_newer_unity_player_log_names_are_read_too(roots: tuple[Path, Path]) -> None:
    # Unity 2018.3+ writes Player.log and keeps Player-prev.log; this VaM build (2018.1.9f2) writes
    # output_log.txt. Whichever exists is read.
    root, local_low = roots
    _write(_player(local_low, "Player.log"), ["new"])
    _write(_player(local_low, "Player-prev.log"), ["old"])
    out = vam_logs.read_logs(root, local_low)
    assert _file(out, "unityPlayer")["path"].endswith("Player.log")
    assert _file(out, "unityPlayerPrevious")["path"].endswith("Player-prev.log")
    assert "unityPlayer" not in {m["source"] for m in out["missing"]}


# --- the player-log folder comes from app.info ---


def test_the_player_log_folder_is_named_by_app_info(tmp_path: Path) -> None:
    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM_Data" / "app.info").write_bytes(b"SomeCompany\r\nSomeProduct\r\n")
    local_low = tmp_path / "LocalLow"
    _write(local_low / "SomeCompany" / "SomeProduct" / "output_log.txt", ["x"])
    out = vam_logs.read_logs(root, local_low)
    assert _file(out, "unityPlayer")["path"] == str(
        local_low / "SomeCompany" / "SomeProduct" / "output_log.txt"
    )


@pytest.mark.parametrize(
    "app_info",
    [b"..\nVaM", b"MeshedVR\n..\\..\\Windows", b"MeshedVR\nC:\\x", b"MeshedVR", b"", b"a/b\nVaM"],
)
def test_an_app_info_that_names_no_safe_folder_is_never_followed(
    tmp_path: Path, app_info: bytes
) -> None:
    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM_Data" / "app.info").write_bytes(app_info)
    local_low = tmp_path / "LocalLow"
    local_low.mkdir()
    # A file the escape would reach, if it were followed.
    _write(tmp_path / "output_log.txt", ["outside"])
    out = vam_logs.read_logs(root, local_low)
    assert all(f["source"] not in ("unityPlayer", "unityPlayerPrevious") for f in out["files"])
    missing = {m["source"]: m for m in out["missing"]}
    assert "app.info" in missing["unityPlayer"]["reason"]


def test_no_app_info_says_why_the_player_log_cannot_be_found(tmp_path: Path) -> None:
    root = tmp_path / "VaMX"
    root.mkdir()
    out = vam_logs.read_logs(root, tmp_path / "LocalLow")
    missing = {m["source"]: m for m in out["missing"]}
    assert "app.info" in missing["unityPlayer"]["reason"]


def test_no_local_low_folder_says_so(roots: tuple[Path, Path]) -> None:
    root, _ = roots
    out = vam_logs.read_logs(root, None)
    missing = {m["source"]: m for m in out["missing"]}
    assert "LocalLow" in missing["unityPlayer"]["reason"]


def test_a_player_folder_that_denies_traversal_loses_only_its_own_files(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # #313 review, minor 1: LocalLow\<company> can deny traversal, and on 3.11/3.12 Path.exists()
    # then RAISES PermissionError instead of answering False. The whole call failed with it, and
    # the other files were lost. Each such file is listed in `missing` instead.
    root, local_low = roots
    _write(_launch(root), ["still here"])
    folder = local_low / "MeshedVR"
    real_exists = Path.exists

    def denied(self: Path, *args: Any, **kwargs: Any) -> bool:
        if self.is_relative_to(folder):
            raise PermissionError(13, "Access is denied", str(self))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", denied)
    out = vam_logs.read_logs(root, local_low)
    assert [ln["text"] for ln in _file(out, "launch")["lines"]] == ["still here"]
    player = [m for m in out["missing"] if m["source"].startswith("unityPlayer")]
    assert {m["path"] for m in player} == {
        str(local_low / "MeshedVR" / "VaM" / name)
        for name in ("output_log.txt", "Player.log", "Player-prev.log")
    }
    assert all("Access is denied" in m["reason"] for m in player)


# --- the tail: newest last, a line limit, a byte cap ---


def test_the_tail_is_newest_last_and_limited(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    _write(_launch(root), [f"line {i}" for i in range(1, 201)])
    out = vam_logs.read_logs(root, local_low, limit=5)
    f = _file(out, "launch")
    assert [ln["text"] for ln in f["lines"]] == [f"line {i}" for i in range(196, 201)]
    assert [ln["line"] for ln in f["lines"]] == list(range(196, 201))
    assert f["linesOmitted"] == 195
    assert f["wholeFile"] is True and f["readFromByte"] == 0


def test_the_default_limit_is_fifty_lines(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    _write(_launch(root), [f"line {i}" for i in range(1, 101)])
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert len(f["lines"]) == 50 and f["lines"][-1]["text"] == "line 100"


@pytest.mark.parametrize("bad", [0, -1, 501, True, 2.5, "10"])
def test_a_limit_outside_one_to_five_hundred_is_refused(
    roots: tuple[Path, Path], bad: object
) -> None:
    root, local_low = roots
    with pytest.raises(ValueError, match="limit"):
        vam_logs.read_logs(root, local_low, limit=bad)  # type: ignore[arg-type]


def test_crlf_lines_carry_no_carriage_return(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    _write(_launch(root), ["one", "two"], crlf=True)
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert [ln["text"] for ln in f["lines"]] == ["one", "two"]


def test_only_the_last_bytes_are_read_never_the_whole_file(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    lines = [f"line {i:06d} " + "x" * 40 for i in range(1, 5001)]  # ~260 KB
    path = _write(_launch(root), lines)
    size = path.stat().st_size
    read: list[int] = []

    def counting(p: Path) -> BinaryIO:
        fh = vam_logs.open_shared(p)
        real = fh.read

        def read_some(n: int = -1) -> bytes:
            data = real(n)
            read.append(len(data))
            return data

        fh.read = read_some  # type: ignore[method-assign]
        return fh

    out = vam_logs.read_logs(root, local_low, tail_bytes=4096, opener=counting)
    f = _file(out, "launch")
    assert sum(read) <= 4096 + 1  # the cap, and the one byte before it (is the cut a line start?)
    assert f["readFromByte"] == size - 4096 and f["wholeFile"] is False
    # The cut first line is dropped; the last line is the file's last.
    assert f["lines"][-1]["text"] == lines[-1]
    assert all(ln["text"] in lines for ln in f["lines"])
    assert "line 000001" not in str(f)


def test_the_line_the_byte_cap_cuts_is_dropped_never_shown_half(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    lines = [f"line {i:04d} " + "z" * 20 for i in range(100)]  # 31 bytes per line with \n
    _write(_launch(root), lines)
    f = _file(vam_logs.read_logs(root, local_low, tail_bytes=100, limit=500), "launch")
    # The last 100 bytes start 24 bytes into line 96: that part line is dropped, 97-99 are kept.
    assert [ln["text"] for ln in f["lines"]] == lines[97:]


@pytest.mark.parametrize("crlf", [False, True])
def test_a_cut_that_lands_on_a_line_start_keeps_that_whole_line(
    roots: tuple[Path, Path], crlf: bool
) -> None:
    # #313 review, minor 2: the first line read was always dropped as "the part line", even when
    # the cut fell exactly where a line starts and that line was whole.
    root, local_low = roots
    lines = [f"line {i:04d} " + "z" * 20 for i in range(100)]
    per_line = 32 if crlf else 31
    _write(_launch(root), lines, crlf=crlf)
    f = _file(vam_logs.read_logs(root, local_low, tail_bytes=3 * per_line, limit=500), "launch")
    assert [ln["text"] for ln in f["lines"]] == lines[97:]


def test_a_file_that_grows_while_read_is_read_only_to_its_size_then(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    path = _write(_launch(root), ["first", "second"])

    def growing(p: Path) -> BinaryIO:
        fh = vam_logs.open_shared(p)
        real_seek = fh.seek

        def seek(*args: Any) -> int:
            with open(path, "ab") as w:  # VaM appends after the size was taken
                w.write(b"appended later\n")
            return real_seek(*args)

        fh.seek = seek  # type: ignore[method-assign]
        return fh

    f = _file(vam_logs.read_logs(root, local_low, opener=growing), "launch")
    assert [ln["text"] for ln in f["lines"]] == ["first", "second"]


def test_line_numbers_count_line_breaks_as_select_string_and_an_editor_do(
    roots: tuple[Path, Path],
) -> None:
    # G-085, found live: VaM's own logs hold LONE \r breaks (3 in a launch log, 5 in each crash
    # log here) among CRLFs, and counting \n only put the first NullReferenceException at 1508
    # where Select-String and an editor say 1511. A line break is \r\n, \n or a lone \r (what
    # .NET's ReadLine counts); the other str.splitlines() separators -- \x0b, \x0c, \x1c-\x1e,
    # NEL, U+2028/9 -- are NOT breaks, and stay inside the line.
    root, local_low = roots
    path = _launch(root)
    path.parent.mkdir(parents=True)
    others = "\x0b\x0c\x1c\x1d\x1e\x85\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}"
    body = "one\rtwo\r\nthree\nfour" + "".join(f"{s}more" for s in others) + "\r\nCrash!!!\r\n"
    path.write_bytes(body.encode())
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert [ln["text"] for ln in f["lines"]] == [
        "one",
        "two",
        "three",
        "four" + "".join(f"{s}more" for s in others),
        "Crash!!!",
    ]
    assert f["markers"] == [{"line": 5, "kind": "crash", "text": "Crash!!!"}]


@pytest.mark.parametrize(
    ("before_cut", "after_cut", "kept"),
    [
        ("\n", "", ["whole", "tail"]),  # the cut is right after an LF: a line starts there
        ("\r\n", "", ["whole", "tail"]),  # ... after a CRLF
        ("\r", "", ["whole", "tail"]),  # ... after a LONE CR: a line starts there too
        ("\r", "\n", ["whole", "tail"]),  # between the CR and the LF of one CRLF: not a new line
        ("par", "t\r\n", ["whole", "tail"]),  # mid-line: the part line ("t") is dropped
    ],
)
def test_the_cut_respects_every_kind_of_line_break(
    roots: tuple[Path, Path], before_cut: str, after_cut: str, kept: list[str]
) -> None:
    root, local_low = roots
    head = "head line\r\nmore head\n" + before_cut
    rest = after_cut + "whole\r\ntail\n"
    path = _write(_launch(root), [])
    path.write_bytes((head + rest).encode())
    f = _file(vam_logs.read_logs(root, local_low, tail_bytes=len(rest), limit=500), "launch")
    assert f["wholeFile"] is False
    assert [ln["text"] for ln in f["lines"]] == kept
    assert [ln["line"] for ln in f["lines"]] == [1, 2]


def test_invalid_utf8_is_replaced_never_an_error(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    path = _launch(root)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"ok\n\xff\xfe broken\n")
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert f["lines"][0]["text"] == "ok" and "broken" in f["lines"][1]["text"]


# --- crash markers ---


def test_crash_markers_are_a_separate_list_with_line_numbers(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    lines = [*ORDINARY, *EXCEPTION_LINES, BEPINEX_ERROR, *CRASH_BLOCK, "after the crash"]
    _write(_launch(root), lines)
    f = _file(vam_logs.read_logs(root, local_low, limit=1), "launch")
    got = [(m["line"], m["kind"], m["text"]) for m in f["markers"]]

    def at(text: str) -> int:
        return lines.index(text) + 1

    assert got == [
        (at(EXCEPTION_LINES[0]), "exception", EXCEPTION_LINES[0]),
        (at(EXCEPTION_LINES[2]), "exception", EXCEPTION_LINES[2]),
        (at(BEPINEX_ERROR), "error", BEPINEX_ERROR),
        (at("Crash!!!"), "crash", "Crash!!!"),
        (at(CRASH_BLOCK[5]), "crash", CRASH_BLOCK[5]),
        (at(CRASH_BLOCK[10]), "crash", CRASH_BLOCK[10]),
        (at(CRASH_BLOCK[12]), "crash", CRASH_BLOCK[12]),
    ]
    # Markers are found in the whole part read, not only in the lines returned.
    assert [ln["text"] for ln in f["lines"]] == ["after the crash"]
    assert f["markersOmitted"] == 0


def test_a_utf8_bom_never_hides_a_marker_on_line_one(roots: tuple[Path, Path]) -> None:
    # #313 review, minor 3: a BOM before line 1 of a whole file defeated the line-start match.
    root, local_low = roots
    path = _launch(root)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xef\xbb\xbfCrash!!!\nend\n")
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert f["markers"] == [{"line": 1, "kind": "crash", "text": "Crash!!!"}]
    assert f["lines"][0]["text"] == "Crash!!!"


def test_a_bare_exception_is_a_marker_too(roots: tuple[Path, Path]) -> None:
    # `throw new Exception("...")` in a plugin is logged with the bare type name.
    root, local_low = roots
    _write(_launch(root), ["Exception: example failure"])
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert [m["kind"] for m in f["markers"]] == ["exception"]


def test_a_bepinex_fatal_line_is_a_marker(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    _write(_bepinex(root), [*ORDINARY, BEPINEX_FATAL])
    f = _file(vam_logs.read_logs(root, local_low), "bepinex")
    assert [(m["kind"], m["text"]) for m in f["markers"]] == [("error", BEPINEX_FATAL)]


@pytest.mark.parametrize(
    "line",
    [
        "[Info   :   BepInEx] Loading [Example 1.0.0]",
        "[Warning:       VPB] Error count 0",
        "  at Example.Exception: handler",  # a stack frame, not a line-start exception
        "No crash here: Crash!!! quoted mid-line",
        "Exceptional performance",
    ],
)
def test_ordinary_lines_are_not_markers(roots: tuple[Path, Path], line: str) -> None:
    root, local_low = roots
    _write(_launch(root), [line])
    assert _file(vam_logs.read_logs(root, local_low), "launch")["markers"] == []


def test_markers_are_capped_keeping_the_crash_and_the_newest(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    spam = [f"NullReferenceException: number {i}" for i in range(200)]
    _write(_launch(root), [*CRASH_BLOCK[:1], *spam])  # the crash FIRST, then 200 exceptions
    f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert len(f["markers"]) == 50
    assert f["markersOmitted"] == 151
    assert f["markers"][0]["text"] == "Crash!!!"  # never pushed out by the spam after it
    assert f["markers"][-1]["text"] == "NullReferenceException: number 199"
    assert [m["line"] for m in f["markers"]] == sorted(m["line"] for m in f["markers"])


def test_line_numbers_of_a_cut_file_count_from_the_part_read(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    lines = [f"filler {i:05d} " + "y" * 30 for i in range(3000)] + ["Crash!!!", "last"]
    _write(_launch(root), lines)
    f = _file(vam_logs.read_logs(root, local_low, tail_bytes=2048), "launch")
    assert f["wholeFile"] is False
    crash = f["markers"][0]
    assert crash["text"] == "Crash!!!"
    assert f["lines"][crash["line"] - f["lines"][0]["line"]]["text"] == "Crash!!!"


# --- read-only, and sharing with a VaM that is writing ---


def test_reading_changes_nothing(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    path = _write(_launch(root), [*CRASH_BLOCK, "end"])
    _set_mtime(path, 1_800_000_000)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    vam_logs.read_logs(root, local_low)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in path.parent.iterdir()) == ["vam_mcp_launch.log"]


def test_a_file_vam_holds_open_for_writing_is_still_read(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    path = _write(_launch(root), ["written so far"])
    with open(path, "ab") as writer:
        writer.write(b"more\n")
        writer.flush()
        f = _file(vam_logs.read_logs(root, local_low), "launch")
    assert [ln["text"] for ln in f["lines"]] == ["written so far", "more"]


def test_the_shared_open_never_stops_vam_truncating_or_deleting_its_log(tmp_path: Path) -> None:
    # VaM truncates its -logFile on start, and a log may be deleted: a reader holding the file must
    # not make either fail. A plain open() lacks FILE_SHARE_DELETE, and the delete fails with it.
    path = _write(tmp_path / "x.log", ["one"])
    fh = vam_logs.open_shared(path)
    try:
        with open(path, "wb") as relaunch:  # CREATE_ALWAYS: a truncating start
            relaunch.write(b"two\n")
        assert path.read_bytes() == b"two\n"
        os.remove(path)
        assert not path.exists()
    finally:
        fh.close()


def test_a_directory_where_a_log_should_be_is_missing_not_an_error(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    _launch(root).mkdir(parents=True)
    out = vam_logs.read_logs(root, local_low)
    assert "launch" in {m["source"] for m in out["missing"]}


def test_an_unreadable_file_is_reported_and_the_rest_still_read(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    _write(_launch(root), ["a"])
    _write(_bepinex(root), ["b"])

    def failing(p: Path) -> BinaryIO:
        if p.name == "vam_mcp_launch.log":
            raise PermissionError(13, "denied", str(p))
        return vam_logs.open_shared(p)

    opener: Callable[[Path], BinaryIO] = failing
    out = vam_logs.read_logs(root, local_low, opener=opener)
    assert [f["source"] for f in out["files"]] == ["bepinex"]
    missing = {m["source"]: m for m in out["missing"]}
    assert "denied" in missing["launch"]["reason"]


def test_the_default_local_low_is_the_users_profile_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "someone"))
    assert vam_logs.default_local_low() == tmp_path / "someone" / "AppData" / "LocalLow"


# --- the total output budget (#313 review, minor 4) ---


def test_the_output_budget_is_pinned() -> None:
    assert vam_logs.OUTPUT_BUDGET_CHARS == 64_000


def _worst_case(root: Path, local_low: Path, *, markers: bool = True) -> list[Path]:
    """Every source there, each at the line cap with lines past the prose cap, every line a marker
    (or none, with `markers` False), and a crash block at the end: the most a single call could
    have returned."""
    long_line = ("NullReferenceException: " if markers else "ordinary: ") + "x" * 1100
    body = [long_line] * 600 + CRASH_BLOCK
    paths = [
        _launch(root),
        root / "logs" / "vam_mcp_launch.log.prev",
        _bepinex(root),
        _player(local_low, "output_log.txt"),
        _player(local_low, "Player.log"),
        _player(local_low, "Player-prev.log"),
    ]
    for i, path in enumerate(paths):
        _write(path, body)
        _set_mtime(path, 1_800_000_000 - 100 * i)  # launch newest, Player-prev.log oldest
    return paths


def _text_chars(out: dict[str, Any]) -> int:
    return sum(len(x["text"]) for f in out["files"] for x in (*f["lines"], *f["markers"]))


def test_the_worst_case_stays_under_the_budget_and_keeps_every_crash_marker(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    _worst_case(root, local_low)
    out = vam_logs.read_logs(root, local_low, limit=500)
    assert len(out["files"]) == 6
    assert _text_chars(out) <= 64_000
    # The whole reply, keys and file headers included, stays well inside a 25,000-token response.
    assert len(json.dumps(out)) <= 72_000
    for f in out["files"]:
        crashes = [m["text"] for m in f["markers"] if m["kind"] == "crash"]
        assert crashes == [CRASH_BLOCK[0], CRASH_BLOCK[5], CRASH_BLOCK[10], CRASH_BLOCK[12]]
    cut = out["truncated"]
    assert cut["budgetChars"] == 64_000 and cut["linesCut"] > 0 and cut["markersCut"] > 0


def test_the_budget_counts_what_is_sent_for_cjk_and_emoji(roots: tuple[Path, Path]) -> None:
    # #315 review (Important): server.py sends json.dumps with ensure_ascii, so a CJK character
    # travels as a 6-character escape and an emoji as 12. Counting Python characters let a log of
    # them through at up to twelve times the budget.
    root, local_low = roots
    wide = chr(0x4E2D) + chr(0x1F600)
    body = ["NullReferenceException: " + wide * 550] * 600 + CRASH_BLOCK
    for i, path in enumerate([_launch(root), _bepinex(root), _player(local_low, "Player.log")]):
        _write(path, body)
        _set_mtime(path, 1_800_000_000 - 100 * i)
    out = vam_logs.read_logs(root, local_low, limit=500)
    sent = sum(
        len(json.dumps(x["text"])) - 2 for f in out["files"] for x in (*f["lines"], *f["markers"])
    )
    assert sent <= 64_000
    assert len(json.dumps(out)) <= 72_000
    assert out["truncated"]["linesCut"] > 0


def test_the_budget_holds_after_the_scan(roots: tuple[Path, Path]) -> None:
    # #315 re-review, I1: the router scans the reply and attaches an `untrusted` row for every
    # flagged or altered line. A log whose every line says "you are" and carries a zero-width
    # space must still fit as SENT: json.dumps of the scanned reply.
    from vam_mcp.untrusted_text import attach, scan

    root, local_low = roots
    body = ["you are" + chr(0x200B) + " line " + "x" * 40] * 600 + CRASH_BLOCK
    for i, path in enumerate([_launch(root), _bepinex(root), _player(local_low, "Player.log")]):
        _write(path, body)
        _set_mtime(path, 1_800_000_000 - 100 * i)
    out = vam_logs.read_logs(root, local_low, limit=500)
    sent = attach(scan("vam_process", out))
    assert sent["untrusted"], "the case must make the scan add rows"
    assert len(json.dumps(sent)) <= 72_000
    assert out["truncated"]["linesCut"] > 0


def test_the_budget_cuts_the_oldest_lines_first_and_says_what_it_cut(
    roots: tuple[Path, Path],
) -> None:
    root, local_low = roots
    _worst_case(root, local_low, markers=False)  # lines alone overflow, markers stay small
    out = vam_logs.read_logs(root, local_low, limit=500)
    files = {f["path"]: f for f in out["files"]}
    newest = files[str(_launch(root))]
    oldest = files[str(_player(local_low, "Player-prev.log"))]
    # The newest file keeps its last lines; the oldest gave its lines up first.
    assert newest["lines"] and newest["lines"][-1]["text"] == CRASH_BLOCK[-1]
    assert oldest["lines"] == []
    window = 600 + len(CRASH_BLOCK)
    for f in out["files"]:
        # What was cut is counted: shown + omitted is every line of the part read.
        assert len(f["lines"]) + f["linesOmitted"] == window
        # And the lines kept are still the newest, numbered as before.
        if f["lines"]:
            assert f["lines"][-1]["line"] == window
    assert out["truncated"]["linesCut"] == sum(f["linesOmitted"] for f in out["files"]) - 6 * (
        window - 500
    )
    assert out["truncated"]["markersCut"] == 0
    assert _text_chars(out) <= 64_000


def test_an_ordinary_read_is_not_truncated(roots: tuple[Path, Path]) -> None:
    root, local_low = roots
    _write(_launch(root), [*ORDINARY, *CRASH_BLOCK])
    out = vam_logs.read_logs(root, local_low)
    assert out["truncated"] is None


def test_after_a_crash_the_newest_files_tail_outlives_the_non_crash_markers(
    roots: tuple[Path, Path],
) -> None:
    # The dev session's order (#313 follow-up): older files' lines, then markers other than crash
    # markers, then the NEWEST file's lines from the top, crash markers last. After a crash the
    # newest file's tail is what matters most, so even when every line is a marker it survives.
    root, local_low = roots
    _worst_case(root, local_low)  # every line a marker: markers alone overflow the budget
    out = vam_logs.read_logs(root, local_low, limit=500)
    files = {f["path"]: f for f in out["files"]}
    newest = files[str(_launch(root))]
    assert newest["lines"] and newest["lines"][-1]["text"] == CRASH_BLOCK[-1]
    for f in out["files"]:
        assert [m["kind"] for m in f["markers"]] == ["crash"] * 4
        if f is not newest:
            assert f["lines"] == []
    assert _text_chars(out) <= 64_000
    assert "newest" in out["truncated"]["how"]
