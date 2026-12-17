# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-005 / D-010: ONE hub per user, N Claude sessions attached to it.

THE FAILURE THIS EXISTS FOR (2026-10-08). `.mcp.json` is a PROJECT server, so every Claude session
opened in the project folder launched its own `python -m vam_mcp`, and each one bound the VaM-facing
port itself. Five sessions were open; the first (a Blender session that never touched VaM) won the
port, and every other session's server died at startup with `OSError 10048`. The client showed only
"Connection closed", so the sessions that NEEDED VaM silently had no tools, and the "MCP first"
drive policy quietly became "vamctl only" everywhere. VaM dials exactly one hub, so N hubs could
never all be useful anyway.

D-010 had already decided the shape -- a standalone daemon, every client a thin proxy that never
spawns its own hub -- and it was never built. This is that shape:

  * the DAEMON (`vam-mcp hub serve`) owns the VaM port and the whole hub (`runtime.running_hub`),
    and accepts MCP sessions on an authenticated loopback endpoint. Each attached session is its own
    PRINCIPAL, so commit tokens and the lease stay per-session and the op queue's
    per-client fairness finally has real clients to be fair between;
  * the PROXY (`python -m vam_mcp`, unchanged in `.mcp.json`) attaches to that daemon --
    spawning it, detached, when none is running -- and pumps the client's stdio through.

LIFECYCLE (D-010's one open detail, decided here): whoever needs a hub and finds none starts one.
It lives while any session is attached, plus a LINGER after the last one leaves, so a Claude restart
does not cost VaM its link. Then it exits, so a hub nobody uses does not hold the port forever --
the leaked-listener failure the old stdio hub's docstring warns about.

WHEN THE PORT IS HELD BY SOMETHING ELSE (a `vam-mcp hub stdio` hub in another session, or an
unrelated program) the proxy does NOT crash into "Connection closed". It serves a DEGRADED MCP
session whose instructions and `vam_health` NAME the cause and the owning PID, and prints the same
line to stderr. The fix (stop that process) is the user's call -- it may be another session's -- so
this says what is wrong and where, and touches nothing.

ATTACH AUTH: a fresh token per daemon start, in an owner-only state file. Same-user processes can
read it, exactly as same-user processes could always spawn the stdio hub; other OS users cannot.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import hashlib
import json
import logging
import os
import random
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, cast

import anyio
import mcp.types as types
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.server import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage

from vam_mcp import __version__
from vam_mcp.auth import write_owner_only_json
from vam_mcp.bundle import command_line, self_command
from vam_mcp.lease import (
    ENV_SESSION,
    Requester,
    conversation_id,
    identity_refusal,
    sane_conversation,
    session_identity,
)
from vam_mcp.link import VamLink
from vam_mcp.list_changed import ToolListAttachment
from vam_mcp.net import SHUTDOWN_GRACE_S as NET_SHUTDOWN_GRACE_S
from vam_mcp.procs import CREATE_NO_WINDOW, no_window_kwargs, pid_alive
from vam_mcp.runtime import LOOPBACK, port_from_env, running_hub
from vam_mcp.server import HubServer, build_gated_server, hub_version, initialization_options
from vam_mcp.updater import plain_version

logger = logging.getLogger(__name__)

#: Where the attach file and the daemon log live. Per-USER, deliberately not per-VaM-install: the
#: hub has to be findable before anyone knows (or agrees on) which install it serves.
ENV_STATE_DIR = "VAM_MCP_STATE_DIR"
#: Seconds the daemon stays up after its last session detaches.
ENV_LINGER = "VAM_MCP_HUB_LINGER"
DEFAULT_LINGER_S = 120.0

#: How long a proxy waits for a daemon it spawned to come up. A cold Python import of the hub plus
#: the self-provisioning scan is a few seconds on this rig; a loaded machine needs headroom.
SPAWN_WAIT_S = 30.0
#: One attach line is a few hundred bytes; anything bigger is not a proxy.
MAX_ATTACH_LINE = 4096
#: MCP messages carry tool arguments and screenshots. asyncio's default 64 KiB line limit would
#: kill a session on the first large result, so the endpoint is given a generous one.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024

ATTACH_KEY = "vam_mcp_attach"
#: D-096 (G6): the attach hello's key for a ONE-SHOT attach, a `vam-mcp call` (or `plugin call`)
#: connection, whose detach ends only a lease it took itself (`LeaseGate.unbind`). Sent only as
#: JSON true and only by such a proxy, so every other hello is unchanged; a hub that does not know
#: the key ignores it, and that hub releases as before.
ONE_SHOT_KEY = "one_shot"
#: ... and how `call_cli` tells the proxy it starts to send it. Beside `VAM_LEASE_SESSION` (the
#: identity the lease is keyed on), not a `VAM_MCP_*` name: it is no setting (no unknown-setting
#: warning, no config key, not in the settings fingerprint), and the proxy drops it from the
#: environment of a daemon it starts.
ENV_ONE_SHOT = "VAM_LEASE_ONE_SHOT"
CONTROL_KEY = "vam_mcp_control"
#: D-091: the control command for a restart that also waits until no AI app is attached: an
#: auto-update to another attach protocol, which an attached app cannot follow. Not a 1.0
#: command, so a 1.0 hub answers it "unknown request" and the request fails closed (never a plain
#: restart).
RESTART_DETACHED = "restart_detached"
#: The attach protocol: what an attach hello carries under ATTACH_KEY, and what the daemon writes
#: in its state file (update-channel spec 7.2). Raise it whenever a proxy and a daemon of different
#: versions could no longer work together. After an update the daemon restarts into the new
#: version, but each AI app's proxy keeps the code it started with: a proxy and a daemon whose
#: numbers differ say "restart your AI app to finish the update" instead of failing.
#: THE RELEASE THAT RAISES IT must also fix the proxy's AttachRefused message and its retry: an AI
#: app started while an auto-update's detached restart waits (`RESTART_DETACHED`, D-091) meets the
#: OLD daemon, is refused, and is told to restart itself, which cannot help while another app stays
#: attached; and `_reattach` treats AttachRefused as terminal, so it never tries the new daemon
#: once the restart happens. It should say the hub restarts once the other apps disconnect, and
#: retry until then (PR A final review, minor 3).
ATTACH_PROTOCOL = 1
#: The words every attach-protocol mismatch ends with.
RESTART_APP = "restart your AI app to finish the update"
#: What a degraded proxy answers a request with when it is not a tool call, a list or a ping.
ERR_RESTART_APP = -31004
#: The id the proxy uses when it REPLAYS `initialize` to a replacement daemon; its response is
#: swallowed, because the client already had its answer from the first one.
REATTACH_ID_PREFIX = "vam-mcp-proxy-reattach-"

#: The proxy's own JSON-RPC error codes, APPLICATION codes outside JSON-RPC's reserved
#: -32768..-32000. They were -32000, which 2026-07-28 calls the "legacy" sub-range that "new
#: implementations SHOULD NOT use" (audit 01 I8 step 2). Two codes, because a client must treat
#: them differently: one was never sent (safe to retry), the other's outcome is unknown.
ERR_REATTACHING_NOT_SENT = -31001
ERR_LOST_IN_FLIGHT = -31002
#: From a STOPPING hub (2026-11-14): this request arrived after the stop began and was NOT run. The
#: proxy resends it to the replacement hub without showing the client; any other client sees the
#: truth ("not run -- retry").
ERR_HUB_STOPPING_NOT_RUN = -31003

#: The hub tells every attached session that it is stopping, so the proxy stops writing to a link
#: about to close and holds new calls for the replacement. Never forwarded to the MCP client.
HUB_STOPPING_METHOD = "notifications/vam-mcp/hub_stopping"

#: The attach refusal for a wrong token. Not a refusal of the session: the state file names a hub
#: that is not the one listening on its port (a crashed hub's leftover), so the proxy starts one.
BAD_ATTACH_TOKEN = "bad or missing attach token"


# --------------------------------------------------------------------------------------------------
# State file
# --------------------------------------------------------------------------------------------------


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    """The per-user directory holding the attach file and the daemon log."""
    source = os.environ if env is None else env
    explicit = (source.get(ENV_STATE_DIR) or "").strip()
    if explicit:
        return Path(explicit)
    return default_state_dir(source)


def default_state_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where :func:`state_dir` is unless `VAM_MCP_STATE_DIR` names another folder."""
    source = os.environ if env is None else env
    base = (source.get("LOCALAPPDATA") or "").strip()
    if base:
        return Path(base) / "vam-mcp"
    return Path.home() / "AppData" / "Local" / "vam-mcp"  # where LOCALAPPDATA points by default


def state_path(env: Mapping[str, str] | None, vam_port: int) -> Path:
    """Keyed by the VaM port, so a hub for a second install (or a test) never collides."""
    return state_dir(env) / f"hub-{vam_port}.json"


def log_path(env: Mapping[str, str] | None, vam_port: int) -> Path:
    return state_dir(env) / f"hub-{vam_port}.log"


def starting_marker(env: Mapping[str, str] | None, vam_port: int, pid: int) -> Path:
    """A daemon's CLAIM on a VaM port, held from before it races for the port until it exits."""
    return state_dir(env) / f"hub-{vam_port}.claim-{pid}"


def _claims(env: Mapping[str, str] | None, vam_port: int) -> list[tuple[Path, int]]:
    """Every claim file for `vam_port`, with the PID its name carries (a malformed one is none)."""
    found: list[tuple[Path, int]] = []
    for marker in state_dir(env).glob(f"hub-{vam_port}.claim-*"):
        with contextlib.suppress(ValueError):
            found.append((marker, int(marker.name.rsplit("-", 1)[1])))
    return found


def live_claims(env: Mapping[str, str] | None, vam_port: int) -> list[int]:
    """PIDs of LIVE daemons claiming `vam_port`. A dead claimant's leftover file is ignored."""
    return [pid for _, pid in _claims(env, vam_port) if pid_alive(pid)]


def sweep_dead_claims(env: Mapping[str, str] | None, vam_port: int) -> None:
    """Remove the claim files for `vam_port` whose process is gone (G-082).

    A daemon deletes its own claim when it exits, but one that was killed or crashed never does,
    and they piled up (about 100 since October, seen 2026-12-02). Every hub calls this at start.
    Only THIS port's claims, and never a live PID's: a claim is how a racing daemon is waited
    for. A file another hub removes first, or one that is open, is left as it is: the next start
    tries again, and `live_claims` already ignores a dead one.
    """
    for marker, pid in _claims(env, vam_port):
        if not pid_alive(pid):
            with contextlib.suppress(OSError):
                marker.unlink()


def linger_from_env(env: Mapping[str, str] | None = None) -> float:
    source = os.environ if env is None else env
    raw = (source.get(ENV_LINGER) or "").strip()
    if not raw:
        return DEFAULT_LINGER_S
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{ENV_LINGER} must be a number of seconds, got {raw!r}") from None
    if value < 0:
        raise ValueError(f"{ENV_LINGER} must not be negative, got {raw!r}")
    if value != value or value == float("inf"):  # nan or infinity: never a real linger
        raise ValueError(f"{ENV_LINGER} must be a finite number of seconds, got {raw!r}")
    return value


def config_fingerprint(env: Mapping[str, str] | None = None) -> str:
    """A digest of the hub-defining settings, so a proxy can SAY when it attached to a daemon that
    was started with different ones (the first session's environment wins; a silent mismatch would
    look like the second session's settings being ignored for no reason).

    The state-dir variable is excluded: it is how the daemon was FOUND, so it always matches. A
    blank value or a host's `${...}` placeholder counts as unset, because that is what it means: a
    Claude Desktop extension passes one for a setting the user left blank (P3-3 review M4).

    The two update switches and `VAM_MCP_FILE_KEYS` are excluded too (spec A6, D-090): the hub
    re-reads the switches while it runs, so a different value no longer needs a restart to take
    effect.
    That changes the digest for an install that sets either switch, so a 1.0-1.1 proxy meeting this
    hub (or this proxy meeting a 1.0-1.1 hub) can see a mismatch. A mismatch has only ever printed
    :func:`settings_mismatch_note` (and a doctor warning); nothing refuses, restarts or respawns
    on it, as `test_a_proxy_meeting_an_older_daemon_fingerprint_is_benign` shows with real
    processes.
    """
    from vam_mcp.config_file import ENV_FILE_KEYS
    from vam_mcp.operator_config import ENV_AUTO_UPDATE, ENV_UPDATE_CHECK

    ignored = (
        # Where the hub was found, and where its config file is: neither defines the hub (the
        # file's VALUES are merged into the variables and counted there, D-049).
        ENV_STATE_DIR,
        "VAM_MCP_CONFIG",
        # Read live, not fixed at the start (A6), and the marker that says where from (F1).
        ENV_UPDATE_CHECK,
        ENV_AUTO_UPDATE,
        ENV_FILE_KEYS,
    )
    source = os.environ if env is None else env
    items = sorted(
        (k, v)
        for k, v in source.items()
        if k.startswith("VAM_MCP_")
        and k not in ignored
        and v.strip()
        and not v.strip().startswith("${")
    )
    return hashlib.sha256(json.dumps(items).encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class HubState:
    pid: int
    vam_port: int
    client_port: int
    token: str
    started: float
    fingerprint: str
    #: The vam-mcp version the daemon runs, and the attach protocol it speaks (update-channel
    #: spec 7.2): after an update, a proxy started before it can tell it is talking to another
    #: version, and say so, instead of failing with "Connection closed".
    version: str
    attach: int


def write_state(path: Path, state: HubState) -> Path:
    return write_owner_only_json(
        path,
        {
            "pid": state.pid,
            "vam_port": state.vam_port,
            "client_port": state.client_port,
            "token": state.token,
            "started": state.started,
            "fingerprint": state.fingerprint,
            "version": state.version,
            "attach": state.attach,
        },
    )


def read_state(path: Path) -> HubState | None:
    """The recorded daemon, or None when there is none or the file is unreadable.

    None rather than an exception: a missing or torn file means "no daemon to attach to", which the
    proxy answers by starting one -- and the attach handshake, not this file, is what proves a
    daemon is really there.

    FOR A SESSION. A stop or restart reads :func:`read_control_target` instead, which needs only
    what a control request needs (G-081, D-076). The eight keys here are the 1.0 file
    (`tests/fixtures/hub_control/state-1.0.json`); a key a later version adds must be read with a
    default, so a newer proxy still reads the file an older hub wrote, and unknown keys are ignored.
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        attach = doc["attach"]
        if isinstance(attach, bool) or not isinstance(attach, int):
            return None
        return HubState(
            pid=int(doc["pid"]),
            vam_port=int(doc["vam_port"]),
            client_port=int(doc["client_port"]),
            token=str(doc["token"]),
            started=float(doc["started"]),
            fingerprint=str(doc["fingerprint"]),
            version=str(doc["version"]),
            attach=attach,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class ControlTarget:
    """What a stop or restart needs from the state file, and nothing more (G-081, D-076)."""

    pid: int
    client_port: int
    token: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def read_control_target(path: Path) -> ControlTarget | None:
    """The daemon a control request goes to, or None when the file names none.

    G-081: a newer vam-mcp must always be able to stop and restart an older running hub, so this
    reads only `pid`, `client_port` and `token`, and never looks at `version`, `attach` or any key
    added since. Those decide whether a SESSION may attach (`try_attach` refuses another attach
    protocol with "restart your AI app"); a stop or restart is how that mismatch gets fixed, so it
    must not depend on them. The token check is still the daemon's own.
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(doc, dict):
        return None
    pid, port, token = doc.get("pid"), doc.get("client_port"), doc.get("token")
    if not _plain_int(pid) or not _plain_int(port) or not 0 < cast(int, port) < 65536:
        return None
    if not isinstance(token, str) or not token:
        return None
    return ControlTarget(pid=cast(int, pid), client_port=cast(int, port), token=token)


def clear_state(path: Path, pid: int) -> None:
    """Remove the attach file ONLY if it is still ours: a successor may already have replaced it."""
    current = read_state(path)
    if current is not None and current.pid == pid:
        with contextlib.suppress(OSError):
            path.unlink()


# --------------------------------------------------------------------------------------------------
# Versions: a daemon and a proxy that differ after an update (update-channel spec 7.2)
# --------------------------------------------------------------------------------------------------


def _shown(version: object, fallback: str) -> str:
    """A version for a message: only one that passes parse_version, never the file's own text."""
    return (plain_version(version) if isinstance(version, str) else None) or fallback


def proxy_mismatch(hub_version: object, hub_attach: int) -> str:
    """What a proxy says when the daemon speaks another attach protocol (it knows both sides)."""
    own = _shown(__version__, "this version")
    hub = _shown(hub_version, "another version")
    if hub_attach > ATTACH_PROTOCOL:
        return (
            f"VaM MCP was updated: the shared hub runs VaM MCP {hub}, and this AI app's VaM MCP "
            f"session started before the update ({own}); {RESTART_APP}."
        )
    return (
        f"VaM MCP was updated: this AI app runs VaM MCP {own}, but the shared hub still runs "
        f"{hub}. Stop it with `{hub_stop_command()}`, then {RESTART_APP}."
    )


def hub_stop_command() -> str:
    """How a person stops the shared hub from THIS install: the release bundle has no `vam-mcp`
    command (its build strips every .exe but Python's), so there it is the bundle's own Python
    and boot.py, by their real paths."""
    return command_line("hub", "stop")


def hello_mismatch(offered: object) -> str:
    """What the daemon answers a hello whose attach protocol is not its own. It never repeats
    the peer's value; it says only which side is older."""
    own = _shown(__version__, "this version")
    older_proxy = isinstance(offered, int) and not isinstance(offered, bool)
    if older_proxy and cast(int, offered) < ATTACH_PROTOCOL:
        return (
            f"VaM MCP was updated: the shared hub runs VaM MCP {own}, and this AI app's VaM MCP "
            f"session started before the update; {RESTART_APP}."
        )
    return (
        f"VaM MCP was updated: the shared hub still runs VaM MCP {own}, an earlier version than "
        f"this AI app's. Stop it with `{hub_stop_command()}`, then {RESTART_APP}."
    )


def lease_blocks_restart(lease: Any) -> bool:
    """Is the VaM lease validly held (an agent's or the human's), so a restart must wait?

    No lease file configured means nothing is gated: no. A lease that cannot be read is not free
    (D-067): yes. Blocking file reads: call it in a worker thread.
    """
    if lease is None:
        return False
    try:
        view = lease.status()
    except Exception:  # noqa: BLE001 - "cannot tell" is never "free"
        return True
    if view.get("readable") is False:
        return True
    if view.get("available") is False:
        return False
    return view.get("holder") is not None


# --------------------------------------------------------------------------------------------------
# Who holds the port (0(b): name the cause)
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PortOwner:
    pid: int
    name: str = ""

    def describe(self) -> str:
        return f"PID {self.pid} ({self.name})" if self.name else f"PID {self.pid}"


_NETSTAT_LINE = re.compile(r"^\s*TCP\s+(\S+):(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$", re.IGNORECASE)


def parse_netstat_listener(output: str, port: int) -> int | None:
    """The PID LISTENING on ``port`` in Windows ``netstat -ano`` output, else None.

    Pure, so the parse is testable on every platform; the command itself only exists on Windows.
    """
    for line in output.splitlines():
        m = _NETSTAT_LINE.match(line)
        if m and int(m.group(2)) == port:
            return int(m.group(3))
    return None


def parse_tasklist_name(output: str) -> str:
    """The image name from ``tasklist /FO CSV /NH`` output (first quoted field), else ""."""
    for line in output.splitlines():
        line = line.strip()
        if line.startswith('"'):
            return line.split('","', 1)[0].strip('"')
    return ""


def _run(argv: list[str]) -> str:
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=10, check=False, **no_window_kwargs()
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout or ""


def port_owner(port: int) -> PortOwner | None:
    """Best-effort: which process is LISTENING on ``port``. None when it cannot be determined."""
    pid = parse_netstat_listener(_run(["netstat", "-ano", "-p", "TCP"]), port)
    if pid is None:
        return None
    name = parse_tasklist_name(_run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]))
    return PortOwner(pid, name)


