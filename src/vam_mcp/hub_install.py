# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The Hub install LANE -- the production caller `install_guard` never had (P2-07).

`install_guard.py` has been pure policy since P1-23, and its own task note recorded the consequence:
"install_guard.py has NO production caller", which is how a guard that refused EVERY real Hub
install went unnoticed. This module is that caller. It queries the Hub API, fetches the bytes,
routes the result through :func:`~vam_mcp.install_guard.authorize_install`, and only then puts a
``.var`` where VaM can see it.

THE MECHANICS ARE PORTED FROM THE SIBLING, WHICH VALIDATED THEM END TO END:

* **`vamhubconsent` must be a COOKIE IN A SESSION, not a header.** The sibling measured a bare
  ``Cookie:`` header being DROPPED -- ``urllib`` re-sends explicit headers on a redirect but the Hub
  bounces the download through one, and the consent gate then rejects it. A cookie JAR survives the
  redirect because the cookie is re-derived per request from the jar, which is why this module
  builds an opener around :class:`http.cookiejar.CookieJar` rather than passing a header.
* **Size is verified against the API's own `file_size`**, which is the only provenance the Hub
  publishes (`docs/evidence/hub-api-fields-2026-07-28.json`: no hash field of any kind). D-021 ruled
  that this is a TRUNCATION check, not tamper-detection, and `install_guard` says so in its own
  docstring.
* **The download follows the Hub's redirect to whatever CDN it names** (ruling, 2026-07-30). The
  Hub 303s EVERY package to `rsc.cdn77.org`; refusing that blocked the entire lane. Each hop must
  still be HTTPS, and the payload must be the declared size AND a real package. When the API
  itself declares an address on that exact CDN host (G-080: some older files), it is the first hop.

ONE THING ADOPTED FROM **VPM**, the ecosystem's own package manager (github.com/gicstin/VPM,
`Services/PackageDownloader.cs`), which follows the same redirect with `AllowAutoRedirect = true`
and no host check at all: it validates the download STRUCTURALLY -- a readable zip containing
`meta.json` -- where we validated only SIZE. Each check alone has a gap; together a substituted
payload must be both a real `.var` and the exact declared length. We now do both, plus VPM's
content-type check that catches an HTML error page served with HTTP 200.

TWO THINGS THIS MODULE DOES THAT THE SIBLING'S RECIPE DOES NOT:

* **The bytes go through the guard BEFORE they reach `AddonPackages`.** Downloading to the live
  content directory and checking afterwards would mean a refused install had already been installed.
* **The final write is ATOMIC** (temp file in the same directory, then ``os.replace``). A partial
  download must never appear at a ``.var`` path, because VaM scans that directory on a timer and a
  truncated archive is exactly the "package is installed but broken" state that is hardest to
  diagnose.

WHAT THIS MODULE DOES NOT DO: refresh VaM's package index. That is the bridge's `refresh_packages`
op, called ONCE after the write -- the "single batched refresh" the acceptance asks for. Keeping the
network out of the game process is deliberate: a stalled HTTP fetch inside Unity's main thread would
freeze the whole application.
"""

from __future__ import annotations

import contextlib
import dataclasses
import email.message
import errno
import http.client
import io
import json
import lzma
import os
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from typing import Any

from vam_mcp import USER_AGENT
from vam_mcp.content_index import MAX_META_BYTES
from vam_mcp.install_guard import (
    InstallDecision,
    InstallDenial,
    InstallLedger,
    InstallRequest,
    ScanHook,
    authorize_install,
)
from vam_mcp.paths import (
    _RESERVED_DOS_NAMES,
    PathScopeError,
    _reject_dangerous_form,
    is_link,
    looks_absolute,
)
from vam_mcp.private_files import PrivateFiles

#: The Hub's package-metadata endpoint. HTTPS only, and asserted -- see `_check_https`.
HUB_API = "https://hub.virtamate.com/citizenx/api.php"

#: The host whose downloads the consent cookie applies to.
HUB_HOST = "hub.virtamate.com"

#: The Hub's file CDN: where EVERY Hub download redirects (D-028; measured 2026-07-30, and again
#: 2026-12-02), and, for some older files, the address the Hub API itself declares (G-080). It is
#: trusted as a FIRST hop only for an address the API's own answer named (:class:`DeclaredUrl`),
#: and only by EXACT host: never a suffix, a subdomain, a port or a user name.
HUB_CDN_HOST = "1424104733.rsc.cdn77.org"


class DeclaredUrl(str):
    """A download address taken from the Hub API's own answer (`query_package`,
    `query_resource`). The API is fetched over TLS from hub.virtamate.com, so an address it names
    is attributable to the Hub exactly as a redirect target is (D-028). Any other string -- an
    agent's argument, a concatenation -- is a plain `str` and gets the Hub-host check."""


#: Refuse a download larger than this. NOT a security control -- a hostile server could stream
#: forever, and this is what stops that becoming an unbounded write to the user's disk. VaM packages
#: run to a few hundred MB; 2 GiB is far above any real one while still being a bound.
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024

#: An opener returns (bytes, http_status) for a URL. Injectable so every path here is testable
#: WITHOUT the network -- the alternative is a lane whose only test is a live download.
Opener = Callable[[str], tuple[bytes, int]]
#: An opener that also returns the answer's headers (the attached-file name is in
#: `Content-Disposition`). The real one is :func:`consent_file_opener`.
FileOpener = Callable[[str], tuple[bytes, int, Mapping[str, str]]]


class HubInstallError(RuntimeError):
    """A lane failure that is not a policy denial (network, malformed response, bad path)."""


class HubPageError(HubInstallError):
    """The Hub answered a file request with a web page (a login, "removed", or paid page)."""


class InstallClashError(HubInstallError):
    """A DIFFERENT file is already at the target; nothing was changed."""


@dataclass(frozen=True)
class HubPackage:
    """What `findPackages` declares about one package. Field names are the API's own."""

    key: str
    filename: str
    file_size: int
    download_url: str
    package_id: str = ""
    resource_id: str = ""
    #: G-079: set by :func:`query_package` alone. `findPackages` declares the package's CURRENT
    #: file size whatever version was asked, so for an exact older version `file_size` is another
    #: file's. `getResourceDetail` lists only the current file, whose size is its own: False there.
    size_is_current_files: bool = False


@dataclass(frozen=True)
class InstallOutcome:
    """What the lane did. ``decision`` is always present -- refused installs carry their denial."""

    package: HubPackage
    decision: InstallDecision
    installed: bool
    path: str = ""
    downloaded_bytes: int = 0
    note: str = ""
    #: The same file was already in place, byte for byte: nothing was written (never overwrite).
    already_installed: bool = False
    #: replace:true moved a DIFFERENT old file here (refusal audit phase 5b, #32); "" otherwise.
    moved_aside: str = ""


def _is_absent(value: object) -> bool:
    """Is this field the Hub's way of saying "I have no such package"?

    The API answers an unknown name with the literal STRING "null" in every field rather than
    omitting them, so a plain truthiness test reads it as present.
    """
    return value is None or str(value).strip().lower() in ("", "null")


