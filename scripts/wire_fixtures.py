# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Cross-tier wire fixtures: what the hub sends the bridge, and what the bridge answers (spec 8).

The hub (Python) and the in-VaM bridge (C#) are two programs that must agree on the exact messages
between them, and each side's own tests only ever check its own half. These fixtures pin both
halves together:

* ``tests/fixtures/wire/<name>.json``: for every published tool (one probe per mode or phase that
  sends different frames) and every hub-side sender that is not a tool (the connect-time ping and
  plugin sweep, the lease-release motion stop, the VPB tag adapter), the exact frames the hub
  sends and the hub's outcome. Written by this script.
* ``tests/fixtures/wire/replies/<name>.json``: the bridge's reply to each frame, recorded by
  ``tests/csharp/WireFixtureTests.cs`` replaying the frames in a stock world
  (``tests/csharp/WireWorld.cs``), then normalised here (arguments attached, clock values masked).
* ``tests/fixtures/wire/envelope.json``: one whole request frame as wire bytes (this side) and the
  bridge's whole response frame (the C# side), so the outer message format is pinned too.
* ``tests/fixtures/wire/hub-status.json``: the hub's AI-session count heartbeat (spec 9b), as wire
  bytes, which the C# side decodes into the setup screen's state; and the same heartbeat carrying
  update news (update-channel spec 7.4.2), which it decodes into the message-log line.

``tests/test_wire_fixtures.py`` replays every probe with the bridge answering from its RECORDED
replies, strictly: the hub must send exactly the recorded frames and reach the recorded outcome,
and that outcome must be a success unless the probe is listed in EXPECTED_REFUSALS with a reason.
So a field renamed on either side fails a test even after a re-record.

Usage:
    python scripts/wire_fixtures.py --record   # requests + bridge replies, until stable (dotnet)
    python scripts/wire_fixtures.py --check    # exit 1 if any fixture is stale
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from vam_mcp import core_tools  # noqa: E402
from vam_mcp.app import build_hub  # noqa: E402
from vam_mcp.errors import map_op_result  # noqa: E402
from vam_mcp.hub_events import apply_hub_event  # noqa: E402
from vam_mcp.lease import Requester  # noqa: E402
from vam_mcp.models import ProviderKind, namespace_prefix  # noqa: E402
from vam_mcp.paths import WriteScope  # noqa: E402
from vam_mcp.plugin_discovery import PluginDiscovery  # noqa: E402
from vam_mcp.router import hub_tool_definitions  # noqa: E402
from vam_mcp.runtime import attach_coordination  # noqa: E402
from vam_mcp.testing.mock_transport import MockVamTransport  # noqa: E402
from vam_mcp.transport import PluginManifestRegistered, VamResponse  # noqa: E402
from vam_mcp.vam_memory import MemoryOps  # noqa: E402
from vam_mcp.vam_process import ProcessOps  # noqa: E402
from vam_mcp.vpb_adapter import sync_vpb_adapter  # noqa: E402
from vam_mcp.vr_status import LogTail, VrOps  # noqa: E402
from vam_mcp.wire import (  # noqa: E402
    Frame,
    FrameType,
    UpdateNews,
    encode_frame,
    hub_status_frame,
)

OUT = REPO / "tests" / "fixtures" / "wire"

#: Probe arguments, by tool: ONE probe per tool, sending the arguments that make the tool do its
#: work (not only the required ones). They name what the stock C# world stages
#: (tests/csharp/WireWorld.cs), so each recorded op can come back with a REAL success reply:
#:   Person    a Person atom: controllers control/hipControl/headControl/lHandControl/rHandControl,
#:             body parts head/hip/lHand/rHand;
#:   geometry  a morph "Probe Morph", clothing item _ITEM (available, not worn), a worn hair item;
#:   Probe     a plain storable: float `level` (0.5), bool `flag`, string `label`, action `Go`;
#:   HeadAudioSource with a float `volume`; AppearancePresets;
#:   PluginManager with plugin#0, script storable plugin#0_Probe, binding command `Probe Command`,
#:             whose open panel holds a button `Probe Button` and a slider `Probe Slider`;
#:   Button    a UIButton atom with a linkable body `object`; prefabs Cube and InvisibleLight;
#:   files     _SCENE (the loaded scene) and _CHECKPOINT.
#: A tool missing here gets arguments built from its schema plus the _BY_NAME placeholders. Values
#: are stock and fixed: the fixtures must not change between runs.
_XYZ = {"x": 0.0, "y": 1.0, "z": 0.0}
_ITEM = "Probe.Pack.1:/Custom/Clothing/Female/Probe/Probe.vam"
_SCENE = "Saves/scene/probe.json"
_CHECKPOINT = "Saves/vam_mcp/checkpoints/probe.json"
_PLUGIN = {"scope": "atom", "atom": "Person"}
_PANEL = {"scope": "atom", "atom": "Person", "storable": "plugin#0_Probe"}
_LEVEL = {"atom": "Person", "storable": "Probe", "param": "level"}
_ORBIT = {
    "mode": "orbit",
    "yaw": 30.0,
    "pitch": 10.0,
    "distance": 2.0,
    "lookAt": {"x": 0.0, "y": 1.3, "z": 0.0},
    "keyPoints": [{"x": 0.0, "y": 1.6, "z": 0.0}, {"x": 0.0, "y": 1.0, "z": 0.0}],
    "subjects": ["Person"],
}
#: `ui tree` refs ("ui_" + the widget's instance id) of the two widgets WireWorld stages FIRST, so
#: the ids do not move when the rest of the world changes. WireWorld.ButtonRef/SliderRef must match.
_BUTTON_REF = "ui_8"
_SLIDER_REF = "ui_13"
#: Task 13 item 2: audio_import needs a real sound file at a full path, which differs per run.
#: The probe names this placeholder -- a NETWORK path, refused the same way on every OS, so a
#: case that keeps it (dispatch_equivalence) is portable -- and the probe action swaps it for a
#: .wav it writes into its own temporary VaM folder, outside Saves/.
SOUND_SOURCE = "//probe/share/probe.wav"
_PROBE_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + bytes(32)

PROBES: dict[str, dict[str, Any]] = {
    "vam_core_add_atom": {
        "type": "Cube",
        "id": "ProbeCube",
        "position": {"x": 1.0, "y": 0.0, "z": 0.0},
    },
    "vam_core_add_light_rig": {"aim": _XYZ, "preset": "three_point"},
    # G-034: a fresh hub has nothing to undo; list is the probe that succeeds. A revert's frames
    # are set_param's / transform's own, with the guards (tests/test_undo.py).
    "vam_core_undo": {"mode": "list"},
    "vam_core_apply_preset": {
        "atom": "Person",
        "kind": "appearance",
        "path": "Probe.Pack.1:/Custom/Atom/Person/Appearance/Preset_Probe.vap",
    },
    "vam_core_audio_info": {"atom": "Person", "includeClips": True},
    "vam_core_audio_import": {"file": SOUND_SOURCE},
    # Refusal audit phase 4b: a merged tool; its default probe is mode param.
    "vam_core_audio_output": {
        "mode": "param",
        "atom": "Person",
        "storable": "HeadAudioSource",
        "param": "volume",
        "value": 0.25,
    },
    "vam_core_batch_read": {
        "ops": [
            {"tool": "vam_core_get_param", "arguments": _LEVEL},
            {
                "tool": "vam_core_get_param",
                "arguments": {"atom": "Person", "storable": "Probe", "param": "label"},
            },
        ]
    },
    "vam_core_bindings": {"atom": "Person", "storable": "plugin#0_Probe"},
    "vam_core_camera": _ORBIT,
    "vam_core_camera_vr": _ORBIT,
    "vam_core_checkpoint": {"label": "probe"},
    "vam_core_command": {"command": "select", "atom": "Person", "controller": "hipControl"},
    "vam_core_describe_atom": {"atom": "Person", "storable": "Probe"},
    "vam_core_diagnose_scene": {"path": _SCENE},
    "vam_core_find_morphs": {"atom": "Person", "keyword": "Probe"},
    "vam_core_get_param": _LEVEL,
    "vam_core_get_transform": {"atom": "Person", "controller": "hipControl"},
    "vam_core_install_package": {"package": "Probe.Pack"},
    "vam_core_invoke_action": {"atom": "Person", "storable": "Probe", "action": "Go"},
    "vam_core_invoke_binding": {
        "atom": "Person",
        "storable": "plugin#0_Probe",
        "name": "Probe Command",
    },
    "vam_core_joint_limits": {"atom": "Person"},
    "vam_core_link_controller": {
        "atom": "Person",
        "controller": "rHandControl",
        "mode": "parent",
        "to": "Button:object",
    },
    "vam_core_list_atoms": {},
    "vam_core_list_body_parts": {"atom": "Person", "near": {"x": 0.0, "y": 1.6, "z": 0.0}},
    "vam_core_list_plugins": _PLUGIN,
    "vam_core_load_scene": {"path": _SCENE},
    "vam_core_markers": {"mode": "add", "points": [{"world": _XYZ}]},
    "vam_core_mesh_delta": {
        "atom": "Person",
        "phase": "before",
        "nearBodyPart": "hip",
        "radius": 0.5,
    },
    "vam_core_motion": {
        "mode": "start",
        "atom": "Person",
        "controller": "hipControl",
        "axis": {"x": 0.0, "y": 1.0, "z": 0.0},
        "profile": {"kind": "sine", "amplitude": 0.05, "hz": 1.0},
        "seconds": 1.0,
    },
    "vam_core_frames": {"mode": "start", "maxSeconds": 10.0, "hitchMs": 50.0},
    "vam_core_mount_package": {
        "package": "Probe.Pack.1",
        "verifyItem": _ITEM,
        "kind": "clothing",
        "atom": "Person",
    },
    "vam_core_overwrite_scene": {"path": _SCENE},
    "vam_core_overwrite_look": {"name": "probe", "atom": "Person"},
    "vam_core_pixel_probe": {"points": [{"u": 0.5, "v": 0.5}]},
    "vam_core_pose_apply": {
        "atom": "Person",
        "controllers": [
            {"controller": "hipControl", "position": {"x": 0.0, "y": 1.05, "z": 0.0}},
            {"controller": "headControl", "position": {"x": 0.0, "y": 1.65, "z": 0.0}},
        ],
    },
    "vam_core_pose_snapshot": {"atom": "Person"},
    "vam_core_press_button": {"atom": "Button"},
    # Task 10 step 6: add / reload are one merged tool; its default probe is mode add.
    "vam_core_plugin": {
        "mode": "add",
        **_PLUGIN,
        "url": "Probe.Pack.1:/Custom/Scripts/Probe/Second.cslist",
    },
    "vam_core_remove_atom": {"atom": "Button"},
    "vam_core_remove_plugin": {**_PLUGIN, "uid": "plugin#0"},
    "vam_core_repair_scene": {"path": _SCENE},
    "vam_core_restore": {"checkpoint": _CHECKPOINT},
    # Task 10 step 9: scene / look are one merged tool; its default probe is scene. A NEW path:
    # save_scene refuses to overwrite (the loaded scene is overwrite_scene's probe).
    "vam_core_save": {"mode": "scene", "path": "Saves/scene/probe-saved.json"},
    # A fixed path: without one the hub names the file by the clock, and the fixture would change.
    # Task 10 step 8: view / zoom are one merged tool; its default probe is view.
    "vam_core_capture": {"mode": "view", "path": "Saves/probe-shot.jpg"},
    "vam_core_set_atom_state": {"atom": "Button", "on": False},
    "vam_core_set_param": {**_LEVEL, "value": 0.75},
    "vam_core_set_transform": {
        "atom": "Person",
        "controller": "hipControl",
        "position": {"x": 0.0, "y": 1.1, "z": 0.0},
    },
    "vam_core_storable_json": {"mode": "get", "atom": "Person", "storable": "Probe"},
    "vam_core_ui_panel": {"mode": "open", **_PANEL},
    "vam_core_ui_click": {"ref": _BUTTON_REF, "label": "Probe Button"},
    # REFUSED in the stock world, knowingly: every ui file action needs an OPEN file dialog, and an
    # open dialog is a modal that (rightly) blocks ui click and set, which this one world serves
    # too. So the dialog is staged present but closed; the reply pins the refusal.
    "vam_core_ui_file": {"mode": "goto", "path": "Saves/scene"},
    "vam_core_ui_scroll": {**_PANEL, "to": "bottom"},
    "vam_core_ui_set": {"ref": _SLIDER_REF, "label": "Probe Slider", "value": 0.25},
    "vam_core_ui_tree": _PANEL,
    "vam_core_vam_log": {"which": "both"},
    # Task 10 step 4: freeze / unfreeze / Play / Edit are one merged tool.
    "vam_core_set_mode": {"mode": "freeze"},
    # Task 10: the four watch tools are one merged tool; its default probe is mode sample.
    "vam_core_watch": {"mode": "sample", **_LEVEL, "seconds": 0.2},
    # Task 10 step 7: one item / everything are one merged tool; its default probe is item.
    "vam_core_wear": {"mode": "item", "atom": "Person", "item": _ITEM, "kind": "clothing"},
    "vam_core_worn_items": {"atom": "Person", "kind": "both"},
}

#: More probes for tools whose modes or phases send different frames: (label, arguments).
MORE_PROBES: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "vam_core_audio_output": [
        (
            "action",
            {"mode": "action", "atom": "Person", "storable": "HeadAudioSource", "action": "Mute"},
        ),
        (
            "binding",
            {
                "mode": "binding",
                "atom": "Person",
                "storable": "plugin#0_Probe",
                "name": "Probe Toggle Mute",
            },
        ),
        ("ui", {"mode": "ui", "ref": "ui_13", "label": "Probe Slider", "value": 0.25}),
        ("click", {"mode": "click", "ref": "ui_8", "label": "Probe Button"}),
        (
            "ramp",
            {
                "mode": "ramp",
                "atom": "Person",
                "storable": "HeadAudioSource",
                "param": "volume",
                "profile": {"kind": "keyframes", "points": [{"t": 0, "v": 0}, {"t": 1, "v": -0.1}]},
                "seconds": 1.0,
            },
        ),
        (
            "trigger",
            {
                "mode": "trigger",
                "atom": "Person",
                "storable": "Probe",
                "json": {
                    "trigger": {
                        "startActions": [
                            {
                                "receiverAtom": "Person",
                                "receiver": "HeadAudioSource",
                                "receiverTargetName": "volume",
                                "floatValue": "0.2",
                            }
                        ]
                    }
                },
            },
        ),
    ],
    "vam_core_camera": [("get", {"mode": "get"})],
    "vam_core_capture": [
        (
            "zoom",
            {
                "mode": "zoom",
                "path": "Saves/probe.png",
                "target": {"atom": "Person", "bodyPart": "head"},
            },
        )
    ],
    "vam_core_markers": [
        ("clear", {"mode": "clear"}),
        ("clear-ids", {"mode": "clear", "ids": ["m1", "m999"]}),
    ],
    "vam_core_mesh_delta": [
        ("after", {"atom": "Person", "phase": "after", "nearBodyPart": "hip", "radius": 0.5})
    ],
    "vam_core_motion": [("status", {"mode": "status"}), ("stop", {"mode": "stop"})],
    "vam_core_frames": [("status", {"mode": "status"}), ("stop", {"mode": "stop"})],
    "vam_core_save": [
        ("look", {"mode": "look", "atom": "Person", "name": "ProbeLook", "kind": "appearance"})
    ],
    "vam_core_set_mode": [
        ("unfreeze", {"mode": "unfreeze"}),
        ("play_mode", {"mode": "play_mode"}),
        ("edit_mode", {"mode": "edit_mode"}),
    ],
    "vam_core_plugin": [("reload", {"mode": "reload", **_PLUGIN, "uid": "plugin#0"})],
    "vam_core_ui_panel": [("close", {"mode": "close", **_PANEL})],
    "vam_core_ui_tree": [("text", {**_PANEL, "includeText": True, "hierarchy": "Status"})],
    "vam_core_wear": [
        ("remove_all", {"mode": "remove_all", "atom": "Person", "kind": "both"}),
    ],
    "vam_core_watch": [
        (
            "engagement",
            {
                "mode": "sample",
                "atom": "Man",
                "atomB": "Her",
                "metric": "engagement",
                "opening": "vagina",
                "seconds": 0.2,
            },
        ),
        ("until", {"mode": "until", **_LEVEL, "op": "gt", "value": 0.25, "seconds": 0.2}),
        ("stable", {"mode": "stable", **_LEVEL, "tolerance": 0.01, "seconds": 0.2}),
        (
            "hold",
            {
                "mode": "hold",
                "atom": "Person",
                "controller": "hipControl",
                "expected": _XYZ,
                "tolerance": 0.01,
            },
        ),
    ],
    "vam_core_storable_json": [
        (
            "restore",
            {"mode": "restore", "atom": "Person", "storable": "Probe", "json": {"level": "0.6"}},
        )
    ],
    "vam_process": [("wait", {"mode": "wait", "timeout": 5})],
    "vam_lease": [
        ("acquire", {"mode": "acquire", "label": "wire probe"}),
        ("release", {"mode": "release"}),
    ],
    "vam_lease_human": [("off", {"state": "off"})],
    # Refusal audit 6c (#8): the one hub path to the bridge's plugin_unquarantine op.
    "vam_trust_plugin": [("clear", {"mode": "clear_quarantine"})],
}
PROBES.update(
    {
        "vam_process": {"mode": "status"},
        "vam_lease": {"mode": "status"},
        "vam_lease_human": {"state": "on", "label": "wire probe", "hours": 1},
        "vam_trust_plugin": {"mode": "approve", "fingerprint": "0123456789abcdef"},
        "vam_invoke": {"name": "vam_core_get_param", "arguments": _LEVEL},
        "vam_describe_package": {"package": "Probe.Pack.1"},
        "vam_find_content": {"kind": "scene"},
        "vam_hub_resources": {"mode": "detail", "resource": "94"},
        "vam_list_tools": {"name": "vam_core_get_param"},
    }
)

