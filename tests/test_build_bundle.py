# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`scripts/build_bundle.py`: the release zip and the auto-update package (update spec 5, plan
Task 6), built from a FAKE embeddable zip and fake wheels made here. Nothing is downloaded: every
socket connect in this module raises."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts import build_bundle
from scripts.build_bundle import BuildError

REPO = Path(__file__).resolve().parents[1]
VERSION = "1.2.3"
#: The real modules that name the protocols, shipped in the fake vam_mcp wheel as they are, so
#: the build reads the protocol from the code it ships, not from a copy of the values.
SHIPPED_PROTOCOL_SOURCES = {
    f"vam_mcp/{name}": (REPO / "src" / "vam_mcp" / name).read_bytes()
    for name in ("auth.py", "shared_hub.py")
}
PTH = b"python314.zip\r\n.\r\n\r\n# Uncomment to run site.main() automatically\r\n#import site\r\n"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("test_build_bundle made a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _zip(files: dict[str, bytes]) -> bytes:
    """A zip of ``files``, the same bytes on every call: a fixed timestamp, as python.org's own
    zip is one file. With `writestr(name, ...)` each entry took the clock's time, so two calls
    either side of a two-second boundary made two different embeddable zips, and the
    byte-identical-builds tests failed for the fixture, not the build."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


def fake_embed() -> bytes:
    return _zip(
        {
            "python.exe": b"MZ python",
            "pythonw.exe": b"MZ pythonw",
            "python314.dll": b"MZ dll",
            "python314._pth": PTH,
            "python314.zip": _zip({"os.py": b"# stdlib"}),
            "LICENSE.txt": b"PSF",
        }
    )


def _wheel(folder: Path, name: str, version: str, tag: str, files: dict[str, bytes]) -> Path:
    dist = f"{name}-{version}.dist-info"
    meta = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
    licences = [p for p in files if p.startswith(f"{dist}/licenses/")]
    meta += "".join(f"License-File: {p.split('/licenses/', 1)[1]}\n" for p in licences)
    content = {
        **files,
        f"{dist}/METADATA": meta.encode(),
        f"{dist}/WHEEL": f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n".encode(),
    }
    record = "".join(f"{p},,\n" for p in [*content, f"{dist}/RECORD"])
    content[f"{dist}/RECORD"] = record.encode()
    path = folder / f"{name}-{version}-{tag}.whl"
    path.write_bytes(_zip(content))
    return path


class Wheels:
    """A wheel of vam_mcp and a dependency, the lock that names the dependency, and an installer
    standing in for `uv pip install --target` (it unpacks the wheels; it leaves a `bin/` launcher
    and a `__pycache__` the way an installer can)."""

    def __init__(
        self,
        folder: Path,
        dep_files: dict[str, bytes] | None = None,
        *,
        dep_tag: str,
        app_files: dict[str, bytes] | None = None,
    ):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.app = _wheel(
            folder,
            "vam_mcp",
            VERSION,
            "py3-none-any",
            {
                "vam_mcp/__init__.py": f'__version__ = "{VERSION}"\n'.encode(),
                "vam_mcp/__main__.py": b"print('hub')\n",
                **(SHIPPED_PROTOCOL_SOURCES if app_files is None else app_files),
            },
        )
        files = dep_files or {
            "fakedep/__init__.py": b"",
            "fakedep/_native.cp314-win_amd64.pyd": b"MZ pyd",
            "fakedep/_abi.pyd": b"MZ abi3 pyd",
            "fakedep/tests/test_fakedep.py": b"",
            "fakedep-1.0.dist-info/licenses/LICENSE": b"MIT licence text",
        }
        self.dep = _wheel(folder, "fakedep", "1.0", dep_tag, files)
        digest = hashlib.sha256(self.dep.read_bytes()).hexdigest()
        self.lock = folder / "requirements.lock"
        self.lock.write_text(f"fakedep==1.0 \\\n    --hash=sha256:{digest}\n", encoding="utf-8")
        self.commands: list[list[str]] = []

    def run(self, argv: list[str]) -> None:
        self.commands.append(list(argv))
        target = Path(argv[argv.index("--target") + 1])
        wheels = [self.dep] if "-r" in argv else [Path(argv[-1])]
        for wheel in wheels:
            with zipfile.ZipFile(wheel) as z:
                z.extractall(target)
        (target / "bin").mkdir(exist_ok=True)
        (target / "bin" / "tool.exe").write_bytes(b"MZ launcher")
        (target / "fakedep" / "__pycache__").mkdir(parents=True, exist_ok=True)
        (target / "fakedep" / "__pycache__" / "x.cpython-314.pyc").write_bytes(b"pyc")


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    path = tmp_path / "VamMcpBridge.dll"
    path.write_bytes(b"MZ" + b"\0" * 200)
    return path


def fake_mcpb(folder: Path, version: str = VERSION) -> Path:
    """A stand-in for build_mcpb's output: a zip whose manifest names ``version``."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"vam-mcp-{version}.mcpb"
    # A fixed timestamp, as build_mcpb writes: a name-only writestr stamps the current second, and
    # two builds that straddle a second then differ (the reproducibility test failed that way).
    entry = zipfile.ZipInfo("manifest.json", (1980, 1, 1, 0, 0, 0))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(entry, json.dumps({"name": "vam-mcp", "version": version}))
    return path


def _build(
    tmp_path: Path, plugin: Path, wheels: Wheels, *, embed: bytes | None = None, out: str = "dist"
) -> tuple[Path, Path]:
    return build_bundle.build(
        plugin=plugin,
        mcpb=fake_mcpb(tmp_path / f"{out}-mcpb"),
        out=tmp_path / out,
        embed=fake_embed() if embed is None else embed,
        embed_sha256=hashlib.sha256(fake_embed()).hexdigest(),
        wheel=wheels.app,
        lock=wheels.lock,
        run=wheels.run,
    )


@pytest.fixture
def built(tmp_path: Path, plugin: Path) -> Iterator[tuple[Path, Path, Wheels]]:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    full, app = _build(tmp_path, plugin, wheels)
    yield full, app, wheels


def _names(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        return z.namelist()


def test_the_two_zips_are_named_for_the_version(built: tuple[Path, Path, Wheels]) -> None:
    full, app, _ = built
    assert full.name == f"vam-mcp-{VERSION}-win64.zip"
    assert app.name == f"vam-mcp-autoupdate-{VERSION}.zip"


def test_the_full_zip_has_the_vam_folder_layout(
    built: tuple[Path, Path, Wheels], plugin: Path
) -> None:
    full, _, _ = built
    with zipfile.ZipFile(full) as z:
        names = set(z.namelist())
        assert z.read("BepInEx/plugins/VamMcpBridge.dll") == plugin.read_bytes()
        assert z.read("vam-mcp/boot.py") == (REPO / "bundle" / "boot.py").read_bytes()
        assert json.loads(z.read("vam-mcp/current.json")) == {"version": VERSION}
        assert z.read("vam-mcp/current.json").endswith(b"}\n")
    assert f"vam-mcp/app/{VERSION}/vam_mcp/__main__.py" in names
    assert f"vam-mcp/app/{VERSION}/fakedep/_native.cp314-win_amd64.pyd" in names
    assert "vam-mcp/python/python314.zip" in names


def test_the_full_zip_is_the_hub_download(built: tuple[Path, Path, Wheels], tmp_path: Path) -> None:
    # Fresh-install test finding 3 (owner, 2026-12-04): the Hub zip is the primary distribution,
    # so it carries the Claude Desktop extension, a plain-text readme and the licence too.
    full, _, _ = built
    with zipfile.ZipFile(full) as z:
        mcpb = z.read(f"vam-mcp/vam-mcp-{VERSION}.mcpb")
        readme = z.read("vam-mcp/README.txt").decode("utf-8")
        licence = z.read("vam-mcp/LICENSE.txt")
    assert mcpb == (tmp_path / "dist-mcpb" / f"vam-mcp-{VERSION}.mcpb").read_bytes()
    assert f"VaM MCP {VERSION}" in readme and f"vam-mcp-{VERSION}.mcpb" in readme
    assert "{version}" not in readme and "https://github.com/holomancer/vam-mcp" in readme
    assert "\r\n" in readme  # Notepad-friendly line endings
    assert licence == (REPO / "LICENSE").read_bytes()


def test_an_mcpb_for_another_version_stops_the_build(tmp_path: Path, plugin: Path) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    with pytest.raises(BuildError, match="9.9.9"):
        build_bundle.build(
            plugin=plugin,
            mcpb=fake_mcpb(tmp_path / "old", version="9.9.9"),
            out=tmp_path / "dist",
            embed=fake_embed(),
            embed_sha256=hashlib.sha256(fake_embed()).hexdigest(),
            wheel=wheels.app,
            lock=wheels.lock,
            run=wheels.run,
        )


def test_an_mcpb_that_is_not_a_bundle_stops_the_build(tmp_path: Path, plugin: Path) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    bogus = tmp_path / f"vam-mcp-{VERSION}.mcpb"
    bogus.write_bytes(b"not a zip")
    with pytest.raises(BuildError, match="not an MCPB bundle"):
        build_bundle.build(
            plugin=plugin,
            mcpb=bogus,
            out=tmp_path / "dist",
            embed=fake_embed(),
            embed_sha256=hashlib.sha256(fake_embed()).hexdigest(),
            wheel=wheels.app,
            lock=wheels.lock,
            run=wheels.run,
        )


def test_a_missing_mcpb_stops_the_build_with_a_reason(tmp_path: Path) -> None:
    with pytest.raises(BuildError, match="cannot read"):
        build_bundle.checked_mcpb(tmp_path / "nowhere.mcpb", VERSION)


def test_a_crlf_template_keeps_single_crlf_line_ends(tmp_path: Path) -> None:
    template = tmp_path / "README.txt"
    template.write_bytes(b"VaM MCP {version}\r\nsecond\n")
    assert build_bundle.readme_txt("1.0.0", template) == b"VaM MCP 1.0.0\r\nsecond\r\n"


def test_the_readme_names_every_client_connect_knows() -> None:
    from vam_mcp.connect import CLIENTS

    readme = (REPO / "bundle" / "README.txt").read_text(encoding="utf-8")
    for client in CLIENTS:
        assert client in readme or client == "claude-desktop", client


def test_the_app_zip_is_the_contents_of_the_version_folder(
    built: tuple[Path, Path, Wheels],
) -> None:
    full, app, _ = built
    prefix = f"vam-mcp/app/{VERSION}/"
    with zipfile.ZipFile(full) as f, zipfile.ZipFile(app) as a:
        in_full = {n[len(prefix) :]: f.read(n) for n in f.namelist() if n.startswith(prefix)}
        in_app = {n: a.read(n) for n in a.namelist()}
    assert in_app == in_full and "vam_mcp/__init__.py" in in_app


def test_both_zips_carry_protocol_json(built: tuple[Path, Path, Wheels]) -> None:
    """Spec A5: every release names the wire and attach protocol of the code it ships, in the
    app entries, so the update package and the Hub zip both carry it."""
    from vam_mcp import auth, shared_hub, update_apply

    full, app, _ = built
    with zipfile.ZipFile(full) as f, zipfile.ZipFile(app) as a:
        in_full = f.read(f"vam-mcp/app/{VERSION}/protocol.json")
        in_app = a.read("protocol.json")
    assert in_full == in_app
    assert json.loads(in_app) == {"wire": auth.WIRE_PROTOCOL, "attach": shared_hub.ATTACH_PROTOCOL}
    assert build_bundle.PROTOCOL_FILE == update_apply.PROTOCOL_FILE == "protocol.json"
    # The hub's reader reads what the build writes.
    assert update_apply.release_protocol(app.read_bytes()) == update_apply.ReleaseProtocol(
        wire=auth.WIRE_PROTOCOL, attach=shared_hub.ATTACH_PROTOCOL
    )


def test_the_protocol_is_read_from_this_checkouts_real_source() -> None:
    """The build cannot import vam_mcp (the release job installs none of its dependencies), so it
    reads the two constants from the shipped source. A refactor that makes either one something
    the reader cannot see fails here, not in the release job."""
    from vam_mcp import auth, shared_hub

    doc = json.loads(build_bundle.protocol_json(REPO / "src"))
    assert doc == {"wire": auth.WIRE_PROTOCOL, "attach": shared_hub.ATTACH_PROTOCOL}
    assert isinstance(doc["wire"], str) and type(doc["attach"]) is int


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({}, "auth.py"),
        (
            {"vam_mcp/auth.py": b"X = 1\n", **{"vam_mcp/shared_hub.py": b"ATTACH_PROTOCOL = 1\n"}},
            "WIRE_PROTOCOL",
        ),
        (
            {
                "vam_mcp/auth.py": b"WIRE_PROTOCOL = 1\n",
                "vam_mcp/shared_hub.py": b"ATTACH_PROTOCOL = 1\n",
            },
            "WIRE_PROTOCOL",
        ),
        (
            {
                "vam_mcp/auth.py": b'WIRE_PROTOCOL = "1"\n',
                "vam_mcp/shared_hub.py": b"ATTACH_PROTOCOL = True\n",
            },
            "ATTACH_PROTOCOL",
        ),
        (
            {
                "vam_mcp/auth.py": b'WIRE_PROTOCOL = "1"\n',
                "vam_mcp/shared_hub.py": b"ATTACH_PROTOCOL = len('x')\n",
            },
            "ATTACH_PROTOCOL",
        ),
    ],
    ids=["no-sources", "no-wire", "wire-not-str", "attach-bool", "attach-not-literal"],
)
def test_an_app_that_names_no_protocol_stops_the_build(
    tmp_path: Path, plugin: Path, files: dict[str, bytes], why: str
) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64", app_files=files)
    with pytest.raises(BuildError, match=why):
        _build(tmp_path, plugin, wheels)
    assert not (tmp_path / "dist").exists() or not list((tmp_path / "dist").glob("*.zip"))


