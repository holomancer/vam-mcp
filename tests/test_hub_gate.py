# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-086: VaM's own "Enable Hub" and "Enable Package Downloader" switches gate the Hub features.

The live value (VaM connected) wins; otherwise VaM's saved prefs.json; a missing file or key is
VaM's default (off); an unreadable file refuses. A file on this computer is never gated.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests import hub_recordings as rec
from tests.hub_prefs import write_hub_prefs
from tests.test_hub_resources_tool import TOOL
from tests.test_install_tool import PACKAGE, CountingOpener
from tests.test_install_tool import _make as _make_install
from tests.test_legacy_install import _var_bytes
from tests.test_router import _router
from vam_mcp import hub_gate
from vam_mcp.paths import WriteScope
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubToolError
from vam_mcp.testing import MockVamTransport


def _live(transport: MockVamTransport, **values: bool) -> None:
    transport.set_response("security_pref", {"prefs": values})


class TestParse:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (True, True),
            (False, False),
            ("true", True),
            ("True", True),
            (" false ", False),
            ("FALSE", False),
            ("yes", True),  # VaM: not a Boolean, but non-empty text
            ("0", True),  # likewise: VaM's AsBool is TryParse else non-empty
            ("", False),
            (1, True),
        ],
    )
    def test_it_mirrors_vams_asbool(self, value: Any, expected: bool) -> None:
        assert hub_gate.parse_vam_bool(value) is expected

    @pytest.mark.parametrize("value", [None, [], {}])
    def test_a_value_with_no_text_is_refused_not_guessed(self, value: Any) -> None:
        with pytest.raises(hub_gate.PrefsUnreadable):
            hub_gate.parse_vam_bool(value)


class TestSavedFile:
    def test_on_and_off(self, tmp_path: Path) -> None:
        write_hub_prefs(tmp_path, hub=True, downloader=False)
        assert hub_gate.read_saved(tmp_path, "enableHub") is True
        assert hub_gate.read_saved(tmp_path, "enableHubDownloader") is False

    def test_no_file_is_vams_default_off(self, tmp_path: Path) -> None:
        assert hub_gate.VAM_DEFAULT is False
        assert hub_gate.read_saved(tmp_path, "enableHub") is False

    def test_a_missing_key_is_vams_default_off(self, tmp_path: Path) -> None:
        (tmp_path / "prefs.json").write_text('{"firstTimeUser": "false"}', encoding="utf-8")
        assert hub_gate.read_saved(tmp_path, "enableHubDownloader") is False

    def test_a_byte_order_mark_is_fine(self, tmp_path: Path) -> None:
        (tmp_path / "prefs.json").write_bytes(b'\xef\xbb\xbf{"enableHub": "true"}')
        assert hub_gate.read_saved(tmp_path, "enableHub") is True

    @pytest.mark.parametrize("text", ["{not json", "", "[1, 2]", '{"enableHub": null}'])
    def test_a_corrupt_file_is_unreadable(self, tmp_path: Path, text: str) -> None:
        (tmp_path / "prefs.json").write_text(text, encoding="utf-8")
        with pytest.raises(hub_gate.PrefsUnreadable):
            hub_gate.read_saved(tmp_path, "enableHub")

    def test_a_folder_named_prefs_json_is_unreadable(self, tmp_path: Path) -> None:
        (tmp_path / "prefs.json").mkdir()
        with pytest.raises(hub_gate.PrefsUnreadable):
            hub_gate.read_saved(tmp_path, "enableHub")