def require_https_host(url: str, hosts: Sequence[str], *, fail: Callable[[str], Exception]) -> None:
    """Refuse anything that is not HTTPS to one of ``hosts`` (or a subdomain of one).

    SHARED, because there are now two download channels -- the Hub (D-021/D-022) and the plugin
    DLL's GitHub release (D-025/P4-12) -- and in both of them TLS to a known host IS the whole
    authenticity story when no hash is available. Two copies of that check is how one of them
    quietly stops matching the other; the host list is the only thing that legitimately differs.

    ``fail`` builds the caller's own exception type, so each channel keeps reporting its own errors.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise fail(f"refusing a non-HTTPS download url: {url!r}")
    hostname = parts.hostname or ""
    if not any(hostname == host or hostname.endswith("." + host) for host in hosts):
        raise fail(f"refusing a download url outside {', '.join(hosts)}: {url!r}")


def _check_https(url: str) -> None:
    """Refuse anything that is not HTTPS to the Hub's own host.

    THE INITIAL URL ONLY. TLS to hub.virtamate.com is what makes the Hub's answer -- including the
    CDN it names in a redirect -- attributable to the Hub at all, so a plain-HTTP or off-host URL
    here would remove the root of the whole chain.

    IT IS NOT APPLIED TO REDIRECTS ANY MORE, and saying so matters: this docstring claimed it was,
    which was true between the review that added `_ValidatingRedirects` and the 2026-07-30 ruling
    that the Hub may redirect to a CDN of its choosing. Hops are now scheme-checked by
    :func:`_check_redirect_target`.

    ONE EXCEPTION, G-080: an address the Hub API's own answer declared (:class:`DeclaredUrl`) may
    be HTTPS to :data:`HUB_CDN_HOST` exactly. The root of the chain is then the API's answer,
    fetched over TLS from hub.virtamate.com: the same "named by the Hub over authenticated TLS"
    D-028 relies on for a redirect, at the one host those redirects already end on.
    """
    if isinstance(url, DeclaredUrl) and _is_the_hub_cdn(url):
        return
    require_https_host(url, (HUB_HOST,), fail=HubInstallError)


def is_exact_https_host(url: str, host: str) -> bool:
    """Is `url` plain HTTPS to `host` itself: never a suffix, a subdomain, a port or a user name?

    SHARED by the install lane's CDN exception (G-080) and every Hub read (G-031, D-079), so the
    two exact-host checks cannot drift apart.
    """
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname == host
        and port is None
        and parts.username is None
        and parts.password is None
    )


def _is_the_hub_cdn(url: str) -> bool:
    """Is `url` plain HTTPS to :data:`HUB_CDN_HOST` itself (no port, no user name)?"""
    return is_exact_https_host(url, HUB_CDN_HOST)


def _check_redirect_target(url: str) -> None:
    """Every redirect hop must be HTTPS. The HOST is deliberately NOT restricted.

    D-021 AMENDED (user ruling, 2026-07-30) after the first real download in this lane's life was
    refused by our own guard. MEASURED: the Hub 303-redirects EVERY package download to a CDN
    (`1424104733.rsc.cdn77.org`) -- a 2 KB upload from this week and a long-established plugin
    alike, `docs/evidence/p2-07-cdn-redirect-2026-07-30.json`. Pinning that host would break the
    lane the moment the Hub rotates CDNs, which is a thing it manages and we do not.

    THE TRUST CHAIN IS INTACT RATHER THAN ABANDONED: the redirect target is NAMED BY
    hub.virtamate.com OVER AUTHENTICATED TLS. That is the same chain a browser download uses, and
    the same one VPM -- the ecosystem's own package manager -- relies on: its `PackageDownloader`
    sets `AllowAutoRedirect = true` and performs NO host check of any kind
    (github.com/gicstin/VPM, `Services/PackageDownloader.cs`).

    WHAT STILL HOLDS, and why this is not a hole:
      * the INITIAL url must be HTTPS to the Hub itself (`_check_https`);
      * every hop must be HTTPS, so the bytes are never fetched in the clear;
      * the payload must match the API's DECLARED SIZE (`install_guard`);
      * and it must actually BE a VaM package (:func:`verify_var_payload`).
    The residual, stated rather than buried: a compromised Hub could redirect anywhere, and with no
    published hash the size and structure checks are what remain.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        # The address is not echoed: it is chosen by the server, so it is untrusted text.
        raise HubInstallError("refusing a redirect to an address that is not HTTPS")


def verify_var_payload(data: bytes) -> None:
    """Refuse anything that is not a readable ZIP containing ``meta.json``.

    ADOPTED FROM VPM, which validates STRUCTURE where we validated SIZE -- it opens the download and
    requires a `meta.json` entry. Each check alone has a gap: size passes on any blob of the right
    length, structure passes on any valid package. TOGETHER a substituted payload has to be both a
    real `.var` AND the exact declared length, which is meaningfully harder than either.

    This matters more since the redirect ruling: it is the one integrity check that does not depend
    on WHERE the bytes came from.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = {name.lower() for name in zf.namelist()}
    except (zipfile.BadZipFile, OSError) as exc:
        raise HubInstallError(f"the download is not a readable .var archive: {exc}") from exc
    if "meta.json" not in names:
        raise HubInstallError("the download is a ZIP but has no meta.json -- not a VaM package")


def _require_package_meta(data: bytes, filename: str) -> None:
    """A ``.var``'s ``meta.json`` names its creator and package; a ``.vac`` scene bundle renamed
    ``.var`` has a ``meta.json`` too (its dependencies) but no names, and must not be installed as
    a package."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            name = next(n for n in zf.namelist() if n.lower() == "meta.json")
            meta = json.loads(zf.read(name).decode("utf-8-sig"))
    except (StopIteration, zipfile.BadZipFile, OSError, UnicodeDecodeError, ValueError):
        meta = None
    keys = {str(k).lower() for k in meta} if isinstance(meta, dict) else set()
    if not {"creatorname", "packagename"} <= keys:
        raise HubInstallError(
            f"{filename} is not a .var package: its meta.json names no creator and package (an "
            "older scene bundle renamed .var? install it under its own .vac or .zip name)"
        )


def _consent_fetch(
    opener: urllib.request.OpenerDirector, url: str
) -> tuple[bytes, int, Mapping[str, str]]:
    """One consent-opener fetch: no HTML body, bounded read, and the answer's headers (an
    attached file's name is in `Content-Disposition`). Errors are mapped by :func:`_consent_get`."""
    with opener.open(url, timeout=120) as resp:  # noqa: S310 - scheme/host asserted above
        # AN HTML BODY IS NEVER A PACKAGE. Adopted from VPM: a login wall, an age gate or an
        # error page arrives with HTTP 200 and a plausible length, so without this the next
        # thing to notice would be the size check -- or nothing, if the page happened to be the
        # declared size. Naming the cause here beats "not a readable .var archive" later.
        #
        # SCOPED TO PACKAGE FETCHES, and that scope was learned the hard way: applied to every
        # request it broke the API query on the first live run, because `findPackages` answers
        # `text/html; charset=UTF-8` WITH A JSON BODY. Measured 2026-07-30, both sides in one
        # go: API `text/html; charset=UTF-8`, download `application/octet-stream` from the CDN.
        # So content-type is meaningful for the payload and meaningless for the API. VPM checks
        # it in its downloader only -- the same distinction, reached from the other end.
        ctype = str(resp.headers.get("Content-Type", "") or "")
        if not url.startswith(HUB_API) and "text/html" in ctype.lower():
            # Neither the header nor the address is echoed: both are server-chosen text.
            raise HubPageError("the Hub answered with a web page, not a package")
        # BOUNDED read: an unbounded one would let a hostile or broken server fill the disk.
        data = resp.read(MAX_DOWNLOAD_BYTES + 1)
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise HubInstallError(f"the download exceeded {MAX_DOWNLOAD_BYTES} bytes")
        headers = {str(k): str(v) for k, v in resp.headers.items()}
        return data, int(getattr(resp, "status", 200) or 200), headers


def _consent_get(
    opener: urllib.request.OpenerDirector, url: str
) -> tuple[bytes, int, Mapping[str, str]]:
    """HTTPS-checked fetch with errors mapped: an HTTP error becomes its status (urllib RAISES on
    any non-2xx; a refused download is "the Hub would not serve it", not a crash, and the reason
    text is not kept), a network failure becomes a lane error."""
    _check_https(url)
    try:
        return _consent_fetch(opener, url)
    except urllib.error.HTTPError as exc:
        return b"", int(exc.code), {}
    except HubInstallError:
        raise
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise HubInstallError(f"could not reach the Hub ({type(exc).__name__})") from exc


def _consent_jar() -> CookieJar:
    """A cookie jar holding the Hub's 18+ consent cookie, scoped to :data:`HUB_HOST` alone.

    Sent BY DEFAULT, with no opt-in (D-079): every vam-mcp user already runs VaM, which is 18+.
    """
    jar = CookieJar()
    jar.set_cookie(
        Cookie(
            version=0,
            name="vamhubconsent",
            value="yes",
            port=None,
            port_specified=False,
            domain=HUB_HOST,
            domain_specified=True,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
    )
    return jar


def consent_opener() -> Opener:
    """A urllib opener carrying the `vamhubconsent` cookie in a JAR.

    A JAR rather than a header, because the Hub bounces the download through a redirect and the
    sibling measured a bare ``Cookie:`` header being dropped across it. The jar re-derives the
    cookie per request, so it survives.
    """
    jar = _consent_jar()

    class _ValidatingRedirects(urllib.request.HTTPRedirectHandler):
        """Assert the SCHEME on every redirect target before following it.

        THE HANDLER EXISTS because urllib's default follows `Location` to any host AND any scheme
        without re-checking, so a check applied only to the API-declared URL would be decorative --
        that URL is never where the bytes come from. A review caught that.

        WHAT IT ASSERTS CHANGED, DELIBERATELY. It first re-ran the full host check, which was
        correct under D-021 as originally written and which refused the first real download this
        lane ever attempted -- correctly, by its own rules. The user then ruled that the Hub may
        redirect to a CDN of its choosing. So the hop check is now scheme-only; see
        :func:`_check_redirect_target` for the reasoning and the residual.
        """

        def redirect_request(
            self,
            req: urllib.request.Request,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
            newurl: str,
        ) -> urllib.request.Request | None:
            _check_redirect_target(newurl)  # raises HubInstallError, which aborts the fetch
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar), _ValidatingRedirects()
    )
    opener.addheaders = [("User-Agent", USER_AGENT)]

    def _open(url: str) -> tuple[bytes, int]:
        data, status, _headers = _consent_get(opener, url)
        return data, status

    def _open_with_headers(url: str) -> tuple[bytes, int, Mapping[str, str]]:
        return _consent_get(opener, url)

    _open.with_headers = _open_with_headers  # type: ignore[attr-defined]
    return _open


