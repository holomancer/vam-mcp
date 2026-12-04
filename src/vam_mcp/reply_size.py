# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""How big a reply is AS SENT, for every budget that bounds one (#315 review, Important).

server.py sends a tool result as ``json.dumps(...)`` with the default ``ensure_ascii=True``, so a
character outside ASCII travels as an escape: a CJK ideograph as 6 characters (``\\u4e2d``), an
emoji outside the Basic Multilingual Plane as a surrogate pair, 12. A budget that counts Python
characters lets a Chinese page through at six times its size, and one of emoji at twelve. These
measure the way server.py serialises, so a budget means what the client receives.

Shared by `hub_resources` and `vam_logs`: one measure, never two copies that drift.
"""

from __future__ import annotations

import json
from typing import Any


def serialised_chars(value: Any) -> int:
    """The characters `value` takes once server.py serialises it (quotes included for a str)."""
    return len(json.dumps(value, default=str))


def char_cost(char: str) -> int:
    """What one character costs as sent (1 for plain ASCII, 2 for a quote or newline, 6 for a
    BMP character outside ASCII, 12 for one beyond it)."""
    return len(json.dumps(char)) - 2


def text_cost(text: str) -> int:
    """What a string's characters cost as sent, without its quotes."""
    return len(json.dumps(text)) - 2


def cut_serialised(text: str, limit: int) -> str:
    """The longest prefix of `text` whose characters cost at most `limit` as sent."""
    if text_cost(text) <= limit:
        return text
    spent = 0
    for i, char in enumerate(text):
        spent += char_cost(char)
        if spent > limit:
            return text[:i]
    return text
