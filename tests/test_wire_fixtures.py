# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Cross-tier wire fixtures, the hub's half.

`scripts/wire_fixtures.py --record` writes what the hub sends to the bridge for every published tool
(one probe per mode) and every hub-side sender; `tests/csharp/WireFixtureTests.cs` replays those
frames into the real bridge and records its replies. Here every probe is REPLAYED with the bridge
answering from its recorded replies, strictly:

* the hub must send exactly the recorded frames (op and arguments), no more and no fewer;
* it must reach the recorded outcome;
* that outcome must be a success unless the probe is in EXPECTED_REFUSALS with a reason.

So a field renamed on either side fails here even after a re-record: the hub, reading a reply it
no longer understands, refuses, sends different frames, or stops early.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.dispatch import translate_event
from vam_mcp.router import hub_tool_definitions
from vam_mcp.transport import ProviderStalled
from vam_mcp.wire import FrameReader, FrameType

ROOT = Path(__file__).resolve().parents[1]
WIRE = ROOT / "tests" / "fixtures" / "wire"
RECORD = "python scripts/wire_fixtures.py --record"

_spec = importlib.util.spec_from_file_location(
    "wire_fixtures", ROOT / "scripts" / "wire_fixtures.py"
)
assert _spec is not None and _spec.loader is not None
wire = importlib.util.module_from_spec(_spec)
sys.modules["wire_fixtures"] = wire
_spec.loader.exec_module(wire)


def _fixtures() -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(WIRE.glob("*.json"))
        if p.name not in wire.SPECIAL_FILES
    ]


def _probes() -> list[tuple[str, str, dict[str, Any], Any]]:
    """(key, label, recorded probe, action) for every probe the script knows."""
    recorded = {d["name"]: {p["label"]: p for p in d["probes"]} for d in _fixtures()}
    out = []
    for name, _kind, label, _args, action in wire.all_probes():
        key = wire._key(name, label)
        out.append((key, label, recorded.get(name, {}).get(label, {}), action))
    return out


def _probe_id(value: Any) -> str | None:
    """A test id from the probe's key and label only. The action is a function whose repr holds a
    memory address, which differs between pytest-xdist workers, and they must collect the same
    ids (pytest falls back to the argument name and index for None)."""
    return value if isinstance(value, str) else None


def test_an_audio_import_is_sent_when_TEMP_is_a_short_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # %TEMP% is an 8.3 short name for a long Windows user name (a GitHub runner's is
    # C:/Users/RUNNER~1/...). If the hub refused the probe's sound file for that name, it would send
    # no frame at all.
    temp = tmp_path / "RUNNER~1"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    (probe,) = [p for p in _probes() if p[0] == "vam_core_audio_import"]
    _key, label, recorded, action = probe
    result = wire.run_probe("vam_core_audio_import", label, action, strict=True)
    assert not result["mismatch"] and result["frames"] == recorded["frames"]


def test_the_fixtures_are_what_the_hub_sends_today() -> None:
    assert wire.main(["--check"]) == 0, f"stale wire fixtures; re-record: {RECORD}"


def test_every_published_tool_and_every_sender_has_a_fixture() -> None:
    names = {d["name"] for d in _fixtures()}
    tools = {t.name for t in hub_tool_definitions() if not t.name.endswith("_commit")}
    assert tools <= names, f"no fixture for: {sorted(tools - names)}"
    assert set(wire.SENDERS) <= names
    assert names <= tools | set(wire.SENDERS), f"orphan fixtures: {sorted(names - tools)}"


def test_every_reply_file_belongs_to_a_fixture() -> None:
    names = {d["name"] for d in _fixtures()}
    orphans = sorted(p.stem for p in (WIRE / "replies").glob("*.json") if p.stem not in names)
    assert not orphans, f"reply files with no fixture: {orphans}"


@pytest.mark.parametrize(("key", "label", "probe", "action"), _probes(), ids=_probe_id)
def test_replaying_the_bridges_replies_reproduces_the_recording(
    key: str, label: str, probe: dict[str, Any], action: Any
) -> None:
    name = key.split("#", 1)[0]
    assert probe, f"{key}: not recorded; re-record: {RECORD}"
    recorded = wire.load_replies(name).get(label, [])
    if probe["frames"]:
        assert len(recorded) == len(probe["frames"]), (
            f"{key}: {len(probe['frames'])} frames, {len(recorded)} recorded replies; "
            f"re-record: {RECORD}"
        )
        for frame, entry in zip(probe["frames"], recorded, strict=True):
            assert entry["op"] == frame["op"] and entry["arguments"] == frame["arguments"], (
                f"{key}: the replies were recorded for different requests; re-record: {RECORD}"
            )
    result = wire.run_probe(name, label, action, strict=True)
    assert not result["mismatch"], (
        f"{key}: the hub no longer sends what it sent when the bridge's replies were recorded: "
        f"{result['mismatch']}. If the bridge changed, check the hub still reads its reply."
    )
    assert result["outcome"] == probe["outcome"], (
        f"{key}: the hub's outcome changed: {result['outcome']!r} (recorded {probe['outcome']!r})"
    )


