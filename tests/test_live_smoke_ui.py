# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The ui family of live smoke checks.

The fake answers in shapes recorded from a live run
(tests/fixtures/smoke/live-shapes-ui-2026-11-16.json). The harness installs the repo's UI fixture
plugin (tests/fixtures/vam/VamMcpUiFixture.cs) into Custom/Scripts/vam_mcp_smoke_ui/ and hosts it on
the smoke Cube at ATOM scope (session-scope panels stay hidden on a profile with BrowserAssist). The
checks judge by an independent reader where there is one: the panel by get_state.openPanels, a click
or a set by get_param on the fixture's own params, the file dialog opening and closing by
get_state.fileBrowserOpen, a button press by the count its authored trigger bumps. ui_tree's rows,
the folder ui_file moved to and ui_scroll have only their own read-back; ui_scroll's must move
between, and agree across, three modes.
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

from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.tools.merges import dispatched, member_names

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("live_smoke_ui", ROOT / "scripts" / "live_smoke.py")
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_ui"] = smoke
_spec.loader.exec_module(smoke)

ATOM = "SmokeCube"
SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-ui-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
STORABLE = "plugin#0_VamMcpUiFixture.VamMcpUiFixture"
LABELS = ["Open Scene Browser", "TestText", "TestSlider", "TestToggle", "PingAction", "Close"]


