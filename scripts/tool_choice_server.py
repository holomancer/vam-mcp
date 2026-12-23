# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A stand-in vam MCP server for the tool-choice eval (scripts/tool_choice.py).

It lists EXACTLY the tools and instructions the real server lists, because it IS the real gated
server on the real router. But no call an agent makes ever runs: every tool is refused with
STAND_IN_REFUSAL, except

- vam_health, which answers "connected" so the agent does not try to launch VaM first;
- vam_list_tools and vam_list_capabilities, which answer for real (they read the hub's own
  catalogue and never reach VaM);
- the look-around reads (tool_choice.LOOK_AROUND), which answer from a made-up scene: an agent
  that needs one fact to act (where the head is, which plugins exist) gives up after two or three
  refused reads, so its real choice would never be seen. The answers have the shapes the real
  tools return and follow the arguments asked; and
- the prep steps (tool_choice.PREP: lease, checkpoint, content search), which answer as if they
  had worked, so a careful agent goes on to its real choice.

A call through vam_invoke is answered as the direct call would be. The transport is the in-memory
mock and the write scope a new temporary folder, so even a bug here cannot touch a running VaM or
a real install.

Run over stdio:  python scripts/tool_choice_server.py
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server

if __package__ in (None, ""):  # run as a script: make `vam_mcp` importable from the checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vam_mcp.app import HubApp, build_hub
from vam_mcp.paths import WriteScope
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.server import build_gated_server, initialization_options
from vam_mcp.testing.mock_transport import MockVamTransport

STAND_IN_REFUSAL = "tool-choice eval: call recorded, nothing ran"

#: Sent with every refusal, so an agent does not stop at its first one. Only the FIRST real choice
#: is scored, so what the agent does afterwards does not matter.
CARRY_ON = "Carry on with the task as if this call had succeeded."

#: Answer for real: they read the hub's catalogue, never VaM.
DISCOVERY_TOOLS = frozenset({"vam_list_tools", "vam_list_capabilities"})

#: What vam_health says: connected, lease free. Enough that an agent goes straight to the task.
HEALTH = {"vam_connected": True, "ready": True, "lease": {"held": False}}

ATOMS = {"Person": "Person", "Cube": "Cube"}
CONTROLLERS = {
    "control": (0.0, 0.0, 0.0),
    "hipControl": (0.0, 0.95, 0.0),
    "chestControl": (0.0, 1.3, 0.05),
    "headControl": (0.0, 1.6, 0.0),
    "lHandControl": (0.35, 0.9, 0.1),
    "rHandControl": (-0.35, 0.9, 0.1),
    "lFootControl": (0.12, 0.05, 0.0),
    "rFootControl": (-0.12, 0.05, 0.0),
}
BODY_PARTS = {
    "head": (0.0, 1.68, 0.02),
    "chest": (0.0, 1.32, 0.08),
    "hip": (0.0, 0.98, 0.0),
    "lHand": (0.38, 0.86, 0.12),
    "rHand": (-0.38, 0.86, 0.12),
    "lFoot": (0.12, 0.04, 0.05),
    "rFoot": (-0.12, 0.04, 0.05),
}
STORABLES = {
    "rescaleObject": ["scale"],
    "geometry": ["clothing", "hair", "morphs"],
    "AutoExpressions": ["enabled"],
    "plugin#0_Foo": ["enabled"],
    "plugin#1_Bar": ["enabled", "Play", "Stop"],
}
PLUGINS = [
    ("plugin#0", "Custom/Scripts/Foo/Foo.cs", "plugin#0_Foo"),
    ("plugin#1", "Creator.Bar.1:/Custom/Scripts/Creator/Bar.cslist", "plugin#1_Bar"),
]
DRESS = "Creator.Pack.1:/Custom/Clothing/Female/Creator/Dress/dress.vam"


def _xyz(p: tuple[float, float, float]) -> dict[str, str]:
    return {"x": f"{p[0]:g}", "y": f"{p[1]:g}", "z": f"{p[2]:g}"}


