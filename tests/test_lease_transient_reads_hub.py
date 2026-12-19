# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Above the lease module: what the hub and the CLI do when the lease file stays UNREADABLE past the
retry window, how long a best-effort lease call may wait, and what a session that leaves while a
lease call runs may leave behind.

Where a test needs the file unreadable, it is mostly made so for real, from every thread (the hub
reads the lease in worker threads, which `tests.lease_reads.unreadable_here` deliberately does not
reach): on Windows an open handle that shares nothing -- exactly a foreign process holding the file
without read sharing. The rule there: refuse retriably, or say "unreadable", never answer as if the
lease were free.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.lease_reads import unreadable_here
from tests.test_vam_process_tool import ME, OTHER, FakeOS, FakeVr
from vam_mcp import lease, vpb_adapter
from vam_mcp.cli import run_cli
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.lease import LeaseUnreadable, Requester
from vam_mcp.lease_gate import LeaseGate, SessionLeft
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse
from vam_mcp.vam_process import close_vam, launch_vam, vam_status

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@contextlib.contextmanager
def held_unreadable(path: Path) -> Iterator[None]:
    """`path` cannot be read by anyone until the block ends (see the module docstring)."""
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined, unused-ignore]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_READ, share mode 0 (nothing), OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value), "could not hold the file"
    try:
        yield
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


