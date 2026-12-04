# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P7-09: launch and close VaM, lease-aware.

Design: docs/superpowers/specs/2026-10-09-vam-launch-close-design.md.

The lease's `vam` block was never written, so "never close a VaM you did not launch" was enforced by
memory alone. These are COMMANDS, not hub tools (D-032: the hub never launches or closes VaM).
Every rule is tested against injected process effects -- zero VaM. TestReviewOfP709 is the code
review of P7-09: each test pins a way the first version could leave an untracked or wrongly-killed
VaM, or lose the crash evidence it exists to keep.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from vam_mcp import lease
from vam_mcp.cli import run_cli
from vam_mcp.vam_process import (
    ProcessOps,
    VamProcessError,
    close_vam,
    launch_vam,
    vam_status,
)

ME = "claude:111"
OTHER = "claude:222"
NOW = datetime(2026, 10, 9, 20, 0, tzinfo=UTC)


@dataclass
class FakeOS:
    running: dict[int, str] = field(default_factory=dict)  # pid -> process name
    started: dict[int, int] = field(default_factory=dict)  # pid -> creation time
    events: list[str] = field(default_factory=list)  # copy/launch/terminate, in order
    launched: list[list[str]] = field(default_factory=list)
    terminated: list[int] = field(default_factory=list)
    kill_fails: bool = False
    enumeration_fails: bool = False
    next_pid: int = 5000
    clock: int = 100

    def ops(self) -> ProcessOps:
        return ProcessOps(
            vam_pids=self._vam_pids,
            is_vam=lambda pid: self.running.get(pid) == "VaM.exe",
            started=lambda pid: self.started.get(pid),
            launch=self._launch,
            terminate=self._terminate,
            copy=lambda src, dst: self.events.append(f"copy {src.name}"),
        )

    def _vam_pids(self) -> list[int]:
        if self.enumeration_fails:
            raise VamProcessError("could not enumerate processes")
        return sorted(p for p, n in self.running.items() if n == "VaM.exe")

    def _launch(self, exe: Path, args: list[str], cwd: Path) -> int:
        self.events.append("launch")
        self.launched.append([str(exe), *args])
        pid = self.next_pid
        self.running[pid] = "VaM.exe"
        self.clock += 1
        self.started[pid] = self.clock
        return pid

    def _terminate(self, pid: int) -> None:
        self.events.append("terminate")
        self.terminated.append(pid)
        if not self.kill_fails:
            self.running.pop(pid, None)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "VaM.exe").write_bytes(b"")
    (tmp_path / "VaM_Data").mkdir()
    (tmp_path / "logs").mkdir()
    return tmp_path


