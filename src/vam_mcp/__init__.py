# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""vam-mcp: an MCP server exposing Virt-A-Mate's live control surface to AI agents.

This is the hub package (Python/FastMCP per D-014). This slice ships the SDK-agnostic core
that sits *below* the MCP server: the domain models, the provider registry, and the VaM
transport seam (with a mock). The concrete FastMCP server binding is gated on the P1
lineage ADR and is intentionally not built yet.
"""

from vam_mcp.hub import pump_events
from vam_mcp.models import (
    PermissionClass,
    ProviderKind,
    ToolDeclaration,
    ToolDefinition,
    effective_permission,
    namespace_prefix,
)
from vam_mcp.registry import ProviderRegistry, RegistrationError
from vam_mcp.transport import (
    PluginManifestRegistered,
    ProviderUnregistered,
    TransportError,
    VamDisconnected,
    VamEvent,
    VamResponse,
    VamTimeout,
    VamTransport,
    VamUnavailable,
)

__version__ = "1.0.0"

__all__ = [
    "PermissionClass",
    "PluginManifestRegistered",
    "ProviderKind",
    "ProviderRegistry",
    "ProviderUnregistered",
    "RegistrationError",
    "ToolDeclaration",
    "ToolDefinition",
    "TransportError",
    "VamDisconnected",
    "VamEvent",
    "VamResponse",
    "VamTimeout",
    "VamTransport",
    "VamUnavailable",
    "__version__",
    "effective_permission",
    "namespace_prefix",
    "pump_events",
]
