# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-1 (c): verify-heavy tools declare FIELD-LEVEL outputSchemas, and the hub gives the bridge's
quoted primitives their real JSON types where (and only where) those schemas declare them
(output_types.py).

End to end through a real MCP client session: the structured content AND the text carry real numbers
and booleans; undeclared/string fields are untouched; and a declared field that will not parse is
refused loudly by the hub's own schema check rather than passed on as a lie.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher, core_tool_definitions
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import VamResponse

TYPED = (
    "vam_core_get_state",
    "vam_core_watch",  # sample / until / stable merged (Task 10); one output schema for all modes
    "vam_core_get_transform",
    "vam_core_set_transform",
)


async def _call(tool: str, args: dict[str, Any], wire: str, reply: Any) -> Any:
    t = MockVamTransport()

    async def handler(_a: dict[str, object]) -> VamResponse:
        return VamResponse(ok=True, content=reply)

    t.on_call(wire, handler)
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t, queue=queue, policy=PolicyEngine(), now=lambda: 1000.0, registry=registry
    )
    server = build_gated_server(HubRouter(disp, registry), principal="p", client_id="c")
    try:
        async with connect(server) as client:
            return await client.call_tool(tool, args)
    finally:
        await queue.aclose()


def test_the_verify_heavy_tools_declare_field_level_schemas() -> None:
    defs = {d.name: d for d in core_tool_definitions()}
    for name in TYPED:
        schema = defs[name].output_schema
        assert isinstance(schema, dict) and schema.get("properties"), name


@pytest.mark.asyncio
async def test_get_state_booleans_are_booleans_and_strings_stay_strings() -> None:
    reply = {
        "gameMode": "edit",
        "frozen": "false",
        "autoSimulation": "true",
        "loading": "false",
        "ready": "true",
        "scene": "Saves/scene/10.json",
        "selection": {"atom": "10", "controller": ""},
        "openPanels": [],
    }
    res = await _call("vam_core_get_state", {}, "get_state", reply)
    assert res.is_error is False, res.content
    s = res.structured_content
    assert s["frozen"] is False and s["autoSimulation"] is True and s["ready"] is True
    assert s["scene"] == "Saves/scene/10.json"
    assert s["selection"] == {
        "atom": "10",
        "controller": "",
    }  # a uid that reads "10" stays a string
    assert json.loads(res.content[0].text) == s  # the text says exactly what the structure says


@pytest.mark.asyncio
async def test_a_sample_reports_real_numbers() -> None:
    reply = {
        "source": "Person/geometry/probe",
        "samples": "40",
        "seconds": "2.0049",
        "focused": "true",
        "min": "0.47",
        "max": "0.48",
        "last": "0.48",
        "stable": "true",
        "meansWhat": "Settled.",
    }
    res = await _call(
        "vam_core_watch",
        {"mode": "sample", "atom": "Person", "storable": "geometry", "param": "probe"},
        "sample",
        reply,
    )
    s = res.structured_content
    assert s["samples"] == 40 and s["min"] == 0.47 and s["stable"] is True and s["focused"] is True
    assert s["source"] == "Person/geometry/probe" and s["meansWhat"] == "Settled."
    # A scalar metric's `last` is a number, though the schema also types the engagement reading.
    assert s["last"] == 0.48


@pytest.mark.asyncio
async def test_a_set_transform_reports_typed_vectors() -> None:
    reply = {
        "atom": "Person",
        "controller": "control",
        "achieved": {"x": "2", "y": "0", "z": "-0.17042"},
        "held": "true",
        "achievedFraction": "1",
        "positionState": "On",
    }
    res = await _call(
        "vam_core_set_transform",
        {"atom": "Person", "controller": "control", "position": {"x": 2, "y": 0, "z": -0.17042}},
        "transform",
        reply,
    )
    s = res.structured_content
    assert s["achieved"] == {"x": 2.0, "y": 0.0, "z": -0.17042}
    assert s["held"] is True and s["achievedFraction"] == 1.0 and s["positionState"] == "On"


