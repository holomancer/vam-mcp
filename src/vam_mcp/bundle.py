# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The self-contained release bundle: where it is, its version pointer, and how vam-mcp starts
itself again (update-channel spec 5 and 5.1).

THE LAYOUT. The release zip is extracted into the VaM folder:

    <VaM>/vam-mcp/python/         python.org's embeddable CPython, its `._pth` as shipped
    <VaM>/vam-mcp/boot.py         stable: picks the version and runs vam_mcp from app/<version>
    <VaM>/vam-mcp/current.json    {"version": "<version>"} (and "previous", once an update ran)
    <VaM>/vam-mcp/app/<version>/  vam_mcp and its dependencies
    <VaM>/vam-mcp/in-use/<version>/<pid>-<created>  each live process's version (G-076)

An AI app starts the hub as `python\\python.exe boot.py`, and that line never changes across
updates: an update unpacks a new `app/<version>/` and flips `current.json`.

STARTING AGAIN. The spike (spec 5.1) found the daemon spawned with `sys.executable -m vam_mcp`.
In a bundle that skips `boot.py`, so nothing puts `app/<version>` on the path: "No module named
vam_mcp", and every session degraded to one tool. :func:`self_command` is the one way vam-mcp starts
itself (the daemon, `vam-mcp call`, the snippets `connect` prints), and `tests/test_bundle.py`
fails if another place spells it out.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from vam_mcp.procs import UNKNOWN as UNKNOWN  # re-exported: the in-use markers' process check
from vam_mcp.procs import process_started as process_started
from vam_mcp.updater import plain_version

#: The bundle's folder inside the VaM folder, and its parts.
BUNDLE_DIR = "vam-mcp"
PYTHON_DIR = "python"
BOOT_NAME = "boot.py"
CURRENT_NAME = "current.json"
APP_DIR = "app"


@dataclass(frozen=True)
class Bundle:
    """A release bundle. ``python`` is its interpreter, ``boot`` its entry point."""

    root: Path
    vam_root: Path
    python: Path
    boot: Path

    @property
    def app(self) -> Path:
        return self.root / APP_DIR

    @property
    def current(self) -> Path:
        return self.root / CURRENT_NAME


def find_bundle(executable: str | None = None) -> Bundle | None:
    """The bundle ``executable`` (default: this process's interpreter) belongs to, or None.

    A bundle's Python sits in `<VaM>/vam-mcp/python/` with the embeddable distribution's `._pth`
    beside it, and the folder above holds `boot.py` and `app/`. All four are required, so a Python
    that merely has a `._pth` (another embeddable install) is not taken for ours.
    """
    python = Path(os.path.abspath(sys.executable if executable is None else executable))
    folder = python.parent
    root = folder.parent
    if folder.name.lower() != PYTHON_DIR or root.name.lower() != BUNDLE_DIR:
        return None
    if not any(folder.glob("python*._pth")):
        return None
    boot = root / BOOT_NAME
    if not boot.is_file() or not (root / APP_DIR).is_dir():
        return None
    return Bundle(root=root, vam_root=root.parent, python=python, boot=boot)


def self_command(executable: str | None = None) -> list[str]:
    """The command that starts vam-mcp again: ``[python, boot.py]`` in a bundle, so the version
    `current.json` names runs; ``[python, "-m", "vam_mcp"]`` anywhere else."""
    found = find_bundle(executable)
    if found is not None:
        return [str(found.python), str(found.boot)]
    return [sys.executable if executable is None else executable, "-m", "vam_mcp"]


#: A path a Windows shell (cmd or PowerShell) takes as one word without quotes.
_BARE_WORD = re.compile(r"[A-Za-z0-9_.:\\/-]+", re.ASCII)


def shell_command(paths: Sequence[str], tail: str = "") -> str:
    """A command line a PERSON pastes into a terminal: ``paths`` (the program, and the script it
    runs, if any), then ``tail`` (the arguments, as written). THE rule for every command line the
    hub shows a person (review round 2 of the 1.2.0 update wording):

    * a path no character of which needs quoting is shown bare, so the line runs as-is in both
      PowerShell and cmd (#311 review: quoted only where a path needs it);
    * when a path must be quoted, the line is for PowerShell, the shell our docs send people to:
      the path goes in single quotes, inside which PowerShell expands nothing (in double quotes a
      `$` or a backtick in the path would, review round 3: `Joe$Home` ran another file), with any
      `'` doubled; and the line starts with `& `, PowerShell's call operator, without which it
      reads a line that starts with a quoted string as a value and the next word as a parse error
      ("Unexpected token"). cmd has neither the call operator nor single quotes, so such a line is
      PowerShell's only.
    """
    words = [p if _BARE_WORD.fullmatch(p) else "'" + p.replace("'", "''") + "'" for p in paths]
    line = " ".join(words)
    if words != list(paths):
        line = f"& {line}"
    return f"{line} {tail}" if tail else line


