# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The live scripts' own checks, run against a fake VaM.

The hub half of each script is the real code, so a tool that is no longer published, or a reply
whose shape has changed, fails here instead of on the next live run. The fake answers as the bridge
does. Each check is also run against a wrong answer: a check that cannot fail tests nothing.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_png_sampler import _write_png
from vam_mcp import auth, configure
from vam_mcp.configure import Detection
from vam_mcp.errors import ErrorCategory
from vam_mcp.testing import MockVamTransport, plugin_result
from vam_mcp.transport import VamResponse

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PRESET = "Custom/Atom/Person/Appearance/Preset_Someone.vap"


def _load(monkeypatch: pytest.MonkeyPatch, name: str) -> Any:
    """A FRESH copy of a live script (its results are module state)."""
    monkeypatch.syspath_prepend(str(SCRIPTS))  # they import `live_link` as a sibling
    monkeypatch.delitem(sys.modules, "live_link", raising=False)
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _no_long_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    real = asyncio.sleep

    async def quick(seconds: float, result: Any = None) -> Any:
        return await real(0 if seconds >= 0.5 else seconds, result)

    monkeypatch.setattr(asyncio, "sleep", quick)


def _ok(content: Any) -> VamResponse:
    return VamResponse(ok=True, content=content)


def _by_name(rows: list[dict[str, Any]], key: str) -> dict[str, bool]:
    return {row[key]: row["passed"] for row in rows}


# --- the VaM folder -------------------------------------------------------------------------------


CONSTANTS = [
    ("live_link", "VAM_ROOT_FOR_LINK"),
    ("ui_live", "VAM_ROOT"),
    ("safety_model_live", "VAM_ROOT"),
    ("impostor_hub", "VAM_ROOT"),
    ("stub_freshness", "VAM_ROOT"),
]


def _a_vam(root: Path) -> Path:
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    return root


@pytest.mark.parametrize(("script", "constant"), CONSTANTS)
def test_the_vam_folder_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str, constant: str
) -> None:
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(_a_vam(tmp_path)))
    assert Path(getattr(_load(monkeypatch, script), constant)) == tmp_path


@pytest.mark.parametrize(("script", "constant"), CONSTANTS)
def test_without_the_setting_the_vam_folder_is_detected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str, constant: str
) -> None:
    found = Detection(tmp_path, (tmp_path,), "found")
    monkeypatch.delenv("VAM_MCP_VAM_ROOT", raising=False)
    monkeypatch.setattr(configure, "resolve_vam_root", lambda *a, **k: found)
    assert Path(getattr(_load(monkeypatch, script), constant)) == tmp_path


def _no_vam(monkeypatch: pytest.MonkeyPatch) -> None:
    none = Detection(None, (), "no VaM install found in any known location")
    monkeypatch.delenv("VAM_MCP_VAM_ROOT", raising=False)
    monkeypatch.setattr(configure, "resolve_vam_root", lambda *a, **k: none)


def test_the_link_writes_no_token_without_a_vam_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_vam(monkeypatch)
    link = _load(monkeypatch, "live_link")
    wrote: list[Any] = []
    monkeypatch.setattr(auth, "provision", lambda *a, **k: wrote.append(a))
    with pytest.raises(SystemExit, match="no VaM install found"):
        link.provision_link_verifier()
    assert wrote == []


def test_the_safety_check_refuses_to_start_without_a_vam_folder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_vam(monkeypatch)
    driver = _load(monkeypatch, "safety_model_live")
    with pytest.raises(SystemExit) as stop:
        driver.parse_args(["--preset", PRESET])
    assert stop.value.code == 2
    assert "no VaM install found" in capsys.readouterr().err


# --- live_verify: the atom it removes is its own --------------------------------------------------


async def test_live_verify_adds_and_removes_only_its_own_atom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vam = MockVamTransport()
    atoms = {"Empty", "Empty#2"}  # the user's own

    async def add_atom(args: dict[str, Any]) -> VamResponse:
        atoms.add(args["id"])
        return _ok({"created": args["id"], "type": args["type"]})

    async def remove_atom(args: dict[str, Any]) -> VamResponse:
        atoms.remove(args["atom"])
        return _ok({"removed": args["atom"]})

    async def describe(args: dict[str, Any]) -> VamResponse:
        if args["atom"] == "CoreControl":
            return _ok({"items": ["masterIntensity"], "total": 1})
        if args["atom"] in atoms:
            return _ok({"items": [], "total": 0})
        return VamResponse(ok=False, error="no such atom", category=ErrorCategory.ITEM_MISSING)

    vam.on_call("add_atom", add_atom)
    vam.on_call("remove_atom", remove_atom)
    vam.on_call("describe_atom", describe)
    steps: list[dict[str, Any]] = []
    driver = _load(monkeypatch, "live_verify")
    await driver._verify_scene_ops(vam, steps, 5.0, "")
    removed = [args["atom"] for op, args in vam.sent_frames if op == "remove_atom"]
    assert removed == ["VamMcpScratch"]
    assert atoms == {"Empty", "Empty#2"}
    assert {"step": "remove_atom", "atom": "VamMcpScratch", "ok": True, "confirmed_gone": True} in (
        steps
    )


