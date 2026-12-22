# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Build the self-contained release: `vam-mcp-<v>-win64.zip` and `vam-mcp-autoupdate-<v>.zip`.

The release zip has the VaM folder's layout, so a user extracts it into the VaM folder the way
every BepInEx plugin installs:

    BepInEx/plugins/VamMcpBridge.dll   the plugin (`--plugin`)
    vam-mcp/python/                    python.org's embeddable CPython, exactly as shipped
    vam-mcp/boot.py                    bundle/boot.py
    vam-mcp/current.json               {"version": "<v>"}
    vam-mcp/app/<v>/                   the vam_mcp wheel and its locked dependencies
    vam-mcp/vam-mcp-<v>.mcpb           the Claude Desktop extension (`build_mcpb.py`)
    vam-mcp/README.txt, LICENSE.txt    a plain-text readme and the licence

The auto-update package is the contents of `app/<v>/`: what an update downloads. Both carry
`protocol.json` at the top of the app entries (`{"wire": <auth.WIRE_PROTOCOL>, "attach":
<shared_hub.ATTACH_PROTOCOL>}`), so a hub reads the release's protocols from the verified download
before it applies anything (`update_apply.release_protocol`).

How the app folder is made: `uv pip install --target` for Windows x64 and CPython 3.14, whatever
the build host runs. `requirements.lock` goes in with `--require-hashes --only-binary :all:`
(exactly what pip-audit checked, and no source build), then the vam_mcp wheel with `--no-deps`.
Then the build strips what the hub never runs (installer launchers in `bin/`, every other `.exe`,
`__pycache__`, test folders), and refuses: a native file for another Python or platform, a link, an
entry that leaves its folder or is over 120 characters (so the VaM folder's own path has room under
Windows' 260), and an embeddable zip whose sha256 is not the pinned one. The same inputs give
byte-identical zips (one fixed timestamp and mode, as in `build_mcpb.py`); without `--mcpb`, the
extension is built first and its `uv lock` resolves against the live index.

`--smoke` (Windows) then starts the built bundle in isolation from a path with a space and an
e-acute: `initialize`, at least 80 tools, `vam_health`, `hub stop`, no process left, and a `.pth`
planted in the user's site-packages never runs. It runs where the release is built (CI).

Usage:  python scripts/build_bundle.py --plugin VamMcpBridge.dll [--out dist]
                                       [--embed-zip <python-3.14.6-embed-amd64.zip>]
                                       [--wheel <vam_mcp wheel>] [--mcpb <built .mcpb>] [--smoke]
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import csv
import hashlib
import io
import json
import os
import random
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / "bundle" / "boot.py"
#: The plain-text readme the release zip carries; `{version}` is filled in at build time.
README_TXT = ROOT / "bundle" / "README.txt"
LICENSE = ROOT / "LICENSE"
LOCK = ROOT / "requirements.lock"

#: python.org's embeddable CPython, pinned by version and by the sha256 its release page lists.
PYTHON_VERSION = "3.14.6"
PYTHON_SHA256 = "df901e84a896ff1ee720ad03377e0c8d8c2244fda79808aeeaff6316df1cb75c"
EMBED_URL = (
    f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
)
#: What the dependencies are installed for.
TARGET_PLATFORM = "x86_64-pc-windows-msvc"
TARGET_PYTHON = "3.14"
_CP = "cp314"
_PLATFORM_TAG = "win_amd64"

PLUGIN_ENTRY = "BepInEx/plugins/VamMcpBridge.dll"
BUNDLE_DIR = "vam-mcp"
#: The only executables the bundle ships: the embeddable Python's own.
PYTHON_EXES = (f"{BUNDLE_DIR}/python/python.exe", f"{BUNDLE_DIR}/python/pythonw.exe")
#: The longest entry name. The VaM folder's own path comes in front of it, under Windows' 260.
MAX_ENTRY_CHARS = 120
#: Every zip entry gets this timestamp and mode, so the same inputs give the same bytes.
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_ZIP_MODE = 0o644 << 16
#: What the hub never runs: an installer's launcher folder, caches, tests.
_STRIP_TOP = ("bin", "Scripts")
_STRIP_DIRS = ("__pycache__", "tests", "test")
_STRIP_SUFFIXES = (".exe", ".pyc", ".pyo")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
#: A native module's name tag: `name.cp314-win_amd64.pyd` (abi3 modules carry `.abi3` or none).
_PYD_TAG = re.compile(r"\.(cp\d+)-(win32|win_amd64|win_arm64)\.pyd$", re.IGNORECASE)
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){0,3}", re.ASCII)
#: Windows' reserved device names, which no entry may be called (with any extension).
_DEVICES = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", re.IGNORECASE)
#: The app entry naming the release's protocols (`update_apply.PROTOCOL_FILE`, pinned equal by
#: tests/test_build_bundle.py: the build cannot import vam_mcp, see :func:`protocol_json`).
PROTOCOL_FILE = "protocol.json"
#: Each key of `protocol.json`: the module of the SHIPPED app that defines it, its constant, and
#: the type it must have.
_PROTOCOL_SOURCES: tuple[tuple[str, str, str, type], ...] = (
    ("wire", "vam_mcp/auth.py", "WIRE_PROTOCOL", str),
    ("attach", "vam_mcp/shared_hub.py", "ATTACH_PROTOCOL", int),
)


