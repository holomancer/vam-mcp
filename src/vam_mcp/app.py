# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-05: the COMPOSITION ROOT -- the one place the hub's parts become an application.

WHY THIS EXISTS, and it is a gap rather than a refactor. Every piece of this hub was built and
tested, and nothing in ``src/`` ever assembled them: no module constructed a ``CoreDispatcher``, a
``HubRouter`` or a ``TrustStore``, nothing called ``build_gated_server``, and there was no
``__main__``. Only tests wired the parts together, each in its own way. Three consequences were
already showing up as separate "bugs":

  * P4-03 could persist trust but had nobody to persist it FOR -- the store had no owner;
  * ``trust.opt_in`` and ``note_quarantined`` have no production caller either, so the plugin
    trust gate is fully tested logic that no running code path exercises;
  * P4-01's acceptance ("a clean machine reaches first-tool-call") silently presumed a startable
    server.

Assembling the parts in ONE audited place is what turns those from three mysteries into one fact.

WHAT THIS DELIBERATELY IS NOT. It is assembly, not a runtime: no sockets, no stdio loop, no event
loop of its own. That separation is the point -- assembly can then be tested exactly as production
builds it, instead of each test inventing a slightly different hub whose differences are invisible
until one of them is the wrong one. The process entry point (listen for the VaM plugin, serve MCP
over stdio) is P4-06 and builds ON this.

THE TRUST STORE IS CONSTRUCTED HERE, ONCE, and loaded from the operator's configured path. That is
the missing owner P4-04 named: with it, an opt-in made yesterday is honoured today, which is the
whole point of P4-03. The failure direction is inherited deliberately -- a MISSING trust file is a
normal first run, a CORRUPT one raises and refuses to start. Starting with an empty store after a
corrupt read would look exactly like a first run to the user, who would then re-approve everything;
that is the habit the persistence work exists to prevent, and it would equally hide tampering.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.list_changed import ToolListNotifier
from vam_mcp.models import ProviderKind, ToolDefinition, namespace_prefix
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.operator_config import build_policy
from vam_mcp.paths import WriteScope
from vam_mcp.plugin_trust import PluginTrust
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry

if TYPE_CHECKING:  # runtime import is deferred inside _diagnose (see its docstring)
    from vam_mcp.link_diagnosis import LinkDiagnosis
from vam_mcp.router import HubRouter
from vam_mcp.transport import VamTransport
from vam_mcp.trust import (
    TrustStore,
    declarations_content_hash,
    legacy_grant_hash,
    tool_digests,
)
from vam_mcp.trust_persistence import (
    TrustLockBusy,
    TrustPersistenceError,
    load_trust,
    save_trust,
    trust_file_lock,
    trust_path_from_env,
    write_pending,
)

logger = logging.getLogger(__name__)

#: Budget for the scene-hash read. Short on purpose: it runs twice per irreversible op (preview and
#: commit) and `list_atoms` is a cheap synchronous bridge read, so a slow answer means the link is
#: unhealthy -- in which case failing to a hash that cannot match beats making the caller wait.
SCENE_HASH_TIMEOUT_SEC = 15.0


def _unreadable_scene_hash() -> str:
    """A scene hash for "I could not read the scene" -- UNIQUE per call, deliberately.

    A fixed sentinel would compare EQUAL to itself, so a preview and a commit both taken while the
    link was down would agree and the token would redeem -- the hub concluding "the scene did not
    change" from two failures to look at it. Freshness per call makes the only honest outcome the
    one that happens: an unreadable scene can never satisfy the TOCTOU check.

    The prefix keeps it recognisable in a log and unmistakable for a sha256 digest.
    """
    return "unreadable-scene:" + uuid.uuid4().hex


def _detect_write_scope(env: Mapping[str, str] | None) -> WriteScope | None:
    """The P1-09 write scope for path-bearing tools, or None when the VaM root cannot be resolved.

    THE SECOND HALF OF THE SAME BUG the commit-token store was. `write_scope` is Optional on the
    dispatcher and `build_hub` never set it, so on a real hub EVERY path-bearing tool answered
    "no write scope configured; a path-bearing tool is refused unscoped" -- screenshot, save_scene,
    overwrite_scene, and apply_preset whenever a path was supplied. It was not in the bug report
    because the reporter only reached load_scene; the wiring test found it.

    RETURNING None IS STILL A REAL OUTCOME and the refusal downstream is correct: an unconfigured
    guard must never mean no guard. What was wrong was never even TRYING to configure it.

    Resolution reuses `configure`'s own detector, so the hub scopes writes to the same install
    `configure` would provision and `_diagnose` reports on -- three answers from one function
    instead of three chances to disagree. It refuses rather than guessing when two installs are
    present, which is why the return is Optional at all.
    """
    from vam_mcp.configure import resolve_vam_root

    root = resolve_vam_root(env).root
    return WriteScope(vam_root=root) if root is not None else None


