# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Reloading-vs-down discriminant for the VaM link.

A standalone state machine the hub does not use: today every dropped link clears the plugin
catalog (``ProviderRegistry.apply_event``).

A dropped link is ambiguous: VaM restarts/reloads constantly (a scene load is ~60s), and a crash
gives no TCP FIN, so "no heartbeat" alone cannot tell a RELOAD from a DEATH. Clearing the catalog on
every blip would churn ``tools/list_changed`` for every connected client several times a session;
never clearing would leave a dead VaM advertising tools forever.

So it gives the link three states and a **grace window**:

* ``UP`` -- connected and within the heartbeat window;
* ``UNAVAILABLE`` -- the link dropped (or heartbeats lapsed) but we are inside ``grace_ttl``: the
  providers are **RETAINED, marked unavailable**. A reconnect inside the window restores ``UP`` with
  **no catalog churn** (a ~60s restart re-registers without a full clear);
* ``DOWN`` -- the grace window lapsed: sweep and **hard-clear** the catalog (one churn, correctly).

Pure + clock-injected (the caller passes ``now`` from a monotonic source), so the state machine is
fully unit-testable with zero VaM. The caller wires ``on_connect``/``on_heartbeat``/
``on_disconnect`` from the transport and calls :meth:`poll` on a timer; only a ``DOWN`` transition
should clear the registry. ASCII-only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

#: How long a dropped link is treated as "probably reloading" before it is declared dead. A VaM
#: scene load/restart is ~60s (measured), so 90s leaves headroom without stranding a dead link.
DEFAULT_GRACE_TTL = 90.0
#: No frame within this window while nominally connected == the link is silent (a crash sends no
#: FIN), so heartbeat silence promotes UP -> UNAVAILABLE and starts the grace window.
DEFAULT_HEARTBEAT_TIMEOUT = 15.0


class LinkState(StrEnum):
    UP = "up"
    UNAVAILABLE = "unavailable"  # dropped, inside the grace window -> providers RETAINED
    DOWN = "down"  # grace lapsed -> hard-clear the catalog


@dataclass
class LivenessTracker:
    """Tracks the VaM link and discriminates a reload (retain) from a death (clear).

    ``on_clear`` fires EXACTLY ONCE on the UNAVAILABLE->DOWN transition -- that is the only moment
    the catalog should be cleared. Re-entering UP from UNAVAILABLE fires nothing (no churn).
    """

    grace_ttl: float = DEFAULT_GRACE_TTL
    heartbeat_timeout: float = DEFAULT_HEARTBEAT_TIMEOUT
    on_clear: Callable[[], None] | None = None
    _state: LinkState = field(default=LinkState.DOWN, init=False)
    _last_frame: float | None = field(default=None, init=False)
    _unavailable_since: float | None = field(default=None, init=False)

    @property
    def state(self) -> LinkState:
        return self._state

    @property
    def providers_retained(self) -> bool:
        """True while the catalog must be KEPT (UP or inside the grace window)."""
        return self._state is not LinkState.DOWN

    def on_connect(self, now: float) -> LinkState:
        """VaM dialled in (or re-dialled): the link is UP and the grace window is cancelled."""
        self._state = LinkState.UP
        self._last_frame = now
        self._unavailable_since = None
        return self._state

    def on_heartbeat(self, now: float) -> LinkState:
        """Any frame (heartbeat, response, event) proves liveness and refreshes the window."""
        if self._state is LinkState.UP:
            self._last_frame = now
        return self._state

    def on_disconnect(self, now: float) -> LinkState:
        """The link dropped. Enter the grace window -- do NOT clear yet (probably a reload)."""
        if self._state is LinkState.DOWN:
            return self._state  # already dead; nothing to grace
        self._state = LinkState.UNAVAILABLE
        self._unavailable_since = now
        return self._state

    def poll(self, now: float) -> LinkState:
        """Advance the state machine; call on a timer. Fires ``on_clear`` once when DOWN is reached.

        UP with no frame inside ``heartbeat_timeout`` -> UNAVAILABLE (a crash sends no FIN, so
        silence is the only signal). UNAVAILABLE past ``grace_ttl`` -> DOWN + a single clear.
        """
        if self._state is LinkState.UP:
            if self._last_frame is not None and now - self._last_frame > self.heartbeat_timeout:
                self._state = LinkState.UNAVAILABLE
                self._unavailable_since = now
        if self._state is LinkState.UNAVAILABLE:
            since = self._unavailable_since
            if since is not None and now - since > self.grace_ttl:
                self._state = LinkState.DOWN
                self._unavailable_since = None
                if self.on_clear is not None:
                    self.on_clear()
        return self._state