@pytest.mark.asyncio
async def test_a_declared_number_that_will_not_parse_is_refused_loudly_not_passed_on() -> None:
    # The bridge's FloatNode writes "NaN" for a non-finite float. The hub will not invent a number,
    # so the hub's own schema check must turn it into an error the agent can see (the SDK only
    # checks client-side, as a protocol exception the agent never reads as a result).
    reply = {"source": "x", "samples": "3", "min": "NaN"}
    res = await _call(
        "vam_core_watch",
        {"mode": "sample", "atom": "Person", "storable": "geometry", "param": "probe"},
        "sample",
        reply,
    )
    assert res.is_error is True
    assert "min" in res.content[0].text


# --- review of P1-1 (c), 2026-11-12
# ------------------------------------------------------------------

# The keys a real engagement window reply carried LIVE (docs/evidence/p1-14a-sample-metric-live),
# with `window` and `last` as the nested objects they are. Hand-written replies without them let a
# shared schema typing `last` as a number reach main.
ENGAGEMENT_REPLY: dict[str, Any] = {
    "source": "engagement Person -> Goth",
    "mode": "window",
    "samples": "200",
    "seconds": "10.0242386",
    "frames": "306",
    "clock": "real",
    "simSeconds": "8.500002",
    "focused": "true",
    "physicsSpeed": "0.8479449",
    "fps": "30.5260086",
    "hzRequested": "20",
    "achievedHz": "19.95164",
    "window": {"windowSeconds": "10", "engagedFraction": "0.99", "pullOuts": "0", "reversals": []},
    "last": {"depth": "0.0512", "engaged": "true", "opening": {"kind": "vagina"}},
}


@pytest.mark.asyncio
async def test_an_engagement_window_reply_is_a_success_not_a_schema_error() -> None:
    res = await _call(
        "vam_core_watch",
        {"mode": "sample", "atom": "Man", "atomB": "Her", "metric": "engagement", "seconds": 10},
        "sample",
        ENGAGEMENT_REPLY,
    )
    assert res.is_error is False, res.content[0].text
    s = res.structured_content
    assert s["samples"] == 200 and s["focused"] is True
    assert isinstance(s["last"], dict) and s["last"]["opening"]["kind"] == "vagina"
    assert isinstance(s["window"], dict)


@pytest.mark.asyncio
async def test_a_write_whose_result_will_not_type_says_it_WAS_applied_and_keeps_the_data() -> None:
    # A NaN from blown-up physics after a set_transform: the move already happened. Erasing the data
    # and saying only "error" invites a retry -- a second dpos moves it again.
    reply = {
        "atom": "Person",
        "controller": "control",
        "achieved": {"x": "NaN", "y": "0", "z": "0"},
    }
    res = await _call(
        "vam_core_set_transform",
        {"atom": "Person", "controller": "control", "position": {"x": 1, "y": 0, "z": 0}},
        "transform",
        reply,
    )
    assert res.is_error is True
    text = res.content[0].text
    assert "WAS applied" in text
    details = res.structured_content["details"]
    assert details["applied"] is True
    assert details["raw"]["achieved"]["x"] == "NaN"


@pytest.mark.asyncio
async def test_a_read_whose_result_will_not_type_keeps_the_raw_data_and_says_nothing_changed() -> (
    None
):
    reply = {
        "atom": "Person",
        "controller": "control",
        "position": {"x": "NaN", "y": "0", "z": "0"},
    }
    res = await _call(
        "vam_core_get_transform", {"atom": "Person", "controller": "control"}, "transform", reply
    )
    assert res.is_error is True
    details = res.structured_content["details"]
    assert details["applied"] is False
    assert details["raw"]["position"]["x"] == "NaN"
    assert "WAS applied" not in res.content[0].text


def _emitted_keys(cs_file: str) -> set[str]:
    """Every quoted key inside a `content[...]` index in a bridge op file, ternaries included."""
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "bepinex" / cs_file).read_text(
        encoding="utf-8"
    )
    keys: set[str] = set()
    for index in re.findall(r"content\[([^\]]*)\]", text):
        keys |= set(re.findall(r'"([A-Za-z]+)"', index))
    return keys


