# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""vam-mcp: an MCP server exposing Virt-A-Mate's live control surface to AI agents.

This is the hub package. What it exports here is the SDK-agnostic core that sits *below* the MCP
server: the domain models, the provider registry, and the VaM transport seam. The MCP server
itself is `vam_mcp.server`, built on the `mcp` SDK's low-level ``Server``.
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

__version__ = "1.2.2"

#: What every web request vam-mcp makes says it is (the Hub, its downloads, GitHub's release
#: API). The Hub API only accepts source=VaM, so this header is where vam-mcp honestly names
#: itself and its full version, with no URL.
USER_AGENT = f"vam-mcp/{__version__}"

__all__ = [
    "USER_AGENT",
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
