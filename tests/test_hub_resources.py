# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam_hub_resources` finds and judges VaM Hub content, replayed from recorded answers.

How the Hub's pages and API behave, and what the reader does about it:

* the overview text is the first `bbWrapper` of `/resources/<id>/`, spoiler bodies included;
* reviews are the `message-body` blocks of `/reviews`, updates the `bbWrapper` posts of `/updates`;
* an empty tab REDIRECTS to the overview, and that is "none", said so, never a silent empty list;
* an unknown id, the age gate, an HTTP error or an unreachable Hub is an ERROR, never "nothing
  there";
* `getResources` honours type and category but IGNORES sort, so downloads/rating sort here;
* the Hub matches the whole search text, so one word works best;
* a paid resource often lists no Hub file: its package name is the `dependencies` key.

Answers are recordings of the live Hub with invented words in them (tests/hub_recordings.py); error
and hostile cases are hand-made or an altered recording.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest

from tests import hub_recordings as rec
from tests.hub_recordings import Failing, Fixed, Replay
from vam_mcp import hub_resources
from vam_mcp.hub_install import HubAnswer
from vam_mcp.hub_resources import HubReadError, read, to_text
from vam_mcp.reply_size import serialised_chars
from vam_mcp.untrusted_text import attach, scan

CONTROL = ["search_control_p1", "search_control_p2"]


def _resources(*names: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in names:
        out.extend(json.loads(rec.text(name))["resources"])
    return out


def _search(opener: Any, **args: Any) -> dict[str, Any]:
    return read({"mode": "search", **args}, opener)


def _control(**args: Any) -> dict[str, Any]:
    return dict(keyword="control", kind="plugin", everywhere=True, **args)


# --- search ------------------------------------------------------------------------------------


def test_downloads_are_sorted_here_over_every_page_the_hub_ignores_sort() -> None:
    replay = Replay(CONTROL)
    out = _search(replay, **_control(sort="downloads", limit=5))
    every = _resources(*CONTROL)
    want = sorted(every, key=lambda r: -int(r["download_count"]))[:5]
    assert [r["resource"] for r in out["items"]] == [r["resource_id"] for r in want]
    assert (out["total"], out["sortedOver"], out["complete"]) == (172, 172, True)
    assert len(replay.asked) == 2, "both Hub pages were read before sorting"


def test_downloads_is_the_default_sort() -> None:
    assert _search(Replay(CONTROL), **_control())["sort"] == "downloads"


def test_rating_sorts_by_average_then_count() -> None:
    out = _search(Replay(CONTROL), **_control(sort="rating", limit=10))
    every = _resources(*CONTROL)
    want = sorted(every, key=lambda r: (-float(r["rating_avg"]), -int(r["rating_count"])))[:10]
    assert [r["resource"] for r in out["items"]] == [r["resource_id"] for r in want]


def test_updated_is_the_hubs_own_order_and_reads_only_the_page_it_needs() -> None:
    replay = Replay(CONTROL)
    out = _search(replay, **_control(sort="updated", limit=20))
    first = _resources("search_control_p1")[:20]
    assert [r["resource"] for r in out["items"]] == [r["resource_id"] for r in first]
    assert len(replay.asked) == 1
    assert "sortedOver" not in out


def test_updated_pages_across_the_hubs_pages() -> None:
    replay = Replay(CONTROL)
    out = _search(replay, **_control(sort="updated", limit=20, offset=90))
    p1, p2 = _resources("search_control_p1"), _resources("search_control_p2")
    want = p1[90:100] + p2[:10]
    assert [r["resource"] for r in out["items"]] == [r["resource_id"] for r in want]
    assert (out["offset"], out["returned"], out["total"]) == (90, 20, 172)


def test_a_sort_over_more_than_the_cap_says_it_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hub_resources, "MAX_SORTED", 100)
    replay = Replay(CONTROL)
    out = _search(replay, **_control())
    assert (out["sortedOver"], out["complete"]) == (100, False)
    assert len(replay.asked) == 1
    assert "100" in out["note"] and "172" in out["note"]


def test_an_offset_past_what_was_sorted_is_refused_not_an_empty_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hub_resources, "MAX_SORTED", 100)
    with pytest.raises(HubReadError) as err:
        _search(Replay(CONTROL), **_control(offset=100))
    assert err.value.category == "bad_request"


