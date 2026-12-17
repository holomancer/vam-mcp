# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-07: the command-line way to approve plugins -- `vam-mcp trust list|pending|opt-in|opt-out`.

Since 2026-11-15 the MCP client is the only human gate (owner ruling), so a person can also
approve a plugin by asking their agent: `vam_trust_list` then `vam_trust_plugin`, a tool every
client asks about and `vam_invoke` refuses. This command line stays as a convenience; it edits the
same trust file, and a running hub merges either kind of change (`app.HubApp.refresh_trust`).

WHAT IT OPERATES ON. The trust FILE, not a running hub -- by default `<hub state dir>/trust.json`.
A running hub re-reads that file within seconds (Phase 5 E-2), so a grant takes effect live and
connected clients are told their tool list changed. (It used to need a hub restart, and the hub
then overwrote the file from its startup copy, undoing a grant made while it ran.)

WHERE THE HASH COMES FROM. A grant names a plugin PACKAGE script and is bound to a hash of its
declared tools (D-082: not its version), so a human cannot compute it from a `.var` on disk. The
hub writes every discovered, un-granted plugin beside the trust file, and `trust pending` prints
each one with the exact opt-in command.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from vam_mcp import update_apply
from vam_mcp.auth import generate_token
from vam_mcp.bundle import command_line, find_bundle, readable_command, self_command
from vam_mcp.call_cli import (
    EXIT_BAD_ARGUMENTS,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_UNREACHABLE,
    leaf_messages,
)
from vam_mcp.configure import (
    ENV_VAM_ROOT,
    SERVER_KEY,
    ConfigureError,
    bridge_cfg_path,
    check_plugin_source,
    clear_bridge_token,
    default_client_config_path,
    install_plugin_dll,
    looks_like_vam_root,
    merge_bridge_cfg,
    merge_client_config,
    plugin_dll_path,
    read_client_config,
    remove_server_entry,
    resolve_vam_root,
    server_entry,
    write_bridge_cfg,
    write_client_config,
)
from vam_mcp.lease import lease_path
from vam_mcp.models import ProviderKind, namespace_prefix
from vam_mcp.trust import TrustError, TrustStore
from vam_mcp.trust_persistence import (
    ENV_TRUST_FILE,
    PENDING_FILE_NAME,
    TrustLockBusy,
    TrustPersistenceError,
    load_trust,
    resolve_trust_path,
    save_trust,
    trust_file_lock,
)
from vam_mcp.updater import (
    ASSET_NAME,
    DEFAULT_REPO,
    NoRelease,
    RateLimited,
    UpdateError,
    check_release,
    fetch_latest,
    installed_plugin_version,
    is_newer,
    release_fetch,
)
from vam_mcp.vam_benchmark import NAMES as _BENCHMARKS

#: How long a CLI trust change waits for the hub to finish writing the trust file.
CLI_LOCK_TIMEOUT_SEC = 5.0


def usage_epilog() -> str:
    """The help's closing line, naming the command this install has (the release bundle has no
    `vam-mcp` command: there it is the bundle's own Python and boot.py)."""
    pending = command_line("trust", "pending")
    return (
        f"A running hub re-reads the trust file within seconds. `{pending}` lists the plugins "
        "the hub has discovered and prints the exact opt-in command for each."
    )


def _resolve_path(explicit: str | None, env: dict[str, str] | None = None) -> Path:
    if explicit:
        return Path(explicit)
    # Phase 5 E-2: the same default the hub uses, so the two always meet at one file.
    return resolve_trust_path(env if env is not None else dict(os.environ))


def _load(path: Path) -> TrustStore:
    try:
        return load_trust(path)
    except TrustPersistenceError as exc:
        # LOUD, and it must stay loud here too: silently starting empty would let a human
        # "re-approve" everything over a corrupt or tampered file without ever being told.
        raise SystemExit(f"refusing to continue: {exc}") from exc


def _resolve_vam_root(explicit: str | None, environ: dict[str, str]) -> Path:
    """The VaM root, from `--vam-root` or detection. Raises `ConfigureError` with what to do next.

    Shared by `configure` and `update`, because detection that GUESSES is the failure both of them
    have to avoid and a second copy is how one of them stops refusing an ambiguous machine.
    """
    if explicit:
        root = Path(explicit)
        if not looks_like_vam_root(root):
            raise ConfigureError(
                f"{root} does not look like a VaM install (needs VaM.exe + VaM_Data)"
            )
        return root
    found = resolve_vam_root(environ)
    if found.root is None:
        raise ConfigureError(f"{found.reason}. Pass --vam-root <path> or set ${ENV_VAM_ROOT}.")
    return found.root


#: An env name that holds a secret, by the words such names use (VAM_MCP_TOKEN, an API key).
_SECRET_ENV_WORDS = ("TOKEN", "SECRET", "KEY", "PASS", "AUTH", "CREDENTIAL")


def _without_secrets(entry: object) -> object:
    """A client entry fit for the terminal: each secret-named env value hidden, its name kept
    (G-055: the old VAM_MCP_TOKEN was printed whole when `configure` replaced the entry)."""
    if not isinstance(entry, dict):
        return entry
    env = entry.get("env")
    if not isinstance(env, dict):
        return entry
    hidden = {
        k: "<hidden>" if any(w in str(k).upper() for w in _SECRET_ENV_WORDS) else v
        for k, v in env.items()
    }
    return {**entry, "env": hidden}


