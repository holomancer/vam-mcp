# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Replay the recorded Hub answers (`tests/fixtures/hub_read/`) with no network.

`scripts/record_hub_fixtures.py` records them read-only through the production read opener. What
people wrote is invented: names, titles, tag lines, tags, descriptions, reviews and release notes.
So are the ids of reviews, updates and every resource but Timeline, and the day of every review and
update. Timeline itself (a public plugin) is real, and so are the Hub's markup, counts, sizes,
ratings, versions, categories and licences, and the dates in the API's answers.

A `Replay` answers a request only with the recording made for that exact address (its query
parameters in any order), and fails the test on any other, so a test also proves what the code
asked the Hub for.
"""

from __future__ import annotations

import gzip
import json
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vam_mcp.hub_install import HubAnswer, HubInstallError

FIXTURES = Path(__file__).parent / "fixtures" / "hub_read"


def index() -> dict[str, dict[str, Any]]:
    loaded: dict[str, dict[str, Any]] = json.loads(
        (FIXTURES / "index.json").read_text(encoding="utf-8")
    )
    return loaded


def body(name: str) -> bytes:
    return gzip.decompress((FIXTURES / f"{name}.gz").read_bytes())


def text(name: str) -> str:
    return body(name).decode("utf-8")


def answer(name: str) -> HubAnswer:
    entry = index()[name]
    return HubAnswer(body=body(name), status=int(entry["status"]), url=str(entry["finalUrl"]))


def key(url: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    parts = urllib.parse.urlsplit(url)
    query = tuple(sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)))
    return f"{parts.scheme}://{parts.netloc}{parts.path}", query


@dataclass
class Replay:
    """An opener serving the named recordings; `asked` lists every address requested."""

    names: list[str]
    overrides: dict[str, HubAnswer] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)

    def __call__(self, url: str) -> HubAnswer:
        self.asked.append(url)
        for name in self.names:
            if key(index()[name]["url"]) == key(url):
                return self.overrides.get(name) or answer(name)
        raise AssertionError(f"no recording for {url!r} among {self.names}")


@dataclass
class Failing:
    """An opener whose every read fails the way the real one does when the Hub is unreachable."""

    asked: list[str] = field(default_factory=list)

    def __call__(self, url: str) -> HubAnswer:
        self.asked.append(url)
        raise HubInstallError("could not reach the Hub (URLError)")


@dataclass
class Fixed:
    """An opener answering every address with one answer (a status, a body, a landing address)."""

    status: int = 200
    data: bytes = b""
    landed: str = ""
    asked: list[str] = field(default_factory=list)

    def __call__(self, url: str) -> HubAnswer:
        self.asked.append(url)
        return HubAnswer(body=self.data, status=self.status, url=self.landed or url)
