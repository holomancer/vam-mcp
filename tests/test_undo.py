# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-034 (spec 2026-11-28-undo-design.md): per-change undo on the hub.

Through the real router, dispatcher and lease gate; only VaM is a fake, and the fake models the
bridge's undo half as Tasks 1-2 built it (before + epochs on a flagged write, guards on a revert).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.lease import Requester
from vam_mcp.lease_gate import LeaseGate
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse
from vam_mcp.undo import MAX_ENTRIES_PER_OWNER, MAX_OWNERS, UndoLedger

T0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
A = Requester("claude:401", 401, label="tuning")
B = Requester("claude:402", 402, label="another session")
SET = "vam_core_set_param"
MOVE = "vam_core_set_transform"
UNDO = "vam_core_undo"


def _f(v: Any) -> float:
    return float(v)


class FakeBridge:
    """The bridge's set_param / transform as far as undo needs them."""

    def __init__(self) -> None:
        self.params: dict[tuple[str, str, str], Any] = {}
        self.ranges: dict[tuple[str, str, str], tuple[float, float]] = {}
        self.poses: dict[tuple[str, str], tuple[dict[str, float], dict[str, float]]] = {}
        self.scene = "inst.0"
        #: The bridge's opaque atom epoch ("serial.removals"), per atom uid.
        self.atom_epochs: dict[str, str] = {}
        self.morphs: dict[tuple[str, str, str], str] = {}
        self.sent: list[tuple[str, dict[str, Any]]] = []
        #: Replaces the next set_param / transform reply (one-shot) -- a refusal, a lie.
        self.next: VamResponse | None = None
        #: Runs when a guarded write arrives, before the bridge answers it: a change by the same
        #: session that lands while its undo is in flight (set_param takes no undo lock).
        self.on_guarded: Any = None
        #: A controller that does not hold: its revert reports held=false with a note.
        self.driven: set[tuple[str, str]] = set()
        self.frozen = False
        #: Answer a set_param with the bare value, not an object (malformed: nothing to record).
        self.bare_reply = False

    def key(self, args: dict[str, Any]) -> tuple[str, str, str]:
        return (str(args.get("atom", args.get("scope", ""))), args["storable"], args["param"])

    def atom_epoch(self, atom: str) -> str:
        return self.atom_epochs.get(atom, "1.0")

    def stale(self, args: dict[str, Any], atom: str) -> VamResponse | None:
        now = {"undoSceneEpoch": self.scene, "undoAtomEpoch": self.atom_epoch(atom)}
        if "undoExpectSceneEpoch" in args and args["undoExpectSceneEpoch"] != self.scene:
            return VamResponse(
                ok=False,
                error="undo refused: the scene changed",
                category="precondition_failed",
                content={"undoStale": "scene", **now},
            )
        if "undoExpectAtomEpoch" in args and args["undoExpectAtomEpoch"] != self.atom_epoch(atom):
            return VamResponse(
                ok=False,
                error="undo refused: the atom was removed",
                category="precondition_failed",
                content={"undoStale": "atom", **now},
            )
        return None

    async def set_param(self, args: dict[str, Any]) -> VamResponse:
        self.sent.append(("set_param", dict(args)))
        if self.next is not None:
            r, self.next = self.next, None
            return r
        k = self.key(args)
        guarded = any(a.startswith("undoExpect") for a in args)
        if guarded:
            if self.on_guarded is not None:
                self.on_guarded()
            refusal = self.stale(args, k[0])
            if refusal is not None:
                return refusal
            if "undoExpectMorph" in args and self.morphs.get(k) != args["undoExpectMorph"]:
                return VamResponse(ok=False, error="another morph", category="precondition_failed")
            if "undoExpectValue" in args and str(self.params.get(k)) != str(
                args["undoExpectValue"]
            ):
                return VamResponse(
                    ok=False,
                    error="changed since",
                    category="precondition_failed",
                    content={
                        "undoConflict": {
                            "current": self.params.get(k),
                            "expected": args["undoExpectValue"],
                        }
                    },
                )
        before = self.params.get(k, "1")
        value = args["value"]
        self.params[k] = value
        content: dict[str, Any] = {"value": value}
        lo, hi = self.ranges.get(k, (0.0, 1.0))
        try:
            fv = float(value)
        except (TypeError, ValueError):
            fv = None
        if fv is not None and fv > hi:
            content.update(rangeWidened="true", origMin=str(lo), origMax=str(hi))
            self.ranges[k] = (lo, fv)
        if k in self.morphs:
            content["morph"] = {"uid": self.morphs[k]}
        if "undoRestoreMin" in args:
            self.ranges[k] = (float(args["undoRestoreMin"]), float(args["undoRestoreMax"]))
            content["rangeRestored"] = "true"
        content["min"], content["max"] = (str(b) for b in self.ranges.get(k, (0.0, 1.0)))
        if self.bare_reply:
            return VamResponse(ok=True, content=value)
        if guarded:
            content["undoGuarded"] = "true"
        if args.get("undoRecord"):
            content["before"] = before
            content["undoSceneEpoch"] = self.scene
            content["undoAtomEpoch"] = self.atom_epoch(k[0])
        return VamResponse(ok=True, content=content)

    async def transform(self, args: dict[str, Any]) -> VamResponse:
        self.sent.append(("transform", dict(args)))
        if self.next is not None:
            r, self.next = self.next, None
            return r
        k = (args["atom"], args.get("controller", ""))
        pos, rot = self.poses.get(
            k, ({"x": 0.0, "y": 0.0, "z": 0.0}, {"x": 0.0, "y": 0.0, "z": 0.0})
        )
        moving = any(a in args for a in ("position", "rotation", "deltaPosition", "deltaRotation"))
        if not moving:
            return VamResponse(ok=True, content={"position": pos, "rotation": rot})
        guarded = any(a.startswith("undoExpect") for a in args)
        if guarded:
            refusal = self.stale(args, k[0])
            if refusal is not None:
                return refusal
        new = dict(args.get("position", pos))
        if "deltaPosition" in args:
            new = {c: pos[c] + args["deltaPosition"][c] for c in "xyz"}
        new_rot = dict(args.get("rotation", rot))
        content: dict[str, Any] = {"requested": new, "rotation": new_rot}
        if k in self.driven:
            content.update(achieved=pos, held="false", driftFromTargetM="0.3", note="driven back")
        elif self.frozen:
            self.poses[k] = (new, new_rot)
            content.update(achieved=new, targetStored="true", physicsFrozen="true")
        else:
            self.poses[k] = (new, new_rot)
            content.update(achieved=new, held="true", driftFromTargetM="0")
        if guarded:
            content["undoGuarded"] = "true"
        if args.get("undoRecord"):
            content["before"] = {"position": pos, "rotation": rot}
            content["undoSceneEpoch"] = self.scene
            content["undoAtomEpoch"] = self.atom_epoch(k[0])
        return VamResponse(ok=True, content=content)


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.bridge = FakeBridge()
        self.transport = MockVamTransport()
        self.transport.on_call("set_param", self.bridge.set_param)
        self.transport.on_call("transform", self.bridge.transform)
        self.queue = SerialOpQueue()
        self.queue.start()
        self.disp = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=ProviderRegistry(),
        )
        self.gate = LeaseGate(
            tmp_path / "claude_coord" / "vam_lease.json",
            now=lambda: T0,
            alive=lambda pid: pid in (401, 402),
        )
        self.gate.bind("pA", A)
        self.gate.bind("pB", B)
        self.router = HubRouter(self.disp, ProviderRegistry())
        self.router.lease = self.gate

    async def call(self, name: str, args: dict[str, Any], principal: str = "pA") -> Any:
        return await self.router.route(principal, principal, name, args)

    async def set(self, value: Any, param: str = "size", principal: str = "pA") -> Any:
        return await self.call(
            SET, {"atom": "Mia", "storable": "thing", "param": param, "value": value}, principal
        )

    def value(self, param: str = "size") -> Any:
        return self.bridge.params[("Mia", "thing", param)]

    def depth(self, owner: str = "claude:401") -> int:
        return self.disp.undo_ledger.depth(owner)

    def sent(self, op: str) -> list[dict[str, Any]]:
        return [a for o, a in self.bridge.sent if o == op]


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