class BuildError(RuntimeError):
    """The build cannot produce a bundle; the message says why."""


Run = Callable[[list[str]], None]


def _run(argv: list[str]) -> None:
    subprocess.run(argv, check=True)


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - a pinned https URL
        data: bytes = response.read()
    return data


def embeddable(path: Path | None, *, sha256: str = "") -> bytes:
    """The embeddable zip's bytes, from ``path`` or python.org, checked against the pin."""
    data = path.read_bytes() if path is not None else _download(EMBED_URL)
    return checked_embed(data, sha256 or PYTHON_SHA256)


def checked_embed(data: bytes, sha256: str) -> bytes:
    actual = hashlib.sha256(data).hexdigest()
    if actual != sha256:
        raise BuildError(
            f"the embeddable Python's sha256 is {actual}, not the pinned {sha256}: refusing it"
        )
    return data


def wheel_version(wheel: Path) -> str:
    """The version of a vam_mcp wheel, from its file name (PEP 427)."""
    parts = wheel.name.split("-")
    if len(parts) < 5 or parts[0] != "vam_mcp" or not wheel.name.endswith(".whl"):
        raise BuildError(f"{wheel.name} is not a vam_mcp wheel")
    if not _VERSION.fullmatch(parts[1]):
        raise BuildError(f"vam_mcp {parts[1]} is not a plain release version")
    return parts[1]


def install_app(target: Path, wheel: Path, lock: Path, run: Run) -> None:
    """The dependencies (hash-checked, binary only), then vam_mcp itself (no dependencies)."""
    base = [
        "uv",
        "pip",
        "install",
        "--target",
        str(target),
        "--python-platform",
        TARGET_PLATFORM,
        "--python-version",
        TARGET_PYTHON,
        "--link-mode",
        "copy",
    ]
    run([*base, "--require-hashes", "--only-binary", ":all:", "-r", str(lock)])
    run([*base, "--no-deps", str(wheel)])


#: What an installer writes about THIS install rather than the package: the wheel's local path
#: (`direct_url.json`, a file:// URL with the builder's user name), its cache's bookkeeping
#: (`uv_cache.json`, a timestamp), and who installed it and why (`INSTALLER`, `REQUESTED`).
#: Shipped, they would make two builds differ and name the build machine in the update package.
_INSTALL_RECORDS = ("direct_url.json", "uv_cache.json", "INSTALLER", "REQUESTED")


def scrub_install(app: Path) -> None:
    """Remove the installer's own records (and its `.lock`) from ``app``, and their RECORD rows."""
    with contextlib.suppress(FileNotFoundError):
        (app / ".lock").unlink()
    for dist_info in sorted(app.glob("*.dist-info")):
        gone = set()
        for name in _INSTALL_RECORDS:
            path = dist_info / name
            if path.is_file():
                path.unlink()
                gone.add(f"{dist_info.name}/{name}")
        record = dist_info / "RECORD"
        if not gone or not record.is_file():
            continue
        kept = []
        for line in record.read_text(encoding="utf-8").splitlines(keepends=True):
            row = next(csv.reader([line]), [])
            if not row or row[0].replace("\\", "/") not in gone:
                kept.append(line)
        record.write_text("".join(kept), encoding="utf-8", newline="")


