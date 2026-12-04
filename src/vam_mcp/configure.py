# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-01 / D-100: find VaM, and write the MCP client config without destroying it.

Setup is where a project loses people. The README already explains the steps; this removes the two
that are pure clerical risk -- knowing where VaM lives, and hand-editing a JSON file that some other
tool also owns.

TWO PROPERTIES CARRY THE WHOLE MODULE:

* **DETECTION FAILS CLOSED, LOUDLY.** Guessing the wrong VaM root would provision a token into a
  directory the plugin never reads, and the symptom is a hub that sits at ``connected:false``
  forever -- a bad half-hour with no error message anywhere. So zero candidates and MORE THAN ONE
  candidate are BOTH refusals that name what was found and ask for ``--vam-root``. A confident wrong
  answer is worse than no answer.
* **THE CONFIG IS MERGED, NEVER CLOBBERED.** A client config is shared: it very likely already
  contains other MCP servers a person set up by hand. Writing our entry must preserve every other
  key byte-for-byte, and must say what it replaced when it replaces our own.

Pure functions over injected data -- an existence probe is passed in, and merging is dict-to-dict --
so the whole module tests without a VaM install, a client, or a filesystem.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from vam_mcp.auth import restrict_to_owner

#: The marker that identifies a VaM install root. `VaM.exe` alone is not enough -- a shortcut or a
#: partial copy can carry it -- so the data directory has to be there too.
VAM_ROOT_MARKERS: tuple[str, ...] = ("VaM.exe", "VaM_Data")

#: Env var an operator can set to skip detection entirely.
ENV_VAM_ROOT = "VAM_MCP_VAM_ROOT"

#: The key our entry occupies in a client's `mcpServers` map.
#: The client-config server name -- the SAME as `vam-mcp connect` prints (review of P3-3 I3: two
#: names gave a client two servers with duplicated tools), and what `mcp__vam__<tool>` rules key on.
SERVER_KEY = "vam"


class ConfigureError(RuntimeError):
    """Setup could not proceed. The message is written for a human at a terminal."""


@dataclass(frozen=True)
class Detection:
    """What detection concluded, including the rejected candidates (so a human can see why)."""

    root: Path | None
    considered: tuple[Path, ...]
    reason: str


def explicit_vam_root(env: Mapping[str, str] | None = None) -> Path | None:
    """The folder `VAM_MCP_VAM_ROOT` names, or None when it names none.

    Only an ABSOLUTE path counts (P3-3 review C1). A host fills a setting the user never set with
    something that is not a folder: a Claude Desktop extension passes `${user_config.vam_root}`
    literally when unset, "" when cleared and "null" for a null (mcpb `src/shared/config.ts`, read
    2026-11-15). Every one of those is relative, and a relative path would resolve against the
    directory the client started us in, which for an extension is its own folder. Whether the
    folder is a VaM install is a separate question (`resolve_vam_root`).
    """
    source = os.environ if env is None else env
    raw = (source.get(ENV_VAM_ROOT) or "").strip()
    path = Path(raw).expanduser() if raw else None
    return path if path is not None and path.is_absolute() else None


def resolve_vam_root(
    env: Mapping[str, str] | None = None,
    *,
    exists: Callable[[Path], bool] | None = None,
) -> Detection:
    """THE VaM install: the operator's setting when there is one, else detection.

    A valid setting is authoritative, so a second install elsewhere does not make it refuse -- the
    setting exists for exactly that case (P3-3 review I1). An INVALID setting refuses rather than
    falling back to detection, which could pick a different install than the one the operator named.
    """
    probe = looks_like_vam_root if exists is None else exists
    named = explicit_vam_root(env)
    if named is not None:
        if probe(named):
            return Detection(named, (named,), f"{named} (set by {ENV_VAM_ROOT})")
        return Detection(
            None,
            (named,),
            f"{ENV_VAM_ROOT}={named} does not look like a VaM install (no VaM.exe / VaM_Data)",
        )
    home = bundle_vam_root(exists=probe)
    if home is not None:
        return Detection(home, (home,), f"{home} (the VaM folder this release zip is in)")
    return detect_vam_root(default_candidates(env), exists=probe)


