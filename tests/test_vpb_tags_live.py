# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""``scripts/vpb_tags_live.py <db> --categories`` reads VPB's tag categories READ-ONLY and prints
counts and a hash, never a name (the user's vocabulary stays out of logs). The hash must move when a
tag changes category and come back when it is put back -- that is what a live check of
set_tag_category / clear_tag_category leans on."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.vpb_tags_live import categories, main


def _db(tmp_path: Path, *, with_categories: bool = True) -> Path:
    path = tmp_path / "VpbLocalDatabase.sqlite3"
    con = sqlite3.connect(path)
    con.execute(
        "create table gallery_user_tag(tag_id integer primary key, name text unique, "
        "category_id integer)"
    )
    if with_categories:
        con.execute(
            "create table gallery_user_tag_category(id integer primary key, "
            "name text unique, color text)"
        )
        con.execute(
            "insert into gallery_user_tag_category(name, color) values ('Group', '#4C6B8C')"
        )
    con.executemany("insert into gallery_user_tag(name) values (?)", [("red",), ("blue",)])
    con.commit()
    con.close()
    return path


def _set(path: Path, tag: str, category_id: int | None) -> None:
    con = sqlite3.connect(path)
    con.execute("update gallery_user_tag set category_id = ? where name = ?", (category_id, tag))
    con.commit()
    con.close()


def test_counts_and_a_hash_that_returns_when_a_tag_is_put_back(tmp_path: Path) -> None:
    db = _db(tmp_path)
    start = categories(str(db))
    assert start["categoryTable"] is True
    assert start["categories"] == 1 and start["categorisedTags"] == 0
    _set(db, "red", 1)
    moved = categories(str(db))
    assert moved["categorisedTags"] == 1 and moved["categoriesSha256"] != start["categoriesSha256"]
    _set(db, "red", None)
    assert categories(str(db)) == start


def test_an_old_vpb_without_the_table_is_reported_not_an_error(tmp_path: Path) -> None:
    assert categories(str(_db(tmp_path, with_categories=False))) == {"categoryTable": False}


def test_the_cli_prints_no_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = _db(tmp_path)
    _set(db, "red", 1)
    assert main(["vpb_tags_live.py", str(db), "--categories"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["categories"] == 1
    for name in ("Group", "red", "blue", "#4C6B8C"):
        assert name not in out


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_prints_the_usage_and_reads_no_database(
    capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    assert main(["vpb_tags_live.py", flag]) == 0
    assert "--row <cat> <pkg> <path>" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [["--row"], ["--row", "cat", "pkg"], ["--row", *"abcd"]])
def test_a_row_call_with_the_wrong_number_of_arguments_prints_the_usage(
    capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    assert main(["vpb_tags_live.py", "db.sqlite3", *extra]) == 2
    assert "--row <cat> <pkg> <path>" in capsys.readouterr().out
