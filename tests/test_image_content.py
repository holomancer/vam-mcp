# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-2 (audit 01 I5, 02 C4): a capture tool returns the IMAGE, not only a path.

A path on the user's disk is useless to a client that cannot open it (or to an agent that cannot
read files), so screenshots arrived as "saved to Saves/x.jpg" and nothing to look at. The hub now
attaches the file as MCP image content. It reads ONLY through the writable scope (a bridge reply
naming a path outside it is never read -- the hub must not become a file reader for a crafted
reply), and only up to a size cap.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import MAX_INLINE_IMAGE_BYTES, build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import VamResponse

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 5000


async def _call(tmp: Path, reply: dict[str, Any], *, scoped: bool = True) -> Any:
    (tmp / "Saves").mkdir(exist_ok=True)
    t = MockVamTransport()

    async def handler(_args: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content=reply)

    t.on_call("screenshot", handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0, registry=registry
    )
    if scoped:
        disp.write_scope = WriteScope(vam_root=tmp)
    server = build_gated_server(HubRouter(disp, registry), principal="p", client_id="c")
    try:
        async with connect(server) as client:
            return await client.call_tool(
                "vam_core_capture", {"mode": "view", "path": "Saves/x.jpg"}
            )
    finally:
        await queue.aclose()


@pytest.mark.asyncio
async def test_the_screenshot_comes_back_as_an_image(tmp_path: Path) -> None:
    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "x.jpg").write_bytes(JPEG)
    res = await _call(tmp_path, {"path": "Saves/x.jpg", "format": "jpg"})
    images = [c for c in res.content if c.type == "image"]
    assert len(images) == 1
    assert images[0].mime_type == "image/jpeg"
    assert base64.b64decode(images[0].data) == JPEG
    assert res.content[0].type == "text"  # the JSON reply is still there, first


@pytest.mark.asyncio
async def test_a_burst_returns_its_strip(tmp_path: Path) -> None:
    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "strip.png").write_bytes(b"\x89PNG" + b"\x00" * 3000)
    res = await _call(tmp_path, {"strip": "Saves/strip.png", "frames": ["Saves/a.png"]})
    images = [c for c in res.content if c.type == "image"]
    assert [i.mime_type for i in images] == ["image/png"]


@pytest.mark.asyncio
async def test_an_oversized_image_is_named_not_inlined(tmp_path: Path) -> None:
    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "x.jpg").write_bytes(b"\xff\xd8" + b"\x00" * (MAX_INLINE_IMAGE_BYTES + 1))
    res = await _call(tmp_path, {"path": "Saves/x.jpg"})
    assert not [c for c in res.content if c.type == "image"]
    assert "not inlined" in res.content[-1].text


@pytest.mark.asyncio
async def test_a_reply_naming_a_path_OUTSIDE_the_scope_is_never_read(tmp_path: Path) -> None:
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(JPEG)
    # Resolves to <root>/secret.jpg: a REAL file, outside Saves. A naive join would read it.
    res = await _call(tmp_path, {"path": "Saves/../secret.jpg"})
    assert not [c for c in res.content if c.type == "image"]


@pytest.mark.asyncio
async def test_no_write_scope_means_no_image(tmp_path: Path) -> None:
    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "x.jpg").write_bytes(JPEG)
    res = await _call(tmp_path, {"path": "Saves/x.jpg"}, scoped=False)
    assert not [c for c in res.content if c.type == "image"]
