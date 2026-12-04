# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A reply's budget counts what the client RECEIVES (#315 review, Important).

server.py sends a result as `json.dumps(...)` with the default `ensure_ascii=True`, so a CJK
character travels as a 6-character `\\uXXXX` escape and an emoji (outside the BMP) as two, 12.
A budget that counts Python characters lets a Chinese description through at six times its cap.
"""

from __future__ import annotations

import json

from vam_mcp.reply_size import char_cost, cut_serialised, serialised_chars

CJK = chr(0x4E2D)  # one CJK ideograph
EMOJI = chr(0x1F600)  # one emoji, outside the BMP


def test_the_size_is_what_server_py_sends() -> None:
    for value in ("abc", CJK * 3, EMOJI, {"t": CJK + EMOJI, "n": [1, 2]}, 'quote " and \\ and \n'):
        assert serialised_chars(value) == len(json.dumps(value))


def test_each_character_costs_its_escape() -> None:
    assert [char_cost(c) for c in ("a", '"', "\n", CJK, EMOJI)] == [1, 2, 2, 6, 12]


def test_a_cut_fits_its_limit_as_sent_and_is_the_longest_that_does() -> None:
    text = ("ab" + CJK + EMOJI) * 50
    for limit in (0, 1, 7, 20, 100, 999):
        cut = cut_serialised(text, limit)
        assert text.startswith(cut)
        assert serialised_chars(cut) - 2 <= limit
        if len(cut) < len(text):
            assert serialised_chars(text[: len(cut) + 1]) - 2 > limit


def test_ascii_is_cut_at_its_length() -> None:
    assert cut_serialised("x" * 50, 20) == "x" * 20
    assert cut_serialised("short", 20) == "short"
