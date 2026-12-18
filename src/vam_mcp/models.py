# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Core domain models for the vam-mcp hub - transport- and SDK-agnostic.

Free of any ``mcp``/``fastmcp`` import so the hub's logic stays testable with zero external
dependencies (SPEC section 9, the mockable-hub tier). The FastMCP server layer (gated on the
P1 lineage ADR, D-014) will wrap these; it is intentionally not built yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

# D-009 tool-name charset (dotted names break the LLM tool-name charset).
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# A provider-id slug embedded inside a namespaced tool name.
_PROVIDER_ID_RE = re.compile(r"^[a-z0-9-]+$")


#: Phase 5 E-3 (audit 06 M1): the longest a published tool name may be. 128 is the MCP limit and
#: Claude Code's hard cap, and the client prepends `mcp__<server>__` (14 characters for
#: `vam-mcp`); a name over the cap is silently DROPPED by the client. 100 leaves that room.
MAX_TOOL_NAME_LEN = 100
#: The argument that picks a loaded copy of a scene plugin (spec section 10); the hub owns it.
INSTANCE_ARG = "instance"


class PermissionClass(StrEnum):
    """Effect classification that gates a tool (D-005).

    NOTE: this class is the *declared/resolved effect*, not the enforcement boundary for audio.
    Per SPEC section 5/15 the AUDIO hard rule is enforced by a deterministic *target-keyed*
    runtime guardrail at call time - never by trusting this field - so a tool that actually
    plays audio is gated even if it self-classified as something else. See effective_permission.
    """

    READ = "read"
    MUTATE = "mutate"
    DESTRUCTIVE = "destructive"
    AUDIO = "audio"
    NETWORK_EGRESS = "network-egress"
    UNSAFE = "unsafe"


class ProviderKind(StrEnum):
    """Who authored a provider - sets trust + namespace segment (D-009 / section 19.1).

    SECURITY: ``kind`` is a trust classification and MUST be assigned by the hub from the
    provider's *arrival channel*, never taken from a relayed (untrusted) manifest. Only the
    in-process C#-authored path may yield CORE/ADAPTER; anything arriving over the third-party
    manifest relay is forced to PLUGIN. The transport layer enforces this structurally: the
    relay event (PluginManifestRegistered) carries no ``kind`` field at all.
    """

    CORE = "core"  # vam_core_*          first-party, self-classifies accurately
    ADAPTER = "adapter"  # vam_adapter_<id>_*  first-party adapter (e.g. VPB)
    PLUGIN = "plugin"  # vam_plugin_<id>_*   untrusted third-party (floored to destructive)


def validate_provider_id(provider_id: str) -> None:
    """Reject a provider id that can't be safely embedded in a namespaced tool name."""
    if not _PROVIDER_ID_RE.match(provider_id):
        raise ValueError(f"provider id {provider_id!r} must match [a-z0-9-]+")


def namespace_prefix(kind: ProviderKind, provider_id: str) -> str:
    """The mandatory tool-name prefix for a provider (D-009). The server owns + enforces this."""
    if kind is ProviderKind.CORE:
        return "vam_core_"
    if kind is ProviderKind.ADAPTER:
        return f"vam_adapter_{provider_id}_"
    return f"vam_plugin_{provider_id}_"


def effective_permission(kind: ProviderKind, declared: PermissionClass) -> PermissionClass:
    """Resolve the permission actually enforced.

    Third-party plugin tools are floored to ``destructive`` regardless of self-declaration
    (D-005 / section 5): a plugin can't claim ``read`` to dodge gating, and may not claim the
    core-only ``unsafe`` class. First-party (core/adapter) tools keep their accurate
    self-classification.

    A plugin's declared ``audio``/``network-egress`` is floored to ``destructive`` like any other
    class (pre-launch spec section 3, owner ruling 2026-11-15): every plugin tool is already
    published destructive and open-world, so the user's MCP client asks before each one, and the
    declared class carries no extra weight server-side. (It used to be kept, and needed an operator
    switch, so such a tool could never run on a default install.)
    """
    if kind is ProviderKind.PLUGIN:
        if declared is PermissionClass.UNSAFE:
            raise ValueError("third-party plugins may not declare the core-only 'unsafe' class")
        return PermissionClass.DESTRUCTIVE
    return declared


@dataclass(frozen=True, eq=False)
class ToolDeclaration:
    """What a provider submits for one tool (local, unqualified, un-floored).

    ``eq=False`` keeps identity semantics so instances stay hashable despite the ``dict``
    fields (a value-based ``__hash__`` would raise ``TypeError`` on the unhashable dicts).
    """

    local_name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    declared_permission: PermissionClass = PermissionClass.READ
    output_schema: dict[str, Any] | None = None
    requires_polling: bool = False


@dataclass(frozen=True, eq=False)
class ToolDefinition:
    """A resolved, namespaced tool as published to MCP clients (see ToolDeclaration re ``eq``)."""

    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    permission: PermissionClass
    provider_id: str
    kind: ProviderKind
    output_schema: dict[str, Any] | None = None
    requires_polling: bool = False

    def __post_init__(self) -> None:
        if not _TOOL_NAME_RE.fullmatch(self.name):  # not .match: `$` passes a trailing newline
            raise ValueError(
                f"tool name {self.name!r} violates the tool-name charset [A-Za-z0-9_-]"
            )
        if len(self.name) > MAX_TOOL_NAME_LEN:
            raise ValueError(
                f"tool name {self.name!r} is too long ({len(self.name)} > {MAX_TOOL_NAME_LEN})"
            )

    @property
    def trusted(self) -> bool:
        """First-party (core/adapter) vs untrusted third-party - for provenance tagging."""
        return self.kind in (ProviderKind.CORE, ProviderKind.ADAPTER)
