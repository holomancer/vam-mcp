# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The params family of live smoke checks (pre-launch spec section 8).

The fake answers in the shapes the smoke HARNESS saw live on 2026-11-16
(tests/fixtures/smoke/live-shapes-2026-11-16.json): get_param gives the BARE value (the harness
parses the tool result's text, so it arrives as a number), storable_json get gives
{"storable", "json"} with string values. set_param's bare value in that file is SUPERSEDED: since
G-034 it answers an object {value, before, undo}, the dispatch fixture's shape (G-044, where a judge
reading the old shape failed a write that had landed). Each check must FAIL when a tool
reports ok but did nothing, and must put the smoke atom back as it found it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_params", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_params"] = smoke
_spec.loader.exec_module(smoke)

SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
#: What set_param answers since G-034 (#288): an object, from the dispatch fixture (G-044).
SET_PARAM_REPLY: dict[str, Any] = json.loads(
    (ROOT / "tests" / "fixtures" / "dispatch" / "vam_core_set_param.json").read_text(
        encoding="utf-8"
    )
)["cases"]["probe:default"]["results"][0]["result"]
CTX = {"atom": "SmokeCube"}


class ParamVaM:
    """The smoke Cube's `scale` and `control` storables, answering in the live shapes."""

    def __init__(
        self,
        *,
        sets_take: bool = True,
        restores_take: bool = True,
        actions_work: bool = True,
        get_lies: bool = False,
        undo_takes: bool = True,
        undo_cap: int = 100,
    ) -> None:
        self.values = {("scale", "scale"): "1", ("control", "holdPositionSpring"): "5000"}
        self.store1: dict[tuple[str, str], str] = {}
        self.sets_take = sets_take
        self.restores_take = restores_take
        self.actions_work = actions_work
        self.get_lies = get_lies
        self.calls: list[str] = []
        #: G-034: the session's undo stack as vam_core_undo keeps it: (id, key, value replaced),
        #: capped like the hub's (the oldest goes).
        self.undo_takes = undo_takes
        self.undo_cap = undo_cap
        self.undo: list[tuple[int, tuple[str, str], str]] = []
        self.undo_ids = 0

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append(name)
        key = (args.get("storable", ""), args.get("param", ""))
        if name == "vam_core_get_param":
            value = "9.99" if self.get_lies else self.values.get(key)
            # The harness sees the BARE value (a number), as live.
            return (False, float(value)) if value is not None else (True, "not_found")
        if name == "vam_core_set_param":
            before = self.values[key]
            if self.sets_take:
                self.undo_ids += 1
                self.undo.append((self.undo_ids, key, before))
                del self.undo[: max(0, len(self.undo) - self.undo_cap)]
                self.values[key] = _num(args["value"])
            # G-044: the OBJECT set_param answers since G-034, in the dispatch fixture's shape.
            undo = {"recorded": True, "id": self.undo_ids, "depth": len(self.undo)}
            return False, {"value": _num(args["value"]), "before": before, "undo": undo}
        if name == "vam_core_undo":
            mode = args.get("mode", "revert")
            if mode == "list":
                entries = [
                    {"id": i, "target": {"storable": k[0], "param": k[1]}, "before": was}
                    for i, k, was in reversed(self.undo)
                ]
                return False, {"entries": entries, "depth": len(self.undo)}
            if not self.undo:
                return True, "not_found"
            if mode == "revert" and not self.undo_takes:
                return True, "readback_mismatch"  # as the hub: a failed revert keeps its entry
            _id, key, was = self.undo.pop()
            if mode == "revert":
                self.values[key] = was
            entry = {"target": {"storable": key[0], "param": key[1]}, "before": was}
            done = "reverted" if mode == "revert" else "discarded"
            return False, {done: entry, "depth": len(self.undo)}
        if name == "vam_core_storable_json":
            storable = args["storable"]
            if args["mode"] == "get":
                doc = {"id": storable}
                doc.update({p: v for (s, p), v in self.values.items() if s == storable})
                return False, {"storable": storable, "json": doc}
            if self.restores_take:
                for param, value in args["json"].items():
                    self.values[(storable, param)] = str(value)
            return False, {
                "storable": storable,
                "applied": "1",
                "notApplied": [],
                "notCompared": [],
                "complete": "true",
                "resetMissing": "false",
            }
        if name == "vam_core_invoke_action":
            storable = args["storable"]
            if self.actions_work and args["action"] == "SaveToStore1":
                self.store1 = {k: v for k, v in self.values.items() if k[0] == storable}
            elif self.actions_work and args["action"] == "RestoreAllFromStore1":
                self.values.update(self.store1)
            return False, {
                "atom": "SmokeCube",
                "storable": storable,
                "action": args["action"],
                "kinds": ["action"],
                "invoked": "true",
                "invokedMeans": SHAPES["vam_core_invoke_action"]["invokedMeans"],
            }
        if name == "vam_core_batch_read":
            results = []
            for op in args["ops"]:
                err, data = await self.call(op["tool"], op["arguments"])
                content = None if err else f"{data:g}"
                results.append(
                    {
                        "tool": op["tool"],
                        "ok": not err,
                        "content": content,
                        "error": None,
                        "category": None,
                    }
                )
            return False, {"results": results, "requested": len(results), "failed": 0}
        return False, {}