def bundle_vam_root(*, exists: Callable[[Path], bool] | None = None) -> Path | None:
    """The VaM folder the release zip was extracted into, when we run from it; else None.

    Running from `<VaM>/vam-mcp/python/python.exe` names the install better than detection can:
    detection only looks in fixed places, so a zip in `C:/Games/VAMX2` provisioned `C:/Games/VaMX`
    instead (fresh-install test, 2026-12-04, finding 1). This lives here, not in boot.py, because
    app updates do not replace boot.py.
    """
    from vam_mcp.bundle import find_bundle  # local: bundle imports modules that import this one

    probe = looks_like_vam_root if exists is None else exists
    bundle = find_bundle()
    if bundle is None or not probe(bundle.vam_root):
        return None
    return bundle.vam_root


def default_candidates(env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Where a VaM install plausibly lives, most-specific first.

    Deliberately a SHORT list of conventional locations plus the drives actually present. Walking
    whole filesystems would be slow, would surprise people, and would raise the chance of matching
    something that merely looks like VaM.
    """
    env = env if env is not None else os.environ
    out: list[Path] = []
    explicit = explicit_vam_root(env)
    if explicit is not None:
        out.append(explicit)
    for base in (env.get("ProgramFiles"), env.get("ProgramFiles(x86)"), env.get("LOCALAPPDATA")):
        if base:
            out.append(Path(base) / "VaM")
    for drive in ("C:", "D:", "E:"):
        out.append(Path(drive + "/") / "VaM")
        out.append(Path(drive + "/") / "VaMX")
        out.append(Path(drive + "/") / "Games" / "VaM")
        out.append(Path(drive + "/") / "Games" / "VaMX")
        steam = Path(drive + "/") / "Program Files (x86)" / "Steam" / "steamapps"
        out.append(steam / "common" / "VaM")
    seen: set[str] = set()
    unique: list[Path] = []
    for path in out:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return tuple(unique)


def detect_vam_root(
    candidates: Sequence[Path],
    *,
    exists: Callable[[Path], bool],
) -> Detection:
    """Pick THE VaM root, or refuse. Never picks arbitrarily between two.

    ``exists`` answers "is this a VaM root" for one path, so tests drive it without a filesystem.
    """
    found = [path for path in candidates if exists(path)]
    if not found:
        return Detection(None, tuple(candidates), "no VaM install found in any known location")
    if len(found) > 1:
        listed = ", ".join(str(p) for p in found)
        # Refusing here is the point: picking the first would silently provision the token into one
        # install while the person runs the other, and nothing downstream would say so.
        return Detection(None, tuple(found), f"more than one VaM install found ({listed})")
    return Detection(found[0], tuple(found), f"found {found[0]}")


def looks_like_vam_root(path: Path) -> bool:
    """True when every marker is present. Used as the default ``exists`` probe.

    A drive that cannot be read (removed, failing: WinError 1005 or 87) is not a VaM root; it
    must not stop detection from looking at the other candidates.
    """
    try:
        return all((path / marker).exists() for marker in VAM_ROOT_MARKERS)
    except OSError:
        return False


def server_entry(
    command: str, args: Sequence[str], env: Mapping[str, str] | None = None
) -> dict[str, object]:
    """The stanza a client needs to launch the hub."""
    entry: dict[str, object] = {"command": command, "args": list(args)}
    if env:
        entry["env"] = dict(env)
    return entry


def merge_client_config(
    existing: Mapping[str, object] | None, entry: Mapping[str, object]
) -> dict[str, object]:
    """Add/replace ONLY our server key, preserving everything else exactly.

    The config is shared property. Anything we did not put there is copied through untouched --
    including unrelated top-level keys, which some clients use for their own settings.
    """
    merged: dict[str, object] = dict(existing or {})
    servers_raw = merged.get("mcpServers")
    servers: dict[str, object] = dict(servers_raw) if isinstance(servers_raw, Mapping) else {}
    servers[SERVER_KEY] = dict(entry)
    merged["mcpServers"] = servers
    return merged


def read_client_config(path: Path) -> dict[str, object]:
    """Load a client config, or an empty one. A MALFORMED file is an error, not an empty dict.

    Treating unparseable JSON as "nothing there" would overwrite a file whose contents we could not
    read -- exactly the clobber this module exists to prevent.
    """
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigureError(
            f"{path} exists but is not readable JSON ({exc}). Refusing to overwrite it -- "
            "fix or move the file, then re-run."
        ) from exc
    if not isinstance(loaded, dict):
        raise ConfigureError(f"{path} is valid JSON but not an object; refusing to overwrite it")
    return loaded


def write_client_config(path: Path, config: Mapping[str, object]) -> None:
    """Write atomically via tmp+replace, so an interrupted run cannot truncate a shared file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def default_client_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Claude Desktop's config location on Windows; overridable on the command line."""
    env = env if env is not None else os.environ
    appdata = env.get("APPDATA")
    if not appdata:
        raise ConfigureError("APPDATA is not set; pass --client-config explicitly")
    return Path(appdata) / "Claude" / "claude_desktop_config.json"


#: Where BepInEx keeps the plugin's config, where the plugin reads its token from
#: (`Config.Bind("bridge", "token", ...)`) -- SECOND: a token in the hub-provisioned
#: `claude_mcp/bridge_info.json` wins over it (VamMcpBridge.HandshakeToken), which is why the hub
#: rewrites that carrier whenever it knows the install and removes it when it stops.
BRIDGE_CFG_RELATIVE = ("BepInEx", "config", "vam.mcp.bridge.cfg")


def bridge_cfg_path(vam_root: Path) -> Path:
    return vam_root.joinpath(*BRIDGE_CFG_RELATIVE)


#: Where the in-VaM plugin assembly has to land. BepInEx creates `plugins/` itself on first run.
PLUGIN_DLL_RELATIVE = ("BepInEx", "plugins", "VamMcpBridge.dll")

#: A floor on what counts as a plausible plugin assembly, in bytes.
#:
#: NOT arbitrary. `build_plugin.py` takes its output path as a POSITIONAL argument, so a mistyped
#: flag is read as the destination and it writes a ~3 KB assembly containing almost nothing, exit
#: code 0. That has happened in this project. The real plugin is ~150 KB, so a floor here turns
#: "the plugin silently does nothing in VaM" into a refusal at the moment of installing.
MIN_PLUGIN_DLL_BYTES = 32 * 1024

#: Every PE file starts "MZ". Cheap, and it separates a real assembly from a text file or an HTML
#: error page that got saved with a .dll name -- the ordinary outcome of a failed download.
PE_MAGIC = b"MZ"


def plugin_dll_path(vam_root: Path) -> Path:
    return vam_root.joinpath(*PLUGIN_DLL_RELATIVE)


@dataclass(frozen=True)
class PluginInstall:
    """What installing the plugin DLL did, or would do under ``dry_run``."""

    #: "installed" (nothing there), "replaced" (a different DLL was), "current" (byte-identical).
    action: str
    target: Path
    #: Where the previous DLL was copied, when one was replaced. None otherwise.
    backup: Path | None
    reason: str


def check_plugin_source(
    source: Path, *, read_bytes: Callable[[Path], bytes] | None = None
) -> bytes:
    """Return the source DLL's bytes, or refuse with a message written for a human.

    Ordered so a refusal costs nothing: existence, then shape, then size. Each check names the
    actual failure a user is likely to have hit rather than "invalid file".
    """
    reader = read_bytes if read_bytes is not None else (lambda p: p.read_bytes())
    try:
        data = reader(source)
    except OSError as exc:
        raise ConfigureError(
            f"cannot read the plugin DLL at {source}: {exc}. "
            "Pass --plugin-dll <path> pointing at VamMcpBridge.dll from the release."
        ) from exc
    if not data.startswith(PE_MAGIC):
        raise ConfigureError(
            f"{source} is not a Windows assembly (no PE header). A failed download often saves an "
            "HTML error page under the right filename -- re-download VamMcpBridge.dll."
        )
    if len(data) < MIN_PLUGIN_DLL_BYTES:
        raise ConfigureError(
            f"{source} is only {len(data)} bytes; a real VamMcpBridge.dll is ~150 KB. A build "
            "invoked with a mistyped flag writes a tiny assembly that loads and does nothing."
        )
    return data


def plugin_install_plan(
    source_bytes: bytes,
    vam_root: Path,
    *,
    exists: Callable[[Path], bool],
    read_bytes: Callable[[Path], bytes],
) -> PluginInstall:
    """Decide what installing would do, WITHOUT touching the filesystem.

    Separated from the copy so the decision -- and in particular "this is already the same DLL, do
    nothing" -- is testable without a VaM install. The plugins directory must already exist: BepInEx
    creates it, so its absence means BepInEx is not installed (or VaM has never been run since it
    was), and creating it ourselves would produce a directory no loader reads.
    """
    target = plugin_dll_path(vam_root)
    if not exists(target.parent):
        raise ConfigureError(
            f"{target.parent} does not exist. Install BepInEx 5.4.x into {vam_root} and run VaM "
            "once so it creates BepInEx/plugins, then re-run this. (BepInEx 6 is an IL2CPP loader "
            "and will not work here.)"
        )
    if not exists(target):
        return PluginInstall("installed", target, None, "no plugin was installed")
    current = read_bytes(target)
    if current == source_bytes:
        return PluginInstall("current", target, None, "the installed plugin is already this build")
    # Content-addressed backup: repeated installs never overwrite an earlier backup, and
    # re-installing the same previous DLL twice does not pile up copies. VPM's pattern is
    # backup-before-replace; this is that, made idempotent.
    digest = hashlib.sha256(current).hexdigest()[:12]
    backup = target.with_name(f"{target.name}.{digest}.bak")
    return PluginInstall("replaced", target, backup, f"a different plugin was installed ({digest})")


def merge_bridge_cfg(existing: str | None, token: str, *, port: int) -> str:
    """Set `token`/`port` in the `[bridge]` section, PRESERVING every other line.

    BepInEx writes this file itself, with its own comments and the plugin's other settings
    (`enabled`, `heartbeatMs`, `maxOpsPerFrame`, `stallMs`; an older file may still carry `host`,
    which the plugin no longer reads, D-083). Rewriting it wholesale would silently reset those to
    defaults, so the merge is line-wise: known keys are replaced in place
    and everything else -- comments included -- is copied through untouched.
    """
    wanted = {"token": token, "port": str(port)}
    if not existing:
        body = "\n".join(f"{key} = {value}" for key, value in wanted.items())
        return f"[bridge]\n{body}\n"

    lines = existing.splitlines()
    out: list[str] = []
    in_bridge = False
    # A REAL section header, not the text anywhere: a comment that mentions "[bridge]" used to
    # stop the section being added, so the token never landed (P3-4 sweep).
    had_bridge = False
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_bridge:  # leaving [bridge]: add any key it never had
                out.extend(f"{k} = {v}" for k, v in wanted.items() if k not in seen)
            in_bridge = stripped.lower() == "[bridge]"
            had_bridge = had_bridge or in_bridge
            out.append(line)
            continue
        if in_bridge and "=" in stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip()
            if key in wanted:
                seen.add(key)
                out.append(f"{key} = {wanted[key]}")
                continue
        out.append(line)
    if in_bridge:
        out.extend(f"{k} = {v}" for k, v in wanted.items() if k not in seen)
    elif not had_bridge:
        out.append("[bridge]")
        out.extend(f"{k} = {v}" for k, v in wanted.items())
    return "\n".join(out) + "\n"


def write_bridge_cfg(path: Path, text: str) -> None:
    """Atomic tmp+replace, same reason as the client config: never truncate a file BepInEx owns.

    The text carries the link token, so the file is owner-only like the hub's own token files
    (P0-12, audit 04 M2). The temp is locked while still EMPTY, so the secret never sits at default
    permissions. Only the FILE is restricted: the directory is BepInEx's, and VaM writes there.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("", encoding="utf-8")
    restrict_to_owner(tmp)
    tmp.write_text(text, encoding="utf-8")
    try:
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    restrict_to_owner(path)


def install_plugin_dll(source: Path, vam_root: Path, *, dry_run: bool = False) -> PluginInstall:
    """Put the prebuilt plugin where BepInEx will load it, backing up whatever was there.

    The DLL ships PREBUILT (user ruling 2026-07-29) as a separate release asset (D-025), because
    neither distribution framework can write into a game directory: a `.mcpb` installs a server for
    a HOST and a Claude Code plugin installs components for CLAUDE CODE, and neither knows VaM
    exists. So this is the one delivery step the project owns.

    DELIBERATELY DOES NOT DOWNLOAD. Fetching is P4-12's scope; this installs a file the user already
    has, which keeps the network -- and every trust question that comes with it -- out of the path
    that has to work on a machine with no certificate story.

    VERIFIED BY EFFECT: the bytes are read back from the target and compared. A copy call not
    raising is not evidence -- an antivirus quarantine, a full disk or a read-only file all produce
    a plausible-looking success followed by a plugin that never loads.
    """
    data = check_plugin_source(source)
    plan = plugin_install_plan(
        data, vam_root, exists=lambda p: p.exists(), read_bytes=lambda p: p.read_bytes()
    )
    if dry_run or plan.action == "current":
        return plan
    try:
        if plan.backup is not None and not plan.backup.exists():
            plan.backup.write_bytes(plan.target.read_bytes())
        # Atomic, same reason as the two config writers: a half-written assembly in `plugins/` is a
        # loader error on next launch rather than a clean failure now.
        tmp = plan.target.with_suffix(plan.target.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, plan.target)
    except OSError as exc:
        # THE MOST LIKELY REAL FAILURE, and without this it escaped as a raw traceback: Windows
        # locks a loaded assembly, so replacing the DLL while VaM is RUNNING fails with a permission
        # error that says nothing about VaM. Found in review, not by a test -- the test came after.
        raise ConfigureError(
            f"could not write {plan.target}: {exc}. If VaM is running, close it first -- Windows "
            "locks a DLL that BepInEx has loaded. Otherwise check the file is not read-only."
        ) from exc
    written = plan.target.read_bytes()
    if written != data:
        raise ConfigureError(
            f"wrote {plan.target} but it reads back different ({len(written)} bytes, expected "
            f"{len(data)}). Check for antivirus quarantine or a read-only file."
        )
    # Update channel (review I1): a plugin installed this way is not the one the last update
    # installed, and a staged update must not be swapped in over it. Imported here: plugin_update
    # imports this module.
    from vam_mcp.plugin_update import forget_update

    try:
        forget_update(vam_root)
    except OSError as exc:
        raise ConfigureError(
            f"installed {plan.target}, but could not clear the update channel's records in "
            f"{vam_root / 'vam-mcp'}: {exc}. Delete applied.json and the staged folder there."
        ) from exc
    return plan


def remove_server_entry(existing: Mapping[str, object] | None) -> tuple[dict[str, object], bool]:
    """Drop ONLY our server key. Returns the config and whether anything was there.

    The inverse of :func:`merge_client_config`, and it owes the same duty: a config that also holds
    servers someone set up by hand must come back with every one of them untouched. Reporting
    whether the key existed lets the caller distinguish "removed" from "nothing to remove" -- an
    uninstall that says "done" either way teaches people to ignore it.
    """
    out: dict[str, object] = dict(existing or {})
    servers_raw = out.get("mcpServers")
    if not isinstance(servers_raw, Mapping):
        return out, False
    servers: dict[str, object] = dict(servers_raw)
    had = SERVER_KEY in servers
    servers.pop(SERVER_KEY, None)
    out["mcpServers"] = servers
    return out, had


def clear_bridge_token(existing: str | None) -> tuple[str | None, bool]:
    """Blank the token in `[bridge]`, leaving every other line alone. None if there is no file.

    Blanked rather than deleted: the plugin's own default for `token` is the empty string, so an
    empty value is the state BepInEx would have written itself. Removing the key would leave the
    file valid but subtly different from what the plugin expects to find.
    """
    if existing is None:
        return None, False
    lines = existing.splitlines()
    out: list[str] = []
    in_bridge = False
    cleared = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_bridge = stripped.lower() == "[bridge]"
            out.append(line)
            continue
        if in_bridge and "=" in stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip()
            if key == "token":
                if stripped.split("=", 1)[1].strip():
                    cleared = True
                out.append("token = ")
                continue
        out.append(line)
    return "\n".join(out) + "\n", cleared


@dataclass(frozen=True)
class Provisioned:
    """What self-provisioning did, or why it did nothing. Never raises at startup."""

    wrote: bool
    vam_root: Path | None
    reason: str


def self_provision(
    token: str,
    *,
    port: int,
    candidates: Sequence[Path] | None = None,
    exists: Callable[[Path], bool] | None = None,
    read: Callable[[Path], str | None] | None = None,
    write: Callable[[Path, str], None] | None = None,
) -> Provisioned:
    """Put the hub's token where the plugin will read it, WITHOUT anyone running a command (P4-15).

    WHY THIS EXISTS. The user walked the documented install and stopped at the honest place: "you
    cannot expect general users to use CLI". Installing BepInEx and copying a DLL is fine; running
    `vam-mcp configure` is not. And it turns out nothing needed a command in the first place -- the
    hub ALREADY mints a token when none is set, and the ONLY reason `configure` exists is that the
    PLUGIN never receives it. So the hub hands it over itself.

    COMPOSED FROM THE CLI'S OWN FUNCTIONS, deliberately. `detect_vam_root`, `merge_bridge_cfg` and
    `write_bridge_cfg` are reused rather than reimplemented, so the guards that make `configure`
    safe cannot drift away from the path a user actually takes -- which is the path that now matters
    more.

    IT NEVER RAISES. A hub that refuses to start because a game folder was unwritable would be worse
    than one that starts and reports `connected: false`; every failure becomes a `Provisioned` with
    a reason the caller logs.

    REFUSES RATHER THAN GUESSING when more than one VaM install is present -- and that is not
    hypothetical: a second, renamed copy of VaM beside the first is common. Picking the first
    would provision the token into one install while they run the other, and nothing downstream
    would say so.
    """
    # A NON-POSITIVE PORT IS NEVER A REAL SETUP, and writing one would tell the plugin to dial
    # nothing. This guard exists because the test suite ran the startup path with an ephemeral port
    # and this function wrote `port = 0` into the developer's OWN VaM install -- real damage to a
    # real machine, caught only because the harness reported the file as modified. Refusing here is
    # the second line; the first is that tests must not reach a game folder at all (conftest).
    if port <= 0:
        return Provisioned(False, None, f"refusing to provision a non-positive port ({port})")

    probe = looks_like_vam_root if exists is None else exists
    reader = _default_read if read is None else read
    writer = _default_write if write is None else write
    detection = (
        resolve_vam_root(exists=probe)
        if candidates is None
        else detect_vam_root(tuple(candidates), exists=probe)
    )
    if detection.root is None:
        return Provisioned(False, None, detection.reason)

    cfg_path = bridge_cfg_path(detection.root)
    try:
        existing = reader(cfg_path)
    except OSError as exc:
        return Provisioned(False, detection.root, f"could not read {cfg_path}: {exc}")

    merged = merge_bridge_cfg(existing, token, port=port)
    if existing is not None and merged == existing:
        # IDEMPOTENT. Re-writing an identical file on every start would churn the user's game folder
        # and make a real change impossible to spot in a diff.
        return Provisioned(False, detection.root, "already provisioned; nothing to write")

    try:
        writer(cfg_path, merged)
    except OSError as exc:
        return Provisioned(False, detection.root, f"could not write {cfg_path}: {exc}")
    return Provisioned(True, detection.root, f"token provisioned into {cfg_path}")


def _default_read(path: Path) -> str | None:
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def _default_write(path: Path, text: str) -> None:
    write_bridge_cfg(path, text)
