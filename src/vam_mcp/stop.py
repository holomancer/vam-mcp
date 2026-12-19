# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Two-level stop control: an agent-clearable pause and a human-only hard stop.

VaM safety has two distinct stop levels:

* **agent pause** - the agent's own ``agent_pause``/``agent_resume``; the agent may pause and later
  resume its own work.
* **human hard stop** - an out-of-band STOP. It preempts the serial queue, and the
  security-critical invariant is that an **agent ``resume`` can NEVER clear it** - only a human
  clears it (out-of-band). A stop that the agent could lift is not a stop.

The hub exposes neither control yet: no tool or command calls them.

This module is the pure state machine; :class:`~vam_mcp.op_queue.SerialOpQueue` wires it to actual
queue preemption (cancel in-flight + fail queued + reject new submits while stopped).
"""

from __future__ import annotations

from enum import StrEnum, auto


class StopState(StrEnum):
    """The effective run state (human stop dominates an agent pause)."""

    RUNNING = auto()
    AGENT_PAUSED = auto()
    HUMAN_STOPPED = auto()


class StopController:
    """Tracks the agent-pause + human-stop flags; enforces that resume cannot lift a human stop."""

    def __init__(self) -> None:
        self._human_stopped = False
        self._agent_paused = False

    @property
    def stopped(self) -> bool:
        """True while EITHER a human stop or an agent pause is in effect (no op should run)."""
        return self._human_stopped or self._agent_paused

    @property
    def human_stopped(self) -> bool:
        return self._human_stopped

    @property
    def state(self) -> StopState:
        if self._human_stopped:
            return StopState.HUMAN_STOPPED  # dominates: a human stop outranks an agent pause
        if self._agent_paused:
            return StopState.AGENT_PAUSED
        return StopState.RUNNING

    def agent_pause(self) -> None:
        """The agent pauses its own work (a soft, agent-clearable pause)."""
        self._agent_paused = True

    def agent_resume(self) -> bool:
        """Clear an AGENT pause only. Refused (returns False) while a human stop is active.

        This is the load-bearing invariant: the agent's resume can lift its own pause but can NEVER
        clear a human hard stop - so it returns False and changes nothing when human-stopped.
        """
        if self._human_stopped:
            return False
        self._agent_paused = False
        return True

    def human_stop(self) -> None:
        """The operator's hard stop (out-of-band). Only :meth:`human_clear` lifts it."""
        self._human_stopped = True

    def human_clear(self) -> None:
        """The operator clears the hard stop (out-of-band). Any agent pause is left intact."""
        self._human_stopped = False