def _is_link(path: Path) -> bool:
    st = os.lstat(path)
    attrs = getattr(st, "st_file_attributes", 0)
    return stat.S_ISLNK(st.st_mode) or bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _walk(folder: Path) -> list[Path]:
    """Every path under ``folder``, refusing a link before anything follows it."""
    found: list[Path] = []
    pending = [folder]
    while pending:
        for entry in sorted(pending.pop().iterdir()):
            if _is_link(entry):
                raise BuildError(f"{entry.relative_to(folder)} is a link: refusing to ship it")
            found.append(entry)
            if entry.is_dir():
                pending.append(entry)
    return found


def strip_app(app: Path) -> None:
    """Remove what the hub never runs. Refuses a link first, so nothing outside is touched."""
    for path in _walk(app):
        if not path.exists():
            continue  # inside a folder removed below
        if path.is_dir():
            top = path.parent == app and path.name in _STRIP_TOP
            if top or path.name.lower() in _STRIP_DIRS:
                shutil.rmtree(path)
        elif path.name.lower().endswith(_STRIP_SUFFIXES):
            path.unlink()


def _wheel_tags(dist_info: Path) -> list[tuple[str, str, str]]:
    tags = []
    for line in (dist_info / "WHEEL").read_text(encoding="utf-8").splitlines():
        if line.startswith("Tag:"):
            interpreter, abi, platform = line.split(":", 1)[1].strip().split("-")
            tags.append((interpreter, abi, platform))
    return tags


def _native(tag: tuple[str, str, str]) -> bool:
    interpreter, abi, platform = tag
    if platform != _PLATFORM_TAG:
        return False
    if abi == "abi3":
        return interpreter.startswith("cp3") and int(interpreter[2:] or 0) <= int(_CP[2:])
    return interpreter == _CP and abi == _CP


def check_app(app: Path) -> None:
    """Every wheel is for this Python and platform (or pure), and every native module is too."""
    for module in ("__init__.py", "__main__.py"):
        if not (app / "vam_mcp" / module).is_file():
            raise BuildError(f"the app folder has no vam_mcp/{module}")
    owner: dict[str, bool] = {}  # relative path -> its wheel is native for this target
    for dist_info in sorted(app.glob("*.dist-info")):
        tags = _wheel_tags(dist_info)
        pure = all(t[2] == "any" for t in tags) and tags
        native = any(_native(t) for t in tags)
        if not (pure or native):
            raise BuildError(f"{dist_info.name} is built for {tags}, not CPython 3.14 on win_amd64")
        record = (dist_info / "RECORD").read_text(encoding="utf-8")
        for row in csv.reader(record.splitlines()):
            if row:
                owner[os.path.normcase(row[0].replace("\\", "/"))] = native
    for path in sorted(app.rglob("*.pyd")):
        rel = path.relative_to(app).as_posix()
        tagged = _PYD_TAG.search(path.name)
        if tagged and (tagged.group(1).lower() != _CP or tagged.group(2).lower() != _PLATFORM_TAG):
            raise BuildError(f"{rel} is built for {tagged.group(1)}-{tagged.group(2)}")
        if not owner.get(os.path.normcase(rel), False):
            raise BuildError(f"{rel} comes from no wheel built for CPython 3.14 on win_amd64")


def _module_constant(module: Path, name: str) -> object:
    """The literal a module-level ``name = <literal>`` assigns in ``module``, without running it."""
    try:
        tree = ast.parse(module.read_bytes(), filename=str(module))
    except (OSError, SyntaxError, ValueError) as exc:
        raise BuildError(f"cannot read {name} from {module.name}: {exc}") from exc
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            try:
                return ast.literal_eval(value)
            except ValueError as exc:
                raise BuildError(f"{module.name}'s {name} is not a literal") from exc
    raise BuildError(f"{module.name} assigns no {name}")