def _diagnose(connected: bool, env: Mapping[str, str] | None) -> LinkDiagnosis:
    """P4-14: explain a DOWN link from the install on disk.

    The imports are INSIDE the function because `vam_mcp.runtime` imports this module, so pulling
    `token_from_env` in at module scope is a cycle (it was, and every app test failed to collect).
    They are only needed when a link is actually down, so deferring costs nothing on the healthy
    path -- and `configure` is a heavy module to import for a hub that never needs it.
    """
    from vam_mcp.configure import resolve_vam_root
    from vam_mcp.link_diagnosis import HUB_TOKEN, REFUSALS, diagnose_link
    from vam_mcp.runtime import PROTOCOL_VERSION, token_from_env

    return diagnose_link(
        connected=connected,
        # WHAT THIS HUB ACTUALLY DID, ahead of everything it can only infer from disk.
        last_refusal=REFUSALS.last,
        hub_protocol=PROTOCOL_VERSION,
        # Resolved PER CALL, not captured at startup: a user who installs the plugin while the hub
        # is
        # already running gets the new answer without restarting it.
        vam_root=resolve_vam_root(env).root,
        # The operator's pinned token, else the one this hub minted at start (Task 13 review:
        # the environment alone left a generated token unseen).
        hub_token=token_from_env(env) or HUB_TOKEN.value,
    )


