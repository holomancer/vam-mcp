# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Always-present hub meta-tools: discovery, generic dispatch, health (P1-15, sec 5/16, NFR-6).

These are the small, always-listed entry points that keep the tool *list* tiny while the full
provider catalog stays reachable (progressive disclosure, sec 16):

* :func:`list_capabilities` - the discoverable per-provider summary (the drill-down entry point).
* :func:`list_tools` - a filtered tool listing (by provider and/or keyword), not a bulk dump.
* :func:`invoke` - generic dispatch to ANY published tool. It resolves the TARGET tool's floored
  permission and hands THAT to the guardrail, never ``vam_invoke``'s own class - so a default-
  ``destructive`` plugin tool can't be laundered down to ``mutate`` (Security NEW-3, sec 5).
* :func:`refresh_tools` - re-snapshot the catalog (helps a client that missed ``list_changed``).
* :func:`health` - the always-present status fallback (NFR-6): VaM connected? providers? queue
  depth? a capability level derived TRUTHFULLY from the live catalog, never a static claim.

Pure hub logic over the ``ProviderRegistry`` + ``VamTransport``; testable with the mock transport.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum, auto
from typing import Any

from vam_mcp.link_diagnosis import LinkDiagnosis
from vam_mcp.models import PermissionClass, ProviderKind, ToolDefinition
from vam_mcp.policy import invoke_target_permission
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import VamResponse, VamTransport

#: The guardrail hook ``invoke`` MUST be given. It is called with the tool name + the resolved
#: floored permission and MUST **raise synchronously** to block the call (a policy deny). It is
#: REQUIRED (no default) so a caller can never silently dispatch ungated (review MAJOR-1), and must
#: be synchronous - an awaitable is rejected rather than left un-awaited (review MAJOR-2).
AuthorizeHook = Callable[[str, PermissionClass], None]


class MetaToolError(ValueError):
    """A meta-tool call referenced something absent (e.g. invoking an unknown tool)."""


class CapabilityLevel(StrEnum):
    """A truthful summary of what the hub can currently do, derived from the live catalog."""

    DISCONNECTED = auto()  # no VaM link: nothing is invocable
    CORE = auto()  # only first-party core/adapter providers are present
    EXTENDED = auto()  # at least one third-party plugin provider has registered


@dataclass(frozen=True)
class Capability:
    """One provider's capability summary (the drill-down unit for discovery)."""

    provider_id: str
    kind: ProviderKind
    tool_count: int


@dataclass(frozen=True)
class ToolInfo:
    """The client-facing view of a published tool (its floored ``permission`` is authoritative)."""

    name: str
    title: str
    description: str
    permission: PermissionClass
    provider_id: str
    kind: ProviderKind
    requires_polling: bool


@dataclass(frozen=True)
class Health:
    """The always-present status snapshot (NFR-6)."""

    vam_connected: bool
    provider_count: int
    tool_count: int
    capability_level: CapabilityLevel
    queue_depth: int | None = None
    #: : P4-14: WHY the link is down and what to do about it. Empty while connected -- there is
    #: nothing
    #: : to explain, and install advice shown to someone whose link works is noise. `link_cause` is
    #: the
    #: machine-readable half so a client can branch without parsing prose.
    link_cause: str = ""
    link_action: str = ""


def _matches(keyword: str | None, *fields: str) -> bool:
    if keyword is None:
        return True
    needle = keyword.strip().lower()
    return any(needle in field.lower() for field in fields)


def list_capabilities(
    registry: ProviderRegistry, *, keyword: str | None = None
) -> list[Capability]:
    """Summarize each provider (optionally keyword-filtered on the provider id)."""
    # Enumerate from the registry so a provider that published zero tools still counts (truthful).
    counts: dict[str, int] = {pid: 0 for pid in registry.provider_ids()}
    for tool in registry.list_tools():
        counts[tool.provider_id] += 1
    caps = []
    for provider_id, count in counts.items():
        kind = registry.provider_kind(provider_id)
        if kind is None or not _matches(keyword, provider_id):
            continue
        caps.append(Capability(provider_id=provider_id, kind=kind, tool_count=count))
    return sorted(caps, key=lambda c: c.provider_id)