# --- recording (Task 3) ---------------------------------------------------------------------------


async def test_a_published_set_records_and_says_so(rig: Rig) -> None:
    out = await rig.set("0.5")
    assert out["undo"]["recorded"] is True
    assert out["undo"]["depth"] == 1
    assert isinstance(out["undo"]["id"], int)
    assert out["before"] == "1"
    assert out["value"] == "0.5"
    for internal in ("undoSceneEpoch", "undoAtomEpoch", "undoGuarded"):
        assert internal not in out
    assert rig.sent("set_param")[0]["undoRecord"] is True


async def test_an_internal_set_is_neither_flagged_nor_recorded(rig: Rig) -> None:
    resp = await rig.disp.dispatch(
        "pA", "pA", SET, {"atom": "Mia", "storable": "thing", "param": "size", "value": "0.5"}
    )
    assert resp.ok
    assert "undoRecord" not in rig.sent("set_param")[0]
    assert rig.depth() == 0


async def test_a_reply_without_before_is_not_undoable_and_says_why(rig: Rig) -> None:
    rig.bridge.bare_reply = True
    out = await rig.set("0.5")
    assert out["undo"]["recorded"] is False
    assert "before" in out["undo"]["note"]
    assert out["value"] == "0.5"
    assert rig.depth() == 0


async def test_a_failed_set_records_nothing(rig: Rig) -> None:
    rig.bridge.next = VamResponse(ok=False, error="no such param", category="not_found")
    with pytest.raises(HubToolError):
        await rig.set("0.5")
    assert rig.depth() == 0


