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
from dataclasses import dataclass, field, replace
from typing import Any

from vam_mcp.manifest import ManifestError, parse_manifest
from vam_mcp.models import (
    INSTANCE_ARG,
    MAX_TOOL_NAME_LEN,
    ProviderKind,
    ToolDeclaration,
    namespace_prefix,
)
from vam_mcp.registry import DEFAULT_RESERVED_ADAPTER_IDS
from vam_mcp.transport import PluginManifestRegistered, ProviderUnregistered, VamEvent
from vam_mcp.trust import declarations_content_hash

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
#: its host atom has an EMPTY uid, so a uid route can never address it (P1-26). ``app`` is a
#: BepInEx plugin's storable, outside every atom: ``atom`` then carries the plugin's GUID.
_SCOPES: frozenset[str] = frozenset({"atom", "session", "scene", "app"})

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


@dataclass(frozen=True)
class PluginHost:
    """One loaded COPY of a plugin: where the bridge finds it, and what the agent calls it."""

    #: What a call's `instance` names: the atom's uid, `session` / `scene`, or a BepInEx GUID.
    instance: str
    atom: str
    storable: str
    scope: str = "atom"
    #: The plugin url the bridge reported ("" when none). Sent on every call, so the bridge
    #: refuses a slot that now runs a DIFFERENT plugin (review of E-1/E-2, I4).
    url: str = ""
    version: str = ""

    @property
    def route(self) -> dict[str, str]:
        """The host-addressing fields to echo back on ``plugin-call`` (plus the url to verify)."""
        route = {"atom": self.atom, "storable": self.storable, "scope": self.scope}
        if self.url:
            route["url"] = self.url
        return route

    @property
    def host_key(self) -> str:
        """This copy's in-VaM host key -- the join key for a ``plugin_stall`` event."""
        return host_key(self.scope, self.atom, self.storable)


@dataclass(frozen=True)
class DiscoveredProvider:
    """One plugin that published a manifest, with the id the hub assigns it (not one it chose).

    Spec section 10 (owner, 2026-12-11): a provider is a PLUGIN, not a copy. Every loaded copy of
    one identified plugin is a host of the same provider; ``hosts[0]`` is the copy whose manifest
    defines the tools (the highest version).
    """

    provider_id: str
    hosts: tuple[PluginHost, ...]
    raw_manifest: str
    callable: bool
    #: P2-12: local names whose description/title text tripped an injection heuristic (imperative,
    #: cross-tool, or safety-referencing phrasing). Carried so the opt-in prompt and
    #: ``vam_list_capabilities`` can show WHICH tools to read twice before approving.
    quarantined: tuple[str, ...] = ()
    #: Phase 5 E-2: what a grant names (see :class:`PluginOrigin`); the host id when unknown.
    subject: str = ""
    version: str = ""
    #: The plugin's display name (package, script class or BepInEx name); "" when none.
    plugin_name: str = ""

    @property
    def atom(self) -> str:
        return self.hosts[0].atom

    @property
    def storable(self) -> str:
        return self.hosts[0].storable

    @property
    def scope(self) -> str:
        return self.hosts[0].scope

    @property
    def url(self) -> str:
        return self.hosts[0].url

    @property
    def route(self) -> dict[str, str]:
        """The defining copy's route (a plugin with one copy has only this one)."""
        return self.hosts[0].route

    @property
    def routes(self) -> dict[str, dict[str, str]]:
        """Every copy's route, by the `instance` a call names it with."""
        return {h.instance: h.route for h in self.hosts}

    @property
    def host_key(self) -> str:
        return self.hosts[0].host_key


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


def app_trust_subject(guid: str, store_id: str) -> str:
    """What a grant names for a BepInEx plugin's tools: WHERE they live (the plugin's GUID and the
    storable's storeId), each field length-prefixed so neither can be read as spanning into the
    other (app-scope spec 6.4). Never the manifest text, which anything in VaM can rewrite."""
    return f"bepinex:{len(guid)}:{guid}:{len(store_id)}:{store_id}"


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
    # An app host's atom is a BepInEx GUID: the readable part is that GUID, not "3-app-<len>".
    # The digest above is still of the full length-prefixed triple, so the id stays injective.
    readable = f"{atom}-{storable}" if scope == "app" else raw
    hint = _ID_SAFE.sub("-", readable.lower()).strip("-")[:_HINT_LEN].strip("-")
    return f"{hint}-{digest}" if hint else digest


def _truthy(raw: Any) -> bool:
    return raw is True or (isinstance(raw, str) and raw.strip().lower() == "true")


