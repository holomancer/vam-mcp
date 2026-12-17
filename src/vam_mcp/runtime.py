# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-06: the process entry point -- the hub as something you can actually START.

Until now nothing ran this. `app.py` (P4-05) assembles the parts; this turns the assembly into a
process that does the two things the design requires AT THE SAME TIME:

  * LISTEN on loopback for the in-VaM plugin, which dials OUT to us (D-017);
  * SERVE MCP over stdio to the client that launched us.

Neither can wait for the other. An MCP client expects `initialize` answered promptly at startup,
and VaM may not be running for hours -- so the hub comes up with NO VaM attached and says so
honestly (`VamLink.connected` is False, calls raise `VamUnavailable`) instead of blocking startup
on a game that might never launch.

THE HUB IS BUILT ONCE, around a `VamLink` whose inner client is swapped per connection. Building it
inside the connection handler would rebuild the registry and trust store on every reconnect -- and
VaM reconnects routinely (scene load, plugin reload, restart) -- which would drop every registered
provider and silently re-arm the approval gate P4-03 exists to keep down.

SHUTDOWN is stdio-driven: when the MCP client closes stdin the server returns, and this tears the
listener down with it. A hub outliving the client it serves would hold port 8760 against the next
one -- the same leaked-listener failure that invalidated a live run this session, which is a real
observed failure rather than a hypothetical.
"""

from __future__ import annotations

# G-049 / D-072: off Windows, one clear refusal BEFORE any Windows-only module is imported.
from vam_mcp.windows_only import require_windows

require_windows()  # the imports below follow it on purpose (E402 is waived for this file)

import asyncio
import contextlib
import functools
import logging
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from mcp.server.stdio import stdio_server

from vam_mcp import auto_update, plugin_update, update_apply
from vam_mcp.app import HubApp, build_hub
from vam_mcp.auth import (
    BRIDGE_INFO_NAME,
    WIRE_PROTOCOL,
    AuthError,
    BridgeInfo,
    HandshakeVerifier,
    generate_token,
    read_bridge_info,
    remove_bridge_info,
    write_bridge_info,
)
from vam_mcp.bundle import command_line
from vam_mcp.client import VamClient
from vam_mcp.configure import ENV_VAM_ROOT, bridge_cfg_path
from vam_mcp.hub import pump_events
from vam_mcp.hub_install import consent_read_opener
from vam_mcp.lease import (
    ENV_SESSION,
    Requester,
    conversation_id,
    identity_refusal,
    session_identity,
)
from vam_mcp.lease_gate import lease_gate_for
from vam_mcp.link import VamLink
from vam_mcp.net import close_vam_server, serve_vam
from vam_mcp.operator_config import ENV_SELF_PROVISION, load_self_provision
from vam_mcp.paths import hub_store_dir
from vam_mcp.plugin_discovery import PLUGIN_RESWEEP_SEC, PluginDiscovery
from vam_mcp.server import build_gated_server, initialization_options
from vam_mcp.transport import (
    PluginManifestRegistered,
    ProviderStalled,
    ProviderUnregistered,
    UpdateRequested,
    VamDisconnected,
    VamEvent,
    VamTransport,
)
from vam_mcp.trust_persistence import ENV_TRUST_FILE, resolve_trust_path
from vam_mcp.update_check import health_info, run_daily, update_news
from vam_mcp.update_controls import UpdateControls
from vam_mcp.vpb_adapter import sync_vpb_adapter
from vam_mcp.wire import UpdateNews

logger = logging.getLogger(__name__)

#: The loopback port the in-VaM plugin dials. Operator-configurable; matches the plugin default.
ENV_PORT = "VAM_MCP_PORT"
DEFAULT_PORT = 8760

#: The wire protocol version (defined once, in auth: net's default reads it too).
PROTOCOL_VERSION = WIRE_PROTOCOL

#: Shared secret the in-VaM plugin must present to connect. Set it in the plugin's BepInEx config
#: under [bridge] token. If unset, the hub GENERATES one per start and logs it.
ENV_TOKEN = "VAM_MCP_TOKEN"


#: Loopback host the hub records in bridge-info. The plugin dials this.
LOOPBACK = "127.0.0.1"


def vam_root_from_env(env: Mapping[str, str] | None = None) -> Path | None:
    """The VaM install root, when the operator (or `vam-mcp configure`) told us where it is.

    Absent is NORMAL, not an error: the hub runs perfectly well without knowing, it just cannot do
    the no-copy-paste provisioning.
    """
    from vam_mcp.configure import explicit_vam_root, looks_like_vam_root

    source = os.environ if env is None else env
    root = explicit_vam_root(source)
    if root is None:
        # Unset, or a host's placeholder for an unset setting (P3-3 review C1): the ordinary
        # self-provisioning path takes over.
        return None
    if not looks_like_vam_root(root):
        # Writing the token into a folder that is not VaM would skip self-provisioning and leave
        # VaM unable to connect while the log said "provisioned".
        logger.warning(
            "%s=%s does not look like a VaM install (no VaM.exe / VaM_Data); ignoring it",
            ENV_VAM_ROOT,
            root,
        )
        return None
    return root


def token_from_env(env: Mapping[str, str] | None = None) -> str:
    """The operator's configured link token, or "" when they have not set one."""
    source = os.environ if env is None else env
    return (source.get(ENV_TOKEN) or "").strip()


