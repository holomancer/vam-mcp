# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Releases: fetching GitHub's latest one, comparing versions, and downloading what it lists.

BENCHMARKED AGAINST THE ECOSYSTEM, NOT A THREAT MODEL ON PAPER. **VPM** -- the most sophisticated
tool in this ecosystem, by VPB's author -- checks `api.github.com/repos/.../releases/latest`,
compares `tag_name`, and notifies. VPB, the same author's heavier tool, applies updates, verifying
each file against a checksum. This module is the one place vam-mcp talks to GitHub's releases; the
daily check (`update_check`), `vam-mcp update` and, later, the apply layer all call it.

WHAT THE UPDATE-CHANNEL SPEC (2026-11-27, sections 7.1 and 7.5) CHANGED HERE:

* The fetch reports the HTTP status and headers instead of hiding them. A 404 reads "no public
  release yet", a 304 "unchanged since the ETag we sent", and a 403/429 with GitHub's rate-limit
  headers "come back at". The old `url -> (bytes, status)` opener could do none of that, and its
  catch-all hid the 404.
* A release asset with no sha256 digest is never downloaded, let alone applied (decided). TLS to a
  known host stays necessary; it is no longer the whole story.
* Nothing from the network reaches a message except a version that passes :func:`parse_version`:
  a tag that is not a plain version is refused without being echoed, an asset with an odd name is
  left out, and an ETag that is not a plain header value is dropped. A refused URL (the release
  JSON's, a redirect's `Location`) and a transport's own text (`http.client.BadStatusLine` carries
  the server's status line) are never repeated either: fixed words, the detail in a debug line
  (G-066).

THE INSTALL HALVES ARE `plugin_update` (the DLL, swapped only while VaM is closed, under the
lease) and `update_apply` (the bundled hub, and the one update of both that `vam_mcp_update` and
`vam-mcp update --apply` run). This module fetches and decides.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
from http.client import HTTPMessage
from pathlib import Path
from typing import IO

from vam_mcp import USER_AGENT as USER_AGENT  # re-exported: the updater's own name for it
from vam_mcp.configure import plugin_dll_path
from vam_mcp.hub_install import require_https_host

logger = logging.getLogger(__name__)

#: The release this project publishes on. It MUST be an account this project controls: `update
#: --apply` installs what it downloads into BepInEx, where it runs inside VaM. It was
#: "vam-mcp/vam-mcp", an account nobody owned (audit 2026-11-12, 05-release-and-tests C1).
DEFAULT_REPO = "holomancer/vam-mcp"

#: Where the AUTOMATIC daily check looks: a repo, or "none" (no request at all). D-075: the owner
#: chose GitHub releases on this repository. A source checkout still makes no automatic request
#: (`update_check.skip_reason`), so a developer's hub and every test hub stay quiet. A typed
#: `vam-mcp update` asks `--repo` (default :data:`DEFAULT_REPO`): the person asked for it.
RELEASE_SOURCE: str = "holomancer/vam-mcp"

#: GitHub's "latest release" endpoint. HTTPS-only and host-checked, like every fetch here.
LATEST_RELEASE_URL = "https://api.github.com/repos/{repo}/releases/latest"

#: Hosts a release download may legitimately come from. GitHub redirects asset downloads to its own
#: object storage, so the list has to include those hosts or every real download is refused -- the
#: same redirect trap that made the Hub lane's host check decorative until it was applied per hop.
#: An asset's FIRST hop is held to more: its repository's own release download path on github.com
#: (G-078, `_require_release_download`).
RELEASE_HOSTS: tuple[str, ...] = (
    "api.github.com",
    "github.com",
    "githubusercontent.com",
)

#: The plugin DLL's asset name in a release.
ASSET_NAME = "VamMcpBridge.dll"

# USER_AGENT (imported above, shared with the Hub openers) identifies this client to GitHub.
# GitHub's docs say a User-Agent is REQUIRED -- but MEASURED 2026-07-30 against the live API,
# requests with urllib's default UA and with an EMPTY one both returned 200. So this is courtesy
# and future-proofing: it costs nothing, the documented contract asks for it, and it makes this
# client identifiable in GitHub's rate-limit accounting.

#: Bound on any answer: the release JSON or an asset. The DLL is ~150 KB and the package ~15 MB;
#: 64 MiB is far above any plausible build while still refusing to fill a disk if a server streams
#: forever.
MAX_ASSET_BYTES = 64 * 1024 * 1024

