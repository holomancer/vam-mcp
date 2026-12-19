# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The misc family of live smoke checks.

The audio_info reply is the one recorded from a live run
(tests/fixtures/smoke/live-shapes-misc-2026-11-16.json). Each tool is judged by a reader other than
its own reply:
- vam_log by a unique line the smoke plugin writes to VaM's logs, which VaM's log FILE shows too;
- audio_info by a head-audio pitch set through set_param (nothing is ever played);
- command by get_state (selection, hidden atoms, the physics hold), list_atoms (a rename) and by
  EFFECT for set_parent (the child follows its parent's move, and stops following once cleared);
  exit_isolate_edit alone has only its own reply;
- add_light_rig by the rendered frame: a Cube parked where the scene's lights do not reach gets
  brighter, and falls back once the rig's own lights are switched off.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_misc", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_misc"] = smoke
_spec.loader.exec_module(smoke)

SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-misc-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
CUBE = "SmokeCube"
PERSON = "SmokePerson"
PLUGIN = "plugin#0_VamMcpSmoke.VamMcpSmokePlugin"
CUBE_AT = (2.5, 1.0, 2.0)
#: The rendered brightness of the parked Cube: lit by ambient light only, then with the rig.
AMBIENT = 0.187
LIT = 0.316


def _p(v: tuple[float, float, float]) -> dict[str, float]:
    return {"x": v[0], "y": v[1], "z": v[2]}


def _v(d: dict[str, Any]) -> tuple[float, float, float]:
    return (float(d["x"]), float(d["y"]), float(d["z"]))


class MiscVaM:
    """Atoms with positions and parents, selection, hidden atoms, the physics hold, a camera that
    sees a parked Cube, a light rig, a Person's head audio, and VaM's two logs plus its log file."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.atoms: dict[str, dict[str, Any]] = {
            CUBE: {"type": "Cube", "pos": CUBE_AT, "parent": ""},
            PERSON: {"type": "Person", "pos": (-2.0, 0.0, 1.0), "parent": ""},
            "UserLight": {"type": "InvisibleLight", "pos": (0.5, 1.3, -0.7), "parent": ""},
        }
        self.light_params: dict[str, dict[str, Any]] = {}
        # A non-default controller, so a put-back that drops the controller shows.
        self.selection = {"atom": PERSON, "controller": "headControl"}
        self.show_hidden = False
        self.frozen = False
        self.hold_reads = 0
        self.view: dict[str, Any] = {"pos": (0.0, 1.6, 3.0), "forward": (0.0, 0.0, -1.0)}
        self.home_view = copy.deepcopy(self.view)
        self.audio = {"pitch": 1.0, "volume": 1.0}
        # Asymmetric counts, so swapping afterMessageCount / afterErrorCount shows.
        self.messages: list[str] = ["older 1", "older 2", "older 3"]
        self.errors: list[str] = ["!> older error"]
        self.log_file = root / "logs" / "vam_mcp_launch.log"
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.log_file.write_text("startup\n", encoding="utf-8")
        self.plugin_text = ""
        self.faults: set[str] = set()
        self.calls: list[str] = []
        self.args: list[tuple[str, dict[str, Any]]] = []
        self.tokens: dict[str, str] = {}
        self.n: dict[str, int] = {}  # calls so far, by kind (for faults that hit one call only)
        self.parent_removed = False
        self.hidden_ids: set[str] = set()
        self.sleeps: list[float] = []
        self.light_on: dict[str, bool] = {}
        self.cube_probes = 0

    def _nth(self, kind: str) -> int:
        self.n[kind] = self.n.get(kind, 0) + 1
        return self.n[kind]

    def ctx(self) -> dict[str, Any]:
        async def no_sleep(s: float) -> None:
            self.sleeps.append(s)
            self.calls.append(f"sleep:{s}")

        return {
            "vam_root": str(self.root),
            "atom": CUBE,
            "person": PERSON,
            "plugin_storable": PLUGIN,
            "sleep": no_sleep,
            "log_files": [str(self.log_file)],
        }

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append(name)
        self.args.append((name, copy.deepcopy(args)))
        handler = getattr(self, "_" + name.removeprefix("vam_core_"), None)
        if handler is None:
            return True, f"unexpected {name}"
        result: tuple[bool, Any] = handler(args)
        return result

    # --- atoms ------------------------------------------------------------------------------------
    def _list_atoms(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if "listing_blind_after" in self.faults and self.parent_removed:
            return True, "[not_connected; retriable] VaM is not connected"
        kw = str(args.get("keyword", ""))
        items = [
            {"id": a, "type": d["type"], "position": _p(d["pos"]), "on": "true", "hidden": "false"}
            for a, d in sorted(self.atoms.items())
            if kw in a and a not in self.hidden_ids
        ]
        # The bridge returns ONE page (100, sorted by uid) unless asked for more.
        return False, {"items": items[:100], "total": len(items), "has_more": len(items) > 100}

    def _add_atom(self, args: dict[str, Any]) -> tuple[bool, Any]:
        uid = args["id"]
        adjusted = "parent_id_adjusted" in self.faults and uid == smoke.PARENT_CUBE
        if adjusted:
            uid += "#2"
        self.atoms[uid] = {"type": args["type"], "pos": _v(args["position"]), "parent": ""}
        return False, {
            "created": uid,
            "type": args["type"],
            "positioned": "true",
            "idWasAdjusted": str(adjusted).lower(),
        }

    def _remove_atom(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args["atom"] not in self.atoms:
            return True, "[not_found; not retriable] remove_atom: no atom"
        tok = f"t{len(self.tokens)}"
        self.tokens[tok] = args["atom"]
        return False, {"commit_token": tok}

    def _remove_atom_commit(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if self.tokens.pop(args["commit_token"], None) != args["atom"]:
            return True, "[bad_request; not retriable] wrong token"
        self.parent_removed = True
        silent = ("light_remove_noop" in self.faults and args["atom"].startswith("SmokeLight")) or (
            "parent_remove_silent" in self.faults and args["atom"] == smoke.PARENT_CUBE
        )
        if not silent:
            del self.atoms[args["atom"]]
        return False, {"removed": args["atom"]}

    def _set_transform(self, args: dict[str, Any]) -> tuple[bool, Any]:
        uid = args["atom"]
        new = _v(args["position"])
        if "cube_put_back_noop" in self.faults and uid == CUBE and new == CUBE_AT:
            return False, {"atom": uid, "achieved": _p(new), "held": True}
        old = self.atoms[uid]["pos"]
        delta = (new[0] - old[0], new[1] - old[1], new[2] - old[2])
        self.atoms[uid]["pos"] = new
        if "parent_noop" not in self.faults:
            for child in self.atoms.values():
                if child["parent"] == uid:
                    p = child["pos"]
                    d = delta
                    if "child_moves_sideways" in self.faults:
                        d = (delta[2], delta[1], delta[0])
                    if "child_moves_backwards" in self.faults:
                        d = (-delta[0], -delta[1], -delta[2])
                    child["pos"] = (p[0] + d[0], p[1] + d[1], p[2] + d[2])
        return False, {"atom": uid, "achieved": _p(new), "held": True}

    # --- state + command --------------------------------------------------------------------------
    def _get_state(self, args: dict[str, Any]) -> tuple[bool, Any]:
        frozen = self.frozen
        if self.hold_reads > 0:
            self.hold_reads -= 1
            frozen = True
        reply: dict[str, Any] = {
            "gameMode": "edit",
            "frozen": frozen,
            "autoSimulation": True,
            "showHiddenAtoms": self.show_hidden,
            "selection": dict(self.selection),
        }
        if "hidden_unreadable_after_flip" in self.faults and self.n.get("hidden", 0) == 1:
            del reply["showHiddenAtoms"]
        if "hidden_unreadable_at_end" in self.faults and self.n.get("hidden", 0) >= 2:
            del reply["showHiddenAtoms"]
        if "frozen_missing_after_hold" in self.faults and self.n.get("reset") and not frozen:
            del reply["frozen"]
        return False, reply

    def _command(self, args: dict[str, Any]) -> tuple[bool, Any]:
        cmd = args["command"]
        if cmd == "select":
            first = self._nth("select") == 1
            skip = ("select_noop_once" in self.faults and first) or (
                "selection_restore_noop" in self.faults and not first
            )
            if "select_noop" not in self.faults and not skip:
                self.selection = {
                    "atom": args["atom"],
                    "controller": args.get("controller") or "control",
                }
            return False, {"selection": dict(self.selection)}
        if cmd == "clear_selection":
            if "clear_noop" not in self.faults:
                self.selection = {"atom": "", "controller": ""}
            return False, {"selection": dict(self.selection)}
        if cmd == "rename_atom":
            old, new = args["atom"], args["name"]
            if old not in self.atoms:
                return True, "[not_found; not retriable] command rename_atom: no atom"
            k = self._nth("rename")
            adjusted = "rename_adjusted" in self.faults and k == 1
            if adjusted:
                new += "#2"
            if "rename_noop" not in self.faults:
                self.atoms[new] = self.atoms.pop(old)
                if ("rename_copies" in self.faults and k == 1) or (
                    "rename_back_copies" in self.faults and k == 2
                ):
                    self.atoms[old] = dict(self.atoms[new])
                if ("rename_hides" in self.faults and k == 1) or (
                    "rename_back_hides" in self.faults and k == 2
                ):
                    self.hidden_ids.add(new)
            if "rename_raises_after_apply" in self.faults and k == 1:
                raise RuntimeError("transport dropped after the rename applied")
            told = "Elsewhere" if "rename_reply_wrong" in self.faults else new
            return False, {"renamedFrom": old, "renamedTo": told, "adjusted": str(adjusted).lower()}
        if cmd == "set_parent":
            parent = args["parent"]
            if parent and parent not in self.atoms:
                if "missing_parent_accepted" in self.faults:
                    return False, {"atom": args["atom"], "parent": parent}
                return True, f"[not_found; not retriable] command set_parent: no atom '{parent}'"
            if parent or "unparent_noop" not in self.faults:
                self.atoms[args["atom"]]["parent"] = parent
            if parent and "parent_jumps" in self.faults:
                q = self.atoms[args["atom"]]["pos"]
                self.atoms[args["atom"]]["pos"] = (q[0] + 3.0, q[1] + 0.6, q[2] + 1.2)
            return False, {"atom": args["atom"], "parent": parent}
        if cmd == "show_hidden_atoms":
            back = self._nth("hidden") > 1
            if "hidden_noop" not in self.faults and not (
                "hidden_restore_noop" in self.faults and back
            ):
                self.show_hidden = bool(args["on"])
            return False, {"showHiddenAtoms": str(self.show_hidden).lower()}
        if cmd == "reset_physics":
            self._nth("reset")
            if "hold_noop" not in self.faults:
                self.hold_reads = 2  # a couple of reads see the hold, then it lets go
            if "hold_never_ends" in self.faults:
                self.hold_reads = 10_000
            verified = "false" if "reset_unverified" in self.faults else "true"
            return False, {"frames": str(args.get("frames", 30)), "verified": verified}
        if cmd == "exit_isolate_edit":
            return False, {
                "isolatedAtom": "SomeAtom" if "isolate_reports_atom" in self.faults else ""
            }
        return True, f"unexpected command {cmd}"

    # --- camera + light rig -----------------------------------------------------------------------
    def _camera(self, args: dict[str, Any]) -> tuple[bool, Any]:
        mode = args["mode"]
        if mode == "get":
            return False, {
                "position": _p(self.view["pos"]),
                "forward": _p(self.view["forward"]),
                "rotation": {"x": 0, "y": 0, "z": 0},
            }
        if mode == "place":
            pos, look = _v(args["position"]), _v(args["lookAt"])
            d = tuple(b - a for a, b in zip(pos, look, strict=True))
            n = sum(c * c for c in d) ** 0.5
            self.view = {"pos": pos, "forward": tuple(c / n for c in d)}
            return False, {"ok": "true", "placed": _p(pos), "mode": "place"}
        if mode == "reset":
            if "camera_reset_noop" not in self.faults:
                self.view = copy.deepcopy(self.home_view)
            return False, {"ok": "true"}
        return True, f"unexpected camera {mode}"

    def _lit(self) -> bool:
        ours = [a for a in self.atoms if a.startswith("SmokeLight")]
        if "lit_by_something_else" in self.faults:
            return bool(ours)  # bright whether or not THESE lights are on
        return any(self.light_on.get(a, True) for a in ours) and "rig_dark" not in self.faults

    def _pixel_probe(self, args: dict[str, Any]) -> tuple[bool, Any]:
        rows = []
        for pt in args["points"]:
            world = _v(pt["world"])
            cube = self.atoms.get(CUBE)
            on_cube = cube is not None and smoke._gap(world, cube["pos"]) < 0.05
            looking = smoke._gap(self.view["pos"], world) < 2.0
            lum = 0.0
            if on_cube and looking:
                lum = LIT if self._lit() else AMBIENT
            on_screen = "true"
            if on_cube and looking:
                self.cube_probes += 1
                if "dark_probe_offscreen" in self.faults and self.cube_probes == 1:
                    on_screen = "false"
            rows.append({"input": pt, "onScreen": on_screen, "luminance": str(lum)})
        return False, {"points": rows}

    def _add_light_rig(self, args: dict[str, Any]) -> tuple[bool, Any]:
        prefix = args.get("idPrefix", "McpLight")
        aim = _v(args["aim"])
        created = []
        for i, part in enumerate(("Key", "Fill", "Rim")):
            if ("rig_partial" in self.faults or "rig_two_lights" in self.faults) and part == "Rim":
                continue
            uid = prefix + part
            self.atoms[uid] = {
                "type": "Cube" if "rig_lights_wrong_type" in self.faults else "InvisibleLight",
                "pos": (aim[0] + i, aim[1] + 1, aim[2] + 1),
                "parent": "",
            }
            render = "Auto" if "rig_not_forcepixel" in self.faults else "ForcePixel"
            self.light_params[uid] = {"renderType": render, "intensity": 1.3}
            created.append(uid)
        if "rig_raises_after_adding" in self.faults:
            raise RuntimeError("transport dropped after the lights were added")
        complete = len(created) == 3 or "rig_two_lights" in self.faults
        failures = [] if complete else [{"light": "Rim", "stage": "add"}]
        if "rig_reports_failure" in self.faults:
            failures = [{"light": "Fill", "stage": "param:renderType"}]
        if "rig_says_incomplete" in self.faults:
            complete = False
        if "rig_reply_names_two" in self.faults:
            created = created[:2]  # three lights added, the reply names two
        return False, {
            "preset": "three_point",
            "created": created,
            "lightsRequested": 3,
            "failures": failures,
            "complete": complete,
            "colorApplied": True,
        }

    # --- params, audio, logs ----------------------------------------------------------------------
    def _get_param(self, args: dict[str, Any]) -> tuple[bool, Any]:
        atom, storable, param = args["atom"], args["storable"], args["param"]
        if storable == "Light" and atom in self.light_params:
            return False, self.light_params[atom][param]
        if atom == PERSON and storable == "HeadAudioSource" and param in self.audio:
            k = self._nth("audio_get")
            if "audio_readers_disagree" in self.faults and k == 1:
                return False, self.audio[param] + 0.5
            if "audio_get_param_stale" in self.faults and self.n.get("audio_set", 0):
                return False, 1.0
            return False, self.audio[param]
        if atom == CUBE and storable == PLUGIN and param == "smokeLogText":
            return False, self.plugin_text
        return True, "[not_found; not retriable] get_param: no param"

    def _set_param(self, args: dict[str, Any]) -> tuple[bool, Any]:
        atom, storable, param = args["atom"], args["storable"], args["param"]
        if atom == PERSON and storable == "HeadAudioSource" and param in self.audio:
            back = self._nth("audio_set") > 1
            if "audio_set_noop" not in self.faults and not (
                "audio_put_back_noop" in self.faults and back
            ):
                self.audio[param] = float(args["value"])
            return False, self.audio[param]
        if atom == CUBE and storable == PLUGIN and param == "smokeLogText":
            self.plugin_text = str(args["value"])
            return False, self.plugin_text
        if storable == "Light" and atom in self.light_params and param == "on":
            if "light_off_noop" not in self.faults:
                self.light_on[atom] = bool(args["value"])
            return False, self.light_on.get(atom, True)
        return True, "[not_found; not retriable] set_param: no param"

    def _audio_info(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args["atom"] != PERSON:
            return True, "[not_found; not retriable] audio_info: no atom"
        reply = copy.deepcopy(SHAPES["replies"]["vam_core_audio_info"][0]["reply"])
        reply["atom"] = PERSON
        src = reply["sources"][0]
        shown = 1.0 if "audio_info_stale" in self.faults else self.audio["pitch"]
        src["pitch"] = str(shown)
        src["volume"] = str(self.audio["volume"])
        k = self._nth("audio_info")
        if (
            "audio_playing" in self.faults
            or ("audio_playing_before" in self.faults and k == 1)
            or ("audio_playing_after" in self.faults and k == 2)
        ):
            src["playing"] = "true"
        if "source_without_playing" in self.faults:
            del src["playing"]
        return False, reply

    def _invoke_action(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args["atom"] != CUBE or args["storable"] != PLUGIN:
            return True, "[not_found; not retriable] invoke_action: no storable"
        text = self.plugin_text
        if args["action"] == "smokeLog" and "log_message_noop" not in self.faults:
            self.messages.append(text)
            if "file_misses_lines" not in self.faults:
                with self.log_file.open("a", encoding="utf-8") as f:
                    f.write(text + "\n")
        elif args["action"] == "smokeLogError" and "log_error_noop" not in self.faults:
            # Hidden: VaM logged SOMETHING (the count still rises), not the line.
            hidden = "log_errors_hidden" in self.faults
            self.errors.append("!> something else" if hidden else "!> " + text)
            if not {"file_misses_lines", "file_misses_error_line"} & self.faults:
                with self.log_file.open("a", encoding="utf-8") as f:
                    f.write(text + "\n")
        return False, {"invoked": "true", "action": args["action"]}

    def _vam_log(self, args: dict[str, Any]) -> tuple[bool, Any]:
        m_after = int(args.get("afterMessageCount", -1))
        e_after = int(args.get("afterErrorCount", -1))
        limit = int(args.get("limit", 50))
        msgs = self.messages if m_after < 0 else self.messages[m_after:]
        errs = self.errors if e_after < 0 else self.errors[e_after:]
        if "log_filter_ignored" in self.faults:
            msgs, errs = self.messages, self.errors
        if "log_hides_new" in self.faults:
            msgs = [m for m in msgs if not m.startswith("vam_mcp smoke log")]
        m_count, e_count = len(self.messages), len(self.errors)
        if "log_message_count_static" in self.faults:
            m_count = 1
        if "log_error_count_static" in self.faults:
            e_count = 1
        k = self._nth("vam_log")
        if "log_before_unreadable" in self.faults and k == 1:
            return False, {"errors": [], "messages": []}
        counts = {"errorCount": str(e_count), "messageCount": str(m_count)}
        if "log_message_count_missing" in self.faults and k > 1:
            del counts["messageCount"]
        if "log_error_count_missing" in self.faults and k > 1:
            del counts["errorCount"]
        return False, {
            **counts,
            "errors": errs[-limit:],
            "messages": msgs[-limit:],
            "truncated": "false",
        }


def run(vam: MiscVaM, fn: Any, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(fn(vam.call, ctx or vam.ctx()))
    return result


MISC = [
    "check_vam_log",
    "check_audio_info",
    "check_command_select",
    "check_command_parent",
    "check_add_light_rig",
]


# --- the honest run ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", MISC)
def test_each_misc_check_PASSES_on_an_honest_vam(tmp_path: Path, name: str) -> None:
    vam = MiscVaM(tmp_path)
    got = run(vam, getattr(smoke, name))
    assert got["passed"] is True, json.dumps(got)[:1500]


def test_the_misc_checks_put_everything_back(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    ctx = vam.ctx()
    for name in MISC:
        run(vam, getattr(smoke, name), ctx)
    assert set(vam.atoms) == {CUBE, PERSON, "UserLight"}  # no parent cube, no lights
    assert vam.atoms[CUBE]["pos"] == CUBE_AT and vam.atoms[CUBE]["parent"] == ""
    assert vam.selection == {"atom": PERSON, "controller": "headControl"}
    assert vam.show_hidden is False
    assert vam.view == vam.home_view
    assert vam.audio["pitch"] == 1.0


def test_the_checks_sit_where_their_subjects_exist() -> None:
    order = [fn.__name__ for fn in smoke.CHECKS]
    assert order.index("check_bindings") < order.index("check_vam_log")
    assert order.index("check_vam_log") < order.index("check_remove_plugin")
    assert order.index("check_audio_info") < order.index("check_remove_person")
    for name in ("check_command_select", "check_command_parent", "check_add_light_rig"):
        assert order.index(name) < order.index("check_remove_atom")
    assert smoke.PENDING == {}


def test_nothing_is_ever_played(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    run(vam, smoke.check_audio_info)
    sets = [a for n, a in vam.args if n == "vam_core_set_param"]
    assert sets and all(a["param"] == "pitch" for a in sets)
    assert "vam_core_invoke_action" not in vam.calls


# --- each fault fails its check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("log_message_noop", "check_vam_log"),
        ("log_error_noop", "check_vam_log"),
        ("log_filter_ignored", "check_vam_log"),
        ("log_hides_new", "check_vam_log"),
        ("file_misses_lines", "check_vam_log"),
        ("audio_set_noop", "check_audio_info"),
        ("audio_info_stale", "check_audio_info"),
        ("audio_playing", "check_audio_info"),
        ("select_noop", "check_command_select"),
        ("clear_noop", "check_command_select"),
        ("rename_noop", "check_command_select"),
        ("hidden_noop", "check_command_select"),
        ("parent_noop", "check_command_parent"),
        ("hold_noop", "check_command_parent"),
        ("hold_never_ends", "check_command_parent"),
        ("rig_dark", "check_add_light_rig"),
        ("rig_partial", "check_add_light_rig"),
        ("rig_not_forcepixel", "check_add_light_rig"),
        ("light_remove_noop", "check_add_light_rig"),
        ("camera_reset_noop", "check_add_light_rig"),
        ("log_before_unreadable", "check_vam_log"),
        ("log_errors_hidden", "check_vam_log"),
        ("log_message_count_static", "check_vam_log"),
        ("log_error_count_static", "check_vam_log"),
        ("log_message_count_missing", "check_vam_log"),
        ("log_error_count_missing", "check_vam_log"),
        ("hidden_unreadable_at_end", "check_command_select"),
        ("audio_get_param_stale", "check_audio_info"),
        ("audio_playing_before", "check_audio_info"),
        ("audio_playing_after", "check_audio_info"),
        ("audio_put_back_noop", "check_audio_info"),
        ("audio_readers_disagree", "check_audio_info"),
        ("select_noop_once", "check_command_select"),
        ("selection_restore_noop", "check_command_select"),
        ("rename_reply_wrong", "check_command_select"),
        ("rename_copies", "check_command_select"),
        ("rename_hides", "check_command_select"),
        ("rename_back_copies", "check_command_select"),
        ("rename_back_hides", "check_command_select"),
        ("hidden_restore_noop", "check_command_select"),
        ("unparent_noop", "check_command_parent"),
        ("missing_parent_accepted", "check_command_parent"),
        ("reset_unverified", "check_command_parent"),
        ("isolate_reports_atom", "check_command_parent"),
        ("listing_blind_after", "check_command_parent"),
        ("parent_remove_silent", "check_command_parent"),
        ("cube_put_back_noop", "check_command_parent"),
        ("child_moves_sideways", "check_command_parent"),
        ("rig_says_incomplete", "check_add_light_rig"),
        ("rig_reports_failure", "check_add_light_rig"),
        ("rig_two_lights", "check_add_light_rig"),
        ("rig_lights_wrong_type", "check_add_light_rig"),
        ("lit_by_something_else", "check_add_light_rig"),
        ("rig_reply_names_two", "check_add_light_rig"),
        ("light_off_noop", "check_add_light_rig"),
        ("dark_probe_offscreen", "check_add_light_rig"),
        ("parent_jumps", "check_command_parent"),
        ("parent_id_adjusted", "check_command_parent"),
        ("child_moves_backwards", "check_command_parent"),
        ("frozen_missing_after_hold", "check_command_parent"),
        ("rename_adjusted", "check_command_select"),
        ("source_without_playing", "check_audio_info"),
        ("file_misses_error_line", "check_vam_log"),
        ("listing_blind_after", "check_add_light_rig"),
        ("cube_put_back_noop", "check_add_light_rig"),
    ],
)
def test_a_single_fault_FAILS_its_check(tmp_path: Path, fault: str, check: str) -> None:
    vam = MiscVaM(tmp_path)
    vam.faults.add(fault)
    assert run(vam, getattr(smoke, check))["passed"] is False


USES = {
    "vam_core_vam_log": ["check_vam_log"],
    "vam_core_invoke_action": ["check_vam_log"],
    "vam_core_audio_info": ["check_audio_info"],
    "vam_core_command": ["check_command_select", "check_command_parent"],
    "vam_core_get_state": ["check_command_select", "check_command_parent"],
    "vam_core_list_atoms": ["check_command_select", "check_command_parent", "check_add_light_rig"],
    "vam_core_add_atom": ["check_command_parent"],
    "vam_core_set_transform": ["check_command_parent", "check_add_light_rig"],
    "vam_core_remove_atom": ["check_command_parent", "check_add_light_rig"],
    "vam_core_remove_atom_commit": ["check_command_parent", "check_add_light_rig"],
    "vam_core_add_light_rig": ["check_add_light_rig"],
    "vam_core_camera": ["check_add_light_rig"],
    "vam_core_pixel_probe": ["check_add_light_rig"],
    "vam_core_get_param": ["check_audio_info", "check_add_light_rig"],
    "vam_core_set_param": ["check_vam_log", "check_audio_info", "check_add_light_rig"],
}


@pytest.mark.parametrize(
    ("tool", "check"), [(tool, check) for tool, checks in USES.items() for check in checks]
)
def test_a_tool_reporting_an_error_FAILS_each_check_that_uses_it(
    tmp_path: Path, tool: str, check: str
) -> None:
    vam = MiscVaM(tmp_path)

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        return (True if name == tool else err), data

    got: dict[str, Any] = asyncio.run(getattr(smoke, check)(erring, vam.ctx()))
    assert got["passed"] is False, (tool, check)


# --- before-states and put-backs ------------------------------------------------------------------


def test_the_log_line_is_unique_to_the_run(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    run(vam, smoke.check_vam_log)
    first = vam.plugin_text
    run(vam, smoke.check_vam_log)
    assert first and vam.plugin_text and first != vam.plugin_text


def test_a_log_file_without_the_line_FAILS_and_names_the_files(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    got = run(vam, smoke.check_vam_log, {**vam.ctx(), "log_files": [str(tmp_path / "none.log")]})
    assert got["passed"] is False
    assert "none.log" in json.dumps(got)


def test_a_pitch_already_at_the_target_is_moved_elsewhere(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.audio["pitch"] = smoke.AUDIO_PITCH
    got = run(vam, smoke.check_audio_info)
    assert got["passed"] is True
    sets = [a["value"] for n, a in vam.args if n == "vam_core_set_param"]
    assert not smoke._same(sets[0], smoke.AUDIO_PITCH)
    assert vam.audio["pitch"] == smoke.AUDIO_PITCH  # put back


def test_the_pitch_is_put_back_even_when_a_read_raises(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    seen = {"n": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_audio_info":
            seen["n"] += 1
            if seen["n"] == 2:
                raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_audio_info(flaky, vam.ctx()))
    assert vam.audio["pitch"] == 1.0


def test_an_atom_named_like_the_rename_target_is_never_touched(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.atoms[smoke.RENAMED_CUBE] = {"type": "Cube", "pos": (9.0, 0.0, 9.0), "parent": ""}
    got = run(vam, smoke.check_command_select)
    assert got["passed"] is False
    assert not [a for n, a in vam.args if n == "vam_core_command" and a["command"] == "rename_atom"]


def test_the_cube_is_named_back_even_when_a_listing_raises(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    renamed = {"done": False}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_command" and args.get("command") == "rename_atom":
            renamed["done"] = True
        if name == "vam_core_list_atoms" and renamed["done"]:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_command_select(flaky, vam.ctx()))
    assert CUBE in vam.atoms and smoke.RENAMED_CUBE not in vam.atoms
    assert vam.selection == {"atom": PERSON, "controller": "headControl"}
    assert vam.show_hidden is False


def test_a_frozen_scene_cannot_show_the_hold(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.frozen = True
    got = run(vam, smoke.check_command_parent)
    assert got["passed"] is False
    holds = [a for n, a in vam.args if n == "vam_core_command" and a["command"] == "reset_physics"]
    assert holds == []  # not even tried: the hold could not show


def test_a_leftover_parent_cube_is_named(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.atoms[smoke.PARENT_CUBE] = {"type": "Cube", "pos": (9.0, 0.0, 9.0), "parent": ""}
    got = run(vam, smoke.check_command_parent)
    assert got["passed"] is False
    assert "already in the scene" in json.dumps(got)
    assert vam.atoms[smoke.PARENT_CUBE]["pos"] == (9.0, 0.0, 9.0)  # not ours: left alone


def test_the_parent_cube_goes_and_the_cube_comes_back_after_a_raise(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_set_transform" and args["atom"] == smoke.PARENT_CUBE:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_command_parent(flaky, vam.ctx()))
    assert smoke.PARENT_CUBE not in vam.atoms
    assert vam.atoms[CUBE]["parent"] == "" and vam.atoms[CUBE]["pos"] == CUBE_AT


def test_lights_from_an_earlier_run_are_named_not_reused(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.atoms[smoke.LIGHT_PREFIX + "Key"] = {
        "type": "InvisibleLight",
        "pos": (0, 0, 0),
        "parent": "",
    }
    got = run(vam, smoke.check_add_light_rig)
    assert got["passed"] is False
    assert "already in the scene" in json.dumps(got)
    assert "vam_core_add_light_rig" not in vam.calls


def test_the_lights_view_and_cube_are_put_back_after_a_raise(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    probes = {"n": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_pixel_probe":
            probes["n"] += 1
            if probes["n"] == 2:  # the first probe after the rig is up
                raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_add_light_rig(flaky, vam.ctx()))
    assert not [a for a in vam.atoms if a.startswith(smoke.LIGHT_PREFIX)]
    assert vam.view == vam.home_view
    assert vam.atoms[CUBE]["pos"] == CUBE_AT


def test_without_the_subjects_nothing_is_done(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    bare = {**vam.ctx(), "atom": "", "person": "", "plugin_storable": ""}
    for name in MISC:
        assert run(vam, getattr(smoke, name), bare)["passed"] is False
    assert not {
        "vam_core_command",
        "vam_core_add_light_rig",
        "vam_core_set_param",
        "vam_core_invoke_action",
    } & set(vam.calls)


def test_hidden_atoms_shown_at_the_start_are_read_not_assumed(tmp_path: Path) -> None:
    # Started ON, the flip's read-back unreadable: None must not read as the wanted OFF.
    vam = MiscVaM(tmp_path)
    vam.show_hidden = True
    assert run(vam, smoke.check_command_select)["passed"] is True
    vam = MiscVaM(tmp_path)
    vam.show_hidden = True
    vam.faults.add("hidden_unreadable_after_flip")
    assert run(vam, smoke.check_command_select)["passed"] is False


# --- big scenes, settling, and put-backs after a raise --------------------------------------------


@pytest.mark.parametrize(
    "name", ["check_command_select", "check_command_parent", "check_add_light_rig"]
)
def test_a_scene_bigger_than_one_listing_page_still_passes(tmp_path: Path, name: str) -> None:
    # list_atoms is paged (100, sorted by uid), and with --no-scene the run works in whatever scene
    # is open.
    vam = MiscVaM(tmp_path)
    for i in range(120):
        vam.atoms[f"A{i:03d}"] = {"type": "Cube", "pos": (float(i), 0.0, 9.0), "parent": ""}
    assert run(vam, getattr(smoke, name))["passed"] is True


def test_the_fixture_logs_without_opening_vams_hud() -> None:
    src = (ROOT / "tests" / "fixtures" / "vam" / "VamMcpSmokePlugin.cs").read_text(encoding="utf-8")
    assert "SuperController.LogError(_logText.val, true, false);" in src
    assert "SuperController.LogMessage(_logText.val, true, false);" in src


def test_the_child_settles_before_each_read_and_the_poll_waits(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    run(vam, smoke.check_command_parent)
    reads = [i for i, c in enumerate(vam.calls) if c == "vam_core_list_atoms"]
    settle = f"sleep:{smoke.PARENT_SETTLE_S}"
    # The start read follows the add at once (add-then-parent, as an agent does); each of the four
    # reads around the parent's moves comes right after a settle.
    assert vam.calls[reads[1] - 1] == "vam_core_add_atom"
    child_reads = reads[2:6]
    assert len(child_reads) == 4
    assert all(vam.calls[i - 1] == settle for i in child_reads)
    holds = [i for i, c in enumerate(vam.calls) if c == "vam_core_get_state"]
    assert any(vam.calls[i - 1] == "sleep:1.0" for i in holds), "the release poll must wait"


def test_the_default_log_files_are_vams_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vam = MiscVaM(tmp_path)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    ctx = {k: v for k, v in vam.ctx().items() if k != "log_files"}
    assert run(vam, smoke.check_vam_log, ctx)["passed"] is True  # found in <VaM>/logs/*.log
    files = smoke._vam_log_files(ctx)
    assert vam.log_file in files
    assert (
        files[-1]
        == tmp_path / "profile" / "AppData" / "LocalLow" / "MeshedVR" / "VaM" / "output_log.txt"
    )


def test_a_rename_that_raises_after_applying_is_put_back(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.faults.add("rename_raises_after_apply")
    with pytest.raises(RuntimeError):
        run(vam, smoke.check_command_select)
    assert CUBE in vam.atoms and smoke.RENAMED_CUBE not in vam.atoms


def test_an_adjusted_rename_is_renamed_back_from_the_name_vam_used(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.faults.add("rename_adjusted")
    assert run(vam, smoke.check_command_select)["passed"] is False
    assert CUBE in vam.atoms and not [a for a in vam.atoms if a.startswith(smoke.RENAMED_CUBE)]


def test_lights_added_by_a_rig_call_that_raised_are_removed(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.faults.add("rig_raises_after_adding")
    with pytest.raises(RuntimeError):
        run(vam, smoke.check_add_light_rig)
    assert not [a for a in vam.atoms if a.startswith(smoke.LIGHT_PREFIX)]
    assert vam.atoms[CUBE]["pos"] == CUBE_AT and vam.view == vam.home_view


def test_an_adjusted_parent_cube_is_still_removed(tmp_path: Path) -> None:
    vam = MiscVaM(tmp_path)
    vam.faults.add("parent_id_adjusted")
    assert run(vam, smoke.check_command_parent)["passed"] is False
    assert not [a for a in vam.atoms if a.startswith(smoke.PARENT_CUBE)]
