# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Dispatch equivalence (pre-launch spec 6a): every tool still sends VaM the same messages, makes
the same authorization decisions and returns the same results and errors as when it was
recorded, before the tool table was restructured.

`scripts/dispatch_equivalence.py --record` wrote tests/fixtures/dispatch/ from the code as it was.
Every RECORDED case is replayed here, from its recorded definition, in a fresh probe world. A
restructure that changes any frame, timeout, authorization, result or error fails this.
"""

from __future__ import annotations

import functools
import importlib
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import vam_process
from vam_mcp.router import hub_tool_definitions

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "dispatch_equivalence", ROOT / "scripts" / "dispatch_equivalence.py"
)
assert _spec is not None and _spec.loader is not None
de: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("dispatch_equivalence", de)
_spec.loader.exec_module(de)

RECORD = "python scripts/dispatch_equivalence.py --record"
COMPARED = ("frames", "timeouts", "authorizations", "outcome", "results", "errors")


@functools.cache
def _recorded() -> dict[str, dict[str, Any]]:
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(de.OUT.glob("*.json"))
    }


def _recorded_cases() -> list[tuple[str, str]]:
    return [(tool, case) for tool, doc in _recorded().items() for case in sorted(doc["cases"])]


def _case(tool: str, name: str) -> Any:
    return de.case_from(tool, name, _recorded()[tool]["cases"][name]["definition"])


def _replay(tool: str, name: str) -> dict[str, Any]:
    got: dict[str, Any] = json.loads(json.dumps(de.run_case(_case(tool, name)), sort_keys=True))
    return got


def test_every_published_tool_has_recorded_cases() -> None:
    tools = {t.name for t in hub_tool_definitions() if not t.name.endswith("_commit")}
    assert set(_recorded()) == tools, f"re-record: {RECORD}"


def test_the_recorder_makes_exactly_the_recorded_cases() -> None:
    # Both ways: a case the recorder no longer makes is a dropped probe; a new one is unrecorded.
    made = {(c.tool, c.name): c.definition() for c in de.cases()}
    recorded = {
        (tool, name): case["definition"]
        for tool, doc in _recorded().items()
        for name, case in doc["cases"].items()
    }
    assert set(made) == set(recorded), (
        f"only made: {sorted(set(made) - set(recorded))[:5]}; "
        f"only recorded: {sorted(set(recorded) - set(made))[:5]}; re-record: {RECORD}"
    )
    changed = [key for key in made if json.loads(json.dumps(made[key])) != recorded[key]]
    assert not changed, f"definitions differ: {changed[:5]}; re-record: {RECORD}"


def test_each_tool_is_recorded_on_its_error_paths_too() -> None:
    # Spec 6a: every tool with its error paths, not only the happy path.
    for tool, doc in _recorded().items():
        kinds = {case.split(":", 1)[0] for case in doc["cases"]}
        assert {"probe", "refused", "lease_held"} <= kinds, tool


@pytest.mark.parametrize(
    "prefix", ["invalid:", "denied:", "audio:", "path:", "gated:", "excluded:"]
)
def test_every_refusal_case_is_refused_before_anything_reaches_vam(prefix: str) -> None:
    # Each of these is a rule the hub enforces itself. A case that reaches VaM is not testing the
    # rule it is named for: fix the case (or the code), do not record it.
    found = 0
    for tool, doc in _recorded().items():
        for name, case in doc["cases"].items():
            if not name.startswith(prefix):
                continue
            found += 1
            assert case["frames"] == [], f"{tool} {name} reached VaM"
            assert case["errors"], f"{tool} {name} was not refused"
    assert found, f"no {prefix} cases recorded"


def test_every_denied_case_records_the_policy_decision() -> None:
    for tool, doc in _recorded().items():
        for name, case in doc["cases"].items():
            if name.startswith(("denied:", "audio:")):
                decisions = [a["denied"] for a in case["authorizations"] if a["denied"]]
                assert decisions, f"{tool} {name}: the refusal did not come from authorization"


def test_errors_are_recorded_whole_with_their_category() -> None:
    # Review I4: the outcome line is cut at 160 characters; the error record is not.
    case = _recorded()["vam_core_set_param"]["cases"]["audio:output-state"]
    (error,) = case["errors"]
    assert error["category"] == "permission_denied"
    assert len(error["message"]) > 160 and error["message"].endswith("Nothing was changed.")


def test_vam_process_cases_do_not_depend_on_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review I5: with VaM open, the real process table would change the result.
    monkeypatch.setattr(vam_process, "_vam_table", lambda: {4243: "VaM.exe"})
    for name in ("probe:default", "lease_held", "steps:launch-close"):
        expected = {k: _recorded()["vam_process"]["cases"][name][k] for k in COMPARED}
        assert _replay("vam_process", name) == expected, name


#: Cases whose results carry paths: the ones CI failed while this PC passed (2026-12-01).
_PATH_CASES = (
    ("vam_core_capture", "probe:default"),
    ("vam_core_capture", "probe:zoom"),
    ("vam_core_export_person", "probe:default"),
    ("vam_core_audio_import", "probe:default"),
    ("vam_process", "steps:launch-close"),
)


@pytest.mark.parametrize("kind", ["another name for it", "a short name", "a space"])
@pytest.mark.parametrize(("tool", "case"), _PATH_CASES)
def test_the_replay_does_not_depend_on_how_TEMP_is_spelled(
    tool: str, case: str, kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The runner's TEMP is an 8.3 name (C:/Users/RUNNER~1/...), which the hub resolves: the probe
    # world's root and the paths in a result were two spellings of one folder, and the mask knew
    # one. A junction is another spelling on every volume, 8.3 names or not.
    real = tmp_path / {"a short name": "RUNNER~1", "a space": "Jo Smith"}.get(kind, "real")
    real.mkdir()
    temp = real
    if kind == "another name for it":
        winapi: Any = importlib.import_module("_winapi")
        temp = tmp_path / "alias"
        winapi.CreateJunction(str(real), str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    expected = {k: _recorded()[tool]["cases"][case][k] for k in COMPARED}
    assert _replay(tool, case) == expected


@pytest.mark.parametrize(("tool", "case"), _recorded_cases(), ids=lambda v: str(v))
def test_dispatch_is_what_was_recorded(tool: str, case: str) -> None:
    recorded = _recorded()[tool]["cases"][case]
    expected = {k: recorded[k] for k in COMPARED}
    assert _replay(tool, case) == expected, (
        f"{tool} {case}: the tool now sends, decides or returns something else than recorded"
    )


def test_every_mode_of_a_merged_tool_is_recorded_missing_each_argument_its_member_requires() -> (
    None
):
    # Task 10 step 6: the merged schema requires only what EVERY mode needs (mode, scope), so
    # add_plugin's own required `url` left the recording with the default mode -- the old tool's
    # missing:url case was silently dropped. Each mode's member keeps its own missing cases.
    from vam_mcp.tools import merges, records

    recorded = _recorded()
    found = records()
    for name, merge in merges.MERGES.items():
        cases = set(recorded[name]["cases"])
        probes = de.wire._probes_of(next(d for d in hub_tool_definitions() if d.name == name))
        default_mode = probes[0][1].get("mode")
        for _label, args in probes:
            mode = args.get("mode")
            member = merge.modes.get(str(mode))
            if member is None:
                continue
            required = found[member].definition.input_schema.get("required", [])
            for arg in required:
                if arg not in args or arg == "mode":
                    continue
                want = f"missing:{arg}" if mode == default_mode else f"missing:{arg}:{mode}"
                assert want in cases, (name, mode, want)


def test_a_merged_tools_default_mode_is_recorded_wrong_typed_only_on_ITS_OWN_arguments() -> None:
    # Task 10 step 7: the default mode's bad:<prop> cases came from the merged schema, so mode
    # item got bad:includeNonReal (remove_all's argument: refused as unknown, not as wrong-typed)
    # and lost wear_item's own bad:worn. Each default-mode bad case names its member's argument.
    from vam_mcp.tools import merges, records

    recorded = _recorded()
    found = records()
    for name, merge in merges.MERGES.items():
        probes = de.wire._probes_of(next(d for d in hub_tool_definitions() if d.name == name))
        member = merge.modes[str(probes[0][1].get("mode"))]
        own = set(found[member].definition.input_schema.get("properties", {}))
        bad = {
            c.split(":")[1]
            for c in recorded[name]["cases"]
            if c.count(":") == 1 and c.startswith("bad:")
        }
        assert bad <= own | {"mode"}, (name, sorted(bad - own))


def test_a_merged_default_mode_keeps_EXACTLY_its_members_own_wrong_type_cases() -> None:
    # Task 10 step 8: the merged `mode` (a string, sorted first) took the string slot of the
    # one-case-per-type rule, so screenshot's bad:path was dropped for bad:mode. The default mode
    # records what its member alone would: one case per type over the member's own arguments.
    from vam_mcp.tools import merges, records

    recorded = _recorded()
    found = records()
    for name, merge in merges.MERGES.items():
        probes = de.wire._probes_of(next(d for d in hub_tool_definitions() if d.name == name))
        member = merge.modes[str(probes[0][1].get("mode"))]
        props = found[member].definition.input_schema.get("properties", {})
        hidden = set(merge.fixed.get(str(probes[0][1].get("mode")), {}))
        want: list[str] = []
        kinds: set[str] = set()
        for prop in sorted(p for p in props if p not in hidden):
            if de._kind(props[prop]) not in kinds:
                kinds.add(de._kind(props[prop]))
                want.append(prop)
        got = sorted(
            c.split(":")[1]
            for c in recorded[name]["cases"]
            if c.startswith("bad:") and c.count(":") == 1
        )
        # ... plus the merged `mode` itself, recorded outside the one-per-type rule.
        assert got == sorted([*want, "mode"]), (name, got, want)


def test_a_bare_named_case_of_a_merged_tool_is_its_DEFAULT_mode() -> None:
    # Task 10 step 9: save_look's scope enum case was recorded as a bare "enum:scope=session",
    # which reads as the default mode (scene) -- it was built on mode look's probe. A case built on
    # another mode's probe carries ":<mode>".
    from vam_mcp.tools import merges

    for name, merge in merges.MERGES.items():
        tool = next(d for d in hub_tool_definitions() if d.name == name)
        default_mode = de.wire._probes_of(tool)[0][1].get("mode")
        for case in de._tool_cases(tool):
            if case.name.endswith(":mode"):
                continue
            tail = case.name.rsplit(":", 1)[-1]
            # ... and the other direction (review of step 9, M-4): a ":<mode>" case is that mode's.
            want = tail if tail in merge.modes else default_mode
            for _called, args in case.calls:
                if "mode" in args and args["mode"] in merge.modes:
                    assert args["mode"] == want, (name, case.name, args["mode"])
