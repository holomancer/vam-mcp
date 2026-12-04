"""Meta-tool titles spell the product as people read it (D-084 naming pass).

The titles were built with ``str.title()``, so ``vam_mcp_update`` showed as "Vam Mcp Update" and
every other meta tool as "Vam ..." in a client's tool list.
"""

from vam_mcp.router import _META_TOOL_SCHEMAS, hub_tool_definitions


def _meta_titles() -> dict[str, str]:
    return {d.name: d.title for d in hub_tool_definitions() if d.name in _META_TOOL_SCHEMAS}


def test_the_update_tool_is_titled_vam_mcp_update() -> None:
    assert _meta_titles()["vam_mcp_update"] == "VaM MCP Update"


def test_every_meta_tool_title_starts_with_vam_as_written() -> None:
    titles = _meta_titles()
    assert len(titles) == len(_META_TOOL_SCHEMAS)
    for name, title in titles.items():
        assert title.startswith("VaM "), (name, title)
        assert "Mcp" not in title, (name, title)
