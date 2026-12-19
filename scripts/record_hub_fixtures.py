# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Record the real Hub answers `vam_hub_resources`' tests replay (G-031). READ-ONLY.

Every exchange is fetched through the production read opener (`consent_read_opener`: the consent
cookie, hub.virtamate.com only, bounded). The URLs here are written independently of
`hub_resources.py`; the tests match a request to a recording by its address with the query
parameters in any order, so a test also proves the module asks the Hub exactly what was recorded.

STRIPPED BEFORE IT IS STORED (the repo is public, and a Hub page's sidebar lists adult titles):

* a PAGE keeps only what the parser reads: the `<html id="XF">` marker, the title (`h1`), the
  description block (an overview) or each review / update entry from its anchor to the end of its
  body, and the page navigation. Sidebars, navigation chrome, scripts and everything else go.
* an API answer keeps only the fields `hub_resources` reads, with every number, id and pagination
  value as the Hub sent it.
* in what is kept, any word on :data:`ADULT_WORDS` is masked (`***`) where it stands; numbers are
  never touched, so every count, rank and page the tests check is the Hub's own.
* the 18+ consent wall is a minimal STAND-IN (:data:`GATE_STAND_IN`), not the Hub's page: the
  test needs only "not a XenForo page".

In the committed recordings the names of most people and resources, the tag lines of those
resources, and people's member ids and links were replaced with made-up ones afterwards. This script
does not do that: a new recording brings the real ones back.

`tests/test_record_hub_fixtures.py` checks the committed fixtures are stripped and masked.

Each stored body is gzipped beside an index (`index.json`: name -> address, status, the address it
landed on after redirects, when it was recorded, and what was stored).

Usage:
    python scripts/record_hub_fixtures.py              # record every exchange
    python scripts/record_hub_fixtures.py NAME ...     # only these
    python scripts/record_hub_fixtures.py --restrip    # re-strip the stored ones (no network)
"""

from __future__ import annotations

import codecs
import gzip
import json
import re
import sys
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vam_mcp.hub_install import HUB_API, HUB_HOST, consent_read_opener

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "tests" / "fixtures" / "hub_read"
PAGES = f"https://{HUB_HOST}/resources"


def api(**query: str) -> str:
    return HUB_API + "?" + urllib.parse.urlencode({"source": "VaM", **query})


def search(page: int, **query: str) -> str:
    return api(action="getResources", perpage="100", page=str(page), **query)


#: name -> address. Changing one means re-recording it and reading the tests that use it.
EXCHANGES: dict[str, str] = {
    "search_control_p1": search(1, search="control", type="Plugins + Scripts", searchall="true"),
    "search_control_p2": search(2, search="control", type="Plugins + Scripts", searchall="true"),
    "search_control_paid": search(
        1, search="control", type="Plugins + Scripts", category="Paid", searchall="true"
    ),
    "search_timeline": search(1, search="timeline", type="Plugins + Scripts"),
    "search_creator": search(1, type="Plugins + Scripts", username="Acid Bubbles"),
    "search_nomatch": search(1, search="zzqxqzzqx"),
    "search_two_words": search(1, search="rim light"),
    "detail_94": api(action="getResourceDetail", resource_id="94"),
    # A paid plugin: no Hub file, its package name only as the dependencies key, 10 dependencies.
    "detail_paid": api(action="getResourceDetail", resource_id="67757"),
    "detail_unknown": api(action="getResourceDetail", resource_id="99999999"),
    "overview_94": f"{PAGES}/94/",
    "overview_spoilers": f"{PAGES}/62156/",
    "overview_unknown": f"{PAGES}/99999999/",
    "overview_gate": f"{PAGES}/94/",
    "reviews_94": f"{PAGES}/94/reviews",
    "reviews_94_past_end": f"{PAGES}/94/reviews?page=99",
    "updates_94": f"{PAGES}/94/updates",
    "updates_94_p2": f"{PAGES}/94/updates?page=2",
    # A free plugin with no reviews and no updates: the Hub sends both tabs to the overview.
    "reviews_none": f"{PAGES}/66520/reviews",
    "updates_none": f"{PAGES}/66520/updates",
}

#: The consent wall the Hub serves without the cookie, as a stand-in: what matters to the reader
#: is that it is not a XenForo page. (Measured 2026-12-03: 9 KB, no `<html id="XF">`.)
GATE = "overview_gate"
GATE_STAND_IN = (
    b"<!DOCTYPE html>\n<!-- Stand-in for the Hub's 18+ consent wall "
    b"(scripts/record_hub_fixtures.py)"
    b': like the real one, it is not a XenForo page. -->\n<html lang="en"><head><title>Age '
    b"verification</title></head><body><p>This site asks visitors to confirm their age.</p>"
    b"</body></html>\n"
)

#: Words masked in what is kept: common adult terms, positions and body-part slang (#315
#: re-review widened it after three terms got through). Whole words, any case. The list is stored
#: ROT13-encoded so this public source does not spell it out; it decodes to an ordinary regex
#: (ROT13 leaves the syntax alone, and an encoded `\j` decodes to `\w`). Kept on purpose, because
#: VaM uses them for ordinary things: "facial" (expressions), finger posing, "latex" and "lingerie"
#: (clothing), "analysis", "button", "assets", a well-known motion plugin's name, "ball", "ballet".
_ADULT_TERMS_ROT13 = (
    r"frk\j*|cbea\j*|ahqr\j*|anxrq|gbcyrff|afsj|kkk|rebgvp\j*|yrjq\j*|ubeal|yhfg\j*|frqhp\j*|"
    r"xvax\j*|srgvfu\j*|oqfz|obaqntr|fhozvffvir\j*|fynir\j*|fcnax\j*|shpx\j*|pbpxf?|qvpxf?|"
    r"cravf\j*|grfgvp\j*|fpebg\j*|onyyf|chff(?:l|vrf)|intvan\j*|ihyin\j*|ynovn\j*|pyvg\j*|"
    r"travgny\j*|pebgpu\j*|tebva\j*|obbof?|gvgf?|gvggl|gvggvrf|oernfgf?|avccyrf?|ohgg(?:f|"
    r"bpxf?|ubyr\j*)?|nff(?:rf)?|nffubyr\j*|nefr|nahf|nany|obbgl|oybjwbof?|ow|unaqwbo\j*|"
    r"sbbgwbo\j*|qrrcguebng\j*|beny|evzwbo\j*|evzzvat|znfgheong\j*|betnfz\j*|rwnphyng\j*|"
    r"frzra|fcrez\j*|phz(?:f|fubgf?|zvat)?|wvmm\j*|fdhveg\j*|pernzcvr\j*|ohxxnxr|tnatonat\j*|"
    r"guerrfbzr\j*|betl|betvrf|crttvat|guehfg(?:f|vat|rq)?|uhzc\j*|zvffvbanel|qbttl\j*|"
    r"pbjtvey\j*|fcvgebnfg\j*|fgenc-?ba\j*|qvyqb\j*|ivoengbe\j*|shgn\j*|uragnv|rppuv|nurtnb|"
    r"lvss\j*|ybyv\j*|fubgn\j*|zvys\j*|vaprfg\j*|enc(?:r|rq|rf|vat)|phpx\j*|age|iblrhe\j*|"
    r"oerrq(?:f|vat)?|vzcertang\j*|certana\j*|ynpgng\j*|haqerff\j*|fgevcgrnfr\j*|fgevccre\j*|"
    r"cvff\j*|rarzn\j*|fyhg\j*|juber\j*|ovgpu\j*|"
    r"r-?fgvzf?"
)
ADULT_WORDS = re.compile(
    r"\b(?:" + codecs.decode(_ADULT_TERMS_ROT13, "rot13") + r")\b",
    re.IGNORECASE,
)
MASK = "***"
STRIPPED_MARKER = "<!-- Stripped by scripts/record_hub_fixtures.py: only what the reader reads. -->"

#: The API fields `hub_resources` reads (a search row, and a detail's additions).
ROW_KEYS = (
    "resource_id",
    "title",
    "username",
    "type",
    "category",
    "version_string",
    "last_update",
    "download_count",
    "rating_avg",
    "rating_count",
    "tag_line",
    "hubDownloadable",
)
DETAIL_KEYS = (
    *ROW_KEYS,
    "resource_date",
    "review_count",
    "update_count",
    "tags",
    "hubFiles",
    "dependencies",
)
TOP_KEYS = ("status", "error", "pagination", "resources")
FILE_KEYS = ("filename", "file_size", "licenseType")
DEPENDENCY_KEYS = ("filename", "packageName", "resource_id", "licenseType")


def mask(text: str) -> str:
    return ADULT_WORDS.sub(MASK, text)


def _masked(value: Any) -> Any:
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, dict):
        return {k: _masked(v) for k, v in value.items()}
    return value


def _only(doc: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: doc[k] for k in keys if k in doc}


def strip_api(body: bytes) -> bytes:
    """An API answer reduced to the fields the reader uses, adult words masked."""
    doc = json.loads(body.decode("utf-8"))
    if "resources" in doc or "pagination" in doc:
        out = _only(doc, TOP_KEYS)
        rows = doc.get("resources")
        if isinstance(rows, list):
            out["resources"] = [_only(r, ROW_KEYS) for r in rows if isinstance(r, dict)]
    elif doc.get("status") == "error":
        out = _only(doc, (*TOP_KEYS, "resource_id"))
    else:
        out = _only(doc, DETAIL_KEYS)
        files = doc.get("hubFiles")
        if isinstance(files, list):
            out["hubFiles"] = [_only(f, FILE_KEYS) for f in files if isinstance(f, dict)]
        deps = doc.get("dependencies")
        if isinstance(deps, dict):
            out["dependencies"] = {
                k: [_only(d, DEPENDENCY_KEYS) for d in v if isinstance(d, dict)]
                if isinstance(v, list)
                else v
                for k, v in deps.items()
            }
    return (json.dumps(_masked(out), indent=1) + "\n").encode("utf-8")


_DIV = re.compile(r"<(/?)div\b[^>]*>", re.I)
_NAV = re.compile(r'<li class="pageNav-page[^"]*"><a href="[^"]*">[^<]*</a></li>')


def _block_end(page: str, opening: re.Match[str]) -> int:
    """Where the div opened by `opening` closes (the end of its closing tag)."""
    depth, i = 1, opening.end()
    while depth:
        tag = _DIV.search(page, i)
        if tag is None:
            return len(page)
        depth += -1 if tag.group(1) else 1
        i = tag.end()
    return i


def _first_block(page: str, cls: str, start: int = 0) -> tuple[int, int] | None:
    found = re.compile(rf'<div class="{re.escape(cls)}">').search(page, start)
    return None if found is None else (found.start(), _block_end(page, found))


def strip_page(html: str, tab: str) -> str:
    """A page reduced to what the reader reads (see the module docstring), adult words masked.
    `tab` is where the page LANDED: "" (an overview), "reviews" or "updates". Idempotent."""
    h1 = re.search(r'<h1 class="p-title-value">.*?</h1>', html, re.S)
    kept = [h1.group(0)] if h1 else []
    if tab:
        kind, body_cls = ("review", "message-body") if tab == "reviews" else ("update", "bbWrapper")
        for anchor in re.finditer(
            rf'<span class="u-anchorTarget" id="resource-{kind}-\d+"></span>', html
        ):
            block = _first_block(html, body_cls, anchor.end())
            if block is not None:
                kept.append(html[anchor.start() : block[1]])
    else:
        block = _first_block(html, "bbWrapper")
        if block is not None:
            kept.append(html[block[0] : block[1]])
    navs = list(dict.fromkeys(_NAV.findall(html)))
    doc = "\n".join(
        [
            "<!DOCTYPE html>",
            STRIPPED_MARKER,
            '<html id="XF">',
            "<body>",
            *kept,
            '<ul class="pageNav-main">' + "".join(navs) + "</ul>",
            "</body>",
            "</html>",
            "",
        ]
    )
    return mask(doc)


def landed_tab(final_url: str) -> str:
    path = urllib.parse.urlsplit(final_url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] if path.endswith(("/reviews", "/updates")) else ""


def stored(name: str, body: bytes, status: int, final: str) -> tuple[bytes, str]:
    """What is stored for one answer, and a word saying what that is."""
    if name == GATE:
        return GATE_STAND_IN, "stand-in"
    if not body:
        return body, "empty"
    if final.startswith(HUB_API):
        return strip_api(body), "api fields, masked"
    return strip_page(body.decode("utf-8"), landed_tab(final)).encode("utf-8"), "page, stripped"


def _write(name: str, body: bytes, entry: dict[str, Any], index: dict[str, Any]) -> None:
    data, what = stored(name, body, int(entry["status"]), str(entry["finalUrl"]))
    (OUT / f"{name}.gz").write_bytes(gzip.compress(data, mtime=0))
    entry.update(bytes=len(data), stored=what)
    entry.pop("consent", None)
    index[name] = entry
    print(f"{name}: {entry['status']} {entry['finalUrl']} -> {len(data)} bytes ({what})")


def _index() -> dict[str, Any]:
    path = OUT / "index.json"
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return loaded


def _save(index: dict[str, Any]) -> None:
    text = json.dumps(index, indent=2, sort_keys=True) + "\n"
    (OUT / "index.json").write_text(text, encoding="utf-8", newline="\n")


def record(names: list[str]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index = _index()
    read = consent_read_opener()
    for name in names:
        url = EXCHANGES[name]
        if name == GATE:
            entry = {"url": url, "status": 200, "finalUrl": url}
            body = b""
        else:
            got = read(url)
            entry = {"url": url, "status": got.status, "finalUrl": got.url}
            body = got.body
        entry["recorded"] = datetime.now(UTC).strftime("%Y-%m-%d")
        _write(name, body, entry, index)
    _save(index)


def restrip() -> None:
    """Re-strip every stored answer in place (no network); stripping is idempotent."""
    index = _index()
    for name, entry in sorted(index.items()):
        body = gzip.decompress((OUT / f"{name}.gz").read_bytes())
        _write(name, body, dict(entry), index)
    _save(index)


def main(argv: list[str]) -> int:
    if argv == ["--restrip"]:
        restrip()
        return 0
    names = argv or list(EXCHANGES)
    unknown = [n for n in names if n not in EXCHANGES]
    if unknown:
        print(f"unknown exchange(s): {', '.join(unknown)}")
        return 2
    record(names)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
