# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`scripts/live_update_e2e.py`: the 1.2 live update run's harness (spec E2 and F7, plan Task 14).

Only its pure parts run here, against temp folders: where the test bundle's fetch override goes,
the check that a release zip holds no override, the version rewrite for the test release, the
served release the real updater accepts, and the snapshot, verify and restore of a VaM folder's
update files. Nothing here builds a bundle, touches a real VaM or makes a network connection.
Two kinds of test touch this machine on purpose, inside temp folders only: owner-only ACLs
(`auth.restrict_to_owner`, i.e. icacls) and the live process list (PowerShell).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import vam_mcp
from scripts import build_bundle
from scripts import live_update_e2e as e2e
from vam_mcp import updater
from vam_mcp.update_apply import APP_ASSET

ROOT = Path(__file__).resolve().parents[1]
VERSION = vam_mcp.__version__


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


def _write_zip(path: Path, files: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_zip_bytes(files))
    return path


def _release_files(version: str) -> dict[str, bytes]:
    """The shape of a release zip: both halves, the bundle's own files and the app folder."""
    app = f"vam-mcp/app/{version}"
    return {
        "BepInEx/plugins/VamMcpBridge.dll": b"MZ plugin",
        "vam-mcp/boot.py": b"# boot",
        "vam-mcp/current.json": json.dumps({"version": version}).encode(),
        "vam-mcp/python/python.exe": b"MZ python",
        f"{app}/vam_mcp/__init__.py": b"__version__ = 'x'\n",
        f"{app}/vam_mcp/__main__.py": b"",
        f"{app}/pywin32.pth": b"import pywin32_bootstrap\n",
        f"{app}/protocol.json": b'{"attach": 1, "wire": "1"}\n',
    }


def _names(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        return z.namelist()


# -- the version rewrite for the test release ----------------------------------------------------


@pytest.mark.parametrize("site", e2e.VERSION_SITES, ids=lambda s: s.path)
def test_each_version_site_names_this_checkouts_version_once(site: e2e.VersionSite) -> None:
    text = (ROOT / site.path).read_text(encoding="utf-8")
    assert e2e.read_version(text, site) == VERSION


@pytest.mark.parametrize("site", e2e.VERSION_SITES, ids=lambda s: s.path)
def test_set_version_changes_the_version_and_nothing_else(site: e2e.VersionSite) -> None:
    text = (ROOT / site.path).read_text(encoding="utf-8")
    other = e2e.next_patch(VERSION)
    out = e2e.set_version(text, site, other)
    assert e2e.read_version(out, site) == other
    m = site.pattern.search(text)
    assert m is not None
    assert out == text[: m.start("version")] + other + text[m.end("version") :]


def test_set_version_refuses_a_file_without_exactly_one_site() -> None:
    site = e2e.VERSION_SITES[0]
    line = f'version = "{VERSION}"\n'
    with pytest.raises(e2e.HarnessError):
        e2e.read_version("nothing here\n", site)
    with pytest.raises(e2e.HarnessError):
        e2e.set_version(line + line, site, "9.9.9")


@pytest.mark.parametrize(
    ("before", "after"), [("1.2.0", "1.2.1"), ("2.0", "2.0.1"), ("3", "3.0.1")]
)
def test_next_patch(before: str, after: str) -> None:
    assert e2e.next_patch(before) == after
    assert updater.is_newer(before, after) is True


@pytest.mark.parametrize("bad", ["", "v1.2", "1.2.0-rc1", "1.2.3.4", "x"])
def test_next_patch_refuses_what_it_cannot_bump(bad: str) -> None:
    with pytest.raises(e2e.HarnessError):
        e2e.next_patch(bad)


# -- where the override goes ---------------------------------------------------------------------


def test_the_override_goes_in_the_versions_app_folder_and_nowhere_else(tmp_path: Path) -> None:
    entries = dict(e2e.override_entries("1.2.0", tmp_path / "serve", tmp_path / "log.jsonl"))
    app = "vam-mcp/app/1.2.0"
    assert set(entries) == {f"{app}/{e2e.OVERRIDE_MODULE}", f"{app}/{e2e.OVERRIDE_PTH}"}
    # boot.py runs `site.addsitedir(app/<version>)`, which runs a `.pth` line starting "import";
    # sorted after pywin32's own `.pth`, so that one has set its paths first.
    assert entries[f"{app}/{e2e.OVERRIDE_PTH}"] == b"import vam_mcp_e2e_fetch\n"
    assert e2e.OVERRIDE_PTH > "pywin32.pth"
    module = entries[f"{app}/{e2e.OVERRIDE_MODULE}"]
    module.decode("ascii")  # the embeddable Python reads it; ASCII like every script here
    compile(module, e2e.OVERRIDE_MODULE, "exec")
    assert e2e.MARKER.encode() in module
    assert repr(str(tmp_path / "serve")).encode() in module


def test_the_test_bundle_is_the_release_zip_plus_the_override(tmp_path: Path) -> None:
    files = _release_files("1.2.0")
    release = _write_zip(tmp_path / "rel" / "vam-mcp-1.2.0-win64.zip", files)
    before = _sha(release.read_bytes())
    entries = e2e.override_entries("1.2.0", tmp_path / "serve", tmp_path / "log.jsonl")
    out = e2e.make_test_bundle(release, tmp_path / "test" / "t.zip", "1.2.0", entries)

    assert _sha(release.read_bytes()) == before  # the release zip itself is never changed
    with zipfile.ZipFile(out) as z:
        got = {name: z.read(name) for name in z.namelist()}
    assert got == {**files, **dict(entries)}
    e2e.check_test_bundle(out, "1.2.0")
    e2e.check_release_zips([release])
    with pytest.raises(e2e.HarnessError):
        e2e.check_release_zips([out])  # the check can fail: it does on the test bundle


def test_the_test_bundle_refuses_a_zip_without_that_versions_app(tmp_path: Path) -> None:
    release = _write_zip(tmp_path / "r.zip", _release_files("1.2.1"))
    entries = e2e.override_entries("1.2.0", tmp_path, tmp_path / "log")
    with pytest.raises(e2e.HarnessError):
        e2e.make_test_bundle(release, tmp_path / "t.zip", "1.2.0", entries)
    assert not (tmp_path / "t.zip").exists()


def test_the_test_bundle_refuses_to_write_over_its_source(tmp_path: Path) -> None:
    release = _write_zip(tmp_path / "r.zip", _release_files("1.2.0"))
    before = release.read_bytes()
    entries = e2e.override_entries("1.2.0", tmp_path, tmp_path / "log")
    with pytest.raises(e2e.HarnessError):
        e2e.make_test_bundle(release, release, "1.2.0", entries)
    assert release.read_bytes() == before


def test_a_test_bundle_with_the_override_misplaced_fails_its_check(tmp_path: Path) -> None:
    entries = e2e.override_entries("1.2.0", tmp_path, tmp_path / "log")
    moved = {name.replace("app/1.2.0/", "app/1.2.1/"): data for name, data in entries}
    bad = _write_zip(tmp_path / "t.zip", {**_release_files("1.2.0"), **moved})
    with pytest.raises(e2e.HarnessError):
        e2e.check_test_bundle(bad, "1.2.0")
    none = _write_zip(tmp_path / "n.zip", _release_files("1.2.0"))
    with pytest.raises(e2e.HarnessError):
        e2e.check_test_bundle(none, "1.2.0")


@pytest.mark.parametrize(
    "poison",
    [
        {"vam-mcp/app/1.2.0/vam_mcp_e2e_fetch.py": b"x"},
        {"VAM_MCP_E2E_FETCH.PY": b"x"},  # any folder, any case
        {"vam-mcp/app/1.2.0/zz_vam_mcp_e2e_fetch.pth": b"import os\n"},
        {"vam-mcp/app/1.2.0/vam_mcp/sitecustom.py": b"# " + e2e.MARKER.encode()},  # any name
    ],
)
def test_a_release_zip_holding_any_override_is_refused(
    tmp_path: Path, poison: dict[str, bytes]
) -> None:
    clean = _write_zip(tmp_path / "clean.zip", _release_files("1.2.0"))
    dirty = _write_zip(tmp_path / "dirty.zip", {**_release_files("1.2.0"), **poison})
    assert e2e.override_hits(clean) == []
    assert e2e.override_hits(dirty) == list(poison)
    with pytest.raises(e2e.HarnessError, match="dirty.zip"):
        e2e.check_release_zips([clean, dirty])


def test_main_check_zips_exit_code_agrees_with_its_words(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = _write_zip(tmp_path / "clean.zip", _release_files("1.2.0"))
    dirty = _write_zip(tmp_path / "dirty.zip", {"a/vam_mcp_e2e_fetch.py": b""})
    assert e2e.main(["check-zips", str(clean)]) == e2e.EXIT_OK
    assert "CLEAN" in capsys.readouterr().out
    assert e2e.main(["check-zips", str(clean), str(dirty)]) == e2e.EXIT_FAILED
    assert "FAILED" in capsys.readouterr().out


# -- the served release ---------------------------------------------------------------------------


def test_the_override_serves_the_repo_the_hub_asks() -> None:
    assert e2e.REPO == updater.RELEASE_SOURCE == updater.DEFAULT_REPO


def _fake_dll(version: str) -> bytes:
    def ser(s: str) -> bytes:
        return bytes([len(s.encode())]) + s.encode()

    prefix = b"\x01\x00" + ser(updater.PLUGIN_GUID) + ser(updater.PLUGIN_NAME)
    body = bytearray(b"MZ" + b"\x00" * 8190)
    blob = prefix + ser(version) + b"\x00\x00"
    body[4096 : 4096 + len(blob)] = blob
    return bytes(body)


def _assets(version: str) -> dict[str, bytes]:
    app = _zip_bytes({"protocol.json": b'{"attach": 1, "wire": "1"}\n', "vam_mcp/__init__.py": b""})
    return {APP_ASSET.format(version=version): app, updater.ASSET_NAME: _fake_dll(version)}


def test_the_release_json_reads_as_a_release_of_this_hubs_own_source() -> None:
    assets = _assets("1.2.1")
    release = updater.parse_release(e2e.release_json("1.2.1", assets))
    assert release.version == "1.2.1"
    assert set(release.assets) == set(assets)
    for name, data in assets.items():
        asset = release.assets[name]
        assert asset.repo == updater.RELEASE_SOURCE
        assert (asset.size, asset.digest) == (len(data), f"sha256:{_sha(data)}")

        def serve(url: str, _h: Any, _t: float, data: bytes = data) -> updater.Response:
            return updater.Response(200, {}, data)

        assert updater.download_verified(asset, serve) == data  # its URL passes G-078 too


def _module_dir(tmp_path: Path, serve: Path, log: Path) -> Path:
    folder = tmp_path / "app"
    folder.mkdir()
    for name, data in e2e.override_entries("1.2.0", serve, log):
        (folder / name.rsplit("/", 1)[1]).write_bytes(data)
    return folder


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """This module's own tmp_path: a folder that INHERITS its access list, as a user's VaM and
    %LOCALAPPDATA% folders do. pytest's is private (0o700), and on a GitHub runner a folder made
    inside it gets explicit entries that `auth.restrict_to_owner` keeps, so the harness rightly
    refuses to snapshot there (1.2.0 release run). Measured on the runner: after `icacls /reset`
    a child inherits, and restricting it leaves one account."""
    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="vam-e2e-")).resolve()  # long names, as pytest gives
    subprocess.run(["icacls", str(folder), "/reset"], capture_output=True, check=False)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    serve, log = tmp_path / "serve", tmp_path / "fetch-log.jsonl"
    e2e.write_served_release(serve, "1.2.1", _assets("1.2.1"))
    yield serve, _module_dir(tmp_path, serve, log), log


