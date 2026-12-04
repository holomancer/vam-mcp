# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The VaM<->hub wire protocol: length-framed, correlation-id-multiplexed frames (D-017).

VaM dials outbound to the hub (D-017); over that one connection the hub issues requests and receives
responses + unsolicited events, so the wire is a persistent bidirectional channel with:

* **length-prefixed framing** - a 4-byte big-endian length + a JSON payload; BCL-3.5-implementable
  on VaM's side (no WebSocket: `ClientWebSocket` is .NET-4.5+, absent in Mono-2.0/.NET-3.5, D-017);
* **correlation ids** matching each response to its request; unsolicited frames (events, heartbeat)
  carry no request id.

This module is the pure codec + frame model - **no sockets** (that is the P1-05 socket layer). It is
unit-testable against an in-memory byte buffer.

VaM-side (Mono-2.0/.NET-3.5) contract: read the length as 4 **big-endian** bytes assembled manually
(`BinaryReader.ReadInt32` is little-endian; use `IPAddress.NetworkToHostOrder` or reverse), UTF-8 +
SimpleJSON for the envelope. A `WireError` is **connection-fatal** - a length-prefixed stream cannot
resync after a bad frame, so the read loop must **drop the connection**, never retry `feed` on the
same buffer.
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

_LEN = struct.Struct(">I")  # 4-byte big-endian length prefix
MAX_FRAME_BYTES = 8 * 1024 * 1024  # 8 MiB cap - reject oversized frames (anti-DoS)


class FrameType(StrEnum):
    HANDSHAKE = "handshake"  # first frame on a connection (mutual auth, P1-07)
    REQUEST = "request"  # hub -> VaM tool call (carries a correlation id)
    RESPONSE = "response"  # VaM -> hub result (echoes the request id)
    EVENT = "event"  # VaM -> hub unsolicited (provider (de)register, disconnect)
    PROGRESS = "progress"  # VaM -> hub multi-frame op progress (echoes the request id)
    HEARTBEAT = "heartbeat"  # either direction - liveness (a crash gives no FIN, D-017)


@dataclass
class Frame:
    """One wire frame. ``id`` is the correlation id for request/response/progress; else ``None``."""

    type: FrameType
    id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


class WireError(RuntimeError):
    """A malformed or oversized frame on the wire."""


def encode_frame(frame: Frame) -> bytes:
    body = json.dumps({"type": frame.type.value, "id": frame.id, "payload": frame.payload})
    raw = body.encode("utf-8")
    if len(raw) > MAX_FRAME_BYTES:
        raise WireError(f"frame {len(raw)} bytes exceeds cap {MAX_FRAME_BYTES}")
    return _LEN.pack(len(raw)) + raw


#: What `updateState` may say (update-channel spec 7.4.2; the bridge words each one itself).
UPDATE_STATES = ("available", "staged", "applied", "failed")
#: The longest `latestRelease` sent. The bridge ignores a longer one too.
MAX_RELEASE_CHARS = 20
_RELEASE = re.compile(r"[0-9]+(?:\.[0-9]+)*", re.ASCII)


@dataclass(frozen=True)
class UpdateNews:
    """Something is behind: a release ``latest_release`` (a plain version), and where the plugin
    update stands (``update_state``, one of :data:`UPDATE_STATES`)."""

    latest_release: str
    update_state: str


def _sendable(news: UpdateNews) -> bool:
    """Digits and dots, at most :data:`MAX_RELEASE_CHARS`, and a known state: the only shape of
    news that reaches the bridge, whatever made it (the same gate the bridge applies)."""
    return (
        news.update_state in UPDATE_STATES
        and len(news.latest_release) <= MAX_RELEASE_CHARS
        and _RELEASE.fullmatch(news.latest_release) is not None
    )


def hub_status_frame(ai_sessions: int, *, update: UpdateNews | None = None) -> Frame:
    """Spec 9b: how many AI sessions are using the hub, for VaM's setup screen; and, only when
    something is behind, `latestRelease` + `updateState` for the one line in VaM's message log
    (update-channel spec 7.4.2).

    A HEARTBEAT, never a request: the bridge answers nothing for it (after the handshake it
    dispatches only requests). A COUNT and nothing else about sessions: the bridge has no use for
    who is attached, and a frame that never carries it cannot leak it into VaM's log. The update
    fields are a version and a fixed word, never other text.
    """
    payload: dict[str, Any] = {"aiSessions": max(0, int(ai_sessions))}
    if update is not None and _sendable(update):
        payload["latestRelease"] = update.latest_release
        payload["updateState"] = update.update_state
    return Frame(type=FrameType.HEARTBEAT, payload=payload)


def _decode_body(body: bytes) -> Frame:
    try:
        obj: Any = json.loads(body)
        ftype = FrameType(obj["type"])
        fid = obj.get("id")
        payload = obj.get("payload")
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        raise WireError(f"malformed frame: {exc}") from exc
    # Shape-validate against the annotations (the base parser is security-critical): a hostile peer
    # must not hand downstream a non-string id or a non-object payload.
    if fid is not None and not isinstance(fid, str):
        raise WireError(f"frame id must be a string or null, got {type(fid).__name__}")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise WireError(f"frame payload must be an object, got {type(payload).__name__}")
    return Frame(type=ftype, id=fid, payload=payload)


class FrameReader:
    """Accumulates bytes off a stream and yields complete frames (handles partial + batched)."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def pending_bytes(self) -> bytes:
        """The unconsumed trailing bytes (a partial next frame) held after the last ``feed``.

        Used to hand off leftover bytes when a reader is retired mid-stream (e.g. the accept-loop
        handshake reader passing the post-handshake tail to the session reader).
        """
        return bytes(self._buf)

    def feed(self, data: bytes) -> list[Frame]:
        self._buf.extend(data)
        frames: list[Frame] = []
        while len(self._buf) >= _LEN.size:
            (length,) = _LEN.unpack_from(self._buf)
            if length > MAX_FRAME_BYTES:
                raise WireError(f"declared frame length {length} exceeds cap {MAX_FRAME_BYTES}")
            if len(self._buf) < _LEN.size + length:
                break  # partial frame - wait for more bytes
            body = bytes(self._buf[_LEN.size : _LEN.size + length])
            del self._buf[: _LEN.size + length]
            frames.append(_decode_body(body))
        return frames
