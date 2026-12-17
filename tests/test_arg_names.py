# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One argument name per meaning across the published tools (owner, 2026-11-19: "this needs to be
fixed" before launch). The operation selector is `mode`, a file or folder is `path`, a name
substring is `keyword` (spec: docs/superpowers/specs/2026-11-19-arg-rename-design.md). Any other
name is refused as an argument the tool does not have, at every point that validates one."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.surface_snapshot import published_tools
from tests.test_router import _router
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubToolError
from vam_mcp.testing import MockVamTransport

#: Where a retired word survives, it means something else (spec, "Not in scope").
_NOUN_ACTION = {"vam_core_invoke_action", "vam_core_audio_output"}  # a VaM action's NAME
_ENUM_MATCH = {"vam_adapter_vpb_tags"}  # all / any


def _schemas() -> dict[str, dict[str, Any]]:
    return {d.name: d.input_schema for d in published_tools()}


def test_no_tool_names_a_file_scene_or_a_substring_filter_or_query() -> None:
    for name, schema in _schemas().items():
        props = set(schema.get("properties", {}))
        assert not props & {"scene", "filter", "query"}, (
            name,
            props & {"scene", "filter", "query"},
        )
        if "action" in props:
            assert name in _NOUN_ACTION, f"{name}: the operation selector is 'mode'"
        if "match" in props:
            assert name in _ENUM_MATCH, f"{name}: a name substring is 'keyword'"


#: tool -> (new argument, its enum or None, required?)
RENAMED: dict[str, tuple[str, list[str] | None, bool]] = {
    "vam_core_markers": ("mode", ["add", "clear"], True),
    "vam_core_motion": ("mode", ["start", "status", "stop"], True),
    "vam_core_storable_json": ("mode", ["get", "restore"], True),
    "vam_core_ui_file": (
        "mode",
        ["goto", "select", "state", "cancel", "name", "pick", "shortcut"],
        True,
    ),
    "vam_process": ("mode", ["status", "launch", "wait", "close", "memory", "logs"], True),
    "vam_lease": ("mode", ["status", "acquire", "release"], False),
    "vam_trust_plugin": ("mode", ["approve", "revoke", "clear_quarantine"], True),
    "vam_core_load_scene": ("path", None, False),
    "vam_core_load_scene_commit": ("path", None, False),
    "vam_core_diagnose_scene": ("path", None, False),
    "vam_core_repair_scene": ("path", None, False),
    "vam_core_list_body_parts": ("keyword", None, False),
    "vam_core_joint_limits": ("keyword", None, False),
    "vam_core_ui_tree": ("keyword", None, False),
    "vam_core_find_morphs": ("keyword", None, False),
    "vam_find_content": ("keyword", None, False),
}


@pytest.mark.parametrize("tool", sorted(RENAMED))
def test_the_renamed_argument_keeps_its_values(tool: str) -> None:
    arg, enum, required = RENAMED[tool]
    schema = _schemas()[tool]
    prop = schema["properties"][arg]
    assert prop.get("enum") == enum
    assert (arg in schema.get("required", [])) is required


@pytest.mark.parametrize("via_invoke", [False, True])
@pytest.mark.parametrize(
    ("tool", "args", "old"),
    [
        ("vam_core_motion", {"mode": "status", "action": "status"}, "action"),  # a core tool
        ("vam_core_find_morphs", {"atom": "P", "query": "smile"}, "query"),
        ("vam_core_load_scene", {"path": "Saves/scene/x.json", "scene": "x"}, "scene"),  # two-call
        ("vam_lease", {"action": "status"}, "action"),  # hub tools
        ("vam_process", {"mode": "status", "action": "status"}, "action"),
        ("vam_find_content", {"match": "dress"}, "match"),
    ],
)
async def test_the_router_refuses_a_name_the_tool_does_not_have(
    tool: str, args: dict[str, Any], old: str, via_invoke: bool
) -> None:
    # Every tool, with its lease and wire effects: tests/test_unpublished_names.py.
    transport = MockVamTransport()
    router, queue = _router(transport, ProviderRegistry())
    name, call = ("vam_invoke", {"name": tool, "arguments": args}) if via_invoke else (tool, args)
    try:
        with pytest.raises(HubToolError) as ei:
            await router.route("p", "c", name, call)
    finally:
        await queue.aclose()
    assert f"({old!r} was unexpected)" in str(ei.value)
    assert ei.value.category == "bad_request"
    assert transport.sent_frames == []


