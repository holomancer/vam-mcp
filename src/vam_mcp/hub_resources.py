# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam_hub_resources`: find and judge VaM Hub content before installing it (G-031, D-079).

READ-ONLY, hub.virtamate.com ONLY, NO LEASE: it never touches VaM. Installing stays
`vam_core_install_package`, which takes the `resource` id this tool reports.

PORTED from the vam-hub-search skill (`hub_read.py`, its tests and `reference/hub-search.md`), with
every lesson they encode, each re-measured on 2026-12-03 (`tests/fixtures/hub_read/`):

* The Hub's JSON API (`citizenx/api.php`) has NO description text. What a resource does is in the
  creator's overview: the first ``<div class="bbWrapper">`` of ``/resources/<id>/``, spoiler bodies
  included (they are in the page, hidden by CSS). Reviews are the ``message-body`` blocks of
  ``/reviews`` (20 a page), updates the ``bbWrapper`` posts of ``/updates`` (10 a page).
* Pages sit behind the 18+ consent cookie, which the read opener always sends (D-079). A page that
  is not a XenForo page (``<html id="XF">``) is the consent wall or an error page: an ERROR.
* An empty reviews or updates tab REDIRECTS to the overview. That is a real "none", said so in
  ``note``; a page past the last redirects to the last, which is REFUSED, never substituted.
* An unknown id answers 404 (pages) or ``{"status": "error"}`` (API): ``not_found``. A network
  failure, an HTTP error or an answer that is not what was asked for is an ERROR, never an empty
  "nothing there" (hub_read exits 2).
* ``getResources`` text-filters on ``search`` (the WHOLE text, title only unless ``searchall``:
  one word per search works best), honours ``type``, ``category``, ``username`` and ``tags``, and
  IGNORES ``sort`` (always last-updated first). So downloads and rating are sorted HERE, over the
  first :data:`MAX_SORTED` matches, and the reply says whether that was all of them.
* ``getResourceDetail.dependencies`` is ``{own_package: [deps]}``. A paid resource usually lists no
  Hub file, so its package name is that key; a free one's key can be "" with the name in its file.