class UiVaM:
    """One plugin panel on the smoke Cube, VaM's file dialog, and UIButton atoms."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.plugins: dict[str, dict[str, Any]] = {}
        self.panel_open = False
        self.values: dict[str, Any] = {
            "PingCount": 0.0,
            "TestToggle": False,
            "TestSlider": 0.25,
            "TestText": "TestText",
        }
        self.scroll = 1.0
        self.browser_open = False
        self.cancelled = False
        self.current_path = "Saves\\scene\\MeshedVR"
        self.atoms: set[str] = {ATOM}
        self.trigger: dict[str, Any] = {
            "startActions": [],
            "transitionActions": [],
            "endActions": [],
        }
        self.faults: set[str] = set()
        self.closed_once = False
        self.state_reads = 0
        self.sets = 0
        self.param_reads: dict[str, int] = {}
        self.file_states = 0
        self.committed = False
        self.calls: list[str] = []
        self.args: list[tuple[str, dict[str, Any]]] = []
        self.tokens = 0

    def ctx(self) -> dict[str, Any]:
        return {"vam_root": str(self.root), "atom": ATOM}

    def _storable(self) -> str:
        return next(
            (
                f"{u}_VamMcpUiFixture.VamMcpUiFixture"
                for u, p in self.plugins.items()
                if p["running"]
            ),
            "",
        )

    def _refs(self) -> dict[str, str]:
        return {label: f"ui_-{637000 + i}" for i, label in enumerate(LABELS)}

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        # The checks call vam_core_ui_panel with a mode; answer as the member.
        if name in member_names():  # a member's own name is refused, as the hub refuses it
            self.calls.append(name)
            return True, f"[not_found; not retriable] {unpublished_refusal(name)}"
        name, args = dispatched(name, args)
        self.calls.append(name)
        self.args.append((name, dict(args)))
        handler = getattr(self, "_" + name.removeprefix("vam_core_"), None)
        if handler is None:
            return True, f"unexpected {name}"
        result: tuple[bool, Any] = handler(args)
        return result

    # --- plugins and atoms ---------------------------------------------------------------------
    def _add_plugin(self, args: dict[str, Any]) -> tuple[bool, Any]:
        try:
            src = (self.root / args["url"]).read_text(encoding="utf-8")
        except OSError:
            return True, "[provider_error; not retriable] add_plugin: no such file"
        uid = f"plugin#{len(self.plugins)}"
        running = "class VamMcpUiFixture" in src
        self.plugins[uid] = {"url": args["url"], "running": running}
        if "panel_already_open" in self.faults:
            self.panel_open = True
        if "add_errs_but_creates" in self.faults:
            return True, "[provider_error; not retriable] add_plugin: no script controller appeared"
        return False, {"atom": ATOM, "url": args["url"], "uid": uid, "loaded": str(running).lower()}

    def _list_plugins(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args.get("scope") != "atom" or args.get("atom") != ATOM:
            return True, "[not_found; not retriable] list_plugins: no such atom"
        rows = [{"uid": u, "url": p["url"]} for u, p in self.plugins.items()]
        return False, {"atom": ATOM, "plugins": rows}

    def _remove_plugin(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if "remove_plugin_refused" in self.faults:
            return True, "[provider_error; not retriable] remove_plugin: refused"
        if args["uid"] not in self.plugins:
            return True, "[not_found; not retriable] remove_plugin: no plugin"
        del self.plugins[args["uid"]]
        self.panel_open = False
        return False, {"atom": ATOM, "uid": args["uid"], "removed": "true", "plugins": []}

    def _add_atom(self, args: dict[str, Any]) -> tuple[bool, Any]:
        self.atoms.add(args["id"])
        return False, {"created": args["id"], "type": args["type"]}

    def _remove_atom(self, args: dict[str, Any]) -> tuple[bool, Any]:
        self.tokens += 1
        return False, {"commit_token": f"t{self.tokens}"}

    def _remove_atom_commit(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if "remove_commit_refused" in self.faults:
            return True, "[stale_token; retriable] remove_atom_commit: the scene changed"
        self.committed = True
        if "remove_commit_silent" not in self.faults:
            self.atoms.discard(args["atom"])
        return False, {"removed": args["atom"]}

    def _list_atoms(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if "listing_blind_after_commit" in self.faults and self.committed:
            return True, "[not_connected; retriable] VaM is not connected"
        kw = str(args.get("keyword", ""))
        items = [{"id": a} for a in sorted(self.atoms) if kw in a]
        return False, {"items": items, "total": len(items)}

    # --- state and params ----------------------------------------------------------------------
    def _get_state(self, args: dict[str, Any]) -> tuple[bool, Any]:
        panels = []
        if self.panel_open and "state_blind" not in self.faults:
            panels = [{"scope": "atom", "atom": ATOM, "storable": self._storable()}]
        browser = self.browser_open and "state_hides_browser" not in self.faults
        reply = {
            "activeUI": "SelectedOptions" if self.panel_open else "None",
            "fileBrowserOpen": browser,
            "openPanels": panels,
        }
        self.state_reads += 1
        if "state_errs_first" in self.faults and self.state_reads == 1:
            return True, "[not_connected; retriable] VaM is not connected"
        if "state_lacks_browser_after_cancel" in self.faults and self.cancelled:
            del reply["fileBrowserOpen"]
        if "state_unreadable_after_close" in self.faults and self.closed_once:
            return True, "[not_connected; retriable] VaM is not connected"
        return "state_errs" in self.faults, reply

    def _get_param(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args.get("storable") != self._storable() or args["param"] not in self.values:
            return True, "[not_found; not retriable] no param"
        if (
            "toggle_unreadable_after_set" in self.faults
            and self.sets
            and args["param"] == "TestToggle"
        ):
            return True, "[not_connected; retriable] VaM is not connected"
        n = self.param_reads[args["param"]] = self.param_reads.get(args["param"], 0) + 1
        if "slider_unreadable_first" in self.faults and args["param"] == "TestSlider" and n == 1:
            return True, "[not_connected; retriable] VaM is not connected"
        v = self.values[args["param"]]
        return False, str(v).lower() if isinstance(v, bool) else str(v)

    def _storable_json(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args.get("atom") not in self.atoms or args.get("storable") != "Trigger":
            return True, "[not_found; not retriable] no storable"
        if args["mode"] == "restore":
            if "trigger_restore_noop" not in self.faults:
                self.trigger = copy.deepcopy(args["json"]["trigger"])
                for a in self.trigger.get("startActions", []):
                    a["name"] = "A_" + a.get("receiverTargetName", "")
            return "restore_errs_but_applies" in self.faults, {
                "storable": "Trigger",
                "complete": "true",
            }
        shown = copy.deepcopy(self.trigger)
        if "trigger_readback_wrong" in self.faults:
            shown["startActions"] = []
        reply = {"storable": "Trigger", "json": {"id": "Trigger", "trigger": shown}}
        return "trigger_read_errs" in self.faults, reply

    def _press_button(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args["atom"] not in self.atoms:
            return True, "[not_found; not retriable] no atom"
        if "press_noop" not in self.faults:
            for a in self.trigger.get("startActions", []):
                if (
                    a.get("receiverAtom") == ATOM
                    and a.get("receiver") == self._storable()
                    and a.get("receiverTargetName") == "PingAction"
                ):
                    self.values["PingCount"] += 1.0
        return False, copy.deepcopy(SHAPES["vam_core_press_button"]) | {"atom": args["atom"]}

    # --- the panel -----------------------------------------------------------------------------
    def _ui_activate(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if args.get("storable") != self._storable():
            return True, "[not_found; not retriable] ui_activate: no such plugin"
        if "activate_noop" not in self.faults:
            self.panel_open = True
        return False, copy.deepcopy(SHAPES["vam_core_ui_activate"])

    def _scoped(self, args: dict[str, Any]) -> bool:
        return (
            args.get("scope") == "atom"
            and args.get("atom") == ATOM
            and args.get("storable") == self._storable()
        )

    def _ui_close(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if not self._scoped(args):
            return True, "[bad_request; not retriable] ui_close: name the panel (scope)"
        self.closed_once = True
        if "close_noop" not in self.faults:
            self.panel_open = False
        return False, {"scope": "atom", "atom": ATOM, "closed": [args.get("storable")]}

    def _ui_tree(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if not self._scoped(args):
            return True, "[bad_request; not retriable] ui_tree: unscoped (the test names the panel)"
        if not self.panel_open or "tree_blind" in self.faults:
            return False, {"widgets": [], "total": "0"}
        rows = []
        for label, ref in self._refs().items():
            owner = (
                "plugin#9_Other.Other" if "tree_wrong_owner" in self.faults else self._storable()
            )
            row: dict[str, Any] = {
                "ref": ref,
                "label": label if label != "TestText" else str(self.values["TestText"]),
                "owner": {"scope": "atom", "atom": ATOM, "storable": owner},
                "prefer": {"storable": self._storable(), "confidence": "none"},
            }
            if label == "PingAction" and "tree_no_prefer" not in self.faults:
                row["prefer"] = {
                    "storable": self._storable(),
                    "action": "Other" if "prefer_wrong_action" in self.faults else "PingAction",
                    "confidence": "fuzzy" if "prefer_low_confidence" in self.faults else "exact",
                }
            rows.append(row)
        return False, {"widgets": rows, "total": str(len(rows))}

    def _label_of(self, ref: str) -> str | None:
        for label, r in self._refs().items():
            if r == ref:
                return label if label != "TestText" else str(self.values["TestText"])
        return None

    def _ui_click(self, args: dict[str, Any]) -> tuple[bool, Any]:
        label = self._label_of(args["ref"])
        if label is None or not self.panel_open:
            return True, "[not_found; not retriable] ui_click: no such widget"
        if label != args["label"] and "wrong_label_fires_but_refuses" in self.faults:
            self.values["PingCount"] += 1.0
            return True, "[stale_ref; retriable] ui_click: the widget's label changed"
        if label != args["label"] and "wrong_label_accepted_silently" in self.faults:
            return False, {"ref": args["ref"], "label": args["label"]}
        if label != args["label"] and "click_ignores_label" not in self.faults:
            return True, "[stale_ref; retriable] ui_click: the widget's label changed"
        if label == "PingAction" and "click_noop" not in self.faults:
            self.values["PingCount"] += 1.0
        if label == "Open Scene Browser" and "open_browser_noop" not in self.faults:
            self.browser_open = True
            self.panel_open = False
            if "browser_opens_at_target" in self.faults:
                self.current_path = "Saves\\scene"
        return False, {"ref": args["ref"], "label": args["label"], "observable": "true"}

    def _ui_set(self, args: dict[str, Any]) -> tuple[bool, Any]:
        self.sets += 1
        label = self._label_of(args["ref"])
        if label is None or label != args["label"]:
            return True, "[stale_ref; retriable] ui_set: the widget's label changed"
        param = "TestText" if args["ref"] == self._refs()["TestText"] else label
        if f"set_noop_{param}" not in self.faults:
            v = args["value"]
            if param == "TestToggle":
                v = str(v).lower() == "true"
            elif param == "TestSlider":
                v = float(v)
            self.values[param] = v
        return False, {"ref": args["ref"], "label": args["label"], "value": str(args["value"])}

    def _ui_scroll(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if not args.get("ref") and not self._scoped(args):
            return True, "[precondition_failed; not retriable] ui scroll: the panel is not open"
        if "scroll_noop" not in self.faults:
            if args.get("to") == "bottom" and "scroll_bottom_noop" not in self.faults:
                if not ("panel_bottom_noop" in self.faults and not args.get("ref")):
                    self.scroll = 0.0
            elif args.get("to") == "top" and "scroll_top_noop" not in self.faults:
                self.scroll = 1.0
            elif args.get("ref") and "scroll_ref_noop" not in self.faults:
                self.scroll = 0.5 if "ref_scroll_short" in self.faults else 0.99
        reply: dict[str, Any] = {
            "viewportFraction": "0.477670044",
            "scrollable": "true" if "not_scrollable" not in self.faults else "false",
            "position": str(self.scroll),
        }
        if args.get("ref"):
            # PingAction sits near the top: in view only when scrolled up there.
            seen = self.scroll >= 0.9
            if "widget_out_of_view" in self.faults:
                seen = False
            if "widget_always_in_view" in self.faults:
                seen = True
            if "ref_scroll_short" in self.faults and not args.get("to"):
                seen = True
            reply["widgetInView"] = str(seen).lower()
        return False, reply

    def _ui_file(self, args: dict[str, Any]) -> tuple[bool, Any]:
        if not self.browser_open:
            return True, "[precondition_failed; not retriable] ui_file: no file dialog is open"
        action = args["mode"]
        if action == "state":
            self.file_states += 1
            if "start_without_path" in self.faults and self.file_states == 1:
                return False, {"browser": "fileBrowserUI"}
            return False, {"browser": "fileBrowserUI", "currentPath": self.current_path}
        if action == "goto":
            if "file_goto_noop" not in self.faults:
                self.current_path = args["path"]
            return False, {
                "path": args["path"],
                "currentPath": self.current_path,
                "navigated": "true",
            }
        if action == "cancel":
            self.cancelled = True
            if "file_cancel_noop" not in self.faults:
                self.browser_open = False
            return False, {"cancelled": "true", "browserClosed": "true"}
        return True, f"unexpected ui_file {action}"


async def _no_sleep(_s: float) -> None:
    return None


def run_family(vam: UiVaM, ctx: dict[str, Any] | None = None) -> dict[str, bool]:
    results = asyncio.run(smoke.run_these(vam.call, ctx or vam.ctx(), smoke.UI_CHECKS))
    return {r["fn"]: r["passed"] for r in results}


def ui_dir(root: Path) -> Path:
    folder: Path = root / smoke.UI_DIR
    return folder


# --- the honest run ---------------------------------------------------------------------------


def test_every_ui_check_PASSES_and_leaves_nothing_behind(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    got = run_family(vam)
    assert all(got.values()), got
    assert vam.plugins == {}  # the fixture plugin is removed
    assert vam.atoms == {ATOM}  # the UIButton atom is removed
    assert not ui_dir(tmp_path).exists()  # and the fixture's folder deleted
    assert vam.browser_open is False and vam.panel_open is False


def test_the_family_runs_on_the_smoke_cube_before_it_is_removed() -> None:
    i = smoke.CHECKS.index(smoke.check_remove_atom)
    j = smoke.CHECKS.index(smoke.UI_CHECKS[0])
    assert j < i
    assert smoke.CHECKS[j : j + len(smoke.UI_CHECKS)] == smoke.UI_CHECKS


def test_the_installed_fixture_is_the_repo_file(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_ui_panel(vam.call, ctx))
    installed = (tmp_path / smoke.UI_URL).read_text(encoding="utf-8")
    assert installed == smoke.UI_SOURCE.read_text(encoding="utf-8")


def test_a_folder_holding_something_else_is_never_touched(tmp_path: Path) -> None:
    folder = ui_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / "Theirs.cs").write_text("THEIRS", encoding="utf-8")
    vam = UiVaM(tmp_path)
    got = run_family(vam)
    assert not any(got.values())
    assert (folder / "Theirs.cs").read_text(encoding="utf-8") == "THEIRS"
    assert "vam_core_add_plugin" not in vam.calls


def test_without_the_smoke_cube_nothing_is_added(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    got = run_family(vam, {**vam.ctx(), "atom": ""})
    assert not any(got.values())
    assert not {"vam_core_add_plugin", "vam_core_add_atom"} & set(vam.calls)
    assert not ui_dir(tmp_path).exists()


# --- each fault fails its check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("activate_noop", "check_ui_panel"),
        ("state_errs", "check_ui_panel"),
        ("panel_already_open", "check_ui_panel"),
        ("tree_wrong_owner", "check_ui_panel"),
        ("prefer_wrong_action", "check_ui_panel"),
        ("prefer_low_confidence", "check_ui_panel"),
        ("wrong_label_fires_but_refuses", "check_ui_click_set"),
        ("wrong_label_accepted_silently", "check_ui_click_set"),
        ("scroll_ref_noop", "check_ui_scroll"),
        ("scroll_bottom_noop", "check_ui_scroll"),
        ("scroll_top_noop", "check_ui_scroll"),
        ("state_hides_browser", "check_ui_file"),
        ("trigger_readback_wrong", "check_press_button"),
        ("state_blind", "check_ui_panel"),
        ("tree_blind", "check_ui_panel"),
        ("tree_no_prefer", "check_ui_panel"),
        ("close_noop", "check_ui_panel"),
        ("state_unreadable_after_close", "check_ui_panel"),
        ("state_errs_first", "check_ui_panel"),
        ("add_errs_but_creates", "check_ui_panel"),
        ("toggle_unreadable_after_set", "check_ui_click_set"),
        ("widget_always_in_view", "check_ui_scroll"),
        ("state_lacks_browser_after_cancel", "check_ui_file"),
        ("remove_commit_refused", "check_press_button"),
        ("remove_plugin_refused", "check_press_button"),
        ("slider_unreadable_first", "check_ui_click_set"),
        ("panel_bottom_noop", "check_ui_scroll"),
        ("ref_scroll_short", "check_ui_scroll"),
        ("start_without_path", "check_ui_file"),
        ("remove_commit_silent", "check_press_button"),
        ("restore_errs_but_applies", "check_press_button"),
        ("trigger_read_errs", "check_press_button"),
        ("listing_blind_after_commit", "check_press_button"),
        ("click_noop", "check_ui_click_set"),
        ("click_ignores_label", "check_ui_click_set"),
        ("set_noop_TestToggle", "check_ui_click_set"),
        ("set_noop_TestSlider", "check_ui_click_set"),
        ("set_noop_TestText", "check_ui_click_set"),
        ("scroll_noop", "check_ui_scroll"),
        ("not_scrollable", "check_ui_scroll"),
        ("widget_out_of_view", "check_ui_scroll"),
        ("open_browser_noop", "check_ui_file"),
        ("file_goto_noop", "check_ui_file"),
        ("file_cancel_noop", "check_ui_file"),
        ("press_noop", "check_press_button"),
        ("trigger_restore_noop", "check_press_button"),
    ],
)
def test_a_single_fault_FAILS_its_check(tmp_path: Path, fault: str, check: str) -> None:
    vam = UiVaM(tmp_path)
    vam.faults.add(fault)
    assert run_family(vam)[check] is False


#: Each tool and the checks that judge it: a reported error must FAIL every one of them.
USES = {
    "vam_core_add_plugin": ["check_ui_panel"],
    "vam_core_ui_activate": [
        "check_ui_panel",
        "check_ui_click_set",
        "check_ui_scroll",
        "check_ui_file",
    ],
    "vam_core_ui_tree": [
        "check_ui_panel",
        "check_ui_click_set",
        "check_ui_scroll",
        "check_ui_file",
    ],
    "vam_core_ui_close": ["check_ui_panel"],
    "vam_core_ui_click": ["check_ui_click_set", "check_ui_file"],
    "vam_core_ui_set": ["check_ui_click_set"],
    "vam_core_ui_scroll": ["check_ui_scroll"],
    "vam_core_ui_file": ["check_ui_file"],
    "vam_core_get_state": ["check_ui_panel", "check_ui_file"],
    "vam_core_get_param": ["check_ui_click_set", "check_press_button"],
    "vam_core_add_atom": ["check_press_button"],
    "vam_core_list_atoms": ["check_press_button"],
    "vam_core_storable_json": ["check_press_button"],
    "vam_core_press_button": ["check_press_button"],
    "vam_core_remove_atom": ["check_press_button"],
    "vam_core_remove_atom_commit": ["check_press_button"],
    "vam_core_remove_plugin": ["check_press_button"],
}


@pytest.mark.parametrize(
    ("tool", "check"), [(tool, check) for tool, checks in USES.items() for check in checks]
)
def test_a_tool_reporting_an_error_FAILS_each_check_that_uses_it(
    tmp_path: Path, tool: str, check: str
) -> None:
    vam = UiVaM(tmp_path)

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        return (True if dispatched(name, args)[0] == tool else err), data

    results = asyncio.run(smoke.run_these(erring, vam.ctx(), smoke.UI_CHECKS))
    assert {r["fn"]: r["passed"] for r in results}[check] is False, (tool, check)


# --- where the dialog opens, what is left behind, and unreadable values ---------------------------


def test_a_dialog_that_opens_at_the_goto_target_still_needs_the_goto_to_move_it(
    tmp_path: Path,
) -> None:
    # VaM opens the load dialog at the folder of the last scene loaded -- often Saves/scene. The
    # check must then navigate somewhere ELSE, and see the dialog move there.
    vam = UiVaM(tmp_path)
    vam.faults.add("browser_opens_at_target")
    assert run_family(vam)["check_ui_file"] is True
    gotos = [a["path"] for n, a in vam.args if n == "vam_core_ui_file" and a["mode"] == "goto"]
    assert gotos and gotos[0].replace("\\", "/").rstrip("/") != "Saves/scene"
    vam = UiVaM(tmp_path)
    vam.faults |= {"browser_opens_at_target", "file_goto_noop"}
    assert run_family(vam)["check_ui_file"] is False


def test_a_file_dialog_the_user_has_open_is_never_touched(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.browser_open = True
    got = run_family(vam)
    assert got["check_ui_file"] is False
    assert "vam_core_ui_file" not in vam.calls
    clicks = [a.get("label") for n, a in vam.args if n == "vam_core_ui_click"]
    assert "Open Scene Browser" not in clicks
    assert vam.browser_open is True  # the user's dialog is still up


def test_a_button_left_in_the_scene_is_a_FAIL_that_names_it(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.faults.add("remove_commit_refused")
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), smoke.UI_CHECKS))
    press = next(r for r in results if r["fn"] == "check_press_button")
    assert press["passed"] is False
    assert smoke.UI_BUTTON in json.dumps(press["after"])
    assert smoke.UI_BUTTON in vam.atoms  # really left (the fake refused), and reported


def test_a_plugin_left_on_the_cube_is_a_FAIL_that_names_it(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.faults.add("remove_plugin_refused")
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), smoke.UI_CHECKS))
    press = next(r for r in results if r["fn"] == "check_press_button")
    assert press["passed"] is False
    assert "plugin#0" in json.dumps(press["after"])


def test_a_button_from_an_earlier_run_is_named_not_called_unreadable(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.atoms.add(smoke.UI_BUTTON)
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), smoke.UI_CHECKS))
    press = next(r for r in results if r["fn"] == "check_press_button")
    assert press["passed"] is False
    assert "already in the scene" in json.dumps(press)
    assert "vam_core_add_atom" not in vam.calls
    assert smoke.UI_BUTTON in vam.atoms  # not ours: left alone


def test_a_failed_add_whose_entry_exists_is_still_removed(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.faults.add("add_errs_but_creates")
    got = run_family(vam)
    assert got["check_ui_panel"] is False
    assert vam.plugins == {}
    assert not ui_dir(tmp_path).exists()


def test_a_toggle_that_starts_on_is_turned_off(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.values["TestToggle"] = True
    assert run_family(vam)["check_ui_click_set"] is True
    assert vam.values["TestToggle"] is False


def test_an_unreadable_toggle_after_a_noop_set_FAILS(tmp_path: Path) -> None:
    # Started True, the set did nothing, the after-read failed: None must not read as False.
    vam = UiVaM(tmp_path)
    vam.values["TestToggle"] = True
    vam.faults |= {"set_noop_TestToggle", "toggle_unreadable_after_set"}
    assert run_family(vam)["check_ui_click_set"] is False


@pytest.mark.parametrize(
    ("param", "value"), [("TestSlider", 0.75), ("TestText", "vam_mcp smoke text")]
)
def test_a_value_already_at_its_target_cannot_prove_the_set(
    tmp_path: Path, param: str, value: Any
) -> None:
    vam = UiVaM(tmp_path)
    vam.values[param] = value
    vam.faults.add(f"set_noop_{param}")
    assert run_family(vam)["check_ui_click_set"] is False


def test_a_failed_panel_check_runs_none_of_the_panel_dependent_checks(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    vam.faults.add("close_noop")
    ctx = vam.ctx()
    results = asyncio.run(smoke.run_these(vam.call, ctx, smoke.UI_CHECKS))
    assert not any(r["passed"] for r in results)
    assert "ui_storable" not in ctx
    assert not {"vam_core_ui_click", "vam_core_ui_scroll", "vam_core_ui_file"} & set(vam.calls)
    assert vam.plugins == {} and not ui_dir(tmp_path).exists()


# --- put back -------------------------------------------------------------------------------------


def test_the_file_dialog_is_closed_even_when_a_read_raises(tmp_path: Path) -> None:
    vam = UiVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_ui_panel(vam.call, ctx))

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_ui_file" and args.get("mode") == "goto":
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_ui_file(flaky, ctx))
    assert vam.browser_open is False


@pytest.mark.parametrize("raising", ["vam_core_ui_tree", "vam_core_press_button"])
def test_the_plugin_button_and_folder_are_removed_even_after_a_check_raised(
    tmp_path: Path, raising: str
) -> None:
    vam = UiVaM(tmp_path)

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == raising:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    asyncio.run(smoke.run_these(flaky, vam.ctx(), smoke.UI_CHECKS))
    assert vam.plugins == {}
    assert vam.atoms == {ATOM}
    assert not ui_dir(tmp_path).exists()


def test_a_wrong_label_click_is_refused_and_fires_nothing(tmp_path: Path) -> None:
    # The negative inside the click check: a ref with someone else's label must not fire.
    vam = UiVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_ui_panel(vam.call, ctx))
    asyncio.run(smoke.check_ui_click_set(vam.call, ctx))
    clicks = [a for n, a in vam.args if n == "vam_core_ui_click"]
    assert any(a["label"] != "PingAction" for a in clicks)
    assert vam.values["PingCount"] == 1.0  # the honest click only