class TestRefusal:
    async def test_live_on_beats_a_saved_off(self, tmp_path: Path) -> None:
        write_hub_prefs(tmp_path, hub=False)
        t = MockVamTransport()
        _live(t, enableHub=True)
        assert await hub_gate.refusal(t, tmp_path, "enableHub") is None

    async def test_live_off_beats_a_saved_on(self, tmp_path: Path) -> None:
        write_hub_prefs(tmp_path, hub=True)
        t = MockVamTransport()
        _live(t, enableHub=False)
        text = await hub_gate.refusal(t, tmp_path, "enableHub")
        assert text is not None and "Enable Hub" in text

    async def test_live_value_is_asked_by_name(self, tmp_path: Path) -> None:
        t = MockVamTransport()
        _live(t, enableHubDownloader=True)
        await hub_gate.refusal(t, tmp_path, "enableHubDownloader")
        assert t.sent_frames == [("security_pref", {"pref": "enableHubDownloader"})]

    async def test_closed_vam_reads_the_file(self, tmp_path: Path) -> None:
        t = MockVamTransport()
        t.disconnect()
        write_hub_prefs(tmp_path, downloader=True)
        assert await hub_gate.refusal(t, tmp_path, "enableHubDownloader") is None
        write_hub_prefs(tmp_path, downloader=False)
        assert await hub_gate.refusal(t, tmp_path, "enableHubDownloader") is not None

    async def test_a_live_read_that_fails_falls_back_to_the_file(self, tmp_path: Path) -> None:
        t = MockVamTransport()  # connected, but no security_pref answer: "unknown VaM tool"
        write_hub_prefs(tmp_path, hub=True)
        assert await hub_gate.refusal(t, tmp_path, "enableHub") is None

    async def test_no_file_and_closed_vam_refuses_with_vams_default(self, tmp_path: Path) -> None:
        t = MockVamTransport()
        t.disconnect()
        text = await hub_gate.refusal(t, tmp_path, "enableHub")
        assert text is not None and "Preferences > Security" in text

    async def test_a_corrupt_file_refuses_and_says_so(self, tmp_path: Path) -> None:
        t = MockVamTransport()
        t.disconnect()
        (tmp_path / "prefs.json").write_text("{oops", encoding="utf-8")
        text = await hub_gate.refusal(t, tmp_path, "enableHubDownloader")
        assert text is not None
        assert "could not tell" in text and "not valid JSON" in text
        assert "Enable Package Downloader" in text

    async def test_no_known_install_and_closed_vam_refuses(self) -> None:
        t = MockVamTransport()
        t.disconnect()
        text = await hub_gate.refusal(t, None, "enableHub")
        assert text is not None and "could not tell" in text

    @pytest.mark.parametrize(
        ("pref", "label", "what"),
        [
            ("enableHub", "Enable Hub", "read the Hub"),
            ("enableHubDownloader", "Enable Package Downloader", "download from the Hub"),
        ],
    )
    async def test_the_message_names_the_setting_and_where_to_turn_it_on(
        self, tmp_path: Path, pref: str, label: str, what: str
    ) -> None:
        t = MockVamTransport()
        _live(t, **{pref: False})
        text = await hub_gate.refusal(t, tmp_path, pref)
        assert text is not None
        assert f"'{label}'" in text and pref in text and what in text
        assert "VaM > Preferences > Security" in text


