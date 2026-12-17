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


# --- Review round 2 of the 1.2.0 update wording: a command shown to a person runs where pasted --
# README and the setup screen send people to PowerShell, where a line that STARTS with a quoted
# path is a parse error ("Unexpected token") unless it starts with `&`, the call operator. cmd
# has no `&` call operator (it is the command separator there), so a path that needs no quotes
# is shown bare, and that line runs as-is in both.


def test_a_bundle_path_with_nothing_to_quote_is_shown_bare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp.bundle import command_line, readable_command

    rig = make_bundle(tmp_path / "VaM")
    assert re.fullmatch(r"[A-Za-z0-9_.:\\/-]+", str(rig.root)), "precondition: a bare path"
    monkeypatch.setattr(sys, "executable", str(rig.python))
    assert command_line("update", "--apply") == f"{rig.python} {rig.boot} update --apply"
    assert readable_command() == f"{rig.python} {rig.boot}"


def test_a_bundle_path_that_must_be_quoted_starts_with_the_call_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp.bundle import command_line, readable_command

    rig = make_bundle(tmp_path / "My Games" / "VaM")
    monkeypatch.setattr(sys, "executable", str(rig.python))
    assert command_line("update", "--apply") == f"& '{rig.python}' '{rig.boot}' update --apply"
    assert readable_command() == f"& '{rig.python}' '{rig.boot}'"


@pytest.mark.parametrize("folder", ["venv", "my venv"])
def test_this_pythons_own_command_follows_the_same_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    from vam_mcp.bundle import module_command_line

    exe = str(tmp_path / folder / "Scripts" / "python.exe")
    monkeypatch.setattr(sys, "executable", exe)
    shown = module_command_line("update", "--apply")
    if " " in folder:
        assert shown == f"& '{exe}' -m vam_mcp update --apply"
    else:
        assert shown == f"{exe} -m vam_mcp update --apply"


def _run_pasted(shell: str, line: str, folder: Path) -> str:
    """Paste ``line`` into Windows PowerShell 5.1 (a .ps1) or cmd (a .cmd): its stdout."""
    import subprocess

    if shell == "powershell":
        script = folder / "pasted.ps1"
        script.write_text(line + "\n", encoding="ascii")
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    else:
        script = folder / "pasted.cmd"
        script.write_text("@" + line + "\r\n", encoding="ascii")
        argv = ["cmd", "/d", "/c", str(script)]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, (shell, line, done.stdout, done.stderr)
    return done.stdout.strip()


@pytest.mark.parametrize(
    ("folder", "shells"),
    [
        ("bare", ["powershell", "cmd"]),
        ("has space", ["powershell"]),
        # Review round 3, M2: inside double quotes PowerShell would expand `$Home` (the user's
        # home folder) and run another file; single quotes keep it, and a `'` is doubled.
        ("Joe$Home O'Neil", ["powershell"]),
    ],
)
def test_the_shown_line_runs_when_pasted(tmp_path: Path, folder: str, shells: list[str]) -> None:
    # By effect (evidence rule 6): a real Python in each kind of folder, the line built by the
    # same rule as every command the hub shows, run by the real shells on this PC.
    from tests.bundle_rig import make_python
    from vam_mcp.bundle import shell_command

    python = make_python(tmp_path / folder / "python")
    line = shell_command([str(python)], '-c "print(41 + 1)"')
    assert line.startswith("& ") == (" " in folder)
    for shell in shells:
        assert _run_pasted(shell, line, tmp_path) == "42", shell


def test_a_quote_in_a_path_is_doubled_inside_single_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review round 3, M2: PowerShell expands `$` and the backtick inside double quotes; inside
    # single quotes nothing expands, and a `'` is written twice.
    from vam_mcp.bundle import module_command_line

    folder = tmp_path / "Joe$Home O'Neil"
    monkeypatch.setattr(sys, "executable", str(folder / "python.exe"))
    doubled = str(folder).replace("O'Neil", "O''Neil")
    assert module_command_line("doctor") == f"& '{doubled}\\python.exe' -m vam_mcp doctor"