async def test_a_read_of_a_transform_is_not_recorded(rig: Rig) -> None:
    await rig.call("vam_core_get_transform", {"atom": "Mia", "controller": "hipControl"})
    out = await rig.call(MOVE, {"atom": "Mia", "controller": "hipControl"})  # no move: a read
    assert "undo" not in out
    assert all("undoRecord" not in a for a in rig.sent("transform"))
    assert rig.depth() == 0


async def test_a_move_records_the_absolute_pose_it_replaced(rig: Rig) -> None:
    rig.bridge.poses[("Mia", "hipControl")] = (
        {"x": 1.0, "y": 2.0, "z": 3.0},
        {"x": 0.0, "y": 90.0, "z": 0.0},
    )
    out = await rig.call(
        MOVE,
        {"atom": "Mia", "controller": "hipControl", "deltaPosition": {"x": 0.05, "y": 0, "z": 0}},
    )
    assert out["undo"]["recorded"] is True
    entry = rig.disp.undo_ledger.top("claude:401")
    assert entry is not None
    assert entry.before == {
        "position": {"x": 1.0, "y": 2.0, "z": 3.0},
        "rotation": {"x": 0.0, "y": 90.0, "z": 0.0},
    }


async def test_the_owner_is_the_session_not_the_proxy(rig: Rig) -> None:
    rig.gate.bind("pA2", A)  # a second proxy of the same Claude session
    await rig.set("0.5", principal="pA2")
    assert rig.depth("claude:401") == 1


async def test_two_sessions_have_separate_stacks(rig: Rig) -> None:
    await rig.set("0.5")
    await rig.call("vam_lease", {"mode": "release"})
    await rig.set("0.7", principal="pB")
    assert rig.depth("claude:401") == 1
    assert rig.depth("claude:402") == 1


async def test_a_vam_mcp_call_change_is_on_its_claude_sessions_stack_and_undone_from_mcp(
    rig: Rig,
) -> None:
    # Asked for by a peer session that saw it live (2026-11-28): `python -m vam_mcp call`, run from
    # a Claude session, is ANOTHER hub connection (its own principal), but its lease identity is the
    # same `claude:<pid>`. The stack is keyed by that identity, so the session's own MCP connection
    # lists the change and reverts it.
    rig.gate.bind("pCall", A)  # the call process: a second connection of Claude session 401
    await rig.set("0.5", principal="pCall")
    listed = await rig.call(UNDO, {"mode": "list"})  # from the session's MCP connection, pA
    assert listed["depth"] == 1
    assert listed["entries"][0]["target"]["param"] == "size"
    await rig.call(UNDO, {})
    assert rig.value() == "1"
    assert rig.depth("claude:401") == 0


async def test_a_script_run_by_hand_has_a_stack_of_its_own(rig: Rig) -> None:
    # Outside any Claude session the identity is `proc:<pid>` (or VAM_LEASE_SESSION), so a hand-run
    # script's changes are neither listed nor undone by a Claude session.
    script = Requester("proc:777", 777, label="a script")
    rig.gate.alive = lambda pid: pid in (401, 402, 777)
    rig.gate.bind("pScript", script)
    await rig.set("0.5", principal="pScript")
    await rig.call("vam_lease", {"mode": "release"}, principal="pScript")
    assert (await rig.call(UNDO, {"mode": "list"}))["depth"] == 0
    assert rig.depth("proc:777") == 1


def test_the_per_owner_cap_drops_the_oldest_and_says_so() -> None:
    ledger = UndoLedger()
    content = {"value": "1", "before": "0", "undoSceneEpoch": "s.0", "undoAtomEpoch": "0"}
    args = {"atom": "Mia", "storable": "thing", "param": "size", "value": "1"}
    first = ledger.record("o", SET, args, content)
    for _ in range(MAX_ENTRIES_PER_OWNER - 1):
        block = ledger.record("o", SET, args, content)
    assert "droppedOldest" not in block
    block = ledger.record("o", SET, args, content)
    assert block["droppedOldest"] == 1
    assert ledger.depth("o") == MAX_ENTRIES_PER_OWNER == 100
    assert all(e.id != first["id"] for e in ledger.entries("o"))


def test_the_owner_cap_drops_the_least_recently_used_stack() -> None:
    ledger = UndoLedger()
    content = {"value": "1", "before": "0", "undoSceneEpoch": "s.0", "undoAtomEpoch": "0"}
    args = {"atom": "Mia", "storable": "thing", "param": "size", "value": "1"}
    for i in range(MAX_OWNERS):
        ledger.record(f"o{i}", SET, args, content)
    ledger.record("o0", SET, args, content)  # o0 is now the most recently used
    ledger.record("new", SET, args, content)
    assert MAX_OWNERS == 64
    assert ledger.depth("o1") == 0
    assert ledger.depth("o0") == 2
    assert ledger.depth("new") == 1