def test_a_wrong_hash_stops_the_build(tmp_path: Path, plugin: Path) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    tampered = _zip({"python.exe": b"MZ something else", "python314._pth": PTH})
    with pytest.raises(BuildError, match="sha256"):
        _build(tmp_path, plugin, wheels, embed=tampered)
    assert wheels.commands == []  # nothing was installed
    assert not (tmp_path / "dist").exists() or list((tmp_path / "dist").iterdir()) == []


def test_the_real_pin_is_python_3_14_6() -> None:
    assert build_bundle.PYTHON_VERSION == "3.14.6"
    assert (
        build_bundle.PYTHON_SHA256
        == "df901e84a896ff1ee720ad03377e0c8d8c2244fda79808aeeaff6316df1cb75c"
    )
    assert build_bundle.EMBED_URL == (
        "https://www.python.org/ftp/python/3.14.6/python-3.14.6-embed-amd64.zip"
    )


def test_the_only_exes_are_pythons_own(built: tuple[Path, Path, Wheels]) -> None:
    full, app, _ = built
    exes = sorted(n for n in _names(full) if n.lower().endswith(".exe"))
    assert exes == ["vam-mcp/python/python.exe", "vam-mcp/python/pythonw.exe"]
    assert [n for n in _names(app) if n.lower().endswith(".exe")] == []