def protocol_json(app: Path) -> bytes:
    """`protocol.json` for the app in ``app``: the wire and attach protocol THE SHIPPED CODE
    speaks, read from its own source with `ast`. Not imported: the release job runs this script
    with none of vam_mcp's dependencies installed, and the shipped wheel is the truth, not whatever
    vam_mcp the build host has. Refuses, naming the constant, an app that names none."""
    doc: dict[str, object] = {}
    for key, module, name, kind in _PROTOCOL_SOURCES:
        path = app / module
        if not path.is_file():
            raise BuildError(f"the app has no {module}, so it names no {name}")
        value = _module_constant(path, name)
        if type(value) is not kind:  # exactly: True is an int, and must not pass as one
            raise BuildError(f"{module}'s {name} is {value!r}, not a {kind.__name__}")
        doc[key] = value
    return (json.dumps(doc, sort_keys=True) + "\n").encode("utf-8")


def check_entries(entries: Sequence[tuple[str, bytes]]) -> None:
    """Every entry relative, plain, unique, and at most MAX_ENTRY_CHARS; no stray executable."""
    seen: set[str] = set()
    for name, _data in entries:
        parts = name.split("/")
        if (
            not name
            or "\\" in name
            or ":" in name
            or name.startswith("/")
            or any(p in ("", ".", "..") for p in parts)
            or any(_DEVICES.fullmatch(p) or p != p.rstrip(". ") for p in parts)
        ):
            raise BuildError(f"refusing the zip entry {name!r}: not a plain relative path")
        if len(name) > MAX_ENTRY_CHARS:
            raise BuildError(
                f"the zip entry {name} is {len(name)} characters, over {MAX_ENTRY_CHARS}"
            )
        key = name.lower()
        if key in seen:
            raise BuildError(f"the zip entry {name} is there twice")
        seen.add(key)
        if key.endswith(".exe") and name not in PYTHON_EXES:
            raise BuildError(f"{name} is an executable the bundle does not ship")


def write_zip(out: Path, entries: Sequence[tuple[str, bytes]]) -> Path:
    """Reproducibly: sorted entries, one timestamp, one mode."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as z:
        for name, data in sorted(entries):
            info = zipfile.ZipInfo(name, _ZIP_EPOCH)
            info.external_attr = _ZIP_MODE
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out


def _files(folder: Path) -> list[tuple[str, bytes]]:
    return [
        (p.relative_to(folder).as_posix(), p.read_bytes()) for p in _walk(folder) if p.is_file()
    ]


def checked_mcpb(path: Path, version: str) -> bytes:
    """The Claude Desktop extension's bytes, refused unless its manifest names ``version``."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BuildError(f"cannot read the extension {path}: {exc}") from exc
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            found = json.loads(z.read("manifest.json")).get("version")
    except (zipfile.BadZipFile, KeyError, ValueError, AttributeError) as exc:
        raise BuildError(f"{path} is not an MCPB bundle ({exc})") from exc
    if found != version:
        raise BuildError(f"{path} is version {found}, but this build is {version}")
    return data