class TestInstallLanes:
    """vam_core_install_package: the Hub lanes need "Enable Package Downloader"; a file does not."""

    async def _disp(self, tmp_path: Path, **prefs: bool) -> Any:
        disp, queue, opener, transport = _make_install(tmp_path)
        write_hub_prefs(tmp_path, **prefs)
        transport.disconnect()
        return disp, queue, opener, transport

    async def test_package_with_the_downloader_off_refuses_and_fetches_nothing(
        self, tmp_path: Path
    ) -> None:
        disp, queue, opener, _t = await self._disp(tmp_path, downloader=False)
        try:
            resp = await disp.install_hub_package("p", "c", {"package": PACKAGE})
        finally:
            await queue.aclose()
        assert not resp.ok and resp.category == "precondition_failed"
        assert "Enable Package Downloader" in (resp.error or "")
        assert opener.calls == []
        assert not list((tmp_path / "AddonPackages").glob("*.var"))

    async def test_resource_with_the_downloader_off_refuses_and_fetches_nothing(
        self, tmp_path: Path
    ) -> None:
        disp, queue, opener, _t = await self._disp(tmp_path, downloader=False)
        try:
            resp = await disp.install_hub_package("p", "c", {"resource": "1234"})
        finally:
            await queue.aclose()
        assert not resp.ok and "Enable Package Downloader" in (resp.error or "")
        assert opener.calls == []

    async def test_the_hub_switch_alone_does_not_open_the_downloader(self, tmp_path: Path) -> None:
        # Mirrors VaM: HubDownloader checks only its own switch.
        disp, queue, opener, _t = await self._disp(tmp_path, hub=True, downloader=False)
        try:
            resp = await disp.install_hub_package("p", "c", {"package": PACKAGE})
        finally:
            await queue.aclose()
        assert not resp.ok and opener.calls == []

    async def test_the_downloader_on_is_enough_even_with_the_hub_off(self, tmp_path: Path) -> None:
        disp, queue, opener, _t = await self._disp(tmp_path, hub=False, downloader=True)
        try:
            resp = await disp.install_hub_package("p", "c", {"package": PACKAGE})
        finally:
            await queue.aclose()
        assert resp.ok, resp.error
        assert opener.calls

    async def test_live_off_refuses_though_the_file_says_on(self, tmp_path: Path) -> None:
        disp, queue, opener, transport = _make_install(tmp_path)
        write_hub_prefs(tmp_path, downloader=True)
        _live(transport, enableHubDownloader=False)
        try:
            resp = await disp.install_hub_package("p", "c", {"package": PACKAGE})
        finally:
            await queue.aclose()
        assert not resp.ok and opener.calls == []

    async def test_live_off_refuses_the_resource_lane_too(self, tmp_path: Path) -> None:
        disp, queue, opener, transport = _make_install(tmp_path)
        write_hub_prefs(tmp_path, downloader=True)
        _live(transport, enableHubDownloader=False)
        try:
            resp = await disp.install_hub_package("p", "c", {"resource": "1234"})
        finally:
            await queue.aclose()
        assert not resp.ok and "Enable Package Downloader" in (resp.error or "")
        assert opener.calls == []

    async def test_a_corrupt_prefs_file_refuses_a_hub_install(self, tmp_path: Path) -> None:
        disp, queue, opener, transport = _make_install(tmp_path)
        (tmp_path / "prefs.json").write_text("{oops", encoding="utf-8")
        transport.disconnect()
        try:
            resp = await disp.install_hub_package("p", "c", {"package": PACKAGE})
        finally:
            await queue.aclose()
        assert not resp.ok and "could not tell" in (resp.error or "")
        assert opener.calls == []

    async def test_a_local_file_install_is_not_gated(self, tmp_path: Path) -> None:
        disp, queue, opener, transport = _make_install(tmp_path)
        write_hub_prefs(tmp_path, hub=False, downloader=False)
        transport.disconnect()
        src = tmp_path / "Someone.Thing.1.var"
        src.write_bytes(_var_bytes("Someone", "Thing"))
        try:
            resp = await disp.install_hub_package("p", "c", {"file": str(src)})
        finally:
            await queue.aclose()
        assert "Enable Package Downloader" not in (resp.error or "")
        assert resp.ok, resp.error
        assert opener.calls == []
        assert (tmp_path / "AddonPackages" / "Someone.Thing.1.var").exists()


