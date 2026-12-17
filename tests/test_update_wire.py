# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Update-channel spec 7.4.2: VaM's message log says, once, that an update is waiting.

The hub puts only a version-shaped `latestRelease` and a fixed `updateState` on the status
heartbeat it already sends (`hub_status_frame`), and only when something is behind; the bridge
words the line. Nothing the network said reaches the frame except a version that passed
`parse_version`, and the frame re-checks even that (digits and dots, at most 20 characters).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

import vam_mcp
from tests.test_plugin_update import NEW, OLD, staged_root, vam, write_marker
from vam_mcp import plugin_update, update_apply, update_check, updater
from vam_mcp.bundle import Bundle, set_current
from vam_mcp.client import VamClient
from vam_mcp.config_file import config_path
from vam_mcp.dispatch import translate_event
from vam_mcp.link import VamLink
from vam_mcp.operator_config import live_update_settings
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import ProviderStalled, UpdateRequested
from vam_mcp.update_check import (
    FAILED_RATE_LIMITED,
    CheckState,
    read_state,
    state_path,
    update_news,
    write_state,
)
from vam_mcp.update_controls import UpdateControls
from vam_mcp.updater import Response, plain_version
from vam_mcp.wire import (
    Frame,
    FrameReader,
    FrameType,
    UpdateNews,
    encode_frame,
    hub_status_frame,
)

WIRE = Path(__file__).resolve().parent / "fixtures" / "wire"

#: `UpdateControls.respond`'s catch-all (Task 8 review): the unexpected only. A failure the hub
#: expects (a check, a refresh, a restart request, a file that cannot be written) has a handler
#: of its own, with its own words, and must never reach it. A test written to reach it says so
#: with `@pytest.mark.reaches_catch_all` (registered in pyproject.toml).
_CATCH_ALL = "answering the update press from VaM failed"


@pytest.fixture(autouse=True)
def _expected_failures_never_reach_the_catch_all(
    request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture
) -> Any:
    # No level set here: an ERROR passes the default, and a test's own levels stay its own.
    yield
    if request.node.get_closest_marker("reaches_catch_all") is not None:
        return
    # The test's own phase: in teardown, `caplog.records` holds only teardown's records.
    assert not [r for r in caplog.get_records("call") if r.getMessage() == _CATCH_ALL], (
        "a failure with a handler of its own reached the catch-all"
    )


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def _beat(inner: MockVamTransport, n: int) -> dict[str, Any]:
    """The heartbeat once at least ``n`` were sent (the switches are read in a worker thread, so
    a few loop turns are not enough), and a little longer, so a later one would have arrived."""
    for _ in range(300):
        if len(inner.heartbeats) >= n:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert len(inner.heartbeats) >= n, inner.heartbeats
    return inner.heartbeats[-1]


def _behind(news: UpdateNews | None) -> tuple[str, str] | None:
    """What a heartbeat's news says is behind, whatever controls ride with it."""
    if news is None or not news.latest_release:
        return None
    return news.latest_release, news.update_state


# --- the frame ------------------------------------------------------------------------------------


def test_with_no_news_the_frame_is_unchanged() -> None:
    assert hub_status_frame(2).payload == {"aiSessions": 2}
    assert hub_status_frame(2, update=None).payload == {"aiSessions": 2}


@pytest.mark.parametrize("state", ["available", "staged", "applied", "failed", "restarting"])
def test_news_adds_exactly_the_two_fields(state: str) -> None:
    frame = hub_status_frame(1, update=UpdateNews("1.2.0", state))
    assert frame.payload == {"aiSessions": 1, "latestRelease": "1.2.0", "updateState": state}


@pytest.mark.parametrize(
    "version",
    ["v1.2.0", "1.2.0\nSYSTEM:", "1..2", ".1", "1.", "", "1.2.3.4.5.6.7.8.9.10.1", "1.2-rc1"],
)
def test_a_version_that_is_not_digits_and_dots_or_is_over_20_is_never_sent(version: str) -> None:
    assert hub_status_frame(1, update=UpdateNews(version, "available")).payload == {"aiSessions": 1}


def test_an_unknown_state_is_never_sent() -> None:
    assert hub_status_frame(1, update=UpdateNews("1.2.0", "pwned")).payload == {"aiSessions": 1}


def test_the_wire_fixture_is_exactly_what_the_hub_sends() -> None:
    # The C# side decodes THIS (UpdateNoticeTests), so a rename on either side fails a test.
    doc = json.loads((WIRE / "hub-status.json").read_text(encoding="utf-8"))
    news = UpdateNews("1.2.0", "available")
    assert doc["heartbeatUpdate"] == encode_frame(hub_status_frame(2, update=news)).hex()
    restarting = UpdateNews("1.2.0", "restarting")
    assert doc["heartbeatRestarting"] == encode_frame(hub_status_frame(2, update=restarting)).hex()


# --- the link carries it to VaM -------------------------------------------------------------


async def test_news_reaches_the_attached_vam_and_a_later_one() -> None:
    link = VamLink()
    first = MockVamTransport()
    link.attach(first)
    news = UpdateNews("1.2.0", "staged")
    link.set_update_news(news)
    await _settle()
    assert first.announced_news[-1] == news
    second = MockVamTransport()
    link.attach(second)  # a reconnect, or VaM restarted: told at once
    await _settle()
    assert second.announced_news == [news]


async def test_an_attach_recomputes_the_news_rather_than_resending_a_stale_one() -> None:
    # Review I3: the cached news can be a minute old -- "applied 1.1.0" said to the 1.1.0 bridge
    # that just loaded. A VaM that connects is told what is true NOW.
    link = VamLink()
    link.set_update_news(UpdateNews("1.1.0", "applied"))
    asked: list[int] = []

    async def fresh() -> UpdateNews | None:
        asked.append(1)
        return None

    link.set_news_source(fresh)
    inner = MockVamTransport()
    link.attach(inner)
    await _settle()
    assert asked == [1]
    assert inner.announced_news == [None]


async def test_news_computed_before_an_attach_never_replaces_the_attachs_fresh_news() -> None:
    # The race the Task 7 review found: an applier pass reads "staged" from disk, VaM attaches and
    # its refresh reads the truth (nothing behind), and only then does the old pass report. Its
    # news is older than the attach's, so it must not replace it.
    link = VamLink()

    async def fresh() -> UpdateNews | None:
        return None

    link.set_news_source(fresh)
    read = threading.Event()

    def old_pass() -> UpdateNews | None:
        read.wait(5)
        return UpdateNews("1.1.0", "staged")  # what the files said when it began

    applier = asyncio.create_task(link.update_news_from(old_pass))  # the applier pass begins
    await asyncio.sleep(0)
    inner = MockVamTransport()
    link.attach(inner)  # the attach refreshes in the meantime
    await _settle()
    read.set()  # the old pass lands late
    await applier
    await _settle()
    assert inner.announced_news == [None]
    # A pass that starts after the attach is heard.
    later = link.news_token()
    link.set_update_news(UpdateNews("1.1.0", "applied"), since=later)
    await _settle()
    assert inner.announced_news[-1] == UpdateNews("1.1.0", "applied")


async def test_a_refresh_that_began_before_newer_news_does_not_overwrite_it() -> None:
    link = VamLink()
    gate = asyncio.Event()

    async def slow() -> UpdateNews | None:
        await gate.wait()
        return UpdateNews("1.1.0", "staged")  # what was true when the refresh began

    link.set_news_source(slow)
    inner = MockVamTransport()
    link.attach(inner)  # the refresh begins and waits
    await _settle()
    newer = UpdateNews("1.1.0", "applied")
    link.set_update_news(newer, since=link.news_token())
    await _settle()
    gate.set()
    await _settle()
    assert inner.announced_news[-1] == newer
    assert all(news != UpdateNews("1.1.0", "staged") for news in inner.announced_news)


async def test_a_news_source_that_fails_sends_no_stale_news() -> None:
    link = VamLink()
    link.set_update_news(UpdateNews("1.1.0", "applied"))

    async def broken() -> UpdateNews | None:
        raise OSError("disk gone")

    link.set_news_source(broken)
    inner = MockVamTransport()
    link.attach(inner)
    await _settle()
    assert inner.announced_news == [None]


async def test_the_same_news_again_sends_nothing() -> None:
    link = VamLink()
    inner = MockVamTransport()
    link.attach(inner)
    await _settle()
    sent = len(inner.announced)
    link.set_update_news(UpdateNews("1.2.0", "staged"))
    await _settle()
    link.set_update_news(UpdateNews("1.2.0", "staged"))
    await _settle()
    assert len(inner.announced) == sent + 1


async def test_the_count_carries_the_news_too() -> None:
    link = VamLink()
    inner = MockVamTransport()
    link.attach(inner)
    link.set_update_news(UpdateNews("1.2.0", "available"))
    link.set_ai_sessions(3)
    await _settle()
    assert inner.announced[-1] == 3 and inner.announced_news[-1] == UpdateNews("1.2.0", "available")


# --- what the hub says is news --------------------------------------------------------------


def _env(tmp_path: Path) -> dict[str, str]:
    return {"VAM_MCP_STATE_DIR": str(tmp_path / "state")}


def test_nothing_behind_is_no_news(tmp_path: Path) -> None:
    env = _env(tmp_path)
    write_state(state_path(env), CheckState(checked_at=1.0, latest="1.0.0"))
    root = vam(tmp_path / "VaM", OLD)
    assert update_news(env, vam_root=root, hub="1.0.0", vam_starts=lambda: []) is None


def test_a_newer_release_is_available(tmp_path: Path) -> None:
    env = _env(tmp_path)
    write_state(state_path(env), CheckState(checked_at=1.0, latest="1.1.0"))
    root = vam(tmp_path / "VaM", OLD)
    news = update_news(env, vam_root=root, hub="1.1.0", vam_starts=lambda: [])
    assert news == UpdateNews("1.1.0", "available")