def _run_configure(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    """P4-01/D-100: the setup path, and the first production caller `auth.provision` has ever had.

    Ordered so nothing is written until everything is known: resolve the root, resolve the config
    path, READ the existing config (which is where a malformed file stops us), and only then
    provision a token and write. A run that fails halfway leaves no half-configured machine.
    """
    environ = env if env is not None else dict(os.environ)
    try:
        root = _resolve_vam_root(args.vam_root, environ)
        config_path = (
            Path(args.client_config) if args.client_config else default_client_config_path(environ)
        )
        existing = read_client_config(config_path)
        # The DLL is checked HERE, before a token is minted or a byte is written, so a bad
        # --plugin-dll costs nothing: the machine is left exactly as it was.
        plugin_plan = None
        if args.plugin_dll:
            source = Path(args.plugin_dll)
            check_plugin_source(source)
            plugin_plan = install_plugin_dll(source, root, dry_run=True)
    except ConfigureError as exc:
        print(f"cannot configure: {exc}")
        return 2

    existing_servers = existing.get("mcpServers")
    previous = existing_servers.get(SERVER_KEY) if isinstance(existing_servers, dict) else None
    # ONE token, written to BOTH places that actually read one: the plugin takes it from the
    # BepInEx cfg, and the hub takes it from VAM_MCP_TOKEN. That is what removes the copy-paste
    # step. (`bridge_info.json` is the hub's per-run carrier, which the plugin reads FIRST; it is
    # deliberately not written here. The next hub start rewrites it, as this sets the root.)
    token = generate_token()
    cfg_path = bridge_cfg_path(root)
    cfg_text = merge_bridge_cfg(
        cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else None,
        token,
        port=args.port,
    )
    # The release bundle has no `vam-mcp` command (its build strips every .exe but Python's): its
    # entry is the bundle's Python and boot.py, a line no update changes.
    command = self_command() if find_bundle() is not None else ["vam-mcp"]
    entry = server_entry(
        command[0], command[1:], {"VAM_MCP_VAM_ROOT": str(root), "VAM_MCP_TOKEN": token}
    )
    merged = merge_client_config(existing, entry)
    merged_servers = merged["mcpServers"]
    others = (
        sorted(k for k in merged_servers if k != SERVER_KEY)
        if isinstance(merged_servers, dict)
        else []
    )

    print(f"VaM root:      {root}")
    print(f"client config: {config_path}")
    print(f"plugin config: {bridge_cfg_path(root)}")
    print(f"other servers preserved: {', '.join(others) if others else '(none)'}")
    if plugin_plan is not None:
        print(f"plugin DLL:    {plugin_plan.target} ({plugin_plan.reason})")
        if plugin_plan.backup is not None:
            print(f"  previous DLL backed up to: {plugin_plan.backup}")
    else:
        # Said out loud rather than silently skipped: without the DLL in place the hub will sit at
        # connected:false forever, which is the exact confusion P4-01 exists to remove.
        print(
            "plugin DLL:    not installed by this run -- pass --plugin-dll <path> to "
            f"VamMcpBridge.dll, or copy it to {plugin_dll_path(root)} yourself"
        )
    if previous is not None and previous != entry:
        # Said out loud: replacing a person's existing entry silently is how a working setup
        # quietly stops working.
        print(f"REPLACING the existing {SERVER_KEY!r} entry: {_without_secrets(previous)}")
    if args.dry_run:
        print("dry run: nothing written")
        return 0

    write_client_config(config_path, merged)
    write_bridge_cfg(cfg_path, cfg_text)
    print(f"wrote {config_path}")
    print(f"wrote {cfg_path} (same token, so nothing needs copying by hand)")
    if args.plugin_dll:
        # Re-run for real. The dry-run plan above was for the preview; the decision is re-made here
        # against the filesystem as it is NOW rather than trusting a plan formed before the writes.
        try:
            done = install_plugin_dll(Path(args.plugin_dll), root, dry_run=False)
        except ConfigureError as exc:
            # The token writes above already succeeded and are still correct, so this is a PARTIAL
            # outcome and saying "done" would be a lie. Reported as the one remaining step.
            print(f"the config is written, but the plugin DLL was NOT installed: {exc}")
            return 2
        print(f"{'installed' if done.action != 'current' else 'verified'} {done.target}")
    print("Start VaM, then start your MCP client. The hub logs 'VaM connected'.")
    return 0


def _run_update(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    """P4-12: check whether a newer release is out, and install it only if asked.

    CHECK-AND-NOTIFY IS THE DEFAULT because that is the ecosystem's own bar: VPM compares
    `tag_name` and tells you, pointing at the releases page; it does not self-replace. `--apply`
    runs the SAME update the agent's `vam_mcp_update` runs (`update_apply.apply`, plan Task 12):
    both halves downloaded and verified before either is switched; the release bundle's hub
    unpacked beside itself, the plugin swapped only while VaM is closed. `--rollback` puts both
    back, offline.

    Outside the release bundle the hub does not update itself (D-075): its launcher owns its code,
    and the reply says what to run.
    """
    environ = env if env is not None else dict(os.environ)
    # P0-13: judge the PLUGIN by the plugin's own version, read from the installed DLL. It was the
    # hub's `__version__`, a different number, so the check nagged forever or never fired.
    try:
        root = _resolve_vam_root(args.vam_root, environ)
    except ConfigureError as exc:
        print(f"cannot tell which plugin is installed: {exc}")
        return 2
    if args.rollback:
        install = _update_install(root, environ, fetch=None, repo=args.repo)
        if install is None:
            return 1
        try:
            reply = update_apply.rollback(install)
        except UpdateError as exc:
            print(f"rollback failed: {exc}")
            return 2
        _print_update(reply)
        return 0
    try:
        installed = installed_plugin_version(root)
    except UpdateError as exc:
        print(f"cannot check for updates: {exc}")
        return 2
    # Review of #310, M5: no plugin is no reason to skip the hub half. Said, and the exit code
    # stays non-zero at the end, but the hub is still checked (and updated, in a bundle).
    plugin_missing = installed is None
    if plugin_missing:
        print(
            f"the plugin is not installed at {plugin_dll_path(root)}; "
            f"`{command_line('configure')}` installs it"
        )
    done = 2 if plugin_missing else 0
    fetch = release_fetch()
    try:
        release = fetch_latest(fetch, repo=args.repo)
    except NoRelease as exc:
        # A 404 is an answer, not a failure: the repo has published nothing yet.
        print(str(exc))
        return done
    except RateLimited as exc:
        # G-065: the wait GitHub asked for, from this PC's clock, when the answer gave one.
        back = time.time() + exc.delay if exc.delay is not None else exc.retry_at
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(back)) if back else "later"
        print(f"cannot check for updates: GitHub's rate limit was reached; try again at {when}")
        return 2
    except UpdateError as exc:
        print(f"cannot check for updates: {exc}")
        return 2
    if release is None:  # a 304 needs an ETag, and none was sent
        print("cannot check for updates: GitHub answered 304 to a request that sent no ETag")
        return 2
    check = check_release(installed, release) if installed is not None else None
    latest = release.version
    plugin_newer = check is not None and check.newer is True

    if check is not None:
        print(check.reason)
    # Update-channel spec 7.4.5: the hub's half too, and what the automatic daily check last
    # found. Worded so "update available" stays the plugin's.
    import vam_mcp
    from vam_mcp.update_check import read_state, state_path, state_summary

    hub_behind = is_newer(vam_mcp.__version__, latest)
    hub_state = "behind" if hub_behind else "current with" if hub_behind is False else "vs"
    print(f"hub {vam_mcp.__version__}: {hub_state} {latest}")
    print(f"last automatic check: {state_summary(read_state(state_path(environ)))}")
    if check is not None and check.asset is None and check.newer:
        print(f"(release {latest} does not publish {ASSET_NAME} yet)")
    # Only the release bundle's hub updates itself; any other's half is a printed instruction.
    hub_applies = hub_behind is True and find_bundle() is not None
    if not args.apply:
        if plugin_newer or hub_applies:
            print(f"run `{command_line('update', '--apply')}` to download and install it")
        return done
    if not plugin_newer and not hub_applies:
        # Refusing here rather than reinstalling: --apply on an up-to-date install would otherwise
        # re-download and re-write the same bytes, and a "replaced" report for a no-op is a lie.
        print("nothing to apply")
        return done
    install = _update_install(root, environ, fetch=fetch, repo=args.repo)
    if install is None:
        return 1
    try:
        reply = update_apply.apply(
            install, latest, "hub" if plugin_missing else "both", release=release
        )
    except update_apply.ProtocolMismatch as exc:
        # Spec F2: nothing failed and nothing changed; the hub must move first, and this says how.
        print(f"update refused: {exc}")
        return 2
    except UpdateError as exc:
        print(f"update failed: {exc}")
        return 2
    _print_update(reply)
    return done


def _update_process_ops() -> Any:
    """The process table `vam_process` reads (a seam: tests never look at this PC's processes)."""
    from vam_mcp.vam_process import real_ops

    return real_ops()


def _update_install(
    root: Path, environ: Mapping[str, str], *, fetch: Any, repo: str
) -> update_apply.Install | None:
    """What `vam-mcp update` acts on: this install's bundle (if it is one) and VaM folder, the
    lease as this terminal's session, and a restart request to a running shared hub. None (and
    why, printed) when this session cannot take the VaM lease."""
    from vam_mcp.lease import Requester, identity_refusal, session_identity
    from vam_mcp.lease_gate import ENV_LEASE_FILE
    from vam_mcp.shared_hub import request_restart

    session, pid = session_identity(environ)
    refused = identity_refusal(session, pid)
    if refused is not None:
        print(f"refused: this session cannot take the VaM lease: {refused}")
        return None
    explicit = (environ.get(ENV_LEASE_FILE) or "").strip()
    return update_apply.Install(
        env=environ,
        bundle=find_bundle(),
        vam_root=root,
        lease_file=Path(explicit) if explicit else lease_path(root),
        requester=Requester(session, pid, label="vam-mcp update"),
        fetch=fetch,
        ops=_update_process_ops(),
        restart=lambda: request_restart(environ),
        repo=repo,
    )


def _print_update(reply: Mapping[str, Any]) -> None:
    """An update's or a rollback's reply, a line per fact."""
    for part in ("hub", "plugin"):
        view = reply.get(part)
        if isinstance(view, Mapping):
            reason = view.get("reason") or view.get("how") or ""
            print(f"{part}: {view.get('state')}" + (f": {reason}" if reason else ""))
            if view.get("previousKept"):
                print(f"previous DLL kept at: {view['previousKept']}")
    for name, digest in (reply.get("verified") or {}).items():
        print(f"integrity: {name} {digest} verified against the release's published digest")
    for step in reply.get("left") or []:
        print(f"left: {step}")


def _run_uninstall(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    """P4-02's "clean one-click uninstall": remove OUR artifacts and nothing else.

    The duty is the mirror image of `configure`'s. That command must not clobber a config someone
    else owns; this one must not DELETE from it. So the client config keeps every other MCP server,
    the BepInEx file keeps every other plugin setting and BepInEx's own comments, and the only
    things that change are the two we wrote.

    IDEMPOTENT, and it says which it did. "Nothing to remove" is reported distinctly from
    "removed", because an uninstall that prints success either way is one nobody reads.
    """
    environ = env if env is not None else dict(os.environ)
    try:
        if args.vam_root:
            root: Path | None = Path(args.vam_root)
        else:
            found = resolve_vam_root(environ)
            root = found.root  # a missing root is not fatal here: the client config still cleans
        config_path = (
            Path(args.client_config) if args.client_config else default_client_config_path(environ)
        )
        existing = read_client_config(config_path)
    except ConfigureError as exc:
        print(f"cannot uninstall: {exc}")
        return 2

    cleaned, had_entry = remove_server_entry(existing)
    cleaned_servers = cleaned.get("mcpServers")
    others = sorted(cleaned_servers) if isinstance(cleaned_servers, dict) else []  # noqa: E501
    cfg_path = bridge_cfg_path(root) if root is not None else None
    cfg_text = None
    had_token = False
    if cfg_path is not None and cfg_path.exists():
        cfg_text, had_token = clear_bridge_token(cfg_path.read_text(encoding="utf-8"))

    print(f"client config: {config_path} ({'entry found' if had_entry else 'no entry'})")
    print(
        f"plugin config: {cfg_path if cfg_path else '(VaM root not found -- skipped)'}"
        f"{' (token cleared)' if had_token else ' (no token set)'}"
    )
    print(f"other servers preserved: {', '.join(others) if others else '(none)'}")
    if args.dry_run:
        print("dry run: nothing written")
        return 0

    if had_entry:
        write_client_config(config_path, cleaned)
    if cfg_path is not None and cfg_text is not None and had_token:
        write_bridge_cfg(cfg_path, cfg_text)
    if not had_entry and not had_token:
        print("nothing to remove -- already uninstalled")
    else:
        print("removed. The plugin DLL is left in place; delete it yourself if you want it gone.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    from vam_mcp import __version__

    # The usage lines name the command this install has: the release bundle has no `vam-mcp`.
    epilog = usage_epilog()
    parser = argparse.ArgumentParser(prog=readable_command(), epilog=epilog)
    parser.add_argument("--version", action="version", version=f"vam-mcp {__version__}")
    sub = parser.add_subparsers(dest="command")

    trust = sub.add_parser(
        "trust", help="approve or revoke plugins (your agent can do it too)", epilog=epilog
    )
    trust_sub = trust.add_subparsers(dest="trust_command", required=True)

    listing = trust_sub.add_parser("list", help="show current grants and quarantine flags")
    listing.add_argument("--file", help=f"trust file (default: ${ENV_TRUST_FILE})")

    pending = trust_sub.add_parser(
        "pending", help="plugins the hub discovered that are not opted in, with the command"
    )
    pending.add_argument("--file", help=f"trust file (default: ${ENV_TRUST_FILE})")

    opt_in = trust_sub.add_parser("opt-in", help="grant a plugin version")
    opt_in.add_argument("provider", help="the plugin's package, e.g. 'Acme.EchoTools'")
    opt_in.add_argument("--hash", required=True, help="the hash `trust pending` printed")
    opt_in.add_argument("--file", help=f"trust file (default: ${ENV_TRUST_FILE})")
    opt_in.add_argument(
        "--acknowledge-flagged",
        action="store_true",
        help="required when the plugin has tools whose text tripped the injection heuristic",
    )

    opt_out = trust_sub.add_parser("opt-out", help="revoke a plugin's grant")
    opt_out.add_argument("provider", help="the plugin's package, e.g. 'Acme.EchoTools'")
    opt_out.add_argument("--file", help=f"trust file (default: ${ENV_TRUST_FILE})")

    plugin = sub.add_parser("plugin", help="tools for VaM plugin AUTHORS")
    plugin_sub = plugin.add_subparsers(dest="plugin_command", required=True)
    check = plugin_sub.add_parser(
        "check", help="check a manifest the way the hub will -- no VaM needed"
    )
    check.add_argument("manifest", help="a JSON file holding your vamMcpManifest value")
    check.add_argument("--strict", action="store_true", help="exit 1 on any WARNING too (for CI)")
    call = plugin_sub.add_parser(
        "call",
        help="call one of your plugin's tools through the running hub and print the result",
    )
    call.add_argument("provider", help="the plugin's provider id, as in vam_plugin_<provider>_")
    call.add_argument("tool", help="the tool's own name (or its full vam_plugin_... name)")
    call.add_argument(
        "arguments", nargs="?", default="{}", help="the tool's arguments as a JSON object"
    )
    call.epilog = "exit codes: 0 result, 1 refused or failed, 2 bad arguments, 3 no hub to reach"

    # G-032: a SCRIPT calls any hub tool through the same gates an agent meets.
    core_call = sub.add_parser(
        "call",
        help="call a hub tool through the running hub and print its JSON result (for scripts)",
        description=(
            "Calls one tool, or with --stream reads one JSON request per stdin line "
            '({"tool": ..., "arguments": {...}}) and answers each on one hub connection, so a '
            "two-call op's preview and commit can run in one stream. Tools your MCP client gates "
            "by name (audio output, installs, plugin approval, ...) are refused: ask your agent."
        ),
    )
    core_call.add_argument("tool", nargs="?", help="the tool's full name, e.g. vam_core_get_param")
    core_call.add_argument(
        "arguments", nargs="?", default="{}", help="the tool's arguments as a JSON object"
    )
    core_call.add_argument(
        "--stream",
        action="store_true",
        help="read JSON request lines from stdin; one JSON reply line each",
    )
    core_call.epilog = (
        "exit codes: 0 result, 1 refused or failed (incl. a failure after the request was sent), "
        "2 bad arguments, 3 no hub to reach or the connection lost, 130 interrupted"
    )

    configure = sub.add_parser(
        "configure", help="find VaM, provision the link token, write the client config (human-only)"
    )
    configure.add_argument("--vam-root", help=f"skip detection (or set ${ENV_VAM_ROOT})")
    configure.add_argument("--client-config", help="MCP client config file to merge into")
    configure.add_argument("--host", default="127.0.0.1")
    configure.add_argument("--port", type=int, default=8760)
    configure.add_argument(
        "--plugin-dll",
        help="path to the prebuilt VamMcpBridge.dll to install into BepInEx/plugins",
    )
    configure.add_argument(
        "--dry-run", action="store_true", help="print what would change; write nothing"
    )

    update = sub.add_parser(
        "update",
        help="check for a newer VaM MCP release (hub and plugin); --apply installs it",
    )
    mode = update.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help=(
            "download and verify both halves, then switch them: the release bundle's hub, and the "
            "plugin DLL while VaM is closed (staged until then)"
        ),
    )
    mode.add_argument(
        "--rollback",
        action="store_true",
        help="put back the hub version and plugin DLL the last update replaced; no network",
    )
    update.add_argument("--vam-root", help=f"skip detection (or set ${ENV_VAM_ROOT})")
    update.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repo to check for releases")

    uninstall = sub.add_parser(
        "uninstall", help="remove what configure added, leaving everything else (human-only)"
    )
    uninstall.add_argument("--vam-root", help=f"skip detection (or set ${ENV_VAM_ROOT})")
    uninstall.add_argument("--client-config", help="MCP client config file to edit")
    uninstall.add_argument(
        "--dry-run", action="store_true", help="print what would change; write nothing"
    )
    hub = sub.add_parser(
        "hub",
        help="the shared hub daemon every session attaches to (G-005)",
    )
    hub_sub = hub.add_subparsers(dest="hub_command", required=True)
    hub_sub.add_parser("serve", help="run the daemon in the foreground (sessions spawn it)")
    hub_sub.add_parser(
        "stdio", help="the old single-session in-process hub, for a client that cannot share one"
    )
    hub_sub.add_parser("status", help="is a shared hub running, and where")
    hub_sub.add_parser("stop", help="ask the running shared hub to shut down")

    lease = sub.add_parser(
        "lease", help="who holds the running VaM (P6-09); `human on` while YOU drive it by hand"
    )
    lease_sub = lease.add_subparsers(dest="lease_command", required=True)
    lease_sub.add_parser("status", help="the holder, the queue and the generation")
    human = lease_sub.add_parser(
        "human", help="take (on) or give back (off) VaM for yourself; agents queue behind you"
    )
    human.add_argument("state", choices=["on", "off"])
    human.add_argument("--label", default="", help="what you are doing, shown to waiting agents")
    human.add_argument(
        "--hours",
        type=float,
        default=None,
        help="on only: how long until it lapses on its own (default 4, at most 24)",
    )

    # P7-09: the lease's launch/stop commands. NOT hub tools -- D-032: the hub never launches or
    # closes VaM (docs/superpowers/specs/2026-10-09-vam-launch-close-design.md).
    vam = sub.add_parser(
        "vam", help="launch / close VaM and record WHO launched it in the lease (P7-09)"
    )
    vam_sub = vam.add_subparsers(dest="vam_command", required=True)
    launch = vam_sub.add_parser("launch", help="desktop-mode launch; refuses a second instance")
    launch.add_argument("--scene", default=None, help="relative scene under Saves/ to open")
    launch.add_argument("--log", default=None, help="the -logFile (previous one kept as .prev)")
    launch.add_argument(
        "--benchmark",
        default=None,
        choices=_BENCHMARKS,
        help="run one of VaM's built-in benchmarks (no --scene); `vam status` shows lastRun",
    )
    launch.add_argument(
        "--monitor",
        action="store_true",
        help="refused here: the monitor runs in the hub (use vam_process launch with monitor)",
    )
    close = vam_sub.add_parser(
        "close", help="close the VaM THIS session launched, if nobody else uses it"
    )
    close.add_argument(
        "--keep-logs",
        default=None,
        metavar="LABEL",
        help="COPY the run's logs to Saves/vam_mcp/runs/<LABEL>-<UTC>/ first (also after a crash)",
    )
    vam_sub.add_parser("status", help="the lease's record and any instance it does not know about")
    # Spec 2026-11-20: the same readings as `vam_process memory` (a launch-time monitor needs the
    # hub, so the CLI's launch offers none).
    memory = vam_sub.add_parser(
        "memory", help="VaM's and the system's memory, read through the OS (bytes)"
    )
    memory.add_argument("--seconds", type=float, default=None, help="sample for this long (<=120)")
    memory.add_argument(
        "--hz", type=float, default=None, help="with --seconds: readings per second (0.25-4)"
    )
    for cmd in vam_sub.choices.values():
        cmd.add_argument("--vam-root", default=None, help="the VaM install (default: detected)")

    # P3-6: read-only setup checks with a fix per problem.
    doctor = sub.add_parser(
        "doctor", help="check this setup and say what to fix (reads only; writes nothing)"
    )
    doctor.add_argument("--json", action="store_true", help="the same checks as JSON")

    # P3-3 / D-047: print each MCP client's snippet or install line. Writes nothing.
    connect = sub.add_parser(
        "connect",
        help="print the config snippet or install line for an MCP client (writes nothing)",
    )
    connect.add_argument("client", nargs="?", help="omit to list the supported clients")
    connect.add_argument(
        "--via",
        choices=("local", "uvx"),
        default="local",
        help=(
            "local: this Python (a checkout or pip install); uvx: the published package,"
            " once VaM MCP is on PyPI (it is not yet)"
        ),
    )
    connect.add_argument("--vam-root", default=None, help="set VAM_MCP_VAM_ROOT in the snippet")

    return parser


def _run_lease(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    """`vam-mcp lease status|human`. The human lease can also be set by asking the agent
    (`vam_lease_human`); either way it lapses after a few hours (default 4)."""
    import json

    from vam_mcp.app import _detect_write_scope
    from vam_mcp.lease import HUMAN_DEFAULT_HOURS, LeaseError, set_human
    from vam_mcp.lease_gate import ENV_LEASE_FILE, lease_gate_for

    source = dict(os.environ) if env is None else env
    explicit = (source.get(ENV_LEASE_FILE) or "").strip()
    gate = lease_gate_for(source, None if explicit else _detect_write_scope(source))
    if gate.path is None:
        print(f"no lease file: {gate.unavailable_reason}")
        return 1
    if args.lease_command == "human":
        hours = HUMAN_DEFAULT_HOURS if args.hours is None else args.hours
        try:
            result = set_human(gate.path, args.state == "on", label=args.label, hours=hours)
        except (ValueError, LeaseError) as exc:  # LeaseError: a lock timeout, or unreadable (G-045)
            print(f"refused: {exc}")
            return 1
        ends = (result.holder or {}).get("expires_utc")
        until = f", until {ends}" if ends else ""
        print(f"human lease {args.state}; generation {result.generation}{until}")
        return 0
    view = gate.status()
    print(json.dumps(view, indent=2))
    # G-045 review m6: an unreadable lease is a failure to report the lease, and the exit says so.
    return 1 if view.get("readable") is False else 0


def _run_vam(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    """P7-09: launch/close/status. Refuses (exit 1, reason printed) rather than guessing."""
    import json
    from pathlib import Path

    from vam_mcp.app import _detect_write_scope
    from vam_mcp.configure import looks_like_vam_root
    from vam_mcp.lease import (
        ENV_SESSION,
        LeaseError,
        conversation_id,
        identity_refusal,
        lease_path,
        session_identity,
    )
    from vam_mcp.vam_process import VamProcessError, close_vam, launch_vam, real_ops, vam_status

    source = dict(os.environ) if env is None else env
    if args.vam_command == "launch" and args.monitor:
        # Review M15: a monitor must outlive this command, so only the hub can run one.
        print(
            "refused: the launch-time monitor runs in the hub, which outlives this command; "
            "launch through the vam_process tool with monitor, or launch here and read "
            f"`{command_line('vam', 'memory', '--seconds', 'N')}`"
        )
        return 1
    if args.vam_command == "memory":
        # Review M15: the readings are of the running VaM and the system; no install is needed.
        return _vam_memory(args)
    if args.vam_root:
        root = Path(args.vam_root).resolve()
        if not looks_like_vam_root(root):
            print(f"refused: {root} is not a VaM install (no VaM.exe + VaM_Data)")
            return 1
    else:
        scope = _detect_write_scope(source)
        if scope is None:
            # Two installs are refused even with VAM_MCP_VAM_ROOT set (it is one more candidate),
            # so the one advice that always works is the explicit flag.
            print("refused: cannot tell which VaM install to use; pass --vam-root")
            return 1
        root = scope.vam_root.resolve()
    lease_file = lease_path(root)
    try:
        ops = real_ops()
        if args.vam_command == "status":
            out = vam_status(lease_file, ops)
        else:
            session, session_pid = session_identity(source)
            # The one identity rule (D4): the user's own hold's id is never an agent's, or this
            # command would launch or close VaM as the user. The reason never echoes the value.
            refused = identity_refusal(session, session_pid)
            if refused is not None:
                print(
                    f"refused: this session cannot launch or close VaM: {refused} (its id comes "
                    f"from {ENV_SESSION} when that is set)"
                )
                return 1
            conversation = conversation_id(source)  # G-019: the same conversation, a new process
            if args.vam_command == "launch":
                log = Path(args.log) if args.log else None
                out = launch_vam(
                    root,
                    lease_file,
                    session,
                    ops,
                    scene=args.scene,
                    log=log,
                    conversation=conversation,
                    launcher_pid=session_pid,
                    benchmark=args.benchmark,
                )
            else:
                out = close_vam(
                    root,
                    lease_file,
                    session,
                    ops,
                    conversation=conversation,
                    keep_logs_label=args.keep_logs,
                    temp_dir=Path(tempfile.gettempdir()),
                )
    except (VamProcessError, LeaseError, OSError, ValueError, RuntimeError) as exc:
        print(f"refused: {exc}")
        return 1
    print(json.dumps(out, indent=2, default=str))
    return 0


def _vam_memory(args: argparse.Namespace) -> int:
    """`vam-mcp vam memory`: one reading, or a sampled window. Refuses (exit 1) a bad window."""
    import asyncio
    import json
    import time

    from vam_mcp import vam_memory
    from vam_mcp.vam_process import real_ops

    if args.hz is not None and args.seconds is None:
        print("refused: --hz sets the sampling rate of a window, so it needs --seconds")
        return 1
    try:
        ops = real_ops()
        memory_ops = vam_memory.real_memory_ops()  # RuntimeError off Windows (as VaM is)
        if args.seconds is None:
            out = vam_memory.reading(ops.vam_pids(), memory_ops, started=ops.started, now=time.time)
        else:
            out = asyncio.run(
                vam_memory.sample(
                    ops.vam_pids,
                    memory_ops,
                    started=ops.started,
                    now=time.time,
                    sleep=asyncio.sleep,
                    seconds=args.seconds,
                    hz=1.0 if args.hz is None else args.hz,
                )
            )
    except (ValueError, RuntimeError) as exc:
        print(f"refused: {exc}")
        return 1
    print(json.dumps(out, indent=2, default=str))
    return 0


def _run_hub(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    from vam_mcp import shared_hub
    from vam_mcp.runtime import port_from_env

    source = dict(os.environ) if env is None else env
    if args.hub_command == "serve":
        return shared_hub.serve_daemon_main(source)
    if args.hub_command == "stdio":
        import asyncio
        import logging

        from vam_mcp.runtime import IdentityRefused, run_hub

        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        try:
            asyncio.run(run_hub(env=source))
        except IdentityRefused as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    port = port_from_env(source)
    path = shared_hub.state_path(source, port)
    if args.hub_command == "stop":
        if shared_hub.stop_daemon(source, port):
            print(f"asked the shared hub on VaM port {port} to stop")
            return 0
        print(f"no shared hub answered for VaM port {port} ({path})")
        return 1
    state = shared_hub.read_state(path)
    # PING, not attach: an attach is a session, and VaM's setup screen would see each status check
    # as an AI app arriving and leaving (spec 9b review). ping_hub checks the token without one.
    alive = state is not None and shared_hub.ping_hub(state) == "alive"
    if state is None or not alive:
        owner = shared_hub.port_owner(port)
        if owner is not None and shared_hub.holder_is_shared_hub(source, port, owner):
            # G-038d: a hub that holds the port but has not advertised (or answered) yet is still
            # a hub -- telling the user to stop it as "an older server" was false.
            print(
                f"the shared VaM MCP hub ({owner.describe()}) holds VaM port {port} but is not "
                f"answering yet (still starting?); retry in a moment"
            )
        elif owner is not None:
            print(shared_hub.port_in_use_reason(port, owner))
        else:
            print(f"no shared hub running for VaM port {port}")
        return 1
    print(
        f"shared hub running: pid {state.pid}, VaM port {state.vam_port}, sessions on "
        f"127.0.0.1:{state.client_port}, log {shared_hub.log_path(source, port)}"
    )
    return 0


def _run_doctor(args: argparse.Namespace, env: dict[str, str] | None) -> int:
    """P3-6: read-only checks with a fix per failure; exit 1 when anything fails."""
    import json

    from vam_mcp import doctor

    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(errors="backslashreplace")  # a non-ASCII VaM path on a cp1252 console
    checks = doctor.run_checks(env, probes=doctor.default_probes())
    if args.json:
        ok = doctor.exit_code(checks) == 0
        print(json.dumps({"ok": ok, "checks": [c.as_dict() for c in checks]}, indent=2))
    else:
        print(doctor.render(checks))
    return doctor.exit_code(checks)


def _run_connect(args: argparse.Namespace) -> int:
    """P3-3: print, never write. Unknown and unsupported clients exit 1 with the reason on stderr.
    Warnings (an unpublished package, a folder that is not VaM) go to stderr too, so the snippet on
    stdout stays clean to copy or pipe."""
    from pathlib import Path

    from vam_mcp.configure import looks_like_vam_root
    from vam_mcp.connect import CLIENTS, UNSUPPORTED, launch_entry, snippet

    # Review M2: a redirected stdout on Windows is cp1252; a non-ASCII path must not crash it.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(errors="backslashreplace")
    if not args.client:
        print(f"{command_line('connect', '<client>')} -- one of: " + ", ".join(CLIENTS))
        print("Unsupported: " + ", ".join(UNSUPPORTED) + f" ({next(iter(UNSUPPORTED.values()))})")
        return 0
    client = args.client.strip().lower()
    if client in UNSUPPORTED:
        print(f"{client} is unsupported: {UNSUPPORTED[client]}", file=sys.stderr)
        return 1
    if client not in CLIENTS:
        print(f"unknown client {client!r}; one of: {', '.join(CLIENTS)}", file=sys.stderr)
        return 1
    if args.vam_root and not looks_like_vam_root(Path(args.vam_root).expanduser()):
        print(
            f"warning: {args.vam_root} does not look like a VaM install (no VaM.exe / VaM_Data)",
            file=sys.stderr,
        )
    if args.via == "uvx":
        print(
            "warning: VaM MCP is not published on PyPI yet, so the uvx entry will not start until "
            "it is; use --via local meanwhile",
            file=sys.stderr,
        )
    print(snippet(client, launch_entry(args.via, vam_root=args.vam_root)), end="")
    return 0


def run_cli(argv: Sequence[str], env: dict[str, str] | None = None) -> int:
    """Run a CLI subcommand; returns a process exit code."""
    args = build_parser().parse_args(list(argv))
    if args.command == "configure":
        return _run_configure(args, env)
    if args.command == "uninstall":
        return _run_uninstall(args, env)
    if args.command == "update":
        return _run_update(args, env)
    if args.command == "hub":
        return _run_hub(args, env)
    if args.command == "lease":
        return _run_lease(args, env)
    if args.command == "vam":
        return _run_vam(args, env)
    if args.command == "call":
        from vam_mcp.call_cli import run_call

        return run_call(args.tool, args.arguments, stream=args.stream, env=env)
    if args.command == "plugin" and args.plugin_command == "call":
        return _plugin_call(args.provider, args.tool, args.arguments, env)
    if args.command == "plugin":
        return _check_manifest(Path(args.manifest), strict=args.strict)
    if args.command == "connect":
        return _run_connect(args)
    if args.command == "doctor":
        return _run_doctor(args, env)
    if args.command != "trust":
        build_parser().print_help()
        return 2

    path = _resolve_path(getattr(args, "file", None), env)
    store = _load(path)

    if args.trust_command == "list":
        state = store.snapshot()
        opted: dict[str, str] = state["optedIn"]
        flagged: dict[str, list[str]] = state["quarantined"]
        if not opted and not flagged:
            print(f"no grants recorded in {path}")
            return 0
        for provider, digest in sorted(opted.items()):
            print(f"opted-in  {provider}  hash={digest}")
        for provider, tools in sorted(flagged.items()):
            # Shown whether or not the provider is opted in: the flag is what the human is being
            # asked to read twice, so hiding it behind an existing grant would defeat the point.
            print(f"FLAGGED   {provider}  tools={', '.join(tools)}")
        return 0

    if args.trust_command == "pending":
        return _print_pending(path)

    # A mutation re-reads the file UNDER the lock the hub also takes, so neither can save over the
    # other's change in between (review of E-1/E-2, I5).
    try:
        with trust_file_lock(path, timeout=CLI_LOCK_TIMEOUT_SEC):
            store = _load(path)
            if args.trust_command == "opt-in":
                try:
                    store.opt_in(
                        args.provider, args.hash, acknowledge_quarantined=args.acknowledge_flagged
                    )
                except TrustError as exc:
                    print(f"refused: {exc}")
                    print("Re-run with --acknowledge-flagged once you have read those tools' text.")
                    return 1
                save_trust(store, path)
                print(f"opted in {args.provider} at {args.hash}")
            else:
                store.opt_out(args.provider)
                save_trust(store, path)
                print(f"opted out {args.provider}")
    except TrustLockBusy:
        print(f"refused: the trust file {path} is busy (the hub is writing it); try again.")
        return 1
    print("Takes effect within seconds: a running hub re-reads this file.")
    return 0


#: The longest provider id the hub derives (a 32-character readable part, "-", 8 hex digits), so
#: `plugin check` can say whether a name fits the budget wherever the plugin is installed.
_WORST_CASE_PROVIDER_ID_LEN = 41


async def hub_call(name: str, arguments: dict[str, Any], env: dict[str, str]) -> Any:
    """Call one tool through the shared hub, as an MCP client -- the same gates an agent meets.
    The connection is `call_cli.hub_session`, the one `vam-mcp call` uses (G-032)."""
    from vam_mcp import call_cli

    async with call_cli.hub_session(env) as session:
        return await session.call_tool(name, arguments)


def _plugin_call(
    provider: str, tool: str, raw_arguments: str, env: dict[str, str] | None = None
) -> int:
    """`vam-mcp plugin call` (pre-launch spec 7): for plugin AUTHORS. Exit 0 on a result, 1 on a
    refusal or error (printed to stderr), 2 on arguments that are not a JSON object, 3 when the
    hub cannot be reached."""
    import asyncio

    try:
        arguments = json.loads(raw_arguments)
    except ValueError as exc:
        print(f"plugin call: the arguments must be a JSON object ({exc})", file=sys.stderr)
        return EXIT_BAD_ARGUMENTS
    if not isinstance(arguments, dict):
        print(
            'plugin call: the arguments must be a JSON object, e.g. \'{"text": "hi"}\'',
            file=sys.stderr,
        )
        return EXIT_BAD_ARGUMENTS
    prefix = namespace_prefix(ProviderKind.PLUGIN, provider)
    name = tool if tool.startswith("vam_plugin_") else prefix + tool
    child_env = dict(os.environ if env is None else env)
    try:
        result = asyncio.run(hub_call(name, arguments, child_env))
    except Exception as exc:  # the MCP client raises exception groups, McpError, OSError...
        detail = "; ".join(leaf_messages(exc))
        print(f"plugin call: could not reach the VaM MCP hub: {detail}", file=sys.stderr)
        return EXIT_UNREACHABLE
    text = " ".join(getattr(c, "text", "") for c in result.content).strip()
    if result.is_error:
        print(f"plugin call: {name} failed: {text}", file=sys.stderr)
        category = (result.structured_content or {}).get("category")
        if category == "not_found":
            print(
                "plugin call: a plugin's tools exist only once it is APPROVED -- ask your agent "
                "to approve it (vam_trust_list, then vam_trust_plugin), and check the provider "
                f"id in the tool name ({prefix}...).",
                file=sys.stderr,
            )
        return EXIT_FAILED
    shown = result.structured_content if result.structured_content is not None else text
    print(json.dumps(shown, indent=2) if not isinstance(shown, str) else shown)
    return EXIT_OK


def _check_manifest(path: Path, *, strict: bool = False) -> int:
    """Phase 5 E-3: an author's conformance check -- the hub's own parser and schema, offline."""
    import jsonschema

    from vam_mcp.manifest import ManifestError, load_manifest_schema, parse_manifest
    from vam_mcp.models import MAX_TOOL_NAME_LEN, PermissionClass

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"FAIL: cannot read {path} as JSON: {exc}")
        return 1
    problems: list[str] = []
    try:
        parsed = parse_manifest(doc, provider_id="check")
    except ManifestError as exc:
        print(f"FAIL: the hub would skip this manifest: {exc}")
        return 1
    try:
        jsonschema.validate(doc, load_manifest_schema())
    except jsonschema.ValidationError as exc:
        problems.append(f"schema: {exc.message}")
    budget = MAX_TOOL_NAME_LEN - len("vam_plugin_") - _WORST_CASE_PROVIDER_ID_LEN - 1
    for decl in parsed.declarations:
        if len(decl.local_name) > budget:
            problems.append(
                f"tool {decl.local_name!r}: names longer than {budget} characters can exceed the "
                f"{MAX_TOOL_NAME_LEN}-character budget once namespaced, and would be skipped"
            )
    known = {p.value for p in PermissionClass}
    for tool in doc.get("tools", []) if isinstance(doc, dict) else []:
        declared = tool.get("permissionClass") if isinstance(tool, dict) else None
        value = str(declared).strip().lower() if declared is not None else None
        if value is not None and value not in known:
            problems.append(
                f"tool {tool.get('name')!r}: unknown permissionClass {declared!r} "
                "(treated as destructive)"
            )
        elif value == PermissionClass.UNSAFE.value:
            problems.append(
                f"tool {tool.get('name')!r}: permissionClass 'unsafe' is core-only; "
                "a plugin's is downgraded to destructive"
            )
    from vam_mcp.plugin_schema import publishable_output_schema

    for decl in parsed.declarations:
        if decl.output_schema is None:
            continue
        outcome = publishable_output_schema(decl.output_schema)
        if outcome.schema is None:
            problems.append(
                f"tool {decl.local_name!r}: the hub will not publish its outputSchema "
                f"({outcome.refused}); clients see only {{'type': 'object'}}"
            )
        elif outcome.dropped:
            problems.append(
                f"tool {decl.local_name!r}: the hub publishes its outputSchema WITHOUT "
                f"{', '.join(outcome.dropped)} (only portable, cheap-to-check keywords are kept)"
            )
    print(f"OK: the hub accepts this manifest ({len(parsed.declarations)} tool(s))")
    for decl in parsed.declarations:
        print(f"  vam_plugin_<id>_{decl.local_name}")
    for name in parsed.quarantined:
        print(
            f"  FLAGGED: {name!r} has text the hub treats as a possible injection; a human must "
            "acknowledge it to opt in. Use plain descriptive text."
        )
    for problem in problems:
        print(f"  WARNING: {problem}")
    print("Every plugin tool is floored to `destructive`: the user's client asks before each call.")
    return 1 if strict and problems else 0


def _print_pending(path: Path) -> int:
    """Print what the hub discovered and has not been granted, with the command for each."""
    sidecar = path.with_name(PENDING_FILE_NAME)
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"nothing pending: the hub has not written {sidecar} (has it seen VaM yet?)")
        return 0
    except (OSError, ValueError) as exc:
        print(f"could not read {sidecar}: {exc}")
        return 1
    entries = data.get("pending") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        print("nothing pending: every discovered plugin is opted in")
        return 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        subject, digest = str(entry.get("subject", "")), str(entry.get("hash", ""))
        tools = ", ".join(str(t) for t in entry.get("tools", []))
        flagged = [str(t) for t in entry.get("flagged", [])]
        print(f"{subject}  version={entry.get('version') or '-'}  tools={tools}")
        if flagged:
            print(f"  FLAGGED (read these tools' text first): {', '.join(flagged)}")
        ack = " --acknowledge-flagged" if flagged else ""
        print(f"  {command_line('trust', 'opt-in', subject, '--hash', digest)}{ack}")
    return 0