def test_a_row_carries_what_ranking_and_installing_need() -> None:
    out = _search(Replay(["search_timeline"]), keyword="timeline", kind="plugin", sort="updated")
    row = next(r for r in out["items"] if r["resource"] == "94")
    hub = next(r for r in _resources("search_timeline") if r["resource_id"] == "94")
    assert row == {
        "resource": "94",
        "title": "Timeline",
        "creator": "Acid Bubbles",
        "kind": "plugin",
        "category": "free",
        "version": hub["version_string"],
        "updated": datetime.fromtimestamp(int(hub["last_update"]), UTC).strftime("%Y-%m-%d"),
        "downloads": int(hub["download_count"]),
        "rating": round(float(hub["rating_avg"]), 2),
        "ratings": int(hub["rating_count"]),
        "tagline": hub["tag_line"],
        "hubFile": True,
        "url": "https://hub.virtamate.com/resources/94/",
    }


def test_paid_is_a_category_and_a_paid_row_has_no_hub_file() -> None:
    replay = Replay(["search_control_paid"])
    out = _search(replay, **_control(category="paid"))
    assert out["items"] and all(r["category"] == "paid" for r in out["items"])
    assert all(r["hubFile"] is False for r in out["items"])


def test_creator_is_the_hubs_user_name() -> None:
    out = _search(Replay(["search_creator"]), kind="plugin", creator="Acid Bubbles")
    assert out["total"] > 0
    assert {r["creator"] for r in out["items"]} == {"Acid Bubbles"}


def test_no_match_is_a_real_empty_answer() -> None:
    out = _search(Replay(["search_nomatch"]), keyword="zzqxqzzqx")
    assert (out["total"], out["items"]) == (0, [])
    assert "hint" not in out


def test_a_phrase_that_matches_nothing_is_told_to_search_one_word() -> None:
    out = _search(Replay(["search_two_words"]), keyword="rim light")
    assert out["total"] == 0
    assert "one word" in out["hint"]


@pytest.mark.parametrize(
    ("opener", "category"),
    [
        (Failing(), "provider_error"),
        (Fixed(status=500), "provider_error"),
        (Fixed(status=429), "rate_limited"),
        (Fixed(data=b"<html>not json</html>"), "provider_error"),
        (Fixed(data=b'{"status": "error", "error": "Unknown action."}'), "provider_error"),
        # An error that still carries a pagination block must not read as "0 results".
        (
            Fixed(data=b'{"status": "error", "pagination": {"total_found": 0}, "resources": []}'),
            "provider_error",
        ),
        (Fixed(data=b'{"status": "success", "resources": []}'), "provider_error"),
    ],
)
def test_a_failed_search_is_an_error_never_nothing_there(opener: Any, category: str) -> None:
    with pytest.raises(HubReadError) as err:
        _search(opener, keyword="control")
    assert err.value.category == category


# --- overview ----------------------------------------------------------------------------------


def test_overview_is_the_creators_description() -> None:
    out = read({"mode": "overview", "resource": "94"}, Replay(["overview_94"]))
    assert out["title"] == "Timeline"
    assert out["url"] == "https://hub.virtamate.com/resources/94/"
    assert "Bring the lamp keeper a cup of tea" in out["text"]
    # The quote block's expand link is page chrome, not the creator's words.
    assert "Click to expand" not in out["text"]
    assert "truncated" not in out


def test_overview_includes_spoiler_bodies() -> None:
    out = read(
        {"mode": "overview", "resource": "58195", "maxChars": 48000},
        Replay(["overview_spoilers"]),
    )
    assert "[Spoiler: What is DMX?]" in out["text"]
    assert "Digital Multiplex" in out["text"]


def test_overview_is_cut_to_max_chars_and_says_so() -> None:
    # maxChars counts the text AS SENT: this page has non-ASCII quotes and dashes.
    out = read({"mode": "overview", "resource": "58195"}, Replay(["overview_spoilers"]))
    assert 11_990 < serialised_chars(out["text"]) - 2 <= 12_000
    assert out["truncated"]["at"] == len(out["text"])
    assert out["truncated"]["length"] > len(out["text"])


def test_an_unknown_resource_is_not_found() -> None:
    with pytest.raises(HubReadError) as err:
        read({"mode": "overview", "resource": "99999999"}, Replay(["overview_unknown"]))
    assert err.value.category == "not_found"