#: How long the release check and an asset download may take, in seconds (spec 7.1: the check's
#: 5 s keeps a slow GitHub from holding anything up; a download gets longer).
CHECK_TIMEOUT_S = 5.0
DOWNLOAD_TIMEOUT_S = 60.0

#: A version: an optional v, then one to four dot-separated parts of one to six ASCII digits. Six
#: digits and four parts are far above any real version and keep a hostile tag from reaching a
#: tool result as a wall of nines.
_VERSION = re.compile(r"[vV]?(\d{1,6}(?:\.\d{1,6}){0,3})", re.ASCII)

#: An asset name worth keeping: what our release workflow publishes, nothing that could be a path.
_ASSET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", re.ASCII)

#: An ETag we will send back: visible ASCII (and spaces), bounded. Anything else is dropped, so a
#: response cannot put a line break into our next request's headers or text into our state file.
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]{0,200}"', re.ASCII)

#: A tag or a file name in a release download's path: never "." or "..", nothing encoded.
_DOWNLOAD_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,199}", re.ASCII)

#: GitHub's digest field for an asset we may download: sha256, 64 hex digits.
_SHA256 = re.compile(r"sha256:([0-9a-fA-F]{64})", re.ASCII)


class UpdateError(RuntimeError):
    """An update could not be checked or applied. Written for a human at a terminal."""


class NoRelease(UpdateError):
    """GitHub answered 404: the repo has no published release (or is not public) yet."""

    def __init__(self) -> None:
        super().__init__("no public release yet")


class RateLimited(UpdateError):
    """GitHub's rate limit: come back at ``retry_at`` (epoch seconds on GITHUB's clock; 0 when it
    did not say). ``delay``: how long GitHub asked us to wait, in seconds, when the answer said
    it in a way no clock skew bends (`Retry-After`, or the reset minus the answer's own `Date`);
    None otherwise (G-065)."""

    def __init__(self, retry_at: float, delay: float | None = None) -> None:
        super().__init__("GitHub's rate limit was reached; try again later")
        self.retry_at = retry_at
        self.delay = delay


@dataclass(frozen=True)
class Response:
    """One HTTP answer, whatever its status: a 404 is an answer, not an exception."""

    status: int
    headers: Mapping[str, str]
    body: bytes

    def header(self, name: str) -> str:
        """A header's value, matched without regard to case ("" when absent)."""
        wanted = name.lower()
        for key, value in self.headers.items():
            if key.lower() == wanted:
                return value
        return ""


#: (url, request headers, timeout in seconds) -> the answer. Injected everywhere, so tests use a
#: fake or a local server and never the internet.
Fetch = Callable[[str, Mapping[str, str], float], Response]


@dataclass(frozen=True)
class ReleaseAsset:
    """One file a release lists, as GitHub describes it."""

    url: str
    size: int
    #: GitHub's own digest, e.g. ``sha256:<hex>``; None when the release does not publish one. Such
    #: an asset is listed, and never downloaded (:func:`download_verified`).
    digest: str | None
    #: The repository ("owner/name") whose release listed it: its download must start at that
    #: repository's own release download on github.com (G-078). `vam-mcp update --repo` names
    #: another, which the person chose; everything else is :data:`RELEASE_SOURCE`.
    repo: str = RELEASE_SOURCE


@dataclass(frozen=True)
class Release:
    """The latest release. ``version`` passed :func:`parse_version` and is in its plain form."""

    version: str
    assets: Mapping[str, ReleaseAsset] = field(default_factory=dict)
    etag: str = ""


@dataclass(frozen=True)
class UpdateCheck:
    """What a version check concluded. ``newer`` is None when the versions cannot be compared."""

    current: str
    latest: str
    newer: bool | None
    reason: str
    asset: ReleaseAsset | None


#: The plugin's `[BepInPlugin(guid, name, version)]` identity (bepinex/VamMcpBridge.cs). The update
#: check compares the release against the version THIS attribute carries in the installed DLL.
PLUGIN_GUID = "vam.mcp.bridge"
PLUGIN_NAME = "VaM MCP"


def _ser_string(s: str) -> bytes:
    """An ECMA-335 SerString with a one-byte length (II.23.3): enough for these short literals."""
    raw = s.encode("utf-8")
    if len(raw) >= 0x80:
        raise ValueError(f"too long for a one-byte SerString length: {s!r}")
    return bytes([len(raw)]) + raw