def test_an_unreadable_atom_epoch_is_not_recorded() -> None:
    ledger = UndoLedger()
    content = {"value": "1", "before": "0", "undoSceneEpoch": "s.0", "undoAtomEpoch": ""}
    block = ledger.record(
        "o", SET, {"atom": "Mia", "storable": "t", "param": "p", "value": "1"}, content
    )
    assert block["recorded"] is False
    assert ledger.depth("o") == 0


# --- revert / list / discard (Task 4) ---------------------------------------------------------


async def test_reverts_walk_back_one_change_at_a_time(rig: Rig) -> None:
    await rig.set("0.5")
    await rig.set("0.3")
    out = await rig.call(UNDO, {})
    assert rig.value() == "0.5"
    assert out["depth"] == 1
    assert out["reverted"]["before"] == "0.5"
    revert = rig.sent("set_param")[-1]
    assert revert["value"] == "0.5"
    assert revert["undoExpectValue"] == "0.3"
    assert revert["undoExpectSceneEpoch"] == "inst.0"
    assert revert["undoExpectAtomEpoch"] == "1.0"
    assert "undoRecord" not in revert  # a revert records nothing
    await rig.call(UNDO, {"mode": "revert"})
    assert rig.value() == "1"
    assert rig.depth() == 0


async def test_one_revert_leaves_the_other_targets_alone(rig: Rig) -> None:
    await rig.set("0.5", param="size")
    await rig.set("0.2", param="other")
    sent_before = len(rig.sent("set_param"))
    await rig.call(UNDO, {})
    assert rig.value("other") == "1"
    assert rig.value("size") == "0.5"
    assert len(rig.sent("set_param")) == sent_before + 1
    assert rig.sent("set_param")[-1]["param"] == "other"
    assert rig.depth() == 1


async def test_nothing_to_undo_is_not_found(rig: Rig) -> None:
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "not_found"
    assert "restart" in str(err.value)
    assert rig.bridge.sent == []


async def test_a_refused_revert_keeps_the_entry(rig: Rig) -> None:
    await rig.set("0.5")
    rig.bridge.next = VamResponse(ok=False, error="human STOP", category="hard_stop_active")
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "hard_stop_active"
    assert "still" in str(err.value)
    assert rig.depth() == 1


async def test_a_revert_whose_read_back_disagrees_keeps_the_entry(rig: Rig) -> None:
    await rig.set("0.5")
    rig.bridge.next = VamResponse(ok=True, content={"value": "0.9", "undoGuarded": "true"})
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "readback_mismatch"
    assert rig.depth() == 1


async def test_an_unguarded_revert_reply_is_reported_and_kept(rig: Rig) -> None:
    await rig.set("0.5")
    rig.bridge.next = VamResponse(ok=True, content={"value": "1"})
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "indeterminate"
    assert "plugin" in str(err.value)
    assert rig.depth() == 1


async def test_a_revert_after_a_scene_load_is_refused_and_drops_that_scene(rig: Rig) -> None:
    await rig.set("0.5")
    await rig.set("0.2", param="other")
    rig.bridge.scene = "inst.1"
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "precondition_failed"
    assert "2" in str(err.value)
    assert rig.depth() == 0
    assert rig.value("other") == "0.2"


async def test_a_removed_atom_drops_only_that_atoms_entries(rig: Rig) -> None:
    await rig.call(SET, {"atom": "Bob", "storable": "thing", "param": "size", "value": "0.4"})
    await rig.set("0.5")
    rig.bridge.atom_epochs["Mia"] = "1.1"
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert rig.depth() == 1
    top = rig.disp.undo_ledger.top("claude:401")
    assert top is not None and top.target["atom"] == "Bob"


async def test_a_target_changed_since_is_refused_until_forced(rig: Rig) -> None:
    await rig.set("0.5")
    rig.bridge.params[("Mia", "thing", "size")] = "0.9"  # changed by a route that records nothing
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "precondition_failed"
    assert "force" in str(err.value)
    assert rig.depth() == 1
    await rig.call(UNDO, {"force": True})
    assert "undoExpectValue" not in rig.sent("set_param")[-1]
    assert "undoExpectSceneEpoch" in rig.sent("set_param")[-1]
    assert rig.value() == "1"
    assert rig.depth() == 0


async def test_a_widened_range_is_restored_with_the_value(rig: Rig) -> None:
    rig.bridge.params[("Mia", "thing", "size")] = "0.25"
    out = await rig.set("5")
    assert out["rangeWidened"] == "true"
    back = await rig.call(UNDO, {})
    revert = rig.sent("set_param")[-1]
    assert revert["undoRestoreMin"] == 0.0
    assert revert["undoRestoreMax"] == 1.0
    assert back["readBack"]["rangeRestored"] == "true"
    assert rig.bridge.ranges[("Mia", "thing", "size")] == (0.0, 1.0)
    assert rig.value() == "0.25"