#: Probes that send no bridge frame, and why ("tool" or "tool#label"). The Python test fails when a
#: probe sends nothing and is not listed here, or is listed and does send a frame.
NO_FRAMES: dict[str, str] = {
    "vam_core_audio_output#ui": "refused by the hub (no sound control in the stock world)",
    "vam_core_audio_output#click": "refused by the hub (no sound control in the stock world)",
    "vam_describe_package": "reads the hub's own content index on disk",
    "vam_find_content": "reads the hub's own content index on disk",
    "vam_health": "reports the hub's own link state",
    "vam_lease": "the lease is a file the hub owns",
    "vam_lease#acquire": "the lease is a file the hub owns",
    "vam_lease#release": (
        "the lease is a file the hub owns; a release by a session that owns a motion or frames "
        "run also sends a stop, recorded as the sender_motion_stop / sender_frames_stop fixtures"
    ),
    "vam_lease_human": "the lease is a file the hub owns",
    "vam_lease_human#off": "the lease is a file the hub owns",
    "vam_list_capabilities": "the hub's own catalogue",
    "vam_list_tools": "the hub's own catalogue",
    "vam_process": "'status' reads the operating system's process list, not VaM",
    "vam_trust_list": "the hub's own trust store",
    "vam_trust_plugin": "the hub's own trust store",
    "vam_core_undo": "list reads the session's undo stack, which the hub keeps",
    "vam_mcp_update": "the update is the hub's: GitHub and the VaM folder, never the bridge",
}

