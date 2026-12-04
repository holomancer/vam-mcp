# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A hub that is shutting down must EXIT, even while VaM is still connected.

THE INCIDENT (2026-11-13, found live). The shared hub went idle, logged "no sessions for 120s:
shutting down" -- and never logged "vam-mcp hub stopped". The process stayed alive for over an hour
holding VaM's authenticated link. A new hub started on the freed port and VaM never dialled it,
because as far as VaM knew it was still connected. Every session saw `waiting_for_vam` while VaM
sat running, and the only way out was killing the zombie by hand.

THE CAUSE. `running_hub`'s teardown closes the VaM listener and then awaits `wait_closed()` with no
bound. Since Python 3.12, `Server.wait_closed()` waits for every OPEN connection, and the VaM link
is exactly the connection that never closes on its own: the plugin keeps it open for as long as
VaM runs. The session-side server had this same bug (`test_shared_hub.py`,
`TestStoppingWithSessionsAttached`); the VaM-side listener never got the fix.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import runtime
from vam_mcp.auth import generate_nonce, generate_token, prove_token
from vam_mcp.operator_config import ENV_SELF_PROVISION
from vam_mcp.shared_hub import ENV_STATE_DIR
from vam_mcp.wire import Frame, FrameType, encode_frame

# Generous next to the hub's own grace period, tiny next to "forever" (the bug's value).
EXIT_DEADLINE_S = 15.0


async def _dial_in_as_vam(
    port: int, token: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Authenticate exactly as the plugin does, and wait for the hub's ack: a PROVEN live link."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    nonce, ts = generate_nonce(), str(time.time())
    payload = {
        "protocol": runtime.PROTOCOL_VERSION,
        "role": "vam",
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(token, f"{nonce}.{ts}"),
    }
    writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=payload)))
    await writer.drain()
    # The hub answers a nonce with its own proof. Bytes back = the handshake was ACCEPTED (a refusal
    # is a bare hang-up, which would read as b"" here and fail the assertion below).
    first = await asyncio.wait_for(reader.read(1), 5.0)
    assert first != b"", "the hub refused the test's handshake; the test proves nothing"
    return reader, writer


async def _drain_until_eof(reader: asyncio.StreamReader) -> None:
    # Like the plugin: never answer, just keep the link open until the hub closes it.
    while await reader.read(4096):
        pass


async def test_a_connection_that_IGNORES_close_is_aborted_after_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review Minor 7: close() is a request -- a transport with unflushed data finishes writing
    # first, and that can be forever on a stuck peer. After the grace, abort what is left.
    from vam_mcp import net

    accepted = asyncio.Event()

    async def handler(client: Any) -> None:
        accepted.set()
        while client.connected:  # a live session: it ends when the link does
            await asyncio.sleep(0.01)

    server = await net.serve_vam(handler, port=0, verifier=None)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await asyncio.wait_for(accepted.wait(), 5.0)
    monkeypatch.setattr(
        asyncio.StreamWriter, "close", lambda self: None
    )  # a close that does nothing
    try:
        await asyncio.wait_for(net.close_vam_server(server, grace=0.2), 5.0)
        try:
            data = await asyncio.wait_for(reader.read(1), 5.0)
        except ConnectionError:
            data = b""  # an abort can arrive as a reset rather than EOF: either way, cut
        assert data == b"", "the stuck connection was never cut"
    finally:
        monkeypatch.undo()
        writer.close()


async def test_a_hub_shutting_down_with_VaM_CONNECTED_exits_and_hangs_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "attach_coordination", lambda _hub, _env: None)
    token = generate_token()
    env = {
        runtime.ENV_TOKEN: token,
        ENV_SELF_PROVISION: "false",
        ENV_STATE_DIR: str(tmp_path),
    }

    hub_cm = runtime.running_hub(env=env, port=0)
    running = await hub_cm.__aenter__()
    reader, writer = await _dial_in_as_vam(running.vam_port, token)
    eof = asyncio.ensure_future(_drain_until_eof(reader))
    exiting = asyncio.ensure_future(hub_cm.__aexit__(None, None, None))
    try:
        done, _ = await asyncio.wait({exiting}, timeout=EXIT_DEADLINE_S)
        assert exiting in done, "the hub never finished shutting down while VaM was connected"
        exiting.result()
        # VaM was HUNG UP ON, so its plugin redials -- and reaches whichever hub is current.
        await asyncio.wait_for(eof, 5.0)
    finally:
        eof.cancel()
        writer.close()
        if not exiting.done():
            exiting.cancel()
