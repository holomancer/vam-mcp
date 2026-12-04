# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-035 (spec 2026-11-28 person-export): `vam_core_export_person` on the hub.

The hub turns the export's `name` into the folder it chose, Saves/vam_mcp/exports/<name> (an
agent never names where the bridge writes), refuses a bad name before anything is sent, waits the
bridge's budget plus its margin, and says where the folder is on disk. Only VaM is a mock.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vam_mcp.annotations import tool_annotations
from vam_mcp.core_tools import CORE_TOOLS, CoreDispatcher, CoreToolError, _prepare_call
from vam_mcp.errors import OP_DEADLINE_MARGIN_SECONDS, OpClass, transport_deadline
from vam_mcp.models import PermissionClass
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

TOOL = "vam_core_export_person"


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.vam = tmp_path / "VaM"
        (self.vam / "Saves").mkdir(parents=True)
        self.sent: list[dict[str, Any]] = []
        self.timeouts: list[float | None] = []
        self.reply: VamResponse | None = None
        self.transport = MockVamTransport()

        async def export(args: dict[str, Any]) -> VamResponse:
            self.sent.append(args)
            if self.reply is not None:
                return self.reply
            return VamResponse(ok=True, content={"path": args["path"], "files": 5})

        self.transport.on_call("export_person", export)
        self.queue = SerialOpQueue()
        self.queue.start()
        self.disp = CoreDispatcher(
            transport=self.transport,
            queue=self.queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=ProviderRegistry(),
            write_scope=WriteScope(vam_root=self.vam),
        )

    async def call(self, args: dict[str, Any]) -> VamResponse:
        return await self.disp.dispatch("p", "c", TOOL, args)


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    await r.queue.aclose()


def test_the_member_is_a_mutation_with_a_pinned_target_and_a_budget() -> None:
    spec = CORE_TOOLS[TOOL]
    assert spec.wire_tool == "export_person"
    assert spec.op_class is OpClass.MUTATE
    assert spec.declared is PermissionClass.MUTATE
    assert spec.writes is True
    assert spec.target_storable_literal == "geometry"
    assert spec.target_param_literal == "export"
    assert spec.default_budget_s == 120.0
    assert "path" not in spec.required + spec.optional


def test_it_is_its_own_published_tool_not_a_save_mode() -> None:
    published = {d.name: d for d in hub_tool_definitions()}
    assert TOOL in published
    save = published["vam_core_save"]
    assert "export" not in save.input_schema["properties"]["mode"]["enum"]
    d = published[TOOL]
    assert d.permission is PermissionClass.MUTATE
    assert "Saves/vam_mcp/exports" in d.description
    hints = tool_annotations(d, set(published))
    assert hints.read_only_hint is False
    assert hints.destructive_hint is False
    assert hints.open_world_hint is False


def test_the_hub_builds_the_folder_from_the_name() -> None:
    _, wire = _prepare_call(TOOL, {"atom": "P", "name": "Jessie.v2_a-1", "rest": True})
    assert wire == {"atom": "P", "rest": True, "path": "Saves/vam_mcp/exports/Jessie.v2_a-1"}


@pytest.mark.parametrize(
    "name",
    ["", "..", ".", "a/b", "a\\b", "..\\x", "-lead", ".lead", "a b", "x.partial", "X.PARTIAL",
     "\u53e3", "a" * 65, 7, None, "trail.", "CON", "aux.1", "Lpt3"],
)  # fmt: skip
def test_a_bad_name_is_refused_before_anything_is_sent(name: Any) -> None:
    with pytest.raises(CoreToolError):
        _prepare_call(TOOL, {"atom": "P", "name": name})


def test_a_caller_cannot_send_a_path() -> None:
    with pytest.raises(CoreToolError):
        _prepare_call(TOOL, {"atom": "P", "name": "j", "path": "Saves/x"})


async def test_the_reply_says_where_the_folder_is(rig: Rig) -> None:
    resp = await rig.call({"atom": "P", "name": "j1"})
    assert resp.ok, resp.error
    assert rig.sent[0]["path"] == "Saves/vam_mcp/exports/j1"
    assert "name" not in rig.sent[0]
    assert resp.content["absolutePath"] == str(rig.vam / "Saves" / "vam_mcp" / "exports" / "j1")


async def test_an_early_end_says_where_the_partial_folder_is(rig: Rig) -> None:
    rig.reply = VamResponse(
        ok=False,
        content={"partial": "Saves/vam_mcp/exports/j1.partial", "reason": "timeout"},
        error="export_person stopped",
        category="timeout",
    )
    resp = await rig.call({"atom": "P", "name": "j1"})
    assert not resp.ok
    assert resp.content["absolutePartial"] == str(
        rig.vam / "Saves" / "vam_mcp" / "exports" / "j1.partial"
    )


async def test_a_path_outside_the_exports_is_not_located(rig: Rig) -> None:
    rig.reply = VamResponse(ok=True, content={"path": "Saves/elsewhere/j1"})
    resp = await rig.call({"atom": "P", "name": "j1"})
    assert "absolutePath" not in resp.content


def test_the_deadline_outlasts_the_bridges_budget() -> None:
    spec = CORE_TOOLS[TOOL]
    assert transport_deadline(spec.op_class, spec.default_budget_s) == 120.0 + 20.0
    assert transport_deadline(spec.op_class, 160.0) == 160.0 + OP_DEADLINE_MARGIN_SECONDS


def test_the_schema_bounds_the_lists_and_the_budget() -> None:
    from vam_mcp.tools import records

    props = records()[TOOL].definition.input_schema["properties"]
    assert props["zero"]["maxItems"] == 512
    assert props["props"]["maxItems"] == 32
    assert props["shapes"]["maxProperties"] == 128
    assert props["shapes"]["additionalProperties"]["maxProperties"] == 64
    assert props["shapes"]["additionalProperties"]["additionalProperties"] == {"type": "number"}
    assert (props["timeout"]["minimum"], props["timeout"]["maximum"]) == (10.0, 160.0)
    assert props["name"]["pattern"] == r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9_-])?$"


def test_the_bridge_and_hub_agree_on_the_budget_and_name_rule() -> None:
    src = (Path(__file__).resolve().parents[1] / "bepinex" / "ExportOps.cs").read_text("utf-8")
    assert "const float ExportDefaultBudgetSec = 120f;" in src
    assert "const float ExportMinBudgetSec = 10f;" in src
    assert "const float ExportMaxBudgetSec = 160f;" in src
    assert "name.Length > 64" in src