@pytest.mark.parametrize(
    ("cs_file", "tools"),
    [
        ("TransformOps.cs", ("vam_core_get_transform", "vam_core_set_transform")),
        ("StateOps.cs", ("vam_core_get_state",)),
    ],
)
def test_every_key_the_bridge_op_emits_is_declared(cs_file: str, tools: tuple[str, ...]) -> None:
    # Review finding 3: an undeclared sibling stays a STRING beside typed fields ("targetStored":
    # "false" next to "held": True) -- `if r["targetStored"]` is then truthy. Derived from the C#.
    defs = {d.name: d for d in core_tool_definitions()}
    declared: set[str] = set()
    for tool in tools:
        schema = defs[tool].output_schema
        assert schema is not None
        declared |= set(schema["properties"])
    missing = sorted(_emitted_keys(cs_file) - declared)
    assert not missing, f"{cs_file} emits keys its tools' output schemas do not declare: {missing}"


# --- deferred minors (review of P1-1 c) ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_call_through_vam_invoke_is_typed_like_the_direct_call() -> None:
    # vam_invoke is how a client with a stale catalogue reaches a tool; its results came back as
    # SimpleJSON's quoted strings ("40", "true") because only the DIRECT name was looked up.
    reply = {
        "source": "Person/geometry/probe",
        "samples": "40",
        "seconds": "2.0049",
        "focused": "true",
        "min": "0.47",
        "max": "0.48",
        "stable": "true",
        "meansWhat": "Settled.",
    }
    args = {"mode": "sample", "atom": "Person", "storable": "geometry", "param": "probe"}
    res = await _call("vam_invoke", {"name": "vam_core_watch", "arguments": args}, "sample", reply)
    assert res.is_error is False, res.content
    s = res.structured_content
    assert s["samples"] == 40 and s["stable"] is True and s["min"] == 0.47


def test_a_union_that_ALLOWS_a_string_leaves_the_string_alone() -> None:
    from vam_mcp.output_types import coerce

    # "10" is already valid against ["number", "string"]; retyping it would change its meaning.
    assert coerce("10", {"type": ["number", "string"]}) == "10"
    assert coerce("10", {"type": ["number", "null"]}) == 10


def test_no_published_schema_uses_a_construct_coerce_does_not_descend_into() -> None:
    # coerce() follows type/properties/items only. A schema adding anyOf/oneOf/allOf/$ref would
    # leave its primitives as quoted strings and every call would fail the hub's self-check: extend
    # coerce first. (No published schema uses them today, so it is not built -- YAGNI, guarded.)
    from vam_mcp.app import build_hub

    app = build_hub(MockVamTransport(), env={}, start_queue=False)

    def walk(node: Any) -> list[str]:
        if isinstance(node, dict):
            found = [k for k in ("anyOf", "oneOf", "allOf", "$ref") if k in node]
            return found + [f for v in node.values() for f in walk(v)]
        if isinstance(node, list):
            return [f for v in node for f in walk(v)]
        return []

    for tool in app.router.published_tools():
        assert walk(tool.output_schema) == [], tool.name


@pytest.mark.asyncio
async def test_a_WRITE_through_vam_invoke_that_will_not_type_still_says_it_was_applied() -> None:
    reply = {
        "atom": "Person",
        "controller": "control",
        "achieved": {"x": "NaN", "y": "0", "z": "0"},
    }
    args = {"atom": "Person", "controller": "control", "position": {"x": 1, "y": 0, "z": 0}}
    res = await _call(
        "vam_invoke", {"name": "vam_core_set_transform", "arguments": args}, "transform", reply
    )
    assert res.is_error is True
    assert "WAS applied" in res.content[0].text
    assert res.structured_content["details"]["applied"] is True


# --- deferred minor (P1-1 c follow-up): engagement-window and motion field schemas ----------------

WINDOW = {
    "windowSeconds": "10.0",
    "readSeconds": "9.5",
    "unreadableSeconds": "0.5",
    "engagedSeconds": "6.25",
    "engagedFraction": "0.66",
    "pullOuts": "2",
    "entries": "3",
    "flickers": "1",
    "debounceSeconds": "0.15",
    "unconfirmedChangeAtEnd": "true",
    "depthMin": "0.01",
    "depthMax": "0.12",
    "reversals": [{"kind": "in", "depth": "0.12", "atSeconds": "1.5"}],
    "reversalCount": "1",
    "reversalsTruncated": "false",
    "reversalMinM": "0.02",
    "ladderTime": [{"name": "Labia", "activeSeconds": "4.0", "activeFraction": "0.42"}],
}


