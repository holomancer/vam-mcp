# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VPB's own per-load timings, read from its log (spec 2026-11-20 scene-load-progress, Task 6).

An OPT-IN read in the VPB adapter (`vam_adapter_vpb_load_stats`): core never parses VPB's log.
`two-loads.txt` holds the lines VPB 0.32.688 wrote for two MacGruber Benchmark loads on this PC,
verbatim, with unrelated lines interleaved; `profile-line.txt` is the per-phase line built from
VPB's emit code (VamSceneLoadPhaseProfiler.Emit), which VPB writes only with ProfileScenePhases on.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import vpb_adapter
from vam_mcp.models import PermissionClass
from vam_mcp.untrusted_text import Kind, row_for
from vam_mcp.vpb_load_stats import PROFILE_REASON, load_stats, newest_log, parse

FIXTURES = Path(__file__).parent / "fixtures" / "vpb"
TWO = (FIXTURES / "two-loads.txt").read_text(encoding="utf-8")
PROFILE = (FIXTURES / "profile-line.txt").read_text(encoding="utf-8")
SCENE = "MacGruber.Benchmark.5:/Saves/scene/MacGruber/Benchmark/Benchmark.json"


def test_two_real_loads_are_grouped_by_their_start_lines() -> None:
    loads = parse(TWO)
    assert [ld["scene"] for ld in loads] == [SCENE, SCENE]
    assert loads[0]["at"] == "2026-11-20T09:29:20.9240925Z"
    assert loads[1]["at"] == "2026-11-20T09:31:51.3997180Z"
    assert loads[0]["durS"] == pytest.approx(36.88024)
    assert loads[1]["durS"] == pytest.approx(24.81906)
    assert loads[0]["internalMs"] == pytest.approx(1003.84)
    assert loads[1]["internalMs"] == pytest.approx(334.52)


def test_total_and_lifecycle_and_end_detection_are_kept_apart() -> None:
    first = parse(TWO)[0]
    assert first["total"] == {"endReason": "AutoEnd.NotLoading+ImagesIdleWindow", "ms": 36880.24}
    assert first["lifecycle"]["dur"]["value"] == 36.88
    assert first["lifecycle"]["preLoadInternal"] == {"text": "0.02s", "value": 0.02, "unit": "s"}
    assert first["lifecycle"]["worldUi"] == "n/a"
    end = first["endDetection"]
    assert end["endReason"] == "AutoEnd.NotLoading+ImagesIdleWindow"
    assert end["preNotLoading"]["value"] == 33.23 and end["tailTicks"]["value"] == 33
    assert first["settle"]["softReady"]["value"] == 2.27
    assert first["settle"]["atoms"]["text"] == "4->47"


def test_scene_load_stats_parse_incl_plus_minus_deltas() -> None:
    first, second = parse(TWO)
    stats = first["stats"]
    assert stats["dur"]["value"] == 36.88 and stats["frames"]["value"] == 351
    assert stats["fpsavg"]["value"] == 9.5
    assert stats["framems.p95"]["value"] == 464.3
    assert stats["mem.alloc"]["value"] == 2.49 and stats["mem.alloc"]["unit"] == "GB"
    assert stats["mem.alloc"]["delta"] == {"value": 860.01, "unit": "MB"}
    assert second["stats"]["mem.alloc"]["delta"] == {"value": -62.39, "unit": "MB"}


def test_perf_lines_group_by_category_generically() -> None:
    first, second = parse(TWO)
    perf = first["perf"]["plugin_create"]
    assert perf["samples"] == 18 and perf["total_ms"] == 477.66 and perf["max_ms"] == 155.88
    # A `periodic` interval is not a load's: never grouped as scene_end.
    assert "perf" not in second


