# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-033: vam_core_camera frames an atom BY NAME -- the published half.

Spec docs/superpowers/specs/2026-11-27-camera-framing-design.md. The bridge resolves the subject's
body parts and fits them (tests/csharp/CameraSubjectTests.cs); this file pins what the hub offers
and that it passes the subject arguments through untouched.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest

from tests.test_camera_vr_gate import _disp, _rig
from vam_mcp.app import build_hub
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

_ROOT = Path(tempfile.mkdtemp(prefix="vam_camera_framing_"))
(_ROOT / "Saves").mkdir(exist_ok=True)


def _props(tool: str) -> dict[str, Any]:
    defs = {d.name: d for d in hub_tool_definitions()}
    props: dict[str, Any] = defs[tool].input_schema["properties"]
    return props


@pytest.mark.parametrize("tool", ["vam_core_camera", "vam_core_camera_vr"])
def test_the_camera_offers_the_subject_framing_arguments(tool: str) -> None:
    p = _props(tool)
    assert p["subject"]["type"] == "string"
    assert p["shot"]["enum"] == ["full", "cowboy", "waist", "chest", "face"]
    assert (p["topFrac"]["type"], p["topFrac"]["exclusiveMinimum"], p["topFrac"]["maximum"]) == (
        "number",
        0,
        1,
    )
    assert p["controller"]["type"] == "string"
    assert p["bodyPart"]["type"] == "string"
    assert p["facing"]["enum"] == ["world", "subject"]


def test_subject_means_the_atom_the_view_is_about_on_every_mode() -> None:
    text = _props("vam_core_camera")["subject"]["description"]
    assert "get" in text and "headroom" in text and "subjects" in text


def _hub() -> tuple[Any, MockVamTransport]:
    t = MockVamTransport()

    async def ok(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={})

    t.on_call("camera", ok)
    t.on_call("gpu_info", ok)
    return build_hub(t, env={}, write_scope=WriteScope(_ROOT)), t


@pytest.mark.parametrize(
    ("key", "value"), [("shot", "medium"), ("facing", "body"), ("topFrac", 0), ("topFrac", 1.5)]
)
async def test_a_bad_framing_value_is_refused_before_vam(key: str, value: Any) -> None:
    hub, t = _hub()
    with pytest.raises(HubToolError) as err:
        await hub.router.route_scanned(
            "p", "c", "vam_core_camera", {"mode": "frame", "subject": "Girl", key: value}
        )
    assert err.value.category == "bad_request" and key in str(err.value)
    assert t.sent_frames == []


async def test_the_subject_arguments_reach_the_bridge_unchanged() -> None:
    t, calls = _rig(vr="false")
    disp, queue = _disp(t)
    args = {
        "mode": "frame",
        "subject": "Girl",
        "shot": "cowboy",
        "topFrac": 0.58,
        "facing": "subject",
    }
    try:
        res = await disp.camera("p", "c", dict(args))
        assert res.ok, res.error
        assert calls[0] == args
        assert calls[-1] == {"mode": "reset"}
    finally:
        await queue.aclose()


async def test_a_subject_counts_as_declared_so_no_pass_subjects_hint_hides_the_useful_one() -> None:
    # Review I2: with subject the bridge already skips her colliders; a blocker is a third party.
    calls: list[dict[str, Any]] = []

    async def gpu(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vrActive": "false"})

    async def cam(args: dict[str, Any]) -> VamResponse:
        calls.append(args)
        if args.get("mode") == "reset":
            return VamResponse(ok=True, content={"restored": "true"})
        return VamResponse(
            ok=True,
            content={"allVisible": "false", "noClearShot": "true", "blockedByAtom": "Room"},
        )

    t = MockVamTransport()
    t.on_call("gpu_info", gpu)
    t.on_call("camera", cam)
    disp, queue = _disp(t)
    try:
        res = await disp.camera("p", "c", {"mode": "frame", "subject": "Girl"})
        assert isinstance(res.content, dict)
        assert "no 'subjects' were supplied" not in str(res.content.get("hint", ""))
    finally:
        await queue.aclose()