#: A plugin id: readable up to _ID_HINT characters; longer (or reserved) takes a digest of the
#: IDENTITY, so the longest id is 41 characters, as before, and `plugin check`'s advice holds.
_ID_HINT = 32
_DISPLAY_UNSAFE = re.compile(r"[^A-Za-z0-9_.\- ]")
_DISPLAY_MAX = 40
_INSTANCE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": (
        "Which loaded copy of this plugin to call: the atom's name (or 'session' / 'scene' for a "
        "session or scene plugin). Needed only when more than one copy is loaded."
    ),
}


@dataclass(frozen=True)
class _Identified:
    """One manifest row with what the hub derives from it before it groups rows into plugins."""

    row: Mapping[str, Any]
    atom: str
    storable: str
    scope: str
    raw: str
    url: Any
    #: The injective, host-derived id (the pre-2026-12-11 id); its digest names a SLOT.
    host_id: str
    subject: str
    version: str
    #: The plugin's display name ("" when none is known).
    name: str
    #: The readable id the identity gives (before any digest); "" when there is none.
    readable: str
    #: True when ``subject`` names WHAT the plugin is (a package script, a BepInEx GUID), not
    #: the host slot (see hub_events: an unidentified plugin's grant is purged on withdrawal).
    identified: bool


def _slug(text: str) -> str:
    return _ID_SAFE.sub("-", text.lower()).strip("-")


def _join(*parts: str) -> str:
    return "-".join(p for p in (_slug(part) for part in parts) if p)


def _identify(row: Mapping[str, Any]) -> _Identified | None:
    """A row's host, identity and display name, or None when the row is unroutable."""
    atom = str(row.get("atom") or "")
    storable = str(row.get("storable") or "")
    scope = str(row.get("scope") or "atom")
    raw = row.get("manifest")
    if scope not in _SCOPES:
        return None  # an unknown scope is unroutable; never guess a host
    # A SESSION host legitimately has an EMPTY atom uid, so "no atom" is only disqualifying for
    # atom scope. Requiring a uid here is what would silently drop every session-hosted plugin.
    if scope == "atom" and not atom:
        return None
    if not storable or not isinstance(raw, str):
        return None
    # Phase 5 E-2: WHAT the plugin is, from VaM's own `pluginURLJSON` (the bridge reports it; a
    # manifest cannot). Without a usable url, the plugin is known only by its slot.
    url = row.get("url")
    origin = parse_plugin_url(url) if isinstance(url, str) else None
    script = script_class(storable)
    if origin is None or script is None:
        origin, script = None, None
    # Unique per HOST; two session/scene hosts share an empty uid, so the scope is part of the
    # identity -- passed as its OWN field, never concatenated in.
    host_id = derive_provider_id(atom, storable, scope)
    version = ""
    if scope == "app":
        # WHERE the tools live is all the bridge can prove (spec 6.4); the version is the
        # plugin's BepInEx version, and the grant still binds the declared surface (D-082).
        subject = app_trust_subject(atom, storable)
        name = ""
        plugin = row.get("plugin")
        if isinstance(plugin, Mapping):
            version = str(plugin.get("version") or "")
            name = str(plugin.get("name") or "")
        readable = _join(atom, "" if storable == "vamMcp" else storable)
        identified = True
    elif origin is not None and script is not None:
        subject = origin.subject(script)
        version = origin.version
        cls = script.rsplit(".", 1)[-1]
        if origin.package:
            creator, _, package = origin.package.partition(".")
            name, base = package, _join(creator, package)
        else:
            stem = origin.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            name, base = stem, _join(stem)
        readable = base if _slug(cls) == _slug(name) else _join(base, cls)
        identified = True
    else:
        subject = host_id
        name = script_class(storable) or ""
        readable = ""  # an unidentified plugin is named by its SLOT (see _plugin_id)
        identified = False
    # A display name is shown in titles and the trust list: printable ASCII only, capped (an app
    # plugin's BepInEx name is the plugin's own text).
    name = _DISPLAY_UNSAFE.sub("_", name)[:_DISPLAY_MAX].strip(" _")
    return _Identified(
        row, atom, storable, scope, raw, url, host_id, subject, version, name, readable, identified
    )


def _plugin_id(ident: _Identified, *, force_digest: bool = False) -> str:
    """The provider id: a function of WHICH PLUGIN this is, never of what else is loaded.

    A client remembers a permission by the tool's name, so the name must be the same in every
    scene and after every restart (owner, 2026-12-11). Identified: the readable identity, or, when
    it is longer than _ID_HINT or reserved, its first _ID_HINT characters plus a digest of the
    subject. Unidentified: the script class plus the SLOT's digest -- its grant is per slot too.
    """
    if not ident.identified:
        digest = ident.host_id.rsplit("-", 1)[-1]
        hint = _slug(ident.name)[:_ID_HINT].strip("-")
        return f"{hint}-{digest}" if hint else ident.host_id
    digest = hashlib.sha256(ident.subject.encode("utf-8")).hexdigest()[:8]
    readable = ident.readable
    if not readable:
        return digest
    if force_digest or len(readable) > _ID_HINT or readable in RESERVED_PROVIDER_IDS:
        return f"{readable[:_ID_HINT].strip('-')}-{digest}"
    return readable


