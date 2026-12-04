# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Two grants a person now makes by asking their agent (pre-launch spec, section 3).

The MCP client is the only human gate (owner, 2026-11-15). Two things used to need a terminal or an
environment variable; each becomes a separate tool a client can ask about or deny by name:

- Moving the user's viewpoint while they are in VR. The ordinary camera tool refuses it and names
  ``vam_core_camera_vr``, which does the same job with the client's prompt as the consent. The view
  is restored afterwards unless auto_reset is false (refusal audit 6a), and the frame budget still
  applies.
- The "human lease": the user takes VaM for themselves and agents queue. ``vam_lease_human`` sets
  it, with a time limit (4 hours unless asked otherwise) so a forgotten one cannot block every
  session for ever. The command line gets the same limit.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.test_camera_vr_gate import _disp, _rig
from vam_mcp.annotations import tool_annotations
from vam_mcp.app import HubApp, build_hub
from vam_mcp.cli import run_cli
from vam_mcp.errors import D011Category
from vam_mcp.lease import (
    HUMAN_DEFAULT_HOURS,
    HUMAN_MAX_HOURS,
    Requester,
    acquire,
    holder_valid,
    read_doc,
    set_human,
    status,
)
from vam_mcp.lease_gate import ENV_LEASE_FILE, LeaseGate
from vam_mcp.router import CLIENT_GATED_TOOLS, HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport

VR_TOOL = "vam_core_camera_vr"
HUMAN_TOOL = "vam_lease_human"
ORBIT = {"mode": "orbit", "lookAt": {"x": 0, "y": 1, "z": 0}}
T0 = datetime(2026, 11, 15, 20, 0, 0, tzinfo=UTC)


def _alive(pid: int) -> bool:
    return pid == 101


def _at(hours: float = 0) -> Any:
    return lambda: T0 + timedelta(hours=hours)


def _hints(name: str) -> Any:
    defs = hub_tool_definitions()
    (tool,) = [d for d in defs if d.name == name]
    return tool_annotations(tool, {d.name for d in defs})


# --- the VR viewpoint ---------------------------------------------------------------------------


class TestTheOrdinaryCameraInVr:
    async def test_it_refuses_a_viewpoint_move_and_names_the_vr_tool(self) -> None:
        t, calls = _rig(vr="true")
        disp, queue = _disp(t)
        try:
            res = await disp.camera("p", "c", dict(ORBIT))
            assert not res.ok and calls == []
            assert res.category == D011Category.PERMISSION_DENIED.value
            assert VR_TOOL in (res.error or "")
        finally:
            await queue.aclose()

    async def test_an_operator_unsafe_arm_no_longer_grants_it(self) -> None:
        # The old consent was an out-of-band UNSAFE arm (VAM_MCP_ALLOW_UNSAFE). It is not a gate
        # any more: only the separate tool, which the client gates by name, moves the view in VR.
        t, calls = _rig(vr="true")
        disp, queue = _disp(t)
        try:
            res = await disp.camera("p", "c", dict(ORBIT))
            assert not res.ok and calls == []
        finally:
            await queue.aclose()