def command_line(*args: str) -> str:
    """How a PERSON runs a vam-mcp command from this install, for a message to show them: the
    release bundle has no `vam-mcp` command (its build strips every .exe but Python's), so there it
    is the bundle's own Python and boot.py by their real paths (:func:`shell_command`); `vam-mcp
    ...` anywhere else (review of #310, I2)."""
    found = find_bundle()
    tail = " ".join(args)
    if found is None:
        return f"vam-mcp {tail}"
    return shell_command((str(found.python), str(found.boot)), tail)


def python_command_line(tail: str) -> str:
    """How a PERSON runs THIS process's own Python with arguments ``tail`` (:func:`shell_command`):
    the one interpreter that has this VaM MCP installed, whatever is on PATH."""
    return shell_command((sys.executable,), tail)


def module_command_line(*args: str) -> str:
    """How a PERSON runs a vam-mcp command with THIS process's own Python, for an install that may
    have no `vam-mcp` on PATH (a source checkout's or pip's environment): `<python> -m vam_mcp
    ...` (:func:`python_command_line`). The release bundle's own form is :func:`command_line`
    (review round 1 of the 1.2.0 update wording, I1)."""
    return python_command_line("-m vam_mcp " + " ".join(args))


def readable_command() -> str:
    """:func:`command_line`'s command for the CLI's own help (its argparse `prog`): every `usage:`
    line and argparse error starts with it, so it stays what to type (:func:`shell_command`)."""
    found = find_bundle()
    if found is None:
        return "vam-mcp"
    return shell_command((str(found.python), str(found.boot)))


def _pointer(bundle: Bundle) -> dict[str, object]:
    try:
        doc = json.loads(bundle.current.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _plain(value: object) -> str | None:
    """``value`` when it is a version in its plain form (what a folder under `app/` is named)."""
    if not isinstance(value, str):
        return None
    plain = plain_version(value)
    return value if plain == value else None


def read_current(bundle: Bundle) -> str | None:
    """The version `current.json` names; None when it is missing, damaged or not plain. Whether
    that version's folder is complete is `boot.py`'s question, not this one's."""
    return _plain(_pointer(bundle).get("version"))


def read_previous(bundle: Bundle) -> str | None:
    """The version `current.json` names as the one before (what a rollback goes back to)."""
    return _plain(_pointer(bundle).get("previous"))


#: How long a replace of `current.json` is retried while a reader holds it open, in seconds.
#: Windows refuses to replace a file any process has open without delete sharing, and boot.py
#: reads it on every start (antivirus may too); such a read lasts milliseconds. The lease file's
#: retry is the same shape, measured there (G-045, D-064).
REPLACE_RETRY_S = 1.0
_REPLACE_STEP_S = 0.01


def replace_retrying(source: str, target: Path) -> None:
    """`os.replace`, retried for :data:`REPLACE_RETRY_S` while a reader holds ``target`` open
    (`current.json` here, and the daily check's state file, G-064). Raises the last
    PermissionError once the time is up."""
    deadline = time.monotonic() + REPLACE_RETRY_S
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_REPLACE_STEP_S)


