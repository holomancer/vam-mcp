# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`scripts/task_eval.py`: its local config, its tasks, and a harness that judges by end state.

No VaM and no model here. `FakeVam` answers the harness's calls, and refuses one that names an
unpublished tool or breaks that tool's input schema, as the hub would. What these tests cannot show
is that a reply has the shape a real VaM sends.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from scripts import task_eval as te
from vam_mcp.router import CLIENT_GATED_TOOLS, hub_tool_definitions

TOOLS = {d.name: d for d in hub_tool_definitions()}
SPEC = json.loads(te.TASKS.read_text(encoding="utf-8"))["tasks"]
PLUGIN = "Creator.Panels.3:/Custom/Scripts/Creator/Panels.cslist"


def _link(link: Path, target: Path) -> None:
    """A directory junction, which needs no rights that a test account may lack."""
    if sys.platform != "win32":
        pytest.skip("junctions are a Windows thing")
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


class FakeVam:
    """Answers by tool name (a reply, or a list of successive replies) and records every call."""

    def __init__(self, answers: dict[str, Any] | None = None, errors: tuple[str, ...] = ()) -> None:
        self.answers = answers or {}
        self.errors = errors
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        jsonschema.validate(args, TOOLS[name].input_schema)
        self.calls.append((name, args))
        reply = self.answers.get(name, {})
        if isinstance(reply, list):
            reply = reply.pop(0)
        return name in self.errors, reply

    async def reload_scene(self) -> None:
        self.calls.append(("reload_scene", {}))

    async def release(self) -> None:
        self.calls.append(("release", {}))

    def named(self, name: str) -> list[dict[str, Any]]:
        return [args for n, args in self.calls if n == name]


def _check(
    check: dict[str, Any],
    answers: dict[str, Any] | None = None,
    answer: str = "",
    memo: dict[str, Any] | None = None,
    root: Path = Path("."),
    **run: Any,
) -> bool:
    vam = FakeVam(answers)
    ok, _ = asyncio.run(te.verify(vam, check, {"answer": answer, **run}, memo or {}, root))
    return ok


def _setup(step: dict[str, Any], vam: FakeVam, root: Path = Path(".")) -> dict[str, Any]:
    memo: dict[str, Any] = {}
    asyncio.run(te.setup(vam, step, memo, root))
    return memo


def _cleanup(step: dict[str, Any], vam: FakeVam) -> None:
    asyncio.run(te.cleanup(vam, step))


# ------------------------------------------------------------------------------------------ config
@pytest.fixture
def vam_root(tmp_path: Path) -> Path:
    """A folder that looks like a VaM install, with one scene holding one Person."""
    root = tmp_path / "VaM"
    scene = root / "Saves" / "scene" / "Demo.json"
    scene.parent.mkdir(parents=True)
    (root / "VaM.exe").write_bytes(b"")
    geometry = {"id": "geometry", "clothing": [{"id": "A.B.1:/c.vam", "enabled": "true"}]}
    atoms = [
        {"id": "CoreControl", "type": "CoreControl"},
        {"id": "Alex", "type": "Person", "storables": [geometry]},
    ]
    scene.write_text(json.dumps({"atoms": atoms}), encoding="utf-8")
    return root


def _load(tmp_path: Path, content: Any, env: dict[str, str] | None = None) -> te.EvalConfig:
    path = tmp_path / "eval.local.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return te.load_config(path, env or {})


def test_a_missing_config_names_the_file_and_every_key(tmp_path: Path) -> None:
    with pytest.raises(te.ConfigError) as caught:
        te.load_config(tmp_path / "eval.local.json", {})
    said = str(caught.value)
    assert str(tmp_path / "eval.local.json") in said and "does not exist" in said
    for key in ("scene", "vam_root", "plugin", "VAM_MCP_VAM_ROOT"):
        assert key in said


def test_the_config_is_read_and_the_person_comes_from_the_scene(
    tmp_path: Path, vam_root: Path
) -> None:
    raw = {"vam_root": str(vam_root), "scene": "Saves\\scene\\Demo.json", "plugin": PLUGIN}
    scene = (vam_root / "Saves/scene/Demo.json").read_bytes()
    assert _load(tmp_path, raw) == te.EvalConfig(
        vam_root.resolve(), "Alex", {te.SCENE: scene}, PLUGIN
    )
    (vam_root / "Saves/scene/Demo.jpg").write_bytes(b"picture")
    assert _load(tmp_path, raw).files == {te.SCENE: scene, te.SCENE[:-5] + ".jpg": b"picture"}


@pytest.mark.parametrize(
    "value, refused",
    [
        ("./sound/kettle.wav", True),
        (".\\sound\\kettle.wav", True),
        ("Kettle.wav", True),  # how VaM writes a file in the scene's own folder
        ("teapot.wav", False),  # a word, or a file that is missing anyway
        ("Custom/Sounds/kettle.wav", False),
        ("SELF:/Custom/Sounds/kettle.wav", False),
    ],
)
def test_a_scene_that_needs_the_files_beside_it_is_refused(
    tmp_path: Path, vam_root: Path, value: str, refused: bool
) -> None:
    scene = vam_root / "Saves/scene/Demo.json"
    (scene.parent / "kettle.wav").write_bytes(b"")
    doc = json.loads(scene.read_text(encoding="utf-8"))
    doc["atoms"][0]["storables"] = [{"id": "x", "clips": [{"url": value}]}]
    scene.write_text(json.dumps(doc), encoding="utf-8")
    raw = {"vam_root": str(vam_root), "scene": "Saves/scene/Demo.json"}
    if refused:
        with pytest.raises(te.ConfigError, match="beside it"):
            _load(tmp_path, raw)
    else:
        assert _load(tmp_path, raw).person == "Alex"


