# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam_mcp.bundle`: where the release bundle is, its version pointer, and how vam-mcp starts
itself again (update-channel spec 5 and 5.1)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from tests.bundle_rig import Rig, make_bundle, point
from vam_mcp.bundle import Bundle, find_bundle, read_current, self_command, set_current

SRC = Path(__file__).resolve().parents[1] / "src" / "vam_mcp"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return make_bundle(tmp_path / "VaM folder é", version="1.0.0")


@pytest.fixture
def bundle(rig: Rig) -> Bundle:
    found = find_bundle(str(rig.python))
    assert found is not None
    return found


def test_outside_a_bundle_the_command_is_unchanged(tmp_path: Path) -> None:
    exe = str(tmp_path / "python.exe")
    assert self_command(exe) == [exe, "-m", "vam_mcp"]


def test_in_a_bundle_every_spawn_goes_through_boot(bundle: Bundle) -> None:
    assert self_command(str(bundle.python)) == [str(bundle.python), str(bundle.boot)]


def test_a_bundle_is_found_from_its_python(rig: Rig, bundle: Bundle) -> None:
    assert bundle.root == rig.root
    assert bundle.vam_root == rig.vam_root
    assert bundle.python == rig.python
    assert bundle.boot == rig.boot


@pytest.mark.parametrize("missing", ["pth", "boot", "app", "folder name"])
def test_a_python_that_is_not_the_bundles_is_not_a_bundle(rig: Rig, missing: str) -> None:
    python = rig.python
    if missing == "pth":
        for pth in rig.python.parent.glob("*._pth"):
            pth.unlink()
    elif missing == "boot":
        rig.boot.unlink()
    elif missing == "app":
        rig.app.rmdir()
    else:
        renamed = rig.root.with_name("other")
        rig.root.rename(renamed)
        python = renamed / "python" / "python.exe"
    assert find_bundle(str(python)) is None
    assert self_command(str(python)) == [str(python), "-m", "vam_mcp"]


def test_the_default_is_this_process_interpreter(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> None:
    monkeypatch.setattr(sys, "executable", str(rig.python))
    found = find_bundle()
    assert found is not None and found.root == rig.root
    assert self_command() == [str(rig.python), str(rig.boot)]


def test_read_current_names_a_plain_version_only(rig: Rig, bundle: Bundle) -> None:
    assert read_current(bundle) == "1.0.0"
    for bad in ("v1.0", "1.0\nSYSTEM", "..\\x", "", 2, None):
        point(rig, bad)
        assert read_current(bundle) is None, bad
    rig.current.write_text("{", encoding="utf-8")
    assert read_current(bundle) is None
    rig.current.unlink()
    assert read_current(bundle) is None


def test_set_current_writes_the_pointer_boot_reads(rig: Rig, bundle: Bundle) -> None:
    set_current(bundle, "2.0.1")
    assert json.loads(rig.current.read_text(encoding="utf-8"))["version"] == "2.0.1"
    assert read_current(bundle) == "2.0.1"
    assert b"\r\n" not in rig.current.read_bytes()
    assert [p.name for p in rig.root.iterdir() if p.name.startswith("current.json.")] == []


@pytest.mark.parametrize("bad", ["v2", "2.0\n", "../2", "", "1.2.3.4.5"])
def test_set_current_refuses_what_is_not_a_plain_version(bundle: Bundle, bad: str) -> None:
    before = bundle.current.read_bytes()
    with pytest.raises(ValueError):
        set_current(bundle, bad)
    assert bundle.current.read_bytes() == before


def test_no_other_place_spawns_vam_mcp_by_module() -> None:
    """Spec 5.1: the daemon was spawned with `-m vam_mcp`, past boot.py, so a bundle's hub could
    not start. Every place vam-mcp starts itself goes through `self_command`."""
    by_module, by_interpreter = [], []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name == "bundle.py":
            continue
        if re.search(r"""["']-m["']\s*,\s*["']vam_mcp["']""", text):
            by_module.append(path.name)
        if "sys.executable" in text:
            by_interpreter.append(path.name)
    assert by_module == []
    assert by_interpreter == []


def test_the_spawners_use_self_command(monkeypatch: pytest.MonkeyPatch, bundle: Bundle) -> None:
    from vam_mcp import connect, shared_hub

    monkeypatch.setattr(sys, "executable", str(bundle.python))
    seen: list[list[str]] = []
    monkeypatch.setattr(
        shared_hub, "spawn_detached", lambda argv, env, log: seen.append(list(argv))
    )
    shared_hub.spawn_daemon({}, bundle.root / "hub.log")
    assert seen == [[str(bundle.python), str(bundle.boot), "hub", "serve"]]
    entry = connect.launch_entry("local", vam_root=None)
    assert entry["command"] == str(bundle.python) and entry["args"] == [str(bundle.boot)]


def test_configure_in_a_bundle_writes_the_entry_no_update_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bundle: Bundle
) -> None:
    """The bundle has no `vam-mcp` command (the build strips every .exe but Python's)."""
    from vam_mcp.cli import run_cli
    from vam_mcp.configure import SERVER_KEY

    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    cfg = tmp_path / "client.json"
    monkeypatch.setattr(sys, "executable", str(bundle.python))
    assert run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)]) == 0
    entry = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"][SERVER_KEY]
    assert (entry["command"], entry["args"]) == (str(bundle.python), [str(bundle.boot)])


def test_set_current_waits_out_a_reader_that_holds_the_pointer(bundle: Bundle) -> None:
    """boot.py reads current.json on every start (antivirus too); while a file is open, Windows
    refuses to replace it. A brief hold is waited out (review of the bundle PR, M4)."""
    import threading

    held = bundle.current.open("rb")
    timer = threading.Timer(0.2, held.close)
    timer.start()
    try:
        set_current(bundle, "2.0.0")
    finally:
        timer.cancel()
        held.close()
    assert read_current(bundle) == "2.0.0"


def test_set_current_gives_up_on_a_reader_that_never_lets_go(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import bundle as bundle_module

    monkeypatch.setattr(bundle_module, "REPLACE_RETRY_S", 0.2)
    before = bundle.current.read_bytes()
    with bundle.current.open("rb"), pytest.raises(PermissionError):
        set_current(bundle, "2.0.0")
    assert bundle.current.read_bytes() == before
    assert [p.name for p in bundle.root.iterdir() if p.name.startswith("current.json.")] == []
