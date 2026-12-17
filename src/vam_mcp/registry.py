# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The provider registry - the hub logic between the MCP server and the VaM transport.

Core control is the FIRST provider (D-004); adapters and third-party plugins register via the
same ``register()`` path. The registry owns the flat, provider-namespaced tool space (D-009),
floors third-party permissions (D-005 / section 5), reserves first-party adapter ids against
the third-party slug space (section 19.1), and fires an on-change callback the MCP server turns
into ``notifications/tools/list_changed``.

Scope: this registry models the VaM-side provider catalog only. The always-present hub
meta-tools (health, capability listing) live in the server layer so they survive a VaM
disconnect (which clears this registry).

Trust: ``register()`` is called with a trusted ``kind`` by the hub. First-party providers
(CORE/ADAPTER) are registered in-process; only PLUGIN registrations arrive from the wire, via
``apply_event`` - which always forces PLUGIN and never removes a first-party provider.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import assert_never

from vam_mcp.models import (
    ProviderKind,
    ToolDeclaration,
    ToolDefinition,
    effective_permission,
    namespace_prefix,
    validate_provider_id,
)
from vam_mcp.transport import (
    PluginManifestRegistered,
    ProviderStalled,
    ProviderUnregistered,
    UpdateRequested,
    VamDisconnected,
    VamEvent,
)

# First-party adapter ids reserved so a third-party `.var` slug can't squat them (section 19.1).
# INVARIANT: every first-party adapter id MUST be listed here, and the hub MUST register all
# first-party providers before opening the third-party relay - otherwise a plugin that loads
# first could occupy an adapter's id slot (a trust-signal squat). Grow this set per adapter.
DEFAULT_RESERVED_ADAPTER_IDS = frozenset({"vpb"})


class RegistrationError(ValueError):
    """A provider registration violated a namespace / trust / collision invariant."""


