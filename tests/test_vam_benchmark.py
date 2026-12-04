# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM's built-in benchmarks (spec 2026-11-20 vam-benchmarks).

`lines.txt` holds three real `Benchmark complete.` lines from this install's logs. The figures are
milliseconds per frame (PerfMon's averages); `fps` is the mean of per-frame FPS, not 1000/totTime.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from vam_mcp.vam_benchmark import FIELD_NAMES, NAMES, find_result, parse_result

LINES = (
    (Path(__file__).parent / "fixtures" / "benchmark" / "lines.txt").read_text("utf-8").splitlines()
)
VAM = Path(r"C:\Games\VaMX")


def test_the_three_real_lines_parse_every_field() -> None:
    for line in LINES:
        out = parse_result(line)
        assert set(out["result"]) == set(FIELD_NAMES.values()) | {"targetFramerate"}
        assert "reasons" not in out


def test_fps_and_target_framerate_types() -> None:
    first = parse_result(
        "Benchmark complete. Avg. tot time: 2.74 Avg. physics time: 0.98 Avg. physics time "
        "(only fixedUpdate frames): 1.62 Avg. internal physics time: 0.33 Avg. internal physics "
        "time (only fixedUpdate frames): 0.33 Avg. scripts time: 1.36 Avg. render time: 0.39 "
        "Avg. wait time: 0.58 Avg. FPS: 306.40 TargetFramerate: 300"
    )["result"]
    assert first["totTimeMs"] == 2.74 and first["physicsTimeFixedUpdateMs"] == 1.62
    assert first["internalPhysicsTimeFixedUpdateMs"] == 0.33 and first["waitTimeMs"] == 0.58
    assert first["fps"] == 306.40 and first["targetFramerate"] == 300
    assert isinstance(first["targetFramerate"], int)


def test_an_unknown_avg_field_is_kept_under_its_own_name() -> None:
    out = parse_result(
        "Benchmark complete. Avg. tot time: 2.0 Avg. gpu skin time: 0.5 Avg. FPS: 100.0 "
        "TargetFramerate: 90"
    )
    assert out["result"]["gpuSkinTimeMs"] == 0.5


def test_a_missing_field_is_named_not_zero() -> None:
    out = parse_result("Benchmark complete. Avg. tot time: 2.0 Avg. FPS: 100.0 TargetFramerate: 90")
    assert "renderTimeMs" not in out["result"]
    assert "renderTimeMs" in out["reasons"]
    assert 0 not in out["result"].values()


def _log(tmp_path: Path, text: str, mtime: float) -> Path:
    log = tmp_path / "vam.log"
    log.write_text(text, encoding="utf-8")
    os.utime(log, (mtime, mtime))
    return log


def test_find_result_returns_the_line(tmp_path: Path) -> None:
    log = _log(tmp_path, "BepInEx started\n" + LINES[0] + "\nmore\n", 2000.0)
    assert find_result(log, 1000.0) == LINES[0]


def test_a_log_older_than_the_launch_is_ignored(tmp_path: Path) -> None:
    # The previous session's log (PerfMon writes the same line in every session).
    log = _log(tmp_path, LINES[0] + "\n", 1000.0)
    assert find_result(log, 2000.0) is None


def test_no_line_is_none(tmp_path: Path) -> None:
    assert find_result(_log(tmp_path, "loading\n", 2000.0), 1000.0) is None
    assert find_result(tmp_path / "absent.log", None) is None


def test_names_are_the_nine() -> None:
    assert NAMES == (
        "BenchmarkBaseline",
        "BenchmarkCPU",
        "BenchmarkCPUHighPhysics",
        "BenchmarkClothSim",
        "BenchmarkCrypt",
        "BenchmarkGPU",
        "BenchmarkHair",
        "BenchmarkHairRender",
        "BenchmarkHairSim",
    )


@pytest.mark.skipif(not VAM.is_dir(), reason="no VaM install here")
def test_names_match_the_shipped_bat_files() -> None:
    shipped = set()
    for bat in VAM.glob("*.bat"):
        m = re.search(r"-benchmark\s+(\S+)", bat.read_text(encoding="utf-8", errors="replace"))
        if m:
            shipped.add(m.group(1))
    assert shipped == set(NAMES)


# --- Task 2: launch a benchmark -------------------------------------------------------------------

import hashlib  # noqa: E402
from typing import Any  # noqa: E402

from tests.test_vam_process import ME, FakeOS, _alive, _lease  # noqa: E402
from vam_mcp import lease  # noqa: E402
from vam_mcp.vam_process import VamProcessError, launch_vam  # noqa: E402


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "VaM.exe").write_bytes(b"")
    (tmp_path / "VaM_Data").mkdir()
    (tmp_path / "logs").mkdir()
    (tmp_path / "prefs.json").write_text('{"x": 1}', encoding="utf-8")
    return tmp_path


