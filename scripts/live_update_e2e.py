# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The 1.2 update channel's live end-to-end run on a real VaM folder (spec E2 and F7, plan Task 14).

The run itself is done by hand, under the real VaM lease, with the owner's own hub stopped. This
script gives it the parts that must be exact, each its own subcommand:

    prepare --out DIR [--embed-zip ZIP] [--test-version V]
        Build, from THIS checkout and writing only under DIR: the release zips of this version
        (`release-<v>/`), the same for a test release one patch newer (`release-<t>/`, built from
        a copy of the sources with only the version changed), the test release as the hub will be
        served it (`serve/`), and the TEST bundle (`test-bundle/vam-mcp-<v>-win64-E2E-TEST.zip`):
        this version's release zip plus a fetch override. Then it checks that no release zip holds
        the override, that the test bundle holds it exactly in `vam-mcp/app/<v>/`, and that the
        real updater, with the override loaded the way `boot.py` loads it, accepts the served
        release (both assets verified, the plugin's version and the release's protocol read
        back). `prepare.json` records every file built and its sha256. Needs uv, the .NET SDK the
        plugin's stand-in names, and python.org's embeddable Python (pinned; downloaded unless
        `--embed-zip` names a copy). Never reads or writes a VaM folder, and refuses a DIR inside
        this checkout or a VaM folder.
    check-zips ZIP [ZIP ...]
        Refuse any zip that holds a fetch override (by name, in any folder, or by its marker),
        looking inside the archives it holds too (the `.mcpb`, a wheel).
    test-env --vam-root VAM --out DIR [--port N]
        Print (never write) the PowerShell lines that start the test hub isolated, as spec E2
        asks: its own state folder `DIR/state` (its config.toml, auto-update.json, update check,
        trust file and attach file), the VaM folder named so its token goes to the carrier rather
        than the plugin's config, self-provisioning off, and the REAL lease file (F7). The port
        is the one the plugin's BepInEx config dials (else 8760); refused while anything answers
        there, since the owner's hub must be stopped first. It also sets VAM_MCP_HUB_LINGER to a
        day: with no AI app attached, a hub stops 120 s after it starts, before its first pass.
    snapshot --vam-root VAM --state-dir STATE --into DIR [--write]
        Record the sha256 of every file the live run can change (`SCOPES`) and copy them to DIR:
        under VAM, the `vam-mcp` folder, the plugin, its BepInEx config and the hub's token
        carrier; under STATE (the OWNER'S hub state folder, `%LOCALAPPDATA%\\vam-mcp` unless
        VAM_MCP_STATE_DIR moved it), every file the update code writes there (config.toml,
        auto-update.json and its pending-rollback record, update-check.json, both update locks,
        and a killed writer's temp files). Also records which files were owner-only (the cfg, the
        carrier). DIR is made owner-only before any copy lands in it: the copies hold the link
        token. Hashes and paths only: no file's contents are ever printed. Reads both roots only.
    verify --vam-root VAM --state-dir STATE --snapshot DIR
        Compare those files with a snapshot, file by file and folder by folder, and each
        owner-only file's protection.
    restore --vam-root VAM --state-dir STATE --snapshot DIR [--write] [--test-port N]
        Put them back exactly: remove what was added (a file absent at the snapshot is deleted),
        write back what was changed or removed (each whole or not at all), then verify. Refused
        while VaM runs, while a program runs from `<VaM>/vam-mcp` (the test hub's Python), while
        `--test-port` answers, or when any of that cannot be told. A file that was owner-only is
        written back owner-only (`auth.restrict_to_owner`, before its contents land). Safe to run
        again after a stop. The manifest's every path is checked before anything is touched.
    check-run --vam-root VAM --out DIR --state-dir STATE --snapshot SNAP [--port N]
        Was the run's evidence written by the test hub alone? Reads `DIR/fetch-log.jsonl` (each
        run that loaded the override names its Python, its state folder and its command words;
        only `hub serve` runs are test hubs, the other boot.py commands are listed apart) and
        the pid in the carrier and in the test hub's state file (never a token). Then the
        OWNER'S hub: its state file in STATE must be absent, and its log as the snapshot
        recorded it (size and mtime), since that hub leaves no other trace once it stops. Exit 0
        ATTRIBUTED, or 2 CANNOT GRADE when another hub loaded the override, any run that is no
        hub fetched or wrote the carrier, or the owner's hub ran (a peer session's read can
        start it).
    discard --vam-root VAM --state-dir STATE --snapshot DIR [--write] [--test-port N]
        Delete a snapshot (its copies hold the link token) once it has done its job: a verified
        `restore --write` that put something back left `restored.json` in it (a restore with
        nothing to do leaves none), the install still matches it now, and nothing that could
        write runs (as for restore). Refused straight after `snapshot`, when it is still the
        only way back; refused for a folder holding anything its manifest does not name, or any
        link.

`snapshot`, `restore` and `discard` are dry runs unless `--write` is given: they print what they
would do and change nothing. Never in scope: `<VaM>/claude_coord/vam_lease.json`, the lease every
session shares.

THE FETCH OVERRIDE (F7). The product has no network seam for this and gets none. `boot.py` runs
`site.addsitedir(<VaM>/vam-mcp/app/<v>)`, which runs any `.pth` line in that folder that starts
with `import`, as pywin32's own `.pth` does. The test bundle alone adds `zz_vam_mcp_e2e_fetch.pth`
and `vam_mcp_e2e_fetch.py` there. Before vam_mcp's own modules load, that module replaces
`vam_mcp.updater.release_fetch` with one that answers GitHub's "latest release" URL and this
repo's release downloads from `serve/`, and anything else with 404. Every request, and the load
itself, is logged to `fetch-log.jsonl` beside `serve/`: the evidence that the hub under test used
the override. The test release's own app folder has no override, so once the hub runs the test
release it asks the real GitHub, as an installed release would.

EXIT CODES (evidence rule 8): 0 done and checked; 1 a check ran and FAILED (a release zip holds
the override, the served release is refused, a restore left differences); 2 CANNOT RUN (bad
arguments, a missing file or tool, no network, a refused folder, VaM or the test hub running or
not knowable, any unexpected error: nothing was checked); 3 DRY RUN (nothing was changed). The
printed verdict's first word says the same, on one line.

