# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-1 deferred decision (D-041 amendment): the hub's servers carry no OpenTelemetry middleware.

SDK 2.x installs one on every low-level `Server` by default: a SERVER span per message, naming the
method and tool. It is a no-op until an OTel SDK and exporter are present -- but if one ever is (an
auto-instrumentation wrapper, a global OTEL_* config), this hub's traffic, which names the scenes,
atoms and content of an adult game, would leave the machine with nobody having decided it should.
Nothing here needs traces, so the hub opts out rather than relying on the absence of an exporter.
"""

from __future__ import annotations

from mcp.server.lowlevel.server import Server

from vam_mcp.app import build_hub
from vam_mcp.server import build_gated_server
from vam_mcp.testing import MockVamTransport


def _otel(server: Server) -> list[str]:
    return [type(m).__name__ for m in server.middleware if "OpenTelemetry" in type(m).__name__]


def test_the_sdk_default_still_installs_it() -> None:
    # The premise. If a future SDK drops the default (or renames `middleware`, which it calls
    # provisional), this fails and the opt-out below can be revisited rather than left as dead code.
    assert _otel(Server("plain")) == ["OpenTelemetryMiddleware"]


async def test_the_hubs_gated_server_has_none() -> None:
    app = build_hub(MockVamTransport(), env={}, now=lambda: 0.0, start_queue=False)
    assert _otel(build_gated_server(app.router)) == []


def test_the_degraded_and_skeleton_servers_have_none_either() -> None:
    # Review of 9d5d78b (I2): the degraded server runs in production (it reports why the hub is
    # down, log paths included), and it was a plain `Server` still carrying the middleware.
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.server import build_server
    from vam_mcp.shared_hub import build_degraded_server

    assert _otel(build_degraded_server("the hub could not start")) == []
    assert _otel(build_server(ProviderRegistry(), MockVamTransport())) == []
