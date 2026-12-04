# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-1: the in-memory MCP client the tests drive a hub ``Server`` with.

SDK 2.x removed ``mcp.shared.memory.create_connected_server_and_client_session``; its replacement
is ``mcp.Client(server, mode=...)``. ``legacy`` is the initialize-handshake era Claude Code speaks
today, so it is the default here; tests/test_dual_era.py runs the hub's essential behaviour in BOTH
eras.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
from mcp import Client
from mcp.shared.message import SessionMessage

LEGACY = "legacy"
MODERN = "auto"  # discovers the 2026-07-28 era against an in-process 2.x server


@asynccontextmanager
async def connect(
    server: Any,
    mode: str = LEGACY,
    *,
    raise_exceptions: bool = False,
    message_handler: Any = None,
    over_wire: bool = False,
) -> AsyncIterator[Client]:
    """``raise_exceptions`` makes an exception RAISED inside a server handler fail the caller,
    instead of becoming an error message -- how a test proves a path RETURNS its errors.
    ``message_handler`` receives the server's notifications (legacy era; P0-4).

    ``over_wire`` serves through ``server.run`` -- the JSON-RPC dispatcher the daemon uses --
    instead of the SDK's in-process shortcut, which for a modern client is a DIRECT dispatcher
    with no JSON-RPC at all (review of P1-3: a modern-wire regression would pass every in-process
    test)."""
    target = _wire(server) if over_wire else server
    async with Client(
        target, mode=mode, raise_exceptions=raise_exceptions, message_handler=message_handler
    ) as client:
        yield client


@asynccontextmanager
async def _wire(server: Any) -> AsyncIterator[Any]:
    """A client transport onto ``server.run`` over memory streams (the daemon's dispatcher path)."""
    from vam_mcp.server import initialization_options

    c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage | Exception](16)
    s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](16)
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.run, c2s_recv, s2c_send, initialization_options(server))
        yield (s2c_recv, c2s_send)
        tg.cancel_scope.cancel()