def test_the_core_validation_refuses_a_name_the_tool_does_not_have() -> None:
    # The batch path and the dispatcher validate without the router.
    from vam_mcp.core_tools import CoreToolError, validate_args

    with pytest.raises(CoreToolError, match=r"unexpected argument\(s\) \['filter'\]"):
        validate_args("vam_core_ui_tree", {"filter": "Load"})


def test_the_two_call_validation_refuses_a_name_the_tool_does_not_have() -> None:
    from vam_mcp.core_tools import CoreToolError, _validate_irreversible

    args = {"path": "Saves/scene/x.json", "scene": "Saves/scene/x.json"}
    with pytest.raises(CoreToolError, match=r"unknown argument\(s\) \['scene'\]"):
        _validate_irreversible("vam_core_load_scene", args)
    with pytest.raises(CoreToolError, match=r"exactly one of \['path', 'new'\] \(got none\)"):
        _validate_irreversible("vam_core_load_scene", {"scene": "Saves/scene/x.json"})


def test_the_hub_and_the_bridge_speak_the_same_protocol() -> None:
    # D-073: the wire's names settled before the first release, which speaks protocol 1. Every
    # bridge from before it speaks 2 and must be refused, not obeyed.
    import re
    from pathlib import Path

    from vam_mcp.runtime import PROTOCOL_VERSION

    cs = (Path(__file__).resolve().parents[1] / "bepinex" / "VamMcpBridge.cs").read_text("utf-8")
    found = re.search(r'const string ProtocolVersion = "(\d+)";', cs)
    assert found is not None and found.group(1) == PROTOCOL_VERSION == "1"


@pytest.mark.parametrize("bridge", ["2", "0", "1.0", ""])
def test_a_bridge_on_another_protocol_is_never_attached_at_the_handshake(bridge: str) -> None:
    # D-073: a DLL from before the renames speaks "2". Its proof is good; its protocol is not. (The
    # other way round, the bridge refusing a hub on "2", is VersionSkewTests in tests/csharp.)
    from vam_mcp.auth import HandshakeVerifier, prove_token
    from vam_mcp.runtime import PROTOCOL_VERSION

    token = "t" * 64
    nonce, ts = "n1", "1000"
    proof = prove_token(token, f"{nonce}.{ts}")
    good = {"protocol": PROTOCOL_VERSION, "role": "vam", "nonce": nonce, "ts": ts, "proof": proof}
    assert HandshakeVerifier(token, PROTOCOL_VERSION, clock=lambda: 1000.0).verify(good).ok
    verdict = HandshakeVerifier(token, PROTOCOL_VERSION, clock=lambda: 1000.0).verify(
        {**good, "protocol": bridge}, allow_update_only=True
    )
    # D-094 (1.2): a PROVEN bridge on another protocol is never attached; it may only get the
    # update-only link, and only when it names its protocol as a plain word. Anything else is
    # refused as before.
    if bridge:
        assert verdict.ok and verdict.update_only, verdict
    else:
        assert not verdict.ok and verdict.reason == "protocol mismatch"
        assert not verdict.update_only


def test_serve_vam_defaults_to_the_current_protocol() -> None:
    # Review of the argument rename (minor): net.serve_vam still defaulted to "1", so a caller that
    # relied on the default would speak a protocol no current bridge accepts.
    import inspect

    from vam_mcp.net import serve_vam
    from vam_mcp.runtime import PROTOCOL_VERSION

    assert inspect.signature(serve_vam).parameters["protocol"].default == PROTOCOL_VERSION


def test_configure_offers_no_protocol_flag_it_never_reads() -> None:
    # It defaulted to "1" and `_run_configure` never read it: a flag that looked like it set the
    # wire protocol and did nothing.
    from vam_mcp import cli

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["configure", "--protocol", "2"])
