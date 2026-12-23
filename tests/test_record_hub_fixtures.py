# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The recorded Hub answers are stored STRIPPED and with INVENTED words, because the repo is public.

A page keeps only what `vam_hub_resources` reads (no sidebar, no chrome), an API answer only the
fields it reads, and the consent wall is a stand-in. What people wrote, their names and the resource
ids are replaced, adult words are masked, and a recording that still holds a real name is refused.
These pin that for every committed fixture, so a new recording cannot bring any of it back.
"""

from __future__ import annotations

import codecs
import gzip
import html
import json
import re
from pathlib import Path
from typing import Any

import pytest

from scripts import record_hub_fixtures as recorder
from tests import hub_recordings as rec
from vam_mcp.hub_install import HUB_API, HubAnswer
from vam_mcp.hub_resources import read

NAMES = sorted(rec.index())


def test_every_exchange_is_recorded() -> None:
    assert set(NAMES) == set(recorder.EXCHANGES)


@pytest.mark.parametrize("name", NAMES)
def test_no_adult_word_is_stored(name: str) -> None:
    text = rec.body(name).decode("utf-8")
    assert recorder.ADULT_WORDS.findall(text) == []


@pytest.mark.parametrize("name", NAMES)
def test_a_page_keeps_only_what_the_reader_reads(name: str) -> None:
    entry = rec.index()[name]
    text = rec.body(name).decode("utf-8")
    if entry["finalUrl"].startswith(HUB_API) or not text or name == recorder.GATE:
        return
    assert recorder.STRIPPED_MARKER in text
    # `resource-simple` is the sidebar's resource list ("contentRow" alone can be a link preview
    # inside the creator's own description, which is kept).
    for chrome in ("p-body-sidebar", "resource-simple", "<script", "p-nav", "<footer"):
        assert chrome not in text, chrome


@pytest.mark.parametrize("name", NAMES)
def test_stripping_again_changes_nothing(name: str) -> None:
    entry = rec.index()[name]
    body = rec.body(name)
    again, _what = recorder.stored(name, body, int(entry["status"]), entry["finalUrl"])
    assert again == body


def test_the_gate_is_a_stand_in_and_not_a_xenforo_page() -> None:
    body = rec.body(recorder.GATE)
    assert body == recorder.GATE_STAND_IN
    assert b'id="XF"' not in body


def test_masking_keeps_lookalike_words() -> None:
    assert recorder.mask("frequency analysis, cumulative, Sussex") == (
        "frequency analysis, cumulative, Sussex"
    )
    sample = codecs.decode("Pbagebyyrq OW naq n qvyqb", "rot13")
    assert recorder.mask(sample) == "Controlled *** and a ***"


#: Terms the mask must catch, ROT13-encoded like the recorder's list so this public source does not
#: spell them out.
MUST_MASK = codecs.decode(
    (
        "obaqntr frys-obaqntr OQFZ guehfg guehfgvat ohgg ohggf ohggbpxf nff nffrf nahf obbgl "
        "oernfg oernfgf avccyr pyvg pyvgbevf ynovn ihyin grfgvpyrf fpebghz onyyf pbpx qvpx cravf "
        "intvan chffl obbo obbof gvgf gvggl gvggvrf ubeal fyhg juber ovgpu zvys vaprfg encr encrq "
        "ybyv fubgn uragnv nurtnb pernzcvr tnatonat guerrfbzr betl betvrf znfgheongr znfgheongvba "
        "unaqwbo sbbgwbo evzzvat fdhveg fdhvegvat rwnphyngr rwnphyngvba frzra fcrez phz wvmm "
        "qrrcguebng beny zvffvbanel qbttl qbttlfglyr pbjtvey fcvgebnfg fgencba fgenc-ba xvax "
        "xvaxl afsj kkk cbea ahqr anxrq gbcyrff haqerff haqerffvat fgevcgrnfr fgevccre frqhpr "
        "frqhpgvba yhfg yrjq frk frkl shgn lvss rppuv ohxxnxr crttvat fhozvffvir fynir fcnaxvat "
        "oerrq oerrqvat vzcertangr certanag ynpgngvba phpx age iblrhe cvff cvffvat rarzn ohggubyr "
        "nffubyr nefr pebgpu tebva travgnyf uhzc uhzcvat rebgvp srgvfu betnfz qvyqb ivoengbe "
        "oybjwbo ow "
        " R-Fgvz rfgvz r-fgvzf"
    ),
    "rot13",
)
#: Ordinary VaM and English words that look close and must stay (encoded the same way).
MUST_KEEP = codecs.decode(
    (
        "nanylfvf nanylmr snpvny rkcerffvba svatref cbfvat yngrk yvatrevr ohggba ohggbaf nffrgf "
        "pynff cnff onff znffvir rzonffl Fhffrk pynffvp guehfgref NhgbGuehfgre onyyrg onyybba "
        "pbpxcvg qvpxraf Fphagubecr ohzcre gvgyr "
        " rfgvzngr rfgvzngvba rfgvzngrq"
    ),
    "rot13",
)


def test_the_mask_catches_adult_terms() -> None:
    for word in MUST_MASK.split():
        masked = recorder.mask(word)
        assert recorder.MASK in masked and recorder.ADULT_WORDS.search(masked) is None, word


def test_the_mask_keeps_ordinary_words() -> None:
    for word in MUST_KEEP.split():
        assert recorder.mask(word) == word, word


# --- a new recording ---------------------------------------------------------------------------

REAL = {"58195": "51", "76301": "777", "82692": "888"}

#: One review page, one overview and two API answers as the Hub might send them, on made-up people.
REVIEWS = """<html id="XF"><body>
<h1 class="p-title-value"><span class="label" dir="auto">Plugins + Scripts</span>Timeline</h1>
<span class="u-anchorTarget" id="resource-review-4321"></span>
<header class="message-user" itemid="https://hub.virtamate.com/members/zorblax.55/">
<meta itemprop="name" content="Zorblax" />
<a href="/members/zorblax.55/" class="avatar" data-user-id="55" title="Zorblax">
<img src="https://cdn.example/avatars/55.jpg" alt="Zorblax" /></a></header>
<span class="review-rating-text">Positive</span>
<div class="message-attribution-user">
<a href="/members/zorblax.55/" class="username " data-user-id="55">Zorblax</a></div>
<div class="resource-review-version"> Version: v6.5.1 </div>
<time class="u-dt" datetime="2026-05-12T15:26:38-0400" data-time="1778613998"
 title="May 12, 2026 at 3:26 PM">May 12, 2026</time>
