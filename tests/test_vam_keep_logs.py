# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Kept run logs, the launch record, and the last run's report.

VaM truncates its -logFile and BepInEx overwrites LogOutput.log on every launch, and a launch keeps
only one older copy of the -logFile, so the logs that explain a run (a heavy load, a crash, a
benchmark) do not last. `close {keepLogs}` copies them -- COPIES only -- into
Saves/vam_mcp/runs/<label>-<UTC>/, also when VaM already exited.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.test_vam_process import NOW, FakeOS, _alive, _lease, _write
from vam_mcp import lease, vam_process
from vam_mcp.vam_memory import FILETIME_EPOCH_OFFSET
from vam_mcp.vam_process import (
    ProcessOps,
    VamProcessError,
    close_vam,
    keep_logs,
    launch_vam,
    vam_status,
)

ME = "claude:111"
LAUNCHED_AT = 1_800_000_000.0  # epoch seconds
STARTED_FT = int(LAUNCHED_AT * 10_000_000) + FILETIME_EPOCH_OFFSET
CLOSE_AT = datetime(2027, 1, 15, 8, 0, 0, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "VaMX"
    (r / "logs").mkdir(parents=True)
    (r / "VaM.exe").write_bytes(b"")
    (r / "logs" / "vam_mcp_launch.log").write_text("vam log\n", encoding="utf-8")
    (r / "BepInEx").mkdir()
    (r / "BepInEx" / "LogOutput.log").write_text("bepinex log\n", encoding="utf-8")
    return r


def _file(path: Path, text: str, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def _record(root: Path) -> dict[str, Any]:
    return {
        "pid": 5000,
        "launched_by": ME,
        "started": STARTED_FT,
        "log": str(root / "logs" / "vam_mcp_launch.log"),
    }


def _ops(copy_fails: set[str] | None = None) -> ProcessOps:
    fails = copy_fails or set()

    def copy(src: Path, dst: Path) -> None:
        if src.name in fails:
            raise OSError(f"cannot copy {src.name}")
        shutil.copy2(src, dst)

    fake = FakeOS()
    base = fake.ops()
    return ProcessOps(
        vam_pids=base.vam_pids,
        is_vam=base.is_vam,
        started=base.started,
        launch=base.launch,
        terminate=base.terminate,
        copy=copy,
    )


def _keep(
    root: Path,
    label: str,
    temp: Path | None = None,
    record: dict[str, Any] | None = None,
    **kw: Any,
) -> dict[str, Any]:
    return keep_logs(
        root,
        record if record is not None else _record(root),
        label,
        _ops(**kw),
        now=lambda: CLOSE_AT,
        temp_dir=temp,
    )


@pytest.mark.parametrize("label", ["", "..", "a/b", "a\\b", "C:x", "x" * 41, "a b"])
def test_keep_logs_label_rule(root: Path, label: str) -> None:
    with pytest.raises(VamProcessError, match=r"A-Za-z0-9_-"):
        _keep(root, label)
    assert not (root / "Saves" / "vam_mcp" / "runs").exists()


def test_keep_logs_copies_the_three_logs_into_a_labelled_utc_folder(root: Path) -> None:
    _file(root / "BepInEx/VPB/logs/VPB-a.log", "vpb", LAUNCHED_AT + 5)
    out = _keep(root, "loft-baseline")
    folder = root / "Saves" / "vam_mcp" / "runs" / "loft-baseline-20270115T080000Z"
    assert Path(out["folder"]) == folder
    assert (folder / "vam-vam_mcp_launch.log").read_text(encoding="utf-8") == "vam log\n"
    assert (folder / "bepinex-LogOutput.log").read_text(encoding="utf-8") == "bepinex log\n"
    assert (folder / "VPB-a.log").read_text(encoding="utf-8") == "vpb"
    assert sorted(out["copied"]) == [
        "VPB-a.log",
        "bepinex-LogOutput.log",
        "vam-vam_mcp_launch.log",
    ]


def test_two_logs_with_one_name_cannot_overwrite_each_other(root: Path) -> None:
    # A -logFile called LogOutput.log must not clobber BepInEx's copy.
    log = root / "logs" / "LogOutput.log"
    log.write_text("the launch log\n", encoding="utf-8")
    out = _keep(root, "r", record={**_record(root), "log": str(log)})
    folder = Path(out["folder"])
    assert (folder / "vam-LogOutput.log").read_text(encoding="utf-8") == "the launch log\n"
    assert (folder / "bepinex-LogOutput.log").read_text(encoding="utf-8") == "bepinex log\n"


@pytest.mark.parametrize("where", ["outside", "not-a-log"])
def test_a_recorded_log_path_is_revalidated_before_it_is_copied(
    root: Path, tmp_path: Path, where: str
) -> None:
    # The lease is a shared file; a path in it is not trusted to be the launch's log.
    if where == "outside":
        secret = _file(tmp_path / "elsewhere" / "secret.log", "not VaM's", LAUNCHED_AT)
    else:
        secret = _file(root / "Saves" / "secret.json", "{}", LAUNCHED_AT)
    out = _keep(root, "r", record={**_record(root), "log": str(secret)})
    assert "logFile" in out["missing"]
    assert not any(name.startswith("vam-") for name in out["copied"])


def test_keep_logs_picks_the_newest_vpb_log_not_before_launch(root: Path) -> None:
    logs = root / "BepInEx/VPB/logs"
    _file(logs / "VPB-old.log", "old", LAUNCHED_AT - 60)
    _file(logs / "VPB-first.log", "first", LAUNCHED_AT + 1)
    _file(logs / "VPB-newest.log", "newest", LAUNCHED_AT + 30)
    out = _keep(root, "r")
    assert "VPB-newest.log" in out["copied"]
    assert "VPB-old.log" not in out["copied"] and "VPB-first.log" not in out["copied"]


def test_logs_from_before_the_launch_are_never_kept(root: Path, tmp_path: Path) -> None:
    # Another run's VPB log and crash folder are not THIS run's evidence: missing, not copied.
    _file(root / "BepInEx/VPB/logs/VPB-old.log", "old", LAUNCHED_AT - 60)
    crash = tmp_path / "Temp/MeshedVR/VaM/Crashes/Crash_2026-01-01_000000000"
    _file(crash / "error.log", "old crash", LAUNCHED_AT - 100)
    os.utime(crash, (LAUNCHED_AT - 100, LAUNCHED_AT - 100))
    out = _keep(root, "r", tmp_path / "Temp")
    assert "vpb" in out["missing"] and "crash" in out["missing"]
    assert not (Path(out["folder"]) / "VPB-old.log").exists()


def test_keep_logs_copies_the_newest_crash_folder_after_launch_under_crash(
    root: Path, tmp_path: Path
) -> None:
    # Unity writes crash folders under the user's TEMP folder, wherever that is.
    temp = tmp_path / "Temp"
    crashes = temp / "MeshedVR/VaM/Crashes"
    _file(crashes / "Crash_2026-01-01_000000000/error.log", "before", LAUNCHED_AT - 100)
    os.utime(crashes / "Crash_2026-01-01_000000000", (LAUNCHED_AT - 100, LAUNCHED_AT - 100))
    _file(crashes / "Crash_2027-01-15_075900000/error.log", "ours", LAUNCHED_AT + 50)
    os.utime(crashes / "Crash_2027-01-15_075900000", (LAUNCHED_AT + 50, LAUNCHED_AT + 50))
    out = _keep(root, "crashed", temp)
    kept = Path(out["folder"]) / "crash" / "Crash_2027-01-15_075900000" / "error.log"
    assert kept.read_text(encoding="utf-8") == "ours"
    assert not (Path(out["folder"]) / "crash" / "Crash_2026-01-01_000000000").exists()


def _crash(temp: Path, files: dict[str, bytes]) -> Path:
    folder = temp / "MeshedVR/VaM/Crashes/Crash_2027-01-15_075900000"
    for name, data in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    os.utime(folder, (LAUNCHED_AT + 50, LAUNCHED_AT + 50))
    return folder


def test_the_crash_copy_stops_at_its_cap_and_says_so(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A huge dump (or a planted one) must not make the copy unbounded.
    monkeypatch.setattr(vam_process, "CRASH_COPY_CAP", 10)
    _crash(tmp_path / "Temp", {"a_error.log": b"12345678", "b_crash.dmp": b"x" * 64})
    out = _keep(root, "r", tmp_path / "Temp")
    crash = Path(out["folder"]) / "crash" / "Crash_2027-01-15_075900000"
    assert (crash / "a_error.log").read_bytes() == b"12345678"
    assert not (crash / "b_crash.dmp").exists()
    assert {"file": "crash/b_crash.dmp", "error": "over the copy cap"} in out["failed"]


@pytest.mark.parametrize("plant", ["junction", "symlink"])
def test_the_crash_copy_never_follows_a_link(root: Path, tmp_path: Path, plant: str) -> None:
    # A junction or symlink inside the crash folder could point at anything. A junction needs no
    # privilege, so it is the likelier plant, and is checked where a symlink cannot be made.
    target = tmp_path / "private"
    _file(target / "secret.txt", "not a crash", LAUNCHED_AT)
    folder = _crash(tmp_path / "Temp", {"error.log": b"crash"})
    if plant == "junction":
        import _winapi

        _winapi.CreateJunction(str(target), str(folder / "junction"))
    else:
        try:
            os.symlink(target, folder / "link", target_is_directory=True)
            os.symlink(target / "secret.txt", folder / "secret_link.txt")
        except OSError:
            pytest.skip("this account cannot make a symlink")
    os.utime(folder, (LAUNCHED_AT + 50, LAUNCHED_AT + 50))
    out = _keep(root, "r", tmp_path / "Temp")
    crash = Path(out["folder"]) / "crash" / "Crash_2027-01-15_075900000"
    assert (crash / "error.log").read_bytes() == b"crash"
    assert not (crash / "link").exists() and not (crash / "junction").exists()
    assert not (crash / "secret_link.txt").exists()
    assert out["failed"] == []


def test_a_folder_that_cannot_be_made_is_an_error_not_a_raise(root: Path) -> None:
    # Keeping evidence must never trap VaM open.
    runs = root / "Saves" / "vam_mcp" / "runs"
    runs.parent.mkdir(parents=True)
    runs.write_text("a file where the folder should be", encoding="utf-8")
    out = _keep(root, "r")
    assert out["error"] and out["copied"] == []


def test_a_missing_source_is_listed_never_an_error(root: Path, tmp_path: Path) -> None:
    out = _keep(root, "r", tmp_path / "NoTemp")
    assert "vpb" in out["missing"] and "crash" in out["missing"]
    assert "vam-vam_mcp_launch.log" in out["copied"]


def test_a_failed_copy_is_reported_and_the_rest_still_copied(root: Path) -> None:
    out = _keep(root, "r", copy_fails={"LogOutput.log"})
    assert [f["file"] for f in out["failed"]] == ["bepinex-LogOutput.log"]
    assert "vam-vam_mcp_launch.log" in out["copied"]


def test_keep_logs_never_touches_a_source(root: Path) -> None:
    src = root / "BepInEx" / "LogOutput.log"
    before = (src.read_bytes(), src.stat().st_mtime)
    _keep(root, "r")
    assert (src.read_bytes(), src.stat().st_mtime) == before


def test_a_second_keep_in_the_same_second_gets_its_own_folder(root: Path) -> None:
    a = _keep(root, "r")
    b = _keep(root, "r")
    assert a["folder"] != b["folder"]


def _launch_with(root: Path, fake: FakeOS, **kw: Any) -> dict[str, Any]:
    return launch_vam(root, _lease(root), ME, fake.ops(), now=lambda: NOW, alive=_alive, **kw)


def test_launch_clears_the_last_runs_report(root: Path) -> None:
    # lastRun is the report of the run that ended last; a new launch clears it.
    doc = lease.empty_doc()
    doc["lastRun"] = {"closedUtc": "2027-01-01T00:00:00Z", "pid": 1}
    _write(root, doc)
    _launch_with(root, FakeOS())
    assert "lastRun" not in lease.read_doc(_lease(root))
    assert "lastRun" not in vam_status(_lease(root), FakeOS().ops())


def test_launch_records_the_log_path_and_the_monitor_limits(root: Path) -> None:
    _write(root, lease.empty_doc())
    fake = FakeOS()
    _launch_with(root, fake, monitor={"maxPrivateGiB": 28.0})
    vam = lease.read_doc(_lease(root))["vam"]
    assert vam["log"] == str((root / "logs" / "vam_mcp_launch.log").resolve())
    assert vam["monitor"] == {"maxPrivateGiB": 28.0}


def _close_with(root: Path, fake: FakeOS, **kw: Any) -> dict[str, Any]:
    lease_file = _lease(root)
    return close_vam(
        root,
        lease_file,
        ME,
        _ops_over(fake, lease_file.with_name(lease_file.name + ".lock")),
        now=lambda: NOW,
        alive=_alive,
        sleep=lambda s: None,
        **kw,
    )


def _ops_over(fake: FakeOS, lock: Path | None = None) -> ProcessOps:
    base = fake.ops()

    def copy(src: Path, dst: Path) -> None:
        fake.events.append(f"copy {src.name}")
        if lock is not None:
            fake.events.append(f"locked {lock.exists()}")
        shutil.copy2(src, dst)

    return ProcessOps(
        vam_pids=base.vam_pids,
        is_vam=base.is_vam,
        started=base.started,
        launch=base.launch,
        terminate=base.terminate,
        copy=copy,
    )


def test_close_keeps_logs_before_it_terminates(root: Path) -> None:
    _write(root, lease.empty_doc())
    fake = FakeOS()
    _launch_with(root, fake)
    fake.events.clear()
    out = _close_with(root, fake, keep_logs_label="run1")
    assert fake.events.index("copy vam_mcp_launch.log") < fake.events.index("terminate")
    assert out["logs"]["copied"] and out["vamWasRunning"] is True


def test_close_copies_the_logs_with_the_lease_unlocked(root: Path) -> None:
    # A long copy under memory pressure must not hold the lease lock, which goes stale at 10 s.
    _write(root, lease.empty_doc())
    fake = FakeOS()
    _launch_with(root, fake)
    fake.events.clear()
    _close_with(root, fake, keep_logs_label="run1")
    assert "locked True" not in fake.events and "locked False" in fake.events


def test_a_record_that_changes_during_the_copy_closes_nothing(root: Path) -> None:
    # The copy runs unlocked, so the close re-checks the record it planned against.
    _write(root, lease.empty_doc())
    fake = FakeOS()
    launched = _launch_with(root, fake)
    base = _ops_over(fake)

    def copy_then_relaunch(src: Path, dst: Path) -> None:
        base.copy(src, dst)
        if src.name == "LogOutput.log":
            lease_file = _lease(root)
            with lease.locked(lease_file):
                doc = lease.read_doc(lease_file)
                doc["vam"]["started"] = 999_999
                lease.write_doc(lease_file, doc)

    ops = ProcessOps(
        vam_pids=base.vam_pids,
        is_vam=base.is_vam,
        started=base.started,
        launch=base.launch,
        terminate=base.terminate,
        copy=copy_then_relaunch,
    )
    with pytest.raises(VamProcessError, match="changed while the logs were being copied") as err:
        close_vam(
            root,
            _lease(root),
            ME,
            ops,
            now=lambda: NOW,
            alive=_alive,
            sleep=lambda s: None,
            keep_logs_label="r",
        )
    assert "runs" in str(err.value)  # it says where the logs it did keep are
    assert fake.running.get(int(launched["pid"])) == "VaM.exe"


def test_a_kill_that_fails_names_the_kept_logs(root: Path) -> None:
    # The logs were kept; the error must say where even though the close failed.
    _write(root, lease.empty_doc())
    fake = FakeOS(kill_fails=True)
    _launch_with(root, fake)
    with pytest.raises(VamProcessError, match="still running.*logs were kept in"):
        _close_with(root, fake, keep_logs_label="r")


def test_a_forced_close_reports_the_vam_it_closed_not_a_stale_record(root: Path) -> None:
    # The lease records an older VaM; the user's own is the one force closes. lastRun is OF that
    # one -- no launcher, and none of the old run's monitor figures.
    doc = lease.empty_doc()
    doc["vam"] = {"pid": 4000, "launched_by": "claude:old", "started": 1}
    _write(root, doc)
    fake = FakeOS(running={4242: "VaM.exe"}, started={4242: 9})
    close_vam(
        root,
        _lease(root),
        ME,
        fake.ops(),
        now=lambda: NOW,
        alive=_alive,
        sleep=lambda s: None,
        force=True,
        monitor_summary={"peakPrivateBytes": 1},
    )
    last = lease.read_doc(_lease(root))["lastRun"]
    assert last["pid"] == 4242 and last["launchedBy"] is None
    assert "monitor" not in last


def test_close_with_keep_logs_when_vam_already_exited(root: Path) -> None:
    _write(root, lease.empty_doc())
    fake = FakeOS()
    launched = _launch_with(root, fake)
    fake.running.pop(int(launched["pid"]))  # it crashed
    out = _close_with(root, fake, keep_logs_label="crash1")
    assert out["vamWasRunning"] is False and out["closed"] is None
    assert "vam-vam_mcp_launch.log" in out["logs"]["copied"]
    assert lease.read_doc(_lease(root))["vam"]["pid"] is None


def test_close_writes_last_run_and_status_reports_it(root: Path) -> None:
    _write(root, lease.empty_doc())
    fake = FakeOS()
    _launch_with(root, fake)
    summary = {"peakPrivateBytes": 7 * 2**30, "durationS": 30.0}
    detail = {"curve": [{"at": 1}], "limits": {}}
    out = _close_with(
        root, fake, keep_logs_label="r", monitor_summary=summary, monitor_detail=detail
    )
    status = vam_status(_lease(root), fake.ops())
    last = status["lastRun"]
    assert last["monitor"] == summary
    assert last["logs"]["folder"] == out["logs"]["folder"]
    assert last["vamWasRunning"] is True
    # The full curve rides in the kept folder, the summary in the lease.
    kept = json.loads((Path(last["logs"]["folder"]) / "monitor.json").read_text(encoding="utf-8"))
    assert kept == detail and "monitor.json" in last["logs"]["copied"]


def test_an_invalid_label_closes_nothing(root: Path) -> None:
    _write(root, lease.empty_doc())
    fake = FakeOS()
    launched = _launch_with(root, fake)
    with pytest.raises(VamProcessError):
        _close_with(root, fake, keep_logs_label="../x")
    assert fake.running.get(int(launched["pid"])) == "VaM.exe"
