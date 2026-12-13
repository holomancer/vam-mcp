# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub alone names every error (D-073).

The bridge's own messages carry no tool name: it knows only its wire op, a name no agent calls. The
hub puts the name the agent called in front of every refusal, at one door (`labelled`), for every
route an agent has: a direct call, vam_invoke, and each op of a batch. A merged tool is named with
its mode. A refusal the hub already wrote with that name is not labelled twice.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import vpb_adapter
from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher, CoreToolError
from vam_mcp.errors import labelled
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.tools.merges import MERGES
from vam_mcp.transport import VamResponse
from vam_mcp.trust import TrustStore
from vam_mcp.vpb_adapter import sync_vpb_adapter

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("wire_fixtures", ROOT / "scripts/wire_fixtures.py")
assert _spec is not None and _spec.loader is not None
if "wire_fixtures" not in sys.modules:
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["wire_fixtures"] = _module
    _spec.loader.exec_module(_module)
wire: Any = sys.modules["wire_fixtures"]

#: What the bridge says, with no name in front: the C# Err(...) messages carry none (D-073).
SAID = "no atom 'Ghost' in the scene"
MEMBERS = sorted({m for merge in MERGES.values() for m in merge.modes.values()})
#: Every name an agent cannot call: the merged tools' members and the bridge's wire ops. A wire op
#: that is also an English word ("camera", "restore", "ui") cannot be told from prose, so only the
#: ones spelt as identifiers are searched for.
HIDDEN = sorted(
    {
        *MEMBERS,
        *(
            spec.wire_tool
            for spec in CORE_TOOLS.values()
            if re.search(r"[_-]", spec.wire_tool) and not spec.wire_tool.startswith("vam_core_")
        ),
        *vpb_adapter.wire_ops(),
    },
    key=len,
    reverse=True,
)
_HIDDEN = re.compile(r"(?<![\w])(" + "|".join(re.escape(n) for n in HIDDEN) + r")(?![\w])")


class FailingBridge(MockVamTransport):
    """A bridge that refuses every op with the same unnamed message; a batch fails per op."""

    async def call(
        self, tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> VamResponse:
        if tool != "batch":
            self.sent_frames.append((tool, arguments))
            return VamResponse(ok=False, error=SAID, category="not_found")
        self.sent_frames.append((tool, arguments))
        ops = arguments.get("ops") or []
        entries = [
            {
                "index": i,
                "tool": op.get("tool"),
                "result": {"ok": "false", "category": "not_found", "error": SAID},
            }
            for i, op in enumerate(ops)
        ]
        return VamResponse(ok=True, content={"count": len(entries), "okCount": 0, "ops": entries})


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        root = tmp_path / "VaM"
        (root / "Saves").mkdir(parents=True)
        self.transport = FailingBridge()
        self.registry = ProviderRegistry()
        self.trust = TrustStore()
        self.queue = SerialOpQueue()
        self.queue.start()
        self.dispatcher = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=self.registry,
            trust=self.trust,
            provider_content_hash=lambda _p: "h1",
            plugin_routes={"acme": {"Person": {"atom": "Person", "storable": "plugin#0_acme"}}},
            write_scope=WriteScope(root),
            # An offline Hub that has nothing: without it the install probe asked the REAL
            # hub.virtamate.com (found by the suite's network tripwire, D-075).
            hub_opener=lambda _url: (b"", 404),
            hub_file_opener=lambda _url: (b"", 404, {}),
        )
        self.router = HubRouter(self.dispatcher, self.registry)

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        return await self.router.route_scanned("p", "p", name, args)

    async def refusal(self, route: str, name: str, args: dict[str, Any]) -> str:
        with pytest.raises((HubToolError, CoreToolError)) as err:
            if route == "direct":
                await self.call(name, args)
            else:
                await self.call("vam_invoke", {"name": name, "arguments": args})
        return str(err.value)


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


ROUTES = ["direct", "vam_invoke"]


# ------------------------------------------------------------------------------- the one rule
def test_an_unnamed_message_gets_the_name_called() -> None:
    assert labelled(SAID, "vam_core_get_param", "vam_core_get_param") == (
        f"vam_core_get_param: {SAID}"
    )


def test_a_merged_call_is_named_with_its_mode() -> None:
    said = "vam_core_watch (mode 'until')"
    assert labelled(SAID, "vam_core_watch", said) == f"{said}: {SAID}"


