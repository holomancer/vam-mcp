"""P2-07: the Hub install LANE -- the production caller `install_guard` never had.

`install_guard` has been pure policy since P1-23, and the absence of a caller is exactly how a guard
that refused EVERY real Hub install went unnoticed for months. These tests drive the lane end to
end with an INJECTED opener, so every path -- including the refusals and the atomic write -- is
exercised without a byte crossing the network.
"""

from __future__ import annotations

import io
import json
import lzma
import struct
import zipfile
import zlib
from http.client import HTTPMessage
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.hub_install import (
    HUB_API,
    HUB_HOST,
    HubInstallError,
    HubPackage,
    Opener,
    _safe_filename,
    _write_new_file,
    consent_opener,
    install_package,
    query_package,
    verify_var_payload,
)
from vam_mcp.install_guard import InstallDenial, InstallLedger

PKG = "RunRudolf.AlternativeFuta.latest"
URL = f"https://{HUB_HOST}/resources/1/version/2/download?file=3"


def _a_real_var(meta: dict[str, object] | None = None) -> bytes:
    """A MINIMAL but GENUINE .var: a zip carrying meta.json.

    This fixture used to be a blob that LOOKS like a zip (right magic bytes) and is not one. Adding
    the structure check turned every success-path test red, which is the fixture being corrected by
    the code rather than the reverse: the lane was being proven able to install something VaM could
    never load. A fake kinder than reality hides exactly the failure the check exists to catch.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("meta.json", json.dumps(meta or {"licenseType": "CC BY"}))
    return buf.getvalue()


BODY = _a_real_var()


def api_response(**overrides: object) -> bytes:
    entry = {
        "filename": "RunRudolf.AlternativeFuta.9.var",
        "file_size": str(len(BODY)),
        "licenseType": "CC BY",
        "package_id": "123",
        "resource_id": "456",
        "username": "RunRudolf",
        "downloadUrl": URL,
    }
    entry.update(overrides)  # type: ignore[arg-type]
    return json.dumps({"packages": {PKG: entry}}).encode("utf-8")


def opener_for(api: bytes = b"", blob: bytes = BODY, status: int = 200) -> Opener:
    def _open(url: str) -> tuple[bytes, int]:
        return (api if "api.php" in url else blob), status

    return _open


def a_package(**kw: object) -> HubPackage:
    base: dict[str, object] = {
        "key": PKG,
        "filename": "RunRudolf.AlternativeFuta.9.var",
        "file_size": len(BODY),
        "download_url": URL,
    }
    base.update(kw)
    return HubPackage(**base)  # type: ignore[arg-type]


# --- the API query --------------------------------------------------------------------------------


def test_query_reads_the_fields_the_api_ACTUALLY_publishes() -> None:
    # Pinned against docs/evidence/hub-api-fields-2026-07-28.json: downloadUrl, file_size, filename,
    # licenseType, package_id, resource_id, username -- and NO hash of any kind, which is the whole
    # reason D-021 ruled size+TLS.
    pkg = query_package(PKG, opener=opener_for(api=api_response()))
    assert pkg is not None
    assert pkg.filename == "RunRudolf.AlternativeFuta.9.var"
    assert pkg.file_size == len(BODY)
    assert pkg.download_url == URL


def test_a_package_the_hub_does_not_know_is_NONE_not_an_error() -> None:
    # "Not on the Hub" is a real answer a caller needs, distinct from a lane failure.
    empty = json.dumps({"packages": {}}).encode("utf-8")
    assert query_package(PKG, opener=opener_for(api=empty)) is None


def test_the_hubs_literal_NULL_STRINGS_read_as_NOT_FOUND() -> None:
    # MEASURED AGAINST THE LIVE API, 2026-07-29. The Hub answers an unknown package with the STRING
    # "null" in every field rather than omitting them, and "null" is truthy -- so the first version
    # of this parser handed back a real HubPackage with filename "null" and size 0, which then
    # failed later and more confusingly instead of answering the question that was asked.
    body = json.dumps(
        {
            "packages": {
                PKG: {
                    "filename": "null",
                    "file_size": "null",
                    "licenseType": "null",
                    "downloadUrl": "null",
                }
            }
        }
    ).encode("utf-8")
    assert query_package(PKG, opener=opener_for(api=body)) is None


def test_a_non_json_api_response_is_a_lane_ERROR() -> None:
    with pytest.raises(HubInstallError):
        query_package(PKG, opener=opener_for(api=b"<html>nope</html>"))


# --- the gate runs BEFORE anything is written -----------------------------------------------------


def test_a_SIZE_MISMATCH_is_downloaded_but_NOTHING_IS_WRITTEN(tmp_path: Path) -> None:
    # A real package that is not the size the Hub declared. It can only be judged after the bytes
    # arrive, so this one DOES download -- and must still leave the install directory untouched.
    # (A truncated ZIP is not a readable package at all, which is the "would not serve" case.)
    out = install_package(
        a_package(file_size=len(BODY) + 3),
        addon_dir=tmp_path,
        opener=opener_for(),
    )
    assert not out.installed
    assert out.decision.denial is InstallDenial.SIZE_MISMATCH
    assert out.downloaded_bytes == len(BODY)
    assert list(tmp_path.iterdir()) == []


def test_a_failing_SCAN_hook_still_writes_nothing(tmp_path: Path) -> None:
    out = install_package(
        a_package(),
        addon_dir=tmp_path,
        opener=opener_for(),
        scan=lambda: False,
    )
    assert not out.installed
    assert out.decision.denial is InstallDenial.SCAN_FAILED
    assert list(tmp_path.iterdir()) == []


# --- the success path -----------------------------------------------------------------------------


def test_an_AUTHORIZED_install_lands_the_var_and_leaves_NO_partial(tmp_path: Path) -> None:
    ledger = InstallLedger()
    out = install_package(
        a_package(),
        addon_dir=tmp_path,
        opener=opener_for(),
        ledger=ledger,
    )
    assert out.installed
    target = tmp_path / "RunRudolf.AlternativeFuta.9.var"
    assert target.read_bytes() == BODY
    # The .part temp must be gone -- VaM scans this directory, and a leftover partial is the
    # hardest failure to diagnose.
    assert [p.name for p in tmp_path.iterdir()] == ["RunRudolf.AlternativeFuta.9.var"]
    # INSTALLED but INERT: install != enable != trust.
    assert ledger.is_installed(PKG)
    assert not ledger.is_enabled(PKG)


def test_the_reply_says_a_REFRESH_is_still_needed(tmp_path: Path) -> None:
    # Writing the file does not make VaM see it. Saying so is the difference between an honest
    # outcome and one a caller reads as "done".
    out = install_package(a_package(), addon_dir=tmp_path, opener=opener_for())
    assert "refresh" in out.note


# --- the network inputs are treated as untrusted --------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "../../evil.var",
        "sub/dir/evil.var",
        "sub\\dir\\evil.var",
        "notavar.zip",
    ],
)
def test_a_HOSTILE_FILENAME_from_the_api_is_REFUSED(tmp_path: Path, bad: str) -> None:
    # The filename decides where bytes land, so it is untrusted input from the network. Refusing
    # beats sanitising: a name needing sanitisation is not one the Hub would legitimately send.
    with pytest.raises(HubInstallError):
        install_package(
            a_package(filename=bad),
            addon_dir=tmp_path,
            opener=opener_for(),
        )
    assert list(tmp_path.iterdir()) == []


def test_the_CONSENT_OPENER_refuses_a_non_https_or_off_host_url() -> None:
    # TLS to hub.virtamate.com is the WHOLE authenticity story (D-021: there is no hash), so a
    # plain-HTTP or off-host url would remove the one control the model rests on.
    from vam_mcp.hub_install import _check_https

    _check_https(URL)  # the legitimate case must pass, or the check proves nothing
    for bad in (
        f"http://{HUB_HOST}/x.var",
        "https://evil.example.com/x.var",
        f"https://{HUB_HOST}.evil.com/x.var",
    ):
        with pytest.raises(HubInstallError):
            _check_https(bad)


class TestTheInstallConsentSwitchIsGone:
    """D-048: VAM_MCP_ALLOW_HUB_INSTALL (P2-21) is removed. The install tool is open-world, so the
    user's MCP client asks before it; that prompt is the human gate, and no server switch
    remains."""

    def test_the_switch_and_its_loader_no_longer_exist(self) -> None:
        from vam_mcp import operator_config

        assert not hasattr(operator_config, "ENV_ALLOW_HUB_INSTALL")
        assert not hasattr(operator_config, "load_install_consent")


def _installed_handlers(opener: object) -> list[object]:
    """The urllib handlers the REAL opener carries.

    `consent_opener` returns a closure, so the handlers are reached through its cell contents. Doing
    it this way keeps the test on the actual production object instead of rebuilding a lookalike --
    the reason the redirect hole survived was that every test used an injected opener and none of
    them ever touched this function.
    """
    import urllib.request as ur

    for cell in getattr(opener, "__closure__", None) or ():
        value = cell.cell_contents
        if isinstance(value, ur.OpenerDirector):
            return list(value.handlers)  # type: ignore[attr-defined]
    return []


def _installed_cookiejar(opener: object) -> Any:
    """The cookie jar the REAL opener carries, reached the same way as its handlers."""
    import urllib.request as ur

    for handler in _installed_handlers(opener):
        if isinstance(handler, ur.HTTPCookieProcessor):
            return handler.cookiejar
    return None


class _FakeResponse:
    """Just enough of an HTTP response for the real `_open` closure to run against."""

    def __init__(self, content_type: str, body: bytes = b"") -> None:
        self.headers = HTTPMessage()
        self.headers["Content-Type"] = content_type
        self.status = 200
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class TestP221ReviewFindings:
    """Defects a security review found in the first cut, each pinned so it cannot come back."""

    def test_a_PLAIN_HTTP_redirect_is_REFUSED_before_it_is_followed(self) -> None:
        # THE DEFECT THIS PINS: `_check_https` ran once on the API-declared URL, and urllib's
        # default handler then followed `Location` anywhere, to any scheme -- while this module's
        # own docstring records that the Hub bounces EVERY real download through a redirect. So the
        # check applied to the one URL the bytes never come from. This drives the REAL opener.
        #
        # WHAT THIS TEST USED TO ASSERT, and why it changed: it required the redirect to stay on
        # hub.virtamate.com. That was right under D-021 as first written, and it is exactly what
        # refused the first genuine download this lane ever attempted -- the Hub 303s to a CDN. The
        # user ruled the Hub may pick its own CDN, so the HOST is no longer asserted. The SCHEME
        # still is, and that is what this test now guards: bytes are never fetched in the clear.
        import urllib.request as ur

        opener = consent_opener()
        redirect_handlers = [
            h for h in _installed_handlers(opener) if isinstance(h, ur.HTTPRedirectHandler)
        ]
        assert redirect_handlers, "the opener must carry a redirect handler at all"
        req = ur.Request("https://hub.virtamate.com/dl/x.var")
        with pytest.raises(HubInstallError, match="not HTTPS"):
            redirect_handlers[0].redirect_request(
                req,
                io.BytesIO(b""),  # redirect_request never reads the body
                302,
                "Found",
                HTTPMessage(),
                "http://cdn.example.com/x.var",
            )

    def test_a_redirect_to_the_Hubs_CDN_IS_followed(self) -> None:
        # The measured reality, now pinned so a future "tighten the host check" cannot silently
        # kill every download again: hub.virtamate.com 303s to a CDN host it chooses.
        import urllib.request as ur

        opener = consent_opener()
        handler = next(
            h for h in _installed_handlers(opener) if isinstance(h, ur.HTTPRedirectHandler)
        )
        req = ur.Request("https://hub.virtamate.com/dl/x.var")
        out = handler.redirect_request(
            req,
            io.BytesIO(b""),
            303,
            "See Other",
            HTTPMessage(),
            "https://1424104733.rsc.cdn77.org/internal_data/attachments/610/610848-abc.data",
        )
        assert out is not None

    def test_the_consent_COOKIE_does_NOT_follow_the_redirect_to_the_CDN(self) -> None:
        # The credential must not cross the hop. The cookie is domain-scoped to the Hub, which is
        # what keeps it off a third-party host -- a bare `Cookie:` header would have leaked it,
        # and now that the hop legitimately leaves the Hub this is load-bearing rather than
        # incidental. VPM scopes it the same way.
        import urllib.request as ur

        jar = _installed_cookiejar(consent_opener())
        assert jar is not None, "the opener must carry the consent cookie in a jar"

        to_cdn = ur.Request("https://1424104733.rsc.cdn77.org/internal_data/attachments/x.data")
        jar.add_cookie_header(to_cdn)
        assert to_cdn.get_header("Cookie") is None

        to_hub = ur.Request("https://hub.virtamate.com/dl/x.var")
        jar.add_cookie_header(to_hub)
        assert "vamhubconsent=yes" in (to_hub.get_header("Cookie") or "")

    def test_an_HTML_body_is_REFUSED_as_a_package(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A login wall, age gate or error page arrives with HTTP 200 and a plausible length.
        # Adopted from VPM, which checks content-type for exactly this. Driven through the REAL
        # `_open` closure with only the transport faked, because a test of an extracted helper
        # would leave the wiring unproven -- which is how the redirect hole survived.
        import urllib.request as ur

        monkeypatch.setattr(
            ur.OpenerDirector,
            "open",
            lambda *_a, **_k: _FakeResponse("text/html; charset=utf-8", b"<html>login</html>"),
        )
        with pytest.raises(HubInstallError, match="web page, not a package"):
            consent_opener()("https://hub.virtamate.com/dl/x.var")

    def test_the_API_may_answer_text_html_because_it_ACTUALLY_DOES(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # MEASURED 2026-07-30 against the live Hub, after the HTML check broke the API query on its
        # first live run: `findPackages` answers `text/html; charset=UTF-8` with a JSON BODY, while
        # the download answers `application/octet-stream`. So content-type is meaningful for the
        # payload and meaningless for the API, and the check is scoped to package fetches. Without
        # this test the scope is one refactor away from being lost again.
        import urllib.request as ur

        monkeypatch.setattr(
            ur.OpenerDirector,
            "open",
            lambda *_a, **_k: _FakeResponse("text/html; charset=UTF-8", b'{"packages":{}}'),
        )
        data, status = consent_opener()(HUB_API + "?source=VaM&action=findPackages&packages=X")
        assert data == b'{"packages":{}}'
        assert status == 200

    def test_a_NON_html_body_still_passes_through(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The fix must not break the default: a real package body is untouched by the new check.
        import urllib.request as ur

        monkeypatch.setattr(
            ur.OpenerDirector,
            "open",
            lambda *_a, **_k: _FakeResponse("application/octet-stream", b"PK\x03\x04payload"),
        )
        data, status = consent_opener()("https://hub.virtamate.com/dl/x.var")
        assert data == b"PK\x03\x04payload"
        assert status == 200

    def test_a_payload_that_is_NOT_a_var_is_REFUSED(self) -> None:
        with pytest.raises(HubInstallError, match="not a readable .var archive"):
            verify_var_payload(b"this is not a zip file at all")

    def test_a_ZIP_WITHOUT_meta_json_is_REFUSED(self) -> None:
        # A valid archive is not a valid PACKAGE -- the distinction VPM's check exists to make.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Custom/Scripts/thing.cs", "// not a package")
        with pytest.raises(HubInstallError, match="no meta.json"):
            verify_var_payload(buf.getvalue())

    def test_a_REAL_var_shape_PASSES_so_the_check_is_achievable(self) -> None:
        # A check that could not accept the real artifact is not a check, it is a wall.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("meta.json", '{"licenseType":"CC BY"}')
        verify_var_payload(buf.getvalue())

    def test_INSTALL_refuses_a_non_var_payload_and_writes_NOTHING(self, tmp_path: Path) -> None:
        # THE WIRING, not just the function. Testing `verify_var_payload` alone would leave
        # `install_package` free to never call it -- and a mutation deleting the call killed no
        # test until this existed. The payload is the DECLARED SIZE, so the size gate passes and
        # structure is provably what refuses.
        blob = b"x" * 64
        with pytest.raises(HubInstallError, match="would not serve"):
            install_package(
                a_package(file_size=len(blob)),
                addon_dir=tmp_path,
                opener=lambda _url: (blob, 200),
            )
        assert list(tmp_path.iterdir()) == []  # refused before anything was written

    def test_a_redirect_that_STAYS_on_the_Hub_is_still_followed(self) -> None:
        # The legitimate case, in the same breath: the Hub's own redirect must keep working, or the
        # fix would have broken every real download while looking secure.
        import urllib.request as ur

        opener = consent_opener()
        handler = next(
            h for h in _installed_handlers(opener) if isinstance(h, ur.HTTPRedirectHandler)
        )
        req = ur.Request("https://hub.virtamate.com/citizenx/api.php")
        out = handler.redirect_request(
            req,
            io.BytesIO(b""),  # redirect_request never reads the body
            302,
            "Found",
            HTTPMessage(),
            "https://hub.virtamate.com/dl/real.var",
        )
        assert out is not None

    def test_a_DISK_failure_on_the_write_becomes_a_TYPED_lane_error(self, tmp_path: Path) -> None:
        # A bare OSError from the write escaped the caller's `except HubInstallError` and would have
        # been the only outcome in the install path with no typed category. Staged by making the
        # addon dir a FILE, so mkdir cannot create it.
        blocker = tmp_path / "AddonPackages"
        blocker.write_text("not a directory", encoding="utf-8")
        pkg = HubPackage(
            key="Foo.Bar",
            filename="Foo.Bar.1.var",
            file_size=len(BODY),
            download_url="https://hub.virtamate.com/dl/Foo.Bar.1.var",
        )
        with pytest.raises(HubInstallError, match="could not create"):
            install_package(
                pkg,
                addon_dir=blocker,
                opener=lambda _url: (BODY, 200),
            )


class TestP222FilesystemHardening:
    """The two I/O findings from P2-21's review, each pinned so it cannot regress."""

    @pytest.mark.parametrize("name", ["con.var", "NUL.var", "aux.var", "com1.var", "lpt1.var"])
    def test_a_RESERVED_DOS_DEVICE_name_from_the_Hub_is_REFUSED(self, name: str) -> None:
        # `con.var` opens the console, not a file. The hand-rolled check passed all of these because
        # they have no separators and end in .var; `paths._reject_dangerous_form` already knew about
        # them, and reusing it is the fix rather than re-listing them here.
        with pytest.raises(HubInstallError, match="safe Windows file name"):
            _safe_filename(name)

    def test_a_LEGITIMATE_filename_still_passes(self) -> None:
        # Or the check above would only prove the tool refuses everything. Real package names carry
        # dots, digits, dashes and brackets.
        assert _safe_filename("Nial.[Clothes]_Gothis_skirt.2.var") == (
            "Nial.[Clothes]_Gothis_skirt.2.var"
        )
        assert _safe_filename("BooMoon.Piercings.2.var") == "BooMoon.Piercings.2.var"

    def test_the_write_REFUSES_a_path_that_already_exists(self, tmp_path: Path) -> None:
        # O_CREAT|O_EXCL is what carries the reject-symlink mandate: it fails if the path exists AT
        # ALL -- as a file, a symlink, or a Windows reparse point -- so a pre-planted link at the
        # .part path cannot be written THROUGH.
        target = tmp_path / "already.var.part"
        target.write_text("someone else's file", encoding="utf-8")
        with pytest.raises(OSError):
            _write_new_file(target, b"new bytes")
        # And the existing content is untouched, which is the property that actually matters.
        assert target.read_text(encoding="utf-8") == "someone else's file"

    def test_the_write_creates_and_fills_a_NEW_file(self, tmp_path: Path) -> None:
        path = tmp_path / "fresh.var.part"
        _write_new_file(path, b"hello bytes")
        assert path.read_bytes() == b"hello bytes"

    def test_install_REFUSES_when_the_target_var_is_a_LINK(self, tmp_path: Path) -> None:
        # A link in AddonPackages means someone is manipulating that directory, and continuing is
        # wrong. A junction, because any user can make one (a symlink needs privilege, so a test
        # built on one was skipped where it ran).
        import _winapi

        addon = tmp_path / "AddonPackages"
        addon.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        _winapi.CreateJunction(str(elsewhere), str(addon / "Foo.Bar.1.var"))
        pkg = HubPackage(
            key="Foo.Bar",
            filename="Foo.Bar.1.var",
            file_size=len(BODY),
            download_url="https://hub.virtamate.com/dl/Foo.Bar.1.var",
        )
        with pytest.raises(HubInstallError, match="link or junction"):
            install_package(
                pkg,
                addon_dir=addon,
                opener=lambda _url: (BODY, 200),
            )
        assert list(elsewhere.iterdir()) == []  # never written through