def is_address_in_use(exc: BaseException) -> bool:
    if not isinstance(exc, OSError):
        return False
    return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048


def port_in_use_reason(port: int, owner: PortOwner | None, log: Path | None = None) -> str:
    """THE ONE READABLE LINE (G-005 ask (b)). Names the cause and the owning process."""
    who = owner.describe() if owner is not None else "another process (owner unknown)"
    line = (
        f"VaM MCP: VaM port {port} is held by {who}, which is not a shared VaM MCP hub -- "
        f"another program, or a `vam-mcp hub stdio` hub in another Claude session. "
        f"Stop that process (or set VAM_MCP_PORT) and reconnect this MCP server."
    )
    if log is not None:
        line += f" Hub log: {log}"
    return line


def holder_is_shared_hub(env: Mapping[str, str] | None, port: int, owner: PortOwner | None) -> bool:
    """G-038d: is the process holding VaM `port` a shared vam-mcp hub daemon for that port?

    True when its PID has a LIVE claim on the port (a daemon starting or up: it claims before it
    binds) or is the live PID the attach file records (a live hub whose claim file was deleted,
    by a cleaner or by hand). Both are the
    daemon INTERPRETER's own `os.getpid()`, the same PID the OS names as the listener -- never a
    venv launcher's. An unknown owner is never called a hub: some daemon's claim is not proof that
    IT holds the port.
    """
    if owner is None:
        return False
    if owner.pid in live_claims(env, port):
        return True
    state = read_state(state_path(env, port))
    return state is not None and state.pid == owner.pid and pid_alive(owner.pid)


def hub_was_up_before(
    env: Mapping[str, str] | None, port: int, owner: PortOwner, began: float
) -> bool:
    """Whether the shared hub holding `port` was already ADVERTISED (its attach file written) more
    than UP_BEFORE_MARGIN_S before `began`, this daemon's start: then losing to it is no start race
    (G-038d review minor 1). A proxy also spawns when an attach to a running hub fails, and
    `hub serve` by hand can meet one.
    """
    state = read_state(state_path(env, port))
    return (
        state is not None and state.pid == owner.pid and state.started < began - UP_BEFORE_MARGIN_S
    )


#: G-038d re-review: how long before this daemon's `run_daemon` began a hub must have advertised to
#: count as ALREADY RUNNING rather than a race winner. `began` comes after interpreter start and
#: the imports (~1.6 s measured), and a winner spawned a moment earlier can advertise inside that
#: window. The proxy's own SPAWN_WAIT_S, so a cold or scanned start still counts as a race.
UP_BEFORE_MARGIN_S = SPAWN_WAIT_S


