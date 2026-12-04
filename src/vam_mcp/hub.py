# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Thin hub glue below the (not-yet-built) MCP server: pump VaM events into the registry.

The transport->registry adapter. The MCP server (P1 lineage ADR) will own the registry's
on-change -> ``notifications/tools/list_changed``; here we only fold VaM-pushed events into
registry state, so the whole chain is testable end to end against the mock.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from vam_mcp.hub_events import apply_hub_event
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import VamEvent, VamTransport
from vam_mcp.trust import TrustStore

logger = logging.getLogger(__name__)


async def pump_events(
    transport: VamTransport,
    registry: ProviderRegistry,
    trust: TrustStore | None = None,
    on_applied: Callable[[VamEvent], None] | None = None,
) -> None:
    """Consume the transport's event stream until it ends, folding each event into hub state.

    Events come from untrusted VaM-side plugins, so one bad event (malformed manifest, a
    reserved-id squat, a re-registration edge) must never take down the stream: each is applied
    in isolation and failures are logged and skipped.

    Routes through :func:`~vam_mcp.hub_events.apply_hub_event` so a withdrawal/stall updates the
    registry AND the trust store. This function previously called ``registry.apply_event``
    directly, which meant P2-17's purge-on-withdrawal existed but ran NOWHERE in production -- the
    composed helper's own docstring warned that splitting the update is how one half gets
    forgotten, and this was the half that was forgotten (QA re-review BLOCKING-1).

    ``trust`` is optional only so existing registry-only callers keep working; without it a
    withdrawal cannot purge a grant, so pass it in any real wiring.

    ``on_applied`` runs after each SUCCESSFULLY applied event, and exists so the runtime can
    PERSIST the trust store without this module doing I/O. It is isolated like the apply itself:
    a failing hook (a full disk, a read-only trust file) must not end the event stream, because
    losing every subsequent registration is far worse than failing to save one.
    """
    async for event in transport.events():
        try:
            if trust is None:
                registry.apply_event(event)
            else:
                apply_hub_event(event, registry, trust)
        except Exception:
            logger.exception("failed to apply VaM event %r; skipping", event)
            continue
        if on_applied is not None:
            try:
                on_applied(event)
            except Exception:
                logger.exception("post-apply hook failed for %r; continuing", event)