async def test_a_range_that_did_not_come_back_keeps_the_entry(rig: Rig) -> None:
    await rig.set("5")
    rig.bridge.next = VamResponse(
        ok=True, content={"value": "1", "undoGuarded": "true", "min": "0", "max": "5"}
    )
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert "range" in str(err.value)
    assert rig.depth() == 1


async def test_a_morph_revert_is_guarded_by_the_morph_it_reached(rig: Rig) -> None:
    rig.bridge.morphs[("Mia", "thing", "size")] = "Pkg.1:/x/Wide.vmi"
    await rig.set("0.5")
    await rig.call(UNDO, {})
    assert rig.sent("set_param")[-1]["undoExpectMorph"] == "Pkg.1:/x/Wide.vmi"


async def test_two_nudges_revert_to_absolute_poses(rig: Rig) -> None:
    hip = ("Mia", "hipControl")
    rig.bridge.poses[hip] = ({"x": 1.0, "y": 2.0, "z": 3.0}, {"x": 0.0, "y": 0.0, "z": 0.0})
    nudge = {
        "atom": "Mia",
        "controller": "hipControl",
        "deltaPosition": {"x": 0.05, "y": 0, "z": 0},
    }
    await rig.call(MOVE, nudge)
    await rig.call(MOVE, nudge)
    await rig.call(UNDO, {})
    first = rig.sent("transform")[-1]
    assert first["position"]["x"] == pytest.approx(1.05)
    assert "deltaPosition" not in first
    assert first["undoExpectPosition"]["x"] == pytest.approx(1.1)
    await rig.call(UNDO, {})
    assert rig.bridge.poses[hip][0]["x"] == pytest.approx(1.0)
    assert rig.depth() == 0


async def test_a_revert_that_did_not_hold_keeps_the_entry_and_says_why(rig: Rig) -> None:
    hip = ("Mia", "hipControl")
    rig.bridge.poses[hip] = ({"x": 1.0, "y": 2.0, "z": 3.0}, {"x": 0.0, "y": 0.0, "z": 0.0})
    await rig.call(
        MOVE, {"atom": "Mia", "controller": "hipControl", "position": {"x": 2, "y": 2, "z": 3}}
    )
    rig.bridge.driven.add(hip)
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert "driven back" in str(err.value)
    assert rig.depth() == 1


async def test_a_frozen_revert_stores_the_target_and_says_it_is_incomplete(rig: Rig) -> None:
    hip = ("Mia", "hipControl")
    rig.bridge.poses[hip] = ({"x": 1.0, "y": 2.0, "z": 3.0}, {"x": 0.0, "y": 0.0, "z": 0.0})
    await rig.call(
        MOVE, {"atom": "Mia", "controller": "hipControl", "position": {"x": 2, "y": 2, "z": 3}}
    )
    rig.bridge.frozen = True
    out = await rig.call(UNDO, {})
    assert out["complete"] is False
    assert "frozen" in out["note"]
    assert rig.depth() == 0


async def test_list_shows_the_stack_newest_first_and_touches_nothing(rig: Rig) -> None:
    await rig.set("0.5")
    await rig.set("0.2", param="other")
    sent = len(rig.bridge.sent)
    out = await rig.call(UNDO, {"mode": "list"})
    assert out["depth"] == 2
    assert [e["target"]["param"] for e in out["entries"]] == ["other", "size"]
    assert "scene_epoch" not in out["entries"][0] and "sceneEpoch" not in out["entries"][0]
    assert len(rig.bridge.sent) == sent


async def test_discard_drops_the_top_without_touching_vam(rig: Rig) -> None:
    await rig.set("0.5")
    sent = len(rig.bridge.sent)
    out = await rig.call(UNDO, {"mode": "discard"})
    assert out["discarded"]["before"] == "1"
    assert out["depth"] == 0
    assert len(rig.bridge.sent) == sent
    assert rig.value() == "0.5"


@pytest.mark.parametrize(
    "args",
    [{"mode": "redo"}, {"force": "yes"}, {"mode": "list", "force": True}, {"extra": 1}],
)
async def test_a_malformed_undo_is_refused_before_anything_is_sent(
    rig: Rig, args: dict[str, Any]
) -> None:
    await rig.set("0.5")
    sent = len(rig.bridge.sent)
    with pytest.raises(HubToolError):
        await rig.call(UNDO, args)
    assert len(rig.bridge.sent) == sent
    assert rig.depth() == 1


async def test_a_revert_needs_the_lease_but_list_and_discard_do_not(rig: Rig) -> None:
    await rig.set("0.5")
    await rig.call("vam_lease", {"mode": "release"})
    await rig.call("vam_lease", {"mode": "acquire", "label": "B"}, principal="pB")
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "lease_held"
    assert rig.depth() == 1
    assert (await rig.call(UNDO, {"mode": "list"}))["depth"] == 1
    assert (await rig.call(UNDO, {"mode": "discard"}))["depth"] == 0


