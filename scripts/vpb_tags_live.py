# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""An independent, READ-ONLY look at VPB's tag database, for live checks of the VPB tag adapter.

The adapter's own replies cannot prove the adapter right, so the live check compares them against
VPB's SQLite file opened with ``mode=ro`` (never written). Prints COUNTS and a HASH of every
assignment row, never tag names: the user's vocabulary stays out of logs.

    python scripts/vpb_tags_live.py <VpbLocalDatabase.sqlite3>          -> counts + row hash
    python scripts/vpb_tags_live.py <db> --row <cat> <pkg> <path>       -> that row's tag count
    python scripts/vpb_tags_live.py <db> --categories                   -> tag categories
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys


def _connect(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def snapshot(path: str) -> dict[str, object]:
    con = _connect(path)
    try:
        tags = con.execute("select count(*) from gallery_user_tag").fetchone()[0]
        rows = con.execute(
            "select g.category, g.pkg_uid, g.internal_path, t.name from gallery_item_user_tag g "
            "join gallery_user_tag t on t.tag_id = g.tag_id order by 1, 2, 3, 4"
        ).fetchall()
    finally:
        con.close()
    digest = hashlib.sha256(json.dumps(rows).encode("utf-8")).hexdigest()
    return {"tags": tags, "assignments": len(rows), "rowsSha256": digest}


def row_tag_count(path: str, category: str, pkg: str, internal: str) -> int:
    con = _connect(path)
    try:
        return int(
            con.execute(
                "select count(*) from gallery_item_user_tag "
                "where category = ? and pkg_uid = ? and internal_path = ?",
                (category, pkg, internal),
            ).fetchone()[0]
        )
    finally:
        con.close()


def categories(path: str) -> dict[str, object]:
    """VPB's tag categories and which tag sits in which, as counts and one hash.

    The hash covers (category id, name, colour) and every (tag, category id) pair, so a
    set_tag_category followed by putting the tag back must return it to the same value. Names are
    hashed, never printed. A VPB before 0.31 has no category table: reported, not an error.
    """
    con = _connect(path)
    try:
        has = con.execute(
            "select count(*) from sqlite_master where type = 'table' "
            "and name = 'gallery_user_tag_category'"
        ).fetchone()[0]
        if not has:
            return {"categoryTable": False}
        cats = con.execute(
            "select id, name, color from gallery_user_tag_category order by id"
        ).fetchall()
        assigned = con.execute(
            "select name, category_id from gallery_user_tag "
            "where category_id is not null order by name"
        ).fetchall()
    finally:
        con.close()
    digest = hashlib.sha256(json.dumps([cats, assigned]).encode("utf-8")).hexdigest()
    return {
        "categoryTable": True,
        "categories": len(cats),
        "categorisedTags": len(assigned),
        "categoriesSha256": digest,
    }


def main(argv: list[str]) -> int:
    if any(arg in ("-h", "--help") for arg in argv[1:]):
        print(__doc__)
        return 0
    if len(argv) == 3 and argv[2] == "--categories":
        print(json.dumps(categories(argv[1])))
        return 0
    if len(argv) == 6 and argv[2] == "--row":
        print(json.dumps({"rowTags": row_tag_count(argv[1], argv[3], argv[4], argv[5])}))
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    print(json.dumps(snapshot(argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