class TestHubReads:
    """vam_hub_resources needs "Enable Hub" (and never the downloader)."""

    @staticmethod
    async def _router(tmp_path: Path, **prefs: bool) -> Any:
        r, queue = _router(MockVamTransport(), ProviderRegistry())
        r.dispatcher.write_scope = WriteScope(tmp_path)
        r.dispatcher.transport.disconnect()  # type: ignore[attr-defined]
        write_hub_prefs(tmp_path, **prefs)
        return r, queue

    async def test_hub_off_refuses_and_reads_nothing(self, tmp_path: Path) -> None:
        r, queue = await self._router(tmp_path, hub=False, downloader=True)
        reader = rec.Replay(["detail_94"])
        r.hub_reader = reader
        try:
            with pytest.raises(HubToolError) as err:
                await r.route("p", "c", TOOL, {"mode": "detail", "resource": "94"})
        finally:
            await queue.aclose()
        assert err.value.category == "precondition_failed"
        assert "Enable Hub" in str(err.value) and "VaM > Preferences > Security" in str(err.value)
        assert reader.asked == []

    async def test_hub_on_reads_even_with_the_downloader_off(self, tmp_path: Path) -> None:
        r, queue = await self._router(tmp_path, hub=True, downloader=False)
        r.hub_reader = rec.Replay(["detail_94"])
        try:
            out = await r.route("p", "c", TOOL, {"mode": "detail", "resource": "94"})
        finally:
            await queue.aclose()
        assert out["packages"] == ["AcidBubbles.Timeline"]

    async def test_live_off_refuses_while_connected(self, tmp_path: Path) -> None:
        r, queue = _router(MockVamTransport(), ProviderRegistry())
        r.dispatcher.write_scope = WriteScope(tmp_path)
        write_hub_prefs(tmp_path, hub=True)
        _live(r.dispatcher.transport, enableHub=False)  # type: ignore[arg-type]
        reader = rec.Replay(["detail_94"])
        r.hub_reader = reader
        try:
            with pytest.raises(HubToolError, match="Enable Hub"):
                await r.route("p", "c", TOOL, {"mode": "detail", "resource": "94"})
        finally:
            await queue.aclose()
        assert reader.asked == []


class TestViaVamInvoke:
    """vam_invoke is no way round the gate."""

    @staticmethod
    async def _router(tmp_path: Path, transport: MockVamTransport | None = None) -> Any:
        r, queue = _router(transport or MockVamTransport(), ProviderRegistry())
        r.dispatcher.write_scope = WriteScope(tmp_path)
        return r, queue

    async def test_hub_resources_with_enable_hub_off_refuses_and_reads_nothing(
        self, tmp_path: Path
    ) -> None:
        r, queue = await self._router(tmp_path)
        r.dispatcher.transport.disconnect()
        write_hub_prefs(tmp_path, hub=False, downloader=True)
        reader = rec.Replay(["detail_94"])
        r.hub_reader = reader
        try:
            with pytest.raises(HubToolError) as err:
                await r.route(
                    "p",
                    "c",
                    "vam_invoke",
                    {"name": TOOL, "arguments": {"mode": "detail", "resource": "94"}},
                )
        finally:
            await queue.aclose()
        assert "Enable Hub" in str(err.value) and reader.asked == []

    async def test_install_package_by_vam_invoke_never_reaches_the_hub(
        self, tmp_path: Path
    ) -> None:
        # vam_invoke refuses this tool by NAME (the client gates it), so the gate is not even
        # reached; what matters is that no request leaves, with enableHubDownloader off.
        r, queue = await self._router(tmp_path)
        r.dispatcher.transport.disconnect()
        write_hub_prefs(tmp_path, downloader=False)
        opener = CountingOpener()
        r.dispatcher.hub_opener = opener
        try:
            with pytest.raises(HubToolError):
                await r.route(
                    "p",
                    "c",
                    "vam_invoke",
                    {"name": "vam_core_install_package", "arguments": {"package": PACKAGE}},
                )
        finally:
            await queue.aclose()
        assert opener.calls == []


class TestMalformedLiveReply:
    @pytest.mark.parametrize(
        "content",
        [{"prefs": "yes"}, {"prefs": [True]}, {"prefs": {}}, {"prefs": {"other": True}}, {}, None],
    )
    @pytest.mark.parametrize("saved", [True, False])
    async def test_it_falls_back_to_the_file(
        self, tmp_path: Path, content: Any, saved: bool
    ) -> None:
        t = MockVamTransport()
        t.set_response("security_pref", content)
        write_hub_prefs(tmp_path, hub=saved)
        text = await hub_gate.refusal(t, tmp_path, "enableHub")
        assert (text is None) is saved


class TestLiveReadFailureIsLogged:
    async def test_a_connected_vam_that_would_not_answer_logs_a_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        t = MockVamTransport()  # connected; "unknown VaM tool security_pref"
        write_hub_prefs(tmp_path, hub=True)
        with caplog.at_level("WARNING", logger="vam_mcp.hub_gate"):
            assert await hub_gate.refusal(t, tmp_path, "enableHub") is None
        assert any("enableHub" in r.getMessage() for r in caplog.records)
