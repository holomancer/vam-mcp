# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P7-12: the posing facts an agent needs, where an agent will see them.

The posing sibling verified them live (2026-10-09). An MCP-connected agent reliably sees only tool
descriptions and the usage-guide prompt, so the action-relevant ones go in the guide, and the full
list lives in docs/vam-posing-facts.md, which the guide names.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp.types import TextContent

from tests.test_router import _router
from vam_mcp.registry import ProviderRegistry
from vam_mcp.server import USAGE_GUIDE_PROMPT, build_gated_server
from vam_mcp.testing import MockVamTransport
from vam_mcp.testing.mcp_connect import connect

FACTS = Path(__file__).resolve().parent.parent / "docs" / "vam-posing-facts.md"


async def _guide() -> str:
    router, queue = _router(MockVamTransport(), ProviderRegistry())
    try:
        async with connect(build_gated_server(router)) as client:
            prompt = await client.get_prompt(USAGE_GUIDE_PROMPT)
    finally:
        await queue.aclose()
    block = prompt.messages[0].content
    assert isinstance(block, TextContent)
    return block.text


@pytest.mark.parametrize(
    "fact",
    [
        "vam_core_pose_apply",  # a whole pose in one call, not one controller at a time
        "springs",  # held controllers are springs, not welds
        "degrees",  # finger params
        "JSONParams",  # fingerControlMode
        "AutoExpressions",  # a fresh Person moves its face on its own
        "list_body_parts",  # measure anatomy, not handles
        "docs/vam-posing-facts.md",
    ],
)
async def test_the_usage_guide_carries_the_posing_essentials(fact: str) -> None:
    assert fact in await _guide()


def test_the_facts_doc_names_its_evidence_and_the_key_facts() -> None:
    text = FACTS.read_text(encoding="utf-8")
    for fact in (
        "AtomControl",
        "AllJointsControl",
        "fingerControlMode",
        "degrees",
        "AutoExpressions",
        "holdRotationSpring",
        "rIndex2",
        "Gen2",
        "measured on real VaM, 2026-10-09",  # the run records stay in the private repo
    ):
        assert fact in text, fact