#: Prolog 0x0001, then the guid and name SerStrings: the start of the attribute's blob, after which
#: the version SerString follows. Measured byte for byte in the deployed build (2026-11-12).
_PLUGIN_ATTR_PREFIX = b"\x01\x00" + _ser_string(PLUGIN_GUID) + _ser_string(PLUGIN_NAME)
#: The same blob as builds before D-084 wrote it (name "VamMcpBridge"): a dev install from before
#: the rename, or a rollback to one, still reads its own version.
_LEGACY_PLUGIN_ATTR_PREFIX = b"\x01\x00" + _ser_string(PLUGIN_GUID) + _ser_string("VamMcpBridge")


def installed_plugin_version(vam_root: Path) -> str | None:
    """The version of the plugin DLL installed under ``vam_root``; None when none is installed.

    Audit 2026-11-12, P0-13 (05 I3): `update` compared the release with the HUB's version, a
    different number from the plugin's, so it nagged forever after updating (or never fired). Read
    from the DLL's own attribute blob, offline: `update --apply` needs VaM closed, so asking the
    running plugin is not an option. Raises when the file is there but carries no readable version:
    "cannot tell" is honest, a guessed number is not.
    """
    path = plugin_dll_path(vam_root)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UpdateError(f"cannot read the installed plugin {path}: {exc}") from exc
    version = plugin_version_of(data)
    if version is None:
        raise UpdateError(f"cannot read a {PLUGIN_NAME} version from {path}")
    return version


def plugin_version_of(data: bytes) -> str | None:
    """The version a plugin DLL's own `[BepInPlugin]` attribute carries, read from its bytes; None
    when they carry no readable one. The update channel reads a downloaded or staged DLL with it,
    so the bytes it installs are the version it says they are."""
    prefix = _PLUGIN_ATTR_PREFIX
    at = data.find(prefix)
    if at < 0:
        prefix = _LEGACY_PLUGIN_ATTR_PREFIX
        at = data.find(prefix)
    if at < 0:
        return None
    start = at + len(prefix)
    length = data[start] if start < len(data) else 0x80
    raw = data[start + 1 : start + 1 + length]
    if length >= 0x80 or len(raw) != length:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse_version(tag: str) -> tuple[int, ...] | None:
    """`v1.2.3` -> (1, 2, 3). None when the tag is not a plain numeric version.

    Returning None rather than guessing is the point: an unrecognised tag shape (`2026-07-30`,
    `nightly`, `v2.0-rc1`) must produce "I cannot tell", not a confident wrong ordering that either
    hides a real update or nags about a downgrade forever. ASCII digits only (`str.isdigit` also
    accepts superscripts and other scripts' digits), at most six per part and four parts.
    """
    m = _VERSION.fullmatch(tag.strip())
    if m is None:
        return None
    return tuple(int(part) for part in m.group(1).split("."))


def plain_version(tag: str) -> str | None:
    """The version in its plain form (`v01.2` -> `1.2`), or None when it is not one. The only
    shape of network text that may reach a tool result, the log or the bridge."""
    parts = parse_version(tag)
    return None if parts is None else ".".join(str(p) for p in parts)


def is_newer(current: str, latest: str) -> bool | None:
    """Is ``latest`` a higher version than ``current``? None when either cannot be parsed."""
    a, b = parse_version(current), parse_version(latest)
    if a is None or b is None:
        return None
    # Zero-pad so 1.2 and 1.2.0 compare equal rather than 1.2 sorting first.
    width = max(len(a), len(b))
    return b + (0,) * (width - len(b)) > a + (0,) * (width - len(a))


def _refused(detail: str) -> UpdateError:
    """A refused URL, in fixed words (G-066): the URL is the release JSON's or a redirect's
    `Location`, the network's text, so it goes to the debug log only. Keeps the shared check's
    reason ("non-HTTPS" or "outside" the hosts) without repeating the URL."""
    logger.debug("update: refused a URL: %s", detail)
    if "non-HTTPS" in detail:
        return UpdateError("refusing a non-HTTPS download URL from the release")
    if "release download" in detail:
        return UpdateError("refusing a download URL outside the repository's own release downloads")
    return UpdateError("refusing a download URL outside GitHub's own hosts")


