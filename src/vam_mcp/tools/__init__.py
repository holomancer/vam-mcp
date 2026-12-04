# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The core tools, one declarative record each, grouped by area (pre-launch spec 6a).

``core_tools`` assembles its dispatch table (CORE_TOOLS), its published definitions
(core_tool_definitions) and its per-tool tables (path scope, capture paths, content scope, scope
capability, point lists, batch exclusions) from these records, in the published order kept in
``orders``. A record holds the tool's dispatch spec, its published definition, the tables it
belongs to and, for a read a batch refuses, the reason.

Adding a core tool touches:
- its record, in the area file it belongs to (``tools/<area>.py``), including its table
  memberships: ``tables=frozenset({...})`` with the constants in ``tools/record.py`` (each
  table's RULE is documented where ``core_tools.py`` declares it -- read it: a tool that writes a
  ``path`` must declare PATH_SCOPED, or its path is not confined to Saves), and
  ``batch_excluded=`` with the refusal's reason for a read a batch must not carry;
- ``orders.PUBLISHED_ORDER`` (the loader refuses a record that is not listed, and a listed name
  with no record);
- its schemas (input, and output if it declares one), in its area file above the records;
  pieces several areas share go in ``tools/schema_parts.py``, never ``core_tools.py``
  (tests/test_schema_homes.py);
- the tables in ``router.py`` and ``annotations.py`` that apply to it (client-gated, grant,
  state-changing reads ...): they also list hub tools that have no record, so they
  stay hand-kept;
- its hints in ``annotations.TOOL_HINTS``.

The four two-call irreversible ops (load_scene, overwrite_scene, remove_atom, restore) are
records too (``TwoCallRecord``: spec, published effect, tables), in ``two_call_records()`` of
their area file, in ``orders.TWO_CALL_ORDER``; the router publishes a preview and a ``_commit``
tool for each. Adding a two-call op touches:
- its record, in a ``two_call_records()`` of its area file: its ``IrreversibleOpSpec`` (a wire op
  of its own -- commit tokens bind to it), the ``effect`` text both tools publish, and only the
  tables its path enforces (PATH_SCOPED, CAPTURE_PATH; anything else is refused);
- ``orders.TWO_CALL_ORDER``;
- the bridge op it commits through, and its hints in ``annotations.TOOL_HINTS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vam_mcp.tools.merges import MERGES, merged_definition
from vam_mcp.tools.orders import PUBLISHED_ORDER, TWO_CALL_ORDER
from vam_mcp.tools.record import TABLES, TWO_CALL_TABLES, TableName, ToolRecord, TwoCallRecord

if TYPE_CHECKING:
    from vam_mcp.core_tools import CoreToolSpec, IrreversibleOpSpec
    from vam_mcp.models import ToolDefinition

__all__ = [
    "ToolRecord",
    "TwoCallRecord",
    "batch_excluded",
    "definitions",
    "dispatch_order",
    "records",
    "specs",
    "table",
    "table_in_order",
    "two_call_effects",
    "two_call_records",
    "irreversible_ops",
]


def _area_records() -> list[ToolRecord]:
    """Every area file's records, in area order.

    The area modules are imported HERE, not at module level: core_tools imports this package while
    it is being built (its loader runs last), and each area file imports core_tools' spec classes
    inside its own records(). Static imports, so type checkers and freezers see every area."""
    from vam_mcp.tools import (
        atoms,
        audio,
        capture,
        content,
        params,
        plugins,
        posing,
        sampling,
        scene,
        ui,
    )

    out: list[ToolRecord] = []
    for area in (params, audio, atoms, content, capture, scene, plugins, posing, sampling, ui):
        out += area.records()
    return out


def dispatch_order() -> tuple[str, ...]:
    """Every record's name: PUBLISHED_ORDER with each merged tool (tools/merges.py) expanded, in
    place, to its members -- the unpublished records its modes dispatch to."""
    out: list[str] = []
    for name in PUBLISHED_ORDER:
        # A member two modes reach (with different fixed arguments) is listed once.
        out += list(dict.fromkeys(MERGES[name].modes.values())) if name in MERGES else [name]
    return tuple(out)


def records() -> dict[str, ToolRecord]:
    """Every record, by tool name. Built fresh on each call, as core_tool_definitions() always
    built its definitions fresh."""
    out: dict[str, ToolRecord] = {}
    for record in _area_records():
        if record.name in out:
            raise ValueError(f"{record.name} is declared twice")
        if record.spec is not None and record.spec.mcp_name != record.name:
            raise ValueError(f"{record.name}'s spec is named {record.spec.mcp_name}")
        unknown = sorted(record.tables - TABLES)
        if unknown:
            raise ValueError(f"{record.name} names an unknown table: {', '.join(unknown)}")
        if record.batch_excluded is not None and not record.batch_excluded.strip():
            # The reason is what the refusal tells the agent; an empty one tells it nothing.
            raise ValueError(f"{record.name}'s batch exclusion gives no reason")
        out[record.name] = record
    named = sorted(set(MERGES) & set(out))
    if named:
        raise ValueError(f"a merged tool's name is also a record's: {named}")
    order = dispatch_order()
    unlisted = sorted(set(out) - set(order))
    if unlisted:
        raise ValueError(f"records missing from PUBLISHED_ORDER: {unlisted}")
    unrecorded = sorted(set(order) - set(out))
    if unrecorded:
        raise ValueError(f"PUBLISHED_ORDER names tools with no record: {unrecorded}")
    if len(set(order)) != len(order):
        raise ValueError("PUBLISHED_ORDER lists a tool twice")
    return out