@pytest.fixture(autouse=True)
def _short_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that keeps failing gives up in 50 ms here instead of the real 1 s."""
    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 0.05)


def _record(**vam: Any) -> dict[str, Any]:
    doc = lease.empty_doc()
    doc["generation"] = 3
    doc["vam"] = {"pid": 5000, "launched_by": ME, "started": 5100, **vam}
    doc["lastRun"] = {"closedUtc": lease.iso(NOW), "pid": 41}
    doc["last_generation"] = {ME: 3}
    return doc


# -- vam_process: the functions the CLI and the tool share ----------------------------------------


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "VaM.exe").write_bytes(b"")
    (tmp_path / "VaM_Data").mkdir()
    (tmp_path / "logs").mkdir()
    (tmp_path / "claude_coord").mkdir()
    return tmp_path


def _lease_file(root: Path) -> Path:
    return root / "claude_coord" / "vam_lease.json"


def _alive(pid: int) -> bool:
    return pid in (os.getpid(), 111, 222)


def _launch(root: Path, fake: FakeOS) -> dict[str, Any]:
    return launch_vam(root, _lease_file(root), ME, fake.ops(), now=lambda: NOW, alive=_alive)


def _close(root: Path, fake: FakeOS) -> dict[str, Any]:
    return close_vam(root, _lease_file(root), ME, fake.ops(), now=lambda: NOW, alive=_alive)


def test_a_launch_that_cannot_read_the_lease_launches_NOTHING_and_writes_nothing(
    root: Path,
) -> None:
    lease.write_doc(_lease_file(root), _record(pid=None, started=None))
    before = _lease_file(root).read_bytes()
    fake = FakeOS()
    with held_unreadable(_lease_file(root)), pytest.raises(LeaseUnreadable):
        _launch(root, fake)
    assert fake.launched == []
    assert _lease_file(root).read_bytes() == before


def test_a_launch_whose_read_fails_for_a_moment_keeps_the_generations(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lease.write_doc(_lease_file(root), _record(pid=None, started=None))
    fake = FakeOS()
    met = unreadable_here(monkeypatch, _lease_file(root), reads=2)
    _launch(root, fake)
    assert len(met) == 2
    doc = lease.read_doc(_lease_file(root))
    assert doc["vam"]["pid"] == 5000
    assert doc["last_generation"] == {ME: 3}
    assert doc["generation"] == 4  # bumped from 3, not from an empty doc's 0


def test_a_close_that_cannot_read_the_lease_closes_NOTHING_and_writes_nothing(
    root: Path,
) -> None:
    fake = FakeOS()
    _launch(root, fake)
    before = _lease_file(root).read_bytes()
    with held_unreadable(_lease_file(root)), pytest.raises(LeaseUnreadable):
        _close(root, fake)
    assert fake.terminated == []
    assert _lease_file(root).read_bytes() == before


def test_status_that_cannot_read_the_lease_never_calls_the_recorded_VaM_untracked(
    root: Path,
) -> None:
    fake = FakeOS()
    _launch(root, fake)
    with held_unreadable(_lease_file(root)), pytest.raises(LeaseUnreadable):
        vam_status(_lease_file(root), fake.ops())


# -- the gate -------------------------------------------------------------------------------------


def _held_doc(session: str = OTHER, pid: int = 222) -> dict[str, Any]:
    doc = lease.empty_doc()
    doc["generation"] = 5
    t = lease.iso(datetime.now(UTC))
    doc["holder"] = {
        "session": session,
        "pid": pid,
        "kind": "agent",
        "label": "busy",
        "via": "vam-mcp",
        "acquired_utc": t,
        "heartbeat_utc": t,
    }
    return doc


def test_the_gate_status_says_UNREADABLE_never_free(tmp_path: Path) -> None:
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc())
    gate = LeaseGate(path, alive=lambda _pid: True)
    with held_unreadable(path):
        view = gate.status()
    # `available: true` beside `readable: false` would read as "free". Absent, not false: false
    # already means "no lease file, nothing is gated", which is not true here either.
    assert "available" not in view
    assert view["retriable"] is True
    assert view["readable"] is False
    assert "could not be read" in view["reasons"]["file"]
    assert "holder" not in view and "queue" not in view and "generation" not in view
    assert view["path"] == str(path)


def test_the_cli_human_lease_prints_the_refusal_instead_of_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc())
    before = path.read_bytes()
    with held_unreadable(path):
        code = run_cli(["lease", "human", "on"], env={"VAM_MCP_LEASE_FILE": str(path)})
    assert code == 1
    assert "could not be read" in capsys.readouterr().out
    assert path.read_bytes() == before


# -- the router -----------------------------------------------------------------------------------


@pytest.fixture
async def hub(tmp_path: Path) -> Any:
    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    fake = FakeOS()
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    registry.register(
        vpb_adapter.PROVIDER_ID, ProviderKind.ADAPTER, vpb_adapter.tool_declarations()
    )
    queue = SerialOpQueue()
    queue.start()
    transport = MockVamTransport()
    disp = CoreDispatcher(
        transport=transport, queue=queue, policy=PolicyEngine(), now=lambda: 1.0,
        registry=registry,
    )  # fmt: skip
    disp.write_scope = WriteScope(vam_root=root)
    path = tmp_path / "lease.json"
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    gate.bind("other", Requester(OTHER, 222))
    router = HubRouter(disp, registry, lease=gate, process_ops=fake.ops())
    router.temp_dir = tmp_path / "Temp"
    router.vr_ops = FakeVr().ops(fake)
    try:
        yield router, fake, path, transport
    finally:
        await router.detach_monitor()
        await queue.aclose()


def _is_retriable_unreadable(exc: HubToolError) -> None:
    assert exc.category == "lease_held", exc
    assert isinstance(exc.details, dict)
    assert exc.details["retriable"] is True
    assert exc.details["readable"] is False
    assert "could not be read" in str(exc.details["reason"])
    assert "could not be read" in str(exc)


@pytest.mark.parametrize("mode", ["status", "launch", "close", "wait"])
async def test_vam_process_refuses_RETRIABLY_when_the_lease_is_unreadable(
    hub: Any, mode: str
) -> None:
    router, fake, path, _transport = hub
    lease.write_doc(path, _record())
    fake.running[5000] = "VaM.exe"
    fake.started[5000] = 5100
    before = path.read_bytes()
    # A wait bounded at 1 s: one that went on without the lease would time out, not refuse.
    args: dict[str, Any] = {"mode": mode, **({"timeout": 1} if mode == "wait" else {})}
    with held_unreadable(path), pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_process", args)
    _is_retriable_unreadable(caught.value)
    assert fake.launched == [] and fake.terminated == []
    assert path.read_bytes() == before


async def test_a_gated_write_is_refused_retriably_and_reaches_NOTHING(hub: Any) -> None:
    router, _fake, path, transport = hub
    lease.write_doc(path, _held_doc())
    before = path.read_bytes()
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with held_unreadable(path), pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_core_set_param", args)
    _is_retriable_unreadable(caught.value)
    assert transport.sent_frames == []
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("vam_lease", {"mode": "acquire"}),
        ("vam_lease", {"mode": "release"}),
        ("vam_lease_human", {"state": "on"}),
    ],
)
async def test_the_lease_tools_refuse_retriably_and_write_nothing(
    hub: Any, tool: str, arguments: dict[str, Any]
) -> None:
    router, _fake, path, _transport = hub
    lease.write_doc(path, _held_doc())
    before = path.read_bytes()
    with held_unreadable(path), pytest.raises(HubToolError) as caught:
        await router.route("me", "c", tool, arguments)
    _is_retriable_unreadable(caught.value)
    assert path.read_bytes() == before


async def test_vam_health_says_the_lease_is_unreadable(hub: Any) -> None:
    router, _fake, path, _transport = hub
    lease.write_doc(path, _held_doc())
    with held_unreadable(path):
        out = await router.route("me", "c", "vam_health", {})
    assert "could not be read" in out["lease"]["reasons"]["file"]
    assert "holder" not in out["lease"]
    assert "available" not in out["lease"]  # unknown never reads as free
    assert out["lease"]["readable"] is False


async def test_vam_lease_status_never_says_available_when_unreadable(hub: Any) -> None:
    router, _fake, path, _transport = hub
    lease.write_doc(path, _held_doc())
    before = await router.route("me", "c", "vam_lease", {"mode": "status"})
    assert before["available"] is True  # the before-state: a readable lease says it
    with held_unreadable(path):
        out = await router.route("me", "c", "vam_lease", {"mode": "status"})
    assert "available" not in out
    assert out["readable"] is False and out["retriable"] is True
    assert out["you"] == ME


async def test_a_waiting_acquire_POLLS_THROUGH_an_unreadable_spell(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vam_mcp.router as router_mod

    monkeypatch.setattr(router_mod, "LEASE_POLL_S", 0.01)
    router, _fake, path, _transport = hub
    lease.write_doc(path, lease.empty_doc())
    real = LeaseGate.tool
    calls = {"n": 0}

    def flaky(self: LeaseGate, principal: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise LeaseUnreadable("the lease file could not be read right now (test)")
        return real(self, principal, arguments)

    monkeypatch.setattr(LeaseGate, "tool", flaky)
    out = await router.route("me", "c", "vam_lease", {"mode": "acquire", "wait_s": 5})
    assert out["granted"] is True
    assert calls["n"] == 3


async def test_a_waiting_acquire_still_unreadable_at_its_deadline_refuses(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vam_mcp.router as router_mod

    monkeypatch.setattr(router_mod, "LEASE_POLL_S", 0.01)
    router, _fake, path, _transport = hub
    lease.write_doc(path, lease.empty_doc())
    with held_unreadable(path), pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_lease", {"mode": "acquire", "wait_s": 0.2})
    _is_retriable_unreadable(caught.value)


async def test_a_ready_wait_says_VR_UNKNOWN_when_the_lease_became_unreadable(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vam_mcp.router as router_mod

    monkeypatch.setattr(router_mod, "VAM_WAIT_POLL_S", 0.0)
    router, _fake, path, transport = hub
    lease.write_doc(path, _record(vrmode="OpenVR"))
    with held_unreadable(path):
        pass  # a hold that cannot be made fails HERE, not in the callback below
    holding = contextlib.ExitStack()

    async def ready(_args: dict[str, Any]) -> VamResponse:
        holding.enter_context(held_unreadable(path))  # unreadable from here on
        return VamResponse(ok=True, content={"ready": True, "loading": False, "scene": "x"})

    transport.on_call("get_state", ready)
    with holding:
        out = await router.route("me", "c", "vam_process", {"mode": "wait", "timeout": 5})
    assert out["ready"] is True
    assert "could not be read" in out["reasons"]["vr"]
    assert "vr" not in out


async def test_vpb_load_stats_say_the_launch_time_is_unknown(hub: Any) -> None:
    router, _fake, path, _transport = hub
    lease.write_doc(path, _record())
    with held_unreadable(path):
        out = await router.route("me", "c", vpb_adapter.LOAD_STATS_TOOL, {})
    assert "could not be read" in out["reasons"]["since"]


async def test_a_readable_lease_adds_no_unknowns(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The before-state for the two above: with the file readable, neither note appears."""
    import vam_mcp.router as router_mod

    monkeypatch.setattr(router_mod, "VAM_WAIT_POLL_S", 0.0)
    router, _fake, path, transport = hub
    lease.write_doc(path, _record())
    transport.set_response("get_state", {"ready": True, "loading": False, "scene": "x"})
    out = await router.route("me", "c", "vam_process", {"mode": "wait", "timeout": 5})
    assert "vr" not in out.get("reasons", {})
    stats = await router.route("me", "c", vpb_adapter.LOAD_STATS_TOOL, {})
    assert "since" not in stats.get("reasons", {})
    assert json.loads(path.read_text(encoding="utf-8"))["vam"]["pid"] == 5000


