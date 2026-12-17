# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P6-09: the VaM lease file (docs/lease/SPEC.md) -- conformance against the canonical fixtures,
then every rule the spec states.

The fixtures are the cross-implementation contract: the scene-builder's vamctl reads the same file
and tests against the same five files, so a drift in either reader fails somewhere. Time and process
liveness are injected, so every rule is checked at its boundary rather than "roughly now".
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import lease, procs
from vam_mcp.lease import (
    TTL_S,
    LeaseError,
    Requester,
    acquire,
    conversation_id,
    heartbeat,
    holder_valid,
    iso,
    nearest_claude_ancestor,
    read_doc,
    release,
    session_identity,
    set_human,
    status,
)

FIXTURES = Path(__file__).parent / "fixtures" / "lease"
T0 = datetime(2026, 10, 8, 21, 0, 0, tzinfo=UTC)
LIVE = {101, 102, 103, 104}


def alive(pid: int) -> bool:
    return pid in LIVE


def at(seconds: float = 0) -> lease.Clock:
    return lambda: T0 + timedelta(seconds=seconds)


def me(n: int, label: str = "") -> Requester:
    return Requester(session=f"claude:{n}", pid=n, label=label)


def load_fixture(name: str, tmp_path: Path, *, now: datetime = T0, pid: int = 101) -> Path:
    """Copy a fixture into place, substituting the spec's placeholders."""
    doc = json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    def fill(entry: dict[str, Any] | None) -> None:
        if not entry:
            return
        for key in ("acquired_utc", "heartbeat_utc", "since_utc"):
            if entry.get(key) == "NOW":
                entry[key] = iso(now)
        if entry.get("expires_utc") == "NOW+4H":
            entry["expires_utc"] = iso(now + timedelta(hours=4))
        if entry.get("pid") == 0 and entry.get("kind") != "human":
            entry["pid"] = pid

    fill(doc["holder"])
    for q in doc["queue"]:
        fill(q)
    path = tmp_path / "claude_coord" / "vam_lease.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.fixture
def path(tmp_path: Path) -> Path:
    p = tmp_path / "claude_coord" / "vam_lease.json"
    p.parent.mkdir(parents=True)
    return p


class TestConformanceWithTheCanonicalFixtures:
    def test_every_fixture_is_classified_as_its_name_says(self, tmp_path: Path) -> None:
        expected = {
            "free.json": False,
            "held-valid.json": True,
            "held-stale.json": False,  # heartbeat in 2000: stale at any date
            "human.json": True,  # expires four hours after NOW
            "queued.json": True,
        }
        for name, held in expected.items():
            p = load_fixture(name, tmp_path / name)
            assert (status(p, now=at(), alive=alive)["holder"] is not None) is held, name

    def test_a_third_session_queues_BEHIND_the_existing_waiter(self, tmp_path: Path) -> None:
        p = load_fixture("queued.json", tmp_path, pid=101)
        result = acquire(p, me(103), now=at(), alive=alive)
        assert not result.granted
        assert result.position == 2

    def test_a_stale_holder_is_FREE_and_taking_it_bumps_the_generation(
        self, tmp_path: Path
    ) -> None:
        p = load_fixture("held-stale.json", tmp_path)
        result = acquire(p, me(101), now=at(), alive=alive)
        assert result.granted
        assert result.generation == 6
        assert result.generations_since is None  # never held it before

    def test_an_agent_queues_behind_a_HUMAN_however_old_its_heartbeat(self, tmp_path: Path) -> None:
        p = load_fixture("human.json", tmp_path)
        result = acquire(p, me(101), now=at(), alive=alive)
        assert not result.granted and result.position == 1

    def test_every_fixture_parses_without_loss(self) -> None:
        for f in sorted(FIXTURES.glob("*.json")):
            raw = json.loads(f.read_text(encoding="utf-8"))
            assert raw["version"] == 1, f.name
            assert set(raw) <= set(read_doc(f)), f.name


