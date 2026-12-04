# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Refusal audit phase 2b (#14): a web page in a WebBrowser or WebPanel atom had no route at all,
so "open the Hub in that browser panel" was refused outright. One tool opens one page, and the
user's client gates it by NAME (open-world, refused by vam_invoke), so the address is in the
user's prompt and a deny on it cannot be walked around."""

from __future__ import annotations

from typing import Any

from tests.test_core_tools import _make, _run
from tests.test_instructions import _router
from vam_mcp.annotations import tool_annotations
from vam_mcp.budget import MAX_CORE_PROVIDER_TOOLS
from vam_mcp.router import CLIENT_GATED_TOOLS, GRANT_TOOLS, hub_tool_definitions
from vam_mcp.server import build_instructions
from vam_mcp.testing import MockVamTransport

TOOL = "vam_core_browser"


def _definition() -> Any:
    return {d.name: d for d in hub_tool_definitions()}[TOOL]


def test_it_is_published_client_gated_open_world_and_a_grant() -> None:
    hints = tool_annotations(_definition(), {d.name for d in hub_tool_definitions()})
    assert hints.open_world_hint is True
    assert hints.destructive_hint is False  # the page before is one call away
    assert TOOL in CLIENT_GATED_TOOLS and TOOL in GRANT_TOOLS


def test_the_address_is_a_required_argument_so_the_prompt_shows_it() -> None:
    schema = _definition().input_schema
    assert set(schema["required"]) == {"atom", "url"}
    assert schema["properties"]["url"]["type"] == "string"
    assert schema["additionalProperties"] is False


async def test_it_reaches_the_bridge_op() -> None:
    t = MockVamTransport()
    t.set_response("browser", {"atom": "WebBrowser", "changed": "true"})
    disp, queue = _make(t)
    args = {"atom": "WebBrowser", "url": "https://hub.virtamate.com/"}
    res = await _run(disp.dispatch("p", "c", TOOL, args), queue)
    assert res.ok, res.error
    assert t.sent_frames[-1] == ("browser", args)


def test_the_instructions_name_it_among_the_client_gated_tools() -> None:
    assert TOOL in build_instructions(_router())


def test_it_is_published_within_the_core_budget() -> None:
    core = [d for d in hub_tool_definitions() if d.name.startswith("vam_core_")]
    assert TOOL in {d.name for d in core}
    assert len(core) <= MAX_CORE_PROVIDER_TOOLS


def test_its_replies_are_labelled_as_coming_from_web_pages() -> None:
    # Review of 2b, M7: 'before'/'after' are where the page landed, which a site's redirect picks.
    from vam_mcp.untrusted_text import TOOL_TEXT, WEB

    assert WEB in TOOL_TEXT[TOOL].source