def test_the_pth_is_the_shipped_one(built: tuple[Path, Path, Wheels]) -> None:
    full, _, _ = built
    with zipfile.ZipFile(full) as z:
        assert z.read("vam-mcp/python/python314._pth") == PTH
        python = {n for n in z.namelist() if n.startswith("vam-mcp/python/")}
    with zipfile.ZipFile(io.BytesIO(fake_embed())) as e:
        assert python == {"vam-mcp/python/" + n for n in e.namelist()}


def test_no_bin_pycache_or_test_folders(built: tuple[Path, Path, Wheels]) -> None:
    full, app, _ = built
    for name in _names(full) + _names(app):
        parts = name.split("/")
        assert "bin" not in parts and "__pycache__" not in parts, name
        assert "tests" not in parts and "test" not in parts, name
        assert not name.endswith(".pyc"), name


def test_every_dependencys_licence_file_is_kept(built: tuple[Path, Path, Wheels]) -> None:
    _, app, _ = built
    with zipfile.ZipFile(app) as z:
        assert z.read("fakedep-1.0.dist-info/licenses/LICENSE") == b"MIT licence text"


@pytest.mark.parametrize(
    ("tag", "files"),
    [
        ("cp313-cp313-win_amd64", None),  # another CPython's build
        ("cp314-cp314-win32", None),  # 32-bit
        ("cp314-cp314-manylinux_2_17_x86_64", None),
        ("py3-none-any", {"fakedep/x.cp313-win_amd64.pyd": b"MZ"}),
        ("cp314-cp314-win_amd64", {"fakedep/x.cp313-win_amd64.pyd": b"MZ"}),
        ("cp314-cp314-win_amd64", {"fakedep/x.cp314-win32.pyd": b"MZ"}),
        ("py3-none-any", {"fakedep/untagged.pyd": b"MZ"}),  # a native file in a pure wheel
    ],
)
def test_every_native_file_is_for_cpython_314_on_win_amd64(
    tmp_path: Path, plugin: Path, tag: str, files: dict[str, bytes] | None
) -> None:
    wheels = Wheels(tmp_path / "wheels", files, dep_tag=tag)
    with pytest.raises(BuildError):
        _build(tmp_path, plugin, wheels)


