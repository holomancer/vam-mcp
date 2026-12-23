# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`scripts/tool_choice.py` and its stand-in server: what an agent sees, the parser, the scoring.

No model is called here. The stand-in must list EXACTLY what the real gated server lists (or the
eval measures another surface than the one agents see) and must run NOTHING an agent asks for.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import ClientSession, types
from mcp.server import Server
from mcp.shared.memory import create_client_server_memory_streams

from scripts import tool_choice
from scripts.tool_choice import Call
from scripts.tool_choice_server import (
    CONTROLLERS,
    FAKE_PREP,
    FAKE_SCENE,
    STAND_IN_REFUSAL,
    _state_arg,
    build_stand_in,
)
from vam_mcp.app import build_hub
from vam_mcp.server import build_gated_server, initialization_options
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.tools.merges import MERGES

DATA = json.loads(tool_choice.PHRASINGS.read_text(encoding="utf-8"))["phrasings"]


async def _session(
    server: Server[Any], body: Callable[[ClientSession, types.InitializeResult], Awaitable[Any]]
) -> Any:
    # A stand-in that let a call reach the real dispatcher would wait on an op queue it never
    # started: the deadline makes that a failure instead of a hang.
    with anyio.fail_after(30):
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    lambda: server.run(
                        server_streams[0],
                        server_streams[1],
                        initialization_options(server),
                        raise_exceptions=True,
                    )
                )
                async with ClientSession(client_streams[0], client_streams[1]) as client:
                    init = await client.initialize()
                    out = await body(client, init)
                tg.cancel_scope.cancel()
    return out


async def _listing(server: Server[Any]) -> tuple[str | None, list[dict[str, Any]]]:
    async def body(client: ClientSession, init: types.InitializeResult) -> Any:
        tools = await client.list_tools()
        return init.instructions, [t.model_dump() for t in tools.tools]

    result: tuple[str | None, list[dict[str, Any]]] = await _session(server, body)
    return result


async def _call(server: Server[Any], name: str, arguments: dict[str, Any]) -> types.CallToolResult:
    async def body(client: ClientSession, _init: types.InitializeResult) -> Any:
        return await client.call_tool(name, arguments)

    result: types.CallToolResult = await _session(server, body)
    return result


def _text(result: types.CallToolResult) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, types.TextContent))


# ------------------------------------------------------------------------------------ the stand-in
@pytest.mark.asyncio
async def test_the_stand_in_lists_exactly_what_the_real_server_lists() -> None:
    # Against a PLAIN router: comparing the stand-in with itself would miss an override of a
    # listing path.
    plain = build_hub(MockVamTransport(), env={}, start_queue=False).router
    instructions, tools = await _listing(build_stand_in().server)
    assert (instructions, tools) == await _listing(build_gated_server(plain))
    assert instructions and {"vam_core_set_param", "vam_invoke"} <= {t["name"] for t in tools}


def test_the_stand_in_never_points_at_a_real_install() -> None:
    scope = build_stand_in().app.router.dispatcher.write_scope
    # A folder that is never made, so that no session leaves one behind.
    assert scope is not None and "tool-choice" in scope.vam_root.name
    assert not scope.vam_root.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, arguments",
    [
        ("vam_core_set_param", {"atom": "Person", "storable": "s", "param": "p", "value": 1}),
        ("vam_core_capture", {"mode": "view"}),
        ("vam_process", {"mode": "launch"}),
        ("vam_lease_human", {"state": "on"}),
        ("vam_trust_plugin", {"mode": "approve", "fingerprint": "0123456789abcdef"}),
        ("vam_invoke", {"name": "vam_core_capture", "arguments": {"mode": "view"}}),
    ],
)
async def test_every_other_call_is_refused_and_nothing_reaches_vam(
    name: str, arguments: dict[str, Any]
) -> None:
    stand_in = build_stand_in()
    result = await _call(stand_in.server, name, arguments)
    assert result.is_error and STAND_IN_REFUSAL in _text(result)
    assert "carry on" in _text(result).lower()
    assert stand_in.transport.sent_frames == []