@dataclass
class HubApp:
    """The assembled hub: the parts, plus the one place that knows how they fit together."""

    registry: ProviderRegistry
    trust: TrustStore
    queue: SerialOpQueue
    dispatcher: CoreDispatcher
    router: HubRouter
    #: P0-4: tells connected clients their tool list changed. Each served connection attaches
    #: (``notifier.attach()``) and passes the attachment to ``build_gated_server``. REQUIRED, not
    #: defaulted: a notifier built here would be wired to no change source and deliver nothing,
    #: silently (review M3). ``build_hub`` builds the one that is wired.
    notifier: ToolListNotifier
    #: Where trust is persisted, or None when the operator configured no path (in-memory only).
    trust_path: str | None = None
    #: The trust file's (mtime_ns, size) when this hub last read or wrote it (Phase 5 E-2). Size
    #: too: a write inside the same mtime tick (FAT, network shares) must still be seen.
    trust_signature: tuple[int, int] | None = None

    # --- the trust FILE as a live human channel (Phase 5 E-2, audit 06 C2.3-5) ------------------
    #
    # The human grants through the CLI, a separate process editing the file. So every sync
    # MERGES: the file's grants, with exactly the grants and revocations THIS hub made since its
    # last sync applied over them (in production that is a stall's purge), plus this hub's latest
    # injection flags. Before, the hub rewrote the whole file from the copy it loaded at startup,
    # silently undoing a CLI grant made while it ran, and an opt-in needed a hub restart.

    def persist_trust(self) -> bool:
        """Merge with the file and write it back; ``False`` when no path is configured."""
        # Reconcile first, while the provider that proves a re-key runs: if the file is busy, the
        # result waits as bookkeeping, applied at the next sync whose file still holds its grant.
        self.reconcile_grants()
        return self._sync_trust(save=True)

    def refresh_trust(self) -> bool:
        """Re-read the file if it changed (a human's CLI edit); ``True`` when a sync happened.

        Cheap when nothing changed -- one stat. Called by the runtime's watcher every couple of
        seconds, so a CLI grant takes effect live and clients are told.
        """
        self.reconcile_grants()
        if self.trust_path is None:
            return False
        if self._file_signature() == self.trust_signature and not self.trust.has_unsynced_changes:
            return False
        synced = self._sync_trust(save=self.trust.has_unsynced_changes)
        if synced and self.trust.has_unsynced_changes:
            # The file just brought a grant that reconciling re-keyed or described: write it now.
            self._sync_trust(save=True)
        return synced

    def reconcile_grants(self) -> bool:
        """Bring each grant in line with the plugins running now (D-082); True if any changed.

        - A grant stored under D-042's version-bound hash (``legacy_grant_hash``) is re-keyed to the
          surface hash, when it is EXACTLY that hash for a running provider's version and surface:
          proof the person approved this surface, which the new rule covers at any version. A grant
          for a version no longer running cannot be proven and stays as it is (still pending).
        - A grant at a running provider's surface with no (or another) tool record gets the record,
          so a CLI grant can later say what changed.
        Kept as bookkeeping for the next file sync, which applies each only while the file still
        holds the grant it came from (review I1). Cheap: one pass over providers.
        """
        resolver = self.dispatcher.provider_content_hash
        if resolver is None:
            return False
        changed = False
        for pid in self.registry.provider_ids():
            if self.registry.provider_kind(pid) is not ProviderKind.PLUGIN:
                continue
            surface = resolver(pid)
            if not surface:
                continue
            subject = self.registry.subject_of(pid)
            tools = tool_digests(local_tools(self.registry, pid))
            legacy = legacy_grant_hash(self.registry.version_of(pid), surface)
            if legacy != surface and self.trust.rekey(subject, legacy, surface, tools):
                logger.info("re-keyed the grant for %s to its declared tools (D-082)", subject)
                changed = True
            elif self.trust.record_tools(subject, surface, tools):
                changed = True
        return changed

    def write_pending(self) -> None:
        """List discovered, un-granted plugins beside the trust file (`vam-mcp trust pending`)."""
        if self.trust_path is None:
            return
        # Without the tools' own text: no reader needs it, and it is the plugin's (spec 3b). Nor
        # their digests (D-082): only the hub's approval path records those.
        entries = [
            {k: v for k, v in e.items() if k not in ("texts", "toolDigests")}
            for e in self.plugin_trust().pending_entries()
        ]
        try:
            write_pending(self.trust_path, entries)
        except OSError:
            logger.warning("could not write the pending-plugins list beside %s", self.trust_path)

    def plugin_trust(self) -> PluginTrust:
        """The approval service behind `vam_trust_list` / `vam_trust_plugin` (and the file above).

        An approval made through a tool is saved straight away (merged with the file the CLI also
        edits), and the pending list is rewritten, so every session and the CLI agree at once."""

        def persist() -> bool:
            saved = self.persist_trust()
            self.write_pending()
            return saved

        return PluginTrust(
            registry=self.registry,
            trust=self.trust,
            content_hash=self.dispatcher.provider_content_hash,
            persist=persist,
            # Looked up per call, so the CLI's latest file is read before acting (review I4).
            refresh=lambda: self.refresh_trust(),
        )

    def _file_signature(self) -> tuple[int, int] | None:
        return _signature(Path(self.trust_path)) if self.trust_path else None

    def _sync_trust(self, *, save: bool) -> bool:
        if self.trust_path is None:
            return False
        if not save:
            return self._merge_with_file(save=False)
        try:
            # Held across load AND save, so the human's CLI cannot write in between (review I5).
            with trust_file_lock(self.trust_path, timeout=HUB_TRUST_LOCK_SEC):
                return self._merge_with_file(save=True)
        except TrustLockBusy:
            logger.info("trust file busy (a human is editing it); this hub's changes stay queued")
            return False

    def _merge_with_file(self, *, save: bool) -> bool:
        assert self.trust_path is not None
        try:
            on_disk = load_trust(self.trust_path)
        except TrustPersistenceError as exc:
            # A half-written or hand-broken file: keep what we have, and do NOT overwrite it -- the
            # human may be mid-edit. This hub's changes stay queued for the next good sync.
            logger.warning("trust file unreadable, keeping current grants: %s", exc)
            return False
        before = self.trust.snapshot()
        # PEEK, not take: the journal is handed over only once the file holds it (review I2). Taken
        # first, a failed save lost a stall's revocation and the next reload resurrected the grant.
        granted, revoked = self.trust.peek_changes()
        disk = on_disk.snapshot()
        opted = {s: h for s, h in disk["optedIn"].items() if s not in revoked}
        opted.update(granted)
        # D-082: a grant's tool record travels with it -- the file's for a grant it holds, ours
        # for a grant this hub made (restore drops a record whose grant is gone).
        records = {s: t for s, t in disk["approvedTools"].items() if s not in granted}
        records.update({s: t for s, t in before["approvedTools"].items() if s in granted})
        # Re-keys and records this hub derived: each only while the file still holds the grant it
        # was derived from. A CLI revoke or re-grant meanwhile wins (review I1).
        for s, (derived_from, now, tools) in self.trust.peek_reconciled().items():
            if opted.get(s) == derived_from:
                opted[s] = now
                records[s] = tools
        self.trust.restore(
            {
                "optedIn": opted,
                "quarantined": {**disk["quarantined"], **before["quarantined"]},
                "approvedTools": records,
            }
        )
        # What could not apply is stale; what did is in memory now. Then a grant the file brought
        # in may be an old version-bound one, or a CLI grant with no tool record: reconcile BEFORE
        # deciding whether to write, so the file gets the result.
        self.trust.clear_reconciled()
        # Muted: a re-key here is part of this merge, which tells clients once below (review M4).
        notify, self.trust.on_change = self.trust.on_change, None
        try:
            self.reconcile_grants()
        finally:
            self.trust.on_change = notify
        merged = self.trust.snapshot()
        if save and merged != disk:
            # Written only when it differs: a no-op rewrite on every registration event widened
            # every race with the CLI for nothing (review I5).
            try:
                save_trust(self.trust, self.trust_path)
            except OSError as exc:
                logger.warning("could not save the trust file (%s); changes stay queued", exc)
                return False
        self.trust.take_changes()
        if save:
            # Written. A read-only sync keeps what it reconciled, for refresh_trust to write.
            self.trust.clear_reconciled()
        self.trust_signature = self._file_signature()
        if merged["optedIn"] != before["optedIn"] and self.trust.on_change is not None:
            self.trust.on_change()  # restore() is silent; clients must hear a grant change
        return True