@pytest.mark.asyncio
async def test_an_engagement_WINDOW_reports_real_numbers() -> None:
    reply = dict(ENGAGEMENT_REPLY, window=WINDOW)
    res = await _call(
        "vam_core_watch",
        {"mode": "sample", "atom": "Man", "atomB": "Her", "metric": "engagement", "seconds": 10},
        "sample",
        reply,
    )
    assert res.is_error is False, res.content[0].text
    w = res.structured_content["window"]
    assert w["pullOuts"] == 2 and w["engagedFraction"] == 0.66
    assert w["unconfirmedChangeAtEnd"] is True and w["reversalsTruncated"] is False
    assert w["reversals"][0] == {"kind": "in", "depth": 0.12, "atSeconds": 1.5}
    assert w["ladderTime"][0] == {"name": "Labia", "activeSeconds": 4.0, "activeFraction": 0.42}


@pytest.mark.asyncio
async def test_a_motion_START_reports_real_types() -> None:
    reply = {
        "started": "true",
        "target": "Person/control",
        "profile": "sine",
        "seconds": "30",
        "restore": "true",
        "startPosition": {"x": "0.1", "y": "1.0", "z": "-0.2"},
        "engagement": "false",
        "meansWhat": "Running on VaM's physics tick.",
    }
    res = await _call("vam_core_motion", {"mode": "status"}, "motion", reply)
    assert res.is_error is False, res.content[0].text
    s = res.structured_content
    assert s["started"] is True and s["seconds"] == 30 and s["engagement"] is False
    assert s["startPosition"] == {"x": 0.1, "y": 1.0, "z": -0.2}
    assert s["target"] == "Person/control"


@pytest.mark.asyncio
async def test_a_motion_STATUS_reports_real_types_including_its_window() -> None:
    reply = {
        "running": "false",
        "stopReason": "completed",
        "target": "Person/control",
        "profile": "sine",
        "seconds": "30",
        "elapsed": "30.01",
        "ticks": "2160",
        "rateHz": "71.9",
        "lastValue": "0.0",
        "maxOverride": "0.003",
        "clamped": "0",
        "restore": "true",
        "restored": "true",
        "restoring": "false",
        "startValue": "0.5",
        "engagement": WINDOW,
    }
    res = await _call("vam_core_motion", {"mode": "status"}, "motion", reply)
    assert res.is_error is False, res.content[0].text
    s = res.structured_content
    assert s["running"] is False and s["ticks"] == 2160 and s["rateHz"] == 71.9
    assert s["restored"] is True and s["clamped"] == 0
    assert s["engagement"]["pullOuts"] == 2  # the window, typed


def _keys_written(cs_file: str, receivers: tuple[str, ...]) -> set[str]:
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "bepinex" / cs_file).read_text(
        encoding="utf-8"
    )
    keys: set[str] = set()
    for receiver in receivers:
        keys |= set(re.findall(rf'\b{receiver}\["([A-Za-z]+)"\]', text))
        # Floats are written through EngagementWindow.PutFinite(<receiver>, "key", v) (M2).
        keys |= set(re.findall(rf'PutFinite\({receiver}, "([A-Za-z]+)"', text))
    return keys


def _declared(schema: dict[str, Any]) -> set[str]:
    return set(schema.get("properties", {}))


def test_every_key_motion_emits_is_declared() -> None:
    # Start builds `content`, status/stop build `c`; both replies share one published schema.
    schema = {d.name: d for d in core_tool_definitions()}["vam_core_motion"].output_schema
    assert schema is not None
    missing = sorted(_keys_written("MotionOps.cs", ("content", "c")) - _declared(schema))
    assert not missing, missing


def test_every_key_the_engagement_window_emits_is_declared() -> None:
    from vam_mcp.tools.schema_parts import ENGAGEMENT_WINDOW_OUTPUT

    declared = _declared(ENGAGEMENT_WINDOW_OUTPUT)
    for nested in ("reversals", "ladderTime"):
        declared |= _declared(ENGAGEMENT_WINDOW_OUTPUT["properties"][nested]["items"])
    missing = sorted(_keys_written("EngagementWindow.cs", ("r", "e")) - declared)
    assert not missing, missing