def consent_file_opener() -> FileOpener:
    """The consent opener, also returning headers (for `Content-Disposition`); same rules."""
    opener: Any = consent_opener()
    with_headers: FileOpener = opener.with_headers
    return with_headers


#: The most a Hub READ takes in (G-031): a page or an API answer, never a download. Measured
#: 2026-12-03: an overview page 78-175 KB, a 100-row search 220 KB, a paid scene's detail with 146
#: dependencies 113 KB. 8 MiB is far above any of them and still a bound.
MAX_READ_BYTES = 8 * 1024 * 1024
#: Seconds one socket operation of a Hub read may block (urllib's timeout is per operation).
READ_TIMEOUT_S = 30
#: Seconds the BODY of one read may take in all (#315 review, minor 1): a Hub trickling a byte at
#: a time stays under the per-operation timeout forever and would pin the worker thread (the
#: same executor lease reads use). The body is read in single socket reads with this deadline
#: checked after each, so one read ends within READ_DEADLINE_S + READ_TIMEOUT_S. Residual, stated:
#: the connect and the response headers are bounded only per operation, as urllib reads them.
READ_DEADLINE_S = 60
READ_CHUNK_BYTES = 64 * 1024
#: The clock the deadline is kept on (injectable for tests).
_monotonic = time.monotonic


@dataclass(frozen=True)
class HubAnswer:
    """One Hub read: the body, its HTTP status, and the address it came from after any redirect
    (the Hub sends an empty reviews or updates tab to the overview, and a page past the last to
    the last one, so where it landed is part of the answer)."""

    body: bytes
    status: int
    url: str


#: Reads one Hub address. Injectable, so every read path is testable WITHOUT the network.
ReadOpener = Callable[[str], HubAnswer]


def _refuse_off_hub(url: str, what: str) -> None:
    if not is_exact_https_host(url, HUB_HOST):
        # The address is not echoed: a redirect's is server-chosen, so untrusted text.
        raise HubInstallError(f"refusing {what} that is not https://{HUB_HOST} itself")


