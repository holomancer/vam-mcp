# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-012: the VPB user-tag adapter, hub side.

The tools APPEAR only when the bridge says VPB's tag store bound (ping's ``vpb.tags.available``),
they are FIRST-PARTY (ADAPTER kind, assigned by the hub, never by the wire), and they DISAPPEAR when
a later connection says the store is gone. A mutator still needs the lease like any other write.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.lease import Requester, acquire
from vam_mcp.lease_gate import LEASE_HELD, LeaseGate
from vam_mcp.models import PermissionClass, ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse, VamUnavailable
from vam_mcp.trust import TrustStore
from vam_mcp.vpb_adapter import PROVIDER_ID, detect, sync_vpb_adapter, tool_declarations

#: The published tools: by RISK since D-080 (reads, reversible edits, irreversible deletes).
TOOLS = {
    "tags": PermissionClass.READ,
    "tag_edit": PermissionClass.MUTATE,
    "load_stats": PermissionClass.READ,  # 2026-11-20: VPB's own scene-load timings (hub-side)
    "tag_delete": PermissionClass.DESTRUCTIVE,  # D-080: client-gated
}
#: The wire ops the bridge still dispatches on, one per old tool.
WIRE_OPS = ["list_tags", "get_item_tags", "find_tagged", "add_item_tags", "remove_item_tags"]


def ping(available: Any = None, *, missing: list[str] | None = None) -> dict[str, Any]:
    vpb: dict[str, Any] = {"present": "true", "version": "0.32.688.0"}
    if available is not None:
        vpb["tags"] = {"available": available, "missing": missing or []}
    return {"vpb": vpb}


class TestDetect:
    def test_detect_reads_tags_available(self) -> None:
        cap = detect(ping("true"))
        assert cap.available is True and cap.version == "0.32.688.0"

    def test_detect_absent_fields_mean_absent(self) -> None:
        assert detect(None).available is False
        assert detect({}).available is False
        assert detect(ping()).available is False  # no tags field at all

    def test_detect_quoted_false_is_false(self) -> None:
        # The wire sends scalars as quoted strings, where bool("false") would be True.
        cap = detect(ping("false", missing=["TryRemoveGalleryUserTagsFromRow"]))
        assert cap.available is False
        assert cap.missing == ("TryRemoveGalleryUserTagsFromRow",)

    def test_present_without_tags_is_not_available(self) -> None:
        # vpb.present is the ON-DEMAND LOADER; it says nothing about the tag store.
        assert detect({"vpb": {"present": "true"}}).available is False


def test_declarations_are_two_with_exact_names_and_classes() -> None:
    decls = {d.local_name: d.declared_permission for d in tool_declarations()}
    assert decls == TOOLS
    for d in tool_declarations():
        assert d.input_schema.get("additionalProperties") is False, d.local_name


def _ping_transport(*responses: Any) -> MockVamTransport:
    """A transport whose successive pings answer with `responses` (an exception = unavailable)."""
    transport = MockVamTransport()
    queue = list(responses)

    async def handler(_args: dict[str, Any]) -> VamResponse:
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return VamResponse(ok=True, content=item)

    transport.on_call("ping", handler)
    return transport


class TestSync:
    async def test_sync_registers_adapter_kind_when_available(self) -> None:
        registry = ProviderRegistry()
        cap = await sync_vpb_adapter(_ping_transport(ping("true")), registry, delay_s=0)
        assert cap.available
        assert registry.provider_kind(PROVIDER_ID) is ProviderKind.ADAPTER
        names = {t.name for t in registry.list_tools()}
        assert names == {f"vam_adapter_vpb_{n}" for n in TOOLS}

    async def test_sync_unregisters_when_tags_become_unavailable(self) -> None:
        registry = ProviderRegistry()
        await sync_vpb_adapter(_ping_transport(ping("true")), registry, delay_s=0)
        await sync_vpb_adapter(_ping_transport(ping("false")), registry, delay_s=0)
        assert not registry.has_provider(PROVIDER_ID)

    async def test_sync_retries_until_ping_answers(self) -> None:
        registry = ProviderRegistry()
        t = _ping_transport(VamUnavailable("loading"), VamUnavailable("loading"), ping("true"))
        cap = await sync_vpb_adapter(t, registry, attempts=5, delay_s=0)
        assert cap.available and registry.has_provider(PROVIDER_ID)

    async def test_sync_gives_up_quietly(self) -> None:
        registry = ProviderRegistry()
        t = _ping_transport(VamUnavailable("gone"))
        cap = await sync_vpb_adapter(t, registry, attempts=3, delay_s=0)
        assert cap.available is False
        assert not registry.has_provider(PROVIDER_ID)