class TestTheVrTool:
    async def test_it_moves_the_view_in_vr_and_restores_it(self) -> None:
        t, calls = _rig(vr="true")
        disp, queue = _disp(t)
        try:
            res = await disp.camera("p", "c", dict(ORBIT), vr_viewpoint=True)
            assert res.ok
            assert calls[0].get("mode") == "orbit"
            assert calls[-1].get("mode") == "reset"  # restored, as VR requires
        finally:
            await queue.aclose()

    async def test_the_vr_tool_may_leave_the_view_moved_when_asked(self) -> None:
        # Refusal audit phase 6a (#54): the client's prompt shows auto_reset:false.
        t, calls = _rig(vr="true")
        disp, queue = _disp(t)
        try:
            res = await disp.camera("p", "c", {**ORBIT, "auto_reset": False}, vr_viewpoint=True)
            assert res.ok and [c.get("mode") for c in calls] == ["orbit"]
        finally:
            await queue.aclose()

    async def test_the_plain_tool_still_cannot_leave_the_view_moved_in_vr(self) -> None:
        t, calls = _rig(vr="true")
        disp, queue = _disp(t)
        try:
            res = await disp.camera("p", "c", {**ORBIT, "auto_reset": False})
            assert not res.ok and calls == []
        finally:
            await queue.aclose()

    def test_it_is_published_with_the_camera_schema_and_marked_destructive(self) -> None:
        defs = {d.name: d for d in hub_tool_definitions()}
        assert defs[VR_TOOL].input_schema == defs["vam_core_camera"].input_schema
        hints = _hints(VR_TOOL)
        assert hints.destructive_hint is True and hints.read_only_hint is False

    def test_vam_invoke_refuses_it_and_even_development_asks(self) -> None:
        import scripts.permission_profiles as pp

        assert VR_TOOL in CLIENT_GATED_TOOLS
        dev = pp.profiles(pp.published_tools())["development"]["permissions"]
        assert pp.rule(VR_TOOL) in dev["ask"] and pp.rule(HUMAN_TOOL) in dev["ask"]

    async def test_the_router_sends_it_to_the_camera_with_consent(self) -> None:
        t, calls = _rig(vr="true")
        app = build_hub(t, now=lambda: 1000.0, start_queue=True)
        try:
            await app.router.route("p", "c", VR_TOOL, dict(ORBIT))
            assert calls and calls[0].get("mode") == "orbit"
        finally:
            await app.queue.aclose()


# --- the human lease ----------------------------------------------------------------------------