<div class="message-body">I made my own scene with Quibblewick&#039;s guide
<img class="smilie smilie--sprite" alt=":)" src="https://cdn.example/s.gif" /> see
<a href="https://hub.virtamate.com/resources/my-own-scene.777/">my own scene.777</a></div>
<ul><li class="pageNav-page "><a href="/resources/timeline.94/reviews?page=2">2</a></li></ul>
<div class="p-body-sidebar"><a class="username">Sidebarbara</a></div></body></html>"""

OVERVIEW = """<html id="XF"><body><h1 class="p-title-value">Glimmerdeck Pro</h1>
<div class="bbWrapper"><b>My secret recipe</b><div class="bbCodeSpoiler">
<button type="button" class="bbCodeSpoiler-button button" title="Click"><span>Spoiler:
<span class="bbCodeSpoiler-button-title">Who made it</span></span></button>
<div class="bbCodeSpoiler-content">Quibblewick did</div></div>
Version: by-Mumblecrust or Version: 1.0-by-Mumblecrust &Mumblecrust;
<span class="label message-mumblecrust js-mumblecrust" data-xf-init="mumblecrust">
&#77;umblecrust</span>
<img class="smilie smilie--mumblecrust" alt=":mumblecrust:" title="mumblecrust" />
</div></body></html>"""


def _row(rid: str, title: str, user: str, version: str = "v2") -> dict[str, Any]:
    return {
        "resource_id": rid,
        "title": title,
        "username": user,
        "tag_line": f"{user} presents {title}",
        "download_count": "1234",
        "rating_avg": "4.5",
        "version_string": version,
        "category": "Free",
    }


DETAIL = {
    **_row("888", "Fizzbuckle", "Zorblax"),
    "tags": "fizz,buckle",
    "hubFiles": [{"filename": "Zorblax.Fizzbuckle.3.var", "file_size": "9"}],
    "dependencies": {
        "Zorblax.Fizzbuckle": [
            {"filename": "AcidBubbles.Timeline.291", "packageName": "", "resource_id": "94"},
            {"filename": "Quibblewick.Hat.latest", "packageName": "", "resource_id": None},
            {"filename": "Quibblewick.Hat.1 by Mumblecrust.var", "resource_id": None},
            {"filename": "AcidBubbles.Timeline.283 by Mumblecrust.var", "resource_id": "94"},
        ]
    },
}
SEARCH = {
    "status": "success",
    "pagination": {"total_found": 3},
    "resources": [
        _row("777", "My own scene", "Quibblewick"),
        _row("94", "Timeline", "Acid Bubbles"),
        _row("5", "Fizzbuckle Two", "Zorblax", version="v2 by Mumblecrust"),
        # Titles that are also a field's value, markup or one of the Hub's own labels.
        _row("6001", "Free", "Zorblax"),
        _row("6002", "Button", "Zorblax"),
        _row("6003", "Positive", "Zorblax"),
    ],
}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, HubAnswer]:
    """A stubbed Hub: real address -> answer. The recorder writes to a temporary folder."""
    pages = recorder.PAGES
    detail = recorder.api(action="getResourceDetail", resource_id="888")
    search = recorder.search(1, search="x")
    answers = {
        f"{pages}/94/reviews": HubAnswer(REVIEWS.encode(), 200, f"{pages}/timeline.94/reviews"),
        f"{pages}/51/": HubAnswer(OVERVIEW.encode(), 200, f"{pages}/glimmerdeck-pro.51/"),
        detail: HubAnswer(json.dumps(DETAIL).encode(), 200, detail),
        search: HubAnswer(json.dumps(SEARCH).encode(), 200, search),
    }
    exchanges = {
        "overview": f"{pages}/58195/",
        "reviews": f"{pages}/94/reviews",
        "detail": recorder.api(action="getResourceDetail", resource_id="82692"),
        "search": search,
    }
    monkeypatch.setattr(recorder, "EXCHANGES", exchanges)
    monkeypatch.setattr(recorder, "OUT", tmp_path / "out")
    monkeypatch.setattr(recorder, "consent_read_opener", lambda: answers.__getitem__)
    return answers


def _written(tmp_path: Path) -> dict[str, str]:
    out = tmp_path / "out"
    texts = {p.stem: gzip.decompress(p.read_bytes()).decode() for p in out.glob("*.gz")}
    return texts | {"index": (out / "index.json").read_text(encoding="utf-8")}


def test_a_recording_keeps_no_name_no_prose_and_no_real_id(
    hub: dict[str, HubAnswer], tmp_path: Path
) -> None:
    recorder.record(REAL)
    written = _written(tmp_path)
    assert set(written) == {"reviews", "overview", "detail", "search", "index"}
    for name, text in written.items():
        for real in (
            "zorblax", "quibblewick", "fizz", "glimmerdeck", "secret", "recipe", "own scene",
            "own-scene", "who made", "sidebarbara", "presents", "/members/", "cdn.example",
            "mumblecrust",
        ):  # fmt: skip
            assert real not in html.unescape(text).lower(), (name, real)
        assert not re.search(r"\.(51|777|888)\b|resource_id\W+(51|777|888|5)\b|4321", text), name


def test_a_recording_keeps_what_the_reader_reads(hub: dict[str, HubAnswer], tmp_path: Path) -> None:
    recorder.record(REAL)
    written = _written(tmp_path)
    index = json.loads(written["index"])

    def replay(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        entry = index[name]
        answer = HubAnswer(written[name].encode(), entry["status"], entry["finalUrl"])
        return read(arguments, lambda _url: answer)

    reviews = replay("reviews", {"mode": "reviews", "resource": "94"})
    assert reviews["pages"] == 2
    (review,) = reviews["items"]
    # The day is moved (see the next test).
    assert (review["rating"], review["version"], review["date"]) == (
        "Positive",
        "v6.5.1",
        "2026-04-05",
    )
    assert ":)" in review["text"]
    overview = replay("overview", {"mode": "overview", "resource": "58195"})
    assert "[Spoiler: " in overview["text"]
    assert index["overview"]["url"] == f"{recorder.PAGES}/58195/"

    detail, search = json.loads(written["detail"]), json.loads(written["search"])["resources"]
    assert detail["resource_id"] == "82692" and detail["download_count"] == "1234"
    (own,) = detail["dependencies"]
    assert detail["hubFiles"][0]["filename"] == f"{own}.3.var"
    timeline, other, odd, _ = detail["dependencies"][own]
    assert (timeline["filename"], timeline["resource_id"]) == ("AcidBubbles.Timeline.291", "94")
    assert other["filename"].endswith(".latest") and other["resource_id"] is None
    assert odd["filename"] == other["filename"].replace("latest", "1.var")
    # The same person and the same resource are the same everywhere.
    assert search[2]["username"] == detail["username"] == review["author"] == own.split(".")[0]
    assert search[0]["resource_id"] == "76301"
    assert (search[1]["title"], search[1]["username"]) == ("Timeline", "Acid Bubbles")
    assert [r["version_string"] for r in search[1:3]] == ["v2", "1"]


def test_a_time_on_a_page_is_moved_so_that_no_post_can_be_looked_up(
    hub: dict[str, HubAnswer], tmp_path: Path
) -> None:
    recorder.record(REAL)
    page = _written(tmp_path)["reviews"]
    # 2026-05-12T19:26:38Z becomes noon, 37 days earlier.
    assert re.findall(r'data-time="(\d+)"', page) == ["1775390400"]
    for real in ("2026-05-12", "May 12", "3:26", "1778613998"):
        assert real not in page


def test_a_recording_that_still_holds_a_fetched_name_writes_nothing(
    hub: dict[str, HubAnswer], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder.Invented, "name", lambda self, real: real)
    with pytest.raises(recorder.RealNameError, match="Zorblax"):
        recorder.record(REAL)
    assert not (tmp_path / "out").exists()


def test_invented_ids_keep_their_length_and_order() -> None:
    real = {"7", "94", "120", "121", "990", "30000", "888"}
    ids = recorder.invent_ids(real, {"94": "94", "888": "501"})
    assert ids["94"] == "94" and ids["888"] == "501"
    assert len(set(ids.values())) == len(real)
    assert all(len(new) == len(old) for old, new in ids.items())
    assert all(new != old for old, new in ids.items() if old != "94")
    assert int(ids["120"]) < int(ids["121"]) < int(ids["990"])


def test_the_command_needs_the_real_ids_of_the_resources_it_records(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        recorder.main([])
    said = capsys.readouterr().err
    assert "--paid" in said and "--guide" in said and "--quiet" in said


@pytest.mark.parametrize("name", NAMES)
def test_a_stored_page_links_only_to_timeline_or_nowhere(name: str) -> None:
    entry = rec.index()[name]
    if entry["finalUrl"].startswith(HUB_API):
        return
    text = rec.body(name).decode("utf-8")
    allowed = re.compile(r"https://example\.invalid/.*|/resources/(timeline\.94|made-up\.\d+)/.*")
    for link in re.findall(r'\b(?:href|src)="([^"]*)"', text):
        assert allowed.fullmatch(link), link
    assert not re.search(r"\bdata-(?:user|url|src|lb|unfurl)", text)


@pytest.mark.parametrize("name", NAMES)
def test_a_stored_page_has_only_the_attributes_the_reader_needs(name: str) -> None:
    if name == recorder.GATE or rec.index()[name]["finalUrl"].startswith(HUB_API):
        return
    text = rec.body(name).decode("utf-8")
    attributes = {a for tag in re.findall(r"<[^>]+>", text) for a in re.findall(r'([\w-]+)="', tag)}
    assert attributes <= {"class", "alt", "href", "src", "id", "data-time"}
    assert all(int(t) % 86_400 == 43_200 for t in re.findall(r'data-time="(\d+)"', text))