class TestValidity:
    def test_the_TTL_boundary(self) -> None:
        holder = {"kind": "agent", "pid": 101, "heartbeat_utc": iso(T0)}
        assert holder_valid(holder, T0 + timedelta(seconds=TTL_S - 1), alive)
        assert not holder_valid(holder, T0 + timedelta(seconds=TTL_S), alive)

    def test_a_DEAD_holder_is_free_even_with_a_fresh_heartbeat(self) -> None:
        assert not holder_valid({"kind": "agent", "pid": 999, "heartbeat_utc": iso(T0)}, T0, alive)

    def test_a_malformed_holder_is_free(self) -> None:
        assert not holder_valid(
            {"kind": "agent", "pid": "101", "heartbeat_utc": iso(T0)}, T0, alive
        )
        assert not holder_valid(
            {"kind": "agent", "pid": 101, "heartbeat_utc": "yesterday"}, T0, alive
        )


class TestAcquire:
    def test_a_free_lease_is_granted_and_a_second_session_QUEUES(self, path: Path) -> None:
        first = acquire(path, me(101), now=at(), alive=alive)
        second = acquire(path, me(102), now=at(1), alive=alive)
        assert first.granted and not second.granted
        assert second.position == 1
        assert second.holder is not None and second.holder["session"] == "claude:101"

    def test_a_valid_lease_is_NEVER_taken_from_its_holder(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        for t in (1, 60, TTL_S - 1):
            assert not acquire(path, me(102), now=at(t), alive=alive).granted

    def test_re_acquiring_refreshes_the_heartbeat_without_bumping_the_generation(
        self, path: Path
    ) -> None:
        g = acquire(path, me(101), now=at(), alive=alive).generation
        again = acquire(path, me(101), now=at(500), alive=alive)
        assert again.granted and again.generation == g
        # ...so it is still valid 500 s after the ORIGINAL heartbeat would have lapsed
        assert not acquire(path, me(102), now=at(500 + TTL_S - 1), alive=alive).granted

    def test_FIFO_only_the_head_of_the_queue_may_take_a_freed_lease(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        acquire(path, me(102), now=at(1), alive=alive)
        acquire(path, me(103), now=at(2), alive=alive)
        release(path, "claude:101")
        assert not acquire(path, me(103), now=at(3), alive=alive).granted  # not at the head
        assert acquire(path, me(102), now=at(4), alive=alive).granted
        assert read_doc(path)["queue"][0]["session"] == "claude:103"

    def test_a_DEAD_waiter_at_the_head_does_not_block_the_queue(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        acquire(path, Requester("claude:900", 900), now=at(1), alive=lambda p: True)  # dies later
        acquire(path, me(102), now=at(2), alive=alive)
        release(path, "claude:101")
        assert acquire(path, me(102), now=at(3), alive=alive).granted


class TestGenerations:
    def test_release_then_reacquire_with_NOBODY_between_reports_zero(self, path: Path) -> None:
        g = acquire(path, me(101), now=at(), alive=alive).generation
        release(path, "claude:101")
        again = acquire(path, me(101), now=at(10), alive=alive)
        assert again.generation == g
        assert again.generations_since == 0
        assert not again.used_by_someone_else

    def test_the_spec_example_you_at_5_others_at_6_and_7_you_now_at_8_is_2(
        self, path: Path
    ) -> None:
        doc = lease.empty_doc()
        doc["generation"] = 4
        path.write_text(json.dumps(doc), encoding="utf-8")
        for who in (101, 102, 103):  # 5, 6, 7
            assert acquire(path, me(who), now=at(), alive=alive).granted
            release(path, f"claude:{who}")
        result = acquire(path, me(101), now=at(), alive=alive)
        assert result.generation == 8
        assert result.generations_since == 2
        assert "reload your scene" in result.advice()


class TestHeartbeatAndRelease:
    def test_only_the_holder_can_heartbeat_or_release(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        assert not heartbeat(path, "claude:102", now=at(5))
        assert not release(path, "claude:102")
        assert read_doc(path)["holder"]["session"] == "claude:101"
        assert heartbeat(path, "claude:101", now=at(5))
        assert read_doc(path)["holder"]["heartbeat_utc"] == iso(T0 + timedelta(seconds=5))
        assert release(path, "claude:101")
        assert read_doc(path)["holder"] is None

    def test_releasing_also_leaves_the_queue(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        acquire(path, me(102), now=at(), alive=alive)
        release(path, "claude:102")
        assert read_doc(path)["queue"] == []

    def test_each_acquisition_has_its_own_hold_id(self, path: Path) -> None:
        # D-096, review round 1: a hold taken again by the same session in the same second is
        # another acquisition, and says so.
        first = acquire(path, me(101), now=at(), alive=alive)
        assert first.taken and first.hold and read_doc(path)["holder"]["hold_id"] == first.hold
        refreshed = acquire(path, me(101), now=at(1), alive=alive)
        assert not refreshed.taken and refreshed.hold == ""  # nothing new was taken
        assert release(path, "claude:101")
        again = acquire(path, me(101), now=at(), alive=alive)
        assert again.taken and again.hold not in ("", first.hold)
        queued = acquire(path, me(102), now=at(), alive=alive)
        assert queued.queued and queued.hold == read_doc(path)["queue"][0]["hold_id"]
        assert queued.hold != again.hold
        assert acquire(path, me(102), now=at(), alive=alive).hold == ""  # queued already

    def test_the_status_view_shows_no_hold_id(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        acquire(path, me(102), now=at(), alive=alive)
        doc = read_doc(path)
        assert "hold_id" in doc["holder"] and "hold_id" in doc["queue"][0]  # in the file
        view = lease.status(path, now=at(), alive=alive)
        assert view["holder"]["session"] == "claude:101" and "hold_id" not in view["holder"]
        assert [q["session"] for q in view["queue"]] == ["claude:102"]
        assert "hold_id" not in view["queue"][0]

    def test_release_ONLY_ends_that_one_acquisition(self, path: Path) -> None:
        first = acquire(path, me(101), now=at(), alive=alive).hold
        assert release(path, "claude:101")
        acquire(path, me(101), now=at(), alive=alive)  # taken again, same second
        assert not release(path, "claude:101", only=first)
        assert read_doc(path)["holder"]["session"] == "claude:101"
        now_held = read_doc(path)["holder"]["hold_id"]
        entry = acquire(path, me(102), now=at(), alive=alive).hold
        assert not release(path, "claude:102", only="another")  # not its entry: kept
        assert [q["session"] for q in read_doc(path)["queue"]] == ["claude:102"]
        assert not release(path, "claude:102", only=entry)  # its own entry: dropped
        assert read_doc(path)["queue"] == []
        assert release(path, "claude:101", only=now_held)
        assert read_doc(path)["holder"] is None


class TestHuman:
    def test_the_human_PREEMPTS_an_agent_who_is_then_told_on_reacquire(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        set_human(path, True, now=at(1))
        assert not acquire(path, me(101), now=at(2), alive=alive).granted
        set_human(path, False, now=at(3))
        back = acquire(path, me(101), now=at(4), alive=alive)
        assert back.granted and back.used_by_someone_else

    def test_turning_human_off_never_clears_an_AGENT(self, path: Path) -> None:
        acquire(path, me(101), now=at(), alive=alive)
        set_human(path, False, now=at(1))
        assert read_doc(path)["holder"]["session"] == "claude:101"


class TestTheFileItself:
    def test_unknown_fields_survive_a_write(self, path: Path) -> None:
        doc = lease.empty_doc()
        doc["future_field"] = {"keep": True}
        path.write_text(json.dumps(doc), encoding="utf-8")
        acquire(path, me(101), now=at(), alive=alive)
        assert json.loads(path.read_text(encoding="utf-8"))["future_field"] == {"keep": True}

    def test_a_NEWER_version_is_never_written(self, path: Path) -> None:
        doc = lease.empty_doc()
        doc["version"] = 2
        original = json.dumps(doc)
        path.write_text(original, encoding="utf-8")
        with pytest.raises(LeaseError, match="v2"):
            acquire(path, me(101), now=at(), alive=alive)
        assert path.read_text(encoding="utf-8") == original

    def test_a_corrupt_file_is_FREE_and_gets_overwritten(self, path: Path) -> None:
        path.write_text("{not json", encoding="utf-8")
        assert acquire(path, me(101), now=at(), alive=alive).granted
        assert read_doc(path)["holder"]["session"] == "claude:101"

    def test_a_held_lock_times_out_loudly(self, path: Path) -> None:
        lock = path.with_name(path.name + ".lock")
        lock.write_text("", encoding="utf-8")
        with pytest.raises(LeaseError, match="could not lock"), lease.locked(path, timeout=0.2):
            pass

    def test_a_STALE_lock_is_broken(self, path: Path) -> None:
        lock = path.with_name(path.name + ".lock")
        lock.write_text("", encoding="utf-8")
        old = time.time() - 60
        os.utime(lock, (old, old))
        with lease.locked(path, timeout=0.5):
            pass
        assert not lock.exists()

    def test_a_WINDOWS_pending_delete_is_contention_not_a_crash(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Seen in CI (windows, py3.11): one of 8 concurrent acquirers died with PermissionError.
        # On Windows, O_CREAT|O_EXCL on a lock file another holder is DELETING fails with
        # ERROR_ACCESS_DENIED, not ERROR_FILE_EXISTS -- it is the same contention, and the caller
        # must wait for the lock, not crash out of acquire().
        real_open = os.open
        calls = {"n": 0}

        def flaky_open(file: Any, flags: int, *a: Any) -> int:
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError(13, "Permission denied", str(file))
            return real_open(file, flags, *a)

        monkeypatch.setattr(os, "open", flaky_open)
        with lease.locked(path, timeout=2.0, retry=0.01):
            pass
        assert calls["n"] == 2

    def test_a_WINDOWS_reader_holding_the_file_does_not_lose_a_WRITE(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Seen in CI (windows, py3.12, PR #63): `status()` reads lease.json WITHOUT the lock (by
        # design: every writer ends in os.replace). On Windows an open handle makes os.replace onto
        # that file fail with ERROR_ACCESS_DENIED, so a release raced by another session's
        # vam_health was LOST -- "the lease outlived the only session that held it". A reader
        # holds the file for one read, so the writer waits a moment instead of failing.
        real_replace = os.replace
        calls = {"n": 0}

        def busy_then_free(src: Any, dst: Any) -> None:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError(13, "Access is denied", str(dst))
            real_replace(src, dst)

        monkeypatch.setattr(os, "replace", busy_then_free)
        lease.write_doc(path, {**lease.empty_doc(), "generation": 7})
        assert calls["n"] == 3
        assert json.loads(path.read_text(encoding="utf-8"))["generation"] == 7

    def test_a_WINDOWS_replace_that_NEVER_frees_still_fails_loudly(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Bounded: a file held forever (or a real ACL denial) must surface, not hang the caller.
        def denied(src: Any, dst: Any) -> None:
            raise PermissionError(13, "Access is denied", str(dst))

        monkeypatch.setattr(lease, "REPLACE_TIMEOUT_S", 0.05)
        monkeypatch.setattr(os, "replace", denied)
        with pytest.raises(PermissionError):
            lease.write_doc(path, lease.empty_doc())

    def test_concurrent_acquirers_get_EXACTLY_one_grant(self, path: Path) -> None:
        results: list[bool] = []
        start = threading.Barrier(8)

        def go(n: int) -> None:
            start.wait()
            results.append(
                acquire(path, Requester(f"claude:{n}", n), now=at(), alive=lambda p: True).granted
            )

        threads = [threading.Thread(target=go, args=(n,)) for n in range(200, 208)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        assert sorted(results) == [False] * 7 + [True]
        assert len(read_doc(path)["queue"]) == 7


class TestIdentity:
    TABLE = {
        50: (40, "python.exe"),  # the proxy / vamctl
        40: (30, "bash.exe"),
        30: (20, "claude.exe"),  # the session
        20: (10, "claude.exe"),  # an OUTER claude: the nearest one wins
        10: (0, "explorer.exe"),
    }

    def test_the_NEAREST_claude_ancestor(self) -> None:
        assert nearest_claude_ancestor(50, self.TABLE) == 30

    def test_no_claude_ancestor(self) -> None:
        assert nearest_claude_ancestor(10, self.TABLE) is None

    def test_a_cycle_terminates(self) -> None:
        assert nearest_claude_ancestor(1, {1: (2, "a"), 2: (1, "b")}) is None

    def test_session_identity(self) -> None:
        assert session_identity({}, start_pid=50, table=self.TABLE) == ("claude:30", 30)
        assert (
            session_identity({"VAM_LEASE_SESSION": "mine"}, start_pid=50, table=self.TABLE)[0]
            == "mine"
        )
        assert session_identity({}, start_pid=10, table=self.TABLE) == ("proc:10", 10)

    def test_a_vam_mcp_call_process_is_the_same_session_as_the_mcp_server(self) -> None:
        # The undo stack and the lease are keyed by this id (D-059), so a `python -m vam_mcp call`
        # the session runs (pid 60, a sibling of the MCP server proxy, pid 50) must resolve to the
        # SAME session, while a hand-run script outside Claude gets its own `proc:<pid>`.
        table = {**self.TABLE, 60: (40, "python.exe"), 70: (10, "python.exe")}
        assert session_identity({}, start_pid=60, table=table)[0] == "claude:30"
        assert session_identity({}, start_pid=50, table=table)[0] == "claude:30"
        assert session_identity({}, start_pid=70, table=table)[0] == "proc:70"

    def test_the_CONVERSATION_is_Claude_Codes_session_id_when_it_is_sane(self) -> None:
        # G-019: it outlives the claude PROCESS (measured: `--resume` keeps it), so a launch record
        # can name it. Anything odd counts as absent -- it ends up in a shared file and messages.
        sid = "f7a6f66d-d052-4627-9dbb-0d14c22b9a4c"
        assert conversation_id({"CLAUDE_CODE_SESSION_ID": sid}) == sid
        assert conversation_id({"CLAUDE_CODE_SESSION_ID": f"  {sid}\n"}) == sid
        assert conversation_id({"CLAUDE_CODE_SESSION_ID": "x" * 128}) == "x" * 128
        assert conversation_id({}) == ""
        for bad in (
            "",
            "   ",
            "a b",
            "../x",
            "-lead",
            ".lead",
            "x" * 129,
            "id;rm",
            "\u00e9t\u00e9",
        ):
            assert conversation_id({"CLAUDE_CODE_SESSION_ID": bad}) == "", bad

    def test_a_requester_carries_no_conversation_unless_given_one(self) -> None:
        assert Requester("claude:1", 1).conversation == ""
        assert Requester("claude:1", 1, conversation="c").conversation == "c"

    def test_the_REAL_process_table_finds_this_process_and_pid_alive_agrees(self) -> None:
        table = lease.process_table()
        assert os.getpid() in table
        assert procs.pid_alive(os.getpid())
        assert not procs.pid_alive(0)


class TestAQueuedPidReusedByAnotherProcess:
    """#312 review, I2: a queue entry lapsed only when its pid was dead, and a pid Windows cannot
    open reads as alive. A session queues, its hub crashes (no release), its claude exits, and a
    SYSTEM or elevated process gets the pid: a ghost at the head of the queue for good, so nobody
    takes the lease. Entries now carry the queued process's creation time."""

    GHOST = 900

    @pytest.fixture
    def ghost(self, path: Path) -> Path:
        doc = lease.empty_doc()
        doc["queue"] = [
            {
                "session": f"claude:{self.GHOST}",
                "pid": self.GHOST,
                "via": "vam-mcp",
                "since_utc": iso(T0),
                "started": 111,
            }
        ]
        lease.write_doc(path, doc)
        return path

    @staticmethod
    def _seam(monkeypatch: pytest.MonkeyPatch, answers: dict[int, int | None]) -> None:
        monkeypatch.setattr(lease, "process_started", lambda pid: answers.get(pid))

    def _everyone_alive(self, pid: int) -> bool:
        return pid == self.GHOST or alive(pid)  # access denied reads as alive (pid_alive)

    @pytest.mark.parametrize("now_started", [procs.UNKNOWN, 222], ids=["denied", "another-time"])
    def test_a_reused_pid_leaves_the_queue(
        self, ghost: Path, monkeypatch: pytest.MonkeyPatch, now_started: int
    ) -> None:
        self._seam(monkeypatch, {self.GHOST: now_started})
        result = acquire(ghost, me(101), now=at(1), alive=self._everyone_alive)
        assert result.granted, result
        assert [q["session"] for q in read_doc(ghost)["queue"]] == []
        assert status(ghost, now=at(1), alive=self._everyone_alive)["queue"] == []

    def test_the_same_process_keeps_its_place(
        self, ghost: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._seam(monkeypatch, {self.GHOST: 111})
        result = acquire(ghost, me(101), now=at(1), alive=self._everyone_alive)
        assert not result.granted and result.position == 2

    def test_a_queued_session_records_its_creation_time(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._seam(monkeypatch, {102: 4242})
        acquire(path, me(101), now=at(), alive=alive)
        acquire(path, me(102), now=at(1), alive=alive)
        (entry,) = read_doc(path)["queue"]
        assert entry["session"] == "claude:102" and entry["started"] == 4242

    @pytest.mark.parametrize(("age", "kept"), [(TTL_S - 1, True), (TTL_S + 1, False)])
    def test_an_unreadable_entry_without_a_time_lapses_after_the_ttl(
        self, ghost: Path, monkeypatch: pytest.MonkeyPatch, age: float, kept: bool
    ) -> None:
        """An entry another writer queued without a time (vamctl): Windows cannot say who has its
        pid now, so it is believed only for the holder's TTL, then it lapses."""
        doc = read_doc(ghost)
        del doc["queue"][0]["started"]
        lease.write_doc(ghost, doc)
        self._seam(monkeypatch, {self.GHOST: procs.UNKNOWN})
        result = acquire(ghost, me(101), now=at(age), alive=self._everyone_alive)
        assert result.granted is (not kept)


def test_fixtures_directory_is_complete() -> None:
    # The spec names six; a missing one is a contract the other reader cannot test against.
    assert sorted(p.name for p in FIXTURES.glob("*.json")) == [
        "free.json",
        "held-stale.json",
        "held-valid.json",
        "human.json",
        "launched-conversation.json",
        "queued.json",
    ]


def test_read_doc_strict_raises_where_read_doc_would_say_free(tmp_path: Path) -> None:
    # Review of the memory monitor (I1): a lease read mid-replace must not read as "no record".
    path = tmp_path / "vam_lease.json"
    assert lease.read_doc_strict(path) == lease.empty_doc()  # absent IS empty
    path.write_text("{ not json", encoding="utf-8")
    assert lease.read_doc(path)["vam"]["pid"] is None  # the lenient read: looks free
    with pytest.raises(lease.LeaseError):
        lease.read_doc_strict(path)
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(lease.LeaseError):
        lease.read_doc_strict(path)
    doc = lease.empty_doc()
    doc["vam"] = {"pid": 7, "launched_by": "claude:1"}
    lease.write_doc(path, doc)
    assert lease.read_doc_strict(path)["vam"]["pid"] == 7