def race_lost_reason(port: int, owner: PortOwner) -> str:
    """The INFO line of a daemon that lost a start race to a shared hub (G-038d)."""
    return (
        f"VaM MCP: another shared hub ({owner.describe()}) won the start race for VaM port {port}; "
        f"this one exits, and a session attaches to that hub."
    )


def already_running_reason(port: int, owner: PortOwner) -> str:
    """The WARNING line of a daemon started while a shared hub was already up (G-038d)."""
    return (
        f"VaM MCP: another shared hub ({owner.describe()}) already holds VaM port {port} and was "
        f"up before this one started; this one exits. If a session cannot attach to it, "
        f"`{hub_stop_command()}` (or end PID {owner.pid}) and reconnect."
    )


def settings_mismatch_note() -> str:
    """A proxy's line when the hub it attached to was started with other VAM_MCP_* settings.
    Names this install's own stop command (the release zip has no `vam-mcp`; review of #310)."""
    return (
        "VaM MCP: attached to a hub started with DIFFERENT VAM_MCP_* settings than this "
        "session's; the hub's (the first session's) are in effect. Stop it with "
        f"`{hub_stop_command()}` to restart it with these."
    )


def held_by_hub_reason(port: int, owner: PortOwner, log: Path | None = None) -> str:
    """A session's line when a shared hub holds the port but did not take its attach (G-038d)."""
    line = (
        f"VaM MCP: VaM port {port} is held by the shared VaM MCP hub ({owner.describe()}), but "
        f"this session could not attach to it in time. Reconnect this MCP server; if it keeps "
        f"failing, `{hub_stop_command()}` (or end PID {owner.pid}) and reconnect."
    )
    if log is not None:
        line += f" Hub log: {log}"
    return line


# --------------------------------------------------------------------------------------------------
# The daemon
# --------------------------------------------------------------------------------------------------


class HubAlreadyHeld(RuntimeError):
    """The VaM port is taken, so this daemon cannot be the hub. Carries the readable reason."""


class HubStartRaceLost(HubAlreadyHeld):
    """The VaM port is taken BY A SHARED HUB: this daemon lost a start race, which is not an error
    (G-038d). A HubAlreadyHeld, so every existing catch and the exit code stay as they were."""


class HubAlreadyRunning(HubAlreadyHeld):
    """The VaM port is taken by a shared hub that was up BEFORE this daemon started: no race, and
    possibly a hub its session could not attach to (G-038d). Logged as a WARNING."""


def _send_line(writer: asyncio.StreamWriter, doc: Mapping[str, Any]) -> None:
    writer.write((json.dumps(dict(doc)) + "\n").encode("utf-8"))


class StopGate:
    """The hub's stop, as every session stream sees it (2026-11-14).

    Once `stopping` is set, a new request is answered ERR_HUB_STOPPING_NOT_RUN instead of being
    run, and `drain()` waits -- boundedly -- for the requests already running to answer, so a stop
    loses only a call that outlives the drain. An open-ended stream (OPEN_ENDED_METHODS) is never
    counted: it is not running, it is listening (G-043).
    """

    def __init__(self) -> None:
        self.stopping = asyncio.Event()
        self.in_flight = 0
        #: Every call ever begun (never goes down): a restart compares it across its lease read,
        #: so a call that began and ended while the lease was read is not missed (G-072).
        self.begun = 0
        self._idle = asyncio.Event()
        self._idle.set()

    def begin(self) -> None:
        self.in_flight += 1
        self.begun += 1
        self._idle.clear()

    def end(self) -> None:
        self.in_flight = max(0, self.in_flight - 1)
        if self.in_flight == 0:
            self._idle.set()

    async def drain(self, timeout: float) -> bool:
        """True once nothing is running; False if something still is at `timeout`."""
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except TimeoutError:
            return False
        return True


#: G-043 (D-065): requests that stay open BY DESIGN, answered only when their stream ends. A
#: 2026-07-28 client keeps one `subscriptions/listen` open for its connection's life, so counting
#: it as a running call made every stop wait out DRAIN_S and warn once per session. It is not
#: waited for: the hang-up ends it, the proxy answers it "lost", and the client re-listens on the
#: next hub (a graceful close would say the server ended it on purpose). The only such method in
#: that protocol revision's request set.
OPEN_ENDED_METHODS = frozenset({"subscriptions/listen"})


def _request_id(line: bytes) -> tuple[bool, Any]:
    """(True, id) for a JSON-RPC REQUEST line (method + id); (False, None) otherwise."""
    try:
        doc = json.loads(line)
    except ValueError:
        return False, None
    if isinstance(doc, dict) and "method" in doc and "id" in doc:
        return True, doc["id"]
    return False, None


async def serve_mcp_over_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    run: Callable[
        [
            MemoryObjectReceiveStream[SessionMessage | Exception],
            MemoryObjectSendStream[SessionMessage],
        ],
        Any,
    ],
    *,
    gate: StopGate | None = None,
) -> None:
    """Newline-delimited JSON-RPC over a socket -- the stdio transport's framing, on a socket.

    Mirrors `mcp.server.stdio.stdio_server` (same framing, same per-line parse-error handling) so a
    proxy can pump bytes through unchanged.
    """
    in_send, in_recv = anyio.create_memory_object_stream[SessionMessage | Exception](0)
    out_send, out_recv = anyio.create_memory_object_stream[SessionMessage](0)
    #: Review of 7509494, I2: the requests THIS stream counted as running, by id. A global
    #: begin/end leaked whenever a request was never answered -- the SDK never answers a request
    #: the client CANCELLED (Esc on a tool call) -- and every later stop then waited DRAIN_S.
    running: set[str] = set()

    def _stop_counting(key: str) -> None:
        if gate is not None and key in running:
            running.discard(key)
            gate.end()

    async def socket_reader() -> None:
        async with in_send:
            while True:
                try:
                    line = await reader.readline()
                except (ConnectionError, asyncio.LimitOverrunError, ValueError):
                    return
                if not line:
                    return
                if not line.endswith(b"\n"):
                    # Review M5: a final line cut short by EOF. Its sender may have seen the write
                    # fail and will resend it: running this copy too could run it twice.
                    return
                if gate is not None:
                    is_request, rid = _request_id(line)
                    if is_request and gate.stopping.is_set():
                        # Never run: the hub is going away. Said, so the proxy can resend it.
                        not_run = {
                            "code": ERR_HUB_STOPPING_NOT_RUN,
                            "message": "VaM MCP hub is stopping; this call was NOT run -- retry.",
                        }
                        writer.write(
                            (
                                json.dumps({"jsonrpc": "2.0", "id": rid, "error": not_run}) + "\n"
                            ).encode("utf-8")
                        )
                        with contextlib.suppress(ConnectionError):
                            await writer.drain()
                        continue
                try:
                    # SDK 2.x: JSONRPCMessage is a plain Union now, not a RootModel (audit 07).
                    message = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
                except Exception as exc:  # noqa: BLE001 - same contract as stdio_server
                    await in_send.send(exc)
                    continue
                if gate is not None:
                    # Counted only once VALID (an invalid one is never answered as running), and
                    # only a CALL: an open-ended stream is never "still running" (G-043).
                    if (
                        isinstance(message, types.JSONRPCRequest)
                        and message.method not in OPEN_ENDED_METHODS
                    ):
                        key = json.dumps(message.id)
                        if key not in running:
                            running.add(key)
                            gate.begin()
                    elif (
                        isinstance(message, types.JSONRPCNotification)
                        and message.method == "notifications/cancelled"
                        and isinstance(message.params, dict)
                    ):
                        _stop_counting(json.dumps(message.params.get("requestId")))
                await in_send.send(SessionMessage(message))

    async def socket_writer() -> None:
        async with out_recv:
            async for session_message in out_recv:
                message = session_message.message
                data = message.model_dump_json(by_alias=True, exclude_none=True)
                writer.write((data + "\n").encode("utf-8"))
                if isinstance(message, types.JSONRPCResponse | types.JSONRPCError):
                    _stop_counting(json.dumps(message.id))
                try:
                    await writer.drain()
                except ConnectionError:
                    return

    async def stop_notice() -> None:
        assert gate is not None
        await gate.stopping.wait()
        notice = {"jsonrpc": "2.0", "method": HUB_STOPPING_METHOD}
        writer.write((json.dumps(notice) + "\n").encode("utf-8"))
        with contextlib.suppress(ConnectionError):
            await writer.drain()

    async with anyio.create_task_group() as tg:
        tg.start_soon(socket_reader)
        tg.start_soon(socket_writer)
        if gate is not None:
            tg.start_soon(stop_notice)
        try:
            await run(in_recv, out_send)
        finally:
            tg.cancel_scope.cancel()
            for key in list(running):  # this session is gone: nothing of its is running here
                _stop_counting(key)


class _Sessions:
    """Counts attached sessions and tells the daemon when it has been idle for the linger."""

    def __init__(self, linger: float, on_change: Callable[[int], None] | None = None) -> None:
        self.linger = linger
        self.active = 0
        #: Spec 9b: told the live count after every attach and detach (VaM's setup screen).
        self.on_change = on_change
        self.issued = 0
        self.changed = asyncio.Event()
        self.stop = asyncio.Event()
        #: Every attached session's connection, so shutdown can CLOSE them. Found live: a stop with
        #: sessions attached hung forever, because Server.wait_closed() (Python 3.12+) waits for
        #: every open connection and nothing ever closed them.
        self.writers: set[asyncio.StreamWriter] = set()
        #: Spec 2026-11-20 (perf review): a running VaM monitor HOLDS the hub up while its VaM runs,
        #: so a long heavy load stays guarded after the session that started it is gone. Counted for
        #: the idle exit like a session, but never reported to VaM as an AI session.
        self.holds = 0

    def hold(self) -> Callable[[], None]:
        """Keep the hub from its idle exit until the returned release is called (idempotent)."""
        self.holds += 1
        self.changed.set()
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            self.holds -= 1
            self.changed.set()

        return release

    def open(self, writer: asyncio.StreamWriter | None = None) -> str:
        self.active += 1
        self.issued += 1
        if writer is not None:
            self.writers.add(writer)
        self.changed.set()
        self._report()
        return f"session-{self.issued}"

    def close(self, writer: asyncio.StreamWriter | None = None) -> None:
        self.active -= 1
        if writer is not None:
            self.writers.discard(writer)
        self.changed.set()
        self._report()

    def _report(self) -> None:
        if self.on_change is not None:
            self.on_change(self.active)

    def close_all(self) -> None:
        """Hang up on every attached session; each proxy then reattaches to a fresh hub."""
        for writer in list(self.writers):
            with contextlib.suppress(Exception):
                writer.close()

    async def wait_until_idle_too_long(self) -> None:
        """Returns once nobody has been attached for `linger` seconds, or a stop was requested.

        The clock starts at daemon start too: a daemon spawned for a proxy that died before
        attaching must not live forever.
        """
        while not self.stop.is_set():
            if self.active > 0 or self.holds > 0:
                self.changed.clear()
                stop_wait = asyncio.ensure_future(self.stop.wait())
                change_wait = asyncio.ensure_future(self.changed.wait())
                try:
                    await asyncio.wait(
                        {stop_wait, change_wait}, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    # Also when WE are cancelled (Ctrl-C with sessions attached): otherwise both
                    # helper waits are left pending for the life of the loop.
                    stop_wait.cancel()
                    change_wait.cancel()
                continue
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=self.linger)
            except TimeoutError:
                if self.active == 0 and self.holds == 0:
                    return


