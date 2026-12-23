# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The live smoke suite judges by an INDEPENDENT after-state wherever another reader can see it, not
by the action's own report.

These drive the checks against a fake `call` so the judgement itself is tested without VaM: an
action that answers ok but did nothing must FAIL. The live run (scripts/live_smoke.py) is what
proves the wiring; this proves the checks would notice if it lied.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import configure

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_smoke.py"
_spec = importlib.util.spec_from_file_location("live_smoke", SCRIPT)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke"] = smoke
_spec.loader.exec_module(smoke)


def _fake(responses: dict[str, list[tuple[bool, Any]]]) -> Any:
    """Each tool name answers from its own queue, in order; the last answer repeats."""

    async def call(name: str, _args: dict[str, Any]) -> tuple[bool, Any]:
        queue = responses.get(name, [(False, {})])
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return call


def _run(check: Any, call: Any, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(check(call, ctx if ctx is not None else {}))
    return result


def test_a_move_that_reports_ok_but_did_not_move_FAILS() -> None:
    same = {"position": {"x": 0.0, "y": 1.0, "z": 0.0}}
    call = _fake(
        {
            "vam_core_get_transform": [(False, same), (False, same)],
            "vam_core_set_transform": [(False, {"ok": True})],
        }
    )
    assert _run(smoke.check_move, call, {"atom": "SmokeCube"})["passed"] is False


def test_a_move_that_lands_on_target_passes() -> None:
    call = _fake(
        {
            "vam_core_get_transform": [
                (False, {"position": {"x": 0.0, "y": 1.0, "z": 0.0}}),
                (False, {"position": {"x": 0.25, "y": 1.0, "z": 0.0}}),
            ],
            "vam_core_set_transform": [(False, {})],
            "vam_core_list_atoms": [
                (False, {"items": [{"id": "SmokeCube", "position": {"x": 0.25, "y": 1.0, "z": 0}}]})
            ],
        }
    )
    assert _run(smoke.check_move, call, {"atom": "SmokeCube"})["passed"] is True


def test_a_move_whose_readback_ECHOES_the_target_but_the_atom_stayed_FAILS() -> None:
    # get_transform reporting the commanded target is not evidence; list_atoms' position is.
    call = _fake(
        {
            "vam_core_get_transform": [
                (False, {"position": {"x": 0.0, "y": 1.0, "z": 0.0}}),
                (False, {"position": {"x": 0.25, "y": 1.0, "z": 0.0}}),
            ],
            "vam_core_set_transform": [(False, {})],
            "vam_core_list_atoms": [
                (False, {"items": [{"id": "SmokeCube", "position": {"x": 0.0, "y": 1.0, "z": 0}}]})
            ],
        }
    )
    assert _run(smoke.check_move, call, {"atom": "SmokeCube"})["passed"] is False


def test_health_that_says_connected_while_nothing_answers_FAILS() -> None:
    call = _fake(
        {
            "vam_health": [(False, {"vam_connected": True})],
            "vam_core_list_atoms": [(True, "vam_not_connected")],
        }
    )
    assert _run(smoke.check_health, call)["passed"] is False


def test_health_with_a_real_round_trip_passes() -> None:
    call = _fake(
        {
            "vam_health": [(False, {"vam_connected": True})],
            "vam_core_list_atoms": [(False, {"items": []})],
        }
    )
    assert _run(smoke.check_health, call)["passed"] is True


def test_a_remove_whose_atom_is_still_listed_FAILS() -> None:
    listed = {"items": [{"id": "SmokeCube", "type": "Cube"}]}
    call = _fake(
        {
            "vam_core_list_atoms": [(False, listed), (False, listed)],
            "vam_core_remove_atom": [(False, {"commit_token": "t"})],
            "vam_core_remove_atom_commit": [(False, {"removed": "SmokeCube"})],
        }
    )
    assert _run(smoke.check_remove_atom, call, {"atom": "SmokeCube"})["passed"] is False


def test_a_remove_that_really_removed_passes() -> None:
    call = _fake(
        {
            "vam_core_list_atoms": [
                (False, {"items": [{"id": "SmokeCube", "type": "Cube"}]}),
                (False, {"items": []}),
            ],
            "vam_core_remove_atom": [(False, {"commit_token": "t"})],
            "vam_core_remove_atom_commit": [(False, {"removed": "SmokeCube"})],
        }
    )
    assert _run(smoke.check_remove_atom, call, {"atom": "SmokeCube"})["passed"] is True


def test_a_check_that_raises_is_recorded_as_failed_not_skipped() -> None:
    async def boom(_name: str, _args: dict[str, Any]) -> tuple[bool, Any]:
        raise RuntimeError("link dropped")

    results = asyncio.run(smoke.run_checks(boom, {"vam_root": "."}))
    assert len(results) == len(smoke.CHECKS)
    assert not any(r["passed"] for r in results)


def test_every_result_carries_before_action_after_and_observer() -> None:
    results = asyncio.run(smoke.run_checks(_fake({}), {"vam_root": "."}))
    for r in results:
        assert {"check", "before", "action", "after", "observer", "passed"} <= set(r)


def test_an_UNRECOGNISED_listing_shape_fails_both_atom_checks() -> None:
    # list_atoms returns `items[].id`. From any other shape the parser reads nothing, and reading
    # nothing must FAIL, never pass vacuously.
    other_shape = {"atoms": [{"uid": "SmokeCube"}]}
    add = _fake(
        {
            "vam_core_list_atoms": [(False, {"items": []}), (False, other_shape)],
            "vam_core_add_atom": [(False, {"created": "SmokeCube"})],
        }
    )
    assert _run(smoke.check_add_atom, add, {})["passed"] is False
    remove = _fake(
        {
            "vam_core_list_atoms": [(False, other_shape), (False, {"items": []})],
            "vam_core_remove_atom": [(False, {"commit_token": "t"})],
            "vam_core_remove_atom_commit": [(False, {"removed": "SmokeCube"})],
        }
    )
    assert _run(smoke.check_remove_atom, remove, {"atom": "SmokeCube"})["passed"] is False


# --- atoms family ---------------------------------------------------------------------------------
# The fakes answer in the REAL shapes, taken from the bridge's recorded replies
# (tests/fixtures/wire/replies/): SimpleJSON sends booleans as the strings "true"/"false", a
# storable-level describe_atom lists param NAMES, and get_state carries a `selection` object.


class FakeVaM:
    """Just enough VaM for the atoms checks: one atom's on/hidden flags and a selection."""

    def __init__(self, *, applies: bool = True, undoes: bool = True, hidden: bool = False) -> None:
        self.state = {"on": True, "hidden": hidden}
        self.selection = ""
        self.applies = applies
        self.undoes = undoes
        self.sets = 0
        self.calls: list[str] = []
        self.raise_on = ""

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append(name)
        if name == self.raise_on:
            raise RuntimeError("link dropped")
        if name == "vam_core_list_atoms":
            entry = {
                "id": "SmokeCube",
                "on": str(self.state["on"]).lower(),
                "hidden": str(self.state["hidden"]).lower(),
            }
            return False, {"items": [entry], "total": "1"}
        if name == "vam_core_set_atom_state":
            self.sets += 1
            first = self.sets % 2 == 1
            if (first and self.applies) or (not first and self.undoes):
                for flag in ("on", "hidden"):
                    if flag in args:
                        self.state[flag] = bool(args[flag])
            return False, {"atom": "SmokeCube"}
        if name == "vam_core_command":
            self.selection = args.get("atom", "") if args["command"] == "select" else ""
            return False, {"selection": {"atom": self.selection, "controller": ""}}
        if name == "vam_core_get_state":
            return False, {
                "ready": "true",
                "loading": "false",
                "selection": {"atom": self.selection, "controller": ""},
            }
        return False, {}


def test_atom_state_with_a_vam_that_obeys_passes() -> None:
    vam = FakeVaM()
    assert _run(smoke.check_atom_state, vam.call, {"atom": "SmokeCube"})["passed"] is True
    assert vam.state == {"on": True, "hidden": False}


def test_atom_state_that_reports_ok_but_changes_nothing_FAILS() -> None:
    vam = FakeVaM(applies=False)
    assert _run(smoke.check_atom_state, vam.call, {"atom": "SmokeCube"})["passed"] is False


def test_atom_state_whose_undo_does_not_take_FAILS() -> None:
    vam = FakeVaM(undoes=False)
    assert _run(smoke.check_atom_state, vam.call, {"atom": "SmokeCube"})["passed"] is False


def test_an_atom_that_was_hidden_before_is_left_hidden() -> None:
    vam = FakeVaM(hidden=True)
    _run(smoke.check_atom_state, vam.call, {"atom": "SmokeCube"})
    assert vam.state["hidden"] is True


def test_atom_state_undoes_its_change_even_when_the_observer_fails() -> None:
    vam = FakeVaM()
    reads = {"n": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_list_atoms":
            reads["n"] += 1
            if reads["n"] == 2:  # the read right after turning the atom off
                raise RuntimeError("timeout")
        return await vam.call(name, args)

    with pytest.raises(RuntimeError):
        _run(smoke.check_atom_state, flaky, {"atom": "SmokeCube"})
    assert vam.state["on"] is True


def test_atom_state_errors_FAIL() -> None:
    vam = FakeVaM()

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        return (True, data) if name == "vam_core_set_atom_state" else (err, data)

    assert _run(smoke.check_atom_state, erring, {"atom": "SmokeCube"})["passed"] is False


def test_atom_checks_without_a_smoke_atom_FAIL_and_touch_nothing() -> None:
    for check in (smoke.check_atom_state, smoke.check_describe_atom, smoke.check_get_state):
        vam = FakeVaM()
        assert _run(check, vam.call, {})["passed"] is False
        assert vam.calls == []


_DESCRIBED = {
    "items": ["holdPositionSpring", "holdRotationSpring"],
    "total": "2",
    "complete": "true",
}


def test_a_describe_listing_the_stock_param_that_reads_back_passes() -> None:
    call = _fake(
        {
            "vam_core_describe_atom": [(False, _DESCRIBED)],
            "vam_core_get_param": [(False, {"value": "1000"})],
        }
    )
    assert _run(smoke.check_describe_atom, call, {"atom": "SmokeCube"})["passed"] is True


def test_a_describe_missing_the_stock_param_FAILS() -> None:
    call = _fake(
        {
            "vam_core_describe_atom": [(False, {"items": ["somethingElse"], "total": "1"})],
            "vam_core_get_param": [(False, {"value": "1"})],
        }
    )
    assert _run(smoke.check_describe_atom, call, {"atom": "SmokeCube"})["passed"] is False


def test_a_describe_whose_param_does_not_read_back_FAILS() -> None:
    call = _fake(
        {
            "vam_core_describe_atom": [(False, _DESCRIBED)],
            "vam_core_get_param": [(True, "not_found")],
        }
    )
    assert _run(smoke.check_describe_atom, call, {"atom": "SmokeCube"})["passed"] is False


def test_a_describe_in_an_unexpected_shape_FAILS_rather_than_crashing() -> None:
    odd = {"items": [{"storable": "control", "param": "holdPositionSpring"}]}
    call = _fake(
        {
            "vam_core_describe_atom": [(False, odd)],
            "vam_core_get_param": [(False, {"value": "1"})],
        }
    )
    assert _run(smoke.check_describe_atom, call, {"atom": "SmokeCube"})["passed"] is False


def test_get_state_reporting_the_selection_the_check_made_passes() -> None:
    vam = FakeVaM()
    assert _run(smoke.check_get_state, vam.call, {"atom": "SmokeCube"})["passed"] is True
    assert vam.selection == ""  # cleared again


def test_get_state_that_never_sees_the_selection_FAILS() -> None:
    vam = FakeVaM()

    async def stale(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        if name == "vam_core_get_state":
            data = {**data, "selection": {"atom": "", "controller": ""}}
        return err, data

    assert _run(smoke.check_get_state, stale, {"atom": "SmokeCube"})["passed"] is False


@pytest.mark.parametrize(
    "state",
    [
        {"ready": "true", "loading": "true"},
        {"ready": "false", "loading": "false"},
        {"ready": "true"},
    ],
)
def test_get_state_loading_not_ready_or_missing_a_field_FAILS(state: dict[str, str]) -> None:
    vam = FakeVaM()

    async def partial(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        if name == "vam_core_get_state":
            data = {**state, "selection": data["selection"]}
        return err, data

    assert _run(smoke.check_get_state, partial, {"atom": "SmokeCube"})["passed"] is False


def test_get_state_clears_the_selection_even_when_the_read_fails() -> None:
    vam = FakeVaM()
    seen: list[str] = []

    async def failing(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        seen.append(str(args.get("command", name)))
        if name == "vam_core_get_state" and vam.selection:
            raise RuntimeError("timeout")
        return await vam.call(name, args)

    with pytest.raises(RuntimeError):
        _run(smoke.check_get_state, failing, {"atom": "SmokeCube"})
    assert vam.selection == "" and "clear_selection" in seen


def test_get_state_whose_clear_did_not_take_FAILS() -> None:
    vam = FakeVaM()

    async def sticky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_command" and args.get("command") == "clear_selection":
            return False, {"selection": {"atom": vam.selection, "controller": ""}}
        return await vam.call(name, args)

    assert _run(smoke.check_get_state, sticky, {"atom": "SmokeCube"})["passed"] is False


def test_a_stop_inside_the_client_task_group_exits_with_its_message_not_a_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 'lease status unknown ... left alone' stop is a SystemExit raised inside the MCP
    stdio client's task group, which wraps it in a BaseExceptionGroup. Left wrapped, the user
    would see a group traceback instead of the one line, so main must exit with the line."""
    message = "lease status unknown (unreadable or refused) after 5 tries, so nothing was run"

    async def stopping_live(_root: str, _no_scene: bool) -> list[dict[str, Any]]:
        # The real shape: ClientSession's task group inside stdio_client's, each wrapping what it
        # got, so the SystemExit is two groups deep.
        inner = BaseExceptionGroup("unhandled errors in a TaskGroup", [SystemExit(message)])
        raise BaseExceptionGroup("unhandled errors in a TaskGroup", [inner])

    monkeypatch.setattr(smoke, "_live", stopping_live)
    with pytest.raises(SystemExit) as stop:
        smoke.main(["--vam-root", "C:/VaM", "--evidence", "unused.json"])
    assert stop.type is SystemExit
    assert stop.value.code == message


def test_a_real_error_inside_the_task_group_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a wrapped SystemExit is unwrapped: a genuine error in the group still propagates."""

    async def failing_live(_root: str, _no_scene: bool) -> list[dict[str, Any]]:
        inner = BaseExceptionGroup("unhandled errors in a TaskGroup", [RuntimeError("boom")])
        raise BaseExceptionGroup("unhandled errors in a TaskGroup", [inner])

    monkeypatch.setattr(smoke, "_live", failing_live)
    with pytest.raises(BaseExceptionGroup) as group:
        smoke.main(["--vam-root", "C:/VaM", "--evidence", "unused.json"])
    leaf = group.value
    while isinstance(leaf, BaseExceptionGroup):
        leaf = leaf.exceptions[0]
    assert isinstance(leaf, RuntimeError)


def test_the_suite_refuses_to_start_without_a_vam_folder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    none = configure.Detection(None, (), "no VaM install found in any known location")
    monkeypatch.setattr(smoke, "resolve_vam_root", lambda *a, **k: none, raising=False)

    async def never(*_a: Any) -> list[dict[str, Any]]:
        raise AssertionError("the suite must not start")

    monkeypatch.setattr(smoke, "_live", never)
    with pytest.raises(SystemExit) as stop:
        smoke.main(["--evidence", "unused.json"])
    assert stop.value.code == 2
    assert "no VaM install found" in capsys.readouterr().err
