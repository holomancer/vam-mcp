# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Saves/vam_mcp is the hub's own folder, not agent-writable (final security review, finding M3).

WriteScope excluded only AddonPackages and BepInEx, so `overwrite_scene` and `save_scene` could
write under `Saves/vam_mcp/`: replace a checkpoint the next restore trusts, or plant an install
record that a later uninstall acts on. An AGENT-CHOSEN path there is refused now. The hub's own
writers still write there (imported audio, frame traces). Default screenshots moved out to
Saves/screenshots/vam-mcp (owner, 2026-12-13), where an agent may write too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.test_core_tools import NOW, _counting
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import D011Category
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import PathScopeError, WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing import MockVamTransport


@pytest.fixture
def vam_root(tmp_path: Path) -> Path:
    (tmp_path / "Saves" / "scene").mkdir(parents=True)
    (tmp_path / "Saves" / "vam_mcp" / "checkpoints").mkdir(parents=True)
    return tmp_path


@pytest.mark.parametrize(
    "path",
    [
        "Saves/vam_mcp/checkpoints/checkpoint-1.json",
        "Saves/vam_mcp/installs/record.json",
        "saves\\VAM_MCP\\audio\\x.wav",
        "Saves/vam_mcp",
    ],
)
def test_an_agent_path_into_the_hubs_folder_is_refused(vam_root: Path, path: str) -> None:
    with pytest.raises(PathScopeError, match="vam_mcp"):
        WriteScope(vam_root=vam_root).validate(path)


@pytest.mark.parametrize(
    "path",
    [
        "Saves/vam_mcp./x.jpg",
        "Saves/vam_mcp /x.jpg",
        "Saves/vam_mcp.",
        "Saves/vam_mcp. . /checkpoints/c.json",
        "AddonPackages./x.var",
        "Saves/scene/x.json.",
    ],
)
def test_a_component_ending_in_a_dot_or_space_is_refused(tmp_path: Path, path: str) -> None:
    # Second review, MINOR 3: Windows strips trailing dots and spaces from a name, so while
    # Saves/vam_mcp does not exist yet `Saves/vam_mcp./x.jpg` passed the check and the write
    # landed in vam_mcp. The same weakness let `AddonPackages.` past the hard exclusions.
    (tmp_path / "Saves").mkdir()
    with pytest.raises(PathScopeError, match="dot or space"):
        WriteScope(vam_root=tmp_path).validate(path)


def test_the_hubs_own_writers_may_still_write_there(vam_root: Path) -> None:
    scope = WriteScope(vam_root=vam_root)
    got = scope.validate("Saves/vam_mcp/audio/x.wav", hub_owned=True)
    assert got == (vam_root / "Saves" / "vam_mcp" / "audio" / "x.wav").resolve()


def test_a_sibling_folder_is_not_the_hubs(vam_root: Path) -> None:
    scope = WriteScope(vam_root=vam_root)
    assert scope.validate("Saves/vam_mcp2/x.json").name == "x.json"
    assert scope.validate("Saves/scene/vam_mcp/x.json").name == "x.json"


def test_a_junction_into_the_hubs_folder_is_refused(vam_root: Path) -> None:
    import importlib

    winapi: Any = importlib.import_module("_winapi")
    link = vam_root / "Saves" / "innocent"
    winapi.CreateJunction(str(vam_root / "Saves" / "vam_mcp"), str(link))
    with pytest.raises(PathScopeError):
        WriteScope(vam_root=vam_root).validate("Saves/innocent/checkpoints/checkpoint-1.json")


def _dispatcher(root: Path, wire: str) -> tuple[CoreDispatcher, SerialOpQueue, list[Any]]:
    t = MockVamTransport()
    calls = _counting(t, wire, content={"saved": True, "path": "x"})
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=root),
    )
    return disp, queue, calls


@pytest.mark.parametrize(
    ("tool", "wire", "path"),
    [
        ("vam_core_save_scene", "save_scene", "Saves/vam_mcp/checkpoints/checkpoint-1.json"),
        ("vam_core_screenshot", "screenshot", "Saves/vam_mcp/screenshots/screenshot-1.jpg"),
    ],
)
async def test_a_tool_cannot_write_into_the_hubs_folder(
    vam_root: Path, tool: str, wire: str, path: str
) -> None:
    disp, queue, calls = _dispatcher(vam_root, wire)
    try:
        res = await disp.dispatch("p", "c", tool, {"path": path})
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value
    assert calls == []


async def test_overwrite_scene_cannot_target_a_checkpoint(vam_root: Path) -> None:
    from vam_mcp.commit_token import CommitTokenStore

    disp, queue, _ = _dispatcher(vam_root, "save_scene")
    disp.commit_tokens = CommitTokenStore()

    async def scene_hash() -> str:
        return "h"

    disp.scene_hash = scene_hash
    try:
        res = await disp.preview_irreversible(
            "p",
            "vam_core_overwrite_scene",
            {"path": "Saves/vam_mcp/checkpoints/checkpoint-1.json"},
        )
    finally:
        await queue.aclose()
    assert not res.ok and res.category == D011Category.PERMISSION_DENIED.value


async def test_a_screenshot_with_no_path_saves_beside_vams_own_screenshots(
    vam_root: Path,
) -> None:
    # Owner, 2026-12-13: screenshots are not the hub's records, so they live outside
    # Saves/vam_mcp, in a folder an agent may name too.
    disp, queue, calls = _dispatcher(vam_root, "screenshot")
    try:
        res = await disp.dispatch("p", "c", "vam_core_screenshot", {})
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert str(calls[0]["path"]).startswith("Saves/screenshots/vam-mcp/screenshot-")


async def test_an_agent_may_save_a_screenshot_next_to_the_default_ones(vam_root: Path) -> None:
    disp, queue, calls = _dispatcher(vam_root, "screenshot")
    try:
        res = await disp.dispatch(
            "p", "c", "vam_core_screenshot", {"path": "Saves/screenshots/vam-mcp/mine.jpg"}
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert calls[0]["path"] == "Saves/screenshots/vam-mcp/mine.jpg"


async def test_a_zoom_shot_with_no_path_saves_where_a_default_screenshot_does(
    vam_root: Path,
) -> None:
    # Live, 2026-12-13: mode zoom required a path and refused the folder mode view defaults to.
    disp, queue, calls = _dispatcher(vam_root, "offscreen_capture")
    try:
        res = await disp.dispatch(
            "p",
            "c",
            "vam_core_zoom_shot",
            {"target": {"atom": "Person", "bodyPart": "chest"}},
        )
    finally:
        await queue.aclose()
    assert res.ok, res.error
    assert str(calls[0]["path"]).startswith("Saves/screenshots/vam-mcp/screenshot-")


@pytest.mark.asyncio
async def test_a_default_screenshot_is_still_read_back_inline(tmp_path: Path) -> None:
    from tests.test_image_content import JPEG, _call

    shots = tmp_path / "Saves" / "screenshots" / "vam-mcp"
    shots.mkdir(parents=True)
    (shots / "screenshot-1.jpg").write_bytes(JPEG)
    res = await _call(tmp_path, {"path": "Saves/screenshots/vam-mcp/screenshot-1.jpg"})
    assert [c.mime_type for c in res.content if c.type == "image"] == ["image/jpeg"]