#: How often a waiting restart looks again at running calls and the lease.
RESTART_POLL_S = 0.5
#: How often a detached restart (D-091) looks again while attached AI apps are ALL that hold it:
#: that can last hours, so the lease file is not read twice a second meanwhile (the review of
#: Task 5). A detach is then seen within this, not within :data:`RESTART_POLL_S`.
RESTART_ATTACHED_POLL_S = 3.0


async def restart_when_idle(
    gate: StopGate,
    sessions: _Sessions,
    lease: Any,
    *,
    poll_s: float = RESTART_POLL_S,
    until_detached: Callable[[], bool] = lambda: False,
    attached_poll_s: float = RESTART_ATTACHED_POLL_S,
) -> None:
    """Stop this daemon once no call is running and no VaM lease is validly held (an agent's or
    the human's), so its sessions' proxies start the version `current.json` names now
    (update-channel spec 7.2; a proxy holds its calls across the restart, D-046).

    The last check and the stop happen in one step of the event loop, so no call can start in
    between; one that arrives after is answered "NOT run" and resent to the new daemon.

    G-072: the lease is read in a worker thread, and a call can begin, take the lease implicitly
    and end while it runs, so the read says "free" for a lease that is held. So the read is taken
    only while no call runs, and trusted only if no call began during it (`StopGate.begun`). A
    lease another process writes (`vam-mcp lease human on` in a terminal) after the read's sample
    lands after the decision: it is a file, and the new daemon honours it.

    ``until_detached`` (read each look: the newest request says): also wait until no AI session
    is attached. `current.json` then names a version of another attach protocol (an auto-update,
    re-review of Task 4); an app attached at the restart could not follow it. Checked in the same
    step as the stop, so one attaching during the lease read is seen. While attached apps are all
    that hold it, it looks again every ``attached_poll_s`` instead of every ``poll_s``.
    """

    def attached() -> bool:
        return until_detached() and sessions.active > 0

    said_attached = False
    while not sessions.stop.is_set():
        begun = gate.begun
        if gate.in_flight > 0:
            await asyncio.sleep(poll_s)
            continue
        # Read while an app is attached too, so the log can say when an attached app is the ONLY
        # thing it waits for (Task 5, controller ruling 2).
        held = await asyncio.to_thread(lease_blocks_restart, lease)
        if not held and gate.in_flight == 0 and gate.begun == begun and not attached():
            gate.stopping.set()
            if until_detached():
                logger.info("restarting: no call running, no lease held and no AI app attached")
            else:
                logger.info("restarting: no call running and no lease held")
            sessions.stop.set()
            sessions.changed.set()
            return
        only_apps = not held and gate.in_flight == 0 and attached()
        if only_apps and not said_attached:
            said_attached = True
            logger.info(
                "the restart into the new version waits until no AI app is attached (%d "
                "attached): it speaks another attach protocol, which they could not follow",
                sessions.active,
            )
        # Held by attached AI apps alone: look less often (``attached_poll_s``). The stop itself
        # is still decided above, in one step with the attached check.
        await asyncio.sleep(max(poll_s, attached_poll_s) if only_apps else poll_s)


def _wire_monitor(router: Any, sessions: _Sessions) -> None:
    """Spec 2026-11-20 (perf review): the launch-time VaM monitor runs in THIS hub and holds it up
    while its VaM runs; built here so it gets the hold, and resumed from the lease at start (a hub
    that restarted mid-run). A failure never stops the hub from serving."""
    try:
        router.attach_monitor(sessions.hold)
    except Exception:  # noqa: BLE001 - the hub must start even if the monitor cannot
        logger.exception("could not start the VaM monitor; launches still work, unmonitored")


def sessions_for(link: VamLink, linger: float) -> _Sessions:
    """The daemon's session counter, reporting the live count to VaM through `link` (spec 9b)."""
    return _Sessions(linger, on_change=link.set_ai_sessions)


async def run_daemon(
    *,
    env: Mapping[str, str] | None = None,
    port: int | None = None,
    on_ready: Callable[[HubState], None] | None = None,
) -> None:
    """Own the VaM port and serve MCP sessions to attached proxies until idle for the linger.

    Raises :class:`HubAlreadyHeld` (carrying the readable reason) when the VaM port is taken.
    """
    source = os.environ if env is None else env
    vam_port = port if port is not None else port_from_env(source)
    linger = linger_from_env(source)
    began = time.time()  # G-038d: a hub advertised before this is no start-race winner
    # Claim the port BEFORE racing for it, and keep the claim for this daemon's whole life: a proxy
    # whose own daemon lost the race waits on a LIVE claim instead of guessing how long the
    # winner takes to advertise itself (see connect_or_spawn).
    marker = starting_marker(source, vam_port, os.getpid())
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(os.getpid()), encoding="utf-8")
    sweep_dead_claims(source, vam_port)  # G-082: killed or crashed daemons' leftovers
    started = False

    async def serve_once() -> None:
        nonlocal started
        async with running_hub(env=source, port=vam_port) as running:
            started = True
            await _serve_sessions(
                running, env=source, key_port=vam_port, linger=linger, on_ready=on_ready
            )

    try:
        # A SIMULTANEOUS START CAN LEAVE NO WINNER (root-caused on Linux CI 2026-10-09 with
        # in-daemon instrumentation): two daemons started in the same millisecond both BIND the VaM
        # port -- SO_REUSEADDR, asyncio's POSIX default, permits that while neither listens -- then
        # call listen() concurrently and BOTH get EADDRINUSE. Retrying after a RANDOM delay breaks
        # the tie: one wins, and the other's retry then meets a real listener. A port that stays
        # held still fails after BIND_ATTEMPTS, with the same readable reason. Startup only: once
        # the hub is up, an error is not a start race.
        for attempt in range(1, BIND_ATTEMPTS + 1):
            try:
                await serve_once()
                break
            except OSError as exc:
                if started or not is_address_in_use(exc) or attempt == BIND_ATTEMPTS:
                    raise
                await _bind_retry_sleep(random.uniform(*BIND_RETRY_DELAY_S))
    except OSError as exc:
        if is_address_in_use(exc):
            owner = port_owner(vam_port)
            if owner is not None and holder_is_shared_hub(source, vam_port, owner):
                if hub_was_up_before(source, vam_port, owner, began):
                    raise HubAlreadyRunning(already_running_reason(vam_port, owner)) from exc
                raise HubStartRaceLost(race_lost_reason(vam_port, owner)) from exc
            raise HubAlreadyHeld(
                port_in_use_reason(vam_port, owner, log_path(source, vam_port))
            ) from exc
        raise
    finally:
        with contextlib.suppress(OSError):
            marker.unlink()


async def _serve_sessions(
    running: Any,
    *,
    env: Mapping[str, str],
    key_port: int,
    linger: float,
    on_ready: Callable[[HubState], None] | None,
) -> None:
    token = secrets.token_urlsafe(32)
    sessions = sessions_for(running.link, linger)
    router = running.hub.router
    _wire_monitor(router, sessions)
    # 2026-11-14: one gate for every session stream -- the stop is the hub's, not a session's.
    stop_gate = StopGate()
    #: The one waiting restart, once asked for (a second request joins it).
    restarting: list[asyncio.Future[None]] = []
    #: Whether it also waits until no AI app is attached: the NEWEST request says, since it is
    #: the one that matches what `current.json` names now.
    until_detached = [False]

    def restart_pending() -> bool:
        """A restart is asked for, not done yet, and waits for the AI apps to disconnect: what
        `vam_health` says in `auto_update.restart_pending` (Task 5, controller ruling 2)."""
        return bool(restarting) and not restarting[0].done() and until_detached[0]

    router.restart_pending = restart_pending

    def restart_asked() -> bool:
        """A restart is asked for and not done yet (G8, D-098): `update.how` then says the hub
        restarts by itself once idle."""
        return bool(restarting) and not restarting[0].done()

    router.restart_asked = restart_asked

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
        except (TimeoutError, ConnectionError, ValueError, asyncio.LimitOverrunError):
            writer.close()
            return
        try:
            hello = json.loads(raw[:MAX_ATTACH_LINE].decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError, RecursionError):
            # RecursionError: a line of nested brackets well inside the cap (1000 levels on 3.11)
            # escaped here, before the token check, with no answer and the connection open.
            hello = {}
        # A str or nothing: str() of a deeply nested value can recurse out just the same.
        offered = hello.get("token") if isinstance(hello, dict) else None
        presented = offered if isinstance(offered, str) else ""
        # isascii first: compare_digest RAISES on a non-ASCII str, which left this connection open
        # with no answer (inventory S1). The hub's token is URL-safe base64: such a token is wrong.
        if not presented or not presented.isascii() or not secrets.compare_digest(presented, token):
            _send_line(writer, {"attached": False, "reason": BAD_ATTACH_TOKEN})
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            return
        if hello.get(CONTROL_KEY) == "stop":
            _send_line(writer, {"stopping": True})
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            sessions.stop.set()
            sessions.changed.set()
            return
        if hello.get(CONTROL_KEY) in ("restart", RESTART_DETACHED):
            # Update-channel spec 7.2: restart into the version current.json names, once idle.
            until_detached[0] = hello.get(CONTROL_KEY) == RESTART_DETACHED
            if until_detached[0]:
                logger.info(
                    "asked to restart once no AI app is attached (an auto-update switched to "
                    "another attach protocol); %d attached now",
                    sessions.active,
                )
            _send_line(writer, {"restarting": True})
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            if not restarting:
                restarting.append(
                    asyncio.ensure_future(
                        restart_when_idle(
                            stop_gate,
                            sessions,
                            router.lease,
                            until_detached=lambda: until_detached[0],
                        )
                    )
                )
            return
        # ping_hub depends on this answer, and on its place: AFTER the token and the control key,
        # BEFORE the identity (a ping sends the token alone).
        if ATTACH_KEY not in hello:
            _send_line(writer, {"attached": False, "reason": "unknown request"})
            writer.close()
            return
        offered = hello.get(ATTACH_KEY)
        if isinstance(offered, bool) or offered != ATTACH_PROTOCOL:
            # A proxy of another version (an AI app started before an update, or after one while
            # this daemon still runs the old version): said, never "Connection closed".
            _send_line(writer, {"attached": False, "reason": hello_mismatch(offered)})
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            return
        # P6-09: which CLAUDE session this proxy speaks for -- the id the VaM lease is keyed on, and
        # the same one that session's vamctl computes. Required (D4): refused with its reason
        # before a session is opened, so nothing runs without one.
        bound = requester_from_hello(hello)
        if isinstance(bound, str):
            logger.warning("refused an attach: %s", bound)
            _send_line(writer, {"attached": False, "reason": bound})
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            return

        principal = sessions.open(writer)
        list_changed: ToolListAttachment | None = None
        logger.info("%s attached (%d active)", principal, sessions.active)
        gate = router.lease
        if gate is not None:
            # D-096: a `vam-mcp call` attach ends on its detach only a lease it took itself.
            gate.bind(principal, bound, one_shot=one_shot_from_hello(hello))
        try:
            _send_line(writer, {"attached": True, "principal": principal, "pid": os.getpid()})
            await writer.drain()
            # P0-4: this connection hears tools/list_changed from the hub's real change sources.
            list_changed = running.hub.notifier.attach()
            server = build_gated_server(
                router, principal=principal, client_id=principal, list_changed=list_changed
            )

            async def run(read: Any, write: Any) -> None:
                await server.run(read, write, initialization_options(server))

            # Every attached session is told the hub is stopping: the proxy holds calls for the
            # replacement and never passes the notice on to its MCP client.
            await serve_mcp_over_stream(reader, writer, run, gate=stop_gate)
        except Exception:  # noqa: BLE001 - one session's crash must not take the hub down
            logger.exception("%s ended with an error", principal)
        finally:
            if list_changed is not None:
                running.hub.notifier.detach(list_changed)
            if gate is not None:
                # Releases the session's lease if this was its last proxy (a one-shot call: only
                # one it took itself, D-096).
                gate.unbind(principal)
            sessions.close(writer)
            logger.info("%s detached (%d active)", principal, sessions.active)
            with contextlib.suppress(Exception):
                writer.close()

    client_server = await asyncio.start_server(on_client, LOOPBACK, 0, limit=MAX_MESSAGE_BYTES)
    client_port = int(client_server.sockets[0].getsockname()[1])
    state = HubState(
        pid=os.getpid(),
        vam_port=running.vam_port,
        client_port=client_port,
        token=token,
        started=time.time(),
        fingerprint=config_fingerprint(env),
        version=__version__,
        attach=ATTACH_PROTOCOL,
    )
    # Keyed by the CONFIGURED port, not the bound one: the configured value is all a proxy knows
    # when it goes looking. (They differ only for port 0, which is how the tests avoid 8760.)
    path = state_path(env, key_port)
    write_state(path, state)
    logger.info(
        "shared hub up: VaM port %d, sessions on 127.0.0.1:%d, linger %.0fs",
        running.vam_port,
        client_port,
        linger,
    )
    from vam_mcp.config_file import file_keys, known_variables

    supplied = file_keys(env) & known_variables()  # a name no setting has is not repeated
    if supplied:
        # Names only, never a value (one may be a token). The update switches among them are
        # re-read from the file while the hub runs (spec A6); the rest held from the start.
        logger.info("settings the config file supplied: %s", ", ".join(sorted(supplied)))
    if on_ready is not None:
        on_ready(state)
    try:
        await sessions.wait_until_idle_too_long()
        # G-043: name the cause. "no sessions for 120s (or stop requested)" with six attached read
        # like an idle exit; it was always a `hub stop`.
        if sessions.stop.is_set():
            logger.info("stop requested: shutting down")
        else:
            logger.info("no sessions for %.0fs: shutting down", linger)
    finally:
        # 2026-11-14: stop TAKING calls before hanging up. From here a new request is answered
        # "NOT run" (a proxy resends it to the next hub), every attached session is told to stop
        # writing, and the calls already running get DRAIN_S to answer. Only a call that outlives
        # the drain is lost "outcome unknown" -- it may have happened, so nothing resends it.
        stop_gate.stopping.set()
        for waiting in restarting:
            waiting.cancel()  # a stop or idle exit came first: nothing left to wait for
        drained = await stop_gate.drain(DRAIN_S)
        if not drained:
            logger.warning(
                "%d call(s) still running after %.0fs; hanging up", stop_gate.in_flight, DRAIN_S
            )
        # Requests a proxy wrote before it read the notice are still in the pipe: answer them.
        await asyncio.sleep(STOP_SETTLE_S)
        clear_state(path, state.pid)
        client_server.close()
        # G-022: the sessions about to be hung up on are ALIVE and will reattach to a fresh hub;
        # their leases must survive that, so mark the gate before any of them detaches.
        if router.lease is not None:
            router.lease.hub_closing()
        # Close the attached sessions BEFORE waiting: wait_closed() waits for them (3.12+), and
        # their proxies reattach to a fresh hub. Bounded anyway -- a shutdown must never hang.
        sessions.close_all()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client_server.wait_closed(), timeout=SHUTDOWN_GRACE_S)
        # The monitor's limits stay in the lease: the next hub resumes them (spec 2026-11-20).
        with contextlib.suppress(Exception):
            await router.detach_monitor()