def _atom(args: dict[str, Any]) -> str:
    return str(args.get("atom") or "Person")


def _list_atoms(_args: dict[str, Any]) -> dict[str, Any]:
    items = [
        {"hidden": "false", "id": uid, "on": "true", "position": _xyz((0, 0, 0)), "type": t}
        for uid, t in ATOMS.items()
    ]
    return {"has_more": False, "items": items, "limit": 100, "offset": 0, "total": len(items)}


def _get_state(_args: dict[str, Any]) -> dict[str, Any]:
    return {
        "activeUI": "None",
        "autoSimulation": "true",
        "fileBrowserOpen": "false",
        "frozen": "false",
        "gameMode": "edit",
        "loading": "false",
        # One panel is open (a phrasing asks to close it).
        "openPanels": [{"atom": "Person", "scope": "atom", "storable": "plugin#1_Bar"}],
        "ready": "true",
        "scene": "Saves/scene/Test.json",
        "selection": {"atom": "", "controller": ""},
    }


def _describe_atom(args: dict[str, Any]) -> dict[str, Any]:
    storable = args.get("storable")
    items = STORABLES.get(str(storable), []) if storable else sorted(STORABLES)
    return {"complete": True, "has_more": False, "items": items, "limit": 50, "offset": 0,
            "total": len(items)}  # fmt: skip


def _get_transform(args: dict[str, Any]) -> dict[str, Any]:
    controller = str(args.get("controller") or "control")
    pos = CONTROLLERS.get(controller, (0.0, 1.0, 0.0))
    return {
        "atom": _atom(args),
        "controller": controller,
        "freeToMove": "true",
        "linkTo": "",
        "position": _xyz(pos),
        "positionState": "On",
        "possessed": "false",
        "rotation": _xyz((0, 0, 0)),
        "rotationState": "On",
    }


def _list_plugins(args: dict[str, Any]) -> dict[str, Any]:
    plugins = [
        {"scriptControllers": "1", "storables": [s], "uid": uid, "url": url}
        for uid, url, s in PLUGINS
    ]
    return {"atom": _atom(args), "plugins": plugins}


def _worn_items(args: dict[str, Any]) -> dict[str, Any]:
    item = {
        "displayName": "Dress",
        "kind": "clothing",
        "materialStorables": ["Creator:DressMaterial"],
        "objectActive": "true",
        "package": "Creator.Pack.1",
        "uid": DRESS,
        "wornSignal": "catalog",
    }
    return {"atom": _atom(args), "count": "1", "items": [item], "kind": "both"}


def _ui_tree(_args: dict[str, Any]) -> dict[str, Any]:
    owner = {"atom": "Person", "scope": "atom", "storable": "plugin#1_Bar"}
    widgets = [
        {"kind": "button", "label": "Play", "owner": owner, "ref": "w1"},
        {"kind": "button", "label": "Stop", "owner": owner, "ref": "w2"},
    ]
    return {"inactiveSkipped": "0", "modal": {"activeUI": "None", "gameMode": "edit"},
            "total": len(widgets), "widgets": widgets}  # fmt: skip


def _list_body_parts(args: dict[str, Any]) -> dict[str, Any]:
    near = args.get("near")
    parts = []
    for name, pos in BODY_PARTS.items():
        part: dict[str, Any] = {"name": name, "position": _xyz(pos), "rotation": _xyz((0, 0, 0))}
        if isinstance(near, dict):
            q = [float(near.get(k, 0) or 0) for k in ("x", "y", "z")]
            part["distance"] = f"{math.dist(q, pos):.4g}"
        parts.append(part)
    if isinstance(near, dict):
        parts.sort(key=lambda p: float(p["distance"]))
    return {"atom": _atom(args), "parts": parts}


def _vam_log(_args: dict[str, Any]) -> dict[str, Any]:
    return {"errorCount": "0", "errors": [], "messageCount": "1",
            "messages": ["Scene loaded"], "truncated": "false"}  # fmt: skip