def readme_txt(version: str, template: Path = README_TXT) -> bytes:
    """The release zip's readme, with Windows line endings so Notepad shows it as written."""
    text = template.read_text(encoding="utf-8").replace("{version}", version)
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def build(
    *,
    plugin: Path,
    mcpb: Path,
    out: Path,
    embed: bytes,
    wheel: Path,
    lock: Path = LOCK,
    run: Run = _run,
    embed_sha256: str = "",
) -> tuple[Path, Path]:
    """Both zips into ``out``; returns (the release zip, the auto-update package).

    Beside the plugin and the hub, the release zip carries the Claude Desktop extension, a
    plain-text readme and the licence, so one download is enough for any client.
    """
    checked_embed(embed, embed_sha256 or PYTHON_SHA256)
    version = wheel_version(wheel)
    dll = plugin.read_bytes()
    if not dll.startswith(b"MZ"):
        raise BuildError(f"the plugin {plugin} is not a DLL")
    extension = checked_mcpb(mcpb, version)
    with zipfile.ZipFile(io.BytesIO(embed)) as z:
        python = [(f"{BUNDLE_DIR}/python/{i.filename}", z.read(i)) for i in z.infolist()]
        python = [(name, data) for name, data in python if not name.endswith("/")]
    with tempfile.TemporaryDirectory(prefix="vam-mcp-bundle-") as tmp:
        app = Path(tmp) / "app"
        app.mkdir()
        install_app(app, wheel, lock, run)
        _walk(app)  # a link is refused before the strip touches anything
        scrub_install(app)
        strip_app(app)
        check_app(app)
        app_entries = [*_files(app), (PROTOCOL_FILE, protocol_json(app))]
    current = (json.dumps({"version": version}) + "\n").encode("utf-8")
    full = [
        (PLUGIN_ENTRY, dll),
        *python,
        (f"{BUNDLE_DIR}/boot.py", BOOT.read_bytes()),
        (f"{BUNDLE_DIR}/current.json", current),
        (f"{BUNDLE_DIR}/vam-mcp-{version}.mcpb", extension),
        (f"{BUNDLE_DIR}/README.txt", readme_txt(version)),
        (f"{BUNDLE_DIR}/LICENSE.txt", LICENSE.read_bytes()),
        *((f"{BUNDLE_DIR}/app/{version}/{name}", data) for name, data in app_entries),
    ]
    check_entries(full)
    check_entries(app_entries)
    return (
        write_zip(out / f"vam-mcp-{version}-win64.zip", full),
        write_zip(out / f"vam-mcp-autoupdate-{version}.zip", app_entries),
    )


def build_wheel(into: Path) -> Path:
    """This checkout's vam_mcp wheel (needs uv)."""
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(into), str(ROOT)], check=True)
    wheels = sorted(into.glob("vam_mcp-*.whl"))
    if len(wheels) != 1:
        raise BuildError(f"expected one vam_mcp wheel in {into}, found {len(wheels)}")
    return wheels[0]


# -- the smoke test (Windows, where the release is built) -----------------------------------------

#: Test VaM ports come from below Windows' ephemeral range (tests/test_shared_hub.py says why).
_SMOKE_PORTS = range(20000, 32768)
MIN_TOOLS = 80
#: The whole session (start, initialize, tools/list, vam_health) must answer within this.
SMOKE_TIMEOUT_S = 120.0


def _free_port() -> int:
    for _ in range(200):
        port = random.choice(_SMOKE_PORTS)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise BuildError("no free port for the smoke test")


def _extract(bundle: Path, into: Path) -> None:
    with zipfile.ZipFile(bundle) as z:
        check_entries([(i.filename, b"") for i in z.infolist()])
        z.extractall(into)