def _instance_label(ident: _Identified) -> str:
    if ident.scope == "atom":
        return ident.atom
    return ident.atom if ident.scope == "app" else ident.scope


def _instance_labels(copies: Sequence[_Identified]) -> list[str]:
    """One distinct instance name per copy, in ``copies`` order.

    The plain label is the atom uid, `session` / `scene` or the GUID; two copies that share it
    (the plugin twice on one atom, or an atom NAMED `session`) are named by their slot as well. A
    uid can itself contain `/`, so a name that still meets another takes a `~N` suffix, numbered
    in a fixed (scope, atom, storable) order so it is the same on every sweep. A copy still under
    its plain label goes first: it held that name before any slot name could meet it, so loading
    another copy elsewhere never moves the name to a different copy.
    """
    plain = [_instance_label(c) for c in copies]
    labels = [
        f"{label}/{c.storable}" if plain.count(label) > 1 else label
        for label, c in zip(plain, copies, strict=True)
    ]
    order = sorted(
        range(len(copies)),
        key=lambda i: (labels[i] != plain[i], copies[i].scope, copies[i].atom, labels[i]),
    )
    taken: set[str] = set()
    for i in order:
        if labels[i] in taken:
            n = 2
            while f"{labels[i]}~{n}" in taken or f"{labels[i]}~{n}" in labels:
                n += 1
            labels[i] = f"{labels[i]}~{n}"
        taken.add(labels[i])
    return labels


#: `.latest` and `.minN` load the newest installed version, so they rank above any pinned number.
_NEWEST_REF = re.compile(r"^(latest|min\d+)$")


def _version_key(version: str) -> tuple[tuple[int, int, str], ...]:
    """Order versions numerically where they are numbers ("9" < "12", "1.2" < "1.10")."""
    if _NEWEST_REF.match(version):
        return ((2, 0, ""),)
    return tuple(
        (1, int(part), "") if part.isdigit() else (0, 0, part) for part in version.split(".")
    )


def _with_instance(declaration: ToolDeclaration) -> ToolDeclaration:
    schema = dict(declaration.input_schema or {"type": "object"})
    properties = dict(schema.get("properties") or {})
    properties[INSTANCE_ARG] = dict(_INSTANCE_SCHEMA)
    schema["properties"] = properties
    return replace(declaration, input_schema=schema)


def _declares_instance(declarations: Sequence[ToolDeclaration]) -> list[str]:
    return [
        d.local_name
        for d in declarations
        if isinstance((d.input_schema or {}).get("properties"), Mapping)
        and INSTANCE_ARG in d.input_schema["properties"]
    ]


def diff_manifests(
    rows: Sequence[Mapping[str, Any]],
    previous: Mapping[str, DiscoveredProvider] | None = None,
) -> DiscoveryResult:
    """Turn a ``manifests`` sweep into registry events (register / replace / withdraw).

    ``rows`` are the raw op results. ``previous`` is the last sweep's provider map, so a provider
    that vanished can be withdrawn -- discovery is a reconciliation, not an append-only feed.

    Every copy of one plugin is ONE provider (spec section 10); its id comes from the plugin's
    identity alone (`_plugin_id`).
    """
    result = DiscoveryResult()
    previous = previous or {}

    identified = [ident for ident in (_identify(row) for row in rows) if ident is not None]
    groups: dict[str, list[_Identified]] = {}
    for ident in identified:
        groups.setdefault(_plugin_id(ident), []).append(ident)
    # Two DIFFERENT plugins whose identities slug to one id (same creator and package text, or
    # the same GUID text) are told apart by a digest of each identity. Never silently merged:
    # one plugin must not shadow another (QA review F6).
    for pid in [p for p, g in groups.items() if len({i.subject for i in g}) > 1]:
        for ident in groups.pop(pid):
            groups.setdefault(_plugin_id(ident, force_digest=True), []).append(ident)

    for provider_id in sorted(groups):
        copies = groups[provider_id]
        if len({i.subject for i in copies}) > 1:
            # A digest form can still meet another plugin's readable id (or a digest collision).
            # One provider carries ONE subject's grant, so merging would run one plugin's code
            # under another's approval: fail closed, both left out (final review C1).
            names = ", ".join(sorted({_instance_label(i) for i in copies}))
            result.skipped.append(
                (
                    provider_id,
                    f"different plugins ({names}) would share this id; all are left out until "
                    "one is renamed or removed",
                )
            )
            continue
        _register_plugin(provider_id, copies, result)

    for gone in sorted(set(previous) - set(result.providers)):
        result.events.append(ProviderUnregistered(provider_id=gone))
    return result