def test_the_age_gate_is_an_error_not_a_page() -> None:
    with pytest.raises(HubReadError) as err:
        read({"mode": "overview", "resource": "94"}, Replay(["overview_gate"]))
    assert err.value.category == "provider_error"
    assert "consent" in str(err.value)


def test_a_redirect_to_another_resource_is_an_error() -> None:
    elsewhere = HubAnswer(rec.body("overview_94"), 200, "https://hub.virtamate.com/resources/x.95/")
    with pytest.raises(HubReadError) as err:
        read(
            {"mode": "overview", "resource": "94"},
            Replay(["overview_94"], {"overview_94": elsewhere}),
        )
    assert err.value.category == "provider_error"


# --- reviews and updates -----------------------------------------------------------------------


def test_reviews_are_each_reviewers_rating_version_date_and_words() -> None:
    out = read({"mode": "reviews", "resource": "94"}, Replay(["reviews_94"]))
    assert (out["page"], out["pages"], len(out["items"])) == (1, 9, 20)
    assert out["items"][0] == {
        "rating": "Positive",
        "author": "UmberWriter",
        "version": "v6.5.1",
        "date": "2026-04-05",
        "text": "Thank you !",
    }


def test_a_page_past_the_last_is_refused_not_substituted() -> None:
    with pytest.raises(HubReadError) as err:
        read({"mode": "reviews", "resource": "94", "page": 99}, Replay(["reviews_94_past_end"]))
    assert err.value.category == "bad_request"
    assert "9" in str(err.value)


def test_no_reviews_is_said_not_left_empty() -> None:
    out = read({"mode": "reviews", "resource": "76301"}, Replay(["reviews_none"]))
    assert (out["items"], out["pages"]) == ([], 0)
    assert "no reviews" in out["note"]


def test_updates_are_the_changelog() -> None:
    out = read({"mode": "updates", "resource": "94"}, Replay(["updates_94"]))
    assert (out["page"], out["pages"], len(out["items"])) == (1, 7, 10)
    first = out["items"][0]
    assert (first["title"], first["date"]) == (
        "Timeline v6.5.0 - Lanterns and spare kettles",
        "2025-07-11",
    )
    assert "Lantern drawer" in first["text"]


def test_updates_page_two_is_asked_for_by_the_hubs_page() -> None:
    replay = Replay(["updates_94_p2"])
    out = read({"mode": "updates", "resource": "94", "page": 2}, replay)
    one = read({"mode": "updates", "resource": "94"}, Replay(["updates_94"]))
    assert (out["page"], out["pages"]) == (2, 7)
    assert {i["title"] for i in out["items"]}.isdisjoint({i["title"] for i in one["items"]})


def test_no_updates_is_said_not_left_empty() -> None:
    out = read({"mode": "updates", "resource": "76301"}, Replay(["updates_none"]))
    assert out["items"] == []
    assert "no updates" in out["note"]


def test_entries_share_max_chars_and_the_cut_is_said() -> None:
    out = read({"mode": "reviews", "resource": "94", "maxChars": 1000}, Replay(["reviews_94"]))
    assert sum(len(i["text"]) for i in out["items"]) <= 1000
    assert out["truncated"]["entries"] > 0


# --- detail ------------------------------------------------------------------------------------


def test_detail_of_a_free_resource() -> None:
    out = read({"mode": "detail", "resource": "94"}, Replay(["detail_94"]))
    assert out["packages"] == ["AcidBubbles.Timeline"]
    assert out["files"] == [
        {"filename": "AcidBubbles.Timeline.291.var", "size": 280677, "license": "CC BY-SA"}
    ]
    assert (out["hubFile"], out["category"], out["kind"]) == (True, "free", "plugin")
    assert (out["dependencyCount"], out["dependencies"]) == (0, [])
    assert out["url"] == "https://hub.virtamate.com/resources/94/"


