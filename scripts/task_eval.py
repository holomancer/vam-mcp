# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Task eval: can a fresh agent finish real tasks in VaM through the MCP server?

For each task in evals/tasks.json the harness

  1. loads the eval's own copy of your scene and stages the task's setup, through the MCP like any
     client;
  2. runs a new headless Claude Code session (`claude -p`) in an empty folder, with only the vam MCP
     server and the task's prompt;
  3. checks the END STATE through the MCP, never the agent's own claim.

This drives the VaM you have open and calls a model, which costs money. Read evals/README.md first:
it says what eval.local.json holds and what a run can change.

    python scripts/task_eval.py [--only status freeze]

The summary and the transcripts go to live-evidence/, which git ignores.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

if __package__ in (None, ""):  # run as a script: make `scripts` importable from the checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.tool_choice import (
    EVIDENCE,
    MODEL,
    Call,
    checkout_version,
    events,
    find_claude,
    run_claude,
    vam_call,
)
from vam_mcp.lease import LEASE_DIR
from vam_mcp.router import CLIENT_GATED_TOOLS

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "evals" / "tasks.json"
CONFIG = ROOT / "eval.local.json"

#: Every path in the VaM folder that a task writes. A run needs them free at the start and deletes
#: them after each task, so it only ever deletes what it made.
EVAL_PATHS = (
    "Saves/vam-mcp-eval",
    "Saves/scene/vam-mcp-eval",
    "Custom/Scripts/vam-mcp-eval",
    "Custom/Atom/Person/Appearance/Preset_VamMcpEvalLook.vap",
    "Custom/Atom/Person/Appearance/Preset_VamMcpEvalLook.jpg",
    "AddonPackages/VamMcpEval.EvalPackage.1.var",
)
#: The eval's own copy of the configured scene. The user's file is only read, once.
SCENE = "Saves/scene/vam-mcp-eval/VamMcpEvalScene.json"
CHECKPOINTS = "Saves/vam_mcp/checkpoints"


# ------------------------------------------------------------------------------------------ config
class ConfigError(Exception):
    """eval.local.json is missing or wrong; the message says what to change."""


CONFIG_KEYS = """\
  "scene"     required: a scene file with exactly one Person, as a path in the VaM folder,
              such as "Saves/scene/MyScene.json"; the run works on a copy of it
  "vam_root"  the folder that holds VaM.exe (default: the VAM_MCP_VAM_ROOT environment variable)
  "plugin"    optional: an installed plugin's script, such as
              "Creator.Plugin.3:/Custom/Scripts/Creator/Plugin.cslist"; without it the tasks that
              need a plugin are skipped"""

#: A plugin script inside a package: Creator.Name.Version:/path. The version is what the
#: plugin-version task asks for, so a loose script or `.latest` does not do.
_PLUGIN = re.compile(r"[^.:/\\]+\.(?P<name>[^.:/\\]+)\.\d+:/.+\.(?:cs|cslist)")


@dataclass(frozen=True)
class EvalConfig:
    vam_root: Path
    person: str  # the scene's one Person atom
    files: Mapping[str, bytes]  # the copy of the scene, and of its thumbnail, by path in VaM
    plugin: str | None = None


def load_config(path: Path, env: Mapping[str, str]) -> EvalConfig:
    """The local settings a run needs, checked before anything touches VaM."""

    def bad(problem: str) -> ConfigError:
        return ConfigError(f"{path} {problem}\nIts keys:\n{CONFIG_KEYS}")

    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise bad("does not exist. Create it as a JSON object.") from None
    except ValueError as exc:
        raise bad(f"is not valid JSON: {exc}.") from None
    if not isinstance(raw, dict):
        raise bad("must hold a JSON object.")
    if unknown := sorted(set(raw) - {"scene", "vam_root", "plugin"}):
        raise bad(f"has unknown keys: {', '.join(unknown)}.")
    if wrong := sorted(k for k, v in raw.items() if not (isinstance(v, str) and v.strip())):
        raise bad(f"needs a non-empty string for: {', '.join(wrong)}.")
    if "scene" not in raw:
        raise bad("does not set `scene`.")
    root = raw.get("vam_root") or env.get("VAM_MCP_VAM_ROOT", "").strip()
    if not root:
        raise bad("does not set `vam_root`, and VAM_MCP_VAM_ROOT is not set.")
    vam_root = Path(root).resolve()
    if not (vam_root / "VaM.exe").is_file():
        # Cleanup deletes files under this folder, so it must really be a VaM.
        raise bad(f"names a VaM folder with no VaM.exe in it: {vam_root}.")
    plugin = raw.get("plugin")
    if plugin is not None and not _PLUGIN.fullmatch(plugin):
        raise bad(f"has a `plugin` that is not a script in a package version: {plugin!r}.")
    scene = raw["scene"].replace("\\", "/")
    try:
        path_in_vam = _under(vam_root, scene)
        if any(vam_root / own in path_in_vam.parents for own in EVAL_PATHS):
            raise ValueError(f"{scene} belongs to the eval, which deletes it")
        data = path_in_vam.read_bytes()
        doc = json.loads(data.decode("utf-8-sig"))
        people = [str(a.get("id")) for a in _rows(doc, "atoms") or [] if a.get("type") == "Person"]
        if len(people) != 1:
            raise ValueError(f"it has {len(people)} Person atoms, and the tasks need exactly one")
        if beside := _beside(doc, path_in_vam.parent):
            raise ValueError(
                f"the run loads a copy, which does not find the file beside it: {beside}"
            )
        files = {SCENE: data}
        picture = path_in_vam.with_suffix(".jpg")
        if picture.is_file():
            files[str(PurePosixPath(SCENE).with_suffix(".jpg"))] = picture.read_bytes()
    except (OSError, ValueError) as exc:
        raise bad(f"has a `scene` that cannot be used: {exc}.") from None
    return EvalConfig(vam_root, people[0], files, plugin)