class ProviderRegistry:
    """In-memory, single-threaded registry of providers and their published tools."""

    def __init__(
        self,
        on_change: Callable[[], None] | None = None,
        *,
        reserved_adapter_ids: Iterable[str] = DEFAULT_RESERVED_ADAPTER_IDS,
    ) -> None:
        self._on_change = on_change
        self._reserved: set[str] = set(reserved_adapter_ids)
        self._providers: dict[str, dict[str, ToolDefinition]] = {}
        self._kinds: dict[str, ProviderKind] = {}
        #: Phase 5 E-2, per PLUGIN provider: (trust subject, package version, in-VaM host key).
        self._origins: dict[str, tuple[str, str, str]] = {}
        #: The tool names each plugin provider's manifest had flagged as possible injection
        #: text. Per PROVIDER, so two versions of one script on two hosts keep their own flags.
        self._quarantined: dict[str, tuple[str, ...]] = {}
        #: App scope: each BepInEx plugin provider's own name, for the trust list.
        self._names: dict[str, str] = {}
        #: What discovery stated about each plugin's identity (see PluginManifestRegistered).
        self._identified: dict[str, bool] = {}
        self._host_keys: dict[str, tuple[str, ...]] = {}
        # The third-party relay stays CLOSED until the hub has registered its first-party providers
        # (D-015 / 19.1) - so a plugin that loads first can never occupy an adapter id slot.
        self._relay_open = False

    @property
    def relay_open(self) -> bool:
        return self._relay_open

    def open_relay(self) -> None:
        """Open the third-party relay: plugin manifests (via :meth:`apply_event`) are accepted.

        Phase 5 E-1 (audit 06 C1). It used to refuse until a CORE/ADAPTER provider was registered,
        so first-party ids were claimed first (19.1). In production that made it unopenable -- core
        is never in the registry, and VPB only when its tag store binds -- so every manifest was
        refused. What actually stops a squat is the RESERVED-ID set: fixed at construction, grown by
        each adapter registration, never shrunk by :meth:`clear`, and checked at :meth:`register`.
        A plugin's id is also hub-derived (slug + digest), never chosen by its manifest.
        """
        self._relay_open = True

    # --- queries ---------------------------------------------------------------------------

    def list_tools(self) -> list[ToolDefinition]:
        return [tool for tools in self._providers.values() for tool in tools.values()]

    def provider_ids(self) -> list[str]:
        """Every registered provider id (including one that published zero tools)."""
        return list(self._providers)

    def get_tool(self, name: str) -> ToolDefinition | None:
        for tools in self._providers.values():
            if name in tools:
                return tools[name]
        return None

    def has_provider(self, provider_id: str) -> bool:
        return provider_id in self._providers

    def provider_kind(self, provider_id: str) -> ProviderKind | None:
        return self._kinds.get(provider_id)

    def subject_of(self, provider_id: str) -> str:
        """What a trust grant for this provider names (its package); the id itself when unknown."""
        origin = self._origins.get(provider_id)
        return origin[0] if origin is not None and origin[0] else provider_id

    def is_identified(self, provider_id: str) -> bool:
        """True when the provider's grant names a PACKAGE identity rather than its host slot."""
        stated = self._identified.get(provider_id)
        if stated is not None:
            return stated
        origin = self._origins.get(provider_id)
        return origin is not None and bool(origin[0]) and origin[0] != provider_id

    def version_of(self, provider_id: str) -> str:
        """The package version a grant binds; "" when there is none."""
        origin = self._origins.get(provider_id)
        return origin[1] if origin is not None else ""

    def name_of(self, provider_id: str) -> str:
        """A plugin provider's display name (its package, script or BepInEx name); "" if none."""
        return self._names.get(provider_id, "")

    def quarantined_of(self, provider_id: str) -> tuple[str, ...]:
        """The tool names this provider's manifest had flagged (empty when none or unknown)."""
        return self._quarantined.get(provider_id, ())

    def provider_for_host(self, host_key: str) -> str | None:
        """The provider hosted at an in-VaM host key (how a `plugin_stall` finds its provider)."""
        for provider_id, origin in self._origins.items():
            if host_key and host_key in self._host_keys.get(provider_id, (origin[2],)):
                return provider_id
        return None

    # --- mutations -------------------------------------------------------------------------

    def register(
        self,
        provider_id: str,
        kind: ProviderKind,
        declarations: Iterable[ToolDeclaration],
        *,
        replace: bool = False,
    ) -> None:
        """Namespace + trust-floor a provider's tools and publish them. Fires on-change once.

        With ``replace=True`` an existing provider of the same id is swapped atomically (the
        expected path for a plugin re-advertising its manifest on reload/update). All
        registration-path failures raise :class:`RegistrationError`.
        """
        if kind is ProviderKind.CORE:
            provider_id = provider_id or "core"
        try:
            validate_provider_id(provider_id)
        except ValueError as exc:
            raise RegistrationError(str(exc)) from exc

        exists = provider_id in self._providers
        if exists and not replace:
            raise RegistrationError(f"provider {provider_id!r} already registered")
        if kind is ProviderKind.PLUGIN and provider_id in self._reserved:
            raise RegistrationError(
                f"plugin id {provider_id!r} is reserved for a first-party adapter (19.1)"
            )

        prefix = namespace_prefix(kind, provider_id)
        resolved: dict[str, ToolDefinition] = {}
        for decl in declarations:
            name = prefix + decl.local_name
            if name in resolved:
                raise RegistrationError(f"duplicate tool {name!r} within provider {provider_id!r}")
            other = self.get_tool(name)
            if other is not None and other.provider_id != provider_id:
                raise RegistrationError(
                    f"tool {name!r} collides with provider {other.provider_id!r}"
                )
            try:
                permission = effective_permission(kind, decl.declared_permission)
                resolved[name] = ToolDefinition(
                    name=name,
                    title=decl.title,
                    description=decl.description,
                    input_schema=decl.input_schema,
                    permission=permission,
                    provider_id=provider_id,
                    kind=kind,
                    output_schema=decl.output_schema,
                    requires_polling=decl.requires_polling,
                )
            except ValueError as exc:
                raise RegistrationError(str(exc)) from exc

        # Atomic swap: only mutate state after every declaration resolved successfully.
        self._providers[provider_id] = resolved
        self._kinds[provider_id] = kind
        if kind is ProviderKind.ADAPTER:
            self._reserved.add(provider_id)
        self._fire_change()

    def unregister(self, provider_id: str) -> None:
        if provider_id not in self._providers:
            raise RegistrationError(f"provider {provider_id!r} is not registered")
        del self._providers[provider_id]
        del self._kinds[provider_id]
        self._origins.pop(provider_id, None)
        self._quarantined.pop(provider_id, None)
        self._names.pop(provider_id, None)
        self._identified.pop(provider_id, None)
        self._host_keys.pop(provider_id, None)
        self._fire_change()

    def clear(self) -> None:
        """Drop all providers (e.g. VaM disconnected). Fires on-change only if non-empty.

        The relay stays as it was and the reserved ids are kept (Phase 5 E-1): re-closing here
        meant every reconnect had to re-open it, racing the event pump that applies the disconnect,
        and the reservations -- not the relay -- are what protect first-party ids.
        """
        if not self._providers:
            return
        self._providers.clear()
        self._kinds.clear()
        self._origins.clear()
        self._quarantined.clear()
        self._fire_change()

    def apply_event(self, event: VamEvent) -> None:
        """Fold a VaM->hub transport event into registry state (used by the event pump).

        Only third-party (PLUGIN) providers are (de)registered over the wire; a wire event may
        never touch a first-party provider (SECURITY, section 19.1).
        """
        if isinstance(event, PluginManifestRegistered):
            if not self._relay_open:
                # A plugin arriving before first-party registration is refused (can't squat, 19.1).
                raise RegistrationError(
                    f"third-party relay is closed; refusing plugin {event.provider_id!r}"
                )
            # replace=True: a re-advertised manifest updates in place instead of raising.
            self.register(event.provider_id, ProviderKind.PLUGIN, event.declarations, replace=True)
            self._origins[event.provider_id] = (event.subject, event.version, event.host_key)
            # Every copy's host (spec section 10): a stall on ANY copy finds the plugin.
            self._host_keys[event.provider_id] = event.host_keys or (event.host_key,)
            self._quarantined[event.provider_id] = tuple(event.quarantined)
            self._names[event.provider_id] = event.name
            if event.identified is None:
                self._identified.pop(event.provider_id, None)
            else:
                self._identified[event.provider_id] = event.identified
        elif isinstance(event, ProviderUnregistered | ProviderStalled):
            # A STALL is treated exactly like a withdrawal: the provider froze VaM's main thread, so
            # the in-VaM side has quarantined it and calling it again is not something an agent
            # should be able to attempt. Withdrawing its tools makes the hub's catalog agree with
            # the quarantine instead of advertising something guaranteed to be refused (P2-10).
            if self._kinds.get(event.provider_id) is ProviderKind.PLUGIN:
                self.unregister(event.provider_id)
            # else: unknown or first-party id - ignore (the wire may not remove first-party).
        elif isinstance(event, VamDisconnected):
            self.clear()
        elif isinstance(event, UpdateRequested):
            # A press in VaM (1.2 spec B3) changes no provider; `runtime.pump_connection` hands
            # it to the update controls before it could get here.
            return
        else:
            assert_never(event)

    # --- internals -------------------------------------------------------------------------

    def _fire_change(self) -> None:
        if self._on_change is not None:
            self._on_change()