def test_a_paid_resource_names_its_package_through_its_dependencies() -> None:
    out = read({"mode": "detail", "resource": "82692"}, Replay(["detail_paid"]))
    assert out["packages"] == ["EmberMaker20.PaidDemo"]
    assert (out["files"], out["hubFile"], out["category"]) == ([], False, "paid")
    assert out["dependencyCount"] == 10
    deps = {d["package"]: d for d in out["dependencies"]}
    assert deps["AcidBubbles.Timeline.291"] == {
        "package": "AcidBubbles.Timeline.291",
        "resource": "94",
        "license": "CC BY-SA",
    }
    # A dependency the Hub does not know has no resource to install it from.
    assert deps["NoMaker3.Pack006.latest"]["resource"] is None


def test_a_long_dependency_list_is_cut_and_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_resources, "MAX_DEPENDENCIES", 3)
    out = read({"mode": "detail", "resource": "82692"}, Replay(["detail_paid"]))
    assert (len(out["dependencies"]), out["dependenciesOmitted"]) == (3, 7)


def test_detail_of_an_unknown_resource_is_not_found() -> None:
    with pytest.raises(HubReadError) as err:
        read({"mode": "detail", "resource": "99999999"}, Replay(["detail_unknown"]))
    assert err.value.category == "not_found"


# --- arguments ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"mode": "search", "keyword": "x", "resource": "94"},
        {"mode": "search", "keyword": "x", "page": 2},
        {"mode": "search", "keyword": "x", "maxChars": 2000},
        {"mode": "overview", "resource": "94", "keyword": "x"},
        {"mode": "overview", "resource": "94", "limit": 5},
        {"mode": "detail", "resource": "94", "page": 2},
        {"mode": "detail", "resource": "94", "maxChars": 2000},
        {"mode": "overview"},
        {"mode": "reviews", "resource": "94a"},
    ],
)
def test_an_argument_for_another_mode_or_a_bad_id_is_refused(arguments: dict[str, Any]) -> None:
    opener = Failing()
    with pytest.raises(HubReadError) as err:
        read(arguments, opener)
    assert err.value.category == "bad_request"
    assert opener.asked == [], "refused before any request"


def test_a_search_asks_the_hub_exactly_what_was_recorded() -> None:
    # Replay fails on any address it has no recording for; this pins the mapping of the category,
    # creator, keyword and kind filters.
    replay = Replay(["search_control_paid", "search_creator", "search_timeline"])
    _search(replay, **_control(category="paid"))
    _search(replay, kind="plugin", creator="Acid Bubbles")
    _search(replay, keyword="timeline", kind="plugin")
    assert len(replay.asked) == 3


def test_a_tag_filter_is_sent_as_the_hubs_tags_parameter() -> None:
    hub = Fixed(status=500)
    with pytest.raises(HubReadError):
        _search(hub, keyword="x", tag=" dance ")
    assert "tags=dance" in hub.asked[0].partition("?")[2].split("&")


def test_the_reply_budget_is_48000_characters() -> None:
    assert hub_resources.OUTPUT_BUDGET_CHARS == 48_000
    out = read(
        {"mode": "overview", "resource": "58195", "maxChars": 48000},
        Replay(["overview_spoilers"]),
    )
    assert len(json.dumps(out)) <= 48_000
    out = _search(Replay(CONTROL), **_control(limit=100))
    assert out["items"]
    assert len(json.dumps(out)) <= 48_000


# --- every reply links its Hub page -------------------------------------------------------------
#
# The agent can open the page for what a reply leaves out (images, videos, discussion). The URL is
# COMPOSED here from the resource id, never taken from Hub text.

_PAGE_URL = re.compile(
    r"https://hub\.virtamate\.com/resources/(\d{1,10})/(reviews|updates)?(\?page=(\d+))?"
)


def _assert_links(url: str, rid: str, tab: str = "", page: int = 1) -> None:
    found = _PAGE_URL.fullmatch(url)
    assert found is not None, url
    assert found.group(1) == rid, url
    assert (found.group(2) or "") == tab, url
    assert int(found.group(4) or 1) == page, url


@pytest.mark.parametrize(
    ("names", "args"),
    [
        (CONTROL, _control(limit=100)),
        (CONTROL, _control(sort="updated", limit=100, offset=50)),
        (["search_control_paid"], _control(category="paid")),
        (["search_creator"], {"kind": "plugin", "creator": "Acid Bubbles", "limit": 100}),
        (["search_timeline"], {"keyword": "timeline", "kind": "plugin"}),
    ],
)
def test_every_search_row_links_its_own_page(names: list[str], args: dict[str, Any]) -> None:
    out = _search(Replay(names), **args)
    assert out["items"]
    for row in out["items"]:
        _assert_links(row["url"], row["resource"])


