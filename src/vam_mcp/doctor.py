# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam-mcp doctor`: what is wrong with this setup, and what to do about it (P3-6).

READ-ONLY by construction: it reads settings, files and process tables, and never writes a token, a
config or a file. Its one network call is `shared_hub.ping_hub`, which proves the hub is alive and
accepts its token WITHOUT opening a session (an attach would be logged and would restart the hub's
idle timer). It reuses the hub's own resolvers (`resolve_vam_root`, `resolve_trust_path`, the
operator-config loaders) and the link diagnosis's actions, so it cannot disagree with what the hub
would do or what `vam_health` would say. Tokens are never printed.

It checks THIS terminal's environment. The hub runs with your MCP client's; when a hub is running
and was started with different VAM_MCP_* settings, doctor says so rather than pretending they match.

Statuses: `ok`, `info` (a fact, not a problem), `warn` (works, but worth knowing), `fail` (this
setup will not work until the fix is applied). The exit code is 1 when anything fails.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from vam_mcp import __version__

Status = Literal["ok", "info", "warn", "fail"]


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str
    fix: str = ""
    #: G11 of the 1.2.0 live run (D-100): this check reports a release newer than what runs, so
    #: the verdict says an update is waiting. News, never a problem: the status stays `info` and
    #: the exit code is untouched. Not a JSON key: the check's detail and fix carry it there.
    update_waiting: bool = False

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status, "detail": self.detail, "fix": self.fix}


@dataclass(frozen=True)
class HubProbe:
    """What the hub check found. `state` is one of: running, absent, blocked, silent, unknown."""

    state: str
    detail: str = ""
    #: The running hub's settings fingerprint, when one was found.
    fingerprint: str = ""


@dataclass(frozen=True)
class Probes:
    """The two checks that look at running processes, injectable so tests need neither."""

    hub: Callable[[Mapping[str, str]], HubProbe]
    #: VaM.exe pids; None when they cannot be listed (the reason is `vam_reason`).
    vam_running: Callable[[], list[int] | None]
    vam_reason: str = "cannot tell whether VaM is running on this OS"


def _hub_probe(env: Mapping[str, str]) -> HubProbe:
    from vam_mcp import shared_hub
    from vam_mcp.runtime import port_from_env

    try:
        port = port_from_env(env)
    except ValueError as exc:  # the settings check reports it; never crash the report (review C1)
        return HubProbe("unknown", f"cannot look for the hub: {exc}")
    state = shared_hub.read_state(shared_hub.state_path(env, port))
    owner = shared_hub.port_owner(port)
    if state is not None:
        answer = shared_hub.ping_hub(state)
        if answer == "alive":
            detail = f"pid {state.pid}, VaM port {state.vam_port}"
            return HubProbe("running", detail, state.fingerprint)
        if owner is None or owner.pid == state.pid:
            # Our own hub, slow or still starting: never tell anyone to stop it (review I4).
            return HubProbe("silent", f"pid {state.pid} is recorded but did not answer ({answer})")
    if owner is not None:
        return HubProbe("blocked", shared_hub.port_in_use_reason(port, owner))
    return HubProbe("absent")


def _vam_probe() -> list[int] | None:
    from vam_mcp.vam_process import VamProcessError, _vam_table

    try:
        return sorted(_vam_table())
    except VamProcessError:
        return None


def default_probes() -> Probes:
    reason = "could not list processes, so whether VaM is running is unknown"
    return Probes(hub=_hub_probe, vam_running=_vam_probe, vam_reason=reason)


def _config_file_check(env: Mapping[str, str]) -> Check:
    """The D-049 config file: which one, and whether it parses (a bad one stops the hub)."""
    from vam_mcp.config_file import ConfigFileError, apply_config_file, config_path, load_config

    path = config_path(env)
    try:
        apply_config_file(dict(env))  # a COPY: doctor never changes the environment it checks
        values = load_config(path)
    except ConfigFileError as exc:
        return Check(
            "config file",
            "fail",
            str(exc),
            "fix the line it names (or delete the file); the hub refuses to start with it",
        )
    if not path.exists():
        return Check("config file", "info", f"none ({path} would be read)")
    count = len(values)
    return Check("config file", "ok", f"{path} ({count} setting{'s' if count != 1 else ''})")