#: Probes whose recorded outcome is a refusal, knowingly, and why. Every other probe must end "ok"
#: when replayed against the bridge's recorded replies: a hub that misreads a reply it used to
#: read refuses or crashes, and that is the drift this catches.
EXPECTED_REFUSALS: dict[str, str] = {
    "vam_core_audio_output#ui": (
        "the stock world's only slider is 'Probe Slider', not a sound control, so the hub refuses "
        "it before the wire; the frame is ui_set's (mode set, no block flag: unit-tested)"
    ),
    "vam_core_audio_output#click": (
        "the stock world's only button is 'Probe Button', not a sound control, so the hub refuses "
        "it before the wire; the frame is ui_click's (mode click, no block flag: unit-tested)"
    ),
    "vam_core_ui_file": (
        "every ui file action needs an OPEN file dialog, a modal that would block ui click and "
        "set in the same stock world; the frame shape is still pinned"
    ),
    "vam_core_mesh_delta#after": (
        "an 'after' needs the 'before' snapshot the bridge keeps in memory, and each probe "
        "replays in a fresh world; the frame shape is still pinned"
    ),
    "vam_trust_plugin": (
        "the probe hub has no plugin waiting for approval, so the hub refuses the fingerprint "
        "before any frame"
    ),
    "vam_mcp_update": (
        "the probe hub is built without an update route (only the running hub wires one), so "
        "no probe can reach GitHub; the tool is tested in tests/test_update_tool.py"
    ),
    "vam_hub_resources": (
        "the probe hub is built without a Hub reader (only the running hub wires one), so no "
        "probe reaches the Hub; the tool is tested against recorded Hub answers in "
        "tests/test_hub_resources.py"
    ),
    "vam_core_browser": (
        "the stock wire world has no WebBrowser or WebPanel atom, so the bridge answers that the "
        "atom has no browser; the frame is pinned, the op's outcomes are C#-tested "
        "(BrowserOpsTests) and live-checked"
    ),
    "vam_core_security_pref": (
        "the stock wire world has no VaM preferences loaded (UserPreferences.singleton), so the "
        "bridge answers 'not loaded yet'; the frame is pinned, the op's outcomes are C#-tested "
        "(SecurityPrefTests) and live-checked"
    ),
}


