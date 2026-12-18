# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The authenticated live link every acceptance driver dials VaM over.

SEPARATE FROM `live_capture.py` ON PURPOSE. That module imports `safety_model_live` for its PNG
decoder, and `safety_model_live` is itself a driver that needs this helper -- putting the two in one
module made a circular import that broke mypy AND pytest collection. Measurement helpers and the
transport/auth seam are different concerns and now live in different files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# --- the authenticated live link (P1-33 fallout) --------------------------------------------------
#: WHY THIS EXISTS. P1-33 made the plugin refuse to dispatch anything until the hub proves token
#: knowledge over the plugin's nonce. `serve_vam` only performs that exchange when it is given a
#: `verifier` (`net.py`: `if verifier is not None`) -- and EVERY driver in this repo called it
#: without one. So the moment the gate shipped, every live driver connected, was refused, and died
#: with `VamUnavailable: VaM not connected` after a string of "ignoring a reconnect" lines.
#:
#: That was a regression I introduced, and it is the SAME blind spot in reverse: P1-32's auth break
#: survived 80+ tasks precisely BECAUSE the drivers bypassed the authenticated path. Wiring them
#: through it closes the gap permanently -- from here on a driver exercises the same handshake the
#: product does, so an auth break fails the harness instead of hiding behind it.
#:
#: It PROVISIONS rather than reading an existing token, mirroring `run_hub` exactly: the plugin
#: re-reads `bridge_info.json` on every reconnect attempt (~2s), so this works whether VaM is
#: already running or has yet to launch.


#: Where `bridge_info.json` is written. Same root the plugin reads, or the token never matches.
VAM_ROOT_FOR_LINK = Path(r"C:\Games\VaMX")


def provision_link_verifier(*, host: str = "127.0.0.1", port: int = 8760) -> Any:
    """A verifier for a freshly-provisioned token, written where the plugin will look for it."""
    from vam_mcp.auth import HandshakeVerifier, provision
    from vam_mcp.runtime import PROTOCOL_VERSION

    info = provision(VAM_ROOT_FOR_LINK, host=host, port=port, protocol=PROTOCOL_VERSION)
    return HandshakeVerifier(expected_token=info.token, expected_protocol=PROTOCOL_VERSION)


async def serve_vam_authenticated(
    handler: Any, *, host: str = "127.0.0.1", port: int = 8760, **kwargs: Any
) -> Any:
    """`serve_vam` with the mutual handshake wired up.

    Drivers MUST use this rather than bare `serve_vam`: without a verifier no ack is sent, and the
    plugin drops the link.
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