async def test_another_session_cannot_undo_my_change(rig: Rig) -> None:
    await rig.set("0.5")
    await rig.call("vam_lease", {"mode": "release"})
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {}, principal="pB")
    assert err.value.category == "not_found"
    assert rig.value() == "0.5"


async def test_a_no_op_change_reverts_and_verifies(rig: Rig) -> None:
    await rig.set("1")  # equal to the current value
    out = await rig.call(UNDO, {})
    assert out["depth"] == 0
    assert rig.value() == "1"


async def test_a_scene_scope_change_reverts_through_its_scope(rig: Rig) -> None:
    await rig.call(
        SET, {"scope": "scene", "storable": "Lighting", "param": "level", "value": "1.5"}
    )
    await rig.call(UNDO, {})
    revert = rig.sent("set_param")[-1]
    assert revert["scope"] == "scene"
    assert "atom" not in revert


async def _moved_hip(rig: Rig) -> None:
    rig.bridge.poses[("Mia", "hipControl")] = (
        {"x": 1.0, "y": 2.0, "z": 3.0},
        {"x": 0.0, "y": 10.0, "z": 0.0},
    )
    await rig.call(
        MOVE, {"atom": "Mia", "controller": "hipControl", "position": {"x": 2, "y": 2, "z": 3}}
    )


async def test_a_revert_that_held_somewhere_else_keeps_the_entry(rig: Rig) -> None:
    await _moved_hip(rig)
    rig.bridge.next = VamResponse(
        ok=True,
        content={
            "held": "true",
            "achieved": {"x": "1.5", "y": "2", "z": "3"},
            "rotation": {"x": "0", "y": "10", "z": "0"},
            "undoGuarded": "true",
        },
    )
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert "0.500 m" in str(err.value)
    assert rig.depth() == 1


async def test_a_revert_whose_rotation_did_not_come_back_keeps_the_entry(rig: Rig) -> None:
    await _moved_hip(rig)
    rig.bridge.next = VamResponse(
        ok=True,
        content={
            "held": "true",
            "achieved": {"x": "1", "y": "2", "z": "3"},
            "rotation": {"x": "0", "y": "40", "z": "0"},
            "undoGuarded": "true",
        },
    )
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert "rotation" in str(err.value)
    assert rig.depth() == 1


async def test_a_rotation_read_across_the_wrap_is_the_same_rotation(rig: Rig) -> None:
    await _moved_hip(rig)
    rig.bridge.next = VamResponse(
        ok=True,
        content={
            "held": "true",
            "achieved": {"x": "1", "y": "2", "z": "3"},
            "rotation": {"x": "359.5", "y": "10", "z": "0"},
            "undoGuarded": "true",
        },
    )
    assert (await rig.call(UNDO, {}))["depth"] == 0


async def test_a_move_whose_before_pose_does_not_read_is_not_recorded(rig: Rig) -> None:
    rig.bridge.next = VamResponse(
        ok=True,
        content={
            "held": "true",
            "achieved": {"x": "1", "y": "2", "z": "3"},
            "rotation": {"x": "0", "y": "0", "z": "0"},
            "before": {
                "position": {"x": "NaN", "y": "2", "z": "3"},
                "rotation": {"x": "0", "y": "0", "z": "0"},
            },
            "undoSceneEpoch": "inst.0",
            "undoAtomEpoch": "0",
        },
    )
    out = await rig.call(
        MOVE, {"atom": "Mia", "controller": "hipControl", "position": {"x": 1, "y": 2, "z": 3}}
    )
    assert out["undo"]["recorded"] is False
    assert rig.depth() == 0


async def test_a_colour_revert_compares_in_hsv(rig: Rig) -> None:
    rig.bridge.params[("Mia", "thing", "tint")] = {"h": "0.5", "s": "0.5", "v": "0.5"}
    await rig.call(SET, {"atom": "Mia", "storable": "thing", "param": "tint", "value": "#FF0000"})
    rig.bridge.next = VamResponse(
        ok=True,
        content={
            "value": {"h": "0.25", "s": "0.5", "v": "0.5", "rgb": "#000000"},
            "undoGuarded": "true",
        },
    )
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert rig.depth() == 1
    await rig.call(UNDO, {"force": True})
    assert rig.sent("set_param")[-1]["value"] == {"h": "0.5", "s": "0.5", "v": "0.5"}
    assert rig.depth() == 0


async def test_a_grey_colour_ignores_hue_on_the_way_back(rig: Rig) -> None:
    rig.bridge.params[("Mia", "thing", "tint")] = {"h": "0.5", "s": "0", "v": "0.5"}
    await rig.call(SET, {"atom": "Mia", "storable": "thing", "param": "tint", "value": "#FF0000"})
    rig.bridge.next = VamResponse(
        ok=True,
        content={"value": {"h": "0.9", "s": "0", "v": "0.5"}, "undoGuarded": "true"},
    )
    assert (await rig.call(UNDO, {}))["depth"] == 0