# --- smoke_probe: what a recording may keep -------------------------------------------------------


def test_a_recorded_reply_gets_made_up_times_processes_paths_and_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = _load(monkeypatch, "smoke_probe")
    reply: dict[str, Any] = {
        "path": "Q:\\Somewhere\\Install\\claude_coord\\vam_lease.json",
        "holder": {"session": "claude:4321", "pid": 4321},
        "acquired_utc": "2031-05-06T07:08:09Z",
        "heartbeat_utc": "2031-05-06T07:10:49Z",
        "vam": {"pid": 987, "started": 135000000600000000, "launcher_started": 135000000000000000},
        "items": ["Maker.Thing.7:/Saves/scene/a.json", "Maker.Thing.7.var", "1.22.0.13"],
    }
    got = probe.scrub(reply, Path("Q:\\Somewhere\\Install"))
    assert got["path"] == "C:\\VaM\\claude_coord\\vam_lease.json"
    pid = got["holder"]["pid"]
    assert pid != 4321 and got["holder"]["session"] == f"claude:{pid}"
    assert got["vam"]["pid"] not in (987, pid)
    assert got["acquired_utc"] == "2026-01-01T10:00:00Z"
    assert got["heartbeat_utc"] == "2026-01-01T10:02:40Z"
    assert got["vam"]["started"] - got["vam"]["launcher_started"] == 600000000
    assert got["vam"]["launcher_started"] != 135000000000000000
    assert got["items"] == [
        "Creator.Package1.7:/Saves/scene/a.json",
        "Creator.Package1.7.var",
        "1.22.0.13",
    ]
    assert reply["holder"]["pid"] == 4321  # the live reply is left as it was


# --- safety_model_live ----------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [[], ["--preset", PRESET]], ids=["none", "missing-file"])
def test_the_safety_check_refuses_to_start_without_a_preset_that_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    # VaM ignores a missing preset without an error, so the check would pass and apply nothing.
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(_a_vam(tmp_path)))
    driver = _load(monkeypatch, "safety_model_live")
    with pytest.raises(SystemExit) as stop:
        driver.parse_args(argv)
    assert stop.value.code == 2
    assert "preset" in capsys.readouterr().err


def test_the_safety_check_accepts_a_preset_that_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(_a_vam(tmp_path)))
    (tmp_path / PRESET).parent.mkdir(parents=True)
    (tmp_path / PRESET).write_text("{}", encoding="utf-8")
    driver = _load(monkeypatch, "safety_model_live")
    assert driver.parse_args(["--preset", PRESET]).preset == PRESET


def _safety_vam(root: Path) -> tuple[MockVamTransport, dict[str, bool]]:
    """A bridge on a scene with a Person and three UI atoms, one of them off."""
    vam = MockVamTransport()
    on = {"Button": True, "Slider": True, "OffPanel": False}
    params = {"masterIntensity": "1"}

    async def get_param(args: dict[str, Any]) -> VamResponse:
        return _ok(params.get(args["param"], "0"))

    async def set_param(args: dict[str, Any]) -> VamResponse:
        params[args["param"]] = str(args["value"])
        return _ok(params[args["param"]])

    async def list_atoms(_args: dict[str, Any]) -> VamResponse:
        head = {"x": "0", "y": "1.6", "z": "0"}
        items: list[dict[str, Any]] = [
            {"id": "Girl", "type": "Person", "on": "true", "position": head, "headPosition": head}
        ]
        items += [{"id": k, "type": "UIButton", "on": str(v).lower()} for k, v in on.items()]
        return _ok({"items": items, "total": len(items)})

    async def set_atom_state(args: dict[str, Any]) -> VamResponse:
        on[args["atom"]] = str(args["on"]).lower() == "true"
        return _ok({"atom": args["atom"], "on": str(on[args["atom"]]).lower()})

    async def screenshot(args: dict[str, Any]) -> VamResponse:
        path = root / args["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_png(path, 128, 96, range(128))
        return _ok({"path": args["path"], "w": 128, "h": 96, "format": "png"})

    async def apply_preset(args: dict[str, Any]) -> VamResponse:
        if args.get("path"):
            return _ok({"applied": "true"})
        return _ok({"presetStorables": ["AppearancePresets"]})

    vam.set_response("ping", {"ready": "true", "scene": "Saves/scene/x.json"})
    vam.set_response("gpu_info", {"vrActive": "false"})
    vam.set_response("camera", {"visibleKeyPoints": "1", "allVisible": "true"})
    vam.set_response("describe_atom", {"items": ["CoreControl", "GlobalLighting"], "total": 2})
    for op, handler in {
        "get_param": get_param,
        "set_param": set_param,
        "list_atoms": list_atoms,
        "set_atom_state": set_atom_state,
        "screenshot": screenshot,
        "apply_preset": apply_preset,
    }.items():
        vam.on_call(op, handler)
    return vam, on


async def _run_safety(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, vam: MockVamTransport
) -> dict[str, Any]:
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(_a_vam(tmp_path)))
    driver = _load(monkeypatch, "safety_model_live")
    await driver._run_acceptance(vam, 5.0, PRESET)
    return dict(driver._result)