def _num(value: Any) -> str:
    text = f"{float(value):g}"
    return text


def _run(check: Any, vam: ParamVaM, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(check(vam.call, dict(CTX) if ctx is None else ctx))
    return result


def test_the_fake_answers_in_the_shapes_captured_live() -> None:
    vam = ParamVaM()
    got_param = asyncio.run(vam.call("vam_core_get_param", {"storable": "scale", "param": "scale"}))
    assert type(got_param[1]) is type(SHAPES["vam_core_get_param"])  # a bare number, as live
    got = asyncio.run(vam.call("vam_core_storable_json", {"mode": "get", "storable": "scale"}))[1]
    assert got.keys() == SHAPES["vam_core_storable_json#get"].keys()


PARAM_CHECKS = (
    "check_set_param",
    "check_storable_json",
    "check_invoke_action",
    "check_batch_read",
    "check_undo",
)


@pytest.mark.parametrize("name", PARAM_CHECKS)
def test_a_vam_that_obeys_passes_and_is_left_as_found(name: str) -> None:
    vam = ParamVaM()
    before = dict(vam.values)
    assert _run(getattr(smoke, name), vam)["passed"] is True
    assert vam.values == before


def test_an_undo_that_fails_FAILS_and_the_check_cleans_up_after_itself() -> None:
    vam = ParamVaM(undo_takes=False)
    assert _run(smoke.check_undo, vam)["passed"] is False
    assert vam.values[("scale", "scale")] == "1"
    assert vam.undo == []  # the put-back's own entry was discarded


def test_set_param_that_reports_ok_but_changes_nothing_FAILS() -> None:
    assert _run(smoke.check_set_param, ParamVaM(sets_take=False))["passed"] is False


def test_get_param_that_disagrees_with_the_storable_FAILS() -> None:
    assert _run(smoke.check_set_param, ParamVaM(get_lies=True))["passed"] is False


def test_storable_json_restore_that_does_not_take_FAILS() -> None:
    assert _run(smoke.check_storable_json, ParamVaM(restores_take=False))["passed"] is False


def test_invoke_action_that_runs_nothing_FAILS() -> None:
    assert _run(smoke.check_invoke_action, ParamVaM(actions_work=False))["passed"] is False


def test_batch_read_disagreeing_with_single_reads_FAILS() -> None:
    vam = ParamVaM()

    async def stale(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        if name == "vam_core_batch_read":
            for r in data["results"]:
                r["content"] = "0"
        return err, data

    assert asyncio.run(smoke.check_batch_read(stale, dict(CTX)))["passed"] is False


@pytest.mark.parametrize("name", PARAM_CHECKS)
def test_without_a_smoke_atom_a_params_check_FAILS_and_touches_nothing(name: str) -> None:
    vam = ParamVaM()
    assert _run(getattr(smoke, name), vam, {})["passed"] is False
    assert vam.calls == []


@pytest.mark.parametrize(
    "name", ("check_set_param", "check_storable_json", "check_invoke_action", "check_undo")
)
def test_the_scale_is_put_back_even_when_an_observer_fails(name: str) -> None:
    vam = ParamVaM()
    reads = {"n": 0}

    async def flaky(tool: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if tool == "vam_core_storable_json" and args.get("mode") == "get":
            reads["n"] += 1
            if reads["n"] == 2:
                raise RuntimeError("timeout")
        return await vam.call(tool, args)

    with pytest.raises(RuntimeError):
        asyncio.run(getattr(smoke, name)(flaky, dict(CTX)))
    assert vam.values[("scale", "scale")] == "1"


class OnceVaM(ParamVaM):
    """A VaM whose FIRST write of a kind takes and whose later ones do not: the put-back fails."""

    def __init__(self, tool: str) -> None:
        super().__init__()
        self.tool = tool
        self.writes = 0

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        is_write = name == self.tool and (
            name == "vam_core_set_param" or args.get("mode") == "restore"
        )
        if is_write:
            self.writes += 1
            if self.writes > 1:
                self.sets_take = self.restores_take = False
        result = await super().call(name, args)
        self.sets_take = self.restores_take = True
        return result


def test_set_param_whose_put_back_does_not_take_FAILS() -> None:
    assert _run(smoke.check_set_param, OnceVaM("vam_core_set_param"))["passed"] is False


def test_storable_json_whose_put_back_does_not_take_FAILS() -> None:
    assert _run(smoke.check_storable_json, OnceVaM("vam_core_storable_json"))["passed"] is False


def test_storable_json_reporting_an_incomplete_restore_FAILS() -> None:
    vam = ParamVaM()

    async def incomplete(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        if name == "vam_core_storable_json" and args.get("mode") == "restore":
            data = {**data, "complete": "false", "notApplied": ["scale"]}
        return err, data

    assert asyncio.run(smoke.check_storable_json(incomplete, dict(CTX)))["passed"] is False


def test_storable_json_check_with_a_lying_get_param_FAILS() -> None:
    assert _run(smoke.check_storable_json, ParamVaM(get_lies=True))["passed"] is False


def test_batch_read_whose_ops_report_failure_FAILS() -> None:
    vam = ParamVaM()

    async def failing_ops(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        if name == "vam_core_batch_read":
            for r in data["results"]:
                r["ok"] = False
        return err, data

    assert asyncio.run(smoke.check_batch_read(failing_ops, dict(CTX)))["passed"] is False


def test_a_wrapped_result_from_another_client_is_read_too() -> None:
    assert smoke._result({"result": "1.25"}) == "1.25"
    assert smoke._result(1.25) == "1.25"
    assert smoke._result(None) == ""


# --- review findings ----------------------------------------------------------------------------


def test_invoke_action_whose_change_step_did_not_take_FAILS() -> None:
    # If the change before the restore never happened, a restore that does nothing would read back
    # the saved value and look like a success: the pre-restore state must be checked.
    vam = ParamVaM(actions_work=False)
    sets = {"n": 0}

    async def change_fails(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_set_param":
            sets["n"] += 1
            if sets["n"] == 2:  # the change step
                return True, "timeout"
        return await vam.call(name, args)

    assert asyncio.run(smoke.check_invoke_action(change_fails, dict(CTX)))["passed"] is False


def test_invoke_action_whose_put_back_does_not_take_FAILS() -> None:
    vam = ParamVaM()
    sets = {"n": 0}

    async def put_back_fails(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_set_param":
            sets["n"] += 1
            if sets["n"] == 3:  # the put-back
                return False, float(args["value"])
        return await vam.call(name, args)

    assert asyncio.run(smoke.check_invoke_action(put_back_fails, dict(CTX)))["passed"] is False


@pytest.mark.parametrize(
    ("name", "tool"),
    [
        ("check_set_param", "vam_core_set_param"),
        ("check_storable_json", "vam_core_storable_json"),
        ("check_invoke_action", "vam_core_invoke_action"),
        ("check_batch_read", "vam_core_batch_read"),
    ],
)
def test_a_tool_reporting_an_error_FAILS_even_if_the_effect_happened(name: str, tool: str) -> None:
    vam = ParamVaM()

    async def erring(called: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(called, args)
        restore = called == "vam_core_storable_json" and args.get("mode") == "restore"
        if called == tool and (called != "vam_core_storable_json" or restore):
            return True, data
        return err, data

    assert asyncio.run(getattr(smoke, name)(erring, dict(CTX)))["passed"] is False


def test_a_batch_that_drops_an_op_FAILS() -> None:
    vam = ParamVaM()

    async def short(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        if name == "vam_core_batch_read":
            data = {**data, "results": data["results"][:1], "requested": 1}
        return err, data

    assert asyncio.run(smoke.check_batch_read(short, dict(CTX)))["passed"] is False


@pytest.mark.parametrize(
    "name", ("check_set_param", "check_storable_json", "check_invoke_action", "check_undo")
)
def test_an_unreadable_before_state_FAILS_and_writes_nothing(name: str) -> None:
    vam = ParamVaM()
    writes: list[str] = []

    async def unreadable(called: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if called == "vam_core_storable_json" and args.get("mode") == "get":
            return True, "not_connected"
        if called in ("vam_core_set_param", "vam_core_invoke_action", "vam_core_undo") or (
            called == "vam_core_storable_json" and args.get("mode") == "restore"
        ):
            writes.append(called)
        return await vam.call(called, args)

    assert asyncio.run(getattr(smoke, name)(unreadable, dict(CTX)))["passed"] is False
    assert writes == [] and vam.values[("scale", "scale")] == "1"


def test_batch_read_checks_get_param_against_another_reader() -> None:
    # A get_param that ignored the param name (always answering the scale) must fail: the second
    # read is compared with storable_json's view of `control`.
    vam = ParamVaM()

    async def ignores_name(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_get_param":
            return False, float(vam.values[("scale", "scale")])
        if name == "vam_core_batch_read":
            return False, {
                "results": [
                    {"tool": "vam_core_get_param", "ok": True, "content": "1"} for _ in args["ops"]
                ],
                "requested": len(args["ops"]),
                "failed": 0,
            }
        return await vam.call(name, args)

    assert asyncio.run(smoke.check_batch_read(ignores_name, dict(CTX)))["passed"] is False


def test_every_captured_shape_is_what_the_fake_answers() -> None:
    vam = ParamVaM()
    probes: dict[str, tuple[str, dict[str, Any]]] = {
        "vam_core_get_param": ("vam_core_get_param", {"storable": "scale", "param": "scale"}),
        "vam_core_set_param": (
            "vam_core_set_param",
            {"storable": "scale", "param": "scale", "value": 1.5},
        ),
        "vam_core_storable_json#get": (
            "vam_core_storable_json",
            {"mode": "get", "storable": "scale"},
        ),
        "vam_core_storable_json#restore": (
            "vam_core_storable_json",
            {"mode": "restore", "storable": "scale", "json": {"scale": "1"}},
        ),
        "vam_core_invoke_action": (
            "vam_core_invoke_action",
            {"storable": "scale", "action": "SaveToStore1"},
        ),
        "vam_core_batch_read": (
            "vam_core_batch_read",
            {
                "ops": [
                    {
                        "tool": "vam_core_get_param",
                        "arguments": {"storable": "scale", "param": "scale"},
                    }
                ]
            },
        ),
    }
    for key, (tool, args) in probes.items():
        _err, got = asyncio.run(vam.call(tool, args))
        # G-044: set_param's 2026-11-16 bare value was superseded by G-034's object; its shape is
        # the dispatch fixture's, as the hub answers today.
        want = SET_PARAM_REPLY if key == "vam_core_set_param" else SHAPES[key]
        assert type(got) is type(want), key
        if isinstance(want, dict):
            assert set(got) == set(want), f"{key}: {sorted(set(got) ^ set(want))}"
            if key == "vam_core_set_param":
                assert set(got["undo"]) == set(want["undo"])


def test_each_result_names_the_tools_it_exercised() -> None:
    vam = ParamVaM()
    results = asyncio.run(smoke.run_checks(vam.call, {"vam_root": ".", "atom": "SmokeCube"}))
    by_check = {r["check"]: r for r in results}
    assert "vam_core_batch_read" in by_check["batch_read"]["covers"]


def test_a_bool_result_reads_as_true_or_false() -> None:
    assert smoke._result(True) == "true" and smoke._result(False) == "false"


def test_invoke_action_after_a_change_that_silently_did_not_take_FAILS() -> None:
    # No error anywhere: the change just did not happen, and the restore did nothing. Only the
    # pre-restore read can tell this from a working restore.
    vam = ParamVaM(actions_work=False)
    sets = {"n": 0}

    async def silent(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_set_param":
            sets["n"] += 1
            if sets["n"] == 2:  # the change step reports success but changes nothing
                return False, float(args["value"])
        return await vam.call(name, args)

    assert asyncio.run(smoke.check_invoke_action(silent, dict(CTX)))["passed"] is False


# --- G-032: `vam-mcp call`, the CLI a script uses, through the same hub -------------------------

YOU = "proc:4242"


class CliVaM(ParamVaM):
    """ParamVaM plus the lease status and a fake `vam-mcp call` that meets the lease and the
    client-gated refusal the way the real command does. Each flag breaks one leg."""

    def __init__(
        self,
        *,
        cli_write_takes: bool = True,
        cli_write_exit: int = 0,
        peer_refused: bool = True,
        peer_retriable: bool = True,
        gated_refused: bool = True,
        you: str | None = YOU,
    ) -> None:
        super().__init__()
        self.cli_write_takes = cli_write_takes
        self.cli_write_exit = cli_write_exit
        self.peer_refused = peer_refused
        self.peer_retriable = peer_retriable
        self.gated_refused = gated_refused
        self.you = you
        self.cli: list[tuple[list[str], dict[str, str]]] = []

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_lease" and args.get("mode") == "status":
            return False, {"you": self.you, "holder": {"session": self.you}}
        return await super().call(name, args)

    async def run_cli(self, argv: list[str], env: dict[str, str]) -> tuple[int, Any, str]:
        self.cli.append((argv, env))
        tool = argv[1]
        if tool == "vam_core_audio_output":
            if self.gated_refused:
                refusal = {"category": "permission_denied", "retriable": False, "message": "m"}
                return 1, refusal, "call: refused"
            return 0, {}, ""
        args = json.loads(argv[2])
        session = env.get("VAM_LEASE_SESSION")
        if session != self.you and self.peer_refused:
            held = {"category": "lease_held", "retriable": self.peer_retriable, "message": "m"}
            return 1, held, "call: failed"
        if session == self.you and not self.cli_write_takes:
            return self.cli_write_exit, float(args["value"]), ""
        self.values[("scale", "scale")] = _num(args["value"])
        return self.cli_write_exit, {"result": float(args["value"])}, ""


def _run_cli_check(vam: CliVaM, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    use = {**CTX, "run_cli": vam.run_cli} if ctx is None else ctx
    result: dict[str, Any] = asyncio.run(smoke.check_cli_call(vam.call, use))
    return result


def test_cli_call_passes_and_leaves_the_cube_as_found() -> None:
    vam = CliVaM()
    result = _run_cli_check(vam)
    assert result["passed"] is True
    assert vam.values[("scale", "scale")] == "1"
    # The CLI's stderr is kept in the evidence, so a failing live leg says why.
    assert result["action"]["peer"][2] == "call: failed"
    sessions = [env.get("VAM_LEASE_SESSION") for _argv, env in vam.cli]
    # The write runs as the run's own session, the second as a peer, as the spec's ruling 2 says.
    assert sessions[0] == YOU and sessions[1] == smoke.CLI_PEER_SESSION
    assert [argv[1] for argv, _env in vam.cli] == [
        "vam_core_set_param",
        "vam_core_set_param",
        "vam_core_audio_output",
    ]


@pytest.mark.parametrize(
    "broken",
    [
        {"cli_write_takes": False},
        {"cli_write_exit": 1},
        {"peer_refused": False},
        {"peer_retriable": False},
        {"gated_refused": False},
    ],
    ids=["write-ignored", "write-exit-1", "peer-not-refused", "peer-not-retriable", "gated-ran"],
)
def test_cli_call_FAILS_when_one_leg_is_broken(broken: dict[str, Any]) -> None:
    vam = CliVaM(**broken)
    assert _run_cli_check(vam)["passed"] is False
    assert vam.values[("scale", "scale")] == "1"  # put back regardless


def test_cli_call_without_a_lease_session_runs_nothing() -> None:
    vam = CliVaM(you=None)
    assert _run_cli_check(vam)["passed"] is False
    assert vam.cli == []


def test_cli_call_without_a_smoke_atom_runs_nothing() -> None:
    vam = CliVaM()
    assert _run_cli_check(vam, {"run_cli": vam.run_cli})["passed"] is False
    assert vam.cli == [] and vam.calls == []


def test_cli_call_puts_the_scale_back_when_the_cli_raises() -> None:
    vam = CliVaM()
    real = vam.run_cli

    async def flaky(argv: list[str], env: dict[str, str]) -> tuple[int, Any, str]:
        result = await real(argv, env)
        if len(vam.cli) == 2:
            raise RuntimeError("timeout")
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_cli_call(vam.call, {**CTX, "run_cli": flaky}))
    assert vam.values[("scale", "scale")] == "1"


def test_the_check_cleans_up_its_own_entries_even_at_the_stack_cap() -> None:
    # Review round 2, m3: at the cap the stack's depth never rises, so a depth-based cleanup left
    # the check's own entries behind while the session's oldest ones went.
    vam = ParamVaM(undo_takes=False, undo_cap=3)
    for i in range(3):
        vam.undo_ids += 1
        vam.undo.append((vam.undo_ids, ("other", f"p{i}"), "0"))
    assert _run(smoke.check_undo, vam)["passed"] is False
    assert vam.values[("scale", "scale")] == "1"
    assert all(key != ("scale", "scale") for _i, key, _was in vam.undo)