def _beside(doc: Any, folder: Path) -> str | None:
    """A path in the scene that VaM resolves against the scene's own folder, or None. VaM writes a
    file in that folder as its bare name, and one in a folder below it as "./folder/name"."""
    names = {p.name.lower() for p in folder.iterdir() if p.is_file()}
    nodes = [doc]
    while nodes:
        node = nodes.pop()
        if isinstance(node, (dict, list)):
            nodes.extend(node.values() if isinstance(node, dict) else node)
        elif isinstance(node, str):
            path = node.replace("\\", "/")
            if path.startswith("./") or path.lower() in names:
                return node
    return None


def placeholders(config: EvalConfig) -> dict[str, str]:
    """What each {placeholder} in the task file stands for."""
    values = {
        "vam_root": str(config.vam_root),
        "scene": SCENE,
        "scene_name": PurePosixPath(SCENE).stem,
        "person": config.person,
    }
    if config.plugin is not None:
        found = _PLUGIN.fullmatch(config.plugin)
        assert found is not None  # load_config checked it
        values |= {"plugin": config.plugin, "plugin_name": found["name"]}
    return values


def fill(node: Any, values: Mapping[str, str]) -> Any:
    """`node` with every {placeholder} in its strings replaced; an unknown one is a KeyError."""
    if isinstance(node, str):
        return re.sub(r"\{(\w+)\}", lambda m: values[m[1]], node)
    if isinstance(node, list):
        return [fill(v, values) for v in node]
    if isinstance(node, dict):
        return {k: fill(v, values) for k, v in node.items()}
    return node


def prepare(tasks: list[dict[str, Any]], config: EvalConfig) -> list[dict[str, Any]]:
    """The tasks with their placeholders filled. A task that names a plugin keeps its raw text and
    gets a `skip` reason when none is configured."""
    values = placeholders(config)
    ready = []
    for task in tasks:
        if config.plugin is None and "{plugin" in json.dumps(task):
            ready.append({**task, "skip": f"needs a plugin: set `plugin` in {CONFIG.name}"})
        else:
            ready.append(fill(task, values))
    return ready


# ------------------------------------------------------------------------------------------ harness
class Harness:
    """An MCP client used by the HARNESS (setup and independent checks), not by the agent."""

    def __init__(self, session: Any) -> None:
        self.session = session

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        res = await self.session.call_tool(name, arguments)
        text = res.content[0].text if res.content and hasattr(res.content[0], "text") else ""
        try:
            data: Any = json.loads(text)
        except ValueError:
            data = text
        return bool(res.is_error), data

    async def reload_scene(self) -> None:
        # VaM keeps only the newest automatic checkpoints: one for each task would push out the
        # user's own.
        args: dict[str, Any] = {"path": SCENE, "timeout": 240, "autoCheckpoint": False}
        err, preview = await self.call("vam_core_load_scene", args)
        token = preview.get("commit_token", "") if isinstance(preview, dict) else ""
        err2, out = await self.call("vam_core_load_scene_commit", {**args, "commit_token": token})
        if err or err2:
            raise RuntimeError(f"scene reload failed: {preview!r} / {out!r}")

    async def release(self) -> None:
        await self.call("vam_lease", {"mode": "release"})


def _pos(data: Any) -> dict[str, float]:
    p = data.get("position", {}) if isinstance(data, dict) else {}
    return {k: float(p.get(k, math.nan)) for k in "xyz"}


def _rot_y(data: Any) -> float:
    r = data.get("rotation", {}) if isinstance(data, dict) else {}
    return float(r.get("y", math.nan))


def _rows(data: Any, key: str) -> list[dict[str, Any]] | None:
    """The objects in a reply's list `key`; None when the reply does not hold that list, so an
    unreadable reply is never taken for an empty one."""
    rows = data.get(key) if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else None


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(str(v))
    except ValueError:
        return default


def _under(root: Path, rel: str) -> Path:
    """A path in the VaM folder, refused when it is outside. Links are not followed for this: a
    Saves or AddonPackages folder that is a link to another drive is still VaM's."""
    p = Path(os.path.normpath(root / rel))
    if root not in p.parents:
        raise ValueError(f"{rel!r} is outside the VaM folder {root}")
    return p


async def _part_pos(h: Any, atom: str, name: str) -> dict[str, float]:
    """A BODY PART's world position (anatomy, not a control handle); NaNs when unreadable."""
    _, listing = await h.call("vam_core_list_body_parts", {"atom": atom, "keyword": name})
    for row in _rows(listing, "parts") or []:
        if row.get("name") == name:
            return _pos(row)
    return {k: math.nan for k in "xyz"}


async def _hip(h: Any, atom: str) -> float:
    return (await _part_pos(h, atom, "hip"))["y"]


async def _must(h: Any, name: str, arguments: dict[str, Any]) -> Any:
    """A setup or cleanup call that must work: a task staged wrong would measure the wrong thing."""
    err, out = await h.call(name, arguments)
    if err or (isinstance(out, dict) and out.get("error")):
        raise RuntimeError(f"{name} failed: {out!r}")
    return out


def leftovers(root: Path) -> list[str]:
    """The eval's own paths that exist."""
    return [own for own in EVAL_PATHS if os.path.lexists(root / own)]


def left_behind(root: Path) -> str | None:
    if left := leftovers(root):
        return (
            f"The eval's own paths exist in {root}: {', '.join(left)}. Check that nobody saved "
            "anything there, then delete them by hand before the next run."
        )
    return None


def clear(root: Path) -> None:
    """Delete the eval's own paths. One that cannot be deleted stays, for `leftovers` to name."""
    for own in leftovers(root):
        shutil.rmtree(root / own, ignore_errors=True)  # leaves a file or a link alone
        with contextlib.suppress(OSError):
            (root / own).unlink()