def _log_events(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_the_override_serves_the_release_to_the_real_updater(
    served: tuple[Path, Path, Path],
) -> None:
    serve, module_dir, log = served
    assert e2e.run_served_check(serve, "1.2.1", module_dir) == []
    events = _log_events(log)
    assert events[0]["event"] == "loaded"
    # N-3: which hub loaded it (its Python and its state folder), so check-run can attribute it.
    assert Path(events[0]["exe"]).name.lower().startswith("python")
    assert "state_dir" in events[0]
    fetched = [(e["url"], e["status"]) for e in events if e["event"] == "fetch"]
    assert (updater.LATEST_RELEASE_URL.format(repo=updater.RELEASE_SOURCE), 200) in fetched
    assert sum(status == 200 for _url, status in fetched) == 3  # the release and both assets
    assert any(status == 404 for _url, status in fetched)  # anything else is not found


def test_the_served_check_fails_on_a_tampered_asset(served: tuple[Path, Path, Path]) -> None:
    serve, module_dir, _log = served
    dll = serve / "assets" / "v1.2.1" / updater.ASSET_NAME
    dll.write_bytes(dll.read_bytes()[:-1] + b"\x01")  # same size, other bytes
    problems = e2e.run_served_check(serve, "1.2.1", module_dir)
    assert any("digest mismatch" in p for p in problems), problems


@pytest.mark.parametrize(
    "protocol", [None, b'{"attach": 1, "wire": "999"}\n', b"not json"], ids=["none", "other", "bad"]
)
def test_the_served_check_fails_on_a_package_without_this_protocol(
    tmp_path: Path, protocol: bytes | None
) -> None:
    # The live run expects a same-protocol release (hub applied, plugin staged while VaM runs).
    files = {"vam_mcp/__init__.py": b""} | ({} if protocol is None else {"protocol.json": protocol})
    assets = {**_assets("1.2.1"), APP_ASSET.format(version="1.2.1"): _zip_bytes(files)}
    serve = tmp_path / "serve"
    e2e.write_served_release(serve, "1.2.1", assets)
    module_dir = _module_dir(tmp_path, serve, tmp_path / "log.jsonl")
    problems = e2e.run_served_check(serve, "1.2.1", module_dir)
    assert any("names protocol" in p for p in problems), problems


def test_the_served_check_fails_on_another_version(served: tuple[Path, Path, Path]) -> None:
    serve, module_dir, _log = served
    problems = e2e.run_served_check(serve, "1.2.2", module_dir)
    assert problems != []


def test_the_served_check_fails_without_the_override(
    tmp_path: Path, served: tuple[Path, Path, Path]
) -> None:
    serve, _module_dir_, _log = served
    empty = tmp_path / "empty"
    empty.mkdir()
    problems = e2e.run_served_check(serve, "1.2.1", empty)
    assert any("not patched" in p for p in problems), problems


# -- snapshot, verify, restore --------------------------------------------------------------------

#: Stand-ins for the link token the plugin's cfg and the carrier hold. No output may show them.
SECRET = "tok-" + "before-" + "0123456789abcdef"
SECRET_RUN = "tok-" + "during-" + "fedcba9876543210"


def _cfg(port: int, token: str) -> bytes:
    return f"[bridge]\nport = {port}\ntoken = {token}\n".encode()


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _write(root: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    """A VaM folder and the owner's hub state folder, as the live run finds them."""
    vam, state = tmp_path / "VaM", tmp_path / "LocalAppData" / "vam-mcp"
    _write(
        vam,
        {
            "BepInEx/plugins/VamMcpBridge.dll": b"MZ 1.1.0",
            "BepInEx/plugins/Other.dll": b"MZ other",
            "BepInEx/config/vam.mcp.bridge.cfg": _cfg(8760, SECRET),
            "vam-mcp/loaded.json": b'{"version": "1.1.0"}',
            "vam-mcp/backup/VamMcpBridge.dll": b"MZ 1.0.1",
            "Saves/scene/a.json": b"{}",
            "claude_coord/vam_lease.json": b"{}",
        },
    )
    (vam / "vam-mcp" / "empty").mkdir()
    _write(state, {"config.toml": b"update_check = true\n", "hub-8760.log": b"owner's log\n"})
    return vam, state


def _scope(vam: Path, state: Path) -> list[str]:
    return ["--vam-root", str(vam), "--state-dir", str(state)]


def _main(*argv: str, **seams: Any) -> int:
    """`main` with the live-state seams answering "nothing runs", unless a test says otherwise."""
    seams.setdefault("vam_running", lambda: False)
    seams.setdefault("process_paths", lambda: [])
    seams.setdefault("port_open", lambda _port: False)
    return e2e.main(list(argv), **seams)


def _snapshot(vam: Path, state: Path, snap: Path) -> None:
    assert _main("snapshot", *_scope(vam, state), "--into", str(snap), "--write") == e2e.EXIT_OK


def _live_run(vam: Path, state: Path) -> None:
    """What the live run can do to both folders: a bundle unpacked, files changed and removed, the
    carrier and the cfg rewritten, auto-update switched on in the owner's config."""
    (vam / "vam-mcp/backup/VamMcpBridge.dll").unlink()
    (vam / "vam-mcp/backup").rmdir()
    (vam / "vam-mcp" / "empty").rmdir()
    _write(
        vam,
        {
            "BepInEx/plugins/VamMcpBridge.dll": b"MZ 1.2.1",
            "BepInEx/config/vam.mcp.bridge.cfg": _cfg(8761, SECRET_RUN),
            "claude_mcp/bridge_info.json": f'{{"token": "{SECRET_RUN}"}}'.encode(),
            "vam-mcp/loaded.json": b'{"version": "1.2.1"}',
            "vam-mcp/app/1.2.0/vam_mcp/__init__.py": b"new",
            "vam-mcp/python/python.exe": b"MZ",
            "vam-mcp/current.json": b"{}",
            "Saves/scene/a.json": b"{} changed by VaM",  # outside the scope
            "claude_coord/vam_lease.json": b'{"holder": "someone"}',  # shared: never restored
        },
    )
    _write(
        state,
        {
            "config.toml": b"update_check = true\nauto_update = true\n",
            "auto-update.json": b'{"last": {}}',
            "hub-8760.log": b"owner's log\nmore\n",  # outside the scope
        },
    )


_OUT_OF_SCOPE = ("Saves/", "claude_coord/", "hub-8760.log")


def _scoped(tree: dict[str, bytes]) -> dict[str, bytes]:
    return {k: v for k, v in tree.items() if not k.startswith(_OUT_OF_SCOPE)}


def test_restore_puts_back_every_snapshotted_file_byte_for_byte(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    before_vam, before_state = _tree(vam), _tree(state)
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_FAILED
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_DRY_RUN
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0

    after_vam, after_state = _tree(vam), _tree(state)
    assert _scoped(after_vam) == _scoped(before_vam)
    assert _scoped(after_state) == _scoped(before_state)
    assert not (state / "auto-update.json").exists()  # absent before: deleted
    assert not (vam / "claude_mcp").exists()  # the carrier's folder too
    assert (vam / "vam-mcp" / "empty").is_dir()
    assert not (vam / "vam-mcp" / "app").exists() and not (vam / "vam-mcp" / "python").exists()
    # Outside the scope: left as the run left it (the lease is shared, the log is the hub's).
    assert after_vam["Saves/scene/a.json"] == b"{} changed by VaM"
    assert after_vam["claude_coord/vam_lease.json"] == b'{"holder": "someone"}'
    assert after_state["hub-8760.log"] == b"owner's log\nmore\n"
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_OK
    out = capsys.readouterr().out
    assert SECRET not in out and SECRET_RUN not in out  # hashes only, never a file's contents


def test_a_snapshot_of_folders_without_the_update_files_restores_to_none(tmp_path: Path) -> None:
    vam, state = tmp_path / "VaM", tmp_path / "state"
    (vam / "BepInEx/plugins").mkdir(parents=True)
    state.mkdir()
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _write(vam, {"vam-mcp/app/1.2.0/x.py": b"x", "BepInEx/plugins/VamMcpBridge.dll": b"MZ"})
    _write(state, {"config.toml": b"auto_update = true\n"})
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert not (vam / "vam-mcp").exists()
    assert not (vam / "BepInEx/plugins/VamMcpBridge.dll").exists()
    assert (vam / "BepInEx/plugins").is_dir()
    assert not (state / "config.toml").exists()


def test_dry_runs_write_nothing_and_say_so_in_the_exit_code(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    assert _main("snapshot", *_scope(vam, state), "--into", str(snap)) == e2e.EXIT_DRY_RUN
    assert not snap.exists()
    assert "DRY RUN" in capsys.readouterr().out
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    changed = (_tree(vam), _tree(state))
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_DRY_RUN
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "vam:vam-mcp/backup/VamMcpBridge.dll" in out
    assert "state:auto-update.json" in out
    assert (_tree(vam), _tree(state)) == changed


@pytest.mark.parametrize(
    ("seam", "value", "reason"),
    [
        ("vam_running", True, "VaM is running"),
        ("vam_running", None, "cannot tell whether VaM is running"),
        ("process_paths", None, "cannot tell which programs are running"),
        ("process_paths", "bundle python", "program(s) run from"),  # the test hub, still up
    ],
)
def test_restore_refuses_while_something_runs_or_when_it_cannot_tell(
    roots: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    seam: str,
    value: object,
    reason: str,
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    changed = (_tree(vam), _tree(state))
    if value == "bundle python":
        python = str(vam / "vam-mcp" / "python" / "python.exe").upper()  # any case
        answer: Any = lambda: [r"C:\Windows\explorer.exe", python]  # noqa: E731
    else:
        answer = lambda *_a: value  # noqa: E731
    code = _main(
        "restore", *_scope(vam, state), "--snapshot", str(snap), "--write", **{seam: answer}
    )
    assert code == e2e.EXIT_CANNOT_RUN
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last.startswith("CANNOT RUN: ") and reason in last
    assert (_tree(vam), _tree(state)) == changed


def test_restore_refuses_while_the_test_hubs_port_answers(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    changed = (_tree(vam), _tree(state))
    asked: list[int] = []

    def port_open(port: int) -> bool:
        asked.append(port)
        return True

    argv = (
        "restore",
        *_scope(vam, state),
        "--snapshot",
        str(snap),
        "--write",
        "--test-port",
        "8761",
    )
    assert _main(*argv, port_open=port_open) == e2e.EXIT_CANNOT_RUN
    assert asked == [8761]
    assert (_tree(vam), _tree(state)) == changed
    assert _main(*argv, port_open=lambda _p: False) == e2e.EXIT_OK


def test_restore_runs_beside_unrelated_processes(roots: tuple[Path, Path], tmp_path: Path) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    others = [r"C:\Windows\explorer.exe", str(vam.parent / "vam-mcp-other" / "python.exe"), ""]
    code = _main(
        "restore", *_scope(vam, state), "--snapshot", str(snap), "--write",
        process_paths=lambda: others,
    )  # fmt: skip
    assert code == e2e.EXIT_OK


@pytest.mark.parametrize("which", ["vam", "state"])
def test_restore_refuses_another_folder(
    roots: tuple[Path, Path], tmp_path: Path, which: str
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    other = tmp_path / "Other"
    _write(other, {"vam-mcp/keep.txt": b"keep", "config.toml": b"keep"})
    scope = _scope(other, state) if which == "vam" else _scope(vam, other)
    assert _main("restore", *scope, "--snapshot", str(snap), "--write") == e2e.EXIT_CANNOT_RUN
    assert _tree(other) == {"vam-mcp/keep.txt": b"keep", "config.toml": b"keep"}


@pytest.mark.parametrize("inside", ["vam", "state"])
def test_a_snapshot_is_never_kept_inside_a_folder_it_records(
    roots: tuple[Path, Path], inside: str
) -> None:
    vam, state = roots
    into = (vam if inside == "vam" else state) / "snap"
    assert _main("snapshot", *_scope(vam, state), "--into", str(into), "--write") == 2
    assert not into.exists()


def test_the_two_folders_may_not_hold_one_another(roots: tuple[Path, Path], tmp_path: Path) -> None:
    vam, _state = roots
    nested = vam / "state"
    nested.mkdir()
    code = _main("snapshot", *_scope(vam, nested), "--into", str(tmp_path / "s"), "--write")
    assert code == e2e.EXIT_CANNOT_RUN


def test_a_snapshot_records_each_file_hash(roots: tuple[Path, Path], tmp_path: Path) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    cfg = _cfg(8760, SECRET)
    assert manifest["files"] == {
        "state:config.toml": _sha(b"update_check = true\n"),
        "vam:BepInEx/config/vam.mcp.bridge.cfg": _sha(cfg),
        "vam:BepInEx/plugins/VamMcpBridge.dll": _sha(b"MZ 1.1.0"),
        "vam:vam-mcp/backup/VamMcpBridge.dll": _sha(b"MZ 1.0.1"),
        "vam:vam-mcp/loaded.json": _sha(b'{"version": "1.1.0"}'),
    }
    assert manifest["dirs"] == [
        "vam:BepInEx",
        "vam:BepInEx/config",
        "vam:BepInEx/plugins",
        "vam:vam-mcp",
        "vam:vam-mcp/backup",
        "vam:vam-mcp/empty",
    ]
    assert manifest["roots"] == {"state": str(state.resolve()), "vam": str(vam.resolve())}
    assert manifest["protected"] == []  # nothing here was owner-only
    assert SECRET not in (snap / "manifest.json").read_text(encoding="utf-8")


def test_restore_refuses_a_snapshot_whose_copy_was_changed(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    (snap / "files" / "vam" / "vam-mcp" / "loaded.json").write_bytes(b"tampered")
    _live_run(vam, state)
    changed = (_tree(vam), _tree(state))
    code = _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert code == e2e.EXIT_CANNOT_RUN
    assert (_tree(vam), _tree(state)) == changed


# I-4: the guards on a real install.


_JUNCTIONS: list[Path] = []


def _junction(link: Path, target: Path) -> None:
    import _winapi

    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))
    _JUNCTIONS.append(link)


@pytest.fixture(autouse=True)
def _remove_junctions() -> Iterator[None]:
    """R2-3: a junction left in a kept pytest folder is a trap for any clean-up that follows it.
    Each is removed as a link only (`os.rmdir` takes the reparse point, never the target)."""
    yield
    while _JUNCTIONS:
        link = _JUNCTIONS.pop()
        if os.path.lexists(link):
            os.rmdir(link)


def test_snapshot_refuses_a_junction_in_the_bundle_folder(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    outside = tmp_path / "outside"
    _junction(vam / "vam-mcp" / "linked", outside)
    assert (vam / "vam-mcp" / "linked").is_dir()  # the junction is real and walkable
    snap = tmp_path / "snap"
    assert _main("snapshot", *_scope(vam, state), "--into", str(snap), "--write") == 2
    assert not snap.exists()


def test_restore_never_follows_a_junction_made_after_the_snapshot(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    outside = tmp_path / "outside"
    _write(outside, {"precious.txt": b"keep me"})
    _junction(vam / "vam-mcp" / "linked", outside)
    code = _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert code == e2e.EXIT_CANNOT_RUN
    assert (outside / "precious.txt").read_bytes() == b"keep me"


def test_snapshot_refuses_a_folder_that_is_not_empty(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    manifest = (snap / "manifest.json").read_bytes()
    _live_run(vam, state)
    assert _main("snapshot", *_scope(vam, state), "--into", str(snap), "--write") == 2
    assert (snap / "manifest.json").read_bytes() == manifest  # the first snapshot is untouched


def _fail_once(monkeypatch: pytest.MonkeyPatch, key: str) -> list[str]:
    """Make writing ``key`` back fail once, as a locked or full disk would."""
    real = e2e._put_file
    failed: list[str] = []

    def put(source: Path, target: Path, *rest: Any) -> None:
        if target.as_posix().endswith(key) and not failed:
            failed.append(key)
            raise PermissionError(13, "in use", str(target))
        real(source, target, *rest)

    monkeypatch.setattr(e2e, "_put_file", put)
    return failed


def test_a_restore_that_stops_partway_fails_lists_what_remains_and_can_run_again(
    roots: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vam, state = roots
    before = (_scoped(_tree(vam)), _scoped(_tree(state)))
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    failed = _fail_once(monkeypatch, "BepInEx/plugins/VamMcpBridge.dll")
    capsys.readouterr()
    code = _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    out = capsys.readouterr().out
    assert failed and code == e2e.EXIT_FAILED
    assert "FAILED" in out and "changed vam:BepInEx/plugins/VamMcpBridge.dll" in out
    assert "safe to run" in out  # M-4: what to do next
    # The DLL was never half-written: it is still the run's whole file, not a truncated one.
    assert (vam / "BepInEx/plugins/VamMcpBridge.dll").read_bytes() == b"MZ 1.2.1"
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert (_scoped(_tree(vam)), _scoped(_tree(state))) == before
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0


def test_a_write_cut_off_halfway_leaves_the_old_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, target = tmp_path / "new.dll", tmp_path / "plugins" / "VamMcpBridge.dll"
    source.write_bytes(b"MZ 1.1.0 " * 1000)
    _write(tmp_path, {"plugins/VamMcpBridge.dll": b"MZ 1.2.1 whole"})

    def cut_off(src: Path, dst: Path) -> None:
        Path(dst).write_bytes(Path(src).read_bytes()[:10])  # the disk filled up mid-copy
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", cut_off)
    with pytest.raises(OSError):
        e2e._put_file(source, target)
    assert target.read_bytes() == b"MZ 1.2.1 whole"
    assert sorted(p.name for p in target.parent.iterdir()) == ["VamMcpBridge.dll"]  # no temp
    monkeypatch.undo()
    e2e._put_file(source, target)
    assert target.read_bytes() == source.read_bytes()


# M-1: the manifest's paths, checked before anything is touched.


@pytest.mark.parametrize(
    "key",
    [
        "vam:../escaped.txt",
        "vam:vam-mcp/../../escaped.txt",
        "vam:C:escaped.txt",
        "vam:C:/escaped.txt",
        "vam:/escaped.txt",
        "vam://server/share/escaped.txt",
        "vam:vam-mcp\\..\\..\\escaped.txt",
        "vam:Saves/escaped.txt",  # inside the root but outside the scope
        "state:hub-8760.log",  # the owner's hub log: in the state folder, never in scope
        "state:sub/update-check.json.x.tmp",  # a leftover pattern matches the folder's top only
        "vam:vam-mcp/./x.txt",
        "elsewhere:vam-mcp/x.txt",  # no such root
        "vam-mcp/x.txt",  # no root at all
    ],
)
@pytest.mark.parametrize("field_", ["files", "dirs"])
def test_restore_refuses_a_manifest_path_outside_its_scope(
    roots: tuple[Path, Path], tmp_path: Path, key: str, field_: str
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    path = snap / "manifest.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if field_ == "files":
        doc["files"][key] = _sha(b"x")
    else:
        doc["dirs"].append(key)
    path.write_text(json.dumps(doc), encoding="utf-8")
    _live_run(vam, state)
    changed = (_tree(vam), _tree(state))
    code = _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert code == e2e.EXIT_CANNOT_RUN
    assert (_tree(vam), _tree(state)) == changed
    assert not list(tmp_path.rglob("escaped.txt"))


@pytest.mark.parametrize(
    "roots_doc",
    [{"vam": "relative/VaM"}, {"vam": None}, ["vam"], {"vam": "x", "extra": "y"}],
)
def test_restore_refuses_a_manifest_with_bad_roots(
    roots: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    roots_doc: object,
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    path = snap / "manifest.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["roots"] = roots_doc
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_CANNOT_RUN
    assert "the manifest's roots" in capsys.readouterr().out  # refused by the check, not a crash


# I-1: anything that stops a command before its check is CANNOT RUN, never FAILED.


def test_check_zips_on_a_missing_zip_cannot_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert e2e.main(["check-zips", str(tmp_path / "missing.zip")]) == e2e.EXIT_CANNOT_RUN
    out = capsys.readouterr().out.strip().splitlines()
    assert out[-1].startswith("CANNOT RUN: FileNotFoundError")


def test_prepare_with_a_missing_embed_zip_cannot_run(tmp_path: Path) -> None:
    argv = ["prepare", "--out", str(tmp_path / "out"), "--embed-zip", str(tmp_path / "typo.zip")]
    assert e2e.main(argv) == e2e.EXIT_CANNOT_RUN


def test_prepare_without_uv_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(build_bundle, "embeddable", lambda _path: b"embed")
    empty = tmp_path / "no-tools"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert e2e.main(["prepare", "--out", str(tmp_path / "out")]) == e2e.EXIT_CANNOT_RUN
    assert "CANNOT RUN: FileNotFoundError" in capsys.readouterr().out


def test_a_snapshot_that_cannot_copy_cannot_run(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vam, state = roots

    def locked(*_a: Any, **_k: Any) -> None:
        raise PermissionError(32, "being used by another process")

    monkeypatch.setattr(shutil, "copyfile", locked)
    code = e2e.main(["snapshot", *_scope(vam, state), "--into", str(tmp_path / "s"), "--write"])
    assert code == e2e.EXIT_CANNOT_RUN


def test_an_unexpected_error_cannot_run_and_names_its_kind(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    vam, state = roots

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("boom\nsecond line")

    monkeypatch.setattr(e2e, "scan", boom)
    code = e2e.main(["snapshot", *_scope(vam, state), "--into", str(tmp_path / "s")])
    assert code == e2e.EXIT_CANNOT_RUN
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last == "CANNOT RUN: RuntimeError: boom"  # one line


def test_a_served_check_that_does_not_run_is_not_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: tuple[Path, Path, Path]
) -> None:
    serve, module_dir, _log = served
    monkeypatch.setattr(e2e, "SCRIPT", tmp_path / "no-such-script.py")
    with pytest.raises(e2e.HarnessError) as caught:
        e2e.run_served_check(serve, "1.2.1", module_dir)
    assert not isinstance(caught.value, e2e.CheckFailed)


# M-3: prepare writes nowhere a build or a VaM would pick it up.


@pytest.fixture
def no_build(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """prepare with the embeddable Python stubbed and every build step recorded, not run."""
    ran: list[str] = []
    monkeypatch.setattr(build_bundle, "embeddable", lambda _path: b"embed")

    def refuse(*_a: Any, **_k: Any) -> Any:
        ran.append("build")
        raise AssertionError("prepare built something")

    monkeypatch.setattr(e2e, "build_wheel", refuse)
    return ran


def test_prepare_refuses_an_out_folder_inside_the_checkout(
    no_build: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    out = ROOT / "dist-e2e-should-not-exist"
    assert not out.exists()
    try:
        assert e2e.main(["prepare", "--out", str(out)]) == e2e.EXIT_CANNOT_RUN
        assert "inside this checkout" in capsys.readouterr().out
        assert not out.exists() and no_build == []
    finally:
        shutil.rmtree(out, ignore_errors=True)  # a regression must not litter the checkout


def test_prepare_refuses_an_out_folder_inside_a_vam_folder(
    tmp_path: Path, no_build: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    vam = tmp_path / "VaM"
    _write(vam, {"VaM.exe": b"MZ"})
    out = vam / "tools" / "e2e"
    assert e2e.main(["prepare", "--out", str(out)]) == e2e.EXIT_CANNOT_RUN
    assert "inside the VaM folder" in capsys.readouterr().out
    assert not out.exists() and no_build == []


def test_the_scope_names_are_the_products_own() -> None:
    from vam_mcp import auth, auto_update, config_file, configure, paths, runtime, update_check

    assert e2e.BRIDGE_CFG == "/".join(configure.BRIDGE_CFG_RELATIVE)
    carrier = paths.hub_store_dir(Path("C:/VaM")) / auth.BRIDGE_INFO_NAME
    assert e2e.CARRIER == carrier.relative_to(Path("C:/VaM").resolve()).as_posix()
    assert e2e.CONFIG_TOML == config_file.CONFIG_NAME
    assert e2e.AUTO_UPDATE_STATE == auto_update.STATE_NAME
    assert e2e.UPDATE_CHECK_STATE == update_check.STATE_NAME
    assert e2e.DEFAULT_PORT == runtime.DEFAULT_PORT
    assert e2e.AUTO_UPDATE_PENDING == auto_update.PENDING_NAME
    assert e2e.UPDATE_CHECK_LOCK == update_check.LOCK_NAME
    from vam_mcp import update_apply

    assert e2e.UPDATE_APPLY_LOCK == update_apply.LOCK_NAME


@pytest.mark.parametrize(
    ("cfg", "port"),
    [
        (None, 8760),
        ("[bridge]\nport = 8799\ntoken = x\n", 8799),
        ("[other]\nport = 1\n[bridge]\ntoken = x\n", 8760),
        ("[bridge]\nport = 99999\n", 8760),
        ("\ufeff[Bridge]\n  port=8761  \n", 8761),
    ],
)
def test_cfg_port_reads_only_the_bridge_port(tmp_path: Path, cfg: str | None, port: int) -> None:
    if cfg is not None:
        _write(tmp_path, {e2e.BRIDGE_CFG: cfg.encode("utf-8")})
    assert e2e.cfg_port(tmp_path) == port


def _answer(code: int, out: bytes) -> Any:
    def run(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, code, out, b"")

    return run


NON_ASCII = "C:\\Spiele\\VaM \u00dc \u00f1 \u03a9 \u4e2d\\vam-mcp\\python\\python.exe"


def test_process_paths_come_from_windows_or_are_unknown() -> None:
    listing = json.dumps(["C:\\a.exe", None, NON_ASCII], ensure_ascii=False).encode("utf-8")

    def missing(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("powershell")

    assert e2e.process_paths_now(_answer(0, listing)) == ["C:\\a.exe", NON_ASCII]
    assert e2e.process_paths_now(_answer(0, b"\xef\xbb\xbf" + listing)) == ["C:\\a.exe", NON_ASCII]
    escaped = json.dumps([NON_ASCII]).encode("ascii")  # PowerShell may escape instead
    assert e2e.process_paths_now(_answer(0, escaped)) == [NON_ASCII]
    assert e2e.process_paths_now(_answer(1, listing)) is None
    assert e2e.process_paths_now(missing) is None
    # The console's code page (cp850: U-umlaut = 0x9a, 0x81 undefined in cp1252) is refused, as is
    # anything that is not a list of paths: "cannot tell", so restore refuses.
    assert e2e.process_paths_now(_answer(0, b"C:\\VaM \x9a \x81\\python.exe\r\n")) is None
    assert e2e.process_paths_now(_answer(0, b'{"a": 1}')) is None
    assert e2e.process_paths_now(_answer(0, b"[1]")) is None
    assert e2e.running_from([NON_ASCII], Path(NON_ASCII).parent.parent) == [NON_ASCII]
    folder = Path("C:/VaM/vam-mcp")
    paths = ["c:\\vam\\VAM-MCP\\python\\python.exe", "C:\\VaM\\vam-mcp-old\\x.exe", ""]
    assert e2e.running_from(paths, folder) == [paths[0]]


def test_the_zip_check_looks_inside_nested_archives(tmp_path: Path) -> None:
    inner = _zip_bytes({"vam_mcp_e2e_fetch.py": b"x"})
    wheel = _zip_bytes({"pkg/mod.py": b"# " + e2e.MARKER.encode()})
    deeper = _zip_bytes({"inner.zip": _zip_bytes({"zz_vam_mcp_e2e_fetch.pth": b""})})
    path = _write_zip(
        tmp_path / "r.zip",
        {
            **_release_files("1.2.0"),
            "vam-mcp/vam-mcp-1.2.0.mcpb": inner,
            "vam-mcp/app/1.2.0/x.whl": wheel,
            "vam-mcp/outer.zip": deeper,
        },
    )
    assert e2e.override_hits(path) == [
        "vam-mcp/vam-mcp-1.2.0.mcpb!vam_mcp_e2e_fetch.py",
        "vam-mcp/app/1.2.0/x.whl!pkg/mod.py",
        "vam-mcp/outer.zip!inner.zip!zz_vam_mcp_e2e_fetch.pth",
    ]


# I-2: the test hub's own state folder, port and the real lease (spec E2, F7).


def test_test_env_isolates_the_test_hub(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from vam_mcp.config_file import known_variables
    from vam_mcp.lease import lease_path

    vam, _state = roots
    out = tmp_path / "e2e"
    assert _main("test-env", "--vam-root", str(vam), "--out", str(out)) == e2e.EXIT_OK
    text = capsys.readouterr().out
    assert SECRET not in text
    sets = dict(re.findall(r"^\$env:(VAM_MCP_\w+) = '([^']*)'$", text, re.M))
    clears = re.findall(r"^Remove-Item Env:(VAM_MCP_\w+)", text, re.M)
    assert set(sets) | set(clears) <= known_variables()
    assert Path(sets["VAM_MCP_STATE_DIR"]) == (out / "state").resolve()
    # config.toml then comes from the test hub's own state folder, never one the shell names.
    assert "VAM_MCP_CONFIG" in clears and "VAM_MCP_CONFIG" not in sets
    assert Path(sets["VAM_MCP_VAM_ROOT"]) == vam.resolve()
    assert Path(sets["VAM_MCP_LEASE_FILE"]) == lease_path(vam.resolve())  # the REAL lease (F7)
    assert sets["VAM_MCP_SELF_PROVISION"] == "false"
    assert sets["VAM_MCP_PORT"] == "8760"  # the port the plugin's cfg dials
    assert "VAM_MCP_TOKEN" in clears  # the token goes through the carrier, never a variable
    assert not out.exists()  # it prints; it writes nothing


def test_test_env_keeps_the_test_hub_up_without_a_session(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # G10 of the 1.2.0 live run: with no proxy attached, a hub exits its linger after start
    # (120 s), before its first auto-update pass. test-env sets a day's linger and says why.
    from vam_mcp import shared_hub

    vam, _state = roots
    out = tmp_path / "e2e"
    assert _main("test-env", "--vam-root", str(vam), "--out", str(out)) == e2e.EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    assert e2e.LINGER_VARIABLE == shared_hub.ENV_LINGER  # the product's own name for it
    assert "$env:VAM_MCP_HUB_LINGER = '86400'" in lines
    said = lines.index("$env:VAM_MCP_HUB_LINGER = '86400'")
    why = [line for line in lines[:said] if line.startswith("#") and "LINGER" in line]
    assert why and any("120 s" in line for line in lines[:said])
    assert "VAM_MCP_HUB_LINGER" in (e2e.__doc__ or "")  # the runbook starts the hub with it


def test_test_env_says_auto_update_is_on_by_default_and_the_notice_phase_turns_it_off(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # G13 of the 1.2.0 live run: test-env and the runbook still said to write
    # `auto_update = true`, stale since D-095 (on by default), so a run that followed them never
    # tested the shipping default.
    vam, _state = roots
    out = tmp_path / "e2e"
    assert _main("test-env", "--vam-root", str(vam), "--out", str(out)) == e2e.EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    config = out.resolve() / "state" / "config.toml"
    default = "# Auto-update is on by default (D-095): for the auto-update phase, write nothing."
    at = lines.index(default)
    assert lines[at + 1 : at + 3] == [
        f"# The notification phase turns it off in the test hub's own file: {config}",
        "#   auto_update = false",
    ]
    assert not any("auto_update = true" in line for line in lines)
    doc = e2e.__doc__ or ""
    assert "auto_update = true" not in doc
    assert "`auto_update = false`" in doc and "on by default" in doc


def test_test_env_refuses_a_port_something_answers_on(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, _state = roots
    argv = ("test-env", "--vam-root", str(vam), "--out", str(tmp_path / "e2e"), "--port", "8765")
    assert _main(*argv, port_open=lambda port: port == 8765) == e2e.EXIT_CANNOT_RUN
    assert _main(*argv) == e2e.EXIT_OK


@pytest.mark.parametrize(
    ("listing", "running"),
    [
        ('"VaM.exe","1234","Console","1","2,000,000 K"\r\n', True),
        ('"vam.EXE","1","Console","1","1 K"\n', True),
        ("INFO: No tasks are running which match the specified criteria.\r\n", False),
        ('"VaM_Updater.exe","1","Console","1","1 K"\n', False),
    ],
)
def test_vam_running_reads_tasklist(listing: str, running: bool) -> None:
    assert e2e.parse_tasklist(listing) is running

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, listing, "")

    assert e2e.vam_running_now(run) is running


def test_vam_running_is_unknown_when_tasklist_fails() -> None:
    def failed(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, '"VaM.exe","1"\n', "error")

    def missing(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("tasklist")

    assert e2e.vam_running_now(failed) is None
    assert e2e.vam_running_now(missing) is None


# -- fix round 2 ----------------------------------------------------------------------------------

# N-1: a restored file keeps the protection it had; the snapshot's copies are owner-only.

CFG_KEY = "vam:BepInEx/config/vam.mcp.bridge.cfg"


@pytest.mark.parametrize(
    ("sddl", "owner_only"),
    [
        ("D:P(A;;FA;;;S-1-5-21-1-2-3-1001)", True),  # what auth.restrict_to_owner leaves
        ("D:AI(A;OICIID;FA;;;S-1-5-21-1-2-3-1001)", True),  # inherited from an owner-only folder
        ("D:P(A;;FA;;;S-1-5-21-1-2-3-1001)(A;;FR;;;S-1-5-21-1-2-3-1001)", True),
        ("D:AI(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;S-1-5-21-1-2-3-1001)", False),
        ("D:P(A;;FA;;;S-1-5-21-1-2-3-1001)(A;;FR;;;BU)", False),  # Users can read
        ("D:P(A;;FA;;;S-1-5-21-1-2-3-1001)(A;;FR;;;S-1-5-21-1-2-3-1002)", False),
        ("D:P(D;;FA;;;S-1-5-21-1-2-3-1002)(A;;FA;;;S-1-5-21-1-2-3-1001)", False),  # deny is odd
        ("D:P(D;;FA;;;S-1-5-21-1-2-3-1001)(A;;FA;;;S-1-5-21-1-2-3-1001)", False),  # one SID, deny
        ("D:P(A;;FA;;;SY)", False),  # an alias is no owner
        # A GitHub-hosted runner's user is the machine's built-in Administrator (Azure renames
        # RID 500 to `runneradmin`), which SDDL writes as the alias LA: one account, so owner-only.
        ("D:PAI(A;OICI;FA;;;LA)", True),
        ("D:P(A;;FA;;;LA)(A;;FR;;;S-1-5-21-1-2-3-1001)", False),  # two accounts
        ("D:P(A;;FA;;;BA)", False),  # the Administrators GROUP is not one account
        ("D:P(A;;FA;;;LG)", False),  # the built-in Guest is never the owner
        ("D:NO_ACCESS_CONTROL", False),  # a null DACL lets everyone in
        ("D:P", False),  # no access at all is not "the owner's"
        ("", False),
        (None, False),
    ],
)
def test_owner_only_reads_a_dacl(sddl: str | None, owner_only: bool) -> None:
    assert e2e.owner_only_sddl(sddl) is owner_only


def _restrict(path: Path) -> None:
    from vam_mcp import auth

    auth.restrict_to_owner(path)
    assert e2e.owner_only_now(path)  # a before-state that could fail (rule 7)


def test_a_restored_token_file_is_owner_only_again(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    cfg = vam / e2e.BRIDGE_CFG
    _restrict(cfg)
    assert not e2e.owner_only_now(vam / "vam-mcp" / "loaded.json")
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["protected"] == [CFG_KEY]
    # The snapshot's own copies sit in an owner-only folder.
    assert e2e.owner_only_now(snap)
    assert e2e.owner_only_now(snap / "files" / "vam" / e2e.BRIDGE_CFG)
    # The run replaces the cfg (a port edit): a new file takes its folder's ordinary ACL.
    cfg.unlink()
    _live_run(vam, state)
    assert not e2e.owner_only_now(cfg)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert cfg.read_bytes() == _cfg(8760, SECRET)
    assert e2e.owner_only_now(cfg)
    # Exactly as it was: a file that was not owner-only is not made so.
    assert not e2e.owner_only_now(vam / "vam-mcp" / "loaded.json")
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_OK
    assert SECRET not in capsys.readouterr().out


def test_verify_sees_a_lost_protection_and_restore_puts_it_back(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    cfg = vam / e2e.BRIDGE_CFG
    _restrict(cfg)
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    data = cfg.read_bytes()
    cfg.unlink()
    cfg.write_bytes(data)  # the same bytes, the protection gone
    assert not e2e.owner_only_now(cfg)
    capsys.readouterr()
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_FAILED
    assert f"unprotected {CFG_KEY}" in capsys.readouterr().out
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert e2e.owner_only_now(cfg) and cfg.read_bytes() == data


def test_a_restore_that_cannot_protect_a_file_fails(
    roots: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from vam_mcp import auth

    vam, state = roots
    cfg = vam / e2e.BRIDGE_CFG
    _restrict(cfg)
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    cfg.unlink()
    cfg.write_bytes(b"changed")
    monkeypatch.setattr(auth, "restrict_to_owner", lambda _path: None)  # best effort, failed
    capsys.readouterr()
    code = _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    out = capsys.readouterr().out
    assert code == e2e.EXIT_FAILED and f"unprotected {CFG_KEY}" in out
    assert SECRET not in out


@pytest.mark.parametrize("protected", ["vam:vam-mcp/loaded.json", ["vam:../x"], [1], None])
def test_restore_refuses_a_manifest_with_bad_owner_only_files(
    roots: tuple[Path, Path], tmp_path: Path, protected: object
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    path = snap / "manifest.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["protected"] = protected
    path.write_text(json.dumps(doc), encoding="utf-8")
    _live_run(vam, state)
    changed = (_tree(vam), _tree(state))
    code = _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert code == e2e.EXIT_CANNOT_RUN
    assert (_tree(vam), _tree(state)) == changed


def test_a_token_lands_only_in_an_owner_only_temp_file(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As auth.write_owner_only_json: the temp is locked down BEFORE the secret is copied in."""
    vam, state = roots
    cfg = vam / e2e.BRIDGE_CFG
    _restrict(cfg)
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    cfg.unlink()
    cfg.write_bytes(b"changed")
    real = shutil.copyfile
    seen: dict[str, bool] = {}

    def spy(src: Any, dst: Any, **kw: Any) -> Any:
        if Path(dst).name.endswith(".e2e-restore"):
            seen[Path(dst).name] = Path(dst).exists() and e2e.owner_only_now(Path(dst))
        return real(src, dst, **kw)

    monkeypatch.setattr(shutil, "copyfile", spy)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert seen == {"vam.mcp.bridge.cfg.e2e-restore": True}


def test_snapshot_refuses_a_copy_that_is_not_owner_only(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vam, state = roots
    real = e2e.owner_only_now
    snap = tmp_path / "snap"

    def copies_open(path: Path) -> bool:  # the folder is restricted, a copy did not inherit it
        return False if (snap / "files") in path.parents else real(path)

    monkeypatch.setattr(e2e, "owner_only_now", copies_open)
    assert _main("snapshot", *_scope(vam, state), "--into", str(snap), "--write") == 2
    assert not (snap / "manifest.json").exists()


def test_a_leftover_pattern_never_reaches_into_a_folder() -> None:
    state = e2e.SCOPES["state"]
    assert state.holds_file("update-check.json.k2j3h4.tmp")
    assert not state.holds_file("update-check.json.sub/x.tmp")  # "*" would cross the "/"
    assert not state.holds_file("hub-8760.log")


def test_snapshot_refuses_when_its_folder_cannot_be_made_owner_only(
    roots: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import auth

    vam, state = roots
    monkeypatch.setattr(auth, "restrict_to_owner", lambda _path: None)
    snap = tmp_path / "snap"
    assert _main("snapshot", *_scope(vam, state), "--into", str(snap), "--write") == 2
    assert not snap.exists() or not any(snap.iterdir())  # no token copy left behind


def _last(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out.strip().splitlines()[-1]


def test_discard_refuses_a_snapshot_no_restore_has_used(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R2-1: straight after `snapshot --write` the install IS identical, so verify alone would
    pass; but the snapshot is still the only way back. Refused, and kept."""
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_OK
    capsys.readouterr()
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert "no restore" in _last(capsys)
    assert (snap / "manifest.json").is_file()
    _live_run(vam, state)  # and during the run
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN and (snap / "manifest.json").is_file()
    # A dry-run restore is no restore.
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_DRY_RUN
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN and (snap / "manifest.json").is_file()


def test_a_restore_that_changes_nothing_leaves_the_snapshot_undeletable(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R3-1: `restore --write` by mistake before the run changes nothing, so it must not mark
    the snapshot; otherwise discard would delete the only way back before the run starts."""
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    capsys.readouterr()
    restore = ("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*restore) == e2e.EXIT_OK
    assert _last(capsys).startswith("NOTHING TO RESTORE")
    assert not (snap / e2e.RESTORED_MARKER).exists()
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert "no restore" in _last(capsys)
    assert (snap / "manifest.json").is_file()
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_OK


def test_a_restore_that_changes_nothing_leaves_an_earlier_marker_alone(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    restore = ("restore", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*restore) == e2e.EXIT_OK  # a real restore: it writes the marker
    marker = snap / e2e.RESTORED_MARKER
    first = marker.read_bytes()
    marker_ns = marker.stat().st_mtime_ns
    capsys.readouterr()
    assert _main(*restore) == e2e.EXIT_OK  # again: nothing left to do
    assert _last(capsys).startswith("NOTHING TO RESTORE")
    assert marker.read_bytes() == first and marker.stat().st_mtime_ns == marker_ns


def test_discard_deletes_a_snapshot_after_a_verified_restore(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    marker = json.loads((snap / e2e.RESTORED_MARKER).read_text(encoding="utf-8"))
    assert marker["manifest_sha256"] == _sha((snap / "manifest.json").read_bytes())
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap))
    assert _main(*argv) == e2e.EXIT_DRY_RUN and (snap / "manifest.json").is_file()
    capsys.readouterr()
    assert _main(*argv, "--write") == e2e.EXIT_OK
    assert not snap.exists()
    assert _last(capsys).startswith("DISCARDED")


def test_discard_re_verifies_after_the_restore(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    _write(vam, {"vam-mcp/loaded.json": b"changed again"})  # something wrote after the restore
    capsys.readouterr()
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_FAILED
    assert "kept" in _last(capsys) and (snap / "manifest.json").is_file()


@pytest.mark.parametrize(
    ("seam", "value"),
    [
        ("vam_running", True),
        ("vam_running", None),
        ("process_paths", None),
        ("process_paths", "bundle python"),
        ("port_open", True),
    ],
)
def test_discard_refuses_while_something_runs(
    roots: tuple[Path, Path], tmp_path: Path, seam: str, value: object
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    if value == "bundle python":
        python = str(vam / "vam-mcp" / "python.exe")
        answer: Any = lambda: [python]  # noqa: E731
    else:
        answer = lambda *_a: value  # noqa: E731
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv, "--test-port", "8760", **{seam: answer}) == e2e.EXIT_CANNOT_RUN
    assert (snap / "manifest.json").is_file()


@pytest.mark.parametrize("bad", ["missing", "torn", "other manifest"])
def test_discard_refuses_a_marker_that_does_not_match(
    roots: tuple[Path, Path], tmp_path: Path, bad: str
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    marker = snap / e2e.RESTORED_MARKER
    if bad == "missing":
        marker.unlink()
    elif bad == "torn":
        marker.write_text("{", encoding="utf-8")
    else:
        marker.write_text(json.dumps({"manifest_sha256": "0" * 64}), encoding="utf-8")
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert (snap / "manifest.json").is_file()


def test_discard_refuses_a_folder_holding_anything_else(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert (snap / e2e.RESTORED_MARKER).is_file()  # so the guard below is what refuses
    (snap / "notes.txt").write_bytes(b"mine")
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert (snap / "notes.txt").read_bytes() == b"mine" and (snap / "manifest.json").is_file()


@pytest.mark.parametrize(
    "extra", ["files/vam/vam-mcp/mine.txt", "files/state/notes.txt", "files/elsewhere/x.txt"]
)
def test_discard_refuses_a_copy_the_manifest_does_not_name(
    roots: tuple[Path, Path], tmp_path: Path, extra: str
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert (snap / e2e.RESTORED_MARKER).is_file()  # so the guard below is what refuses
    _write(snap, {extra: b"mine"})
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert (snap / extra).read_bytes() == b"mine"


def test_discard_refuses_a_folder_the_manifest_does_not_name(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert (snap / e2e.RESTORED_MARKER).is_file()  # so the guard below is what refuses
    (snap / "files" / "vam" / "kept-by-hand").mkdir()  # empty: a file check alone misses it
    capsys.readouterr()
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert "folder its manifest does not name" in _last(capsys)
    assert (snap / "files" / "vam" / "kept-by-hand").is_dir()


def test_discard_never_follows_a_junction_in_the_snapshot(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert (snap / e2e.RESTORED_MARKER).is_file()  # so the guard below is what refuses
    outside = tmp_path / "outside"
    _write(outside, {"precious.txt": b"keep me"})
    _junction(snap / "files" / "linked", outside)
    argv = ("discard", *_scope(vam, state), "--snapshot", str(snap), "--write")
    assert _main(*argv) == e2e.EXIT_CANNOT_RUN
    assert (outside / "precious.txt").read_bytes() == b"keep me"


# N-2: paths through a junction, either way round.


def test_running_from_matches_through_a_junction(tmp_path: Path) -> None:
    real = tmp_path / "VaMX"
    (real / "vam-mcp" / "python").mkdir(parents=True)
    (real / "vam-mcp" / "python" / "python.exe").write_bytes(b"MZ")
    link = tmp_path / "VaM link"
    _junction(link, real)
    via_link = str(link / "vam-mcp" / "python" / "python.exe")
    via_real = str(real / "vam-mcp" / "python" / "python.exe")
    assert e2e.running_from([via_link], real / "vam-mcp") == [via_link]
    assert e2e.running_from([via_real], link / "vam-mcp") == [via_real]
    assert e2e.running_from([str(tmp_path / "other.exe")], link / "vam-mcp") == []


def test_restore_refuses_a_hub_started_through_a_junction(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    _live_run(vam, state)
    link = tmp_path / "VaM link"
    _junction(link, vam)
    hub = str(link / "vam-mcp" / "python" / "python.exe")
    code = _main(
        "restore", *_scope(vam, state), "--snapshot", str(snap), "--write",
        process_paths=lambda: [hub],
    )  # fmt: skip
    assert code == e2e.EXIT_CANNOT_RUN


def test_the_live_process_list_reads_a_non_ascii_junction_path(tmp_path: Path) -> None:
    """By effect, on this machine: a process started through a junction whose name the console's
    code page cannot spell is found, by the name it was started by and by the real folder."""
    real = Path(sys.executable).parent
    link = tmp_path / "VaM \u00dc \u00f1 \u03a9 \u4e2d"
    _junction(link, real)
    child = subprocess.Popen(
        [str(link / Path(sys.executable).name), "-c", "input()"], stdin=subprocess.PIPE
    )
    try:
        paths = e2e.process_paths_now()
        assert paths is not None
        exact = [p for p in paths if "\u03a9 \u4e2d" in p]
        assert exact, "the junction path did not come back intact"
        assert e2e.running_from(exact, link) == exact
        assert e2e.running_from(exact, real) == exact
    finally:
        assert child.stdin is not None
        child.stdin.close()
        child.kill()
        child.wait()
        os.rmdir(link)  # the junction only: the venv it points at stays
    assert not os.path.lexists(link)
    assert Path(sys.executable).is_file()


# N-3: the evidence came from the test hub, or the run cannot be graded.

TEST_PID, NEW_PID, OWNER_PID = 4100, 4200, 999
HUB_TOKEN = "hubtok-" + "0123456789"


@pytest.fixture
def run_out(roots: tuple[Path, Path], tmp_path: Path) -> tuple[Path, Path, Path]:
    """A run's evidence as the test hub leaves it: the fetch log, the test hub's state file (the
    hub restarted into 1.2.1 as NEW_PID), and the carrier it wrote."""
    vam, state = roots
    _snapshot(vam, state, tmp_path / "snap")  # before the run: the owner's log as it was
    out = tmp_path / "e2e"
    python = str(vam / "vam-mcp" / "python" / "python.exe")
    test_state = str(out / "state")
    lines = [
        {"event": "loaded", "pid": TEST_PID, "exe": python, "state_dir": test_state},
        {"event": "fetch", "pid": TEST_PID, "url": "u", "status": 200, "size": 1},
    ]
    _write(
        out,
        {
            e2e.FETCH_LOG: "".join(json.dumps(x) + "\n" for x in lines).encode(),
            "state/hub-8760.json": json.dumps({"pid": NEW_PID, "token": HUB_TOKEN}).encode(),
        },
    )
    _write(vam, {e2e.CARRIER: json.dumps({"token": SECRET_RUN, "pid": NEW_PID}).encode()})
    return vam, state, out


def _check_run(vam: Path, out: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    """`check-run` on the run_out layout: the owner's state is roots' `LocalAppData/vam-mcp`, the
    snapshot sits beside `out`."""
    capsys.readouterr()
    state = out.parent / "LocalAppData" / "vam-mcp"
    snap = out.parent / "snap"
    code = _main(
        "check-run", "--vam-root", str(vam), "--out", str(out),
        "--state-dir", str(state), "--snapshot", str(snap),
    )  # fmt: skip
    text = capsys.readouterr().out
    assert SECRET_RUN not in text and HUB_TOKEN not in text  # never a token
    return code, text


def _add_lines(out: Path, *lines: dict[str, Any]) -> None:
    with (out / e2e.FETCH_LOG).open("a", encoding="utf-8") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")


def test_check_run_attributes_the_evidence_to_the_test_hub(
    run_out: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    vam, _state, out = run_out
    code, text = _check_run(vam, out, capsys)
    assert code == e2e.EXIT_OK and text.strip().splitlines()[-1].startswith("ATTRIBUTED")


@pytest.mark.parametrize(
    "case",
    [
        "owner state",  # a hub on the owner's state folder loaded the override
        "outside python",  # a Python outside the bundle loaded it
        "stray fetch",  # a fetch from a pid that never loaded it
        "carrier foreign",  # the carrier names a hub that is not the test hub
        "carrier gone",
        "carrier no pid",
        "no log",
        "nothing loaded",
        "torn line",
        "owner hub state",  # R2-2: the owner's hub runs (or ran and left its state file)
        "owner log grew",  # R2-2: the owner's hub served for a while and stopped again
        "owner log touched",
        "owner log appeared",
    ],
)
def test_check_run_cannot_grade_evidence_from_another_hub(
    run_out: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], case: str
) -> None:
    vam, state, out = run_out
    python = str(vam / "vam-mcp" / "python" / "python.exe")
    carrier = vam / e2e.CARRIER
    if case == "owner state":
        _add_lines(
            out, {"event": "loaded", "pid": OWNER_PID, "exe": python, "state_dir": str(state)}
        )
    elif case == "outside python":
        exe = str(out.parent / "src-checkout" / ".venv" / "python.exe")
        _add_lines(
            out, {"event": "loaded", "pid": OWNER_PID, "exe": exe, "state_dir": str(out / "state")}
        )
    elif case == "stray fetch":
        _add_lines(out, {"event": "fetch", "pid": OWNER_PID, "url": "u", "status": 200, "size": 1})
    elif case == "carrier foreign":
        carrier.write_text(json.dumps({"token": SECRET_RUN, "pid": OWNER_PID}), encoding="utf-8")
    elif case == "carrier gone":
        carrier.unlink()
    elif case == "carrier no pid":
        carrier.write_text(json.dumps({"token": SECRET_RUN, "pid": None}), encoding="utf-8")
    elif case == "no log":
        (out / e2e.FETCH_LOG).unlink()
    elif case == "nothing loaded":
        (out / e2e.FETCH_LOG).write_text("", encoding="utf-8")
    elif case == "owner hub state":
        _write(
            state, {"hub-8760.json": json.dumps({"pid": OWNER_PID, "token": HUB_TOKEN}).encode()}
        )
    elif case == "owner log grew":
        with (state / "hub-8760.log").open("ab") as f:
            f.write(b"served VaM for a while\n")
    elif case == "owner log touched":
        log = state / "hub-8760.log"
        os.utime(log, ns=(log.stat().st_atime_ns, log.stat().st_mtime_ns + 5_000_000_000))
    elif case == "owner log appeared":
        manifest = json.loads((out.parent / "snap" / "manifest.json").read_text("utf-8"))
        assert manifest["owner_hub"]["log"] is not None  # the fixture's log was there; so
        (state / "hub-8760.log").unlink()  # take the before-state where it was absent instead
        snap2 = out.parent / "snap2"
        _snapshot(vam, state, snap2)
        (out.parent / "snap").rename(out.parent / "snap-old")
        snap2.rename(out.parent / "snap")
        _write(state, {"hub-8760.log": b"a new hub started\n"})
    else:
        _add_lines(out)
        with (out / e2e.FETCH_LOG).open("a", encoding="utf-8") as f:
            f.write('{"event": "fet')
    code, text = _check_run(vam, out, capsys)
    assert code == e2e.EXIT_CANNOT_RUN
    assert text.strip().splitlines()[-1].startswith("CANNOT GRADE")


# G5 of the 1.2.0 live run: only `hub serve` runs are test hubs; other boot.py runs are listed.

CLI_PID, OLD_PID = 4300, 4400


def test_the_override_records_the_runs_own_command_words(
    served: tuple[Path, Path, Path],
) -> None:
    serve, module_dir, log = served
    assert e2e.run_served_check(serve, "1.2.1", module_dir) == []
    loaded = _log_events(log)[0]
    # served-check's argv: its words kept, the paths and the version never written.
    assert loaded["argv"] == ["served-check", "--serve", "?", "--version", "?", "--module-dir", "?"]
    assert str(serve) not in json.dumps(loaded["argv"])


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["hub", "serve"], ["hub", "serve"]),
        (["--boot-try", "1.2.1", "hub", "serve"], ["--boot-try", "?", "hub", "serve"]),
        (["call", "vam_health", "--args", "{}"], ["call", "vam_health", "--args", "?"]),
        (["--token", "x" * 43], ["--token", "?"]),  # a token's length never passes
        (["abc_" + "d" * 39], ["?"]),  # a long word is no command word
        (["a" * 33], ["?"]),
        (["C:\\VaM\\vam-mcp"], ["?"]),
        (["--version"], ["--version"]),
    ],
)
def test_the_override_keeps_only_plain_command_words(
    tmp_path: Path, argv: list[str], said: list[str]
) -> None:
    serve, log = tmp_path / "serve", tmp_path / "fetch-log.jsonl"
    module = tmp_path / "app"
    module.mkdir()
    for name, data in e2e.override_entries("1.2.0", serve, log):
        (module / name.rsplit("/", 1)[1]).write_bytes(data)
    code = "import os, site; site.addsitedir(os.environ['E2E_DIR'])"  # argv: what follows -c
    env = {**os.environ, "E2E_DIR": str(module)}
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT / "src"), env.get("PYTHONPATH")) if p)
    subprocess.run([sys.executable, "-c", code, *argv], env=env, check=True)
    loaded = _log_events(log)[0]
    assert loaded["event"] == "loaded" and loaded["argv"] == said
    assert "x" * 43 not in log.read_text(encoding="utf-8")


def _loaded(pid: int, vam: Path, out: Path, argv: Any = ("hub", "serve")) -> dict[str, Any]:
    event = {
        "event": "loaded",
        "pid": pid,
        "exe": str(vam / "vam-mcp" / "python" / "python.exe"),
        "state_dir": str(out / "state"),
    }
    if argv is not None:
        event["argv"] = list(argv) if isinstance(argv, tuple) else argv
    return event


def test_check_run_lists_other_boot_runs_apart_from_the_test_hubs(
    run_out: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    vam, _state, out = run_out
    _add_lines(
        out,
        _loaded(CLI_PID, vam, out, ["--version"]),
        _loaded(CLI_PID + 1, vam, out, ["hub", "stop"]),
        _loaded(NEW_PID, vam, out, ["--boot-try", "?", "hub", "serve"]),
    )
    problems, hubs, others = e2e.attribute_run(vam, out, 8760)
    assert problems == []
    assert hubs == [TEST_PID, NEW_PID]  # the fixture's TEST_PID loaded with no argv: a hub
    assert others == [CLI_PID, CLI_PID + 1]
    code, text = _check_run(vam, out, capsys)
    assert code == e2e.EXIT_OK
    assert f"test hub pids [{TEST_PID}, {NEW_PID}]" in text
    assert f"other runs [{CLI_PID}, {CLI_PID + 1}]" in text


@pytest.mark.parametrize(
    "case", ["cli fetched", "cli wrote the carrier", "cli outside python", "cli owner state"]
)
def test_a_run_that_is_no_hub_still_counts_against_attribution(
    run_out: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], case: str
) -> None:
    vam, state, out = run_out
    cli = _loaded(CLI_PID, vam, out, ["--version"])
    if case == "cli fetched":
        _add_lines(out, cli, {"event": "fetch", "pid": CLI_PID, "url": "u", "status": 200})
    elif case == "cli wrote the carrier":
        _add_lines(out, cli)
        (vam / e2e.CARRIER).write_text(json.dumps({"token": SECRET_RUN, "pid": CLI_PID}), "utf-8")
    elif case == "cli outside python":
        _add_lines(out, {**cli, "exe": str(out.parent / "elsewhere" / "python.exe")})
    else:
        _add_lines(out, {**cli, "state_dir": str(state)})
    code, text = _check_run(vam, out, capsys)
    assert code == e2e.EXIT_CANNOT_RUN, text
    assert text.strip().splitlines()[-1].startswith("CANNOT GRADE")


def test_the_snapshot_records_the_owners_hub_log(roots: tuple[Path, Path], tmp_path: Path) -> None:
    from vam_mcp import shared_hub

    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    owner = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))["owner_hub"]
    env = {"VAM_MCP_STATE_DIR": str(state)}
    log = shared_hub.log_path(env, 8760)  # the product's own name for it
    assert owner == {
        "port": 8760,
        "log": {"size": log.stat().st_size, "mtime_ns": log.stat().st_mtime_ns},
    }
    assert e2e.owner_hub_files(state, 8760) == (shared_hub.state_path(env, 8760), log)


def test_check_run_refuses_a_snapshot_of_another_state_folder(
    run_out: tuple[Path, Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vam, state, out = run_out
    other = tmp_path / "other-state"
    other.mkdir()
    for name in ("hub-8760.log",):  # the same trace, so only the root check can refuse it
        shutil.copy2(state / name, other / name)
    capsys.readouterr()
    code = _main(
        "check-run", "--vam-root", str(vam), "--out", str(out),
        "--state-dir", str(other), "--snapshot", str(tmp_path / "snap"),
    )  # fmt: skip
    assert code == e2e.EXIT_CANNOT_RUN
    assert "the snapshot's state root" in _last(capsys)


@pytest.mark.parametrize(
    "owner_hub",
    [
        "missing",
        {"port": "8760", "log": None},
        {"port": True, "log": None},
        {"port": 8760, "log": {"size": -1, "mtime_ns": 0}},
        {"port": 8760, "log": {"size": 1}},
        [8760],
    ],
)
def test_a_snapshot_with_a_bad_owner_hub_record_is_refused(
    roots: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str], owner_hub: object
) -> None:
    vam, state = roots
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    path = snap / "manifest.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if owner_hub == "missing":
        del doc["owner_hub"]
    else:
        doc["owner_hub"] = owner_hub
    path.write_text(json.dumps(doc), encoding="utf-8")
    capsys.readouterr()
    assert _main("verify", *_scope(vam, state), "--snapshot", str(snap)) == e2e.EXIT_CANNOT_RUN
    last = _last(capsys)
    assert "owner hub record" in last or "no readable snapshot" in last


def test_check_run_accepts_the_carrier_of_the_hub_that_loaded_the_override(
    run_out: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    vam, _state, out = run_out
    (out / "state" / "hub-8760.json").unlink()  # the hub has stopped since
    (vam / e2e.CARRIER).write_text(json.dumps({"token": SECRET_RUN, "pid": TEST_PID}), "utf-8")
    assert _check_run(vam, out, capsys)[0] == e2e.EXIT_OK


# N-4: every file the update code writes into the state folder.


def test_restore_removes_every_update_file_a_run_leaves_in_the_state_folder(
    roots: tuple[Path, Path], tmp_path: Path
) -> None:
    vam, state = roots
    before = _tree(state)
    snap = tmp_path / "snap"
    _snapshot(vam, state, snap)
    left = {
        e2e.AUTO_UPDATE_PENDING: b'{"rolled_back_from": ["1.2.1"]}',
        e2e.UPDATE_APPLY_LOCK: b"",
        e2e.UPDATE_CHECK_LOCK: b"",
        e2e.UPDATE_CHECK_LOCK + ".stale-0a1b2c3d": b"",
        e2e.UPDATE_CHECK_STATE + ".k2j3h4.tmp": b"{",  # a killed writer's temp file
        e2e.AUTO_UPDATE_STATE + ".k2j3h4.tmp": b"{",
        e2e.CONFIG_TOML + ".k2j3h4.tmp": b"auto_update = true\n",
    }
    _write(state, left)
    assert _main("restore", *_scope(vam, state), "--snapshot", str(snap), "--write") == 0
    assert _tree(state) == before


def test_this_modules_tmp_path_inherits_like_a_profile_folder(tmp_path: Path) -> None:
    # The 1.2.0 release run: pytest's own tmp_path is a private (0o700) folder, and on a GitHub
    # runner a folder made inside one carries EXPLICIT SYSTEM / Administrators / OWNER RIGHTS
    # entries, which `icacls /inheritance:r` keeps, so no snapshot there could be owner-only. A
    # user's VaM and %LOCALAPPDATA% folders inherit; this module's tmp_path must too.
    sddl = e2e.dacl_sddl(tmp_path)
    assert sddl is not None and not sddl.startswith("D:P")
    aces = re.findall(r"\(([^()]*)\)", sddl)
    assert aces and all("ID" in ace.split(";")[1] for ace in aces), sddl


def test_a_folder_named_by_its_short_8dot3_name_is_the_same_folder(tmp_path: Path) -> None:
    # The 1.2.0 release run: a GitHub runner's TEMP is C:\Users\RUNNER~1\..., so a snapshot's
    # resolved root and the same folder as typed differed, and check-run refused its own run.
    import ctypes

    folder = tmp_path / "a long folder name"
    folder.mkdir()
    buf = ctypes.create_unicode_buffer(1024)
    assert ctypes.windll.kernel32.GetShortPathNameW(str(folder), buf, 1024)
    short = buf.value
    if short == str(folder):
        pytest.skip("this volume makes no 8.3 names")
    assert e2e._same_folder(short, folder) and e2e._same_folder(folder, short)
    assert not e2e._same_folder(short, tmp_path)
