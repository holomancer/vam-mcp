# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Keep tests from writing a real VaM install's link files -- by PREVENTION, never by restore.

The two writers of those files are guarded in this process: `auth.write_owner_only_json` (behind
`write_bridge_info`, the hub's token file) and `configure.write_bridge_cfg` (the plugin's config),
including the name `cli` imported. A guarded path raises instead of being written.

Nothing is snapshotted or put back. The user's live hub rewrites `bridge_info.json` whenever it
starts, and a restore cannot tell that write from a test's: the old restoring guard reverted a live
hub's fresh token and locked VaM out of it (live finding 2026-11-18). See tests/conftest.py.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def guard_link_files(monkeypatch: pytest.MonkeyPatch, files: Iterable[Path]) -> None:
    """Make every write to `files` through the two link-file writers -- and every removal of the
    hub's token file -- raise, for one test."""
    from vam_mcp import auth, cli, configure

    guarded = {_key(f) for f in files}
    if not guarded:
        return

    def refuse(path: Path | str) -> None:
        if _key(path) in guarded:
            raise AssertionError(
                f"a test tried to write a REAL VaM install's link file: {path}. Point the test "
                "at a temporary VaM folder instead."
            )

    real_json = auth.write_owner_only_json
    real_cfg = configure.write_bridge_cfg
    real_remove = auth.remove_owner_only_file

    def guarded_json(dest: Path, doc: Mapping[str, object]) -> Path:
        refuse(dest)
        return real_json(dest, doc)

    def guarded_cfg(path: Path, text: str) -> None:
        refuse(path)
        real_cfg(path, text)

    def guarded_remove(path: Path) -> None:
        refuse(path)
        real_remove(path)

    monkeypatch.setattr(auth, "write_owner_only_json", guarded_json)
    monkeypatch.setattr(auth, "remove_owner_only_file", guarded_remove)
    monkeypatch.setattr(configure, "write_bridge_cfg", guarded_cfg)
    monkeypatch.setattr(cli, "write_bridge_cfg", guarded_cfg)


def guard_plugin_files(monkeypatch: pytest.MonkeyPatch, roots: Iterable[Path]) -> list[str]:
    """Make the plugin update's one writer, one remover and its lease seams raise for any path in
    a real install (its staged, kept and installed DLLs, and the lease beside it), for one test.

    Returns the list of HITS. Raising is not enough on its own (review M3): the hub's applier
    hook catches every exception, so a refusal inside it is swallowed. conftest fails the test
    with whatever this list holds once it ends."""
    from vam_mcp import plugin_update

    hits: list[str] = []
    guarded = [_key(r) for r in roots]
    if not guarded:
        return hits

    def refuse(path: Path, what: str) -> None:
        key = _key(path)
        if any(key == r or key.startswith(r.rstrip("\\/") + os.sep) for r in guarded):
            hits.append(f"{what}: {path}")
            raise AssertionError(
                f"a test tried to {what} in a REAL VaM install: {path}. Point the test at a "
                "temporary VaM folder instead."
            )

    real_write = plugin_update._write_atomic
    real_remove = plugin_update._remove
    real_take = plugin_update._take_lease
    real_give = plugin_update._give_back

    def guarded_write(path: Path, data: bytes) -> None:
        refuse(path, "change a plugin file")
        real_write(path, data)

    def guarded_remove(path: Path) -> None:
        refuse(path, "change a plugin file")
        real_remove(path)

    def guarded_take(lease_file: Path, *a: Any) -> Any:
        refuse(lease_file, "take the VaM lease")
        return real_take(lease_file, *a)

    def guarded_give(lease_file: Path, session: str) -> None:
        refuse(lease_file, "release the VaM lease")
        real_give(lease_file, session)

    monkeypatch.setattr(plugin_update, "_write_atomic", guarded_write)
    monkeypatch.setattr(plugin_update, "_remove", guarded_remove)
    monkeypatch.setattr(plugin_update, "_take_lease", guarded_take)
    monkeypatch.setattr(plugin_update, "_give_back", guarded_give)
    return hits


def real_install_roots(environ: Mapping[str, str] | None = None) -> list[Path]:
    """Every REAL VaM install on this machine (none on CI)."""
    from vam_mcp.configure import default_candidates, explicit_vam_root, looks_like_vam_root

    source: Mapping[str, Any] = os.environ if environ is None else environ
    clean = {k: v for k, v in source.items() if not k.startswith("VAM_MCP_")}
    candidates = list(default_candidates(clean))
    named = explicit_vam_root(source)  # an install in an unusual place, named by the operator
    if named is not None:
        candidates.append(named)
    return [p for p in candidates if looks_like_vam_root(p)]


def real_install_link_files(environ: Mapping[str, str] | None = None) -> list[Path]:
    """The link files of every REAL VaM install on this machine (none on CI)."""
    from vam_mcp.configure import bridge_cfg_path

    files: list[Path] = []
    for root in real_install_roots(environ):
        files.append(bridge_cfg_path(root))
        files.append(root / "claude_mcp" / "bridge_info.json")
    return files