def test_a_hub_switched_to_the_release_is_restarting_not_available(tmp_path: Path) -> None:
    # Round 2, minor 1: current.json names the release, this process still runs the older hub.
    # Nothing is left to install; the hub restarts into it once idle. The news says so, never
    # "available" (which a press could not act on).
    env = _env(tmp_path)
    write_state(state_path(env), CheckState(checked_at=1.0, latest="99.0.0"))
    root = vam(tmp_path / "VaM", None)
    bundle = _bundle(tmp_path)
    set_current(bundle, "99.0.0")
    news = update_news(env, vam_root=root, vam_starts=lambda: [], bundle=bundle)
    assert news == UpdateNews("99.0.0", "restarting")
    # the same files without the switch: still available
    assert update_news(env, vam_root=root, vam_starts=lambda: [], bundle=None) == UpdateNews(
        "99.0.0", "available"
    )


def test_a_switched_hub_with_the_plugin_still_to_download_is_available(tmp_path: Path) -> None:
    env = _env(tmp_path)
    write_state(state_path(env), CheckState(checked_at=1.0, latest="99.0.0"))
    root = vam(tmp_path / "VaM", OLD)  # the plugin half is behind and not staged
    bundle = _bundle(tmp_path)
    set_current(bundle, "99.0.0")
    news = update_news(env, vam_root=root, vam_starts=lambda: [], bundle=bundle)
    assert news == UpdateNews("99.0.0", "available")


def test_a_hub_switched_past_the_release_restarts_into_what_current_json_names(
    tmp_path: Path,
) -> None:
    env = _env(tmp_path)
    write_state(state_path(env), CheckState(checked_at=1.0, latest="99.0.0"))
    root = vam(tmp_path / "VaM", None)
    bundle = _bundle(tmp_path)
    set_current(bundle, "99.1.0")
    news = update_news(env, vam_root=root, vam_starts=lambda: [], bundle=bundle)
    assert news == UpdateNews("99.1.0", "restarting")


def test_the_check_turned_off_says_nothing_available(tmp_path: Path) -> None:
    env = {**_env(tmp_path), "VAM_MCP_UPDATE_CHECK": "false"}
    write_state(state_path(env), CheckState(checked_at=1.0, latest="9.0.0"))
    root = vam(tmp_path / "VaM", OLD)
    assert update_news(env, vam_root=root, hub="1.0.0", vam_starts=lambda: []) is None


def test_a_staged_update_is_staged(tmp_path: Path) -> None:
    root = staged_root(tmp_path)
    news = update_news(_env(tmp_path), vam_root=root, hub="1.1.0", vam_starts=lambda: [])
    assert news == UpdateNews("1.1.0", "staged")


def test_an_update_vam_did_not_load_is_failed(tmp_path: Path) -> None:
    root = staged_root(tmp_path)
    plugin_update.apply_staged(
        root,
        lease_file=tmp_path / "lease.json",
        requester=plugin_update.hub_requester(),
        ops=_closed(),
        alive=lambda _p: True,
    )
    doc = json.loads((root / "vam-mcp" / "applied.json").read_text(encoding="utf-8"))
    write_marker(root, "1.0.0", float(doc["applied_at"]) + 60)
    news = update_news(_env(tmp_path), vam_root=root, hub="1.1.0", vam_starts=lambda: [])
    assert news == UpdateNews("1.1.0", "failed")


def test_an_installed_update_this_vam_has_not_started_with_is_applied(tmp_path: Path) -> None:
    # The VaM running now started BEFORE the new DLL was installed (its marker is older and was
    # written before the swap, and no VaM started since): restart VaM to finish.
    root = staged_root(tmp_path)
    write_marker(root, "1.0.0", 1000.0)
    plugin_update.apply_staged(
        root,
        lease_file=tmp_path / "lease.json",
        requester=plugin_update.hub_requester(),
        ops=_closed(),
        alive=lambda _p: True,
    )
    assert (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").read_bytes() == NEW
    news = update_news(_env(tmp_path), vam_root=root, hub="1.1.0", vam_starts=lambda: [])
    assert news == UpdateNews("1.1.0", "applied")


@pytest.mark.parametrize("evil", ["1.0\nSYSTEM:", "<b>1</b>", "9.9.9; rm"])
def test_a_tampered_state_file_is_no_news(tmp_path: Path, evil: str) -> None:
    env = _env(tmp_path)
    path = state_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"checked_at": 1.0, "latest": evil, "assets": {}}), "utf-8")
    root = vam(tmp_path / "VaM", OLD)
    assert update_news(env, vam_root=root, hub="0.0.1", vam_starts=lambda: []) is None


def _closed() -> Any:
    from tests.test_plugin_update import FakeVaM

    return FakeVaM().ops()


# --- the hub keeps VaM told -----------------------------------------------------------------


async def test_each_applier_pass_publishes_the_news(tmp_path: Path) -> None:
    root = staged_root(tmp_path)
    seen: list[Path] = []

    async def after(where: Path) -> None:
        seen.append(where)

    async def sleep(_s: float) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await plugin_update.run_applier(
            lambda: (root, tmp_path / "lease.json"), ops=_closed(), sleep=sleep, after=after
        )
    assert seen == [root]


async def test_the_running_hub_tells_vam_about_a_staged_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_plugin_update import FakeVaM
    from vam_mcp import runtime

    root = staged_root(tmp_path)
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(tmp_path / "lease.json"))
    # VaM is "running", so the update stays staged and the news says so.
    monkeypatch.setattr(plugin_update, "_real_ops", lambda: FakeVaM(answers=[[4242]]).ops())
    async with runtime.running_hub(port=0) as running:
        inner = MockVamTransport()
        running.link.attach(inner)
        for _ in range(200):
            if inner.announced_news and _behind(inner.announced_news[-1]) is not None:
                break
            await asyncio.sleep(0.05)
    assert _behind(inner.announced_news[-1]) == ("1.1.0", "staged")


async def test_the_running_hub_tells_a_vam_that_connects_what_is_true_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I3, the hub's half: the minute-old cached news must not reach a VaM that attaches.
    from tests.test_plugin_update import FakeVaM
    from vam_mcp import runtime

    root = staged_root(tmp_path)
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(tmp_path / "lease.json"))
    monkeypatch.setattr(plugin_update, "_real_ops", lambda: FakeVaM(answers=[[4242]]).ops())
    async with runtime.running_hub(port=0) as running:
        first = MockVamTransport()
        running.link.attach(first)
        for _ in range(200):
            if first.announced_news and _behind(first.announced_news[-1]) is not None:
                break
            await asyncio.sleep(0.05)
        assert _behind(first.announced_news[-1]) == ("1.1.0", "staged")
        # The staged update goes (installed by hand, say) between two passes of the applier.
        (root / "vam-mcp" / "staged" / "pending.json").unlink()
        second = MockVamTransport()
        running.link.attach(second)
        for _ in range(100):
            if second.announced_news:
                break
            await asyncio.sleep(0.05)
    assert _behind(second.announced_news[0]) is None


# --- 1.2 spec B2: the switches and the update controls ride on the same heartbeat ----------------


def _controls(
    latest: str = "",
    state: str = "",
    *,
    auto: bool = False,
    check: bool = True,
    result: str | None = None,
) -> UpdateNews:
    return UpdateNews(
        latest, state, auto_update=auto, update_check=check, result=result, controls=True
    )


def test_heartbeat_carries_the_switches_and_the_capability() -> None:
    # Nothing behind: the switches and the capability still go, so VaM can offer Check.
    assert hub_status_frame(2, update=_controls(auto=True, check=True)).payload == {
        "aiSessions": 2,
        "autoUpdate": True,
        "updateCheck": True,
        "updateControls": 1,
    }
    assert hub_status_frame(0, update=_controls(auto=False, check=False)).payload == {
        "aiSessions": 0,
        "autoUpdate": False,
        "updateCheck": False,
        "updateControls": 1,
    }
    # Something behind: the 1.1 fields as before, then the new ones.
    assert hub_status_frame(1, update=_controls("1.2.0", "available", auto=True)).payload == {
        "aiSessions": 1,
        "latestRelease": "1.2.0",
        "updateState": "available",
        "autoUpdate": True,
        "updateCheck": True,
        "updateControls": 1,
    }
    # A hub that has no handler for a press never offers the controls: the 1.1 frame exactly.
    plain = UpdateNews("1.2.0", "available", auto_update=True, update_check=True, result="saved")
    assert hub_status_frame(1, update=plain).payload == {
        "aiSessions": 1,
        "latestRelease": "1.2.0",
        "updateState": "available",
    }


def test_switches_the_hub_could_not_read_are_left_out_and_the_capability_stays() -> None:
    unread = UpdateNews("", "", auto_update=None, update_check=None, controls=True)
    assert hub_status_frame(2, update=unread).payload == {"aiSessions": 2, "updateControls": 1}
    one = UpdateNews("", "", auto_update=False, update_check=None, controls=True)
    assert hub_status_frame(2, update=one).payload == {
        "aiSessions": 2,
        "autoUpdate": False,
        "updateControls": 1,
    }


def test_the_unread_switches_fixture_is_exactly_what_the_hub_sends() -> None:
    # The C# side decodes THIS (UpdateNoticeTests): the Update section stays, with no switch.
    # scripts/wire_fixtures.py's UNREAD_NEWS, written out.
    news = UpdateNews("1.2.0", "available", auto_update=None, update_check=None, controls=True)
    doc = json.loads((WIRE / "hub-status.json").read_text(encoding="utf-8"))
    assert doc["heartbeatControlsUnread"] == encode_frame(hub_status_frame(2, update=news)).hex()
    payload = FrameReader().feed(bytes.fromhex(doc["heartbeatControlsUnread"]))[0].payload
    assert payload["updateControls"] == 1
    assert "autoUpdate" not in payload and "updateCheck" not in payload


def test_heartbeat_switches_are_json_booleans_and_the_capability_the_number_1() -> None:
    raw = json.loads(encode_frame(hub_status_frame(2, update=_controls(auto=True))).decode()[4:])
    assert raw["payload"]["autoUpdate"] is True and raw["payload"]["updateCheck"] is True
    assert raw["payload"]["updateControls"] == 1 and raw["payload"]["updateControls"] is not True


