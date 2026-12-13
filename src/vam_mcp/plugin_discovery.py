# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Phase 5 E-1 (audit 06 C1): discover third-party plugin tools in PRODUCTION.

The pieces existed -- the bridge's `manifests` op, `diff_manifests`, the dispatcher's call routes --
but nothing in `src/` ever ran them: the only callers were hand-assembled scripts. This service is
that missing caller. One per hub; the runtime sweeps on every VaM attach, and the router after any
op that changes which plugins are loaded.

Two ordering rules, both load-bearing:

* Registrations are POSTED onto the link's own event queue rather than applied here, so they are
  ordered after a `VamDisconnected` still waiting in that queue. Applied directly, a reconnect's
  sweep could register providers that a stale disconnect then wiped.
* Sweeps are serialised by a lock, so two triggers arriving together cannot interleave their
  `previous` maps and withdraw something the other just found.

A sweep never raises. A failed one changes nothing: a link that dropped mid-sweep must not withdraw
every plugin the user has.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from vam_mcp.discovery import DiscoveredProvider, DiscoveryResult, diff_manifests
from vam_mcp.transport import PluginManifestRegistered, VamEvent, VamTransport

logger = logging.getLogger(__name__)

#: The bridge walks every plugin manager and every atom's storables; a heavy scene takes a moment.
SWEEP_TIMEOUT_SEC = 15.0

#: How often the hub re-sweeps while VaM is connected (found live 2026-11-13: without it, a scene
#: loaded at launch or from VaM's own menu, or a plugin added in VaM's UI, was never discovered).
#: Each sweep is one read on VaM's main thread; an unchanged scene posts nothing.
PLUGIN_RESWEEP_SEC = 10.0


def _as_ms(raw: object) -> float | None:
    """The bridge's figure (SimpleJSON sends numbers as strings); None when absent or unreadable."""
    try:
        value = float(str(raw))
    except ValueError:
        return None
    return value if value >= 0.0 and value == value else None  # NaN is not a time