def definitions() -> list[ToolDefinition]:
    """core_tool_definitions(): every published tool's definition, in the published order (a merged
    tool's built from its members' records)."""
    found = records()
    return [
        merged_definition(MERGES[name], found) if name in MERGES else found[name].definition
        for name in PUBLISHED_ORDER
    ]


def table(name: TableName) -> frozenset[str]:
    """A per-tool table (record.TABLES): every tool -- core or two-call -- whose record declares
    it."""
    core = table_in_order(name)
    return frozenset(core) | {n for n, r in two_call_records().items() if name in r.tables}


def table_in_order(name: TableName) -> tuple[str, ...]:
    """The core tools in a table, in the published order (for a table kept as an ordered tuple;
    the ordered tables hold no two-call op)."""
    if name not in TABLES:
        raise ValueError(f"no table named {name!r}; the tables are {sorted(TABLES)}")
    found = records()
    return tuple(n for n in dispatch_order() if name in found[n].tables)


def batch_excluded() -> dict[str, str]:
    """The reads a batch refuses, each with the reason the refusal gives, in published order."""
    found = records()
    return {n: reason for n in dispatch_order() if (reason := found[n].batch_excluded) is not None}


def specs() -> dict[str, CoreToolSpec]:
    """CORE_TOOLS: every record's dispatch spec (a merged tool's members included: its modes
    dispatch through them), in dispatch order. (Tools the hub composes itself, such as the camera,
    have none.)"""
    found = records()
    out: dict[str, CoreToolSpec] = {}
    for name in dispatch_order():
        spec = found[name].spec
        if spec is not None:
            out[name] = spec
    return out


def _area_two_call_records() -> list[TwoCallRecord]:
    """Every area file's two-call records: any area may declare `two_call_records()` (imported
    here for the same reason as `_area_records`)."""
    from vam_mcp.tools import (
        atoms,
        audio,
        capture,
        content,
        params,
        plugins,
        posing,
        sampling,
        scene,
        ui,
    )

    out: list[TwoCallRecord] = []
    for area in (params, audio, atoms, content, capture, scene, plugins, posing, sampling, ui):
        declare = getattr(area, "two_call_records", None)
        if declare is not None:
            out += declare()
    return out


def two_call_records() -> dict[str, TwoCallRecord]:
    """Every two-call op's record, by name, checked like the core records."""
    out: dict[str, TwoCallRecord] = {}
    for record in _area_two_call_records():
        if record.name in out:
            raise ValueError(f"{record.name} is declared twice")
        if not record.effect.strip():
            raise ValueError(f"{record.name} publishes no effect")
        unknown = sorted(record.tables - TABLES)
        if unknown:
            raise ValueError(f"{record.name} names an unknown table: {', '.join(unknown)}")
        unenforced = sorted(record.tables - TWO_CALL_TABLES)
        if unenforced:
            raise ValueError(
                f"{record.name} names a table the two-call path does not enforce: "
                f"{', '.join(unenforced)}"
            )
        wire = {r.spec.wire_tool: n for n, r in out.items()}
        if record.spec.wire_tool in wire:
            raise ValueError(
                f"{record.name} shares the wire op {record.spec.wire_tool!r} with "
                f"{wire[record.spec.wire_tool]} (commit tokens bind to the wire op)"
            )
        if record.name in PUBLISHED_ORDER or record.name in dispatch_order():
            raise ValueError(f"{record.name} is both a core record and a two-call op")
        out[record.name] = record
    unlisted = sorted(set(out) - set(TWO_CALL_ORDER))
    if unlisted:
        raise ValueError(f"records missing from TWO_CALL_ORDER: {unlisted}")
    unrecorded = sorted(set(TWO_CALL_ORDER) - set(out))
    if unrecorded:
        raise ValueError(f"TWO_CALL_ORDER names ops with no record: {unrecorded}")
    return out


def irreversible_ops() -> dict[str, IrreversibleOpSpec]:
    """core_tools.IRREVERSIBLE_OPS: every two-call op's spec, in TWO_CALL_ORDER (the order the
    router publishes their previews and commits in)."""
    found = two_call_records()
    return {name: found[name].spec for name in TWO_CALL_ORDER}


def two_call_effects() -> dict[str, str]:
    """The router's effect texts, by wire op: what each two-call op destroys."""
    found = two_call_records()
    return {found[name].spec.wire_tool: found[name].effect for name in TWO_CALL_ORDER}
