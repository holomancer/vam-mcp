# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`bundle/boot.py`, run in a child process the way an AI app runs it, against a fake `app/` tree.

The child is the bundle's own Python (tests/bundle_rig.py: an embeddable-like interpreter with a
`._pth`), so `sys.path`, `site` and the user's site-packages behave as they do in the release.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.bundle_rig import Rig, fake_app, make_bundle


def _run(
    rig: Rig, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(rig.python), str(rig.boot), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd or rig.root),
        env=env,
        timeout=60,
    )


def _ran(result: subprocess.CompletedProcess[str]) -> tuple[str, str, str]:
    """(version, the vam_mcp file it ran, the arguments it got) from the stand-in's line."""
    assert result.returncode == 0, result.stderr
    line = result.stdout.strip().splitlines()[-1]
    word, version, rest = line.split(" ", 2)
    assert word == "ran"
    file, args = rest.split(" ", 1)
    return version, file, args


def test_the_named_version_runs(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path, version="1.0.0")
    fake_app(rig, "1.0.0")
    fake_app(rig, "2.0.0")
    version, file, args = _ran(_run(rig, "hub", "serve"))
    assert version == "1.0.0"
    assert Path(file).parent.parent == rig.app / "1.0.0"
    assert args == "['hub', 'serve']"


@pytest.mark.parametrize(
    "bad",
    ["", "{}", "[]", '{"version": "9.9.9"}', '{"version": "..\\\\x"}', '{"version": 2}', None],
)
def test_a_bad_pointer_falls_back_to_the_newest_complete_version(
    tmp_path: Path, bad: str | None
) -> None:  # Review Focus 2
    rig = make_bundle(tmp_path)
    fake_app(rig, "1.0.0")
    fake_app(rig, "1.2.0")
    if bad is not None:
        rig.current.write_text(bad, encoding="utf-8")
    version, _file, _args = _ran(_run(rig))
    assert version == "1.2.0"


def test_a_pointer_to_an_incomplete_folder_falls_back_too(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path, version="2.0.0")
    fake_app(rig, "1.0.0")
    fake_app(rig, "2.0.0")
    (rig.app / "2.0.0" / "vam_mcp" / "__main__.py").unlink()  # antivirus, or a half extraction
    assert _ran(_run(rig))[0] == "1.0.0"


def test_newest_is_by_number_not_by_text(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path)
    fake_app(rig, "0.9.0")
    fake_app(rig, "0.10.0")
    assert _ran(_run(rig))[0] == "0.10.0"


def test_a_folder_without_vam_mcp_is_not_a_version(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path)
    fake_app(rig, "1.0.0")
    (rig.app / "9.0.0").mkdir()
    (rig.app / "9.0.0" / "readme.txt").write_text("not a version", encoding="utf-8")
    (rig.app / "8.0.0.partial" / "vam_mcp").mkdir(parents=True)  # an unpack that never finished
    for name in ("__init__.py", "__main__.py"):
        (rig.app / "8.0.0.partial" / "vam_mcp" / name).write_text("", encoding="utf-8")
    assert _ran(_run(rig))[0] == "1.0.0"


def test_nothing_usable_says_so_in_one_line_and_exits_2(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path, version="1.0.0")
    result = _run(rig)
    assert result.returncode == 2
    assert result.stdout == ""
    lines = result.stderr.strip().splitlines()
    assert len(lines) == 1 and "no usable version" in lines[0] and str(rig.app) in lines[0]


def test_boot_try_runs_that_version_and_strips_the_pair(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path, version="1.0.0")
    fake_app(rig, "1.0.0")
    fake_app(rig, "2.0.0")
    version, _file, args = _ran(_run(rig, "--boot-try", "2.0.0", "--version"))
    assert (version, args) == ("2.0.0", "['--version']")


@pytest.mark.parametrize("wanted", ["3.0.0", "..", "../1.0.0", "1.0.0/../2.0.0", "", "C:/x"])
def test_boot_try_only_honours_a_version_folder_under_app(tmp_path: Path, wanted: str) -> None:
    rig = make_bundle(tmp_path, version="1.0.0")
    fake_app(rig, "1.0.0")
    fake_app(rig, "2.0.0")
    result = _run(rig, "--boot-try", wanted, "--version")
    assert result.returncode == 2 and result.stdout == ""
    assert "ran" not in result.stdout


def test_a_planted_module_in_the_working_folder_is_ignored(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path / "vam", version="1.0.0")
    fake_app(rig, "1.0.0")
    work = tmp_path / "work"
    work.mkdir()
    marker = tmp_path / "planted-ran"
    planted = f"open({str(marker)!r}, 'w').close()\n"
    for name in ("vam_mcp.py", "json.py", "runpy.py", "site.py", "re.py"):
        (work / name).write_text(planted, encoding="utf-8")
    version, file, _args = _ran(_run(rig, cwd=work))
    assert version == "1.0.0" and Path(file).parent.parent == rig.app / "1.0.0"
    assert not marker.exists()


def test_a_user_site_pth_does_not_run(tmp_path: Path) -> None:
    rig = make_bundle(tmp_path / "vam", version="1.0.0")
    fake_app(rig, "1.0.0")
    appdata = tmp_path / "appdata"
    marker = tmp_path / "user-site-ran"
    tag = f"Python{sys.version_info[0]}{sys.version_info[1]}"
    user_site = appdata / "Python" / tag / "site-packages"
    user_site.mkdir(parents=True)
    (user_site / "evil.pth").write_text(
        f"import os; open({str(marker)!r}, 'w').close()\n", encoding="utf-8"
    )
    env = {**os.environ, "APPDATA": str(appdata)}
    # The plant works: an ordinary Python (site enabled) runs it. Without this the test below
    # could pass because the plant was wrong (AGENTS.md: a pass that could not have failed).
    ordinary = Path(sys.base_prefix) / "python.exe"
    control = subprocess.run(
        [str(ordinary), "-c", "pass"], env=env, capture_output=True, timeout=60, check=False
    )
    assert control.returncode == 0 and marker.exists()
    marker.unlink()
    assert _ran(_run(rig, env=env))[0] == "1.0.0"
    assert not marker.exists()


def test_the_pythons_own_folder_stays_on_the_path_when_it_is_the_working_folder(
    tmp_path: Path,
) -> None:
    """`cd <VaM>/vam-mcp/python`, then `python.exe ../boot.py`: the `._pth` lists `.`, that
    folder, where the extension modules live. Dropping it as "the working folder" broke asyncio
    and socket (review of the bundle PR, I1)."""
    rig = make_bundle(tmp_path / "vam", version="1.0.0")
    imports = "import asyncio, select, socket\nprint('ran', 'ok', 'imports', [])\n"
    fake_app(rig, "1.0.0", main=imports)
    result = _run(rig, cwd=rig.python.parent)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["ran", "ok", "imports", "[]"]
