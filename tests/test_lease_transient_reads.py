# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-045 / D-064: a lease read that meets a write is RETRIED, and a write is never built on a read
that failed (spec 2026-11-28-g045-lease-transient-reads-design.md).

On Windows a read of `vam_lease.json` that meets `write_doc`'s `os.replace` fails with
PermissionError for a millisecond or so (measured: 48 and 69 in 5 s beside a rewriting process,
windows 1.5 ms median, 8.3 ms max, nothing else ever failed). The lenient `read_doc` used to turn
that into "FREE, nothing recorded"; a read-modify-write then wrote `empty_doc()` plus its change.
Under load the read can also find the file MISSING mid-replace (2026-12-16, D-064 amended); that
section drives the real gap state on disk.

The first test drives the REAL mechanism (a child process rewriting the file); the rest use G-042's
seam, `tests.lease_reads.unreadable_here`, which fails the next N reads exactly as the race does,
so each rule is checked deterministically on every platform.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import vam_mcp
from tests.lease_reads import unreadable_here
from vam_mcp import lease
from vam_mcp.lease import LeaseError, LeaseUnreadable, Requester

T0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
LIVE = {101, 102, 4242}


def alive(pid: int) -> bool:
    return pid in LIVE


def at(seconds: float = 0) -> lease.Clock:
    return lambda: T0 + timedelta(seconds=seconds)


def me(n: int) -> Requester:
    return Requester(session=f"claude:{n}", pid=n)


def busy_doc() -> dict[str, object]:
    """A doc with every field a wipe would lose: a valid holder, a queue, a monitored VaM, the
    last run and the generations."""
    doc = lease.empty_doc()
    doc["generation"] = 7
    doc["holder"] = {
        "session": "claude:101",
        "pid": 101,
        "kind": "agent",
        "label": "batch",
        "via": "vam-mcp",
        "acquired_utc": lease.iso(T0),
        "heartbeat_utc": lease.iso(T0),
    }
    doc["queue"] = [
        {"session": "claude:102", "pid": 102, "label": "", "via": "vam-mcp", "since_utc": "x"}
    ]
    doc["vam"] = {
        "pid": 4242,
        "launched_by": "claude:101",
        "started": 99,
        "monitor": {"maxPrivateGiB": 20.0, "progress": {"at": 1.0}},
    }
    doc["lastRun"] = {"closedUtc": lease.iso(T0), "pid": 41}
    doc["last_generation"] = {"claude:101": 7, "claude:102": 5}
    return doc


@pytest.fixture
def path(tmp_path: Path) -> Path:
    p = tmp_path / "claude_coord" / "vam_lease.json"
    p.parent.mkdir(parents=True)
    lease.write_doc(p, busy_doc())
    return p


@pytest.fixture
def short_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that keeps failing gives up in 50 ms here instead of the real 1 s."""
    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 0.05)


# -- the real mechanism ---------------------------------------------------------------------------

_WRITER = """
import sys, time
from pathlib import Path
from vam_mcp import lease
p = Path(sys.argv[1]); stop = time.time() + float(sys.argv[2])
doc = lease.read_doc(p)
n = 0
while time.time() < stop:
    doc["generation"] = n
    with lease.locked(p):
        lease.write_doc(p, doc)
    n += 1