def _require_release_host(url: str) -> None:
    require_https_host(url, RELEASE_HOSTS, fail=_refused)


def _require_release_download(url: str, repo: str) -> None:
    """G-078: an asset's FIRST hop is ``repo``'s own release download on github.com,
    `https://github.com/<repo>/releases/download/<tag>/<file>`, and nothing else: not another
    repository, not another page of this one, not the object-storage hosts a redirect may go to
    (those stay per-hop host-checked in :func:`release_fetch`). The digest still binds the bytes;
    this is defence in depth. GitHub's owner and repository names are case-insensitive."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        port = -1
    prefix = f"/{repo}/releases/download/".lower()
    path = parts.path
    rest = path[len(prefix) :].split("/") if path.lower().startswith(prefix) else []
    if (
        parts.scheme != "https"
        or parts.hostname != "github.com"
        or port is not None
        or parts.username is not None
        or parts.query
        or parts.fragment
        or len(rest) != 2
        or not all(_DOWNLOAD_SEGMENT.fullmatch(segment) for segment in rest)
    ):
        raise _refused(f"not a release download of {repo}: {url!r}")


def _check_url(url: str, hosts: Sequence[str], https_only: bool) -> None:
    """HTTPS to one of ``hosts``. ``https_only=False`` exists for the local-server tests only."""
    if https_only:
        require_https_host(url, hosts, fail=_refused)
        return
    hostname = urllib.parse.urlsplit(url).hostname or ""
    if hostname not in hosts:
        raise _refused(f"outside {', '.join(hosts)}: {url!r}")


def _answer_time(response: Response) -> float | None:
    """The answer's own `Date` (GitHub's clock), in epoch seconds; None when it has none."""
    raw = response.header("Date").strip()
    if not raw:
        return None
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.timestamp()


def _rate_limit(response: Response) -> RateLimited | None:
    """A 403/429 that is a rate limit, with when to come back; None when it is not one.

    G-065: `X-RateLimit-Reset` is an epoch on GitHub's clock, so compared with this PC's it is off
    by however far the two disagree (an hour fast, and the reset always looked past). `Retry-After`
    is a wait, and a reset minus the answer's `Date` is one too: both bend to no clock."""
    after = response.header("Retry-After").strip()
    if after.isascii() and after.isdigit():
        return RateLimited(time.time() + float(after), delay=float(after))
    reset = response.header("X-RateLimit-Reset").strip()
    if reset.isascii() and reset.isdigit():
        sent = _answer_time(response)
        delay = max(float(reset) - sent, 0.0) if sent is not None else None
        return RateLimited(float(reset), delay=delay)
    if response.status == 429 or response.header("X-RateLimit-Remaining").strip() == "0":
        return RateLimited(0.0)
    return None


def _parse_assets(entries: object, repo: str) -> dict[str, ReleaseAsset]:
    """Every asset with a plain name and a download url; the rest are left out, unechoed."""
    out: dict[str, ReleaseAsset] = {}
    if not isinstance(entries, list):
        return out
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name, url = entry.get("name"), entry.get("browser_download_url")
        if not isinstance(name, str) or not _ASSET_NAME.fullmatch(name):
            continue
        if not isinstance(url, str) or not url:
            continue
        size = entry.get("size")
        digest = entry.get("digest")
        out[name] = ReleaseAsset(
            url=url,
            size=size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else 0,
            digest=digest if isinstance(digest, str) and digest.strip() else None,
            repo=repo,
        )
    return out


#: The API's own self-link for a release: `https://api.github.com/repos/<owner>/<name>/releases/<id>`.
#: GitHub's owner names are letters, digits and single hyphens; a repository's name adds `.` and
#: `_`, but is never `.` or `..`.
_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_NAME = r"[A-Za-z0-9_.-]{1,100}"
_SELF_LINK = re.compile(
    rf"https://api\.github\.com/repos/({_OWNER})/({_NAME})/releases/[0-9]{{1,20}}", re.ASCII
)
_REPO = re.compile(rf"({_OWNER})/({_NAME})", re.ASCII)


def valid_repo(repo: object) -> bool:
    """Is ``repo`` a repository name ("owner/name") in GitHub's shape? The one gate for a repo the
    API answer names (:func:`_answer_repo`) and one read back from the daily check's cache
    (`update_check.read_state`, G-078), so the two cannot drift apart (evidence rule 11)."""
    m = _REPO.fullmatch(repo) if isinstance(repo, str) else None
    return m is not None and m.group(2) not in (".", "..")