async def test_a_vector_revert_compares_each_component(rig: Rig) -> None:
    rig.bridge.params[("Mia", "thing", "wind")] = {"x": "1", "y": "2", "z": "3"}
    await rig.call(
        SET,
        {"atom": "Mia", "storable": "thing", "param": "wind", "value": {"x": 0, "y": 0, "z": 0}},
    )
    rig.bridge.next = VamResponse(
        ok=True, content={"value": {"x": "1", "y": "2", "z": "9"}, "undoGuarded": "true"}
    )
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert rig.depth() == 1


async def test_a_bool_revert_reads_back_case_blind(rig: Rig) -> None:
    rig.bridge.params[("Mia", "thing", "on")] = "true"
    await rig.set("false", param="on")
    rig.bridge.next = VamResponse(ok=True, content={"value": "True", "undoGuarded": "true"})
    assert (await rig.call(UNDO, {}))["depth"] == 0


async def test_a_text_revert_is_exact(rig: Rig) -> None:
    rig.bridge.params[("Mia", "thing", "label")] = "Hello"
    await rig.set("bye", param="label")
    rig.bridge.next = VamResponse(ok=True, content={"value": "hello", "undoGuarded": "true"})
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert rig.depth() == 1


# --- review round 1 -------------------------------------------------------------------------------


async def test_two_parallel_undos_walk_back_two_levels(rig: Rig) -> None:
    import asyncio

    await rig.set("0.5")
    await rig.set("0.3")
    first, second = await asyncio.gather(rig.call(UNDO, {}), rig.call(UNDO, {}))
    assert {first["reverted"]["id"], second["reverted"]["id"]} == {1, 2}
    assert rig.value() == "1"
    assert rig.depth() == 0


async def test_two_parallel_undos_never_take_the_same_change(rig: Rig) -> None:
    # The owner's undo lock is what keeps a second undo from reading the same top entry while the
    # first one's guarded write is still in VaM. Held open here, so the race is real: the test
    # above passed by timing alone once the pre-revert ping went (pre-release cleanup A sweep).
    import asyncio

    await rig.set("0.5")
    await rig.set("0.3")

    async def slow(args: dict[str, Any]) -> VamResponse:
        if any(key.startswith("undoExpect") for key in args):
            await asyncio.sleep(0.05)
        return await rig.bridge.set_param(args)

    rig.transport.on_call("set_param", slow)
    first, second = await asyncio.gather(rig.call(UNDO, {}), rig.call(UNDO, {}))
    assert {first["reverted"]["id"], second["reverted"]["id"]} == {1, 2}
    assert rig.value() == "1"
    assert rig.depth() == 0


async def test_a_stale_scene_drops_every_entry_not_under_the_current_scene(rig: Rig) -> None:
    await rig.set("0.5")
    rig.bridge.scene = "inst.1"
    await rig.set("0.2", param="other")
    await rig.set("0.4", param="third")
    rig.bridge.scene = "inst.2"
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert "3" in str(err.value)
    assert rig.depth() == 0


async def test_a_stale_atom_keeps_that_atoms_entries_under_its_current_epoch(rig: Rig) -> None:
    await rig.set("0.5")  # Mia at 1.0
    rig.bridge.atom_epochs["Mia"] = "2.0"  # a new Mia object under the same uid
    await rig.set("0.2", param="other")  # recorded against the new Mia
    await rig.set("0.4", param="third")
    rig.bridge.atom_epochs["Mia"] = "3.0"
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert rig.depth() == 0
    await rig.set("0.6")
    rig.bridge.atom_epochs["Bob"] = "1.0"
    await rig.call(SET, {"atom": "Bob", "storable": "thing", "param": "size", "value": "0.1"})
    rig.bridge.atom_epochs["Mia"] = "4.0"
    await rig.call(UNDO, {})  # Bob's: fine
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})  # Mia's 3.0 entry is stale now
    assert rig.depth() == 0


async def test_a_controller_state_change_reverts(rig: Rig) -> None:
    rig.bridge.params[("Mia", "lKneeControl", "positionState")] = "Off"
    await rig.call(
        SET,
        {"atom": "Mia", "storable": "lKneeControl", "param": "positionState", "value": "On"},
    )
    await rig.call(UNDO, {})
    assert rig.bridge.params[("Mia", "lKneeControl", "positionState")] == "Off"


async def test_a_range_that_reads_restored_but_wrong_keeps_the_entry(rig: Rig) -> None:
    await rig.set("5")
    rig.bridge.next = VamResponse(
        ok=True,
        content={
            "value": "1",
            "undoGuarded": "true",
            "rangeRestored": "true",
            "min": "0",
            "max": "5",
        },
    )
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert rig.depth() == 1