def _settings(env: Mapping[str, str]) -> Check:
    """Would the hub start with these settings? Each loader is one the hub itself calls."""
    from vam_mcp import operator_config
    from vam_mcp.runtime import port_from_env
    from vam_mcp.shared_hub import linger_from_env
    from vam_mcp.trust_persistence import load_trust, resolve_trust_path

    try:
        port_from_env(env)
        linger_from_env(env)
        # (No build_policy call: it parses nothing since the arm and deny-list settings went.
        # Task 13 follow-up sweep.)
        operator_config.load_self_provision(env)
        # The hub loads the operator's trust file, else the default beside its state (review C2);
        # an absent file is an empty store, a corrupt one stops the hub.
        load_trust(resolve_trust_path(env))
    except Exception as exc:  # noqa: BLE001 - every loader's failure is a finding, never a crash
        return Check(
            "settings",
            "fail",
            str(exc),
            "fix or unset the setting it names; the hub refuses to start with it",
        )
    return Check("settings", "ok", "every VAM_MCP_* setting parses")


def _unknown_settings(env: Mapping[str, str]) -> Check:
    """`VAM_MCP_*` variables set here that no setting reads (pre-release cleanup A, D8). Someone who
    still sets a retired one, such as VAM_MCP_BLOCK_AUDIO_OUTPUT, believes it does something: this
    is where they are told. Names only, never values (a value may be a token). Never fatal."""
    from vam_mcp import operator_config

    names = operator_config.unknown_settings(env)
    if not names:
        return Check("unknown settings", "ok", "every VAM_MCP_* variable is one VaM MCP reads")
    return Check(
        "unknown settings",
        "warn",
        f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} not read by VaM MCP, so "
        f"{'it is' if len(names) == 1 else 'they are'} ignored",
        "check the spelling, or remove it from the environment your MCP client starts VaM MCP "
        "with (settings that were removed before release have no replacement; "
        "docs/PERMISSIONS.md says where each decision lives now)",
    )


def _update_check(env: Mapping[str, str], vam_root: Path | None) -> Check:
    """The two update settings (update-channel spec 7.1) and what auto-update did (1.2 spec A7).
    Doctor makes no internet request. A value it cannot read is a warning, not a failure, because
    the hub still starts; its automatic check is then off.

    The settings are read LIVE, as the hub's pass and `vam_health` read them (D-090), and the
    auto-update part is health's own block (`update_check.auto_update_block`), so doctor and
    health never disagree (the review of Task 5).

    G11 of the 1.2.0 live run (D-100): a release newer than this VaM MCP or the plugin installed
    in ``vam_root`` leads the line, naming the half behind, and the fix is health's own
    `update.how` (`update_check.waiting_update`, the same builder), never a second copy."""
    from vam_mcp.operator_config import (
        OperatorConfigError,
        live_update_settings,
        load_update_settings,
    )
    from vam_mcp.update_check import (
        auto_update_block,
        read_state,
        skip_reason,
        state_path,
        state_summary,
        waiting_update,
    )

    try:
        load_update_settings(env)  # an environment value it cannot read: named, with its value
    except OperatorConfigError as exc:
        return Check("updates", "warn", str(exc), "set it to true or false, or remove it")
    settings = live_update_settings(env, config_path=None)
    check = "on" if settings.check else f"off ({settings.off_by})"
    auto = "on" if settings.auto else "off"
    # Why no request is made even with the switch on (no release source yet, a source checkout),
    # and the cached result -- read from the file, never fetched.
    why = skip_reason(env) if settings.check else ""
    detail = f"automatic check {check}{f', but none is made: {why}' if why else ''}; "
    detail += f"auto_update {auto}; last check: {state_summary(read_state(state_path(env)))}"
    block = auto_update_block(env, settings, now=time.time(), restart_pending=None)
    if block is not None:
        detail += _auto_update_detail(block)
    waiting = waiting_update(env, vam_root=vam_root)
    if waiting is None:
        return Check("updates", "info", detail)
    update = waiting.update
    behind = []
    if update["hub_behind"]:
        behind.append(f"this VaM MCP ({waiting.hub})")
    if update["plugin_behind"]:
        behind.append(f"VaM's plugin ({waiting.plugin})")
    news = f"VaM MCP {update['latest']} is out, newer than {' and '.join(behind)}; "
    return Check("updates", "info", news + detail, update["how"], update_waiting=True)