class PluginDiscovery:
    """Sweep the bridge for plugin manifests and reconcile the hub with what it finds."""

    def __init__(
        self,
        transport: VamTransport,
        *,
        post: Callable[[VamEvent], bool],
        set_routes: Callable[[dict[str, dict[str, dict[str, str]]]], None],
        is_registered: Callable[[str], bool],
        on_swept: Callable[[DiscoveryResult], None] | None = None,
    ) -> None:
        # `is_registered` is REQUIRED (review Minor 5): without it the change filter cannot tell an
        # unchanged plugin from one the registry dropped, and a reconnect would never restore it.
        self._transport = transport
        self._post = post
        self._set_routes = set_routes
        self._on_swept = on_swept
        self._is_registered = is_registered
        self._previous: dict[str, DiscoveredProvider] = {}
        self._lock = asyncio.Lock()
        # The last failure already logged at INFO, so a periodic re-sweep that keeps failing the
        # same way ("not ready" for a whole VaM load) says so once, not every interval.
        self._last_failure: str | None = None
        self._reported_ok = False

    async def run_periodic(self, interval: float, *, connected: Callable[[], bool]) -> None:
        """Re-sweep every ``interval`` seconds while ``connected()``; runs until cancelled.

        Covers every way a scene changes WITHOUT one of our tools: a scene loaded at launch (the
        attach sweep runs before it exists), loaded from VaM's own menu, or a plugin added in VaM's
        UI. Never raises: one bad sweep must not end discovery for the rest of the session.
        """
        while True:
            await asyncio.sleep(interval)
            if not connected():
                continue
            try:
                await self.sweep()
            except Exception:  # noqa: BLE001 - keep sweeping; sweep() itself should not raise
                logger.exception("plugin discovery: periodic sweep failed")

    async def sweep(self, *, force: bool = False) -> DiscoveryResult | None:
        """One reconciliation; ``None`` when the sweep failed and nothing was changed.

        ``force`` re-posts every present plugin, changed or not. The ATTACH sweep uses it: it can
        run before a queued `VamDisconnected` is applied, see "registered and unchanged", post
        nothing -- and then the disconnect wipes the plugin (review Minor 3).
        """
        async with self._lock:
            rows = await self._read_rows()
            if rows is None:
                return None
            if not self._transport.connected:
                # The reply arrived, then VaM dropped. Posted now, these would land AFTER that
                # disconnect in the queue and publish tools with no VaM behind them (review M4).
                # Nothing awaits between this check and the posts, so the window is closed.
                return None
            result = diff_manifests(rows, self._previous)
            dropped = 0
            for event in result.events:
                if not force and not self._news(event, result):
                    continue
                if not self._post(event):
                    dropped += 1
            self._set_routes({pid: p.routes for pid, p in result.providers.items()})
            if dropped:
                # The link's queue is bounded and DROPS when full. Advancing the memory anyway would
                # never re-send a dropped withdrawal, leaving a dead plugin's tool published; kept,
                # the next sweep reconciles against the old state and re-sends what was lost.
                logger.warning("plugin discovery: event queue full; %d event(s) dropped", dropped)
            else:
                self._previous = dict(result.providers)
            for provider_id, reason in result.skipped:
                logger.warning("plugin discovery skipped %r: %s", provider_id, reason)
            if self._on_swept is not None:
                try:
                    self._on_swept(result)
                except Exception:  # noqa: BLE001 - a reporting hook must not undo a good sweep
                    logger.exception("plugin discovery: the on_swept hook failed")
            return result

    def _news(self, event: VamEvent, result: DiscoveryResult) -> bool:
        """Whether ``event`` tells the hub something. `diff_manifests` re-registers EVERY present
        plugin on every sweep; applied, each one logs, persists trust and rewrites the pending file,
        so the periodic re-sweep would do that every interval for a scene that never changed.

        Post a registration only when the plugin is new or changed -- or when the REGISTRY no longer
        has it (a disconnect or a stall dropped it while discovery still remembered it): the
        registry, not this memory, is the truth. Withdrawals always go out.
        """
        if not isinstance(event, PluginManifestRegistered):
            return True
        pid = event.provider_id
        if self._previous.get(pid) != result.providers.get(pid):
            return True
        return not self._is_registered(pid)

    def _failed(self, message: str) -> None:
        level = logging.DEBUG if message == self._last_failure else logging.INFO
        logger.log(level, "plugin discovery: %s; keeping the previous state", message)
        self._last_failure = message
        self._reported_ok = False

    async def _read_rows(self) -> list[Mapping[str, Any]] | None:
        started = time.perf_counter()
        try:
            response = await self._transport.call("manifests", {}, timeout=SWEEP_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - "not now" is never fatal to the hub
            self._failed(f"sweep failed ({exc})")
            return None
        content = response.content if response.ok else None
        providers = content.get("providers") if isinstance(content, Mapping) else None
        if not isinstance(providers, list):
            self._failed(f"no usable sweep ({response.error or 'unexpected reply shape'})")
            return None
        if not self._reported_ok:
            # Once per recovery, not per interval: what a sweep COSTS, measured rather than assumed.
            # The bridge's own figure is the main-thread time; the round trip adds frame-queue
            # latency, so it is only an upper bound (and all there is when VaM did not time it).
            scanned = content.get("scanned") if isinstance(content, Mapping) else None
            in_vam = _as_ms(scanned.get("elapsedMs")) if isinstance(scanned, Mapping) else None
            # The BepInEx plugin pass (app scope) has its own budget, so its share is named.
            app = _as_ms(scanned.get("appMs")) if isinstance(scanned, Mapping) else None
            logger.info(
                "plugin discovery: sweeping (%d plugin row(s); %s%s, round trip %.1f ms)",
                len(providers),
                f"{in_vam:g} ms in VaM" if in_vam is not None else "VaM did not time it",
                f", {app:g} ms of it on BepInEx plugins" if app is not None else "",
                (time.perf_counter() - started) * 1000.0,
            )
            self._reported_ok = True
        self._last_failure = None
        return [row for row in providers if isinstance(row, Mapping)]
