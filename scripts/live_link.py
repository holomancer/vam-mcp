# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The authenticated link the live scripts serve VaM over.

Kept apart from `live_capture.py`: that module imports `safety_model_live` for its PNG decoder, and
`safety_model_live` needs this helper, so one module holding both would import itself.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vam_mcp.configure import resolve_vam_root

# --- the authenticated live link ------------------------------------------------------------------
#: The plugin refuses to run anything until the hub proves, over the plugin's nonce, that it knows
#: the token, and `serve_vam` makes that exchange only when it is given a `verifier`. A script that
#: serves without one is connected to and then dropped.
#:
#: The helper writes a NEW token, as `run_hub` does, instead of reading the one on disk. The plugin
#: reads `bridge_info.json` again each time it dials (about every 2 s), so this works whether VaM
#: is already running or starts later.


#: The VaM folder: `VAM_MCP_VAM_ROOT`, else detection, as the hub resolves it. `bridge_info.json`
#: is written there. It must be the root the plugin reads, or the token never matches.
_FOUND = resolve_vam_root()
VAM_ROOT_FOR_LINK = _FOUND.root or Path("<no VaM folder>")


def provision_link_verifier(*, host: str = "127.0.0.1", port: int = 8760) -> Any:
    """A verifier for a freshly-provisioned token, written where the plugin will look for it."""
    from vam_mcp.auth import HandshakeVerifier, provision
    from vam_mcp.runtime import PROTOCOL_VERSION

    if _FOUND.root is None:
        raise SystemExit(f"{_FOUND.reason}. Set VAM_MCP_VAM_ROOT to the VaM folder.")
    info = provision(VAM_ROOT_FOR_LINK, host=host, port=port, protocol=PROTOCOL_VERSION)
    return HandshakeVerifier(expected_token=info.token, expected_protocol=PROTOCOL_VERSION)


async def serve_vam_authenticated(
    handler: Any, *, host: str = "127.0.0.1", port: int = 8760, **kwargs: Any
) -> Any:
    """`serve_vam` with the mutual handshake wired up.

    Use this rather than bare `serve_vam`: without a verifier no ack is sent, and the plugin drops
    the link.
    """
    from vam_mcp.net import serve_vam
    from vam_mcp.runtime import PROTOCOL_VERSION

    return await serve_vam(
        handler,
        host=host,
        port=port,
        verifier=provision_link_verifier(host=host, port=port),
        protocol=PROTOCOL_VERSION,
        **kwargs,
    )