def test_the_held_file_really_is_unreadable_and_comes_back(tmp_path: Path) -> None:
    """The instrument, validated against what it claims before anything trusts it."""
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc())
    with held_unreadable(path), pytest.raises(PermissionError):
        path.read_text(encoding="utf-8")
    assert lease.read_doc(path)["holder"]["session"] == OTHER


# -- how long a lease call may wait, and what a departed session may leave behind ------------------


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        # (A READ call's heartbeat touch is not here: it gives up after the short best-effort
        # window, so it waits too little to show a stall. That it runs off the loop is pinned by
        # test_no_lease_read_is_made_on_the_EVENT_LOOP_thread[touch].)
        ("vam_health", {}),
        ("vam_lease", {"mode": "status"}),
        ("vam_lease", {"mode": "acquire", "wait_s": 1}),
        ("vam_lease_human", {"state": "on"}),
        ("vam_core_set_param", {"atom": "Person", "storable": "g", "param": "x", "value": 1}),
    ],
)
async def test_an_unreadable_lease_never_STALLS_the_hubs_event_loop(
    hub: Any, monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]
) -> None:
    # Every session shares the hub's loop, so a lease read that waits out its retry window must wait
    # in a worker thread. A ticker on the loop shows any stall as a gap.
    import vam_mcp.router as router_mod

    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 0.5)
    monkeypatch.setattr(router_mod, "LEASE_POLL_S", 0.01)
    router, _fake, path, _transport = hub
    lease.write_doc(path, _held_doc())
    beats: list[float] = []
    done = asyncio.Event()

    async def ticker() -> None:
        while not done.is_set():
            beats.append(time.monotonic())
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0.02)
    started = time.monotonic()
    with held_unreadable(path), contextlib.suppress(HubToolError):
        await router.route("me", "c", tool, arguments)
    took = time.monotonic() - started
    await asyncio.sleep(0.03)  # a beat AFTER the call, or a stall at its very end shows no gap
    done.set()
    await task
    gaps = [b - a for a, b in zip(beats, beats[1:], strict=False)]
    assert took >= 0.45  # the read really waited out a window (else nothing was tested)
    assert max(gaps) < 0.25, f"the loop stalled {max(gaps):.3f}s during a {took:.2f}s call"


_ON_THE_LOOP_CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "health": ("vam_health", {}),
    "touch": ("vam_list_tools", {}),  # a READ: the gate refreshes the holder's heartbeat on it
    "status": ("vam_lease", {"mode": "status"}),
    "acquire": ("vam_lease", {"mode": "acquire"}),
    "acquire-wait": ("vam_lease", {"mode": "acquire", "wait_s": 1}),
    "release": ("vam_lease", {"mode": "release"}),
    "human": ("vam_lease_human", {"state": "on"}),
    "gated-write": (
        "vam_core_set_param",
        {"atom": "Person", "storable": "geometry", "param": "x", "value": 1},
    ),
    "launch-monitor": ("vam_process", {"mode": "launch", "monitor": {}}),
    "close": ("vam_process", {"mode": "close"}),
}