#: The fixed `updateResult` vocabulary (1.2 spec B3 + F2), written out here rather than read from
#: wire.UPDATE_RESULTS (evidence rule 2).
RESULTS = (
    "checked",
    "up_to_date",
    "busy",
    "rate_limited",
    "failed",
    "env_override",
    "saved",
    "hub_first",
    "started",
)


@pytest.mark.parametrize("result", RESULTS)
def test_heartbeat_result_only_from_the_fixed_list(result: str) -> None:
    from vam_mcp.wire import UPDATE_RESULTS

    assert UPDATE_RESULTS == RESULTS
    payload = hub_status_frame(1, update=_controls(result=result)).payload
    assert payload["updateResult"] == result


@pytest.mark.parametrize(
    "result", ["", "SAVED", "saved\n", " saved", "applied", "available", "Update now: C:/evil"]
)
def test_a_result_outside_the_fixed_list_is_never_sent(result: str) -> None:
    payload = hub_status_frame(1, update=_controls(result=result)).payload
    assert "updateResult" not in payload and payload["updateControls"] == 1


def test_no_result_is_no_result_field() -> None:
    assert "updateResult" not in hub_status_frame(1, update=_controls()).payload


def test_the_controls_fixture_is_exactly_what_the_hub_sends() -> None:
    # The C# side decodes THIS (UpdateNoticeTests): a 1.1-era parser reads its count and news and
    # ignores the rest; the 1.2 bridge reads the controls.
    # scripts/wire_fixtures.py's CONTROLS_NEWS, written out (importing the script would put it
    # under mypy's strict checking, which it was never written for).
    news = _controls("1.2.0", "available", auto=True, check=True, result="saved")
    doc = json.loads((WIRE / "hub-status.json").read_text(encoding="utf-8"))
    assert doc["heartbeatControls"] == encode_frame(hub_status_frame(2, update=news)).hex()
    payload = FrameReader().feed(bytes.fromhex(doc["heartbeatControls"]))[0].payload
    assert payload["latestRelease"] == "1.2.0" and payload["updateControls"] == 1
    assert payload["autoUpdate"] is True and payload["updateResult"] == "saved"


def test_the_1_1_frames_are_unchanged() -> None:
    # The heartbeats a 1.1 hub sent, byte for byte: what 1.0-1.1 bridges were tested against.
    doc = json.loads((WIRE / "hub-status.json").read_text(encoding="utf-8"))
    assert doc["heartbeat"] == (
        "0000003f7b2274797065223a2022686561727462656174222c20226964223a206e756c6c2c20227061796c"
        "6f6164223a207b22616953657373696f6e73223a20327d7d"
    )
    assert (
        doc["heartbeatUpdate"]
        == encode_frame(hub_status_frame(2, update=UpdateNews("1.2.0", "available"))).hex()
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("update_requested_check", UpdateRequested("check", None, None)),
        ("update_requested_apply", UpdateRequested("apply", None, None)),
        ("update_requested_set_auto_on", UpdateRequested("set", "auto_update", True)),
        ("update_requested_set_check_off", UpdateRequested("set", "update_check", False)),
    ],
)
def test_the_update_requested_fixtures_are_read_by_the_hub(
    name: str, expected: UpdateRequested
) -> None:
    # The bytes the 1.2 bridge must send (its SimpleJSON writes a bool as text), read here.
    doc = json.loads((WIRE / "events" / f"{name}.json").read_text(encoding="utf-8"))
    (frame,) = FrameReader().feed(bytes.fromhex(doc["frame"]))
    assert frame.type is FrameType.EVENT
    assert translate_event(frame) == expected


# --- the link offers them, and only an attached session that was offered them may press --------


def _link_with_controls(
    switches: tuple[bool, bool] = (False, True),
) -> tuple[VamLink, list[UpdateRequested]]:
    link = VamLink()
    pressed: list[UpdateRequested] = []
    link.enable_update_controls(lambda: switches, pressed.append)
    return link, pressed


async def test_the_link_offers_the_controls_with_the_live_switches() -> None:
    link, _ = _link_with_controls((True, True))
    inner = MockVamTransport()
    link.attach(inner)
    assert await _beat(inner, 1) == {
        "aiSessions": 0,
        "autoUpdate": True,
        "updateCheck": True,
        "updateControls": 1,
    }
    link.set_update_news(UpdateNews("1.2.0", "available"))
    beat = await _beat(inner, 2)
    assert beat["latestRelease"] == "1.2.0" and beat["updateControls"] == 1


async def test_a_vam_attached_before_the_controls_were_enabled_is_offered_them() -> None:
    link = VamLink()
    inner = MockVamTransport()
    link.attach(inner)
    assert "updateControls" not in await _beat(inner, 1)
    link.enable_update_controls(lambda: (False, True), lambda _event: None)
    assert (await _beat(inner, 2))["updateControls"] == 1


async def test_switches_that_cannot_be_read_keep_the_controls_and_leave_the_switches_out() -> None:
    # Task 8 review: a beat without `updateControls` makes VaM drop its whole Update section, so a
    # failed read keeps the capability. Never read: no switch values, and VaM draws neither.
    def broken() -> tuple[bool, bool]:
        raise OSError("config folder gone")

    link = VamLink()
    link.enable_update_controls(broken, lambda _event: None)
    inner = MockVamTransport()
    link.attach(inner)
    link.set_update_news(UpdateNews("99.0.0", "available"))
    beat = await _beat(inner, 2)
    assert beat == {
        "aiSessions": 0,
        "latestRelease": "99.0.0",
        "updateState": "available",
        "updateControls": 1,
    }


async def test_switches_that_cannot_be_read_now_send_the_last_ones_read() -> None:
    reads: list[tuple[bool, bool] | None] = [(True, False)]

    def flaky() -> tuple[bool, bool]:
        got = reads[-1]
        if got is None:
            raise OSError("config.toml is being written")
        return got

    link = VamLink()
    link.enable_update_controls(flaky, lambda _event: None)
    inner = MockVamTransport()
    link.attach(inner)
    first = await _beat(inner, 1)
    assert (first["autoUpdate"], first["updateCheck"]) == (True, False)
    reads.append(None)
    link.set_update_result("saved")
    beat = await _beat(inner, 2)
    assert beat == {
        "aiSessions": 0,
        "autoUpdate": True,
        "updateCheck": False,
        "updateControls": 1,
        "updateResult": "saved",
    }
    reads.append((False, True))  # a read that works again wins over the remembered one
    link.set_update_result(None)
    beat = await _beat(inner, 3)
    assert (beat["autoUpdate"], beat["updateCheck"]) == (False, True)


async def test_a_link_without_a_handler_never_offers_the_controls() -> None:
    link = VamLink()
    inner = MockVamTransport()
    link.attach(inner)
    link.set_update_news(UpdateNews("1.2.0", "available"))
    await _settle()
    assert all("updateControls" not in beat for beat in inner.heartbeats)


async def test_a_result_is_sent_at_once_and_a_new_session_starts_without_one() -> None:
    link, _ = _link_with_controls()
    first = MockVamTransport()
    link.attach(first)
    await _beat(first, 1)
    link.set_update_result("saved")
    assert (await _beat(first, 2))["updateResult"] == "saved"
    second = MockVamTransport()
    link.attach(second)
    assert "updateResult" not in await _beat(second, 1)


async def test_event_before_attach_is_dropped() -> None:
    from vam_mcp.runtime import pump_connection

    link, pressed = _link_with_controls()
    stale, live = MockVamTransport(), MockVamTransport()
    # Never attached: a press from it reaches nothing.
    assert link.request_update(stale, UpdateRequested("apply", None, None)) is False
    link.attach(live)
    assert link.request_update(stale, UpdateRequested("apply", None, None)) is False
    assert pressed == []
    # The attached one is heard, through the connection's own pump.
    pump = asyncio.create_task(pump_connection(link, live))
    await _settle()
    live.emit(UpdateRequested("check", None, None))
    await _settle()
    assert pressed == [UpdateRequested("check", None, None)]
    live.disconnect()
    await asyncio.wait_for(pump, 1.0)
    # Detached: heard no more.
    assert link.request_update(live, UpdateRequested("check", None, None)) is False
    assert pressed == [UpdateRequested("check", None, None)]


async def test_a_press_never_reaches_the_registry_queue() -> None:
    from vam_mcp.runtime import pump_connection

    link, _ = _link_with_controls()
    live = MockVamTransport()
    pump = asyncio.create_task(pump_connection(link, live))
    await _settle()
    live.emit(UpdateRequested("check", None, None))
    live.disconnect()
    await asyncio.wait_for(pump, 1.0)
    queued = []
    while not link._events.empty():
        queued.append(link._events.get_nowait())
    assert not any(isinstance(event, UpdateRequested) for event in queued)


# --- the client: only after it offered the controls, and a bad press is said once ---------------


class _Chan:
    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self._incoming: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def receive(self) -> bytes:
        return await self._incoming.get()

    def inject(self, payload: dict[str, Any]) -> None:
        self._incoming.put_nowait(encode_frame(Frame(type=FrameType.EVENT, payload=payload)))

    def close(self) -> None:
        self._incoming.put_nowait(b"")


STALL = {
    "event": "plugin_stall",
    "host": "4:atom|4:Girl|plugin#2_X",
    "scope": "atom",
    "atom": "Girl",
    "storable": "plugin#2_X",
    "elapsedMs": "14968",
}
CHECK = {"event": "update_requested", "mode": "check"}


async def _next(client: VamClient) -> Any:
    return await asyncio.wait_for(anext(client.events()), 1.0)


async def test_a_session_never_offered_the_controls_cannot_press() -> None:
    chan = _Chan()
    client = VamClient(chan)
    client.start()
    chan.inject(CHECK)  # before any heartbeat: the session has not been offered the controls
    await client.announce_ai_sessions(1, UpdateNews("1.2.0", "available"))  # a 1.1-shaped beat
    chan.inject(CHECK)
    chan.inject(STALL)
    assert isinstance(await _next(client), ProviderStalled)  # neither press got through
    await client.announce_ai_sessions(1, _controls())
    chan.inject(CHECK)
    assert await _next(client) == UpdateRequested("check", None, None)
    await client.aclose()