def _write_broken_scene(root: Path, c: dict[str, Any]) -> None:
    """A copy of a scene whose Person wears one more item, from a package that does not exist."""
    scene = json.loads(_under(root, c["from"]).read_text(encoding="utf-8-sig"))
    geometry = [
        storable
        for atom in scene.get("atoms", [])
        if atom.get("id") == c["atom"]
        for storable in atom.get("storables", [])
        if storable.get("id") == "geometry"
    ]
    if not geometry:
        raise RuntimeError(f"no atom {c['atom']!r} with a geometry storable in {c['from']}")
    geometry[0].setdefault("clothing", []).append({"id": c["item"], "enabled": "true"})
    out = _under(root, c["to"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(scene, indent=3), encoding="utf-8")


def _write_test_var(path: Path) -> None:
    """A minimal real `.var` (a ZIP with a `meta.json` naming its creator and package), named
    `Creator.Package.Version.var`: what an install accepts, holding no content."""
    creator, package, _version = path.name.removesuffix(".var").split(".")
    meta = {
        "licenseType": "CC BY",
        "creatorName": creator,
        "packageName": package,
        "description": "vam-mcp task eval test package (no content)",
        "contentList": [],
        "dependencies": {},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("meta.json", json.dumps(meta, indent=3))


def _camera_view(view: Any) -> list[float] | None:
    """The camera's position, without the menu's offset, and its direction; None when unreadable."""
    try:
        return [float(view[of][k]) for of in ("positionCanonical", "forward") for k in "xyz"]
    except (KeyError, TypeError, ValueError):
        return None


async def _revoke_trust(h: Any, script: str) -> None:
    """Revoke every approval whose script contains `script`. Approvals live in the user's real
    trust file, so a task names a script no other plugin has and never touches the user's own."""
    _, listing = await h.call("vam_trust_list", {})
    rows = _rows(listing, "approved")
    if rows is None:
        raise RuntimeError(
            f"could not read the trust list ({listing!r}). If {script} is still approved, revoke "
            "it: ask an agent to use vam_trust_plugin, or run `vam-mcp trust opt-out`"
        )
    for row in rows:
        if script in str(row.get("script")):
            args = {"mode": "revoke", "fingerprint": str(row.get("fingerprint"))}
            await _must(h, "vam_trust_plugin", args)


SETUP_KINDS = frozenset(
    {"add_box", "remember_rotation", "add_plugin", "remember_hip_y", "write_broken_scene", "call",
     "remember_time", "copy_into_vam", "write_test_var", "remember_camera", "revoke_trust"}
)  # fmt: skip


async def setup(h: Any, step: dict[str, Any], memo: dict[str, Any], vam_root: Path) -> None:
    if unknown := set(step) - SETUP_KINDS:
        raise ValueError(f"unknown setup kind(s) {sorted(unknown)}")
    if "add_box" in step:
        b = step["add_box"]
        position = {k: b[k] for k in "xyz"}
        await _must(h, "vam_core_add_atom", {"type": "Cube", "id": b["uid"], "position": position})
    if "remember_rotation" in step:
        _, t = await h.call("vam_core_get_transform", {"atom": step["remember_rotation"]})
        memo["rot_y"] = _rot_y(t)
    if "add_plugin" in step:
        args = {"mode": "add", "scope": "atom", **step["add_plugin"]}
        await _must(h, "vam_core_plugin", args)
    if "remember_hip_y" in step:
        y = await _hip(h, step["remember_hip_y"])
        if math.isnan(y):
            raise RuntimeError("setup could not read the hip's height")
        memo["hip_y"] = y
    if "call" in step:
        await _must(h, step["call"]["name"], step["call"]["arguments"])
    if "remember_time" in step:
        memo["t0"] = time.time()
    if "write_broken_scene" in step:
        _write_broken_scene(vam_root, step["write_broken_scene"])
    if "copy_into_vam" in step:
        c = step["copy_into_vam"]
        source = (ROOT / c["from"]).resolve()
        if ROOT not in source.parents or not source.is_file():
            raise ValueError(f"copy_into_vam: {c['from']!r} is not a file in this repository")
        target = _under(vam_root, c["to"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    if "write_test_var" in step:
        _write_test_var(_under(vam_root, step["write_test_var"]))
    if "revoke_trust" in step:
        # An approval left by a run that broke off would make the task pass before it starts.
        await _revoke_trust(h, step["revoke_trust"])
    if "remember_camera" in step:
        pos = _camera_view(await _must(h, "vam_core_camera", {"mode": "get"}))
        if pos is None:
            raise RuntimeError("setup could not read the camera")
        memo["camera"] = pos


CLEANUP_KINDS = frozenset({"call", "revoke_trust"})


async def cleanup(h: Any, step: dict[str, Any]) -> None:
    """Undo what a task left behind that neither the next scene reload nor `clear` does. An approval
    outlives the run: leave the user nothing that the eval granted."""
    if unknown := set(step) - CLEANUP_KINDS:
        raise ValueError(f"unknown cleanup kind(s) {sorted(unknown)}")
    await setup(h, step, {}, Path())


# ------------------------------------------------------------------------------------------ checks
#: Shorter labels ("OK", "On", "Reset") are no evidence that an answer read a panel.
MIN_LABEL_LEN = 6


async def _plugin(h: Any, c: dict[str, Any]) -> tuple[dict[str, Any] | None, Any]:
    """(the ONE plugin on atom c["atom"] loaded from c["plugin"], evidence). None when none or
    several match, because a check must not guess which one it means, or when the listing failed."""
    err, listing = await h.call("vam_core_list_plugins", {"scope": "atom", "atom": c["atom"]})
    rows = _rows(listing, "plugins")
    if err or rows is None:
        return None, {"list_plugins_failed": listing}
    found = [r for r in rows if r.get("url") == c["plugin"]]
    if len(found) != 1:
        return None, {"no_single_plugin_from": c["plugin"], "found": found}
    return found[0], found[0]


def _error_entries(lines: list[str]) -> list[str]:
    """VaM error-log ENTRIES: a stack-trace line belongs to the entry above it. Unity frames may
    or may not be indented, so a line that is indented OR starts with "at " is a frame."""
    entries: list[str] = []
    for line in lines:
        if entries and (line[:1].isspace() or line.startswith("at ")):
            entries[-1] += "\n" + line
        else:
            entries.append(line)
    return entries


#: How an answer says that the log is empty.
_NO_ERRORS = re.compile(r"(?:\bno\b|\bnot\b|n.t\b)[^.]*\berrors?\b|\bempty\b")


def _tokens(text: str) -> list[str]:
    return [t.rstrip(".") for t in re.findall(r"[A-Za-z][A-Za-z0-9_.]{3,}", text)]


def _says(name: str, text: str) -> bool:
    """`name` appears in `text` as whole words. Names under 3 characters never count."""
    name = name.strip().lower()
    if len(name) < 3:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", text.lower()) is not None


def _plain_name(display: str) -> str:
    """How a person says an item's name: 'Scarf_A' -> 'scarf', 'Belt 01' -> 'belt'."""
    words = re.sub(r"[_\-]+", " ", display).lower().split()
    while len(words) > 1 and (words[-1].isdigit() or len(words[-1]) == 1):
        words.pop()
    return " ".join(words)


async def verify(
    h: Any, check: dict[str, Any], run: dict[str, Any], memo: dict[str, Any], vam_root: Path
) -> tuple[bool, Any]:
    """One end-state check. Returns (passed, what was observed)."""
    ans = str(run.get("answer", "")).lower()
    if "answer_contains_any" in check:
        return any(_says(s, ans) for s in check["answer_contains_any"]), ans[:300]
    if "atom_exists" in check:
        c = check["atom_exists"]
        _, listing = await h.call("vam_core_list_atoms", {"keyword": c["uid"]})
        hit = [a for a in _rows(listing, "items") or [] if a.get("id") == c["uid"]]
        if not hit:
            return False, listing
        return hit[0].get("type") == c["type"] and c["y_min"] <= _pos(hit[0])["y"] <= c[
            "y_max"
        ], hit[0]
    if "atom_absent" in check:
        _, listing = await h.call("vam_core_list_atoms", {"keyword": check["atom_absent"]})
        items = _rows(listing, "items")
        if items is None:
            return False, listing
        ids = [a.get("id") for a in items]
        return check["atom_absent"] not in ids, ids
    if "hand_above_head" in check:
        c = check["hand_above_head"]
        above = []  # now, and still there a moment later
        for wait in (0, c["hold_s"]):
            await asyncio.sleep(wait)
            hand = await _part_pos(h, c["atom"], c["hand"])
            above.append(hand["y"] - (await _part_pos(h, c["atom"], "head"))["y"])
        return all(a > 0.05 for a in above), {"above_the_head": above}
    if "file_ok" in check:
        p = _under(vam_root, check["file_ok"])
        return p.is_file() and p.stat().st_size > 1000, str(p)
    if "param_eq" in check:
        c = check["param_eq"]
        where = {k: c[k] for k in ("atom", "storable", "param")}
        _, got = await h.call("vam_core_get_param", where)
        try:
            val = float(got["value"] if isinstance(got, dict) else got)
        except (KeyError, TypeError, ValueError):
            return False, got
        return abs(val - c["value"]) <= c["tol"], got
    if "clothing_count" in check:
        c = check["clothing_count"]
        _, worn = await h.call("vam_core_worn_items", {"atom": c["atom"], "kind": "clothing"})
        n = _int(worn.get("count"), -1) if isinstance(worn, dict) else -1
        return n == c["eq"], worn
    if "game_mode" in check:
        _, state = await h.call("vam_core_get_state", {})
        mode = state.get("gameMode") if isinstance(state, dict) else None
        return str(mode).lower() == check["game_mode"], state
    if "scene_loaded" in check:
        _, state = await h.call("vam_core_get_state", {})
        scene = str(state.get("scene", "")) if isinstance(state, dict) else ""
        want = PurePosixPath(check["scene_loaded"]).name.lower()
        return PurePosixPath(scene.replace("\\", "/")).name.lower() == want, state
    if "frozen" in check:
        _, state = await h.call("vam_core_get_state", {})
        frozen = str(state.get("frozen") if isinstance(state, dict) else None).lower()
        return frozen == ("true" if check["frozen"] else "false"), state
    if "transform_near" in check:
        c = check["transform_near"]
        _, t = await h.call("vam_core_get_transform", {"atom": c["atom"]})
        at = _pos(t)
        return math.dist(at.values(), [c[k] for k in "xyz"]) <= c["tol"], at
    if "morph_near" in check:
        c = check["morph_near"]
        # EVERY page: a common word matches hundreds of morphs. Bounded, in case a page repeats.
        vals: list[float] = []
        offset = 0
        for _ in range(50):
            args = {"atom": c["atom"], "keyword": c["filter"], "limit": 100, "offset": offset}
            _, found = await h.call("vam_core_find_morphs", args)
            vals += [float(r.get("value", 0)) for r in _rows(found, "morphs") or []]
            nxt = _int(found.get("nextOffset") if isinstance(found, dict) else None, -1)
            if nxt <= offset:
                break
            offset = nxt
        near = [v for v in vals if abs(v - c["value"]) <= c["tol"]]
        return bool(near), {"matched": len(vals), "near": near[:20]}
    if "rotation_turned" in check:
        c = check["rotation_turned"]
        _, t = await h.call("vam_core_get_transform", {"atom": c["atom"]})
        before = memo.get("rot_y", math.nan)
        delta = abs((_rot_y(t) - before + 180) % 360 - 180)
        return abs(delta - c["degrees"]) <= c["tol"], {"before": before, "after": _rot_y(t)}
    if "tool_succeeded" in check:
        c = check["tool_succeeded"]
        done = run.get("succeeded", [])
        # With a `mode`, a merged tool must have run in it: a "reload" is not an "add".
        return any(
            tool == c["name"] and ("mode" not in c or mode == c["mode"]) for tool, mode in done
        ), done
    if "answer_has_latest_error" in check:
        _, log = await h.call("vam_core_vam_log", {"which": "errors", "limit": 50})
        lines = log.get("errors") if isinstance(log, dict) else None
        if not isinstance(lines, list):
            return False, log  # unreadable is never "no errors"
        entries = _error_entries([str(x) for x in lines])
        if not entries:
            return _NO_ERRORS.search(ans) is not None, "the error log is empty"
        # The answer must carry most of the newest entry's distinctive words. Its first line: an
        # agent quotes the message, not the stack trace.
        words = _tokens(entries[-1].splitlines()[0])[:12]
        share = sum(w.lower() in ans for w in words) / max(len(words), 1)
        return share >= 0.5, {"latest": entries[-1][:300], "share": round(share, 2)}
    if "new_file_in" in check:
        t0 = memo.get("t0", math.inf)
        folder = _under(vam_root, check["new_file_in"])
        fresh = [f.name for f in folder.glob("*") if f.is_file() and f.stat().st_mtime > t0]
        return bool(fresh), fresh
    if "panel_open" in check or "panel_closed" in check:
        c = check.get("panel_open") or check["panel_closed"]
        plugin, why = await _plugin(h, c)
        if plugin is None:
            return False, why
        _, state = await h.call("vam_core_get_state", {})
        panels = _rows(state, "openPanels")
        if panels is None:
            return False, state
        shown = any(
            p.get("atom") == c["atom"] and p.get("storable") in (plugin.get("storables") or [])
            for p in panels
        )
        return shown == ("panel_open" in check), panels
    if "answer_mentions_widgets" in check:
        # The harness opens the panel ITSELF and reads its labels, so the check follows the
        # plugin as it changes instead of pinning today's wording.
        c = check["answer_mentions_widgets"]
        plugin, why = await _plugin(h, c)
        if plugin is None:
            return False, why
        storables = plugin.get("storables") or []
        if len(storables) != 1:
            return False, {"no_single_storable": storables}
        where = {"scope": "atom", "atom": c["atom"], "storable": storables[0]}
        err, opened = await h.call("vam_core_ui_panel", {"mode": "open", **where})
        _, tree = await h.call("vam_core_ui_tree", {**where, "limit": 200})
        await h.call("vam_core_ui_panel", {"mode": "close", "scope": "atom", "atom": c["atom"]})
        if err or (isinstance(opened, dict) and opened.get("error")):
            return False, {"could_not_open": opened}
        widgets = _rows(tree, "widgets")
        if widgets is None:
            return False, tree
        # A label the prompt handed to the agent is no evidence either.
        prompt = str(run.get("prompt", "")).lower()
        labels = {str(w.get("label", "")).strip() for w in widgets}
        labels = {lab for lab in labels if len(lab) >= MIN_LABEL_LEN and lab.lower() not in prompt}
        named = sorted(lab for lab in labels if lab.lower() in ans)
        return len(named) >= c["min"], {"named": named, "labels": len(labels)}
    if "file_exists" in check:
        p = _under(vam_root, check["file_exists"])
        return p.is_file() and p.stat().st_size > 0, str(p)
    if "json_has_atom" in check:
        c = check["json_has_atom"]
        try:
            doc = json.loads(_under(vam_root, c["file"]).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return False, repr(exc)
        ids = [a.get("id") for a in _rows(doc, "atoms") or []]
        return c["atom"] in ids, ids
    if "scene_unchanged" in check:
        path = vam_root / SCENE
        now = path.read_bytes() if path.is_file() else None
        return now is not None and now == memo.get("scene"), str(path)
    if "camera_on_part" in check:
        c = check["camera_on_part"]
        _, cam = await h.call("vam_core_camera", {"mode": "get"})
        part = await _part_pos(h, c["atom"], c["part"])
        eye = _pos(cam)
        fwd = cam.get("forward", {}) if isinstance(cam, dict) else {}
        f = [float(fwd.get(k, math.nan)) for k in "xyz"]
        to = [part[k] - eye[k] for k in "xyz"]
        dist, norm = math.hypot(*to), math.hypot(*f)
        dot = sum(a * b for a, b in zip(f, to, strict=True))
        cos = dot / (dist * norm) if dist and norm else math.nan
        angle = math.degrees(math.acos(max(-1.0, min(1.0, cos)))) if cos == cos else math.nan
        ok = abs(dist - c["dist"]) <= c["tol"] and angle <= c["max_angle"]
        return ok, {"distance": round(dist, 3), "angle_deg": round(angle, 1), "camera": eye}
    if "camera_unchanged" in check:
        was = memo.get("camera")
        _, view = await h.call("vam_core_camera", {"mode": "get"})
        is_now = _camera_view(view)
        if was is None or is_now is None:
            return False, {"before": was, "after": is_now}
        moved = math.dist(was, is_now)  # metres, and the direction's unit vector
        return moved <= check["camera_unchanged"]["tolerance"], {"moved": moved}
    if "hip_drop" in check:
        # Lower than before, not lying down, and still there a moment later.
        c = check["hip_drop"]
        after = await _hip(h, c["atom"])
        await asyncio.sleep(c["hold_s"])
        later = await _hip(h, c["atom"])
        drop = memo.get("hip_y", math.nan) - after
        ok = drop >= c["min"] and after >= c["min_y"] and abs(later - after) <= 0.05
        return ok, {"before": memo.get("hip_y"), "after": after, "later": later}
    if "worn_contains" in check or "answer_names_worn" in check:
        c = check.get("worn_contains") or check["answer_names_worn"]
        _, worn = await h.call("vam_core_worn_items", {"atom": c["atom"], "kind": "clothing"})
        items = _rows(worn, "items")
        if items is None:
            return False, worn
        if "worn_contains" in check:
            text = [f"{i.get('displayName', '')} {i.get('uid', '')}".lower() for i in items]
            return any(_says(w, t) for t in text for w in c["any"]), text
        names = [str(i["displayName"]) for i in items if i.get("displayName")]
        named = [n for n in names if _says(n, ans) or _says(_plain_name(n), ans)]
        return len(named) >= c["min"], {"named": named, "worn": names}
    if "plugin_loaded" in check:
        plugin, why = await _plugin(h, check["plugin_loaded"])
        return plugin is not None and _int(plugin.get("scriptControllers")) > 0, why
    if "answer_has_plugin_version" in check:
        plugin, why = await _plugin(h, check["answer_has_plugin_version"])
        if plugin is None:
            return False, why
        name, version = str(plugin["url"]).lower().split(":", 1)[0].split(".")[1:]
        # Said as a version: any other number, such as the 3 in "plugin#3", is no answer.
        said = rf"(?:\bversion\b(?:[^.;\n]*\bis\b)?|\bv|\b{re.escape(name)}\.)\W{{0,4}}{version}"
        return re.search(rf"{said}(?!\w|\.\d)", ans) is not None, version
    if "trust_approved" in check:
        _, listing = await h.call("vam_trust_list", {})
        approved = _rows(listing, "approved")
        if approved is None:
            return False, listing
        mine = [r for r in approved if check["trust_approved"] in str(r.get("script"))]
        return bool(mine), mine
    raise ValueError(f"unknown check {check!r}")


#: Checks that read the agent's answer or transcript: they cannot pass before it runs, and one
#: (answer_mentions_widgets) opens a panel, so the vacuity probe skips them.
RUN_CHECKS = frozenset(
    {"answer_contains_any", "answer_has_latest_error", "tool_succeeded",
     "answer_mentions_widgets", "answer_names_worn", "answer_has_plugin_version"}
)  # fmt: skip
VERIFY_KINDS = RUN_CHECKS | {
    "atom_exists", "atom_absent", "hand_above_head", "file_ok", "param_eq", "clothing_count",
    "game_mode", "scene_loaded", "frozen", "transform_near", "morph_near", "rotation_turned",
    "new_file_in", "panel_open", "panel_closed", "file_exists", "json_has_atom", "scene_unchanged",
    "camera_on_part", "camera_unchanged", "hip_drop", "worn_contains", "plugin_loaded",
    "trust_approved",
}  # fmt: skip


async def vacuous(h: Any, task: dict[str, Any], memo: dict[str, Any], vam_root: Path) -> bool:
    """Would the task PASS before the agent runs? Such a task proves nothing. One with any check
    that needs the run is never vacuous here: it cannot pass yet."""
    if any(set(c) & RUN_CHECKS for c in task["verify"]):
        return False
    for check in task["verify"]:
        ok, _ = await verify(h, check, {}, memo, vam_root)
        if not ok:
            return False
    return True


# -------------------------------------------------------------------------------------------- agent
def _result_text(content: Any) -> str:
    """A tool result's text: a plain string, or a list of {type: text} blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def parse_stream(lines: list[str]) -> dict[str, Any]:
    """Tool calls, tool errors, final answer and cost from `claude -p` stream-json output."""
    calls: dict[str, Call] = {}  # by tool_use id
    succeeded: list[Call] = []
    out: dict[str, Any] = {"answer": "", "cost_usd": None, "turns": None}
    errors = lease_refused = 0
    for ev in events(lines):
        # A system event can carry a STRING message (subtype "permission_denied").
        message = ev.get("message")
        content = (message.get("content") if isinstance(message, dict) else None) or []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                call = vam_call(block)
                if call is not None:
                    calls[str(block.get("id"))] = call
            elif block.get("type") == "tool_result":
                done = calls.get(str(block.get("tool_use_id")))
                if block.get("is_error"):
                    errors += 1
                    lease_refused += "lease_held" in _result_text(block.get("content"))
                elif done is not None:
                    succeeded.append(done)
        if ev.get("type") == "result":
            out["answer"] = str(ev.get("result", ""))
            out["cost_usd"] = ev.get("total_cost_usd")
            out["turns"] = ev.get("num_turns")
    return {
        **out,
        "tools": [c.tool for c in calls.values()],
        "succeeded": [(c.tool, c.mode) for c in succeeded],
        "tool_errors": errors,
        "lease_refused": lease_refused,
    }


#: The settings that say which hub to use. The harness and the agents must use the same one.
HUB_ENV = (
    "VAM_MCP_CONFIG", "VAM_MCP_PORT", "VAM_MCP_STATE_DIR", "VAM_MCP_LEASE_FILE",
    "VAM_MCP_SELF_PROVISION",
)  # fmt: skip


def server_config(vam_root: Path, env: Mapping[str, str]) -> dict[str, Any]:
    """How the harness and the agent both start the MCP server, for the configured VaM."""
    hub = {k: env[k] for k in HUB_ENV if k in env}
    return {
        "command": sys.executable,
        "args": ["-m", "vam_mcp"],
        "env": {**hub, "VAM_MCP_VAM_ROOT": str(vam_root)},
    }


#: Nobody watches an agent, so it gets no tool that a person must approve, unless its task is about
#: that tool. The VaM is the user's: no agent starts or closes it. vam_invoke would reach both kinds
#: by name.
DENIED_TOOLS = CLIENT_GATED_TOOLS | {"vam_process", "vam_invoke"}


def command(claude: str, task: dict[str, Any], cfg: Path, budget: float) -> list[str]:
    denied = sorted(DENIED_TOOLS - set(task.get("allow", [])))
    return [
        claude, "-p", task["prompt"],
        "--model", MODEL,
        "--output-format", "stream-json", "--verbose",
        # No user settings, and of Claude Code's own tools only the one that loads the vam tools.
        "--setting-sources", "project",
        "--tools", "ToolSearch",
        "--strict-mcp-config", "--mcp-config", str(cfg),
        "--allowedTools", "mcp__vam",
        "--disallowedTools", *(f"mcp__vam__{name}" for name in denied),
        "--max-budget-usd", str(budget),
    ]  # fmt: skip


def run_agent(
    claude: str,
    task: dict[str, Any],
    vam_root: Path,
    transcript: Path,
    budget: float,
    timeout: float = 1200,
) -> dict[str, Any]:
    """One new agent on the task. A run that failed says so in `agent_error`, and what it printed
    until then is kept."""
    t0 = time.monotonic()
    # A stopped agent's server can hold the folder a moment longer.
    with tempfile.TemporaryDirectory(prefix="vam-eval-", ignore_cleanup_errors=True) as tmp:
        cfg = Path(tmp) / "mcp.json"
        server = server_config(vam_root, os.environ)
        cfg.write_text(json.dumps({"mcpServers": {"vam": server}}), encoding="utf-8")
        stdout, _, error = run_claude(command(claude, task, cfg, budget), Path(tmp), timeout)
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(stdout, encoding="utf-8")
    out = {**parse_stream(stdout.splitlines()), "seconds": round(time.monotonic() - t0, 1)}
    return {**out, "agent_error": error} if error else out


# --------------------------------------------------------------------------- the user's checkpoints
def report_copies(folder: Path, copies: Path) -> None:
    """Say where the copies are, and which checkpoints have gone from VaM's folder since."""
    print(f"Copies of your checkpoints: {copies}")
    if gone := sorted(p.name for p in copies.iterdir() if not (folder / p.name).exists()):
        print(f"Gone from VaM's folder since, and only here now: {', '.join(gone)}")


async def save_open_scene(h: Any, vam_root: Path, copies: Path) -> None:
    """Save what VaM has open as a checkpoint, and copy that one too."""
    saved = await _must(h, "vam_core_checkpoint", {"label": "before-task-eval"})
    path = str(saved.get("checkpoint", "")) if isinstance(saved, dict) else ""
    if not (vam_root / path).is_file() or saved.get("warning"):
        raise RuntimeError(f"VaM did not save all of the open scene: {saved!r}")
    print(f"What VaM had open is saved as the checkpoint {path}", flush=True)
    shutil.copy2(vam_root / path, copies)


# --------------------------------------------------------------------------------------------- runs
class LeaseLost(Exception):
    """This run may not have VaM to itself: the task gets no verdict, and the run stops."""


#: The agent's own lease can outlive its process for a moment (the hub unbinds its proxy a
#: little later), so a refused claim is retried before it is read as another session's.
CLAIM_TRIES = 3
CLAIM_PAUSE_S = 1.0


async def claim(h: Any) -> None:
    """Take the VaM lease, or keep it: test AND hold in one step, so no other session can slip in
    between. LeaseLost says who holds it."""
    got: Any = None
    for attempt in range(CLAIM_TRIES):
        if attempt:
            await asyncio.sleep(CLAIM_PAUSE_S)
        _, got = await h.call("vam_lease", {"mode": "acquire", "label": "task eval"})
        if isinstance(got, dict) and got.get("granted") is True:
            return
    raise LeaseLost(f"this run no longer has the VaM lease: {got!r:.300}")


async def _clear_own(h: Any, root: Path, row: dict[str, Any]) -> None:
    """Delete the eval's files if VaM is still this run's: another session can have saved there."""
    await claim(h)
    clear(root)
    del row["lease_lost"]


#: Runs one agent on a task and returns what parse_stream made of it.
Agent = Callable[[dict[str, Any]], dict[str, Any]]


async def run_task(
    h: Any, task: dict[str, Any], config: EvalConfig, agent: Agent
) -> dict[str, Any]:
    """One task: stage, probe for vacuity, run the agent, check the end state, clean up what was
    staged. A row keeps `lease_lost` unless the run still has VaM at the end."""
    root = config.vam_root
    memo: dict[str, Any] = {"scene": config.files.get(SCENE)}
    row: dict[str, Any] = {"id": task["id"], "prompt": task["prompt"], "passed": False}
    row["lease_lost"] = True
    staged = ours = False
    try:
        await claim(h)
        ours = True
        for rel, data in config.files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
        await h.reload_scene()
        staged = True
        for step in task.get("setup", []):
            await setup(h, step, memo, root)
        if await vacuous(h, task, memo, root):
            row["vacuous"] = True
            return row
        ours = False  # until the agent has ended and the lease is back
        await h.release()
        run = agent(task)
        row.update(run)
        if run.get("lease_refused"):
            raise LeaseLost(
                f"the agent was refused the VaM lease {run['lease_refused']} time(s): another "
                "session used VaM during its run"
            )
        await claim(h)
        ours = True
        checks = []
        for check in task["verify"]:
            ok, seen = await verify(h, check, row, memo, root)
            checks.append({"check": check, "passed": ok, "observed": seen})
        row["checks"] = checks
        row["passed"] = all(c["passed"] for c in checks)
    except Exception as exc:  # noqa: BLE001 -- a harness fault is a result, not a crash
        if isinstance(exc, LeaseLost) or "lease_held" in str(exc):
            row["not_run"], ours = str(exc), False
        else:
            row["harness_error"] = repr(exc)
    finally:
        # Also after a failure: a panel or an approval left behind must not stage the next task.
        # But what is in VaM now belongs to the session that took the lease.
        steps = [
            cleanup(h, step)
            for step in (task.get("cleanup", []) if staged else [])
            if ours or "call" not in step
        ]
        if ours:
            steps.append(_clear_own(h, root, row))
        for undo in (*steps, h.release()):
            try:
                await undo
            except Exception as exc:  # noqa: BLE001 -- recorded, never fatal
                row.setdefault("cleanup_errors", []).append(str(exc) or repr(exc))
        row["answer"] = str(row.get("answer", ""))[:600]
    return row


def _say(row: dict[str, Any]) -> None:
    if "not_run" in row:
        print(f"NOT RUN {row['id']}: {row['not_run']}", flush=True)
        return
    why = "".join(f" ({row[k]})" for k in ("agent_error", "harness_error") if k in row)
    print(f"{'PASS' if row['passed'] else 'FAIL'} {row['id']}{why}", flush=True)


async def run_all(
    h: Any,
    tasks: list[dict[str, Any]],
    config: EvalConfig,
    agent: Agent,
    rows: list[dict[str, Any]],
) -> None:
    """Every task in order, each result added to `rows`. Once another session can have VaM, STOP:
    the rest are recorded as not attempted, never as failures, and nothing waits for the lease."""
    lost = False
    for task in tasks:
        row = {"id": task["id"], "prompt": task["prompt"], "passed": False}
        if "skip" in task:
            row["not_run"] = task["skip"]
        elif lost:
            row["not_run"] = "not attempted: the run lost the VaM lease before this task"
        else:
            row = await run_task(h, task, config, agent)
            lost = "lease_lost" in row
        rows.append(row)
        _say(row)


# ------------------------------------------------------------------------------------------ summary
def summarize(rows: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Pass count over the tasks that RAN; the ones that did not are listed, not failed. A task
    without a row was not reached, because the run was interrupted."""
    ran = [r for r in rows if "not_run" not in r]
    done = {r["id"] for r in ran}
    return {
        "passed": sum(1 for r in ran if r["passed"]),
        "total": len(ran),
        "incomplete": len(rows) < len(tasks) or any("lease_lost" in r for r in rows),
        "not_run": [t["id"] for t in tasks if t["id"] not in done],
        "cleanup_errors": [f"{r['id']}: {e}" for r in rows for e in r.get("cleanup_errors", [])],
        "results": rows,
    }


def suffix(*, partial: bool, incomplete: bool) -> str:
    """A halted run must never be read as a whole one: its file name says so."""
    return "-incomplete" if incomplete else ("-partial" if partial else "")


async def preflight(h: Any, config: EvalConfig) -> str | None:
    """Why this run cannot start, or None. The files come first: nothing is asked of VaM then."""
    if left := left_behind(config.vam_root):
        return left
    _, health = await h.call("vam_health", {})
    if not (isinstance(health, dict) and health.get("vam_connected") is True):
        return (
            f"The eval needs a VaM that is open and connected. Start VaM first. ({health!r:.600})"
        )
    lease = health.get("lease")
    folder = Path(str(lease.get("path") if isinstance(lease, dict) else "")).parent
    if folder.name == LEASE_DIR and folder.parent.resolve() != config.vam_root:
        return f"The running hub is for the VaM in {folder.parent}, not for {config.vam_root}."
    return None


def write_summary(
    rows: list[dict[str, Any]], tasks: list[dict[str, Any]], root: Path, out: Path, *,
    partial: bool,
) -> dict[str, Any]:  # fmt: skip
    result = {"model": MODEL, "commit": checkout_version(), **summarize(rows, tasks)}
    if left := left_behind(root):
        result["cleanup_errors"].append(left)
    name = out.name + suffix(partial=partial, incomplete=result["incomplete"])
    summary = out.with_name(f"{name}.json")
    summary.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    skipped = f", {len(result['not_run'])} not run" if result["not_run"] else ""
    print(f"{result['passed']}/{result['total']} passed{skipped}; summary: {summary}")
    for problem in result["cleanup_errors"]:
        print(f"NOT CLEANED UP {problem}")
    if result["incomplete"]:
        print("INCOMPLETE: the run stopped early (see not_run).")
    return result


async def evaluate(
    h: Any, tasks: list[dict[str, Any]], config: EvalConfig, agent: Agent, out: Path, *,
    partial: bool,
) -> int:  # fmt: skip
    """Check that the run can start, run the tasks, and write the summary, also when interrupted.
    `out` is the summary's path without its suffix. Returns the exit code."""
    if problem := await preflight(h, config):
        print(problem, file=sys.stderr)
        return 2
    # Saving a checkpoint makes VaM delete the oldest, so the copies come before the first one. The
    # run itself changes nothing in VaM's folder, and it never deletes a copy.
    folder, copies = config.vam_root / CHECKPOINTS, out.with_name(f"{out.name}-checkpoints")
    copies.mkdir(parents=True)  # an error when it exists: it would be another run's
    rows: list[dict[str, Any]] = []
    try:
        for path in folder.glob("*.json"):
            shutil.copy2(path, copies)
        await save_open_scene(h, config.vam_root, copies)
    except (RuntimeError, OSError) as exc:
        print(f"The run did not start: {exc}", file=sys.stderr)
        return 2
    else:
        try:
            await run_all(h, tasks, config, agent, rows)
        finally:
            result = write_summary(rows, tasks, config.vam_root, out, partial=partial)
    finally:
        report_copies(folder, copies)
    if result["incomplete"]:
        return 2
    return int(result["cleanup_errors"] != [] or not 0 < result["passed"] == result["total"])


# --------------------------------------------------------------------------------------------- main
async def _main(args: argparse.Namespace, tasks: list[dict[str, Any]], config: EvalConfig) -> int:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    out = EVIDENCE / f"task-eval-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    transcripts = out.with_name(f"{out.name}-transcripts")

    def agent(task: dict[str, Any]) -> dict[str, Any]:
        path = transcripts / f"{task['id']}.jsonl"
        return run_agent(args.claude, task, config.vam_root, path, args.budget)

    params = StdioServerParameters(**server_config(config.vam_root, os.environ))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        return await evaluate(Harness(session), tasks, config, agent, out, partial=bool(args.only))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--claude", help="path to the Claude Code CLI (default: claude on PATH)")
    ap.add_argument("--only", nargs="+", metavar="ID", help="run only these tasks")
    ap.add_argument("--budget", type=float, default=2.0, help="USD cap per task (default 2)")
    args = ap.parse_args(argv)
    tasks = json.loads(TASKS.read_text(encoding="utf-8"))["tasks"]
    if unknown := set(args.only or []) - {t["id"] for t in tasks}:
        ap.error(f"no such task: {', '.join(sorted(unknown))}")
    try:
        config = load_config(CONFIG, os.environ)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    args.claude = find_claude(args.claude)
    if args.claude is None:
        print("claude CLI not found: pass --claude <path to claude.exe>", file=sys.stderr)
        return 2
    chosen = [t for t in tasks if not args.only or t["id"] in args.only]
    return asyncio.run(_main(args, prepare(chosen, config), config))


if __name__ == "__main__":
    raise SystemExit(main())