# --- review of the deferred-minors batch ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_status_READ_that_will_not_type_does_not_claim_it_was_applied() -> None:
    # Review M1: `applied` came from the TOOL's writes flag, which is per tool, so a motion status
    # (a read) that failed its self-check said "The operation WAS applied".
    res = await _call(
        "vam_core_motion", {"mode": "status"}, "motion", {"running": "true", "rateHz": "NaN"}
    )
    assert res.is_error is True
    text = res.content[0].text
    assert "WAS applied" not in text and "Nothing was changed" in text
    assert res.structured_content["details"]["applied"] is False


@pytest.mark.asyncio
async def test_a_mismatch_through_vam_invoke_names_the_TARGET_tool() -> None:
    # Review M3: the schema checked was the target's, but the message blamed vam_invoke.
    res = await _call(
        "vam_invoke",
        {"name": "vam_core_motion", "arguments": {"mode": "status"}},
        "motion",
        {"running": "true", "rateHz": "NaN"},
    )
    assert res.is_error is True
    assert "vam_core_motion: the result did not match" in res.content[0].text


_CS_TYPE = {"Float": "number", "Int": "integer", "Bool": "boolean"}


def _typed_keys(cs_file: str, receivers: tuple[str, ...]) -> dict[str, str]:
    """Every `<receiver>["key"].AsFloat/AsInt/AsBool` write, as key -> JSON type."""
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "bepinex" / cs_file).read_text(
        encoding="utf-8"
    )
    found: dict[str, str] = {}
    for receiver in receivers:
        for key, kind in re.findall(rf'\b{receiver}\["([A-Za-z]+)"\]\.As(Float|Int|Bool)\b', text):
            found[key] = _CS_TYPE[kind]
        for key in re.findall(rf'PutFinite\({receiver}, "([A-Za-z]+)"', text):
            found[key] = "number"
    # A regex that stops matching the C# must FAIL, not pass on an empty set.
    assert any(v == "number" for v in found.values()), f"no float writes found in {cs_file}"
    return found


def _type_of(schema: dict[str, Any], key: str) -> Any:
    return schema["properties"][key]["type"]


def test_the_DECLARED_types_match_what_the_bridge_writes() -> None:
    # Review M4: the drift tests compared key NAMES only; an AsFloat -> AsInt change in the C#
    # would have slipped through.
    from vam_mcp.tools.schema_parts import ENGAGEMENT_WINDOW_OUTPUT

    motion = {d.name: d for d in core_tool_definitions()}["vam_core_motion"].output_schema
    assert motion is not None
    for key, kind in _typed_keys("MotionOps.cs", ("content", "c")).items():
        declared = _type_of(motion, key)
        assert kind == declared or kind in declared, (key, kind, declared)
    window = ENGAGEMENT_WINDOW_OUTPUT
    items = {
        **window["properties"]["reversals"]["items"]["properties"],
        **window["properties"]["ladderTime"]["items"]["properties"],
    }
    for key, kind in _typed_keys("EngagementWindow.cs", ("r", "e")).items():
        spec = window["properties"].get(key) or items[key]
        assert spec["type"] == kind, (key, kind, spec["type"])


@pytest.mark.asyncio
async def test_a_real_hold_reply_comes_back_fully_typed() -> None:
    # Review of Task 10 step 3 (I-5): through the merged tool, mode hold was half-typed (frames and
    # tolerance coerced by sample's fields, held/badFrames/worstDrift left as strings). The reply
    # here is the bridge's RECORDED one (tests/fixtures/wire/replies/vam_core_watch.json, hold).
    import json
    from pathlib import Path

    doc = json.loads(
        (Path(__file__).parent / "fixtures" / "wire" / "replies" / "vam_core_watch.json").read_text(
            encoding="utf-8"
        )
    )
    hold = next(p for p in doc["probes"] if p["label"] == "hold")
    reply = hold["entries"][0]["reply"]["content"]
    args = {
        "mode": "hold",
        "atom": "Person",
        "controller": "hipControl",
        "expected": {"x": 0, "y": 1, "z": 0},
        "tolerance": 0.01,
    }
    res = await _call("vam_core_watch", args, "sample", reply)
    assert res.is_error is False, res.content
    s = res.structured_content
    assert s["held"] is True and s["badFrames"] == 0 and s["firstBadFrame"] == -1
    assert s["worstDrift"] == 0.0 and s["frames"] == 30 and s["tolerance"] == 0.01