def _probes_of(tool: Any) -> list[tuple[str, dict[str, Any]]]:
    first = PROBES.get(tool.name, _from_schema(tool.input_schema))
    return [("default", first), *MORE_PROBES.get(tool.name, [])]


def _key(name: str, label: str) -> str:
    return name if label == "default" else f"{name}#{label}"


def _probe_var() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("meta.json", date_time=(1980, 1, 1, 0, 0, 0))
        zf.writestr(info, json.dumps({"creatorName": "Probe", "packageName": "Pack"}))
    return buf.getvalue()


_VAR = _probe_var()


def _hub_opener(url: str) -> tuple[bytes, int]:
    """A fixed, offline Hub: one package, `Probe.Pack`, and its download."""
    if "findPackages" in url:
        entry = {
            "filename": "Probe.Pack.1.var",
            "file_size": str(len(_VAR)),
            "downloadUrl": "https://hub.virtamate.com/resources/1/download?file=1",
        }
        return json.dumps({"packages": {"Probe.Pack": entry}}).encode(), 200
    return _VAR, 200


_PLACEHOLDER = {"string": "Person", "number": 0.5, "integer": 1, "boolean": False}
#: Placeholders by argument NAME, where a stock value means something in the probe world.
_BY_NAME: dict[str, Any] = {
    "atom": "Person",
    "storable": "Probe",
    "param": "level",
    "controller": "hipControl",
    "item": _ITEM,
    "package": "Probe.Pack.1",
    "checkpoint": _CHECKPOINT,
}


def _value(spec: dict[str, Any], name: str = "") -> Any:
    if name in _BY_NAME and "enum" not in spec:
        return _BY_NAME[name]
    if "enum" in spec:
        return spec["enum"][0]
    kind = spec.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    if kind == "array":
        return []
    if kind == "object":
        return _from_schema(spec)
    return _PLACEHOLDER.get(str(kind), "Person")


def _from_schema(schema: dict[str, Any]) -> dict[str, Any]:
    props = schema.get("properties", {})
    args: dict[str, Any] = {
        name: _value(props.get(name, {}), name) for name in schema.get("required", [])
    }
    if "atom" in props and "atom" not in args:
        args["atom"] = "Person"
    return args


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


