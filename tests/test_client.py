"""VamClient async dispatcher: correlation, timeout, close, events - vs an in-memory channel."""

from __future__ import annotations

import asyncio
import struct
from typing import Any

import pytest

from vam_mcp.client import VamClient
from vam_mcp.transport import ProviderStalled, VamTimeout, VamUnavailable
from vam_mcp.wire import Frame, FrameReader, FrameType, encode_frame


class _MemChannel:
    """In-memory duplex: captures sent frames; test injects bytes into the receive side."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self._incoming: asyncio.Queue[bytes] = asyncio.Queue()
        self._closed = False

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def receive(self) -> bytes:
        return await self._incoming.get()

    def inject(self, data: bytes) -> None:
        self._incoming.put_nowait(data)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._incoming.put_nowait(b"")  # unblock receive -> read loop breaks


async def _wait_sent(channel: _MemChannel, n: int = 1) -> None:
    for _ in range(1000):
        if len(channel.sent) >= n:
            return
        await asyncio.sleep(0)
    raise AssertionError("request was not sent")


def _request_id(channel: _MemChannel, index: int = -1) -> str:
    frame = FrameReader().feed(channel.sent[index])[0]
    assert frame.id is not None
    return frame.id


def _response(
    cid: str, *, ok: bool = True, content: Any = None, category: str | None = None
) -> bytes:
    payload: dict[str, Any] = {"ok": ok, "content": content}
    if category is not None:
        payload["category"] = category
    return encode_frame(Frame(type=FrameType.RESPONSE, id=cid, payload=payload))


async def test_call_returns_mapped_response() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    task = asyncio.create_task(client.call("vam_core_get_param", {"name": "x"}))
    await _wait_sent(ch)
    ch.inject(_response(_request_id(ch), content=0.7))
    resp = await asyncio.wait_for(task, 1.0)
    assert resp.ok
    assert resp.content == 0.7
    await client.aclose()


async def test_failure_response_maps_to_typed_error() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    task = asyncio.create_task(client.call("vam_core_x", {}))
    await _wait_sent(ch)
    ch.inject(_response(_request_id(ch), ok=False, category="permission_denied"))
    resp = await asyncio.wait_for(task, 1.0)
    assert not resp.ok
    assert resp.category == "permission_denied"
    await client.aclose()


async def test_call_times_out() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    with pytest.raises(VamTimeout):
        await client.call("vam_core_slow", {}, timeout=0.02)  # no response injected
    await client.aclose()


async def test_channel_close_fails_pending_call() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    task = asyncio.create_task(client.call("vam_core_x", {}))
    await _wait_sent(ch)
    ch.close()  # read loop breaks -> pending call fails
    with pytest.raises(VamUnavailable):
        await asyncio.wait_for(task, 1.0)


async def test_call_after_close_raises_unavailable() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    await client.aclose()
    with pytest.raises(VamUnavailable):
        await client.call("vam_core_x", {})


async def test_event_is_delivered() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    ch.inject(encode_frame(Frame(type=FrameType.EVENT, payload=STALL)))
    event = await asyncio.wait_for(anext(client.events()), 1.0)
    assert isinstance(event, ProviderStalled)
    assert event.host == STALL["host"]
    await client.aclose()


async def test_events_stream_ends_on_close() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    ch.close()
    seen = [e async for e in client.events()]
    assert seen == []


async def test_heartbeat_is_ignored() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    task = asyncio.create_task(client.call("vam_core_ping", {}))
    await _wait_sent(ch)
    cid = _request_id(ch)
    ch.inject(encode_frame(Frame(type=FrameType.HEARTBEAT)))  # keepalive, no dispatch
    ch.inject(_response(cid, content="pong"))
    resp = await asyncio.wait_for(task, 1.0)
    assert resp.content == "pong"
    await client.aclose()


async def test_a_heartbeat_with_RUNTIME_STATUS_is_kept_with_its_age() -> None:
    # P7-05: the bridge reports fps / physicsSpeed / focused in its heartbeat so vam_health can say
    # how fast the simulation is running. The hub keeps the LATEST one, timestamped.
    ch = _MemChannel()
    now = [100.0]
    client = VamClient(ch, clock=lambda: now[0])
    client.start()
    assert client.runtime_status is None  # nothing heard yet: no numbers, not zeros
    status = {"fps": "12", "physicsSpeed": "0.4", "focused": "false"}
    ch.inject(encode_frame(Frame(type=FrameType.HEARTBEAT, payload=status)))
    for _ in range(100):
        if client.runtime_status is not None:
            break
        await asyncio.sleep(0)
    now[0] = 103.5
    rs = client.runtime_status
    assert rs is not None
    assert rs["fps"] == 12.0 and rs["physicsSpeed"] == 0.4 and rs["focused"] is False
    assert rs["ageSeconds"] == pytest.approx(3.5)
    # An EMPTY heartbeat (before the bridge's first window) does not erase the last one.
    ch.inject(encode_frame(Frame(type=FrameType.HEARTBEAT)))
    await asyncio.sleep(0.01)
    assert client.runtime_status is not None
    await client.aclose()


@pytest.mark.parametrize(
    "status",
    [
        {"fps": "NaN", "physicsSpeed": "0.5"},
        {"fps": "60", "physicsSpeed": "inf"},
        {"fps": "-3", "physicsSpeed": "0.5"},
        {"fps": "60", "physicsSpeed": "-0.1"},
        {"fps": "sixty", "physicsSpeed": "0.5"},
        {"physicsSpeed": "0.5"},
    ],
)
async def test_a_POISONED_runtime_status_is_refused(status: dict[str, str]) -> None:
    # The heartbeat is UNTRUSTED input. A NaN or negative rate must never reach vam_health as a
    # number an agent plans waits from.
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    ch.inject(encode_frame(Frame(type=FrameType.HEARTBEAT, payload=status)))
    await asyncio.sleep(0.01)
    assert client.runtime_status is None
    await client.aclose()


async def _status_after(payload: dict[str, Any]) -> dict[str, Any] | None:
    ch = _MemChannel()
    client = VamClient(ch, clock=lambda: 0.0)
    client.start()
    ch.inject(encode_frame(Frame(type=FrameType.HEARTBEAT, payload=payload)))
    await asyncio.sleep(0.01)
    status = client.runtime_status
    await client.aclose()
    return status


async def test_a_STALLED_bridge_measurement_is_recorded_as_stalled_not_dropped() -> None:
    # Review of P7-05: the bridge withholds its numbers when VaM's main thread stopped ticking.
    # Ignoring that heartbeat would leave the LAST good numbers standing as if current.
    status = await _status_after({"measuredAgoSec": "7.5"})
    assert status is not None
    assert status["mainThreadStalled"] is True and status["measuredAgoSec"] == 7.5
    assert "fps" not in status


async def test_an_UNKNOWN_focus_is_absent_not_false() -> None:
    status = await _status_after({"fps": "60", "physicsSpeed": "1"})
    assert status is not None and "focused" not in status


async def test_an_ABSURD_physics_speed_is_refused() -> None:
    assert await _status_after({"fps": "60", "physicsSpeed": "50"}) is None


async def test_aclose_fails_a_pending_call() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    task = asyncio.create_task(client.call("vam_core_x", {}))
    await _wait_sent(ch)
    await client.aclose()  # shutdown path (not the channel-close path)
    with pytest.raises(VamUnavailable):
        await asyncio.wait_for(task, 1.0)


async def test_unknown_id_response_is_ignored() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    ch.inject(_response("never-registered-id", content="stray"))  # no pending future
    # A real call afterwards still works -> the read loop survived the stray RESPONSE.
    task = asyncio.create_task(client.call("vam_core_ping", {}))
    await _wait_sent(ch)
    ch.inject(_response(_request_id(ch), content="pong"))
    resp = await asyncio.wait_for(task, 1.0)
    assert resp.content == "pong"
    await client.aclose()


async def test_duplicate_response_for_same_id_is_ignored() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    task = asyncio.create_task(client.call("vam_core_x", {}))
    await _wait_sent(ch)
    cid = _request_id(ch)
    ch.inject(_response(cid, content="first"))
    ch.inject(_response(cid, content="second"))  # late duplicate -> popped id, no-op
    resp = await asyncio.wait_for(task, 1.0)
    assert resp.content == "first"
    # The loop survived the duplicate; a fresh call still round-trips.
    task2 = asyncio.create_task(client.call("vam_core_y", {}))
    await _wait_sent(ch, 2)
    ch.inject(_response(_request_id(ch), content="ok"))
    assert (await asyncio.wait_for(task2, 1.0)).content == "ok"
    await client.aclose()


async def test_malformed_event_is_dropped_and_loop_survives() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    ch.inject(encode_frame(Frame(type=FrameType.EVENT, payload={"event": "made_up"})))  # unknown
    ch.inject(encode_frame(Frame(type=FrameType.EVENT, payload=STALL)))
    event = await asyncio.wait_for(anext(client.events()), 1.0)  # the good one still arrives
    assert isinstance(event, ProviderStalled)
    await client.aclose()


async def test_start_is_idempotent() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    first = client._read_task
    client.start()  # second start must not spawn a second read loop
    assert client._read_task is first
    await client.aclose()


async def test_second_events_after_close_does_not_hang() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    ch.close()
    assert [e async for e in client.events()] == []  # first consumer drains the sentinel
    # A second consumer must also terminate (re-armed sentinel), not block forever.
    second = await asyncio.wait_for(_drain(client), 1.0)
    assert second == []


async def _drain(client: VamClient) -> list[Any]:
    return [e async for e in client.events()]


async def test_malformed_frame_declares_the_link_dead() -> None:
    # A length-framed stream cannot resync after a bad frame (D-017) -> drop the connection.
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    # A large call timeout so the read-loop shutdown (not the call timeout) resolves the future.
    task = asyncio.create_task(client.call("vam_core_x", {}, timeout=30.0))
    await _wait_sent(ch)
    body = b'{"type": "bogus"}'  # unknown FrameType -> WireError on feed
    ch.inject(struct.pack(">I", len(body)) + body)
    for _ in range(2000):  # pump the loop deterministically (no wall-clock race under CI load)
        if task.done():
            break
        await asyncio.sleep(0)
    with pytest.raises(VamUnavailable):
        await task
    assert not client.connected


async def test_idle_timeout_treats_silence_as_death() -> None:
    # A VaM crash gives no FIN; with a heartbeat contract, no frame within idle_timeout == dead.
    ch = _MemChannel()
    client = VamClient(ch, idle_timeout=0.05)
    client.start()
    task = asyncio.create_task(client.call("vam_core_x", {}, timeout=5.0))
    await _wait_sent(ch)  # nothing is ever injected -> the read loop idles out first
    with pytest.raises(VamUnavailable):
        await asyncio.wait_for(task, 1.0)
    assert not client.connected


async def test_concurrent_calls_correlate_by_id() -> None:
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    t1 = asyncio.create_task(client.call("a", {}))
    t2 = asyncio.create_task(client.call("b", {}))
    await _wait_sent(ch, 2)
    id1 = _request_id(ch, 0)
    id2 = _request_id(ch, 1)
    ch.inject(_response(id2, content="second"))  # respond out of order
    ch.inject(_response(id1, content="first"))
    r1 = await asyncio.wait_for(t1, 1.0)
    r2 = await asyncio.wait_for(t2, 1.0)
    assert r1.content == "first"
    assert r2.content == "second"
    await client.aclose()


async def test_the_unity_heap_figures_ride_the_runtime_status() -> None:
    # Spec 2026-11-20 (perf request 1, bonus): bytes, as integers, from SimpleJSON's strings.
    status = await _status_after(
        {
            "fps": "60",
            "physicsSpeed": "1",
            "monoUsedBytes": "111",
            "monoHeapBytes": "222",
            "allocatedBytes": "333",
            "reservedBytes": "4444444444",
        }
    )
    assert status is not None
    assert status["monoUsedBytes"] == 111 and status["reservedBytes"] == 4444444444
    assert isinstance(status["allocatedBytes"], int)


# Review M16: str.isdigit() accepts superscripts (int() then raises) and non-ASCII digits.
@pytest.mark.parametrize("bad", ["0", "-5", "NaN", "lots", "1.5", "²", "٣"])
async def test_a_bad_heap_figure_is_absent_never_zero(bad: str) -> None:
    status = await _status_after({"fps": "60", "physicsSpeed": "1", "monoUsedBytes": bad})
    assert status is not None and "monoUsedBytes" not in status


# --- perf request G: Unity's own XR state, from the bridge heartbeat --------------------------

_XR = {
    "enabled": "true",
    "loadedDeviceName": "OpenVR",
    "isDeviceActive": "true",
    "isPresent": "true",
    "model": "Oculus Quest3",
    "refreshRate": "90",
    "userPresence": "Present",
    "eyeTextureWidth": "2016",
    "eyeTextureHeight": "2240",
    "eyeTextureResolutionScale": "1.25",
}


async def test_the_xr_state_rides_the_runtime_status_typed() -> None:
    status = await _status_after({"fps": "60", "physicsSpeed": "1", "xr": dict(_XR)})
    assert status is not None
    assert status["xr"] == {
        "enabled": True,
        "loadedDeviceName": "OpenVR",
        "isDeviceActive": True,
        "isPresent": True,
        "model": "Oculus Quest3",
        "refreshRate": 90.0,
        "userPresence": "Present",
        "eyeTextureWidth": 2016,
        "eyeTextureHeight": 2240,
        "eyeTextureResolutionScale": 1.25,
    }


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("enabled", "maybe"),
        ("refreshRate", "NaN"),
        ("refreshRate", "-1"),
        ("eyeTextureWidth", "0"),
        ("eyeTextureWidth", "1.5"),
        ("eyeTextureResolutionScale", "inf"),
        ("userPresence", "Sleeping"),
        ("model", ["not", "text"]),
    ],
)
async def test_a_bad_xr_field_is_dropped_alone(key: str, bad: Any) -> None:
    xr = dict(_XR)
    xr[key] = bad
    status = await _status_after({"fps": "60", "physicsSpeed": "1", "xr": xr})
    assert status is not None
    assert key not in status["xr"]
    assert status["xr"]["loadedDeviceName"] == "OpenVR"


async def test_hostile_xr_text_is_cleaned_and_capped() -> None:
    xr = {"model": "Quest\x00\u202e" + "x" * 10_000, "loadedDeviceName": "Open\x1bVR"}
    status = await _status_after({"fps": "60", "physicsSpeed": "1", "xr": xr})
    assert status is not None
    assert status["xr"]["model"].startswith("Quest")
    assert len(status["xr"]["model"]) <= 80
    assert "\x00" not in status["xr"]["model"] and "\u202e" not in status["xr"]["model"]
    assert "\x1b" not in status["xr"]["loadedDeviceName"]


@pytest.mark.parametrize("junk", ["text", ["a"], 7, {}, {"nothing": "known"}])
async def test_an_xr_block_with_nothing_valid_is_absent(junk: Any) -> None:
    status = await _status_after({"fps": "60", "physicsSpeed": "1", "xr": junk})
    assert status is not None and "xr" not in status


async def test_a_stalled_main_thread_carries_no_xr_state() -> None:
    status = await _status_after({"measuredAgoSec": "9", "xr": dict(_XR)})
    assert status is not None and "xr" not in status


@pytest.mark.parametrize("key", ["monoUsedBytes", "xr"])
async def test_an_oversized_integer_is_dropped_never_drops_the_link(key: str) -> None:
    # Review M-4: int() of a 5000-digit string raises past Python's digit limit, which ended the
    # read loop. A figure that long is not a figure.
    huge = "9" * 5000
    payload: dict[str, Any] = {"fps": "60", "physicsSpeed": "1"}
    payload[key] = {"eyeTextureWidth": huge, "enabled": "true"} if key == "xr" else huge
    status = await _status_after(payload)
    assert status is not None
    assert "monoUsedBytes" not in status
    if key == "xr":
        assert status["xr"] == {"enabled": True}


#: The one event kind the bridge sends (VamMcpBridge.cs), as the wire carries it.
STALL = {
    "event": "plugin_stall",
    "host": "4:atom|4:Girl|plugin#2_X",
    "scope": "atom",
    "atom": "Girl",
    "storable": "plugin#2_X",
    "elapsedMs": "14968",
}


@pytest.mark.parametrize("kind", ["provider_registered", "provider_unregistered", "disconnected"])
async def test_a_removed_event_kind_is_logged_and_delivers_nothing(
    kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Pre-release cleanup A (D3): the bridge only ever sends plugin_stall. A frame of a kind the
    # hub no longer parses is dropped with a log line, and the stream carries on to the next event.
    ch = _MemChannel()
    client = VamClient(ch)
    client.start()
    payload = {"event": kind, "provider_id": "acme", "declarations": [], "reason": "x"}
    with caplog.at_level("ERROR", logger="vam_mcp.client"):
        ch.inject(encode_frame(Frame(type=FrameType.EVENT, payload=payload)))
        ch.inject(encode_frame(Frame(type=FrameType.EVENT, payload=STALL)))
        event = await asyncio.wait_for(anext(client.events()), 1.0)
    assert isinstance(event, ProviderStalled)  # the removed kind delivered nothing before it
    assert "dropping a malformed event frame" in caplog.text
    assert f"unknown event kind {kind!r}" in caplog.text
    await client.aclose()
