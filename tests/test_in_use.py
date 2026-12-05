# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-076 option (b): every process a bundle starts records the version it runs from, and prune
never deletes a version a live process runs from.

A marker is `<bundle>/in-use/<version>/<pid>-<creation time>`. It counts only while that pid runs
AND was created at that time: a pid Windows reused for another process neither keeps a stale
marker alive nor kills a live one. Real processes here (a sleeping Python), not a fake table:
the creation time is Windows' own.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.bundle_rig import fake_app, make_bundle, point, real_app
from tests.test_plugin_update import dll
from tests.test_update_tool import Server, _app_zip, _bundle, _install, vam_root  # noqa: F401
from vam_mcp import bundle as bundle_module
from vam_mcp import update_apply
from vam_mcp.bundle import (
    IN_USE_DIR,
    UNKNOWN,
    Bundle,
    find_bundle,
    live_versions,
    mark_in_use,
    process_started,
    read_current,
    set_current,
)
from vam_mcp.procs import no_window_kwargs
from vam_mcp.update_apply import prune


def _sleeper() -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"], **no_window_kwargs()
    )


@pytest.fixture(autouse=True)
def _running_version_outside_the_rig(monkeypatch: pytest.MonkeyPatch) -> None:
    # prune() keeps the version THIS process runs; an apply refuses a release not newer than it. The
    # rigs use 1.0.0..5.0.0 as made-up versions, so the running one sits below all of them:
    # once the package itself was 1.0.0, prune kept 1.0.0 for a reason no test meant.
    monkeypatch.setattr("vam_mcp.__version__", "0.9.0")


@pytest.fixture
def live() -> Iterator[subprocess.Popen[bytes]]:
    """A live process standing in for a proxy or a daemon started from an older version."""
    proc = _sleeper()
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait(30)


@pytest.fixture
def rig_bundle(tmp_path: Path) -> Bundle:
    rig = make_bundle(tmp_path / "VaM", version="1.0.0")
    for version in ("1.0.0", "2.0.0", "3.0.0", "4.0.0", "5.0.0"):
        fake_app(rig, version)
    found = find_bundle(str(rig.python))
    assert found is not None
    return found


def _folders(bundle: Bundle) -> list[str]:
    return sorted(p.name for p in bundle.app.iterdir())


def _markers(bundle: Bundle, version: str) -> list[str]:
    folder = bundle.root / IN_USE_DIR / version
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# -- the process identity -------------------------------------------------------------------------


def test_a_running_process_has_a_creation_time_and_an_exited_one_has_none() -> None:
    proc = _sleeper()
    try:
        started = process_started(proc.pid)
        assert isinstance(started, int) and started > 0
        assert process_started(proc.pid) == started  # stable: it is the process's, not a clock
    finally:
        proc.kill()
        proc.wait(30)
    assert process_started(proc.pid) is None
    assert process_started(os.getpid()) not in (None, UNKNOWN)
    assert process_started(0) is None and process_started(-1) is None


class _NoOpen:
    """kernel32 whose OpenProcess always fails: the last error then decides."""

    @staticmethod
    def OpenProcess(*_a: object) -> int:  # noqa: N802 - Windows' name
        return 0


@pytest.mark.parametrize(
    ("error", "gone"),
    [(87, True), (5, False), (31, False), (6, False)],
    ids=["no-such-process", "access-denied", "device-error", "invalid-handle"],
)
def test_one_rule_for_every_process_check(
    monkeypatch: pytest.MonkeyPatch, error: int, gone: bool
) -> None:
    """#312 review, minor 1: `process_started` read every OpenProcess failure but access denied
    as "gone", the opposite of `pid_alive` ("only 87 is gone"). One helper now, one rule: only
    Windows saying no process has the pid is gone; anything else is "cannot tell"."""
    from vam_mcp import procs

    monkeypatch.setattr(procs, "_kernel32", lambda: _NoOpen)
    monkeypatch.setattr(procs, "_last_error", lambda: error)
    assert procs.pid_alive(0xFFFFFFF0) is (not gone)
    assert process_started(0xFFFFFFF0) == (None if gone else UNKNOWN)


# -- the marker -----------------------------------------------------------------------------------


