"""Register plugin rows on a test hub the way the hub's discovery loop does.

Since 2026-12-11 every loaded copy of a plugin is ONE provider (spec section 10). A test that ran
`diff_manifests` on one row at a time would register each copy as if it were the only one, which
the live loop never does; this helper runs each registration as a full sweep over every host
registered on that hub so far.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.app import HubApp
from vam_mcp.discovery import DiscoveredProvider, diff_manifests, host_key
from vam_mcp.hub_events import apply_hub_event
from vam_mcp.transport import PluginManifestRegistered

_STATE = "_test_discovery_sweep"
_NO_ROWS: dict[str, dict[str, Any]] = {}


def _host(row: dict[str, Any]) -> str:
    return host_key(str(row.get("scope") or "atom"), str(row["atom"]), str(row["storable"]))


def register_row(app: HubApp, row: dict[str, Any]) -> PluginManifestRegistered:
    """Sweep ``row`` together with the hosts already registered on ``app``; apply its event."""
    rows, previous = getattr(app, _STATE, (_NO_ROWS, {}))
    rows = {**rows, _host(row): row}
    result = diff_manifests(list(rows.values()), previous)
    new: dict[str, DiscoveredProvider] = dict(result.providers)
    setattr(app, _STATE, (rows, new))
    (event,) = [
        e
        for e in result.events
        if isinstance(e, PluginManifestRegistered) and _host(row) in e.host_keys
    ]
    apply_hub_event(event, app.registry, app.trust)
    return event


def sweep_left_out(app: HubApp, row: dict[str, Any]) -> list[str]:
    """Sweep ``row`` in like `register_row`, for a copy discovery leaves OUT (its tools differ from
    the copy that defines the plugin's); applies the sweep's registrations, returns its reasons."""
    rows, previous = getattr(app, _STATE, (_NO_ROWS, {}))
    rows = {**rows, _host(row): row}
    result = diff_manifests(list(rows.values()), previous)
    setattr(app, _STATE, (rows, dict(result.providers)))
    registrations = [e for e in result.events if isinstance(e, PluginManifestRegistered)]
    assert not [e for e in registrations if _host(row) in e.host_keys], "the copy was registered"
    for event in registrations:
        apply_hub_event(event, app.registry, app.trust)
    return [reason for _pid, reason in result.skipped]