class TestTheHumanLeaseHasATimeLimit:
    def test_it_lapses_after_the_default_four_hours(self, tmp_path: Path) -> None:
        path = tmp_path / "vam_lease.json"
        assert HUMAN_DEFAULT_HOURS == 4
        set_human(path, True, now=_at())
        holder = read_doc(path)["holder"]
        assert holder_valid(holder, T0 + timedelta(hours=3, minutes=59), _alive)
        assert not holder_valid(holder, T0 + timedelta(hours=4, minutes=1), _alive)

    def test_an_agent_gets_vam_once_it_lapsed(self, tmp_path: Path) -> None:
        path = tmp_path / "vam_lease.json"
        set_human(path, True, hours=1, now=_at())
        me = Requester(session="claude:101", pid=101)
        assert not acquire(path, me, now=_at(0.5), alive=_alive).granted
        assert acquire(path, me, now=_at(1.5), alive=_alive).granted

    def test_status_shows_when_it_ends(self, tmp_path: Path) -> None:
        path = tmp_path / "vam_lease.json"
        set_human(path, True, hours=2, now=_at())
        view = status(path, now=_at(), alive=_alive)
        assert view["holder"]["expires_utc"] == "2026-11-15T22:00:00Z"

    def test_the_limit_is_capped(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            set_human(tmp_path / "vam_lease.json", True, hours=HUMAN_MAX_HOURS + 1, now=_at())
        with pytest.raises(ValueError):
            set_human(tmp_path / "vam_lease.json", True, hours=0, now=_at())

    def test_the_command_line_takes_hours(self, tmp_path: Path) -> None:
        path = tmp_path / "vam_lease.json"
        code = run_cli(["lease", "human", "on", "--hours", "2"], env={ENV_LEASE_FILE: str(path)})
        assert code == 0
        assert read_doc(path)["holder"]["kind"] == "human"
        assert "expires_utc" in read_doc(path)["holder"]


def _lease_app(tmp_path: Path) -> tuple[HubApp, Path]:
    path = tmp_path / "vam_lease.json"
    app = build_hub(MockVamTransport(), now=lambda: 1000.0, start_queue=False)
    app.router.lease = LeaseGate(path, now=_at(), alive=_alive)
    return app, path


class TestTheHumanLeaseTool:
    async def test_on_takes_vam_for_the_user_and_off_gives_it_back(self, tmp_path: Path) -> None:
        app, path = _lease_app(tmp_path)
        out = await app.router.route("p", "c", HUMAN_TOOL, {"state": "on", "label": "posing"})
        assert out["holder"]["kind"] == "human"
        assert read_doc(path)["holder"]["label"] == "posing"
        await app.router.route("p", "c", HUMAN_TOOL, {"state": "off"})
        assert read_doc(path)["holder"] is None

    async def test_hours_are_passed_through(self, tmp_path: Path) -> None:
        app, path = _lease_app(tmp_path)
        await app.router.route("p", "c", HUMAN_TOOL, {"state": "on", "hours": 1})
        assert read_doc(path)["holder"]["expires_utc"] == "2026-11-15T21:00:00Z"

    async def test_it_does_not_wait_on_an_agents_lease(self, tmp_path: Path) -> None:
        # The user outranks every agent: taking VaM must work while an agent holds it.
        app, path = _lease_app(tmp_path)
        acquire(path, Requester(session="claude:101", pid=101), now=_at(), alive=_alive)
        out = await app.router.route("p", "c", HUMAN_TOOL, {"state": "on"})
        assert out["holder"]["kind"] == "human"

    def test_it_is_destructive_and_vam_invoke_refuses_it(self) -> None:
        hints = _hints(HUMAN_TOOL)
        assert hints.destructive_hint is True and hints.read_only_hint is False
        assert HUMAN_TOOL in CLIENT_GATED_TOOLS

    async def test_without_a_lease_file_it_says_so(self, tmp_path: Path) -> None:
        app = build_hub(MockVamTransport(), now=lambda: 1000.0, start_queue=False)
        app.router.lease = None
        with pytest.raises(HubToolError, match="lease"):
            await app.router.route("p", "c", HUMAN_TOOL, {"state": "on"})

    async def test_hours_out_of_range_are_refused(self, tmp_path: Path) -> None:
        app, _ = _lease_app(tmp_path)
        with pytest.raises(HubToolError):
            await app.router.route("p", "c", HUMAN_TOOL, {"state": "on", "hours": 100})


# --- review of this branch (2026-11-15) ----------------------------------------------------------


class TestReviewFindings:
    def test_taking_the_human_lease_stops_the_displaced_agents_driver(self, tmp_path: Path) -> None:
        # I1: an agent's motion driver must not keep moving a body under the user's hands. The
        # hub's own release hook is what stops it, so taking the lease from an agent must fire it.
        path = tmp_path / "vam_lease.json"
        gate = LeaseGate(path, now=_at(), alive=_alive)
        released: list[str] = []
        gate.on_release = released.append
        acquire(path, Requester(session="claude:101", pid=101), now=_at(), alive=_alive)
        gate.set_human(True)
        assert released == ["claude:101"]

    def test_a_lapsed_human_hold_is_reported_not_silently_free(self, tmp_path: Path) -> None:
        # I2: at 4 h 05 the user may still be at VaM; status must say the hold lapsed.
        path = tmp_path / "vam_lease.json"
        set_human(path, True, hours=1, label="posing", now=_at())
        view = status(path, now=_at(1.1), alive=_alive)
        assert view["holder"] is None
        assert view["human_lapsed"]["expires_utc"] == "2026-11-15T21:00:00Z"
        assert view["human_lapsed"]["label"] == "posing"

    def test_vam_is_not_closed_under_a_user_whose_hold_lapsed(self, tmp_path: Path) -> None:
        from vam_mcp.vam_process import _others_using

        path = tmp_path / "vam_lease.json"
        set_human(path, True, hours=1, now=_at())
        reason = _others_using(read_doc(path), "claude:101", _at(2), _alive)
        assert "lapsed" in reason

    def test_an_unreadable_expiry_counts_as_expired(self) -> None:
        # I3 / D7: a missing or unreadable expiry counts as expired.
        holder = {"session": "human", "pid": 0, "kind": "human", "expires_utc": "soon-ish"}
        assert not holder_valid(holder, T0, _alive)

    def test_the_close_refusal_never_says_lapsed_at_a_future_time(self) -> None:
        # Task 5 (Task 4 m2): an expiry past the maximum hold counts as expired, but it is a time
        # in the FUTURE, so "lapsed at <that time>" is false. It reads as an invalid expiry, the
        # way a missing one reads as no readable expiry; a hold that really ran out says when.
        from vam_mcp.vam_process import _others_using

        def doc(**holder: str) -> dict[str, object]:
            return {
                "version": 1,
                "generation": 1,
                "queue": [],
                "holder": {"session": "human", "pid": 0, "kind": "human", **holder},
            }

        over_cap = doc(acquired_utc="2026-11-15T20:00:00Z", expires_utc="2026-11-20T20:00:00Z")
        reason = _others_using(over_cap, "claude:101", _at(), _alive)
        assert "lapsed at" not in reason and "2026-11-20" not in reason
        assert "invalid expiry" in reason and "may still be using it" in reason

        missing = _others_using(doc(), "claude:101", _at(), _alive)
        assert "no readable expiry" in missing and "lapsed at" not in missing

        real = doc(acquired_utc="2026-11-15T20:00:00Z", expires_utc="2026-11-15T21:00:00Z")
        assert "lapsed at 2026-11-15T21:00:00Z" in _others_using(real, "claude:101", _at(2), _alive)

    def test_an_expiry_further_than_the_maximum_counts_as_expired(self) -> None:
        holder = {
            "session": "human",
            "pid": 0,
            "kind": "human",
            "acquired_utc": "2026-11-15T20:00:00Z",
            "expires_utc": "2026-11-20T20:00:00Z",
        }
        assert not holder_valid(holder, T0, _alive)

    def test_the_human_lease_tool_is_not_marked_idempotent(self) -> None:
        # I4: each "on" bumps the generation and extends the hold.
        assert _hints(HUMAN_TOOL).idempotent_hint is False

    def test_the_label_is_capped_and_stripped(self, tmp_path: Path) -> None:
        path = tmp_path / "vam_lease.json"
        set_human(path, True, label="a\nb" + "x" * 500, now=_at())
        label = read_doc(path)["holder"]["label"]
        assert "\n" not in label and len(label) <= 80

    def test_the_label_schema_has_a_length_limit(self) -> None:
        defs = {d.name: d for d in hub_tool_definitions()}
        assert defs[HUMAN_TOOL].input_schema["properties"]["label"]["maxLength"] == 80

    def test_a_hold_shorter_than_a_minute_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            set_human(tmp_path / "vam_lease.json", True, hours=1e-9, now=_at())
        with pytest.raises(ValueError):
            set_human(tmp_path / "vam_lease.json", True, hours=float("nan"), now=_at())

    def test_the_cli_refuses_an_out_of_range_hours(self, tmp_path: Path) -> None:
        env = {ENV_LEASE_FILE: str(tmp_path / "vam_lease.json")}
        assert run_cli(["lease", "human", "on", "--hours", "100"], env=env) == 1

    async def test_off_leaves_an_agent_alone_and_says_so(self, tmp_path: Path) -> None:
        app, path = _lease_app(tmp_path)
        acquire(path, Requester(session="claude:101", pid=101), now=_at(), alive=_alive)
        out = await app.router.route("p", "c", HUMAN_TOOL, {"state": "off"})
        assert out["cleared"] is False
        assert read_doc(path)["holder"]["session"] == "claude:101"

    async def test_the_ordinary_camera_may_still_READ_the_view_in_vr(self) -> None:
        # M4: `get` reads the pose; it must not be refused or steered to the destructive tool.
        t, calls = _rig(vr="true")
        disp, queue = _disp(t)
        try:
            res = await disp.camera("p", "c", {"mode": "get"})
            assert res.ok
            assert [c.get("mode") for c in calls] == ["get"]
        finally:
            await queue.aclose()

    async def test_the_vr_view_is_restored_even_if_the_call_is_cancelled(self) -> None:
        # M5: a cancelled request must not leave the user's head moved.
        import asyncio

        t, calls = _rig(vr="true")
        gate = asyncio.Event()

        async def slow_cam(args: dict[str, Any]) -> Any:
            calls.append(args)
            if args.get("mode") != "reset":
                gate.set()
                await asyncio.sleep(30)
            from vam_mcp.transport import VamResponse

            return VamResponse(ok=True, content={})

        t.on_call("camera", slow_cam)
        disp, queue = _disp(t)
        try:
            task = asyncio.create_task(disp.camera("p", "c", dict(ORBIT), vr_viewpoint=True))
            await asyncio.wait_for(gate.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0.05)
            assert calls[-1].get("mode") == "reset"
        finally:
            await queue.aclose()


# --- pre-release cleanup A, Task 4 (D7): a human hold with no expiry ------------------------------


def _hold(**expiry: Any) -> dict[str, Any]:
    """A human holder taken just now at T0; `expiry` is its `expires_utc` (absent when empty)."""
    return {
        "session": "human",
        "pid": 0,
        "kind": "human",
        "label": "by hand",
        "via": "vam-mcp",
        "acquired_utc": "2026-11-15T20:00:00Z",
        "heartbeat_utc": "2026-11-15T20:00:00Z",
        **expiry,
    }


#: Only a damaged or hand-edited file has one of these: never "for ever" (D7).
_NO_EXPIRY = {
    "missing": {},
    "null": {"expires_utc": None},
    "unreadable": {"expires_utc": "soon-ish"},
    "a number": {"expires_utc": 1234},
}


class TestAHumanHoldWithNoExpiry:
    @pytest.mark.parametrize("expiry", list(_NO_EXPIRY.values()), ids=list(_NO_EXPIRY))
    def test_it_is_expired_and_reported(self, tmp_path: Path, expiry: dict[str, Any]) -> None:
        holder = _hold(**expiry)
        assert not holder_valid(holder, T0, _alive)
        path = tmp_path / "vam_lease.json"
        doc = read_doc(path)
        doc["holder"] = holder
        path.write_text(json.dumps(doc), encoding="utf-8")
        view = status(path, now=_at(), alive=_alive)
        assert view["holder"] is None
        assert view["human_lapsed"]["label"] == "by hand"

    @pytest.mark.parametrize("expiry", list(_NO_EXPIRY.values()), ids=list(_NO_EXPIRY))
    def test_an_agent_may_take_the_lease(self, tmp_path: Path, expiry: dict[str, Any]) -> None:
        path = tmp_path / "vam_lease.json"
        doc = read_doc(path)
        doc["holder"] = _hold(**expiry)
        path.write_text(json.dumps(doc), encoding="utf-8")
        got = acquire(path, Requester(session="claude:101", pid=101), now=_at(), alive=_alive)
        assert got.granted

    @pytest.mark.parametrize("expiry", list(_NO_EXPIRY.values()), ids=list(_NO_EXPIRY))
    def test_vam_is_still_not_closed_under_it(self, expiry: dict[str, Any]) -> None:
        from vam_mcp.lease import empty_doc
        from vam_mcp.vam_process import _others_using

        doc = empty_doc()
        doc["holder"] = _hold(**expiry)
        reason = _others_using(doc, "claude:101", _at(), _alive)
        assert "the user's hold on VaM" in reason
        assert "None" not in reason  # a missing expiry is said as such, not as "None"

    def test_vam_is_not_closed_under_a_LIVE_human_hold(self, tmp_path: Path) -> None:
        from vam_mcp.vam_process import _others_using

        path = tmp_path / "vam_lease.json"
        set_human(path, True, hours=1, now=_at())
        reason = _others_using(read_doc(path), "claude:101", _at(0.5), _alive)
        assert reason == "human holds the VaM lease"