def test_the_profile_line_parses_phases_hooks_and_slow_frames() -> None:
    (load,) = parse(TWO.splitlines()[0] + "\n" + PROFILE)
    phases = load["phases"]
    assert phases["totalMs"] == 41234
    assert phases["phases"][0] == {"name": "Clear + Unload", "ms": 812, "enters": 1}
    assert phases["phases"][1] == {"name": "Loading Atoms", "ms": 20311, "enters": 2}
    assert [p["name"] for p in phases["phases"]] == [
        "Clear + Unload",
        "Loading Atoms",
        "Restoring Atoms",
        "Post-Restore",
        "Waiting Async Load",
    ]
    assert phases["vpbHooks"]["fileExists"] == {"ms": 402, "calls": 29734}
    assert phases["unity"]["bundleLoadAsset"] == {"ms": 640, "calls": 120}
    assert phases["slowFrames"] == [
        {"ms": 3166, "phase": "Loading Atoms"},
        {"ms": 2009, "phase": "Restoring Atoms"},
    ]
    assert "phases" not in load.get("reasons", {})


def test_without_a_profile_line_the_reason_names_ProfileScenePhases_in_VPB_cfg() -> None:
    first = parse(TWO)[0]
    assert "phases" not in first
    assert first["reasons"]["phases"] == PROFILE_REASON
    assert "[SceneLoad] ProfileScenePhases" in PROFILE_REASON
    assert "BepInEx\\config\\VPB.cfg" in PROFILE_REASON


def test_a_load_without_a_start_line_is_grouped_by_scene() -> None:
    lines = TWO.splitlines()
    tail = "\n".join(lines[3:9])  # first load from SCENE_LOAD_TOTAL on: its start line is gone
    (load,) = parse(tail)
    assert load["scene"] == SCENE and load["total"]["ms"] == 36880.24
    assert load["at"] == "2026-11-20T09:29:56.8270711Z"


def test_a_parenthetical_annotates_the_field_before_it() -> None:
    # Found live (2026-11-20): "(37.2%)" and "(last:47)" landed in `unparsed`, cut off from the
    # figure they qualify.
    settle = parse(TWO)[0]["settle"]
    assert settle["busy"]["value"] == 16 and settle["busy"]["percent"] == 37.2
    assert settle["atoms"] == {"text": "4->47", "from": 4, "to": 47, "last": 47}
    assert settle["persons"] == {"text": "0->1", "from": 0, "to": 1, "last": 1}
    assert "unparsed" not in settle


def test_unknown_tokens_stay_raw() -> None:
    first = parse(TWO.replace("onDemandRetries:7", "onDemandRetries:7 (odd) stray"))[0]
    assert first["settle"]["unparsed"] == ["stray"]
    assert first["settle"]["onDemandRetries"]["note"] == "odd"
    lone = parse(TWO.replace("dur:36.88s window", "(lead) dur:36.88s window"))[0]
    assert "(lead)" in lone["settle"]["unparsed"]
    assert any("SCENE_LOAD_SETTLE" in line for line in first["raw"])


def test_the_prefix_column_does_not_matter() -> None:
    bare = "\n".join(line.replace("09:29:56 (vb_warn) ", "") for line in TWO.splitlines()[:9])
    assert parse(bare)[0]["endDetection"] == parse(TWO)[0]["endDetection"]


def test_raw_is_capped_per_load() -> None:
    perf = next(ln for ln in TWO.splitlines() if "interval=scene_end" in ln)
    # Scene-less lines attach to the current load (a repeated scene line is a new load, M6).
    many = TWO.splitlines()[0] + "\n" + "\n".join([perf] * 40)
    assert len(parse(many)[0]["raw"]) == 20


def _vam(tmp_path: Path, logs: dict[str, tuple[str, float]]) -> Path:
    root = tmp_path / "VaMX"
    folder = root / "BepInEx" / "VPB" / "logs"
    folder.mkdir(parents=True)
    for name, (text, mtime) in logs.items():
        (folder / name).write_text(text, encoding="utf-8")
        os.utime(folder / name, (mtime, mtime))
    return root


def test_newest_log_not_before_the_launch(tmp_path: Path) -> None:
    root = _vam(tmp_path, {"VPB-a.log": ("old", 1000.0), "VPB-b.log": ("new", 2000.0)})
    newest = newest_log(root, None)
    assert newest is not None and newest.name == "VPB-b.log"
    assert newest_log(root, 3000.0) is None