@pytest.mark.parametrize("tag", ["cp311-abi3-win_amd64", "cp314-cp314-win_amd64"])
def test_abi3_and_cp314_wheels_are_accepted(tmp_path: Path, plugin: Path, tag: str) -> None:
    files = {"fakedep/_rust.pyd": b"MZ", "fakedep/_x.abi3.pyd": b"MZ"}
    wheels = Wheels(tmp_path / "wheels", files, dep_tag=tag)
    full, _ = _build(tmp_path, plugin, wheels)
    assert f"vam-mcp/app/{VERSION}/fakedep/_rust.pyd" in _names(full)


def test_an_entry_over_120_characters_stops_the_build(tmp_path: Path, plugin: Path) -> None:
    long = "fakedep/" + "d" * 90 + "/x.py"  # with vam-mcp/app/1.2.3/ in front: over 120
    wheels = Wheels(tmp_path / "wheels", {long: b""}, dep_tag="py3-none-any")
    with pytest.raises(BuildError, match="120"):
        _build(tmp_path, plugin, wheels)


def test_a_link_in_the_app_stops_the_build(tmp_path: Path, plugin: Path) -> None:
    import _winapi

    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not ours", encoding="utf-8")
    real_run = wheels.run

    def run_and_link(argv: list[str]) -> None:
        real_run(argv)
        target = Path(argv[argv.index("--target") + 1])
        if not (target / "linked").exists():
            _winapi.CreateJunction(str(outside), str(target / "linked"))

    wheels.run = run_and_link  # type: ignore[method-assign]
    with pytest.raises(BuildError, match="link"):
        _build(tmp_path, plugin, wheels)
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "not ours"  # never followed