T0 = datetime(2026, 11, 11, 21, 0, 0, tzinfo=UTC)
ME = Requester("claude:101", 101, label="this session")
OTHER = Requester("claude:102", 102, label="the other session")


def _alive(pid: int) -> bool:
    return pid in (101, 102)


class TestRouting:
    @pytest.fixture
    async def rig(self, tmp_path: Path) -> Any:
        transport = _ping_transport(ping("true"))
        self.calls: list[str] = []
        for name in WIRE_OPS:
            wire = f"vam_adapter_vpb_{name}"

            async def handler(_args: dict[str, Any], wire: str = wire) -> VamResponse:
                self.calls.append(wire)
                return VamResponse(ok=True, content={"ok": True})

            transport.on_call(wire, handler)
        registry = ProviderRegistry()
        await sync_vpb_adapter(transport, registry, delay_s=0)
        queue = SerialOpQueue()
        queue.start()

        async def scene_hash() -> str:
            return "H1"

        disp = CoreDispatcher(
            transport=transport,
            queue=queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=registry,
            trust=TrustStore(),
            provider_content_hash=lambda _p: "h",
            commit_tokens=CommitTokenStore(),
            scene_hash=scene_hash,
        )
        self.lease_path = tmp_path / "claude_coord" / "vam_lease.json"
        gate = LeaseGate(self.lease_path, unavailable_reason="", now=lambda: T0, alive=_alive)
        gate.bind("session-1", ME)
        self.router = HubRouter(disp, registry, lease=gate)
        yield self
        await queue.aclose()

    async def test_tag_item_routes_to_its_wire_op_and_needs_the_lease(self, rig: Any) -> None:
        assert acquire(rig.lease_path, OTHER, now=lambda: T0, alive=_alive).granted
        with pytest.raises(HubToolError) as err:
            await rig.router.route(
                "session-1",
                "c",
                "vam_adapter_vpb_tag_edit",
                {"mode": "add_tags", "item": "A.B.1:/x", "category": "Scenes", "tags": ["t"]},
            )
        assert err.value.category == LEASE_HELD
        assert rig.calls == []
        # A READ needs no lease, and reaches the wire op named after the tool.
        await rig.router.route("session-1", "c", "vam_adapter_vpb_tags", {"mode": "list_tags"})
        assert rig.calls == ["vam_adapter_vpb_list_tags"]  # the mode's old wire op


async def test_vpb_tools_are_published_only_after_sync() -> None:
    registry = ProviderRegistry()
    assert not any(t.name.startswith("vam_adapter_vpb_") for t in registry.list_tools())
    await sync_vpb_adapter(_ping_transport(ping("true")), registry, delay_s=0)
    assert any(t.name == "vam_adapter_vpb_tags" for t in registry.list_tools())


_ = (asyncio, os)


def test_the_category_argument_says_a_tag_shows_only_in_its_own_tab() -> None:
    # VPB keys every tag row to the gallery TAB it was filed under and reads it back only there
    # (EVERYTHING pins its own literal; 'All' lists packages, so add_item_tags refuses it). An agent
    # that files a scene's tag under EVERYTHING has hidden it from the Scenes tab.
    (tag,) = [d for d in tool_declarations() if d.local_name == "tag_edit"]
    text = tag.input_schema["properties"]["category"]["description"]
    assert "only in" in text and "EVERYTHING" in text and "'All'" in text


def test_tag_item_says_a_new_name_stays_until_tag_delete_removes_it() -> None:
    # Final review: VPB adds every new name to the user's tag LIST, and untag removes only the
    # assignment. Since D-080 vam_adapter_vpb_tag_delete (mode delete_tag) removes a name, so the
    # agent is told, BEFORE it writes, that a new name stays until that tool removes it.
    (tag,) = [d for d in tool_declarations() if d.local_name == "tag_edit"]
    text = tag.description.lower()
    assert "a new name stays" in text and "vam_adapter_vpb_tag_delete" in text