def test_a_message_that_already_names_the_tool_is_not_named_twice() -> None:
    text = "vam_core_watch (mode 'until'): 'value' is required"
    assert labelled(text, "vam_core_watch", "vam_core_watch (mode 'until')") == text
    assert labelled("vam_core_watch: x", "vam_core_watch", "vam_core_watch (mode 'hold')") == (
        "vam_core_watch: x"
    )


def test_a_longer_name_that_starts_the_same_is_not_the_tool() -> None:
    # vam_core_save is a prefix of vam_core_save_look's spelling: only the WHOLE name counts.
    said = "vam_core_save (mode 'look')"
    assert labelled("vam_core_saved x", "vam_core_save", said) == f"{said}: vam_core_saved x"


def test_a_hub_message_naming_the_dispatched_member_names_the_merged_tool() -> None:
    said = "vam_core_save (mode 'look')"
    got = labelled("vam_core_save_look: shape", "vam_core_save", said, "vam_core_save_look")
    assert got == f"{said}: shape"


@pytest.mark.parametrize("member", MEMBERS)
def test_no_member_name_ever_leads_a_labelled_message(member: str) -> None:
    # Review of #306: not only the member a call dispatched to -- a SIBLING's name leading a hub
    # message gives way to the name called as well.
    said = "vam_core_watch (mode 'until')"
    got = labelled(f"{member}: x", "vam_core_watch", said, "vam_core_wait_until")
    assert got == f"{said}: x"


# ------------------------------------------------------------------ every route an agent has
@pytest.mark.parametrize("route", ROUTES)
async def test_a_bridge_error_names_the_tool_called(rig: Rig, route: str) -> None:
    said = await rig.refusal(
        route, "vam_core_get_param", {"atom": "Ghost", "storable": "s", "param": "p"}
    )
    assert said == f"vam_core_get_param: {SAID}"


@pytest.mark.parametrize("route", ROUTES)
async def test_a_merged_tools_bridge_error_names_the_tool_and_mode(rig: Rig, route: str) -> None:
    args = {"mode": "sample", "atom": "Ghost", "storable": "s", "param": "p", "seconds": 0.2}
    said = await rig.refusal(route, "vam_core_watch", args)
    assert said == f"vam_core_watch (mode 'sample'): {SAID}"


async def test_each_op_of_a_batch_names_its_own_tool(rig: Rig) -> None:
    ops = [
        {"tool": "vam_core_get_param", "arguments": {"atom": "A", "storable": "s", "param": "p"}},
        {"tool": "vam_core_list_atoms", "arguments": {}},
    ]
    result = await rig.call("vam_core_batch_read", {"ops": ops})
    errors = [r["error"] for r in result.content["results"]]
    assert errors == [f"vam_core_get_param: {SAID}", f"vam_core_list_atoms: {SAID}"]


async def test_a_batch_frame_that_fails_names_each_op(rig: Rig) -> None:
    async def refuse(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=False, error="the frame was dropped", category="indeterminate")

    frame_refused = MockVamTransport()
    frame_refused.on_call("batch", refuse)
    rig.dispatcher.transport = frame_refused
    ops = [{"tool": "vam_core_list_atoms", "arguments": {}}]
    result = await rig.call("vam_core_batch_read", {"ops": ops})
    assert result.content["results"][0]["error"] == ("vam_core_list_atoms: the frame was dropped")


@pytest.mark.parametrize("route", ROUTES)
async def test_a_vpb_tools_bridge_error_names_the_tool_and_mode(rig: Rig, route: str) -> None:
    async def ping(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"vpb": {"tags": {"available": "true"}}})

    real_call = rig.transport.call

    async def call(tool: str, arguments: dict[str, Any], *, timeout: float | None = None) -> Any:
        if tool == "ping":
            return await ping(arguments)
        return await real_call(tool, arguments, timeout=timeout)

    rig.transport.call = call  # type: ignore[method-assign]
    await sync_vpb_adapter(rig.transport, rig.registry, delay_s=0)
    said = await rig.refusal(route, "vam_adapter_vpb_tags", {"mode": "find_items", "tags": ["t"]})
    assert said == f"vam_adapter_vpb_tags (mode 'find_items'): {SAID}"


@pytest.mark.parametrize("route", ROUTES)
async def test_a_plugin_tools_error_names_the_tool(rig: Rig, route: str) -> None:
    tool = ToolDeclaration(
        local_name="do",
        title="Do",
        description="d",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.MUTATE,
    )
    rig.registry.register("acme", ProviderKind.PLUGIN, [tool])
    rig.trust.opt_in("acme", "h1")
    said = await rig.refusal(route, "vam_plugin_acme_do", {"storable": "S", "action": "do"})
    assert said == f"vam_plugin_acme_do: {SAID}"