def port_from_env(env: Mapping[str, str] | None = None) -> int:
    """The configured listen port, falling back to the plugin's default."""
    source = os.environ if env is None else env
    raw = (source.get(ENV_PORT) or "").strip()
    if not raw:
        return DEFAULT_PORT
    try:
        port = int(raw)
    except ValueError:
        # LOUD, like every other operator input: a typo that silently listened on 8760 would look
        # like a working hub right up until the operator wondered why their port was ignored.
        raise ValueError(f"{ENV_PORT} must be an integer, got {raw!r}") from None
    if not 0 <= port <= 65535:  # 0 = an ephemeral port (tests); above 65535 nothing can listen
        raise ValueError(f"{ENV_PORT} must be a port number (0-65535), got {port}")
    return port


async def pump_connection(
    link: VamLink,
    client: VamTransport,
    *,
    on_attach: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Own one VaM connection: attach it, forward its events, detach when it ends.

    Runs for the connection's whole life, because `serve_vam` closes the client when the handler
    returns -- returning early would hang up on a perfectly good link.

    ``on_attach`` (G-012) runs as a TASK once the link is attached: it calls VaM, and a call's reply
    can only arrive while this pump is reading the connection, so awaiting it here would deadlock.
    It is CANCELLED when the connection ends, so a slow sync from a dead connection can never undo
    what the next connection's sync published.
    """
    link.attach(client)
    logger.info("VaM connected")
    hook_task: asyncio.Task[None] | None = None
    if on_attach is not None:

        async def _run_hook() -> None:
            try:
                await on_attach()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a failed sync must not end the connection
                logger.exception("on-attach hook failed")

        hook_task = asyncio.create_task(_run_hook())
    try:
        async for event in client.events():
            if isinstance(event, UpdateRequested):
                # 1.2 spec B3: a press in VaM goes to the update controls, never into the
                # registry's stream; the link hears it only from the attached connection.
                link.request_update(client, event)
                continue
            link.post_event(event)
    except Exception as exc:  # noqa: BLE001 - a dropped link must not kill the hub
        logger.warning("VaM event stream ended: %s", exc)
    finally:
        if hook_task is not None and not hook_task.done():
            hook_task.cancel()
        link.detach()
        logger.info("VaM disconnected")


async def pump_update_only(
    link: VamLink,
    client: VamTransport,
    *,
    hang_up: Callable[[], Awaitable[None]],
) -> None:
    """Own one update-only connection (1.2 spec C, D-094): a VaM whose plugin speaks another wire
    protocol and proved the token. It is NEVER attached: it becomes the link's one update-only
    session (replacing, and hanging up, an older one), hears the status heartbeat, and its
    `update_requested` presses go to the same update controls as the attached VaM's. Every other
    event is refused, said once, and reaches nothing: no provider, tool or plugin manifest from it
    ever reaches the registry. ``hang_up`` ends this connection when a newer one replaces it."""
    replaced = link.open_update_only(client, hang_up)
    if replaced is not None:
        try:
            await replaced()
        except Exception:  # noqa: BLE001 - the old one is gone either way
            logger.debug("could not hang up the replaced update-only VaM link", exc_info=True)
    refused_said = False
    try:
        async for event in client.events():
            if isinstance(event, UpdateRequested):
                link.request_update(client, event)  # the one thing it may do
                continue
            if isinstance(event, VamDisconnected):
                continue  # the transport's own end-of-link note, not something VaM sent
            if not refused_said:
                refused_said = True
                logger.warning(
                    "refusing a %s from an update-only VaM link: it may only ask for an update "
                    "(said once per connection)",
                    type(event).__name__,
                )
    except Exception as exc:  # noqa: BLE001 - a dropped link must not kill the hub
        logger.debug("update-only VaM link ended: %s", exc)
    finally:
        link.close_update_only(client)
        # DEBUG (Round 1): a 1.0-1.1 bridge opens and closes one every 30 s. The link itself is
        # said once per cause, by the listener (`net._note_update_only`).
        logger.debug("update-only VaM link closed")


#: Events that can change the trust store, so a persist is worth a disk write. A
#: `VamDisconnected` deliberately changes nothing (dropping the link says nothing about the
#: user's decision), so persisting on it would be pure churn.
TRUST_AFFECTING = (PluginManifestRegistered, ProviderUnregistered, ProviderStalled)

#: Phase 5 E-2: how often the hub checks the trust file for a human's CLI edit (one stat).
TRUST_WATCH_SEC = 2.0


def provisioning_warning(note: str) -> str:
    """The hub log's line when VaM cannot connect because provisioning did not happen. It names
    the configure command THIS install has (the release bundle has no `vam-mcp` command)."""
    configure = command_line("configure", "--vam-root", "<your VaM folder>")
    return (
        f"VaM cannot connect yet: automatic provisioning did not happen ({note}). Either set "
        f"{ENV_TOKEN} to a fixed value and put the same value in VaM's "
        f"BepInEx/config/vam.mcp.bridge.cfg under [bridge] token, or run `{configure}`."
    )


def registered_line(provider_id: str, digest: str, flagged: Sequence[str], subject: str) -> str:
    """The hub log's line for a plugin that registered, with the opt-in command this install has."""
    opt_in = command_line("trust", "opt-in", subject, "--hash", digest or "<hash>")
    flags = f"; FLAGGED tools: {', '.join(flagged)}" if flagged else ""
    return (
        f"plugin {provider_id!r} registered: content hash {digest or '(none)'}{flags}. "
        f"To enable: {opt_in}"
    )


@dataclass(frozen=True)
class RunningHub:
    """A hub that is up: listening for VaM, draining its events, ready to serve MCP sessions."""

    hub: HubApp
    #: The port ACTUALLY bound -- differs from the requested one when that was 0 (tests).
    vam_port: int
    #: Phase 5 E-1: the plugin-manifest sweeper (also run on attach and after plugin-changing ops).
    discovery: PluginDiscovery
    #: Spec 9b: the VaM link, so the session-serving layer can tell VaM how many AI sessions use it.
    link: VamLink


@contextlib.asynccontextmanager
async def running_hub(
    *,
    env: Mapping[str, str] | None = None,
    port: int | None = None,
    app: HubApp | None = None,
) -> AsyncIterator[RunningHub]:
    """Bring the hub up (VaM listener + event pump), yield it, and tear it ALL down on exit.

    Shared by the single-session stdio hub (`run_hub`) and the multi-session daemon
    (`shared_hub.run_daemon`, G-005): both need exactly this setup, and two copies of the token and
    provisioning logic would be two places for the auth tiers to drift apart.
    """
    link = VamLink()
    # Phase 5 E-2: the production hub ALWAYS has a trust file -- the operator's, else the default
    # beside its state -- so the CLI and the hub meet at one file. `build_hub` itself takes only an
    # explicit path, so no test that builds a hub can land on a real user's file.
    hub_env = dict(os.environ if env is None else env)
    hub_env.setdefault(ENV_TRUST_FILE, str(resolve_trust_path(hub_env)))
    hub = app if app is not None else build_hub(link, env=hub_env)
    listen_port = port if port is not None else port_from_env(env)

    # Phase 5 E-1: third-party plugin tools. Registrations travel through the LINK's event queue
    # (ordered after a pending disconnect) and are applied by the same pump as every other event.
    def set_routes(routes: dict[str, dict[str, dict[str, str]]]) -> None:
        hub.dispatcher.plugin_routes = routes

    discovery = PluginDiscovery(
        link,
        post=link.post_event,
        set_routes=set_routes,
        is_registered=hub.registry.has_provider,
    )
    hub.router.after_plugins_changed = discovery.sweep

    async def sync_adapters() -> None:
        # G-012: publish or withdraw the VPB tag adapter to match THIS VaM.
        await sync_vpb_adapter(link, hub.registry)
        # Phase 5 E-1: then sweep for third-party plugin manifests on THIS connection. FORCED: a
        # new connection re-posts every plugin, so none is lost to a disconnect still in the queue.
        await discovery.sweep(force=True)

    async def on_vam(client: VamTransport) -> None:
        await pump_connection(link, client, on_attach=sync_adapters)

    async def on_update_only(client: VamClient) -> None:
        # 1.2 spec C (D-094): a VaM on another protocol that proved the token. Never attached.
        await pump_update_only(link, client, hang_up=client.aclose)

    # AUTHENTICATE THE DIAL-IN. `HandshakeVerifier` existed since P1-07 and had NO production
    # caller, so the runtime ran in what `serve_vam` calls "the pre-auth dev window": ANY local
    # process could connect and impersonate VaM, answering the agent's tool calls with whatever it
    # liked. Loopback-only is not authentication -- it only means the attacker has to be local,
    # which is exactly the case that matters for a desktop app.
    # P1-07's ZERO-COPY-PASTE half. THREE tiers, each for a stated reason:
    #   1. an explicit VAM_MCP_TOKEN wins -- the operator pinned it deliberately;
    #   2. otherwise, if the VaM root is known, PROVISION: mint a fresh token per start and write
    #      it to `<root>/claude_mcp/bridge_info.json`, which the plugin reads. Nothing to paste,
    #      and the token rotates every run instead of living forever in a config file. That
    #      carrier is written for a PINNED token too whenever the root is known, carries the hub's
    #      pid, and goes when the hub stops (`_provision_token`): the plugin reads it FIRST, so a
    #      stale one would shadow every later token;
    #   3. otherwise generate it and SAY how to connect -- never the token itself (P0-12).
    token = token_from_env(env)
    generated = not token
    if generated:
        # ONE token for this run, minted now and written to disk only AFTER the bind below.
        token = generate_token()
    verifier = HandshakeVerifier(expected_token=token, expected_protocol=PROTOCOL_VERSION)
    # The link diagnosis compares the plugin's token with THIS one, generated or pinned.
    from vam_mcp.link_diagnosis import HUB_TOKEN

    HUB_TOKEN.value = token

    # BIND FIRST: the VaM port is the lock that decides which hub is THE hub (G-005). Two daemons
    # started together race for it, and the provisioning used to happen BEFORE this line -- so the
    # LOSER wrote its token into the install, failed to bind, and left VaM presenting a token the
    # winner refuses. Nothing is written to the install until the port is ours.
    def explain_refusal(payload: Mapping[str, object]) -> str:
        # G-030: name WHICH token a refused proof was made with, from the install this hub serves.
        # Resolved per refusal (as `_diagnose` does): the plugin redials every 30 s at most, and an
        # install named or found after start is then still the one looked at.
        # Install detection can stat a dozen drives, so it runs only when there is a FOREIGN proof
        # to explain -- never for a protocol/role refusal or a payload without a proof.
        from vam_mcp.configure import resolve_vam_root
        from vam_mcp.link_diagnosis import explain_refused_proof, has_usable_proof, proves_token

        if not has_usable_proof(payload) or proves_token(payload, token):
            return ""
        return explain_refused_proof(payload, hub_token=token, vam_root=resolve_vam_root(env).root)

    try:
        server = await serve_vam(
            on_vam,
            port=listen_port,
            verifier=verifier,
            protocol=PROTOCOL_VERSION,
            explain_refusal=explain_refusal,
            update_only=on_update_only,
        )
    except BaseException:
        # The hub lost the port. Its op-queue worker is already running and nothing else will end
        # it: dropped while pending, asyncio logs an ERROR when the collector finds it (CI 3.11,
        # 2026-12-01), once per bind attempt.
        await _close_hub(hub)
        raise
    logger.info("VaM MCP hub listening on 127.0.0.1:%d", listen_port)

    # Everything after the bind is inside this `try` (G-053 a): a raise in provisioning or in
    # attach_coordination used to leave the listener serving and the queue worker running.
    provision: Provisioning | None = None
    tasks: list[asyncio.Task[None]] = []
    try:
        provision = _provision_token(env, token, listen_port, generated=generated)
        provisioned, self_provisioned = provision.carrier, provision.cfg
        self_provision_note = provision.note
        if provisioned is not None:
            logger.info(
                "link token provisioned to %s -- the plugin reads it from there, so there is "
                "nothing to copy by hand. %s",
                provisioned,
                "It is fresh for this run." if generated else "It is the pinned token.",
            )
        if self_provisioned is not None:
            logger.info(
                "link token written to %s -- start VaM and it will connect. Nothing to copy, and "
                "no command to run. Set %s to a fixed value so it survives restarts, or %s=false "
                "to stop the hub writing there.",
                self_provisioned,
                ENV_TOKEN,
                ENV_SELF_PROVISION,
            )
        if provisioned is None and self_provisioned is None and generated:
            # SAY WHY, not just what. "Here is a token, go paste it" with no explanation is how
            # someone concludes the tool is broken; the reason self-provisioning did not happen is
            # usually the actionable part (two VaM installs found, nothing found, config
            # unwritable). P0-12 (audit 04 M2): the token itself is NEVER logged (SPEC section 6).
            # Logs travel into bug reports and chats. A per-run token nobody can see cannot be
            # pasted either, so point at the two routes that work: a fixed token, or `configure`
            # writing it for them.
            logger.warning("%s", provisioning_warning(self_provision_note or "no reason recorded"))

        # G-070: VaM's link dropping (it exited, or is exiting) wakes the plugin-update applier, so
        # a staged update goes in at once rather than up to a minute later.
        vam_left = asyncio.Event()

        # DRAIN THE LINK. Without this the hub listens, accepts a connection and funnels events into
        # the queue that nobody reads -- so the registry never learns a provider exists and no
        # plugin tool is ever published. `pump_events` was exported and tested but had NO production
        # caller.
        def after(event: VamEvent) -> None:
            if isinstance(event, VamDisconnected):
                vam_left.set()
            # P4-04's last clause: persist on every trust-affecting mutation. Isolated by
            # pump_events, so a read-only trust file costs one save, not the whole event stream.
            if isinstance(event, PluginManifestRegistered):
                # A grant is bound to a hash the hub derives (P4-10), so nobody can compute it from
                # a file on disk. `vam-mcp trust pending` (Phase 5 E-2) is the human's route to it
                # now; the log keeps saying it too, naming the SUBJECT a grant is keyed to (the
                # package).
                resolver = hub.dispatcher.provider_content_hash
                digest = resolver(event.provider_id) if resolver is not None else ""
                subject = hub.registry.subject_of(event.provider_id)
                logger.info(
                    "%s", registered_line(event.provider_id, digest, event.quarantined, subject)
                )
            if isinstance(event, TRUST_AFFECTING):
                hub.persist_trust()
                hub.write_pending()  # what `vam-mcp trust pending` shows a human

        tasks.append(
            asyncio.create_task(pump_events(link, hub.registry, hub.trust, on_applied=after))
        )

        async def watch_trust() -> None:
            # A human's CLI grant lands in the FILE; picking it up here makes it live within seconds
            # and, through `on_change`, tells connected clients their tool list changed.
            while True:
                await asyncio.sleep(TRUST_WATCH_SEC)
                try:
                    hub.refresh_trust()
                except Exception:  # noqa: BLE001 - a bad sync must not end the watcher
                    logger.exception("trust file refresh failed")

        tasks.append(asyncio.create_task(watch_trust()))
        # Found live 2026-11-13: attach + our own tools are not the only ways a scene changes. A
        # scene loaded at launch, from VaM's menu, or a plugin added in VaM's UI was never found.
        tasks.append(
            asyncio.create_task(
                discovery.run_periodic(PLUGIN_RESWEEP_SEC, connected=lambda: link.connected)
            )
        )
        # Update-channel spec 7.1: the daily release check. It waits a minute before its first
        # request, runs that request in a worker thread, and makes none at all while the release
        # source is "none", the switch is off or this is a source checkout. Two hubs on one state
        # folder share it.
        # 1.2 spec A2: each of its answers wakes the auto-update pass (below).
        auto_wake = asyncio.Event()
        tasks.append(asyncio.create_task(run_daily(hub_env, on_answer=auto_wake.set)))
        # ... and what it found, in vam_health: file reads only, never the network. The VaM
        # install is the one resolved once at start, for the write scope (None: none known), so
        # a health call never searches the drives again (G-067). `plugin_running` is the bridge's
        # marker only while that bridge is attached or a VaM from this install runs (G-069).
        scope = hub.dispatcher.write_scope
        known_root = scope.vam_root if scope is not None else None

        # D-091: whether a restart into another attach protocol waits for the AI apps, as
        # the shared hub's daemon says (it sets `router.restart_pending`; unset: none waits).
        def restart_pending() -> bool:
            pending = hub.router.restart_pending
            return pending is not None and pending()

        # G8 (D-098): whether the daemon took a restart request, so a switched hub's
        # `update.how` says it restarts by itself once idle (unset: none was asked).
        def restart_asked() -> bool:
            asked = hub.router.restart_asked
            return asked is not None and asked()

        hub.router.update_info = functools.partial(
            health_info,
            hub_env,
            vam_root=known_root,
            attached=lambda: link.connected,
            restart_pending=restart_pending,
            restart_asked=restart_asked,
        )

        # P6-09: the VaM lease, located beside the SAME install the write scope resolved (or at
        # an explicit VAM_MCP_LEASE_FILE). Attached here, in the production entry point, rather
        # than in `build_hub` -- so no unit test that assembles a hub can ever touch a real lease
        # file. `attach_coordination` itself is tested directly, and the live runs prove the call
        # (vam_lease status shows the shared lease file).
        attach_coordination(hub, env)
        # Update-channel spec 7.3: `vam_mcp_update`, on this hub's own bundle and VaM install, with
        # a restart request to the shared hub on this port once the hub half is switched.
        gate = hub.router.lease
        hub.router.update_runner = update_apply.hub_runner(
            hub_env,
            vam_root=known_root,
            lease_file=gate.path if gate is not None else None,
            port=listen_port,
        )

        # G-031 (D-079): `vam_hub_resources` reads hub.virtamate.com, consent cookie included. Here,
        # in the production entry point only, so no hub a test assembles reaches the network.
        hub.router.hub_reader = consent_read_opener()

        # Update-channel spec 7.2: a staged plugin update is installed by the hub itself, at start
        # and then every minute, whenever VaM is closed and the lease is free (one file check
        # otherwise). Each pass also tells VaM what is behind (spec 7.4.2), on the heartbeat it
        # already gets. After attach_coordination: it needs the lease file.
        async def tell_vam(root: Path) -> None:
            await link.update_news_from(lambda: update_news(hub_env, vam_root=root))
            auto_wake.set()  # each applier tick is an auto-update pass too (1.2 spec A3)

        # Review I3: a VaM that connects is told the news as it is now, never the cached value
        # (up to a minute old: "install 0.0.2" said to the 0.0.2 bridge that just loaded).
        async def news_now() -> UpdateNews | None:
            where = _update_target(hub)
            if where is None:
                return None
            return await asyncio.to_thread(update_news, hub_env, vam_root=where[0])

        link.set_news_source(news_now)
        tasks.append(
            asyncio.create_task(
                plugin_update.run_applier(
                    functools.partial(_update_target, hub),
                    after=tell_vam,
                    env=hub_env,
                    wake=vam_left,
                )
            )
        )
        # 1.2 spec A (plan Task 4): auto-update, on by default (D-095). A minute after start,
        # after each answer of the daily check and on each applier tick, it applies the cached
        # release to this hub's own bundle unless the owner turned it off (re-read live each
        # pass); never a GitHub request of its own, once per version, a failure waits a day. As the
        # hub itself on the lease (`plugin_update.hub_requester`), like the applier.
        update_lease = gate.path if gate is not None else None

        def auto_install() -> update_apply.Install:
            return update_apply.hub_install(
                hub_env,
                vam_root=known_root,
                lease_file=update_lease,
                port=listen_port,
                requester=plugin_update.hub_requester(),
            )

        tasks.append(
            asyncio.create_task(
                auto_update.run_auto_update(
                    hub_env,
                    install_factory=auto_install,
                    world_now=lambda install: auto_update.world_of(
                        install, ai_sessions=link.ai_sessions
                    ),
                    sessions_now=lambda: link.ai_sessions,
                    wake=auto_wake,
                )
            )
        )
        # 1.2 spec B2/B3: the update controls in VaM. Every heartbeat now offers them, with the
        # switches as this hub applies them; a press from the attached VaM checks, applies (the
        # `vam_mcp_update` runner above, as the hub on the lease) or sets a switch in config.toml,
        # and the answer rides on the next heartbeat. A switch saved wakes the auto-update pass.
        controls = UpdateControls(
            hub_env,
            vam_root=known_root,
            report=link.set_update_result,
            run_update=hub.router.update_runner,
            on_saved=auto_wake.set,
            # A press on a switched hub asks the shared hub on this port to restart (D-092).
            restart=update_apply.press_restart(
                hub_env, listen_port, detached_pending=restart_pending
            ),
        )
        link.enable_update_controls(controls.switches, controls.request)
        sockets = getattr(server, "sockets", None) or ()
        bound = sockets[0].getsockname()[1] if sockets else listen_port
        yield RunningHub(hub=hub, vam_port=int(bound), discovery=discovery, link=link)
    finally:
        # Always, including on an exception: see the module docstring on leaked listeners.
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        # Hangs up VaM too, and bounded: an unbounded wait_closed() here wedged a live hub forever.
        await close_vam_server(server)
        # The carrier is PER-RUN: one left behind would shadow the next hub's token.
        # `_retire_own_carrier` itself is tested directly.
        if provision is not None and provision.carrier is not None:
            _retire_own_carrier(provision.carrier, token)
        await _close_hub(hub)
        logger.info("VaM MCP hub stopped")


async def _close_hub(hub: HubApp) -> None:
    """End what `build_hub` started: the op-queue worker and any pending tool-list notice."""
    with contextlib.suppress(Exception):
        await hub.queue.aclose()
    with contextlib.suppress(Exception):
        await hub.notifier.aclose()  # P0-4 review M5: a pending notice, cancelled not leaked


@dataclass(frozen=True)
class Provisioning:
    """What the hub did to hand this run's token to the plugin."""

    carrier: Path | None  # <root>/claude_mcp/bridge_info.json, written for this run
    cfg: Path | None  # VaM's BepInEx config, written by self-provisioning
    note: str  # why something did not happen, for the log


def _provision_token(
    env: Mapping[str, str] | None, token: str, port: int, *, generated: bool
) -> Provisioning:
    """Hand this run's token to the plugin, and make sure no STALE carrier shadows it.

    The plugin reads <root>/claude_mcp/bridge_info.json BEFORE its BepInEx config (HandshakeToken),
    so a carrier left by another run wins over every later token (live, 2026-11-19: VaM presented a
    stale carrier's token and every handshake was refused). So:
      * the install is KNOWN -- named by VAM_MCP_VAM_ROOT, or found by self-provisioning (written
        or not) -- the carrier is written with this run's token, generated or pinned, and this
        hub's pid; the hub removes it again when it stops (`_retire_own_carrier`);
      * a PINNED token with no root named writes no token anywhere (it is the operator's), but a
        carrier holding ANOTHER token in the install detection finds is removed when
        self-provisioning is on (the switch that lets the hub touch the game folder), and named in
        a warning when it is off -- the documented "pin a token" route would otherwise fail;
      * a carrier write that fails removes the stale carrier (or names it), so the config wins;
        with a NAMED root and a generated token, the token then goes to the config, as before.
    """
    from vam_mcp import configure

    note = ""
    cfg: Path | None = None
    switch_on = load_self_provision(env)
    named = vam_root_from_env(env)
    root = named
    if root is None and not generated:
        found = configure.resolve_vam_root(env).root
        if found is not None:
            _retire_stale_carrier(found, token, may_remove=switch_on)
        return Provisioning(None, None, note)
    if root is None:
        if switch_on:
            result = configure.self_provision(token, port=port)
            note = result.reason
            if result.wrote and result.vam_root is not None:
                cfg = bridge_cfg_path(result.vam_root)
            root = result.vam_root  # the install it found, written or not
        else:
            note = f"disabled by {ENV_SELF_PROVISION}"
    if root is None:
        return Provisioning(None, cfg, note)
    store = hub_store_dir(root)
    try:
        write_bridge_info(
            store,
            BridgeInfo(
                host=LOOPBACK, port=port, token=token, protocol=PROTOCOL_VERSION, pid=os.getpid()
            ),
        )
    except (OSError, AuthError) as exc:
        # SOFT-FAIL, LOUDLY -- and never leave a stale carrier to shadow what the plugin reads.
        why = f"could not write {store / BRIDGE_INFO_NAME}: {exc}"
        logger.warning("%s; the hub falls back to the unprovisioned path", why)
        _retire_stale_carrier(root, token, may_remove=True)
        if generated and named is not None and cfg is None and switch_on:
            result = configure.self_provision(token, port=port, candidates=(root,))
            if result.wrote:
                cfg = bridge_cfg_path(root)
        return Provisioning(None, cfg, why + (f"; {note}" if note else ""))
    return Provisioning(store / BRIDGE_INFO_NAME, cfg, note)


def _retire_stale_carrier(root: Path, token: str, *, may_remove: bool) -> None:
    """Remove (or name) a carrier in `root` that holds another token and that no LIVE other hub
    owns: it can only make the plugin present the wrong token. Never raises."""
    from vam_mcp.procs import pid_alive

    store = hub_store_dir(root)
    path = store / BRIDGE_INFO_NAME
    if not path.exists():
        return
    try:
        info = read_bridge_info(store)
    except AuthError:
        info = None  # unreadable: it cannot help the plugin either
    if info is not None and info.token == token:
        return
    if (
        info is not None
        and info.pid is not None
        and info.pid != os.getpid()
        and pid_alive(info.pid)
    ):
        logger.warning(
            "%s holds another hub's token (pid %d, still running); VaM will present that one "
            "until that hub stops",
            path,
            info.pid,
        )
        return
    if may_remove:
        try:
            remove_bridge_info(store)
        except OSError as exc:
            logger.warning(
                "%s holds a stale token that VaM will present (and be refused); it could not be "
                "removed (%s): delete it",
                path,
                exc,
            )
        else:
            logger.info("removed %s: it held a stale token the plugin would have presented", path)
        return
    logger.warning(
        "%s holds a stale token that VaM will present (and be refused); %s is off, so the hub did "
        "not remove it: delete it",
        path,
        ENV_SELF_PROVISION,
    )


def _retire_own_carrier(path: Path, token: str) -> None:
    """At hub exit: remove the carrier THIS hub wrote, if it still holds this run's token -- the
    carrier is per-run, and one left behind would shadow the next hub's token. Never raises."""
    try:
        info = read_bridge_info(path.parent)
    except AuthError:
        return
    if info.token != token or info.pid != os.getpid():
        return
    with contextlib.suppress(OSError):
        remove_bridge_info(path.parent)


class IdentityRefused(RuntimeError):
    """The stdio hub's own session identity is one no agent may act as (D4). Raised before
    anything starts; the message is the readable reason."""


async def run_hub(
    *,
    env: Mapping[str, str] | None = None,
    port: int | None = None,
    app: HubApp | None = None,
) -> None:
    """Start the listener and serve ONE MCP session over stdio until the client closes stdin.

    The in-process, single-session shape. `python -m vam_mcp` no longer runs this -- it runs the
    proxy, which attaches to the shared daemon (G-005) -- but it remains the smallest complete hub
    and is what the runtime's own tests drive.

    Raises :class:`IdentityRefused` before anything starts when this process's identity is one no
    agent may act as -- the same check the shared hub's attach makes (D4).
    """
    # One session, so one identity: this process's Claude session, as vamctl would see it.
    session, pid = session_identity(env)
    refused = identity_refusal(session, pid)
    if refused is not None:
        raise IdentityRefused(
            f"vam-mcp hub stdio: this session's identity is refused: {refused} (its id comes "
            f"from {ENV_SESSION} when that is set)"
        )
    async with running_hub(env=env, port=port, app=app) as running:
        if running.hub.router.lease is not None:
            running.hub.router.lease.bind(
                "agent",
                Requester(session, pid, via="vam-mcp", conversation=conversation_id(env)),
            )
        # Review M6: the stdio hub resumes a monitored run from the lease at start too, as the
        # shared hub does; it has no idle tracker, so there is nothing to hold.
        try:
            running.hub.router.attach_monitor(lambda: lambda: None)
        except Exception:  # noqa: BLE001 - the hub must start even if the monitor cannot
            logger.exception("could not start the VaM monitor; launches still work, unmonitored")
        list_changed = running.hub.notifier.attach()  # P0-4
        mcp = build_gated_server(running.hub.router, list_changed=list_changed)
        running.link.set_ai_sessions(1)  # spec 9b: this process IS the one AI session
        try:
            async with stdio_server() as (read_stream, write_stream):
                await mcp.run(read_stream, write_stream, initialization_options(mcp))
        finally:
            running.link.set_ai_sessions(0)
            running.hub.notifier.detach(list_changed)
            await running.hub.router.detach_monitor()


def main(argv: Sequence[str] | None = None) -> int:
    """Console entry point. Logs to STDERR -- stdout is the MCP transport and must stay clean.

    With NO arguments it SERVES, because that is how an MCP client launches it. Arguments select a
    human-only subcommand instead (P4-07); those never run inside the served process, which is what
    keeps the trust switch out of the agent's reach.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    # D-049: the config file joins the environment before anything reads a setting, so every loader
    # and the hub daemon this process may spawn see the same values; with them goes
    # VAM_MCP_FILE_KEYS, naming the keys the file supplied, so that daemon can re-read the update
    # switches from the file while an environment variable still wins (spec F1). A bad file stops
    # the hub and every command except the ways OUT -- `doctor` (which reports it), `hub stop`,
    # `uninstall` and help/version -- which warn and run, because a broken setup is when people
    # need them.
    from vam_mcp.config_file import ConfigFileError, apply_config_file

    try:
        apply_config_file()
    except ConfigFileError as exc:
        print(f"VaM MCP: {exc}", file=sys.stderr)
        way_out = args[:1] in (
            ["doctor"],
            ["uninstall"],
            ["--help"],
            ["-h"],
            ["--version"],
        ) or args[:2] == ["hub", "stop"]
        if not way_out:
            return 2
    if args:
        from vam_mcp.cli import run_cli

        return run_cli(args)

    # G-005: attach to the ONE shared hub (starting it if none is running) rather than binding the
    # VaM port here. `vam-mcp hub stdio` keeps the old in-process shape for a client that needs it.
    from vam_mcp.shared_hub import run_proxy

    try:
        return run_proxy()
    except KeyboardInterrupt:
        return 130


def _update_target(hub: HubApp) -> tuple[Path, Path] | None:
    """(VaM root, lease file) for the plugin update: the install the write scope resolved and the
    lease beside it (or VAM_MCP_LEASE_FILE); None while the hub knows no install."""
    scope = hub.dispatcher.write_scope
    gate = hub.router.lease
    if scope is None or gate is None or gate.path is None:
        return None
    return scope.vam_root, gate.path


def attach_coordination(hub: HubApp, env: Mapping[str, str] | None) -> None:
    """Attach the VaM lease (P6-09), from the configured lease file.

    In the production entry point rather than in `build_hub`, so no unit test that assembles a hub
    can ever touch a real lease file.
    """
    gate = lease_gate_for(env if env is not None else os.environ, hub.dispatcher.write_scope)
    hub.router.lease = gate
