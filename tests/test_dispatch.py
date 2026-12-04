"""Pure protocol helpers: request framing + fail-closed event translation.

The bridge sends one event kind, plugin_stall. What the M7 tests here pinned for the bridge's
`provider_registered` (removed: the bridge never sent it) is pinned on the manifest parser, the
one way a plugin's text reaches the hub (tests/test_manifest.py, tests/test_quarantine_chain.py).
"""

from __future__ import annotations

import pytest

from vam_mcp.dispatch import build_request, translate_event
from vam_mcp.transport import ProviderStalled
from vam_mcp.wire import Frame, FrameReader, FrameType, WireError


def test_build_request_round_trips_through_the_codec() -> None:
    cid, data = build_request("vam_core_get_param", {"name": "x"})
    frames = FrameReader().feed(data)
    assert len(frames) == 1
    frame = frames[0]
    assert frame.type is FrameType.REQUEST
    assert frame.id == cid
    assert frame.payload == {"tool": "vam_core_get_param", "arguments": {"name": "x"}}


def test_build_request_ids_are_unique() -> None:
    id_a, _ = build_request("t", {})
    id_b, _ = build_request("t", {})
    assert id_a != id_b


def test_unknown_event_kind_rejected() -> None:
    frame = Frame(type=FrameType.EVENT, payload={"event": "made_up"})
    with pytest.raises(WireError):
        translate_event(frame)


def test_non_event_frame_rejected() -> None:
    with pytest.raises(WireError):
        translate_event(Frame(type=FrameType.HEARTBEAT))


#: Pre-release cleanup A (D3): event kinds the hub once parsed and the bridge never sent. The plugin
#: sweep registers and withdraws providers, with the host identity these events lack.
REMOVED_KINDS = ("provider_registered", "provider_unregistered", "disconnected")


@pytest.mark.parametrize("kind", REMOVED_KINDS)
def test_a_removed_event_kind_is_an_unknown_one(kind: str) -> None:
    payload = {
        "event": kind,
        "provider_id": "acme",
        "declarations": [{"local_name": "go", "declared_permission": "read"}],
        "reason": "vam exited",
    }
    with pytest.raises(WireError, match=f"unknown event kind '{kind}'"):
        translate_event(Frame(type=FrameType.EVENT, payload=payload))


def test_the_one_kind_the_bridge_sends_still_translates() -> None:
    frame = Frame(
        type=FrameType.EVENT,
        payload={
            "event": "plugin_stall",
            "host": "4:atom|4:Girl|plugin#2_X",
            "scope": "atom",
            "atom": "Girl",
            "storable": "plugin#2_X",
            "elapsedMs": "14968",
        },
    )
    event = translate_event(frame)
    assert isinstance(event, ProviderStalled) and event.elapsed_ms == 14968


@pytest.mark.parametrize("elapsed", ["soon", "1.5", "1e400", [1], {"ms": 1}])
def test_a_malformed_elapsed_time_is_a_wire_error_not_a_crash(elapsed: object) -> None:
    # G-059: int() raised ValueError, which VamClient._route does not catch (it drops WireError).
    frame = Frame(
        type=FrameType.EVENT,
        payload={"event": "plugin_stall", "host": "h", "elapsedMs": elapsed},
    )
    with pytest.raises(WireError, match="elapsedMs"):
        translate_event(frame)