@pytest.mark.parametrize(
    ("args", "names", "tab", "page"),
    [
        ({"mode": "overview", "resource": "94"}, ["overview_94"], "", 1),
        ({"mode": "overview", "resource": "58195"}, ["overview_spoilers"], "", 1),
        ({"mode": "detail", "resource": "94"}, ["detail_94"], "", 1),
        ({"mode": "detail", "resource": "82692"}, ["detail_paid"], "", 1),
        ({"mode": "reviews", "resource": "94"}, ["reviews_94"], "reviews", 1),
        ({"mode": "reviews", "resource": "76301"}, ["reviews_none"], "reviews", 1),
        ({"mode": "updates", "resource": "94"}, ["updates_94"], "updates", 1),
        ({"mode": "updates", "resource": "94", "page": 2}, ["updates_94_p2"], "updates", 2),
        ({"mode": "updates", "resource": "76301"}, ["updates_none"], "updates", 1),
    ],
)
def test_every_mode_links_the_page_it_read(
    args: dict[str, Any], names: list[str], tab: str, page: int
) -> None:
    out = read(args, Replay(names))
    _assert_links(out["url"], args["resource"], tab, page)


def test_the_link_is_never_taken_from_hub_text() -> None:
    # A row whose id is not digits (a hostile or broken answer) gets no link at all.
    hostile = json.loads(rec.text("search_timeline"))
    hostile["resources"][0]["resource_id"] = "94/../../evil.example"
    data = json.dumps(hostile).encode("utf-8")
    out = _search(Fixed(data=data), keyword="timeline", kind="plugin", sort="updated")
    assert out["items"][0]["url"] == ""
    # Nor is the raw id passed on: agents give `resource` to install.
    assert out["items"][0]["resource"] == ""
    assert all("evil" not in row["url"] + row["resource"] for row in out["items"])


# --- the budget is what the client receives ----------------------------------------------------
#
# server.py sends json.dumps with ensure_ascii, so CJK costs 6 characters and an emoji 12. Every
# reply below is built from a recording with its Hub text replaced by CJK and emoji.

WIDE = chr(0x4E2D) + chr(0x6587) + chr(0x1F600)  # 3 characters, 24 as sent
FIELD_CAP = 400  # the longest any short field may be, as sent


def _wide(n: int) -> str:
    return WIDE * n


def _sent(out: Any) -> int:
    return len(json.dumps(out))