def _answer_repo(doc: Mapping[str, object]) -> str | None:
    """The repository ("owner/name") the release answer ITSELF names, from its `url`, the API's
    self-link; None when that is missing or not the exact API shape.

    #312 review, I1: after a rename or transfer GitHub 301s the API from the old name to the new
    one, and the release's assets name the NEW owner: binding them to the name asked refused every
    apply. Why `url` and not the alternatives: the final URL after redirects would need the
    transport to report it through every Fetch; `html_url` is a page link whose last part is the
    tag; `url` is a fixed shape on the API host, in GitHub's canonical spelling. The sha256 comes
    from the same answer, so binding to the name it gives is no weaker."""
    link = doc.get("url")
    m = _SELF_LINK.fullmatch(link) if isinstance(link, str) else None
    if m is None:
        return None
    repo = f"{m.group(1)}/{m.group(2)}"
    return repo if valid_repo(repo) else None


def parse_release(payload: bytes, *, etag: str = "", repo: str = RELEASE_SOURCE) -> Release:
    """A `releases/latest` body as a :class:`Release`. Refuses a tag that is not a plain version,
    without repeating it: network text never reaches a message. Every asset's download is bound
    to the repository the answer names (:func:`_answer_repo`, a rename or transfer), else to
    ``repo``, the one it was asked of (G-078)."""
    try:
        doc = json.loads(payload)
    except ValueError as exc:
        raise UpdateError("GitHub's response was not JSON") from exc
    if not isinstance(doc, dict):
        raise UpdateError("GitHub's response was not a release object")
    tag = doc.get("tag_name")
    version = plain_version(tag) if isinstance(tag, str) else None
    if version is None:
        raise UpdateError("the latest release's tag is not a plain version number")
    return Release(
        version=version,
        assets=_parse_assets(doc.get("assets"), _answer_repo(doc) or repo),
        etag=etag if valid_etag(etag) else "",
    )


def valid_etag(etag: str) -> bool:
    """Is this an ETag we may store and send back? A quoted (optionally weak) visible-ASCII
    value, bounded; anything else is dropped rather than repeated."""
    return _ETAG.fullmatch(etag) is not None


