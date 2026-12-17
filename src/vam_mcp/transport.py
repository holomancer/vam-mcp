# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub<->VaM wire abstraction - the seam the mock replaces in tests.

The concrete loopback wire (HTTP/WS/pipe) is fixed by the P1 transport ADR (D-010); the hub
depends only on this Protocol so its logic is testable with zero VaM (SPEC section 9). Two
directions:

* request/response - the hub CALLS a VaM-side tool;
* events - VaM PUSHES notifications (a third-party manifest (de)registered; the link dropped)
  so the hub updates the registry and fires ``notifications/tools/list_changed``.

Failure model: transport-level failures (link down, op over its timeout tier) are raised as
typed exceptions; op-level failures (item missing, readback mismatch, ...) come back inside a
``VamResponse``. The closed D-011 error-category enum, the concrete per-op timeout-tier values,
and the multi-frame poll/progress protocol are all pinned by the P1 wire ADR - only their
*shape* is fixed here.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from vam_mcp.models import ToolDeclaration
from vam_mcp.wire import UpdateNews


class TransportError(RuntimeError):
    """Base for typed VaM-wire failures - never surface an untyped hang (Risk-8 / NFR-3)."""


class VamUnavailable(TransportError):
    """VaM is down or restarting; fail fast and never queue a destructive op across it."""


class VamTimeout(TransportError):
    """A VaM-side op exceeded its per-op timeout tier (NFR-3)."""


@dataclass(frozen=True)
class VamResponse:
    """The result of a hub->VaM tool call. Callers verify by effect, never a bare success flag.

    ``category`` carries the D-011 op-level error category on failure (``ok is False``); the
    closed enum of category values is fixed by the P1 wire ADR, so it is a free string here.
    """

    ok: bool
    content: Any = None
    error: str | None = None
    category: str | None = None


# --- VaM -> hub events -------------------------------------------------------------------
#
# SECURITY: only third-party manifests arrive as wire events, and they can express *no* trust
# level - the registry forces them to ProviderKind.PLUGIN. First-party providers (core + the
# bundled adapters) are registered in-process by the hub via ProviderRegistry.register(), never
# over this wire, so a relayed manifest cannot spoof CORE/ADAPTER (see ProviderKind docstring).


@dataclass(frozen=True)
class PluginManifestRegistered:
    """A third-party VaM plugin advertised its tool manifest (always untrusted -> PLUGIN)."""

    provider_id: str
    declarations: tuple[ToolDeclaration, ...]
    #: P2-12: local names whose text tripped the injection heuristic. ALWAYS hub-derived -- see
    #: `manifest.declaration_is_flagged`. Carried on the event because it was being computed at
    #: discovery and then dropped at this boundary, so `opt_in`'s acknowledgement requirement could
    #: never fire: a flag that reaches no human gates nothing.
    quarantined: tuple[str, ...] = ()
    #: Phase 5 E-2: what a grant names -- the plugin's PACKAGE (`Creator.Package`), else its local
    #: script path, else (no identity) "" meaning the provider id itself. From the bridge's
    #: `pluginURLJSON`, never from manifest text.
    subject: str = ""
    #: The package version the grant hash binds ("" when there is none).
    version: str = ""
    #: The in-VaM host key, so a `plugin_stall` -- which names only its host -- can find the
    #: provider once ids no longer derive from the host.
    host_key: str = ""
    #: Every loaded copy's host key (spec section 10: one provider per plugin); () = just host_key.
    host_keys: tuple[str, ...] = ()
    #: The plugin's display name (package, script class or BepInEx name), for titles and the
    #: trust list. Never part of what a grant names.
    name: str = ""
    #: Whether ``subject`` names WHAT the plugin is (a package script, a BepInEx plugin's GUID)
    #: rather than the host slot it sits in. None: inferred the pre-2026-12-11 way (a subject
    #: that differs from the provider id), which no longer holds once ids are readable names.
    identified: bool | None = None


@dataclass(frozen=True)
class ProviderUnregistered:
    """A VaM-side provider withdrew (plugin unloaded). Only third-party providers are removable."""

    provider_id: str


@dataclass(frozen=True)
class ProviderStalled:
    """A provider blocked VaM's main thread past the stall deadline (P2-10).

    Reported by the in-VaM CONNECTION thread, which keeps running while the main thread is wedged --
    so this arrives DURING the freeze, and is the only way the hub can attribute an unresponsive VaM
    to a specific plugin instead of reporting a bare timeout.

    It is a report, not a rescue: nothing can interrupt code already executing on Unity's main
    thread. The in-VaM side quarantines the host so it cannot do it twice, and the hub mirrors that
    by withdrawing the provider's tools.
    """

    provider_id: str
    host: str
    elapsed_ms: int


@dataclass(frozen=True)
class VamDisconnected:
    """The VaM link dropped; all VaM-side providers are gone until reconnect + re-register."""

    reason: str


@dataclass(frozen=True)
class UpdateRequested:
    """A person pressed Update, Check or an update switch in VaM (1.2 spec B3).

    ``mode`` "check" (look for a release now), "apply" (install the latest, both halves) or "set"
    (``setting`` "auto_update" or "update_check" to ``on``). ``setting`` and ``on`` are None for
    the other modes. `dispatch.translate_event` re-gates every field; the client accepts it only
    from a session it offered the controls to, and the runtime routes it to the update controls,
    never into the registry's event stream.
    """

    mode: Literal["check", "apply", "set"]
    setting: Literal["auto_update", "update_check"] | None = None
    on: bool | None = None
    #: Where this press's answer goes (D-094, Round 2): set by `VamLink.request_update` for the
    #: VaM that pressed, so an answer reported later (a check waits on GitHub, an apply says
    #: "started") reaches that VaM whoever pressed since. None: the controls' own `report`. Not
    #: part of the press's identity, and never on the wire.
    answer_to: Callable[[str | None], None] | None = field(default=None, compare=False, repr=False)


VamEvent = (
    PluginManifestRegistered
    | ProviderUnregistered
    | ProviderStalled
    | VamDisconnected
    | UpdateRequested
)


@runtime_checkable
class VamTransport(Protocol):
    """What the hub needs from the VaM side. Implemented by the real wire and by the mock."""

    @property
    def connected(self) -> bool: ...

    async def call(
        self, tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> VamResponse: ...

    def events(self) -> AsyncIterator[VamEvent]: ...


@runtime_checkable
class AnnouncesAiSessions(Protocol):
    """Spec 9b, OPTIONAL beside :class:`VamTransport`: a transport that can tell VaM how many AI
    sessions use the hub. The real client and the mock do; a transport without it is simply not
    told (the bridge then treats the hub as one that never says). ``update``: what is behind, for
    the one line in VaM's message log (update-channel spec 7.4.2); None when nothing is."""

    async def announce_ai_sessions(self, count: int, update: UpdateNews | None = None) -> None: ...