class TestP34MutationSweepFindings:
    """P3-4: each test here KILLS a mutant that `sweeps/hub-install.json` found SURVIVING.

    Every one of these guards existed and was right; nothing failed when it was broken. The sweep
    names the mutation each test answers, so deleting a test here makes the sweep go red again.
    """

    def test_a_LOOKALIKE_host_that_merely_ENDS_in_the_hubs_name_is_REFUSED(self) -> None:
        # Kills "the subdomain match loses its dot": `endswith(host)` without the "." lets
        # evilhub.virtamate.com -- a domain anyone can register -- pass as the Hub itself.
        from vam_mcp.hub_install import _check_https

        with pytest.raises(HubInstallError, match="outside"):
            _check_https(f"https://evil{HUB_HOST}/x.var")
        _check_https(f"https://cdn.{HUB_HOST}/x.var")  # a REAL subdomain still passes

    def test_the_REAL_opener_refuses_an_off_host_url_BEFORE_any_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Kills "the consent opener fetches any initial URL". `_check_https` was tested on its own;
        # nothing proved the opener's `_open` still CALLS it, so deleting the call passed.
        import urllib.request as ur

        sent: list[object] = []

        def record(*args: object, **_k: object) -> _FakeResponse:
            sent.append(args)
            return _FakeResponse("application/octet-stream", _a_real_var())

        monkeypatch.setattr(ur.OpenerDirector, "open", record)
        with pytest.raises(HubInstallError, match="outside"):
            consent_opener()("https://evil.example.com/x.var")
        assert sent == [], "the off-host URL must be refused before the request, not after"

    def test_a_download_LARGER_than_the_bound_is_REFUSED(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Kills "the download is unbounded". The bound is what stops a hostile or broken server
        # turning a fetch into an unbounded write; shrunk here so the test needs no 2 GiB body.
        import urllib.request as ur

        import vam_mcp.hub_install as hub_install

        monkeypatch.setattr(hub_install, "MAX_DOWNLOAD_BYTES", 8)
        monkeypatch.setattr(
            ur.OpenerDirector,
            "open",
            lambda *_a, **_k: _FakeResponse("application/octet-stream", b"x" * 9),
        )
        with pytest.raises(HubInstallError, match="exceeded 8 bytes"):
            consent_opener()("https://hub.virtamate.com/dl/x.var")

    def test_a_filename_naming_a_SUBDIRECTORY_that_exists_is_still_REFUSED(
        self, tmp_path: Path
    ) -> None:
        # Kills "a filename with path separators is accepted". The parametrised hostile-filename
        # test passed WITHOUT the check: `..` is also refused by the shared lexical pass, and
        # `sub/dir/evil.var` failed only because the directory did not exist. Here it DOES exist
        # (AddonPackages has subfolders and VaM scans them), so only the separator check can refuse.
        (tmp_path / "sub" / "dir").mkdir(parents=True)
        with pytest.raises(HubInstallError, match="path separators"):
            install_package(
                a_package(filename="sub/dir/evil.var"),
                addon_dir=tmp_path,
                opener=opener_for(),
            )
        assert list((tmp_path / "sub" / "dir").iterdir()) == []

    def test_a_NON_200_download_is_an_error_and_writes_NOTHING(self, tmp_path: Path) -> None:
        # Kills "a non-200 download is treated as the package". The body here is a genuine,
        # correctly sized .var, so only the status check can be what refuses it.
        def not_ok(url: str) -> tuple[bytes, int]:
            return BODY, 404

        with pytest.raises(HubInstallError, match="HTTP 404"):
            install_package(a_package(), addon_dir=tmp_path, opener=not_ok)
        assert list(tmp_path.iterdir()) == []

    def test_a_FAILED_replace_leaves_NO_partial_behind(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Kills "a failed write leaves its .part behind". A stale .part is not just litter: the
        # O_EXCL write refuses an existing path, so it would block every retry of this install.

        def boom(_src: object, _dst: object) -> None:
            raise OSError("disk full")

        # The no-replace move is `os.rename` on Windows and `os.link` elsewhere (review: os.replace
        # would overwrite a file that appeared meanwhile); fail whichever this platform uses.
        monkeypatch.setattr("vam_mcp.hub_install.os.rename", boom)
        monkeypatch.setattr("vam_mcp.hub_install.os.link", boom)
        with pytest.raises(HubInstallError, match="could not write"):
            install_package(
                a_package(),
                addon_dir=tmp_path,
                opener=opener_for(),
            )
        assert list(tmp_path.iterdir()) == []


# --- G-080: a CDN url the Hub API itself declares ------------------------------------------------

CDN_URL = "https://1424104733.rsc.cdn77.org/internal_data/attachments/34/34438-abc.data"


class TestAnApiDeclaredCdnUrl:
    """G-080 (live 2026-12-02): `JoyBoy.Robber's_Mask` was refused because the Hub API's declared
    `downloadUrl` is ITSELF on the Hub's CDN, not a Hub url that redirects there, and the D-028
    first-hop check allows only hub.virtamate.com. The CDN is trusted as a first hop only when the
    API's own answer (fetched over TLS from hub.virtamate.com, D-028's root) names it, and only at
    the exact host every Hub download already redirects to."""

    def _serve(self, monkeypatch: pytest.MonkeyPatch, declared: str) -> list[str]:
        """The REAL consent opener, with only the transport faked: the API answers `declared` as
        the package's downloadUrl, and every other address answers a real .var."""
        import urllib.request as ur

        fetched: list[str] = []

        def fake_open(_self: object, request: Any, *_a: object, **_k: object) -> _FakeResponse:
            url = request if isinstance(request, str) else request.full_url
            fetched.append(url)
            if url.startswith(HUB_API):
                return _FakeResponse("text/html; charset=UTF-8", api_response(downloadUrl=declared))
            return _FakeResponse("application/octet-stream", BODY)

        monkeypatch.setattr(ur.OpenerDirector, "open", fake_open)
        return fetched

    def test_the_api_declared_cdn_url_is_downloaded_and_installed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        fetched = self._serve(monkeypatch, CDN_URL)
        opener = consent_opener()
        pkg = query_package(PKG, opener=opener)
        assert pkg is not None and pkg.download_url == CDN_URL
        outcome = install_package(pkg, addon_dir=tmp_path, opener=opener)
        assert outcome.installed
        assert (tmp_path / "RunRudolf.AlternativeFuta.9.var").read_bytes() == BODY
        assert fetched[-1] == CDN_URL

    def test_a_cdn_url_the_api_did_not_declare_is_refused_before_any_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vam_mcp.hub_install import _check_https

        fetched = self._serve(monkeypatch, URL)
        with pytest.raises(HubInstallError, match="outside"):
            _check_https(CDN_URL)
        with pytest.raises(HubInstallError, match="outside"):
            consent_opener()(CDN_URL)  # an address from anywhere but the API's answer
        with pytest.raises(HubInstallError, match="outside"):
            consent_opener()(str(CDN_URL))
        assert fetched == []

    @pytest.mark.parametrize(
        "host",
        [
            "1424104733.rsc.cdn77.org.evil.example",  # the CDN's name as a prefix
            "evil1424104733.rsc.cdn77.org",  # the name merely ENDS in it
            "x.1424104733.rsc.cdn77.org",  # an extra label in front
            "1424104734.rsc.cdn77.org",  # another number
            "rsc.cdn77.org",  # the parent
            "1424104733.rsc.cdn77.net",
        ],
    )
    def test_a_look_alike_host_is_refused_even_when_the_api_declares_it(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str
    ) -> None:
        declared = f"https://{host}/internal_data/attachments/34/34438-abc.data"
        fetched = self._serve(monkeypatch, declared)
        opener = consent_opener()
        pkg = query_package(PKG, opener=opener)
        assert pkg is not None
        with pytest.raises(HubInstallError, match="outside"):
            install_package(pkg, addon_dir=tmp_path, opener=opener)
        assert fetched == [fetched[0]] and fetched[0].startswith(HUB_API)  # only the API query
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        "declared",
        [
            "http://1424104733.rsc.cdn77.org/internal_data/attachments/34/x.data",
            "https://1424104733.rsc.cdn77.org:8443/internal_data/attachments/34/x.data",
            "https://user@1424104733.rsc.cdn77.org/internal_data/attachments/34/x.data",
        ],
    )
    def test_a_declared_cdn_url_must_be_plain_https_to_that_host(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: str
    ) -> None:
        fetched = self._serve(monkeypatch, declared)
        opener = consent_opener()
        pkg = query_package(PKG, opener=opener)
        assert pkg is not None
        with pytest.raises(HubInstallError):
            install_package(pkg, addon_dir=tmp_path, opener=opener)
        assert len(fetched) == 1 and list(tmp_path.iterdir()) == []


# --- G-079: an EXACT version's declared size is another version's -------------------------------


def _var_of_size(size: int, meta: dict[str, object]) -> bytes:
    """A genuine .var (meta.json plus a stored filler entry) of EXACTLY `size` bytes, so a fixture
    has the length the real download had."""

    def build(filler: int) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("meta.json", json.dumps(meta))
            zf.writestr("Custom/filler.bin", b"\x00" * filler)
        return buf.getvalue()

    overhead = len(build(0))
    body = build(size - overhead)
    assert len(body) == size
    return body


#: Measured 2026-12-02 (read-only requests, generic client): `findPackages` declares
#: `file_size` 115031 for Stopper.AlternativeFuta.27 AND .24 AND .latest (= .28), while .27's
#: own file is 115027 bytes (the CDN's Content-Length, the bytes received twice, and an MD5 equal
#: to the Hub's attachment hash) and .28's is 115031. The API's size is the package's CURRENT
#: file's, for every version. Ridiculous.AtticRide.3: 7733036 received, 16965105 declared.
G079_CASES = [
    (
        "Stopper",
        "AlternativeFuta",
        "27",
        115031,
        115027,
        "34709/version/63415/download?file=375520",
    ),
    ("Ridiculous", "AtticRide", "3", 16965105, 7733036, "1/version/2/download?file=3"),
]


def _exact_api(key: str, declared: int, path: str, **overrides: object) -> bytes:
    """A findPackages answer shaped like the real one for an exact version."""
    creator = key.split(".", 1)[0]
    entry: dict[str, object] = {
        "filename": f"{key}.var",
        "file_size": str(declared),
        "licenseType": "CC BY",
        "package_id": "37755",
        "resource_id": "34709",
        "username": creator,
        "downloadUrl": f"https://{HUB_HOST}/resources/{path}",
    }
    entry.update(overrides)
    return json.dumps({"packages": {key: entry}}).encode("utf-8")


class TestAnExactVersionsDeclaredSizeIsNotItsOwn:
    """G-079 (live 2026-12-02): installing an exact older version was refused `size_mismatch`,
    because the Hub API declares the package's CURRENT file size for every version. Its size is
    therefore no check for an exact version that is not the current one; there the downloaded
    archive itself is verified instead: every entry's CRC, and a meta.json that names the
    requested creator and package (meta.json carries no version; the version is the API's own
    versioned address and file name for the requested key, checked to match)."""

    @pytest.mark.parametrize(
        ("creator", "name", "version", "declared", "actual", "path"), G079_CASES
    )
    def test_the_real_cases_install(
        self,
        tmp_path: Path,
        creator: str,
        name: str,
        version: str,
        declared: int,
        actual: int,
        path: str,
    ) -> None:
        key = f"{creator}.{name}.{version}"
        body = _var_of_size(actual, {"creatorName": creator, "packageName": name})
        opener = opener_for(api=_exact_api(key, declared, path), blob=body)
        pkg = query_package(key, opener=opener)
        assert pkg is not None and pkg.file_size == declared
        outcome = install_package(pkg, addon_dir=tmp_path, opener=opener)
        assert outcome.installed, outcome.decision.reason
        assert (tmp_path / f"{key}.var").read_bytes() == body
        assert "verified" in outcome.decision.reason

    def _refused(self, tmp_path: Path, key: str, body: bytes, **overrides: object) -> Any:
        opener = opener_for(api=_exact_api(key, len(body) + 4, "1/version/2/download", **overrides))
        pkg = query_package(key, opener=opener)
        assert pkg is not None
        outcome = install_package(pkg, addon_dir=tmp_path, opener=opener_for(blob=body))
        assert not outcome.installed
        assert outcome.decision.denial is InstallDenial.SIZE_MISMATCH
        assert list(tmp_path.iterdir()) == []
        return outcome

    @pytest.mark.parametrize(
        "meta",
        [
            {"creatorName": "Someone", "packageName": "AlternativeFuta"},
            {"creatorName": "Stopper", "packageName": "Other"},
            {"creatorName": "Stopper"},
            {"licenseType": "CC BY"},
        ],
    )
    def test_an_archive_naming_another_package_is_refused(
        self, tmp_path: Path, meta: dict[str, object]
    ) -> None:
        outcome = self._refused(tmp_path, "Stopper.AlternativeFuta.27", _var_of_size(4000, meta))
        assert "meta.json" in outcome.decision.reason

    def test_a_corrupt_archive_is_refused(self, tmp_path: Path) -> None:
        body = bytearray(_var_of_size(4000, {"creatorName": "S", "packageName": "P"}))
        body[2000] ^= 0xFF  # inside the stored filler: the zip opens, its CRC does not match
        outcome = self._refused(tmp_path, "S.P.2", bytes(body))
        assert "CRC" in outcome.decision.reason or "corrupt" in outcome.decision.reason

    def test_a_truncated_archive_is_refused(self, tmp_path: Path) -> None:
        body = _var_of_size(4000, {"creatorName": "S", "packageName": "P"})[:3000]
        outcome = self._refused(tmp_path, "S.P.2", body)
        assert "not a readable" in outcome.decision.reason

    def test_an_api_answer_for_another_file_name_keeps_the_size_check(self, tmp_path: Path) -> None:
        body = _var_of_size(4000, {"creatorName": "S", "packageName": "P"})
        outcome = self._refused(tmp_path, "S.P.2", body, filename="S.P.3.var")
        assert "Hub API" in outcome.decision.reason

    @pytest.mark.parametrize("key", ["S.P.latest", "S.P", "S.P.min2"])
    def test_a_request_that_is_not_an_exact_version_keeps_the_size_check(
        self, tmp_path: Path, key: str
    ) -> None:
        body = _var_of_size(4000, {"creatorName": "S", "packageName": "P"})
        outcome = self._refused(tmp_path, key, body, filename="S.P.7.var")
        assert "Hub API" in outcome.decision.reason

    def test_an_exact_version_of_the_declared_size_installs_as_before(self, tmp_path: Path) -> None:
        body = _var_of_size(4000, {"creatorName": "S", "packageName": "P"})
        opener = opener_for(api=_exact_api("S.P.2", len(body), "1/version/2/download"), blob=body)
        pkg = query_package("S.P.2", opener=opener)
        assert pkg is not None
        assert install_package(pkg, addon_dir=tmp_path, opener=opener).installed

    def test_a_failing_scan_still_refuses_an_exact_version(self, tmp_path: Path) -> None:
        body = _var_of_size(4000, {"creatorName": "S", "packageName": "P"})
        opener = opener_for(api=_exact_api("S.P.2", 4004, "1/version/2/download"), blob=body)
        pkg = query_package("S.P.2", opener=opener)
        assert pkg is not None
        outcome = install_package(pkg, addon_dir=tmp_path, opener=opener, scan=lambda: False)
        assert outcome.decision.denial is InstallDenial.SCAN_FAILED
        assert list(tmp_path.iterdir()) == []


# --- G-079 review: the archive fallback's own edges ---------------------------------------------


def _patch_entry(body: bytes, name: str, **fields: int) -> bytes:
    """`body` with entry `name`'s local AND central headers changed: flags, method, crc, size
    (size sets both the compressed and the uncompressed size, for a STORED entry)."""
    data = bytearray(body)
    raw = name.encode()
    #: (signature, name-length offset, name offset, {field: (offset, struct format)})
    layouts = (
        (b"PK\x03\x04", 26, 30, {"flags": (6, "<H"), "method": (8, "<H"), "crc": (14, "<I")}),
        (b"PK\x01\x02", 28, 46, {"flags": (8, "<H"), "method": (10, "<H"), "crc": (16, "<I")}),
    )
    size_at = {b"PK\x03\x04": 18, b"PK\x01\x02": 20}
    for signature, name_len_at, name_at, offsets in layouts:
        pos = data.find(signature)
        while pos != -1:
            length = struct.unpack_from("<H", data, pos + name_len_at)[0]
            if bytes(data[pos + name_at : pos + name_at + length]) == raw:
                for field, value in fields.items():
                    if field == "size":
                        struct.pack_into("<II", data, pos + size_at[signature], value, value)
                    else:
                        at, fmt = offsets[field]
                        struct.pack_into(fmt, data, pos + at, value)
            pos = data.find(signature, pos + 4)
    return bytes(data)


def _var_with_filler(method: int, filler: bytes, meta: dict[str, object] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("meta.json", json.dumps(meta or {"creatorName": "S", "packageName": "P"}))
        zf.writestr("Custom/filler.bin", filler, compress_type=method)
    return buf.getvalue()


def _damaged_until(method: int, error: type[BaseException]) -> bytes:
    """A real archive whose filler's COMPRESSED bytes are damaged so that reading it raises
    `error` (not a CRC mismatch): the first single-byte flip, from the end of the stream back,
    that does. Deterministic data, so the same flip every run."""
    filler = bytes((i * 7919 + i // 97) % 251 for i in range(40000))
    body = _var_with_filler(method, filler)
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        info = zf.getinfo("Custom/filler.bin")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    for at in range(start + 8, start + info.compress_size - 8):
        damaged = bytearray(body)
        damaged[at] ^= 0x55
        try:
            with zipfile.ZipFile(io.BytesIO(bytes(damaged))) as zf:
                zf.testzip()
        except error:
            return bytes(damaged)
        except Exception:  # noqa: BLE001 - another failure: try the next byte
            continue
    raise AssertionError(f"no single-byte flip raised {error.__name__}")


class TestTheArchiveFallbackReview:
    """Review of #311: the exact-version fallback must refuse, never crash, on a damaged or
    hostile archive; must bound its meta.json read; and must be the findPackages lane's only."""

    def _refused(self, tmp_path: Path, body: bytes, key: str = "S.P.2") -> Any:
        opener = opener_for(api=_exact_api(key, len(body) + 4, "1/version/2/download"))
        pkg = query_package(key, opener=opener)
        assert pkg is not None
        outcome = install_package(pkg, addon_dir=tmp_path, opener=opener_for(blob=body))
        assert not outcome.installed
        assert outcome.decision.denial is InstallDenial.SIZE_MISMATCH
        assert list(tmp_path.iterdir()) == []
        return outcome

    @pytest.mark.parametrize(
        ("method", "error"),
        [(zipfile.ZIP_DEFLATED, zlib.error), (zipfile.ZIP_LZMA, lzma.LZMAError)],
        ids=["zlib", "lzma"],
    )
    def test_a_damaged_compressed_stream_is_a_refusal_not_a_crash(
        self, tmp_path: Path, method: int, error: type[BaseException]
    ) -> None:
        outcome = self._refused(tmp_path, _damaged_until(method, error))
        assert "not a readable" in outcome.decision.reason

    @pytest.mark.parametrize(
        "fields", [{"flags": 0x1}, {"method": 99}], ids=["encrypted", "unknown-method"]
    )
    def test_an_entry_zipfile_cannot_read_is_a_refusal_not_a_crash(
        self, tmp_path: Path, fields: dict[str, int]
    ) -> None:
        body = _patch_entry(
            _var_with_filler(zipfile.ZIP_STORED, b"x" * 500), "Custom/filler.bin", **fields
        )
        with (
            pytest.raises((RuntimeError, NotImplementedError)),
            zipfile.ZipFile(io.BytesIO(body)) as zf,
        ):
            zf.testzip()  # the archive really is one zipfile raises this for
        outcome = self._refused(tmp_path, body)
        assert "not a readable" in outcome.decision.reason

    def test_a_meta_json_declared_over_the_cap_is_refused_before_it_is_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vam_mcp.content_index import MAX_META_BYTES

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            meta = json.dumps({"creatorName": "S", "packageName": "P"})
            zf.writestr("meta.json", meta + " " * MAX_META_BYTES)
        read: list[str] = []
        real_open = zipfile.ZipFile.open

        def spy(self: zipfile.ZipFile, name: Any, *a: Any, **k: Any) -> Any:
            read.append(getattr(name, "filename", name))
            return real_open(self, name, *a, **k)

        monkeypatch.setattr(zipfile.ZipFile, "open", spy)
        outcome = self._refused(tmp_path, buf.getvalue())
        assert "meta.json" in outcome.decision.reason and "larger" in outcome.decision.reason
        assert "meta.json" not in read  # not by the CRC pass, not by the meta read

    def test_a_meta_json_whose_header_understates_its_size_is_read_only_to_the_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vam_mcp import hub_install

        monkeypatch.setattr(hub_install, "MAX_META_READ", 64)
        meta = json.dumps({"creatorName": "S", "packageName": "P"}).encode()
        content = meta + b" " * 400
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("meta.json", content)
        # The header says 30 bytes, with the CRC of those 30: zipfile believes it, and the read
        # must still be bounded by the cap, not by whatever the header claims.
        body = _patch_entry(buf.getvalue(), "meta.json", size=30, crc=zlib.crc32(content[:30]))
        reads: list[int] = []
        real_read = zipfile.ZipExtFile.read

        def spy(self: zipfile.ZipExtFile, n: int = -1) -> bytes:
            if self.name == "meta.json":
                reads.append(n)
            return real_read(self, n)

        monkeypatch.setattr(zipfile.ZipExtFile, "read", spy)
        self._refused(tmp_path, body)  # 30 bytes of meta.json are no JSON: refused
        meta_reads = [n for n in reads if n != 1 << 20]  # testzip reads in 1 MiB chunks
        assert meta_reads and all(0 <= n <= 65 for n in meta_reads), reads

    def test_a_deflate_bomb_is_refused_before_the_crc_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#311 review (minor): the CRC pass inflates every entry, so a 16 MB bomb asked for
        16 GiB (about 27 s at the 611 MiB/s measured here). An archive declaring more than
        MAX_UNPACK_RATIO times its own size is refused unread; 12,039 real packages peak at 36.7."""
        from vam_mcp import hub_install

        assert hub_install.MAX_UNPACK_RATIO == 100  # pinned as a literal, not re-derived
        body = _var_with_filler(zipfile.ZIP_DEFLATED, b"\0" * (8 << 20))
        assert len(body) * 100 < 8 << 20  # really over the ratio: about 1000 to 1
        inflated: list[str] = []
        real_read = zipfile.ZipExtFile.read

        def spy(self: zipfile.ZipExtFile, n: int = -1) -> bytes:
            inflated.append(self.name)
            return real_read(self, n)

        monkeypatch.setattr(zipfile.ZipExtFile, "read", spy)
        outcome = self._refused(tmp_path, body)
        assert "times its own size" in outcome.decision.reason
        assert inflated == []  # refused on the declared sizes: nothing was inflated

    def test_the_ratio_bound_is_the_fallbacks_only(self, tmp_path: Path) -> None:
        """The bound belongs to the archive fallback (an exact version whose size did NOT match):
        an install whose size matches the Hub's gains no new refusal, however compressible."""
        body = _var_with_filler(zipfile.ZIP_DEFLATED, b"\0" * (8 << 20))
        assert len(body) * 100 < 8 << 20  # the same 1000-to-1 archive the fallback refuses
        opener = opener_for(api=_exact_api("S.P.2", len(body), "1/version/2/download"))
        pkg = query_package("S.P.2", opener=opener)
        assert pkg is not None
        assert install_package(pkg, addon_dir=tmp_path, opener=opener_for(blob=body)).installed

    def test_a_package_as_compressible_as_the_real_ones_still_installs(
        self, tmp_path: Path
    ) -> None:
        """The bound is far above real packages: one at about 40 to 1 (the measured maximum
        is 36.7) is still verified by its archive and installed."""
        import random

        # 1 part that does not compress to 39 that all but vanish: about 40 to 1 overall.
        filler = random.Random(1).randbytes(9000) + b"\0" * 351_000
        body = _var_with_filler(zipfile.ZIP_DEFLATED, filler)
        ratio = len(filler) / len(body)
        assert 30 < ratio < 100, ratio
        opener = opener_for(api=_exact_api("S.P.2", len(body) + 4, "1/version/2/download"))
        pkg = query_package("S.P.2", opener=opener)
        assert pkg is not None
        assert install_package(pkg, addon_dir=tmp_path, opener=opener_for(blob=body)).installed

    def test_several_meta_json_entries_are_refused(self, tmp_path: Path) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("meta.json", json.dumps({"creatorName": "S", "packageName": "P"}))
            zf.writestr("META.json", json.dumps({"creatorName": "X", "packageName": "Y"}))
        outcome = self._refused(tmp_path, buf.getvalue())
        assert "meta.json" in outcome.decision.reason

    def test_a_resource_id_install_keeps_the_size_check(self, tmp_path: Path) -> None:
        """getResourceDetail lists only the CURRENT file, so its size is that file's own: a
        mismatch there is a real anomaly (a stale CDN serving .27's bytes as .28), never an
        archive-checked install."""
        from vam_mcp.hub_install import query_resource

        body = _var_with_filler(zipfile.ZIP_STORED, b"x" * 500)
        detail = {
            "resource_id": "34709",
            "hubDownloadable": "true",
            "hubFiles": [
                {
                    "filename": "S.P.28.var",
                    "file_size": str(len(body) + 4),
                    "urlHosted": f"https://{HUB_HOST}/resources/34709/download?file=1",
                }
            ],
        }
        resource = query_resource("34709", opener=opener_for(api=json.dumps(detail).encode()))
        assert resource is not None
        (pkg,) = resource.var_files
        outcome = install_package(pkg, addon_dir=tmp_path, opener=opener_for(blob=body))
        assert not outcome.installed
        assert outcome.decision.denial is InstallDenial.SIZE_MISMATCH
        assert (
            "Hub API" in outcome.decision.reason and "exact version" not in outcome.decision.reason
        )
        assert list(tmp_path.iterdir()) == []