class _WireTransport(MockVamTransport):
    """Answers frame N with the bridge's recorded reply N, when it was recorded for the SAME op and
    arguments; otherwise (only while bootstrapping a recording) with a neutral success. Every
    divergence from the recording is noted in `mismatch`.

    The neutral answers exist only so a first recording can get going before any bridge reply
    exists. They are never what a committed fixture rests on: `--record` re-runs until every frame
    is answered by a recorded reply, and the test replays strictly.
    """

    def __init__(self, recorded: list[dict[str, Any]], *, strict: bool) -> None:
        super().__init__()
        self.recorded = recorded
        self.strict = strict
        self.mismatch = ""
        self.unanswered = 0

    async def call(
        self, tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> VamResponse:
        index = len(self.sent_frames)
        self.sent_frames.append((tool, arguments))
        self.sent_timeouts.append(timeout)
        if index < len(self.recorded):
            entry = self.recorded[index]
            same = entry.get("op") == tool and _canon(entry.get("arguments")) == _canon(arguments)
            if same:
                reply = entry.get("reply") or {}
                if "wireNote" in reply:
                    return VamResponse(
                        ok=False,
                        error=f"the stub world could not answer: {reply.get('wireNote')}",
                        category="indeterminate",
                    )
                return map_op_result(reply)
            if not self.mismatch:
                self.mismatch = (
                    f"frame {index}: the hub sent {tool} {_canon(arguments)[:200]}, but the "
                    f"recording has {entry.get('op')} {_canon(entry.get('arguments'))[:200]}"
                )
        elif self.strict and not self.mismatch:
            self.mismatch = f"frame {index}: the hub sent {tool}, which the recording does not have"
        self.unanswered += 1
        return self._bootstrap(tool)

    @staticmethod
    def _bootstrap(tool: str) -> VamResponse:
        if tool == "list_atoms":
            items = [{"id": "Button", "type": "UIButton"}, {"id": "Person", "type": "Person"}]
            return VamResponse(ok=True, content={"items": items})
        if tool == "gpu_info":
            return VamResponse(ok=True, content={"vrActive": "false"})
        return VamResponse(ok=True, content={})


def _outcome(exc: BaseException | None, root: Path) -> str:
    if exc is None:
        return "ok"
    text = f"{type(exc).__name__}: {exc}".replace(str(root), "<ROOT>")
    return text.replace("\\", "/")[:160]


#: The pid the fake process table gives a launched VaM.
FAKE_VAM_PID = 4242


def fake_vr_ops() -> VrOps:
    """The probe hub's SteamVR (perf request G): closed, with an empty log and no settings files.

    vam_process otherwise reads THIS machine's SteamVR files, so a recording would change with the
    owner's headset and carry their settings."""

    def none(*_args: Any) -> Any:
        return None

    return VrOps(
        processes=dict,
        openvr_paths=lambda: {"log": ["C:/probe/Steam/logs"], "config": ["C:/probe/Steam/config"]},
        read_log=lambda _path: LogTail([], False),
        vd_settings=none,
        steamvr_settings=none,
        now=lambda: PROBE_WALL_CLOCK,
    )


def fake_process_ops() -> ProcessOps:
    """The probe hub's process table: no VaM running until it launches one (pid FAKE_VAM_PID).

    vam_process otherwise reads THIS machine's real process list, so a probe would change with
    whether the owner has VaM open, and fail outright off Windows. With this, launch and close are
    safe to probe too: nothing is started or stopped."""
    running: set[int] = set()

    def launch(_exe: Path, _args: list[str], _cwd: Path) -> int:
        running.add(FAKE_VAM_PID)
        return FAKE_VAM_PID

    return ProcessOps(
        vam_pids=lambda: sorted(running),
        is_vam=lambda pid: pid in running,
        started=lambda pid: 1_000_000 if pid in running else None,
        launch=launch,
        terminate=running.discard,
        copy=lambda _src, _dst: None,
    )


def fake_memory_ops() -> MemoryOps:
    """The probe hub's memory: fixed figures, so `vam_process memory` and the monitor probe the
    same way on every run and on any OS (the real readings are this machine's, and Windows-only)."""
    gib = 2**30
    return MemoryOps(
        process_memory=lambda pid: {
            "privateBytes": 4 * gib,
            "peakPrivateBytes": 5 * gib,
            "workingSetBytes": 3 * gib,
            "peakWorkingSetBytes": 4 * gib,
            "pageFaults": 1000,
        },
        system_memory=lambda: {
            "commitBytes": 20 * gib,
            "commitPeakBytes": 30 * gib,
            "commitLimitBytes": 64 * gib,
            "physicalTotalBytes": 32 * gib,
            "availableBytes": 12 * gib,
        },
        pagefile_in_use=lambda: gib,
        responding=lambda pid: True,
    )


#: The probe hub's wall clock (epoch seconds): fixed, as the fake VaM's start time is.
PROBE_WALL_CLOCK = 1_800_000_000.0

#: The principal every probe calls as, and the Claude session it is bound to, as the daemon binds
#: an attached proxy (pre-release cleanup A, D4: an unbound principal has no lease identity).
PROBE_PRINCIPAL = "probe"


def bind_probe_session(app: Any, principal: str = PROBE_PRINCIPAL) -> None:
    """Bind `principal` to a session of the same name, with this process's pid (alive, and
    masked as `<self-pid>` in the dispatch fixtures)."""
    if app.router.lease is not None:
        app.router.lease.bind(principal, Requester(principal, os.getpid()))


class _Counter:
    """uuid4 replaced by a counter while recording and replaying: the hub names each plugin call
    with a fresh uuid (its callId), and a fixture must not change between runs."""

    def __init__(self) -> None:
        self.n = 0

    def __call__(self) -> uuid.UUID:
        self.n += 1
        return uuid.UUID(int=self.n)


async def _run(
    root: Path,
    name: str,
    action: Callable[[Any], Awaitable[Any]],
    recorded: list[dict[str, Any]],
    *,
    strict: bool,
) -> dict[str, Any]:
    # VaM's two Hub switches are on in its saved prefs (the stock wire world answers the live
    # read with 'not loaded yet', so the hub falls back to this file; D-086).
    (root / "prefs.json").write_text(
        '{"enableHub": "true", "enableHubDownloader": "true"}', encoding="utf-8"
    )
    transport = _WireTransport(recorded, strict=strict)
    env = {"VAM_MCP_LEASE_FILE": str(root / "lease.json")}
    app = build_hub(transport, env=env, write_scope=WriteScope(root))
    attach_coordination(app, env)  # the lease, as the production entry point attaches it
    bind_probe_session(app)
    app.dispatcher.hub_opener = _hub_opener
    app.router.process_ops = fake_process_ops()
    app.router.memory_ops = fake_memory_ops()
    app.router.vr_ops = fake_vr_ops()
    app.router.wall_clock = lambda: PROBE_WALL_CLOCK
    app.dispatcher.load_ids = lambda: "load-probe"  # a scene load's id, stable per run
    app.router.temp_dir = root / "Temp"
    failure: BaseException | None = None
    real_uuid4 = core_tools.uuid.uuid4
    core_tools.uuid.uuid4 = _Counter()  # type: ignore[assignment]
    try:
        await action(app)
        await asyncio.sleep(0)  # let a scheduled stop (the lease-release motion stop) send
    except Exception as exc:  # noqa: BLE001 - the outcome is recorded, not raised
        failure = exc
    finally:
        core_tools.uuid.uuid4 = real_uuid4  # type: ignore[assignment]
        await app.queue.aclose()
    if strict and len(transport.sent_frames) < len(recorded) and not transport.mismatch:
        transport.mismatch = (
            f"the hub sent {len(transport.sent_frames)} frame(s); the recording has {len(recorded)}"
        )
    return {
        "frames": [{"op": op, "arguments": a} for op, a in transport.sent_frames],
        # Each frame's timeout: set by the tool's op class, so dispatch equivalence sees a class
        # change (the wire fixtures do not record it).
        "timeouts": list(transport.sent_timeouts),
        "outcome": _outcome(failure, root),
        "mismatch": transport.mismatch,
        "unanswered": transport.unanswered,
    }


def _real_sound(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """`args` with SOUND_SOURCE replaced by a .wav written into this probe's own VaM folder."""
    if args.get("file") != SOUND_SOURCE:
        return dict(args)
    source = Path(app.dispatcher.write_scope.vam_root) / "incoming" / "probe.wav"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(_PROBE_WAV)
    return {**args, "file": str(source)}


def _tool_action(name: str, args: dict[str, Any]) -> Callable[[Any], Awaitable[Any]]:
    async def act(app: Any) -> None:
        result = await app.router.route("probe", "probe", name, _real_sound(app, args))
        if isinstance(result, dict) and "commit_token" in result:
            commit = {**args, "commit_token": result["commit_token"]}
            await app.router.route("probe", "probe", name + "_commit", commit)

    return act


def all_probes() -> list[tuple[str, str, str, dict[str, Any], Callable[[Any], Awaitable[Any]]]]:
    """(fixture name, kind, label, arguments, action) for every probe: tools, then senders."""
    out = []
    for tool in sorted(hub_tool_definitions(), key=lambda t: t.name):
        if tool.name.endswith("_commit"):
            continue  # recorded with its preview
        for label, args in _probes_of(tool):
            out.append((tool.name, "tool", label, args, _tool_action(tool.name, args)))
    for name, senders in sorted(SENDERS.items()):
        for label, action in senders:
            out.append((name, "sender", label, {}, action))
    return out


def _replies_path(name: str) -> Path:
    return OUT / "replies" / f"{name}.json"


def load_replies(name: str) -> dict[str, list[dict[str, Any]]]:
    """label -> the bridge's recorded entries, from tests/fixtures/wire/replies/<name>.json."""
    path = _replies_path(name)
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        return {}  # not a recorded-replies document: treated as not recorded yet
    return {str(p.get("label")): list(p.get("entries", [])) for p in doc.get("probes", [])}


def run_probe(name: str, label: str, action: Any, *, strict: bool) -> dict[str, Any]:
    recorded = load_replies(name).get(label, [])
    with tempfile.TemporaryDirectory() as tmp:  # a fresh hub state per probe
        # RESOLVED: the hub resolves every path, so a TEMP spelled another way (the CI runner's
        # 8.3 name, a junction) would give the world's root two spellings and the masks one.
        root = Path(tmp).resolve()
        (root / "Saves").mkdir()
        # One installed package, so the hub's own content search and describe have something.
        (root / "AddonPackages").mkdir()
        (root / "AddonPackages" / "Probe.Pack.1.var").write_bytes(_VAR)
        return asyncio.run(_run(root, name, action, recorded, strict=strict))


def record() -> dict[str, dict[str, Any]]:
    """Every fixture, built against the replies recorded so far."""
    docs: dict[str, dict[str, Any]] = {}
    for name, kind, label, args, action in all_probes():
        result = run_probe(name, label, action, strict=False)
        doc = docs.setdefault(name, {"name": name, "kind": kind, "probes": []})
        doc["probes"].append(
            {
                "label": label,
                "arguments": args,
                "frames": result["frames"],
                "outcome": result["outcome"],
            }
        )
    return docs


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Bytes, not text: text mode on Windows would write CRLF line endings into the fixtures.
    path.write_bytes((json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))


_CLOCK = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?|\d{8}-\d{6}")


def _mask(value: Any) -> Any:
    """Clock values in a bridge reply (`refreshedAtUtc`, a timestamped checkpoint name) become
    <TIME>, so a re-record does not churn the files."""
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v) for v in value]
    if isinstance(value, str):
        return _CLOCK.sub("<TIME>", value)
    return value


