# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Record the Hub answers `vam_hub_resources`' tests replay, with invented words. READ-ONLY.

Every exchange is fetched through the production read opener (`consent_read_opener`: the consent
cookie, hub.virtamate.com only, bounded). The URLs here are written independently of
`hub_resources.py`; the tests match a request to a recording by its address with the query
parameters in any order, so a test also proves the module asks the Hub exactly what was recorded.

The repo is public, and a Hub page holds people's names and words. So an answer is changed before it
is stored:

* STRIPPED. A PAGE keeps only what the parser reads: the `<html id="XF">` marker, the title (`h1`),
  the description block (an overview) or each review / update entry from its anchor to the end of
  its body, and the page navigation. An API answer keeps only the fields `hub_resources` reads.
* INVENTED. Every user name, title, tag line, tag, package name, link and piece of page text is
  replaced with a made-up one, about as long, and so is every resource, review and update id. In a
  page this fails closed: text stays only if :data:`KEPT_TEXT` lists it, a class only if
  :data:`KEPT_CLASSES` does, a smiley only if it is a :data:`SMILEY`, and no other attribute stays.
* MOVED. A time on a page moves back :data:`MOVED_DAYS` days, to noon UTC.
* MASKED. Any word on :data:`ADULT_WORDS` becomes `***`.
* REFUSED. If a user name or a title that the Hub sent is still in what would be stored, nothing is
  written.

So this is real: Timeline (a public plugin the tests are about: its id, name, creator and package),
the Hub's markup, every count, size, rating, category and licence, every version that is only a
version, and the dates in the API's answers. The rest is invented. The 18+ consent wall is a minimal
STAND-IN (:data:`GATE_STAND_IN`), not the Hub's page: the test needs only "not a XenForo page".

The ids in :data:`EXCHANGES` are invented too, except Timeline's. A recording needs real resources
in their place, given on the command line. It always takes every exchange, so that one resource has
the same invented id everywhere. The texts change with it, so read the tests that quote them.

`tests/test_record_hub_fixtures.py` checks the committed fixtures and this script.

Each stored body is gzipped beside an index (`index.json`: name -> address, status, the address it
landed on after redirects, when it was recorded, and what was stored).

Usage:
    python scripts/record_hub_fixtures.py --paid ID --guide ID --quiet ID
    python scripts/record_hub_fixtures.py --restrip    # re-strip the stored ones (no network)