async def test_malformed_event_logs_once_without_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    chan = _Chan()
    client = VamClient(chan)
    client.start()
    await client.announce_ai_sessions(0, _controls())
    with caplog.at_level("DEBUG", logger="vam_mcp.client"):
        for bad in ({"mode": "rollback"}, {"mode": "set", "setting": "x", "on": "1"}, {}):
            chan.inject({"event": "update_requested", **bad})
        chan.inject(CHECK)
        assert await _next(client) == UpdateRequested("check", None, None)
    said = [
        r
        for r in caplog.records
        if r.levelno >= logging.INFO and "update_requested" in r.getMessage()
    ]
    assert len(said) == 1, [r.getMessage() for r in said]
    assert said[0].exc_info is None and said[0].levelno == logging.WARNING
    await client.aclose()


async def test_a_press_before_the_controls_is_said_once_too(
    caplog: pytest.LogCaptureFixture,
) -> None:
    chan = _Chan()
    client = VamClient(chan)
    client.start()
    with caplog.at_level("DEBUG", logger="vam_mcp.client"):
        for _ in range(3):
            chan.inject(CHECK)
        chan.inject(STALL)
        assert isinstance(await _next(client), ProviderStalled)
    said = [r for r in caplog.records if r.levelno >= logging.INFO]
    assert len(said) == 1 and said[0].exc_info is None
    await client.aclose()


# --- the hub's answer to a press (1.2 spec B3) ---------------------------------------------------


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _release_body(tag: str) -> bytes:
    asset = {
        "name": "VamMcpBridge.dll",
        "browser_download_url": "https://github.com/holomancer/vam-mcp/releases/download/x.dll",
        "size": 1234,
        "digest": "sha256:" + "a" * 64,
    }
    return json.dumps({"tag_name": tag, "assets": [asset]}).encode()


class _Fetch:
    def __init__(self, response: Response | None = None) -> None:
        self.response = response or Response(200, {"ETag": '"e"'}, _release_body("v99.0.0"))
        self.calls = 0

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> Response:
        self.calls += 1
        return self.response


def _hub_version() -> str:
    version = plain_version(vam_mcp.__version__)
    assert version is not None
    return version


def _bundle(tmp_path: Path) -> Bundle:
    """A release bundle's folders as an update sees them (no current.json yet: the hub runs this
    process's version), so the hub half is one this hub can apply."""
    root = tmp_path / "VaMB" / "vam-mcp"
    root.mkdir(parents=True, exist_ok=True)
    return Bundle(
        root=root,
        vam_root=root.parent,
        python=root / "python" / "python.exe",
        boot=root / "boot.py",
    )


_NO_BUNDLE: Any = object()


def _make(
    tmp_path: Path,
    *,
    env: dict[str, str] | None = None,
    fetch: _Fetch | None = None,
    run_update: Any = None,
    clock: _Clock | None = None,
    wall: float = 2_000_000_000.0,
    vam_root: Path | None = None,
    bundle: Any = None,
    restart: Any = None,
) -> tuple[UpdateControls, list[str | None]]:
    reports: list[str | None] = []
    controls = UpdateControls(
        env if env is not None else _env(tmp_path),
        vam_root=vam_root,
        report=reports.append,
        run_update=run_update,
        fetch=fetch or _Fetch(),
        clock=clock or _Clock(),
        wall=lambda: wall,
        bundle=None
        if bundle is _NO_BUNDLE
        else bundle
        if bundle is not None
        else _bundle(tmp_path),
        restart=restart,
    )
    return controls, reports


async def test_check_floor_is_five_minutes(tmp_path: Path) -> None:
    clock, fetch = _Clock(), _Fetch()
    controls, reports = _make(tmp_path, fetch=fetch, clock=clock)
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert fetch.calls == 1
    assert read_state(state_path(_env(tmp_path))).latest == "99.0.0"  # health and news see it
    clock.now += 299.9
    assert await controls.respond(UpdateRequested("check", None, None)) == "rate_limited"
    assert fetch.calls == 1  # no request inside the floor
    clock.now += 0.1  # 300 s after the press that asked
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert fetch.calls == 2
    assert reports == ["checked", "rate_limited", "checked"]


async def test_a_press_inside_the_floor_does_not_move_it(tmp_path: Path) -> None:
    clock, fetch = _Clock(), _Fetch()
    controls, _ = _make(tmp_path, fetch=fetch, clock=clock)
    await controls.respond(UpdateRequested("check", None, None))
    clock.now += 200
    await controls.respond(UpdateRequested("check", None, None))  # refused
    clock.now += 100
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"


async def test_a_check_that_made_no_request_does_not_start_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _env(tmp_path)
    fetch = _Fetch()
    controls, _ = _make(tmp_path, fetch=fetch)
    with update_check._check_lock(state_path(env)) as held:
        assert held
        assert await controls.respond(UpdateRequested("check", None, None)) == "busy"
    monkeypatch.setattr(updater, "RELEASE_SOURCE", "none")
    assert await controls.respond(UpdateRequested("check", None, None)) == "failed"
    monkeypatch.undo()
    assert fetch.calls == 0
    # Neither asked GitHub, so neither used the floor up: this press asks at once.
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert fetch.calls == 1


async def test_a_check_inside_githubs_wait_does_not_start_the_floor(tmp_path: Path) -> None:
    env, wall = _env(tmp_path), 2_000_000_000.0
    write_state(
        state_path(env),
        CheckState(checked_at=wall - 10, retry_at=wall + 600, failed=FAILED_RATE_LIMITED),
    )
    fetch = _Fetch()
    controls, _ = _make(tmp_path, fetch=fetch, wall=wall)
    assert await controls.respond(UpdateRequested("check", None, None)) == "rate_limited"
    write_state(state_path(env), CheckState(checked_at=wall - 10))  # the wait is over
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert fetch.calls == 1


async def test_a_check_respects_githubs_rate_limit_wait(tmp_path: Path) -> None:
    env, wall = _env(tmp_path), 2_000_000_000.0
    write_state(
        state_path(env),
        CheckState(checked_at=wall - 10, retry_at=wall + 600, failed=FAILED_RATE_LIMITED),
    )
    fetch = _Fetch()
    controls, _ = _make(tmp_path, fetch=fetch, wall=wall)
    assert await controls.respond(UpdateRequested("check", None, None)) == "rate_limited"
    assert fetch.calls == 0


async def test_a_check_github_rate_limits_now_is_rate_limited(tmp_path: Path) -> None:
    wall = 2_000_000_000.0
    fetch = _Fetch(Response(403, {"X-RateLimit-Reset": str(int(wall + 3600))}, b""))
    controls, _ = _make(tmp_path, fetch=fetch, wall=wall)
    assert await controls.respond(UpdateRequested("check", None, None)) == "rate_limited"
    assert fetch.calls == 1


async def test_a_check_that_fails_is_failed(tmp_path: Path) -> None:
    fetch = _Fetch(Response(500, {}, b""))
    controls, _ = _make(tmp_path, fetch=fetch)
    assert await controls.respond(UpdateRequested("check", None, None)) == "failed"


async def test_a_check_that_finds_nothing_newer_is_up_to_date(tmp_path: Path) -> None:
    body = _release_body("v" + _hub_version())
    controls, _ = _make(tmp_path, fetch=_Fetch(Response(200, {}, body)))
    assert await controls.respond(UpdateRequested("check", None, None)) == "up_to_date"


async def test_a_check_while_another_hub_checks_is_busy(tmp_path: Path) -> None:
    env = _env(tmp_path)
    fetch = _Fetch()
    controls, _ = _make(tmp_path, fetch=fetch)
    with update_check._check_lock(state_path(env)) as held:
        assert held
        assert await controls.respond(UpdateRequested("check", None, None)) == "busy"
    assert fetch.calls == 0