def normalise_replies(docs: dict[str, dict[str, Any]]) -> None:
    """After the C# side wrote raw replies: attach each frame's arguments (so a stale reply is
    detected when the hub's arguments change), mask clock values, pretty-print, sort keys."""
    for name, doc in docs.items():
        path = _replies_path(name)
        if not path.exists():
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        by_label = {str(p.get("label")): p for p in raw.get("probes", [])}
        probes = []
        for probe in doc["probes"]:
            entries = by_label.get(probe["label"], {}).get("entries", [])
            fixed = []
            for frame, entry in zip(probe["frames"], entries, strict=False):
                if entry.get("op") != frame["op"]:
                    break
                fixed.append(
                    {
                        "op": entry["op"],
                        "arguments": frame["arguments"],
                        "shape": entry.get("shape", ""),
                        "reply": _mask(entry.get("reply")),
                    }
                )
            probes.append({"label": probe["label"], "entries": fixed})
        _write_json(path, {"probes": probes})


def write_fixtures(docs: dict[str, dict[str, Any]]) -> None:
    for name, doc in docs.items():
        _write_json(OUT / f"{name}.json", doc)
    for path in OUT.glob("*.json"):
        if path.stem not in docs and path.name not in SPECIAL_FILES:
            path.unlink()
    for path in (OUT / "replies").glob("*.json"):
        if path.stem not in docs:
            path.unlink()


#: Files in the wire directory that are not per-tool fixtures.
SPECIAL_FILES = frozenset({"envelope.json", "hub-status.json"})


#: 1.2 spec B2: a heartbeat offering the in-VaM update controls, with every field set.
CONTROLS_NEWS = UpdateNews(
    "1.2.0", "available", auto_update=True, update_check=True, result="saved", controls=True
)


