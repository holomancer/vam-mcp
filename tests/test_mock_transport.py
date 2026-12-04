"""MockVamTransport: dispatch, failure injection, in-flight disconnect, reconnect, events."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from vam_mcp.models import ToolDeclaration
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import (
    PluginManifestRegistered,
    VamDisconnected,
    VamResponse,
    VamTimeout,
    VamUnavailable,
)


def _decl(name: str = "go") -> ToolDeclaration:
    return ToolDeclaration(local_name=name, title="t", description="d", input_schema={})


async def test_set_response_returns_content() -> None:
    mock = MockVamTransport()
    mock.set_response("vam_core_ping", content={"ready": True})
    resp = await mock.call("vam_core_ping", {})
    assert resp.ok
    assert resp.content == {"ready": True}


async def test_unknown_tool_returns_error_response() -> None:
    mock = MockVamTransport()
    resp = await mock.call("vam_core_missing", {})
    assert not resp.ok
    assert resp.error is not None and "unknown" in resp.error


async def test_async_handler_sees_arguments() -> None:
    mock = MockVamTransport()

    async def echo(args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content=args)

    mock.on_call("vam_core_echo", echo)
    resp = await mock.call("vam_core_echo", {"a": 1})
    assert resp.content == {"a": 1}


async def test_on_call_overrides_set_response() -> None:
    mock = MockVamTransport()
    mock.set_response("t", content="first")

    async def second(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content="second")

    mock.on_call("t", second)
    resp = await mock.call("t", {})
    assert resp.content == "second"


async def test_force_timeout_beats_handler() -> None:
    mock = MockVamTransport()
    mock.set_response("t", content="x")
    mock.force_timeout("t")
    with pytest.raises(VamTimeout):
        await mock.call("t", {})


async def test_disconnect_makes_calls_unavailable() -> None:
    mock = MockVamTransport()
    mock.disconnect()
    assert not mock.connected
    with pytest.raises(VamUnavailable):
        await mock.call("vam_core_ping", {})


async def test_call_honors_timeout() -> None:
    mock = MockVamTransport()

    async def slow(_args: dict[str, Any]) -> VamResponse:
        await asyncio.sleep(10)
        return VamResponse(ok=True)

    mock.on_call("vam_core_slow", slow)
    with pytest.raises(VamTimeout):
        await mock.call("vam_core_slow", {}, timeout=0.05)


async def test_in_flight_call_surfaces_typed_error_on_disconnect_not_hang() -> None:
    # The Risk-8 / NFR-3 guarantee: a call blocked mid-await when VaM drops raises, never hangs.
    mock = MockVamTransport()
    gate = asyncio.Event()

    async def blocking(_args: dict[str, Any]) -> VamResponse:
        await gate.wait()
        return VamResponse(ok=True)

    mock.on_call("vam_core_slow", blocking)
    call_task = asyncio.create_task(mock.call("vam_core_slow", {}))
    await asyncio.sleep(0)  # let the call start and block on the disconnect race
    mock.disconnect()
    with pytest.raises(VamUnavailable):
        await asyncio.wait_for(call_task, timeout=1.0)


async def test_reconnect_re_arms_stream_and_calls() -> None:
    mock = MockVamTransport()
    mock.set_response("vam_core_ping", content=1)
    mock.disconnect()
    assert not mock.connected

    mock.reconnect()
    assert mock.connected
    resp = await mock.call("vam_core_ping", {})
    assert resp.content == 1

    # a fresh event stream works after reconnect
    mock.emit(PluginManifestRegistered("acme", (_decl(),)))
    mock.disconnect()
    seen = [event async for event in mock.events()]
    assert any(isinstance(e, PluginManifestRegistered) for e in seen)


async def test_events_stream_delivers_then_ends_on_disconnect() -> None:
    mock = MockVamTransport()
    mock.emit(PluginManifestRegistered("acme", (_decl(),)))
    mock.disconnect()  # emits VamDisconnected then the end-of-stream sentinel

    seen = [event async for event in mock.events()]
    assert len(seen) == 2
    assert isinstance(seen[0], PluginManifestRegistered)
    assert isinstance(seen[1], VamDisconnected)