def list_tools(
    registry: ProviderRegistry,
    *,
    provider: str | None = None,
    keyword: str | None = None,
) -> list[ToolInfo]:
    """List a registry's tools, filtered by provider and/or a keyword over name/title/description.

    The REGISTRY only: the hub's always-present core surface is not in it. The hub's
    ``vam_list_tools`` filters its published list with :func:`filter_tools` instead."""
    return sorted(
        (_tool_info(t) for t in filter_tools(registry.list_tools(), provider, keyword)),
        key=lambda t: t.name,
    )


def filter_tools(
    tools: Iterable[ToolDefinition], provider: str | None = None, keyword: str | None = None
) -> list[ToolDefinition]:
    """Tools matching ``provider`` and a ``keyword`` over name/title/description, by name."""
    out = [
        t
        for t in tools
        if (provider is None or t.provider_id == provider)
        and _matches(keyword, t.name, t.title, t.description)
    ]
    return sorted(out, key=lambda t: t.name)


def refresh_tools(registry: ProviderRegistry) -> list[ToolInfo]:
    """Re-snapshot the whole catalog (for a client that cannot rely on ``list_changed``)."""
    return sorted((_tool_info(t) for t in registry.list_tools()), key=lambda t: t.name)


def invoke_permission(registry: ProviderRegistry, name: str) -> PermissionClass:
    """The permission the guardrail must enforce for a ``vam_invoke`` of ``name`` (the target's)."""
    return invoke_target_permission(_resolve(registry, name))


async def invoke(
    registry: ProviderRegistry,
    transport: VamTransport,
    name: str,
    arguments: dict[str, Any],
    *,
    authorize: AuthorizeHook,
    timeout: float | None = None,
) -> VamResponse:
    """Dispatch to any published tool, applying the TARGET's floored permission (no laundering).

    ``authorize`` (REQUIRED - the gate fails closed) is called with the tool name and the RESOLVED
    floored permission BEFORE the transport call, so the guardrail sees the target's class
    (``destructive`` for a plugin tool), never ``vam_invoke``'s own weaker one. It must RAISE to
    block; a returned awaitable is rejected (an async gate would otherwise never run - MAJOR-2).
    """
    target = _resolve(registry, name)
    permission = invoke_target_permission(target)
    # A well-typed hook returns None; capture the result anyway to defend the untyped boundary
    # against a caller that ignores the type and passes an async gate (runtime check below).
    decision = authorize(name, permission)  # type: ignore[func-returns-value]
    if inspect.isawaitable(decision):
        if inspect.iscoroutine(decision):
            decision.close()  # a misconfigured async gate never ran; tidy it up (no warning)
        raise MetaToolError("authorize must be a synchronous, raising guard; got an awaitable")
    return await transport.call(name, arguments, timeout=timeout)


def health(
    registry: ProviderRegistry,
    transport: VamTransport,
    *,
    queue_depth: int | None = None,
    diagnosis: LinkDiagnosis | None = None,
) -> Health:
    """A truthful status snapshot; ``capability_level`` comes from the catalog, not a claim."""
    tools = registry.list_tools()
    provider_ids = set(
        registry.provider_ids()
    )  # from the registry: a zero-tool provider still counts
    return Health(
        vam_connected=transport.connected,
        provider_count=len(provider_ids),
        tool_count=len(tools),
        capability_level=_capability_level(registry, transport, provider_ids),
        queue_depth=queue_depth,
        link_cause=diagnosis.cause.value if diagnosis is not None else "",
        link_action=diagnosis.action if diagnosis is not None else "",
    )


def _capability_level(
    registry: ProviderRegistry, transport: VamTransport, provider_ids: set[str]
) -> CapabilityLevel:
    if not transport.connected:
        return CapabilityLevel.DISCONNECTED
    has_plugin = any(registry.provider_kind(pid) is ProviderKind.PLUGIN for pid in provider_ids)
    return CapabilityLevel.EXTENDED if has_plugin else CapabilityLevel.CORE


def _resolve(registry: ProviderRegistry, name: str) -> ToolDefinition:
    tool = registry.get_tool(name)
    if tool is None:
        raise MetaToolError(f"no such tool: {name!r}")
    return tool


def _tool_info(tool: ToolDefinition) -> ToolInfo:
    return ToolInfo(
        name=tool.name,
        title=tool.title,
        description=tool.description,
        permission=tool.permission,
        provider_id=tool.provider_id,
        kind=tool.kind,
        requires_polling=tool.requires_polling,
    )