#: Task 8 review: the controls from a hub that could not read its switches (none read yet).
UNREAD_NEWS = UpdateNews("1.2.0", "available", auto_update=None, update_check=None, controls=True)


#: D-093: the controls with news about a version the person rolled back from.
ROLLED_BACK_NEWS = UpdateNews(
    "1.2.0", "available", auto_update=True, update_check=True, controls=True, rolled_back=True
)


def hub_status_doc() -> dict[str, Any]:
    """The hub's AI-session count heartbeat (spec 9b), bytes as the wire carries them; the same
    heartbeat carrying update news (update-channel spec 7.4.2); and (1.2 spec B2) one that also
    offers the update controls. The first two are what 1.0-1.1 bridges were built against; a
    1.1-era bridge reads the third's count and news and ignores the rest (UpdateNoticeTests).
    The fourth (D-092) says the hub waits to restart into a release; a 1.1-era bridge keeps the
    link and the count, and says nothing for a state it does not know. The fifth offers the
    controls with no switch values (the hub could not read them): the Update section stays. The
    sixth (D-093) marks the news as a version the person rolled back from: VaM's compact panel
    does not open by itself for it."""
    news = UpdateNews("1.2.0", "available")
    restarting = UpdateNews("1.2.0", "restarting")
    return {
        "heartbeat": encode_frame(hub_status_frame(2)).hex(),
        "heartbeatUpdate": encode_frame(hub_status_frame(2, update=news)).hex(),
        "heartbeatControls": encode_frame(hub_status_frame(2, update=CONTROLS_NEWS)).hex(),
        "heartbeatRestarting": encode_frame(hub_status_frame(2, update=restarting)).hex(),
        "heartbeatControlsUnread": encode_frame(hub_status_frame(2, update=UNREAD_NEWS)).hex(),
        "heartbeatRolledBack": encode_frame(hub_status_frame(2, update=ROLLED_BACK_NEWS)).hex(),
    }


def write_hub_status() -> None:
    _write_json(OUT / "hub-status.json", hub_status_doc())


#: 1.2 spec B3: the `update_requested` events the bridge sends, in its own encoding (VaM's
#: SimpleJSON: compact, no id, a bool written as text). The hub reads them
#: (tests/test_update_wire.py), and the bridge's builder must make exactly these bytes.
UPDATE_REQUESTS: dict[str, dict[str, str]] = {
    "update_requested_check": {"event": "update_requested", "mode": "check"},
    "update_requested_apply": {"event": "update_requested", "mode": "apply"},
    "update_requested_set_auto_on": {
        "event": "update_requested",
        "mode": "set",
        "setting": "auto_update",
        "on": "true",
    },
    "update_requested_set_check_off": {
        "event": "update_requested",
        "mode": "set",
        "setting": "update_check",
        "on": "false",
    },
}


def update_request_doc(payload: dict[str, str]) -> dict[str, str]:
    body = json.dumps({"type": "event", "payload": payload}, separators=(",", ":"))
    raw = body.encode("utf-8")
    return {"frame": (len(raw).to_bytes(4, "big") + raw).hex()}


def write_update_requests() -> None:
    for name, payload in UPDATE_REQUESTS.items():
        _write_json(OUT / "events" / f"{name}.json", update_request_doc(payload))


def stale_update_requests() -> list[str]:
    return [
        name
        for name, payload in UPDATE_REQUESTS.items()
        if _read(OUT / "events" / f"{name}.json") != update_request_doc(payload)
    ]


def write_envelope() -> None:
    """One whole REQUEST frame, bytes as the wire carries them, for the C# side to decode."""
    frame = Frame(
        type=FrameType.REQUEST,
        id="wire-envelope",
        payload={"tool": "get_param", "arguments": dict(_LEVEL)},
    )
    path = OUT / "envelope.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    doc = {"request": encode_frame(frame).hex(), "response": old.get("response", "")}
    _write_json(path, doc)


def _dotnet_record() -> None:
    env = {**os.environ, "VAM_WIRE_RECORD": "1"}
    subprocess.run(
        [
            "dotnet",
            "test",
            str(REPO / "tests" / "csharp" / "VamMcp.Bridge.Tests.csproj"),
            "-v",
            "q",
            "--nologo",
            "--filter",
            # The recording tests only: the op-coverage test would fail a recording in progress.
            "FullyQualifiedName~WireFixtureTests.EveryRecordedProbe"
            "|FullyQualifiedName~WireFixtureTests.AWholeRequestFrame"
            "|FullyQualifiedName~WireFixtureTests.ThePluginStallEvent"
            "|FullyQualifiedName~WireFixtureTests.AReplyWithControlCharacters",
        ],
        env=env,
        check=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="exit 1 if any fixture is stale")
    mode.add_argument(
        "--record",
        action="store_true",
        help="record requests AND the bridge's replies (runs dotnet), until they stop changing",
    )
    opts = parser.parse_args(argv)
    if opts.check:
        fresh = record()
        stale = [n for n, d in fresh.items() if _read(OUT / f"{n}.json") != d]
        extra = sorted(
            p.stem
            for p in OUT.glob("*.json")
            if p.stem not in fresh and p.name not in SPECIAL_FILES
        )
        stale += [f"{n} (no such tool or sender)" for n in extra]
        if _read(OUT / "hub-status.json") != hub_status_doc():
            stale.append("hub-status")
        stale += [f"events/{name}" for name in stale_update_requests()]
        if stale:
            print(
                "stale wire fixtures (run: python scripts/wire_fixtures.py --record): "
                + ", ".join(stale)
            )
            return 1
        print(f"wire fixtures current ({len(fresh)} fixtures)")
        return 0
    rounds = 6 if opts.record else 1
    for round_no in range(1, rounds + 1):
        docs = record()
        changed = any(_read(OUT / f"{n}.json") != d for n, d in docs.items())
        write_fixtures(docs)
        write_envelope()
        write_hub_status()
        write_update_requests()
        if not opts.record:
            print(f"wrote {len(docs)} wire fixtures (requests only; replies unchanged)")
            return 0
        _dotnet_record()
        normalise_replies(docs)
        if not changed and round_no > 1:
            print(f"wire fixtures and replies stable after {round_no} round(s)")
            return 0
    print("wire fixtures did not settle; inspect the latest diff")
    return 1


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# --- probes that are not one published tool: the hub's own senders --------------------------------