def _auto_update_detail(block: Mapping[str, Any]) -> str:
    """Health's `auto_update` block as doctor's words: why it is blocked, the broken config file,
    what it last did and when a failure tries again (only while the pass would wait for it)."""
    text = ""
    if block.get("blocked"):
        text += f"; auto-update blocked: {block['blocked']}"
    if block.get("config_error"):
        text += f"; {block['config_error']}"
    if block.get("other_source"):
        text += f"; auto-update applies nothing: {block['other_source']}"
    if block.get("state_unreadable"):
        text += f"; {block['state_unreadable']}"
    last = block.get("last")
    if last:
        why = last.get("error") or last.get("reason")
        text += f"; last auto-update: {last['version']} {last['result']}"
        text += f"{f' ({why})' if why else ''} at {last['at']}"
    if block.get("next_try"):
        text += f"; tries again after {block['next_try']}"
    return text


def _plugin_token(root: Path) -> tuple[str | None, str]:
    """(token, where) the PLUGIN will present: the hub-provisioned bridge_info.json first, then its
    config -- the order VamMcpBridge reads them in (review I1)."""
    # ONE reader, shared with the link diagnosis (Task 13 review): the plugin reads only the
    # token, so a file without host/port still supplies it.
    from vam_mcp.link_diagnosis import _cfg_token, _provisioned_token

    provisioned = _provisioned_token(root)
    if provisioned is not None:
        return provisioned, "the hub-provisioned bridge_info.json"
    return _cfg_token(root), "the plugin's config"


def _token_check(root: Path, env: Mapping[str, str]) -> Check:
    from vam_mcp.link_diagnosis import LinkCause, action_for
    from vam_mcp.operator_config import load_self_provision
    from vam_mcp.runtime import token_from_env

    plugin_token, where = _plugin_token(root)
    hub_token = token_from_env(env)
    if plugin_token is None:
        try:
            provisions = load_self_provision(env)
        except ValueError:
            provisions = False  # the settings check reports the malformed value
        if provisions:
            return Check(
                "link token",
                "warn",
                "the plugin has none yet; the hub hands it one when it starts",
                "start your MCP client (which starts the hub), then restart VaM",
            )
        return Check(
            "link token", "fail", "the plugin has no link token", action_for(LinkCause.NO_TOKEN)
        )
    if hub_token and hub_token != plugin_token:
        return Check(
            "link token",
            "fail",
            f"the token in {where} differs from VAM_MCP_TOKEN",
            action_for(LinkCause.TOKEN_MISMATCH),
        )
    return Check("link token", "ok", f"the plugin has one (from {where})")


def _plugin_check(root: Path) -> Check:
    from vam_mcp.configure import MIN_PLUGIN_DLL_BYTES, PE_MAGIC, plugin_dll_path
    from vam_mcp.link_diagnosis import LinkCause, action_for

    dll = plugin_dll_path(root)
    if not dll.exists():
        return Check("plugin", "fail", f"{dll} is missing", action_for(LinkCause.NO_PLUGIN))
    size = dll.stat().st_size
    redo = "rebuild or re-download VamMcpBridge.dll and copy it there again"
    if size < MIN_PLUGIN_DLL_BYTES:
        return Check(
            "plugin", "fail", f"{dll} is too small ({size} bytes) to be a real build", redo
        )
    try:
        with dll.open("rb") as f:
            head = f.read(len(PE_MAGIC))
    except OSError as exc:
        return Check("plugin", "fail", f"{dll} could not be read: {exc}", redo)
    if head != PE_MAGIC:
        # e.g. an HTML error page saved under the DLL's name.
        return Check("plugin", "fail", f"{dll} is not a .NET assembly", redo)
    return Check("plugin", "ok", f"{dll} ({size // 1024} KB)")


def _lease_check(root: Path, env: Mapping[str, str]) -> Check | None:
    from vam_mcp.lease import LeaseUnreadable, holder_valid, lease_path, read_raw
    from vam_mcp.lease_gate import ENV_LEASE_FILE
    from vam_mcp.procs import pid_alive

    path = Path(env[ENV_LEASE_FILE]) if env.get(ENV_LEASE_FILE) else lease_path(root)
    try:
        # G-045: lease.py's reader, so a read that meets a writer's replace is retried, not warned.
        text = read_raw(path)
        if text is None:
            return None
        doc = json.loads(text)
    except LeaseUnreadable as exc:
        return Check("lease", "warn", str(exc))
    except ValueError as exc:
        return Check("lease", "warn", f"{path} could not be parsed: {exc}")
    holder: Any = doc.get("holder") if isinstance(doc, dict) else None
    if not isinstance(holder, dict):
        return Check("lease", "info", "free")
    who = holder.get("session")
    label = holder.get("label")
    name = (who if isinstance(who, str) else "an unnamed session") + (
        f" ({label})" if isinstance(label, str) and label else ""
    )
    if not holder_valid(holder, datetime.now(UTC), pid_alive):
        return Check("lease", "info", f"free (a stale claim by {name} has lapsed)")
    return Check("lease", "info", f"held by {name}")