# --- Task 13 item 1: the engagement READING (`sample`'s `last` for metric engagement) ------------

#: A full reading as EngagementOps.MeasureEngagement writes it, primitives quoted as SimpleJSON
#: sends them.
READING: dict[str, Any] = {
    "shaft": {
        "base": {"x": "0.1", "y": "0.9", "z": "0.2"},
        "up": {"x": "0", "y": "0", "z": "1"},
        "tip": {"x": "0.1", "y": "0.9", "z": "0.38"},
        "length": "0.18",
        "radius": "0.017",
        "segments": [{"x": "0.1", "y": "0.9", "z": "0.2"}, {"x": "0.1", "y": "0.9", "z": "0.38"}],
    },
    "opening": {
        "kind": "vagina",
        "landmark": "LabiaTrigger",
        "position": {"x": "0.1", "y": "0.91", "z": "0.33"},
        "canal": {"x": "0", "y": "0", "z": "1"},
    },
    "alongShaft": "0.1288",
    "depth": "0.0512",
    "depthNorm": "0.284",
    "lateral": "0.004",
    "angleDeg": "3.5",
    "captureRadius": "0.017",
    "engaged": "true",
    "ladder": [{"name": "VaginaTrigger", "active": "true"}],
    "ladderMissing": [],
    "ladderMeans": "active = some collider is inside that trigger volume",
    "formula": "ToySerialController: ...",
}


@pytest.mark.asyncio
async def test_an_engagement_READING_reports_real_types() -> None:
    res = await _call(
        "vam_core_watch",
        {"mode": "sample", "atom": "Man", "atomB": "Her", "metric": "engagement", "seconds": 10},
        "sample",
        dict(ENGAGEMENT_REPLY, last=READING),
    )
    assert res.is_error is False, res.content[0].text
    last = res.structured_content["last"]
    assert last["engaged"] is True
    assert last["depth"] == 0.0512 and isinstance(last["lateral"], float)
    assert last["shaft"]["length"] == 0.18
    assert last["shaft"]["segments"][0]["x"] == 0.1
    assert last["opening"]["position"]["y"] == 0.91
    assert last["ladder"][0]["active"] is True
    assert last["opening"]["kind"] == "vagina" and last["opening"]["landmark"] == "LabiaTrigger"
    # The text an agent reads carries the same real types.
    assert '"engaged": true' in res.content[0].text


@pytest.mark.asyncio
async def test_a_CLAMPED_reading_types_without_its_depth() -> None:
    # Past the tip: no depth fields at all (a clamped t is not a measured depth); a caller-chosen
    # landmark: no canal, no angleDeg. Nothing the schema declares may be required.
    clamped = {
        k: v
        for k, v in READING.items()
        if k not in ("alongShaft", "depth", "depthNorm", "angleDeg")
    }
    clamped["engaged"] = "false"
    clamped["clamped"] = "past-tip"
    clamped["opening"] = {k: v for k, v in READING["opening"].items() if k != "canal"}
    clamped["ladder"] = []
    res = await _call(
        "vam_core_watch",
        {"mode": "sample", "atom": "Man", "atomB": "Her", "metric": "engagement", "seconds": 10},
        "sample",
        dict(ENGAGEMENT_REPLY, last=clamped),
    )
    assert res.is_error is False, res.content[0].text
    last = res.structured_content["last"]
    assert last["engaged"] is False and last["clamped"] == "past-tip"
    assert "depth" not in last and "canal" not in last["opening"]


def _measure_engagement_source() -> str:
    """The body of EngagementOps.MeasureEngagement only: the same file builds other replies
    (`content`/`e` for the window op) whose keys must not count as reading keys."""
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "bepinex" / "EngagementOps.cs").read_text(
        encoding="utf-8"
    )
    start = text.index("static JSONClass MeasureEngagement(")
    end = text.index("return content;", start)
    return text[start:end]


