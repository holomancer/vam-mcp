# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Drives the hub's real VaM listener with frozen handshake frames and records what a peer sees.

The update-only link (1.2 spec C, D-094) moved the protocol check after the proof, the freshness
check and the single-use nonce. Its promise is that a peer that fails any of those sees EXACTLY
what 1.1 showed it: the same refusal reason, the same log line, no ack, the connection closed.
`tests/fixtures/update_only/refusals-1.1.json` holds what 1.1 did for each case, captured with
this driver from code whose `auth.py`, `net.py` and `link_diagnosis.py` were byte-identical to
the 1.1.0 release (615cdcb0); `tests/test_update_link.py` replays the same frozen frames against
the code as it is now and compares.

Everything a peer can observe is recorded per case: the bytes it received before the hub hung up
(none, for a refusal), whether the hub hung up, whether the session handler ran, the refusal the
hub recorded (reason, the protocol the peer claimed, the explainer's detail), every line the
listener logged, and what the refusal explainer was given. The clock, the token and the hub's own
ack nonce are fixed, so every run of one case makes the same bytes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from vam_mcp import auth
from vam_mcp.wire import Frame, FrameType, encode_frame

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "update_only"
REFUSALS_FIXTURE = FIXTURES / "refusals-1.1.json"

#: The hub's token in every case (a case may run a hub with no token at all: "hub_token": "").
TOKEN = "update-only-fixture-token"
#: The protocol the hub speaks in every case, and the one a peer on another build speaks.
HUB_PROTOCOL = "1"
OTHER_PROTOCOL = "2"
#: The hub's clock, and a timestamp that is fresh against it.
NOW = 1_700_000_000.0
TS = "1700000000.000"
#: What the hub's ack carries as its own nonce (`auth.generate_nonce`, pinned for the bytes).
HUB_NONCE = "frozen-hub-nonce"

#: How long a dial waits for the hub to answer or hang up.
READ_DEADLINE_S = 3.0
#: How long closing a listener may take. Since Python 3.12 `wait_closed` waits for every open
#: connection, so a hub that never hangs up on one would stall the test -- and the mutation sweep
#: running it, for hours (security wave A, round 2). It must fail it instead.
CLOSE_DEADLINE_S = 5.0


async def close_listener(server: asyncio.Server) -> None:
    """Stop ``server`` and wait, at most `CLOSE_DEADLINE_S`, for its connections to end."""
    server.close()
    await asyncio.wait_for(server.wait_closed(), CLOSE_DEADLINE_S)


def handshake(
    protocol: object = HUB_PROTOCOL,
    *,
    nonce: object = "frozen-peer-nonce-0",
    ts: object = TS,
    role: object = "vam",
    token: str = TOKEN,
    proof: object = None,
    drop: tuple[str, ...] = (),
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """A handshake as the plugin builds it (`BuildHandshake`'s key order), proving ``token`` over
    ``nonce.ts`` unless ``proof`` is given; ``drop`` leaves keys out."""
    if proof is None:
        proof = auth.prove_token(token, f"{nonce}.{ts}")
    payload: dict[str, object] = {
        "protocol": protocol,
        "role": role,
        "nonce": nonce,
        "ts": ts,
        "proof": proof,
    }
    payload.update(extra or {})
    return {k: v for k, v in payload.items() if k not in drop}


def frame_bytes(payload: Mapping[str, object], kind: FrameType = FrameType.HANDSHAKE) -> bytes:
    return encode_frame(Frame(type=kind, payload=dict(payload)))


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.INFO:
            self.lines.append(f"{record.levelname}: {record.getMessage()}")


@contextlib.contextmanager
def _listener_log() -> Iterator[_Lines]:
    logger = logging.getLogger("vam_mcp.net")
    lines = _Lines()
    old = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(lines)
    try:
        yield lines
    finally:
        logger.removeHandler(lines)
        logger.setLevel(old)


async def _dial(port: int, data: bytes) -> tuple[bytes, bool]:
    """Send ``data``; return what came back before the hub hung up, and whether it did."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    got = b""
    closed = False
    try:
        writer.write(data)
        await writer.drain()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + READ_DEADLINE_S
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                chunk = await asyncio.wait_for(reader.read(65536), remaining)
            except TimeoutError:
                break
            except OSError:
                closed = True
                break
            if not chunk:
                closed = True
                break
            got += chunk
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), CLOSE_DEADLINE_S)
    return got, closed


SessionHandler = Callable[[Any], Awaitable[None]]


async def observe(
    frame: bytes,
    *,
    setup: tuple[bytes, ...] = (),
    hub_token: str = TOKEN,
    serve_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one case against a fresh listener: dial each ``setup`` frame first (what they do is not
    recorded, and the refusal record is cleared after them), then ``frame``, and return what the
    peer and the hub's log saw. ``serve_kwargs`` go to `serve_vam` as they are."""
    from vam_mcp.link_diagnosis import REFUSALS
    from vam_mcp.net import serve_vam

    entered: list[bool] = []

    async def handler(_client: Any) -> None:
        entered.append(True)  # returns at once: the hub then hangs up, so the dial sees EOF

    explained: list[dict[str, object]] = []

    def explain(payload: Mapping[str, object]) -> str:
        explained.append(dict(payload))
        return "the explainer's sentence."

    verifier = auth.HandshakeVerifier(hub_token, HUB_PROTOCOL, clock=lambda: NOW)
    REFUSALS.clear()
    with mock.patch.object(auth, "generate_nonce", lambda: HUB_NONCE):
        server = await serve_vam(
            handler,
            port=0,
            verifier=verifier,
            protocol=HUB_PROTOCOL,
            explain_refusal=explain,
            **dict(serve_kwargs or {}),
        )
        try:
            port = server.sockets[0].getsockname()[1]
            for data in setup:
                await _dial(port, data)
            REFUSALS.clear()
            entered.clear()
            explained.clear()
            with _listener_log() as lines:
                received, closed = await _dial(port, frame)
                # The refusal is recorded after the explainer, in the accept path: let it finish.
                await asyncio.sleep(0.05)
            last = REFUSALS.last
        finally:
            REFUSALS.clear()
            await close_listener(server)
    return {
        "received": received.hex(),
        "closed": closed,
        "handlerEntered": bool(entered),
        "refusal": (
            None
            if last is None
            else {"reason": last.reason, "peerProtocol": last.peer_protocol, "detail": last.detail}
        ),
        "log": lines.lines,
        "explained": explained,
    }


# --- the cases ------------------------------------------------------------------------------------


def _n(i: int) -> str:
    return f"frozen-peer-nonce-{i}"


def _other_token_proof(i: int) -> str:
    return auth.prove_token("not-the-hubs-token", f"{_n(i)}.{TS}")


def cases() -> list[dict[str, Any]]:
    """Every case: a name, the frame (hex), any setup frames (hex), the hub's token, and
    ``proven``: the frame proves the hub's token, is fresh, its nonce unused and its protocol a
    plain word -- the ONLY inputs whose outcome 1.2 changes (an update-only link instead of a
    refusal)."""
    other, equal = OTHER_PROTOCOL, HUB_PROTOCOL
    rows: list[tuple[str, dict[str, object], tuple[dict[str, object], ...], str, bool]] = [
        # The protocol this hub speaks: 1.2 changes nothing here.
        ("equal_proven", handshake(equal, nonce=_n(1)), (), TOKEN, False),
        ("equal_wrong_role", handshake(equal, nonce=_n(2), role="attacker"), (), TOKEN, False),
        ("equal_no_credential", handshake(equal, drop=("nonce", "ts", "proof")), (), TOKEN, False),
        (
            "equal_token_only",
            handshake(equal, drop=("nonce", "ts", "proof"), extra={"token": TOKEN}),
            (),
            TOKEN,
            False,
        ),
        ("equal_malformed_proof", handshake(equal, nonce=5, proof="x"), (), TOKEN, False),
        (
            "equal_wrong_proof",
            handshake(equal, nonce=_n(3), proof=_other_token_proof(3)),
            (),
            TOKEN,
            False,
        ),
        (
            "equal_non_ascii_proof",
            handshake(equal, nonce=_n(4), proof="é" * 64),
            (),
            TOKEN,
            False,
        ),
        ("equal_stale_ts", handshake(equal, nonce=_n(5), ts="1699999000.000"), (), TOKEN, False),
        ("equal_unreadable_ts", handshake(equal, nonce=_n(6), ts="yesterday"), (), TOKEN, False),
        (
            "equal_replayed_nonce",
            handshake(equal, nonce=_n(7)),
            (handshake(equal, nonce=_n(7)),),
            TOKEN,
            False,
        ),
        (
            "equal_hub_token_not_provisioned",
            handshake(equal, nonce=_n(8), token=""),
            (),
            "",
            False,
        ),
        # Another protocol. 1.1 said "protocol mismatch" to all of these; 1.2 still does, except
        # to the proven one.
        ("other_proven", handshake(other, nonce=_n(20)), (), TOKEN, True),
        (
            "other_wrong_proof",
            handshake(other, nonce=_n(21), proof=_other_token_proof(21)),
            (),
            TOKEN,
            False,
        ),
        ("other_no_credential", handshake(other, drop=("nonce", "ts", "proof")), (), TOKEN, False),
        (
            "other_token_only",
            handshake(other, drop=("nonce", "ts", "proof"), extra={"token": TOKEN}),
            (),
            TOKEN,
            False,
        ),
        ("other_malformed_proof", handshake(other, nonce=5, proof="x"), (), TOKEN, False),
        ("other_proof_without_ts", handshake(other, nonce=_n(22), drop=("ts",)), (), TOKEN, False),
        (
            "other_non_ascii_proof",
            handshake(other, nonce=_n(23), proof="é" * 64),
            (),
            TOKEN,
            False,
        ),
        ("other_wrong_role", handshake(other, nonce=_n(24), role="hub"), (), TOKEN, False),
        ("other_missing_role", handshake(other, nonce=_n(25), drop=("role",)), (), TOKEN, False),
        ("other_stale_ts", handshake(other, nonce=_n(26), ts="1699999000.000"), (), TOKEN, False),
        ("other_future_ts", handshake(other, nonce=_n(27), ts="1700000100.000"), (), TOKEN, False),
        ("other_unreadable_ts", handshake(other, nonce=_n(28), ts="yesterday"), (), TOKEN, False),
        (
            "other_replayed_nonce_after_an_equal_link",
            handshake(other, nonce=_n(29)),
            (handshake(equal, nonce=_n(29)),),
            TOKEN,
            False,
        ),
        (
            "other_replayed_frame",
            handshake(other, nonce=_n(30)),
            (handshake(other, nonce=_n(30)),),
            TOKEN,
            False,
        ),
        (
            "other_hub_token_not_provisioned",
            handshake(other, nonce=_n(31), token=""),
            (),
            "",
            False,
        ),
        # Proven, fresh, unused nonce, but no plain protocol word: refused as 1.1 did.
        ("protocol_missing", handshake(nonce=_n(40), drop=("protocol",)), (), TOKEN, False),
        ("protocol_a_number", handshake(2, nonce=_n(41)), (), TOKEN, False),
        ("protocol_empty", handshake("", nonce=_n(42)), (), TOKEN, False),
        ("protocol_hostile_text", handshake("2\n<b>x</b>", nonce=_n(43)), (), TOKEN, False),
        ("protocol_too_long", handshake("2" * 40, nonce=_n(44)), (), TOKEN, False),
        ("protocol_a_list", handshake(["2"], nonce=_n(45)), (), TOKEN, False),
    ]
    out: list[dict[str, Any]] = []
    for name, payload, setup, hub_token, proven in rows:
        out.append(
            {
                "name": name,
                "payload": payload,
                "frame": frame_bytes(payload).hex(),
                "setup": [frame_bytes(p).hex() for p in setup],
                "hubToken": hub_token,
                "proven": proven,
            }
        )
    # Not a handshake at all: the listener's own refusal, before any verifier.
    event = {"event": "update_requested", "mode": "apply"}
    out.append(
        {
            "name": "first_frame_an_update_request",
            "payload": event,
            "frame": frame_bytes(event, FrameType.EVENT).hex(),
            "setup": [],
            "hubToken": TOKEN,
            "proven": False,
        }
    )
    return out


async def observe_case(
    case: Mapping[str, Any], serve_kwargs: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    return await observe(
        bytes.fromhex(case["frame"]),
        setup=tuple(bytes.fromhex(s) for s in case["setup"]),
        hub_token=case["hubToken"],
        serve_kwargs=serve_kwargs,
    )


def load_frozen() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(REFUSALS_FIXTURE.read_text(encoding="utf-8"))
    return doc
