# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-3 (audit 01 I6): a long tool call sends progress notifications, in both protocol eras.

Several calls hold a tool call open for a long time: a heavy scene load (minutes),
`vam_lease acquire` waiting up to 120 s, plugin `pending` polling, `wait_until`, installs.
They sent nothing, so a client could not tell a slow call from a hung one. Every call now
carries a heartbeat while it is open: elapsed seconds, strictly increasing (the spec's MUST),
and nothing after the result (the other MUST). Claude Code shows the latest one; it does not
extend the client's timeout.
"""

from __future__ import annotations

from typing import Any

import anyio
import pytest
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import _with_progress, build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import LEGACY, MODERN, connect
from vam_mcp.transport import VamResponse

ERAS = pytest.mark.parametrize("mode", [LEGACY, MODERN])
GET = {"atom": "Person", "storable": "geometry", "param": "scale"}
TICK = 0.05


def _server(delay: float, interval: float = TICK) -> tuple[Any, SerialOpQueue]:
    t = MockVamTransport()

    async def handler(_a: dict[str, object]) -> VamResponse:
        await anyio.sleep(delay)
        return VamResponse(ok=True, content=1.0)

    t.on_call("get_param", handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0, registry=registry
    )
    router = HubRouter(disp, registry)
    return build_gated_server(
        router, principal="p", client_id="c", progress_interval=interval
    ), queue


class _Progress:
    def __init__(self) -> None:
        self.updates: list[tuple[float, float | None, str | None]] = []

    async def __call__(self, progress: float, total: float | None, message: str | None) -> None:
        self.updates.append((progress, total, message))


async def _call(
    mode: str, delay: float, *, listen: bool = True, interval: float = TICK
) -> tuple[Any, _Progress, int]:
    """Make one call; return its result, the progress seen, and how many had arrived AT return.

    Over the JSON-RPC wire the daemon serves (``over_wire``), and with the NEGOTIATED era asserted:
    in-process, a modern client never touches JSON-RPC at all (review of P1-3).
    """
    server, queue = _server(delay, interval)
    seen = _Progress()
    try:
        # A deadline, so a heartbeat that never stops FAILS here instead of hanging the run.
        with anyio.fail_after(10):
            async with connect(server, mode, raise_exceptions=True, over_wire=True) as client:
                assert (client.protocol_version in MODERN_PROTOCOL_VERSIONS) is (mode == MODERN)
                res = await client.call_tool(
                    "vam_core_get_param", GET, progress_callback=seen if listen else None
                )
                at_return = len(seen.updates)
                await anyio.sleep(TICK * 6)  # anything still ticking would arrive now
    finally:
        await queue.aclose()
    return res, seen, at_return


@ERAS
async def test_a_long_call_reports_increasing_progress_naming_the_tool(mode: str) -> None:
    res, seen, _ = await _call(mode, delay=TICK * 8)
    assert res.is_error is False
    assert len(seen.updates) >= 3
    values = [p for p, _total, _msg in seen.updates]
    assert all(b > a for a, b in zip(values, values[1:], strict=False))  # MUST increase
    assert all(msg is not None and "vam_core_get_param" in msg for _p, _t, msg in seen.updates)


@ERAS
async def test_progress_stops_when_the_call_completes(mode: str) -> None:
    _res, seen, at_return = await _call(mode, delay=TICK * 5)
    assert at_return >= 1  # the test can see progress at all
    assert len(seen.updates) == at_return  # and none after the result


@ERAS
async def test_a_quick_call_sends_none(mode: str) -> None:
    # A long interval, so a slow machine's pause before the reply cannot produce a tick.
    _res, seen, _ = await _call(mode, delay=0.0, interval=1.0)
    assert seen.updates == []


@ERAS
async def test_a_client_that_asked_for_none_still_gets_its_result(mode: str) -> None:
    res, _seen, _ = await _call(mode, delay=TICK * 4, listen=False)
    assert res.is_error is False
    assert res.structured_content == {"result": 1.0}


class _Ctx:
    """The one thing the heartbeat touches: ``ctx.session.report_progress``."""

    def __init__(self, *, broken: bool) -> None:
        self.session = self
        self.broken = broken
        self.sent = 0

    async def report_progress(self, progress: float, total: Any, message: Any) -> None:
        if self.broken:
            raise ConnectionResetError("progress channel gone")
        self.sent += 1


async def test_a_broken_progress_channel_does_not_fail_the_call() -> None:
    ctx = _Ctx(broken=True)

    async def slow() -> str:
        await anyio.sleep(TICK * 4)
        return "done"

    with anyio.fail_after(10):
        assert await _with_progress(ctx, "t", slow(), TICK) == "done"  # type: ignore[arg-type]


async def test_the_calls_own_exception_comes_back_as_itself() -> None:
    # Not wrapped in an ExceptionGroup by the task group: the hub's error mapping (D-041) keys on
    # the exception's type, so a wrapped one would lose its category.
    async def failing() -> str:
        await anyio.sleep(TICK * 2)
        raise ConnectionResetError("bridge reset")

    with pytest.raises(ConnectionResetError, match="bridge reset"):
        await _with_progress(_Ctx(broken=False), "t", failing(), TICK)  # type: ignore[arg-type]


async def test_nothing_is_reported_after_the_call_returns() -> None:
    # Review of P1-3 (M1): over the wire the SDK drops a notification once the handler has
    # returned, so a ticker LEFT RUNNING would be invisible there. Assert on the wrapper itself.
    ctx = _Ctx(broken=False)

    async def slow() -> str:
        await anyio.sleep(TICK * 3)
        return "done"

    with anyio.fail_after(10):
        await _with_progress(ctx, "t", slow(), TICK)  # type: ignore[arg-type]
        at_return = ctx.sent
        await anyio.sleep(TICK * 6)
    assert at_return >= 1
    assert ctx.sent == at_return