def test_path_filter_and_last_bounds(tmp_path: Path) -> None:
    lines = TWO.splitlines()
    second = [i for i, ln in enumerate(lines) if "scene load started" in ln][1]
    first_block = [ln.replace(SCENE, "Saves/scene/Other.json") for ln in lines[:second]]
    other = "\n".join(first_block + lines[second:])  # the first load is another scene
    root = _vam(tmp_path, {"VPB-x.log": (other, 2000.0)})
    out = load_stats(root, None, last=10, path=None)
    assert [ld["scene"] for ld in out["loads"]] == ["Saves/scene/Other.json", SCENE]
    assert out["log"] == "BepInEx/VPB/logs/VPB-x.log"
    assert len(load_stats(root, None, last=1, path=None)["loads"]) == 1
    only = load_stats(
        root, None, last=10, path="Saves\\scene\\MacGruber\\Benchmark\\Benchmark.json"
    )
    assert [ld["scene"] for ld in only["loads"]] == [SCENE]


def test_no_log_is_a_reason_not_an_error(tmp_path: Path) -> None:
    out = load_stats(tmp_path, None, last=1, path=None)
    assert out["loads"] == [] and "BepInEx" in out["reasons"]["log"]


def test_the_tool_is_declared_read_only() -> None:
    decl = {d.local_name: d for d in vpb_adapter.tool_declarations()}["load_stats"]
    assert decl.declared_permission is PermissionClass.READ
    assert len(decl.description) <= 400
    props = decl.input_schema["properties"]
    assert props["last"]["minimum"] == 1 and props["last"]["maximum"] == 10
    assert set(props) == {"last", "path"}
    assert vpb_adapter.LOAD_STATS_TOOL == "vam_adapter_vpb_load_stats"
    assert vpb_adapter.LOAD_STATS_TOOL in vpb_adapter.merged_names()  # refused while unbound


def test_it_points_to_vpbs_own_live_reading_of_the_last_load() -> None:
    """A VPB with its own tools publishes measure_performance, whose last_scene_load reads the load
    live rather than from the log; an agent that sees both should know which answers what."""
    decl = {d.local_name: d for d in vpb_adapter.tool_declarations()}["load_stats"]
    assert "measure_performance" in decl.description
    assert "last_scene_load" in decl.description


def test_raw_lines_are_scanned_as_untrusted_log_prose() -> None:
    row = row_for(vpb_adapter.LOAD_STATS_TOOL)
    assert row.kind is Kind.PROSE and "log" in row.source.lower()


@pytest.mark.parametrize("via_invoke", [False, True], ids=["direct", "vam_invoke"])
async def test_the_router_serves_it_hub_side_with_no_lease(
    tmp_path: Path, via_invoke: bool
) -> None:
    """G-050: `vam_invoke {name: <it>}` reaches it exactly as a direct call does; it used to send
    the name to the bridge ('unknown VaM tool'), because only the direct path special-cased it."""
    from tests.test_vam_process_tool import ME, OTHER, FakeOS  # noqa: F401 - the shared rig parts
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.lease import Requester
    from vam_mcp.lease_gate import LeaseGate
    from vam_mcp.models import ProviderKind
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.paths import WriteScope
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.registry import ProviderRegistry
    from vam_mcp.router import HubRouter
    from vam_mcp.testing import MockVamTransport

    root = _vam(tmp_path, {"VPB-x.log": (TWO, 2000.0)})
    (root / "VaM_Data").mkdir()
    (root / "VaM.exe").write_text("", encoding="utf-8")
    shutil.copy(FIXTURES / "two-loads.txt", root / "BepInEx" / "VPB" / "logs" / "VPB-x.log")
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    registry.register(
        vpb_adapter.PROVIDER_ID, ProviderKind.ADAPTER, vpb_adapter.tool_declarations()
    )
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=MockVamTransport(), queue=queue, policy=PolicyEngine(), now=lambda: 1.0,
        registry=registry,
    )  # fmt: skip
    disp.write_scope = WriteScope(vam_root=root)
    gate = LeaseGate(tmp_path / "lease.json", alive=lambda _pid: True)
    gate.bind("me", Requester(ME, 111))
    gate.bind("other", Requester(OTHER, 222))
    router = HubRouter(disp, registry, lease=gate, process_ops=FakeOS().ops())
    try:
        await router.route("other", "c", "vam_lease", {"mode": "acquire", "label": "busy"})
        if via_invoke:
            out: Any = await router.route(
                "me",
                "c",
                "vam_invoke",
                {"name": vpb_adapter.LOAD_STATS_TOOL, "arguments": {"last": 2}},
            )
        else:
            out = await router.route("me", "c", vpb_adapter.LOAD_STATS_TOOL, {"last": 2})
        assert [ld["scene"] for ld in out["loads"]] == [SCENE, SCENE]
    finally:
        await queue.aclose()