def _short_fields(value: Any, path: str = "") -> list[tuple[str, str]]:
    """Every string in a reply except page text, with where it is."""
    if isinstance(value, dict):
        return [p for k, v in value.items() if k != "text" for p in _short_fields(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in _short_fields(v, f"{path}[{i}]")]
    return [(path, value)] if isinstance(value, str) else []


def _assert_capped(out: Any) -> None:
    for path, value in _short_fields(out):
        assert serialised_chars(value) - 2 <= FIELD_CAP, (path, serialised_chars(value))


def _with(name: str, page: str) -> Replay:
    entry = rec.index()[name]
    return Replay([name], {name: HubAnswer(page.encode("utf-8"), 200, entry["finalUrl"])})


@pytest.mark.parametrize("max_chars", [None, 1000, 48_000])
def test_a_cjk_overview_fits_as_sent(max_chars: int | None) -> None:
    page = rec.text("overview_94").replace("Bring the lamp keeper", _wide(30_000))
    page = page.replace("Timeline</h1>", _wide(500) + "</h1>")
    args: dict[str, Any] = {"mode": "overview", "resource": "94"}
    if max_chars:
        args["maxChars"] = max_chars
    out = read(args, _with("overview_94", page))
    assert serialised_chars(out["text"]) - 2 <= (max_chars or 12_000)
    assert _sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS
    assert out["truncated"]["at"] == len(out["text"])
    _assert_capped(out)


def test_cjk_reviews_share_max_chars_as_sent() -> None:
    page = rec.text("reviews_94")
    for words, wide in (("Thank you !", _wide(5_000)), (">UmberWriter<", f">{_wide(500)}<")):
        assert words in page
        page = page.replace(words, wide)
    out = read({"mode": "reviews", "resource": "94"}, _with("reviews_94", page))
    assert sum(serialised_chars(i["text"]) - 2 for i in out["items"]) <= 12_000
    assert out["truncated"]["entries"] > 0
    assert _sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS
    _assert_capped(out)


def test_a_cjk_search_of_100_rows_fits_as_sent_and_says_what_it_dropped() -> None:
    pages = {}
    for name in CONTROL:
        doc = json.loads(rec.text(name))
        for row in doc["resources"]:
            for key in ("title", "tag_line", "username", "version_string", "type", "category"):
                row[key] = _wide(300)
        pages[name] = HubAnswer(json.dumps(doc).encode("utf-8"), 200, rec.index()[name]["finalUrl"])
    out = _search(Replay(CONTROL, pages), **_control(limit=100))
    assert _sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS
    assert out["returned"] == len(out["items"]) < 100
    assert out["truncated"]["rows"] == 100 - out["returned"]
    _assert_capped(out)


def test_a_cjk_detail_with_huge_lists_fits_as_sent() -> None:
    doc = json.loads(rec.text("detail_paid"))
    doc["tags"] = ",".join(_wide(40) + str(i) for i in range(500))
    doc["title"] = doc["tag_line"] = doc["username"] = _wide(400)
    doc["hubFiles"] = [
        {"filename": _wide(100) + f"{i}.var", "file_size": "1", "licenseType": _wide(50)}
        for i in range(300)
    ]
    own = next(iter(doc["dependencies"]))
    doc["dependencies"] = {
        own: [{"filename": _wide(100), "resource_id": "1", "licenseType": _wide(50)}] * 300
    }
    data = json.dumps(doc).encode("utf-8")
    out = read({"mode": "detail", "resource": "82692"}, Fixed(data=data))
    assert _sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS
    assert len(out["tags"]) <= hub_resources.MAX_TAGS
    assert len(out["files"]) <= hub_resources.MAX_FILES
    assert out["filesOmitted"] == 300 - len(out["files"])
    assert out["dependenciesOmitted"] == 300 - len(out["dependencies"])
    _assert_capped(out)


# --- odd Hub answers ---------------------------------------------------------------------------


def test_an_api_error_other_than_not_found_is_a_provider_error() -> None:
    # Measured: an unknown id says "Resource not found."; anything else (throttled, an unknown
    # action, a transient failure) is the Hub failing, not the resource missing.
    data = b'{"status": "error", "error": "Too many requests.", "resource_id": "94"}'
    with pytest.raises(HubReadError) as err:
        read({"mode": "detail", "resource": "94"}, Fixed(data=data))
    assert err.value.category == "provider_error"


def test_a_garbage_date_or_rating_spoils_only_its_own_field() -> None:
    doc = json.loads(rec.text("search_timeline"))
    doc["resources"][0]["last_update"] = "99999999999999999999"
    doc["resources"][0]["rating_avg"] = "nan"
    doc["resources"][1]["rating_avg"] = "inf"
    doc["resources"][2]["last_update"] = "-5"
    data = json.dumps(doc).encode("utf-8")
    out = _search(Fixed(data=data), keyword="timeline", kind="plugin", sort="rating")
    json.dumps(out, allow_nan=False)  # valid JSON: no NaN or Infinity
    rows = {r["resource"]: r for r in out["items"]}
    first = rows[doc["resources"][0]["resource_id"]]
    assert (first["updated"], first["rating"]) == ("", 0.0)
    assert rows[doc["resources"][1]["resource_id"]]["rating"] == 0.0


def test_a_spoiler_title_is_unescaped_once() -> None:
    fragment = (
        '<div class="bbCodeSpoiler"><button type="button" class="bbCodeSpoiler-button button">'
        '<span>Spoiler: <span class="bbCodeSpoiler-button-title">a &amp;lt;b&amp;gt; &amp; '
        'x &lt;y&gt;</span></span></button><div class="bbCodeSpoiler-content">body</div></div>'
    )
    assert "[Spoiler: a &lt;b&gt; & x <y>]" in to_text(fragment)


# --- the budget holds with every bookkeeping key present -----------------------------------------
#
# `truncated`, `returned` and the `*Omitted` counts are written after a reply is fitted, so the fit
# must leave room for them. Many input sizes are tried, so some land right at the budget's edge.


def _as_sent(out: Any) -> int:
    return len(json.dumps(attach(scan(hub_resources.TOOL, out))))


@pytest.mark.parametrize("pad", range(150, 300, 7))
def test_a_trimmed_search_with_its_keys_fits(pad: int) -> None:
    pages = {}
    for name in CONTROL:
        doc = json.loads(rec.text(name))
        for row in doc["resources"]:
            row["title"] = row["tag_line"] = "y" * pad
        pages[name] = HubAnswer(json.dumps(doc).encode("utf-8"), 200, rec.index()[name]["finalUrl"])
    out = _search(Replay(CONTROL, pages), **_control(limit=100))
    assert "truncated" in out
    assert _as_sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS


@pytest.mark.parametrize("pad", range(0, 400, 23))
def test_a_trimmed_overview_with_its_keys_fits(pad: int) -> None:
    page = rec.text("overview_94").replace("Bring the lamp keeper", "z" * (60_000 + pad))
    out = read(
        {"mode": "overview", "resource": "94", "maxChars": 48_000}, _with("overview_94", page)
    )
    assert "truncated" in out
    assert _as_sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS


@pytest.mark.parametrize("pad", range(0, 400, 23))
def test_trimmed_reviews_with_their_keys_fit(pad: int) -> None:
    page = rec.text("reviews_94").replace("Thank you !", "w" * (60_000 + pad))
    args = {"mode": "reviews", "resource": "94", "maxChars": 48_000}
    out = read(args, _with("reviews_94", page))
    assert "truncated" in out
    assert _as_sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS


@pytest.mark.parametrize("pad", range(100, 200, 9))
def test_a_trimmed_detail_with_its_keys_fits(pad: int) -> None:
    doc = json.loads(rec.text("detail_paid"))
    own = next(iter(doc["dependencies"]))
    doc["dependencies"] = {
        own: [
            {"filename": "d" * pad + str(i), "resource_id": "1", "licenseType": "x"}
            for i in range(400)
        ]
    }
    out = read({"mode": "detail", "resource": "82692"}, Fixed(data=json.dumps(doc).encode("utf-8")))
    assert "dependenciesOmitted" in out
    assert _as_sent(out) <= hub_resources.OUTPUT_BUDGET_CHARS


# --- emoji the Hub renders as images -----------------------------------------------------------
#
# XenForo shows an emoji as <img class="smilie smilie--emoji" alt="<the emoji>">, and a classic
# smiley as a sprite <img class="smilie smilie--sprite" alt=":)">. Dropping every tag would lose
# them; the alt text is what the page shows. (Where the Hub itself stored an emoji as "?", as on
# Timeline's first lines, the page and its <meta description> say "?" too: nothing to recover.)

HEADPHONES = chr(0x1F3A7)
SPARKLES = chr(0x2728)
KNOBS = chr(0x1F39B) + chr(0xFE0F)
THUMBS_UP = chr(0x1F44D)


def test_an_overview_keeps_its_emoji() -> None:
    out = read(
        {"mode": "overview", "resource": "58195", "maxChars": 48_000},
        Replay(["overview_spoilers"]),
    )
    for emoji in (HEADPHONES, SPARKLES, KNOBS):
        assert emoji in out["text"], hex(ord(emoji[0]))


def test_a_review_keeps_its_emoji() -> None:
    out = read({"mode": "reviews", "resource": "94"}, Replay(["reviews_94"]))
    assert any(THUMBS_UP in item["text"] for item in out["items"])


def test_a_sprite_smiley_keeps_its_text() -> None:
    out = read({"mode": "updates", "resource": "94", "page": 2}, Replay(["updates_94_p2"]))
    assert any(":)" in item["text"] for item in out["items"])


def test_an_emoji_image_becomes_its_alt_text_decoded_once() -> None:
    fragment = (
        'Nice <img class="smilie smilie--emoji" loading="lazy" alt="&#x1F44D;" '
        'title="Thumbs up    :thumbsup:" src="https://example.invalid/1f44d.png" /> work, '
        '<img class="smilie smilie--sprite smilie--sprite1" alt="&lt;3" src="x.png" /> and '
        '<img src="photo.png" alt="a photo" />'
    )
    text = to_text(fragment)
    assert THUMBS_UP in text and "<3" in text
    assert "a photo" not in text, "only smilies become text, not every image"