def test_a_stale_drop_never_creates_a_stack() -> None:
    ledger = UndoLedger()
    content = {"value": "1", "before": "0", "undoSceneEpoch": "s.0", "undoAtomEpoch": "1.0"}
    ledger.record("o", SET, {"atom": "Mia", "storable": "t", "param": "p", "value": "1"}, content)
    entry = ledger.top("o")
    assert entry is not None
    assert ledger.drop_stale("ghost", entry, "scene", "s.1") == 0
    assert "ghost" not in ledger.owners()


# --- review round 2 -------------------------------------------------------------------------------


def test_an_atom_stale_session_entry_leaves_scene_scope_entries_alone() -> None:
    ledger = UndoLedger()
    epochs = {"undoSceneEpoch": "s.0", "undoAtomEpoch": "1.0"}
    ledger.record(
        "o",
        SET,
        {"scope": "scene", "storable": "L", "param": "p", "value": "1"},
        {"value": "1", "before": "0", **epochs},
    )
    ledger.record(
        "o",
        SET,
        {"scope": "session", "storable": "P", "param": "q", "value": "1"},
        {"value": "1", "before": "0", **{**epochs, "undoAtomEpoch": "2.0"}},
    )
    session_entry = ledger.top("o")
    assert session_entry is not None
    assert ledger.drop_stale("o", session_entry, "atom", "2.1") == 1
    assert [e.target["scope"] for e in ledger.entries("o")] == ["scene"]


async def test_a_stale_atom_keeps_a_change_made_while_its_undo_was_in_flight(rig: Rig) -> None:
    # Round-2 sweep survivor: an entry recorded under the atom's CURRENT epoch -- a set by the
    # same session landing mid-undo -- is not stale and must survive the drop.
    await rig.set("0.5")  # Mia at 1.0
    rig.bridge.atom_epochs["Mia"] = "2.0"

    def concurrent_set() -> None:
        rig.disp.undo_ledger.record(
            "claude:401",
            SET,
            {"atom": "Mia", "storable": "thing", "param": "other", "value": "0.2"},
            {"value": "0.2", "before": "1", "undoSceneEpoch": "inst.0", "undoAtomEpoch": "2.0"},
        )

    rig.bridge.on_guarded = concurrent_set
    with pytest.raises(HubToolError):
        await rig.call(UNDO, {})
    assert [e.target["param"] for e in rig.disp.undo_ledger.entries("claude:401")] == ["other"]


# --- pre-release cleanup A (D3): a revert asks nothing first -------------------------------------
# The hub no longer pings the plugin for `undoGuards` before a revert: the plugin and the hub change
# together, so the plugin checks the guards it is sent. The guarded write's own reply must still
# say so (`undoGuarded`), and every way that write can fail keeps the entry.


async def test_a_revert_sends_only_its_guarded_write(rig: Rig) -> None:
    await rig.set("0.5")
    before = len(rig.transport.sent_frames)
    await rig.call(UNDO, {})
    assert [tool for tool, _ in rig.transport.sent_frames[before:]] == ["set_param"]
    assert rig.depth() == 0


async def test_a_revert_with_vam_closed_sends_nothing_and_pops_nothing(rig: Rig) -> None:
    await rig.set("0.5")
    writes = len(rig.sent("set_param"))
    before = len(rig.transport.sent_frames)
    rig.transport.disconnect()
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "vam_not_connected"
    assert len(rig.sent("set_param")) == writes  # the bridge was handed nothing
    # Nothing, or the one guarded write that met the closed link: never a retry loop.
    tools_after = [tool for tool, _ in rig.transport.sent_frames[before:]]
    assert tools_after in ([], ["set_param"])
    assert rig.depth() == 1


async def test_an_unreachable_vam_mid_revert_keeps_the_entry(rig: Rig) -> None:
    from vam_mcp.transport import VamUnavailable

    await rig.set("0.5")

    async def down(args: dict[str, Any]) -> VamResponse:
        raise VamUnavailable("link down")

    rig.transport.on_call("set_param", down)
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == "vam_not_connected"
    assert "still on the stack" in str(err.value)
    assert rig.depth() == 1


@pytest.mark.parametrize(
    ("raised", "category"),
    [("timeout", "timeout"), ("transport", "internal")],
)
async def test_a_failed_revert_write_gets_its_own_category(
    rig: Rig, raised: str, category: str
) -> None:
    from vam_mcp.transport import TransportError, VamTimeout

    await rig.set("0.5")

    async def failing(args: dict[str, Any]) -> VamResponse:
        if raised == "timeout":
            raise VamTimeout("no answer")
        raise TransportError("garbled frame")

    rig.transport.on_call("set_param", failing)
    with pytest.raises(HubToolError) as err:
        await rig.call(UNDO, {})
    assert err.value.category == category
    assert rig.depth() == 1