#: How long the hub waits for the trust file's lock before leaving its changes queued for later.
HUB_TRUST_LOCK_SEC = 0.5


def local_tools(registry: ProviderRegistry, provider_id: str) -> list[ToolDefinition]:
    """A provider's tools under their LOCAL names: what its grant hash and tool record cover."""
    kind = registry.provider_kind(provider_id) or ProviderKind.PLUGIN
    prefix = namespace_prefix(kind, provider_id)
    return [
        replace(t, name=t.name.removeprefix(prefix))
        for t in registry.list_tools()
        if t.provider_id == provider_id
    ]


def _signature(path: Path | None) -> tuple[int, int] | None:
    try:
        if path is None:
            return None
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def build_hub(
    transport: VamTransport,
    *,
    env: Mapping[str, str] | None = None,
    now: Callable[[], float] | None = None,
    policy: PolicyEngine | None = None,
    plugin_routes: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None,
    provider_content_hash: Callable[[str], str] | None = None,
    #: Injectable so a test can drive STALE_SCENE deterministically. Production leaves it None and
    #: gets the list_atoms-derived resolver below -- which is the point: the default must be a real
    #: working resolver, not None, or every irreversible op is dead on arrival.
    scene_hash: Callable[[], Awaitable[str]] | None = None,
    #: Injectable for the same reason. Production leaves it None and gets the DETECTED install's
    #: scope -- None here means "could not resolve a VaM root", which correctly refuses path tools.
    write_scope: WriteScope | None = None,
    start_queue: bool = True,
) -> HubApp:
    """Assemble a hub around ``transport``.

    ``env`` is the operator's configuration -- the environment, never a tool argument, so nothing an
    agent can say chooses the policy. ``now`` stays server-owned for the same reason
    ``CoreDispatcher`` insists on it: a token expiry the caller could influence is not a check.
    """
    source: Mapping[str, str] | None = env
    # P0-4: the REAL change sources -- a provider registering/withdrawing and a trust grant or
    # revoke -- tell connected clients their tool list changed. Advertised, and never sent,
    # until this was wired.
    notifier = ToolListNotifier()
    registry = ProviderRegistry(on_change=notifier.changed)
    # Phase 5 E-1: third-party manifests are accepted from the start. Nothing in src/ ever opened
    # the relay, so every plugin was refused; the reserved-id set is what guards first-party ids.
    registry.open_relay()

    # TRUST: constructed ONCE, and loaded if the operator asked for persistence. A corrupt file
    # raises out of here, which is intended -- see the module docstring.
    path = trust_path_from_env(dict(source) if source is not None else None)
    trust = load_trust(path) if path is not None else TrustStore()
    trust.on_change = notifier.changed

    queue = SerialOpQueue()
    if start_queue:
        queue.start()

    # THE CONTENT-HASH RESOLVER, and without one the whole opt-in is inert: `is_tool_visible`
    # falls back to an empty hash, `is_opted_in` refuses an empty hash, so NO plugin could ever
    # become visible however many times a human opted it in -- and `invoke` refuses outright when
    # this is None. It was None in production until P4-10.
    def resolve_hash(provider_id: str) -> str:
        # The LOCAL names, not the registry's namespaced ones: those embed the provider id, which
        # differs per host, so one package's surface would hash differently on every host and one
        # grant could never cover them (Phase 5 E-2).
        #
        # D-082 (owner, 2026-12-04): the declared surface ALONE. Phase 5 E-2 mixed the package
        # version in, so every release re-asked even when nothing the agent reads had changed. The
        # code runs inside VaM whatever the grant says; the grant gates an AI calling these tools,
        # and a change to their text or schemas still lapses it. No tools stays "" (never a grant).
        return declarations_content_hash(local_tools(registry, provider_id))

    # THE COMMIT-TOKEN STORE AND THE SCENE-HASH RESOLVER. Without BOTH, every irreversible op --
    # load_scene, remove_atom, restore, overwrite_scene -- raises
    # "irreversible ops require a commit-token store + scene-hash resolver" before doing anything,
    # and since no token is ever issued the `_commit` half is unreachable too. They were missing
    # here until a real client session hit it: five published tools, dead on arrival, while every
    # test passed because tests construct the dispatcher by hand WITH them.
    #
    # THAT IS THE THIRD TIME THIS EXACT SHAPE HAS BITTEN THIS FILE -- see `resolve_hash` right above
    # ("It was None in production until P4-10") and P2-26's operator ceremony whose only callers
    # were test drivers. The lesson that did not generalise the first two times is now a test:
    # `test_app_wiring.py` asserts the PRODUCTION-BUILT dispatcher can actually serve every tool it
    # publishes, rather than trusting a hand-built one.
    #
    # WHY list_atoms IS THE HASH. The token binds a preview to the scene it previewed, so a scene
    # that changed underneath refuses at commit (STALE_SCENE). The atom set -- uid + type, sorted --
    # is that signal, it is a READ the bridge already serves, and hashing it needs no plugin change,
    # no new wire op and no new claim about VaM's API.
    #
    # RESIDUAL, stated rather than discovered: this notices atoms ADDED, REMOVED or RENAMED, not a
    # param tweak on an atom that stayed. That matches what the flow is for -- accident prevention
    # between two calls by the SAME agent (P1-10), not defence against a racing adversary.
    #
    # It calls the TRANSPORT directly rather than re-entering dispatch: both callers invoke it
    # before they take the serial lane, and routing it back through the queue would risk waiting on
    # a lane the caller is about to need. A failure to read is NOT swallowed -- an unreadable scene
    # yields a distinct hash that can never match a real one, so a token minted while the link was
    # down cannot be redeemed once it is up.
    async def resolve_scene_hash() -> str:
        try:
            reply = await transport.call("list_atoms", {}, timeout=SCENE_HASH_TIMEOUT_SEC)
        except Exception:  # noqa: BLE001 - a hash must never take the hub down
            return _unreadable_scene_hash()
        if not reply.ok or not isinstance(reply.content, dict):
            return _unreadable_scene_hash()
        items = reply.content.get("items")
        if not isinstance(items, list):
            return _unreadable_scene_hash()
        identity = sorted(
            f"{item.get('id', '')}\x1f{item.get('type', '')}"
            for item in items
            if isinstance(item, dict)
        )
        return hashlib.sha256("\x1e".join(identity).encode("utf-8")).hexdigest()

    dispatcher = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=policy if policy is not None else build_policy(source),
        now=now if now is not None else time.monotonic,
        registry=registry,
        trust=trust,
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash if scene_hash is not None else resolve_scene_hash,
        write_scope=write_scope if write_scope is not None else _detect_write_scope(source),
        provider_content_hash=(
            provider_content_hash if provider_content_hash is not None else resolve_hash
        ),
        plugin_routes=dict(plugin_routes or {}),
    )
    hub = HubApp(
        registry=registry,
        trust=trust,
        queue=queue,
        dispatcher=dispatcher,
        router=HubRouter(
            dispatcher=dispatcher,
            registry=registry,
            # P4-14: so the hub can say WHY the link is down and what to do, instead of reporting
            # `vam_connected: false` with no hint -- the state a user reaches by installing one half
            # of a two-component product. Resolved per call rather than captured at startup: a user
            # who installs the plugin while the hub is up gets the new answer without a restart.
            link_diagnosis=lambda connected: _diagnose(connected, source),
        ),
        trust_path=str(path) if path is not None else None,
        trust_signature=_signature(path),
        notifier=notifier,
    )
    hub.router.plugin_trust = hub.plugin_trust()
    return hub
