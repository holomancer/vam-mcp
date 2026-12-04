# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The recorded Hub answers are stored STRIPPED (G-031; the repo is public).

A page keeps only what `vam_hub_resources` reads (no sidebar, no chrome), an API answer only the
fields it reads, adult words are masked in what is kept, and the consent wall is a stand-in.
These pin that for every committed fixture, so a re-recording cannot bring a sidebar back.
"""

from __future__ import annotations

import codecs

import pytest

from scripts import record_hub_fixtures as recorder
from tests import hub_recordings as rec
from vam_mcp.hub_install import HUB_API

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


#: Terms the mask must catch (#315 re-review, I2: three got through), ROT13-encoded like the
#: recorder's list so this public source does not spell them out.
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