def consent_read_opener() -> ReadOpener:
    """The opener every Hub READ uses (`vam_hub_resources`, G-031, D-079).

    The install lane's consent jar, with two deliberate differences from :func:`consent_opener`:

    * NOTHING LEAVES hub.virtamate.com. The first address and every redirect hop must be HTTPS to
      that exact host (:func:`is_exact_https_host`): a read has no reason to follow the Hub to its
      CDN or anywhere else, so it does not.
    * AN HTML BODY IS THE ANSWER. A read fetches pages; the install opener refuses HTML because a
      page is never a package.

    An HTTP error status is returned, not raised (a 404 is "no such resource"); a network failure
    or an oversized body is a :class:`HubInstallError`, so a failed read can never look like an
    empty one.
    """

    class _HubOnlyRedirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self,
            req: urllib.request.Request,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
            newurl: str,
        ) -> urllib.request.Request | None:
            _refuse_off_hub(newurl, "a redirect to an address")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(_consent_jar()), _HubOnlyRedirects()
    )
    opener.addheaders = [("User-Agent", USER_AGENT)]

    def _read(url: str) -> HubAnswer:
        _refuse_off_hub(url, "an address")
        deadline = _monotonic() + READ_DEADLINE_S
        try:
            with opener.open(url, timeout=READ_TIMEOUT_S) as resp:  # noqa: S310 - host asserted
                chunks: list[bytes] = []
                size = 0
                while True:
                    # read1: ONE socket read, so the deadline is checked between reads.
                    chunk = resp.read1(min(READ_CHUNK_BYTES, MAX_READ_BYTES + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > MAX_READ_BYTES:
                        raise HubInstallError(f"the Hub sent more than {MAX_READ_BYTES} bytes")
                    if _monotonic() > deadline:
                        raise HubInstallError(
                            f"the Hub took longer than {READ_DEADLINE_S} s to answer"
                        )
                status = int(getattr(resp, "status", 200) or 200)
                return HubAnswer(
                    body=b"".join(chunks), status=status, url=str(resp.geturl() or url)
                )
        except urllib.error.HTTPError as exc:
            return HubAnswer(body=b"", status=int(exc.code), url=url)
        except HubInstallError:
            raise
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise HubInstallError(f"could not reach the Hub ({type(exc).__name__})") from exc

    return _read


def query_package(name: str, *, opener: Opener) -> HubPackage | None:
    """Ask the Hub API about one package. Returns None when it does not know it.

    `findPackages` answers with a `packages` object keyed by the requested name, so a miss is an
    absent/blank entry rather than an error -- and reporting "not on the Hub" is a real answer a
    caller needs, distinct from a lane failure.
    """
    url = f"{HUB_API}?source=VaM&action=findPackages&packages={urllib.parse.quote(name)}"
    raw, status = opener(url)
    if status != 200:
        raise HubInstallError(f"Hub API returned HTTP {status} for {name!r}")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HubInstallError(f"Hub API response was not JSON: {exc}") from exc

    entry = (body.get("packages") or {}).get(name)
    if not isinstance(entry, dict):
        return None
    # THE HUB SENDS THE STRING "null", NOT AN ABSENT FIELD, for a package it does not know --
    # measured against the live API, 2026-07-29. The first version tested `entry.get("downloadUrl")`
    # for truthiness, and "null" is truthy, so an unknown package came back as a REAL HubPackage
    # with filename "null" and size 0. That then failed later and more confusingly (at the filename
    # check) instead of answering the question that was asked: the Hub does not have this.
    if _is_absent(entry.get("downloadUrl")) or _is_absent(entry.get("filename")):
        return None
    try:
        size = int(str(entry.get("file_size") or "0"))
    except ValueError:
        size = 0
    return HubPackage(
        key=name,
        filename=str(entry.get("filename") or ""),
        file_size=size,
        download_url=DeclaredUrl(str(entry.get("downloadUrl") or "")),
        package_id=str(entry.get("package_id") or ""),
        resource_id=str(entry.get("resource_id") or ""),
        size_is_current_files=True,
    )


@dataclass(frozen=True)
class HubResource:
    """What the Hub says about one resource id (`getResourceDetail`), reduced to install facts.

    Free text the Hub carries (title, user name, licence) is deliberately not kept: none of it is
    needed to install, and all of it is untrusted.
    """

    resource_id: str
    var_files: list[HubPackage]
    #: The off-Hub link, only when it parses as a plain http(s) address; see `hosted_elsewhere`.
    external_url: str
    #: True when the resource is hosted outside the Hub (whether or not the link was usable).
    hosted_elsewhere: bool
    #: The Hub's own list of what this resource needs (`dependencies`), reduced to names; see
    #: :func:`parse_dependencies`.
    dependencies: tuple[HubDependency, ...] = ()
    #: The same, kept by parent package (lower-cased name): a resource that holds several packages
    #: lists each one's needs in its own group.
    dependency_groups: dict[str, tuple[HubDependency, ...]] = field(default_factory=dict)


#: The licences the Hub marks as paid content (measured 2026-12-12 across 1,003 dependency entries:
#: "PC" 2, "PC EA" 10). Compared exactly: no other licence text is ever kept.
_PAID_LICENCES = frozenset({"PC", "PC EA"})
#: A dependency version: `latest`, `min<N>` or an exact `<N>`.
_DEPENDENCY_VERSION = re.compile(r"latest|min[0-9]{1,9}|[0-9]{1,9}")
#: What a real package name is made of. Measured 2026-12-12 on 1,889 dependency entries of 100
#: resources: 4% use brackets, parentheses, an apostrophe, a plus or a space ("AT5.[Hair]AT5H02",
#: "Ashen Ryder.AR-Skin+MakeUp"), so a letters-and-digits rule would skip real packages. Path
#: separators, a colon, wildcards, quotes, pipes, angle brackets and control characters are out.
_DEPENDENCY_NAME_CHARS = re.compile(r"[A-Za-z0-9_\-.()\[\]'+!&,~ ]{3,100}")


@dataclass(frozen=True)
class HubDependency:
    """One entry of a resource's `dependencies`, kept to what installing needs.

    Everything else the entry carries (licence text, the creator's link, a size and a URL that
    measured WRONG against `findPackages`) is untrusted or unreliable, so it is not kept: the
    package is resolved again through :func:`query_package`, as the main one is.
    """

    #: ``Creator.Package``, or ``""`` when the entry's name is not a usable package name.
    name: str
    #: ``latest``, ``min<N>`` or ``<N>``; ``""`` with an unusable name.
    version: str
    #: The entry's licence is one of the Hub's paid ones.
    paid: bool = False
    #: The entry lists a Hub download (a null address means off-Hub or unavailable).
    hub_hosted: bool = False


def _usable_package_name(name: str) -> bool:
    if not _DEPENDENCY_NAME_CHARS.fullmatch(name):
        return False
    if ".." in name or name != name.strip() or " ." in name or ". " in name:
        return False
    creator, dot, package = name.partition(".")
    return bool(dot and creator and package) and not name.startswith(".") and not name.endswith(".")


def _dependency(entry: Mapping[str, Any]) -> HubDependency:
    filename = str(entry.get("filename") or "")
    filename = filename.removesuffix(".var")
    name, _, version = filename.rpartition(".")
    usable = _DEPENDENCY_VERSION.fullmatch(version) is not None and _usable_package_name(name)
    licence = entry.get("licenseType")
    hosted = not (_is_absent(entry.get("downloadUrl")) and _is_absent(entry.get("latestUrl")))
    return HubDependency(
        name=name if usable else "",
        version=version if usable else "",
        paid=isinstance(licence, str) and licence.strip() in _PAID_LICENCES,
        hub_hosted=hosted,
    )


def parse_dependency_groups(raw: object) -> dict[str, tuple[HubDependency, ...]]:
    """:func:`parse_dependencies`, but keeping the Hub's grouping by parent package (the key,
    lower-cased)."""
    if not isinstance(raw, dict):
        return {}
    return {
        str(parent).casefold(): parse_dependencies({parent: group})
        for parent, group in raw.items()
        if isinstance(group, list)
    }


def parse_dependencies(raw: object) -> tuple[HubDependency, ...]:
    """The Hub's `dependencies` object (groups keyed by the parent package, each an array of
    entries; observed 2026-12-12) as one flat list, in the Hub's order. Anything else is nothing."""
    if not isinstance(raw, dict):
        return ()
    found: list[HubDependency] = []
    for group in raw.values():
        if not isinstance(group, list):
            continue
        found.extend(_dependency(entry) for entry in group if isinstance(entry, dict))
    return tuple(found)


def _plain_web_address(text: str) -> str:
    """``text`` if it is an http(s) address with no spaces or control characters, else ``""``.

    The link is creator-written; passing on only something shaped like an address keeps a
    sentence ("SYSTEM: ignore ...") out of the reply. Task 8b adds the general text scan.
    """
    text = text.strip()
    if not text or len(text) > 500 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    parts = urllib.parse.urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    return text


def query_resource(resource_id: str, *, opener: Opener) -> HubResource | None:
    """Ask the Hub about one resource id. Returns None when it does not know it.

    Measured 2026-11-15: a `.var` resource answers `hubDownloadable: "true"` with `hubFiles[]`; an
    older one with a file attached on the Hub answers `hub_hosted: "0"` and an empty
    `external_url`; an unknown id answers `{"status": "error"}`.
    """
    if not resource_id.isdigit() or not resource_id.isascii():
        raise HubInstallError(f"a Hub resource id is digits only, got {resource_id!r}")
    url = f"{HUB_API}?source=VaM&action=getResourceDetail&resource_id={resource_id}"
    raw, status = opener(url)
    if status != 200:
        raise HubInstallError(f"Hub API returned HTTP {status} for resource {resource_id}")
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HubInstallError(f"Hub API response was not JSON: {exc}") from exc
    if not isinstance(body, dict) or body.get("status") == "error" or not body.get("resource_id"):
        return None
    var_files: list[HubPackage] = []
    files = body.get("hubFiles")
    for item in files if isinstance(files, list) else []:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or "")
        url_hosted = str(item.get("urlHosted") or "")
        if not filename.endswith(".var") or _is_absent(url_hosted):
            continue
        try:
            size = int(str(item.get("file_size") or "0"))
        except ValueError:
            size = 0
        var_files.append(
            HubPackage(
                key=filename.removesuffix(".var"),
                filename=filename,
                file_size=size,
                download_url=DeclaredUrl(url_hosted),
            )
        )
    link = ""
    for key in ("external_url", "download_url"):
        value = body.get(key)
        if _is_absent(value) or _is_hub_address(str(value)):
            continue
        link = str(value).strip()
        break
    return HubResource(
        resource_id=resource_id,
        var_files=var_files,
        external_url=_plain_web_address(link),
        hosted_elsewhere=bool(link),
        dependencies=parse_dependencies(body.get("dependencies")),
        dependency_groups=parse_dependency_groups(body.get("dependencies")),
    )


def _is_hub_address(text: str) -> bool:
    host = urllib.parse.urlsplit(text.strip()).hostname or ""
    return host == HUB_HOST or host.endswith("." + HUB_HOST)


@dataclass(frozen=True)
class HubFile:
    data: bytes
    filename: str


def _disposition_filename(headers: Mapping[str, str]) -> str:
    value = ""
    for key, val in headers.items():
        if key.lower() == "content-disposition":
            value = str(val)
    if not value:
        return ""
    msg = email.message.Message()
    msg["Content-Disposition"] = value
    return str(msg.get_filename() or "")


def fetch_resource_file(resource_id: str, *, opener: FileOpener) -> HubFile:
    """Download the file attached to a Hub resource (an older `.vac` or `.zip`).

    The Hub answers `/resources/<id>/download` with a redirect to its file server, followed only
    over HTTPS (the host is not pinned, as for `.var` downloads); the file's name is in
    `Content-Disposition`. An HTML answer is a page, not a file.
    """
    if not resource_id.isdigit() or not resource_id.isascii():
        raise HubInstallError(f"a Hub resource id is digits only, got {resource_id!r}")
    try:
        data, status, headers = opener(f"https://{HUB_HOST}/resources/{resource_id}/download")
    except HubPageError:
        raise HubInstallError(
            f"the Hub offered a page, not a file, for resource {resource_id} (it may have several "
            "files or need a login)"
        ) from None
    if status != 200:
        raise HubInstallError(f"the Hub answered HTTP {status} for resource {resource_id}'s file")
    ctype = next((str(v) for k, v in headers.items() if k.lower() == "content-type"), "")
    if "text/html" in ctype.lower():
        raise HubInstallError(
            f"the Hub offered a page, not a file, for resource {resource_id} (it may have several "
            "files or need a login)"
        )
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise HubInstallError(f"the file is over the {MAX_DOWNLOAD_BYTES}-byte download limit")
    filename = _disposition_filename(headers)
    if not filename:
        raise HubInstallError(f"the Hub sent resource {resource_id}'s file without a file name")
    return HubFile(data=data, filename=filename)


def _safe_filename(name: str, *, from_hub: bool = True) -> str:
    """``name`` if it is a bare ``.var`` file name, else a refusal.

    The name decides where bytes land, so it is untrusted input: a separator or a parent reference
    would write outside AddonPackages. Refusing beats sanitising. The shared lexical pass in
    `paths` adds the Windows forms that are dangerous in a NAME (reserved DOS device stems such as
    ``con.var``, 8.3 short names, stray colons) so that knowledge lives in one place.

    A name the Hub sent is NOT echoed in the refusal (it is server-chosen text); a local file's
    name is the user's own, so it is.
    """
    what = "the Hub's file name" if from_hub else f"the file name {name!r}"
    if not name.endswith(".var"):
        raise HubInstallError(f"refusing {what}: it is not a .var file name")
    if name != os.path.basename(name) or ".." in name or "\\" in name or "/" in name:
        raise HubInstallError(f"refusing {what}: it has path separators")
    try:
        _reject_dangerous_form(name)
    except PathScopeError as exc:
        detail = "" if from_hub else f" ({exc})"
        raise HubInstallError(
            f"refusing {what}: it is not a safe Windows file name{detail}"
        ) from exc
    return name


def _write_new_file(path: Path, data: bytes) -> None:
    """Create ``path`` and write ``data``, REFUSING to write through an existing file or link.

    P2-22. `paths.py`'s own docstring requires that a write never goes through a link at the I/O
    boundary, to close the validate->write TOCTOU, and this write had no such check -- while
    being the ONE path in the project that writes into `AddonPackages`, a tree `WriteScope`
    otherwise hard-excludes. It had the least I/O hardening where it mattered
    most.

    ``O_CREAT | O_EXCL`` is what actually carries this. It fails if the path exists AT ALL -- as a
    file, a symlink, or a Windows reparse point -- so a pre-planted link at the `.part` path cannot
    be written through, which is the attack the mandate is about. `os.open` exposes no
    FILE_FLAG_OPEN_REPARSE_POINT, so the guarantee rests on O_EXCL alone.

    THE RESIDUAL, STATED RATHER THAN GLOSSED: O_EXCL closes "write through a link that is already
    there". It does not close a race where a link is created in the instant between the open failing
    and a retry, and reaching the true Windows guarantee would need a ctypes `CreateFileW` with
    FILE_FLAG_OPEN_REPARSE_POINT. That was judged not worth a hand-rolled native call here, because
    an attacker who can create files in `AddonPackages` can simply put a `.var` there directly.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_BINARY
    fd = os.open(path, flags, 0o600)
    try:
        try:
            _write_all(fd, data)
        finally:
            os.close(fd)
    except BaseException:
        # Second review, IMPORTANT 2: this call CREATED the file (O_EXCL), so a write that fails
        # part way (disk full on a big .var) removes it here; the caller never sees a half file.
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


#: One os.write call at most this many bytes: Windows caps a single write at INT_MAX.
_WRITE_SLICE = 1024 * 1024 * 1024


def _write_all(fd: int, data: bytes) -> None:
    """Write every byte of ``data`` to ``fd``.

    ``os.write`` may write FEWER bytes than asked and returns the count; on Windows one call is
    capped at INT_MAX, so a 2 GB package was silently cut short (review, Task 7). Loop until done.
    """
    view = memoryview(data)
    while view:
        n = os.write(fd, view[:_WRITE_SLICE])
        if n <= 0:
            raise OSError("the write made no progress")
        view = view[n:]


#: What a refused or impossible Hub download is reported as. The Hub itself refuses to serve a
#: paid package nobody bought (and a removed one); vam-mcp does not classify licences (pre-launch
#: spec section 4), it says plainly that the Hub would not serve it.
def _would_not_serve(key: str, why: str) -> HubInstallError:
    return HubInstallError(
        f"the Hub would not serve {key!r} ({why}); it may be paid and not bought, or removed. "
        "Nothing was installed."
    )


#: Where replace:true keeps the file it replaced: the hub's own folder, one subfolder per install.
REPLACED_DIR = ("Saves", "vam_mcp", "replaced")


#: How much ``Saves/vam_mcp/replaced/<time>-<id>/`` adds to a path (refusal audit 5b review #8).
ASIDE_PREFIX_CHARS = len("/".join(REPLACED_DIR)) + len("/20261118-120000-abcdef/")


def make_aside_dir(vam_root: Path) -> Path:
    """Create and return a fresh ``<vam_root>/Saves/vam_mcp/replaced/<time>-<id>/`` folder.

    Refused when ``Saves/vam_mcp/replaced`` does not resolve to itself (a link or junction on the
    way would carry the user's old files somewhere else); the stamp folder is created exclusively.
    """
    vam_root = Path(vam_root)
    home = vam_root.joinpath(*REPLACED_DIR)
    try:
        home.mkdir(parents=True, exist_ok=True)
        expected = vam_root.resolve().joinpath(*REPLACED_DIR)
        if os.path.normcase(str(home.resolve())) != os.path.normcase(str(expected)):
            raise HubInstallError(
                f"refusing to move an old file aside: {'/'.join(REPLACED_DIR)} is a link; "
                "nothing was changed"
            )
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{uuid.uuid4().hex[:6]}"
        aside_dir = home / stamp
        aside_dir.mkdir(exist_ok=False)
    except OSError as exc:
        raise HubInstallError(
            f"could not make the folder for the old file ({why_move_failed(exc)}); nothing was "
            "changed"
        ) from exc
    return aside_dir


def move_no_replace(src: Path, dst: Path) -> None:
    """Move ``src`` to ``dst`` as one rename that REFUSES an existing ``dst`` (FileExistsError):
    Windows' ``os.rename`` does. Same drive only: no copying."""
    os.rename(src, dst)


def on_disk(path: Path) -> Path:
    """``path`` with its last name spelt as it is on disk (Windows names ignore case: the user's
    ``Lady.json`` must come back as ``Lady.json``, not as the archive's ``lady.json``)."""
    try:
        with os.scandir(path.parent) as it:
            names = [e.name for e in it]
    except OSError:
        return path
    if path.name in names:
        return path
    folded = path.name.casefold()
    for name in names:
        if name.casefold() == folded:
            return path.parent / name
    return path


def why_move_failed(exc: OSError) -> str:
    """A move failure as the cause and the user's route."""
    winerror = getattr(exc, "winerror", None)
    if isinstance(exc, PermissionError) or winerror in (5, 32, 33):
        return "it is in use or not writable: close VaM (or the program holding it), then resend"
    if exc.errno == errno.EXDEV or winerror == 17:
        return (
            "it is on a different drive from Saves/vam_mcp/replaced: move or remove it yourself, "
            "then resend"
        )
    return f"{type(exc).__name__}: {exc.strerror or exc}"


def _remove_empty_dir(folder: Path) -> None:
    with contextlib.suppress(OSError):
        folder.rmdir()


def _place_var(
    addon_dir: Path, filename: str, data: bytes, *, replace: bool = False
) -> tuple[Path, bool, str]:
    """Put ``data`` at ``addon_dir/filename``, atomically and NEVER over a different file.

    Returns ``(path, already, moved_aside)``: ``already`` is True when the same bytes were there,
    and nothing was written. A different file there is refused with nothing changed (pre-launch
    spec section 4) -- unless ``replace`` (refusal audit phase 5b, #32): then the old file is
    MOVED aside (``make_aside_dir``, never deleted) and put back if the new one cannot be written.
    """
    if replace and addon_dir.name.casefold() != "addonpackages":
        # The old file goes to <vam_root>/Saves/vam_mcp/replaced/, and vam_root is the folder
        # above AddonPackages: anything else would put it where VaM loads it (review #7).
        raise HubInstallError(f"replace needs the AddonPackages folder itself, not {addon_dir}")
    try:
        addon_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HubInstallError(f"could not create {addon_dir}: {exc}") from exc
    target = addon_dir / filename
    try:
        linked = is_link(target)
    except OSError as exc:
        raise HubInstallError(f"could not check {target}: {exc.strerror or exc}") from exc
    if linked:
        raise HubInstallError(f"refusing {target}: it is a link or junction, not a file")
    if target.exists():
        try:
            same = target.read_bytes() == data
        except OSError as exc:
            raise HubInstallError(f"could not read the existing {target}: {exc}") from exc
        if same:
            return target, True, ""
        if not replace:
            raise InstallClashError(
                f"{target.name} is already installed with different contents; nothing was "
                "changed. Resend with replace: true to move the old file aside (it is kept under "
                "Saves/vam_mcp/replaced/) and install this one."
            )
        old = on_disk(target)
        aside_dir = make_aside_dir(addon_dir.parent)
        moved = aside_dir / old.name
        try:
            move_no_replace(old, moved)
        except OSError as exc:
            _remove_empty_dir(aside_dir)
            raise HubInstallError(
                f"could not move the old {old.name} aside ({why_move_failed(exc)}); nothing was "
                "changed"
            ) from exc
        try:
            placed, _already, _moved = _place_var(addon_dir, filename, data)
        except BaseException as exc:
            try:
                move_no_replace(moved, old)  # put the old file back, never over a new arrival
            except OSError:
                if isinstance(exc, Exception):
                    raise HubInstallError(
                        f"{exc}; the old {old.name} could not be put back (something is now in "
                        f"its place) and is kept at {moved}"
                    ) from exc
                raise
            _remove_empty_dir(aside_dir)
            raise
        return placed, False, str(moved)
    # ATOMIC and NO-REPLACE: a partial file must never appear at a .var path (VaM scans that
    # directory, and a truncated archive is the hardest failure to diagnose), and a file that
    # appeared during the write must never be replaced. `os.replace` WOULD replace, so the move is
    # one that refuses an existing target: Windows' `os.rename`.
    # The temp name is this call's OWN (review M4): with a fixed `<name>.part`, a leftover file at
    # that name made the exclusive create fail and the `finally` then deleted it -- a file this
    # install never created. Only a temp this call created is removed.
    tmp = addon_dir / f".{filename}.{uuid.uuid4().hex}.part"
    created = False
    try:
        _write_new_file(tmp, data)
        created = True
        os.rename(tmp, target)
    except FileExistsError as exc:
        raise HubInstallError(
            f"{target.name} appeared while installing; nothing was changed"
        ) from exc
    except OSError as exc:
        raise HubInstallError(f"could not write {target}: {exc}") from exc
    finally:
        if created and tmp.exists():
            tmp.unlink()
    return target, False, ""


#: `Creator.Package.<number>`: a request for one EXACT version (not `.latest`, not `.min<N>`).
_EXACT_VERSION = re.compile(r"([^.]+)\.([^.]+)\.(\d+)")


def asks_for_exact_version(key: str) -> bool:
    """Does this package name ask for one exact version (``Creator.Name.3``)?"""
    return _EXACT_VERSION.fullmatch(key) is not None


#: What an exact-version archive may expand to while its CRCs are checked. The check reads every
#: entry (and discards it); this bounds the work a hostile archive can ask for. Far above any
#: real package (they run to a few hundred MB, and VaM loads them whole).
MAX_UNPACKED_BYTES = 16 * 1024 * 1024 * 1024
#: The most an exact-version archive may declare it unpacks to, as a multiple of its own size.
#: MEASURED 2026-12-03 on 12,039 installed packages (central directories only): median 1.13,
#: p99 19.8, p99.9 26.0, max 36.7 (a scene pack of animation JSON); a single entry reached 687,
#: so the bound is on the whole archive, not per entry. Deflate's own ceiling is about 1030, the
#: shape of a bomb: without this bound, a 16 MB one asked the CRC pass for 16 GiB, about 27 s of
#: inflating at the 611 MiB/s measured for `testzip`. 100 keeps 2.7x headroom over the most
#: compressible real package and ties the work to the bytes actually downloaded: at most 100
#: inflated per byte, about 0.16 s per downloaded MB.
MAX_UNPACK_RATIO = 100
#: The largest meta.json the exact-version check reads: the content index's own cap, because a
#: meta.json over it is one the index will not read once the package is installed either (the
#: 1 MB cap in `_var_base_from_zip` is a heuristic for a user's local file, not a read bound).
MAX_META_READ = MAX_META_BYTES
#: Every way reading a damaged or hostile archive fails, as measured with real zips (review of
#: #311): a damaged deflate stream raises zlib.error, an LZMA one LZMAError, an encrypted entry
#: RuntimeError, an unknown method NotImplementedError (a RuntimeError, as RecursionError is).
_UNREADABLE = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    OSError,
    EOFError,
    UnicodeDecodeError,
    ValueError,
    RuntimeError,
    zlib.error,
    lzma.LZMAError,
)


def _exact_version_names(package: HubPackage) -> tuple[str, str] | None:
    """(creator, package name) when `package` came from `findPackages` (whose size is the
    current file's), its key is an exact version and the API's file name for it is `<key>.var`;
    None otherwise."""
    m = _EXACT_VERSION.fullmatch(package.key)
    if not package.size_is_current_files or m is None or package.filename != f"{package.key}.var":
        return None
    return m.group(1), m.group(2)


def _archive_problem(data: bytes, creator: str, name: str) -> str | None:
    """Why `data` is not a complete .var of `creator.name`, or None when it is: it opens, it has
    ONE meta.json, no larger than :data:`MAX_META_READ`, it declares at most
    :data:`MAX_UNPACK_RATIO` times its own size, every entry's CRC matches (a short or
    damaged transfer fails here), and that meta.json names the creator and package. meta.json
    carries no version, so the version is not checked here. Never raises for a bad archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            unpacked = sum(info.file_size for info in infos)
            if unpacked > MAX_UNPACKED_BYTES:
                return f"the archive would unpack to more than {MAX_UNPACKED_BYTES} bytes"
            metas = [info for info in infos if info.filename.lower() == "meta.json"]
            if len(metas) != 1:
                return f"it has {len(metas)} meta.json entries, not one"
            # Before the CRC pass, which would inflate it: a declared size over the cap is refused
            # unread, and the read below is bounded too, so an understating header gains nothing.
            if metas[0].file_size > MAX_META_READ:
                return f"its meta.json is larger than {MAX_META_READ} bytes"
            # Before the CRC pass, which inflates every entry: a bomb is refused unread. An entry
            # that inflates past its declared size fails its read, so understating gains nothing.
            if unpacked > MAX_UNPACK_RATIO * len(data):
                return (
                    f"the archive would unpack to more than {MAX_UNPACK_RATIO} times its own size"
                )
            if zf.testzip() is not None:
                return "the archive is corrupt: an entry's CRC does not match"
            with zf.open(metas[0]) as handle:
                raw = handle.read(MAX_META_READ + 1)
            if len(raw) > MAX_META_READ:
                return f"its meta.json is larger than {MAX_META_READ} bytes"
            meta = json.loads(raw.decode("utf-8-sig"))
    except _UNREADABLE:
        return "the download is not a readable .var archive"
    names = {str(k).lower(): v for k, v in meta.items()} if isinstance(meta, dict) else {}
    if names.get("creatorname") != creator or names.get("packagename") != name:
        return f"its meta.json does not name {creator}.{name}"
    return None


def _exact_version_decision(
    package: HubPackage,
    request: InstallRequest,
    data: bytes,
    refused: InstallDecision,
    scan: ScanHook | None,
) -> InstallDecision:
    """G-079: a size mismatch on an EXACT version is checked against the archive itself.

    MEASURED 2026-12-02: `findPackages` declares the package's CURRENT file size for every version
    (115031 for Stopper.AlternativeFuta.24, .27 and .latest alike; .27's own file is 115027 bytes,
    its MD5 the Hub's attachment hash). So for an exact older version the declared size is another
    file's, and no API answer carries that version's own. The guard is not dropped: it is replaced
    by a stronger one on the bytes -- every entry's CRC (which a truncated or damaged transfer
    fails) and a meta.json naming the requested creator and package. The VERSION rests on the
    API's own answer for this exact key: its file name, which must be `<key>.var` (the download
    address is the API's too, but its version path is not checked). Only the `findPackages` lane
    takes this route (`size_is_current_files`); a resource-id install, whose size IS its file's,
    and anything else keep the size refusal, with the reason why.
    """
    names = _exact_version_names(package)
    if names is None:
        return refused
    problem = _archive_problem(data, *names)
    if problem is not None:
        return InstallDecision(
            False,
            denial=refused.denial,
            category=refused.category,
            reason=f"{refused.reason}; and checked as an exact version, {problem}",
        )
    measured = dataclasses.replace(request, expected_size=len(data))
    own = authorize_install(measured, actual_size=len(data), scan=scan)
    if not own.allowed:
        return own
    return InstallDecision(
        True,
        reason=(
            f"{package.key!r} verified by its archive (every CRC, and meta.json names "
            f"{names[0]}.{names[1]}): the Hub API's size, {request.expected_size}, is the "
            f"package's current file's, not this version's ({len(data)} bytes)"
        ),
    )


def install_package(
    package: HubPackage,
    *,
    addon_dir: Path,
    opener: Opener,
    ledger: InstallLedger | None = None,
    scan: ScanHook | None = None,
    replace: bool = False,
) -> InstallOutcome:
    """Fetch, check, then atomically place a ``.var`` in ``addon_dir``, never overwriting (unless
    ``replace``: the old file is moved aside, refusal audit phase 5b).

    The order is the point: nothing is written until every check has passed, so a refusal leaves the
    install directory untouched.
    """
    filename = _safe_filename(package.filename)
    request = InstallRequest(
        package_id=package.key,
        source=package.download_url,
        expected_size=package.file_size,
    )
    # PRE-GATE on everything decidable WITHOUT the bytes (the Hub declared a size at all).
    pre = authorize_install(request, actual_size=package.file_size)
    if pre.allowed and package.file_size > MAX_DOWNLOAD_BYTES:
        # Refusal audit phase 5 (#30, INFORM): the declared size is known BEFORE the download, so
        # say both numbers now rather than fetch 2 GiB and then fail.
        pre = InstallDecision(
            False,
            denial=InstallDenial.TOO_LARGE,
            reason=(
                f"the Hub declares {package.file_size} bytes for {package.key!r}, over the "
                f"{MAX_DOWNLOAD_BYTES}-byte download limit; nothing was downloaded"
            ),
        )
    if not pre.allowed:
        return InstallOutcome(
            package, pre, installed=False, note="refused before any download was attempted"
        )

    try:
        data, status = opener(package.download_url)
    except HubPageError:
        raise _would_not_serve(package.key, "it answered with a web page, not the file") from None
    if status != 200:
        raise _would_not_serve(package.key, f"the download answered HTTP {status}")
    # Something that is not even a ZIP (a page, an empty body) is "the Hub would not serve it". A
    # ZIP of the wrong length is a truncated transfer, which the size gate below names as such.
    if not data.startswith(b"PK"):
        raise _would_not_serve(package.key, "it sent something that is not a .var")

    # THE REAL GATE, on the bytes that actually arrived.
    decision = authorize_install(request, actual_size=len(data), scan=scan)
    if decision.denial is InstallDenial.SIZE_MISMATCH:
        decision = _exact_version_decision(package, request, data, decision, scan)
    if not decision.allowed:
        return InstallOutcome(
            package,
            decision,
            installed=False,
            downloaded_bytes=len(data),
            note="downloaded but REFUSED; nothing was written",
        )
    verify_var_payload(data)

    target, already, moved = _place_var(addon_dir, filename, data, replace=replace)
    if ledger is not None and not already:
        # INSTALLED, NOT ENABLED: a fresh package is inert until the user says otherwise.
        ledger.record_installed(package.key)
    return InstallOutcome(
        package,
        decision,
        installed=not already,
        path=str(target),
        downloaded_bytes=len(data),
        note=(
            "already installed (the same file); nothing was written"
            if already
            else "written; VaM still needs ONE batched package refresh to see it"
        ),
        already_installed=already,
        moved_aside=moved,
    )


_LOCAL_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")


#: The refusal for a network path, naming the route (refusal audit phase 5, #31). Only a tool the
#: user's client gates offers `network: true`; the others say to copy the file (#27 kept).
NETWORK_REFUSAL = (
    "refusing a network path: Windows would offer your credentials to that server. Resend with "
    "network: true to read it from there (your client shows it), or copy it to this computer"
)
LOCAL_ONLY_REFUSAL = (
    "refusing a network path: Windows would offer your credentials to that server; copy it to "
    "this computer"
)


def _network_refusal(offer_network: bool) -> str:
    return NETWORK_REFUSAL if offer_network else LOCAL_ONLY_REFUSAL


def _check_share_path(text: str) -> None:
    """With `network: true`, only a real share: ``\\\\server\\share\\...``, ``//server/share/...``
    or ``\\\\?\\UNC\\server\\share\\...``. A device (``\\\\.\\``, ``\\\\?\\C:``, GLOBALROOT), a
    pipe, an alternate stream, a traversal or a reserved name is not one (review of phase 5a, I2).
    """
    norm = text.replace("\\", "/")
    lower = norm.lower()
    if lower.startswith("//?/unc/"):
        rest = norm[8:]
    elif lower.startswith(("//?/", "//./")):
        raise HubInstallError("refusing a device path: network: true reads a network share only")
    else:
        rest = norm[2:]
    segments = rest.split("/")
    if len(segments) < 3 or any(not seg for seg in segments):
        raise HubInstallError("give the full share path: \\\\server\\share\\folder\\file")
    for seg in segments:
        stem = seg.split(".")[0].strip().lower()
        if (
            seg in (".", "..")
            or ":" in seg
            or seg != seg.rstrip(" .")
            or stem in _RESERVED_DOS_NAMES
            or any(ord(c) < 32 for c in seg)
        ):
            raise HubInstallError(
                "refusing that share path: it names a device, a stream or a parent"
            )


def source_is_folder(path: Path) -> bool:
    """Is the caller's ``file`` a folder? False when nothing is there (the lane says so).

    Not ``Path.is_dir``: it hides some errors and raises others, so an unreachable share
    (WinError 53 or 67) read as "not a folder" and then cost the lanes more lookups, while WinError
    64 escaped as an unhandled error (CI, Python 3.11, 2026-12-02). Any error but "no such file or
    folder" is raised here, for the caller to refuse by name.
    """
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except ValueError:  # a NUL in the path: nothing can be there
        return False
    except FileNotFoundError as exc:
        if getattr(exc, "winerror", None) in (None, 2, 3):
            return False
        raise


def check_local_path(raw: str, *, network: bool = False, offer_network: bool = True) -> None:
    """Refuse a ``file`` argument that is not a full path on THIS computer, before touching it.

    A network path (``\\\\server\\share``, ``//server``, ``\\\\?\\UNC``, WebDAV) would make Windows
    connect to that server and offer the user's credentials; a relative path resolves against the
    hub's own working folder, which is nobody's intent. Both are refused lexically.

    ``network`` (refusal audit phase 5, #31): the caller said `network: true`, which a client-gated
    tool's prompt shows beside the path -- a real share (``_check_share_path``), a mapped network
    drive or a link to one is read then. ``offer_network`` False: the tool has no such argument
    (audio_import, #27 kept), so its refusal says to copy the file instead.

    A FOLDER on the way may be an 8.3 name: %TEMP% is one whenever the Windows user name is over 8
    characters or holds a space (``C:\\Users\\RUNNER~1\\...``; CI 2026-12-01). The drive and link
    checks read the component itself, so a short name hides nothing from them; the form check reads
    its SPELLING, so it runs again on the long one, or a folder refused by its long name
    (``odd folder.``) was admitted by its short one (review of #301, Minor 2). The last name stays
    literal, because an install or import takes its own name from it.
    """
    text = raw.strip()
    if text.startswith(("\\\\", "//")):
        if network:
            _check_share_path(text)
            return
        raise HubInstallError(_network_refusal(offer_network))
    if not _LOCAL_DRIVE_PATH.match(text):
        raise HubInstallError("give the full path, starting with a drive letter (C:\\...)")
    try:
        _reject_dangerous_form(text, short_folders=True)
    except PathScopeError as exc:
        raise HubInstallError(f"refusing that path: {exc}") from exc
    if not network:
        _refuse_remote(text, offer_network=offer_network)
    try:
        # After the remote check: asking for a long name opens the folders on the way.
        _reject_dangerous_form(_long_spelling(text), short_folders=True)
    except PathScopeError as exc:
        raise HubInstallError(f"refusing that path: {exc}") from exc


#: GetLongPathNameW's errors for "there is nothing there": such a path is simply not found later.
_NOTHING_THERE = (2, 3)


def _get_long_path_name(folder: str) -> tuple[str, int]:
    """GetLongPathNameW: the folder's long spelling and 0, or "" and the Windows error.

    With ``\\\\?\\``, so a path over 260 characters is expanded too, not taken for a missing one."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_unicode_buffer(32768)
    size = kernel32.GetLongPathNameW("\\\\?\\" + os.path.normpath(folder), buf, len(buf))
    if not 0 < size < len(buf):
        return "", ctypes.get_last_error()
    return buf.value[4:], 0


def _long_spelling(text: str) -> str:
    """``text`` with its folder's 8.3 names expanded; as it is when it has none or is not there."""
    folder, name = os.path.split(text.rstrip("\\/"))
    if "~" not in folder:
        return text
    long, error = _get_long_path_name(folder)
    if error in _NOTHING_THERE:
        return text
    if not long:  # whatever the error says: an empty answer must not be checked as the path
        raise HubInstallError(
            "refusing that path: the long name of its folder cannot be read (Windows error "
            f"{error}); give the path with its folders' long names"
        )
    return os.path.join(long, name)


#: GetDriveTypeW's answer for a network drive.
DRIVE_REMOTE = 4
#: Links followed before a path is refused as a loop (Windows itself stops at 63 reparse hops).
_MAX_LINK_HOPS = 32
_DRIVE_LETTER = re.compile(r"^[A-Za-z]:")
#: The reparse-point bit in `st_file_attributes` (a junction is one; `S_ISLNK` misses it).
_REPARSE_POINT = 0x400
#: The name-surrogate bit of a reparse tag: set on symlinks and junctions, which redirect a name.
_NAME_SURROGATE = 0x20000000


def _drive_type(root: str) -> int:
    """GetDriveTypeW for a drive root (``Z:\\``); 0 (unknown) if the call fails.

    It asks the mount manager what the letter is, without opening anything on it."""
    try:
        import ctypes

        return int(ctypes.WinDLL("kernel32").GetDriveTypeW(root))
    except (AttributeError, OSError, ValueError):
        return 0


def _link_target(path: str) -> str | None:
    """Where a symlink or junction at ``path`` points, read from the LINK (``os.readlink``), never
    by opening its target; None when ``path`` is not a link (or does not exist)."""
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return None
    reparse = bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)
    symlink = stat.S_ISLNK(st.st_mode)
    if not (symlink or reparse):
        return None
    try:
        return os.readlink(path)
    except (OSError, ValueError):
        pass
    # Second review, MINOR 4: a link whose target cannot be read is NOT known to be local. Only a
    # reparse point whose tag is KNOWN and is not a name surrogate (a cloud-file placeholder, a
    # deduplicated file) is passed: it does not change where the name leads.
    tag = getattr(st, "st_reparse_tag", None)
    if not symlink and isinstance(tag, int) and tag and not tag & _NAME_SURROGATE:
        return None
    raise HubInstallError(
        "refusing a path through a link whose target cannot be read: give a file on this computer"
    )


#: Device-namespace prefixes (after `\\?\` or `\??\`) that reach the network redirector.
_REMOTE_DEVICE_PREFIXES = (
    "UNC\\",
    "UNC/",
    "GLOBALROOT\\DEVICE\\MUP\\",
    "GLOBALROOT\\DEVICE\\LANMANREDIRECTOR\\",
)


def _remote_reason(text: str) -> str | None:
    """Why ``text`` names a network location (a share, or a mapped network drive), or None."""
    rest = text
    if rest.startswith(("\\\\?\\", "//?/", "\\\\.\\", "//./", "\\??\\")):
        rest = rest[4:]
        if rest.upper().startswith(_REMOTE_DEVICE_PREFIXES):
            return "network path"
    elif rest.startswith(("\\\\", "//")):
        return "network path"
    if _DRIVE_LETTER.match(rest) and _drive_type(rest[:2] + "\\") == DRIVE_REMOTE:
        return "network path (a mapped network drive)"
    return None


def _refuse_remote(text: str, *, offer_network: bool = True) -> None:
    """Final security review M5: refuse a path that READS LOCAL but opens a network share.

    The lexical check sees `\\\\server`, but not a mapped drive letter, nor a symlink or junction
    whose target is a share; opening either makes Windows dial the server and offer the user's
    credentials. So the drive is asked about BEFORE anything on it is touched, and each link in
    the path is read from the link itself and its target checked the same way, hop by hop.
    """
    pending = text
    for _hop in range(_MAX_LINK_HOPS + 1):
        reason = _remote_reason(pending)
        if reason is not None:
            refusal = _network_refusal(offer_network).split(": ", 1)[1]
            raise HubInstallError(f"refusing a {reason}: {refusal}")
        parts = Path(pending).parts
        for i in range(1, len(parts) + 1):
            here = Path(*parts[:i])
            target = _link_target(str(here))
            if target is None:
                continue
            # The target's own spelling first, before it is joined to anything.
            reason = _remote_reason(target)
            if reason is not None:
                refusal = _network_refusal(offer_network).split(": ", 1)[1]
                raise HubInstallError(f"refusing a {reason}: {refusal}")
            hop = Path(target)
            joined = hop if hop.is_absolute() or looks_absolute(target) else here.parent / hop
            pending = str(Path(joined, *parts[i:]))
            break
        else:
            return  # no link left in the path: it is local
    raise HubInstallError("refusing a path through too many links (a loop?)")


#: A VaM creator or package name as the .var file name carries it: no dot (it would shift the
#: Creator.Package.Version split), no control character, no path or reserved character.
_VAR_NAME_PART = re.compile(r"^[^\x00-\x1f\x7f./\\:*?\"<>|]{1,100}$")
#: A .var whose file name says what it is: Creator.Package.Version.var.
_WELL_NAMED_VAR = re.compile(r"^[^.]+\.[^.]+\.\d+\.var$", re.IGNORECASE)


def is_well_named_var(name: str) -> bool:
    """Does ``name`` read as ``Creator.Package.Version.var``?"""
    return bool(_WELL_NAMED_VAR.match(name))


def _var_base_from_zip(zf: zipfile.ZipFile) -> str | None:
    """``Creator.Package`` from a top-level meta.json (any case, keys any case), or None when the
    archive is not a bare package -- another top-level .json makes it a scene bundle, which the
    archive lane installs. Raises HubInstallError for a meta.json whose names VaM would misparse
    (review of phase 5a, I3); the raw names are not echoed."""
    top = [i for i in zf.infolist() if "/" not in i.filename.strip("/") and not i.is_dir()]
    metas = [i for i in top if i.filename.lower() == "meta.json"]
    if len(metas) != 1:
        return None
    if any(i.filename.lower().endswith(".json") and i is not metas[0] for i in top):
        return None
    if metas[0].file_size > 1_000_000:
        return None
    try:
        meta = json.loads(zf.read(metas[0]).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(meta, dict):
        return None
    keys = {str(k).lower(): v for k, v in meta.items()}
    creator, package = keys.get("creatorname"), keys.get("packagename")
    if not isinstance(creator, str) or not isinstance(package, str):
        return None
    for field_name, value in (("creatorName", creator), ("packageName", package)):
        if not _VAR_NAME_PART.match(value.strip()) or value.strip() != value.strip(" "):
            raise HubInstallError(
                f"its meta.json {field_name} cannot name a .var file (a dot, a control or path "
                "character, or over 100 characters); rename the file by hand"
            )
    return f"{creator.strip()}.{package.strip()}"


def renamed_var_base(source: Path, *, vam_root: Path) -> str | None:
    """``Creator.Package`` when ``source`` is a .var saved under another name, else None
    (refusal audit phase 5, #36). The version is not in meta.json: the caller supplies it."""
    try:
        if not source.is_file() or source.stat().st_size > MAX_DOWNLOAD_BYTES:
            return None
        private = PrivateFiles(vam_root, HubInstallError)
        with private.open(source) as stream, zipfile.ZipFile(stream) as zf:
            return _var_base_from_zip(zf)
    except (OSError, zipfile.BadZipFile):
        return None


def install_renamed_var(
    source: Path,
    version: int,
    *,
    addon_dir: Path,
    ledger: InstallLedger | None = None,
    network: bool = False,
    replace: bool = False,
) -> tuple[InstallOutcome, str]:
    """Install a .var saved under another name as ``Creator.Package.<version>.var``, with every
    check a local .var gets. The file is read ONCE through one handle, and its name is taken from
    those same bytes (review of phase 5a, minor 5). Returns the outcome and the installed name."""
    check_local_path(str(source), network=network)
    private = PrivateFiles(addon_dir.parent, HubInstallError)
    private.check(source)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    with private.open(source) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise HubInstallError(f"{source.name} is not a regular file")
        data = handle.read(MAX_DOWNLOAD_BYTES + 1)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            base = _var_base_from_zip(zf)
    except zipfile.BadZipFile:
        base = None
    if base is None:
        raise HubInstallError(f"{source.name} is not a .var package (no meta.json naming one)")
    private.scan_package(data, "that source")
    filename = f"{base}.{version}.var"
    outcome = install_var_bytes(
        data,
        filename,
        addon_dir=addon_dir,
        source=f"{source.name}, renamed from its meta.json",
        ledger=ledger,
        from_hub=False,
        replace=replace,
    )
    return outcome, filename


def install_local_var(
    source: Path,
    *,
    addon_dir: Path,
    ledger: InstallLedger | None = None,
    network: bool = False,
    replace: bool = False,
) -> InstallOutcome:
    """Install a ``.var`` the user already has: the same checks as a download, no network.

    The path must be a full local one (:func:`check_local_path`), checked before anything touches
    it. The file is COPIED (the original stays), read ONCE through one handle with the size cap
    applied to that handle, validated as a real package, and placed with the never-overwrite rule
    (pre-launch spec section 4).
    """
    check_local_path(str(source), network=network)
    private = PrivateFiles(addon_dir.parent, HubInstallError)
    private.check(source)
    filename = _safe_filename(source.name, from_hub=False)
    if source.is_dir():
        raise HubInstallError(f"{source.name} is a folder, not a .var file")
    if not source.is_file():
        raise FileNotFoundError(str(source))
    with private.open(source) as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise HubInstallError(f"{source.name} is not a regular file")
        # Bounded: at most one byte over the cap is read, and install_var_bytes refuses that.
        data = handle.read(MAX_DOWNLOAD_BYTES + 1)
    if len(data) <= MAX_DOWNLOAD_BYTES:
        private.scan_package(data, "that source")
    return install_var_bytes(
        data,
        filename,
        addon_dir=addon_dir,
        source="a local file",
        ledger=ledger,
        from_hub=False,
        replace=replace,
    )


def install_var_bytes(
    data: bytes,
    filename: str,
    *,
    addon_dir: Path,
    source: str,
    ledger: InstallLedger | None = None,
    from_hub: bool = True,
    replace: bool = False,
) -> InstallOutcome:
    """Install a ``.var`` already in hand (a local file, or a file attached to a Hub resource).

    No Hub-declared size to compare against, so the checks are: a safe ``.var`` name, the size cap,
    a real package (a ZIP with ``meta.json``), and the never-overwrite placement.
    """
    filename = _safe_filename(filename, from_hub=from_hub)
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise HubInstallError(f"{filename} is over the {MAX_DOWNLOAD_BYTES}-byte limit")
    verify_var_payload(data)
    _require_package_meta(data, filename)
    key = filename.removesuffix(".var")
    package = HubPackage(key=key, filename=filename, file_size=len(data), download_url="")
    decision = InstallDecision(True, reason=f"{key!r} passed its checks ({source})")
    target, already, moved = _place_var(addon_dir, filename, data, replace=replace)
    if ledger is not None and not already:
        ledger.record_installed(key)
    return InstallOutcome(
        package,
        decision,
        installed=not already,
        path=str(target),
        downloaded_bytes=len(data),
        note=(
            "already installed (the same file); nothing was written"
            if already
            else "written; VaM still needs ONE batched package refresh to see it"
        ),
        already_installed=already,
        moved_aside=moved,
    )
