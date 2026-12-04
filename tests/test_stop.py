"""P1-11 stop control: agent pause vs human hard stop; resume cannot clear a human stop."""

from __future__ import annotations

from vam_mcp.stop import StopController, StopState


def test_initial_state_is_running() -> None:
    c = StopController()
    assert not c.stopped
    assert c.state is StopState.RUNNING


def test_agent_pause_and_resume() -> None:
    c = StopController()
    c.agent_pause()
    assert c.stopped
    assert c.state is StopState.AGENT_PAUSED
    assert c.agent_resume() is True
    assert not c.stopped
    assert c.state is StopState.RUNNING


def test_human_stop_and_clear() -> None:
    c = StopController()
    c.human_stop()
    assert c.stopped
    assert c.human_stopped
    assert c.state is StopState.HUMAN_STOPPED
    c.human_clear()
    assert not c.stopped
    assert c.state is StopState.RUNNING


def test_agent_resume_cannot_clear_a_human_stop() -> None:
    # The load-bearing D-005 invariant: an agent resume can NEVER lift a human hard stop.
    c = StopController()
    c.human_stop()
    assert c.agent_resume() is False  # refused
    assert c.stopped  # unchanged
    assert c.state is StopState.HUMAN_STOPPED


def test_human_stop_dominates_an_agent_pause() -> None:
    c = StopController()
    c.agent_pause()
    c.human_stop()
    while_stopped = c.state  # local reads avoid mypy narrowing c.state across the mutating calls
    assert while_stopped is StopState.HUMAN_STOPPED  # human stop outranks in the reported state
    # Clearing the human stop leaves the agent pause intact...
    c.human_clear()
    after_clear = c.state
    assert c.stopped
    assert after_clear is StopState.AGENT_PAUSED
    # ...which the agent may then resume itself.
    assert c.agent_resume() is True
    after_resume = c.state
    assert after_resume is StopState.RUNNING


def test_human_clear_without_a_stop_is_a_noop() -> None:
    c = StopController()
    c.human_clear()
    assert c.state is StopState.RUNNING
