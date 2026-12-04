# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Third-party manifest discovery: raw in-VaM manifests -> registered providers (P2-04).

Closes the extensibility spine: the in-VaM ``manifests`` op returns whatever plugins have published
on the 4-storable ABI, and this turns that into registry providers **without ever trusting the
content**. Every relayed manifest goes through the same fail-closed pipeline:

``parse_manifest`` (caps, control-char strip, injection quarantine, permission fails closed to
``destructive``) -> ``registry.apply_event`` (which **forces PLUGIN kind** -- a manifest cannot
express trust, D-015) -> and, at call time, the trust opt-in gate (off by default, keyed to the .var
content hash); the user's MCP client asks before each plugin tool (all are destructive).

A provider that **withdraws** (its manifest disappears between sweeps) is unregistered; one that
**re-advertises** replaces its previous declaration. A malformed manifest is SKIPPED with a reason,
never fatal -- one bad third-party plugin must not break discovery for the rest. ASCII-only.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from vam_mcp.manifest import ManifestError, parse_manifest
from vam_mcp.models import MAX_TOOL_NAME_LEN, ProviderKind, namespace_prefix
from vam_mcp.registry import DEFAULT_RESERVED_ADAPTER_IDS
from vam_mcp.transport import PluginManifestRegistered, ProviderUnregistered, VamEvent

#: A provider id must be safe to embed in a namespaced tool name (D-009): derived from the atom +
#: storable, never taken from manifest-controlled text.
_ID_SAFE = re.compile(r"[^a-z0-9-]+")
#: Readable prefix budget; the digest that follows is what actually guarantees uniqueness.
_HINT_LEN = 32

#: Ids a third party may never occupy: core, plus the registry's reserved adapter ids -- ONE
#: source (audit 06 M2: two hand-kept lists drift).
RESERVED_PROVIDER_IDS: frozenset[str] = frozenset({"core"}) | DEFAULT_RESERVED_ADAPTER_IDS


#: How the in-VaM bridge must re-find a provider's host at CALL time. ``atom`` resolves by uid;
#: ``session``/``scene`` resolve by atom TYPE, which is the only way to reach a SESSION plugin --
#: its host atom has an EMPTY uid, so a uid route can never address it (P1-26).
_SCOPES: frozenset[str] = frozenset({"atom", "session", "scene"})

#: A VaM package plugin url: `Creator.Package.<n|latest|minN>:/Custom/...`. ASCII ONLY, on
#: purpose (review of E-1/E-2): a right-to-left override or a zero-width character in a name or
#: path can make a look-alike of a trusted package in `vam-mcp trust pending`, so anything outside
#: VaM's ordinary name characters carries no identity at all. Paths may contain spaces.
_PACKAGE_URL = re.compile(
    r"^([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.(\d+|latest|min\d+):/(Custom/[ !-9;-~]*)$"
)
#: A local, unpackaged script: a path under Custom/ with no package prefix (same ASCII rule).
_LOCAL_URL = re.compile(r"^(Custom/[ !-9;-~]*)$")
#: VaM names a plugin script's storable `plugin#<N>_<Class>`; the CLASS identifies the script
#: within its url (a .cslist can register several), and the `#N` slot is dropped (re-ordering a
#: scene's plugins renumbers it).
#: The class may be NAMESPACED (`plugin#1_VamMcpExample.VamMcpExampleTool`, found live): dotted
#: ASCII identifiers, no empty segment.
_STORE_CLASS = re.compile(r"^plugin#\d+_([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)$")


def script_class(storable: str) -> str | None:
    """The MVRScript class name from a `plugin#N_Class` storeId, or None if it is not one."""
    match = _STORE_CLASS.match(storable)
    return match.group(1) if match is not None else None


@dataclass(frozen=True)
class PluginOrigin:
    """What a plugin IS, from VaM's own `pluginURLJSON` (Phase 5 E-2); ``package`` "" if local."""

    package: str
    version: str
    path: str

    def subject(self, script: str) -> str:
        """What a trust grant names: ONE SCRIPT of the package, on every host it runs on.

        Review of E-1/E-2: a whole-package subject let two scripts fight over one grant (granting
        one revoked the other) and one flag set (a clean script's registration erased a flagged
        one's, so the flagged one was granted with no acknowledgement).
        """
        return f"{self.package or 'local'}:{self.path}#{script}"


def parse_plugin_url(url: str) -> PluginOrigin | None:
    """Parse a plugin url into its origin, or None when it carries no usable identity.

    ``SELF:/...`` is deliberately refused: it means "the package that contains the scene", so every
    package's own scripts would share one subject, and one grant would cover unrelated packages. A
    path that leaves ``Custom/`` (``..``) is refused too. Refusing falls back to the HOST-derived
    identity, which is the pre-E-2 behaviour, never to a guess.
    """
    match = _PACKAGE_URL.match(url)
    if match is not None:
        creator, name, version, path = match.groups()
        origin = PluginOrigin(package=f"{creator}.{name}", version=version, path=path)
    else:
        local = _LOCAL_URL.match(url)
        if local is None:
            return None
        origin = PluginOrigin(package="", version="", path=local.group(1))
    if ".." in origin.path.split("/"):
        return None
    return origin


