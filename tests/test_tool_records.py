# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The tool-record loader (pre-launch spec 6a): CORE_TOOLS and core_tool_definitions() are built
from one record per tool, and the loader refuses a set of records that does not add up.

What each record SAYS is pinned elsewhere: the surface snapshot (every published fact) and the
dispatch equivalence recording (every spec's behaviour). These tests pin the loader itself.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from importlib import import_module
from pathlib import Path

import pytest

import vam_mcp.tools as tools
from vam_mcp import core_tools
from vam_mcp.tools import orders
from vam_mcp.tools.merges import MERGES
from vam_mcp.tools.record import ToolRecord

TOOLS_DIR = Path(tools.__file__).parent


def _fields(obj: object) -> dict[str, object]:
    return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}  # type: ignore[arg-type]


def _area(name: str) -> object:
    return import_module(f"vam_mcp.tools.{name}")


def _patch_area(
    monkeypatch: pytest.MonkeyPatch,
    area: str,
    change: Callable[[list[ToolRecord]], list[ToolRecord]],
) -> None:
    """Replace one area's records() with `change(original records)`."""
    module = _area(area)
    original = module.records  # type: ignore[attr-defined]
    monkeypatch.setattr(module, "records", lambda: change(original()))


#: The tools the hub composes itself (camera, light rig, install, batch): published, with no
#: dispatch spec. Pinned, because a spec lost from a record would otherwise just drop that tool out
#: of the dispatch table without a word from the loader.
HUB_COMPOSED = {
    "vam_core_add_light_rig",
    "vam_core_audio_import",
    "vam_core_batch_read",
    "vam_core_camera",
    "vam_core_camera_vr",
    "vam_core_install_package",
    "vam_core_undo",
}


def test_core_tools_is_built_from_the_records_in_the_published_order() -> None:
    found = tools.records()
    published = list(orders.PUBLISHED_ORDER)
    # CORE_TOOLS follows the published order with each merged tool expanded to its members.
    dispatch = list(tools.dispatch_order())
    assert list(core_tools.CORE_TOOLS) == [n for n in dispatch if n not in HUB_COMPOSED]
    for name, spec in core_tools.CORE_TOOLS.items():
        assert spec == found[name].spec
    definitions = core_tools.core_tool_definitions()
    assert [d.name for d in definitions] == published
    for definition in definitions:
        if definition.name in MERGES:
            continue  # built from its members (tests/test_merged_tools.py)
        # ToolDefinition is eq=False (identity), so compare what it holds.
        assert _fields(definition) == _fields(found[definition.name].definition)


def test_only_the_hub_composed_tools_have_no_spec() -> None:
    assert {n for n, r in tools.records().items() if r.spec is None} == HUB_COMPOSED


def test_definitions_are_built_fresh_on_every_call() -> None:
    # core_tool_definitions() always built new objects; a caller that edits one must not
    # change what the next caller is published.
    first, second = core_tools.core_tool_definitions(), core_tools.core_tool_definitions()
    assert all(a is not b for a, b in zip(first, second, strict=True))


def test_every_record_file_is_read_by_the_loader() -> None:
    loaded = tools.records()
    not_records = {"__init__", "record", "orders", "merges", "schema_parts"}
    files = {p.stem for p in TOOLS_DIR.glob("*.py")} - not_records
    assert len(files) == 10
    for stem in sorted(files):
        for record in _area(stem).records():  # type: ignore[attr-defined]
            assert loaded[record.name] is not None, (stem, record.name)
            assert _fields(loaded[record.name].definition) == _fields(record.definition)


def test_a_record_is_named_by_its_definition() -> None:
    record = tools.records()["vam_core_get_param"]
    assert record.name == "vam_core_get_param" == record.definition.name


def test_a_tool_declared_twice_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_area(monkeypatch, "params", lambda rs: [*rs, rs[0]])
    with pytest.raises(ValueError, match="vam_core_get_param is declared twice"):
        tools.records()