def _pid_alive(pid: int) -> bool:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def smoke(bundle: Path, *, min_tools: int = MIN_TOOLS) -> None:
    """Start the built bundle in isolation and check it serves; raise BuildError if not."""
    with tempfile.TemporaryDirectory(prefix="vam-mcp smoke é ") as tmp:
        base = Path(tmp)
        vam = base / "VaM é"
        _extract(bundle, vam)
        python = vam / BUNDLE_DIR / "python" / "python.exe"
        boot = vam / BUNDLE_DIR / "boot.py"
        marker = base / "user-site-ran"
        user_site = base / "appdata" / "Python" / "Python314" / "site-packages"
        user_site.mkdir(parents=True)
        (user_site / "planted.pth").write_text(
            f"import os; open({str(marker)!r}, 'w').close()\n", encoding="utf-8"
        )
        port = _free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith("VAM_MCP_")}
        env.update(
            {
                "APPDATA": str(base / "appdata"),
                "VAM_MCP_STATE_DIR": str(base / "state"),
                "VAM_MCP_PORT": str(port),
                "VAM_MCP_LEASE_FILE": str(base / "lease.json"),
                "VAM_MCP_TRUST_FILE": str(base / "trust.json"),
                "VAM_MCP_VAM_ROOT": str(base / "no VaM here"),
                "VAM_MCP_SELF_PROVISION": "false",
                "VAM_MCP_HUB_LINGER": "5",
            }
        )
        started = time.monotonic()
        proc = subprocess.Popen(
            [str(python), str(boot)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=str(base),
        )
        watchdog = threading.Timer(SMOKE_TIMEOUT_S, proc.kill)  # a hung bundle fails, not hangs
        watchdog.start()
        try:
            tools, health = _session(proc, min_tools)
        finally:
            watchdog.cancel()
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        state = base / "state" / f"hub-{port}.json"
        daemon = json.loads(state.read_text(encoding="utf-8"))["pid"] if state.exists() else 0
        stop = subprocess.run(
            [str(python), str(boot), "hub", "stop"], env=env, capture_output=True, timeout=60
        )
        deadline = time.monotonic() + 30
        while daemon and _pid_alive(int(daemon)) and time.monotonic() < deadline:
            time.sleep(0.2)
        if daemon and _pid_alive(int(daemon)):
            raise BuildError(f"the hub daemon (pid {daemon}) is still running after `hub stop`")
        if stop.returncode != 0:
            raise BuildError(f"`hub stop` exited {stop.returncode}: {stop.stderr!r}")
        if marker.exists():
            raise BuildError("a .pth in the user's site-packages ran inside the bundle")
        print(
            f"smoke: {tools} tools, vam_health answered ({health}), stopped cleanly, in "
            f"{time.monotonic() - started:.1f}s from {vam}"
        )


def _session(proc: subprocess.Popen[bytes], min_tools: int) -> tuple[int, str]:
    assert proc.stdin is not None and proc.stdout is not None

    def send(doc: dict[str, object]) -> None:
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(doc) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def reply(want: int) -> dict[str, object]:
        assert proc.stdout is not None
        while True:
            line = proc.stdout.readline()
            if not line:
                err = proc.stderr.read() if proc.stderr is not None else b""
                raise BuildError(f"the bundle closed its output: {err.decode(errors='replace')}")
            doc = json.loads(line)
            if isinstance(doc, dict) and doc.get("id") == want:
                if "error" in doc:
                    raise BuildError(f"request {want} failed: {doc['error']}")
                return doc

    send(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "build_bundle smoke", "version": "0"},
            },
        }
    )
    reply(1)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    names: list[str] = []
    cursor: object = None
    request = 2
    while True:
        params = {"cursor": cursor} if cursor else {}
        send({"jsonrpc": "2.0", "id": request, "method": "tools/list", "params": params})
        result = reply(request)["result"]
        assert isinstance(result, dict)
        names += [str(t["name"]) for t in result["tools"]]
        cursor = result.get("nextCursor")
        request += 1
        if not cursor:
            break
    if len(names) < min_tools or "vam_health" not in names:
        raise BuildError(f"the bundle serves {len(names)} tools, fewer than {min_tools}")
    send(
        {
            "jsonrpc": "2.0",
            "id": request,
            "method": "tools/call",
            "params": {"name": "vam_health", "arguments": {}},
        }
    )
    result = reply(request)["result"]
    assert isinstance(result, dict)
    if result.get("isError"):
        raise BuildError(f"vam_health failed in the bundle: {result}")
    return len(names), "isError false"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--plugin", type=Path, required=True, help="the built VamMcpBridge.dll")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--embed-zip", type=Path, default=None, help="a local embeddable zip (else downloaded)"
    )
    parser.add_argument("--wheel", type=Path, default=None, help="a built wheel (else built)")
    parser.add_argument(
        "--mcpb", type=Path, default=None, help="a built .mcpb (else scripts/build_mcpb.py)"
    )
    parser.add_argument("--smoke", action="store_true", help="start the built bundle and check it")
    args = parser.parse_args(argv)
    try:
        embed = embeddable(args.embed_zip)
        with tempfile.TemporaryDirectory(prefix="vam-mcp-wheel-") as tmp:
            wheel = args.wheel or build_wheel(Path(tmp))
            mcpb = args.mcpb
            if mcpb is None:
                mcpb = Path(tmp) / f"vam-mcp-{wheel_version(wheel)}.mcpb"
                _run([sys.executable, str(ROOT / "scripts" / "build_mcpb.py"), "--out", str(mcpb)])
            full, app = build(
                plugin=args.plugin,
                mcpb=mcpb,
                out=args.out,
                embed=embed,
                wheel=wheel,
                lock=LOCK,
                run=_run,
            )
        for path in (full, app):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            print(f"built {path} ({path.stat().st_size} bytes, sha256:{digest})")
        if args.smoke:
            smoke(full)
    except BuildError as exc:
        print(f"build_bundle: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