"""

from __future__ import annotations

import argparse
import codecs
import gzip
import html
import itertools
import json
import re
import sys
import urllib.parse
from collections.abc import Iterable, Mapping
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
    "detail_paid": api(action="getResourceDetail", resource_id="82692"),
    "detail_unknown": api(action="getResourceDetail", resource_id="99999999"),
    "overview_94": f"{PAGES}/94/",
    "overview_spoilers": f"{PAGES}/58195/",
    "overview_unknown": f"{PAGES}/99999999/",
    "overview_gate": f"{PAGES}/94/",
    "reviews_94": f"{PAGES}/94/reviews",
    "reviews_94_past_end": f"{PAGES}/94/reviews?page=99",
    "updates_94": f"{PAGES}/94/updates",
    "updates_94_p2": f"{PAGES}/94/updates?page=2",
    "reviews_none": f"{PAGES}/76301/reviews",
    "updates_none": f"{PAGES}/76301/updates",
}

TIMELINE = "94"
UNKNOWN = "99999999"

#: What the other resources in EXCHANGES must be: option -> (the invented id, what to look for).
WANTED: dict[str, tuple[str, str]] = {
    "paid": ("82692", "a paid plugin with no Hub file and exactly 10 dependencies"),
    "guide": ("58195", "a guide of over 12,000 characters with spoiler blocks and emoji"),
    "quiet": ("76301", "a free plugin with no reviews and no updates"),
}

#: The consent wall the Hub serves without the cookie, as a stand-in: what matters to the reader is
#: that it is not a XenForo page (it has no `<html id="XF">`).
GATE = "overview_gate"
GATE_STAND_IN = (
    b"<!DOCTYPE html>\n<!-- Stand-in for the Hub's 18+ consent wall "
    b"(scripts/record_hub_fixtures.py)"
    b': like the real one, it is not a XenForo page. -->\n<html lang="en"><head><title>Age '
    b"verification</title></head><body><p>This site asks visitors to confirm their age.</p>"
    b"</body></html>\n"
)

#: Words masked in what is kept: common adult terms, positions and body-part slang. Whole words,
#: any case. The list is stored ROT13-encoded so this public source does not spell it out; it
#: decodes to an ordinary regex (ROT13 leaves the syntax alone, and an encoded `\j` decodes to
#: `\w`). Kept on purpose, because VaM uses them for ordinary things: "facial" (expressions), finger
#: posing, "latex" and "lingerie" (clothing), "analysis", "button", "assets", a well-known motion
#: plugin's name, "ball", "ballet".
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


# -------------------------------------------------------------------------------- invented words
class RealNameError(Exception):
    """What would be stored still holds a name the Hub sent."""


#: What replaces everything people wrote, a few words at a time.
FILLER = (
    "The brass lamp hums beside the window while the small orchestra tunes its kettles. "
    "Nobody told the baker \u2014 or his patient goat \u2014 that the bridge had moved again. "
    "Turn the third wheel slowly, wait for a green spark, then count four sleepy geese. "
    "A paper boat crossed the kitchen before noon, and the clock politely looked away. "
    "\u201cAlmost ready,\u201d said the gardener, polishing a very ordinary spoon."
).split()

#: A version as people type it. Anything longer may hold words, or a name.
VERSION = r"v?\.?\d+(?:[.,-]\d+)*(?:-?(?:alpha|beta|rc|[abf])\.?\d*)?"
#: Page text that stays as the Hub sent it. Everything else is somebody's words, or may be.
KEPT_TEXT = re.compile(
    rf"(\bTimeline(?: v[\d.]+)?\b|\bVersion: *{VERSION}(?![\w.-])|\bPosted:|\bPositive\b"
    r"|\bNegative\b|\bPlugins \+ Scripts\b|\bSpoiler:|\bClick to expand\.\.\."
    r"|^\s*\d{1,3}\s*$)"
)
#: The classes that stay: the Hub's own, each by its whole name. Of a tag's attributes only these, a
#: smiley's `alt` and a time stay; a link, an image address and an anchor's id are made up.
KEPT_CLASSES = frozenset(
    """
    avatar avatar--default avatar--default--dynamic avatar--s avatar-u00-s bbCodeBlock
    bbCodeBlock--expandable bbCodeBlock--quote bbCodeBlock--spoiler bbCodeBlock--unfurl
    bbCodeBlock-content bbCodeBlock-expandContent bbCodeBlock-expandLink bbCodeSpoiler
    bbCodeSpoiler-button bbCodeSpoiler-button-title bbCodeSpoiler-content bbImage
    bbImageWrapper bbMediaWrapper bbMediaWrapper-inner bbTable bbWrapper block-textHeader
    button button--longText button-text contentRow contentRow-header contentRow-main
    contentRow-snippet fa-thumbs-up fas fauxBlockLink fauxBlockLink-blockLink js-expandContent
    js-expandLink js-expandWatch js-lbContainer js-lbImage js-messageContent
    js-quickEditTarget js-unfurl js-unfurl-desc js-unfurl-title label label--silver
    label-append lbContainer link link--external link--internal message-attribution
    message-attribution--plain message-attribution--split message-attribution-main
    message-attribution-opposite message-attribution-opposite--list message-attribution-user
    message-avatar message-avatar-wrapper message-body message-cell message-cell--main
    message-cell--user message-content message-inner message-user message-userArrow
    message-userContent p-title-value pageNav-main pageNav-page pageNav-page--current
    pageNav-page--earlier pageNav-page--later resource-review-version review-meta-header
    review-positive review-posted-date review-rating-icon review-rating-text
    review-rating-user smilie smilie--emoji smilie--sprite smilie--sprite1 u-anchorTarget
    u-concealed u-dt username
    """.split()
)
#: A smiley that is an emoji or a face such as ":)" or ":D". A longer code may be somebody's name.
SMILEY = re.compile(r"[\W\d]{1,12}|[:;=xX8]-?[DPp]")
DAY_S = 86_400
#: A time on a page moves back this many days and to noon UTC, so that a post cannot be looked up by
#: its time.
MOVED_DAYS = 37
NOWHERE = "https://example.invalid/"
_TOKEN = re.compile(r"""(<(?:[^<>"']|"[^"]*"|'[^']*')*>)""")
_ATTR = re.compile(r"""([\w-]+)=("[^"]*"|'[^']*')""")
_LEAD = re.compile(r"\W*")
_RESOURCE_PATH = re.compile(r"^/resources/(?:([^/]*)\.)?(\d+)(?=/|$)")
_TAB_PATH = re.compile(r"/(?:(?:reviews|updates)|(?:review|update)/\d+/?)?")
_POST = re.compile(r"\b(review|update)([-/])(\d+)")


def _resource_path(url: str) -> tuple[re.Match[str] | None, urllib.parse.SplitResult]:
    parts = urllib.parse.urlsplit(html.unescape(url))
    return _RESOURCE_PATH.match(parts.path), parts


def resource_ids(body: str, final: str) -> set[str]:
    """Every resource id in a stripped answer and in the address it came from."""
    links = [final, *re.findall(r'\bhref="([^"]*)"', body)]
    found = {m[2] for m, _ in map(_resource_path, links) if m is not None}
    return found | set(re.findall(r'"resource_id": "?(\d+)', body))


def invent_ids(real: Iterable[str], fixed: Mapping[str, str]) -> dict[str, str]:
    """An invented id for each real one: as many digits, and in the same order apart from the
    `fixed` ones. No invented id is another resource's real one."""
    ids = dict(fixed)
    taken = {*real, *fixed.values()}
    todo = sorted({r for r in real if r not in fixed}, key=int)
    for size, group in itertools.groupby(todo, key=len):
        members = list(group)
        low, new = 10 ** (size - 1), 0
        for i, rid in enumerate(members):
            new = max(new + 1, low + (2 * i + 1) * 9 * low // (2 * len(members)))
            while str(new) in taken:
                new += 1
            ids[rid] = str(new)
    return ids


class Invented:
    """The invented words of one recording: a name or an id gets the same one everywhere."""

    def __init__(self, ids: Mapping[str, str]) -> None:
        self.ids = ids
        self._names: dict[str, str] = {}
        self._packs: dict[str, str] = {}
        self._posts: dict[str, str] = {}
        self._filler = itertools.cycle(FILLER)

    def name(self, real: str) -> str:
        """A user's or creator's name. The Hub spells one user with and without spaces."""
        key = re.sub(r"\W", "", real).casefold()
        if key == "acidbubbles":
            return real
        return self._names.setdefault(key, f"Maker{len(self._names) + 1:03d}")

    def words(self, real: str) -> str:
        """Filler about as long as `real`, after the same space, dash or emoji."""
        lead = _LEAD.match(real)
        start = lead.end() if lead else 0
        text = real[start:].rstrip()
        if not text:
            return real
        out = next(self._filler)
        while len(out) < len(text) - 3:
            out += " " + next(self._filler)
        return real[:start] + out[0].upper() + out[1:] + real[start + len(text) :]

    def package(self, real: str) -> str:
        """`Creator.Name[.Version[.var]]` with its creator and name invented, and a version that is
        not one."""
        creator, _, rest = real.partition(".")
        name, dot, version = rest.partition(".")
        if not re.fullmatch(r"(?:(?:\d+|latest)(?:\.var)?)?", version):
            version = "1.var" if version.endswith(".var") else "1"
        if (creator, name) == ("AcidBubbles", "Timeline"):
            return f"{creator}.{name}{dot}{version}"
        pack = self._packs.setdefault(f"{creator}.{name}", f"Pack{len(self._packs) + 1:03d}")
        return f"{self.name(creator)}.{pack}{dot}{version}"

    def link(self, url: str) -> str:
        """A link to a resource goes to its invented id; any other leads nowhere."""
        found, parts = _resource_path(url)
        if found is None:
            return NOWHERE
        new = self.ids[found[2]]
        slug = "" if found[1] is None else "timeline." if new == TIMELINE else "made-up."
        rest = parts.path[found.end() :]
        tab = self.posts(rest) if _TAB_PATH.fullmatch(rest) else "/"
        page = f"?{parts.query}" if re.fullmatch(r"page=\d+", parts.query) else ""
        return f"/resources/{slug}{new}{tab}{page}"

    def posts(self, text: str) -> str:
        """An anchor or an address with its review or update id invented."""

        def new(m: re.Match[str]) -> str:
            return m[1] + m[2] + self._posts.setdefault(m[3], str(90001 + len(self._posts)))

        return _POST.sub(new, text)


def _invent_tag(tag: str, inv: Invented) -> str:
    if tag.startswith("</") or tag in ("<!DOCTYPE html>", STRIPPED_MARKER):
        return tag
    name = re.match(r"<([\w-]+)", tag)
    if name is None:
        return ""
    attrs = {k.lower(): v[1:-1] for k, v in _ATTR.findall(tag)}
    kept = {}
    # An avatar's class holds the member's id.
    given = re.sub(r"\bavatar-u\d+-", "avatar-u00-", attrs.get("class", "")).split()
    if classes := " ".join(c for c in given if c in KEPT_CLASSES):
        kept["class"] = classes
    if classes.startswith("smilie"):
        kept["alt"] = attrs.get("alt", "")
        if not SMILEY.fullmatch(html.unescape(kept["alt"])):
            kept["alt"] = ":)"
    if "data-time" in attrs:
        day = int(attrs["data-time"]) // DAY_S - MOVED_DAYS
        kept["data-time"] = str(day * DAY_S + DAY_S // 2)
    if attrs.get("id") == "XF" or classes == "u-anchorTarget":
        kept["id"] = inv.posts(attrs.get("id", ""))
    if "href" in attrs:
        kept["href"] = inv.link(attrs["href"])
    if "src" in attrs:
        kept["src"] = NOWHERE
    end = " />" if tag.endswith("/>") else ">"
    return f"<{name[1]}" + "".join(f' {k}="{v}"' for k, v in kept.items()) + end


def invent_page(page: str, inv: Invented) -> str:
    """A stripped page with everything people wrote or named replaced."""
    out = []
    user = False  # inside a link to a user, whose text is the user's name
    for i, token in enumerate(_TOKEN.split(page)):
        if i % 2:
            if token.startswith(("<a ", "</a")):
                user = 'class="username' in token
            out.append(_invent_tag(token, inv))
        elif user and token.strip():
            out.append(inv.name(html.unescape(token.strip()).removeprefix("@")))
        else:
            parts = KEPT_TEXT.split(html.unescape(token))
            parts[::2] = [inv.words(p) for p in parts[::2]]
            out.append(html.escape("".join(parts), quote=False).replace("\xa0", "&nbsp;"))
    return "".join(out)


def invent_api(doc: dict[str, Any], inv: Invented) -> dict[str, Any]:
    """A stripped API answer with everything people wrote or named replaced."""
    out = dict(doc)
    if isinstance(out.get("resources"), list):
        out["resources"] = [invent_api(row, inv) for row in out["resources"]]
    if out.get("resource_id"):
        out["resource_id"] = inv.ids[str(out["resource_id"])]
    if "username" in out:
        out["username"] = inv.name(str(out["username"]))
    if out.get("resource_id") != TIMELINE and "title" in out:
        out["title"] = inv.words(str(out["title"]))
    if not re.fullmatch(VERSION, str(out.get("version_string", "1"))):
        out["version_string"] = "1"
    if out.get("tag_line"):
        out["tag_line"] = inv.words(str(out["tag_line"]))
    if out.get("tags"):
        out["tags"] = ",".join(inv.words(t).lower() for t in str(out["tags"]).split(","))
    for key in ("filename", "packageName"):
        if out.get(key):
            out[key] = inv.package(str(out[key]))
    if isinstance(out.get("hubFiles"), list):
        out["hubFiles"] = [invent_api(f, inv) for f in out["hubFiles"]]
    if isinstance(out.get("dependencies"), dict):
        out["dependencies"] = {
            inv.package(k) if k else k: [invent_api(d, inv) for d in v]
            if isinstance(v, list)
            else v
            for k, v in out["dependencies"].items()
        }
    return out


_PAGE_NAMES = re.compile(
    r'data-username="@?([^"]+)"|itemprop="name" content="([^"]+)"'
    r'|class="username[^"]*"[^>]*>(?:<[^>]*>)*([^<]+)'
    r'|class="p-title-value">(?:[^<]|<(?!/h1>))*?([^<>]+)</h1>'
)


def fetched_names(body: str) -> set[str]:
    """The user names and titles in an answer as the Hub sent it."""
    try:
        doc = json.loads(body)
    except ValueError:
        found = {html.unescape(n) for m in _PAGE_NAMES.findall(body) for n in m}
    else:
        rows = [doc, *(doc.get("resources") or [])]
        found = {str(r.get(k, "")) for r in rows for k in ("username", "title")}
        packages = [*(doc.get("dependencies") or {})]
        packages += [str(f.get("filename", "")) for f in doc.get("hubFiles") or []]
        found |= {p.split(".")[0] for p in packages}
    return {" ".join(n.split()) for n in found}


def _api_words(node: Any, key: str = "") -> Iterable[str]:
    """What people wrote in an API answer, and the package names that are keys in it."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from [str(k)] if key == "dependencies" else []
            yield from _api_words(v, str(k))
    elif isinstance(node, list):
        for v in node:
            yield from _api_words(v)
    elif key in ("username", "title", "tag_line", "tags", "filename", "packageName"):
        yield str(node)


def refuse_real_names(text: str, names: Iterable[str]) -> None:
    """Raise when a fetched name is still in the words of `text`. Markup, field names and the Hub's
    own labels don't count: a resource can be called "Button" or "Free". Timeline's names are
    public; one or two characters name nobody."""
    try:
        words = _api_words(json.loads(text))
    except ValueError:
        words = (KEPT_TEXT.sub(" ", html.unescape(t)) for t in _TOKEN.split(text)[::2])
    said = " ".join(" ".join(words).split())
    for name in sorted(names):
        if len(name) < 3 or name in ("Timeline", "Acid Bubbles", "AcidBubbles"):
            continue
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", said, re.I):
            raise RealNameError(
                f"{name!r}, a name the Hub sent, is still in what would be stored: nothing was "
                "written. If FILLER has that word by chance, change FILLER."
            )


# -------------------------------------------------------------------------------------- recording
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
    index[name] = entry
    print(f"{name}: {entry['status']} {entry['finalUrl']} -> {len(data)} bytes ({what})")


def _index() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((OUT / "index.json").read_text(encoding="utf-8"))
    return loaded


def _save(index: dict[str, Any]) -> None:
    text = json.dumps(index, indent=2, sort_keys=True) + "\n"
    (OUT / "index.json").write_text(text, encoding="utf-8", newline="\n")


def record(real: Mapping[str, str]) -> None:
    """Fetch every exchange and store it with invented words, or store nothing at all. `real` maps
    an invented id in EXCHANGES to the resource to read in its place."""
    read = consent_read_opener()
    names: set[str] = set()
    ids: set[str] = set()
    fetched: dict[str, tuple[str, dict[str, Any]]] = {}
    for name, url in EXCHANGES.items():
        entry: dict[str, Any] = {"url": url, "status": 200, "finalUrl": url}
        text = ""
        if name != GATE:
            got = read(re.sub(r"\d+", lambda m: real.get(m[0], m[0]), url))
            entry |= {"status": got.status, "finalUrl": got.url}
            text = stored(name, got.body, got.status, got.url)[0].decode("utf-8")
            names |= fetched_names(got.body.decode("utf-8"))
            ids |= resource_ids(text, got.url)
        entry["recorded"] = datetime.now(UTC).strftime("%Y-%m-%d")
        fetched[name] = (text, entry)
    fixed = {TIMELINE: TIMELINE, UNKNOWN: UNKNOWN, **{v: k for k, v in real.items()}}
    inv = Invented(invent_ids(ids, fixed))
    bodies: dict[str, bytes] = {}
    for name, (text, entry) in fetched.items():
        final = str(entry["finalUrl"])
        if final.startswith(HUB_API):
            text = json.dumps(invent_api(json.loads(text), inv))
            entry["finalUrl"] = entry["url"]  # the API does not redirect
        else:
            text = invent_page(text, inv)
            entry["finalUrl"] = f"https://{HUB_HOST}{inv.link(final)}"
        refuse_real_names(text, names)
        bodies[name] = text.encode("utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    index: dict[str, Any] = {}
    for name, body in bodies.items():
        _write(name, body, fetched[name][1], index)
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
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    for option, (_, what) in WANTED.items():
        ap.add_argument(f"--{option}", required=True, metavar="ID", help=f"the id of {what}")
    given = vars(ap.parse_args(argv))
    record({invented: given[option] for option, (invented, _) in WANTED.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