def _scene(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")


def _lease(root: Path) -> Path:
    return root / "claude_coord" / "vam_lease.json"


def _alive(pid: int) -> bool:
    return pid in (os.getpid(), 111, 222, 333)


def _write(root: Path, doc: dict[str, object]) -> None:
    path = _lease(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lease.write_doc(path, doc)


def _hold(root: Path, session: str, pid: int, *, kind: str = "agent", age_s: float = 0) -> None:
    doc = lease.empty_doc()
    beat = lease.iso(NOW - timedelta(seconds=age_s))
    doc["holder"] = {
        "session": session,
        "pid": pid,
        "kind": kind,
        "label": "x",
        "via": "vam-mcp",
        "acquired_utc": beat,
        "heartbeat_utc": beat,
    }
    if kind == "human":  # a live hold: a human one with no expiry has lapsed (D7)
        doc["holder"]["expires_utc"] = lease.iso(NOW + timedelta(hours=4))
    _write(root, doc)


def _queue(root: Path, session: str, pid: int) -> None:
    doc = lease.read_doc(_lease(root))
    doc["queue"] = [{"session": session, "pid": pid, "label": "q", "since_utc": lease.iso(NOW)}]
    _write(root, doc)


def _launch(
    root: Path,
    fake: FakeOS,
    session: str = ME,
    scene: str | None = None,
    log: Path | None = None,
    conversation: str = "",
    launcher_pid: int | None = None,
) -> dict[str, object]:
    return launch_vam(
        root,
        _lease(root),
        session,
        fake.ops(),
        scene=scene,
        log=log,
        now=lambda: NOW,
        alive=_alive,
        conversation=conversation,
        launcher_pid=launcher_pid,
    )


def _close(
    root: Path, fake: FakeOS, session: str = ME, conversation: str = ""
) -> dict[str, object]:
    return close_vam(
        root,
        _lease(root),
        session,
        fake.ops(),
        now=lambda: NOW,
        alive=_alive,
        conversation=conversation,
    )


class TestLaunch:
    def test_it_records_WHO_launched_WHICH_pid_and_WHEN_it_started(self, root: Path) -> None:
        fake = FakeOS()
        _scene(root, "Saves/scene/GothTrad.json")
        out = _launch(root, fake, scene="Saves/scene/GothTrad.json")
        doc = lease.read_doc(_lease(root))
        assert doc["vam"] == {
            "pid": 5000,
            "launched_by": ME,
            "started": 101,
            "vrmode": "None",
            # Spec 2026-11-20: the -logFile, so keepLogs finds it after a crash or hub restart.
            "log": str((root / "logs" / "vam_mcp_launch.log").resolve()),
        }
        assert out["pid"] == 5000
        args = fake.launched[0]
        assert "-vrmode" in args and "None" in args
        assert "--vpb.vds.scene=Saves/scene/GothTrad.json" in args

    def test_NEVER_a_second_instance(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"})
        with pytest.raises(VamProcessError, match="4242"):
            _launch(root, fake)
        assert fake.launched == []

    def test_never_over_ANOTHER_sessions_valid_hold(self, root: Path) -> None:
        _hold(root, OTHER, 222)
        fake = FakeOS()
        with pytest.raises(VamProcessError, match="holds"):
            _launch(root, fake)
        assert fake.launched == []

    def test_my_own_hold_does_not_block_me(self, root: Path) -> None:
        _hold(root, ME, 111)
        assert _launch(root, FakeOS())["pid"] == 5000

    @pytest.mark.parametrize(
        "scene",
        [
            "C:/x/scene.json",
            "../scene.json",
            "Saves/../x.json",
            "Custom/x.json",
            "Saves\\..\\x.json",
            "//host/share/Saves/x.json",
            "Saves",
            "Saves/",
            "Saves/scene/x.txt",
            'Saves/scene/a".json',
            "Saves/scene/a\nb.json",
        ],
    )
    def test_a_scene_outside_Saves_or_not_a_scene_is_refused(self, root: Path, scene: str) -> None:
        fake = FakeOS()
        with pytest.raises(VamProcessError, match="scene"):
            _launch(root, fake, scene=scene)
        assert fake.launched == []

    def test_an_EXISTING_scene_outside_Saves_is_still_refused(self, root: Path) -> None:
        # Sweep vam-launch-close: "Custom/x.json" above is also refused for not existing, so the
        # Saves-only rule was never what refused it. Here the file exists.
        fake = FakeOS()
        _scene(root, "Custom/x.json")
        with pytest.raises(VamProcessError, match="under Saves"):
            _launch(root, fake, scene="Custom/x.json")
        assert fake.launched == []

    def test_a_lowercase_saves_is_accepted_on_a_case_insensitive_filesystem(
        self, root: Path
    ) -> None:
        fake = FakeOS()
        _scene(root, "saves/scene/x.json")
        _launch(root, fake, scene="saves/scene/x.json")
        assert "--vpb.vds.scene=saves/scene/x.json" in fake.launched[0]

    def test_an_existing_scene_named_with_BACKSLASHES_is_found(self, root: Path) -> None:
        # The existence check reads the path as the launch argument does (backslashes folded), so
        # it holds on a filesystem where '\' is not a separator too.
        fake = FakeOS()
        _scene(root, "Saves/scene/GothTrad.json")
        _launch(root, fake, scene=r"Saves\scene\GothTrad.json")
        assert "--vpb.vds.scene=Saves/scene/GothTrad.json" in fake.launched[0]

    def test_the_tool_says_the_scene_must_exist(self) -> None:
        from vam_mcp.router import hub_tool_definitions

        schema = {d.name: d for d in hub_tool_definitions()}["vam_process"].input_schema
        assert "exists" in schema["properties"]["path"]["description"]

    def test_a_scene_that_does_not_exist_is_refused_before_anything_starts(
        self, root: Path
    ) -> None:
        # Task 13 follow-up: VaM opens its default scene for a path that is not there, silently,
        # so a mistyped path looked like a successful launch of the wrong scene.
        fake = FakeOS()
        with pytest.raises(VamProcessError, match="no scene file"):
            _launch(root, fake, scene="Saves/scene/NoSuchScene.json")
        assert fake.launched == []


class TestReviewOfP709:
    """Code review of P7-09: each one is a way the first version failed its own rules."""

    def test_the_previous_log_is_copied_BEFORE_the_launch(self, root: Path) -> None:
        (root / "logs" / "vam_mcp_launch.log").write_text("crash", encoding="utf-8")
        fake = FakeOS()
        _launch(root, fake)
        assert fake.events == ["copy vam_mcp_launch.log", "launch"]

    def test_a_REFUSED_launch_touches_no_evidence(self, root: Path) -> None:
        (root / "logs" / "vam_mcp_launch.log").write_text("crash", encoding="utf-8")
        fake = FakeOS(running={4242: "VaM.exe"})
        with pytest.raises(VamProcessError):
            _launch(root, fake)
        assert fake.events == []

    def test_a_RELATIVE_log_is_anchored_in_the_VaM_root(self, root: Path) -> None:
        # VaM's cwd is the root: a CLI-relative copy would preserve a DIFFERENT file than VaM
        # writes.
        fake = FakeOS()
        out = _launch(root, fake, log=Path("logs/mine.log"))
        assert Path(str(out["log"])) == (root / "logs" / "mine.log").resolve()
        assert str((root / "logs" / "mine.log").resolve()) in fake.launched[0]

    @pytest.mark.parametrize("log", ["../outside.log", "ABSOLUTE_OUTSIDE", "logs/x.txt"])
    def test_a_log_outside_the_root_or_not_a_log_is_refused(self, root: Path, log: str) -> None:
        # VaM TRUNCATES its -logFile: pointed at any file, it would destroy it. The absolute case is
        # built from the test's own dir: "C:/..." is RELATIVE on POSIX (CI found that).
        fake = FakeOS()
        path = root.parent / "important.log" if log == "ABSOLUTE_OUTSIDE" else Path(log)
        with pytest.raises(VamProcessError, match="log"):
            _launch(root, fake, log=path)
        assert fake.launched == []

    def test_a_NEWER_lease_file_is_refused_BEFORE_spawning(self, root: Path) -> None:
        doc = lease.empty_doc()
        doc["version"] = lease.VERSION + 1
        _lease(root).parent.mkdir(parents=True, exist_ok=True)
        _lease(root).write_text(json.dumps(doc), encoding="utf-8")
        fake = FakeOS()
        with pytest.raises(VamProcessError, match="newer"):
            _launch(root, fake)
        assert fake.launched == []

    def test_a_null_vam_block_is_tolerated(self, root: Path) -> None:
        doc = lease.empty_doc()
        doc["vam"] = None
        _write(root, doc)
        assert _launch(root, FakeOS())["pid"] == 5000

    def test_a_QUEUE_blocks_launch_and_close(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake)
        _queue(root, OTHER, 222)
        with pytest.raises(VamProcessError, match="queued"):
            _close(root, fake)
        fake.running.clear()
        with pytest.raises(VamProcessError, match="queued"):
            _launch(root, fake)

    def test_the_HOLDER_launches_even_with_a_queue_behind_it(self, root: Path) -> None:
        # Found live 2026-11-13: a session HOLDING the lease was refused "1 session(s) are queued",
        # fell back to a launcher that records no pid, and the lease file kept a stale one. The
        # queued session is waiting FOR the holder; the holder starting VaM costs it nothing.
        _hold(root, ME, 111)
        _queue(root, OTHER, 222)
        fake = FakeOS()
        assert _launch(root, fake)["pid"] == 5000
        assert lease.read_doc(_lease(root))["vam"]["launched_by"] == ME

    def test_a_HUMAN_lease_never_lets_a_session_skip_the_queue(self, root: Path) -> None:
        # Review M3: a human hold never expires, and a session whose id happens to be the human's
        # (VAM_LEASE_SESSION=human) must not launch past a queue on the user's own lease.
        _hold(root, "human", 0, kind="human")
        _queue(root, OTHER, 222)
        fake = FakeOS()
        with pytest.raises(VamProcessError, match="queued"):
            _launch(root, fake, session="human")
        assert fake.launched == []

    def test_an_EXPIRED_hold_of_mine_does_not_let_me_jump_the_queue(self, root: Path) -> None:
        _hold(root, ME, 111, age_s=lease.TTL_S + 60)  # heartbeat past the TTL: no longer the holder
        _queue(root, OTHER, 222)
        fake = FakeOS()
        with pytest.raises(VamProcessError, match="queued"):
            _launch(root, fake)
        assert fake.launched == []

    def test_the_HOLDER_still_cannot_CLOSE_while_someone_is_queued(self, root: Path) -> None:
        # Unchanged on purpose: the next session may want the running VaM (project rule: never
        # close while another session holds the lease or is queued).
        _hold(root, ME, 111)
        fake = FakeOS()
        _launch(root, fake)
        _queue(root, OTHER, 222)
        with pytest.raises(VamProcessError, match="queued"):
            _close(root, fake)
        assert fake.terminated == []

    def test_a_HUMAN_holder_blocks_and_an_EXPIRED_agent_does_not(self, root: Path) -> None:
        _hold(root, "human", 0, kind="human")
        with pytest.raises(VamProcessError, match="holds"):
            _launch(root, FakeOS())
        _hold(root, OTHER, 222, age_s=lease.TTL_S + 60)  # heartbeat past the TTL
        assert _launch(root, FakeOS())["pid"] == 5000

    def test_launch_and_close_BUMP_the_generation(self, root: Path) -> None:
        # A session that held VaM before must learn on its next acquire that VaM was restarted.
        fake = FakeOS()
        _launch(root, fake)
        g1 = lease.read_doc(_lease(root))["generation"]
        _close(root, fake)
        g2 = lease.read_doc(_lease(root))["generation"]
        assert (g1, g2) == (1, 2)

    def test_a_proc_identity_cannot_launch_what_it_could_never_close(self, root: Path) -> None:
        with pytest.raises(VamProcessError, match="VAM_LEASE_SESSION"):
            _launch(root, FakeOS(), session="proc:4321")

    def test_process_enumeration_failing_is_a_REFUSAL_not_no_vam(self, root: Path) -> None:
        fake = FakeOS(enumeration_fails=True)
        with pytest.raises(VamProcessError, match="enumerate"):
            _launch(root, fake)
        assert fake.launched == []

    def test_a_SAME_NAME_reused_pid_is_never_killed(self, root: Path) -> None:
        # Our VaM crashed; the user started theirs and Windows handed it the same pid.
        fake = FakeOS()
        _launch(root, fake)
        fake.started[5000] = 999  # a different process now owns pid 5000 -- also VaM.exe
        out = _close(root, fake)
        assert fake.terminated == []
        assert out["closed"] is None
        assert lease.read_doc(_lease(root))["vam"]["pid"] is None

    def test_a_FAILED_kill_keeps_the_record_and_says_so(self, root: Path) -> None:
        fake = FakeOS(kill_fails=True)
        _launch(root, fake)
        with pytest.raises(VamProcessError, match="still running"):
            _close(root, fake)
        assert lease.read_doc(_lease(root))["vam"]["pid"] == 5000


class TestClose:
    def test_it_closes_what_I_launched_and_clears_the_lease(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake)
        out = _close(root, fake)
        assert fake.terminated == [5000]
        vam = lease.read_doc(_lease(root))["vam"]
        assert vam["pid"] is None and vam["launched_by"] is None
        assert out["closed"] == 5000

    def test_NEVER_a_VaM_someone_else_launched(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=OTHER)
        with pytest.raises(VamProcessError, match="launched by"):
            _close(root, fake)
        assert fake.terminated == []

    def test_never_while_someone_else_HOLDS_it(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake)
        doc = lease.read_doc(_lease(root))
        doc["holder"] = {
            "session": OTHER,
            "pid": 222,
            "kind": "agent",
            "heartbeat_utc": lease.iso(NOW),
            "acquired_utc": lease.iso(NOW),
        }
        _write(root, doc)
        with pytest.raises(VamProcessError, match="holds"):
            _close(root, fake)
        assert fake.terminated == []

    def test_a_pid_reused_by_ANOTHER_program_is_never_killed(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake)
        fake.running[5000] = "notepad.exe"
        out = _close(root, fake)
        assert fake.terminated == []
        assert out["closed"] is None

    def test_nothing_recorded_means_nothing_to_close(self, root: Path) -> None:
        with pytest.raises(VamProcessError, match="no VaM"):
            _close(root, FakeOS(running={4242: "VaM.exe"}))


CONV = "f7a6f66d-d052-4627-9dbb-0d14c22b9a4c"
GONE = "claude:999"  # the launching claude process, since replaced (999 is not alive)
SWAPPED = "claude:333"  # the same conversation in its new claude process (alive)


class TestTheSameConversationAfterAProcessSwap:
    """G-019: the desktop app replaced a session's claude process, so its `claude:<pid>` changed
    and it could no longer close the VaM it launched. The conversation id survives the swap."""

    def test_a_launch_records_the_conversation_and_the_launcher_pid(self, root: Path) -> None:
        _launch(root, FakeOS(), session=GONE, conversation=CONV, launcher_pid=999)
        vam = lease.read_doc(_lease(root))["vam"]
        assert vam["conversation"] == CONV and vam["launcher_pid"] == 999

    def test_a_conversation_without_a_launcher_pid_is_not_recorded(self, root: Path) -> None:
        # Nothing could later prove the launcher gone, so the record would only mislead.
        _launch(root, FakeOS(), session=GONE, conversation=CONV)
        assert "conversation" not in lease.read_doc(_lease(root))["vam"]

    def test_a_malformed_conversation_is_not_recorded(self, root: Path) -> None:
        _launch(root, FakeOS(), session=GONE, conversation="a b/../c", launcher_pid=999)
        assert "conversation" not in lease.read_doc(_lease(root))["vam"]

    def test_an_EMPTY_recorded_conversation_matches_nobody(self, root: Path) -> None:
        # A hand-edited record: "" must never match a caller that has no conversation either.
        fake = FakeOS()
        _launch(root, fake, session=GONE)
        doc = lease.read_doc(_lease(root))
        doc["vam"]["conversation"] = ""
        doc["vam"]["launcher_pid"] = 999
        _write(root, doc)
        with pytest.raises(VamProcessError, match="launched by"):
            _close(root, fake, session=SWAPPED, conversation="")
        assert fake.terminated == []

    def test_the_same_conversation_closes_it_once_the_old_process_is_gone(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        out = _close(root, fake, session=SWAPPED, conversation=CONV)
        assert fake.terminated == [5000]
        assert out["closed"] == 5000 and out["adopted_from"] == GONE
        assert lease.read_doc(_lease(root))["vam"]["pid"] is None

    def test_not_while_the_launching_process_is_still_alive(self, root: Path) -> None:
        # Two live processes sharing a conversation stay distinct: the launcher keeps it.
        fake = FakeOS()
        _launch(root, fake, session=OTHER, conversation=CONV, launcher_pid=222)
        with pytest.raises(VamProcessError, match="still running"):
            _close(root, fake, session=SWAPPED, conversation=CONV)
        assert fake.terminated == []

    def test_another_conversation_is_refused_and_says_so(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        with pytest.raises(VamProcessError, match="launched by.*different conversation"):
            _close(root, fake, session=SWAPPED, conversation="another-conversation")
        assert fake.terminated == []

    def test_a_caller_with_no_conversation_is_refused_and_says_so(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        with pytest.raises(VamProcessError, match="launched by.*no Claude conversation id"):
            _close(root, fake, session=SWAPPED, conversation="")
        assert fake.terminated == []

    def test_an_old_record_without_the_fields_is_refused_and_says_so(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=GONE)
        with pytest.raises(VamProcessError, match="launched by.*no conversation and launcher"):
            _close(root, fake, session=SWAPPED, conversation=CONV)
        assert fake.terminated == []

    def test_an_OVERRIDE_identity_records_no_launcher(self, root: Path) -> None:
        # Review I1: with VAM_LEASE_SESSION the pid is the short-lived command's own, dead as soon
        # as it returns -- recorded, it would let any process of the conversation take over.
        _launch(root, FakeOS(), session="mine", conversation=CONV, launcher_pid=os.getpid())
        vam = lease.read_doc(_lease(root))["vam"]
        assert "conversation" not in vam and "launcher_pid" not in vam

    def test_a_proc_identity_cannot_take_over(self, root: Path) -> None:
        # Review M3: a process with no claude ancestor but an inherited conversation id.
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        with pytest.raises(VamProcessError, match="launched by"):
            _close(root, fake, session="proc:4444", conversation=CONV)
        assert fake.terminated == []

    def test_a_record_naming_no_launcher_is_never_taken_over(self, root: Path) -> None:
        # Review M2: hand-edited, launched_by null -- it used to reply adopted_from "None".
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        doc = lease.read_doc(_lease(root))
        doc["vam"]["launched_by"] = None
        _write(root, doc)
        with pytest.raises(VamProcessError, match="launched by"):
            _close(root, fake, session=SWAPPED, conversation=CONV)
        assert fake.terminated == []

    @pytest.mark.parametrize("bad_pid", ["999", True, None, 1.5, 0, -5])
    def test_a_launcher_pid_that_is_not_an_int_is_refused(
        self, root: Path, bad_pid: object
    ) -> None:
        # True is an int to isinstance -- and pid 1 is not alive here, so it would adopt.
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        doc = lease.read_doc(_lease(root))
        doc["vam"]["launcher_pid"] = bad_pid
        _write(root, doc)
        with pytest.raises(VamProcessError, match="launched by"):
            _close(root, fake, session=SWAPPED, conversation=CONV)
        assert fake.terminated == []

    def test_a_REUSED_launcher_pid_is_a_different_process(self, root: Path) -> None:
        # Review I3: a dead launcher's pid handed to an unrelated claude makes its identity EQUAL
        # launched_by. The recorded start time tells the two processes apart.
        fake = FakeOS(started={222: 50})
        _launch(root, fake, session=OTHER, launcher_pid=222)
        assert lease.read_doc(_lease(root))["vam"]["launcher_started"] == 50
        fake.started[222] = 77  # pid 222 is now a different process
        with pytest.raises(VamProcessError, match="different process"):
            _close(root, fake, session=OTHER)
        assert fake.terminated == []

    def test_the_SAME_launcher_process_still_closes(self, root: Path) -> None:
        fake = FakeOS(started={222: 50})
        _launch(root, fake, session=OTHER, launcher_pid=222)
        assert _close(root, fake, session=OTHER)["closed"] == 5000

    def test_an_unreadable_start_time_does_not_lock_the_launcher_out(self, root: Path) -> None:
        fake = FakeOS(started={222: 50})
        _launch(root, fake, session=OTHER, launcher_pid=222)
        del fake.started[222]  # cannot be read now (access, a race): not proof of a stranger
        assert _close(root, fake, session=OTHER)["closed"] == 5000

    def test_a_live_pid_that_is_a_NEW_process_does_not_block_the_take_over(
        self, root: Path
    ) -> None:
        # The launcher (222, start 50) died; an unrelated process now has pid 222 (start 77).
        fake = FakeOS(started={222: 50})
        _launch(root, fake, session=OTHER, conversation=CONV, launcher_pid=222)
        fake.started[222] = 77
        out = _close(root, fake, session=SWAPPED, conversation=CONV)
        assert out["closed"] == 5000 and out["adopted_from"] == OTHER

    def test_a_launcher_pid_reused_by_a_process_windows_will_not_open_is_taken_over(
        self, root: Path
    ) -> None:
        """#312 review, I2 (the launcher case): the launcher (222, start 50) died and a SYSTEM or
        elevated process got pid 222. Windows will not open it, so it reads as alive and its start
        time as unreadable, and the same conversation was refused "still running" for good. The
        time WAS readable when recorded (the user's own claude), so unreadable now means another
        process."""
        fake = FakeOS(started={222: 50})
        _launch(root, fake, session=OTHER, conversation=CONV, launcher_pid=222)
        del fake.started[222]  # alive (_alive), but its start time cannot be read now
        out = _close(root, fake, session=SWAPPED, conversation=CONV)
        assert out["closed"] == 5000 and out["adopted_from"] == OTHER

    def test_the_SPEC_fixture_is_taken_over_by_the_same_conversation(self, root: Path) -> None:
        # The conformance fixture other readers test against: launcher 1111 is gone.
        src = Path(__file__).parent / "fixtures" / "lease" / "launched-conversation.json"
        doc = json.loads(src.read_text(encoding="utf-8"))
        _write(root, doc)
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: doc["vam"]["started"]})
        out = _close(root, fake, session=SWAPPED, conversation=doc["vam"]["conversation"])
        assert out["closed"] == 4242 and out["adopted_from"] == "claude:1111"

    def test_adopting_still_respects_another_sessions_hold(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=GONE, conversation=CONV, launcher_pid=999)
        doc = lease.read_doc(_lease(root))
        doc["holder"] = {
            "session": OTHER,
            "pid": 222,
            "kind": "agent",
            "heartbeat_utc": lease.iso(NOW),
            "acquired_utc": lease.iso(NOW),
        }
        _write(root, doc)
        with pytest.raises(VamProcessError, match="holds"):
            _close(root, fake, session=SWAPPED, conversation=CONV)
        assert fake.terminated == []


def test_status_reports_an_UNTRACKED_instance(root: Path) -> None:
    fake = FakeOS(running={4242: "VaM.exe"})
    st = vam_status(_lease(root), fake.ops())
    assert st["untracked"] == [4242]
    assert st["vam"]["pid"] is None


class TestCli:
    @pytest.mark.parametrize("command", ["launch", "close"])
    def test_the_users_own_hold_cannot_be_borrowed_to_launch_or_close(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        command: str,
    ) -> None:
        # Pre-release cleanup A, from Task 3's review: VAM_LEASE_SESSION=human made the CLI act AS
        # the user's own hold, which `_others_using` reads as "mine", so an agent's shell could
        # launch or close VaM under the user. The one identity rule refuses it before anything.
        from vam_mcp import vam_process

        fake = FakeOS()
        monkeypatch.setattr(vam_process, "real_ops", fake.ops)
        monkeypatch.setattr(vam_process, "pid_alive", lambda pid: False)
        if command == "close":
            _launch(root, fake, session="human")  # a VaM recorded as launched by "human"
            fake.launched.clear()
        lease.set_human(_lease(root), True, hours=1)  # the user is at the controls
        before = _lease(root).read_bytes()
        env = {"VAM_LEASE_SESSION": "human"}
        code = run_cli(["vam", command, "--vam-root", str(root)], env=env)
        out = capsys.readouterr().out
        assert code == 1
        assert out.startswith("refused:") and "reserved for the user's own hold" in out
        assert fake.launched == [] and fake.terminated == []
        assert _lease(root).read_bytes() == before

    def test_a_path_that_is_not_a_VaM_root_is_refused(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert run_cli(["vam", "status", "--vam-root", str(tmp_path)], env={}) == 1
        assert "not a VaM install" in capsys.readouterr().out

    @pytest.mark.parametrize("holder_alive", [False, True])
    def test_the_CLI_launch_asks_the_patchable_liveness_check(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, holder_alive: bool
    ) -> None:
        # Review of the Task 13 follow-up: only close was pinned; launch's per-call lookup was not.
        # Another session holds the lease NOW: a live holder blocks the launch, a dead one does not.
        from vam_mcp import vam_process

        fake = FakeOS()
        monkeypatch.setattr(vam_process, "real_ops", fake.ops)
        monkeypatch.setattr(vam_process, "pid_alive", lambda pid: holder_alive)
        monkeypatch.setattr(lease, "session_identity", lambda env=None, **_: (ME, 111))
        doc = lease.empty_doc()
        beat = lease.iso(lease.utc_now())
        doc["holder"] = {
            "session": OTHER,
            "pid": 222,
            "kind": "agent",
            "label": "x",
            "via": "vam-mcp",
            "acquired_utc": beat,
            "heartbeat_utc": beat,
        }
        _write(root, doc)
        code = run_cli(["vam", "launch", "--vam-root", str(root)], env={})
        assert (code == 0) is (not holder_alive)
        assert (fake.launched == []) is holder_alive

    @pytest.mark.parametrize("launcher_alive", [False, True])
    def test_the_CLI_close_asks_the_patchable_liveness_check(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, launcher_alive: bool
    ) -> None:
        # Task 13 follow-up: `vam close` from the CLI used the REAL pid_alive, bound as a default
        # argument at definition time, so the test below failed whenever a real process answered
        # to pid 999 (Windows ignores a pid's low two bits). The check is looked up per call now.
        from vam_mcp import vam_process

        fake = FakeOS()
        monkeypatch.setattr(vam_process, "real_ops", fake.ops)
        monkeypatch.setattr(vam_process, "pid_alive", lambda pid: launcher_alive)
        who = {"id": (GONE, 999)}
        monkeypatch.setattr(lease, "session_identity", lambda env=None, **_: who["id"])
        env = {"CLAUDE_CODE_SESSION_ID": CONV}
        assert run_cli(["vam", "launch", "--vam-root", str(root)], env=env) == 0
        who["id"] = (SWAPPED, 333)
        code = run_cli(["vam", "close", "--vam-root", str(root)], env=env)
        # A launcher that is still alive is another live session: never adopted, never closed.
        assert (code == 0) is (not launcher_alive)
        assert fake.terminated == ([] if launcher_alive else [5000])

    def test_launch_and_close_carry_the_CONVERSATION_from_the_environment(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # G-019: the CLI is the other launcher; it must record what the tool records.
        from vam_mcp import vam_process

        fake = FakeOS()
        monkeypatch.setattr(vam_process, "real_ops", fake.ops)
        monkeypatch.setattr(vam_process, "pid_alive", lambda pid: False)  # launcher 999 is gone
        who = {"id": (GONE, 999)}  # the claude ancestor the walk would find
        monkeypatch.setattr(lease, "session_identity", lambda env=None, **_: who["id"])
        env = {"CLAUDE_CODE_SESSION_ID": CONV}
        assert run_cli(["vam", "launch", "--vam-root", str(root)], env=env) == 0
        vam = lease.read_doc(_lease(root))["vam"]
        assert vam["conversation"] == CONV and vam["launcher_pid"] == 999
        # The claude process was replaced: a new identity, the same conversation, launcher gone.
        who["id"] = (SWAPPED, 333)
        assert run_cli(["vam", "close", "--vam-root", str(root)], env=env) == 0
        assert fake.terminated == [5000]


# --- refusal audit phase 6a (#55): a recorded desktop launch -------------------------------------


def _record(tmp_path: Path, vam: dict[str, object]) -> Path:
    path = tmp_path / "lease.json"
    path.write_text(json.dumps({"vam": vam}), encoding="utf-8")
    return path


def _ops_for(pid: int, started: int) -> ProcessOps:
    return ProcessOps(
        vam_pids=lambda: [pid],
        is_vam=lambda p: p == pid,
        started=lambda p: started if p == pid else None,
        launch=lambda exe, args, cwd: pid,
        terminate=lambda p: None,
        copy=lambda src, dst: None,
    )


def test_a_desktop_launch_this_hub_recorded_is_evidence(tmp_path: Path) -> None:
    from vam_mcp.vam_process import recorded_desktop_launch

    lease_file = _record(tmp_path, {"pid": 42, "started": 7, "vrmode": "None"})
    assert recorded_desktop_launch(lease_file, _ops_for(42, 7)) is True


@pytest.mark.parametrize(
    ("vam", "pid", "started"),
    [
        ({"pid": 42, "started": 7, "vrmode": "None"}, 42, 8),  # the pid was reused
        ({"pid": 42, "started": 7, "vrmode": "None"}, 43, 7),  # another VaM is running
        ({"pid": 42, "started": 7, "vrmode": "OpenVR"}, 42, 7),  # launched in VR
        ({"pid": 42, "started": 7}, 42, 7),  # no mode recorded: not evidence
        ({}, 42, 7),  # nothing recorded
    ],
)
def test_anything_else_is_not_evidence(
    tmp_path: Path, vam: dict[str, object], pid: int, started: int
) -> None:
    from vam_mcp.vam_process import recorded_desktop_launch

    assert recorded_desktop_launch(_record(tmp_path, vam), _ops_for(pid, started)) is False


def test_a_second_vam_beside_ours_is_not_evidence(tmp_path: Path) -> None:
    # Review of phase 6a, M1: the bridge could be talking to the other one, maybe in VR.
    from vam_mcp.vam_process import recorded_desktop_launch

    ops = _ops_for(42, 7)
    two = ProcessOps(
        vam_pids=lambda: [42, 99],
        is_vam=ops.is_vam,
        started=ops.started,
        launch=ops.launch,
        terminate=ops.terminate,
        copy=ops.copy,
    )
    lease_file = _record(tmp_path, {"pid": 42, "started": 7, "vrmode": "None"})
    assert recorded_desktop_launch(lease_file, two) is False


# --- refusal audit phase 6b: force close (#68) and a VR launch (#70) -----------------------------


def _force(root: Path, fake: FakeOS, session: str = ME) -> dict[str, object]:
    return close_vam(
        root, _lease(root), session, fake.ops(), now=lambda: NOW, alive=_alive, force=True
    )


class TestForceClose:
    def test_without_force_the_refusal_names_it(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"})
        with pytest.raises(VamProcessError, match="force: true"):
            _close(root, fake)

    def test_a_vam_another_session_launched_names_force_too(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=OTHER)
        with pytest.raises(VamProcessError, match="force: true"):
            _close(root, fake)
        assert fake.terminated == []

    def test_force_closes_the_one_vam_the_user_started(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: 9})
        out = _force(root, fake)
        assert fake.terminated == [4242] and out["closed"] == 4242 and out["forced"] is True

    def test_force_closes_a_vam_another_session_launched_once_it_is_idle(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake, session=OTHER)
        out = _force(root, fake)
        assert fake.terminated == [5000] and out["closed"] == 5000
        vam = lease.read_doc(_lease(root))["vam"]
        assert vam["pid"] is None

    def test_force_never_closes_under_another_sessions_lease(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"})
        _hold(root, OTHER, 222)
        with pytest.raises(VamProcessError, match="holds"):
            _force(root, fake)
        assert fake.terminated == []

    def test_force_never_closes_while_a_session_is_queued(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"})
        _write(root, lease.empty_doc())
        _queue(root, OTHER, 222)
        with pytest.raises(VamProcessError, match="queued"):
            _force(root, fake)
        assert fake.terminated == []

    def test_force_never_closes_under_the_users_own_hold(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"})
        _hold(root, "human", 0, kind="human")
        with pytest.raises(VamProcessError):
            _force(root, fake)
        assert fake.terminated == []

    def test_force_with_two_vams_running_names_them_and_closes_none(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe", 4343: "VaM.exe"})
        with pytest.raises(VamProcessError, match="4242.*4343"):
            _force(root, fake)
        assert fake.terminated == []

    def test_a_stale_record_is_not_named_as_the_launcher(self, root: Path) -> None:
        # Found live (phase 6b): the lease still named an old, exited VaM's launcher, and the
        # force close reported it as the launcher of the VaM it actually closed.
        fake = FakeOS()
        _launch(root, fake, session=OTHER)
        fake.running.pop(5000)  # that VaM exited; the record stays
        fake.running[4242] = "VaM.exe"  # the user started another by hand
        out = _force(root, fake)
        assert out["closed"] == 4242
        assert "not recorded" in str(out["was_launched_by"])

    def test_force_with_nothing_running_says_so(self, root: Path) -> None:
        out = _force(root, FakeOS())
        assert out["closed"] is None


class TestVrLaunch:
    def test_vr_launches_with_openvr_and_records_it(self, root: Path) -> None:
        fake = FakeOS()
        launch_vam(root, _lease(root), ME, fake.ops(), now=lambda: NOW, alive=_alive, vr=True)
        args = fake.launched[0]
        assert args[args.index("-vrmode") + 1] == "OpenVR"
        assert lease.read_doc(_lease(root))["vam"]["vrmode"] == "OpenVR"

    def test_the_default_is_still_desktop(self, root: Path) -> None:
        fake = FakeOS()
        _launch(root, fake)
        args = fake.launched[0]
        assert args[args.index("-vrmode") + 1] == "None"


# --- force close with an EXPECTED target (task eval follow-up, review I4) -------------------------
# The eval harness closes the VaM its own agent launched. A record or a pid is not identity: a VaM
# that exited and another that reused its pid would be killed. The expectation is checked under the
# lease lock against the LIVE process's start time.


def _force_expect(root: Path, fake: FakeOS, pid: int, started: int | None) -> dict[str, object]:
    return close_vam(
        root, _lease(root), ME, fake.ops(), now=lambda: NOW, alive=_alive, force=True,
        expect=(pid, started),
    )  # fmt: skip


class TestForceCloseExpect:
    def test_it_closes_the_expected_vam(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: 9})
        out = _force_expect(root, fake, 4242, 9)
        assert fake.terminated == [4242] and out["closed"] == 4242

    def test_another_pid_is_not_closed(self, root: Path) -> None:
        fake = FakeOS(running={5151: "VaM.exe"}, started={5151: 9})
        with pytest.raises(VamProcessError, match="not the expected 4242"):
            _force_expect(root, fake, 4242, 9)
        assert fake.terminated == []

    def test_a_reused_pid_is_not_closed(self, root: Path) -> None:
        # The expected VaM exited and the user's own VaM got its pid: a later start time.
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: 20})
        with pytest.raises(VamProcessError, match="another process"):
            _force_expect(root, fake, 4242, 9)
        assert fake.terminated == []

    def test_a_start_time_that_came_back_through_a_json_double_still_matches(
        self, root: Path
    ) -> None:
        # Perf validation 2026-11-20: a FILETIME (~1.3e17) is past 2**53, so a client that parses
        # JSON numbers as doubles (PowerShell, a JS MCP client) reads ...312 as ...320 and sends
        # that back. It is the same process; refusing it would make expect_started unusable.
        real = 134396539785372312
        seen = int(float(real))
        assert seen != real
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: real})
        out = _force_expect(root, fake, 4242, seen)
        assert fake.terminated == [4242] and out["closed"] == 4242

    def test_a_double_rounding_never_hides_a_real_reuse(self, root: Path) -> None:
        real = 134396539785372312
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: real + 10_000_000})  # 1 s later
        with pytest.raises(VamProcessError, match="another process"):
            _force_expect(root, fake, 4242, int(float(real)))
        assert fake.terminated == []

    def test_no_start_time_to_check_means_nothing_is_closed(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: 9})
        with pytest.raises(VamProcessError, match="start time"):
            _force_expect(root, fake, 4242, None)
        assert fake.terminated == []

    def test_nothing_running_closes_nothing_and_says_so(self, root: Path) -> None:
        out = _force_expect(root, FakeOS(), 4242, 9)
        assert out["closed"] is None

    def test_an_expectation_needs_force(self, root: Path) -> None:
        fake = FakeOS(running={4242: "VaM.exe"}, started={4242: 9})
        with pytest.raises(VamProcessError, match="go with force"):
            close_vam(
                root, _lease(root), ME, fake.ops(), now=lambda: NOW, alive=_alive,
                expect=(4242, 9),
            )  # fmt: skip
        assert fake.terminated == []

    def test_the_expectation_binds_a_vam_this_session_launched_too(self, root: Path) -> None:
        # The plain close would take this session's own launch without looking at the
        # expectation: with one, the process check runs whoever launched it.
        fake = FakeOS()
        out = _launch(root, fake)
        pid = out["pid"]
        assert isinstance(pid, int)
        with pytest.raises(VamProcessError, match="another process"):
            _force_expect(root, fake, pid, fake.started[pid] + 1)
        assert fake.terminated == []


def test_force_with_our_own_STALE_record_closes_the_vam_that_is_running(root: Path) -> None:
    # Review of phase 6b, M1: our record named an exited VaM, so the ordinary path cleared it and
    # left the user's VaM open (closed: None). Force must close the one that runs.
    fake = FakeOS()
    _launch(root, fake)  # ours, pid 5000
    fake.running.pop(5000)
    fake.running[4242] = "VaM.exe"
    out = _force(root, fake)
    assert out["closed"] == 4242 and fake.terminated == [4242]


class TestCloseWithNothingRecorded:
    """Perf validation 2026-11-20: after a watchdog stop the record is cleared, and close {keepLogs}
    said "resend with force" although nothing was running and force could not help."""

    def test_nothing_running_says_so_and_never_suggests_force(self, root: Path) -> None:
        with pytest.raises(VamProcessError) as err:
            _close(root, FakeOS())
        assert "not running" in str(err.value) and "force" not in str(err.value)

    def test_after_a_watchdog_stop_it_names_where_the_logs_were_kept(self, root: Path) -> None:
        doc = lease.empty_doc()
        doc["lastRun"] = {
            "pid": 4242,
            "stoppedBy": "watchdog",
            "logs": {"folder": "C:/VaMX/Saves/vam_mcp/runs/watchdog-20261120T130820Z"},
        }
        _write(root, doc)
        with pytest.raises(VamProcessError) as err:
            _close(root, FakeOS())
        text = str(err.value)
        assert "watchdog" in text and "watchdog-20261120T130820Z" in text
        assert "force" not in text

    def test_an_untracked_vam_running_still_points_at_force(self, root: Path) -> None:
        with pytest.raises(VamProcessError, match="force: true"):
            _close(root, FakeOS(running={4242: "VaM.exe"}))