BOUNDED: every reply fits :data:`OUTPUT_BUDGET_CHARS` (search rows are compact, at most
:data:`MAX_LIMIT`; page text is cut to ``maxChars`` and the cut is said). Every Hub string reaches
the agent through `untrusted_text` (the router scans the result by this tool's row).
"""

from __future__ import annotations

import html
import json
import math
import re
import urllib.parse
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from vam_mcp.hub_install import HUB_API, HUB_HOST, HubAnswer, HubInstallError, ReadOpener
from vam_mcp.reply_size import cut_serialised, serialised_chars, text_cost
from vam_mcp.untrusted_text import attach, scan

TOOL = "vam_hub_resources"
MODES: tuple[str, ...] = ("search", "overview", "reviews", "updates", "detail")

#: `kind` -> the Hub's resource type. The kinds `vam_find_content` also uses keep its names (one
#: name per meaning); the rest are the Hub's own. Every label measured against getResources.
KINDS: dict[str, str] = {
    "scene": "Scenes",
    "look": "Looks",
    "clothing": "Clothing",
    "hair": "Hairstyles",
    "morph": "Morphs",
    "pose": "Poses",
    "texture": "Textures",
    "plugin": "Plugins + Scripts",
    "asset": "Assets + Accessories",
    "environment": "Environments",
    "lighting": "Lighting + HDRI",
    "animation": "Mocap + Animation",
    "audio": "Audio",
    "toolkit": "Toolkits + Templates",
    "guide": "Guides",
    "demo": "Demo + Lite",
    "comic": "Comics + Storytelling",
    "voxta": "Voxta Content",
    "other": "Other",
}
_TYPE_KIND = {label: kind for kind, label in KINDS.items()}
#: `category` -> the Hub's. "Paid" does NOT include early access (measured).
CATEGORIES: dict[str, str] = {"free": "Free", "paid": "Paid", "early_access": "Paid Early-Access"}
_LABEL_CATEGORY = {label: name for name, label in CATEGORIES.items()}
SORTS: tuple[str, ...] = ("downloads", "rating", "updated")

#: Rows per getResources request (measured: the API serves up to 200; 100 is 220 KB).
HUB_PER_PAGE = 100
#: How many matches a downloads/rating sort ranks (the Hub ignores sort, so they are all fetched).
MAX_SORTED = 300
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
#: Most characters one reply carries AS SENT (`reply_size`: server.py escapes non-ASCII, so a CJK
#: character counts 6 and an emoji 12; #315 review). Claude Code caps a tool response at 25,000
#: tokens (docs/audit/2026-11-12/02-tool-surface.md); Hub prose runs about 4 characters a token, so
#: 48,000 is about 12,000 tokens with room for the rest of the reply. 100 search rows measured
#: under it; page text is cut to `maxChars` (at most this).
OUTPUT_BUDGET_CHARS = 48_000
#: Room kept for the bookkeeping keys a fitted reply gains AFTER its last size check (`truncated`,
#: `returned`, `entriesOmitted`, the `*Omitted` counts: about 150 characters at most; #317 review,
#: minor 1). Every fit targets the budget less this, so the reply with them is still inside it.
BOOKKEEPING_RESERVE_CHARS = 256
FIT_BUDGET_CHARS = OUTPUT_BUDGET_CHARS - BOOKKEEPING_RESERVE_CHARS
DEFAULT_TEXT_CHARS = 12_000
MIN_TEXT_CHARS = 1_000
#: Dependencies listed in a detail; the rest are counted (a paid scene measured 146).
MAX_DEPENDENCIES = 100
#: Tags, files and package names listed in a detail; the rest are counted.
MAX_TAGS = 50
MAX_FILES = 50
MAX_PACKAGES = 20
#: The most a short field may take AS SENT (#315 review: identifiers were never capped): a title
#: or tagline, and any other name, version, label, filename or tag. Real ones measured far under.
TITLE_CHARS = 400
FIELD_CHARS = 200
MAX_PAGE = 1000

#: The arguments each mode takes besides `mode`; anything else is refused, not ignored.
ARGS_BY_MODE: dict[str, frozenset[str]] = {
    "search": frozenset(
        {"keyword", "kind", "category", "creator", "tag", "everywhere", "sort", "limit", "offset"}
    ),
    "overview": frozenset({"resource", "maxChars"}),
    "reviews": frozenset({"resource", "page", "maxChars"}),
    "updates": frozenset({"resource", "page", "maxChars"}),
    "detail": frozenset({"resource"}),
}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": list(MODES)},
        "resource": {
            "type": "string",
            "pattern": "^[0-9]{1,10}$",
            "description": "all but search: the Hub resource id (search rows' 'resource')",
        },
        "keyword": {
            "type": "string",
            "maxLength": 100,
            "description": (
                "search: the Hub matches the WHOLE text (titles; with everywhere, taglines and "
                "tags too), so search ONE word at a time and try synonyms"
            ),
        },
        "kind": {"type": "string", "enum": list(KINDS)},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "creator": {
            "type": "string",
            "maxLength": 100,
            "description": "search: the Hub user name, exactly as rows show it (e.g. Acid Bubbles)",
        },
        "tag": {"type": "string", "maxLength": 100, "description": "search: one Hub tag"},
        "everywhere": {
            "type": "boolean",
            "description": "search: also match taglines and tags, not titles only",
        },
        "sort": {
            "type": "string",
            "enum": list(SORTS),
            "description": (
                f"search: downloads (default) or rating, ranked here over the first {MAX_SORTED} "
                "matches (the Hub ignores sort); updated: the Hub's own order"
            ),
        },
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
        "offset": {"type": "integer", "minimum": 0},
        "page": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_PAGE,
            "description": "reviews, updates: the Hub's page, newest first (default 1)",
        },
        "maxChars": {
            "type": "integer",
            "minimum": MIN_TEXT_CHARS,
            "maximum": OUTPUT_BUDGET_CHARS,
            "description": (
                f"overview, reviews, updates: most text returned (default {DEFAULT_TEXT_CHARS}), "
                "counted as sent: a non-ASCII character counts 6, an emoji 12; truncated says "
                "what was cut"
            ),
        },
    },
    "required": ["mode"],
    "additionalProperties": False,
}

BAD_REQUEST = "bad_request"
NOT_FOUND = "not_found"
PROVIDER_ERROR = "provider_error"
RATE_LIMITED = "rate_limited"


class HubReadError(RuntimeError):
    """A read that could not answer what was asked; ``category`` is its D-011 category."""

    def __init__(self, message: str, category: str) -> None:
        super().__init__(message)
        self.category = category


def read(arguments: Mapping[str, Any], opener: ReadOpener) -> dict[str, Any]:
    """Answer one `vam_hub_resources` call. Raises :class:`HubReadError` on any failure."""
    mode = _check_arguments(arguments)
    handler: Callable[[Mapping[str, Any], ReadOpener], dict[str, Any]] = {
        "search": _search,
        "overview": _overview,
        "reviews": _reviews,
        "updates": _updates,
        "detail": _detail,
    }[mode]
    return handler(arguments, opener)


def _check_arguments(arguments: Mapping[str, Any]) -> str:
    mode = arguments.get("mode")
    if mode not in MODES:
        raise HubReadError(f"mode is one of {', '.join(MODES)}", BAD_REQUEST)
    extra = sorted(set(arguments) - {"mode"} - ARGS_BY_MODE[str(mode)])
    if extra:
        raise HubReadError(f"{mode} does not take {', '.join(extra)}", BAD_REQUEST)
    if mode != "search":
        rid = arguments.get("resource")
        if not isinstance(rid, str) or not re.fullmatch(r"[0-9]{1,10}", rid):
            raise HubReadError(
                f"{mode} needs 'resource', the Hub resource id (digits)", BAD_REQUEST
            )
    return str(mode)


# --- fetching ----------------------------------------------------------------------------------


def _fetch(opener: ReadOpener, url: str) -> HubAnswer:
    try:
        answer = opener(url)
    except HubInstallError as exc:
        raise HubReadError(str(exc), PROVIDER_ERROR) from exc
    if answer.status == 429:
        raise HubReadError(
            "the Hub asked us to slow down (HTTP 429); try again later", RATE_LIMITED
        )
    return answer


def _api(opener: ReadOpener, query: Mapping[str, str]) -> dict[str, Any]:
    url = HUB_API + "?" + urllib.parse.urlencode({"source": "VaM", **query})
    answer = _fetch(opener, url)
    if answer.status != 200:
        raise HubReadError(f"the Hub API answered HTTP {answer.status}", PROVIDER_ERROR)
    try:
        body = json.loads(answer.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HubReadError("the Hub API's answer was not JSON", PROVIDER_ERROR) from exc
    if not isinstance(body, dict):
        raise HubReadError("the Hub API's answer was not a JSON object", PROVIDER_ERROR)
    return body


def resource_url(rid: str) -> str:
    """The resource's Hub page, composed here (never taken from the Hub's own text)."""
    return f"https://{HUB_HOST}/resources/{rid}/"


def _page(opener: ReadOpener, rid: str, tab: str, page: int) -> tuple[str, int | None, str]:
    """Fetch one resource page. Returns (html, the page number it landed on, the tab it landed
    on): "" for the overview, so a tab that redirected there is visible to the caller."""
    url = f"https://{HUB_HOST}/resources/{rid}/{tab}" + (f"?page={page}" if page > 1 else "")
    answer = _fetch(opener, url)
    if answer.status == 404:
        raise HubReadError(f"the Hub has no resource {rid}", NOT_FOUND)
    if answer.status != 200:
        raise HubReadError(
            f"the Hub answered HTTP {answer.status} for resource {rid}", PROVIDER_ERROR
        )
    text = answer.body.decode("utf-8", "replace")
    if 'id="XF"' not in text:
        raise HubReadError(
            f"the Hub answered with its 18+ consent page or an error page, not resource {rid}",
            PROVIDER_ERROR,
        )
    parts = urllib.parse.urlsplit(answer.url)
    landed = re.fullmatch(rf"/resources/(?:[^/]*\.)?{rid}/([a-z]*)", parts.path)
    if parts.hostname != HUB_HOST or landed is None:
        raise HubReadError(f"the Hub sent resource {rid}'s page somewhere else", PROVIDER_ERROR)
    numbers = urllib.parse.parse_qs(parts.query).get("page", ["1"])
    on_page = int(numbers[0]) if numbers[0].isdigit() else None
    return text, on_page, landed.group(1)


# --- search ------------------------------------------------------------------------------------


def _search(args: Mapping[str, Any], opener: ReadOpener) -> dict[str, Any]:
    query = {"action": "getResources", "perpage": str(HUB_PER_PAGE)}
    keyword = str(args.get("keyword") or "").strip()
    if keyword:
        query["search"] = keyword
    if args.get("kind"):
        query["type"] = KINDS[str(args["kind"])]
    if args.get("category"):
        query["category"] = CATEGORIES[str(args["category"])]
    if args.get("creator"):
        query["username"] = str(args["creator"]).strip()
    if args.get("tag"):
        query["tags"] = str(args["tag"]).strip()
    if args.get("everywhere"):
        query["searchall"] = "true"
    sort = str(args.get("sort") or "downloads")
    limit = int(args.get("limit") or DEFAULT_LIMIT)
    offset = int(args.get("offset") or 0)

    def one_page(n: int) -> tuple[list[dict[str, Any]], int]:
        body = _api(opener, {**query, "page": str(n)})
        pagination, rows = body.get("pagination"), body.get("resources")
        if body.get("status") != "success" or not isinstance(pagination, dict):
            raise HubReadError("the Hub API did not answer the search", PROVIDER_ERROR)
        if not isinstance(rows, list):
            raise HubReadError("the Hub API's search answer had no result list", PROVIDER_ERROR)
        try:
            total = int(pagination.get("total_found") or 0)
        except (TypeError, ValueError) as exc:
            raise HubReadError("the Hub API's search answer had no total", PROVIDER_ERROR) from exc
        return [r for r in rows if isinstance(r, dict)], total

    out: dict[str, Any] = {"sort": sort}
    if sort == "updated":
        first, last = offset // HUB_PER_PAGE + 1, (offset + limit - 1) // HUB_PER_PAGE + 1
        fetched: list[dict[str, Any]] = []
        total = 0
        for n in range(first, last + 1):
            rows, total = one_page(n)
            fetched.extend(rows)
            if len(rows) < HUB_PER_PAGE:
                break
        start = offset - (first - 1) * HUB_PER_PAGE
        chosen = fetched[start : start + limit]
    else:
        ranked: list[dict[str, Any]] = []
        n, total = 1, 0
        while True:
            rows, total = one_page(n)
            ranked.extend(rows)
            if len(rows) < HUB_PER_PAGE or len(ranked) >= min(total, MAX_SORTED):
                break
            n += 1
        ranked = ranked[:MAX_SORTED]
        if offset >= len(ranked) and total > len(ranked):
            raise HubReadError(
                f"offset {offset} is past the {len(ranked)} matches a {sort} sort ranks (of "
                f"{total}); narrow the search (kind, category, creator) or sort by updated",
                BAD_REQUEST,
            )
        ranked.sort(key=_SORT_KEYS[sort], reverse=True)  # stable: ties keep the Hub's order
        chosen = ranked[offset : offset + limit]
        out["sortedOver"] = len(ranked)
        out["complete"] = len(ranked) >= total
        if not out["complete"]:
            out["note"] = (
                f"ranked the {len(ranked)} most recently updated of {total} matches; narrow the "
                "search (kind, category, creator, tag) to rank them all"
            )
    items = [_row(r) for r in chosen]
    out.update(total=total, offset=offset, returned=len(items), items=items)
    hints = []
    if total == 0 and len(keyword.split()) > 1:
        hints.append("the Hub matches the whole text: search one word at a time, and synonyms")
    if total == 0 and args.get("creator"):
        hints.append("creator is the Hub user name exactly as rows show it, spaces included")
    if hints:
        out["hint"] = "; ".join(hints)
    if not _fits(out):
        keep = _longest_fitting(out, "items")
        out["items"] = items[:keep]
        out["returned"] = keep
        out["truncated"] = {"rows": len(items) - keep, "budgetChars": OUTPUT_BUDGET_CHARS}
    return out


def sent_chars(out: Any) -> int:
    """What a reply costs AS SENT: after the router's untrusted scan, which attaches a row per
    flagged or altered string (a flagged identifier's with an escaped copy), serialised as
    server.py does (#315 re-review, I1). The scan is the router's own, by this tool's row."""
    return serialised_chars(attach(scan(TOOL, out)))


def _fits(out: Any) -> bool:
    return sent_chars(out) <= FIT_BUDGET_CHARS


def _longest_fitting(out: dict[str, Any], key: str) -> int:
    """How many entries of out[key] (kept from the start) let the scanned reply fit: a binary
    search, so a 100-row search is scanned about seven times, not a hundred."""
    whole = out[key]
    lo, hi = 0, len(whole)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        out[key] = whole[:mid]
        if _fits(out):
            lo = mid
        else:
            hi = mid - 1
    out[key] = whole
    return lo


def _int(value: Any) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    """A rating; 0.0 for anything that is not a finite number (NaN would make invalid JSON)."""
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return 0.0
    return round(number, 2) if math.isfinite(number) else 0.0


def _date(value: Any) -> str:
    """An epoch as a UTC date; "" for anything that is not one (a garbage value the platform
    cannot convert spoils only this field, never the whole reply)."""
    seconds = _int(value)
    if seconds <= 0:
        return ""
    try:
        return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def _short(value: Any, cap: int = FIELD_CHARS) -> str:
    """A Hub string cut to `cap` characters as sent."""
    return cut_serialised(_text(value), cap)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


_SORT_KEYS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "downloads": lambda r: _int(r.get("download_count")),
    "rating": lambda r: (_float(r.get("rating_avg")), _int(r.get("rating_count"))),
}


def _kind(label: Any) -> str:
    return _TYPE_KIND.get(_text(label), _short(label))


def _category(label: Any) -> str:
    return _LABEL_CATEGORY.get(_text(label), _short(label))


def _rid(value: Any) -> str:
    rid = _text(value)
    return rid if re.fullmatch(r"[0-9]{1,10}", rid) else ""


def _row(r: Mapping[str, Any]) -> dict[str, Any]:
    rid = _rid(r.get("resource_id"))
    return {
        # Never the raw value: agents pass `resource` to install (#315 review, minor 4).
        "resource": rid,
        "title": _short(r.get("title"), TITLE_CHARS),
        "creator": _short(r.get("username")),
        "kind": _kind(r.get("type")),
        "category": _category(r.get("category")),
        "version": _short(r.get("version_string")),
        "updated": _date(r.get("last_update")),
        "downloads": _int(r.get("download_count")),
        "rating": _float(r.get("rating_avg")),
        "ratings": _int(r.get("rating_count")),
        "tagline": _short(r.get("tag_line"), TITLE_CHARS),
        "hubFile": _text(r.get("hubDownloadable")).lower() == "true",
        "url": resource_url(rid) if rid else "",
    }


# --- pages: overview, reviews, updates -----------------------------------------------------------

_DROP = re.compile(
    r"<script\b.*?</script>|<style\b.*?</style>"
    r'|<div class="bbCodeBlock-expandLink[^"]*">.*?</div>',
    re.S | re.I,
)
_SPOILER_BUTTON = re.compile(
    r'<button[^>]*class="bbCodeSpoiler-button[^"]*"[^>]*>(.*?)</button>', re.S
)
_BREAKS = re.compile(r"<br\s*/?>|</p>|</div>|</li>|</h[1-6]>|</blockquote>|</tr>", re.I)
_TAG = re.compile(r"<[^>]+>")
_DIV = re.compile(r"<(/?)div\b[^>]*>", re.I)
#: An emoji or smiley XenForo draws as an image (G-091): `<img class="smilie smilie--emoji"
#: alt="<the emoji>">`, or a classic smiley sprite with `alt=":)"`. Its alt text is what the page
#: shows; any other image is dropped with the rest of the tags.
_SMILIE = re.compile(r'<img\b[^>]*\bclass="smilie\b[^"]*"[^>]*>', re.I)
_ALT = re.compile(r'\balt="([^"]*)"')


def _smilies(fragment: str) -> str:
    """Each smilie image replaced by its alt text, still HTML-escaped: the caller decodes once."""

    def alt(m: re.Match[str]) -> str:
        found = _ALT.search(m.group(0))
        return found.group(1) if found else ""

    return _SMILIE.sub(alt, fragment)


def _flat(fragment: str) -> str:
    """One line of plain text: smilies as their text, tags dropped, entities decoded once,
    whitespace collapsed."""
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", _smilies(fragment)))).strip()


def to_text(fragment: str) -> str:
    """A Hub post as plain text: line breaks kept, a spoiler's title marked, smilies as their
    text (G-091), chrome dropped."""
    fragment = _smilies(_DROP.sub("", fragment))
    # Entities are decoded ONCE, below, with the rest (#315 review, minor 5): decoding the title
    # here too turned "&amp;lt;" into "<", which the tag strip then ate.
    fragment = _SPOILER_BUTTON.sub(
        lambda m: "\n[" + re.sub(r"\s+", " ", _TAG.sub(" ", m.group(1))).strip() + "]\n", fragment
    )
    fragment = html.unescape(_TAG.sub(" ", _BREAKS.sub("\n", fragment)))
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in fragment.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _div_block(page: str, start: int) -> tuple[str, int]:
    """The inside of the div whose opening tag ends at `start`, and where it closes."""
    depth, i = 1, start
    while depth:
        tag = _DIV.search(page, i)
        if tag is None:
            return page[start:], len(page)
        depth += -1 if tag.group(1) else 1
        i = tag.end()
    return page[start : _DIV_last_open(page, i)], i


def _DIV_last_open(page: str, end: int) -> int:  # noqa: N802 - paired with _DIV
    """Where the closing tag that ends at `end` begins."""
    return page.rfind("<", 0, end)


def _first_block(page: str, cls: str, start: int = 0, stop: int | None = None) -> str | None:
    """The text of the first ``<div class="cls">`` in page[start:stop], or None."""
    found = re.compile(rf'<div class="{re.escape(cls)}">').search(page, start)
    if found is None or (stop is not None and found.start() >= stop):
        return None
    inner, _end = _div_block(page, found.end())
    return to_text(inner)


def _title(page: str) -> str:
    found = re.search(r'<h1 class="p-title-value">(.*?)</h1>', page, re.S)
    if found is None:
        return ""
    inner = re.sub(r'<span class="label[^"]*"[^>]*>.*?</span>', "", found.group(1), flags=re.S)
    return cut_serialised(_flat(inner), TITLE_CHARS)


def _pages(page: str) -> int:
    numbers = [
        int(n) for n in re.findall(r'class="pageNav-page[^"]*"><a href="[^"]*[?&]page=(\d+)"', page)
    ]
    return max(numbers, default=1)


def _max_chars(args: Mapping[str, Any]) -> int:
    return int(args.get("maxChars") or DEFAULT_TEXT_CHARS)


def _overview(args: Mapping[str, Any], opener: ReadOpener) -> dict[str, Any]:
    rid = str(args["resource"])
    page, _on, tab = _page(opener, rid, "", 1)
    if tab:
        raise HubReadError(f"the Hub sent resource {rid}'s overview somewhere else", PROVIDER_ERROR)
    text = _first_block(page, "bbWrapper")
    if text is None:
        raise HubReadError(f"resource {rid}'s page has no description block", PROVIDER_ERROR)
    out: dict[str, Any] = {"resource": rid, "url": resource_url(rid), "title": _title(page)}
    # maxChars counts the text AS SENT, and the whole reply stays inside the budget.
    limit = min(_max_chars(args), OUTPUT_BUDGET_CHARS)
    out["text"] = cut_serialised(text, limit)
    # The scan may add rows (a flagged or altered text, a flagged title): cut until the SCANNED
    # reply fits, by what it is over each time.
    while not _fits(out) and out["text"]:
        limit = max(0, text_cost(out["text"]) - (sent_chars(out) - FIT_BUDGET_CHARS) - 64)
        out["text"] = cut_serialised(out["text"], limit)
    if len(out["text"]) < len(text):
        out["truncated"] = {"at": len(out["text"]), "length": len(text)}
    return out


_ANCHORS = {
    "reviews": re.compile(r'id="resource-review-(\d+)"'),
    "updates": re.compile(r'id="resource-update-(\d+)"'),
}


def _entries(page: str, tab: str) -> list[dict[str, Any]]:
    anchors = list(_ANCHORS[tab].finditer(page))
    out: list[dict[str, Any]] = []
    for i, anchor in enumerate(anchors):
        start = anchor.end()
        stop = anchors[i + 1].start() if i + 1 < len(anchors) else len(page)
        part = page[start:stop]
        when = re.search(r'data-time="(\d+)"', part)
        date = _date(when.group(1)) if when else ""
        if tab == "reviews":
            rating = re.search(r'class="review-rating-text">(.*?)</span>', part, re.S)
            author = re.search(r'class="message-attribution-user">\s*<a[^>]*>(.*?)</a>', part, re.S)
            version = re.search(r'class="resource-review-version">(.*?)</div>', part, re.S)
            text = _first_block(page, "message-body", start, stop)
            out.append(
                {
                    "rating": _short(_flat(rating.group(1))) if rating else "",
                    "author": _short(_flat(author.group(1))) if author else "",
                    "version": _short(re.sub(r"^Version:\s*", "", _flat(version.group(1))))
                    if version
                    else "",
                    "date": date,
                    "text": text or "",
                }
            )
        else:
            title = re.search(
                r'<h2 class="message-attribution-main[^"]*"[^>]*>\s*<a[^>]*>(.*?)</a>', part, re.S
            )
            text = _first_block(page, "bbWrapper", start, stop)
            out.append(
                {
                    "title": _short(_flat(title.group(1)), TITLE_CHARS) if title else "",
                    "date": date,
                    "text": text or "",
                }
            )
    return out


def _tab(args: Mapping[str, Any], opener: ReadOpener, tab: str) -> dict[str, Any]:
    rid = str(args["resource"])
    asked = int(args.get("page") or 1)
    page, on_page, landed = _page(opener, rid, tab, asked)
    # The page that was read, composed from the id (never Hub text), so the agent can open it.
    url = resource_url(rid) + tab + (f"?page={asked}" if asked > 1 else "")
    out: dict[str, Any] = {"resource": rid, "url": url, "title": _title(page)}
    if landed == "" and tab:
        # Measured: a resource with no reviews (or updates) sends that tab to its overview.
        out.update(page=asked, pages=0, items=[])
        out["note"] = f"resource {rid} has no {tab} (the Hub sent the {tab} tab to its overview)"
        return out
    if landed != tab:
        raise HubReadError(f"the Hub sent resource {rid}'s {tab} somewhere else", PROVIDER_ERROR)
    pages = _pages(page)
    if on_page != asked:
        raise HubReadError(
            f"resource {rid} has {pages} page(s) of {tab}; page {asked} is past the last",
            BAD_REQUEST,
        )
    items = _entries(page, tab)
    out.update(page=asked, pages=pages, items=items)
    # The entries share maxChars AS SENT, and the SCANNED reply stays inside the budget: the
    # shared allowance shrinks by what the reply is over until it fits (#315 re-review, I1).
    texts = [i["text"] for i in items]
    allowance = min(_max_chars(args), OUTPUT_BUDGET_CHARS)
    while True:
        left, cut = allowance, 0
        for item, whole in zip(items, texts, strict=True):
            kept = cut_serialised(whole, max(left, 0))
            item["text"] = kept
            cut += len(kept) < len(whole)
            left -= text_cost(kept)
        over = sent_chars(out) - FIT_BUDGET_CHARS
        if over <= 0 or allowance == 0:
            break
        allowance = max(0, allowance - over - 64)
    if not _fits(out):  # the entries' own names alone are over: keep the newest that fit
        keep = _longest_fitting(out, "items")
        out["items"] = items[:keep]
        out["entriesOmitted"] = len(items) - keep
    if cut:
        out["truncated"] = {"at": allowance, "entries": cut}
    return out


def _reviews(args: Mapping[str, Any], opener: ReadOpener) -> dict[str, Any]:
    return _tab(args, opener, "reviews")


def _updates(args: Mapping[str, Any], opener: ReadOpener) -> dict[str, Any]:
    return _tab(args, opener, "updates")


# --- detail ------------------------------------------------------------------------------------


def _detail(args: Mapping[str, Any], opener: ReadOpener) -> dict[str, Any]:
    rid = str(args["resource"])
    body = _api(opener, {"action": "getResourceDetail", "resource_id": rid})
    if body.get("status") == "error":
        # Measured: an unknown id answers "Resource not found."; any other error (throttled, an
        # unknown action, a transient failure) is the Hub failing (#315 review, minor 2).
        if "not found" in _text(body.get("error")).lower():
            raise HubReadError(f"the Hub has no resource {rid}", NOT_FOUND)
        raise HubReadError(f"the Hub API did not answer for resource {rid}", PROVIDER_ERROR)
    if _text(body.get("resource_id")) != rid:
        raise HubReadError(f"the Hub API did not answer for resource {rid}", PROVIDER_ERROR)
    files: list[dict[str, Any]] = []
    for item in body.get("hubFiles") or []:
        if isinstance(item, dict):
            files.append(
                {
                    "filename": _short(item.get("filename")),
                    "size": _int(item.get("file_size")),
                    "license": _short(item.get("licenseType")),
                }
            )
    deps = body.get("dependencies")
    deps = deps if isinstance(deps, dict) else {}
    packages = [_short(k) for k in deps if k]
    if not packages:
        for f in files:
            name = re.sub(r"\.\d+\.var$|\.var$", "", f["filename"], flags=re.I)
            if name and name not in packages:
                packages.append(name)
    rows: list[dict[str, Any]] = []
    for entries in deps.values():
        for d in entries if isinstance(entries, list) else []:
            if isinstance(d, dict):
                rows.append(
                    {
                        "package": _short(d.get("filename") or d.get("packageName")),
                        "resource": _rid(d.get("resource_id")) or None,
                        "license": _short(d.get("licenseType")),
                    }
                )
    tags = [_short(t.strip()) for t in _text(body.get("tags")).split(",") if t.strip()]
    out: dict[str, Any] = {
        "resource": rid,
        "url": resource_url(rid),
        "title": _short(body.get("title"), TITLE_CHARS),
        "creator": _short(body.get("username")),
        "kind": _kind(body.get("type")),
        "category": _category(body.get("category")),
        "version": _short(body.get("version_string")),
        "released": _date(body.get("resource_date")),
        "updated": _date(body.get("last_update")),
        "downloads": _int(body.get("download_count")),
        "rating": _float(body.get("rating_avg")),
        "ratings": _int(body.get("rating_count")),
        "reviewCount": _int(body.get("review_count")),
        "updateCount": _int(body.get("update_count")),
        "tagline": _short(body.get("tag_line"), TITLE_CHARS),
        "tags": tags[:MAX_TAGS],
        "hubFile": _text(body.get("hubDownloadable")).lower() == "true",
        "packages": packages[:MAX_PACKAGES],
        "files": files[:MAX_FILES],
        "dependencyCount": len(rows),
        "dependencies": rows[:MAX_DEPENDENCIES],
    }
    for key, everything in (
        ("tags", tags),
        ("packages", packages),
        ("files", files),
        ("dependencies", rows),
    ):
        if len(everything) > len(out[key]):
            out[f"{key}Omitted"] = len(everything) - len(out[key])
    # Still over the budget AS SENT (very wide or flagged names): drop list entries from the
    # end, counting them, until the scanned reply fits.
    for key in ("dependencies", "files", "tags", "packages"):
        if _fits(out):
            break
        keep = _longest_fitting(out, key) if out[key] else 0
        if keep < len(out[key]):
            out[f"{key}Omitted"] = out.get(f"{key}Omitted", 0) + len(out[key]) - keep
            out[key] = out[key][:keep]
    return out