def _register_plugin(
    provider_id: str, copies: Sequence[_Identified], result: DiscoveryResult
) -> None:
    """Parse every copy of one plugin and register it, or skip it with a reason."""
    if provider_id in RESERVED_PROVIDER_IDS:
        # registry.register would RAISE on a reserved id; raising out of the event pump would
        # abort the whole sweep, taking unrelated plugins with it (security review MAJOR-3).
        result.skipped.append((provider_id, "provider id is reserved for a first-party provider"))
        return
    labels = _instance_labels(copies)
    parsed: list[tuple[_Identified, str, Any]] = []
    for ident, label in zip(copies, labels, strict=True):
        where = f"{label}: " if len(copies) > 1 else ""
        if not _truthy(ident.row.get("callable")):
            # The host published a manifest but does NOT implement the full 4-storable ABI, so
            # its tools could be listed and then fail at call time. Refuse to publish an
            # uninvocable tool at all -- an advertised tool that cannot run is worse than an
            # absent one (F2).
            result.skipped.append(
                (provider_id, f"{where}does not implement the full 4-storable ABI (not callable)")
            )
            continue
        try:
            # The wire carries the manifest as a STRING (a plugin publishes it on a
            # JSONStorableString); parse_manifest takes the decoded object. A decode failure is
            # the same class of event as a schema failure: skip it, keep the sweep going.
            manifest = parse_manifest(json.loads(ident.raw), provider_id=provider_id)
        except (ManifestError, ValueError) as exc:
            # One malformed third-party manifest must never break discovery for everyone else.
            result.skipped.append((provider_id, f"{where}{exc}"))
            continue
        parsed.append((ident, label, manifest))
    if not parsed:
        return
    # The copy with the highest version defines the tools; ties go to the first instance name.
    parsed.sort(key=lambda p: p[1])
    parsed.sort(key=lambda p: _version_key(p[0].version), reverse=True)
    lead, _lead_label, lead_manifest = parsed[0]
    surface = declarations_content_hash(lead_manifest.declarations)
    hosts: list[PluginHost] = []
    for ident, label, manifest in parsed:
        if declarations_content_hash(manifest.declarations) != surface:
            # Never a union of two versions' tools: a copy whose tools differ is left out until it
            # is updated or removed, and the reason names it (spec section 10).
            result.skipped.append(
                (
                    provider_id,
                    f"{label} runs version {ident.version or '?'}, whose tools differ from "
                    f"version {lead.version or '?'}'s; it is left out until it is updated or "
                    "removed",
                )
            )
            continue
        url = ident.url if isinstance(ident.url, str) else ""
        hosts.append(PluginHost(label, ident.atom, ident.storable, ident.scope, url, ident.version))
    declarations = list(lead_manifest.declarations)
    if lead.scope != "app":
        own = _declares_instance(declarations)
        if own:
            result.skipped.append(
                (
                    provider_id,
                    f"tool(s) {', '.join(own)} declare an '{INSTANCE_ARG}' argument, which the hub "
                    "uses to pick a copy of the plugin; rename it",
                )
            )
            return
        declarations = [_with_instance(d) for d in declarations]
    # Phase 5 E-3 (audit 06 M1): a published name over the budget would be silently dropped by
    # the client, so refuse it here with a reason the author can act on.
    prefix = namespace_prefix(ProviderKind.PLUGIN, provider_id)
    too_long = [
        d.local_name for d in declarations if len(prefix) + len(d.local_name) > MAX_TOOL_NAME_LEN
    ]
    if too_long:
        result.skipped.append(
            (
                provider_id,
                f"tool name(s) {', '.join(too_long)} would be published longer than the "
                f"{MAX_TOOL_NAME_LEN}-character name budget; shorten them",
            )
        )
        return
    lead_host = hosts[0]  # the lead copy always matches its own surface
    hosts.sort(key=lambda h: (h is not lead_host, h.instance))
    result.providers[provider_id] = DiscoveredProvider(
        provider_id=provider_id,
        hosts=tuple(hosts),
        raw_manifest=lead.raw,
        callable=True,
        quarantined=lead_manifest.quarantined,
        subject=lead.subject,
        version=lead.version,
        plugin_name=lead.name,
    )
    # PluginManifestRegistered carries NO kind field -- the registry forces PLUGIN (D-015).
    result.events.append(
        PluginManifestRegistered(
            provider_id=provider_id,
            declarations=tuple(declarations),
            quarantined=lead_manifest.quarantined,
            subject=lead.subject,
            version=lead.version,
            host_key=hosts[0].host_key,
            host_keys=tuple(h.host_key for h in hosts),
            name=lead.name,
            identified=lead.identified,
        )
    )