class _Runner:
    """The hub's `vam_mcp_update` runner, faked: records each call and its thread."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls: list[tuple[dict[str, Any], Any, int]] = []
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, arguments: Mapping[str, Any], requester: Any) -> dict[str, Any]:
        self.calls.append((dict(arguments), requester, threading.get_ident()))
        self.gate.wait(5)
        if self.error is not None:
            raise self.error
        return {"mode": "apply", "applied": ["hub"]}


def _known_release(tmp_path: Path, version: str = "99.0.0") -> None:
    write_state(state_path(_env(tmp_path)), CheckState(checked_at=1.0, latest=version))


async def test_apply_from_vam_uses_the_hub_requester_and_reports_started_then_state(
    tmp_path: Path,
) -> None:
    _known_release(tmp_path)
    runner = _Runner()
    controls, reports = _make(tmp_path, run_update=runner)
    result = await controls.respond(UpdateRequested("apply", None, None))
    ((arguments, requester, thread),) = runner.calls
    assert arguments == {"mode": "apply", "version": "99.0.0", "parts": "both"}
    assert requester == plugin_update.hub_requester()
    assert thread != threading.get_ident()  # off the event loop
    # "started" at once; then the end state comes through updateState, so the result clears.
    assert reports == ["started", None] and result is None


async def test_a_second_apply_while_one_runs_is_busy(tmp_path: Path) -> None:
    _known_release(tmp_path)
    runner = _Runner()
    runner.gate.clear()
    controls, reports = _make(tmp_path, run_update=runner)
    first = asyncio.create_task(controls.respond(UpdateRequested("apply", None, None)))
    for _ in range(200):
        if runner.calls:
            break
        await asyncio.sleep(0.01)
    assert await controls.respond(UpdateRequested("apply", None, None)) == "busy"
    runner.gate.set()
    assert await first is None
    assert len(runner.calls) == 1
    # D-093: "busy" is the press's own answer; the heartbeat keeps "started" while the apply runs.
    assert reports == ["started", "started", None]


@pytest.mark.parametrize(
    ("current", "installed", "staged", "not_loaded", "expect"),
    [
        # (current.json, installed plugin, staged plugin, installed-not-loaded) -> Left fields
        (None, None, None, None, (True, False, False, False)),  # the hub alone is behind
        ("99.0.0", None, None, None, (False, False, False, True)),  # switched: waits to restart
        ("98.0.0", None, None, None, (True, False, False, False)),  # switched to an older one
        ("99.0.0", "1.0.0", None, None, (False, False, True, True)),  # plugin still to download
        ("98.0.0", "1.0.0", None, None, (True, False, True, False)),
        ("98.0.0", "1.0.0", "99.0.0", None, (True, False, False, True)),  # plugin staged
        ("98.0.0", "1.0.0", "98.0.0", None, (True, False, True, False)),  # an older one staged
        ("98.0.0", "99.0.0", None, "99.0.0", (True, False, False, True)),  # installed, not loaded
        ("98.0.0", "99.0.0", None, "98.0.0", (True, False, False, False)),
        ("98.0.0", "99.0.0", None, None, (True, False, False, False)),
        ("99.1.0", None, None, None, (False, False, False, True)),  # switched past it
    ],
)
def test_what_is_left_to_do_is_judged_from_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    current: str | None,
    installed: str | None,
    staged: str | None,
    not_loaded: str | None,
    expect: tuple[bool, bool, bool, bool],
) -> None:
    bundle = _bundle(tmp_path)
    if current is not None:
        set_current(bundle, current)
    root = tmp_path / "VaM"
    monkeypatch.setattr(update_check, "installed_plugin", lambda _root: installed)
    monkeypatch.setattr(plugin_update, "staged_version", lambda _root: staged)
    monkeypatch.setattr(plugin_update, "installed_not_loaded", lambda _root: not_loaded)
    left = update_apply.left_to_do(bundle, root, "99.0.0")
    assert (left.hub, left.hub_stuck, left.plugin, left.waiting) == expect
    assert left.switched is (current is not None and current >= "99.0.0")


def test_what_is_left_to_do_without_a_bundle_or_a_vam(tmp_path: Path) -> None:
    left = update_apply.left_to_do(None, None, "99.0.0")
    assert (left.hub, left.hub_stuck, left.plugin, left.waiting) == (False, True, False, False)
    assert left.behind
    mine = update_apply.left_to_do(None, None, _hub_version())
    assert not mine.behind  # this hub's own version: nothing left
    bundle = _bundle(tmp_path)
    set_current(bundle, _hub_version())  # names the version this process runs: no restart due
    assert not update_apply.left_to_do(bundle, None, _hub_version()).behind


def test_installed_not_loaded_is_the_applied_version_while_vam_runs_an_older_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "VaM"
    monkeypatch.setattr(plugin_update, "applied_version", lambda _root: "1.1.0")
    monkeypatch.setattr(plugin_update, "running_version", lambda _root: "1.0.0")
    assert plugin_update.installed_not_loaded(root) == "1.1.0"
    monkeypatch.setattr(plugin_update, "running_version", lambda _root: "1.1.0")
    assert plugin_update.installed_not_loaded(root) is None
    monkeypatch.setattr(plugin_update, "running_version", lambda _root: None)
    assert plugin_update.installed_not_loaded(root) is None


@pytest.mark.parametrize("latest", ["", "not-a-version"])
async def test_an_apply_press_before_any_release_is_known_runs_nothing(
    tmp_path: Path, latest: str
) -> None:
    write_state(state_path(_env(tmp_path)), CheckState(checked_at=1.0, latest=latest))
    runner = _Runner()
    controls, reports = _make(tmp_path, run_update=runner)
    assert await controls.respond(UpdateRequested("apply", None, None)) == "up_to_date"
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert runner.calls == []


async def test_apply_floor_is_a_minute_between_runner_calls(tmp_path: Path) -> None:
    # Even a hostile bridge cannot turn presses into downloads: one runner call a minute per hub.
    _known_release(tmp_path)
    clock, runner = _Clock(), _Runner()
    controls, reports = _make(tmp_path, run_update=runner, clock=clock)
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    clock.now += 59.9
    assert await controls.respond(UpdateRequested("apply", None, None)) == "rate_limited"
    assert len(runner.calls) == 1
    clock.now += 0.1
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert len(runner.calls) == 2
    assert reports == ["started", None, "rate_limited", "started", None]


async def test_an_apply_that_runs_nothing_does_not_start_the_floor(tmp_path: Path) -> None:
    _known_release(tmp_path, _hub_version())  # nothing newer: no runner call
    runner = _Runner()
    controls, _ = _make(tmp_path, run_update=runner)  # the clock stands still throughout
    assert await controls.respond(UpdateRequested("apply", None, None)) == "up_to_date"
    _known_release(tmp_path)  # a newer one is found: the press runs at once
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert len(runner.calls) == 1


async def test_an_apply_press_while_the_plugin_is_staged_never_calls_the_runner(
    tmp_path: Path,
) -> None:
    # The plugin release is already staged (it waits for VaM to close): a press re-downloads
    # nothing and asks GitHub nothing; the answer is the staged updateState.
    root = staged_root(tmp_path)  # installed OLD, NEW staged
    staged = plugin_update.update_status(root, vam_starts=lambda: [])
    assert staged is not None and staged["state"] == "staged"
    _known_release(tmp_path, staged["version"])
    fetch, runner = _Fetch(), _Runner()
    controls, reports = _make(
        tmp_path, run_update=runner, fetch=fetch, vam_root=root, bundle=_NO_BUNDLE
    )
    for _ in range(3):
        assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert runner.calls == [] and fetch.calls == 0
    assert reports == [None, None, None]


async def test_an_apply_press_after_the_hub_switched_never_calls_the_runner(
    tmp_path: Path,
) -> None:
    # current.json already names the release: the hub waits only for its restart.
    bundle = _bundle(tmp_path)
    set_current(bundle, "99.0.0")
    _known_release(tmp_path)
    runner = _Runner()
    asked: list[int] = []

    def restart() -> bool:
        asked.append(1)
        return True

    clock = _Clock()
    controls, reports = _make(
        tmp_path, run_update=runner, bundle=bundle, restart=restart, clock=clock
    )
    # Round 3: the press asks for the restart the apply path asks for, so "started" is true
    # (the hub restarts into it once idle; updateState "restarting" says the rest).
    assert await controls.respond(UpdateRequested("apply", None, None)) == "started"
    assert runner.calls == [] and reports == ["started"] and asked == [1]
    # a flood of presses asks once: the apply floor
    for _ in range(5):
        assert await controls.respond(UpdateRequested("apply", None, None)) == "rate_limited"
    assert asked == [1]
    clock.now += 60.0
    assert await controls.respond(UpdateRequested("apply", None, None)) == "started"
    assert asked == [1, 1] and runner.calls == []


@pytest.mark.parametrize("answer", ["none", "no", "raises"])
async def test_a_press_on_a_switched_hub_that_no_daemon_answers_is_failed(
    tmp_path: Path, answer: str, caplog: pytest.LogCaptureFixture
) -> None:
    bundle = _bundle(tmp_path)
    set_current(bundle, "99.0.0")
    _known_release(tmp_path)

    def restart() -> bool:
        if answer == "raises":
            raise ConnectionRefusedError("no hub on that port")
        return False

    controls, reports = _make(
        tmp_path, run_update=_Runner(), bundle=bundle, restart=None if answer == "none" else restart
    )
    with caplog.at_level(logging.WARNING, logger="vam_mcp.update_controls"):
        assert await controls.respond(UpdateRequested("apply", None, None)) == "failed"
    assert reports == ["failed"]
    assert any(r.name == "vam_mcp.update_controls" for r in caplog.records)


@pytest.mark.parametrize("pending", [False, True])
def test_the_press_restart_stays_detached_while_a_detached_one_waits(
    monkeypatch: pytest.MonkeyPatch, pending: bool
) -> None:
    # D-091: the newest request decides. A plain restart over a waiting detached one would cut
    # off AI apps across a changed attach protocol, so a press keeps it detached.
    from vam_mcp import shared_hub

    calls: list[tuple[Any, Any, bool]] = []

    def request_restart(env: Any, port: Any, *, until_detached: bool = False) -> bool:
        calls.append((env, port, until_detached))
        return True

    monkeypatch.setattr(shared_hub, "request_restart", request_restart)
    env = {"VAM_MCP_STATE_DIR": "x"}
    ask = update_apply.press_restart(env, 4242, detached_pending=lambda: pending)
    assert ask() is True
    assert calls == [(env, 4242, pending)]


@pytest.mark.parametrize("why", ["rate_limited", "busy"])
async def test_a_newer_release_whose_refresh_asked_nothing_keeps_the_floor(
    tmp_path: Path, why: str
) -> None:
    # Round 3, minor 2: inside GitHub's wait (or while another hub checks) the refresh asks
    # nothing, the saved release stays the old one, so giving the floor back would let every
    # press cost a request.
    env, wall = _env(tmp_path), 2_000_000_000.0
    if why == "rate_limited":
        write_state(
            state_path(env),
            CheckState(
                checked_at=1.0, latest="99.0.0", retry_at=wall + 600, failed=FAILED_RATE_LIMITED
            ),
        )
    else:
        _known_release(tmp_path)
    runner = _Runner(update_apply.NotLatest("99.0.0 is not the latest release"))
    fetch = _Fetch()
    controls, _ = _make(tmp_path, run_update=runner, wall=wall, fetch=fetch)
    if why == "busy":
        with update_check._check_lock(state_path(env)) as held:
            assert held
            assert await controls.respond(UpdateRequested("apply", None, None)) == why
    else:
        assert await controls.respond(UpdateRequested("apply", None, None)) == why
    assert await controls.respond(UpdateRequested("apply", None, None)) == "rate_limited"
    assert len(runner.calls) == 1 and fetch.calls == 0


@pytest.mark.reaches_catch_all
@pytest.mark.parametrize("where", ["read_state", "left_to_do"])
async def test_an_apply_whose_plan_raises_is_answered_failed_and_logged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    # Task 8 review: `_plan` (the state file, `_left`) ran outside every catch, so a press whose
    # plan raised got no answer, and VaM's Update stayed disabled.
    from vam_mcp import update_controls

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the state folder vanished")

    _known_release(tmp_path)
    if where == "read_state":
        monkeypatch.setattr(update_check, "read_state", broken)
    else:
        monkeypatch.setattr(update_controls, "left_to_do", broken)
    runner = _Runner()
    controls, reports = _make(tmp_path, run_update=runner)
    with caplog.at_level(logging.ERROR, logger="vam_mcp.update_controls"):
        assert await controls.respond(UpdateRequested("apply", None, None)) == "failed"
    assert reports == ["failed"] and runner.calls == []
    assert any(r.getMessage() == _CATCH_ALL and r.exc_info for r in caplog.records)
    # The press is over: the next one is planned again, not refused as busy.
    monkeypatch.undo()
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert reports == ["failed", "started", None]


async def test_a_check_that_raises_keeps_the_floor_and_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Round 3, minor 3: a request may have gone out before it raised, so the floor stays.
    asked: list[int] = []

    def broken(*args: Any, **kwargs: Any) -> Any:
        asked.append(1)
        raise RuntimeError("the state folder vanished")

    monkeypatch.setattr(update_check, "check_now", broken)
    controls, reports = _make(tmp_path)
    with caplog.at_level(logging.ERROR, logger="vam_mcp.update_controls"):
        assert await controls.respond(UpdateRequested("check", None, None)) == "failed"
    assert any(r.name == "vam_mcp.update_controls" for r in caplog.records)
    assert await controls.respond(UpdateRequested("check", None, None)) == "rate_limited"
    assert asked == [1] and reports == ["failed", "rate_limited"]


async def test_an_apply_press_with_only_the_plugin_behind_runs(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    set_current(bundle, "99.0.0")  # the hub half is done
    root = vam(tmp_path / "VaM", OLD)  # the plugin is not
    _known_release(tmp_path)
    runner = _Runner()
    controls, reports = _make(tmp_path, run_update=runner, bundle=bundle, vam_root=root)
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert len(runner.calls) == 1 and reports == ["started", None]


@pytest.mark.parametrize("why", ["failed", "busy", "rate_limited"])
async def test_a_newer_release_that_cannot_be_checked_says_why(tmp_path: Path, why: str) -> None:
    env, wall = _env(tmp_path), 2_000_000_000.0
    _known_release(tmp_path)
    fetch = _Fetch(Response(500, {}, b""))
    if why == "rate_limited":
        write_state(
            state_path(env),
            CheckState(
                checked_at=1.0, latest="99.0.0", retry_at=wall + 600, failed=FAILED_RATE_LIMITED
            ),
        )
    runner = _Runner(update_apply.NotLatest("99.0.0 is not the latest release"))
    controls, reports = _make(tmp_path, run_update=runner, fetch=fetch, wall=wall)
    if why == "busy":
        with update_check._check_lock(state_path(env)) as held:
            assert held
            assert await controls.respond(UpdateRequested("apply", None, None)) == why
    else:
        assert await controls.respond(UpdateRequested("apply", None, None)) == why
    assert reports == ["started", why]


@pytest.mark.parametrize(
    "error",
    [
        update_apply.UpdateBusy(Path("update-apply.lock")),
        update_apply.NotLatest("99.0.0 is not the latest release"),
    ],
)
async def test_a_runner_that_refused_before_downloading_gives_the_floor_back(
    tmp_path: Path, error: BaseException
) -> None:
    # Round 2, minor 2: nothing was downloaded, so the next press may run at once.
    _known_release(tmp_path)
    runner = _Runner(error)
    controls, reports = _make(tmp_path, run_update=runner)
    first = await controls.respond(UpdateRequested("apply", None, None))
    assert first in ("busy", "checked")
    _known_release(tmp_path)  # what the panel shows again
    runner.error = None
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert len(runner.calls) == 2


async def test_a_runner_that_downloaded_keeps_the_floor(tmp_path: Path) -> None:
    _known_release(tmp_path)
    runner = _Runner(update_apply.ApplyError("the download failed"))
    controls, _ = _make(tmp_path, run_update=runner)
    assert await controls.respond(UpdateRequested("apply", None, None)) == "failed"
    runner.error = None
    assert await controls.respond(UpdateRequested("apply", None, None)) == "rate_limited"
    assert len(runner.calls) == 1


async def test_a_refresh_after_a_newer_release_that_raises_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Round 2, minor 3: a press always gets an answer, the refresh included.
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the state folder vanished")

    monkeypatch.setattr(update_check, "check_now", broken)
    _known_release(tmp_path)
    runner = _Runner(update_apply.NotLatest("99.0.0 is not the latest release"))
    controls, reports = _make(tmp_path, run_update=runner)
    with caplog.at_level(logging.ERROR, logger="vam_mcp.update_controls"):
        assert await controls.respond(UpdateRequested("apply", None, None)) == "failed"
    assert reports == ["started", "failed"]
    assert any(r.name == "vam_mcp.update_controls" for r in caplog.records)
    # Round 3: it may have asked before it raised, so the floor stays taken.
    assert await controls.respond(UpdateRequested("apply", None, None)) == "rate_limited"
    assert len(runner.calls) == 1


async def test_a_second_check_while_the_first_asks_is_rate_limited(tmp_path: Path) -> None:
    # Round 2, minor 4: the floor is taken before the request, so a press while one asks never
    # reaches GitHub.
    gate = threading.Event()

    class _Slow(_Fetch):
        def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> Response:
            gate.wait(5)
            return super().__call__(url, headers, timeout)

    fetch = _Slow()
    controls, _ = _make(tmp_path, fetch=fetch)
    first = asyncio.create_task(controls.respond(UpdateRequested("check", None, None)))
    await asyncio.sleep(0.05)
    assert await controls.respond(UpdateRequested("check", None, None)) == "rate_limited"
    gate.set()
    assert await first == "checked"
    assert fetch.calls == 1


async def test_a_protocol_refusal_is_remembered_and_never_downloaded_again(
    tmp_path: Path,
) -> None:
    # Round 2, minor 5: a hub outside the bundle, a release whose plugin speaks another wire:
    # the first press downloads to find out; every later one answers from memory.
    root = vam(tmp_path / "VaM", OLD)
    _known_release(tmp_path)
    clock = _Clock()
    runner = _Runner(update_apply.ProtocolMismatch("update the hub first"))
    controls, reports = _make(
        tmp_path, run_update=runner, bundle=_NO_BUNDLE, vam_root=root, clock=clock
    )
    assert await controls.respond(UpdateRequested("apply", None, None)) == "hub_first"
    clock.now += 3600.0  # well past the floor
    assert await controls.respond(UpdateRequested("apply", None, None)) == "hub_first"
    assert len(runner.calls) == 1
    assert reports == ["started", "hub_first", "hub_first"]
    # another release is asked about again
    _known_release(tmp_path, "99.1.0")
    runner.error = None
    assert await controls.respond(UpdateRequested("apply", None, None)) is None
    assert len(runner.calls) == 2


async def test_an_apply_press_on_a_hub_that_cannot_update_itself_is_hub_first(
    tmp_path: Path,
) -> None:
    # Only the hub is behind, and it is not the release bundle: nothing here can do it.
    _known_release(tmp_path)
    runner = _Runner()
    controls, reports = _make(tmp_path, run_update=runner, bundle=_NO_BUNDLE)
    assert await controls.respond(UpdateRequested("apply", None, None)) == "hub_first"
    assert runner.calls == [] and reports == ["hub_first"]


async def test_a_newer_release_than_the_panel_showed_is_checked_not_installed(
    tmp_path: Path,
) -> None:
    # The panel showed 99.0.0; GitHub now says 100.0.0. Nothing is installed; the saved check is
    # refreshed so the next heartbeat names 100.0.0, and the person presses again.
    _known_release(tmp_path)
    fetch = _Fetch(Response(200, {"ETag": '"n"'}, _release_body("v100.0.0")))
    runner = _Runner(update_apply.NotLatest("99.0.0 is not the latest release, 100.0.0"))
    controls, reports = _make(tmp_path, run_update=runner, fetch=fetch)
    assert await controls.respond(UpdateRequested("apply", None, None)) == "checked"
    assert read_state(state_path(_env(tmp_path))).latest == "100.0.0"
    assert reports == ["started", "checked"] and len(runner.calls) == 1


@pytest.mark.parametrize(
    ("answer", "result"),
    [
        # both halves already at the version: nothing changed
        (
            {
                "applied": [],
                "staged": [],
                "left": ["nothing: both halves are already at this version"],
                "hub": {"state": "unchanged"},
                "plugin": {"state": "unchanged"},
            },
            "up_to_date",
        ),
        # the plugin went in, but this hub does not update itself: the person updates it
        (
            {
                "applied": [],
                "staged": ["plugin 99.0.0"],
                "left": [],
                "hub": {"state": "not_applied"},
                "plugin": {"state": "staged"},
            },
            "hub_first",
        ),
        ({"applied": ["hub 99.0.0"], "staged": [], "left": [], "hub": {"state": "applied"}}, None),
        (
            {"applied": [], "staged": ["plugin 99.0.0"], "left": [], "hub": {"state": "applied"}},
            None,
        ),
    ],
)
async def test_what_the_runner_did_is_the_answer(
    tmp_path: Path, answer: dict[str, Any], result: str | None
) -> None:
    _known_release(tmp_path)

    def runner(arguments: Mapping[str, Any], requester: Any) -> dict[str, Any]:
        return {"mode": "apply", "version": "99.0.0", **answer}

    controls, reports = _make(tmp_path, run_update=runner)
    assert await controls.respond(UpdateRequested("apply", None, None)) == result
    assert reports == ["started", result]


@pytest.mark.parametrize(
    ("error", "result"),
    [
        (update_apply.UpdateBusy(Path("update-apply.lock")), "busy"),
        (update_apply.ProtocolMismatch("update the hub first"), "hub_first"),
        (updater.RateLimited(retry_at=0.0), "rate_limited"),
        (update_apply.ApplyError("the download failed"), "failed"),
        (OSError("disk full"), "failed"),
    ],
)
async def test_an_apply_that_does_not_go_through_says_why(
    tmp_path: Path, error: BaseException, result: str
) -> None:
    _known_release(tmp_path)
    controls, reports = _make(tmp_path, run_update=_Runner(error))
    assert await controls.respond(UpdateRequested("apply", None, None)) == result
    assert reports == ["started", result]


async def test_apply_with_nothing_newer_known_runs_nothing(tmp_path: Path) -> None:
    _known_release(tmp_path, _hub_version())
    runner = _Runner()
    controls, reports = _make(tmp_path, run_update=runner)
    assert await controls.respond(UpdateRequested("apply", None, None)) == "up_to_date"
    assert runner.calls == [] and reports == ["up_to_date"]


def test_auto_update_is_on_by_default_in_vam_for_the_release_bundle(tmp_path: Path) -> None:
    # D-095: nothing set, the release bundle's switch reads on.
    controls, _ = _make(tmp_path)
    assert controls.switches() == (True, True)


@pytest.mark.parametrize("auto", [None, "true", "false"])
def test_a_hub_that_is_not_the_bundle_sends_no_auto_update_switch(
    tmp_path: Path, auto: str | None
) -> None:
    # D-095: auto-update applies only to the release bundle (D-089), so with it on by default a
    # pip, uvx, source or extension hub would tell VaM "new releases install by themselves", and
    # that is not true for it. It sends no auto-update switch (VaM draws none, -1); the daily
    # check's switch still goes.
    env = _env(tmp_path) if auto is None else {**_env(tmp_path), "VAM_MCP_AUTO_UPDATE": auto}
    controls, _ = _make(tmp_path, env=env, bundle=_NO_BUNDLE)
    sent_auto, sent_check = controls.switches()
    assert (sent_auto, sent_check) == (None, True)
    # What the heartbeat carries from those switches (`VamLink._with_controls`).
    news = UpdateNews("", "", auto_update=sent_auto, update_check=sent_check, controls=True)
    frame = hub_status_frame(0, update=news)
    assert "autoUpdate" not in frame.payload and frame.payload["updateCheck"] is True


async def test_set_writes_the_file_and_the_next_pass_sees_it(tmp_path: Path) -> None:
    env = _env(tmp_path)
    path = config_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("auto_update = false\n", encoding="utf-8")  # D-095: on unless set off
    controls, reports = _make(tmp_path, env=env)
    assert controls.switches() == (False, True)
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "saved"
    path = config_path(env)
    assert "auto_update = true" in path.read_text(encoding="utf-8")
    assert live_update_settings(env, config_path=None).auto is True  # what the hub now does
    assert controls.switches() == (True, True)
    assert await controls.respond(UpdateRequested("set", "update_check", False)) == "saved"
    # D-093: auto_update as stored, not forced off with the check (the hub still applies off;
    # VaM words it "on, but waits for the daily check").
    assert controls.switches() == (True, False)
    assert live_update_settings(env, config_path=None).auto is False
    assert reports == ["saved", "saved"]


async def test_two_sets_at_once_both_persist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two presses on different switches, their writes interleaved: each reads the file, then
    # writes it. Without one lock around the read-and-write, the second write loses the first.
    from vam_mcp import config_file

    real = config_file._read_toml

    def slow(path: Path) -> Any:
        got = real(path)
        time.sleep(0.3)  # both read before either writes, unless they take turns
        return got

    monkeypatch.setattr(config_file, "_read_toml", slow)
    env = _env(tmp_path)
    controls, _ = _make(tmp_path, env=env)
    results = await asyncio.gather(
        controls.respond(UpdateRequested("set", "auto_update", True)),
        controls.respond(UpdateRequested("set", "update_check", False)),
    )
    assert list(results) == ["saved", "saved"]
    text = config_path(env).read_text(encoding="utf-8")
    assert "auto_update = true" in text and "update_check = false" in text


async def test_a_saved_switch_wakes_the_auto_update_pass_and_a_refused_one_does_not(
    tmp_path: Path,
) -> None:
    woken: list[int] = []
    env = {**_env(tmp_path), "VAM_MCP_UPDATE_CHECK": "true"}
    controls = UpdateControls(
        env,
        vam_root=None,
        report=lambda _r: None,
        run_update=None,
        on_saved=lambda: woken.append(1),
    )
    assert await controls.respond(UpdateRequested("set", "update_check", False)) == "env_override"
    assert woken == []
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "saved"
    assert woken == [1]


async def test_set_refused_when_env_overrides(tmp_path: Path) -> None:
    env = {**_env(tmp_path), "VAM_MCP_AUTO_UPDATE": "false"}  # no marker: the environment's
    path = config_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"# mine\r\nauto_update = false\r\n")
    before = path.read_bytes()
    controls, reports = _make(tmp_path, env=env)
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "env_override"
    assert path.read_bytes() == before
    # The other switch is not pinned: it is saved.
    assert await controls.respond(UpdateRequested("set", "update_check", False)) == "saved"
    # A value the FILE supplied (named in the marker) may be changed.
    marked = {**env, "VAM_MCP_FILE_KEYS": "VAM_MCP_AUTO_UPDATE"}
    controls, _ = _make(tmp_path, env=marked)
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "saved"


async def test_a_config_file_it_cannot_change_is_failed_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = _env(tmp_path)
    path = config_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("auto_update = [not toml\nsecret_token = 'hunter2'\n", encoding="utf-8")
    before = path.read_bytes()
    controls, _ = _make(tmp_path, env=env)
    with caplog.at_level("WARNING"):
        assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "failed"
    assert path.read_bytes() == before
    assert str(path) in caplog.text and "hunter2" not in caplog.text


async def test_the_running_hub_answers_a_press_in_vam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vam_mcp import runtime
    from vam_mcp.runtime import pump_connection

    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("VAM_MCP_AUTO_UPDATE", raising=False)
    monkeypatch.delenv("VAM_MCP_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("VAM_MCP_CONFIG", raising=False)
    _as_bundle(tmp_path, monkeypatch)
    _write_config(tmp_path, "auto_update = false\n")  # D-095: on unless set off
    async with runtime.running_hub(port=0) as running:
        inner = MockVamTransport()
        pump = asyncio.create_task(pump_connection(running.link, inner))
        for _ in range(200):
            if inner.heartbeats and "updateControls" in inner.heartbeats[-1]:
                break
            await asyncio.sleep(0.02)
        assert inner.heartbeats[-1]["autoUpdate"] is False
        inner.emit(UpdateRequested("set", "auto_update", True))
        for _ in range(200):
            if inner.heartbeats[-1].get("updateResult") == "saved":
                break
            await asyncio.sleep(0.02)
        assert inner.heartbeats[-1]["updateResult"] == "saved"
        assert inner.heartbeats[-1]["autoUpdate"] is True  # the live read, after the write
        inner.disconnect()
        await asyncio.wait_for(pump, 2.0)
    assert "auto_update = true" in config_path(
        {"VAM_MCP_STATE_DIR": str(tmp_path / "state")}
    ).read_text(encoding="utf-8")


# --- D-093: the daily-check switch governs automatic requests only -------------------------------


async def _beat_where(inner: MockVamTransport, test: Any) -> dict[str, Any]:
    """The latest heartbeat sent that ``test`` accepts, waiting up to 6 s for one."""
    for _ in range(300):
        for beat in reversed(inner.heartbeats):
            if test(beat):
                return dict(beat)
        await asyncio.sleep(0.02)
    raise AssertionError(inner.heartbeats)


def _as_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The running hub's update controls see a release bundle (D-095: only a bundle hub sends
    VaM an auto-update switch). Patched where `UpdateControls` looks it up, at call time."""
    from vam_mcp import bundle

    found = _bundle(tmp_path)
    monkeypatch.setattr(bundle, "find_bundle", lambda *_a, **_k: found)