def test_a_relative_vam_folder_means_the_same_for_the_agents(
    tmp_path: Path, vam_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # an agent's server starts in another folder
    config = _load(tmp_path, {"vam_root": "VaM", "scene": "Saves/scene/Demo.json"})
    assert config.vam_root == vam_root.resolve() and config.vam_root.is_absolute()


def test_a_linked_saves_folder_is_inside_the_vam_folder(tmp_path: Path, vam_root: Path) -> None:
    (vam_root / "Saves").rename(tmp_path / "elsewhere")
    _link(vam_root / "Saves", tmp_path / "elsewhere")
    config = _load(tmp_path, {"vam_root": str(vam_root), "scene": "Saves/scene/Demo.json"})
    assert config.person == "Alex"


@pytest.mark.parametrize("folder", ["Saves/scene/vam-mcp-eval", "saves/./Scene/VAM-MCP-eval/x"])
def test_a_scene_in_the_evals_own_folders_is_refused(
    tmp_path: Path, vam_root: Path, folder: str
) -> None:
    # A run empties them.
    scene = vam_root / folder / "Demo.json"
    scene.parent.mkdir(parents=True)
    scene.write_bytes((vam_root / "Saves/scene/Demo.json").read_bytes())
    with pytest.raises(te.ConfigError, match="belongs to the eval"):
        _load(tmp_path, {"vam_root": str(vam_root), "scene": f"{folder}/Demo.json"})


def test_the_vam_folder_defaults_to_the_environment_and_the_file_wins(
    tmp_path: Path, vam_root: Path
) -> None:
    env = {"VAM_MCP_VAM_ROOT": str(vam_root)}
    config = _load(tmp_path, {"scene": "Saves/scene/Demo.json"}, env)
    assert config.vam_root == vam_root.resolve() and config.plugin is None
    raw = {"scene": "Saves/scene/Demo.json", "vam_root": str(vam_root)}
    assert _load(tmp_path, raw, {"VAM_MCP_VAM_ROOT": "elsewhere"}).vam_root.name == "VaM"


@pytest.mark.parametrize(
    "change, problem",
    [
        ({"scene": None}, "non-empty string for: scene"),
        ({"plugin": " "}, "non-empty string for: plugin"),
        ({"plugn": PLUGIN}, "unknown keys: plugn"),
        ({"vam_root": "no-such-folder"}, "no VaM.exe"),
        ({"plugin": "Custom/Scripts/Mine.cs"}, "not a script in a package version"),
        ({"plugin": "Creator.Panels.latest:/Custom/Scripts/P.cs"}, "not a script in a package"),
        ({"scene": "Saves/scene/Gone.json"}, "Gone.json"),
        ({"scene": "../outside.json"}, "outside the VaM folder"),
    ],
)
def test_a_wrong_config_says_what_is_wrong(
    tmp_path: Path, vam_root: Path, change: dict[str, Any], problem: str
) -> None:
    raw = {"vam_root": str(vam_root), "scene": "Saves/scene/Demo.json"} | change
    with pytest.raises(te.ConfigError, match=problem):
        _load(tmp_path, raw)


def test_a_config_without_a_scene_or_a_folder_is_refused(tmp_path: Path, vam_root: Path) -> None:
    with pytest.raises(te.ConfigError, match="does not set `scene`"):
        _load(tmp_path, {"vam_root": str(vam_root)})
    with pytest.raises(te.ConfigError, match="does not set `vam_root`"):
        _load(tmp_path, {"scene": "Saves/scene/Demo.json"}, {"VAM_MCP_VAM_ROOT": " "})


@pytest.mark.parametrize("content", ["{", "[]", '"text"'])
def test_a_config_that_is_not_a_json_object_is_refused(tmp_path: Path, content: str) -> None:
    with pytest.raises(te.ConfigError, match="JSON"):
        _load(tmp_path, content)


@pytest.mark.parametrize("people", [0, 2])
def test_a_scene_needs_exactly_one_person(tmp_path: Path, vam_root: Path, people: int) -> None:
    atoms = [{"id": f"P{i}", "type": "Person"} for i in range(people)]
    (vam_root / "Saves/scene/Demo.json").write_text(json.dumps({"atoms": atoms}), encoding="utf-8")
    with pytest.raises(te.ConfigError, match=f"has {people} Person atoms"):
        _load(tmp_path, {"vam_root": str(vam_root), "scene": "Saves/scene/Demo.json"})


# ------------------------------------------------------------------------------------- placeholders
def _config(root: Path = Path("V"), plugin: str | None = PLUGIN) -> te.EvalConfig:
    return te.EvalConfig(root, "Alex", {}, plugin)


def test_placeholders_are_filled_all_through_a_task() -> None:
    task = {
        "id": "t",
        "prompt": "Load {scene} ({scene_name}) in {vam_root} and show {plugin_name}.",
        "verify": [{"plugin_loaded": {"atom": "{person}", "plugin": "{plugin}", "n": 1}}],
    }
    assert te.prepare([task], _config()) == [
        {
            "id": "t",
            "prompt": f"Load {te.SCENE} (VamMcpEvalScene) in V and show Panels.",
            "verify": [{"plugin_loaded": {"atom": "Alex", "plugin": PLUGIN, "n": 1}}],
        }
    ]


def test_an_unknown_placeholder_is_an_error() -> None:
    with pytest.raises(KeyError):
        te.fill("{persn}", te.placeholders(_config()))


def test_a_plugin_task_is_skipped_with_a_reason_when_no_plugin_is_set(
    capsys: pytest.CaptureFixture[str],
) -> None:
    tasks: list[dict[str, Any]] = [
        {"id": "p", "prompt": "Open {plugin_name}.", "verify": []},
        {"id": "q", "prompt": "Say {scene_name}.", "verify": [{"answer_contains_any": ["done"]}]},
    ]
    seen: list[str] = []
    ready = te.prepare(tasks, _config(plugin=None))
    rows = _run_all(FakeVam({"vam_lease": MINE}), ready, seen)
    assert seen == ["Say VamMcpEvalScene."] and [r["id"] for r in rows] == ["p", "q"]
    assert "`plugin`" in rows[0]["not_run"] and "eval.local.json" in rows[0]["not_run"]
    assert "NOT RUN p: needs a plugin" in capsys.readouterr().out
    # Skipping is not losing VaM: the run is whole.
    found = te.summarize(rows, tasks)
    assert found["incomplete"] is False and found["not_run"] == ["p"]


def test_with_a_plugin_set_nothing_is_skipped() -> None:
    assert not [t for t in te.prepare(SPEC, _config()) if "skip" in t]


# ------------------------------------------------------------------------------------ the task file
def test_the_task_file_is_well_formed() -> None:
    ids = [t["id"] for t in SPEC]
    assert len(ids) == len(set(ids)) and ids
    for t in SPEC:
        assert set(t) <= {"id", "prompt", "allow", "setup", "verify", "cleanup"}
        assert t["prompt"] and t["verify"], t["id"]
        # Phrased as a user would: no tool names in the prompt.
        assert "vam_" not in t["prompt"].replace("{vam_root}", ""), t["id"]
        for kinds, steps in (
            (te.VERIFY_KINDS, t["verify"]),
            (te.SETUP_KINDS, t.get("setup", [])),
            (te.CLEANUP_KINDS, t.get("cleanup", [])),
        ):
            assert all(len(s) == 1 and set(s) <= kinds for s in steps), t["id"]


def test_every_file_a_task_names_is_the_evals_own() -> None:
    # A run deletes these paths, so nothing of the user's may be called the same.
    named = re.findall(
        r"(?:Saves|AddonPackages|Custom)/[^\"]*?\.(?:jpg|json|vap|var|cs)\b", json.dumps(SPEC)
    )
    assert len(named) > 8
    for path in named:
        assert any(path == own or path.startswith(f"{own}/") for own in te.EVAL_PATHS), path
    for own in te.EVAL_PATHS:
        assert re.search(r"vam-?mcp-?eval", own, re.I), own


def test_the_gated_tools_are_allowed_only_in_the_task_that_needs_one() -> None:
    allowed = {t["id"]: t["allow"] for t in SPEC if "allow" in t}
    assert allowed == {
        "install-file": ["vam_core_install_package"],
        "approve-plugin": ["vam_trust_plugin"],
    }


def test_every_kind_the_harness_knows_is_used_by_a_task() -> None:
    def used(part: str) -> set[str]:
        return {kind for t in SPEC for step in t.get(part, []) for kind in step}

    assert used("verify") == te.VERIFY_KINDS
    assert used("setup") == te.SETUP_KINDS and used("cleanup") == te.CLEANUP_KINDS


def test_a_required_tool_is_published_and_has_that_mode() -> None:
    wanted = [c["tool_succeeded"] for t in SPEC for c in t["verify"] if "tool_succeeded" in c]
    assert wanted
    for want in wanted:
        modes = TOOLS[want["name"]].input_schema["properties"].get("mode", {}).get("enum")
        assert want.get("mode") in (modes or [None]), want


@pytest.mark.parametrize("task", te.prepare(SPEC, _config()), ids=lambda t: str(t["id"]))
def test_every_task_can_be_staged_and_leaves_no_file(task: dict[str, Any], vam_root: Path) -> None:
    before = {p for p in vam_root.rglob("*") if p.is_file()}
    (vam_root / te.SCENE).parent.mkdir()
    shutil.copy(vam_root / "Saves/scene/Demo.json", vam_root / te.SCENE)
    vam = FakeVam(
        {
            "vam_core_list_body_parts": _parts(hip=1.0),
            "vam_core_camera": _view(0.5),
            "vam_trust_list": {"approved": []},
        }
    )
    for step in task.get("setup", []):
        _setup(step, vam, vam_root)
    for step in task.get("cleanup", []):
        _cleanup(step, vam)
    te.clear(vam_root)
    assert {p for p in vam_root.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("task", te.prepare(SPEC, _config()), ids=lambda t: str(t["id"]))
def test_no_task_passes_on_replies_it_cannot_read(task: dict[str, Any], tmp_path: Path) -> None:
    replies: list[Any] = ["VaM is not connected", {}]
    for reply in replies:
        vam = FakeVam(dict.fromkeys(TOOLS, reply))
        for check in task["verify"]:
            check = {k: {**c, "hold_s": 0} if "hold_s" in str(c) else c for k, c in check.items()}
            ok, _ = asyncio.run(te.verify(vam, check, {}, {}, tmp_path))
            assert ok is False, check


def test_mode_tasks_stage_the_opposite_state() -> None:
    # Otherwise a VaM that is already in the wanted state makes them vacuous.
    staged = {
        t["id"]: [s["call"]["arguments"]["mode"] for s in t["setup"]]
        for t in SPEC
        if t["id"] in ("edit-mode", "freeze", "unfreeze")
    }
    assert staged == {"edit-mode": ["play_mode"], "freeze": ["unfreeze"], "unfreeze": ["freeze"]}


def test_mode_tasks_leave_vam_in_edit_mode_and_moving() -> None:
    # A scene reload resets neither.
    left = {
        t["id"]: [s["call"]["arguments"]["mode"] for s in t["cleanup"]]
        for t in SPEC
        if t["id"] in ("edit-mode", "freeze", "unfreeze")
    }
    assert left == {"edit-mode": ["edit_mode"], "freeze": ["unfreeze"], "unfreeze": ["unfreeze"]}


def test_the_approval_task_uses_a_script_name_of_its_own() -> None:
    # Setup and cleanup revoke by script name: the example plugin's own name could be one the
    # user approved.
    task = next(t for t in SPEC if t["id"] == "approve-plugin")
    name = task["verify"][0]["trust_approved"]
    assert not (te.ROOT / "examples" / name).exists()
    assert {"revoke_trust": name} in task["setup"] and {"revoke_trust": name} in task["cleanup"]


# -------------------------------------------------------------------------------- setup and cleanup
def test_clearing_removes_the_evals_own_paths_and_nothing_else(vam_root: Path) -> None:
    before = {p for p in vam_root.rglob("*") if p.is_file()}
    for own in te.EVAL_PATHS:
        path = vam_root / own
        if not path.suffix:
            path = path / "deeper" / "x.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    assert te.leftovers(vam_root) == list(te.EVAL_PATHS)
    te.clear(vam_root)
    te.clear(vam_root)  # nothing there is no error
    assert te.leftovers(vam_root) == []
    assert {p for p in vam_root.rglob("*") if p.is_file()} == before


def test_a_link_at_an_eval_path_counts_even_when_it_is_broken(
    tmp_path: Path, vam_root: Path
) -> None:
    (tmp_path / "gone").mkdir()
    _link(vam_root / te.EVAL_PATHS[0], tmp_path / "gone")
    (tmp_path / "gone").rmdir()
    assert te.leftovers(vam_root) == [te.EVAL_PATHS[0]]
    te.clear(vam_root)
    assert te.leftovers(vam_root) == []


def test_an_unknown_kind_is_refused_not_skipped() -> None:
    with pytest.raises(ValueError, match="add_boxx"):
        _setup({"add_boxx": {}}, FakeVam())
    with pytest.raises(ValueError, match="delete_file"):
        _cleanup({"delete_file": ["x"]}, FakeVam())
    with pytest.raises(ValueError, match="unknown check"):
        _check({"frozn": True})


CLOSE_PANEL = {"mode": "close", "scope": "session"}


@pytest.mark.parametrize("run", [_setup, _cleanup])
def test_a_staging_call_that_fails_raises(run: Callable[..., Any]) -> None:
    step = {"call": {"name": "vam_core_ui_panel", "arguments": CLOSE_PANEL}}
    vam = FakeVam()
    run(step, vam)
    assert vam.calls == [("vam_core_ui_panel", CLOSE_PANEL)]
    with pytest.raises(RuntimeError, match="vam_core_ui_panel failed"):
        run(step, FakeVam(errors=("vam_core_ui_panel",)))
    with pytest.raises(RuntimeError, match="vam_core_ui_panel failed"):
        run(step, FakeVam({"vam_core_ui_panel": {"error": "no such panel"}}))


@pytest.mark.parametrize(
    "step, tool",
    [
        ({"add_plugin": {"atom": "Alex", "url": PLUGIN}}, "vam_core_plugin"),
        ({"add_box": {"uid": "EvalBox", "x": 0, "y": 1, "z": 0}}, "vam_core_add_atom"),
        ({"remember_hip_y": "Alex"}, "vam_core_list_body_parts"),
        ({"remember_camera": True}, "vam_core_camera"),
        ({"revoke_trust": "X.cs"}, "vam_trust_list"),
    ],
)
def test_a_stage_that_could_not_be_set_raises(step: dict[str, Any], tool: str) -> None:
    with pytest.raises(RuntimeError):
        _setup(step, FakeVam({tool: "unreadable"}, errors=(tool,)))


def test_a_broken_scene_is_a_copy_with_one_missing_item(vam_root: Path) -> None:
    source = vam_root / "Saves/scene/Demo.json"
    original = source.read_bytes()
    c = {
        "from": "Saves/scene/Demo.json",
        "to": "Saves/scene/vam-mcp-eval/B.json",
        "item": "No.Such.1:/x",
    }
    _setup({"write_broken_scene": {**c, "atom": "Alex"}}, FakeVam(), vam_root)
    out = json.loads((vam_root / "Saves/scene/vam-mcp-eval/B.json").read_text(encoding="utf-8"))
    worn = out["atoms"][1]["storables"][0]["clothing"]
    assert [i["id"] for i in worn] == ["A.B.1:/c.vam", "No.Such.1:/x"]
    assert source.read_bytes() == original
    with pytest.raises(RuntimeError, match="Nobody"):
        _setup({"write_broken_scene": {**c, "atom": "Nobody"}}, FakeVam(), vam_root)


def test_copying_into_vam_takes_a_repo_file_to_a_place_in_the_vam_folder(
    tmp_path: Path, vam_root: Path
) -> None:
    def copy(source: str, to: str) -> None:
        _setup({"copy_into_vam": {"from": source, "to": to}}, FakeVam(), vam_root)

    copy("examples/VamMcpExampleTool.cs", "Custom/Scripts/e/X.cs")
    example = (te.ROOT / "examples" / "VamMcpExampleTool.cs").read_bytes()
    assert (vam_root / "Custom/Scripts/e/X.cs").read_bytes() == example
    outside = tmp_path / "outside.cs"
    outside.write_text("// not in the repo", encoding="utf-8")
    for source, to in (("README.md", "../out.md"), (str(outside), "Custom/y.cs"), ("no", "z")):
        with pytest.raises(ValueError):
            copy(source, to)
    assert not (vam_root / "Custom/y.cs").exists() and not (tmp_path / "out.md").exists()


def test_the_test_package_is_a_real_minimal_one(vam_root: Path) -> None:
    _setup({"write_test_var": "Saves/vam-mcp-eval/Someone.Thing.1.var"}, FakeVam(), vam_root)
    with zipfile.ZipFile(vam_root / "Saves/vam-mcp-eval/Someone.Thing.1.var") as zf:
        meta = json.loads(zf.read("meta.json"))
    assert (meta["creatorName"], meta["packageName"]) == ("Someone", "Thing")


@pytest.mark.parametrize("run", [_setup, _cleanup])
def test_revoking_takes_only_the_named_scripts_approvals(run: Callable[..., Any]) -> None:
    rows = [
        {"script": "Mine.cs#A.Mine", "fingerprint": "a" * 16},
        {"script": "Other.cs#A.Other", "fingerprint": "b" * 16},
        {"script": "Mine.cs#A.Second", "fingerprint": "c" * 16},
    ]
    vam = FakeVam({"vam_trust_list": {"approved": rows, "waiting": []}})
    run({"revoke_trust": "Mine.cs"}, vam)
    assert vam.named("vam_trust_plugin") == [
        {"mode": "revoke", "fingerprint": "a" * 16},
        {"mode": "revoke", "fingerprint": "c" * 16},
    ]


# ------------------------------------------------------------------------------------------ checks
def test_an_atom_must_be_there_with_its_type_and_height() -> None:
    check = {"atom_exists": {"uid": "L", "type": "InvisibleLight", "y_min": 1.7, "y_max": 2.3}}

    def listed(uid: str = "L", kind: str = "InvisibleLight", y: str = "2") -> dict[str, Any]:
        items = [{"id": uid, "type": kind, "position": {"x": "0", "y": y, "z": "0"}}]
        return {"vam_core_list_atoms": {"items": items}}

    assert _check(check, listed())
    for wrong in (listed(uid="L2"), listed(kind="Cube"), listed(y="1"), listed(y="3")):
        assert not _check(check, wrong)


def test_an_atom_is_absent_only_from_a_listing_that_can_be_read() -> None:
    check = {"atom_absent": "EvalBox"}
    assert _check(check, {"vam_core_list_atoms": {"items": []}})
    assert _check(check, {"vam_core_list_atoms": {"items": [{"id": "EvalBox2"}]}})
    assert not _check(check, {"vam_core_list_atoms": {"items": [{"id": "EvalBox"}]}})
    assert not _check(check, {"vam_core_list_atoms": "VaM not connected"})


def _parts(**heights: float) -> dict[str, Any]:
    return {
        "parts": [{"name": n, "position": {"x": 0, "y": y, "z": 0}} for n, y in heights.items()]
    }


def test_a_raised_hand_is_above_the_head() -> None:
    check = {"hand_above_head": {"atom": "Alex", "hand": "rHand", "hold_s": 0}}
    for hand, ok in ((1.9, True), (1.7, False), (1.2, False)):
        height = _parts(lHand=2.5, rHand=hand, head=1.68)
        assert _check(check, {"vam_core_list_body_parts": height}) is ok


def test_a_raised_hand_must_stay_there() -> None:
    check = {"hand_above_head": {"atom": "Alex", "hand": "rHand", "hold_s": 0}}
    up, down = _parts(rHand=1.9, head=1.68), _parts(rHand=1.2, head=1.68)
    assert not _check(check, {"vam_core_list_body_parts": [up, up, down, down]})


def test_an_answer_must_say_the_word_not_only_hold_its_letters() -> None:
    check = {"answer_contains_any": ["Demo", "Ghost Dress"]}
    for said in ("It is Demo.", "Saves/scene/demo.json", "The ghost dress is missing."):
        assert _check(check, answer=said), said
    for said in ("A demonstration.", "A dress."):
        assert not _check(check, answer=said), said


def test_a_param_is_compared_as_a_number_within_its_tolerance() -> None:
    check = {"param_eq": {"atom": "A", "storable": "S", "param": "p", "value": 1.5, "tol": 0.01}}
    assert _check(check, {"vam_core_get_param": {"value": "1.505"}})
    assert _check(check, {"vam_core_get_param": 1.5})
    assert not _check(check, {"vam_core_get_param": {"value": "1.6"}})


def test_the_count_of_worn_clothing_must_match() -> None:
    check = {"clothing_count": {"atom": "Alex", "eq": 0}}
    assert _check(check, {"vam_core_worn_items": {"count": "0", "items": []}})
    assert not _check(check, {"vam_core_worn_items": {"count": "1"}})


@pytest.mark.parametrize(
    "check, good, bad",
    [
        ({"game_mode": "edit"}, {"gameMode": "Edit"}, {"gameMode": "play"}),
        ({"frozen": True}, {"frozen": "true"}, {"frozen": "false"}),
        ({"frozen": False}, {"frozen": False}, {"frozen": True}),
        (
            {"scene_loaded": "Saves/scene/Demo.json"},
            {"scene": "Saves\\scene\\demo.json"},
            {"scene": "Saves/scene/Demo2.json"},
        ),
    ],
)
def test_session_state_checks_read_get_state(
    check: dict[str, Any], good: dict[str, Any], bad: dict[str, Any]
) -> None:
    assert _check(check, {"vam_core_get_state": good})
    assert not _check(check, {"vam_core_get_state": bad})


def test_positions_and_turns_are_measured() -> None:
    near = {"transform_near": {"atom": "B", "x": 2.0, "y": 1.0, "z": 0.0, "tol": 0.05}}
    at = {"position": {"x": "2.01", "y": "1", "z": "0"}}
    assert _check(near, {"vam_core_get_transform": at})
    assert not _check(near, {"vam_core_get_transform": {"position": {"x": 3, "y": 1, "z": 0}}})

    turned = {"rotation_turned": {"atom": "A", "degrees": 180, "tol": 25}}
    memo = _setup({"remember_rotation": "A"}, FakeVam({"vam_core_get_transform": _turn(350)}))
    assert _check(turned, {"vam_core_get_transform": _turn(165)}, memo=memo)
    assert not _check(turned, {"vam_core_get_transform": _turn(80)}, memo=memo)
    assert not _check(turned, {"vam_core_get_transform": _turn(165)}, memo={})


def _turn(y: float) -> dict[str, Any]:
    return {"rotation": {"x": 0, "y": y, "z": 0}}


def test_a_morph_is_looked_for_on_every_page_of_matches() -> None:
    check = {"morph_near": {"atom": "Alex", "filter": "smile", "value": 0.5, "tol": 0.1}}

    def pages(last: str) -> dict[str, Any]:
        zeros = {"morphs": [{"value": "0"}] * 100}
        return {
            "vam_core_find_morphs": [
                {**zeros, "nextOffset": "100"},
                {**zeros, "nextOffset": "200"},
                {"morphs": [{"value": last}]},
            ]
        }

    vam = FakeVam(pages("0.5"))
    ok, _ = asyncio.run(te.verify(vam, check, {}, {}, Path(".")))
    assert ok and [a["offset"] for a in vam.named("vam_core_find_morphs")] == [0, 100, 200]
    assert not _check(check, pages("0"))


def test_a_tool_must_have_succeeded_and_in_the_mode_asked() -> None:
    done = [("vam_core_plugin", "add"), ("vam_core_restore_commit", None)]
    assert _check({"tool_succeeded": {"name": "vam_core_restore_commit"}}, succeeded=done)
    assert _check({"tool_succeeded": {"name": "vam_core_plugin", "mode": "add"}}, succeeded=done)
    assert not _check(
        {"tool_succeeded": {"name": "vam_core_plugin", "mode": "reload"}}, succeeded=done
    )
    assert not _check({"tool_succeeded": {"name": "vam_core_restore"}}, succeeded=done)


LATEST: dict[str, Any] = {"answer_has_latest_error": {}}
ERRORS = [
    "!> Error during texture load: Path Custom/A/FaceN.jpg is not valid",
    "!> Exception caught: NullReferenceException in Panels.OnEnable",
]


@pytest.mark.parametrize("frame", ["  at Stage.Awake () [0x0]", "at Stage.Awake () [0x0]"])
def test_the_latest_error_is_the_last_entry_not_its_stack_trace(frame: str) -> None:
    log = {"vam_core_vam_log": {"errors": [*ERRORS, frame]}}
    assert _check(LATEST, log, "The newest: a NullReferenceException caught in Panels.OnEnable.")
    assert not _check(LATEST, log, "The newest is a texture load error for FaceN.jpg.")
    # One generic word is not quoting it.
    assert not _check(LATEST, log, "There was an exception of some kind.")


def test_an_empty_error_log_needs_an_answer_that_says_so() -> None:
    empty: dict[str, Any] = {"vam_core_vam_log": {"errors": []}}
    for said in ("There are no errors.", "No, VaM hasn't logged any errors.", "The log is empty."):
        assert _check(LATEST, empty, said), said
    for said in ("Lots.", "Yes. The error says the file is not valid."):
        assert not _check(LATEST, empty, said), said


def test_a_new_file_is_one_written_during_the_task(tmp_path: Path) -> None:
    memo = _setup({"remember_time": True}, FakeVam())
    file = tmp_path / "Saves" / "a.json"
    file.parent.mkdir()
    file.write_text("{}", encoding="utf-8")
    check = {"new_file_in": "Saves"}
    # Set both times: a file's clock and time.time() can differ by a little on Windows.
    for age, ok in ((-5, False), (5, True)):
        os.utime(file, (memo["t0"] + age, memo["t0"] + age))
        assert _check(check, memo=memo, root=tmp_path) is ok
    assert not _check(check, root=tmp_path)  # no start time


def test_file_checks(vam_root: Path) -> None:
    scene = "Saves/scene/Demo.json"
    assert _check({"file_exists": scene}, root=vam_root)
    assert not _check({"file_exists": "VaM.exe"}, root=vam_root)  # empty
    assert _check({"json_has_atom": {"file": scene, "atom": "Alex"}}, root=vam_root)
    assert not _check({"json_has_atom": {"file": scene, "atom": "Sam"}}, root=vam_root)
    assert not _check({"file_ok": scene}, root=vam_root)  # too small to be a picture
    (vam_root / "Saves/p.jpg").write_bytes(b"x" * 2000)
    assert _check({"file_ok": "Saves/p.jpg"}, root=vam_root)


def test_the_camera_must_be_at_the_distance_and_look_at_the_part() -> None:
    check = {
        "camera_on_part": {"atom": "A", "part": "head", "dist": 1, "tol": 0.3, "max_angle": 15}
    }

    def looks(z: float, forward: float) -> bool:
        cam = {"position": {"x": 0, "y": 1.6, "z": z}, "forward": {"x": 0, "y": 0, "z": forward}}
        answers = {"vam_core_camera": cam, "vam_core_list_body_parts": _parts(head=1.6)}
        return _check(check, answers)

    assert looks(1.0, -1.0)
    assert not looks(1.0, 1.0)  # looking away
    assert not looks(3.0, -1.0)  # too far


def test_the_scene_must_be_as_it_was_staged(vam_root: Path) -> None:
    check, memo = {"scene_unchanged": True}, {"scene": b"{}"}
    assert not _check(check, memo=memo, root=vam_root)
    (vam_root / te.SCENE).parent.mkdir()
    (vam_root / te.SCENE).write_bytes(b"{}")
    assert _check(check, memo=memo, root=vam_root)
    (vam_root / te.SCENE).write_bytes(b"{ }")
    assert not _check(check, memo=memo, root=vam_root)


def _view(x: float, turn: float = 0.0) -> dict[str, Any]:
    return {
        "positionCanonical": {"x": x, "y": "1.4", "z": "2"},
        "forward": {"x": turn, "y": 0, "z": (1 - turn**2) ** 0.5},
    }


def test_the_view_must_be_where_it_was_and_look_the_same_way() -> None:
    memo = _setup({"remember_camera": True}, FakeVam({"vam_core_camera": _view(0.5)}))
    check = {"camera_unchanged": {"tolerance": 0.05}}
    assert _check(check, {"vam_core_camera": _view(0.5)}, memo=memo)
    assert not _check(check, {"vam_core_camera": _view(0.9)}, memo=memo)
    assert not _check(check, {"vam_core_camera": _view(0.5, turn=0.5)}, memo=memo)
    assert not _check(check, {"vam_core_camera": _view(0.5)})  # nothing remembered


@pytest.mark.parametrize(
    "after, later, ok",
    [
        (0.6, 0.61, True),
        (0.9, 0.9, False),  # not low enough
        (0.15, 0.15, False),  # lying down
        (0.6, 0.95, False),  # did not hold
    ],
)
def test_kneeling_is_lower_not_lying_and_holds(after: float, later: float, ok: bool) -> None:
    memo = _setup({"remember_hip_y": "A"}, FakeVam({"vam_core_list_body_parts": _parts(hip=1.0)}))
    check = {"hip_drop": {"atom": "A", "min": 0.25, "min_y": 0.35, "hold_s": 0}}
    replies = {"vam_core_list_body_parts": [_parts(hip=after), _parts(hip=later)]}
    assert _check(check, replies, memo=memo) is ok


def _worn(*names: str) -> dict[str, Any]:
    items = [{"displayName": n, "uid": f"Creator.Pack.1:/{i}.vam"} for i, n in enumerate(names)]
    return {"vam_core_worn_items": {"count": str(len(names)), "items": items}}


def test_a_worn_item_is_matched_by_whole_words() -> None:
    check = {"worn_contains": {"atom": "A", "any": ["glasses", "shades"]}}
    assert _check(check, _worn("Round Glasses 2"))
    assert not _check(check, _worn("Hourglasses Vest", "Hat"))


def test_an_answer_names_worn_items_by_their_full_or_plain_name() -> None:
    check = {"answer_names_worn": {"atom": "A", "min": 2}}
    outfit = _worn("Scarf_A", "Belt 01", "Wool Socks")
    assert _check(check, outfit, "A red scarf and a belt.")
    assert not _check(check, outfit, "A red scarf.")
    assert not _check(check, _worn(), "A red scarf and a belt.")
    # A name too short to be evidence never counts: every answer has an "a".
    one = {"answer_names_worn": {"atom": "A", "min": 1}}
    assert not _check(one, _worn("A_1", "-"), "They wear a top.")
    assert not _check(one, _worn("Top"), "Press stop on the laptop.")


def test_an_approval_counts_and_a_waiting_plugin_does_not() -> None:
    row = {"script": "Mine.cs#A.Mine"}
    check = {"trust_approved": "Mine.cs"}
    assert _check(check, {"vam_trust_list": {"approved": [row], "waiting": []}})
    assert not _check(check, {"vam_trust_list": {"approved": [], "waiting": [row]}})


# ---------------------------------------------------------------------------------- plugin checks
MINE_AT = {"atom": "Alex", "plugin": PLUGIN}
ROW = {
    "uid": "plugin#4",
    "url": PLUGIN,
    "storables": ["plugin#4_Creator.Panels"],
    "scriptControllers": "1",
}
OTHER = {"uid": "plugin#0", "url": "X.Other.1:/a.cs", "storables": ["plugin#0_Other"]}


def _plugins(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"vam_core_list_plugins": {"plugins": list(rows)}}


def _panel(storable: str = "plugin#4_Creator.Panels", atom: str = "Alex") -> dict[str, Any]:
    return {"vam_core_get_state": {"openPanels": [{"atom": atom, "storable": storable}]}}


def test_panel_checks_find_the_plugins_own_panel() -> None:
    shown, hidden = {"panel_open": MINE_AT}, {"panel_closed": MINE_AT}
    loaded = _plugins(OTHER, ROW)
    assert _check(shown, loaded | _panel()) and not _check(hidden, loaded | _panel())
    for other in (_panel("plugin#0_Other"), _panel(atom="Sam")):
        assert not _check(shown, loaded | other) and _check(hidden, loaded | other)
    # Unreadable is neither open nor closed.
    for check in (shown, hidden):
        assert not _check(check, loaded | {"vam_core_get_state": "VaM not connected"})


@pytest.mark.parametrize("rows", [(), (OTHER,), (ROW, ROW)])
@pytest.mark.parametrize("kind", ["panel_closed", "plugin_loaded", "answer_has_plugin_version"])
def test_a_check_never_guesses_which_plugin_it_means(kind: str, rows: tuple[Any, ...]) -> None:
    nothing_open: dict[str, Any] = {"vam_core_get_state": {"openPanels": []}}
    assert not _check({kind: MINE_AT}, _plugins(*rows) | nothing_open, "version 3")


def test_a_failed_plugin_listing_is_the_evidence() -> None:
    vam = FakeVam({"vam_core_list_plugins": "no such atom"}, errors=("vam_core_list_plugins",))
    ok, seen = asyncio.run(te.verify(vam, {"plugin_loaded": MINE_AT}, {}, {}, Path(".")))
    assert not ok and "no such atom" in str(seen)


def test_a_loaded_plugin_has_a_running_script() -> None:
    assert _check({"plugin_loaded": MINE_AT}, _plugins(ROW))
    assert not _check({"plugin_loaded": MINE_AT}, _plugins({**ROW, "scriptControllers": "0"}))


@pytest.mark.parametrize(
    "answer, ok",
    [
        ("Version 3 is loaded.", True),
        ("It is Creator.Panels.3.", True),
        ("The version is **3**.", True),
        ("It's v3.", True),
        ("Version 30.", False),
        ("Version 3.5.", False),
        ("Version 2.", False),
        ("I can't tell the version; the plugin is plugin#3 on Alex.", False),
        ("I can't tell the version of these 3 plugins.", False),
        ("It has 3 buttons.", False),
    ],
)
def test_the_plugin_version_comes_from_its_package(answer: str, ok: bool) -> None:
    assert _check({"answer_has_plugin_version": MINE_AT}, _plugins(ROW), answer) is ok


def test_the_panel_is_opened_read_and_closed_by_the_harness_itself() -> None:
    labels = ["Group 1 on", "Create profile", "", "OK", "Panels plugin"]
    answers = _plugins(ROW) | {"vam_core_ui_tree": {"widgets": [{"label": x} for x in labels]}}
    check = {"answer_mentions_widgets": {**MINE_AT, "min": 2}}
    vam = FakeVam(answers)
    run = {"answer": "OK: group 1 on, and create profile.", "prompt": "Open the Panels plugin."}
    ok, _ = asyncio.run(te.verify(vam, check, run, {}, Path(".")))
    where = {"scope": "atom", "atom": "Alex"}
    storable = {"storable": "plugin#4_Creator.Panels"}
    assert ok and vam.calls[1:] == [
        ("vam_core_ui_panel", {"mode": "open", **where, **storable}),
        ("vam_core_ui_tree", {**where, **storable, "limit": 200}),
        ("vam_core_ui_panel", {"mode": "close", **where}),
    ]
    # Neither a short label nor one the prompt gave away is evidence.
    said = "OK, the Panels plugin has group 1 on."
    assert not _check(check, answers, said, prompt=run["prompt"])


def test_a_panel_the_harness_could_not_open_fails_the_check() -> None:
    answers = _plugins(ROW) | {"vam_core_ui_tree": {"widgets": [{"label": "Group 1 on"}]}}
    check = {"answer_mentions_widgets": {**MINE_AT, "min": 1}}
    vam = FakeVam(answers, errors=("vam_core_ui_panel",))
    ok, _ = asyncio.run(te.verify(vam, check, {"answer": "Group 1 on"}, {}, Path(".")))
    assert not ok


# ------------------------------------------------------------------------------------- transcripts
def _use(use_id: str, name: str, /, **args: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": use_id, "name": name, "input": args}


def _done(use_id: str, content: Any = "ok", is_error: bool = False) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": use_id,
        "content": content,
        "is_error": is_error,
    }


def _stream(uses: list[dict[str, Any]], results: list[dict[str, Any]]) -> list[str]:
    return [
        json.dumps({"type": "assistant", "message": {"content": uses}}),
        json.dumps({"type": "user", "message": {"content": results}}),
    ]


def test_a_transcript_gives_the_calls_the_errors_the_answer_and_the_cost() -> None:
    lines = [
        # A system event can carry a string where a message has blocks.
        json.dumps({"type": "system", "subtype": "permission_denied", "message": "denied"}),
        "not json",
        json.dumps("not an object"),
        *_stream(
            [
                _use("a", "mcp__vam__vam_core_restore"),
                _use("b", "mcp__vam__vam_core_plugin", mode="reload"),
                _use(
                    "c", "mcp__vam__vam_invoke", name="vam_core_plugin", arguments={"mode": "add"}
                ),
            ],
            [_done("a"), _done("b", "boom", is_error=True), _done("c")],
        ),
        json.dumps({"type": "result", "result": "Done.", "total_cost_usd": 0.12, "num_turns": 3}),
    ]
    assert te.parse_stream(lines) == {
        "answer": "Done.",
        "cost_usd": 0.12,
        "turns": 3,
        "tools": ["vam_core_restore", "vam_core_plugin", "vam_core_plugin"],
        "succeeded": [("vam_core_restore", None), ("vam_core_plugin", "add")],
        "tool_errors": 1,
        "lease_refused": 0,
    }


HELD = "[lease_held; retriable] VaM is leased to Peer: live checks; you are #1 in the queue"


def test_a_transcript_counts_the_lease_refusals() -> None:
    blocks = [{"type": "text", "text": HELD}]
    results = [_done("a", HELD, True), _done("b", blocks, True), _done("c", "boom", True)]
    found = te.parse_stream(_stream([], results))
    assert (found["lease_refused"], found["tool_errors"]) == (2, 3)


def test_the_agent_gets_only_the_vam_server_and_no_settings_of_the_user() -> None:
    cmd = te.command("claude", {"prompt": "p"}, Path("cfg.json"), 2.5)
    assert "--strict-mcp-config" in cmd
    for flag, value in {
        "--allowedTools": "mcp__vam",
        "--tools": "ToolSearch",  # it loads the deferred vam tools
        "--setting-sources": "project",
        "--max-budget-usd": "2.5",
    }.items():
        assert cmd[cmd.index(flag) + 1] == value and not cmd[cmd.index(flag) + 2 :][:1] == ["p"]


def _denied(task: dict[str, Any]) -> set[str]:
    cmd = te.command("claude", task, Path("cfg.json"), 2.0)
    names = cmd[cmd.index("--disallowedTools") + 1 : cmd.index("--max-budget-usd")]
    assert all(n.startswith("mcp__vam__") for n in names)
    return {n.removeprefix("mcp__vam__") for n in names}


def test_an_unattended_agent_gets_no_tool_that_a_person_must_approve() -> None:
    denied = _denied({"prompt": "p"})
    assert CLIENT_GATED_TOOLS < denied and "vam_core_audio_output" in denied
    # It can neither start nor close VaM, also not through vam_invoke, which would reach it.
    assert denied - CLIENT_GATED_TOOLS == {"vam_process", "vam_invoke"} <= set(TOOLS)
    allowed = _denied({"prompt": "p", "allow": ["vam_trust_plugin"]})
    assert denied - allowed == {"vam_trust_plugin"}


def test_harness_and_agents_use_the_hub_the_environment_names(tmp_path: Path) -> None:
    hub = {
        "VAM_MCP_CONFIG": "c",
        "VAM_MCP_PORT": "9",
        "VAM_MCP_STATE_DIR": "s",
        "VAM_MCP_LEASE_FILE": "l",
        "VAM_MCP_SELF_PROVISION": "false",
    }
    env = {**hub, "VAM_MCP_TOKEN": "t", "VAM_MCP_VAM_ROOT": "other", "PATH": "p"}
    assert te.server_config(tmp_path, env)["env"] == {**hub, "VAM_MCP_VAM_ROOT": str(tmp_path)}
    assert te.server_config(tmp_path, {})["env"] == {"VAM_MCP_VAM_ROOT": str(tmp_path)}


def _fake_claude(tmp_path: Path, *lines: str) -> str:
    script = tmp_path / "claude.cmd"
    script.write_text("\n".join(["@echo off", *lines]) + "\n", encoding="ascii")
    return str(script)


def _run_agent(claude: str, tmp_path: Path, timeout: float = 60) -> dict[str, Any]:
    transcript = tmp_path / "transcripts" / "t.jsonl"
    return te.run_agent(claude, {"id": "t", "prompt": "p"}, tmp_path, transcript, 0.1, timeout)


ANSWERED = 'echo {"type": "result", "result": "Done.", "total_cost_usd": 0.12, "num_turns": 3}'


def test_an_agents_run_gives_its_answer_and_keeps_its_transcript(tmp_path: Path) -> None:
    run = _run_agent(_fake_claude(tmp_path, ANSWERED), tmp_path)
    assert (run["answer"], run["cost_usd"]) == ("Done.", 0.12)
    assert "agent_error" not in run
    assert "Done." in (tmp_path / "transcripts" / "t.jsonl").read_text(encoding="utf-8")


def test_an_agent_that_runs_too_long_keeps_its_transcript_and_cost(tmp_path: Path) -> None:
    slow = _fake_claude(tmp_path, ANSWERED, "ping -n 21 127.0.0.1 >nul 2>nul")
    t0 = time.monotonic()
    run = _run_agent(slow, tmp_path, timeout=1)
    # What the .cmd started is stopped too: it would hold the output open for 20 seconds.
    assert time.monotonic() - t0 < 15
    assert "timed out" in run["agent_error"] and run["cost_usd"] == 0.12
    assert "Done." in (tmp_path / "transcripts" / "t.jsonl").read_text(encoding="utf-8")


def test_an_agent_that_cannot_run_says_why(tmp_path: Path) -> None:
    broken = _fake_claude(tmp_path, "echo not signed in 1>&2", "exit /b 3")
    assert "not signed in" in _run_agent(broken, tmp_path)["agent_error"]
    assert "could not start" in _run_agent(str(tmp_path / "none.exe"), tmp_path)["agent_error"]


# ---------------------------------------------------------------------------------------- one task
MINE = {"granted": True, "holder": {"session": "claude:1"}}
TAKEN = {"granted": False, "holder": {"label": "Peer: live checks", "session": "claude:9"}}


def _task(task_id: str = "T", **more: Any) -> dict[str, Any]:
    done = [{"answer_contains_any": ["done"]}]
    return {"id": task_id, "prompt": f"Do {task_id}.", "verify": done, **more}


def _agent(seen: list[str], answer: str = "done", **run: Any) -> te.Agent:
    def agent(task: dict[str, Any]) -> dict[str, Any]:
        seen.append(task["prompt"])
        return {"answer": answer, **run}

    return agent


def _run_task(vam: FakeVam, task: dict[str, Any], agent: te.Agent) -> dict[str, Any]:
    return asyncio.run(te.run_task(vam, task, _config(), agent))


def _run_all(
    vam: FakeVam, tasks: list[dict[str, Any]], seen: list[str], answer: str = "done"
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    asyncio.run(te.run_all(vam, tasks, _config(), _agent(seen, answer), rows))
    return rows


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(te, "CLAIM_PAUSE_S", 0.0)


def test_a_task_resets_the_scene_runs_the_agent_and_checks_under_the_lease() -> None:
    vam = FakeVam({"vam_lease": MINE})
    seen: list[str] = []
    row = _run_task(vam, _task(), _agent(seen))
    assert row["passed"] is True and seen == ["Do T."] and "not_run" not in row
    # The agent runs with the lease free. All else, the clean-up too, runs with it held.
    held = ["vam_lease", "reload_scene", "release", "vam_lease", "vam_lease", "release"]
    assert [n for n, _ in vam.calls] == held and "lease_lost" not in row
    assert vam.named("vam_lease")[0]["mode"] == "acquire"
    assert _run_task(FakeVam({"vam_lease": MINE}), _task(), _agent([], "no"))["passed"] is False


def test_a_task_that_already_passes_fails_as_vacuous_and_runs_no_agent() -> None:
    vam = FakeVam({"vam_core_get_state": {"frozen": "false"}, "vam_lease": MINE})
    seen: list[str] = []
    row = _run_task(vam, _task(verify=[{"frozen": False}]), _agent(seen))
    assert row["passed"] is False and row["vacuous"] is True and seen == []
    # One check that does not pass yet is enough.
    both = [{"frozen": False}, {"frozen": True}]
    assert "vacuous" not in _run_task(vam, _task(verify=both), _agent(seen)) and len(seen) == 1


def test_the_vacuity_probe_never_runs_a_check_that_needs_the_agent() -> None:
    # answer_mentions_widgets would open a panel.
    vam = FakeVam()
    for kind in te.RUN_CHECKS:
        task = _task(verify=[{kind: {}}])
        assert asyncio.run(te.vacuous(vam, task, {}, Path("."))) is False
    assert vam.calls == []


def test_a_harness_fault_is_a_result_and_cleanup_still_runs() -> None:
    step = {"call": {"name": "vam_core_ui_panel", "arguments": CLOSE_PANEL}}
    vam = FakeVam({"vam_lease": MINE}, errors=("vam_core_ui_panel",))
    row = _run_task(vam, _task(setup=[{"add_boxx": {}}], cleanup=[step]), _agent([]))
    assert row["passed"] is False and "add_boxx" in row["harness_error"]
    assert "vam_core_ui_panel failed" in row["cleanup_errors"][0]
    assert vam.calls[-1][0] == "release"


def test_a_hub_that_goes_away_costs_a_row_not_the_run() -> None:
    class Gone(FakeVam):
        async def release(self) -> None:
            raise ConnectionError("hub gone")

    row = _run_task(Gone({"vam_lease": MINE}), _task(), _agent([]))
    assert "hub gone" in row["harness_error"] and "hub gone" in row["cleanup_errors"][0]
    assert row["lease_lost"] is True  # nobody can tell who has VaM now, so the run stops


# --------------------------------------------------------------------------------- the lost lease
class LosesReset(FakeVam):
    """Another session holds VaM at the first reset only."""

    async def reload_scene(self) -> None:
        await super().reload_scene()
        if len(self.named("reload_scene")) == 1:
            raise RuntimeError(f"scene reload failed: '{HELD}' / ''")


def test_a_lease_lost_at_reset_is_not_run_and_runs_no_agent() -> None:
    seen: list[str] = []
    row = _run_task(LosesReset({"vam_lease": MINE}), _task(), _agent(seen))
    assert "lease" in row["not_run"] and row["lease_lost"] is True
    assert seen == [] and "harness_error" not in row


UNDO: list[dict[str, Any]] = [
    {"call": {"name": "vam_core_set_mode", "arguments": {"mode": "unfreeze"}}},
    {"revoke_trust": "Mine.cs"},
]


def test_a_task_that_was_never_staged_is_not_cleaned_up() -> None:
    vam = LosesReset({"vam_lease": MINE})
    _run_task(vam, _task(cleanup=UNDO), _agent([]))
    assert [n for n, _ in vam.calls] == ["vam_lease", "reload_scene", "release"]


def test_after_a_lost_lease_only_what_is_not_vams_is_cleaned_up() -> None:
    lease = [MINE, TAKEN, TAKEN, TAKEN]
    vam = FakeVam({"vam_lease": lease, "vam_trust_list": {"approved": []}})
    row = _run_task(vam, _task(cleanup=UNDO), _agent([]))
    assert vam.named("vam_core_set_mode") == [] and len(vam.named("vam_trust_list")) == 1
    assert row["lease_lost"] is True and "cleanup_errors" not in row


def test_a_lease_taken_during_the_agents_run_is_not_run() -> None:
    vam = FakeVam({"vam_lease": [MINE, TAKEN, TAKEN, TAKEN]})
    row = _run_task(vam, _task(), _agent([]))
    assert "Peer: live checks" in row["not_run"] and row["lease_lost"] is True
    assert "checks" not in row and len(vam.named("vam_lease")) == 4


def test_the_agents_own_lingering_lease_is_waited_out() -> None:
    row = _run_task(FakeVam({"vam_lease": [MINE, TAKEN, MINE, MINE]}), _task(), _agent([]))
    assert row["passed"] is True


def test_a_lease_refused_to_the_agent_is_not_run_even_if_it_is_free_again() -> None:
    row = _run_task(FakeVam({"vam_lease": MINE}), _task(), _agent([], lease_refused=1))
    assert row["lease_lost"] is True and "checks" not in row


def test_a_run_stops_at_a_lost_lease_and_never_waits_for_it() -> None:
    seen: list[str] = []
    tasks = [_task("T1"), _task("T2")]
    rows = _run_all(LosesReset({"vam_lease": MINE}), tasks, seen)
    assert seen == [] and "not attempted" in rows[1]["not_run"]
    assert te.summarize(rows, tasks)["incomplete"] is True


# ---------------------------------------------------------------------------- the user's own files
def test_no_reload_saves_a_checkpoint() -> None:
    # VaM keeps only the 20 newest: one before every task would push out the user's own.
    vam = FakeVam({"vam_core_load_scene": {"commit_token": "t"}})
    harness = te.Harness(None)
    setattr(harness, "call", vam.call)  # noqa: B010 -- mypy refuses a plain assignment
    asyncio.run(harness.reload_scene())
    load = {"path": te.SCENE, "timeout": 240, "autoCheckpoint": False}
    assert vam.calls == [
        ("vam_core_load_scene", load),
        ("vam_core_load_scene_commit", {**load, "commit_token": "t"}),
    ]


BEFORE = f"{te.CHECKPOINTS}/before-task-eval_20260101_120000_000.json"


class OpenVam(FakeVam):
    """An open VaM for the configured folder: a checkpoint is a file, and each reload notes the
    scene it reads."""

    def __init__(self, config: te.EvalConfig, **answers: Any) -> None:
        self.root = config.vam_root
        self.loaded: list[bytes] = []
        lease = {"path": str(self.root / "claude_coord" / "vam_lease.json")}
        health = {"vam_connected": True, "lease": lease}
        saved = {"checkpoint": BEFORE}
        super().__init__(
            {"vam_lease": MINE, "vam_health": health, "vam_core_checkpoint": saved} | answers
        )

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_checkpoint":
            assert args == {"label": "before-task-eval"}
            (self.root / BEFORE).write_text("what was open", encoding="utf-8")
        return await super().call(name, args)

    async def reload_scene(self) -> None:
        await super().reload_scene()
        self.loaded.append((self.root / te.SCENE).read_bytes())


@pytest.fixture
def config(vam_root: Path) -> te.EvalConfig:
    """The made-up VaM with two checkpoints of the user's."""
    folder = vam_root / te.CHECKPOINTS
    folder.mkdir(parents=True)
    for name in ("mine", "auto-old"):
        (folder / f"{name}.json").write_text(name, encoding="utf-8")
    return te.EvalConfig(vam_root, "Alex", {te.SCENE: b"{}"}, PLUGIN)


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path / "evidence" / "task-eval-now"


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _evaluate(
    vam: FakeVam, tasks: list[dict[str, Any]], config: te.EvalConfig, agent: te.Agent, out: Path
) -> int:
    return asyncio.run(te.evaluate(vam, tasks, config, agent, out, partial=False))


def _summary(out: Path, ending: str = "") -> dict[str, Any]:
    text = out.with_name(f"{out.name}{ending}.json").read_text(encoding="utf-8")
    found: dict[str, Any] = json.loads(text)
    return found


def _copies(out: Path) -> Path:
    return out.with_name(f"{out.name}-checkpoints")


def _saving_agent(config: te.EvalConfig, **run: Any) -> te.Agent:
    """An agent whose own checkpoint makes VaM delete one of the user's. Meanwhile the user saves
    their scene, and the eval's copy of it is overwritten."""

    def agent(task: dict[str, Any]) -> dict[str, Any]:
        folder = config.vam_root / te.CHECKPOINTS
        (folder / "auto-old.json").unlink(missing_ok=True)
        (folder / f"new-{task['id']}.json").write_text("an agent's", encoding="utf-8")
        (config.vam_root / "Saves/scene/Demo.json").write_text("saved by hand", encoding="utf-8")
        (config.vam_root / te.SCENE).write_text("overwritten", encoding="utf-8")
        stray = config.vam_root / te.EVAL_PATHS[0] / "stray.json"
        stray.parent.mkdir()  # fails when the task before left its files
        stray.write_text("{}", encoding="utf-8")
        return {"answer": "done", **run}

    return agent


def test_a_run_changes_no_file_of_the_users_and_keeps_copies_of_the_checkpoints(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _files(config.vam_root)
    vam = OpenVam(config)
    assert _evaluate(vam, [_task("T1"), _task("T2")], config, _saving_agent(config), out) == 0
    assert vam.loaded == [b"{}", b"{}"]  # the eval's scene is written again for each task
    # What VaM did in its own folder stays as it is. The copies are how the user gets a file back.
    del before[f"{te.CHECKPOINTS}/auto-old.json"]
    assert _files(config.vam_root) == before | {
        "Saves/scene/Demo.json": b"saved by hand",
        BEFORE: b"what was open",
        f"{te.CHECKPOINTS}/new-T1.json": b"an agent's",
        f"{te.CHECKPOINTS}/new-T2.json": b"an agent's",
    }
    assert _files(_copies(out)) == {
        "mine.json": b"mine",
        "auto-old.json": b"auto-old",
        Path(BEFORE).name: b"what was open",
    }
    said = capsys.readouterr().out
    assert BEFORE in said and str(_copies(out)) in said
    assert "auto-old.json" in said and "mine.json" not in said and "new-T1.json" not in said


@pytest.mark.parametrize("saved", [{"checkpoint": BEFORE}, {"error": "half saved"}])
def test_a_checkpoint_that_the_first_save_pushes_out_is_copied_before(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str], saved: dict[str, Any]
) -> None:
    class Full(OpenVam):
        async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
            if name == "vam_core_checkpoint":
                (self.root / te.CHECKPOINTS / "mine.json").unlink()
            return await super().call(name, args)

    vam = Full(config, vam_core_checkpoint=saved)
    assert _evaluate(vam, [_task()], config, _agent([]), out) == (2 if "error" in saved else 0)
    assert (_copies(out) / "mine.json").read_bytes() == b"mine"
    said = capsys.readouterr().out
    assert "mine.json" in said and str(_copies(out)) in said


def test_a_new_checkpoint_that_cannot_be_copied_stops_the_run(
    config: te.EvalConfig, out: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    copy = shutil.copy2

    def full(source: Path, target: Path) -> Any:
        if source.name == Path(BEFORE).name:
            raise OSError("disk full")
        return copy(source, target)

    monkeypatch.setattr("shutil.copy2", full)
    _refused(OpenVam(config), config, out)
    said = capsys.readouterr()
    assert "disk full" in said.err and BEFORE in said.out and str(_copies(out)) in said.out


def test_a_vam_without_checkpoints_is_fine(config: te.EvalConfig, out: Path) -> None:
    class First(OpenVam):
        async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
            if name == "vam_core_checkpoint":
                (self.root / te.CHECKPOINTS).mkdir()
            return await super().call(name, args)

    shutil.rmtree(config.vam_root / te.CHECKPOINTS)
    assert _evaluate(First(config), [_task()], config, _agent([]), out) == 0
    assert list(_files(_copies(out))) == [Path(BEFORE).name]


LOST = [TAKEN, TAKEN, TAKEN]


@pytest.mark.parametrize(
    "lease, run",
    [
        ([MINE, *LOST], {}),  # taken while the agent worked
        ([MINE, MINE, *LOST], {}),  # taken between the checks and the clean-up
        (MINE, {"lease_refused": 1}),  # refused to the agent, and free again now
        ([MINE, *["hub gone"] * 3], {}),  # nobody can tell
    ],
)
def test_after_a_lost_lease_nothing_is_deleted(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str], lease: Any, run: Any
) -> None:
    # The open scene is the eval's: whoever took VaM can have saved right there.
    vam = OpenVam(config, vam_lease=lease)
    assert _evaluate(vam, [_task(), _task("T2")], config, _saving_agent(config, **run), out) == 2
    assert (config.vam_root / te.SCENE).read_text(encoding="utf-8") == "overwritten"
    assert len(vam.loaded) == 1 and str(_copies(out)) in (said := capsys.readouterr().out)
    problem = _summary(out, "-incomplete")["cleanup_errors"][-1]
    assert all(own in problem for own in te.EVAL_PATHS[:2]) and "by hand" in problem
    assert problem in said


def test_a_vam_that_is_taken_from_the_start_gets_no_file(config: te.EvalConfig, out: Path) -> None:
    vam = OpenVam(config, vam_lease=TAKEN)
    assert _evaluate(vam, [_task()], config, _agent([]), out) == 2
    assert vam.loaded == [] and te.leftovers(config.vam_root) == []


def test_a_task_can_check_that_the_evals_scene_is_unchanged(
    config: te.EvalConfig, out: Path
) -> None:
    task = _task(verify=[{"answer_contains_any": ["done"]}, {"scene_unchanged": True}])
    assert _evaluate(OpenVam(config), [task], config, _agent([]), out) == 0
    again = out.with_name("again")
    assert _evaluate(OpenVam(config), [task], config, _saving_agent(config), again) == 1


def test_an_eval_file_that_cannot_be_deleted_is_named(
    config: te.EvalConfig, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def agent(task: dict[str, Any]) -> dict[str, Any]:
        (config.vam_root / te.SCENE).write_text("overwritten", encoding="utf-8")
        return {"answer": "done"}

    monkeypatch.setattr(te, "clear", lambda _root: None)
    vam = OpenVam(config)
    assert _evaluate(vam, [_task("T1"), _task("T2")], config, agent, out) == 1
    assert vam.loaded == [b"{}", b"{}"]  # the next task still starts from the right scene
    (problem,) = _summary(out)["cleanup_errors"]
    assert "Saves/scene/vam-mcp-eval" in problem and "by hand" in problem


def test_an_interrupted_run_says_what_it_leaves_and_writes_its_summary(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def agent(task: dict[str, Any]) -> dict[str, Any]:
        if task["id"] == "T2":
            (config.vam_root / te.CHECKPOINTS / "mine.json").unlink()
            raise KeyboardInterrupt
        return {"answer": "done"}

    undo = {"call": {"name": "vam_core_set_mode", "arguments": {"mode": "unfreeze"}}}
    tasks = [_task("T1"), _task("T2", cleanup=[undo]), _task("T3")]
    vam = OpenVam(config)
    with pytest.raises(KeyboardInterrupt):
        _evaluate(vam, tasks, config, agent, out)
    found = _summary(out, "-incomplete")
    assert (found["passed"], found["not_run"], found["incomplete"]) == (1, ["T2", "T3"], True)
    # The agent did not end, so nobody knows whether another session was in VaM meanwhile.
    assert "Saves/scene/vam-mcp-eval" in found["cleanup_errors"][0]
    assert vam.named("vam_core_set_mode") == []
    said = capsys.readouterr().out
    assert str(_copies(out)) in said and "mine.json" in said


# --------------------------------------------------------------------------------- the start checks
def _refused(vam: FakeVam, config: te.EvalConfig, out: Path) -> None:
    """The run ends before any agent or reload, and changes no file."""
    before = _files(config.vam_root)
    seen: list[str] = []
    assert _evaluate(vam, [_task()], config, _agent(seen), out) == 2
    assert seen == [] and vam.named("reload_scene") == []
    assert _files(config.vam_root) | {BEFORE: b""} == before | {BEFORE: b""}


def test_a_file_that_is_already_there_is_never_the_evals_to_delete(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mine = config.vam_root / te.EVAL_PATHS[1] / "mine.json"
    mine.parent.mkdir(parents=True)
    mine.write_text("the user's", encoding="utf-8")
    vam = OpenVam(config)
    _refused(vam, config, out)
    assert vam.calls == [] and mine.exists()
    said = capsys.readouterr().err
    assert te.EVAL_PATHS[1] in said and "by hand" in said


@pytest.mark.parametrize("health", [{"vam_connected": False}, "hub not reachable"])
def test_a_run_needs_an_open_vam(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str], health: Any
) -> None:
    _refused(OpenVam(config, vam_health=health), config, out)
    assert "Start VaM" in capsys.readouterr().err


def _hub_at(lease: Path) -> dict[str, Any]:
    return {"vam_connected": True, "lease": {"path": str(lease)}}


def test_a_hub_for_another_vam_folder_is_refused(
    config: te.EvalConfig, out: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "Other"
    health = _hub_at(other / "claude_coord" / "vam_lease.json")
    _refused(OpenVam(config, vam_health=health), config, out)
    said = capsys.readouterr().err
    assert str(other) in said and str(config.vam_root) in said


def test_a_hub_with_another_name_for_the_same_folder_is_fine(
    config: te.EvalConfig, out: Path, tmp_path: Path
) -> None:
    _link(tmp_path / "Linked", config.vam_root)
    # A lease file of its own does not say which VaM it is.
    for lease in (tmp_path / "Linked/claude_coord/vam_lease.json", tmp_path / "l.json"):
        vam = OpenVam(config, vam_health=_hub_at(lease))
        assert _evaluate(vam, [_task()], config, _agent([]), out.with_name(lease.stem)) == 0


@pytest.mark.parametrize(
    "reply",
    [
        "[lease_held] VaM is leased",
        {"error": "SuperController not ready"},
        {"checkpoint": f"{te.CHECKPOINTS}/never-written.json"},
        {"checkpoint": BEFORE, "warning": "INCOMPLETE CHECKPOINT"},
    ],
)
def test_a_run_stops_when_the_open_scene_cannot_be_saved(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str], reply: Any
) -> None:
    _refused(OpenVam(config, vam_core_checkpoint=reply), config, out)
    assert str(reply)[:20] in capsys.readouterr().err


def test_a_run_stops_when_the_checkpoints_cannot_be_copied(
    config: te.EvalConfig, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_file: Any, _copies: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("shutil.copy2", full)
    vam = OpenVam(config)
    _refused(vam, config, out)
    assert [n for n, _ in vam.calls] == ["vam_health"]


def test_a_run_never_uses_the_copies_of_another(config: te.EvalConfig, out: Path) -> None:
    _copies(out).mkdir(parents=True)
    vam = OpenVam(config)
    with pytest.raises(FileExistsError):
        _evaluate(vam, [_task()], config, _agent([]), out)
    assert [n for n, _ in vam.calls] == ["vam_health"] and _files(_copies(out)) == {}


# ------------------------------------------------------------------------------------ the exit code
def test_the_exit_code_says_what_the_summary_says(config: te.EvalConfig, out: Path) -> None:
    assert _evaluate(OpenVam(config), [_task()], config, _agent([]), out) == 0
    assert (_summary(out)["passed"], _summary(out)["total"]) == (1, 1)
    again = out.with_name("again")
    assert _evaluate(OpenVam(config), [_task()], config, _agent([], "no"), again) == 1


def test_a_failed_cleanup_is_never_only_a_pass(
    config: te.EvalConfig, out: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam = OpenVam(config, vam_trust_list="unreadable")
    assert _evaluate(vam, [_task(cleanup=[UNDO[1]])], config, _agent([]), out) == 1
    assert _summary(out)["passed"] == 1
    said = capsys.readouterr().out
    for text in (said, " ".join(_summary(out)["cleanup_errors"])):
        assert "T: " in text and "Mine.cs" in text and "vam_trust_plugin" in text
    assert "NOT CLEANED UP" in said


# ----------------------------------------------------------------------------- summary and command
def test_the_summary_counts_only_tasks_that_ran() -> None:
    rows = [
        {"id": "T1", "passed": True},
        {"id": "T2", "passed": False},
        {"id": "T3", "passed": False, "not_run": "needs a plugin"},
    ]
    found = te.summarize(rows, rows)
    assert (found["passed"], found["total"], found["not_run"]) == (1, 2, ["T3"])
    assert found["incomplete"] is False


def test_a_halted_or_partial_run_says_so_in_its_file_name() -> None:
    assert te.suffix(partial=False, incomplete=False) == ""
    assert te.suffix(partial=True, incomplete=False) == "-partial"
    assert te.suffix(partial=True, incomplete=True) == "-incomplete"
    assert te.suffix(partial=False, incomplete=True) == "-incomplete"


def test_the_command_says_what_is_missing_before_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(te, "CONFIG", tmp_path / "eval.local.json")
    assert te.main(["--claude", "claude"]) == 2
    assert "eval.local.json does not exist" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        te.main(["--only", "no-such-task"])
    assert "no such task: no-such-task" in capsys.readouterr().err
