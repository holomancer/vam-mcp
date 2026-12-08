# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P0-14 (01 M1): `serverInfo.version` is vam-mcp's version, not the SDK's.

The low-level `Server` falls back to the installed `mcp` package's version when none is given, so
every client saw vam-mcp reporting itself as "1.30.x" -- the SDK's version. A bug report or a
support matrix keyed on that number would name the wrong thing.

Checked through a real `initialize` handshake, served with the same initialization options the
hub uses in production (`server.initialization_options`), for every server the hub can build.
"""

from __future__ import annotations

import tomllib
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_client_server_memory_streams

import vam_mcp
from vam_mcp.server import initialization_options


async def _server_info_version(server: Server[Any]) -> str:
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                lambda: server.run(
                    server_streams[0],
                    server_streams[1],
                    initialization_options(server),
                    raise_exceptions=True,
                )
            )
            async with ClientSession(client_streams[0], client_streams[1]) as client:
                result = await client.initialize()
            tg.cancel_scope.cancel()
    return result.server_info.version


def _gated() -> Server[Any]:
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.models import ProviderKind
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.server import build_gated_server
    from vam_mcp.testing import MockVamTransport
    from vam_mcp.trust import TrustStore

    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    dispatcher = CoreDispatcher(
        transport=MockVamTransport(),
        queue=SerialOpQueue(),
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
    )
    return build_gated_server(HubRouter(dispatcher, registry), principal="p", client_id="c")


def _degraded() -> Server[Any]:
    from vam_mcp.shared_hub import build_degraded_server

    return build_degraded_server("test")


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [_gated, _degraded], ids=["gated", "degraded"])
async def test_server_info_reports_vam_mcps_own_version(make: Any) -> None:
    reported = await _server_info_version(make())
    assert reported == vam_mcp.__version__
    # The defect this guards: the SDK's version leaking through as ours.
    assert reported != pkg_version("mcp")


def test_the_package_version_and_the_reported_version_are_one_number() -> None:
    # serverInfo reads vam_mcp.__version__; pyproject sets the installed distribution's. Two
    # literals that must move together: pin them to each other so a release bump cannot split them.
    # Read from pyproject itself, not the installed metadata: a venv with an older vam-mcp
    # installed would otherwise fail this on every source checkout.
    with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as f:
        assert vam_mcp.__version__ == tomllib.load(f)["project"]["version"]