async def _sender_ping(app: Any) -> None:
    """The VPB adapter sync, sent once per VaM connection (vpb_adapter.sync_vpb_adapter)."""
    await sync_vpb_adapter(app.dispatcher.transport, app.registry, attempts=1, delay_s=0.0)


async def _sender_manifests(app: Any) -> None:
    """The plugin-discovery sweep, sent on every connect and periodically (plugin_discovery)."""
    discovery = PluginDiscovery(
        app.dispatcher.transport,
        post=lambda _event: True,
        set_routes=lambda _routes: None,
        is_registered=lambda _pid: False,
    )
    await discovery.sweep(force=True)


async def _sender_motion_stop(app: Any) -> None:
    """The stop a lease release sends when its session owns a motion run (router)."""
    await app.router._stop_for_lease("motion")


async def _sender_frames_stop(app: Any) -> None:
    """The stop a lease release sends when its session owns a frames run (router)."""
    await app.router._stop_for_lease("frames")


def _vpb_tool(local: str, arguments: dict[str, Any]) -> Callable[[Any], Awaitable[None]]:
    async def run(app: Any) -> None:
        await sync_vpb_adapter(app.dispatcher.transport, app.registry, attempts=1, delay_s=0.0)
        await app.router.route("probe", "probe", f"vam_adapter_vpb_{local}", dict(arguments))

    return run


async def _sender_plugin_call(app: Any) -> None:
    """A third-party plugin tool, the production way: the discovery sweep registers it, the
    user's approval opts it in, and the call goes out as `plugin-call` (WireWorld's plugin#1_Echo,
    the example plugin's manifest)."""
    events: list[Any] = []

    def post(event: Any) -> bool:
        events.append(event)
        return True

    def set_routes(routes: dict[str, dict[str, dict[str, str]]]) -> None:
        app.dispatcher.plugin_routes = {**app.dispatcher.plugin_routes, **routes}

    discovery = PluginDiscovery(
        app.dispatcher.transport, post=post, set_routes=set_routes, is_registered=lambda _p: False
    )
    await discovery.sweep(force=True)
    for event in events:
        apply_hub_event(event, app.registry, app.trust)
    # Approved the way a user's client approves it: list what waits, approve its fingerprint.
    listing = await app.router.route("probe", "probe", "vam_trust_list", {})
    waiting = listing.get("waiting", []) if isinstance(listing, dict) else []
    for entry in waiting:
        await app.router.route(
            "probe",
            "probe",
            "vam_trust_plugin",
            {"mode": "approve", "fingerprint": entry["fingerprint"]},
        )
    for event in events:
        if isinstance(event, PluginManifestRegistered):
            for decl in event.declarations:
                tool = namespace_prefix(ProviderKind.PLUGIN, event.provider_id) + decl.local_name
                await app.router.route("probe", "probe", tool, {"text": "hi"})


_VPB_ITEM = "Probe.Pack.1:/Saves/scene/probe.json"
#: name -> list of (label, sender). Recorded and replayed exactly like a tool's probes.
SENDERS: dict[str, list[tuple[str, Callable[[Any], Awaitable[None]]]]] = {
    "sender_ping": [("vpb sync", _sender_ping)],
    "sender_plugin_call": [("approved plugin tool", _sender_plugin_call)],
    "sender_manifests": [("discovery sweep", _sender_manifests)],
    "sender_motion_stop": [("lease released", _sender_motion_stop)],
    "sender_frames_stop": [("lease released", _sender_frames_stop)],
    "sender_vpb_tags": [
        # Labelled by the wire op each mode sends (D-080's naming table: new modes' op = mode).
        # WireWorld stages the tag "probe" on one scene and one tag category, "Group".
        ("list_tags", _vpb_tool("tags", {"mode": "list_tags"})),
        ("get_item_tags", _vpb_tool("tags", {"mode": "get_item_tags", "item": _VPB_ITEM})),
        (
            "find_tagged",
            _vpb_tool("tags", {"mode": "find_items", "category": "Scenes", "tags": ["probe"]}),
        ),
        ("list_tag_categories", _vpb_tool("tags", {"mode": "list_tag_categories"})),
        (
            "add_item_tags",
            _vpb_tool(
                "tag_edit",
                {"mode": "add_tags", "item": _VPB_ITEM, "category": "Scenes", "tags": ["new"]},
            ),
        ),
        (
            "remove_item_tags",
            _vpb_tool(
                "tag_edit",
                {
                    "mode": "remove_tags",
                    "item": _VPB_ITEM,
                    "category": "Scenes",
                    "tags": ["probe"],
                },
            ),
        ),
        (
            "rename_tag",
            _vpb_tool("tag_edit", {"mode": "rename_tag", "tag": "probe", "newName": "probed"}),
        ),
        (
            "create_tag_category",
            _vpb_tool(
                "tag_edit",
                {"mode": "create_tag_category", "tagCategory": "Probe group", "color": "#4C6B8C"},
            ),
        ),
        (
            "rename_tag_category",
            _vpb_tool(
                "tag_edit",
                {"mode": "rename_tag_category", "tagCategory": "Group", "newName": "Groups"},
            ),
        ),
        (
            "set_tag_category_color",
            _vpb_tool(
                "tag_edit",
                {"mode": "set_tag_category_color", "tagCategory": "Group", "color": "#112233"},
            ),
        ),
        (
            "set_tag_category",
            _vpb_tool(
                "tag_edit",
                {"mode": "set_tag_category", "tags": ["probe"], "tagCategory": "Group"},
            ),
        ),
        (
            "clear_tag_category",
            _vpb_tool("tag_edit", {"mode": "clear_tag_category", "tags": ["probe"]}),
        ),
        ("delete_tag", _vpb_tool("tag_delete", {"mode": "delete_tag", "tag": "probe"})),
        (
            "delete_tag_category",
            _vpb_tool("tag_delete", {"mode": "delete_tag_category", "tagCategory": "Group"}),
        ),
        (
            "merge_tags",
            _vpb_tool("tag_delete", {"mode": "merge_tags", "tags": ["probe"], "into": "merged"}),
        ),
    ],
}

if __name__ == "__main__":
    raise SystemExit(main())