def set_current(bundle: Bundle, version: str, *, previous: str | None = None) -> None:
    """Name ``version`` current, atomically: a unique file beside it, then a replace, so `boot.py`
    reads the old pointer or the new one, never half of one. ``previous`` is remembered for a
    rollback. Raises ValueError for a version that is not plain (nothing is written)."""
    if _plain(version) is None or (previous is not None and _plain(previous) is None):
        raise ValueError("current.json names plain versions only")
    doc: dict[str, str] = {"version": version}
    if previous is not None:
        doc["previous"] = previous
    # Not tempfile.mkstemp: on Windows it retries a PermissionError ten thousand times, which in
    # a folder the user cannot write (Program Files) is a long hang rather than an error.
    tmp = str(bundle.root / f"{CURRENT_NAME}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(doc) + "\n")
        replace_retrying(tmp, bundle.current)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# -- which versions live processes run from (G-076, option b) -------------------------------------
#
# Every process a bundle starts (boot.py's entry, `vam_mcp.__main__`: the daemon, each AI app's
# proxy, the CLI) writes `in-use/<version>/<pid>-<creation time>` beside `app/`, and removes it at
# a clean exit. A file lock is no protection (a library a live process had loaded was deleted in
# the spike, spec 5.1), so `update_apply.prune` reads these instead. A marker counts only while
# that pid runs AND was created at that time: Windows reuses pids, and a reused one must neither
# keep a stale marker alive nor kill a live one. Outside `app/`, so replacing a version's folder
# (G-071) never takes its markers with it.

#: The markers' folder, in the bundle root.
IN_USE_DIR = "in-use"
#: A marker's name: the pid, then its creation time in FILETIME ticks.
_MARKER = re.compile(r"([1-9][0-9]{0,9})-([1-9][0-9]{0,19})", re.ASCII)


# `process_started` and `UNKNOWN` (a marker with that pid COUNTS: a version is never deleted on a
# guess) are `procs`', the one rule every process check here shares (#312 review, minor 1).
def mark_in_use(bundle: Bundle, version: str, *, pid: int | None = None) -> Path | None:
    """Record that ``pid`` (default: this process) runs from ``version``: written to a unique
    file, then renamed, so a reader sees a whole marker or none. None when the process is not
    running or Windows will not say when it started (nothing is written)."""
    pid = os.getpid() if pid is None else pid
    started = process_started(pid)
    if started is None or started == UNKNOWN:
        return None
    folder = bundle.root / IN_USE_DIR / version
    marker = folder / f"{pid}-{started}"
    doc = json.dumps({"pid": pid, "started": started, "version": version}) + "\n"
    for attempt in range(3):
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f".{marker.name}.{secrets.token_hex(4)}.tmp"
        try:
            tmp.write_text(doc, encoding="utf-8", newline="\n")
            os.replace(tmp, marker)
            return marker
        except FileNotFoundError:
            # A prune removed the (then empty) folder between the mkdir and the write.
            if attempt == 2:
                raise
    return None  # unreachable


def release_in_use(marker: Path) -> None:
    """Remove a marker at a clean exit, and its version's folder if that was the last one."""
    with contextlib.suppress(OSError):
        marker.unlink()
    with contextlib.suppress(OSError):
        marker.parent.rmdir()  # only when empty


def live_versions(bundle: Bundle) -> set[str]:
    """The versions a live process runs from, by their markers. A stale marker (its pid is not
    running, or runs a process created at another time) is deleted, and so is a folder left
    empty; a file that is not a marker (one being written) is left alone."""
    live: set[str] = set()
    try:
        folders = [p for p in (bundle.root / IN_USE_DIR).iterdir() if p.is_dir()]
    except OSError:
        return live
    for folder in folders:
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            m = _MARKER.fullmatch(entry.name)
            if m is None:
                continue
            state = process_started(int(m.group(1)))
            if state == UNKNOWN or state == int(m.group(2)):
                live.add(folder.name)
            else:
                with contextlib.suppress(OSError):
                    entry.unlink()
        with contextlib.suppress(OSError):
            folder.rmdir()  # only when empty
    return live


def running_version(bundle: Bundle, *, module_file: str | None = None) -> str | None:
    """The `app/<version>` THIS process's vam_mcp was imported from (``module_file``, default
    `vam_mcp.__file__`), or None when it does not run from ``bundle``'s app folder.

    Both sides are RESOLVED (#312 review, minor 2): a bundle reached through a junction, a subst
    drive or an 8.3 name names one folder two ways, and an abspath comparison silently wrote no
    marker for it."""
    import vam_mcp

    source = vam_mcp.__file__ if module_file is None else module_file
    folder = Path(os.path.realpath(source)).parent.parent
    if os.path.normcase(str(folder.parent)) != os.path.normcase(os.path.realpath(bundle.app)):
        return None
    return _plain(folder.name)


def claim_in_use() -> Path | None:
    """At the start of a process a bundle runs (`vam_mcp.__main__`): mark the version it runs
    from, and remove the marker at a clean exit. Best effort: a process that cannot write it
    still runs (a marker a killed process leaves is stale, and the next prune deletes it)."""
    import atexit
    import logging

    try:
        found = find_bundle()
        version = running_version(found) if found is not None else None
        if found is None or version is None:
            return None
        marker = mark_in_use(found, version)
    except Exception:  # noqa: BLE001 - never stops vam-mcp from starting
        logging.getLogger(__name__).debug("could not mark the version in use", exc_info=True)
        return None
    if marker is not None:
        atexit.register(release_in_use, marker)
    return marker
