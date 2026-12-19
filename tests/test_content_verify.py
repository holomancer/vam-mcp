"""Checking a loaded scene's content: a load that reports success is NOT evidence its clothing
and hair rendered."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from vam_mcp.content_verify import (
    IntendedItem,
    load_scene_file,
    map_persons,
    parse_intended,
    verify_content,
)
from vam_mcp.transport import VamResponse

SCENE: dict[str, Any] = {
    "atoms": [
        {"id": "Environment", "type": "CustomUnityAsset"},
        {
            "id": "Person",
            "type": "Person",
            "storables": [
                {
                    "id": "geometry",
                    "clothing": [
                        {"id": "Creator.Dress.1:/dress.vam"},
                        {"id": "Creator.Shoes.1:/s.vam"},
                    ],
                    "hair": [{"id": "Creator.Hair.1:/h.vam"}],
                },
            ],
        },
        {
            "id": "Person#2",
            "type": "Person",
            "storables": [{"id": "geometry", "clothing": [{"id": "Creator.Suit.1:/suit.vam"}]}],
        },
    ]
}


def _responder(rows: list[dict[str, Any]], ok: bool = True) -> Any:
    async def call(_tool: str, _args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=ok, content={"results": rows, "missing": 0, "checked": len(rows)})

    return call


def test_parse_intended_reads_clothing_and_hair_per_person_by_order() -> None:
    items = parse_intended(SCENE)
    assert len(items) == 4
    assert items[0] == IntendedItem(0, "clothing", "Creator.Dress.1:/dress.vam")
    assert items[2] == IntendedItem(0, "hair", "Creator.Hair.1:/h.vam")
    assert items[3].person_index == 1  # the second Person, by ORDER


def test_persons_map_by_order_not_by_name() -> None:
    # Load-time uid renames (Person#2 -> Guy) make name-matching wrong; order survives.
    items = parse_intended(SCENE)
    uids = map_persons(items, ["Person", "Guy"])
    assert uids[0] == "Person" and uids[3] == "Guy"


def test_more_scene_persons_than_live_yields_none_not_a_crash() -> None:
    items = parse_intended(SCENE)
    uids = map_persons(items, ["Person"])  # the second Person never loaded
    assert uids[3] is None


async def test_all_active_is_a_clean_report() -> None:
    items = parse_intended(SCENE)
    rows = [{"found": "true", "active": "true"} for _ in items]
    report = await verify_content(items, ["Person", "Guy"], _responder(rows))
    assert report.ok and len(report.active) == 4 and report.checked == 4


async def test_a_silently_dropped_item_is_detected() -> None:
    # The param exists (package installed) but the item is INACTIVE -> it dropped.
    items = parse_intended(SCENE)
    rows = [{"found": "true", "active": "true"} for _ in items]
    rows[2] = {"found": "true", "active": "false"}  # the hair silently dropped (logs nothing)
    report = await verify_content(items, ["Person", "Guy"], _responder(rows))
    assert not report.ok
    assert report.dropped == [IntendedItem(0, "hair", "Creator.Hair.1:/h.vam")]


async def test_a_not_installed_package_is_reported_not_treated_as_a_drop() -> None:
    # No matching param at all -> the package isn't installed. Retrying cannot fix that, so it must
    # NOT be reported as a recoverable drop.
    items = parse_intended(SCENE)
    rows = [{"found": "true", "active": "true"} for _ in items]
    rows[1] = {"found": "false", "active": "false"}
    report = await verify_content(items, ["Person", "Guy"], _responder(rows))
    assert report.ok  # nothing DROPPED
    assert len(report.not_installed) == 1 and not report.dropped


async def test_a_transport_failure_never_reports_success() -> None:
    # Absence of evidence is not evidence the content loaded.
    items = parse_intended(SCENE)
    report = await verify_content(items, ["Person", "Guy"], _responder([], ok=False))
    assert report.checked == 0 and not report.active


async def test_a_scene_with_no_content_is_trivially_ok() -> None:
    report = await verify_content([], ["Person"], _responder([]))
    assert report.ok and report.checked == 0


def test_simplejson_quoted_bools_are_parsed_not_bool_cast() -> None:
    # bool("false") is True -- a bare cast would mark a dropped item as active.
    from vam_mcp.content_verify import _truthy

    assert _truthy("true") and not _truthy("false") and not _truthy("False ".strip().lower() == "x")


def test_load_scene_file_round_trip_and_fail_soft(tmp_path: Path) -> None:
    good = tmp_path / "s.json"
    good.write_text(json.dumps(SCENE), encoding="utf-8")
    assert len(parse_intended(load_scene_file(good))) == 4
    bad = tmp_path / "bad.json"
    bad.write_text("{ not json", encoding="utf-8")
    assert load_scene_file(bad) == {}  # fail soft: an unreadable file is an empty scene
    assert load_scene_file(tmp_path / "missing.json") == {}


def test_a_scene_without_atoms_yields_nothing() -> None:
    assert parse_intended({}) == []
    assert parse_intended({"atoms": "not-a-list"}) == []