@pytest.mark.parametrize("bad", ["../x.py", "fakedep/../../x.py", "C:/x.py", "fakedep/a:b"])
def test_every_entry_is_relative_and_plain(bad: str) -> None:
    with pytest.raises(BuildError):
        build_bundle.check_entries([(bad, b"")])


def test_two_builds_are_byte_identical(tmp_path: Path, plugin: Path) -> None:
    first = Wheels(tmp_path / "w1", dep_tag="cp314-cp314-win_amd64")
    second = Wheels(tmp_path / "w2", dep_tag="cp314-cp314-win_amd64")
    a_full, a_app = _build(tmp_path, plugin, first, out="a")
    b_full, b_app = _build(tmp_path, plugin, second, out="b")
    assert a_full.read_bytes() == b_full.read_bytes()
    assert a_app.read_bytes() == b_app.read_bytes()
    with zipfile.ZipFile(a_full) as z:
        assert {i.date_time for i in z.infolist()} == {(1980, 1, 1, 0, 0, 0)}


def test_the_lock_is_hash_checked_binary_only_and_the_wheel_has_no_deps(
    built: tuple[Path, Path, Wheels],
) -> None:
    _, _, wheels = built
    lock_cmd, wheel_cmd = wheels.commands
    for cmd in (lock_cmd, wheel_cmd):
        assert cmd[:3] == ["uv", "pip", "install"]
        assert cmd[cmd.index("--python-platform") + 1] == "x86_64-pc-windows-msvc"
        assert cmd[cmd.index("--python-version") + 1] == "3.14"
    assert "--require-hashes" in lock_cmd
    assert lock_cmd[lock_cmd.index("--only-binary") + 1] == ":all:"
    assert lock_cmd[lock_cmd.index("-r") + 1] == str(wheels.lock)
    assert "--no-deps" in wheel_cmd and wheel_cmd[-1] == str(wheels.app)