def fetch_latest(
    fetch: Fetch, *, etag: str = "", timeout: float = CHECK_TIMEOUT_S, repo: str = DEFAULT_REPO
) -> Release | None:
    """The latest release, or None when GitHub says it is unchanged since ``etag`` (304).

    Raises :class:`NoRelease` on a 404, :class:`RateLimited` on a rate limit, and
    :class:`UpdateError` on anything else that is not a usable 200.
    """
    url = LATEST_RELEASE_URL.format(repo=repo)
    _require_release_host(url)
    headers = {"Accept": "application/vnd.github+json"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        response = fetch(url, headers, timeout)
    except UpdateError:
        raise
    except Exception as exc:  # noqa: BLE001 - any transport failure is one reportable outcome
        # G-066: a transport's text can be the server's own (BadStatusLine carries its status
        # line), so the message names only the exception's type; the rest is a debug line.
        logger.debug("update: the release check failed", exc_info=True)
        raise UpdateError(
            f"could not reach GitHub to check for updates ({type(exc).__name__})"
        ) from None
    if response.status == 304:
        return None
    if response.status == 404:
        raise NoRelease()
    if response.status in (403, 429):
        limited = _rate_limit(response)
        if limited is not None:
            raise limited
    if response.status != 200:
        raise UpdateError(f"GitHub answered {response.status} to the release check")
    return parse_release(response.body, etag=response.header("ETag").strip(), repo=repo)


def check_for_update(*, current: str, fetch: Fetch, repo: str = DEFAULT_REPO) -> UpdateCheck:
    """Ask GitHub for the latest release and compare it with ``current``."""
    release = fetch_latest(fetch, repo=repo)
    if release is None:  # a 304 needs an ETag, and none was sent
        raise UpdateError("GitHub answered 304 to a request that sent no ETag")
    return check_release(current, release)


def check_release(current: str, release: Release) -> UpdateCheck:
    """Compare ``current`` (the installed plugin's version) with a release already fetched."""
    newer = is_newer(current, release.version)
    if newer is None:
        reason = f"cannot compare {current!r} with release {release.version}; see the releases page"
    elif newer:
        reason = f"update available: {current} -> {release.version}"
    else:
        reason = f"up to date ({current}; latest release is {release.version})"
    return UpdateCheck(
        current=current,
        latest=release.version,
        newer=newer,
        reason=reason,
        asset=release.assets.get(ASSET_NAME),
    )


def declared_sha256(asset: ReleaseAsset) -> str | None:
    """The sha256 the release declares for ``asset``, as 64 lowercase hex digits; None when it
    declares none (such an asset is never downloaded)."""
    m = _SHA256.fullmatch(asset.digest or "")
    return m.group(1).lower() if m is not None else None


def download_verified(asset: ReleaseAsset, fetch: Fetch) -> bytes:
    """Fetch ``asset`` and check it against what the release DECLARED: status, size, sha256.

    An asset without a sha256 digest is refused BEFORE any request (spec 7.5, decided): the digest
    is what proves the bytes are the ones the release listed, so without one there is nothing to
    check them against.
    """
    m = _SHA256.fullmatch(asset.digest or "")
    if m is None:
        raise UpdateError(
            "the release publishes no sha256 digest for this file, so it cannot be verified and "
            "is not downloaded"
        )
    expected = m.group(1).lower()
    _require_release_host(asset.url)
    _require_release_download(asset.url, asset.repo)
    try:
        response = fetch(asset.url, {}, DOWNLOAD_TIMEOUT_S)
    except UpdateError:
        raise
    except Exception as exc:  # noqa: BLE001 - any transport failure is one reportable outcome
        # G-066: neither the URL (the release JSON's) nor the transport's text is repeated.
        logger.debug("update: a download failed", exc_info=True)
        raise UpdateError(f"could not download the release's file ({type(exc).__name__})") from None
    if response.status != 200:
        raise UpdateError(f"GitHub answered {response.status} for the release's file")
    data = response.body
    if asset.size and len(data) != asset.size:
        raise UpdateError(
            f"downloaded {len(data)} bytes but the release declares {asset.size}; refusing a "
            "truncated or substituted file"
        )
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise UpdateError(
            f"digest mismatch: the release published sha256:{expected} but the download is "
            f"sha256:{actual}. The file was corrupted in transit or tampered with; nothing was "
            "installed."
        )
    return data


def _read_bounded(stream: IO[bytes]) -> bytes:
    data = stream.read(MAX_ASSET_BYTES + 1)
    if len(data) > MAX_ASSET_BYTES:
        raise UpdateError(f"download exceeded {MAX_ASSET_BYTES} bytes; nothing was kept")
    return data


def release_fetch(*, hosts: Sequence[str] = RELEASE_HOSTS, https_only: bool = True) -> Fetch:
    """The real :data:`Fetch`: urllib, host-checked on the initial URL AND on every redirect.

    The redirect check is not optional: GitHub serves an asset by redirecting to its object
    storage, so a check applied only to the first URL would be applied to the one URL the bytes
    never come from -- the exact defect a review found in the Hub lane. An HTTP error status is an
    answer (:class:`Response`), not an exception. ``hosts`` and ``https_only`` exist so the tests
    can run it against a local server; production code passes neither.
    """

    class _ValidatingRedirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self,
            req: urllib.request.Request,
            fp: IO[bytes],
            code: int,
            msg: str,
            headers: HTTPMessage,
            newurl: str,
        ) -> urllib.request.Request | None:
            _check_url(newurl, hosts, https_only)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(_ValidatingRedirects())
    # An explicit User-Agent, which GitHub's docs ask for; the caller adds Accept / If-None-Match.
    opener.addheaders = [("User-Agent", USER_AGENT)]

    def _fetch(url: str, headers: Mapping[str, str], timeout: float) -> Response:
        _check_url(url, hosts, https_only)
        request = urllib.request.Request(url, headers=dict(headers))
        try:
            with opener.open(request, timeout=timeout) as resp:  # noqa: S310 - checked above
                body = _read_bounded(resp)
                return Response(int(resp.status), dict(resp.headers.items()), body)
        except urllib.error.HTTPError as exc:
            with exc:
                body = _read_bounded(exc) if exc.fp is not None else b""
                return Response(int(exc.code), dict(exc.headers.items()), body)

    return _fetch