#: receiver variable in MeasureEngagement -> path to that level in the reading schema.
_READING_LEVELS = {
    "content": (),
    "shaft": ("shaft",),
    "openNode": ("opening",),
    "e": ("ladder", "items"),
}


def _reading_level(path: tuple[str, ...]) -> dict[str, Any]:
    from vam_mcp.tools.sampling import ENGAGEMENT_READING_OUTPUT

    node: dict[str, Any] = ENGAGEMENT_READING_OUTPUT
    for step in path:
        node = node[step] if step == "items" else node["properties"][step]
    return node


#: A key as the C# writes it: `receiver["key"]`.
_KEY = r'\["([A-Za-z0-9_]+)"\]'


def test_every_JSON_object_the_reading_builds_is_a_checked_level() -> None:
    # Review of item 1: a new nested object (`var stroke = new JSONClass()`) would have its parent
    # key checked and its own keys skipped. Every object MeasureEngagement builds must be mapped.
    import re

    built = set(re.findall(r"\bvar (\w+) = new JSONClass\(\)", _measure_engagement_source()))
    assert built == set(_READING_LEVELS), sorted(built ^ set(_READING_LEVELS))


def test_every_key_the_engagement_reading_emits_is_declared() -> None:
    import re

    body = _measure_engagement_source()
    for receiver, path in _READING_LEVELS.items():
        keys = set(re.findall(rf"\b{receiver}{_KEY}", body))
        keys |= set(re.findall(rf'PutFinite\({receiver}, "([A-Za-z0-9_]+)"', body))
        # Per level, not a total (review of item 1): a renamed receiver must FAIL here, not
        # quietly drop its level out of the check while the other levels keep a total up.
        assert keys, f"no key written to {receiver!r}: was it renamed?"
        missing = sorted(keys - _declared(_reading_level(path)))
        assert not missing, (receiver, missing)


def test_the_engagement_reading_DECLARES_what_the_bridge_writes() -> None:
    import re

    body = _measure_engagement_source()
    for receiver, path in _READING_LEVELS.items():
        level = _reading_level(path)
        typed = re.findall(rf"\b{receiver}{_KEY}\.As(Float|Int|Bool)\b", body)
        typed += [(k, "Float") for k in re.findall(rf"\b{receiver}{_KEY} = FloatNode\(", body)]
        for key, kind in typed:
            assert level["properties"][key]["type"] == _CS_TYPE[kind], (receiver, key, kind)
        # Vec3Node(...) writes are xyz objects.
        vectors = re.findall(rf"\b{receiver}{_KEY} = Vec3Node\(", body)
        for key in vectors:
            assert level["properties"][key]["properties"].keys() == {"x", "y", "z"}, key
        # Per level (review of item 1): a level whose writes stop matching must FAIL, not drop
        # out of the check while the other levels keep a total up.
        assert typed or vectors, f"no typed write found for {receiver!r}: was it renamed?"


@pytest.mark.asyncio
async def test_the_RECORDED_engagement_reading_comes_back_typed() -> None:
    # Review of item 1: anchor the schema to what the bridge really sent, not to a hand-built
    # reading (tests/fixtures/wire/replies/vam_core_watch.json, probe `engagement`: past the tip,
    # so no depth fields, an angleDeg, an empty ladder and four missing triggers).
    import json
    from pathlib import Path

    doc = json.loads(
        (Path(__file__).parent / "fixtures" / "wire" / "replies" / "vam_core_watch.json").read_text(
            encoding="utf-8"
        )
    )
    probe = next(p for p in doc["probes"] if p["label"] == "engagement")
    reply = probe["entries"][0]["reply"]["content"]
    args = {"mode": "sample", "atom": "Man", "atomB": "Her", "metric": "engagement"}
    res = await _call("vam_core_watch", args, "sample", reply)
    assert res.is_error is False, res.content
    last = res.structured_content["last"]
    assert last["engaged"] is False and last["clamped"] == "past-tip"
    assert last["angleDeg"] == 180.0 and isinstance(last["lateral"], float)
    assert isinstance(last["shaft"]["length"], float)
    assert last["opening"]["canal"] == {"x": 0.0, "y": -1.0, "z": 0.0}
    assert last["ladder"] == [] and len(last["ladderMissing"]) == 4