def test_a_wheel_that_is_not_vam_mcp_is_refused(tmp_path: Path, plugin: Path) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    with pytest.raises(BuildError, match="vam_mcp"):
        build_bundle.build(
            plugin=plugin,
            mcpb=fake_mcpb(tmp_path / "mcpb"),
            out=tmp_path / "dist",
            embed=fake_embed(),
            embed_sha256=hashlib.sha256(fake_embed()).hexdigest(),
            wheel=wheels.dep,
            lock=wheels.lock,
            run=wheels.run,
        )


def test_a_plugin_that_is_not_a_dll_is_refused(tmp_path: Path) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    text = tmp_path / "VamMcpBridge.dll"
    text.write_text("not a dll", encoding="utf-8")
    with pytest.raises(BuildError, match="plugin"):
        _build(tmp_path, text, wheels)


def test_main_reads_a_local_embeddable_zip_and_never_downloads(
    tmp_path: Path, plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    embed = tmp_path / "python-embed.zip"
    embed.write_bytes(fake_embed())
    monkeypatch.setattr(build_bundle, "PYTHON_SHA256", hashlib.sha256(fake_embed()).hexdigest())
    monkeypatch.setattr(build_bundle, "_run", wheels.run)
    monkeypatch.setattr(build_bundle, "LOCK", wheels.lock)

    def no_download(url: str) -> bytes:
        raise AssertionError(f"downloaded {url}")

    monkeypatch.setattr(build_bundle, "_download", no_download)
    code = build_bundle.main(
        [
            "--plugin",
            str(plugin),
            "--out",
            str(tmp_path / "out"),
            "--embed-zip",
            str(embed),
            "--wheel",
            str(wheels.app),
            "--mcpb",
            str(fake_mcpb(tmp_path / "mcpb")),
        ]
    )
    assert code == 0
    assert (tmp_path / "out" / f"vam-mcp-{VERSION}-win64.zip").is_file()


def test_main_builds_the_extension_when_none_is_given(
    tmp_path: Path, plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    embed = tmp_path / "python-embed.zip"
    embed.write_bytes(fake_embed())
    monkeypatch.setattr(build_bundle, "PYTHON_SHA256", hashlib.sha256(fake_embed()).hexdigest())
    monkeypatch.setattr(build_bundle, "LOCK", wheels.lock)
    mcpb_calls: list[list[str]] = []

    def run(argv: list[str]) -> None:
        if argv[1].endswith("build_mcpb.py"):
            mcpb_calls.append(argv)
            out = Path(argv[argv.index("--out") + 1])
            shutil.copyfile(fake_mcpb(tmp_path / "made"), out)
        else:
            wheels.run(argv)

    monkeypatch.setattr(build_bundle, "_run", run)
    argv = ["--plugin", str(plugin), "--out", str(tmp_path / "out"), "--embed-zip", str(embed)]
    assert build_bundle.main([*argv, "--wheel", str(wheels.app)]) == 0
    assert len(mcpb_calls) == 1
    with zipfile.ZipFile(tmp_path / "out" / f"vam-mcp-{VERSION}-win64.zip") as z:
        assert f"vam-mcp/vam-mcp-{VERSION}.mcpb" in z.namelist()


def test_the_real_installer_command_works_offline(tmp_path: Path, plugin: Path) -> None:
    """The uv command line itself, on fake wheels from a local folder (no index, offline): twice,
    from two wheel folders, and the zips are byte-identical and name no path of the builder's
    (uv writes direct_url.json with the wheel's file:// path, uv_cache.json with a timestamp,
    and a `.lock`: review of the bundle PR, I2)."""
    uv = shutil.which("uv") or str(Path(sys.executable).parent / "uv.exe")
    if not Path(uv).exists():
        pytest.skip("uv is not installed")

    def build_from(folder: str, out: str) -> tuple[Path, Path, Wheels]:
        wheels = Wheels(tmp_path / folder, dep_tag="cp314-cp314-win_amd64")

        def run(argv: list[str]) -> None:
            local = ["--offline", "--no-index", "--find-links", str(wheels.folder)]
            subprocess.run([uv, *argv[1:], *local], check=True, capture_output=True, timeout=120)

        full, app = build_bundle.build(
            plugin=plugin,
            mcpb=fake_mcpb(tmp_path / f"{out}-mcpb"),
            out=tmp_path / out,
            embed=fake_embed(),
            embed_sha256=hashlib.sha256(fake_embed()).hexdigest(),
            wheel=wheels.app,
            lock=wheels.lock,
            run=run,
        )
        return full, app, wheels

    full, app, wheels = build_from("wheels-a", "dist-a")
    names = _names(app)
    assert "vam_mcp/__main__.py" in names and "fakedep/_native.cp314-win_amd64.pyd" in names
    assert not any(n.startswith("fakedep/tests/") for n in names)
    full_b, app_b, _ = build_from("other wheels", "dist-b")
    assert full.read_bytes() == full_b.read_bytes()
    assert app.read_bytes() == app_b.read_bytes()
    home = Path.home()
    user = home.name
    leaks = [str(home), home.as_posix(), "file:", str(tmp_path), f"\\{user}\\", f"/{user}/"]
    with zipfile.ZipFile(app) as z:
        for name in z.namelist():
            text = z.read(name).decode("utf-8", "replace")
            for leak in leaks:
                assert leak not in text, f"{name} holds {leak!r}"
        assert not any(n.endswith(("direct_url.json", "uv_cache.json")) for n in z.namelist())
        assert ".lock" not in z.namelist()
        record = z.read("vam_mcp-1.2.3.dist-info/RECORD").decode()
        assert "direct_url.json" not in record and "uv_cache.json" not in record
    assert wheels.folder.name not in app.read_bytes().decode("latin-1")


def test_the_build_removes_only_inside_its_own_staging_folder(tmp_path: Path, plugin: Path) -> None:
    """The strip deletes from the folder the build made, and nothing else: not the inputs, and
    not a file an installer HARD-LINKED in from its cache (uv links installs from its cache by
    default; the build asks for copies, and a link must still never be emptied or removed at
    its source). `py.typed` is no stray file: it is kept."""
    cache = tmp_path / "installer-cache"
    cache.mkdir()
    for name, data in (("tool.exe", b"MZ cached"), ("py.typed", b""), ("helper.py", b"x = 1\n")):
        (cache / name).write_bytes(data)
    wheels = Wheels(tmp_path / "wheels", dep_tag="cp314-cp314-win_amd64")
    real_run = wheels.run

    def run_and_link(argv: list[str]) -> None:
        real_run(argv)
        target = Path(argv[argv.index("--target") + 1])
        (target / "fakedep" / "tests").mkdir(exist_ok=True)
        for name, where in (
            ("tool.exe", "fakedep/tool.exe"),
            ("py.typed", "fakedep/py.typed"),
            ("helper.py", "fakedep/tests/helper.py"),
        ):
            if not (target / where).exists():
                os.link(cache / name, target / where)

    wheels.run = run_and_link  # type: ignore[method-assign]
    inputs = [wheels.folder, plugin, cache]
    before = {p: tree(p) if p.is_dir() else p.read_bytes() for p in inputs}
    _, app = _build(tmp_path, plugin, wheels)
    after = {p: tree(p) if p.is_dir() else p.read_bytes() for p in inputs}
    assert after == before  # every source, and the linked cache files, byte for byte
    names = _names(app)
    assert "fakedep/py.typed" in names
    assert "fakedep/tool.exe" not in names and "fakedep/tests/helper.py" not in names


def tree(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }
