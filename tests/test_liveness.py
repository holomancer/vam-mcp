"""The reloading-vs-down state machine in `vam_mcp.liveness`: a drop within the grace window (90 s
by default) keeps the catalog, a longer one clears it once. The hub does not use this module; a
dropped link clears the plugin catalog at once."""

from __future__ import annotations

from vam_mcp.liveness import (
    DEFAULT_GRACE_TTL,
    LinkState,
    LivenessTracker,
)

NOW = 1000.0


def _tracker(**kw: object) -> tuple[LivenessTracker, list[int]]:
    cleared: list[int] = []
    t = LivenessTracker(on_clear=lambda: cleared.append(1), **kw)  # type: ignore[arg-type]
    return t, cleared


def test_starts_down_until_vam_connects() -> None:
    t, _ = _tracker()
    assert t.state is LinkState.DOWN
    assert t.on_connect(NOW) is LinkState.UP
    assert t.providers_retained


def test_a_60s_restart_re_registers_without_catalog_churn() -> None:
    # Drop, then reconnect ~60s later (a normal VaM restart): no clear fires, and the catalog is
    # retained the whole time.
    t, cleared = _tracker()
    t.on_connect(NOW)
    t.on_disconnect(NOW + 1)
    assert t.state is LinkState.UNAVAILABLE and t.providers_retained
    assert t.poll(NOW + 30) is LinkState.UNAVAILABLE  # still inside the grace window
    assert t.poll(NOW + 60) is LinkState.UNAVAILABLE
    assert t.on_connect(NOW + 61) is LinkState.UP  # VaM came back
    assert cleared == []  # no clear, so the catalog has no reason to churn
    assert t.providers_retained


def test_a_dead_link_is_swept_to_down_and_clears_once() -> None:
    t, cleared = _tracker()
    t.on_connect(NOW)
    t.on_disconnect(NOW + 1)
    assert t.poll(NOW + 1 + DEFAULT_GRACE_TTL + 1) is LinkState.DOWN
    assert cleared == [1] and not t.providers_retained
    # Idempotent: further polls neither re-clear nor change state.
    assert t.poll(NOW + 500) is LinkState.DOWN
    assert cleared == [1]


def test_heartbeat_silence_promotes_up_to_unavailable() -> None:
    # A crash sends no FIN, so silence is the only signal: UP with no frame -> UNAVAILABLE.
    t, cleared = _tracker(heartbeat_timeout=10.0)
    t.on_connect(NOW)
    assert t.poll(NOW + 5) is LinkState.UP  # inside the window
    assert t.poll(NOW + 20) is LinkState.UNAVAILABLE  # silent too long
    assert cleared == []  # still graced, not cleared


def test_heartbeats_keep_a_slow_link_up() -> None:
    t, _ = _tracker(heartbeat_timeout=10.0)
    t.on_connect(NOW)
    for i in range(1, 6):  # a beat every 5s across 25s -> never promoted
        t.on_heartbeat(NOW + i * 5)
        assert t.poll(NOW + i * 5) is LinkState.UP


def test_reconnect_inside_the_window_cancels_the_sweep() -> None:
    # The reconnect cancels the ORIGINAL grace window: past the deadline it would have fired, a
    # heartbeating link is still UP and nothing was ever cleared.
    t, cleared = _tracker()
    t.on_connect(NOW)
    t.on_disconnect(NOW + 1)
    t.on_connect(NOW + 10)  # back before the TTL
    deadline = NOW + 1 + DEFAULT_GRACE_TTL + 5
    beat = NOW + 10
    while beat < deadline:  # a live link keeps beating
        beat += 5
        t.on_heartbeat(beat)
        assert t.poll(beat) is LinkState.UP
    assert t.poll(deadline) is LinkState.UP  # original window cancelled, never swept
    assert cleared == []


def test_disconnect_while_already_down_is_a_noop() -> None:
    t, cleared = _tracker()
    assert t.state is LinkState.DOWN
    assert t.on_disconnect(NOW) is LinkState.DOWN  # nothing to grace
    assert t.poll(NOW + 1000) is LinkState.DOWN
    assert cleared == []  # never fired: it was never alive


def test_heartbeat_while_unavailable_does_not_revive() -> None:
    # Only a real reconnect revives; a stray frame must not cancel the sweep.
    t, cleared = _tracker()
    t.on_connect(NOW)
    t.on_disconnect(NOW + 1)
    t.on_heartbeat(NOW + 2)
    assert t.state is LinkState.UNAVAILABLE
    assert t.poll(NOW + 1 + DEFAULT_GRACE_TTL + 1) is LinkState.DOWN
    assert cleared == [1]


def test_grace_ttl_is_configurable() -> None:
    t, cleared = _tracker(grace_ttl=5.0)
    t.on_connect(NOW)
    t.on_disconnect(NOW)
    assert t.poll(NOW + 3) is LinkState.UNAVAILABLE
    assert t.poll(NOW + 6) is LinkState.DOWN
    assert cleared == [1]


def test_works_without_an_on_clear_callback() -> None:
    t = LivenessTracker(grace_ttl=1.0)
    t.on_connect(NOW)
    t.on_disconnect(NOW)
    assert t.poll(NOW + 2) is LinkState.DOWN  # must not raise