# --------------------------------------------------------------------------------------------------
# The proxy
# --------------------------------------------------------------------------------------------------


class AttachFailed(RuntimeError):
    """No daemon could be reached or started. The message is the readable reason."""


class AttachRefused(AttachFailed):
    """The running hub REFUSED this session (D4: its identity), with its reason. Starting another
    hub cannot help -- it would lose the port -- so nothing is spawned and the reason is shown."""


def attach_hello(
    *, identity: tuple[str, int], token: str, conversation: str = "", one_shot: bool = False
) -> dict[str, Any]:
    """A proxy's attach request: the token and the Claude session it speaks for (D4: required).
    `conversation` (G-019): the Claude conversation id, sent only when there is one. `one_shot`
    (D-096): the proxy of a `vam-mcp call`, sent only then."""
    hello: dict[str, Any] = {ATTACH_KEY: ATTACH_PROTOCOL, "token": token}
    hello["session"], hello["session_pid"] = identity
    if conversation:
        hello["conversation"] = conversation
    if one_shot:
        hello[ONE_SHOT_KEY] = True
    return hello


def one_shot_from_hello(hello: dict[str, Any]) -> bool:
    """Is this attach a one-shot `vam-mcp call` (D-096)? Only JSON true says so; anything else
    is a proxy, which releases its session's lease on its last detach as always."""
    return hello.get(ONE_SHOT_KEY) is True


def requester_from_hello(hello: dict[str, Any]) -> Requester | str:
    """The lease requester an attach hello speaks for, or why it speaks for none (D4): the reason
    the hub refuses the attach with. A malformed conversation id is dropped, not trusted (G-019).
    The reasons never echo the values: they are the peer's, of any size."""
    session, pid = hello.get("session"), hello.get("session_pid")
    refused = identity_refusal(session, pid)
    if refused is not None:
        return f"the attach hello's identity is refused: {refused}"
    return Requester(
        cast(str, session),  # identity_refusal checked both
        cast(int, pid),
        via="vam-mcp",
        conversation=sane_conversation(hello.get("conversation")),
    )


def try_attach(
    state: HubState,
    *,
    identity: tuple[str, int],
    timeout: float = 3.0,
    conversation: str = "",
    one_shot: bool = False,
) -> tuple[socket.socket, str] | None:
    """Connect + authenticate to a recorded daemon. Returns (socket, principal), or None when no
    hub answers as the one the state file names (start one). Raises :class:`AttachRefused` when
    the hub refuses THIS session: another hub could not take the port, so the reason is shown.

    A daemon whose state file names another attach protocol is refused here, before a hello, when
    it is alive (a file left by a dead one only means "start one")."""
    if state.attach != ATTACH_PROTOCOL:
        if ping_hub(state, timeout=timeout) == "alive":
            raise AttachRefused(f"VaM MCP: {proxy_mismatch(state.version, state.attach)}")
        return None
    try:
        sock = socket.create_connection((LOOPBACK, state.client_port), timeout=timeout)
    except OSError:
        return None
    try:
        hello = attach_hello(
            identity=identity, token=state.token, conversation=conversation, one_shot=one_shot
        )
        sock.sendall((json.dumps(hello) + "\n").encode("utf-8"))
        reply = _recv_line(sock)
        doc = json.loads(reply.decode("utf-8")) if reply else {}
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        sock.close()
        return None
    if not isinstance(doc, dict) or doc.get("attached") is not True:
        sock.close()
        reason = doc.get("reason") if isinstance(doc, dict) else None
        if isinstance(doc, dict) and doc.get("attached") is False and reason != BAD_ATTACH_TOKEN:
            raise AttachRefused(
                f"VaM MCP: the shared hub refused this session: {reason or 'no reason given'}"
            )
        return None
    sock.settimeout(None)
    return sock, str(doc.get("principal", ""))


def ping_hub(state: HubState, *, timeout: float = 3.0) -> str:
    """Is the recorded daemon alive and does it accept this token -- WITHOUT attaching?

    Sends the token with no attach key: the daemon checks the token first and answers "unknown
    request" without opening a session, so nothing is logged and the idle timer is untouched
    (`vam-mcp doctor` review I3). Returns "alive", "refused" (wrong token) or "no answer".
    """
    try:
        with socket.create_connection((LOOPBACK, state.client_port), timeout=timeout) as sock:
            sock.sendall((json.dumps({"token": state.token}) + "\n").encode("utf-8"))
            reply = _recv_line(sock)
        doc = json.loads(reply.decode("utf-8")) if reply else {}
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return "no answer"
    if not isinstance(doc, dict) or doc.get("attached") is not False:
        return "no answer"
    return "alive" if doc.get("reason") == "unknown request" else "refused"


def _recv_line(sock: socket.socket) -> bytes:
    """Read ONE line byte-by-byte, so nothing after it is consumed from the socket."""
    buf = bytearray()
    while len(buf) < MAX_ATTACH_LINE:
        b = sock.recv(1)
        if not b:
            break
        if b == b"\n":
            break
        buf += b
    return bytes(buf)


def _control(env: Mapping[str, str] | None, port: int | None, command: str) -> dict[str, Any]:
    """Send a control request to the recorded daemon; its reply, or {} when none answered.

    The request and its replies are the 1.0 ones (`tests/fixtures/hub_control/control-1.0.json`)
    and stay readable by later versions (D-076); so does the state file, read through
    :func:`read_control_target` whatever its `version` or `attach` say (G-081)."""
    source = os.environ if env is None else env
    vam_port = port if port is not None else port_from_env(source)
    state = read_control_target(state_path(source, vam_port))
    if state is None:
        return {}
    try:
        with socket.create_connection((LOOPBACK, state.client_port), timeout=3.0) as sock:
            sock.sendall(
                (json.dumps({CONTROL_KEY: command, "token": state.token}) + "\n").encode("utf-8")
            )
            doc = json.loads(_recv_line(sock).decode("utf-8") or "{}")
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


def stop_daemon(env: Mapping[str, str] | None = None, port: int | None = None) -> bool:
    """Ask a running daemon to shut down. False when none answered."""
    return _control(env, port, "stop").get("stopping") is True


def request_restart(
    env: Mapping[str, str] | None = None,
    port: int | None = None,
    *,
    until_detached: bool = False,
) -> bool:
    """Ask a running daemon to restart once idle (:func:`restart_when_idle`), so its sessions
    move to the version `current.json` names. False when none answered. ``until_detached``: also
    once no AI app is attached (:data:`RESTART_DETACHED`; a hub before 1.2 does not know it and
    answers False, so nothing restarts)."""
    command = RESTART_DETACHED if until_detached else "restart"
    return _control(env, port, command).get("restarting") is True


def spawn_daemon(env: Mapping[str, str], log: Path) -> subprocess.Popen[bytes]:
    """Start `vam-mcp hub serve` DETACHED: no inherited stdio, its own process group.

    It must not inherit the proxy's stdio -- the MCP client's pipe would stay open after this proxy
    exits -- and it must survive the session that spawned it, or every OTHER attached session loses
    its hub when the first one closes. On Windows it asks to break away from the spawning job; a job
    that forbids breakaway refuses that, and then it runs without (the proxies' reattach covers a
    daemon that dies with its spawner).
    """
    # UTF-8 on the daemon's stderr, which IS the log, so a line with a non-ASCII path reads the
    # same as one a hand-started hub wrote (that handler is UTF-8); an operator's own choice stays.
    child_env = {"PYTHONIOENCODING": "utf-8", **env}
    # Through boot.py in a release bundle, so the daemon runs the version current.json names now:
    # `-m vam_mcp` skipped it, and a bundled hub could not start at all (update-channel spec 5.1).
    return spawn_detached([*self_command(), "hub", "serve"], child_env, log)


