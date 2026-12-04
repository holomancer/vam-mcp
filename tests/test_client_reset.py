# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM closing ABRUPTLY is an ordinary disconnect, not a crash.

Found live 2026-11-13: when VaM was killed (or crashed), Windows reported the socket as reset
(`ConnectionResetError: [WinError 64]`). The read loop let that escape, so it died with "read loop
crashed", and `aclose()` -- joining that task -- re-raised it out of the connection handler as
asyncio's "Unhandled exception in client_connected_cb". A VaM that goes away is the most ordinary
event this link has; it must end the session the same way a clean EOF does.
"""

from __future__ import annotations

import asyncio

import pytest

from vam_mcp.client import VamClient
from vam_mcp.transport import VamUnavailable


class _ResettingChannel:
    """The peer vanishes: the first receive raises what Windows raises for a killed VaM."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.sent: list[bytes] = []
        self.released = asyncio.Event()

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def receive(self) -> bytes:
        await self.released.wait()
        raise self.error

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError(64, "The specified network name is no longer available"),
        ConnectionAbortedError(10053, "aborted"),
        OSError(64, "The specified network name is no longer available"),
    ],
)
async def test_a_RESET_link_closes_cleanly_and_fails_pending_calls(error: OSError) -> None:
    channel = _ResettingChannel(error)
    client = VamClient(channel)
    client.start()
    pending = asyncio.create_task(client.call("vam_core_x", {}))
    for _ in range(100):
        if channel.sent:
            break
        await asyncio.sleep(0)
    assert channel.sent, "the call was never sent"

    channel.released.set()  # VaM goes away

    # The caller hears the link is gone, typed -- not a hang, not a raw socket error.
    with pytest.raises(VamUnavailable):
        await asyncio.wait_for(pending, 2.0)
    assert not client.connected
    # And shutting the client down afterwards is quiet: this is the call that re-raised live.
    await asyncio.wait_for(client.aclose(), 2.0)


async def test_ANY_read_loop_crash_stays_out_of_aclose() -> None:
    # Review Minor 10: the read loop's crash is already logged where it happens; re-raising it
    # out of aclose() is what surfaced as asyncio's "Unhandled exception in client_connected_cb".
    channel = _ResettingChannel(RuntimeError("a bug, not a socket error"))
    client = VamClient(channel)
    client.start()
    channel.released.set()
    for _ in range(100):
        if not client.connected:
            break
        await asyncio.sleep(0)
    await asyncio.wait_for(client.aclose(), 2.0)