def test_a_spec_named_for_another_tool_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def rename(rs: list[ToolRecord]) -> list[ToolRecord]:
        first = rs[0]
        assert first.spec is not None
        wrong = dataclasses.replace(first.spec, mcp_name="vam_core_set_param")
        return [ToolRecord(wrong, first.definition), *rs[1:]]

    _patch_area(monkeypatch, "params", rename)
    with pytest.raises(ValueError, match="vam_core_get_param's spec is named vam_core_set_param"):
        tools.records()


def test_a_record_missing_from_the_published_order_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tools, "PUBLISHED_ORDER", orders.PUBLISHED_ORDER[1:])
    with pytest.raises(
        ValueError, match=r"records missing from PUBLISHED_ORDER: \['vam_core_get_param'\]"
    ):
        tools.records()


def test_a_published_name_with_no_record_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # The camera has no spec, so this is the published-order check firing, not the spec one.
    _patch_area(monkeypatch, "capture", lambda rs: [r for r in rs if r.name != "vam_core_camera"])
    with pytest.raises(
        ValueError, match=r"PUBLISHED_ORDER names tools with no record: \['vam_core_camera'\]"
    ):
        tools.records()


def test_a_tool_listed_twice_in_the_published_order_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twice = (*orders.PUBLISHED_ORDER, orders.PUBLISHED_ORDER[0])
    monkeypatch.setattr(tools, "PUBLISHED_ORDER", twice)
    with pytest.raises(ValueError, match="PUBLISHED_ORDER lists a tool twice"):
        tools.records()


def test_a_merged_tools_member_also_published_on_its_own_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Task 10: a member is reached only through its merged tool; listed on its own as well, it
    # would be published AND dispatched twice.
    member = next(iter(MERGES["vam_core_watch"].modes.values()))
    monkeypatch.setattr(tools, "PUBLISHED_ORDER", (*orders.PUBLISHED_ORDER, member))
    with pytest.raises(ValueError, match="PUBLISHED_ORDER lists a tool twice"):
        tools.records()


def test_a_merged_tool_named_like_a_record_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from vam_mcp.tools.merges import Merge

    clash = Merge("vam_core_get_param", "t", "d", {"a": "vam_core_sample"})
    monkeypatch.setattr(tools, "MERGES", {**MERGES, clash.name: clash})
    with pytest.raises(ValueError, match="merged tool's name is also a record's"):
        tools.records()


def test_a_record_that_is_neither_published_nor_a_member_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trimmed = {name: m for name, m in MERGES.items() if name != "vam_core_watch"}
    monkeypatch.setattr(tools, "MERGES", trimmed)
    with pytest.raises(ValueError, match="records missing from PUBLISHED_ORDER"):
        tools.records()


def test_the_published_order_is_the_recorded_one_not_file_order() -> None:
    # The area files group tools differently from the published order; the loader follows
    # PUBLISHED_ORDER, so moving a record between files cannot reorder the surface.
    file_order = [r.name for r in tools._area_records()]
    assert file_order != list(orders.PUBLISHED_ORDER)
    assert [d.name for d in tools.definitions()] == list(orders.PUBLISHED_ORDER)
    with_spec = [n for n in tools.dispatch_order() if n not in HUB_COMPOSED]
    assert list(tools.specs()) == with_spec


# --- step 2b: the per-tool tables come from the records ------------------------------------


def test_each_core_table_is_exactly_the_records_that_declare_it() -> None:
    from vam_mcp.tools import record as rec

    found = tools.records()
    for const, built in (
        (rec.CAPTURE_PATH, core_tools._CAPTURE_PATH_TOOLS),
        (rec.CONTENT_SCOPED, core_tools._CONTENT_SCOPED),
        (rec.SCOPE_CAPABLE, core_tools._SCOPE_CAPABLE_TOOLS),
        (rec.POINT_LIST, frozenset(core_tools._POINT_LIST_TOOLS)),
    ):
        assert built == {n for n, r in found.items() if const in r.tables}, const
    declared = {n for n, r in found.items() if rec.PATH_SCOPED in r.tables}
    # The two-call ops have no records yet (step 2c): overwrite_scene is the one listed by hand.
    assert core_tools._PATH_SCOPED == declared | {"vam_core_overwrite_scene"}
    assert core_tools._BATCH_READ_EXCLUDED == {
        n: r.batch_excluded for n, r in found.items() if r.batch_excluded is not None
    }


