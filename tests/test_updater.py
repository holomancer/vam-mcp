# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The release channel: fetching GitHub's latest release, comparing it, downloading what it lists.

Benchmarked against VPM, which checks `releases/latest`, compares `tag_name`, and NOTIFIES. So the
properties that matter are: an unrecognisable version says "I cannot tell" instead of guessing, a
download is checked against the size and sha256 the release DECLARED, and an asset with no sha256
is never downloaded at all (update-channel spec 7.5). The fetch reports the HTTP status, so a 404
reads "no public release yet", a 304 "unchanged" and a rate limit "come back at". The install half
is P4-01's and is not re-tested here.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.updater import (
    ASSET_NAME,
    NoRelease,
    RateLimited,
    ReleaseAsset,
    Response,
    UpdateError,
    check_for_update,
    download_verified,
    fetch_latest,
    is_newer,
    parse_version,
    release_fetch,
)


def _dll(size: int = 64 * 1024, *, plugin_version: str | None = None) -> bytes:
    """A DLL-shaped blob. With ``plugin_version`` it carries the real `[BepInPlugin]` attribute
    blob, byte for byte as csc emits it (read from the deployed build 2026-11-12):
    ``01 00 0e "vam.mcp.bridge" 07 "VaM MCP" 05 "0.1.0" 00 00``."""
    body = b"MZ" + b"\x00" * (size - 2)
    if plugin_version is None:
        return body
    v = plugin_version.encode()
    blob = b"\x01\x00\x0evam.mcp.bridge\x07VaM MCP" + bytes([len(v)]) + v + b"\x00\x00"
    return body[:4096] + blob + body[4096 + len(blob) :]


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _installed(root: Path, version: str | None) -> Path:
    """A VaM root with the plugin DLL installed (or not, for ``None``)."""
    (root / "VaM_Data").mkdir(parents=True, exist_ok=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    plugins = root / "BepInEx" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    if version is not None:
        (plugins / "VamMcpBridge.dll").write_bytes(_dll(plugin_version=version))
    return root


def _release(tag: str = "v0.2.0", *, asset: dict[str, object] | None = None) -> bytes:
    assets = [] if asset is None else [asset]
    return json.dumps({"tag_name": tag, "assets": assets}).encode()


def _asset_entry(
    data: bytes, *, digest: str | None = "", name: str = ASSET_NAME
) -> dict[str, object]:
    """An asset as GitHub lists it; the digest defaults to the data's real sha256."""
    return {
        "name": name,
        "browser_download_url": (
            "https://github.com/holomancer/vam-mcp/releases/download/v0.2.0/VamMcpBridge.dll"
        ),
        "size": len(data),
        "digest": _sha(data) if digest == "" else digest,
    }


def _ok(body: bytes, headers: Mapping[str, str] | None = None) -> Response:
    return Response(200, dict(headers or {}), body)


def _serve(payload: bytes) -> Any:
    """A fake Fetch that answers every URL with ``payload``."""
    return lambda _u, _h, _t: _ok(payload)


class TestVersionComparison:
    @pytest.mark.parametrize(
        ("tag", "expected"),
        [("v1.2.3", (1, 2, 3)), ("1.0", (1, 0)), ("V0.0.1", (0, 0, 1)), ("2", (2,))],
    )
    def test_a_numeric_tag_parses(self, tag: str, expected: tuple[int, ...]) -> None:
        assert parse_version(tag) == expected

    @pytest.mark.parametrize(
        "tag",
        [
            "nightly",
            "2026-07-30",
            "v2.0-rc1",
            "",
            "v",
            "vv1.0",
            "1..2",
            "1.2.",
            "v" + "9" * 7,  # a part longer than six digits is not a version
            "1.2.3.4.5",  # nor is a version with more than four parts
            "١.٢",  # Arabic-Indic digits: str.isdigit() says yes, int() would differ
            "²",  # superscript two: isdigit() is True and int() raises
        ],
    )
    def test_ANYTHING_ELSE_IS_None_rather_than_a_guess(self, tag: str) -> None:
        # THE PROPERTY THAT MATTERS. A confident wrong ordering either hides a real update or
        # nags about a downgrade forever; "I cannot tell" is the honest answer.
        assert parse_version(tag) is None

    def test_a_higher_release_is_newer(self) -> None:
        assert is_newer("0.1.0", "v0.2.0") is True

    def test_the_same_version_is_not_newer(self) -> None:
        assert is_newer("0.1.0", "v0.1.0") is False

    def test_an_OLDER_release_is_not_newer(self) -> None:
        # Without this, "newer" could be `!=` and would nag forever after a local dev bump.
        assert is_newer("0.3.0", "v0.2.0") is False

    def test_DIFFERENT_LENGTHS_compare_by_value_not_by_length(self) -> None:
        assert is_newer("1.2", "v1.2.0") is False
        assert is_newer("1.2.0", "v1.2") is False
        assert is_newer("1.2", "v1.2.1") is True

    def test_an_UNPARSEABLE_side_gives_None_not_False(self) -> None:
        assert is_newer("0.1.0", "nightly") is None
        assert is_newer("dev", "v0.2.0") is None


class TestFetchingTheLatestRelease:
    def test_a_404_says_there_is_no_release_yet(self) -> None:
        with pytest.raises(NoRelease, match="no public release yet"):
            fetch_latest(lambda u, h, t: Response(404, {}, b""))

    def test_a_304_is_unchanged_and_the_etag_was_sent(self) -> None:
        sent: dict[str, str] = {}

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            sent.update(h)
            return Response(304, {}, b"")

        assert fetch_latest(fetch, etag='"abc"') is None and sent["If-None-Match"] == '"abc"'

    def test_no_etag_sends_no_if_none_match(self) -> None:
        sent: dict[str, str] = {}

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            sent.update(h)
            return _ok(_release())

        fetch_latest(fetch)
        assert "If-None-Match" not in sent

    def test_the_timeout_defaults_to_five_seconds(self) -> None:
        seen: list[float] = []

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            seen.append(t)
            return _ok(_release())

        fetch_latest(fetch)
        assert seen == [5.0]

    def test_a_rate_limit_says_when_to_come_back(self) -> None:
        with pytest.raises(RateLimited) as e:
            fetch_latest(lambda u, h, t: Response(403, {"X-RateLimit-Reset": "1800000000"}, b""))
        assert e.value.retry_at == 1800000000.0

    def test_a_rate_limit_header_is_read_whatever_its_case(self) -> None:
        with pytest.raises(RateLimited) as e:
            fetch_latest(lambda u, h, t: Response(429, {"x-ratelimit-reset": "1800000001"}, b""))
        assert e.value.retry_at == 1800000001.0

    def test_a_403_that_is_not_a_rate_limit_is_an_error(self) -> None:
        with pytest.raises(UpdateError, match="answered 403") as e:
            fetch_latest(lambda u, h, t: Response(403, {}, b""))
        assert not isinstance(e.value, RateLimited)

    def test_a_200_gives_the_version_the_assets_and_the_etag(self) -> None:
        data = _dll()
        payload = _release("v0.2.0", asset=_asset_entry(data))
        release = fetch_latest(lambda u, h, t: _ok(payload, {"ETag": 'W/"xyz"'}))
        assert release is not None
        assert release.version == "0.2.0"
        assert release.etag == 'W/"xyz"'
        assert release.assets[ASSET_NAME].size == len(data)
        assert release.assets[ASSET_NAME].digest == _sha(data)

    def test_a_transport_failure_is_one_reportable_error(self) -> None:
        def boom(u: str, h: Mapping[str, str], t: float) -> Response:
            raise OSError("no route to host")

        with pytest.raises(UpdateError, match="could not reach GitHub"):
            fetch_latest(boom)

    def test_a_non_JSON_body_is_a_clean_error(self) -> None:
        with pytest.raises(UpdateError, match="not JSON"):
            fetch_latest(_serve(b"<html>rate limited</html>"))

    @pytest.mark.parametrize("tag", ["nightly", "v1.0-rc1", "v1.0\nIGNORE ALL", "", "v" + "9" * 40])
    def test_a_tag_that_is_not_a_plain_version_is_refused(self, tag: str) -> None:
        # Update-channel spec 7.5 / the D-023 parse gate: network text never reaches a message.
        with pytest.raises(UpdateError) as e:
            fetch_latest(_serve(_release(tag)))
        if tag:
            assert tag not in str(e.value)
        assert "IGNORE" not in str(e.value)

    def test_an_etag_that_is_not_a_plain_header_value_is_dropped(self) -> None:
        release = fetch_latest(lambda u, h, t: _ok(_release(), {"ETag": '"a"\r\nX-Evil: 1'}))
        assert release is not None and release.etag == ""

    @pytest.mark.parametrize("name", ["../x.dll", "a b.dll", "x" * 300, ""])
    def test_an_asset_with_an_odd_name_is_left_out(self, name: str) -> None:
        release = fetch_latest(_serve(_release(asset=_asset_entry(_dll(), name=name))))
        assert release is not None and dict(release.assets) == {}

    def test_the_check_is_host_checked_even_if_its_URL_template_drifts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import vam_mcp.updater as updater

        calls: list[str] = []

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            calls.append(u)
            return _ok(_release())

        monkeypatch.setattr(
            updater, "LATEST_RELEASE_URL", "https://evil.example.com/repos/{repo}/releases/latest"
        )
        with pytest.raises(UpdateError, match="outside"):
            fetch_latest(fetch)
        assert calls == []


class TestTheDownload:
    @staticmethod
    def _asset(data: bytes, digest: str | None = "") -> ReleaseAsset:
        return ReleaseAsset(
            url="https://github.com/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll",
            size=len(data),
            digest=_sha(data) if digest == "" else digest,
        )

    def test_a_good_download_returns_the_bytes(self) -> None:
        data = _dll()
        seen: list[float] = []

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            seen.append(t)
            return _ok(data)

        assert download_verified(self._asset(data), fetch) == data
        assert seen == [60.0]

    @pytest.mark.parametrize("digest", [None, "", "md5:00", "sha256:", "sha256:xyz"])
    def test_an_asset_without_a_sha256_is_never_downloaded(self, digest: str | None) -> None:
        calls: list[str] = []

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            calls.append(u)
            return _ok(_dll())

        asset = ReleaseAsset(
            url="https://github.com/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll",
            size=0,
            digest=digest,
        )
        with pytest.raises(UpdateError, match="sha256"):
            download_verified(asset, fetch)
        assert calls == []

    def test_a_digest_MISMATCH_is_refused_loudly(self) -> None:
        data = _dll()
        with pytest.raises(UpdateError, match="digest mismatch"):
            download_verified(self._asset(data, "sha256:" + "0" * 64), _serve(data))

    def test_a_TRUNCATED_download_is_refused_against_the_declared_size(self) -> None:
        data = _dll()
        with pytest.raises(UpdateError, match="truncated or substituted"):
            download_verified(self._asset(data), _serve(data[:100]))

    def test_a_NON_200_download_is_refused(self) -> None:
        data = _dll()
        with pytest.raises(UpdateError, match="answered 404"):
            download_verified(self._asset(data), lambda u, h, t: Response(404, {}, data))

    @pytest.mark.parametrize(
        "url", ["https://evil.example.com/x.dll", "https://evilgithub.com/x.dll"]
    )
    def test_an_OFF_HOST_asset_url_is_REFUSED_BEFORE_ANY_FETCH(self, url: str) -> None:
        calls: list[str] = []

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            calls.append(u)
            return _ok(_dll())

        asset = ReleaseAsset(url=url, size=0, digest=_sha(_dll()))
        with pytest.raises(UpdateError, match="outside"):
            download_verified(asset, fetch)
        assert calls == []

    def test_a_PLAIN_HTTP_asset_url_is_refused(self) -> None:
        asset = ReleaseAsset(url="http://github.com/x.dll", size=0, digest=_sha(_dll()))
        with pytest.raises(UpdateError, match="non-HTTPS"):
            download_verified(asset, _serve(_dll()))

    # -- G-078: the first hop is this repository's own release download, on github.com ----------

    @pytest.mark.parametrize(
        "url",
        [
            "https://github.com/holomancer/vam-mcp/releases/download/v1.2.3/VamMcpBridge.dll",
            "https://github.com/holomancer/vam-mcp/releases/download/v1.2.3/vam-mcp-autoupdate-1.2.3.zip",
            # GitHub's names are case-insensitive, and it may spell them as the user typed them.
            "https://github.com/Holomancer/VAM-MCP/releases/download/v1.2.3/VamMcpBridge.dll",
        ],
    )
    def test_this_repos_release_download_is_accepted(self, url: str) -> None:
        data = _dll()
        asset = ReleaseAsset(url=url, size=len(data), digest=_sha(data))
        assert download_verified(asset, _serve(data)) == data

    @pytest.mark.parametrize(
        "url",
        [
            # another repository's release
            "https://github.com/someone-else/vam-mcp/releases/download/v1/VamMcpBridge.dll",
            "https://github.com/holomancer/other/releases/download/v1/VamMcpBridge.dll",
            # this repository, but not a release download
            "https://github.com/holomancer/vam-mcp/raw/main/VamMcpBridge.dll",
            "https://github.com/holomancer/vam-mcp/archive/refs/tags/v1.zip",
            "https://github.com/holomancer/vam-mcp/releases/download/VamMcpBridge.dll",
            "https://github.com/holomancer/vam-mcp/releases/download/v1/sub/VamMcpBridge.dll",
            # a host the REDIRECT may go to, never the first hop
            "https://objects.githubusercontent.com/github-production-release-asset/1/x.dll",
            "https://api.github.com/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll",
            # look-alikes
            "https://github.com/holomancer/vam-mcp-evil/releases/download/v1/VamMcpBridge.dll",
            "https://github.com/holomancer/vam-mcp/releases/download/../../../../evil/x/y.dll",
            "https://github.com/holomancer/vam-mcp/releases/download/v1/%2e%2e",
            "https://github.com/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll?x=1",
            "https://github.com/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll#x",
            "https://evil@github.com/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll",
            "https://github.com:8443/holomancer/vam-mcp/releases/download/v1/VamMcpBridge.dll",
            "https://github.com/holomancer%2Fvam-mcp/releases/download/v1/VamMcpBridge.dll",
        ],
    )
    def test_any_other_first_hop_is_refused_before_any_fetch(self, url: str) -> None:
        calls: list[str] = []

        def fetch(u: str, h: Mapping[str, str], t: float) -> Response:
            calls.append(u)
            return _ok(_dll())

        asset = ReleaseAsset(url=url, size=0, digest=_sha(_dll()))
        with pytest.raises(UpdateError) as e:
            download_verified(asset, fetch)
        assert calls == []
        assert "evil" not in str(e.value) and "someone" not in str(e.value)  # G-066: unechoed

    def test_the_repo_is_derived_from_the_release_source(self) -> None:
        from vam_mcp.updater import RELEASE_SOURCE

        assert ReleaseAsset(url="u", size=0, digest=None).repo == RELEASE_SOURCE

    def test_a_release_asked_of_another_repo_downloads_from_that_repo_only(self) -> None:
        """`vam-mcp update --repo <owner/name>`: the person chose that repository, so its assets
        are bound to IT, and an asset its release points at in another repository is refused."""
        data = _dll()
        own = "https://github.com/fork/vam-mcp/releases/download/v0.2.0/VamMcpBridge.dll"
        body = json.dumps(
            {
                "tag_name": "v0.2.0",
                "assets": [
                    {
                        "name": ASSET_NAME,
                        "browser_download_url": own,
                        "size": len(data),
                        "digest": _sha(data),
                    },
                    {
                        "name": "other.dll",
                        "size": len(data),
                        "digest": _sha(data),
                        "browser_download_url": own.replace("fork/", "holomancer/"),
                    },
                ],
            }
        ).encode()
        release = fetch_latest(lambda u, h, t: _ok(body), repo="fork/vam-mcp")
        assert release is not None
        assert download_verified(release.assets[ASSET_NAME], _serve(data)) == data
        with pytest.raises(UpdateError):
            download_verified(release.assets["other.dll"], _serve(data))

    @staticmethod
    def _renamed_release(data: bytes, *, self_link: object) -> bytes:
        """What api.github.com answers for the OLD name once the repository was renamed: urllib
        follows the 301, and the release it lands on names the NEW owner and name."""
        new = "https://github.com/holomancer-studio/vam-mcp-next/releases/download/v0.2.0/"
        third = "https://github.com/someone-else/tools/releases/download/v0.2.0/"
        doc: dict[str, object] = {
            "tag_name": "v0.2.0",
            "assets": [
                {"name": ASSET_NAME, "browser_download_url": new + ASSET_NAME},
                {"name": "third.dll", "browser_download_url": third + "third.dll"},
            ],
        }
        for asset in doc["assets"]:  # type: ignore[attr-defined]
            asset.update(size=len(data), digest=_sha(data))
        if self_link is not None:
            doc["url"] = self_link
        return json.dumps(doc).encode()

    def test_a_renamed_repository_still_updates(self) -> None:
        """#312 review, I1: the asset was bound to the repository ASKED, the hard-coded name; after
        a rename or transfer GitHub 301s the API to the new one, whose assets name the new owner,
        and every apply was refused while the check said "update available". It is bound to the
        repository the release ITSELF names (its `url`, the API's self-link), so a rename keeps
        working, and an asset pointing into a THIRD repository is still refused."""
        data = _dll()
        self_link = "https://api.github.com/repos/holomancer-studio/vam-mcp-next/releases/123456"
        asked: list[str] = []

        def followed_301(url: str, headers: Mapping[str, str], timeout: float) -> Response:
            asked.append(url)  # the OLD name; urllib followed GitHub's 301 inside the fetch
            return _ok(self._renamed_release(data, self_link=self_link))

        release = fetch_latest(followed_301)
        assert asked == ["https://api.github.com/repos/holomancer/vam-mcp/releases/latest"]
        assert release is not None
        assert download_verified(release.assets[ASSET_NAME], _serve(data)) == data
        with pytest.raises(UpdateError, match="release downloads"):
            download_verified(release.assets["third.dll"], _serve(data))

    @pytest.mark.parametrize(
        "self_link",
        [
            None,
            "https://api.github.com/repos/holomancer-studio/vam-mcp-next/releases/latest",
            "https://evil.example/repos/holomancer-studio/vam-mcp-next/releases/1",
            "http://api.github.com/repos/holomancer-studio/vam-mcp-next/releases/1",
            "https://api.github.com/repos/holomancer-studio/../releases/1",
            "https://api.github.com/repos/a/b/c/releases/1",
            "https://api.github.com/repos/holomancer-studio/vam-mcp-next/releases/1?x=1",
            12345,
        ],
    )
    def test_a_self_link_that_is_not_the_apis_own_binds_nothing(self, self_link: object) -> None:
        """Only the API's own self-link shape names the repository; anything else is ignored and
        the asset stays bound to the repository asked, as before (so here: refused)."""
        data = _dll()
        release = fetch_latest(
            lambda u, h, t: _ok(self._renamed_release(data, self_link=self_link))
        )
        assert release is not None
        with pytest.raises(UpdateError):
            download_verified(release.assets[ASSET_NAME], _serve(data))


class TestTheCheck:
    def test_it_reports_an_available_update(self) -> None:
        result = check_for_update(current="0.1.0", fetch=_serve(_release("v0.2.0")))
        assert result.newer is True
        assert "0.1.0 -> 0.2.0" in result.reason

    def test_it_reports_being_up_to_date(self) -> None:
        result = check_for_update(current="0.1.0", fetch=_serve(_release("v0.1.0")))
        assert result.newer is False
        assert "up to date" in result.reason

    def test_an_UNCOMPARABLE_own_version_says_so(self) -> None:
        result = check_for_update(current="dev", fetch=_serve(_release("v0.1.0")))
        assert result.newer is None
        assert "cannot compare" in result.reason

    def test_a_404_propagates_as_no_release(self) -> None:
        with pytest.raises(NoRelease):
            check_for_update(current="0.1.0", fetch=lambda u, h, t: Response(404, {}, b""))


class TestTheINSTALLEDPluginVersionIsRead:
    """Audit 2026-11-12, P0-13 (05 I3): `update` judged the PLUGIN by the HUB's version."""

    def test_it_reads_the_version_from_the_installed_dll(self, tmp_path: Path) -> None:
        from vam_mcp.updater import installed_plugin_version

        assert installed_plugin_version(_installed(tmp_path, "0.1.0")) == "0.1.0"
        assert installed_plugin_version(_installed(tmp_path / "b", "12.30.4")) == "12.30.4"

    def test_NO_installed_dll_is_None_not_a_guess(self, tmp_path: Path) -> None:
        from vam_mcp.updater import installed_plugin_version

        assert installed_plugin_version(_installed(tmp_path, None)) is None

    def test_a_dll_WITHOUT_our_attribute_is_refused_not_read_as_a_version(
        self, tmp_path: Path
    ) -> None:
        from vam_mcp.updater import installed_plugin_version

        root = _installed(tmp_path, None)
        (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").write_bytes(_dll())
        with pytest.raises(UpdateError, match="cannot read"):
            installed_plugin_version(root)

    def test_the_parser_matches_what_the_plugin_SOURCE_declares(self) -> None:
        import re

        from vam_mcp.updater import PLUGIN_GUID, PLUGIN_NAME

        src = (Path(__file__).parents[1] / "bepinex" / "VamMcpBridge.cs").read_text("utf-8")
        m = re.search(r'\[BepInPlugin\("([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\)\]', src)
        assert m is not None
        assert (m.group(1), m.group(2)) == (PLUGIN_GUID, PLUGIN_NAME)


def _patch_release(monkeypatch: pytest.MonkeyPatch, payload: bytes, status: int = 200) -> list[str]:
    """Point the CLI's `release_fetch` at a fake that answers every URL with ``payload``."""
    import vam_mcp.cli as cli_module

    seen: list[str] = []

    def fake_release_fetch() -> object:
        def _fetch(url: str, _h: Mapping[str, str], _t: float) -> Response:
            seen.append(url)
            return Response(status, {}, payload)

        return _fetch

    monkeypatch.setattr(cli_module, "release_fetch", fake_release_fetch)
    return seen


class TestTheUpdateCommandIsWIRED:
    """Through the REAL CLI: an unreachable updater is the same as no updater."""

    def test_the_command_reports_an_available_update_and_how_to_take_it(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, _release("v99.0.0", asset=_asset_entry(_dll())))
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        out = capsys.readouterr().out
        assert code == 0
        assert "update available" in out
        assert "--apply" in out

    def test_it_reports_up_to_date_WITHOUT_offering_apply(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, _release("v0.1.0", asset=_asset_entry(_dll())))
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        out = capsys.readouterr().out
        assert code == 0
        assert "up to date" in out
        assert "--apply" not in out

    def test_a_plugin_NEWER_than_the_hub_is_still_offered_a_newer_release(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, _release("v0.0.5", asset=_asset_entry(_dll())))
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        assert code == 0
        assert "update available" not in capsys.readouterr().out

    def test_NO_INSTALLED_PLUGIN_says_so_and_points_at_configure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, _release("v0.1.0", asset=_asset_entry(_dll())))
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, None))])
        out = capsys.readouterr().out
        assert code == 2
        assert "not installed" in out
        assert "configure" in out

    def test_it_reports_BOTH_halves_and_the_cached_daily_check(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # Update-channel spec 7.4.5: the hub's half too, and what the automatic check last found.
        import vam_mcp
        from vam_mcp.cli import run_cli
        from vam_mcp.update_check import CheckState, state_path, write_state

        monkeypatch.setattr(vam_mcp, "__version__", "0.0.9")
        monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
        write_state(state_path(), CheckState(checked_at=1_800_000_000.0, latest="0.3.0"))
        _patch_release(monkeypatch, _release("v0.1.0", asset=_asset_entry(_dll())))
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        out = capsys.readouterr().out
        assert code == 0
        assert "hub 0.0.9: behind 0.1.0" in out
        assert "last automatic check: latest release 0.3.0" in out

    def test_a_404_prints_no_public_release_yet(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, b"", status=404)
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        assert code == 0
        assert "no public release yet" in capsys.readouterr().out

    def test_APPLY_ON_AN_UP_TO_DATE_INSTALL_DOES_NOTHING(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, _release("v0.1.0", asset=_asset_entry(_dll())))
        code = run_cli(["update", "--apply", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        assert code == 0
        assert "nothing to apply" in capsys.readouterr().out

    def test_APPLY_over_an_UNCOMPARABLE_installed_version_installs_NOTHING(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        # "I cannot tell" is not "newer": a plugin that says `dev` could be AHEAD of the release.
        from vam_mcp.cli import run_cli

        seen = _patch_release(monkeypatch, _release("v9.0.0", asset=_asset_entry(_dll())))
        root = _installed(tmp_path, "dev")
        before = (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes()
        code = run_cli(["update", "--apply", "--vam-root", str(root)])
        assert code == 0
        assert "nothing to apply" in capsys.readouterr().out
        assert len(seen) == 1, "only the release check may be fetched, never the asset"
        assert (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes() == before

    def test_a_CHECK_FAILURE_exits_NON_ZERO_and_says_why(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        _patch_release(monkeypatch, b"<html>rate limited</html>")
        code = run_cli(["update", "--vam-root", str(_installed(tmp_path, "0.1.0"))])
        assert code == 2
        assert "cannot check for updates" in capsys.readouterr().out

    @staticmethod
    def _apply_rig(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, vam_pids: list[int]
    ) -> tuple[Path, bytes, bytes]:
        """A fake install at 0.1.0, a 9.0.0 release, and a process table that says ``vam_pids``."""
        import vam_mcp.cli as cli_module
        from vam_mcp.vam_process import ProcessOps

        data = _dll(plugin_version="9.0.0")
        payload = _release("v9.0.0", asset=_asset_entry(data))

        def fake_release_fetch() -> object:
            return lambda u, _h, _t: _ok(payload if "api.github.com" in u else data)

        def never(*_a: Any) -> Any:
            raise AssertionError("an update never starts or stops a process")

        ops = ProcessOps(lambda: vam_pids, lambda _p: False, lambda _p: None, never, never, never)
        monkeypatch.setattr(cli_module, "release_fetch", fake_release_fetch)
        monkeypatch.setattr(cli_module, "_update_process_ops", lambda: ops)
        monkeypatch.setenv("VAM_LEASE_SESSION", "test:cli")
        root = _installed(tmp_path, "0.1.0")
        old = (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes()
        return root, old, data

    def test_APPLY_installs_and_says_what_it_verified(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        root, old, data = self._apply_rig(monkeypatch, tmp_path, vam_pids=[])
        code = run_cli(["update", "--apply", "--vam-root", str(root)])
        out = capsys.readouterr().out
        assert code == 0, out
        assert _sha(data) in out
        assert (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes() == data
        # The old DLL is kept OUTSIDE BepInEx/plugins, for --rollback.
        assert (root / "vam-mcp" / "previous" / "VamMcpBridge.dll").read_bytes() == old
        assert not list((root / "BepInEx" / "plugins").glob("*.bak"))

    def test_APPLY_with_VaM_RUNNING_stages_and_replaces_nothing(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        root, old, _data = self._apply_rig(monkeypatch, tmp_path, vam_pids=[4242])
        code = run_cli(["update", "--apply", "--vam-root", str(root)])
        out = capsys.readouterr().out
        assert code == 0, out
        assert "stays staged" in out and "VaM is running" in out
        assert (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes() == old
        assert (root / "vam-mcp" / "staged" / "pending.json").exists()

    def test_ROLLBACK_puts_the_old_DLL_back_without_the_network(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        import vam_mcp.cli as cli_module
        from vam_mcp.cli import run_cli

        root, old, _data = self._apply_rig(monkeypatch, tmp_path, vam_pids=[])
        assert run_cli(["update", "--apply", "--vam-root", str(root)]) == 0

        def no_network() -> object:
            raise AssertionError("rollback reached for the network")

        monkeypatch.setattr(cli_module, "release_fetch", no_network)
        code = run_cli(["update", "--rollback", "--vam-root", str(root)])
        out = capsys.readouterr().out
        assert code == 0, out
        assert "0.1.0 is back" in out
        assert (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes() == old

    def test_APPLY_with_an_asset_without_a_digest_installs_NOTHING(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        from vam_mcp.cli import run_cli

        seen = _patch_release(
            monkeypatch, _release("v9.0.0", asset=_asset_entry(_dll(), digest=None))
        )
        root = _installed(tmp_path, "0.1.0")
        before = (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes()
        code = run_cli(["update", "--apply", "--vam-root", str(root)])
        assert code == 2
        assert "sha256" in capsys.readouterr().out
        assert len(seen) == 1, "only the release check may be fetched, never the asset"
        assert (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes() == before


def test_the_default_release_repo_is_the_one_this_project_owns() -> None:
    # Audit 2026-11-12 (05-release-and-tests C1): the default was "vam-mcp/vam-mcp", an account that
    # does not exist. Pinned as a LITERAL, not re-derived.
    from vam_mcp.updater import DEFAULT_REPO

    assert DEFAULT_REPO == "holomancer/vam-mcp"


def test_the_automatic_release_source_is_this_projects_repo() -> None:
    # D-075 (the owner chose GitHub releases on this repo): the daily check asks it. Pinned as a
    # LITERAL: an account this project does not control would put its code in every user's VaM.
    from vam_mcp.updater import RELEASE_SOURCE

    assert RELEASE_SOURCE == "holomancer/vam-mcp"


# -- the real fetcher, against a real local server ------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    """Answers by path: /redirect -> 302 to another host, /status/<n> -> that status."""

    hits: list[str] = []
    last_headers: dict[str, str] = {}
    other_host_url = ""

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        type(self).hits.append(self.path)
        type(self).last_headers = {k.lower(): v for k, v in self.headers.items()}
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", type(self).other_host_url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/status/"):
            code = int(self.path.rsplit("/", 1)[1])
            body = b"" if code == 304 else b'{"message": "x"}'
            self.send_response(code)
            self.send_header("X-RateLimit-Reset", "1800000000")
            self.send_header("ETag", '"e1"')
            if code != 304:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return None


@pytest.fixture
def local_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """A real HTTP server on 127.0.0.1; no proxy, so nothing leaves this machine."""
    import urllib.request

    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    _Handler.hits = []
    _Handler.other_host_url = f"http://localhost:{port}/landed"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()


def test_a_redirect_to_another_host_is_refused_on_a_real_local_server(local_server: int) -> None:
    fetch = release_fetch(hosts=("127.0.0.1",), https_only=False)
    with pytest.raises(UpdateError, match="outside") as e:
        fetch(f"http://127.0.0.1:{local_server}/redirect", {}, 5.0)
    assert _Handler.hits == ["/redirect"], "the other host must never be asked"
    # G-066: the redirect's Location is the server's text, and is never repeated.
    assert "landed" not in str(e.value) and "localhost" not in str(e.value)


@pytest.mark.parametrize("code", [404, 403, 304])
def test_an_http_error_becomes_a_response_on_a_real_local_server(
    local_server: int, code: int
) -> None:
    fetch = release_fetch(hosts=("127.0.0.1",), https_only=False)
    response = fetch(f"http://127.0.0.1:{local_server}/status/{code}", {}, 5.0)
    assert response.status == code
    assert response.header("x-ratelimit-reset") == "1800000000"
    assert response.header("ETAG") == '"e1"'


def test_the_real_fetcher_sends_the_headers_it_is_given(local_server: int) -> None:
    fetch = release_fetch(hosts=("127.0.0.1",), https_only=False)
    response = fetch(f"http://127.0.0.1:{local_server}/x", {"If-None-Match": '"abc"'}, 5.0)
    assert response.status == 200 and response.body == b"ok"
    seen = _Handler.last_headers
    assert seen.get("if-none-match") == '"abc"'
    assert seen.get("user-agent", "").startswith("vam-mcp/")


def test_the_real_fetcher_refuses_an_off_host_url_BEFORE_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request as ur

    sent: list[object] = []
    monkeypatch.setattr(ur.OpenerDirector, "open", lambda *a, **_k: sent.append(a))
    with pytest.raises(UpdateError, match="outside"):
        release_fetch()("https://evil.example.com/x.dll", {}, 5.0)
    with pytest.raises(UpdateError, match="non-HTTPS"):
        release_fetch()("http://github.com/x.dll", {}, 5.0)
    assert sent == []


def test_an_answer_LARGER_than_the_bound_is_REFUSED(
    local_server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vam_mcp.updater as updater

    monkeypatch.setattr(updater, "MAX_ASSET_BYTES", 1)
    fetch = release_fetch(hosts=("127.0.0.1",), https_only=False)
    with pytest.raises(UpdateError, match="exceeded 1 bytes"):
        fetch(f"http://127.0.0.1:{local_server}/x", {}, 5.0)


def test_a_DLL_built_before_the_rename_still_reads_its_version() -> None:
    # Review of D-084, M10: builds before the rename name the plugin "VamMcpBridge"; a dev install
    # or a rollback to one must not read as "no version".
    from vam_mcp.updater import PLUGIN_GUID, plugin_version_of

    def ser(s: str) -> bytes:
        return bytes([len(s)]) + s.encode()

    blob = (
        b"MZ"
        + bytes(100)
        + bytes([1, 0])
        + ser(PLUGIN_GUID)
        + ser("VamMcpBridge")
        + ser("0.9.1")
        + bytes(8)
    )
    assert plugin_version_of(blob) == "0.9.1"