def _bench(root: Path, fake: FakeOS, **kw: Any) -> dict[str, Any]:
    return launch_vam(root, _lease(root), ME, fake.ops(), alive=_alive, **kw)


def test_a_benchmark_launch_sends_the_bat_args_plus_our_log(root: Path) -> None:
    fake = FakeOS()
    out = _bench(root, fake, benchmark="BenchmarkCPU")
    log = str((root / "logs" / "vam_mcp_launch.log").resolve())
    assert fake.launched[0][1:] == [
        "-benchmark",
        "BenchmarkCPU",
        "-vrmode",
        "None",
        "-logFile",
        log,
    ]
    assert out["args"] == fake.launched[0][1:]


def test_the_log_is_emptied_after_prev_is_kept(root: Path) -> None:
    # The previous session's log holds PerfMon's line too; a wait called at once must not read it.
    log = root / "logs" / "vam_mcp_launch.log"
    log.write_text("old session\n" + LINES[0] + "\n", encoding="utf-8")
    fake = FakeOS()
    _bench(root, fake, benchmark="BenchmarkBaseline")
    assert "copy vam_mcp_launch.log" in fake.events  # .prev kept first (FakeOS records the copy)
    assert log.read_text(encoding="utf-8") == ""


def test_an_ordinary_launch_leaves_the_log_alone(root: Path) -> None:
    log = root / "logs" / "vam_mcp_launch.log"
    log.write_text("old session\n", encoding="utf-8")
    _bench(root, FakeOS())
    assert log.read_text(encoding="utf-8") == "old session\n"


def test_the_record_names_the_benchmark_and_the_prefs_hash(root: Path) -> None:
    _bench(root, FakeOS(), benchmark="BenchmarkGPU")
    vam = lease.read_doc(_lease(root))["vam"]
    assert vam["benchmark"] == "BenchmarkGPU"
    assert vam["prefsSha256"] == hashlib.sha256(b'{"x": 1}').hexdigest()


def test_an_unreadable_prefs_is_named(root: Path) -> None:
    (root / "prefs.json").unlink()
    _bench(root, FakeOS(), benchmark="BenchmarkGPU")
    vam = lease.read_doc(_lease(root))["vam"]
    assert vam["prefsSha256"] is None and "prefs.json" in vam["prefsReason"]


@pytest.mark.parametrize("extra", [{"scene": "Saves/scene/X.json"}, {"vr": True}])
def test_benchmark_with_path_or_vr_is_refused(root: Path, extra: dict[str, Any]) -> None:
    (root / "Saves" / "scene").mkdir(parents=True)
    (root / "Saves" / "scene" / "X.json").write_text("{}", encoding="utf-8")
    fake = FakeOS()
    with pytest.raises(VamProcessError, match="benchmark"):
        _bench(root, fake, benchmark="BenchmarkCPU", **extra)
    assert fake.launched == []


def test_an_unknown_benchmark_is_refused(root: Path) -> None:
    fake = FakeOS()
    with pytest.raises(VamProcessError, match="BenchmarkBaseline"):
        _bench(root, fake, benchmark="BenchmarkNope")
    assert fake.launched == []


# --- Task 4: close keeps the result ------------------------------------------------------------

from vam_mcp.vam_process import close_vam  # noqa: E402


def _close(root: Path, fake: FakeOS) -> dict[str, Any]:
    return close_vam(root, _lease(root), ME, fake.ops(), alive=_alive, sleep=lambda s: None)


def _last(root: Path) -> dict[str, Any]:
    return dict(lease.read_doc(_lease(root))["lastRun"])


