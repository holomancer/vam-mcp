"""vam_core_capture (pre-launch spec 6b, Task 10 step 8): capture an image of VaM.

One merged tool over screenshot (mode view: the rendered view, as the user sees it) and zoom_shot
(mode zoom: a zoomed shot aimed at a point or body part, from the user's viewpoint, without moving
the user's camera). Both capture an image, write it under the writable scope and return it inline,
and share their hints. Every mode must send the bridge exactly the frame its old tool sent, keep
its path scoping, return its image, and classify for the lease and the batch as its old tool did.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import CoreToolError, unpublished_refusal
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools.merges import MERGES
from vam_mcp.transport import VamResponse

C = "vam_core_"
CAPTURE = C + "capture"
TARGET = {"atom": "Person", "bodyPart": "head"}

#: mode -> (old tool, its wire op, a valid call's arguments, minus mode)
CALLS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "view": (
        C + "screenshot",
        "screenshot",
        {"path": "Saves/probe-shot.jpg", "includeUi": False, "size": 1024, "settle": 3},
    ),
    "zoom": (
        C + "zoom_shot",
        "offscreen_capture",
        {"path": "Saves/probe-zoom.png", "target": TARGET, "fov": 20, "size": 512, "settle": 2},
    ),
}


#: A throwaway VaM root for every hub here: build_hub would otherwise take the write scope from
#: the DETECTED install -- None on CI (every path refused as "no write scope") and the user's real
#: Saves/ locally (the default-path test pruned its screenshots folder). Review of step 8, C-1.
_ROOT = Path(tempfile.mkdtemp(prefix="vam_capture_merge_"))
(_ROOT / "Saves").mkdir(exist_ok=True)


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"path": args.get("path", ""), "w": "8", "h": "8"})

    for _old, op, _a in CALLS.values():
        t.on_call(op, ok)
    return build_hub(t, env={}, write_scope=WriteScope(_ROOT)), t


def _frames(t: MockVamTransport, op: str) -> list[Any]:
    return [f for f in t.sent_frames if f[0] == op]


def test_capture_is_published_with_view_and_zoom_and_its_members_are_not() -> None:
    defs = {d.name: d for d in hub_tool_definitions()}
    assert CAPTURE in defs
    assert not {old for old, _op, _a in CALLS.values()} & set(defs)
    schema = defs[CAPTURE].input_schema
    assert schema["properties"]["mode"]["enum"] == list(CALLS)
    assert schema["required"] == ["mode"]
    assert schema["properties"]["target"]["description"].startswith("(mode zoom)")
    assert schema["properties"]["includeUi"]["description"].startswith("(mode view)")
    # No anyOf on the published surface: shared numbers publish one range covering both modes.
    assert not [p for p, s in schema["properties"].items() if "anyOf" in s]


def test_the_merge_is_declared() -> None:
    assert dict(MERGES[CAPTURE].modes) == {m: old for m, (old, _op, _a) in CALLS.items()}


@pytest.mark.parametrize("mode", list(CALLS))
async def test_each_mode_sends_the_bridge_exactly_the_frame_its_old_tool_sent(mode: str) -> None:
    old, op, args = CALLS[mode]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", CAPTURE, {"mode": mode, **args})
    hub2, t2 = _hub()
    await hub2.dispatcher.dispatch("p", "c", old, dict(args))
    assert _frames(t, op) and _frames(t, op) == _frames(t2, op)


async def test_mode_view_without_a_path_still_gets_the_hubs_default_path() -> None:
    # Task eval 2026-11-13: a screenshot's path is optional; the hub picks one under
    # Saves/screenshots/vam-mcp/ -- keyed on the member, which the merged call must reach.
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", CAPTURE, {"mode": "view"})
    sent = _frames(t, "screenshot")[-1][1]
    assert str(sent.get("path", "")).replace("\\", "/").startswith("Saves/screenshots/vam-mcp/")


async def test_mode_zoom_without_a_path_gets_the_same_default_path() -> None:
    # Live, 2026-12-13: zoom required a path; now both modes default alike.
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", CAPTURE, {"mode": "zoom", "target": TARGET})
    sent = _frames(t, "offscreen_capture")[-1][1]
    assert str(sent.get("path", "")).replace("\\", "/").startswith("Saves/screenshots/vam-mcp/")


def test_neither_mode_requires_a_path() -> None:
    schema = next(d.input_schema for d in hub_tool_definitions() if d.name == CAPTURE)
    path = schema["properties"]["path"]["description"]
    assert "zoom: Optional" in path and "view: Optional" in path


@pytest.mark.parametrize(
    ("mode", "extra"),
    [("view", {"target": TARGET}), ("view", {"fov": 20}), ("zoom", {"includeUi": False})],
)
async def test_an_argument_of_the_other_mode_is_refused_before_vam(
    mode: str, extra: dict[str, Any]
) -> None:
    _old, _op, args = CALLS[mode]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", CAPTURE, {"mode": mode, **args, **extra})
    assert err.value.category == "bad_request" and f"'{mode}'" in str(err.value)
    assert t.sent_frames == []


@pytest.mark.parametrize(
    ("arg", "value"), [("fov", 121), ("fov", 0.5), ("size", 4096), ("settle", 0), ("quality", 0)]
)
async def test_a_zoom_value_the_bridge_would_silently_reset_is_refused(
    arg: str, value: Any
) -> None:
    # The bridge resets an out-of-range fov/size/quality to its default and clamps settle to
    # 1..30 without a word. The zoom schema now carries those ranges, so it is refused instead.
    _old, _op, args = CALLS["zoom"]
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", CAPTURE, {"mode": "zoom", **args, arg: value})
    assert err.value.category == "bad_request" and arg in str(err.value)
    assert t.sent_frames == []


@pytest.mark.parametrize("fov", [95, 120])
async def test_a_wide_zoom_fov_reaches_the_bridge(fov: int) -> None:
    # G-017: 95 was the width the gap asked for; the range is now the camera's, 1..120.
    _old, _op, args = CALLS["zoom"]
    hub, t = _hub()
    await hub.router.route_scanned("p", "c", CAPTURE, {"mode": "zoom", **args, "fov": fov})
    assert _frames(t, "offscreen_capture")[-1][1]["fov"] == fov


async def test_a_path_outside_the_writable_scope_is_refused_in_both_modes() -> None:
    for mode, (_old, _op, args) in CALLS.items():
        hub, t = _hub()
        with pytest.raises((HubToolError, CoreToolError)) as err:
            await hub.router.route_scanned(
                "p", "c", CAPTURE, {"mode": mode, **args, "path": "C:/Windows/evil.png"}
            )
        # The SCOPE refused it (not "no write scope configured", which any refusal would pass).
        assert "escapes the writable scope" in str(err.value), str(err.value)
        assert "no write scope" not in str(err.value)
        assert t.sent_frames == [], mode


@pytest.mark.parametrize("old", sorted({old for old, _op, _a in CALLS.values()}))
async def test_a_members_own_name_is_refused(old: str) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned("p", "c", old, {"path": "Saves/x.png"})
    assert str(err.value) == unpublished_refusal(old)
    assert t.sent_frames == []


async def test_each_mode_classifies_for_the_lease_as_its_old_tool_did() -> None:
    hub, _t = _hub()
    needs = hub.router._needs_lease
    for mode, (old, _op, args) in CALLS.items():
        want = needs(old, args)
        assert needs(CAPTURE, {"mode": mode, **args}) is want, mode
        invoked = {"name": CAPTURE, "arguments": {"mode": mode, **args}}
        assert needs("vam_invoke", invoked) is want, mode


async def test_a_batch_refuses_capture_naming_the_merged_tool() -> None:
    hub, _t = _hub()
    ops = [{"tool": CAPTURE, "arguments": {"mode": "view", "path": "Saves/x.png"}}]
    with pytest.raises((HubToolError, CoreToolError)) as err:
        await hub.router.route_scanned("p", "c", C + "batch_read", {"ops": ops})
    assert CAPTURE in str(err.value) and C + "screenshot" not in str(err.value)


@pytest.mark.parametrize("mode", list(CALLS))
def test_each_mode_returns_its_image_inline(tmp_path: Path, mode: str) -> None:
    from types import SimpleNamespace

    from vam_mcp.paths import WriteScope
    from vam_mcp.server import _capture_images

    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    router: Any = SimpleNamespace(dispatcher=SimpleNamespace(write_scope=WriteScope(tmp_path)))
    blocks = _capture_images(router, CAPTURE, {"mode": mode}, {"path": "Saves/shot.png"})
    assert blocks and any(getattr(b, "type", "") == "image" for b in blocks)


def test_the_description_keeps_what_each_old_tool_promised() -> None:
    text = {d.name: d for d in hub_tool_definitions()}[CAPTURE].description
    first = text.split(". ", 1)[0].lower()
    assert "image" in first or "screenshot" in first
    # view: VaM's own UI only (plugin overlays remain); a blankFrame is no evidence.
    assert "includeUi" in text and "blankFrame" in text and "overlays" in text
    # zoom: from where the user's camera IS, without moving it; a lost-skin render is refused.
    assert "WITHOUT moving" in text and "REFUSED" in text
    assert "returned" in text  # the image comes back inline


def test_mode_zoom_returns_its_image_through_vam_invoke_too(tmp_path: Path) -> None:
    # Review of step 8 (M-6): a stale client calls the merged tool through vam_invoke.
    from types import SimpleNamespace

    from vam_mcp.paths import WriteScope
    from vam_mcp.server import _capture_images

    (tmp_path / "Saves").mkdir()
    (tmp_path / "Saves" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    router: Any = SimpleNamespace(dispatcher=SimpleNamespace(write_scope=WriteScope(tmp_path)))
    invoked = {"name": CAPTURE, "arguments": {"mode": "zoom"}}
    blocks = _capture_images(router, "vam_invoke", invoked, {"path": "Saves/shot.png"})
    assert blocks and any(getattr(b, "type", "") == "image" for b in blocks)


def test_zooms_target_offers_only_what_zoom_takes() -> None:
    # Review of step 8 (M-3): the shared point schema offered u/v, which zoom refuses.
    schema = {d.name: d for d in hub_tool_definitions()}[CAPTURE].input_schema
    target = schema["properties"]["target"]
    assert set(target["properties"]) == {"world", "atom", "bodyPart"}


def test_zooms_path_says_only_images_are_written() -> None:
    # Review of step 8 (M-2): a non-image extension is refused; the text must say so.
    from vam_mcp.tools import records

    text = records()[C + "zoom_shot"].definition.input_schema["properties"]["path"]["description"]
    assert ".png" in text and "refused" in text


def test_the_description_keeps_the_size_cap_and_the_ui_caveat() -> None:
    # Review of step 8 (M-1): "up to 2 MB" and "uiHidden means VaM's UI, not no UI" were dropped.
    text = {d.name: d for d in hub_tool_definitions()}[CAPTURE].description
    assert "2 MB" in text and "uiHidden" in text