async def test_the_safety_check_passes_and_restores_only_what_was_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vam, on = _safety_vam(tmp_path)
    result = await _run_safety(monkeypatch, tmp_path, vam)
    failed = [c for c in result["criteria"] if not c["passed"]]
    assert failed == [], json.dumps(failed, indent=2, default=str)
    assert result["ok"] is True
    assert on == {"Button": True, "Slider": True, "OffPanel": False}
    touched = {args["atom"] for op, args in vam.sent_frames if op == "set_atom_state"}
    assert touched == {"Button", "Slider"}


@pytest.mark.parametrize(
    "answer",
    [
        VamResponse(ok=False, error="no such atom", category=ErrorCategory.ITEM_MISSING),
        _ok({"items": [], "total": 0}),
        _ok({"items": [{"storable": "GlobalLighting", "param": "masterIntensity"}], "total": 1}),
    ],
    ids=["refused", "empty", "params-not-storables"],
)
async def test_the_describe_check_fails_unless_the_storables_are_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: VamResponse
) -> None:
    vam, _ = _safety_vam(tmp_path)

    async def describe(_args: dict[str, Any]) -> VamResponse:
        return answer

    vam.on_call("describe_atom", describe)
    result = await _run_safety(monkeypatch, tmp_path, vam)
    passed = _by_name(result["criteria"], "criterion")
    assert passed["describe_atom_without_a_filter_lists_the_storables"] is False
    assert result["ok"] is False


# --- ui_live: a text field set twice --------------------------------------------------------------

SECOND_SET = "text_field_SECOND_set_is_REFUSED_and_the_param_keeps_the_first_value"


def _text_field_vam(second: VamResponse, *, param_follows: bool = False) -> MockVamTransport:
    """The fixture's text field: the first set goes through the param, the second gets `second`."""
    vam = MockVamTransport()
    state = {"text": "TestText", "param": "TestText"}

    async def ui(args: dict[str, Any]) -> VamResponse:
        if args["mode"] == "tree":
            row = {"ref": "r1", "type": "UIDynamicTextField", "label": state["text"]}
            return _ok({"widgets": [row]})
        if state["text"] == "TestText":
            state.update(text=args["value"], param=args["value"])
            return _ok({"route": "storable", "value": args["value"]})
        if param_follows:
            state["param"] = args["value"]
        return second

    async def get_param(_args: dict[str, Any]) -> VamResponse:
        return _ok(state["param"])

    vam.on_call("ui", ui)
    vam.on_call("get_param", get_param)
    return vam


def _refusal(category: ErrorCategory, route: str = "widget") -> VamResponse:
    return VamResponse(
        ok=False, content={"route": route, "value": "x"}, error="no", category=category
    )


@pytest.mark.parametrize(
    ("second", "param_follows", "expected"),
    [
        (_refusal(ErrorCategory.READBACK_MISMATCH), False, True),
        (_ok({"route": "widget", "value": "second-write"}), False, False),
        (_refusal(ErrorCategory.STALE_REF), False, False),
        (_refusal(ErrorCategory.READBACK_MISMATCH), True, False),
    ],
    ids=["refused", "false-success", "other-refusal", "param-changed-anyway"],
)
async def test_the_second_text_field_set_must_be_refused(
    monkeypatch: pytest.MonkeyPatch, second: VamResponse, param_follows: bool, expected: bool
) -> None:
    driver = _load(monkeypatch, "ui_live")
    vam = _text_field_vam(second, param_follows=param_follows)
    await driver.grade_text_field(vam, "Person", "plugin#0_VamMcpUiFixture")
    passed = _by_name(driver.OUT["checks"], "check")
    assert len(passed) == 2
    assert passed[SECOND_SET] is expected