def _hub_check(probe: HubProbe, env: Mapping[str, str]) -> list[Check]:
    from vam_mcp.shared_hub import config_fingerprint

    if probe.state == "running":
        out = [Check("shared hub", "ok", f"running: {probe.detail}")]
        if probe.fingerprint and probe.fingerprint != config_fingerprint(env):
            # Review I2: the hub has your MCP CLIENT's environment, not this terminal's.
            out.append(
                Check(
                    "hub settings",
                    "warn",
                    "the running hub was started with different VAM_MCP_* settings than this "
                    "terminal has (they come from your MCP client's config), so the checks above "
                    "describe this terminal's settings, not the hub's",
                    "set the same VAM_MCP_* variables here and run doctor again",
                )
            )
        return out
    if probe.state == "blocked":
        return [
            Check(
                "shared hub",
                "fail",
                probe.detail,
                "close the program holding the port, or set VAM_MCP_PORT (in the hub AND the "
                "plugin's config) to a free one",
            )
        ]
    if probe.state == "silent":
        return [
            Check(
                "shared hub",
                "warn",
                probe.detail,
                "it may be busy or still starting; run doctor again in a few seconds",
            )
        ]
    if probe.state == "unknown":
        return [Check("shared hub", "info", probe.detail)]
    return [Check("shared hub", "info", "not running; your first MCP session starts it")]


def run_checks(
    env: Mapping[str, str] | None = None, *, probes: Probes | None = None
) -> list[Check]:
    """Every check, in the order a person would fix them."""
    from vam_mcp.configure import resolve_vam_root
    from vam_mcp.link_diagnosis import BEPINEX_CORE_RELATIVE, LinkCause, action_for

    source: Mapping[str, str] = os.environ if env is None else env
    probe = probes or default_probes()
    found = resolve_vam_root(source)  # resolved once: the update check reads its plugin too
    checks = [
        Check(
            "vam-mcp",
            "info",
            f"{__version__} on Python {platform.python_version()} ({sys.platform})",
        ),
        _config_file_check(source),
        _settings(source),
        _unknown_settings(source),
        _update_check(source, found.root),
    ]
    if found.root is None:
        checks.append(
            Check(
                "VaM folder",
                "fail",
                found.reason,
                "set VAM_MCP_VAM_ROOT to the folder that holds VaM.exe",
            )
        )
    else:
        root = found.root
        checks.append(Check("VaM folder", "ok", found.reason))
        if root.joinpath(*BEPINEX_CORE_RELATIVE).exists():
            checks.append(Check("BepInEx", "ok", "installed"))
        else:
            checks.append(
                Check("BepInEx", "fail", "not installed", action_for(LinkCause.NO_BEPINEX))
            )
        checks.append(_plugin_check(root))
        checks.append(_token_check(root, source))
        lease = _lease_check(root, source)
        if lease is not None:
            checks.append(lease)
    checks.extend(_hub_check(probe.hub(source), source))
    pids = probe.vam_running()
    if pids is None:
        checks.append(Check("VaM", "info", probe.vam_reason))
    else:
        detail = f"running (pid {', '.join(map(str, pids))})" if pids else "not running"
        checks.append(Check("VaM", "info", detail))
    return checks


def exit_code(checks: list[Check]) -> int:
    return 1 if any(c.status == "fail" for c in checks) else 0


_TAG = {"ok": "[ok]  ", "info": "[info]", "warn": "[warn]", "fail": "[FAIL]"}


def render(checks: list[Check]) -> str:
    lines = ["vam-mcp doctor"]
    for c in checks:
        lines.append(f"  {_TAG[c.status]} {c.name}: {c.detail}")
        if c.fix:
            lines.append(f"         fix: {c.fix}")
    failed = sum(c.status == "fail" for c in checks)
    verdict = "all good" if not failed else f"{failed} problem(s) to fix"
    if any(c.update_waiting for c in checks):
        verdict += "; an update is waiting"  # D-100: news beside the verdict, never a problem
    lines.append(verdict)
    return "\n".join(lines)