def test_the_point_list_tools_keep_the_published_order() -> None:
    assert core_tools._POINT_LIST_TOOLS == ("vam_core_markers", "vam_core_pixel_probe")


def test_a_record_naming_an_unknown_table_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def misspell(rs: list[ToolRecord]) -> list[ToolRecord]:
        first = rs[0]
        bad = frozenset({"path_scopd"})  # misspelt on purpose: what the loader must refuse
        return [dataclasses.replace(first, tables=bad), *rs[1:]]  # type: ignore[arg-type]

    _patch_area(monkeypatch, "params", misspell)
    with pytest.raises(ValueError, match="vam_core_get_param names an unknown table: path_scopd"):
        tools.records()


def test_an_unknown_table_cannot_be_asked_for() -> None:
    with pytest.raises(ValueError, match="no table named 'nope'"):
        tools.table("nope")  # type: ignore[arg-type]  # on purpose


def test_a_record_with_no_spec_naming_an_unknown_table_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review M3: the camera has no dispatch spec; the check must not depend on one.
    def misspell(rs: list[ToolRecord]) -> list[ToolRecord]:
        bad = frozenset({"capture_paths"})  # misspelt on purpose
        return [
            dataclasses.replace(r, tables=bad) if r.name == "vam_core_camera" else r  # type: ignore[arg-type]
            for r in rs
        ]

    _patch_area(monkeypatch, "capture", misspell)
    with pytest.raises(ValueError, match="vam_core_camera names an unknown table: capture_paths"):
        tools.records()


def test_every_table_name_is_one_core_tools_builds() -> None:
    # Review M3: a name added to TABLES that no core_tools table is built from would be a
    # membership nothing reads.
    from vam_mcp.tools import record as rec

    built = {
        rec.PATH_SCOPED: core_tools._PATH_SCOPED,
        rec.CAPTURE_PATH: core_tools._CAPTURE_PATH_TOOLS,
        rec.CONTENT_SCOPED: core_tools._CONTENT_SCOPED,
        rec.SCOPE_CAPABLE: core_tools._SCOPE_CAPABLE_TOOLS,
        rec.POINT_LIST: frozenset(core_tools._POINT_LIST_TOOLS),
    }
    assert set(built) == rec.TABLES
    assert all(built.values()), "a table built empty"


def test_a_batch_exclusion_with_no_reason_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # The reason is what the refusal tells the agent; an empty one tells it nothing.
    def blank(rs: list[ToolRecord]) -> list[ToolRecord]:
        return [
            dataclasses.replace(r, batch_excluded=" ") if r.name == "vam_core_get_transform" else r
            for r in rs
        ]

    _patch_area(monkeypatch, "posing", blank)
    with pytest.raises(
        ValueError, match="vam_core_get_transform's batch exclusion gives no reason"
    ):
        tools.records()


