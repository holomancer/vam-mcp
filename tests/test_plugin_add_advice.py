# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-037 item 3, the hub half: `vam_core_plugin add` reads the host's, the session's and the scene's
plugins BEFORE the add and, after a successful add, says what the new plugin conflicts with or
supersedes. ADVICE: the add is never refused for it (owner ruling, D-053)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.test_core_tools import NOW
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

EMBODY = "Acid Bubbles.Embody.60:/Custom/Scripts/AcidBubbles/Embody/Embody.cslist"
EMBODY_LATEST = "Acid Bubbles.Embody.latest:/Custom/Scripts/AcidBubbles/Embody/Embody.cslist"
PASSENGER = "Acid Bubbles.Passenger.5:/Custom/Scripts/AcidBubbles/Passenger/Passenger.cslist"


class Bridge:
    def __init__(
        self,
        lists: dict[str, list[str] | None],
        add: VamResponse | None = None,
    ) -> None:
        self.lists = lists
        self.add_reply = add
        self.reads: list[dict[str, Any]] = []
        self.adds: list[dict[str, Any]] = []

    async def list_plugins(self, args: dict[str, Any]) -> VamResponse:
        self.reads.append(dict(args))
        key = str(args.get("atom") if args.get("scope") == "atom" else args.get("scope"))
        urls = self.lists.get(key)
        if urls is None:
            return VamResponse(ok=False, error="no host", category="not_found")
        rows = [{"uid": f"plugin#{i}", "url": u} for i, u in enumerate(urls)]
        return VamResponse(ok=True, content={"plugins": rows})

    async def add_plugin(self, args: dict[str, Any]) -> VamResponse:
        self.adds.append(dict(args))
        if self.add_reply is not None:
            return self.add_reply
        return VamResponse(ok=True, content={"url": args["url"], "loaded": True, "uid": "plugin#9"})


async def _add(tmp_path: Path, bridge: Bridge, args: dict[str, Any]) -> VamResponse:
    (tmp_path / "Saves").mkdir(exist_ok=True)
    t = MockVamTransport()
    t.on_call("list_plugins", bridge.list_plugins)
    t.on_call("add_plugin", bridge.add_plugin)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: NOW,
        write_scope=WriteScope(vam_root=tmp_path),
    )
    try:
        return await disp.dispatch("p", "c", "vam_core_add_plugin", args)
    finally:
        await queue.aclose()


async def test_a_superseding_add_proceeds_and_names_what_it_replaces(tmp_path: Path) -> None:
    bridge = Bridge({"Person": [PASSENGER], "session": [], "scene": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY})
    assert res.ok, res.error
    assert len(bridge.adds) == 1  # the add HAPPENED: advice, not a refusal
    kinds = [f["kind"] for f in res.content["conflicts"]]
    assert "supersedes" in kinds
    assert res.content["conflictCheck"] == "done"
    assert bridge.reads == [
        {"scope": "atom", "atom": "Person"},
        {"scope": "session"},
        {"scope": "scene"},
    ]


async def test_a_role_clash_add_proceeds_with_the_finding(tmp_path: Path) -> None:
    gaze = "MacGruber.Life.13:/Custom/Scripts/MacGruber/Life/Gaze.cs"
    easy = "Hunting-Succubus.EasyGaze.4:/Custom/Scripts/EasyGaze.cs"
    bridge = Bridge({"Person": [gaze], "session": [], "scene": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": easy})
    assert res.ok
    assert [f["kind"] for f in res.content["conflicts"]] == ["roleClash"]


async def test_a_pinned_add_still_sees_its_duplicate(tmp_path: Path) -> None:
    # The bridge pins .latest. The advice is version-agnostic (capability, package GROUP), so the
    # asked and the loaded url give the same findings; this pins that a pin does not hide one.
    bridge = Bridge(
        {"Person": [EMBODY], "session": [], "scene": []},
        add=VamResponse(
            ok=True, content={"url": EMBODY, "pinnedFrom": EMBODY_LATEST, "loaded": True}
        ),
    )
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY_LATEST})
    assert [f["kind"] for f in res.content["conflicts"]] == ["duplicate"]


async def test_an_unreadable_list_says_skipped_and_the_add_still_reports(
    tmp_path: Path,
) -> None:
    bridge = Bridge({"Person": None, "session": None, "scene": None})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY})
    assert res.ok
    assert res.content["conflictCheck"].startswith("skipped")
    assert res.content["conflicts"] == []


async def test_a_partial_read_names_the_missing_list(tmp_path: Path) -> None:
    bridge = Bridge({"Person": [PASSENGER], "session": None, "scene": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY})
    assert res.content["conflictCheck"].startswith("partial")
    assert "session" in res.content["conflictCheck"]
    assert "supersedes" in [f["kind"] for f in res.content["conflicts"]]


async def test_a_failed_add_gets_no_advice(tmp_path: Path) -> None:
    bridge = Bridge(
        {"Person": [PASSENGER], "session": [], "scene": []},
        add=VamResponse(ok=False, error="no controller", category="provider_error"),
    )
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY})
    assert not res.ok
    assert "conflicts" not in (res.content or {})


async def test_advice_failure_never_hides_the_add(tmp_path: Path, monkeypatch: Any) -> None:
    from vam_mcp import plugin_advice

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("table bug")

    monkeypatch.setattr(plugin_advice, "findings", boom)
    bridge = Bridge({"Person": [], "session": [], "scene": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY})
    assert res.ok
    assert res.content["loaded"] is True or res.content["loaded"] == "true"
    assert "table bug" in res.content["conflictCheck"]
    assert res.content["conflictCheck"].startswith("skipped")


async def test_no_conflict_says_done_with_an_empty_list(tmp_path: Path) -> None:
    bridge = Bridge({"Person": [], "session": [], "scene": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "Person", "url": EMBODY})
    assert res.content["conflicts"] == []
    assert res.content["conflictCheck"] == "done"


async def test_an_add_to_the_coreControl_atom_is_judged_as_the_scene(tmp_path: Path) -> None:
    # re-review N4: CoreControl IS the scene host, so a scene plugin there gets no scope finding.
    deeper = "Boris47.DeeperPlugin.12:/Custom/Scripts/Boris47/DeeperPlugin.rls.cs"
    bridge = Bridge({"scene": [], "session": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "CoreControl", "url": deeper})
    assert res.ok, res.error
    assert res.content["conflicts"] == []
    assert res.content["conflictCheck"] == "done"


async def test_an_atom_plugin_on_the_coreControl_atom_gets_no_scope_finding(tmp_path: Path) -> None:
    # Second re-review: CoreControl IS an atom, so an atom-only plugin there (a scene Timeline) is
    # a correct setup, not a scope mistake.
    timeline = (
        "AcidBubbles.Timeline.291:/Custom/Scripts/AcidBubbles/Timeline/"
        "VamTimeline.AtomAnimation.cslist"
    )
    bridge = Bridge({"scene": [], "session": []})
    res = await _add(tmp_path, bridge, {"scope": "atom", "atom": "CoreControl", "url": timeline})
    assert res.content["conflicts"] == []
