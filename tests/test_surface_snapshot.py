# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-3 acceptance gate, step 1: the published surface is committed BEFORE anything moves.

The owner asked for P2-3 (the core_tools.py restructure) to be "very carefully reviewed to make sure
the tools are all intact". So the surface -- every published tool's definition and hints, its
behaviour FACTS (read by name, so a new record layout can still match), its membership in every
per-tool table (path-scoped, client-gated, lease-exempt, batch-excluded ...), the published ORDER,
the agent instructions, and the wire ops on both sides -- is a committed fixture, and this test
fails on any difference. A pure move leaves it byte-identical; an intended change goes in a later,
separate PR that regenerates it on purpose (`python scripts/surface_snapshot.py`).
"""

from __future__ import annotations

import dataclasses
import enum
import functools
from typing import Any

import pytest

from scripts import surface_snapshot as ss
from vam_mcp import core_tools, router


def _render() -> str:
    return ss.render(ss.snapshot())


def test_the_published_surface_is_byte_identical_to_the_fixture() -> None:
    assert ss.FIXTURE.read_text(encoding="utf-8") == _render()


def test_the_snapshot_covers_every_published_tool_and_every_wire_op() -> None:
    data = ss.snapshot()
    assert set(data["tools"]) == {d.name for d in ss.published_tools()}
    assert data["wire_ops_plugin_dispatches"] and data["wire_ops_hub_sends"]
    assert data["wire_ops_batchable"]
    for name in core_tools.CORE_TOOLS:
        assert name in data["tools"] or name in data["core_records_without_a_published_tool"]


def test_the_irreversible_pairs_are_recorded() -> None:
    tools = ss.snapshot()["tools"]
    for op in core_tools.IRREVERSIBLE_OPS:
        assert tools[op]["facts"]["kind"] == "irreversible-preview"
        assert tools[op + "_commit"]["facts"] == {"kind": "irreversible-commit", "preview": op}


@pytest.mark.parametrize(
    ("record", "facts", "not_facts"),
    [
        (core_tools.CoreToolSpec, ss.CORE_FACTS, ss.CORE_NOT_FACTS),
        (core_tools.IrreversibleOpSpec, ss.IRREVERSIBLE_FACTS, ss.IRREVERSIBLE_NOT_FACTS),
    ],
)
def test_every_record_field_is_a_fact_or_declared_not_one(
    record: type, facts: tuple[str, ...], not_facts: dict[str, str]
) -> None:
    # Review C1: the snapshot reads named FACTS, not the record's layout, so P2-3's new record can
    # match byte-for-byte. A field nobody classified fails here, so a new behaviour cannot slip by.
    fields = {f.name for f in dataclasses.fields(record)}
    assert fields == set(facts) | set(not_facts)


@pytest.mark.parametrize("field", ss.CORE_FACTS)
def test_changing_any_core_FACT_changes_the_snapshot(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _render()
    published = ss.published_names()
    # The first published tool on which this change is a VALID record (the spec enforces its own
    # invariants, e.g. slow_read only on a non-writing op).
    for name, spec in sorted(core_tools.CORE_TOOLS.items()):
        if name not in published:
            continue
        current = getattr(spec, field)
        if isinstance(current, bool):
            sentinel: object = not current
        elif isinstance(current, enum.Enum):
            sentinel = next(m for m in type(current) if m != current)
        elif isinstance(current, tuple):
            sentinel = (*current, "__changed__")
        elif field == "fixed_args":
            sentinel = {**dict(current or {}), "__k": "__v"}
        elif field == "target_resolver":
            sentinel = ss._marker_resolver
        elif field == "default_budget_s":
            sentinel = 1.0 if current != 1.0 else 2.0
        else:
            sentinel = "__changed__"
        try:
            changes: dict[str, Any] = {field: sentinel}
            altered = dataclasses.replace(spec, **changes)
        except ValueError:
            continue
        break
    else:
        # Every tool's own invariants forbid changing this field ALONE (slow_read is fixed by
        # op_class and writes): it cannot change without another fact changing, which is caught.
        assert field == "slow_read", f"no tool accepts a change to {field}"
        return
    monkeypatch.setitem(core_tools.CORE_TOOLS, name, altered)
    assert _render() != before, field


def test_adding_a_field_that_is_not_a_fact_leaves_the_snapshot_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review C1, the other direction: a correct move that re-shapes the record must still match.
    @dataclasses.dataclass(frozen=True)
    class Reshaped(core_tools.CoreToolSpec):
        new_layout_detail: str = "x"

    before = _render()
    name, spec = next(iter(sorted(core_tools.CORE_TOOLS.items())))
    values = {f.name: getattr(spec, f.name) for f in dataclasses.fields(spec)}
    monkeypatch.setitem(core_tools.CORE_TOOLS, name, Reshaped(**values))
    assert _render() == before


@pytest.mark.parametrize(
    ("module", "table", "tool"),
    [
        (core_tools, "_PATH_SCOPED", "vam_core_screenshot"),
        (router, "CLIENT_GATED_TOOLS", "vam_core_audio_output"),
    ],
)
def test_dropping_a_tool_from_a_behaviour_table_changes_the_snapshot(
    module: object, table: str, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review C2: per-tool guards live in tables a record-per-tool move folds in.
    before = _render()
    current = getattr(module, table)
    assert tool in current
    if isinstance(current, dict):
        smaller: object = {k: v for k, v in current.items() if k != tool}
    else:
        smaller = type(current)(t for t in current if t != tool)
    monkeypatch.setattr(module, table, smaller)
    assert _render() != before


def test_the_published_ORDER_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _render()
    tools = ss.published_tools()
    monkeypatch.setattr(ss, "published_tools", lambda: list(reversed(tools)))
    assert _render() != before


def test_the_agent_instructions_are_recorded() -> None:
    data = ss.snapshot()
    assert "two-call" in data["instructions"].lower()


def test_plain_refuses_values_that_would_collide() -> None:
    # Review minor 6: a partial or lambda dumps without identity, and str() keys collide.
    with pytest.raises(TypeError):
        ss._plain(functools.partial(print))
    with pytest.raises(TypeError):
        ss._plain(lambda: None)
    with pytest.raises(TypeError):
        ss._plain({1: "x"})

    class A(enum.Enum):
        X = "v"

    class B(enum.Enum):
        X = "v"

    assert ss._plain(A.X) != ss._plain(B.X)


def test_a_fresh_interpreter_produces_the_same_bytes() -> None:
    # The table scan depends on which modules are imported; a test process imports more than the
    # script does. A clean process must still reproduce the fixture exactly.
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, str(ss.ROOT / "scripts" / "surface_snapshot.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=ss.ROOT,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_table_keyed_only_by_merged_members_is_still_recorded() -> None:
    # Review of step 8 (M-4): IMAGE_TOOLS names only members (screenshot, zoom_shot), and the
    # snapshot skipped any table without a PUBLISHED name -- so it silently stopped recording it.
    import json
    from pathlib import Path

    fixture = Path(__file__).resolve().parent / "fixtures" / "surface-snapshot.json"
    tables = json.loads(fixture.read_text(encoding="utf-8"))["tool_tables"]
    assert "vam_mcp.server.IMAGE_TOOLS" in tables


def test_a_filled_validator_CACHE_is_not_part_of_the_surface() -> None:
    # Ledger follow-up (Task 13 list): after test_wire_fixtures, router._registry_validators held
    # validators keyed by tool name, the scan took the cache for a surface table, and the snapshot
    # could not serialise it (alphabetical test order hid it). A runtime cache is not the surface.
    from jsonschema import Draft202012Validator

    from vam_mcp import router

    # The cache only ever holds ADAPTER tools' validators; one is used here, and any entry already
    # there is put back afterwards (review).
    name = "vam_adapter_vpb_tags"
    before = router._registry_validators.get(name)
    router._registry_validators[name] = (1, Draft202012Validator({}))
    try:
        assert ss.FIXTURE.read_text(encoding="utf-8") == _render()
    finally:
        if before is None:
            router._registry_validators.pop(name, None)
        else:
            router._registry_validators[name] = before