#: Windows access and creation constants for :func:`open_append_only` (winnt.h / fileapi.h).
_FILE_APPEND_DATA = 0x0004
_SYNCHRONIZE = 0x00100000
_FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # read | write | delete: readers and other hubs keep working
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_NORMAL = 0x80


def open_append_only(path: Path) -> int:
    """A descriptor whose EVERY write lands at the end of `path`, in whichever process holds it.

    G-038a. `open(path, "ab")` is not that on Windows: "append" there is the C runtime seeking to
    the end before each write, in the process that opened it. A CHILD handed the handle writes at
    the handle's own position, so two hubs spawned before either wrote each wrote from the old end
    of the file and the later one overwrote the earlier one's lines. A handle opened with
    FILE_APPEND_DATA and WITHOUT FILE_WRITE_DATA makes the OS write at end-of-file for every write,
    whoever inherits it.
    """
    import _winapi
    import msvcrt

    handle = _winapi.CreateFile(
        str(path),
        _FILE_APPEND_DATA | _SYNCHRONIZE,
        _FILE_SHARE_ALL,
        0,
        _OPEN_ALWAYS,
        _FILE_ATTRIBUTE_NORMAL,
        0,
    )
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_APPEND)
    except BaseException:
        _winapi.CloseHandle(handle)  # the descriptor never took ownership of it
        raise


def spawn_detached(argv: list[str], env: Mapping[str, str], log: Path) -> subprocess.Popen[bytes]:
    """Run `argv` detached (see :func:`spawn_daemon`), its stdout and stderr appended to `log`.

    Appended by the OS (:func:`open_append_only`), so a daemon and the losers of a start race
    never overwrite each other's lines. A child that dies before it can log still leaves its
    traceback there, which `_explain_exit` shows: why the log is not opened by the child itself.
    """
    log.parent.mkdir(parents=True, exist_ok=True)
    fd = open_append_only(log)
    try:
        out = os.fdopen(fd, "wb")  # handed to the child; closed below
    except BaseException:
        os.close(fd)
        raise
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": out,
        "stderr": out,
        "env": dict(env),
        "close_fds": True,
        # Not the spawner's folder: a Claude Desktop extension starts us inside its own install
        # folder, and on Windows a process's cwd cannot be removed, so an extension update would
        # fail while the shared hub lived on (P3-3 review I4). The state dir outlives every client.
        "cwd": str(log.parent),
    }
    try:
        # A HIDDEN console, not none: with DETACHED_PROCESS the daemon had no console, so the venv
        # launcher's child interpreter -- and every icacls/netstat/tasklist it ran -- each opened a
        # new visible window (user report, 2026-10-09). Children inherit a hidden one.
        hidden = CREATE_NO_WINDOW
        new_group = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        breakaway = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
        try:
            return subprocess.Popen(argv, creationflags=hidden | new_group | breakaway, **kwargs)
        except OSError:
            return subprocess.Popen(argv, creationflags=hidden | new_group, **kwargs)
    finally:
        out.close()


def _log_tail(log: Path, lines: int = 3) -> str:
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = [ln for ln in text.splitlines() if ln.strip()][-lines:]
    return " | ".join(tail)


def connect_or_spawn(
    env: Mapping[str, str],
    *,
    spawn: Callable[[Mapping[str, str], Path], subprocess.Popen[bytes]] = spawn_daemon,
    wait_s: float = SPAWN_WAIT_S,
) -> tuple[socket.socket, str, HubState]:
    """Attach to the running daemon, starting one if needed. Raises :class:`AttachFailed`."""
    vam_port = port_from_env(env)
    path = state_path(env, vam_port)
    log = log_path(env, vam_port)
    # P6-09: the CLAUDE session this proxy serves, so the hub keys the VaM lease on it.
    identity = session_identity(env)
    # D4: an identity every hub refuses is refused HERE, before a hub is looked for or started --
    # a daemon spawned for it would refuse the hello and then idle out its linger for nothing.
    refused = identity_refusal(*identity)
    if refused is not None:
        raise AttachRefused(
            f"VaM MCP: this session cannot attach: {refused} (its id comes from {ENV_SESSION} "
            "when that is set)"
        )
    conversation = conversation_id(env)  # G-019
    one_shot = env.get(ENV_ONE_SHOT) == "1"  # D-096: the proxy of a `vam-mcp call`
    attach = functools.partial(
        try_attach, identity=identity, conversation=conversation, one_shot=one_shot
    )

    state = read_state(path)
    if state is not None:
        attached = attach(state)
        if attached is not None:
            return attached[0], attached[1], state

    # The marker is this proxy's, never the daemon's: no other attach of that hub is one-shot.
    proc = spawn({k: v for k, v in env.items() if k != ENV_ONE_SHOT}, log)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        state = read_state(path)
        if state is not None:
            attached = attach(state)
            if attached is not None:
                return attached[0], attached[1], state
        code = proc.poll()
        if code is not None:
            # It exited. If it LOST a start race, the winner may still be coming up: wait on a
            # CONDITION -- some live daemon claims this port -- not on a guessed delay. A fixed
            # 2 s grace was what CI broke (2 of 4 Windows runs): the winner took longer to
            # advertise, and the shared hub itself was reported as a foreign process. With no live
            # claim, a short grace remains (EXIT_GRACE_S says for what).
            grace_until = time.monotonic() + EXIT_GRACE_S
            while time.monotonic() < deadline:
                state = read_state(path)
                if state is not None and (attached := attach(state)) is not None:
                    return attached[0], attached[1], state
                if not live_claims(env, vam_port) and time.monotonic() >= grace_until:
                    break
                time.sleep(0.1)
            raise AttachFailed(_explain_exit(env, vam_port, code, log))
        time.sleep(0.1)
    raise AttachFailed(
        f"VaM MCP: started a hub daemon but it did not become reachable within {wait_s:.0f}s. "
        f"Hub log: {log} -- {_log_tail(log)}"
    )


#: How long shutdown waits for closed sessions to finish before giving up on them.
SHUTDOWN_GRACE_S = NET_SHUTDOWN_GRACE_S  # one grace for both servers (review Minor 9)
#: How long a stopping hub waits for calls already running to answer before hanging up. Short: a
#: stop must stay prompt, and a call that outlives it is reported "outcome unknown", never lost.
DRAIN_S = 5.0
#: After the stop notice, how long the hub keeps answering stragglers "NOT run" before closing.
STOP_SETTLE_S = 0.25

#: A daemon's tries at the VaM port before it reports the port held (see run_daemon), and the
#: RANDOM delay between tries -- a fixed delay would make two colliding daemons retry in lockstep.
BIND_ATTEMPTS = 3
BIND_RETRY_DELAY_S = (0.05, 0.3)
_bind_retry_sleep = asyncio.sleep

#: With no live claim on the port, how long a proxy whose daemon exited still waits for an attach
#: file. A daemon spawned against a STOPPING hub exits port-held while that hub's claim lives;
#: once the claim is gone, this is the time another session's daemon, started in that gap, has
#: to come up before the proxy gives up. It also covers a winner whose claim file was deleted.
EXIT_GRACE_S = 2.0

#: Exit code `vam-mcp hub serve` uses when the VaM port is taken, so the proxy can tell that apart
#: from a crash without parsing the log.
EXIT_PORT_HELD = 3


def _explain_exit(env: Mapping[str, str], vam_port: int, code: int, log: Path) -> str:
    if code == EXIT_PORT_HELD:
        owner = port_owner(vam_port)
        if owner is not None and holder_is_shared_hub(env, vam_port, owner):
            return held_by_hub_reason(vam_port, owner, log)  # G-038d: never "stop that process"
        return port_in_use_reason(vam_port, owner, log)
    return f"VaM MCP: the hub daemon exited with code {code}. Hub log: {log} -- {_log_tail(log)}"


#: Sentinel for "this thread did not remove the id".
_MISSING = object()

#: How long a reattach waits for the replacement hub to answer the replayed `initialize`.
REATTACH_HANDSHAKE_S = 30.0
#: The first wait between failed reattach attempts; it doubles each time, up to 8 s.
REATTACH_BACKOFF_S = 0.5
#: How long a call that could not be sent waits for the replacement link (2026-11-14). A restart
#: measured 0.3-2.3 s; past this the call is answered "NOT sent -- retry" as before.
REATTACH_HOLD_S = 30.0


#: _send's "no link at all" (distinct from any real socket, so a hold waits for one to appear).
_NO_LINK: Any = object()


def _line_key(line: bytes) -> str:
    try:
        doc = json.loads(line)
    except ValueError:
        return ""
    return json.dumps(doc.get("id")) if isinstance(doc, dict) else ""


