# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The live smoke check of `vam_hub_resources` (G-031), against the recorded Hub.

The tool's page reading (reviews and updates pages) is judged by the Hub API's own counts, read
apart from the tool; the check must FAIL when the two disagree, and when an unknown id is not an
error.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from tests import hub_recordings as rec
from tests.hub_recordings import Replay
from vam_mcp.hub_resources import HubReadError, read

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("live_smoke_hub", ROOT / "scripts" / "live_smoke.py")
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_hub"] = smoke
_spec.loader.exec_module(smoke)

RECORDED = [
    "detail_94",
    "detail_unknown",
    "reviews_94",
    "updates_94",
    "search_timeline",
    "overview_94",
]


def _call(names: list[str]) -> Any:
    replay = Replay(names)

    async def call(tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        assert tool == "vam_hub_resources"
        try:
            return False, read(arguments, replay)
        except HubReadError as exc:
            return True, f"{tool}: {exc}"

    return call


def _run(api: dict[str, Any], call: Any) -> dict[str, Any]:
    ctx = {"hub_api_detail": lambda _rid: api}
    result: dict[str, Any] = asyncio.run(smoke.check_hub_resources(call, ctx))
    return result


def _api() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(rec.text("detail_94"))
    return loaded


def test_it_passes_on_the_real_hub() -> None:
    result = _run(_api(), _call(RECORDED))
    assert result["passed"], result


def test_pages_that_disagree_with_the_api_fail() -> None:
    api = {**_api(), "review_count": "400"}
    result = _run(api, _call(RECORDED))
    assert not result["passed"]
    assert result["after"]["pagesMatchTheApi"] is False


def test_an_unreadable_api_fails() -> None:
    result = _run({}, _call(RECORDED))
    assert not result["passed"]


def test_an_unknown_id_answered_as_data_fails() -> None:
    async def lenient(tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        if arguments.get("resource") == smoke.HUB_NO_RESOURCE:
            return False, {"resource": smoke.HUB_NO_RESOURCE, "packages": []}
        got: tuple[bool, Any] = await _call(RECORDED)(tool, arguments)
        return got

    result = _run(_api(), lenient)
    assert not result["passed"]
    assert result["after"]["unknownIsAnError"] is False


def test_without_an_observer_it_fails_and_reaches_no_hub() -> None:
    # Harness tests run every check against a fake; only the real run passes the observer, so a
    # fake run never reaches hub.virtamate.com (the conftest tripwire fails any test that does).
    result = asyncio.run(smoke.check_hub_resources(_call(RECORDED), {}))
    assert not result["passed"]
    assert result["after"]["pagesMatchTheApi"] is False