@pytest.mark.parametrize("call", sorted(_ON_THE_LOOP_CALLS))
async def test_no_lease_read_is_made_on_the_EVENT_LOOP_thread(
    hub: Any, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    # Every read of the lease file a routed call makes is made in a worker thread. `unreadable_here`
    # faults only the thread that installs it -- here the event loop's -- so a read made ON the loop
    # is recorded.
    from tests.test_vam_process_tool import _memory

    router, fake, path, transport = hub
    router.memory_ops = _memory()
    transport.set_response("set_param", {"ok": True})
    lease.write_doc(path, lease.empty_doc())
    if call in ("touch", "release"):
        await router.route("me", "c", "vam_lease", {"mode": "acquire"})
    if call == "close":
        # Launched, then released: the close takes the lease implicitly and GIVES IT BACK.
        await router.route("me", "c", "vam_process", {"mode": "launch"})
        await router.route("me", "c", "vam_lease", {"mode": "release"})
    met = unreadable_here(monkeypatch, path, reads=1_000_000)
    tool, arguments = _ON_THE_LOOP_CALLS[call]
    out = await router.route("me", "c", tool, arguments)
    assert met == [], f"{call}: {len(met)} lease read(s) made on the event loop"
    monkeypatch.undo()  # the seam off again, for this thread's own read below
    # The call really did its lease work (else "no read on the loop" is vacuous).
    doc = lease.read_doc(path)
    holder = (doc["holder"] or {}).get("session")
    checks: dict[str, Callable[[], bool]] = {
        "health": lambda: out["lease"]["generation"] == doc["generation"],
        "touch": lambda: holder == ME,
        "status": lambda: out["generation"] == doc["generation"],
        "acquire": lambda: out["granted"] is True and holder == ME,
        "acquire-wait": lambda: out["granted"] is True and holder == ME,
        "release": lambda: out["released"] is True and holder is None,
        "human": lambda: (doc["holder"] or {}).get("kind") == "human",
        "gated-write": lambda: holder == ME,
        "launch-monitor": lambda: out["monitor"]["active"] is True,
        "close": lambda: fake.terminated != [] and holder is None,
    }
    assert checks[call](), (call, out, doc["holder"])


def test_unbind_on_the_event_loop_reads_with_a_SHORT_window_and_says_when_it_could_not_release(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # shared_hub calls unbind on the loop, so its best-effort release gives up after LeaseGate's
    # short window (0.05 s); a release it could not make is logged, never silent. The FULL window is
    # 60 s here, so the bound leaves a slow runner 10 s of room and the full one cannot pass for the
    # short one.
    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 60.0)
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    started = time.monotonic()
    with held_unreadable(path), caplog.at_level("WARNING", logger="vam_mcp.lease_gate"):
        gate.unbind("me")
    assert time.monotonic() - started < 10.0
    assert any("could not release" in r.getMessage() for r in caplog.records)
    # The background release gets through once the file is readable again (joined, so this never
    # races it).
    _join_background_releases()
    assert lease.read_doc(path)["holder"] is None


def test_unbind_never_waits_long_for_a_LOCK_another_thread_holds(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # unbind's release first waits for the lock, which a worker thread can hold for a whole read
    # window, so that wait is the short one too. The full lock wait is 60 s here, so "short" is
    # anything well under it (see the test above).
    monkeypatch.setattr(lease, "LOCK_TIMEOUT_S", 60.0)
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    with lease.locked(path):  # "another session's worker", mid read-modify-write
        started = time.monotonic()
        with caplog.at_level("WARNING", logger="vam_mcp.lease_gate"):
            gate.unbind("me")
        took = time.monotonic() - started
        assert lease.read_doc(path)["holder"]["session"] == ME  # not while the lock is held
    assert took < 10.0, f"unbind waited {took:.2f}s for the lock on the event loop"
    assert any("could not release" in r.getMessage() for r in caplog.records)
    _join_background_releases()
    assert lease.read_doc(path)["holder"] is None  # the background release, once it is free


def test_a_heartbeat_touch_gives_up_on_an_unreadable_file_after_the_SHORT_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A touch is best-effort (the TTL is 600 s), and a READ call makes one. With the full window it
    # would hold the lock all that time, with every other lease call (and unbind) queued behind it.
    # The full window is 60 s here, the bound 10 s (see above).
    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 60.0)
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    started = time.monotonic()
    with held_unreadable(path):
        gate.touch("me")
    assert time.monotonic() - started < 10.0


async def test_a_lock_that_cannot_be_had_refuses_a_gated_call_RETRIABLY(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A lock timeout in the gate's acquire is the lease stopping the call before VaM, so it is
    # lease_held, retriable, and nothing is sent.
    monkeypatch.setattr(lease, "LOCK_TIMEOUT_S", 0.1)
    router, _fake, path, transport = hub
    lease.write_doc(path, lease.empty_doc())
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with lease.locked(path), pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_core_set_param", args)
    assert caught.value.category == "lease_held", caught.value
    assert isinstance(caught.value.details, dict) and caught.value.details["retriable"] is True
    assert "could not lock" in str(caught.value)
    assert transport.sent_frames == []
    assert lease.read_doc(path)["holder"] is None


async def test_the_routers_desktop_launch_check_RAISES_when_the_lease_is_unreadable(
    hub: Any,
) -> None:
    # The camera tool can say why only if the router's helper lets the error through.
    router, _fake, path, _transport = hub
    lease.write_doc(path, _record(vrmode="None"))
    with held_unreadable(path), pytest.raises(LeaseUnreadable):
        router._desktop_launch_recorded()


async def test_a_session_that_LEFT_while_its_lease_was_being_taken_is_not_left_holding_it(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The acquire runs in a worker thread, so the session's last proxy can leave (unbind, on the
    # loop) before it writes. A lease granted then would protect nobody until the TTL, with every
    # other session queued behind it.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, transport = hub
    gate = router.lease
    lease.write_doc(path, lease.empty_doc())
    real = lease.acquire  # what lease_gate imported

    def left_first(*a: Any, **kw: Any) -> Any:
        gate.unbind("me")  # the proxy leaves just before the acquire writes
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", left_first)
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_core_set_param", args)
    assert caught.value.category == "precondition_failed"  # a departed session's retry cannot win
    assert transport.sent_frames == []
    assert lease.read_doc(path)["holder"] is None


async def test_a_labelled_acquire_never_rebinds_a_principal_that_LEFT(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `vam_lease acquire {label}` re-binds the principal with its label, from the worker. That must
    # never put back one unbind has just removed: the ghost would keep the session's other proxies
    # from ever releasing on their detach.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, lease.empty_doc())
    real = lease.acquire  # what lease_gate imported

    def left_first(*a: Any, **kw: Any) -> Any:
        gate.unbind("me")
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", left_first)
    with contextlib.suppress(HubToolError):
        await router.route("me", "c", "vam_lease", {"mode": "acquire", "label": "batch"})
    assert gate.requester_of("me") is None
    assert lease.read_doc(path)["holder"] is None


async def test_a_WAITING_acquire_whose_session_left_stops_at_once_and_holds_nothing(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # There is nothing to wait for: the principal is unbound, so no later poll could take the lease
    # for it. The wait ends with the reason instead.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, lease.empty_doc())
    real = lease.acquire  # what lease_gate imported

    def left_first(*a: Any, **kw: Any) -> Any:
        gate.unbind("me")
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", left_first)
    started = time.monotonic()
    # It must stop at once, not at the wait's end: 60 s asked for, 10 s of room.
    out = await router.route("me", "c", "vam_lease", {"mode": "acquire", "wait_s": 60})
    assert time.monotonic() - started < 10.0
    assert out["granted"] is False and "connection" in out["advice"]
    assert lease.read_doc(path)["holder"] is None


async def test_a_labelled_acquire_from_a_principal_ALREADY_gone_binds_no_ghost(hub: Any) -> None:
    # The same guard from the other side: the unbind ran first (the call was already queued for a
    # worker thread), so the labelled acquire must not put the principal back.
    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, lease.empty_doc())
    gate.unbind("me")
    out = await router.route("me", "c", "vam_lease", {"mode": "acquire", "label": "batch"})
    assert gate.requester_of("me") is None
    # Nor does it take the lease, or queue for it, under a stand-in id of the hub's own (the hub's
    # pid lives as long as the hub, so such a queue entry would block everyone for the hub's life).
    assert out["granted"] is False
    doc = lease.read_doc(path)
    assert doc["holder"] is None and doc["queue"] == []
    # And nothing was taken and given back meanwhile -- no generation bump that tells every other
    # session "someone else used VaM".
    assert doc["generation"] == 0 and "hub:me" not in doc["last_generation"]


@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
async def test_a_gated_call_from_a_principal_ALREADY_gone_takes_nothing(
    hub: Any, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, transport = hub
    # Held: an attempt would QUEUE (then be dropped, leaving the same holder); free: it would be
    # GRANTED (then given back, bumping the generation).
    lease.write_doc(path, _held_doc() if held else lease.empty_doc())
    router.lease.unbind("me")
    before = path.read_bytes()
    attempted: list[Any] = []
    real = lease.acquire

    def spy(*a: Any, **kw: Any) -> Any:
        attempted.append(a)
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", spy)
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_core_set_param", args)
    assert caught.value.category == "precondition_failed"  # a departed session's retry cannot win
    assert transport.sent_frames == []
    # The acquire was never even attempted (with the lease held, the file alone cannot tell).
    assert attempted == []
    assert path.read_bytes() == before


def test_a_call_after_a_detach_the_HUB_CLOSE_caused_takes_nothing_either(tmp_path: Path) -> None:
    # A detach the hub's own close causes keeps the session's lease for its reattach, but it is a
    # departure like any other: a call still running afterwards takes nothing. Only the give-back
    # spares the close's.
    path = tmp_path / "lease.json"
    lease.write_doc(path, lease.empty_doc())
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    gate.hub_closing()
    gate.unbind("me")
    before = path.read_bytes()
    with pytest.raises(SessionLeft):
        gate.require("me")
    out = gate.tool("me", {"mode": "acquire", "label": "late"})
    assert out["granted"] is False
    assert gate.requester_of("me") is None
    assert path.read_bytes() == before


async def test_a_session_that_LEFT_while_QUEUED_is_taken_out_of_the_queue(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The give-back covers an acquire that QUEUED the session, not only a granted one: a queue entry
    # nobody will claim lapses only when its pid dies, which for a long-lived desktop app can be
    # hours, and everyone after it waits that long.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, _held_doc())
    real = lease.acquire  # what lease_gate imported

    def left_first(*a: Any, **kw: Any) -> Any:
        gate.unbind("me")
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", left_first)
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with pytest.raises(HubToolError):
        await router.route("me", "c", "vam_core_set_param", args)
    doc = lease.read_doc(path)
    assert doc["holder"]["session"] == OTHER
    assert doc["queue"] == []


def test_an_unbind_that_could_not_release_RETRIES_off_the_loop(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # unbind waits only a moment for the lock. A session it could not take out (holder or queue
    # entry) is released again in a background thread with the full read and replace windows, so a
    # queue entry does not wait for its pid's death.
    import threading

    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    holding, release_it = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with lease.locked(path):
            holding.set()
            release_it.wait(5)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    holding.wait(5)
    with caplog.at_level("WARNING", logger="vam_mcp.lease_gate"):
        gate.unbind("me")
    assert any("retrying in the background" in r.getMessage() for r in caplog.records)
    assert lease.read_doc(path)["holder"]["session"] == ME  # not yet: the lock is held
    release_it.set()
    holder.join()
    _join_background_releases()
    assert lease.read_doc(path)["holder"] is None


def _join_background_releases(timeout: float = 10.0) -> None:
    """Wait for the gate's background release threads, so an assertion after them is about what
    they DID, never about a thread that has not run yet."""
    import threading

    for t in threading.enumerate():
        if t.name.startswith("lease-release-"):
            t.join(timeout)
            assert not t.is_alive(), f"{t.name} still running after {timeout}s"


def test_a_background_release_retries_through_an_UNREADABLE_spell(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # One LeaseUnreadable does not end the background release: a file can be held for longer than a
    # read window, and a queue entry left behind would wait for its pid's death.
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    with held_unreadable(path):
        with caplog.at_level("WARNING", logger="vam_mcp.lease_gate"):
            gate.unbind("me")
        time.sleep(0.4)  # several background attempts meet the unreadable file
    _join_background_releases()
    assert lease.read_doc(path)["holder"] is None


def test_a_background_release_stops_when_the_HUB_closes(tmp_path: Path) -> None:
    # A daemon thread frozen at interpreter exit while it holds the lock leaves a lock file the next
    # hub waits out, so the release gives up once the hub is closing (the session reattaches to the
    # next hub and keeps its lease).
    import threading

    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    holding, release_it = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with lease.locked(path):
            holding.set()
            release_it.wait(5)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    holding.wait(5)
    gate.unbind("me")
    gate.hub_closing()
    release_it.set()
    holder.join()
    _join_background_releases()
    assert lease.read_doc(path)["holder"]["session"] == ME


async def test_a_principal_with_NO_identity_leaves_no_queue_entry_behind(hub: Any) -> None:
    # A principal with no binding is refused before the lease file is touched, so there is no entry
    # to leave behind.
    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, _held_doc())
    before = path.read_bytes()
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with pytest.raises(HubToolError, match="no session identity"):
        await router.route("anon", "c", "vam_core_set_param", args)
    assert path.read_bytes() == before
    gate.unbind("anon")
    _join_background_releases()
    assert path.read_bytes() == before


async def test_a_session_that_left_BEFORE_the_hub_began_closing_is_still_given_back(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A lease is kept only for a session the CLOSE detached (it reattaches to the next hub). One
    # that left on its own first is gone, and its grant is given back.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, lease.empty_doc())
    real = lease.acquire

    def left_then_closing(*a: Any, **kw: Any) -> Any:
        gate.unbind("me")
        gate.hub_closing()
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", left_then_closing)
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with pytest.raises(HubToolError):
        await router.route("me", "c", "vam_core_set_param", args)
    assert lease.read_doc(path)["holder"] is None


async def test_the_left_give_back_spares_a_session_that_REATTACHED_before_it_ran(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The give-back waits for the lock; a session back by the time it has it keeps its lease, as
    # with the background release.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, _transport = hub
    gate = router.lease
    lease.write_doc(path, lease.empty_doc())
    real_acquire, real_release = lease.acquire, lease.release

    def left_first(*a: Any, **kw: Any) -> Any:
        gate.unbind("me")
        return real_acquire(*a, **kw)

    def back_meanwhile(*a: Any, **kw: Any) -> Any:
        if "unless" in kw:  # the give-back (unbind's own release, earlier, passes no predicate)
            gate.bind("me-again", Requester(ME, 111))  # reattached while the give-back waited
        return real_release(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", left_first)
    monkeypatch.setattr(gate_mod, "release", back_meanwhile)
    args = {"atom": "Person", "storable": "geometry", "param": "x", "value": 1}
    with contextlib.suppress(HubToolError):
        await router.route("me", "c", "vam_core_set_param", args)
    assert (lease.read_doc(path)["holder"] or {}).get("session") == ME


def test_a_touch_and_a_give_back_whose_WRITE_is_blocked_never_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Past write_doc's replace wait comes a PermissionError (an OSError, not a LeaseError). Escaping
    # a touch, it would fail the READ call the touch rides on; escaping a give-back, which runs in a
    # close's `finally`, it would replace the close's own result. The touch's wait is the short one:
    # the default is 60 s here, with 10 s of room. The give-back uses the default, cut to 0.1 s so
    # the test is quick.
    import ctypes

    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined, unused-ignore]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = kernel32.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        monkeypatch.setattr(lease, "REPLACE_TIMEOUT_S", 60.0)
        started = time.monotonic()
        gate.touch("me")
        assert time.monotonic() - started < 10.0
        monkeypatch.setattr(lease, "REPLACE_TIMEOUT_S", 0.1)
        gate.give_back("me")
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def test_a_background_release_keeps_the_lease_of_a_session_that_REATTACHED(
    tmp_path: Path,
) -> None:
    import threading

    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    holding, release_it = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with lease.locked(path):
            holding.set()
            release_it.wait(5)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    holding.wait(5)
    gate.unbind("me")
    gate.bind("me-again", Requester(ME, 111))  # the session's proxy came back
    release_it.set()
    holder.join()
    _join_background_releases()
    assert lease.read_doc(path)["holder"]["session"] == ME


def test_a_refresh_in_flight_as_the_HUB_closes_keeps_the_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A session keeps its lease across a hub restart; the give-back for a session that left during
    # its acquire must not undo that for a call still running as the hub shuts down.
    import vam_mcp.lease_gate as gate_mod

    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    fired: list[str] = []
    gate.on_release = fired.append
    real = lease.acquire

    def closing_first(*a: Any, **kw: Any) -> Any:
        gate.hub_closing()
        gate.unbind("me")
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", closing_first)
    gate.require("me")
    assert lease.read_doc(path)["holder"]["session"] == ME
    assert fired == []


def test_a_heartbeat_touch_never_waits_long_for_the_LOCK(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The router awaits a touch before a READ call. It is best-effort, so its lock wait is bounded
    # like its read: the default is 60 s here, with 10 s of room.
    monkeypatch.setattr(lease, "LOCK_TIMEOUT_S", 60.0)
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    with lease.locked(path):
        started = time.monotonic()
        gate.touch("me")
        took = time.monotonic() - started
    assert took < 10.0, f"touch waited {took:.2f}s for the lock"


async def test_a_close_gives_back_by_the_SESSION_it_took_for(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The close gives back by the session it took the lease for, read before the acquire. Looked up
    # by principal when the call ENDS, one that unbound meanwhile (another proxy still carrying the
    # session) has no session, and the close would keep its lease.
    import vam_mcp.lease_gate as gate_mod

    router, _fake, path, _transport = hub
    gate = router.lease
    gate.bind("me-2", Requester(ME, 111))  # a second proxy of the same session
    lease.write_doc(path, lease.empty_doc())
    real = lease.acquire

    def leave_after(*a: Any, **kw: Any) -> Any:
        result = real(*a, **kw)
        gate.unbind("me")  # carried on by "me-2", so the lease is (rightly) kept for now
        return result

    monkeypatch.setattr(gate_mod, "acquire", leave_after)
    # The close itself is refused (its principal has no identity now); the give-back must not be.
    with pytest.raises(HubToolError, match="no identity"):
        await router.route("me", "c", "vam_process", {"mode": "close"})
    assert lease.read_doc(path)["generation"] > 0  # it really was taken
    assert lease.read_doc(path)["holder"] is None


def test_unbind_never_raises_or_waits_long_when_the_WRITE_is_blocked(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A scanner holding the file for READ (share-read) lets the read through but blocks os.replace.
    # write_doc's full wait would stall the loop, and its PermissionError must not escape the
    # detach, or shared_hub's session bookkeeping is skipped. The default is 60 s here, with 10 s of
    # room.
    import ctypes

    monkeypatch.setattr(lease, "REPLACE_TIMEOUT_S", 60.0)

    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined, unused-ignore]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_READ, FILE_SHARE_READ only, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    handle = kernel32.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        started = time.monotonic()
        with caplog.at_level("WARNING", logger="vam_mcp.lease_gate"):
            gate.unbind("me")
        took = time.monotonic() - started
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    assert took < 10.0, f"unbind took {took:.2f}s on the loop"
    assert any("could not release" in r.getMessage() for r in caplog.records)


def test_a_short_lock_timeout_is_SAID_exactly(tmp_path: Path) -> None:
    # Not rounded to "within 0.1s".
    path = tmp_path / "lease.json"
    with lease.locked(path), pytest.raises(lease.LeaseLockTimeout, match=r"within 0\.05s"):
        with lease.locked(path, timeout=0.05):
            pass


async def test_a_close_CANCELLED_while_its_lease_is_taken_still_gives_it_back(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A close takes the lease implicitly and gives it back when it ends. The acquire runs in a
    # worker thread, which a cancel (the user's Esc) does not stop, so the give-back must follow it
    # even then, or the session keeps a lease that protects nothing.
    import threading

    import vam_mcp.lease_gate as gate_mod

    router, fake, path, _transport = hub
    lease.write_doc(path, lease.empty_doc())
    real = lease.acquire  # what lease_gate imported
    entered, go_on = threading.Event(), threading.Event()

    def slow(*a: Any, **kw: Any) -> Any:
        entered.set()
        go_on.wait(5)
        return real(*a, **kw)

    monkeypatch.setattr(gate_mod, "acquire", slow)
    task = asyncio.create_task(router.route("me", "c", "vam_process", {"mode": "close"}))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    go_on.set()
    # The give-back runs once the acquire's thread is done. ONE read per look: with two, the acquire
    # can land between them ("free" from the first, "generation > 0" from the second), and the loop
    # would end before the give-back ran. The 30 s deadline is room for a slow runner.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        seen = lease.read_doc(path)
        if seen["holder"] is None and seen["generation"] > 0:
            break
        await asyncio.sleep(0.01)
    doc = lease.read_doc(path)
    assert doc["generation"] > 0  # the acquire really did take it (else nothing was tested)
    assert doc["holder"] is None
    assert fake.terminated == []


def test_give_back_says_when_it_could_not_release(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc(ME, 111))
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    with held_unreadable(path), caplog.at_level("WARNING", logger="vam_mcp.lease_gate"):
        gate.give_back("me")
    assert any("could not release" in r.getMessage() for r in caplog.records)


class _VamProcessReadsFail:
    """`vam_process`'s view of the lease module with only ITS read failing: the gate (which reads
    through `lease` itself) still takes the lease, so the refusal tested is vam_process's own."""

    def __getattr__(self, name: str) -> Any:
        return getattr(lease, name)

    @staticmethod
    def read_doc(path: Path, **_kw: Any) -> dict[str, Any]:
        raise LeaseUnreadable(f"the lease file {path} could not be read right now (test)")


@pytest.mark.parametrize("mode", ["launch", "close"])
async def test_vam_processs_OWN_read_failing_after_the_gate_took_the_lease_refuses_retriably(
    hub: Any, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # With the file itself unreadable, a launch or close is refused at the gate (the parametrized
    # test near the top); this one passes the gate.
    import vam_mcp.vam_process as vam_process_mod

    router, fake, path, _transport = hub
    lease.write_doc(path, _record())
    if mode == "close":
        fake.running[5000] = "VaM.exe"
        fake.started[5000] = 5100
    monkeypatch.setattr(vam_process_mod, "lease", _VamProcessReadsFail())
    with pytest.raises(HubToolError) as caught:
        await router.route("me", "c", "vam_process", {"mode": mode})
    _is_retriable_unreadable(caught.value)
    assert fake.launched == [] and fake.terminated == []
    doc = lease.read_doc(path)
    assert doc["vam"] == _record()["vam"]  # the record is untouched
    assert doc["lastRun"] == _record()["lastRun"]
    # A close is one-shot: the lease it took implicitly went back. A launch keeps it.
    assert (doc["holder"] or {}).get("session") == (ME if mode == "launch" else None)


def test_a_close_whose_final_read_fails_NAMES_the_logs_it_already_kept(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With keepLogs the logs are copied between the dry pass and the close, so a close that cannot
    # go on after that says where they are.
    import vam_mcp.vam_process as vam_process_mod

    fake = FakeOS()
    _launch(root, fake)

    def kept(*_a: Any, **_kw: Any) -> dict[str, Any]:
        monkeypatch.setattr(vam_process_mod, "lease", _VamProcessReadsFail())
        return {"folder": "Saves/vam_mcp/logs/batch-kept"}

    monkeypatch.setattr(vam_process_mod, "keep_logs", kept)
    with pytest.raises(LeaseUnreadable, match="batch-kept") as caught:
        close_vam(
            root,
            _lease_file(root),
            ME,
            fake.ops(),
            now=lambda: NOW,
            alive=_alive,
            keep_logs_label="batch",
        )
    assert "nothing was closed" in str(caught.value)
    assert fake.terminated == []


def test_the_cli_lease_status_EXITS_1_when_the_lease_is_unreadable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The exit code agrees with the prose.
    path = tmp_path / "lease.json"
    lease.write_doc(path, _held_doc())
    env = {"VAM_MCP_LEASE_FILE": str(path)}
    assert run_cli(["lease", "status"], env=env) == 0  # the before-state: readable is 0
    capsys.readouterr()
    with held_unreadable(path):
        code = run_cli(["lease", "status"], env=env)
    assert code == 1
    assert "could not be read" in capsys.readouterr().out


# --- the best-effort window, pinned without a stopwatch ------------------------------------------


def test_the_best_effort_window_stays_a_short_one() -> None:
    # The window bounds waits ON the event loop (unbind) and before a READ call (touch): 50 ms
    # covers the longest PermissionError window measured (under 9 ms) five times over. A full second
    # there would stall every session whenever the file is busy, and the 10 s bounds above are too
    # loose to catch it.
    import vam_mcp.lease_gate as gate_mod

    assert 0 < gate_mod.BEST_EFFORT_TIMEOUT_S <= 0.1


def test_touch_unbind_and_the_background_release_pass_the_short_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What each best-effort call hands the lease file functions, read at the seam.
    import vam_mcp.lease_gate as gate_mod

    seen: list[tuple[str, dict[str, Any]]] = []
    released: list[int] = []

    def heartbeat(*_a: Any, **kw: Any) -> None:
        seen.append(("heartbeat", kw))

    def release(*_a: Any, **kw: Any) -> bool:
        seen.append(("release", {k: v for k, v in kw.items() if k != "unless"}))
        if len(released) == 0:
            released.append(1)
            raise lease.LeaseLockTimeout("busy")  # unbind's own try: hand it to the background
        return True

    monkeypatch.setattr(gate_mod, "heartbeat", heartbeat)
    monkeypatch.setattr(gate_mod, "release", release)
    path = tmp_path / "lease.json"
    lease.write_doc(path, lease.empty_doc())
    gate = LeaseGate(path, alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    gate.touch("me")
    gate.unbind("me")
    deadline = time.monotonic() + 10.0
    while len(seen) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)  # the background release runs in its own thread
    w = gate_mod.BEST_EFFORT_TIMEOUT_S
    full = {"read_timeout": w, "lock_timeout": w, "replace_timeout": w}
    assert seen[0] == ("heartbeat", {"now": gate.now, **full})
    # A proxy (not a one-shot call) releases its session's lease whatever hold it is.
    assert seen[1] == ("release", {**full, "only": None})  # unbind, on the event loop
    # The background release: the short lock wait, the full read and replace windows.
    assert seen[2] == ("release", {"lock_timeout": w, "only": None})
