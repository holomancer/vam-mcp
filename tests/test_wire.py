"""Wire codec: length-framing + JSON round-trip, partial/batched reassembly, guards."""

from __future__ import annotations

import struct

import pytest

from vam_mcp.wire import (
    MAX_FRAME_BYTES,
    Frame,
    FrameReader,
    FrameType,
    WireError,
    encode_frame,
)


def test_round_trip_each_frame_type() -> None:
    reader = FrameReader()
    for ft in FrameType:
        frame = Frame(type=ft, id="x", payload={"k": 1})
        assert reader.feed(encode_frame(frame)) == [frame]


def test_partial_frame_then_completed() -> None:
    frame = Frame(type=FrameType.REQUEST, id="1", payload={"tool": "vam_core_ping", "args": {}})
    data = encode_frame(frame)
    reader = FrameReader()
    assert reader.feed(data[:3]) == []  # partial length prefix
    assert reader.feed(data[3:10]) == []  # partial body
    assert reader.feed(data[10:]) == [frame]  # completes


def test_multiple_frames_in_one_feed() -> None:
    a = Frame(type=FrameType.EVENT, payload={"e": "a"})
    b = Frame(type=FrameType.HEARTBEAT)
    reader = FrameReader()
    assert reader.feed(encode_frame(a) + encode_frame(b)) == [a, b]


def test_byte_by_byte_reassembly() -> None:
    frame = Frame(type=FrameType.RESPONSE, id="9", payload={"ok": True})
    reader = FrameReader()
    out: list[Frame] = []
    for byte in encode_frame(frame):
        out.extend(reader.feed(bytes([byte])))
    assert out == [frame]


def test_reader_keeps_leftover_after_a_full_frame() -> None:
    a = Frame(type=FrameType.EVENT, payload={"n": 1})
    b = Frame(type=FrameType.EVENT, payload={"n": 2})
    whole = encode_frame(a) + encode_frame(b)
    reader = FrameReader()
    # feed the first frame + one byte of the second -> only the first decodes, remainder buffered
    first = reader.feed(whole[: len(encode_frame(a)) + 1])
    assert first == [a]
    assert reader.feed(whole[len(encode_frame(a)) + 1 :]) == [b]


def test_oversized_declared_length_rejected() -> None:
    bad = struct.pack(">I", MAX_FRAME_BYTES + 1) + b"x"
    with pytest.raises(WireError):
        FrameReader().feed(bad)


def test_malformed_body_rejected() -> None:
    body = b"not json"
    bad = struct.pack(">I", len(body)) + body
    with pytest.raises(WireError):
        FrameReader().feed(bad)


def test_unknown_frame_type_rejected() -> None:
    body = b'{"type": "bogus", "id": null, "payload": {}}'
    bad = struct.pack(">I", len(body)) + body
    with pytest.raises(WireError):
        FrameReader().feed(bad)


def test_encode_rejects_oversized_payload() -> None:
    huge = Frame(type=FrameType.EVENT, payload={"x": "y" * MAX_FRAME_BYTES})
    with pytest.raises(WireError):
        encode_frame(huge)


def test_non_dict_payload_rejected() -> None:
    body = b'{"type": "event", "id": null, "payload": [1, 2, 3]}'
    bad = struct.pack(">I", len(body)) + body
    with pytest.raises(WireError):
        FrameReader().feed(bad)


def test_non_string_id_rejected() -> None:
    body = b'{"type": "request", "id": 42, "payload": {}}'
    bad = struct.pack(">I", len(body)) + body
    with pytest.raises(WireError):
        FrameReader().feed(bad)


def test_zero_length_frame_rejected() -> None:
    bad = struct.pack(">I", 0)  # declared 0-length body -> empty body -> malformed
    with pytest.raises(WireError):
        FrameReader().feed(bad)


def test_absent_payload_defaults_to_empty_dict() -> None:
    body = b'{"type": "heartbeat", "id": null}'
    frames = FrameReader().feed(struct.pack(">I", len(body)) + body)
    assert frames == [Frame(type=FrameType.HEARTBEAT, id=None, payload={})]


def test_large_valid_frame_round_trips() -> None:
    frame = Frame(type=FrameType.EVENT, payload={"blob": "z" * 100_000})
    assert FrameReader().feed(encode_frame(frame)) == [frame]