def _lease(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("mode", "status"))
    return {"mode": action, "held": action == "acquire", "holder": "you", "queue": []}


def _checkpoint(_args: dict[str, Any]) -> dict[str, Any]:
    return {"checkpoint": "Saves/vam_mcp/checkpoints/standin_1.json", "atoms": "2"}


def _find_content(_args: dict[str, Any]) -> dict[str, Any]:
    return {"items": [{"kind": "clothing", "package": "Creator.Pack.1", "path": DRESS}],
            "total": 1}  # fmt: skip


#: The fake scene: tool -> an answer built from the call's arguments, in the real tool's shape.
FAKE_SCENE: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "vam_core_list_atoms": _list_atoms,
    "vam_core_get_state": _get_state,
    "vam_core_describe_atom": _describe_atom,
    "vam_core_get_transform": _get_transform,
    "vam_core_list_plugins": _list_plugins,
    "vam_core_worn_items": _worn_items,
    "vam_core_ui_tree": _ui_tree,
    "vam_core_list_body_parts": _list_body_parts,
    "vam_core_vam_log": _vam_log,
}

#: The prep steps, answered as successes.
FAKE_PREP: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "vam_lease": _lease,
    "vam_core_checkpoint": _checkpoint,
    "vam_find_content": _find_content,
}


class StandInRouter(HubRouter):
    """The real router, except that no tool but discovery runs (health, the look-around reads and
    the prep steps answer from this module). `state_override` is the phrasing's premise for
    get_state."""

    state_override: dict[str, str]  # set by build_stand_in

    async def _route_raw(
        self, principal: str, client_id: str, name: str, arguments: dict[str, Any]
    ) -> Any:
        if name == "vam_invoke":
            target = arguments.get("name")
            inner = arguments.get("arguments")
            if isinstance(target, str) and target != "vam_invoke":
                return await self._route_raw(
                    principal, client_id, target, inner if isinstance(inner, dict) else {}
                )
        if name in DISCOVERY_TOOLS:
            return await super()._route_raw(principal, client_id, name, arguments)
        if name == "vam_health":
            return dict(HEALTH)
        fake = FAKE_SCENE.get(name) or FAKE_PREP.get(name)
        if fake is not None:
            out = fake(arguments)
            if name == "vam_core_get_state":
                out = {**out, **self.state_override}
            return out
        raise HubToolError(f"{STAND_IN_REFUSAL}. {CARRY_ON}", "stand_in")


@dataclass
class StandIn:
    server: Server[Any]
    app: HubApp
    transport: MockVamTransport


def build_stand_in(state: dict[str, str] | None = None) -> StandIn:
    transport = MockVamTransport()
    # A folder that does not exist: never the install the hub would otherwise detect here.
    scope = WriteScope(vam_root=Path(tempfile.gettempdir()) / "tool-choice-has-no-vam")
    app = build_hub(transport, env={}, start_queue=False, write_scope=scope)
    real = app.router
    router = StandInRouter(
        **{f.name: getattr(real, f.name) for f in dataclasses.fields(HubRouter) if f.init}
    )
    router.state_override = dict(state or {})
    app.router = router
    return StandIn(server=build_gated_server(app.router), app=app, transport=transport)


async def _serve(state: dict[str, str] | None) -> None:
    stand_in = build_stand_in(state)
    async with stdio_server() as (read_stream, write_stream):
        await stand_in.server.run(
            read_stream, write_stream, initialization_options(stand_in.server)
        )


def _state_arg(argv: list[str]) -> dict[str, str] | None:
    """`--state <json>`: the phrasing's premise for get_state (tool_choice.server_config)."""
    if "--state" not in argv:
        return None
    raw = json.loads(argv[argv.index("--state") + 1])
    return {str(k): str(v) for k, v in raw.items()}


if __name__ == "__main__":
    asyncio.run(_serve(_state_arg(sys.argv[1:])))