def derive_origin_provider_id(origin: PluginOrigin, script: str, atom: str, scope: str) -> str:
    """A provider id from WHAT the plugin is plus which host scope/atom it is on.

    Not the storable (`plugin#N_Class`: re-ordering a scene's plugins renumbers it) and not the
    version (an update keeps the tool names). Every field is length-prefixed, as in
    :func:`derive_provider_id`, so no value can be read as spanning into the next.
    """
    identity = origin.subject(script)
    raw = f"{len(scope)}:{scope}:{len(atom)}:{atom}:{len(identity)}:{identity}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    readable = f"{origin.package or origin.path.rsplit('/', 1)[-1]}-{script}"
    hint = _ID_SAFE.sub("-", readable.lower()).strip("-")[:_HINT_LEN].strip("-")
    return f"{hint}-{digest}" if hint else digest


@dataclass(frozen=True)
class DiscoveredProvider:
    """One plugin that published a manifest, with the id the hub assigns it (not one it chose)."""

    provider_id: str
    atom: str
    storable: str
    raw_manifest: str
    callable: bool
    scope: str = "atom"
    #: P2-12: local names whose description/title text tripped an injection heuristic (imperative,
    #: cross-tool, or safety-referencing phrasing). ``parse_manifest`` has always computed this and
    #: discovery used to DISCARD it, so the "defense-in-depth provenance" reached no human and gated
    #: nothing -- a flag nobody sees is not defence. Carried here so the opt-in prompt and
    #: ``vam_list_capabilities`` can show WHICH tools to read twice before approving.
    quarantined: tuple[str, ...] = ()
    #: Phase 5 E-2: what a grant names (see :class:`PluginOrigin`); the provider id when unknown.
    subject: str = ""
    version: str = ""
    #: The plugin url the bridge reported ("" when none). Sent on every call, so the bridge
    #: refuses a slot that now runs a DIFFERENT plugin (review of E-1/E-2, I4).
    url: str = ""

    @property
    def route(self) -> dict[str, str]:
        """The host-addressing fields to echo back on ``plugin-call`` (plus the url to verify)."""
        route = {"atom": self.atom, "storable": self.storable, "scope": self.scope}
        if self.url:
            route["url"] = self.url
        return route

    @property
    def host_key(self) -> str:
        """This provider's in-VaM host key -- the join key for a ``plugin_stall`` event."""
        return host_key(self.scope, self.atom, self.storable)


@dataclass
class DiscoveryResult:
    events: list[VamEvent] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (provider_id, reason)
    providers: dict[str, DiscoveredProvider] = field(default_factory=dict)


def host_key(scope: str, atom: str, storable: str) -> str:
    """The in-VaM host key, byte-for-byte matching ``VamMcpBridge.HostKey`` (C#).

    A ``plugin_stall`` event can only name the HOST -- the in-VaM side does not know the hub's
    derived provider id, and must not, since the id is hub-derived by design. So the hub joins on
    this key instead. **The two implementations must stay identical**: if they drift, a stall
    silently fails to resolve and the withdrawal becomes a no-op, which is exactly the bug this
    function was added to fix (VaM-engineer re-review MAJOR-1, reproduced).

    Length-prefixed for the same reason as the provider id: a bare separator that can occur inside a
    field lets two different host triples collapse to one key.
    """
    return f"{len(scope)}:{scope}|{len(atom)}:{atom}|{storable}"


def derive_provider_id(atom: str, storable: str, scope: str = "atom") -> str:
    """Build the provider id from the HOST location, never from manifest-supplied text.

    A manifest is untrusted, so letting it pick its own id would let it squat a first-party
    namespace (``core``) or collide with another plugin. Scope+atom+storable is observable fact.

    The sanitized form alone is **many-to-one** (``"A!"`` and ``"A?"`` both reduce to ``"a"``; an
    all-punctuation or non-Latin uid reduces to nothing), and a collision would let one plugin
    silently HIJACK another's tool names. So the id carries a short digest of the RAW input, which
    makes it injective: different hosts cannot produce the same id (security review BLOCKING-1).
    The readable prefix is kept only as a human hint.

    EVERY field is length-prefixed, ``scope`` included. An earlier version composed the scope by
    string concatenation *before* hashing (``f"{scope}:{atom}"``), which reopened the very collision
    this digest exists to close: an ATOM-scope host whose uid is literally ``"scene:CoreControl"``
    hashed identically to the real SCENE-scope host, letting it shadow that host's tools or be
    dispatched in its place depending on sweep order (security review BLOCKING, reproduced).
    Length-prefixing makes a field boundary unforgeable, so no attacker-controlled value in one
    field can be read as spanning into another.
    """
    raw = f"{len(scope)}:{scope}:{len(atom)}:{atom}:{storable}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    hint = _ID_SAFE.sub("-", raw.lower()).strip("-")[:_HINT_LEN].strip("-")
    return f"{hint}-{digest}" if hint else digest


def _truthy(raw: Any) -> bool:
    return raw is True or (isinstance(raw, str) and raw.strip().lower() == "true")