async def test_a_hub_refusal_for_a_member_names_the_merged_tool(rig: Rig) -> None:
    # Hub-written, and keyed on the member it dispatched to: still named as the agent called it.
    args = {"mode": "look", "atom": "A", "name": "n", "frameRoom": 0.2}
    said = await rig.refusal("direct", "vam_core_save", args)
    assert said.startswith("vam_core_save (mode 'look'): ")
    assert _HIDDEN.findall(said) == []


# ------------------------------------------------- the whole surface: every tool, every mode
def _sweep() -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for definition in hub_tool_definitions():
        if definition.name.endswith("_commit"):
            continue  # needs its preview's token: the preview is swept
        for label, args in wire._probes_of(definition):
            out.append((definition.name, label, dict(args)))
    return out


@pytest.mark.parametrize(("tool", "label", "args"), _sweep(), ids=lambda v: str(v)[:40])
async def test_every_tool_names_itself_in_front_of_a_bridge_error(
    rig: Rig, tool: str, label: str, args: dict[str, Any]
) -> None:
    del label
    try:
        result = await rig.call(tool, args)
    except (HubToolError, CoreToolError) as exc:
        text = str(exc)
    else:
        content = getattr(result, "content", result)
        if tool != "vam_core_batch_read" or not isinstance(content, dict):
            return  # the hub answered without needing the bridge to succeed
        text = str(content["results"][0]["error"])
    if SAID not in text:
        return  # a hub refusal that never reached the bridge
    if tool == "vam_core_batch_read":
        tool, args = str(args["ops"][0]["tool"]), args["ops"][0].get("arguments", {})
    if tool == "vam_invoke":
        tool, args = str(args["name"]), args.get("arguments", {})
    mode = args.get("mode")
    said = f"{tool} (mode {mode!r})" if tool in MERGES else tool
    # Named once, in front: as the bridge's message got it, or as the hub already wrote it.
    assert re.match(rf"{re.escape(said)}[: ]", text) or re.match(rf"{tool}[: ]", text), text
    assert not re.match(rf"{re.escape(said)}: {tool}(?!\w)", text), text
    assert _HIDDEN.findall(text) == [], text


# --------------------------------------------- the bridge's own messages name no tool (D-073)
_OPS = re.compile(r'new Op\("([^"]+)"')
_BRIDGE = ROOT / "bepinex"


def _bridge_names() -> list[str]:
    """Every name a bridge message could have led with: its wire ops, and the published tools'
    short names (`ui_panel`, `camera`) with an optional mode word (`ui set`, `camera pov`)."""
    ops = set(_OPS.findall((_BRIDGE / "OpRegistry.cs").read_text("utf-8")))
    short = {d.name.removeprefix("vam_core_") for d in hub_tool_definitions()}
    return sorted({*ops, *short, *vpb_adapter.wire_ops(), "vam_core_watch"}, key=len, reverse=True)


def test_no_bridge_error_leads_with_a_tool_or_op_name() -> None:
    names = "|".join(re.escape(n) for n in _bridge_names())
    lead = re.compile(
        rf'\bErr\(\s*[^,()]+,\s*\$?"(?:{names})(?: \(mode \'[a-z]+\'\)| [a-z][a-z_-]*)?'
        r"(?:: | requires | could not | ended without )"
    )
    found = [
        f"{path.name}: {m.group(0)[:80]!r}"
        for path in sorted(_BRIDGE.glob("*.cs"))
        for m in lead.finditer(path.read_text("utf-8"))
    ]
    assert found == []


def _errors(node: Any) -> list[str]:
    if isinstance(node, dict):
        out = [str(v) for k, v in node.items() if k == "error" and isinstance(v, str)]
        return out + [e for k, v in node.items() if k != "error" for e in _errors(v)]
    if isinstance(node, list):
        return [e for v in node for e in _errors(v)]
    return []


def test_no_recorded_bridge_error_names_a_member_or_a_wire_op() -> None:
    import json

    said: list[str] = []
    for path in sorted((ROOT / "tests/fixtures/wire/replies").glob("*.json")):
        said += _errors(json.loads(path.read_text("utf-8")))
    empty = json.loads((ROOT / "tests/fixtures/bridge-empty-argument-replies.json").read_text())
    said += [str(v).split(" | ")[2] for v in empty.values() if str(v).count(" | ") >= 2]
    assert said, "no recorded bridge error to check"
    assert [s for s in said if _HIDDEN.search(s)] == []