def test_every_record_field_reaches_what_the_loader_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review M8: a ToolRecord field the loader ignored would be a declaration nothing reads.
    assert [f.name for f in dataclasses.fields(ToolRecord)] == [
        "spec",
        "definition",
        "tables",
        "batch_excluded",
    ]

    def outputs() -> tuple[object, ...]:
        return (
            tools.specs().get("vam_core_get_param"),
            [d.name for d in tools.definitions()],
            tools.table("scope_capable"),
            tools.batch_excluded(),
        )

    before = outputs()
    changes: dict[str, Callable[[ToolRecord], ToolRecord]] = {
        "spec": lambda r: dataclasses.replace(r, spec=None),
        "definition": lambda r: dataclasses.replace(
            r, definition=dataclasses.replace(r.definition, name="vam_core_get_paramX")
        ),
        "tables": lambda r: dataclasses.replace(r, tables=frozenset()),
        "batch_excluded": lambda r: dataclasses.replace(r, batch_excluded="a reason"),
    }
    for field_name, change in changes.items():

        def apply(
            rs: list[ToolRecord], change: Callable[[ToolRecord], ToolRecord] = change
        ) -> list[ToolRecord]:
            return [change(r) if r.name == "vam_core_get_param" else r for r in rs]

        with monkeypatch.context() as m:
            _patch_area(m, "params", apply)
            try:
                after: object = outputs()
            except ValueError as exc:  # a renamed definition is refused: that is reaching it too
                after = repr(exc)
        assert after != before, field_name


# --- step 2c: the two-call ops are records too -------------------------------------------------


def test_the_two_call_ops_are_built_from_their_records_in_order() -> None:
    from vam_mcp import router
    from vam_mcp.tools.orders import TWO_CALL_ORDER

    found = tools.two_call_records()
    assert list(core_tools.IRREVERSIBLE_OPS) == list(TWO_CALL_ORDER)
    assert list(TWO_CALL_ORDER) == [
        "vam_core_load_scene",
        "vam_core_remove_atom",
        "vam_core_restore",
        "vam_core_overwrite_scene",
        "vam_core_overwrite_look",
    ]
    for name, spec in core_tools.IRREVERSIBLE_OPS.items():
        assert spec == found[name].spec
    assert router._IRREVERSIBLE_EFFECTS == {r.spec.wire_tool: r.effect for r in found.values()}


def test_overwrite_scene_is_path_scoped_by_its_own_record() -> None:
    from vam_mcp.tools import record as rec

    found = tools.two_call_records()
    assert found["vam_core_overwrite_scene"].tables == frozenset({rec.PATH_SCOPED})
    assert "vam_core_overwrite_scene" in core_tools._PATH_SCOPED
    assert core_tools._PATH_SCOPED == {
        *(n for n, r in tools.records().items() if rec.PATH_SCOPED in r.tables),
        *(n for n, r in found.items() if rec.PATH_SCOPED in r.tables),
    }


def _patch_two_call(
    monkeypatch: pytest.MonkeyPatch, area: str, change: Callable[[list[object]], list[object]]
) -> None:
    module = _area(area)
    original = module.two_call_records  # type: ignore[attr-defined]
    monkeypatch.setattr(module, "two_call_records", lambda: change(original()))


def test_a_two_call_op_declared_twice_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_two_call(monkeypatch, "scene", lambda rs: [*rs, rs[0]])
    with pytest.raises(ValueError, match="vam_core_load_scene is declared twice"):
        tools.two_call_records()


def test_a_two_call_op_missing_from_its_order_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_two_call(monkeypatch, "atoms", lambda rs: [])
    with pytest.raises(
        ValueError, match=r"TWO_CALL_ORDER names ops with no record: \['vam_core_remove_atom'\]"
    ):
        tools.two_call_records()


def test_a_two_call_op_with_no_effect_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_two_call(
        monkeypatch,
        "atoms",
        lambda rs: [dataclasses.replace(r, effect="") for r in rs],  # type: ignore[type-var]
    )
    with pytest.raises(ValueError, match="vam_core_remove_atom publishes no effect"):
        tools.two_call_records()


