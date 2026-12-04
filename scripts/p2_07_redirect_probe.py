# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-07 follow-up: WHERE does the Hub actually serve package bytes from?

The first real install attempt (2026-07-30) was refused by our own guard:

    HubInstallError: refusing a download url outside hub.virtamate.com:
    'https://1424104733.rsc.cdn77.org/internal_data/attachments/610/610848-....data'

That is the guard working, not a bug -- but it makes the lane unable to install ANYTHING, so the
question is whether the CDN is an exception or the rule. This probe answers it WITHOUT downloading
a payload and WITHOUT needing VaM: it asks the API for each package's declared downloadUrl, then
follows the request only as far as the first Location header and stops.

WHY THIS MATTERS TO D-021: the ruling's premise is that TLS to hub.virtamate.com is the whole
authenticity story. If the bytes come from a third-party CDN, that sentence needs restating -- not
necessarily rejecting, since the redirect itself is authenticated by hub.virtamate.com TLS and the
Hub is naming its own CDN over that authenticated channel. But it is a change to a RULED decision,
so it is recorded here for a human rather than patched into the allowlist.

PREDICTIONS, fixed before the run:
  1. The API's declared downloadUrl is on hub.virtamate.com for every package (it was in the
     2026-07-28 field evidence, and a changed API would be a different story than a redirect).
  2. Fetching it answers 3xx with a Location on a host that is NOT hub.virtamate.com.
  3. It does so for EVERY package, not just a new one -- if only new uploads redirect, the lane
     works for older content and the finding is much narrower.
  REFUTING: if some packages serve directly, the host assertion is not a total block and P2-07
  could be graded on one of those instead.
"""

from __future__ import annotations

import http.cookiejar
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from vam_mcp.hub_install import HUB_HOST, consent_opener, query_package  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"

#: A spread on purpose: a 2 KB upload from this week, a mid-size one, and a long-established
#: plugin. If age or size changed the answer, this set would show it.
PACKAGES = [
    "EWiz.BringAtomToFront.latest",
    "Mxx.SIMTexturePainter.latest",
    "JustADude.Woofer.latest",
    "AcidBubbles.Timeline.latest",
    "MacGruber.Life.latest",
]


class _StopAtRedirect(urllib.request.HTTPRedirectHandler):
    """Record the first Location and refuse to follow it.

    Following would download the payload, which this probe has no reason to do -- the question is
    the HOP, not the bytes.
    """

    def __init__(self) -> None:
        self.hops: list[dict[str, Any]] = []

    def redirect_request(  # type: ignore[no-untyped-def] # noqa: ANN001, ANN201
        self, req, fp, code, msg, headers, newurl
    ):
        self.hops.append({"status": code, "location": newurl})
        raise urllib.error.HTTPError(newurl, code, "stopped by probe", headers, None)


def _consent_jar() -> http.cookiejar.CookieJar:
    """The Hub gates downloads on a consent COOKIE -- see hub_install.consent_opener."""
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(
        http.cookiejar.Cookie(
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


def trace(url: str) -> dict[str, Any]:
    handler = _StopAtRedirect()
    opener = urllib.request.build_opener(
        handler, urllib.request.HTTPCookieProcessor(_consent_jar())
    )
    try:
        with opener.open(url, timeout=30) as resp:
            return {
                "redirected": False,
                "status": resp.status,
                "declaredLength": resp.headers.get("Content-Length"),
            }
    except urllib.error.HTTPError as exc:
        if handler.hops:
            hop = handler.hops[0]
            host = urllib.parse.urlparse(str(hop["location"])).netloc
            return {"redirected": True, "status": hop["status"], "host": host}
        return {"redirected": False, "status": exc.code, "error": str(exc)}


def main() -> int:
    out: dict[str, Any] = {"packages": [], "checks": []}
    opener = consent_opener()

    for name in PACKAGES:
        pkg = query_package(name, opener=opener)
        if pkg is None:
            out["packages"].append({"name": name, "onHub": False})
            continue
        api_host = urllib.parse.urlparse(pkg.download_url).netloc
        hop = trace(pkg.download_url)
        row = {
            "name": name,
            "onHub": True,
            "apiHost": api_host,
            "fileSize": pkg.file_size,
            "hop": hop,
        }
        out["packages"].append(row)
        where = (
            f"{hop.get('status')} -> {hop.get('host')}"
            if hop.get("redirected")
            else f"direct ({hop.get('status')})"
        )
        print(f"{name:<34} api={api_host:<20} {where}", flush=True)

    known = [p for p in out["packages"] if p.get("onHub")]
    api_all_hub = bool(known) and all(p["apiHost"] == HUB_HOST for p in known)
    redirected = [p for p in known if p["hop"].get("redirected")]
    offhost = [p for p in redirected if p["hop"].get("host") != HUB_HOST]

    out["checks"] = [
        {
            "check": "the_API_still_declares_every_downloadUrl_on_the_hub_host",
            "passed": api_all_hub,
        },
        {
            "check": "the_download_REDIRECTS_off_host_for_EVERY_package_not_just_new_ones",
            "passed": bool(known) and len(offhost) == len(known),
            "detail": {"offHost": len(offhost), "known": len(known)},
        },
    ]
    out["cdnHosts"] = sorted({str(p["hop"].get("host")) for p in offhost})
    # NOT a pass/fail: the lane being totally blocked is the FINDING, and grading it "failed" would
    # invite fixing it by widening the allowlist. That is a human's call -- see D-021.
    out["verdict"] = (
        "EVERY measured package redirects off hub.virtamate.com, so the host assertion blocks the "
        "whole install lane. Fail-closed and deliberate; widening it changes D-021's premise."
        if known and len(offhost) == len(known)
        else "MIXED -- some packages serve directly; see rows."
    )

    for entry in out["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    print(out["verdict"], flush=True)

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE / "p2-07-cdn-redirect-2026-07-30.json"
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=2, default=str)
    print("evidence -> " + str(path), flush=True)
    return 0 if all(c["passed"] for c in out["checks"]) else 1


if __name__ == "__main__":
    sys.exit(main())