# --- final review fixes -------------------------------------------------------------------------


def test_nan_and_infinity_stay_text_never_a_non_json_number() -> None:
    # Review M5: json.dumps would emit NaN/Infinity, which is not JSON.
    import json

    start = TWO.splitlines()[0]
    line = (
        "[Message:  VPB.Perf] 2026-11-20T09:29:56.8Z [VB] PERF interval=scene_end x "
        "total_ms=NaN avg_ms=Infinity"
    )
    (load,) = parse(start + "\n" + line)
    assert load["perf"]["x"] == {"total_ms": "NaN", "avg_ms": "Infinity"}
    json.dumps(load, allow_nan=False)


def test_a_line_of_another_scene_does_not_split_a_load() -> None:
    # Review M6: A start, a B-tagged line, then A's TOTAL -> A's TOTAL joins A, not a third load.
    lines = TWO.splitlines()
    second = [i for i, ln in enumerate(lines) if "scene load started" in ln][1]
    first = lines[:second]
    stray = first[1].replace(SCENE, "Saves/scene/Other.json")  # an INTERNAL line of another scene
    loads = parse("\n".join([first[0], stray] + first[2:]))
    assert [ld["scene"] for ld in loads] == [SCENE, "Saves/scene/Other.json"]
    assert loads[0]["total"]["ms"] == 36880.24


def test_two_start_less_loads_of_one_scene_stay_apart() -> None:
    lines = [ln for ln in TWO.splitlines() if "scene load started" not in ln]
    loads = parse("\n".join(lines))
    assert [ld["total"]["ms"] for ld in loads] == [36880.24, 24819.06]


def test_the_scan_row_names_vpbs_own_log_and_is_not_hub_authored() -> None:
    # Review M7: every key but `reasons` comes from the log.
    row = row_for(vpb_adapter.LOAD_STATS_TOOL)
    assert "BepInEx/VPB/logs" in row.source and row.hub_authored is False


def test_a_missing_perf_line_is_named_like_the_others() -> None:
    # Validation: ClaudeTest had no `[VB] PERF interval=scene_end` line and nothing said so.
    lines = [line for line in TWO.splitlines() if "[VB] PERF interval=scene_end" not in line]
    first = parse("\n".join(lines))[0]
    assert "perf" not in first
    assert "[VB] PERF interval=scene_end" in first["reasons"]["perf"]


def test_a_parenthetical_never_overwrites_the_fields_own_keys() -> None:
    # Review Minor 7: `(value:3)` must not replace the value; a signed number stays a number.
    from vam_mcp.vpb_load_stats import _kv

    out = _kv(["busy:16 (value:3) last:2 (last:-47)"])
    assert out["busy"]["value"] == 16 and out["busy"]["note"] == "value:3"
    assert out["last"]["last"] == -47


def test_a_parenthetical_after_a_stray_token_is_not_attached_across_it() -> None:
    # Sweep survivor: a stray token closes the previous field, so "(37.2%)" after it is unparsed.
    from vam_mcp.vpb_load_stats import _kv

    out = _kv(["busy:16 stray (37.2%)"])
    assert "percent" not in out["busy"]
    assert out["unparsed"] == ["stray", "(37.2%)"]