def diff_manifests(
    rows: Sequence[Mapping[str, Any]],
    previous: Mapping[str, DiscoveredProvider] | None = None,
) -> DiscoveryResult:
    """Turn a ``manifests`` sweep into registry events (register / replace / withdraw).

    ``rows`` are the raw op results. ``previous`` is the last sweep's provider map, so a provider
    that vanished can be withdrawn -- discovery is a reconciliation, not an append-only feed.
    """
    result = DiscoveryResult()
    previous = previous or {}

    for row in rows:
        atom = str(row.get("atom") or "")
        storable = str(row.get("storable") or "")
        scope = str(row.get("scope") or "atom")
        raw = row.get("manifest")
        if scope not in _SCOPES:
            continue  # an unknown scope is unroutable; never guess a host
        # A SESSION host legitimately has an EMPTY atom uid, so "no atom" is only disqualifying for
        # atom scope. Requiring a uid here is what would silently drop every session-hosted plugin.
        if scope == "atom" and not atom:
            continue
        if not storable or not isinstance(raw, str):
            continue
        # Phase 5 E-2: WHAT the plugin is, from VaM's own `pluginURLJSON` (the bridge reports it;
        # a manifest cannot). Without a usable url, fall back to the host-derived id, as before.
        url = row.get("url")
        origin = parse_plugin_url(url) if isinstance(url, str) else None
        script = script_class(storable)
        if origin is None or script is None:
            origin, script = None, None
        if origin is not None and script is not None:
            provider_id = derive_origin_provider_id(origin, script, atom, scope)
        else:
            # Unique per HOST; two session/scene hosts share an empty uid, so the scope is part
            # of the identity -- passed as its OWN field, never concatenated in.
            provider_id = derive_provider_id(atom, storable, scope)
        subject = origin.subject(script) if origin is not None and script else provider_id
        version = origin.version if origin is not None else ""
        if provider_id in RESERVED_PROVIDER_IDS:
            # registry.register would RAISE on a reserved id; raising out of the event pump would
            # abort the whole sweep, taking unrelated plugins with it (security review MAJOR-3).
            result.skipped.append(
                (provider_id, "provider id is reserved for a first-party provider")
            )
            continue
        if provider_id in result.providers:
            # Two distinct hosts can sanitize to the SAME id ("A!" and "A?" both -> "a"). Silently
            # overwriting would let one plugin SHADOW another with no diagnostic, so refuse the
            # loser and say why (QA review F6).
            result.skipped.append(
                (provider_id, f"provider id collides with {result.providers[provider_id].storable}")
            )
            continue
        if not _truthy(row.get("callable")):
            # The host published a manifest but does NOT implement the full 4-storable ABI, so its
            # tools could be listed and then fail at call time. Refuse to publish an uninvocable
            # tool at all -- an advertised tool that cannot run is worse than an absent one (F2).
            result.skipped.append(
                (provider_id, "does not implement the full 4-storable ABI (not callable)")
            )
            continue
        try:
            # The wire carries the manifest as a STRING (a plugin publishes it on a
            # JSONStorableString); parse_manifest takes the decoded object. A decode failure is the
            # same class of event as a schema failure: skip this provider, keep the sweep going.
            decoded = json.loads(raw)
            parsed = parse_manifest(decoded, provider_id=provider_id)
        except (ManifestError, ValueError) as exc:
            # One malformed third-party manifest must never break discovery for everyone else.
            result.skipped.append((provider_id, str(exc)))
            continue
        # Phase 5 E-3 (audit 06 M1): a published name over the budget would be silently dropped by
        # the client, so refuse it here with a reason the author can act on.
        prefix = namespace_prefix(ProviderKind.PLUGIN, provider_id)
        too_long = [
            d.local_name
            for d in parsed.declarations
            if len(prefix) + len(d.local_name) > MAX_TOOL_NAME_LEN
        ]
        if too_long:
            result.skipped.append(
                (
                    provider_id,
                    f"tool name(s) {', '.join(too_long)} would be published longer than the "
                    f"{MAX_TOOL_NAME_LEN}-character name budget; shorten them",
                )
            )
            continue
        result.providers[provider_id] = DiscoveredProvider(
            provider_id=provider_id,
            atom=atom,
            storable=storable,
            raw_manifest=raw,
            callable=_truthy(row.get("callable")),
            scope=scope,
            quarantined=parsed.quarantined,
            subject=subject,
            version=version,
            # Raw, even when it carried no identity: the bridge can still refuse a slot that now
            # runs a different plugin (the slot reuse an unidentified grant is exposed to).
            url=url if isinstance(url, str) else "",
        )
        # PluginManifestRegistered carries NO kind field -- the registry forces PLUGIN (D-015).
        result.events.append(
            PluginManifestRegistered(
                provider_id=provider_id,
                declarations=parsed.declarations,
                quarantined=parsed.quarantined,
                subject=subject,
                version=version,
                host_key=host_key(scope, atom, storable),
            )
        )

    for gone in sorted(set(previous) - set(result.providers)):
        result.events.append(ProviderUnregistered(provider_id=gone))
    return result
