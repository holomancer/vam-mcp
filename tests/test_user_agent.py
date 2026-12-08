"""Every web request vam-mcp makes names vam-mcp and its version (owner, 2026-12-08).

The Hub API only accepts source=VaM, so the User-Agent header is where vam-mcp says who it is:
the Hub's admins can see the traffic is vam-mcp, which version, and where to find it.
"""

from __future__ import annotations

import urllib.request
from typing import Any

import pytest

from vam_mcp import USER_AGENT, __version__, hub_install, updater


def test_the_user_agent_names_vam_mcp_its_full_version_and_its_home() -> None:
    assert USER_AGENT == f"vam-mcp/{__version__} (+https://github.com/holomancer/vam-mcp)"


def _captured_openers(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[Any]:
    built: list[Any] = []
    real = urllib.request.build_opener

    def _build(*handlers: Any) -> Any:
        opener = real(*handlers)
        built.append(opener)
        return opener

    monkeypatch.setattr(module.urllib.request, "build_opener", _build)
    return built


@pytest.mark.parametrize("make", ["consent_opener", "consent_read_opener"])
def test_every_hub_opener_sends_the_user_agent(monkeypatch: pytest.MonkeyPatch, make: str) -> None:
    built = _captured_openers(monkeypatch, hub_install)
    getattr(hub_install, make)()
    assert len(built) == 1
    agents = [value for name, value in built[0].addheaders if name.lower() == "user-agent"]
    assert agents == [USER_AGENT]


def test_the_updater_sends_the_same_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _captured_openers(monkeypatch, updater)
    updater.release_fetch()
    assert len(built) == 1
    agents = [value for name, value in built[0].addheaders if name.lower() == "user-agent"]
    assert agents == [USER_AGENT]