def test_close_parses_the_log_into_last_run(root: Path) -> None:
    fake = FakeOS()
    out = _bench(root, fake, benchmark="BenchmarkHair")
    Path(str(out["log"])).write_text("x\n" + LINES[0] + "\n", encoding="utf-8")
    _close(root, fake)
    bench = _last(root)["benchmark"]
    assert bench["name"] == "BenchmarkHair" and bench["raw"] == LINES[0]
    assert bench["result"] == parse_result(LINES[0])["result"]
    assert bench["prefsChangedAtClose"] is False and bench["stoppedHow"] == "killed"


def test_close_before_the_line_says_no_result(root: Path) -> None:
    fake = FakeOS()
    _bench(root, fake, benchmark="BenchmarkHair")
    _close(root, fake)
    bench = _last(root)["benchmark"]
    assert "result" not in bench and "no result" in bench["reasons"]["result"]


def test_prefs_changed_at_close_and_how_vam_stopped(root: Path) -> None:
    fake = FakeOS()
    out = _bench(root, fake, benchmark="BenchmarkHair")
    fake.running.pop(int(out["pid"]))  # VaM quit (or crashed) on its own
    (root / "prefs.json").write_text('{"x": 2}', encoding="utf-8")
    _close(root, fake)
    bench = _last(root)["benchmark"]
    assert bench["prefsChangedAtClose"] is True and bench["stoppedHow"] == "exited"


def test_an_ordinary_close_has_no_benchmark(root: Path) -> None:
    fake = FakeOS()
    _bench(root, fake)
    _close(root, fake)
    assert "benchmark" not in _last(root)


# --- Task 5: the default wait covers the slowest benchmark --------------------------------------

import json  # noqa: E402
import math  # noqa: E402

from tests.internal_files import internal  # noqa: E402
from vam_mcp.vam_benchmark import BENCHMARK_WAIT_DEFAULT_S  # noqa: E402

EVIDENCE = Path(__file__).resolve().parents[1] / "docs" / "evidence"


def test_the_default_wait_covers_the_slowest_benchmark_with_margin() -> None:
    # The performance session's review: all nine run live once; the default comes from the slowest
    # (x2, rounded up to 30 s), never an assumption.
    runs = [
        json.loads(line)
        for line in internal(EVIDENCE / "vam-benchmarks-grounding-2026-11-20.jsonl")
        .read_text("utf-8")
        .splitlines()
        if line.strip()
    ]
    assert {r["name"] for r in runs} == set(NAMES)
    assert all(r["secondsToLine"] is not None for r in runs)
    slowest = max(r["secondsToLine"] for r in runs)
    assert BENCHMARK_WAIT_DEFAULT_S == min(600.0, math.ceil(slowest * 2 / 30) * 30)


# --- final review fixes: never a truncated number ----------------------------------------------

BASE = "Benchmark complete. Avg. tot time: {tot} Avg. FPS: {fps} TargetFramerate: {target}"


@pytest.mark.parametrize(
    ("tot", "fps", "target", "bad_key", "raw"),
    [
        ("2,74", "306.40", "300", "totTimeMs", "2,74"),  # a comma decimal (another locale)
        ("1.2E-05", "306.40", "300", "totTimeMs", "1.2E-05"),
        ("2.74", "Infinity", "300", "fps", "Infinity"),
        ("2.74", "306.40", "299.97", "targetFramerate", "299.97"),
    ],
)
def test_a_value_that_is_not_a_plain_number_is_named_never_truncated(
    tot: str, fps: str, target: str, bad_key: str, raw: str
) -> None:
    # Review I1: 2,74 used to read as 2.0 -- a fabricated figure presented as a measurement.
    out = parse_result(BASE.format(tot=tot, fps=fps, target=target))
    assert bad_key not in out["result"]
    assert raw in out["reasons"][bad_key] and "unparsed" in out["reasons"][bad_key]


def test_an_unknown_field_with_an_unparsed_value_is_named_too() -> None:
    out = parse_result("Benchmark complete. Avg. gpu time: NaN Avg. FPS: 90.0 TargetFramerate: 90")
    assert "gpuTimeMs" not in out["result"] and "NaN" in out["reasons"]["gpuTimeMs"]


