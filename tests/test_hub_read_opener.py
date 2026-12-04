# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-031: the opener `vam_hub_resources` reads the Hub with (D-028's client, D-079's rules).

It shares the install lane's consent cookie jar and its exact-host check, and differs from the
install opener in two deliberate ways: a READ never leaves hub.virtamate.com (no redirect to the
CDN or anywhere else is followed), and an HTML body is the answer, not a refusal. These tests drive
the REAL opener's closure with only the transport faked, as tests/test_hub_install.py does, so the
wiring is proven and not a lookalike.
"""

from __future__ import annotations

import io
import urllib.error
import urllib.request as ur
from http.client import HTTPMessage
from typing import Any

import pytest

from vam_mcp import hub_install
from vam_mcp.hub_install import HUB_HOST, HubAnswer, HubInstallError, consent_read_opener

PAGE = f"https://{HUB_HOST}/resources/94/"


def _handlers(opener: object) -> list[Any]:
    for cell in getattr(opener, "__closure__", None) or ():
        value = cell.cell_contents
        if isinstance(value, ur.OpenerDirector):
            return list(value.handlers)  # type: ignore[attr-defined]
    return []


def _redirects(opener: object) -> Any:
    found = [h for h in _handlers(opener) if isinstance(h, ur.HTTPRedirectHandler)]
    assert found, "the read opener must carry a redirect handler"
    return found[0]


class _Answer:
    """Just enough of an HTTP response for the real closure: body, status and final address."""

    def __init__(self, body: bytes, url: str = PAGE, status: int = 200, chunk: int = 0) -> None:
        self.headers = HTTPMessage()
        self.headers["Content-Type"] = "text/html; charset=utf-8"
        self.status = status
        self._body = body
        self._url = url
        self._at = 0
        #: Bytes one read1 returns at most (0: as many as asked), so a test can trickle.
        self._chunk = chunk
        self.asked: list[int] = []

    def read1(self, n: int = -1) -> bytes:
        self.asked.append(n)
        size = len(self._body) - self._at if n < 0 else n
        if self._chunk:
            size = min(size, self._chunk)
        got = self._body[self._at : self._at + size]
        self._at += len(got)
        return got

    def geturl(self) -> str:
        return self._url

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


@pytest.mark.parametrize(
    "url",
    [
        "http://hub.virtamate.com/resources/94/",
        "https://evil.example.com/resources/94/",
        "https://hub.virtamate.com.evil.example/resources/94/",
        "https://www.hub.virtamate.com/resources/94/",
        "https://hub.virtamate.com:8443/resources/94/",
        "https://user@hub.virtamate.com/resources/94/",
        "https://1424104733.rsc.cdn77.org/data/x.jpg",
    ],
)
def test_an_address_that_is_not_the_hub_itself_is_refused_before_any_request(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_request(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a request was made")

    monkeypatch.setattr(ur.OpenerDirector, "open", no_request)
    with pytest.raises(HubInstallError, match="hub.virtamate.com"):
        consent_read_opener()(url)


@pytest.mark.parametrize(
    "target",
    [
        "https://1424104733.rsc.cdn77.org/data/x",  # the install lane's CDN: not for a read
        "https://evil.example.com/resources/94/",
        "http://hub.virtamate.com/resources/timeline.94/",
        "https://hub.virtamate.com.evil.example/",
    ],
)
def test_a_redirect_off_the_hub_is_refused(target: str) -> None:
    handler = _redirects(consent_read_opener())
    with pytest.raises(HubInstallError, match="hub.virtamate.com"):
        handler.redirect_request(
            ur.Request(PAGE), io.BytesIO(b""), 301, "Moved", HTTPMessage(), target
        )


def test_a_redirect_within_the_hub_is_followed() -> None:
    # Measured 2026-12-03: /resources/94/ answers 301 to /resources/timeline.94/, and an empty tab
    # (/resources/<id>/reviews with no reviews) to the overview. Both must still be readable.
    handler = _redirects(consent_read_opener())
    out = handler.redirect_request(
        ur.Request(PAGE),
        io.BytesIO(b""),
        301,
        "Moved",
        HTTPMessage(),
        "https://hub.virtamate.com/resources/timeline.94/",
    )
    assert out is not None


def test_the_consent_cookie_is_sent_by_default_to_the_hub_only() -> None:
    # D-079: no opt-in. Every vam-mcp user already runs VaM, which is 18+.
    jar = next(h.cookiejar for h in _handlers(consent_read_opener()) if hasattr(h, "cookiejar"))
    to_hub = ur.Request(PAGE)
    jar.add_cookie_header(to_hub)
    assert "vamhubconsent=yes" in (to_hub.get_header("Cookie") or "")
    elsewhere = ur.Request("https://evil.example.com/")
    jar.add_cookie_header(elsewhere)
    assert elsewhere.get_header("Cookie") is None


def test_an_html_page_is_the_answer_with_its_final_address(monkeypatch: pytest.MonkeyPatch) -> None:
    final = "https://hub.virtamate.com/resources/timeline.94/"
    answer = _Answer(b'<html id="XF">page</html>', url=final)
    monkeypatch.setattr(ur.OpenerDirector, "open", lambda *_a, **_k: answer)
    got = consent_read_opener()(PAGE)
    assert got == HubAnswer(body=b'<html id="XF">page</html>', status=200, url=final)


def test_the_read_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_install, "MAX_READ_BYTES", 10)
    answer = _Answer(b"x" * 11)
    monkeypatch.setattr(ur.OpenerDirector, "open", lambda *_a, **_k: answer)
    with pytest.raises(HubInstallError, match="more than 10 bytes"):
        consent_read_opener()(PAGE)
    assert sum(answer.asked) <= 11, "the read asks for at most one byte past the bound"


def test_a_trickling_hub_meets_one_deadline_for_the_whole_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #315 review, minor 1: the 30 s timeout is per socket operation, so a Hub sending a byte at a
    # time could hold a worker thread forever. The whole read has one deadline.
    clock = iter(range(0, 10_000, 7))
    monkeypatch.setattr(hub_install, "_monotonic", lambda: float(next(clock)))
    answer = _Answer(b"x" * 1000, chunk=1)
    monkeypatch.setattr(ur.OpenerDirector, "open", lambda *_a, **_k: answer)
    with pytest.raises(HubInstallError, match="longer than"):
        consent_read_opener()(PAGE)
    assert len(answer.asked) < 20


def test_a_body_in_many_chunks_is_read_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = _Answer(b"<html>" + b"x" * 5000 + b"</html>", chunk=100)
    monkeypatch.setattr(ur.OpenerDirector, "open", lambda *_a, **_k: answer)
    assert consent_read_opener()(PAGE).body == b"<html>" + b"x" * 5000 + b"</html>"


def test_an_http_error_is_a_status_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def not_found(*_a: Any, **_k: Any) -> Any:
        raise urllib.error.HTTPError(PAGE, 404, "Not Found", HTTPMessage(), io.BytesIO(b"oops"))

    monkeypatch.setattr(ur.OpenerDirector, "open", not_found)
    got = consent_read_opener()(PAGE)
    assert (got.status, got.body, got.url) == (404, b"", PAGE)


def test_a_network_failure_is_a_lane_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_a: Any, **_k: Any) -> Any:
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(ur.OpenerDirector, "open", down)
    with pytest.raises(HubInstallError, match="could not reach the Hub"):
        consent_read_opener()(PAGE)


def test_a_refused_redirect_surfaces_as_its_own_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # urllib wraps nothing here: the handler's HubInstallError propagates out of open().
    def redirected(*_a: Any, **_k: Any) -> Any:
        raise HubInstallError("refusing a redirect away from https://hub.virtamate.com")

    monkeypatch.setattr(ur.OpenerDirector, "open", redirected)
    with pytest.raises(HubInstallError, match="refusing a redirect"):
        consent_read_opener()(PAGE)