def test_a_marker_names_the_pid_and_its_creation_time(rig_bundle: Bundle) -> None:
    marker = mark_in_use(rig_bundle, "2.0.0")
    assert marker is not None
    assert marker == rig_bundle.root / IN_USE_DIR / "2.0.0" / (
        f"{os.getpid()}-{process_started(os.getpid())}"
    )
    assert _markers(rig_bundle, "2.0.0") == [marker.name]  # no temporary file left beside it
    assert live_versions(rig_bundle) == {"2.0.0"}
    bundle_module.release_in_use(marker)
    assert not marker.exists() and live_versions(rig_bundle) == set()


def test_a_process_started_from_the_bundle_marks_its_version_and_clears_it_at_exit(
    tmp_path: Path,
) -> None:
    """The real entry: `python boot.py` runs `vam_mcp.__main__`, which writes the marker before
    the hub's own main runs; a clean exit removes it."""
    rig = make_bundle(tmp_path / "VaM")
    point(rig, "2.0.0")
    probe = (
        "    from vam_mcp.bundle import IN_USE_DIR, find_bundle\n"
        "    import os\n"
        "    print(sorted(os.listdir(find_bundle().root / IN_USE_DIR / '2.0.0')))\n"
        "    sys.exit(0)\n"
    )
    real_app(rig, "2.0.0", replace={"__main__.py": ("    sys.exit(main())\n", probe)})
    proc = subprocess.Popen(
        [str(rig.python), str(rig.boot)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(rig.vam_root.parent),
        **no_window_kwargs(),
    )
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    listed = out.decode().strip()
    assert listed.startswith(f"['{proc.pid}-") and listed.count(",") == 0, listed
    assert not (rig.root / IN_USE_DIR / "2.0.0").exists()  # removed at the clean exit


@pytest.mark.parametrize("through", ["module", "bundle"])
def test_the_running_version_is_found_through_a_junction(tmp_path: Path, through: str) -> None:
    """#312 review, minor 2: a bundle reached through a junction (or subst, or an 8.3 name) was
    compared by abspath, so the process silently wrote no marker. Both sides are resolved now."""
    import _winapi

    rig = make_bundle(tmp_path / "VaM", version="2.0.0")
    module = fake_app(rig, "2.0.0") / "vam_mcp" / "__init__.py"
    (tmp_path / "Elsewhere").mkdir()
    link = tmp_path / "Elsewhere" / "vam-mcp"
    _winapi.CreateJunction(str(rig.root), str(link))
    assert (link / "app" / "2.0.0" / "vam_mcp" / "__init__.py").is_file()  # the junction is real
    if through == "module":  # the process imported vam_mcp by the junction's path
        found = find_bundle(str(rig.python))
        module = link / "app" / "2.0.0" / "vam_mcp" / "__init__.py"
    else:  # the process's Python was started by the junction's path
        found = find_bundle(str(link / "python" / "python.exe"))
    assert found is not None
    assert bundle_module.running_version(found, module_file=str(module)) == "2.0.0"


# -- prune's four keep-rules ----------------------------------------------------------------------


def test_prune_keeps_current_previous_the_running_version_and_a_live_marker(
    rig_bundle: Bundle, live: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_current(rig_bundle, "5.0.0", previous="4.0.0")  # current, previous
    monkeypatch.setattr("vam_mcp.__version__", "3.0.0")  # this process's running version
    assert mark_in_use(rig_bundle, "2.0.0", pid=live.pid) is not None  # a live process's
    assert prune(rig_bundle, in_use=set()) == ["1.0.0"]
    assert _folders(rig_bundle) == ["2.0.0", "3.0.0", "4.0.0", "5.0.0"]


def test_a_live_marker_alone_keeps_its_version(
    rig_bundle: Bundle, live: subprocess.Popen[bytes]
) -> None:
    set_current(rig_bundle, "5.0.0", previous="4.0.0")
    mark_in_use(rig_bundle, "1.0.0", pid=live.pid)
    assert prune(rig_bundle, in_use=set()) == ["2.0.0", "3.0.0"]
    assert _markers(rig_bundle, "1.0.0") == [f"{live.pid}-{process_started(live.pid)}"]


def test_a_reused_pid_with_another_creation_time_keeps_nothing(
    rig_bundle: Bundle, live: subprocess.Popen[bytes]
) -> None:
    """The pid runs, but it is ANOTHER process than the one that wrote the marker (Windows
    reuses pids): the marker is stale, its version goes, and the marker is cleaned."""
    set_current(rig_bundle, "5.0.0", previous="4.0.0")
    started = process_started(live.pid)
    assert isinstance(started, int)
    folder = rig_bundle.root / IN_USE_DIR / "1.0.0"
    folder.mkdir(parents=True)
    (folder / f"{live.pid}-{started - 10_000_000}").write_text("{}", encoding="utf-8")
    assert "1.0.0" in prune(rig_bundle, in_use=set())
    assert not folder.exists()


def test_a_reused_pid_does_not_kill_a_live_marker(
    rig_bundle: Bundle, live: subprocess.Popen[bytes]
) -> None:
    """The same pid with two markers, one stale (an earlier process) and one live: the live one
    keeps the version, and only the stale one is cleaned."""
    set_current(rig_bundle, "5.0.0", previous="4.0.0")
    started = process_started(live.pid)
    assert isinstance(started, int)
    mark_in_use(rig_bundle, "1.0.0", pid=live.pid)
    stale = rig_bundle.root / IN_USE_DIR / "1.0.0" / f"{live.pid}-{started - 1}"
    stale.write_text("{}", encoding="utf-8")
    assert "1.0.0" not in prune(rig_bundle, in_use=set())
    assert _markers(rig_bundle, "1.0.0") == [f"{live.pid}-{started}"]


def test_a_dead_pids_marker_is_ignored_and_cleaned(rig_bundle: Bundle) -> None:
    set_current(rig_bundle, "5.0.0", previous="4.0.0")
    proc = _sleeper()
    marker = mark_in_use(rig_bundle, "1.0.0", pid=proc.pid)
    proc.kill()
    proc.wait(30)
    assert marker is not None and marker.exists()
    assert prune(rig_bundle, in_use=set()) == ["1.0.0", "2.0.0", "3.0.0"]
    assert not (rig_bundle.root / IN_USE_DIR / "1.0.0").exists()


def test_a_marker_windows_will_not_judge_keeps_its_version(
    rig_bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Access denied is not "gone": a version is never deleted on a guess."""
    set_current(rig_bundle, "5.0.0", previous="4.0.0")
    folder = rig_bundle.root / IN_USE_DIR / "1.0.0"
    folder.mkdir(parents=True)
    (folder / "4242-133000000000000000").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(bundle_module, "process_started", lambda _pid: UNKNOWN)
    assert prune(rig_bundle, in_use=set()) == ["2.0.0", "3.0.0"]
    assert _markers(rig_bundle, "1.0.0") == ["4242-133000000000000000"]


# -- the cases that made option (b) necessary -----------------------------------------------------


def _server(version: str) -> Server:
    return Server(
        tag=f"v{version}",
        files={
            f"vam-mcp-autoupdate-{version}.zip": _app_zip(version),
            "VamMcpBridge.dll": dll(version, salt=version.encode()),
        },
    )


def test_a_proxy_that_outlived_two_updates_keeps_its_version(
    tmp_path: Path,
    vam_root: Path,  # noqa: F811 - the fixture imported above
    live: subprocess.Popen[bytes],
) -> None:
    bundle = _bundle(vam_root)
    mark_in_use(bundle, "1.0.0", pid=live.pid)  # an AI app's proxy, started at 1.0.0
    update_apply.apply(_install(tmp_path, vam_root, _server("2.0.0")), "2.0.0")
    update_apply.apply(_install(tmp_path, vam_root, _server("3.0.0")), "3.0.0")
    assert read_current(bundle) == "3.0.0"
    assert _folders(bundle) == ["1.0.0", "2.0.0", "3.0.0"]  # 1.0.0 is neither current nor prev
    live.kill()
    live.wait(30)
    assert prune(bundle, in_use=set()) == ["1.0.0"]  # once it is gone, so is its version


def test_a_rollback_then_an_apply_keeps_the_daemons_version(
    tmp_path: Path,
    vam_root: Path,  # noqa: F811 - the fixture imported above
    live: subprocess.Popen[bytes],
) -> None:
    """The daemon restarted into 2.0.0; a rollback named 1.0.0 again, and 3.0.0 was applied
    before the busy daemon restarted: 2.0.0 is neither current nor previous, and still runs."""
    bundle = _bundle(vam_root)
    update_apply.apply(_install(tmp_path, vam_root, _server("2.0.0")), "2.0.0")
    mark_in_use(bundle, "2.0.0", pid=live.pid)  # the daemon, now running 2.0.0
    update_apply.rollback(_install(tmp_path, vam_root, _server("2.0.0")))
    assert read_current(bundle) == "1.0.0"
    update_apply.apply(_install(tmp_path, vam_root, _server("3.0.0")), "3.0.0")
    assert read_current(bundle) == "3.0.0"
    assert "2.0.0" in _folders(bundle)