class Proxy:
    """Pump the MCP client's stdio through to the daemon, and SURVIVE the daemon going away.

    A replacement daemon is a new MCP server that has never seen this client's `initialize`, so the
    proxy records it and REPLAYS it (swallowing the duplicate response) before resuming.

    D-046 (2026-11-14): a hub restart should be invisible. A call never written to any link is HELD
    for the replacement, and one a stopping hub answered "NOT run" is resent to it -- neither can
    have run, so this is safe for any tool. A call that was RUNNING when the link dropped gets an
    explicit "outcome UNKNOWN" error and is never resent: it may have happened, and leaving the
    client waiting forever would be worse than saying so.
    """

    def __init__(
        self,
        env: Mapping[str, str],
        stdin: IO[bytes],
        stdout: IO[bytes],
        *,
        connect: Callable[[], tuple[socket.socket, str, HubState]] | None = None,
        max_reattach: int = 3,
    ) -> None:
        self.env = env
        self.stdin = stdin
        self.stdout = stdout
        self._connect = connect or (lambda: connect_or_spawn(env))
        self.max_reattach = max_reattach
        self._out_lock = threading.Lock()
        self._sock_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._reader: IO[bytes] | None = None
        self._initialize: dict[str, Any] | None = None
        #: An `initialize` sent but not yet answered. It becomes `_initialize` -- the one replayed
        #: to a replacement daemon -- only once its response SUCCEEDS (review of 9d5d78b, I1).
        self._pending_initialize: dict[str, Any] | None = None
        self._initialized: bytes | None = None
        self._outstanding: dict[str, Any] = {}
        #: Each outstanding request's line, so one a stopping hub did NOT run can be resent.
        self._requests: dict[str, bytes] = {}
        #: Requests recorded but not yet written to any link (being sent, or HELD). A dropped
        #: link never fails these "outcome unknown": they cannot have run.
        self._unsent: set[str] = set()
        #: Requests a stopping hub answered ERR_HUB_STOPPING_NOT_RUN: sent to the replacement.
        self._resend: list[bytes] = []
        #: The hub said it is stopping: write nothing more to this link, hold calls instead.
        self._draining = False
        #: Signalled whenever the link changes (installed, dropped, draining) or the proxy ends,
        #: for a call held in _stdin_loop. Shares _sock_lock.
        self._link_changed = threading.Condition(self._sock_lock)
        #: Review M4: both threads touch `_outstanding`; one lock, and each failure path answers
        #: an id only if IT removed it, so a request never gets two contradictory errors.
        self._outstanding_lock = threading.Lock()
        self._done = threading.Event()
        self._reattaches = 0
        #: Review I2: the reattach budget is refilled only once a new link has carried a REAL
        #: message from its hub -- not merely answered the handshake -- so a hub that crash-loops
        #: right after the handshake still exhausts the budget instead of being respawned forever.
        self._link_proven = True
        #: Set when a replacement hub REFUSED this session (after an update, another attach
        #: protocol): from then on the proxy answers every request itself with this reason, and
        #: stays up until the client leaves, so the agent reads why instead of "Connection closed".
        self._degraded: str | None = None

    # -- output ------------------------------------------------------------------------------------

    def _emit(self, data: bytes) -> None:
        with self._out_lock:
            self.stdout.write(data)
            self.stdout.flush()

    def _emit_doc(self, doc: Mapping[str, Any]) -> None:
        self._emit((json.dumps(dict(doc)) + "\n").encode("utf-8"))

    # -- client -> daemon --------------------------------------------------------------------------

    def _note_outbound(self, line: bytes) -> None:
        try:
            doc = json.loads(line)
        except ValueError:
            return
        if not isinstance(doc, dict):
            return
        method = doc.get("method")
        if method == "initialize":
            self._pending_initialize = doc
        elif method == "notifications/initialized":
            self._initialized = line if line.endswith(b"\n") else line + b"\n"
        if method is not None and "id" in doc:
            key = json.dumps(doc["id"])
            with self._outstanding_lock:
                self._outstanding[key] = doc["id"]
                self._requests[key] = line if line.endswith(b"\n") else line + b"\n"
                self._unsent.add(key)

    def _forward(self, line: bytes) -> None:
        """One line from the client. Only REQUESTS are held through a reattach (review M2): a
        notification -- a cancel above all -- belongs to the hub where its call is running, so it
        goes to the current link even while it drains, and is dropped if there is none."""
        if self._degraded is not None:
            self._answer_degraded(line)
            return
        self._note_outbound(line)
        is_request, _rid = _request_id(line)
        if not is_request:
            self._send(line, draining_ok=True)
            return
        refused = self._send(line)
        if refused is not None and not self._hold_and_send(line, refused):
            # Mid-reattach the call is HELD for the replacement link (it was never sent, so this
            # is safe for any tool). Only when none comes in time is it answered "NOT sent" --
            # never left to wait forever in a dead socket.
            self._fail_request(line)

    def _send(self, line: bytes, *, draining_ok: bool = False) -> socket.socket | None:
        """Send on the current link; None if sent, else the link that refused it (or a sentinel
        when there is none), so a hold can wait for a DIFFERENT one.

        The write and "this request is now SENT" happen under the link lock, and the socket loop
        drops a dead link under the same lock: so a request is either sent on a link (and fails
        "outcome unknown" if that link then dies) or never was (and is held). Never both.
        """
        with self._sock_lock:
            sock = self._sock
            if sock is None or (self._draining and not draining_ok):
                return sock if sock is not None else _NO_LINK
            try:
                sock.sendall(line)
            except OSError:
                return sock
            key = _line_key(line)
            with self._outstanding_lock:
                self._unsent.discard(key)
            return None

    def _hold_and_send(self, line: bytes, refused: socket.socket) -> bool:
        """Wait up to REATTACH_HOLD_S for a usable link other than `refused`, then send on it."""
        deadline = time.monotonic() + REATTACH_HOLD_S
        while True:
            with self._link_changed:
                while not self._done.is_set():
                    if self._degraded is not None:
                        return False  # no link is coming: _fail_request answers it degraded
                    usable = self._sock is not None and not self._draining
                    if usable and self._sock is not refused:
                        break
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    self._link_changed.wait(min(left, 0.25))
                else:
                    return False
            # Review M1: a replacement can itself be dead already (back-to-back restarts): keep
            # holding for the next one until the deadline, not just one try.
            again = self._send(line)
            if again is None:
                return True
            refused = again

    def _link_event(self) -> None:
        with self._link_changed:
            self._link_changed.notify_all()

    def _stdin_loop(self) -> None:
        while not self._done.is_set():
            line = self.stdin.readline()
            if not line:
                break
            self._forward(line)
        self._done.set()
        self._link_event()
        with self._sock_lock:
            sock = self._sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_WR)

    # -- daemon -> client --------------------------------------------------------------------------

    def _fail_request(self, line: bytes) -> None:
        try:
            doc = json.loads(line)
        except ValueError:
            return
        if isinstance(doc, dict) and "method" in doc and "id" in doc:
            key = json.dumps(doc["id"])
            with self._outstanding_lock:
                mine = self._outstanding.pop(key, _MISSING) is not _MISSING
                self._requests.pop(key, None)
                self._unsent.discard(key)
            if not mine:
                return  # the other thread already answered it
            if self._degraded is not None:
                self._emit_doc(self._degraded_reply(doc))
                return
            self._emit_doc(
                {
                    "jsonrpc": "2.0",
                    "id": doc["id"],
                    "error": {
                        "code": ERR_REATTACHING_NOT_SENT,
                        "message": "VaM MCP hub is reattaching; this call was NOT sent -- retry.",
                    },
                }
            )

    def _fail_outstanding(self) -> None:
        """The link dropped: every request still unanswered may have RUN, so its outcome is
        unknown -- except those the stopping hub said it did NOT run, which wait for resending."""
        with self._outstanding_lock:
            held = {_line_key(line) for line in self._resend} | self._unsent
            failed = [v for k, v in self._outstanding.items() if k not in held]
            for k in list(self._outstanding):
                if k not in held:
                    self._outstanding.pop(k)
                    self._requests.pop(k, None)
        for raw_id in failed:
            self._emit_doc(
                {
                    "jsonrpc": "2.0",
                    "id": raw_id,
                    "error": {
                        "code": ERR_LOST_IN_FLIGHT,
                        "message": (
                            "VaM MCP hub connection lost while this call was in flight; its "
                            "outcome is UNKNOWN -- check state before retrying."
                        ),
                    },
                }
            )

    def _reattach(self) -> bool:
        while self._reattaches < self.max_reattach and not self._done.is_set():
            self._reattaches += 1
            try:
                sock, _principal, _state = self._connect()
            # OSError too: spawning a replacement can fail at the OS (an interpreter removed by an
            # update mid-session). Escaping here killed the proxy with a bare traceback; as a failed
            # attempt it is printed, retried, and ends in the readable "giving up".
            except (AttachFailed, OSError) as exc:
                print(str(exc), file=sys.stderr, flush=True)
                if isinstance(exc, AttachRefused):
                    # Refused again would be refused forever (the identity, or after an update
                    # the attach protocol): serve the reason in-session instead of hanging up.
                    self._degrade(str(exc))
                    return False
                time.sleep(min(REATTACH_BACKOFF_S * 2 ** (self._reattaches - 1), 8.0))
                continue
            if self._done.is_set():
                # Review M4: the client left WHILE we reattached. Nothing to serve: installing this
                # link would leave the proxy blocked on it and the hub never idle.
                with contextlib.suppress(OSError):
                    sock.close()
                return False
            reader = sock.makefile("rb")
            # A replacement that never answers the re-initialize must not stall this forever.
            try:
                sock.settimeout(REATTACH_HANDSHAKE_S)
            except OSError as exc:
                # A link already dead when it was handed over: a failed attempt, like one that dies
                # in the handshake below. Escaping here killed the proxy thread (CI 2026-12-01).
                print(str(exc), file=sys.stderr, flush=True)
                with contextlib.suppress(OSError):
                    reader.close()
                sock.close()
                continue
            if self._initialize is not None:
                replay = dict(self._initialize)
                replay["id"] = f"{REATTACH_ID_PREFIX}{self._reattaches}"
                try:
                    sock.sendall((json.dumps(replay) + "\n").encode("utf-8"))
                    while True:
                        line = reader.readline()
                        if not line:
                            raise OSError("daemon closed during re-initialize")
                        with contextlib.suppress(ValueError):
                            doc = json.loads(line)
                            if isinstance(doc, dict) and doc.get("id") == replay["id"]:
                                break
                    if self._initialized is not None:
                        sock.sendall(self._initialized)
                except OSError:
                    with contextlib.suppress(OSError):
                        reader.close()
                    sock.close()
                    continue
            # 2026-11-14: calls the stopping hub did NOT run, on the new link before any new call
            # (the stdin thread cannot write here until the link is installed). OUTSIDE the replay
            # branch (review C1): a client that never sent `initialize` has calls to resend too.
            try:
                self._write_resend(sock)
            except OSError:
                with contextlib.suppress(OSError):
                    reader.close()
                sock.close()
                continue
            sock.settimeout(None)
            with self._sock_lock:
                self._sock = sock
                self._reader = reader
                self._draining = False
                self._link_changed.notify_all()
            # 2026-11-13: the budget is per LOSS (it counted a proxy's whole life, so a long-lived
            # session gave up on its 4th hub restart ever). It is refilled in _socket_loop once this
            # link carries a real message (review I2), not here.
            self._link_proven = False
            # The replacement's tool list can differ (VaM attached or not, plugins registered).
            # Only a client that spoke the initialize handshake is told this way. A 2026-07-28
            # client sent no initialize; it hears list changes on a `subscriptions/listen` stream,
            # which it re-establishes after a restart (its in-flight listen was failed above), so a
            # notification here would be unsolicited (audit 01 I8 step 2).
            if self._initialize is not None:
                self._emit_doc({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            return True
        return False

    def _socket_loop(self) -> None:
        while True:
            with self._sock_lock:
                sock = self._sock
                reader = self._reader
            assert sock is not None and reader is not None
            while True:
                try:
                    line = reader.readline()
                except OSError:
                    line = b""
                if not line:
                    break
                if not self._link_proven:
                    self._link_proven = True
                    self._reattaches = 0
                try:
                    doc = json.loads(line)
                except ValueError:
                    doc = None
                if isinstance(doc, dict) and doc.get("method") == HUB_STOPPING_METHOD:
                    # For the proxy only: stop writing to this link, hold new calls.
                    with self._link_changed:
                        self._draining = True
                        self._link_changed.notify_all()
                    continue
                if isinstance(doc, dict) and "id" in doc and "method" not in doc:
                    key = json.dumps(doc["id"])
                    error = doc.get("error")
                    if isinstance(error, dict) and error.get("code") == ERR_HUB_STOPPING_NOT_RUN:
                        with self._outstanding_lock:
                            line_out = self._requests.get(key)
                        if line_out is not None:
                            self._resend.append(line_out)  # NOT run: resend, do not show
                            continue
                    with self._outstanding_lock:
                        self._outstanding.pop(key, None)
                        self._requests.pop(key, None)
                    self._settle_initialize(doc)
                self._emit(line)
            # 2026-11-13: drop the dead link BEFORE reattaching. While `_sock` still pointed at
            # it, a request "sent" during the reattach went into a socket the makefile reader kept
            # open at the OS level, was never tracked, and the client waited out its 30-minute
            # timeout. With no socket, _send fails and the request is answered "NOT sent" at once.
            with self._sock_lock:
                self._sock = None
                self._reader = None
                self._link_changed.notify_all()
            with contextlib.suppress(OSError):
                reader.close()
            with contextlib.suppress(OSError):
                sock.close()
            if self._done.is_set():
                return
            self._fail_outstanding()
            print(
                "VaM MCP: lost the shared hub; reattaching (starting a new one if needed)",
                file=sys.stderr,
                flush=True,
            )
            if not self._reattach():
                self._fail_resend()
                self._link_event()
                if self._done.is_set() or self._degraded is not None:
                    return  # the client left, or the proxy answers it from here on
                print(
                    "VaM MCP: could not reattach to a hub; giving up", file=sys.stderr, flush=True
                )
                self._done.set()
                return

    def _write_resend(self, sock: socket.socket) -> None:
        """Send every NOT-run call to the new link. If the link fails partway, the calls already
        written may have run THERE (review I1): they leave the resend list and are answered
        "outcome unknown", so no later attempt can run them twice. The unwritten ones stay."""
        written: list[bytes] = []
        try:
            for line in list(self._resend):
                sock.sendall(line)
                written.append(line)
        except OSError:
            for line in written:
                self._resend.remove(line)
                self._fail_unknown(line)
            raise
        self._resend.clear()

    def _fail_unknown(self, line: bytes) -> None:
        key = _line_key(line)
        with self._outstanding_lock:
            raw_id = self._outstanding.pop(key, _MISSING)
            self._requests.pop(key, None)
            self._unsent.discard(key)
        if raw_id is _MISSING:
            return
        self._emit_doc(
            {
                "jsonrpc": "2.0",
                "id": raw_id,
                "error": {
                    "code": ERR_LOST_IN_FLIGHT,
                    "message": (
                        "VaM MCP hub connection lost while this call was in flight; its "
                        "outcome is UNKNOWN -- check state before retrying."
                    ),
                },
            }
        )

    def _fail_resend(self) -> None:
        """No replacement hub: the calls held for resending were NOT run -- say exactly that."""
        held, self._resend = self._resend, []
        for line in held:
            self._fail_request(line)

    def _degrade(self, reason: str) -> None:
        """Answer every request from here on with ``reason`` (see `_degraded`)."""
        self._degraded = reason
        self._link_event()  # a call held for a link that will not come is answered now
        if self._initialize is not None:
            # The tool list is now the degraded one: one vam_health that says why.
            notice = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
            self._emit_doc(notice)

    def _degraded_reply(self, doc: Mapping[str, Any]) -> dict[str, Any]:
        """The answer to one request while degraded, shaped like `build_degraded_server`'s."""
        reason = self._degraded or ""
        method, params = doc.get("method"), doc.get("params")
        result: dict[str, Any]
        if method == "tools/call":
            name = params.get("name") if isinstance(params, dict) else None
            cause = {"hub_available": False, "vam_connected": False, "cause": reason}
            text = json.dumps(cause, indent=2)
            result = {"content": [{"type": "text", "text": text}]}
            if name != DEGRADED_TOOL:
                result["isError"] = True
        elif method == "tools/list":
            result = {"tools": [DEGRADED_TOOL_DOC]}
        elif method == "ping":
            result = {}
        else:
            error = {"code": ERR_RESTART_APP, "message": reason}
            return {"jsonrpc": "2.0", "id": doc.get("id"), "error": error}
        return {"jsonrpc": "2.0", "id": doc.get("id"), "result": result}

    def _answer_degraded(self, line: bytes) -> None:
        try:
            doc = json.loads(line)
        except ValueError:
            return
        if isinstance(doc, dict) and "method" in doc and "id" in doc:
            self._emit_doc(self._degraded_reply(doc))

    def _settle_initialize(self, response: Mapping[str, Any]) -> None:
        """Adopt the client's `initialize` as THE handshake only if the daemon accepted it.

        Era detection keys on "this client completed an initialize handshake". Recording the request
        when it was SENT misclassified a modern client: a 2.x client in "auto" mode falls back to
        `initialize` when its `server/discover` probe times out (10 s; a cold hub spawn can take
        longer), the daemon -- already locked modern by the discover -- refuses it with -32022, and
        the client carries on modern. Replaying that refused initialize on a reattach locked the
        NEW connection to the legacy era, and every later modern request failed.
        """
        pending = self._pending_initialize
        if pending is None or response.get("id") != pending.get("id"):
            return
        self._pending_initialize = None
        if "result" in response:
            self._initialize = pending

    def run(self) -> int:
        sock, principal, state = self._connect()
        if state.fingerprint != config_fingerprint(self.env):
            print(settings_mismatch_note(), file=sys.stderr, flush=True)
        print(f"VaM MCP: attached to shared hub pid {state.pid} as {principal}", file=sys.stderr)
        self._sock = sock
        self._reader = sock.makefile("rb")
        writer = threading.Thread(target=self._stdin_loop, name="vam-mcp-stdin", daemon=True)
        writer.start()
        self._socket_loop()
        if self._degraded is not None:
            self._done.wait()  # keep answering, degraded, until the client leaves
        return 0


# --------------------------------------------------------------------------------------------------
# Degraded mode: say WHY there are no VaM tools, inside the session that needs to know
# --------------------------------------------------------------------------------------------------

DEGRADED_TOOL = "vam_health"
DEGRADED_DESCRIPTION = "Why the VaM hub is unavailable to this session, and how to fix it."
#: The degraded tool as a tools/list entry, for a proxy that degrades mid-session.
DEGRADED_TOOL_DOC: dict[str, Any] = {
    "name": DEGRADED_TOOL,
    "description": DEGRADED_DESCRIPTION,
    "inputSchema": {"type": "object", "properties": {}},
}


def build_degraded_server(reason: str) -> Server[Any]:
    """An MCP server with ONE tool that reports why the real hub is unavailable.

    "Connection closed" told the agent nothing; this puts the cause in the server's instructions
    (which a client shows the model) and behind the health tool every session already calls first.
    """

    async def on_list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=DEGRADED_TOOL,
                    description=DEGRADED_DESCRIPTION,
                    input_schema={"type": "object", "properties": {}},
                )
            ]
        )

    async def on_call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        doc = {"hub_available": False, "vam_connected": False, "cause": reason}
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(doc, indent=2))]
        )

    return HubServer(
        "vam-mcp",
        version=hub_version(),
        instructions=f"VaM TOOLS ARE UNAVAILABLE IN THIS SESSION. {reason}",
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


async def serve_degraded(reason: str) -> None:
    server = build_degraded_server(reason)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, initialization_options(server))