@pytest.mark.parametrize(("key", "label", "probe", "action"), _probes(), ids=_probe_id)
def test_every_probe_succeeds_unless_its_refusal_is_explained(
    key: str, label: str, probe: dict[str, Any], action: Any
) -> None:
    if key in wire.EXPECTED_REFUSALS:
        assert probe.get("outcome") != "ok", f"{key} now succeeds: remove it from EXPECTED_REFUSALS"
        return
    assert probe.get("outcome") == "ok", (
        f"{key}: the hub refused or failed on the bridge's reply: {probe.get('outcome')}"
    )


@pytest.mark.parametrize(("key", "label", "probe", "action"), _probes(), ids=_probe_id)
def test_a_probe_sends_nothing_only_when_that_is_explained(
    key: str, label: str, probe: dict[str, Any], action: Any
) -> None:
    sends = bool(probe.get("frames"))
    if key in wire.NO_FRAMES:
        assert not sends, f"{key} sends frames now: remove it from NO_FRAMES"
    else:
        assert sends, f"{key} sends no frame to the bridge: give a reason in NO_FRAMES"


def test_every_explanation_names_a_real_probe() -> None:
    keys = {key for key, _l, _p, _a in _probes()}
    stale = sorted((set(wire.NO_FRAMES) | set(wire.EXPECTED_REFUSALS)) - keys)
    assert not stale, f"NO_FRAMES/EXPECTED_REFUSALS name no probe: {stale}"


def test_a_whole_request_frame_is_what_the_bridge_decoded() -> None:
    doc = json.loads((WIRE / "envelope.json").read_text(encoding="utf-8"))
    frames = FrameReader().feed(bytes.fromhex(doc["request"]))
    assert len(frames) == 1 and frames[0].type is FrameType.REQUEST
    assert frames[0].payload == {"tool": "get_param", "arguments": dict(wire._LEVEL)}


def test_the_bridges_whole_response_frame_decodes_here() -> None:
    doc = json.loads((WIRE / "envelope.json").read_text(encoding="utf-8"))
    assert doc["response"], f"no recorded response frame; re-record: {RECORD}"
    frames = FrameReader().feed(bytes.fromhex(doc["response"]))
    assert len(frames) == 1 and frames[0].type is FrameType.RESPONSE
    assert frames[0].id == "wire-envelope"
    assert str(frames[0].payload.get("ok")).lower() == "true"


def test_the_bridges_plugin_stall_event_is_read_by_the_hub() -> None:
    doc = json.loads((WIRE / "events" / "plugin_stall.json").read_text(encoding="utf-8"))
    frames = FrameReader().feed(bytes.fromhex(doc["frame"]))
    assert len(frames) == 1 and frames[0].type is FrameType.EVENT
    event = translate_event(frames[0])
    assert isinstance(event, ProviderStalled)
    # The id is DERIVED by the hub from the separate host fields; empty means it could not.
    assert event.provider_id and event.elapsed_ms == 2500


def test_the_bridges_app_plugin_stall_names_the_provider_discovery_made() -> None:
    # App scope: the bridge's own stall frame for a BepInEx plugin's host (GUID in `atom`) must
    # carry the host key discovery recorded for it. The id the hub derives from this frame is not
    # the id discovery gave, so without that key the stalled plugin would keep its tools.
    from tests.test_discovery import _manifest
    from vam_mcp.discovery import diff_manifests

    doc = json.loads((WIRE / "events" / "plugin_stall_app.json").read_text(encoding="utf-8"))
    frames = FrameReader().feed(bytes.fromhex(doc["frame"]))
    event = translate_event(frames[0])
    assert isinstance(event, ProviderStalled)
    payload = frames[0].payload
    row = {
        "atom": payload["atom"],
        "storable": payload["storable"],
        "scope": "app",
        "manifest": _manifest(),
        "callable": "true",
    }
    (prov,) = diff_manifests([row]).providers.values()
    # The wire cannot know the id the hub gave the provider; the hub joins the stall on the host,
    # which must be byte-identical to the key discovery recorded.
    assert payload["host"] == prov.host_key


def test_a_reply_with_control_characters_decodes_here() -> None:
    # VaM's SimpleJSON writes most C0 control characters raw and Python's json is strict, so one
    # plugin Text holding \x01 would drop the shared link. The bridge escapes them.
    doc = json.loads((WIRE / "codec" / "control_chars.json").read_text(encoding="utf-8"))
    frames = FrameReader().feed(bytes.fromhex(doc["frame"]))
    assert len(frames) == 1 and frames[0].type is FrameType.RESPONSE
    assert frames[0].payload["content"]["text"] == "a\x01b\x1b[31mred\x1f end"