def _hub_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A running hub's settings for these tests: its own state folder and a VaM install with an
    older plugin; no switch set in the environment (config.toml decides). The hub's controls see
    a release bundle (`_as_bundle`)."""
    _as_bundle(tmp_path, monkeypatch)
    root = vam(tmp_path / "VaM", OLD)
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(root))
    monkeypatch.setenv("VAM_MCP_LEASE_FILE", str(tmp_path / "lease.json"))
    for name in ("VAM_MCP_AUTO_UPDATE", "VAM_MCP_UPDATE_CHECK", "VAM_MCP_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("VAM_MCP_FILE_KEYS", raising=False)
    return root


def _write_config(tmp_path: Path, text: str) -> Path:
    path = config_path({"VAM_MCP_STATE_DIR": str(tmp_path / "state")})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def test_check_now_with_the_daily_check_off_shows_what_it_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review (a): Check now asked GitHub and answered "checked", but the news stayed hidden while
    # the switch was off, so the panel said "No update is waiting" and never offered Update.
    from vam_mcp import runtime
    from vam_mcp.runtime import pump_connection

    _hub_env(tmp_path, monkeypatch)
    _write_config(tmp_path, "update_check = false\n")
    fetch = _Fetch()
    monkeypatch.setattr(updater, "release_fetch", lambda *a, **k: fetch)
    async with runtime.running_hub(port=0) as running:
        inner = MockVamTransport()
        pump = asyncio.create_task(pump_connection(running.link, inner))
        first = await _beat_where(inner, lambda b: "updateControls" in b)
        assert first["updateCheck"] is False and "latestRelease" not in first
        inner.emit(UpdateRequested("check", None, None))
        beat = await _beat_where(inner, lambda b: b.get("updateResult") == "checked")
        assert fetch.calls == 1
        assert (beat.get("latestRelease"), beat.get("updateState")) == ("99.0.0", "available")
        assert beat["updateCheck"] is False  # the switch is unchanged: only the answer shows
        inner.disconnect()
        await asyncio.wait_for(pump, 2.0)


async def test_the_heartbeat_carries_the_stored_auto_update_while_the_check_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review (b): the heartbeat carried auto_update as the hub APPLIES it, forced off by the check
    # being off: a file saying `auto_update = true` showed off, so turning the check back on then
    # started installing with no warning on screen.
    from vam_mcp import runtime
    from vam_mcp.runtime import pump_connection

    _hub_env(tmp_path, monkeypatch)
    _write_config(tmp_path, "update_check = false\nauto_update = true\n")
    async with runtime.running_hub(port=0) as running:
        inner = MockVamTransport()
        pump = asyncio.create_task(pump_connection(running.link, inner))
        first = await _beat_where(inner, lambda b: "updateControls" in b)
        assert (first["autoUpdate"], first["updateCheck"]) == (True, False)
        # What the hub DOES is still off: health and the pass keep the applied value.
        env = {"VAM_MCP_STATE_DIR": str(tmp_path / "state")}
        assert live_update_settings(env, config_path=None).auto is False
        inner.disconnect()
        await asyncio.wait_for(pump, 2.0)


async def test_turning_auto_update_on_with_the_check_off_shows_it_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review (b): "Turn auto-update on" saved, and the next heartbeat still said off.
    from vam_mcp import runtime
    from vam_mcp.runtime import pump_connection

    _hub_env(tmp_path, monkeypatch)
    path = _write_config(tmp_path, "update_check = false\nauto_update = false\n")
    async with runtime.running_hub(port=0) as running:
        inner = MockVamTransport()
        pump = asyncio.create_task(pump_connection(running.link, inner))
        first = await _beat_where(inner, lambda b: "updateControls" in b)
        assert (first["autoUpdate"], first["updateCheck"]) == (False, False)
        inner.emit(UpdateRequested("set", "auto_update", True))
        beat = await _beat_where(inner, lambda b: b.get("updateResult") == "saved")
        assert (beat["autoUpdate"], beat["updateCheck"]) == (True, False)
        inner.disconnect()
        await asyncio.wait_for(pump, 2.0)
    assert "auto_update = true" in path.read_text(encoding="utf-8")


# --- the final review's minors (D-093) -----------------------------------------------------------


async def test_a_check_or_a_set_during_an_apply_keeps_started_on_screen(tmp_path: Path) -> None:
    # Minor 3: a Check or set press during an apply replaced "started", which re-enabled Update in
    # VaM mid-download. While an apply runs every other answer reports "started" again (a set's
    # effect is in the switch value the same heartbeat carries); the press itself still gets its
    # own answer back.
    _known_release(tmp_path)
    runner = _Runner()
    runner.gate.clear()
    controls, reports = _make(tmp_path, run_update=runner)
    first = asyncio.create_task(controls.respond(UpdateRequested("apply", None, None)))
    for _ in range(200):
        if runner.calls:
            break
        await asyncio.sleep(0.01)
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "saved"
    assert await controls.respond(UpdateRequested("apply", None, None)) == "busy"
    assert reports == ["started", "started", "started", "started"]
    runner.gate.set()
    assert await first is None
    assert reports[-1] is None  # the apply's own end, once it is over
    # After it, an answer is reported as itself again.
    assert await controls.respond(UpdateRequested("set", "update_check", False)) == "saved"
    assert reports[-1] == "saved"


async def test_a_set_has_a_three_second_floor_per_switch(tmp_path: Path) -> None:
    # Minor 9: each set reads and rewrites config.toml; a bridge pressing without stopping gets
    # one write per switch every 3 s (pinned here as a literal, evidence rule 2).
    from vam_mcp.update_controls import SET_FLOOR_S

    assert SET_FLOOR_S == 3.0
    env, clock = _env(tmp_path), _Clock()
    controls, reports = _make(tmp_path, env=env, clock=clock)
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "saved"
    before = config_path(env).read_bytes()
    clock.now += 2.9
    assert await controls.respond(UpdateRequested("set", "auto_update", False)) == "rate_limited"
    assert config_path(env).read_bytes() == before  # nothing written inside the floor
    # The other switch has a floor of its own.
    assert await controls.respond(UpdateRequested("set", "update_check", False)) == "saved"
    clock.now += 0.1  # 3 s after the first press
    assert await controls.respond(UpdateRequested("set", "auto_update", False)) == "saved"
    assert "auto_update = false" in config_path(env).read_text(encoding="utf-8")
    assert reports == ["saved", "rate_limited", "saved", "saved"]


async def test_a_set_inside_the_floor_does_not_move_it(tmp_path: Path) -> None:
    clock = _Clock()
    controls, _ = _make(tmp_path, clock=clock)
    assert await controls.respond(UpdateRequested("set", "auto_update", True)) == "saved"
    clock.now += 2.0
    assert await controls.respond(UpdateRequested("set", "auto_update", False)) == "rate_limited"
    clock.now += 1.0
    assert await controls.respond(UpdateRequested("set", "auto_update", False)) == "saved"


async def test_check_now_asks_github_even_from_a_source_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Minor 10, recorded in D-093: the DAILY check makes no request from a source checkout, but a
    # check a person asks for does, as `vam_mcp_update check` does. A decision, not an accident.
    monkeypatch.setattr(update_check, "install_kind", lambda: "source")
    assert update_check.skip_reason({}) == "this is a source checkout"
    fetch = _Fetch()
    controls, _ = _make(tmp_path, fetch=fetch)
    assert await controls.respond(UpdateRequested("check", None, None)) == "checked"
    assert fetch.calls == 1


async def test_a_news_change_clears_the_last_answer_but_never_started() -> None:
    # Minor 5: an answer stayed on screen for good ("Checked..." beside news from a week later).
    # The next change of news clears it; "started" is the running apply's, and stays until the
    # apply ends.
    link, _ = _link_with_controls()
    inner = MockVamTransport()
    link.attach(inner)
    await _beat(inner, 1)
    link.set_update_result("saved")
    assert (await _beat(inner, 2))["updateResult"] == "saved"
    link.set_update_news(None)  # the same news (none): the answer stays
    link.set_update_news(UpdateNews("99.0.0", "available"))
    beat = await _beat(inner, 3)
    assert beat["latestRelease"] == "99.0.0" and "updateResult" not in beat
    link.set_update_result("started")
    assert (await _beat(inner, 4))["updateResult"] == "started"
    link.set_update_news(UpdateNews("99.0.0", "staged"))
    beat = await _beat(inner, 5)
    assert beat["updateState"] == "staged" and beat["updateResult"] == "started"


async def test_the_news_a_press_answer_brings_keeps_the_answer() -> None:
    # Minor 5's guard: "checked" arrives WITH the news it found (the answer's own refresh); that
    # change is not "the next" one, so the answer stays beside it.
    news: list[UpdateNews | None] = [None]

    async def source() -> UpdateNews | None:
        return news[-1]

    link, _ = _link_with_controls()
    link.set_news_source(source)
    inner = MockVamTransport()
    link.attach(inner)
    await _beat(inner, 1)
    news.append(UpdateNews("99.0.0", "available"))
    link.set_update_result("checked")
    beat = await _beat(inner, 2)
    assert beat["latestRelease"] == "99.0.0" and beat["updateResult"] == "checked"


def test_a_version_auto_update_rolled_back_from_is_marked_in_the_news(tmp_path: Path) -> None:
    # Minor 7: after a rollback, VaM's compact panel opened by itself offering the version the
    # person just left. The news says so (from auto_update's own reader, the pending note
    # included); VaM then keeps the panel shut, but its setup screen still shows it.
    from vam_mcp import auto_update

    env = _env(tmp_path)
    write_state(state_path(env), CheckState(checked_at=1.0, latest="99.0.0"))
    root = vam(tmp_path / "VaM", OLD)
    plain = update_news(env, vam_root=root, hub="1.0.0", vam_starts=lambda: [], bundle=None)
    assert plain == UpdateNews("99.0.0", "available")
    auto_path = auto_update.state_path(env)
    auto_update.note_pending(auto_path, ("99.0.0",))  # a rollback whose record is still pending
    marked = update_news(env, vam_root=root, hub="1.0.0", vam_starts=lambda: [], bundle=None)
    assert marked == UpdateNews("99.0.0", "available", rolled_back=True)
    auto_update.note_rollback(auto_path, "98.0.0")  # folds the pending note in
    assert set(auto_update.read_state(auto_path).rolled_back_from) == {"98.0.0", "99.0.0"}
    assert update_news(
        env, vam_root=root, hub="1.0.0", vam_starts=lambda: [], bundle=None
    ) == UpdateNews("99.0.0", "available", rolled_back=True)
    # A newer release is not one they left.
    write_state(state_path(env), CheckState(checked_at=1.0, latest="99.1.0"))
    assert update_news(
        env, vam_root=root, hub="1.0.0", vam_starts=lambda: [], bundle=None
    ) == UpdateNews("99.1.0", "available")


def test_the_rolled_back_mark_rides_only_with_the_controls_and_sendable_news() -> None:
    marked = UpdateNews(
        "99.0.0", "available", auto_update=False, update_check=True, controls=True, rolled_back=True
    )
    assert hub_status_frame(1, update=marked).payload == {
        "aiSessions": 1,
        "latestRelease": "99.0.0",
        "updateState": "available",
        "autoUpdate": False,
        "updateCheck": True,
        "updateControls": 1,
        "updateRolledBack": True,
    }
    # A 1.1-shaped frame (no controls) never carries it, nor does a frame without news.
    plain = UpdateNews("99.0.0", "available", rolled_back=True)
    assert "updateRolledBack" not in hub_status_frame(1, update=plain).payload
    bad = UpdateNews("9.9\nX", "available", controls=True, rolled_back=True)
    assert "updateRolledBack" not in hub_status_frame(1, update=bad).payload


def test_the_rolled_back_fixture_is_exactly_what_the_hub_sends() -> None:
    # scripts/wire_fixtures.py's ROLLED_BACK_NEWS, written out; UpdateNoticeTests decodes it.
    news = UpdateNews(
        "1.2.0", "available", auto_update=True, update_check=True, controls=True, rolled_back=True
    )
    doc = json.loads((WIRE / "hub-status.json").read_text(encoding="utf-8"))
    assert doc["heartbeatRolledBack"] == encode_frame(hub_status_frame(2, update=news)).hex()
    payload = FrameReader().feed(bytes.fromhex(doc["heartbeatRolledBack"]))[0].payload
    assert payload["updateRolledBack"] is True and payload["updateControls"] == 1