def test_an_unknown_label_gets_ms_only_when_it_is_a_time_and_never_overwrites() -> None:
    # Review M6.
    out = parse_result(
        "Benchmark complete. Avg. timestamp delta: 3.0 Avg. Tot time: 9.0 Avg. tot time: 2.0 "
        "Avg. FPS: 90.0 TargetFramerate: 90"
    )
    assert out["result"]["timestampDelta"] == 3.0  # not "...Ms": it is not a time per frame
    assert out["result"]["totTimeMs"] == 2.0  # the known field is never overwritten
    assert out["result"]["Tot time"] == 9.0  # a colliding unknown label keeps its own text


def test_a_forced_close_of_an_exited_benchmark_keeps_its_result(root: Path) -> None:
    # Final review I2: after a crash the user force-closes; the figure must not be lost.
    fake = FakeOS()
    out = _bench(root, fake, benchmark="BenchmarkHair")
    Path(str(out["log"])).write_text(LINES[0] + "\n", encoding="utf-8")
    fake.running.pop(int(out["pid"]))
    close_vam(root, _lease(root), ME, fake.ops(), alive=_alive, sleep=lambda s: None, force=True)
    bench = _last(root)["benchmark"]
    assert bench["raw"] == LINES[0] and bench["stoppedHow"] == "exited"


def test_a_forced_close_of_a_running_benchmark_says_killed(root: Path) -> None:
    fake = FakeOS()
    _bench(root, fake, benchmark="BenchmarkHair")
    close_vam(root, _lease(root), ME, fake.ops(), alive=_alive, sleep=lambda s: None, force=True)
    assert _last(root)["benchmark"]["stoppedHow"] == "killed"


def test_last_run_says_what_the_units_are(root: Path) -> None:
    # Final review I3: the result says plainly what fps and the times are.
    fake = FakeOS()
    _bench(root, fake, benchmark="BenchmarkHair")
    _close(root, fake)
    units = _last(root)["benchmark"]["units"]
    assert "milliseconds per frame" in units and "far below 1000/totTimeMs" in units
    # Performance session (HairSim: fps 50.95, totTimeMs 5.30): totTime is PerfMon's main-thread
    # preRender + render time, not the frame time.
    assert "main-thread" in units and "not the frame time" in units and "GPU-bound" in units


#: A real line from VaM's ORIGINAL (unpatched) Assembly-CSharp.dll: the performance session's
#: bisect T2, 2026-11-24 (vam-performance/MEASUREMENTS.md), copied from
#: C:\Games\VaMX\logs\vam_mcp_launch.log.prev line 1645. It has no "(only fixedUpdate frames)"
#: fields and no TargetFramerate: those come from the CPU Performance Patch's build.
STOCK_LINE = (
    "Benchmark complete. Avg. tot time: 4.74 Avg. physics time: 1.50 Avg. internal physics time: "
    "0.65 Avg. scripts time: 2.62 Avg. render time: 0.62 Avg. wait time: 1.80 Avg. FPS: 196.32"
)
PATCH_ONLY = {"physicsTimeFixedUpdateMs", "internalPhysicsTimeFixedUpdateMs", "targetFramerate"}


def test_a_stock_vam_line_names_exactly_the_patch_only_fields_as_absent() -> None:
    out = parse_result(STOCK_LINE)
    assert set(out["reasons"]) == PATCH_ONLY
    assert all(r == "the result line did not carry it" for r in out["reasons"].values())
    assert out["result"] == {
        "totTimeMs": 4.74,
        "physicsTimeMs": 1.50,
        "internalPhysicsTimeMs": 0.65,
        "scriptsTimeMs": 2.62,
        "renderTimeMs": 0.62,
        "waitTimeMs": 1.80,
        "fps": 196.32,
    }


def test_the_units_say_the_patch_only_fields_are_absent_on_stock_vam(root: Path) -> None:
    # Performance session, 2026-11-24: on the unpatched build those three fields are missing, which
    # is expected, not a parse failure. The units text must say so wherever a result is returned.
    fake = FakeOS()
    _bench(root, fake, benchmark="BenchmarkBaseline")
    _close(root, fake)
    units = _last(root)["benchmark"]["units"]
    assert "CPU Performance Patch" in units and "stock VaM" in units
    assert "(only fixedUpdate frames)" in units and "TargetFramerate" in units
    assert "expected, not a parse failure" in units