def run_proxy(env: Mapping[str, str] | None = None) -> int:
    """`python -m vam_mcp`: attach this MCP session to the shared hub (starting it if needed)."""
    source = dict(os.environ if env is None else env)
    try:
        proxy = Proxy(source, sys.stdin.buffer, sys.stdout.buffer)
        return proxy.run()
    except AttachFailed as exc:
        reason = str(exc)
        print(reason, file=sys.stderr, flush=True)
        asyncio.run(serve_degraded(reason))
        return 1


#: The hub log's line format, for stderr and the file alike.
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _same_file(stream: Any, path: Path) -> bool:
    """Whether `stream` writes to `path` (true for a daemon `spawn_daemon` started)."""
    try:
        return os.path.samestat(os.fstat(stream.fileno()), os.stat(path))
    except (OSError, AttributeError, ValueError):
        # No descriptor (a test's StringIO, a closed stream) or no file yet: not the log.
        return False


def _reopen_std_appending(log: Path) -> str | None:
    """G-038a residual: make this process's stdout/stderr APPEND to `log`, whoever opened them.

    A daemon's stdout/stderr is the handle its SPAWNER opened, and a session proxy outlives an
    upgrade by days: live on 2026-11-28 a daemon running #291's code wrote through a pre-#291
    proxy's positioned `open(log, "ab")` handle, and a race loser's line overwrote the winner's.
    So each of fds 1 and 2 that is the log gets an :func:`open_append_only` descriptor ``dup2``-ed
    over it. ``sys.stdout``/``sys.stderr`` and logging keep writing to those fds, so C-level writes
    and tracebacks append too, as does any child that inherits the std handles (on Windows ``dup2``
    onto 0-2 also sets them). When that fails it returns the WARNING to log (None on success), for
    the caller to log once the hub-log handler exists: the daemon then keeps the handle it was given
    (or, if one fd was already swapped, both work), because dropping it would lose every line, and
    an overwrite in a start race is the lesser harm (D-063).
    """
    streams = ((1, sys.stdout), (2, sys.stderr))
    targets = [(fd, stream) for fd, stream in streams if _same_file(stream, log)]
    if not targets:
        return None
    try:
        fresh = open_append_only(log)
        try:
            for fd, stream in targets:
                stream.flush()  # what is buffered goes out through the old handle, in order
                os.dup2(fresh, fd)
        finally:
            os.close(fresh)
    except OSError as exc:
        # Review minor 2: this runs before serve_daemon_main's try, so an escape here (a full disk
        # on the flush, EMFILE on dup2) would kill the hub over its log.
        return (
            f"could not re-open the hub log {log} to append ({exc}); keeping the handle this hub "
            f"was started with, so a start race may overwrite a line"
        )
    return None


def _attach_hub_log(env: Mapping[str, str] | None) -> logging.Handler | None:
    """G-038b: a hub started BY HAND also logs to the shared hub log.

    A hub started with `Start-Process ... hub serve` logged only to its own stderr, which nobody
    reads, so the next investigation found no lines. A daemon `spawn_daemon` started already writes
    its stderr to that file, and gets nothing added (each line once) -- but its std handles are
    re-opened to append (:func:`_reopen_std_appending`), whichever version of the spawner opened
    them. Opened with :func:`open_append_only`, like the spawner's handle, so the two never
    overwrite each other.
    """
    source = os.environ if env is None else env
    log = log_path(source, port_from_env(source))
    failed = _reopen_std_appending(log)  # whichever of stdout/stderr is the log (review minor 3)
    handler: logging.Handler | None = None
    if not _same_file(sys.stderr, log):
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            stream = open(  # noqa: SIM115 - owned by the handler, which closes it
                open_append_only(log), "w", encoding="utf-8", errors="replace", closefd=True
            )
        except OSError as exc:
            print(
                f"VaM MCP: could not open the hub log {log} ({exc}); logging to stderr only",
                file=sys.stderr,
                flush=True,
            )
        else:
            handler = logging.StreamHandler(stream)
            handler.setFormatter(logging.Formatter(_LOG_FORMAT))
            logging.getLogger().addHandler(handler)
    if failed is not None:
        # Only now, so it reaches the hub log even when only STDOUT is the log (re-review minor 1).
        logger.warning("%s", failed)
    return handler


def serve_daemon_main(env: Mapping[str, str] | None = None) -> int:
    """`vam-mcp hub serve`: run the daemon in the foreground (the proxy spawns it detached)."""
    logging.basicConfig(level=logging.INFO, format=_LOG_FORMAT)
    _attach_hub_log(env)
    try:
        asyncio.run(run_daemon(env=env))
    except HubStartRaceLost as exc:
        # G-038d: losing a start race to a shared hub is the system working, not an error. Same
        # exit code, which every proxy (old and new) answers by attaching to the winner.
        logger.info("%s", exc)
        return EXIT_PORT_HELD
    except HubAlreadyRunning as exc:
        logger.warning("%s", exc)  # no race: a hub was up, and a session may not reach it
        return EXIT_PORT_HELD
    except HubAlreadyHeld as exc:
        # Through logging, so a hand-started hub's reason reaches the hub log too (G-038b).
        logger.error("%s", exc)
        return EXIT_PORT_HELD
    except KeyboardInterrupt:
        return 130
    except Exception:
        logger.exception("the hub daemon stopped on an unexpected error")
        return 1
    return 0