def test_every_two_call_record_field_reaches_what_the_loader_builds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vam_mcp.tools.record import TwoCallRecord

    assert [f.name for f in dataclasses.fields(TwoCallRecord)] == ["spec", "effect", "tables"]

    def outputs() -> tuple[object, ...]:
        return (tools.irreversible_ops(), tools.two_call_effects(), tools.table("path_scoped"))

    before = outputs()
    changes: dict[str, Callable[[object], object]] = {
        "spec": lambda r: dataclasses.replace(  # type: ignore[type-var]
            r,
            spec=dataclasses.replace(r.spec, required=()),  # type: ignore[attr-defined]
        ),
        "effect": lambda r: dataclasses.replace(r, effect="another effect"),  # type: ignore[type-var]
        "tables": lambda r: dataclasses.replace(r, tables=frozenset()),  # type: ignore[type-var]
    }
    for field_name, change in changes.items():

        def apply(rs: list[object], change: Callable[[object], object] = change) -> list[object]:
            return [
                change(r) if getattr(r, "name", "") == "vam_core_overwrite_scene" else r for r in rs
            ]

        with monkeypatch.context() as m:
            _patch_two_call(m, "scene", apply)
            after = outputs()
        assert after != before, field_name


def test_a_two_call_op_left_out_of_its_order_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from vam_mcp.tools.orders import TWO_CALL_ORDER

    monkeypatch.setattr(tools, "TWO_CALL_ORDER", TWO_CALL_ORDER[1:])
    with pytest.raises(
        ValueError, match=r"records missing from TWO_CALL_ORDER: \['vam_core_load_scene'\]"
    ):
        tools.two_call_records()


def test_a_two_call_op_naming_an_unknown_table_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = frozenset({"path_scopd"})  # misspelt on purpose: what the loader must refuse
    _patch_two_call(
        monkeypatch,
        "atoms",
        lambda rs: [dataclasses.replace(r, tables=bad) for r in rs],  # type: ignore[type-var]
    )
    with pytest.raises(ValueError, match="vam_core_remove_atom names an unknown table: path_scopd"):
        tools.two_call_records()


def test_a_two_call_op_naming_a_table_its_path_does_not_enforce_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review I1: preview/commit enforce path scope only. A CONTENT_SCOPED two-call op would look
    # guarded and send any path to the bridge unchecked.
    from vam_mcp.tools import record as rec

    _patch_two_call(
        monkeypatch,
        "atoms",
        lambda rs: [dataclasses.replace(r, tables=frozenset({rec.CONTENT_SCOPED})) for r in rs],  # type: ignore[type-var]
    )
    with pytest.raises(
        ValueError,
        match=(
            "vam_core_remove_atom names a table the two-call path does not enforce: content_scoped"
        ),
    ):
        tools.two_call_records()


def test_two_two_call_ops_sharing_a_wire_op_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review M3: tokens bind to the wire op, so each would accept the other's commit token, and
    # their effect texts would silently merge.
    def share(rs: list[object]) -> list[object]:
        return [
            dataclasses.replace(r, spec=dataclasses.replace(r.spec, wire_tool="load_scene"))  # type: ignore[type-var,attr-defined]
            for r in rs
        ]

    _patch_two_call(monkeypatch, "atoms", share)
    with pytest.raises(ValueError, match="shares the wire op 'load_scene' with vam_core_"):
        tools.two_call_records()


def test_a_name_that_is_both_a_core_record_and_a_two_call_op_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def rename(rs: list[object]) -> list[object]:
        return [
            dataclasses.replace(  # type: ignore[type-var]
                r,
                spec=dataclasses.replace(r.spec, mcp_name="vam_core_get_param"),  # type: ignore[attr-defined]
            )
            for r in rs
        ]

    _patch_two_call(monkeypatch, "atoms", rename)
    with pytest.raises(
        ValueError, match="vam_core_get_param is both a core record and a two-call op"
    ):
        tools.two_call_records()


def test_a_two_call_op_whose_effect_is_only_whitespace_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_two_call(
        monkeypatch,
        "atoms",
        lambda rs: [dataclasses.replace(r, effect="   ") for r in rs],  # type: ignore[type-var]
    )
    with pytest.raises(ValueError, match="vam_core_remove_atom publishes no effect"):
        tools.two_call_records()