ANSWERED: list[tuple[str, dict[str, Any]]] = [
    ("vam_health", {}),
    ("vam_list_tools", {}),
    ("vam_list_capabilities", {}),
    ("vam_core_list_atoms", {}),
    ("vam_core_get_state", {}),
    ("vam_core_describe_atom", {"atom": "Person", "keyword": "scale"}),
    ("vam_core_get_transform", {"atom": "Person", "controller": "headControl"}),
    ("vam_core_list_plugins", {"scope": "atom", "atom": "Person"}),
    ("vam_core_worn_items", {"atom": "Person"}),
    ("vam_core_ui_tree", {}),
    ("vam_core_list_body_parts", {"atom": "Person"}),
    ("vam_core_vam_log", {}),
    ("vam_lease", {"mode": "acquire", "label": "x"}),
    ("vam_core_checkpoint", {}),
    ("vam_find_content", {"kind": "clothing"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name, arguments", ANSWERED)
async def test_discovery_look_around_and_prep_answer_and_reach_nothing(
    name: str, arguments: dict[str, Any]
) -> None:
    stand_in = build_stand_in()
    result = await _call(stand_in.server, name, arguments)
    assert not result.is_error, _text(result)
    assert stand_in.transport.sent_frames == []
    if name == "vam_health":  # so that the agent does not launch VaM first
        assert json.loads(_text(result))["vam_connected"] is True


def test_every_unscored_tool_has_an_answer() -> None:
    assert set(FAKE_SCENE) == tool_choice.LOOK_AROUND and set(FAKE_PREP) == tool_choice.PREP
    unscored = tool_choice.LOOK_AROUND | tool_choice.PREP | tool_choice.DISCOVERY
    assert {name for name, _ in ANSWERED} == unscored


@pytest.mark.asyncio
async def test_a_read_through_vam_invoke_answers_like_the_direct_call() -> None:
    stand_in = build_stand_in()
    args = {"atom": "Person", "controller": "lHandControl"}
    direct = await _call(stand_in.server, "vam_core_get_transform", args)
    wrapped = await _call(
        stand_in.server, "vam_invoke", {"name": "vam_core_get_transform", "arguments": args}
    )
    assert not wrapped.is_error and _text(wrapped) == _text(direct)


@pytest.mark.asyncio
async def test_a_phrasings_state_reaches_the_stand_in_and_overrides_its_own() -> None:
    config = tool_choice.server_config({"frozen": "true"})
    state = _state_arg(config["args"][1:])
    assert state == {"frozen": "true"}
    assert _state_arg(tool_choice.server_config(None)["args"][1:]) is None
    for given, frozen in ((state, "true"), (None, "false")):
        server = build_stand_in(given).server
        out = json.loads(_text(await _call(server, "vam_core_get_state", {})))
        assert str(out["frozen"]).lower() == frozen and out["gameMode"] == "edit"


def test_the_made_up_scene_answers_what_was_asked() -> None:
    transform = FAKE_SCENE["vam_core_get_transform"]
    head = transform({"atom": "Person", "controller": "headControl"})
    hip = transform({"atom": "Person", "controller": "hipControl"})
    assert head["controller"] == "headControl" and head["position"] != hip["position"]
    near = {"x": 0, "y": 1.7, "z": 0}
    ranked = FAKE_SCENE["vam_core_list_body_parts"]({"atom": "Person", "near": near})["parts"]
    assert ranked[0]["name"] == "head" and "distance" in ranked[0]


# -------------------------------------------------------------------------------------- transcripts
def _assistant(*calls: tuple[str, dict[str, Any]]) -> str:
    blocks = [{"type": "tool_use", "name": n, "input": a} for n, a in calls]
    return json.dumps({"type": "assistant", "message": {"content": blocks}})


def test_a_transcript_gives_the_vam_calls_in_order_without_discovery() -> None:
    lines = [
        "not json",
        _assistant(("mcp__vam__vam_health", {}), ("ToolSearch", {"query": "x"})),
        _assistant(("mcp__vam__vam_list_tools", {"name": "x"})),
        _assistant(("mcp__vam__vam_core_watch", {"mode": "until", "atom": "P"})),
        _assistant(
            ("mcp__vam__vam_invoke", {"name": "vam_core_watch", "arguments": {"mode": "hold"}})
        ),
        _assistant(("mcp__vam__vam_core_pose_apply", {})),
        json.dumps({"type": "result"}),
    ]
    assert tool_choice.vam_calls(lines) == [
        Call("vam_core_watch", "until"),
        Call("vam_core_watch", "hold"),
        Call("vam_core_pose_apply"),
    ]


def test_the_model_that_ran_comes_from_the_init_event() -> None:
    init = json.dumps({"type": "system", "subtype": "init", "model": "claude-sonnet-x"})
    assert tool_choice.resolved_model(["junk", init]) == "claude-sonnet-x"
    assert tool_choice.resolved_model([]) is None


# ------------------------------------------------------------------------------------------ scoring
READ, PREP_STEP, WRITE = "vam_core_get_transform", "vam_core_checkpoint", "vam_core_set_transform"


@pytest.mark.parametrize(
    "calls, expected, counts, want",
    [
        # Looking around and preparing are not answers...
        ([READ, PREP_STEP, WRITE], WRITE, [], WRITE),
        ([READ], WRITE, [], None),
        ([], WRITE, [], None),
        # ...unless expected, or named by the phrasing as its classic wrong pick.
        ([READ], READ, [], READ),
        ([READ, PREP_STEP, WRITE], PREP_STEP, [], PREP_STEP),
        ([READ, WRITE], WRITE, [READ], READ),
        # Only the first real choice counts.
        (["vam_core_wear", WRITE], WRITE, [], "vam_core_wear"),
    ],
)
def test_the_answer_is_the_first_real_choice(
    calls: list[str], expected: str, counts: list[str], want: str | None
) -> None:
    assert tool_choice.answer([Call(c) for c in calls], Call(expected), counts) == want


def test_the_mode_is_part_of_the_answer_when_one_is_expected() -> None:
    play = [Call("vam_core_set_mode", "play_mode")]
    got = tool_choice.answer(play, Call("vam_core_set_mode", "freeze"))
    assert got == "vam_core_set_mode[play_mode]"
    assert tool_choice.answer(play, Call("vam_core_set_mode")) == "vam_core_set_mode"


def test_a_majority_is_more_than_half() -> None:
    assert tool_choice.majority(["a", "b", "a"]) == "a"
    splits: list[list[str | None]] = [
        ["a", "b", "c"],
        [None, None, "a"],
        ["a", "b"],
        ["a", "a", "b", "b"],
        [],
    ]
    for split in splits:
        assert tool_choice.majority(split) is None


def test_the_score_is_the_majority_answer_against_the_expected_tool_and_mode() -> None:
    cases: list[dict[str, Any]] = [
        {"id": "p1", "tool": "x"},
        {"id": "p2", "tool": "m", "mode": "on"},
        {"id": "p3", "tool": "y", "counts": [READ]},
    ]
    runs = {
        "p1": [[Call("x")], [Call(READ), Call("x")], [Call("z")]],
        "p2": [[Call("m", "on")], [Call("m", "off")], [Call("m", "off")]],
        "p3": [[Call(READ), Call("y")]] * 3,
    }
    assert tool_choice.score(cases, runs) == {
        "correct": 1,
        "total": 3,
        "misses": [
            {"id": "p2", "expected": "m[on]", "answers": ["m[on]", "m[off]", "m[off]"]},
            {"id": "p3", "expected": "y", "answers": [READ] * 3},
        ],
    }


@pytest.mark.parametrize(
    "correct, total, ok", [(28, 30, True), (27, 30, False), (1, 1, True), (0, 0, False)]
)
def test_the_pass_mark_is_28_of_30(correct: int, total: int, ok: bool) -> None:
    assert tool_choice.passed({"correct": correct, "total": total}) is ok


# --------------------------------------------------------------------------------------- the runner
def test_the_agent_runs_without_user_settings_and_without_other_tools() -> None:
    cmd = tool_choice.command("claude", "p", Path("cfg.json"), 0.5)
    assert cmd[cmd.index("--setting-sources") + 1] == "project" and "--strict-mcp-config" in cmd
    # Named, so that a tool a later Claude Code adds stays out. ToolSearch loads the vam tools.
    tools = cmd.index("--tools")
    assert cmd[tools + 1] == "ToolSearch" and cmd[tools + 2].startswith("--")
    assert cmd[cmd.index("--max-budget-usd") + 1] == "0.5"


def test_the_agents_environment_keeps_the_git_bash_path_and_drops_the_rest() -> None:
    parent = {"CLAUDE_CODE_GIT_BASH_PATH": "g", "CLAUDECODE": "1", "VAM_MCP_X": "y", "PATH": "p"}
    assert tool_choice.child_env(parent) == {"CLAUDE_CODE_GIT_BASH_PATH": "g", "PATH": "p"}


def test_a_run_that_cannot_start_is_an_error_not_a_choice(tmp_path: Path) -> None:
    result = tool_choice.run_once(str(tmp_path / "no-such.exe"), "p", tmp_path / "t", 0.1)
    assert result.error and "could not start" in result.error and result.calls == []


def test_a_run_that_times_out_is_an_error_not_a_lost_report(tmp_path: Path) -> None:
    sleeper = tmp_path / "sleeper.cmd"
    sleeper.write_text("@ping -n 21 127.0.0.1 >nul\n", encoding="ascii")
    t0 = time.monotonic()
    result = tool_choice.run_once(str(sleeper), "p", tmp_path / "t", 0.1, timeout=1)
    assert result.error and "timed out" in result.error
    # What the .cmd started is stopped too: it would hold the output open for 20 seconds.
    assert time.monotonic() - t0 < 15


def test_ctrl_c_stops_what_the_agent_started_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = []

    class Interrupted(subprocess.Popen):  # type: ignore[type-arg]
        def communicate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
            raise KeyboardInterrupt

    def kill(process: Any) -> str:
        stopped.append(process.args)
        process.kill()
        return ""

    monkeypatch.setattr("subprocess.Popen", Interrupted)
    monkeypatch.setattr(tool_choice, "kill_tree", kill)
    agent = [sys.executable, "-c", "import time; time.sleep(20)"]
    with pytest.raises(KeyboardInterrupt):
        tool_choice.run_claude(agent, tmp_path, timeout=60)
    assert stopped == [agent]


def test_a_failed_run_without_a_call_is_an_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.cmd"
    broken.write_text("@echo not signed in 1>&2\n@exit /b 3\n", encoding="ascii")
    result = tool_choice.run_once(str(broken), "p", tmp_path / "t", 0.1)
    assert result.error and "exit 3" in result.error and "not signed in" in result.error


# ------------------------------------------------------------------------------------ the phrasings
PUBLISHED = {t.name: t for t in build_stand_in().app.router.published_tools()}


def test_the_phrasings_name_published_tools_and_modes() -> None:
    ids = [c["id"] for c in DATA]
    assert len(ids) == len(set(ids)) == 30  # the pass mark is 28 of 30
    for case in DATA:
        assert set(case) <= {"id", "prompt", "tool", "mode", "counts", "state"}, case["id"]
        assert case["prompt"].strip() and case["tool"] in PUBLISHED, case["id"]
        merge = MERGES.get(case["tool"])
        assert case.get("mode") in (merge.modes if merge else [None]), case["id"]
        assert set(case.get("counts", [])) <= tool_choice.LOOK_AROUND, case["id"]


def _words(text: str) -> str:
    # '#' stays inside a word: "plugin#0" is an id the agent must pass, not wording.
    return " " + re.sub(r"[^a-z0-9#]+", " ", text.lower()) + " "


def test_no_phrasing_repeats_its_tools_title_or_name() -> None:
    # Such a phrasing measures string matching, not choosing.
    for case in DATA:
        name = case["tool"].removeprefix("vam_core_").removeprefix("vam_").replace("_", " ")
        for wording in (name, PUBLISHED[case["tool"]].title):
            assert _words(wording) not in _words(case["prompt"]), (case["id"], wording)


def test_what_a_phrasing_takes_for_granted_is_what_the_stand_in_reports() -> None:
    # An agent that reads the scene first must not find the request already done, or impossible.
    by_id = {c["id"]: c for c in DATA}
    assert by_id["p02"]["state"] == {"frozen": "true"}
    said = [float(v) for v in re.findall(r"[xyz] (-?\d+\.\d+)", by_id["p07"]["prompt"])]
    assert said == list(CONTROLLERS["hipControl"])


@pytest.mark.parametrize("pick, code", [("vam_core_watch", 0), ("vam_core_wear", 1)])
def test_the_exit_code_says_pass_or_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pick: str, code: int
) -> None:
    case = {"id": "p1", "prompt": "p", "tool": "vam_core_watch"}
    phrasings = tmp_path / "phrasings.json"
    phrasings.write_text(json.dumps({"phrasings": [case]}), encoding="utf-8")
    monkeypatch.setattr(tool_choice, "PHRASINGS", phrasings)
    monkeypatch.setattr(tool_choice, "EVIDENCE", tmp_path / "evidence")

    def run(*_: Any, **__: Any) -> tool_choice.RunResult:
        return tool_choice.RunResult([Call(pick)])

    monkeypatch.setattr(tool_choice, "run_once", run)
    assert tool_choice.main(["--claude", "claude"]) == code