How Task 14 runs it (all but `prepare` while holding the real VaM lease, the owner's hub stopped;
S is the owner's state folder, `%LOCALAPPDATA%\\vam-mcp`; <snap> is <dir>/snapshot):

    python scripts/live_update_e2e.py prepare --out <dir>
    python scripts/live_update_e2e.py snapshot --vam-root <VaM> --state-dir S --into <dir>/snapshot
    python scripts/live_update_e2e.py snapshot ... --write
    python scripts/live_update_e2e.py test-env --vam-root <VaM> --out <dir>
    ... ask the PEER sessions (not the user) to stay off every vam tool until restore is done:
    ... the lease refuses their changes, but a read still starts the owner's hub, which takes
    ... the port in the restart window and writes its own carrier (check-run catches that) ...
    ... in a PowerShell with those lines: extract <dir>/test-bundle/*.zip into <VaM>, start the
    ... bundle's hub (with test-env's VAM_MCP_HUB_LINGER line, or it stops before its first
    ... pass), observe ... Auto-update is on by default (D-095): the notification phase writes
    ... `auto_update = false` to <dir>/state/config.toml first, and the auto-update phase
    ... deletes that file, so it runs on the shipping default ...
    python scripts/live_update_e2e.py check-run --vam-root <VaM> --out <dir> --state-dir S
        --snapshot <snap>   (after each observation, and once more with the test hub still up)
    ... stop the test hub and close VaM (vam_process) ...
    python scripts/live_update_e2e.py restore --vam-root <VaM> --state-dir S --snapshot <snap>
    python scripts/live_update_e2e.py restore ... --write --test-port <port test-env printed>
    python scripts/live_update_e2e.py verify --vam-root <VaM> --state-dir S --snapshot <snap>
    python scripts/live_update_e2e.py discard ... --snapshot <snap> --write   (after restore)
    ... then tell the peer sessions the run is over ...

Run it with this checkout's `src` importable (PYTHONPATH), like every script here.
"""

from __future__ import annotations

import argparse
import fnmatch
import functools
import hashlib
import io
import json
import os
import re
import shutil
import site
import socket
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))  # `from scripts import ...` when run as a file

from scripts import build_bundle  # noqa: E402

SCRIPT = Path(__file__).resolve()

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CANNOT_RUN = 2
EXIT_DRY_RUN = 3

#: The override's two files, in the test bundle's `vam-mcp/app/<version>/` only. The `.pth` sorts
#: after pywin32's own (`pywin32.pth`), so pywin32's paths are set before vam_mcp is imported.
OVERRIDE_MODULE = "vam_mcp_e2e_fetch.py"
OVERRIDE_PTH = "zz_vam_mcp_e2e_fetch.pth"
#: A word only the override's source carries, so a copy under another name is still found.
MARKER = "VAM_MCP_E2E_FETCH_OVERRIDE"
#: Where the hub under test logs each fetch the override answers, beside the served release.
FETCH_LOG = "fetch-log.jsonl"

#: The release's repository, which the daily check and every apply ask (updater.RELEASE_SOURCE;
#: a test pins the two equal). Not imported: `served-check` must load the override before any
#: vam_mcp module, so this script imports vam_mcp only inside the functions that need it.
REPO = "holomancer/vam-mcp"

#: The files the live run can change (`SCOPES`). Each name is the product's own; a test pins them
#: equal (configure.BRIDGE_CFG_RELATIVE, paths.hub_store_dir + auth.BRIDGE_INFO_NAME,
#: config_file.CONFIG_NAME, auto_update.STATE_NAME, update_check.STATE_NAME).
BUNDLE_DIR = "vam-mcp"
PLUGIN = "BepInEx/plugins/VamMcpBridge.dll"
BRIDGE_CFG = "BepInEx/config/vam.mcp.bridge.cfg"
CARRIER = "claude_mcp/bridge_info.json"
CONFIG_TOML = "config.toml"
AUTO_UPDATE_STATE = "auto-update.json"
UPDATE_CHECK_STATE = "update-check.json"
#: N-4: the rest of what the update code writes into the state folder (auto_update.PENDING_NAME,
#: update_check.LOCK_NAME, update_apply.LOCK_NAME; a test pins them equal).
AUTO_UPDATE_PENDING = "auto-update.pending-rollback.json"
UPDATE_CHECK_LOCK = "update-check.lock"
UPDATE_APPLY_LOCK = "update-apply.lock"
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class HarnessError(Exception):
    """The harness cannot go on; the message says why (exit 2, CANNOT RUN)."""


class CheckFailed(HarnessError):
    """A check ran and failed: an override in a release zip, a refused served release (exit 1)."""


# -- the version, and the test release one patch above it ----------------------------------------


@dataclass(frozen=True)
class VersionSite:
    """One place the version is written (docs/RELEASING.md step 1, and the plugin's constant)."""

    path: str
    pattern: re.Pattern[str]


VERSION_SITES: tuple[VersionSite, ...] = (
    VersionSite("pyproject.toml", re.compile(r'^version = "(?P<version>[^"\n]+)"$', re.M)),
    VersionSite(
        "src/vam_mcp/__init__.py", re.compile(r'^__version__ = "(?P<version>[^"\n]+)"$', re.M)
    ),
    VersionSite(
        "bepinex/VamMcpBridge.cs",
        re.compile(r'\[BepInPlugin\("vam\.mcp\.bridge", "VaM MCP", "(?P<version>[^"\n]+)"\)\]'),
    ),
    VersionSite(
        "bepinex/UpdateNotice.cs",
        re.compile(r'internal const string PluginVersion = "(?P<version>[^"\n]+)";'),
    ),
)

_PLAIN = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){0,2}", re.ASCII)


def _one_match(text: str, site: VersionSite) -> re.Match[str]:
    found = list(site.pattern.finditer(text))
    if len(found) != 1:
        raise HarnessError(f"{site.path}: expected one version site, found {len(found)}")
    return found[0]


def read_version(text: str, site: VersionSite) -> str:
    return _one_match(text, site).group("version")


def set_version(text: str, site: VersionSite, version: str) -> str:
    m = _one_match(text, site)
    return text[: m.start("version")] + version + text[m.end("version") :]


def checkout_version(root: Path = ROOT) -> str:
    """The version every site in ``root`` names; refused unless they all agree."""
    found = {read_version((root / s.path).read_text(encoding="utf-8"), s) for s in VERSION_SITES}
    if len(found) != 1:
        raise HarnessError(f"the version sites disagree: {sorted(found)}")
    return found.pop()


def next_patch(version: str) -> str:
    """One patch above ``version`` (1.2.0 -> 1.2.1, 2.0 -> 2.0.1)."""
    if not _PLAIN.fullmatch(version):
        raise HarnessError(f"cannot bump {version!r}: not a plain version of one to three parts")
    parts = [int(p) for p in version.split(".")] + [0, 0]
    major, minor, patch = parts[:3]
    return f"{major}.{minor}.{patch + 1}"


# -- the fetch override ---------------------------------------------------------------------------

_OVERRIDE = '''\
"""{marker}: the release source of a THROWAWAY test bundle (scripts/live_update_e2e.py).

A release never holds this file: the harness that builds the test bundle refuses a release zip
that does. Loaded by `{pth}` when boot.py adds this folder with site.addsitedir, before vam_mcp's
own modules import `release_fetch`.
"""

import hashlib
import json
import os
import re
import sys
import time

SERVE_DIR = {serve}
LOG = {log}
REPO = {repo}


def _log(**fields):
    fields.update(pid=os.getpid(), at=time.time())
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(fields, sort_keys=True) + "\\n")
    except OSError:
        pass


def _argv():
    # The run's own command words (`hub serve`, `--version`, `call`): each a word of letters,
    # `_` and `-`, at most 32 long, and anything else "?": a path, a version, a call's
    # arguments, and a token (43 characters) never reach the log. Read at load time, so boot.py's
    # `--boot-try <version>` is still in front.
    word = re.compile("-{{0,2}}[a-z][a-z_-]{{0,31}}")
    return [a if word.fullmatch(a) else "?" for a in sys.argv[1:]]


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _install():
    from vam_mcp import updater

    latest = updater.LATEST_RELEASE_URL.format(repo=REPO)
    prefix = "https://github.com/" + REPO + "/releases/download/"

    def fetch(url, headers, timeout):
        status, body, extra = 404, b"", {{}}
        if url == latest:
            body = _read(os.path.join(SERVE_DIR, "release.json"))
            etag = '"e2e-' + hashlib.sha256(body).hexdigest()[:16] + '"'
            extra = {{"ETag": etag}}
            status = 200
            if dict(headers).get("If-None-Match") == etag:
                status, body = 304, b""
        elif url.startswith(prefix):
            tag, _, name = url[len(prefix):].partition("/")
            plain = all(p and p not in (".", "..") and "\\\\" not in p for p in (tag, name))
            path = os.path.join(SERVE_DIR, "assets", tag, name)
            if plain and "/" not in name and os.path.isfile(path):
                status, body = 200, _read(path)
        _log(event="fetch", url=url, status=status, size=len(body))
        return updater.Response(status, extra, body)

    def release_fetch(*, hosts=updater.RELEASE_HOSTS, https_only=True):
        return fetch

    updater.release_fetch = release_fetch  # its __module__ names this module: the harness checks
    # Which hub this is (its Python, its state folder, and whether it is `hub serve` at all):
    # `check-run` attributes the evidence.
    state_dir = os.environ.get("VAM_MCP_STATE_DIR", "")
    _log(event="loaded", serve=SERVE_DIR, exe=sys.executable, state_dir=state_dir, argv=_argv())


try:
    _install()
except Exception as exc:  # the hub must still start; the log says the override is missing
    _log(event="failed", error=type(exc).__name__ + ": " + str(exc))
'''


def render_override(serve_dir: Path, log: Path, repo: str = REPO) -> bytes:
    text = _OVERRIDE.format(
        marker=MARKER,
        pth=OVERRIDE_PTH,
        serve=repr(str(serve_dir)),
        log=repr(str(log)),
        repo=repr(repo),
    )
    return text.encode("ascii")


def override_entries(version: str, serve_dir: Path, log: Path) -> list[tuple[str, bytes]]:
    app = f"{build_bundle.BUNDLE_DIR}/app/{version}"
    return [
        (f"{app}/{OVERRIDE_MODULE}", render_override(serve_dir, log)),
        (f"{app}/{OVERRIDE_PTH}", f"import {OVERRIDE_MODULE[:-3]}\n".encode("ascii")),
    ]


def _read_zip(path: Path) -> list[tuple[zipfile.ZipInfo, bytes]]:
    with zipfile.ZipFile(path) as z:
        return [(info, z.read(info)) for info in z.infolist()]


#: How deep the zip check looks into archives inside archives (the `.mcpb`, a wheel, the
#: embeddable Python's own `python314.zip`).
MAX_NESTING = 3


def _nested(data: bytes) -> list[tuple[zipfile.ZipInfo, bytes]] | None:
    """The entries of ``data`` when it is a zip archive, else None."""
    if not data.startswith(b"PK\x03\x04"):
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return [(info, z.read(info)) for info in z.infolist()]
    except (zipfile.BadZipFile, ValueError, EOFError, NotImplementedError, RuntimeError):
        return None


def _hits(entries: list[tuple[zipfile.ZipInfo, bytes]], prefix: str, depth: int) -> list[str]:
    names = {OVERRIDE_MODULE.lower(), OVERRIDE_PTH.lower()}
    marker = MARKER.encode("ascii")
    found: list[str] = []
    for info, data in entries:
        name = prefix + info.filename
        inner = _nested(data) if depth < MAX_NESTING else None
        inside = _hits(inner, name + "!", depth + 1) if inner is not None else []
        if inside:
            found += inside
        elif info.filename.rsplit("/", 1)[-1].lower() in names or marker in data:
            found.append(name)
    return found


def override_hits(path: Path) -> list[str]:
    """Every entry of the zip ``path`` that is, or carries, a fetch override, looking inside the
    archives it holds too (named `outer!inner`)."""
    return _hits(_read_zip(path), "", 0)


def check_release_zips(paths: Iterable[Path]) -> None:
    """Refuse, naming each, every release zip that holds an override (F7)."""
    dirty = [f"{p} holds {hits}" for p in paths if (hits := override_hits(p))]
    if dirty:
        raise CheckFailed("a release zip holds the fetch override: " + "; ".join(dirty))


def check_test_bundle(path: Path, version: str) -> None:
    """The test bundle holds the override exactly in `vam-mcp/app/<version>/`, nowhere else."""
    want = sorted(name for name, _data in override_entries(version, Path(), Path()))
    hits = sorted(override_hits(path))
    if hits != want:
        raise CheckFailed(f"{path}: the override is at {hits}, not {want}")


def make_test_bundle(
    release_zip: Path, out: Path, version: str, entries: Sequence[tuple[str, bytes]]
) -> Path:
    """A copy of ``release_zip`` plus ``entries``, written to ``out`` (never over the release)."""
    if out.resolve() == release_zip.resolve():
        raise HarnessError("the test bundle must be a copy, not the release zip itself")
    original = _read_zip(release_zip)
    names = {info.filename for info, _data in original}
    init = f"{build_bundle.BUNDLE_DIR}/app/{version}/vam_mcp/__init__.py"
    if init not in names:
        raise HarnessError(f"{release_zip} has no {init}: not the release of {version}")
    if names & {name for name, _data in entries}:
        raise HarnessError(f"{release_zip} already holds an override entry")
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as z:
        for info, data in original:
            z.writestr(info, data)
        for name, data in entries:
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out


# -- the served release ---------------------------------------------------------------------------


def _tag(version: str) -> str:
    return f"v{version}"


def release_json(version: str, assets: Mapping[str, bytes], repo: str = REPO) -> bytes:
    """GitHub's `releases/latest` answer for a release of ``repo`` listing ``assets``."""
    doc = {
        "url": f"https://api.github.com/repos/{repo}/releases/1",
        "tag_name": _tag(version),
        "name": f"{version} (live update test, never published)",
        "assets": [
            {
                "name": name,
                "browser_download_url": (
                    f"https://github.com/{repo}/releases/download/{_tag(version)}/{name}"
                ),
                "size": len(data),
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
            }
            for name, data in sorted(assets.items())
        ],
    }
    return (json.dumps(doc, indent=2) + "\n").encode("utf-8")


def write_served_release(serve_dir: Path, version: str, assets: Mapping[str, bytes]) -> None:
    folder = serve_dir / "assets" / _tag(version)
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in assets.items():
        (folder / name).write_bytes(data)
    (serve_dir / "release.json").write_bytes(release_json(version, assets))


def served_check(serve_dir: Path, version: str, module_dir: Path) -> list[str]:
    """IN THIS PROCESS: load the override from ``module_dir`` as boot.py would, then ask the real
    updater for the latest release and download and verify both assets. Returns the problems."""
    site.addsitedir(str(module_dir))
    from vam_mcp import update_apply, updater
    from vam_mcp.auth import WIRE_PROTOCOL

    if getattr(updater.release_fetch, "__module__", "") != OVERRIDE_MODULE[:-3]:
        return [f"the release fetch is not patched: no working override in {module_dir}"]
    problems: list[str] = []
    # update_apply and cli bind `release_fetch` by name when they are imported.
    from vam_mcp import cli

    for module in (update_apply, cli):
        if getattr(module, "release_fetch", None) is not updater.release_fetch:
            problems.append(f"{module.__name__} holds the real fetch: the override loaded too late")
    fetch = updater.release_fetch()
    try:
        release = updater.fetch_latest(fetch, repo=updater.RELEASE_SOURCE)
    except updater.UpdateError as exc:
        return [*problems, f"the latest release: {exc}"]
    if release is None or release.version != version:
        got = None if release is None else release.version
        problems.append(f"the served release is {got}, not {version}")
    for name in (update_apply.APP_ASSET.format(version=version), updater.ASSET_NAME):
        asset = None if release is None else release.assets.get(name)
        if asset is None:
            problems.append(f"the release lists no {name}")
            continue
        try:
            data = updater.download_verified(asset, fetch)
        except updater.UpdateError as exc:
            problems.append(f"{name}: {exc}")
            continue
        if name == updater.ASSET_NAME:
            found = updater.plugin_version_of(data)
            if found != version:
                problems.append(f"{name} says it is version {found}, not {version}")
        else:
            protocol = update_apply.release_protocol(data)
            if protocol is None or protocol.wire != WIRE_PROTOCOL:
                problems.append(f"{name} names protocol {protocol}, not wire {WIRE_PROTOCOL}")
    stray = f"https://github.com/{updater.RELEASE_SOURCE}/releases/download/v0.0.1/none.zip"
    if fetch(stray, {}, 1.0).status != 404:
        problems.append("the override answered a URL it does not serve")
    return problems


def run_served_check(serve_dir: Path, version: str, module_dir: Path) -> list[str]:
    """:func:`served_check` in a fresh Python, so the patch never leaks into this one."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(ROOT / "src"), env.get("PYTHONPATH", "")) if p
    )
    argv = [sys.executable, str(SCRIPT), "served-check", "--serve", str(serve_dir)]
    argv += ["--version", version, "--module-dir", str(module_dir)]
    done = subprocess.run(argv, capture_output=True, text=True, env=env, check=False)
    lines = done.stdout.strip().splitlines()
    try:
        doc = json.loads(lines[-1]) if lines else None
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("problems"), list):
        # It never reached a verdict, so nothing was checked: CANNOT RUN, not "refused".
        tail = (done.stderr or done.stdout).strip().splitlines()
        last = tail[-1][:300] if tail else "no output"
        raise HarnessError(f"the served check did not run (exit {done.returncode}): {last}")
    return [str(p) for p in doc["problems"]]


# -- building both releases -----------------------------------------------------------------------

Run = Callable[[list[str]], None]


def _run(argv: list[str]) -> None:
    subprocess.run(argv, check=True)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_wheel(source: Path, into: Path, run: Run = _run) -> Path:
    run(["uv", "build", "--wheel", "--out-dir", str(into), str(source)])
    wheels = sorted(into.glob("vam_mcp-*.whl"))
    if len(wheels) != 1:
        raise HarnessError(f"expected one vam_mcp wheel in {into}, found {len(wheels)}")
    return wheels[0]


def build_plugin(sources: Path, out: Path, run: Run = _run) -> Path:
    """The plugin from the `.cs` files in ``sources``, the way the release builds it (D-081)."""
    files = sorted(str(p) for p in sources.glob("*.cs"))
    if not files:
        raise HarnessError(f"no .cs files in {sources}")
    out.parent.mkdir(parents=True, exist_ok=True)
    run([sys.executable, str(ROOT / "scripts" / "build_plugin.py"), "--stand-in", str(out), *files])
    return out


def copy_with_version(into: Path, version: str, root: Path = ROOT) -> Path:
    """The wheel's and the plugin's sources, copied to ``into`` with only the version changed."""
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copyfile(root / name, into / name)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(root / "src" / "vam_mcp", into / "src" / "vam_mcp", ignore=ignore)
    (into / "bepinex").mkdir()
    for cs in sorted((root / "bepinex").glob("*.cs")):
        shutil.copyfile(cs, into / "bepinex" / cs.name)
    for site_ in VERSION_SITES:
        path = into / site_.path
        text = path.read_text(encoding="utf-8")
        path.write_text(set_version(text, site_, version), encoding="utf-8", newline="")
    if checkout_version(into) != version:
        raise HarnessError(f"the copy in {into} does not say {version}")
    return into


def placeholder_mcpb(path: Path, version: str) -> Path:
    """build_bundle needs a Claude Desktop extension of this version; the live run uses none, and
    the real one needs the network (`uv lock`), so the test zips carry a stand-in."""
    manifest = {"version": version, "name": "vam-mcp-e2e-placeholder"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buf.getvalue())
    return path


def _plugin_version(dll: Path) -> str | None:
    from vam_mcp.updater import plugin_version_of

    return plugin_version_of(dll.read_bytes())


def _release(
    work: Path, out: Path, source: Path, version: str, embed: bytes, embed_sha256: str, run: Run
) -> tuple[Path, Path, Path]:
    """(the release zip, the auto-update package, the plugin) of ``source`` at ``version``."""
    wheel = build_wheel(source, work / "wheel", run)
    if build_bundle.wheel_version(wheel) != version:
        raise HarnessError(f"{wheel.name} is not version {version}")
    dll = build_plugin(source / "bepinex", work / "plugin" / "VamMcpBridge.dll", run)
    if _plugin_version(dll) != version:
        raise HarnessError(f"{dll} says it is version {_plugin_version(dll)}, not {version}")
    full, app = build_bundle.build(
        plugin=dll,
        mcpb=placeholder_mcpb(work / f"vam-mcp-{version}.mcpb", version),
        out=out,
        embed=embed,
        wheel=wheel,
        run=run,
        embed_sha256=embed_sha256,
    )
    shutil.copyfile(dll, out / "VamMcpBridge.dll")
    return full, app, out / "VamMcpBridge.dll"


def prepare(
    out: Path,
    *,
    embed: bytes,
    embed_sha256: str = "",
    test_version: str | None = None,
    run: Run = _run,
) -> dict[str, Any]:
    """Everything the live run needs, under ``out`` (see the module docstring)."""
    out = check_out_folder(out)
    version = checkout_version()
    test_version = test_version or next_patch(version)
    from vam_mcp.update_apply import APP_ASSET
    from vam_mcp.updater import ASSET_NAME, is_newer

    if is_newer(version, test_version) is not True:
        raise HarnessError(f"the test release {test_version} is not newer than {version}")
    work = out / "work"
    work.mkdir(parents=True)
    a = _release(work / "a", out / f"release-{version}", ROOT, version, embed, embed_sha256, run)
    copy = copy_with_version(_fresh(work / "source-b"), test_version)
    b = _release(
        work / "b", out / f"release-{test_version}", copy, test_version, embed, embed_sha256, run
    )
    zips = [a[0], a[1], b[0], b[1]]
    check_release_zips(zips)

    serve = out / "serve"
    served = {
        APP_ASSET.format(version=test_version): b[1].read_bytes(),
        ASSET_NAME: b[2].read_bytes(),
    }
    write_served_release(serve, test_version, served)
    log = out / FETCH_LOG
    bundle = out / "test-bundle" / f"vam-mcp-{version}-win64-E2E-TEST.zip"
    make_test_bundle(a[0], bundle, version, override_entries(version, serve, log))
    check_test_bundle(bundle, version)
    check_release_zips(zips)  # still clean once the test bundle exists

    # The test bundle's own override files, loaded the way boot.py loads them.
    module_dir = _fresh(work / "served-check")
    with zipfile.ZipFile(bundle) as z:
        for name, _data in override_entries(version, serve, log):
            (module_dir / name.rsplit("/", 1)[-1]).write_bytes(z.read(name))
    problems = run_served_check(serve, test_version, module_dir)
    if log.exists():
        log.replace(work / "served-check-fetch-log.jsonl")  # the live run's log starts empty
    if problems:
        raise CheckFailed("the served release is refused: " + "; ".join(problems))

    summary = {
        "version": version,
        "test_version": test_version,
        "test_bundle": str(bundle),
        "serve": str(serve),
        "fetch_log": str(log),
        "release_zips_clean": [str(p) for p in zips],
        "sha256": {str(p): _sha(p.read_bytes()) for p in [*zips, a[2], b[2], bundle]},
    }
    (out / "prepare.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def _fresh(path: Path) -> Path:
    path.mkdir(parents=True)
    return path


def check_out_folder(out: Path) -> Path:
    """``out`` resolved, refused when a build or a VaM could pick up what it holds: inside this
    checkout (a local sdist would sweep the test bundle in), inside a VaM folder (one with
    `VaM.exe`, at any level above), or not empty."""
    out = out.resolve()
    if out == ROOT or ROOT in out.parents:
        raise HarnessError(f"{out} is inside this checkout; build the test files outside it")
    for folder in (out, *out.parents):
        if (folder / "VaM.exe").is_file():
            raise HarnessError(f"{out} is inside the VaM folder {folder}; build outside it")
    if out.exists() and any(out.iterdir()):
        raise HarnessError(f"{out} is not empty")
    return out


# -- snapshot, verify, restore of every file the live run can change -----------------------------


@dataclass(frozen=True)
class Scope:
    """What the live run can change under one root: whole trees, and single files (with the
    folders between each file and its root). Nothing else under the root is read or written."""

    trees: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    #: Name patterns of files directly in the root: what a writer killed mid-write leaves.
    leftovers: tuple[str, ...] = ()

    def holds_file(self, rel: str) -> bool:
        return (
            rel in self.files
            or any(rel.startswith(t + "/") for t in self.trees)
            or ("/" not in rel and any(fnmatch.fnmatchcase(rel, p) for p in self.leftovers))
        )

    def holds_dir(self, rel: str) -> bool:
        parents = {f.rsplit("/", 1)[0] for f in self.files if "/" in f}
        between = {p.rsplit("/", i)[0] for p in parents for i in range(p.count("/") + 1)}
        return (
            rel in self.trees or rel in between or any(rel.startswith(t + "/") for t in self.trees)
        )


#: Each root the live run can change, and what under it (spec E2: "put the owner's install back
#: exactly"). `vam`: the bundle folder, the plugin, its BepInEx config (the port it dials and its
#: token) and the carrier a hub that names the VaM folder writes its token to. `state`: the
#: OWNER'S hub state folder, which the test hub must not use (`test-env`); it is recorded anyway, so
#: a slip that wrote `auto_update = true` there, or a record of what auto-update did, is undone.
#: Never here: `<VaM>/claude_coord/vam_lease.json`, the lease every session shares (F7).
_STATE_FILES = (
    CONFIG_TOML,
    AUTO_UPDATE_STATE,
    AUTO_UPDATE_PENDING,
    UPDATE_CHECK_STATE,
    UPDATE_CHECK_LOCK,
    UPDATE_APPLY_LOCK,
)
SCOPES: dict[str, Scope] = {
    "vam": Scope(trees=(BUNDLE_DIR,), files=(PLUGIN, BRIDGE_CFG, CARRIER)),
    "state": Scope(
        files=_STATE_FILES,
        # Every writer there makes `<name>.<random>.tmp` beside its file and removes it unless
        # killed (update_check.write_json, config_file); a stale check lock is moved aside first.
        leftovers=(*(f"{n}.*.tmp" for n in _STATE_FILES), f"{UPDATE_CHECK_LOCK}.stale-*"),
    ),
}


@dataclass(frozen=True)
class Manifest:
    """The scoped files of each root: each file's sha256 and each folder, keyed `<root>:<path>`."""

    roots: dict[str, str]
    files: dict[str, str] = field(default_factory=dict)
    dirs: tuple[str, ...] = ()
    #: The files whose DACL lets in one account only (the cfg, the carrier: they hold the token).
    protected: tuple[str, ...] = ()
    #: The owner's hub as the snapshot found it: its port and its log's (size, mtime_ns), None
    #: when there was no log (`check-run` compares; a snapshot records it, a scan does not).
    owner_port: int = 0
    owner_log: tuple[int, int] | None = None


def owner_hub_files(state_dir: Path, port: int) -> tuple[Path, Path]:
    """(the owner's hub state file, its log) in ``state_dir`` for ``port``: the product's own names
    (shared_hub.state_path / log_path), never a copy of them."""
    from vam_mcp import shared_hub

    env = {"VAM_MCP_STATE_DIR": str(state_dir)}
    return shared_hub.state_path(env, port), shared_hub.log_path(env, port)


def _log_trace(log: Path) -> tuple[int, int] | None:
    try:
        st = log.stat()
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns


# -- owner-only files (N-1) ----------------------------------------------------------------------

#: R2-1: what a verified `restore --write` leaves in the snapshot; `discard` needs it.
RESTORED_MARKER = "restored.json"

_DACL_SECURITY_INFORMATION = 4
_SDDL_REVISION_1 = 1
_ACE = re.compile(r"\(([^()]*)\)")
#: SDDL aliases that name ONE account, not a group (see owner_only_sddl).
_ONE_ACCOUNT_ALIASES = frozenset({"LA"})


def owner_only_sddl(sddl: str | None) -> bool:
    """Does this DACL, as SDDL, let in exactly one account, by allow entries only? What
    `auth.restrict_to_owner` leaves, and what a file inherits from a folder it restricted. A null
    DACL (everyone), an empty one (no one), a deny entry or a well-known alias is not owner-only,
    except LA: the machine's built-in Administrator, ONE account, which is the user on a
    GitHub-hosted runner (Azure renames RID 500 to `runneradmin`) and SDDL always writes as LA."""
    if not sddl or not sddl.startswith("D:"):
        return False
    sids: set[str] = set()
    for ace in _ACE.findall(sddl):
        parts = ace.split(";")
        if len(parts) < 6 or parts[0] != "A":
            return False
        if not parts[5].startswith("S-") and parts[5] not in _ONE_ACCOUNT_ALIASES:
            return False
        sids.add(parts[5])
    return len(sids) == 1


@functools.cache
def _security_api() -> tuple[Any, Any, Any]:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get = advapi32.GetFileSecurityW
    get.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get.restype = wintypes.BOOL
    to_text = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
    to_text.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p,
    ]
    to_text.restype = wintypes.BOOL
    free = kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    return get, to_text, free


def dacl_sddl(path: Path) -> str | None:
    """``path``'s DACL as SDDL (read only), or None when it cannot be read."""
    import ctypes
    from ctypes import wintypes

    get, to_text, free = _security_api()
    needed = wintypes.DWORD(0)
    get(str(path), _DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(needed))
    if not needed.value:
        return None
    buf = ctypes.create_string_buffer(needed.value)
    if not get(str(path), _DACL_SECURITY_INFORMATION, buf, needed.value, ctypes.byref(needed)):
        return None
    text = wintypes.LPWSTR()
    if not to_text(buf, _SDDL_REVISION_1, _DACL_SECURITY_INFORMATION, ctypes.byref(text), None):
        return None
    try:
        return text.value
    finally:
        free(ctypes.cast(text, ctypes.c_void_p))


def owner_only_now(path: Path) -> bool:
    """Is ``path`` owner-only now? False when its DACL cannot be read."""
    return owner_only_sddl(dacl_sddl(path))


def _restrict(path: Path) -> None:
    """The product's own owner-only ACL (`auth.restrict_to_owner`), shared, never copied."""
    from vam_mcp import auth

    auth.restrict_to_owner(path)


def _is_link(path: Path) -> bool:
    st = os.lstat(path)
    reparse = getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
    return path.is_symlink() or bool(reparse)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _same_folder(a: Path | str, b: Path | str) -> bool:
    # realpath, not abspath: an 8.3 short name (a GitHub runner's TEMP is C:\Users\RUNNER~1) and
    # its long name are one folder.
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def check_roots(roots: Mapping[str, Path]) -> dict[str, Path]:
    """Each root resolved: exactly the scoped names, each an existing folder that is not a link,
    and no root inside another."""
    if set(roots) != set(SCOPES):
        raise HarnessError(f"expected the roots {sorted(SCOPES)}, got {sorted(roots)}")
    out: dict[str, Path] = {}
    for name, base in sorted(roots.items()):
        if not base.is_dir() or _is_link(base):
            raise HarnessError(f"the {name} root {base} is not a folder (or is a link)")
        out[name] = base.resolve()
    for a, pa in out.items():
        for b, pb in out.items():
            if a != b and _inside(pa, pb):
                raise HarnessError(f"the {a} root {pa} is inside the {b} root {pb}")
    return out


_SHA256 = re.compile(r"[0-9a-f]{64}")


def split_key(key: str, roots: Mapping[str, Path], *, folder: bool = False) -> tuple[str, Path]:
    """(root name, absolute path) of a manifest key, refused unless it is a plain relative path
    in that root's scope that resolves inside the root (M-1): no `..` or `.`, no drive, no root,
    no backslash, no UNC, no junction out."""
    name, sep, rel = key.partition(":")
    if not sep or name not in roots or name not in SCOPES:
        raise HarnessError(f"the manifest key {key!r} names no known root")
    parts = rel.split("/")
    if (
        not rel
        or "\\" in rel
        or ":" in rel
        or rel.startswith("/")
        or any(p in ("", ".", "..") for p in parts)
    ):
        raise HarnessError(f"the manifest key {key!r} is not a plain relative path")
    scope = SCOPES[name]
    if not (scope.holds_dir(rel) if folder else scope.holds_file(rel)):
        raise HarnessError(f"the manifest key {key!r} is outside what the run can change")
    base = roots[name]
    path = base.joinpath(*parts)
    if not _inside(path.resolve(), base.resolve()):
        raise HarnessError(f"the manifest key {key!r} resolves outside {base}")
    return name, path


def _key(name: str, base: Path, path: Path) -> str:
    return f"{name}:{path.relative_to(base).as_posix()}"


def _refuse_link(path: Path) -> None:
    if _is_link(path):
        raise HarnessError(f"{path} is a link or junction: refusing to follow it")


def scan(roots: Mapping[str, Path]) -> Manifest:
    """What each root holds now, in its scope. Refuses a link or junction anywhere in it."""
    bases = check_roots(roots)
    files: dict[str, str] = {}
    dirs: list[str] = []
    for name, base in bases.items():
        scope = SCOPES[name]
        for tree in scope.trees:
            top = base / tree
            if not (top.exists() or top.is_symlink()):
                continue
            _refuse_link(top)
            if not top.is_dir():
                raise HarnessError(f"{top} is not a folder")
            pending = [top]
            while pending:
                folder = pending.pop()
                dirs.append(_key(name, base, folder))
                for entry in sorted(folder.iterdir()):
                    _refuse_link(entry)
                    if entry.is_dir():
                        pending.append(entry)
                    else:
                        files[_key(name, base, entry)] = _hash_file(entry)
        for rel in scope.files:
            path = base.joinpath(*rel.split("/"))
            for parent in reversed(path.relative_to(base).parents[:-1]):
                folder = base / parent
                if folder.exists() or folder.is_symlink():
                    _refuse_link(folder)
                    if folder.is_dir():
                        dirs.append(_key(name, base, folder))
            if path.exists() or path.is_symlink():
                _refuse_link(path)
                if not path.is_file():
                    raise HarnessError(f"{path} is not a file")
                files[_key(name, base, path)] = _hash_file(path)
        if scope.leftovers:
            for entry in sorted(base.iterdir()):
                if entry.name in scope.files or not scope.holds_file(entry.name):
                    continue
                _refuse_link(entry)
                if not entry.is_file():
                    raise HarnessError(f"{entry} is not a file")
                files[_key(name, base, entry)] = _hash_file(entry)
    roots_doc = {name: str(base) for name, base in bases.items()}
    protected = tuple(key for key in sorted(files) if owner_only_now(split_key(key, bases)[1]))
    return Manifest(roots_doc, dict(sorted(files.items())), tuple(sorted(set(dirs))), protected)


def _refuse_inside(roots: Mapping[str, Path], path: Path) -> None:
    target = path.resolve()
    for name, base in roots.items():
        if _inside(target, base.resolve()):
            raise HarnessError(f"{path} is inside the {name} root; keep snapshots outside it")


def take_snapshot(roots: Mapping[str, Path], into: Path) -> Manifest:
    """Copy every scoped file to ``into/files/<root>/<path>`` and record it in
    ``into/manifest.json``: hashes and paths only, never a file's contents."""
    bases = check_roots(roots)
    _refuse_inside(bases, into)
    if into.exists() and any(into.iterdir()):
        raise HarnessError(f"{into} is not empty")
    manifest = scan(bases)
    # N-1: the copies hold the link token, so the folder is owner-only before any lands in it;
    # each copy inherits that (checked below, by effect).
    made = not into.exists()
    into.mkdir(parents=True, exist_ok=True)
    _restrict(into)
    if not owner_only_now(into):
        acl = dacl_sddl(into)  # read before the folder goes, or the message names None
        if made:
            into.rmdir()
        raise HarnessError(
            f"could not make {into} owner-only (its access list reads {acl!r}); nothing copied"
        )
    for key in manifest.files:
        name, path = split_key(key, bases)
        copy = into / "files" / name / key.partition(":")[2]
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, copy)
        if not owner_only_now(copy):
            raise HarnessError(f"the snapshot's copy of {key} is not owner-only")
    doc = {
        "roots": manifest.roots,
        "taken_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "files": manifest.files,
        "dirs": list(manifest.dirs),
        "protected": list(manifest.protected),
        "owner_hub": _owner_hub_doc(bases),
    }
    (into / "manifest.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    load_snapshot(into)  # every copy reads back with the hash just recorded
    return manifest


def _owner_hub_doc(bases: Mapping[str, Path]) -> dict[str, Any]:
    """R2-2: the owner's hub port (the one the plugin's cfg dials, which the owner's hub serves)
    and its log's size and mtime, so `check-run` can tell whether that hub ran during the run."""
    port = cfg_port(bases["vam"])
    trace = _log_trace(owner_hub_files(bases["state"], port)[1])
    log = None if trace is None else {"size": trace[0], "mtime_ns": trace[1]}
    return {"port": port, "log": log}


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def load_snapshot(into: Path) -> Manifest:
    """A snapshot, refused unless its roots and every path are well formed (M-1) and every copy
    still has the hash its manifest records. Checked before anything is touched."""
    try:
        doc = json.loads((into / "manifest.json").read_text(encoding="utf-8"))
        roots_doc, files_doc, dirs_doc = doc["roots"], doc["files"], doc["dirs"]
        protected_doc = doc["protected"]
        owner_doc = doc["owner_hub"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HarnessError(f"{into} holds no readable snapshot ({type(exc).__name__})") from exc
    if (
        not isinstance(roots_doc, dict)
        or set(roots_doc) != set(SCOPES)
        or not all(isinstance(v, str) and Path(v).is_absolute() for v in roots_doc.values())
    ):
        raise HarnessError(f"{into}: the manifest's roots are not {sorted(SCOPES)} as full paths")
    if not isinstance(files_doc, dict) or not isinstance(dirs_doc, list):
        raise HarnessError(f"{into}: the manifest's files or folders are malformed")
    bases = {name: Path(value) for name, value in roots_doc.items()}
    files: dict[str, str] = {}
    for key, digest in files_doc.items():
        if not isinstance(key, str) or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise HarnessError(f"{into}: a manifest file entry is malformed")
        split_key(key, bases)
        files[key] = digest
    for key in dirs_doc:
        if not isinstance(key, str):
            raise HarnessError(f"{into}: a manifest folder entry is malformed")
        split_key(key, bases, folder=True)
    if not isinstance(protected_doc, list) or not all(k in files for k in protected_doc):
        raise HarnessError(f"{into}: the manifest's owner-only files are malformed")
    for key, digest in files.items():
        name, _sep, rel = key.partition(":")
        copy = into / "files" / name / rel
        if not copy.is_file() or _hash_file(copy) != digest:
            raise HarnessError(f"the snapshot's copy of {key} is missing or changed")
    log_doc = owner_doc.get("log") if isinstance(owner_doc, dict) else None
    if (
        not isinstance(owner_doc, dict)
        or not _plain_int(owner_doc.get("port"))
        or not (
            log_doc is None
            or (
                isinstance(log_doc, dict)
                and _plain_int(log_doc.get("size"))
                and _plain_int(log_doc.get("mtime_ns"))
            )
        )
    ):
        raise HarnessError(f"{into}: the manifest's owner hub record is malformed")
    owner_log = None if log_doc is None else (log_doc["size"], log_doc["mtime_ns"])
    return Manifest(
        dict(roots_doc),
        files,
        tuple(dirs_doc),
        tuple(protected_doc),
        owner_doc["port"],
        owner_log,
    )


def _snapshot_for(roots: Mapping[str, Path], snapshot: Path) -> tuple[dict[str, Path], Manifest]:
    bases = check_roots(roots)
    snap = load_snapshot(snapshot)
    for name, base in bases.items():
        if not _same_folder(snap.roots[name], base):
            raise HarnessError(f"the snapshot's {name} root is {snap.roots[name]}, not {base}")
    return bases, snap


@dataclass(frozen=True)
class RestorePlan:
    remove_files: tuple[str, ...]
    remove_dirs: tuple[str, ...]  # deepest first
    write_files: tuple[str, ...]
    make_dirs: tuple[str, ...]
    owner_only: tuple[str, ...] = ()  # of write_files: written back owner-only

    def lines(self) -> list[str]:
        mark = {p: "  (owner-only)" for p in self.owner_only}
        return [
            *(f"remove  {p}" for p in self.remove_files),
            *(f"rmdir   {p}" for p in self.remove_dirs),
            *(f"write   {p}{mark.get(p, '')}" for p in self.write_files),
            *(f"mkdir   {p}" for p in self.make_dirs),
        ]


def _lost_protection(current: Manifest, snap: Manifest) -> list[str]:
    """Files that were owner-only at the snapshot, are here now, and are not owner-only."""
    return [p for p in snap.protected if p in current.files and p not in current.protected]


def plan_restore(current: Manifest, snap: Manifest) -> RestorePlan:
    lost = set(_lost_protection(current, snap))
    write = tuple(p for p, h in snap.files.items() if current.files.get(p) != h or p in lost)
    return RestorePlan(
        remove_files=tuple(p for p in current.files if p not in snap.files),
        remove_dirs=tuple(
            sorted((d for d in current.dirs if d not in snap.dirs), key=lambda d: -d.count("/"))
        ),
        write_files=write,
        make_dirs=tuple(sorted(d for d in snap.dirs if d not in current.dirs)),
        owner_only=tuple(p for p in write if p in snap.protected),
    )


def _put_file(source: Path, target: Path, owner_only: bool = False) -> None:
    """``source`` over ``target`` whole or not at all: a copy beside it, then one rename. A failed
    write leaves the old file as it was, never a truncated one (M-4). The rename carries the
    temp's ACL, so an ``owner_only`` file's temp is made owner-only BEFORE its contents land, as
    `auth.write_owner_only_json` does (N-1). Unlike that writer, the result is not restricted
    again: the swap keeps the temp's ACL (a mutant without that second call survived every test),
    and verify checks the protection by effect."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".e2e-restore")
    try:
        if owner_only:
            temp.touch()
            _restrict(temp)
        shutil.copyfile(source, temp)  # into the existing temp: its ACL is kept
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()


def apply_restore(bases: Mapping[str, Path], snapshot: Path, plan: RestorePlan) -> None:
    """Every step only moves toward the snapshot, so running it again after a stop is safe."""
    for key in plan.remove_files:
        split_key(key, bases)[1].unlink(missing_ok=True)
    for key in plan.remove_dirs:
        folder = split_key(key, bases, folder=True)[1]
        if folder.exists():
            folder.rmdir()  # empty by now unless something outside the scope is in it
    for key in plan.write_files:
        name, path = split_key(key, bases)
        owner_only = key in plan.owner_only
        _put_file(snapshot / "files" / name / key.partition(":")[2], path, owner_only)
    for key in plan.make_dirs:
        split_key(key, bases, folder=True)[1].mkdir(parents=True, exist_ok=True)


def differences(current: Manifest, snap: Manifest) -> list[str]:
    out = [f"missing {p}" for p in snap.files if p not in current.files]
    out += [f"extra   {p}" for p in current.files if p not in snap.files]
    out += [
        f"changed {p}"
        for p, h in snap.files.items()
        if p in current.files and current.files[p] != h
    ]
    out += [f"unprotected {p}" for p in _lost_protection(current, snap)]
    out += [f"missing folder {d}" for d in snap.dirs if d not in current.dirs]
    out += [f"extra folder   {d}" for d in current.dirs if d not in snap.dirs]
    return out


# -- what runs: VaM, the test hub ----------------------------------------------------------------

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _capture(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)


def parse_tasklist(listing: str) -> bool:
    """Does `tasklist /FO CSV /NH` output list VaM.exe?"""
    return any(
        line.strip().split(",", 1)[0].strip('"').lower() == "vam.exe"
        for line in listing.splitlines()
    )


def vam_running_now(run: Runner = _capture) -> bool | None:
    """Is VaM running? None when that cannot be told."""
    try:
        done = run(["tasklist", "/FI", "IMAGENAME eq VaM.exe", "/FO", "CSV", "/NH"])
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_tasklist(done.stdout) if done.returncode == 0 else None


#: N-2: as UTF-8 JSON. PowerShell 5.1 otherwise writes in the console's OEM code page, which
#: cannot spell most of Unicode (an Omega comes out as "O"), so a VaM folder with such a name
#: would never match: the check would pass a running hub. Measured on this machine. Belt and
#: braces: 5.1's ConvertTo-Json also escapes non-ASCII (backslash-u), so without the
#: OutputEncoding prefix the live test still passes (a surviving mutant); the prefix keeps the
#: bytes UTF-8 for a PowerShell whose ConvertTo-Json does not escape (7+).
_PROCESS_PATHS = (
    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
    "ConvertTo-Json -Compress -InputObject @(Get-CimInstance Win32_Process | "
    "ForEach-Object { $_.ExecutablePath })"
)
BytesRunner = Callable[[list[str]], "subprocess.CompletedProcess[bytes]"]


def _capture_bytes(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(argv, capture_output=True, timeout=60, check=False)


def process_paths_now(run: BytesRunner = _capture_bytes) -> list[str] | None:
    """Every running process's executable path (those Windows shows); None when that cannot be
    told, including output that is not a UTF-8 JSON list of paths."""
    argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PROCESS_PATHS]
    try:
        done = run(argv)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    try:
        doc = json.loads(done.stdout.decode("utf-8").lstrip("\ufeff"))
    except ValueError:  # UnicodeDecodeError included
        return None
    if not isinstance(doc, list) or not all(p is None or isinstance(p, str) for p in doc):
        return None
    return [p for p in doc if p]


def _forms(path: Path | str) -> set[str]:
    """``path`` as given and with every junction or link resolved, each as Windows compares."""
    plain = os.path.abspath(path)
    try:
        real = os.path.realpath(plain)
    except (OSError, ValueError):
        real = plain
    return {os.path.normcase(plain), os.path.normcase(real)}


def running_from(paths: Iterable[str], folder: Path) -> list[str]:
    """The paths in ``paths`` under ``folder``, compared as Windows does (any case), each side
    both as given and resolved: Windows reports the path a process was started by, junction and
    all (measured), and the folder may be named either way."""
    prefixes = tuple(f.rstrip(os.sep) + os.sep for f in _forms(folder))
    return [p for p in paths if p and any(f.startswith(prefixes) for f in _forms(p))]


def port_open_now(port: int) -> bool:
    """Does something answer on 127.0.0.1:``port``?"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return True
    except OSError:
        return False


# -- whose evidence is it (N-3) ------------------------------------------------------------------


def _pid_in(path: Path) -> int | None:
    """The `pid` a hub wrote into a JSON file (the carrier, its state file). Reads that one field
    and keeps nothing else: both files also hold a token."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid = doc.get("pid") if isinstance(doc, dict) else None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else None


def serves(event: Mapping[str, Any]) -> bool:
    """Was the run that wrote this `loaded` event a hub (`hub serve`, after boot.py's
    `--boot-try <version>` when it ran one)? G5 of the 1.2.0 live run: every boot.py command run
    with the test environment loads the override. An event without a readable `argv` (an override
    from before it was recorded) counts as a hub: it must never hide one."""
    argv = event.get("argv")
    if not isinstance(argv, list):
        return True
    if argv[:1] == ["--boot-try"]:
        argv = argv[2:]
    return argv[:2] == ["hub", "serve"]


def attribute_run(vam_root: Path, out: Path, port: int) -> tuple[list[str], list[int], list[int]]:
    """(why the run's evidence cannot be pinned on the test hub, the test hub pids seen, the
    pids of the other boot.py runs that loaded the override). The test hub runs from
    `<VaM>/vam-mcp` with its state in `<out>/state` (test-env). Every run loading the override
    names both, and one that does not is a problem whether it is a hub or not; only a hub
    (:func:`serves`) may fetch or write the carrier. The carrier and the test hub's own state
    file name a pid."""
    problems: list[str] = []
    try:
        text = (out / FETCH_LOG).read_text(encoding="utf-8")
    except FileNotFoundError:
        return [f"no {out / FETCH_LOG}: the override never ran"], [], []
    events: list[dict[str, Any]] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            problems.append(f"{FETCH_LOG} line {n} is torn")
            continue
        pid = event.get("pid") if isinstance(event, dict) else None
        if not isinstance(pid, int) or isinstance(pid, bool):
            problems.append(f"{FETCH_LOG} line {n} names no hub")
            continue
        events.append(event)
    bundle, test_state = vam_root / BUNDLE_DIR, out / "state"
    loaded: set[int] = set()
    others: set[int] = set()
    for event in (e for e in events if e.get("event") == "loaded"):
        exe, state = event.get("exe"), event.get("state_dir")
        if not isinstance(exe, str) or not running_from([exe], bundle):
            problems.append(f"pid {event['pid']} loaded the override from outside {bundle}")
        elif not isinstance(state, str) or not state or not _same_folder(state, test_state):
            problems.append(f"pid {event['pid']} loaded the override on another state folder")
        else:
            (loaded if serves(event) else others).add(event["pid"])
    if not any(e.get("event") == "loaded" for e in events):
        problems.append("the override never loaded")
    strays = sorted({e["pid"] for e in events if e.get("event") != "loaded"} - loaded)
    problems += [f"pid {pid} fetched, but is not a test hub" for pid in strays]
    hubs = set(loaded)
    running = _pid_in(test_state / f"hub-{port}.json")  # the test hub now (1.2.1 after a restart)
    if running is not None:
        hubs.add(running)
    carrier = vam_root / CARRIER
    if not carrier.is_file():
        problems.append(f"no carrier at {carrier}: no test hub provisioned the link")
    else:
        writer = _pid_in(carrier)
        if writer is None:
            problems.append("the carrier names no hub")
        elif writer not in hubs:
            problems.append(f"the carrier was written by pid {writer}, not a test hub")
    return problems, sorted(hubs), sorted(others - hubs)


# -- the test hub's environment (spec E2, F7) ---------------------------------------------------

#: The plugin's port when its BepInEx config names none (runtime.DEFAULT_PORT; a test pins it).
DEFAULT_PORT = 8760
#: The variables `test-env` clears: each would otherwise reach the test hub from the shell and
#: pin a token, a trust file, a config file or an update switch of the owner's.
CLEARED = (
    "VAM_MCP_TOKEN",
    "VAM_MCP_CONFIG",
    "VAM_MCP_TRUST_FILE",
    "VAM_MCP_FILE_KEYS",
    "VAM_MCP_AUTO_UPDATE",
    "VAM_MCP_UPDATE_CHECK",
)


def cfg_port(vam_root: Path) -> int:
    """The port the plugin dials: `[bridge] port` in its BepInEx config, else the default. Reads
    that one line; nothing else in the file (the token) is kept or shown."""
    try:
        text = (vam_root / BRIDGE_CFG).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return DEFAULT_PORT
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().lower()
        elif section == "bridge":
            m = re.fullmatch(r"port\s*=\s*([0-9]{1,5})", stripped)
            if m and 0 < int(m.group(1)) <= 65535:
                return int(m.group(1))
    return DEFAULT_PORT


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def test_env_lines(vam_root: Path, out: Path, port: int) -> list[str]:
    """The PowerShell lines that start the test hub isolated (spec E2): its own state folder (so
    its config.toml, auto-update.json, update check, trust file and attach file are its own), the
    VaM folder named (so its token goes to the carrier, which is in the snapshot, and the plugin's
    config is not rewritten), self-provisioning off, and the REAL lease file, which F7 requires so
    the swap is excluded from every other session."""
    state = out / "state"
    sets = {
        "VAM_MCP_STATE_DIR": str(state),
        "VAM_MCP_VAM_ROOT": str(vam_root),
        "VAM_MCP_LEASE_FILE": str(vam_root / "claude_coord" / "vam_lease.json"),
        "VAM_MCP_PORT": str(port),
        "VAM_MCP_SELF_PROVISION": "false",
    }
    return [
        *(f"$env:{name} = {_ps_quote(value)}" for name, value in sets.items()),
        *TEST_LINGER_WHY,
        f"$env:{LINGER_VARIABLE} = {_ps_quote(TEST_LINGER_S)}",
        *(f"Remove-Item Env:{name} -ErrorAction SilentlyContinue" for name in CLEARED),
    ]


#: G10 of the 1.2.0 live run: `shared_hub.ENV_LINGER`, how long a hub with no AI app attached
#: stays up. Its default (120 s, counted from the hub's start) ends a test hub that no proxy
#: started before its first auto-update pass, and before an applier tick after VaM closes. A
#: day is long enough for a run; the run stops the hub itself (`hub stop`).
LINGER_VARIABLE = "VAM_MCP_HUB_LINGER"
TEST_LINGER_S = "86400"
TEST_LINGER_WHY = (
    f"# {LINGER_VARIABLE}: with no AI app attached the hub stops 120 s after it starts, before",
    "# its first auto-update pass; a day keeps the test hub up for the run (stop it by hand).",
)


# -- the command line -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Seams:
    """What restore and test-env ask of the machine; tests answer instead."""

    vam_running: Callable[[], bool | None]
    process_paths: Callable[[], list[str] | None]
    port_open: Callable[[int], bool]


def _roots(args: argparse.Namespace) -> dict[str, Path]:
    return {"vam": args.vam_root, "state": args.state_dir}


def _cmd_prepare(args: argparse.Namespace) -> int:
    check_out_folder(args.out)  # before the embeddable Python is fetched
    embed = build_bundle.embeddable(args.embed_zip)
    summary = prepare(args.out, embed=embed, test_version=args.test_version)
    print(json.dumps(summary, indent=2))
    print(
        f"PREPARED: {summary['test_bundle']} (version {summary['version']}, serves "
        f"{summary['test_version']}); every release zip is free of the override"
    )
    return EXIT_OK


def _cmd_check_zips(args: argparse.Namespace) -> int:
    dirty = [(p, hits) for p in args.zips if (hits := override_hits(p))]
    for path, hits in dirty:
        print(f"{path}: {hits}")
    if dirty:
        print(f"FAILED: {len(dirty)} of {len(args.zips)} zip(s) hold the fetch override")
        return EXIT_FAILED
    print(f"CLEAN: none of {len(args.zips)} zip(s) holds the fetch override")
    return EXIT_OK


def _cmd_snapshot(args: argparse.Namespace) -> int:
    roots = check_roots(_roots(args))
    _refuse_inside(roots, args.into)
    if not args.write:
        manifest = scan(roots)
        for key, digest in manifest.files.items():
            print(f"{digest}  {key}")
        print(
            f"DRY RUN: would copy {len(manifest.files)} file(s) and record "
            f"{len(manifest.dirs)} folder(s) into {args.into}; nothing written"
        )
        return EXIT_DRY_RUN
    manifest = take_snapshot(roots, args.into)
    print(
        f"SNAPSHOT: {len(manifest.files)} file(s), {len(manifest.dirs)} folder(s) of "
        f"{', '.join(f'{n}={p}' for n, p in sorted(manifest.roots.items()))} in {args.into}"
    )
    return EXIT_OK


def _cmd_verify(args: argparse.Namespace) -> int:
    bases, snap = _snapshot_for(_roots(args), args.snapshot)
    diffs = differences(scan(bases), snap)
    for line in diffs:
        print(line)
    if diffs:
        print(f"DIFFERS: {len(diffs)} difference(s) from the snapshot")
        return EXIT_FAILED
    print(f"IDENTICAL: {len(snap.files)} file(s) and {len(snap.dirs)} folder(s) match")
    return EXIT_OK


def _snapshot_files(folder: Path, snap: Manifest) -> int:
    """How many files the snapshot ``folder`` holds, refused unless they are exactly its
    manifest, its restored marker and one copy per file the manifest names (a file or folder it
    does not name would be deleted with it), with no link anywhere (never followed: a junction
    to elsewhere would otherwise be emptied)."""
    expected = {Path("manifest.json"), Path(RESTORED_MARKER)}
    expected |= {Path("files", *key.replace(":", "/", 1).split("/")) for key in snap.files}
    folders = {p for f in expected for p in f.parents if p != Path(".")}
    found: list[Path] = []
    pending = [folder]
    while pending:
        for entry in pending.pop().iterdir():
            _refuse_link(entry)
            rel = entry.relative_to(folder)
            if entry.is_dir():
                if rel not in folders:
                    raise HarnessError(f"{folder} holds a folder its manifest does not name: {rel}")
                pending.append(entry)
            elif rel not in expected:
                raise HarnessError(f"{folder} holds a file its manifest does not name: {rel}")
            else:
                found.append(rel)
    return len(found)


def _restored_marker(folder: Path) -> str:
    """Why ``folder`` shows no verified restore from it ("" when it does)."""
    try:
        doc = json.loads((folder / RESTORED_MARKER).read_text(encoding="utf-8"))
        recorded = doc["manifest_sha256"]
    except FileNotFoundError:
        return "no restore has finished from this snapshot: it is still the only way back"
    except (OSError, ValueError, KeyError, TypeError):
        return f"{RESTORED_MARKER} is unreadable"
    if recorded != _sha((folder / "manifest.json").read_bytes()):
        return f"{RESTORED_MARKER} names another manifest"
    return ""


def _mark_restored(folder: Path) -> None:
    doc = {
        "restored_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "manifest_sha256": _sha((folder / "manifest.json").read_bytes()),
    }
    (folder / RESTORED_MARKER).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _cmd_discard(args: argparse.Namespace, seams: Seams) -> int:
    """R2-1: delete a snapshot only once it has done its job: a verified restore marked it, the
    install still matches it NOW, and nothing that could still write (VaM, a test hub) runs."""
    bases, snap = _snapshot_for(_roots(args), args.snapshot)
    folder = args.snapshot.resolve()
    count = _snapshot_files(folder, snap)
    why = _restored_marker(folder) or _busy(args, bases, seams)
    if why:
        print(f"CANNOT RUN: {why}; the snapshot is kept")
        return EXIT_CANNOT_RUN
    diffs = differences(scan(bases), snap)
    for line in diffs:
        print(line)
    if diffs:
        print(f"DIFFERS: {len(diffs)} difference(s) from the snapshot; the snapshot is kept")
        return EXIT_FAILED
    if not args.write:
        print(f"DRY RUN: would delete {folder} ({count} file(s)); nothing deleted")
        return EXIT_DRY_RUN
    shutil.rmtree(folder)
    print(f"DISCARDED: {folder} ({count} file(s)), after verify found the install IDENTICAL")
    return EXIT_OK


def owner_hub_ran(state_dir: Path, snap: Manifest) -> list[str]:
    """R2-2: did the OWNER'S hub run since the snapshot? It never loads the override and removes
    its carrier when it stops, so the fetch log and the carrier cannot show it; its own state
    folder can: its state file while it runs, its log once it has run."""
    state_file, log = owner_hub_files(state_dir, snap.owner_port)
    problems = []
    if state_file.exists():
        problems.append(f"the owner's hub state file {state_file.name} exists: that hub runs")
    now = _log_trace(log)
    if now != snap.owner_log:
        seen = "appeared" if snap.owner_log is None else "is gone" if now is None else "changed"
        problems.append(f"the owner's hub log {log.name} {seen} since the snapshot: that hub ran")
    return problems


def _cmd_check_run(args: argparse.Namespace) -> int:
    vam = args.vam_root.resolve()
    snap = load_snapshot(args.snapshot)
    for name, given in (("vam", vam), ("state", args.state_dir)):
        if not _same_folder(snap.roots[name], given):
            raise HarnessError(f"the snapshot's {name} root is {snap.roots[name]}, not {given}")
    port = args.port if args.port is not None else cfg_port(vam)
    problems, hubs, others = attribute_run(vam, args.out.resolve(), port)
    problems += owner_hub_ran(args.state_dir, snap)
    for line in problems:
        print(line)
    if problems:
        print(f"CANNOT GRADE: {len(problems)} problem(s): {problems[0]}")
        return EXIT_CANNOT_RUN
    print(
        f"ATTRIBUTED: the override and the carrier are the test hub's alone (test hub pids "
        f"{hubs}; other runs {others}, boot.py commands that are no hub); the owner's hub has "
        "not run since the snapshot"
    )
    return EXIT_OK


def _busy(args: argparse.Namespace, bases: Mapping[str, Path], seams: Seams) -> str:
    """Why restore must not write now ("" when nothing stands in the way)."""
    running = seams.vam_running()
    if running is not False:
        return "VaM is running" if running else "cannot tell whether VaM is running"
    paths = seams.process_paths()
    if paths is None:
        return "cannot tell which programs are running"
    hub = running_from(paths, bases["vam"] / BUNDLE_DIR)
    if hub:
        return f"{len(hub)} program(s) run from {bases['vam'] / BUNDLE_DIR} (the test hub?)"
    if args.test_port is not None and seams.port_open(args.test_port):
        return f"something answers on 127.0.0.1:{args.test_port} (the test hub?)"
    return ""


def _cmd_restore(args: argparse.Namespace, seams: Seams) -> int:
    bases, snap = _snapshot_for(_roots(args), args.snapshot)
    plan = plan_restore(scan(bases), snap)
    for line in plan.lines():
        print(line)
    if not args.write:
        print(f"DRY RUN: {len(plan.lines())} change(s) planned; nothing written")
        return EXIT_DRY_RUN
    why = _busy(args, bases, seams)
    if why:
        print(f"CANNOT RUN: {why}; nothing written. Stop it, then run restore again.")
        return EXIT_CANNOT_RUN
    stopped = ""
    try:
        apply_restore(bases, args.snapshot, plan)
    except OSError as exc:
        stopped = f"{type(exc).__name__}: {exc}"
        print(f"restore stopped: {stopped}")
    diffs = differences(scan(bases), snap)
    for line in diffs:
        print(line)
    if diffs or stopped:
        print(
            f"FAILED: {len(diffs)} difference(s) remain after the restore. Each file goes back "
            "whole or not at all, so it is safe to run restore again once the cause is fixed "
            "(a running hub, a locked file)."
        )
        return EXIT_FAILED
    if not plan.lines():
        # R3-1: nothing was written or removed, so this restore proves nothing about the run
        # (one made by mistake before the run would otherwise let discard delete the only way
        # back). No marker, and an earlier one is left as it is.
        print(
            f"NOTHING TO RESTORE: {len(snap.files)} file(s) and {len(snap.dirs)} folder(s) "
            "already match the snapshot; no restore marker written"
        )
        return EXIT_OK
    _mark_restored(args.snapshot.resolve())
    print(f"RESTORED: {len(snap.files)} file(s) and {len(snap.dirs)} folder(s), verified")
    return EXIT_OK


def _cmd_test_env(args: argparse.Namespace, seams: Seams) -> int:
    vam = args.vam_root.resolve()
    if not vam.is_dir():
        raise HarnessError(f"{vam} is not a folder")
    out = args.out.resolve()
    if _inside(out, vam):
        raise HarnessError(f"{out} is inside the VaM folder; keep the test hub's state outside it")
    port = args.port if args.port is not None else cfg_port(vam)
    if seams.port_open(port):
        raise HarnessError(
            f"something answers on 127.0.0.1:{port}; stop the owner's hub first (F7)"
        )
    print("# The test hub's environment (spec E2, F7). Run these in the PowerShell that starts")
    print("# the test bundle's hub and any client attached to it; the owner's state is untouched.")
    for line in test_env_lines(vam, out, port):
        print(line)
    # G13 of the 1.2.0 live run: on by default since D-095, so the auto-update phase tests the
    # shipping default only when nothing is written; the notification phase turns it off.
    print("# Auto-update is on by default (D-095): for the auto-update phase, write nothing.")
    config = out / "state" / CONFIG_TOML
    print(f"# The notification phase turns it off in the test hub's own file: {config}")
    print("#   auto_update = false")
    if port != cfg_port(vam):
        print(f"# VaM's plugin dials {cfg_port(vam)}: {BRIDGE_CFG} needs port {port} (snapshotted)")
    print(f"OK: test hub on 127.0.0.1:{port}, state in {out / 'state'}; nothing written")
    return EXIT_OK


def _cmd_served_check(args: argparse.Namespace) -> int:
    problems = served_check(args.serve, args.version, args.module_dir)
    print(json.dumps({"problems": problems}))
    return EXIT_FAILED if problems else EXIT_OK


def _one_line(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    first = text[0] if text else ""
    if isinstance(exc, HarnessError | build_bundle.BuildError):
        return first
    return f"{type(exc).__name__}: {first}" if first else type(exc).__name__


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="build both releases, the served one and the test bundle")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--embed-zip", type=Path, default=None)
    p.add_argument("--test-version", default=None)
    p = sub.add_parser("check-zips", help="refuse a zip that holds the fetch override")
    p.add_argument("zips", type=Path, nargs="+")
    for command, help_ in (
        ("test-env", "print the isolated test hub's environment"),
        ("check-run", "was the run's evidence the test hub's alone?"),
    ):
        p = sub.add_parser(command, help=help_)
        p.add_argument("--vam-root", type=Path, required=True)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--port", type=int, default=None)
        if command == "check-run":
            p.add_argument("--state-dir", type=Path, required=True, help="the owner's state folder")
            p.add_argument("--snapshot", type=Path, required=True)
    for command, help_ in (
        ("snapshot", "record and copy every file the live run can change"),
        ("verify", "compare those files with a snapshot"),
        ("restore", "put a snapshot's files back exactly"),
        ("discard", "delete a snapshot once verify passes"),
    ):
        p = sub.add_parser(command, help=help_)
        p.add_argument("--vam-root", type=Path, required=True)
        p.add_argument("--state-dir", type=Path, required=True, help="the owner's hub state folder")
        if command == "snapshot":
            p.add_argument("--into", type=Path, required=True)
        else:
            p.add_argument("--snapshot", type=Path, required=True)
        if command != "verify":
            p.add_argument("--write", action="store_true")
        if command in ("restore", "discard"):
            p.add_argument("--test-port", type=int, default=None)
    p = sub.add_parser("served-check", help="(internal) the served release, in a fresh Python")
    p.add_argument("--serve", type=Path, required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--module-dir", type=Path, required=True)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    vam_running: Callable[[], bool | None] = vam_running_now,
    process_paths: Callable[[], list[str] | None] = process_paths_now,
    port_open: Callable[[int], bool] = port_open_now,
) -> int:
    args = _parser().parse_args(argv)
    seams = Seams(vam_running, process_paths, port_open)
    commands: dict[str, Callable[[], int]] = {
        "prepare": lambda: _cmd_prepare(args),
        "check-zips": lambda: _cmd_check_zips(args),
        "test-env": lambda: _cmd_test_env(args, seams),
        "snapshot": lambda: _cmd_snapshot(args),
        "verify": lambda: _cmd_verify(args),
        "restore": lambda: _cmd_restore(args, seams),
        "discard": lambda: _cmd_discard(args, seams),
        "check-run": lambda: _cmd_check_run(args),
        "served-check": lambda: _cmd_served_check(args),
    }
    try:
        return commands[args.command]()
    except CheckFailed as exc:
        print(f"FAILED: {_one_line(exc)}")
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 - nothing was checked: CANNOT RUN, never FAILED (I-1)
        print(f"CANNOT RUN: {_one_line(exc)}")
        return EXIT_CANNOT_RUN


if __name__ == "__main__":
    raise SystemExit(main())
