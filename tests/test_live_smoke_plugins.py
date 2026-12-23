# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The plugins family of live smoke checks.

The fake answers in shapes recorded from a live run
(tests/fixtures/smoke/live-shapes-plugins.json). The harness copies its own fixture
plugin (tests/fixtures/vam/VamMcpSmokePlugin.cs) into Custom/Scripts/vam_mcp_smoke/ and hosts it on
the smoke Cube. The fake COMPILES the file on disk: it reads the build number from the source, so a
reload is proven by a new param NAME appearing (and the old one going), and a source that does not
compile makes a reload fail as live.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.tools.merges import dispatched, member_names

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_plugins", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_plugins"] = smoke
_spec.loader.exec_module(smoke)

ATOM = "SmokeCube"
SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-plugins.json").read_text(encoding="utf-8")
)
STORABLE = "plugin#0_VamMcpSmoke.VamMcpSmokePlugin"


class PluginVaM:
    """One atom's plugin manager; a plugin is the file on disk, compiled on add and reload."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.plugins: dict[str, dict[str, Any]] = {}  # uid -> {url, build, running, count}
        self.faults: set[str] = set()
        self.removed: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.args: list[tuple[str, dict[str, Any]]] = []
        # VaM's two logs and its log file, for the vam_log check the plugin writes a line for.
        self.messages: list[str] = []
        self.errors: list[str] = []
        self.log_file = root / "logs" / "vam.log"

    def ctx(self) -> dict[str, Any]:
        return {"vam_root": str(self.root), "atom": ATOM, "log_files": [str(self.log_file)]}

    def _log(self, line: str) -> None:
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def _compile(self, url: str) -> int | None:
        """The build number the source declares, or None when it does not compile."""
        try:
            src = (self.root / url).read_text(encoding="utf-8")
        except OSError:
            return None
        m = re.search(r"const int Build = (\d+);", src)
        if "class VamMcpSmokePlugin" not in src or m is None:
            return None
        return int(m.group(1))

    def _row(self, uid: str) -> dict[str, Any]:
        p = self.plugins[uid]
        running = p["running"]
        if "list_says_not_running" in self.faults:
            running = False
        storables = [f"{uid}_VamMcpSmoke.VamMcpSmokePlugin"] if running else []
        if "list_drops_storable" in self.faults:
            storables = []
        controllers = "1" if running else "0"
        if "list_controllers_zero" in self.faults:
            controllers = "0"
        return {
            "uid": uid,
            "url": "Custom/Scripts/someone/else.cs" if "row_other_url" in self.faults else p["url"],
            "scriptControllers": controllers,
            "storables": storables,
        }

    def _listing(self) -> list[dict[str, Any]]:
        if "list_blind" in self.faults:
            return []
        rows = [self._row(u) for u in self.plugins]
        if "remove_lists_still" in self.faults and self.removed:
            rows += [dict(r) for r in self.removed]
        return rows

    def _storable_plugin(self, args: dict[str, Any]) -> dict[str, Any] | None:
        sid = args.get("storable", "")
        for uid, p in self.plugins.items():
            if sid == f"{uid}_VamMcpSmoke.VamMcpSmokePlugin" and p["running"]:
                return p
        return None

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        # The checks call vam_core_plugin with a mode; answer as the member.
        if name in member_names():  # a member's own name is refused, as the hub refuses it
            self.calls.append(name)
            return True, f"[not_found; not retriable] {unpublished_refusal(name)}"
        name, args = dispatched(name, args)
        self.calls.append(name)
        self.args.append((name, dict(args)))
        if args.get("atom", ATOM) != ATOM or args.get("scope", "atom") != "atom":
            return True, "[bad_request; not retriable] wrong host"
        if name == "vam_core_list_plugins":
            if "list_unreadable_after_remove" in self.faults and self.removed:
                return True, "[not_connected; retriable] VaM is not connected"
            return False, {"atom": ATOM, "plugins": self._listing()}
        if name == "vam_core_add_plugin":
            build = self._compile(args["url"])
            uid = f"plugin#{len(self.plugins)}"
            if "add_noop" in self.faults:
                return False, copy.deepcopy(SHAPES["vam_core_add_plugin"])
            if "add_errs_but_creates" in self.faults:
                self.plugins[uid] = {"url": args["url"], "build": build, "running": False}
                self.plugins[uid]["count"] = 0.0
                return True, (
                    "[provider_error; not retriable] add_plugin: entry was created but no script "
                    'controller appeared | details: {"uid": "' + uid + '"}'
                )
            self.plugins[uid] = {"url": args["url"], "build": build, "running": build is not None}
            self.plugins[uid]["count"] = 0.0
            if build is None:
                return True, "[provider_error; not retriable] add_plugin: no script controller"
            reply = copy.deepcopy(SHAPES["vam_core_add_plugin"])
            reply.update(uid=uid, url=args["url"], plugins=self._listing())
            return False, reply
        if name == "vam_core_reload_plugin":
            if "foreign_file_on_reload" in self.faults:
                (self.root / smoke.PLUGIN_DIR / "Theirs.cs").write_text("THEIRS", encoding="utf-8")
            p = self.plugins.get(args["uid"])
            if p is None:
                return True, "[not_found; not retriable] reload_plugin: no plugin"
            if "reload_noop" in self.faults:
                return False, copy.deepcopy(SHAPES["vam_core_reload_plugin"])
            build = self._compile(p["url"])
            if build is None and "broken_other_error" in self.faults:
                p["running"] = False
                return True, "[indeterminate; retriable] the bridge timed out"
            if build is None and "broken_keeps_running" in self.faults:
                return True, SHAPES["vam_core_reload_plugin#broken"]
            if build is None and "reload_says_ok_when_broken" not in self.faults:
                p["running"] = False
                return True, SHAPES["vam_core_reload_plugin#broken"]
            if build is not None:
                if "old_param_lingers" in self.faults:
                    p["old"] = p["build"]
                p.update(build=build, running=True, count=0.0)  # live: the count reset to 0
            reply = copy.deepcopy(SHAPES["vam_core_reload_plugin"])
            reply.update(uid=args["uid"], plugins=self._listing())
            if "reload_says_not_reloaded" in self.faults:
                reply["reloaded"] = "false"
            return False, reply
        if name == "vam_core_remove_plugin":
            if args["uid"] not in self.plugins:
                if "second_remove_ok" in self.faults:
                    return False, {"atom": ATOM, "uid": args["uid"], "removed": "true"}
                if "second_remove_other_error" in self.faults:
                    return True, "[indeterminate; retriable] the bridge timed out"
                return True, SHAPES["vam_core_remove_plugin#unknown"]
            if "remove_noop" not in self.faults:
                self.removed.append(self._row(args["uid"]))
                if "storable_lingers" in self.faults:
                    self.lingering = self.plugins[args["uid"]]
                del self.plugins[args["uid"]]
            return False, {"atom": ATOM, "uid": args["uid"], "removed": "true", "plugins": []}
        if name == "vam_core_get_param":
            if "auto_reload_on_write" in self.faults:
                for q in self.plugins.values():
                    b = self._compile(q["url"])
                    if b is not None and q["running"]:
                        q["build"] = b
            p = self._storable_plugin(args)
            pending = self._compile(p["url"]) if p is not None else None
            if p is not None and pending is not None and pending != p["build"]:
                # The file was rewritten but not reloaded yet.
                if "old_param_hidden_before_reload" in self.faults:
                    if args["param"] == f"smokeBuild{p['build']}":
                        return True, SHAPES["vam_core_get_param#missing"]
                if "new_param_visible_before_reload" in self.faults:
                    if args["param"] == f"smokeBuild{pending}":
                        return False, str(pending)
            if p is None and getattr(self, "lingering", None) is not None:
                p = self.lingering
            if p is None:
                return True, SHAPES["vam_core_get_param#noStorable"]
            if args["param"] == f"smokeBuild{p['build']}":
                wrong = {"build_value_wrong", f"build{p['build']}_value_wrong"} & self.faults
                return False, "999" if wrong else str(p["build"])
            if args["param"] == f"smokeBuild{p.get('old')}":
                return False, str(p.get("old"))
            if args["param"] == "smokeCount":
                return False, str(p["count"])
            return True, SHAPES["vam_core_get_param#missing"]
        if name == "vam_core_bindings":
            p = self._storable_plugin(args)
            commands = (
                [] if p is None or "bindings_blind" in self.faults else ["vam_mcp smoke bump"]
            )
            providers = [{"storable": args["storable"], "commands": commands}] if commands else []
            return False, {"atom": ATOM, "providers": providers, "probed": "1"}
        if name == "vam_core_invoke_binding":
            p = self._storable_plugin(args)
            if p is None or args["name"] != "vam_mcp smoke bump":
                return True, "[not_found; not retriable] invoke_binding: no such command"
            if "invoke_noop" not in self.faults:
                p["count"] += 2.0 if "invoke_bumps_twice" in self.faults else 1.0
            if "invoke_errs_but_runs" in self.faults:
                return True, "[internal; not retriable] invoke failed"
            reply = copy.deepcopy(SHAPES["vam_core_invoke_binding"])
            reply.update(storable=args["storable"])
            return False, reply
        if name == "vam_core_set_param":
            p = self._storable_plugin(args)
            if p is None or args["param"] != "smokeLogText":
                return True, SHAPES["vam_core_get_param#noStorable"]
            p["logText"] = str(args["value"])
            return False, p["logText"]
        if name == "vam_core_invoke_action":
            p = self._storable_plugin(args)
            if p is None:
                return True, SHAPES["vam_core_get_param#noStorable"]
            text = str(p.get("logText", ""))
            if args["action"] == "smokeLog":
                self.messages.append(text)
            else:
                self.errors.append("!> " + text)
            self._log(text)
            return False, {"invoked": "true"}
        if name == "vam_core_vam_log":
            m, e = int(args.get("afterMessageCount", 0)), int(args.get("afterErrorCount", 0))
            return False, {
                "messageCount": str(len(self.messages)),
                "errorCount": str(len(self.errors)),
                "messages": self.messages[m:],
                "errors": self.errors[e:],
            }
        return True, f"unexpected {name}"


def run_family(vam: PluginVaM, ctx: dict[str, Any] | None = None) -> dict[str, bool]:
    results = asyncio.run(smoke.run_these(vam.call, ctx or vam.ctx(), smoke.PLUGIN_CHECKS))
    return {r["fn"]: r["passed"] for r in results}


def plugin_dir(root: Path) -> Path:
    folder: Path = root / smoke.PLUGIN_DIR
    return folder


# --- the honest run ---------------------------------------------------------------------------


def test_every_plugin_check_PASSES_and_leaves_nothing_behind(tmp_path: Path) -> None:
    vam = PluginVaM(tmp_path)
    got = run_family(vam)
    assert all(got.values()), got
    assert vam.plugins == {}  # the plugin is removed
    assert not plugin_dir(tmp_path).exists()  # and its source folder deleted


def test_the_family_runs_on_the_smoke_cube_before_it_is_removed() -> None:
    i = smoke.CHECKS.index(smoke.check_remove_atom)
    j = smoke.CHECKS.index(smoke.PLUGIN_CHECKS[0])
    assert j < i
    assert smoke.CHECKS[j : j + len(smoke.PLUGIN_CHECKS)] == smoke.PLUGIN_CHECKS


def test_the_installed_source_is_the_repo_fixture_with_the_build_filled_in(tmp_path: Path) -> None:
    ctx = PluginVaM(tmp_path).ctx()
    assert smoke._write_plugin(ctx, 7)
    src = (tmp_path / smoke.PLUGIN_URL).read_text(encoding="utf-8")
    assert "const int Build = 7;" in src
    assert "const int Build = 0;" not in src
    # Only that line changed: the rest is the committed fixture, byte for byte.
    committed = smoke.PLUGIN_SOURCE.read_text(encoding="utf-8")
    assert src == committed.replace("const int Build = 0;", "const int Build = 7;")


def test_the_committed_fixture_is_valid_csharp_with_one_build_line() -> None:
    # scripts/build_plugin.py --check compiles tests/fixtures/vam/*.cs, so the committed file must
    # compile as it stands, with no placeholder token.
    src = smoke.PLUGIN_SOURCE.read_text(encoding="utf-8")
    assert src.count("const int Build = 0;") == 1
    assert "SMOKE_BUILD" not in src


def test_a_folder_holding_something_else_is_never_touched(tmp_path: Path) -> None:
    folder = plugin_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / "TheirPlugin.cs").write_text("THEIRS", encoding="utf-8")
    vam = PluginVaM(tmp_path)
    results = asyncio.run(smoke.run_these(vam.call, vam.ctx(), smoke.PLUGIN_CHECKS))
    assert not any(r["passed"] for r in results)
    assert "not this harness's" in results[0]["observer"]  # says why, not just "unreadable"
    assert (folder / "TheirPlugin.cs").read_text(encoding="utf-8") == "THEIRS"
    assert "vam_core_add_plugin" not in vam.calls


def test_our_file_beside_someone_elses_is_not_deleted_either(tmp_path: Path) -> None:
    # A folder holding anything but our file is not ours: nothing in it is touched.
    folder = plugin_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / "TheirPlugin.cs").write_text("THEIRS", encoding="utf-8")
    (folder / "VamMcpSmokePlugin.cs").write_text("OURS?", encoding="utf-8")
    run_family(PluginVaM(tmp_path))
    assert (folder / "VamMcpSmokePlugin.cs").read_text(encoding="utf-8") == "OURS?"


def test_a_leftover_copy_of_our_own_plugin_is_reused(tmp_path: Path) -> None:
    folder = plugin_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / "VamMcpSmokePlugin.cs").write_text("old build", encoding="utf-8")
    assert all(run_family(PluginVaM(tmp_path)).values())


def test_without_the_smoke_cube_nothing_is_added(tmp_path: Path) -> None:
    vam = PluginVaM(tmp_path)
    got = run_family(vam, {**vam.ctx(), "atom": ""})
    assert not any(got.values())
    assert not {"vam_core_add_plugin", "vam_core_reload_plugin"} & set(vam.calls)
    assert not plugin_dir(tmp_path).exists()


def test_a_plugin_already_loaded_from_our_url_is_not_a_before_state(tmp_path: Path) -> None:
    vam = PluginVaM(tmp_path)
    vam.plugins["plugin#0"] = {"url": smoke.PLUGIN_URL, "build": 1, "running": True, "count": 0.0}
    assert run_family(vam)["check_add_plugin"] is False
    assert "vam_core_add_plugin" not in vam.calls


# --- each fault fails its check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("add_noop", "check_add_plugin"),
        ("list_blind", "check_add_plugin"),
        ("list_says_not_running", "check_add_plugin"),
        ("list_controllers_zero", "check_add_plugin"),
        ("row_other_url", "check_add_plugin"),
        ("add_errs_but_creates", "check_add_plugin"),
        ("auto_reload_on_write", "check_reload_plugin"),
        ("old_param_hidden_before_reload", "check_reload_plugin"),
        ("new_param_visible_before_reload", "check_reload_plugin"),
        ("broken_keeps_running", "check_reload_plugin"),
        ("list_unreadable_after_remove", "check_remove_plugin"),
        ("list_drops_storable", "check_add_plugin"),
        ("build_value_wrong", "check_add_plugin"),
        ("build2_value_wrong", "check_reload_plugin"),
        ("build3_value_wrong", "check_reload_plugin"),
        ("invoke_bumps_twice", "check_bindings"),
        ("invoke_errs_but_runs", "check_bindings"),
        ("reload_says_not_reloaded", "check_reload_plugin"),
        ("old_param_lingers", "check_reload_plugin"),
        ("broken_other_error", "check_reload_plugin"),
        ("remove_lists_still", "check_remove_plugin"),
        ("storable_lingers", "check_remove_plugin"),
        ("second_remove_ok", "check_remove_plugin"),
        ("second_remove_other_error", "check_remove_plugin"),
        ("bindings_blind", "check_bindings"),
        ("invoke_noop", "check_bindings"),
        ("reload_noop", "check_reload_plugin"),
        ("reload_says_ok_when_broken", "check_reload_plugin"),
        ("remove_noop", "check_remove_plugin"),
        ("list_blind", "check_remove_plugin"),
    ],
)
def test_a_single_fault_FAILS_its_check(tmp_path: Path, fault: str, check: str) -> None:
    vam = PluginVaM(tmp_path)
    vam.faults.add(fault)
    assert run_family(vam)[check] is False


@pytest.mark.parametrize(
    "tool",
    [
        "vam_core_list_plugins",
        "vam_core_add_plugin",
        "vam_core_bindings",
        "vam_core_invoke_binding",
        "vam_core_reload_plugin",
        "vam_core_remove_plugin",
        "vam_core_get_param",
    ],
)
def test_a_tool_reporting_an_error_FAILS_a_check_that_uses_it(tmp_path: Path, tool: str) -> None:
    vam = PluginVaM(tmp_path)
    used = 0

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        nonlocal used
        err, data = await vam.call(name, args)
        hit = dispatched(name, args)[0] == tool
        used += hit
        return hit or err, data

    ctx = vam.ctx()
    failed = []
    for check in smoke.PLUGIN_CHECKS:
        used = 0
        [result] = asyncio.run(smoke.run_these(erring, ctx, [check]))
        if used:
            failed.append((check.__name__, not result["passed"]))
    if tool == "vam_core_get_param":
        # Reads the removed plugin's storable, and passes because that read fails.
        failed.remove(("check_remove_plugin", False))
    assert failed and all(bad for _name, bad in failed), failed


# --- put back -------------------------------------------------------------------------------------


def test_after_a_failed_reload_the_plugin_is_brought_back_running(tmp_path: Path) -> None:
    # The check breaks the source on purpose; a later good build must recompile and run again.
    vam = PluginVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_add_plugin(vam.call, ctx))
    result = asyncio.run(smoke.check_reload_plugin(vam.call, ctx))
    assert result["passed"] is True
    assert vam.plugins["plugin#0"]["running"] is True
    assert vam.plugins["plugin#0"]["build"] == 3


@pytest.mark.parametrize("raising", ["vam_core_bindings", "vam_core_reload_plugin"])
def test_the_plugin_and_its_folder_are_removed_even_after_a_check_raised(
    tmp_path: Path, raising: str
) -> None:
    vam = PluginVaM(tmp_path)

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if dispatched(name, args)[0] == raising:
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    results = asyncio.run(smoke.run_these(flaky, vam.ctx(), smoke.PLUGIN_CHECKS))
    assert results[-1]["passed"] is True  # the remove check still ran, and passed
    assert vam.plugins == {}
    assert not plugin_dir(tmp_path).exists()


def test_the_remove_check_cleans_up_even_when_add_failed(tmp_path: Path) -> None:
    vam = PluginVaM(tmp_path)
    vam.faults.add("list_blind")
    run_family(vam)
    assert not plugin_dir(tmp_path).exists()


def test_a_failed_add_that_left_an_entry_is_still_removed(tmp_path: Path) -> None:
    # Live, a failed add keeps the entry and names its uid only in the error.
    vam = PluginVaM(tmp_path)
    vam.faults.add("add_errs_but_creates")
    run_family(vam)
    assert vam.plugins == {}
    assert not plugin_dir(tmp_path).exists()


def test_a_foreign_file_appearing_mid_run_is_never_written_beside(tmp_path: Path) -> None:
    # The folder stops being ours; build 2 must not be written into it.
    vam = PluginVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_add_plugin(vam.call, ctx))
    foreign = plugin_dir(tmp_path) / "Theirs.cs"
    foreign.write_text("THEIRS", encoding="utf-8")
    ours_before = (tmp_path / smoke.PLUGIN_URL).read_text(encoding="utf-8")
    result = asyncio.run(smoke.check_reload_plugin(vam.call, ctx))
    assert result["passed"] is False
    assert foreign.read_text(encoding="utf-8") == "THEIRS"
    assert (tmp_path / smoke.PLUGIN_URL).read_text(encoding="utf-8") == ours_before


def test_the_broken_reload_waits_only_briefly(tmp_path: Path) -> None:
    # A broken source is reported once the wait for a running script ends, so a long wait is wasted.
    vam = PluginVaM(tmp_path)
    run_family(vam)
    timeouts = [float(a["timeout"]) for n, a in vam.args if n == "vam_core_reload_plugin"]
    assert len(timeouts) == 3
    assert timeouts[1] <= 3 < timeouts[0]


def test_a_missing_fixture_adds_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke, "PLUGIN_SOURCE", tmp_path / "no-such-fixture.cs")
    vam = PluginVaM(tmp_path)
    got = run_family(vam)
    assert got["check_add_plugin"] is False
    assert "vam_core_add_plugin" not in vam.calls


def test_a_foreign_file_appearing_during_a_reload_is_never_written_beside(tmp_path: Path) -> None:
    # Between the build-2 write and the broken write the folder stops being ours; the broken source
    # must not be written then either.
    vam = PluginVaM(tmp_path)
    vam.faults.add("foreign_file_on_reload")
    ctx = vam.ctx()
    asyncio.run(smoke.check_add_plugin(vam.call, ctx))
    asyncio.run(smoke.check_reload_plugin(vam.call, ctx))
    ours = (tmp_path / smoke.PLUGIN_URL).read_text(encoding="utf-8")
    assert ours != smoke.BROKEN_SOURCE
    assert (plugin_dir(tmp_path) / "Theirs.cs").read_text(encoding="utf-8") == "THEIRS"


def test_a_fixture_without_its_build_line_adds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "fixture.cs"
    src.write_text(
        smoke.PLUGIN_SOURCE.read_text(encoding="utf-8").replace(smoke.BUILD_LINE, ""),
        encoding="utf-8",
    )
    monkeypatch.setattr(smoke, "PLUGIN_SOURCE", src)
    vam = PluginVaM(tmp_path)
    assert run_family(vam)["check_add_plugin"] is False
    assert "vam_core_add_plugin" not in vam.calls
