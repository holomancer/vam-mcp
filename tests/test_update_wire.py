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
from pathlib import Path
from typing import Any

import pytest

from tests.test_plugin_update import NEW, OLD, staged_root, vam, write_marker
from vam_mcp import plugin_update
from vam_mcp.link import VamLink
from vam_mcp.testing import MockVamTransport
from vam_mcp.update_check import CheckState, state_path, update_news, write_state
from vam_mcp.wire import UpdateNews, encode_frame, hub_status_frame

WIRE = Path(__file__).resolve().parent / "fixtures" / "wire"


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


# --- the frame ------------------------------------------------------------------------------------


def test_with_no_news_the_frame_is_unchanged() -> None:
    assert hub_status_frame(2).payload == {"aiSessions": 2}
    assert hub_status_frame(2, update=None).payload == {"aiSessions": 2}


@pytest.mark.parametrize("state", ["available", "staged", "applied", "failed"])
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
            if inner.announced_news and inner.announced_news[-1] is not None:
                break
            await asyncio.sleep(0.05)
    assert inner.announced_news[-1] == UpdateNews("1.1.0", "staged")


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
            if first.announced_news and first.announced_news[-1] is not None:
                break
            await asyncio.sleep(0.05)
        assert first.announced_news[-1] == UpdateNews("1.1.0", "staged")
        # The staged update goes (installed by hand, say) between two passes of the applier.
        (root / "vam-mcp" / "staged" / "pending.json").unlink()
        second = MockVamTransport()
        running.link.attach(second)
        for _ in range(100):
            if second.announced_news:
                break
            await asyncio.sleep(0.05)
    assert second.announced_news[0] is None