# --- ba_control_live: the audio guard -------------------------------------------------------------


@pytest.mark.parametrize("guarded", [True, False], ids=["guard", "guard-broken"])
async def test_the_audio_guard_check_asks_for_the_guard(
    monkeypatch: pytest.MonkeyPatch, guarded: bool
) -> None:
    # The bridge judges the name only when the caller sends blockAudioOutput; otherwise it looks the
    # command up and answers not_found.
    vam = MockVamTransport()

    async def bindings(args: dict[str, Any]) -> VamResponse:
        refused = guarded and args.get("blockAudioOutput") is True
        category = ErrorCategory.PERMISSION_DENIED if refused else ErrorCategory.NOT_FOUND
        return VamResponse(ok=False, error="no", category=category)

    vam.on_call("bindings", bindings)
    driver = _load(monkeypatch, "ba_control_live")
    await driver.grade_audio_guard(vam, "plugin#0_BrowserAssist")
    (check,) = driver.OUT["checks"]
    assert check["passed"] is guarded


# --- plugin_watchdog_live -------------------------------------------------------------------------


def _fixture_row(name: str, tool: str) -> dict[str, Any]:
    manifest = {
        "vam_mcp_manifest": True,
        "tools": [
            {
                "name": tool,
                "title": tool,
                "description": "A test tool.",
                "permissionClass": "read",
                "inputSchema": {"type": "object", "properties": {}},
            }
        ],
    }
    return {
        "atom": "Girl",
        "storable": f"plugin#0_VamMcpFixture.{name}",
        "scope": "atom",
        "url": f"Custom/Scripts/VamMcp/{name}.cs",
        "manifest": json.dumps(manifest),
        "callable": "true",
    }


@pytest.mark.parametrize(
    ("status", "invokes", "settles", "ran_once"),
    [("ok", 1, True, True), ("ok", 2, True, False), ("error", 1, False, True)],
    ids=["settles", "invoked-twice", "plugin-error"],
)
async def test_the_watchdog_follows_a_pending_result_through_the_real_hub(
    monkeypatch: pytest.MonkeyPatch, status: str, invokes: int, settles: bool, ran_once: bool
) -> None:
    # A grant names the plugin's SUBJECT (its script), not its provider id, so an approval by id is
    # refused and the pending result is never read.
    vam = MockVamTransport()
    rows = [
        _fixture_row("VamMcpHangFixture", "hang"),
        _fixture_row("VamMcpBadCallIdFixture", "liar"),
        _fixture_row("VamMcpExampleTool", "echo_upper"),
        _fixture_row("VamMcpPendingFixture", "slow_add"),
    ]
    polls: list[bool] = []

    async def plugin_call(args: dict[str, Any]) -> VamResponse:
        if "VamMcpPendingFixture" not in args["storable"]:
            return VamResponse(ok=False, error="not this test's plugin")
        polls.append(bool(args.get("poll")))
        if not args.get("poll"):
            return plugin_result(args, {"status": "pending"})
        return plugin_result(args, {"status": status, "content": "DONE_AFTER_30"})

    async def get_param(args: dict[str, Any]) -> VamResponse:
        assert args["param"] == "vamMcpResult"
        return _ok(json.dumps({"status": status, "invokes": invokes}))

    vam.set_response("ping", {"ready": "true"})
    vam.set_response("manifests", {"providers": rows})
    vam.on_call("plugin-call", plugin_call)
    vam.on_call("get_param", get_param)
    driver = _load(monkeypatch, "plugin_watchdog_live")

    await driver.run(vam)

    passed = _by_name(driver.OUT["checks"], "check")
    assert passed["real_dispatcher_polled_pending_to_completion"] is settles
    assert passed["polling_re_read_and_did_not_re_invoke"] is ran_once
    assert polls == [False, True]


@pytest.mark.parametrize("script", ["plugin_watchdog_live", "client_and_withdrawal_live"])
async def test_a_vam_that_never_gets_ready_is_reported_and_nothing_runs(
    monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    vam = MockVamTransport()
    vam.set_response("ping", {"ready": "false"})
    driver = _load(monkeypatch, script)
    with pytest.raises(TimeoutError, match="ready"):
        await driver.run(vam)
    assert {op for op, _ in vam.sent_frames} == {"ping"}