print(n)
"""


def test_a_read_beside_a_REAL_rewriting_process_never_loses_the_record(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review m4: count read_doc's OWN retries too, so a run where only the raw reads met the race
    # (and read_doc never had to retry) is a skip, not a pass that could not have failed.
    retried: list[float] = []

    def counting_sleep(s: float) -> None:
        retried.append(s)
        time.sleep(s)

    monkeypatch.setattr(
        lease, "time", SimpleNamespace(monotonic=time.monotonic, sleep=counting_sleep)
    )
    src = str(Path(vam_mcp.__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": src}
    writer = subprocess.Popen(
        [sys.executable, "-c", _WRITER, str(path), "4"],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    met = reads = 0
    lost: list[object] = []
    try:
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and writer.poll() is None:
            try:
                json.loads(path.read_text(encoding="utf-8"))  # the raw read: does it meet one?
            except (PermissionError, FileNotFoundError):
                # Both are the replace: a sharing violation, or (2026-12-16, under load) the name
                # missing while the rename is in flight. Either one is a met race.
                met += 1
            reads += 1
            doc = lease.read_doc(path)
            vam = doc.get("vam")
            if not isinstance(vam, dict) or "monitor" not in vam:
                lost.append(vam)
    finally:
        out, _ = writer.communicate(timeout=30)
    assert writer.returncode == 0
    assert lost == [], f"{len(lost)} of {reads} reads lost the record ({met} raw failures)"
    if met == 0 or not retried:
        pytest.skip(
            f"in {reads} reads ({out.strip()} writes) the raw read met {met} replaces and read_doc "
            f"retried {len(retried)} times: nothing was proved"
        )


# -- unlocked readers -----------------------------------------------------------------------------


def test_a_read_that_meets_a_replace_is_retried_and_returns_the_REAL_doc(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    met = unreadable_here(monkeypatch, path, reads=3)
    doc = lease.read_doc(path)
    assert len(met) == 3  # the fault really was met
    assert doc["vam"]["monitor"]["maxPrivateGiB"] == 20.0
    assert doc["holder"]["session"] == "claude:101"


def test_the_strict_read_retries_the_same_window(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    met = unreadable_here(monkeypatch, path, reads=3)
    assert lease.read_doc_strict(path)["vam"]["pid"] == 4242
    assert len(met) == 3


def test_a_read_that_KEEPS_failing_is_unreadable_never_free(
    path: Path, short_window: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    unreadable_here(monkeypatch, path, reads=1_000_000)
    with pytest.raises(LeaseUnreadable, match="retriable") as caught:
        lease.read_doc(path)
    # Review m1: a READ cannot know what its caller already wrote, so it claims nothing about it.
    assert "written" not in str(caught.value)
    assert "could not be read right now (tried for 0.05s)" in str(caught.value)
    with pytest.raises(LeaseUnreadable):
        lease.read_doc_strict(path)
    with pytest.raises(LeaseUnreadable):
        lease.status(path, now=at(), alive=alive)


def test_unreadable_is_a_lease_error_so_every_existing_catch_still_holds() -> None:
    assert issubclass(LeaseUnreadable, LeaseError)


def test_the_retry_is_BOUNDED_by_the_window_and_paced_by_the_interval(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        clock[0] += s

    # Only the time lease.py sees (review m3): patching the time module itself would hand the fake
    # clock to every other live thread in the process.
    monkeypatch.setattr(lease, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    met = unreadable_here(monkeypatch, path, reads=1_000_000)
    with pytest.raises(LeaseUnreadable):
        lease.read_doc(path)
    assert set(sleeps) == {0.01}  # pinned literals, not the constants under test
    assert clock[0] == pytest.approx(1.0, abs=0.011)
    assert len(met) == len(sleeps) + 1  # one last try at the deadline


def test_a_best_effort_caller_can_ask_for_a_SHORTER_window(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review M1: the gate's unbind runs on the hub's event loop (shared_hub), so it reads with a
    # window that still covers the measured replace (8.3 ms) but cannot stall every session.
    clock = [0.0]

    def sleep(s: float) -> None:
        clock[0] += s

    monkeypatch.setattr(lease, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    unreadable_here(monkeypatch, path, reads=1_000_000)
    with pytest.raises(LeaseUnreadable, match=r"tried for 0\.05s"):
        lease.release(path, "claude:101", read_timeout=0.05)
    assert clock[0] == pytest.approx(0.05, abs=0.011)


def test_any_other_os_error_is_unreadable_at_once(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []
    real = Path.read_text

    def broken(self: Path, *args: object, **kwargs: object) -> str:
        if self == path:
            calls.append(self)
            raise OSError(5, "Input/output error", str(self))
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", broken)
    with pytest.raises(LeaseUnreadable):
        lease.read_doc(path)
    assert len(calls) == 1


# -- a read that finds the file MISSING while a replace is in flight (2026-12-16) -----------------
#
# Measured on the dev machine (Windows 11 10.0.26300): a reader beside a rewriting process sometimes
# finds NO `vam_lease.json` while `vam_lease.json.tmp` is still there, for as long as the writer's
# rename call is blocked (gaps up to 81 ms seen), with os.replace, FileRenameInfo and POSIX
# FileRenameInfoEx alike; never for a file nobody renames. A miss there is a replace, not "free".


def _tmp(path: Path) -> Path:
    return path.with_name(path.name + ".tmp")


def _in_the_gap(path: Path, monkeypatch: pytest.MonkeyPatch, lands_after: int) -> list[float]:
    """The state a reader meets mid-replace: the file gone, its `.tmp` beside it. The replace
    LANDS in the reader's `lands_after`-th retry sleep. Returns the sleeps, so a test can see it
    waited."""
    os.replace(path, _tmp(path))
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        if len(sleeps) == lands_after:
            os.replace(_tmp(path), path)

    monkeypatch.setattr(lease, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleep))
    return sleeps


@pytest.mark.parametrize(
    "read",
    [
        lambda p: lease.read_doc(p),
        lambda p: lease.read_doc_strict(p),
        lambda p: lease.status(p, now=at(), alive=alive),  # health's view: holder and vam
    ],
    ids=["read_doc", "read_doc_strict", "status"],
)
def test_a_read_that_finds_the_file_MISSING_mid_replace_waits_for_it(
    path: Path, monkeypatch: pytest.MonkeyPatch, read: object
) -> None:
    sleeps = _in_the_gap(path, monkeypatch, lands_after=3)
    doc = read(path)  # type: ignore[operator]
    assert len(sleeps) >= 3  # it really met the gap, and waited it out
    assert doc["holder"]["session"] == "claude:101"  # never "free"
    assert doc["vam"]["monitor"]["maxPrivateGiB"] == 20.0  # never "no record"


def test_a_replace_that_LANDS_between_the_miss_and_the_look_is_read_again(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The read missed the file, then the replace finished: no `.tmp` is left, but the file is
    # there now. That is a read to make again, not a missing file.
    assert not _tmp(path).exists()
    real = Path.read_text
    missed: list[Path] = []

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == path and not missed:
            missed.append(self)
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)
    assert lease.read_doc(path)["holder"]["session"] == "claude:101"
    assert missed == [path]


def test_a_file_that_NEVER_existed_is_free_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(
        lease, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleeps.append)
    )
    nowhere = tmp_path / "claude_coord" / "vam_lease.json"
    assert lease.read_doc(nowhere) == lease.empty_doc()
    assert lease.read_doc_strict(nowhere) == lease.empty_doc()
    assert lease.read_raw(tmp_path / "vam_lease.json") is None
    assert sleeps == []  # no write under way, so nothing to wait for


def _aged(p: Path, seconds: float) -> Path:
    """`p` as if last written `seconds` ago."""
    then = time.time() - seconds
    os.utime(p, (then, then))
    return p


def test_a_LEFTOVER_tmp_with_no_file_is_free_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A writer that died, or gave up, between writing its `.tmp` and the replace: an hour-old `.tmp`
    # is no write under way, so the file is missing, as the SPEC reads it: free, without a wait.
    sleeps: list[float] = []
    monkeypatch.setattr(
        lease, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleeps.append)
    )
    p = tmp_path / "vam_lease.json"
    _tmp(p).write_text(json.dumps(busy_doc()), encoding="utf-8")
    _aged(_tmp(p), 3600)
    assert lease.read_doc(p) == lease.empty_doc()
    assert lease.read_doc_strict(p) == lease.empty_doc()
    assert sleeps == []


@pytest.mark.parametrize(
    "read",
    [
        lambda p: lease.read_raw(p, timeout=0.05),
        lambda p: lease.read_doc(p, timeout=0.05),
    ],
    ids=["read_raw", "read_doc"],
)
def test_a_FRESH_tmp_that_outlasts_a_SHORT_window_is_unreadable_never_free(
    path: Path, read: object
) -> None:
    # #361 review I1: the caller's window is no measure of a rename (82 ms seen > 50 ms). A `.tmp`
    # written moments ago is a write under way however short the window: unreadable, retriable.
    os.replace(path, _tmp(path))  # the gap, and it does not land within the window
    with pytest.raises(LeaseUnreadable, match=r"tried for 0\.05s"):
        read(path)  # type: ignore[operator]


@pytest.mark.parametrize(
    ("age", "free"),
    [(2.5, False), (3.5, True)],
    ids=["2.5s-a-write-still-under-way", "3.5s-a-leftover"],
)
def test_a_tmp_is_a_LEFTOVER_only_past_the_replace_window_plus_a_second(
    path: Path, age: float, free: bool
) -> None:
    # Pinned literals (evidence rule 2): write_doc may retry its replace for 2 s after writing the
    # `.tmp`, so a `.tmp` under 3 s old may still be replaced; one older is left over.
    os.replace(path, _tmp(path))
    _aged(_tmp(path), age)
    if free:
        assert lease.read_raw(path, timeout=0.05) is None
    else:
        with pytest.raises(LeaseUnreadable):
            lease.read_raw(path, timeout=0.05)


def test_a_NEXT_replace_that_begins_between_the_looks_is_read_again(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #361 review I2: the read misses during one replace, that replace ends (no `.tmp`) before the
    # look for it, and the NEXT replace takes the name away before the look for the file. Both
    # looks find nothing, yet the lease is held: the read is made once more before "missing".
    hidden = path.with_name("elsewhere.json")
    real = Path.read_text
    reads: list[Path] = []

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == path:
            reads.append(self)
            if len(reads) == 1:
                os.replace(path, hidden)  # both looks will find nothing
                raise FileNotFoundError(2, "No such file or directory", str(self))
            if hidden.exists():
                os.replace(hidden, path)  # the next replace has landed
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)
    assert lease.read_doc(path)["holder"]["session"] == "claude:101"
    assert len(reads) == 2


def test_a_look_that_CANNOT_be_made_waits_never_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stat that fails other than "not found" cannot tell a write under way from none: wait, and
    # say unreadable, never "free". Only the stat lease.py makes (its reads use pathlib's own).
    def stat(p: object) -> os.stat_result:
        raise PermissionError(13, "Permission denied", str(p))

    monkeypatch.setattr(lease, "os", SimpleNamespace(stat=stat))
    with pytest.raises(LeaseUnreadable, match=r"tried for 0\.05s"):
        lease.read_raw(tmp_path / "vam_lease.json", timeout=0.05)


def test_a_file_that_STAYS_unopenable_while_it_is_there_is_unreadable_never_free(
    path: Path, short_window: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every open says "not found", yet the file is there: whatever this is, it is not "free".
    real = Path.read_text

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == path:
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)
    with pytest.raises(LeaseUnreadable, match=r"tried for 0\.05s"):
        lease.read_doc(path)


# -- the SPEC's FREE semantics are unchanged ------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [b"{not json", b"[1, 2]", b"\xff\xfe\x00garbage", b""],
    ids=["not-json", "not-an-object", "not-utf8", "empty"],
)
def test_a_CORRUPT_file_is_still_free_and_overwritten(path: Path, content: bytes) -> None:
    path.write_bytes(content)
    assert lease.read_doc(path) == lease.empty_doc()
    assert lease.acquire(path, me(101), now=at(), alive=alive).granted
    assert lease.read_doc(path)["holder"]["session"] == "claude:101"


def test_a_missing_file_is_still_free(tmp_path: Path) -> None:
    assert lease.read_doc(tmp_path / "nope.json") == lease.empty_doc()
    assert lease.read_doc_strict(tmp_path / "nope.json") == lease.empty_doc()


def test_the_strict_read_still_refuses_a_corrupt_file(path: Path) -> None:
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(LeaseError) as caught:
        lease.read_doc_strict(path)
    assert not isinstance(caught.value, LeaseUnreadable)  # corrupt is not "retry"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(LeaseError):
        lease.read_doc_strict(path)


# -- locked read-modify-writes --------------------------------------------------------------------


def test_an_acquire_whose_read_fails_for_a_moment_KEEPS_every_field(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    met = unreadable_here(monkeypatch, path, reads=2)
    result = lease.acquire(path, Requester("claude:103", 103), now=at(), alive=lambda p: True)
    assert len(met) == 2
    assert not result.granted  # claude:101 holds it: never taken from them
    doc = json.loads(path.read_text(encoding="utf-8"))
    want = busy_doc()
    assert doc["holder"] == want["holder"]
    assert doc["vam"] == want["vam"]
    assert doc["lastRun"] == want["lastRun"]
    assert doc["last_generation"] == want["last_generation"]
    assert doc["generation"] == 7
    assert [q["session"] for q in doc["queue"]] == ["claude:102", "claude:103"]


def _refuses_unchanged(path: Path, call: object) -> None:
    before = path.read_bytes()
    with pytest.raises(LeaseUnreadable):
        call()  # type: ignore[operator]
    assert path.read_bytes() == before


def test_an_acquire_that_still_cannot_read_REFUSES_and_writes_nothing(
    path: Path, short_window: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    unreadable_here(monkeypatch, path, reads=1_000_000)
    _refuses_unchanged(path, lambda: lease.acquire(path, me(103), now=at(), alive=alive))


def test_a_human_lease_that_cannot_read_REFUSES_and_writes_nothing(
    path: Path, short_window: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    unreadable_here(monkeypatch, path, reads=1_000_000)
    _refuses_unchanged(path, lambda: lease.set_human(path, True, now=at()))
    _refuses_unchanged(path, lambda: lease.set_human(path, False, now=at()))


def test_heartbeat_and_release_that_cannot_read_refuse_too(
    path: Path, short_window: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    unreadable_here(monkeypatch, path, reads=1_000_000)
    _refuses_unchanged(path, lambda: lease.heartbeat(path, "claude:101", now=at(5)))
    _refuses_unchanged(path, lambda: lease.release(path, "claude:101"))
