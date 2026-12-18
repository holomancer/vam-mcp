# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The meta family of live smoke checks (pre-launch spec section 8).

The fake answers in the shapes the smoke HARNESS saw live on 2026-11-16
(tests/fixtures/smoke/live-shapes-meta-2026-11-16.json). Each meta tool is judged by something
other than the hub's own reply: the lease file on disk, the protocol's tools/list, the trust file,
the OS process list (tasklist), and storable_json for a write made through vam_invoke. Each check
must FAIL when the tool's reply disagrees with that observer.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_meta", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_meta"] = smoke
_spec.loader.exec_module(smoke)

VR_CLOSED: dict[str, Any] = {"hmd": "unknown", "streamer": "unknown", "steamvr": {"running": False}}
SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-meta-2026-11-16.json").read_text(
        encoding="utf-8"
    )
)
SUBJECT = (
    "local:Custom/Scripts/vam-mcp-livetest/VamMcpExampleTool.cs#VamMcpExample.VamMcpExampleTool"
)
DIGEST = "468d2a379c351aea1ead6c75c7f34d0cac44a62e74a31f69b4e5da3c131cd6c0"
#: G-044: what set_param answers since G-034 (#288, vam_core_undo): an OBJECT -- the value read
#: back, the value it replaced and the undo block -- never the bare value the 2026-11-16 shapes
#: show. Taken from the dispatch fixture, so a change to the reply changes this fake too.
SET_PARAM_REPLY: dict[str, Any] = json.loads(
    (ROOT / "tests" / "fixtures" / "dispatch" / "vam_core_set_param.json").read_text(
        encoding="utf-8"
    )
)["cases"]["probe:default"]["results"][0]["result"]
#: The reply vam_invoke{vam_core_set_param} gave in the live run on main e9bc5457 (2026-11-28,
#: the smoke Cube's scale 1 -> 1.75), which the old judge failed although the write landed.
LIVE_INVOKE_REPLY: dict[str, Any] = {
    "value": "1.75",
    "before": "1",
    "undo": {"recorded": True, "id": 35, "depth": 33},
}


def _set_param_reply(value: float, before: str) -> dict[str, Any]:
    """A set_param reply in the shape the hub gives, for `value` written over `before`."""
    return {**copy.deepcopy(SET_PARAM_REPLY), "value": f"{value:g}", "before": before}


SCHEMAS = {
    "vam_core_get_state": {"type": "object", "properties": {}},
    "vam_core_set_param": {"type": "object", "properties": {"atom": {"type": "string"}}},
    "vam_adapter_vpb_list_tags": {"type": "object", "properties": {}},
    **{f"vam_adapter_vpb_t{i}": {"type": "object"} for i in range(4)},
}


class MetaVaM:
    """The hub's meta tools over a temp VaM root (lease file) and a temp trust file."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.lease_file = root / "claude_coord" / "vam_lease.json"
        self.lease_file.parent.mkdir(parents=True)
        self.lease = copy.deepcopy(SHAPES["vam_lease"])
        self.lease["path"] = str(self.lease_file)
        self.lease_file.write_text(
            json.dumps(
                {
                    "generation": self.lease["generation"],
                    "holder": self.lease["holder"],
                    "queue": [],
                    "vam": self.lease["vam"],
                }
            ),
            encoding="utf-8",
        )
        self.trust_file = root / "trust.json"
        self.trust_file.write_text(
            json.dumps({"optedIn": {SUBJECT: DIGEST}, "quarantined": {}, "version": 1}),
            encoding="utf-8",
        )
        self.listed = dict(SCHEMAS)
        self.os_pids: set[int] | None = {3556}
        self.scale = "1"
        self.invoke_takes = True
        self.capabilities = copy.deepcopy(SHAPES["vam_list_capabilities"])
        self.trust_reply = copy.deepcopy(SHAPES["vam_trust_list"])
        self.process = copy.deepcopy(SHAPES["vam_process"])
        # Perf request G: the 2026-11-16 live shape predates the vr block; this is the shape
        # status gave on 2026-11-24 with SteamVR closed (trimmed to what the check reads).
        self.process["vr"] = VR_CLOSED
        self.calls: list[str] = []
        self.listings = 0

    async def list_tools(self) -> dict[str, Any]:
        self.listings += 1
        return dict(self.listed)

    def ctx(self) -> dict[str, Any]:
        return {
            "vam_root": str(self.root),
            "atom": "SmokeCube",
            "list_tools": self.list_tools,
            "trust_path": str(self.trust_file),
            "os_vam_pids": lambda: self.os_pids,
        }

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append(name)
        if name == "vam_lease":
            return False, copy.deepcopy(self.lease)
        if name == "vam_list_capabilities":
            return False, copy.deepcopy(self.capabilities)
        if name == "vam_list_tools":
            wanted = args.get("name")
            if wanted not in self.listed:
                return True, SHAPES["vam_list_tools#unknown"]
            entry = {**SHAPES["vam_list_tools"][0], "name": wanted}
            entry["input_schema"] = copy.deepcopy(self.listed[wanted])
            return False, [entry]
        if name == "vam_invoke":
            target = args.get("name")
            if target != "vam_core_set_param":
                return True, SHAPES["vam_invoke#unknown"]
            before = self.scale
            if self.invoke_takes:
                self.scale = f"{float(args['arguments']['value']):g}"
            return False, _set_param_reply(float(args["arguments"]["value"]), before)
        if name == "vam_core_set_param":
            before = self.scale
            self.scale = f"{float(args['value']):g}"
            return False, _set_param_reply(float(args["value"]), before)
        if name == "vam_core_storable_json":
            return False, {"storable": "scale", "json": {"id": "scale", "scale": self.scale}}
        if name == "vam_trust_list":
            return False, copy.deepcopy(self.trust_reply)
        if name == "vam_process":
            return False, copy.deepcopy(self.process)
        return True, f"unexpected {name}"


def run(fn: Any, vam: MetaVaM) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(fn(vam.call, vam.ctx()))
    return result


# --- the fixture is what the live hub answered ----------------------------------------------------


#: The fingerprint the LIVE hub listed for SUBJECT/DIGEST: a golden value, not recomputed.
LIVE_FINGERPRINT = "dcfffa5d16520dc0"


def test_the_fixture_fingerprint_is_the_trust_file_entry() -> None:
    assert SHAPES["vam_trust_list"]["approved"][0]["fingerprint"] == LIVE_FINGERPRINT
    assert smoke._fingerprint(SUBJECT, DIGEST) == LIVE_FINGERPRINT


# --- lease ----------------------------------------------------------------------------------------


def test_lease_status_agreeing_with_the_lease_file_PASSES(tmp_path: Path) -> None:
    assert run(smoke.check_lease, MetaVaM(tmp_path))["passed"] is True


def test_lease_status_naming_a_holder_the_file_does_not_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    doc = json.loads(vam.lease_file.read_text(encoding="utf-8"))
    doc["holder"] = {**doc["holder"], "session": "claude:9999"}
    vam.lease_file.write_text(json.dumps(doc), encoding="utf-8")
    assert run(smoke.check_lease, vam)["passed"] is False


def test_lease_status_with_a_different_generation_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.lease["generation"] += 1
    assert run(smoke.check_lease, vam)["passed"] is False


def test_lease_held_by_someone_else_FAILS(tmp_path: Path) -> None:
    # The run holds the lease; a status saying another session holds it is wrong either way.
    vam = MetaVaM(tmp_path)
    vam.lease["you"] = "claude:1"
    assert run(smoke.check_lease, vam)["passed"] is False


def test_lease_status_pointing_at_another_file_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.lease["path"] = str(tmp_path / "elsewhere.json")
    assert run(smoke.check_lease, vam)["passed"] is False


def test_lease_file_missing_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.lease_file.unlink()
    assert run(smoke.check_lease, vam)["passed"] is False


# --- capabilities ---------------------------------------------------------------------------------


def test_capabilities_matching_the_protocol_listing_PASS(tmp_path: Path) -> None:
    assert run(smoke.check_list_capabilities, MetaVaM(tmp_path))["passed"] is True


def test_a_tool_count_the_listing_does_not_have_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.capabilities[0]["tool_count"] = 6
    assert run(smoke.check_list_capabilities, vam)["passed"] is False


def test_a_published_provider_missing_from_capabilities_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.capabilities = []
    assert run(smoke.check_list_capabilities, vam)["passed"] is False


def test_an_unapproved_plugin_with_no_published_tools_PASSES(tmp_path: Path) -> None:
    # A plugin's tools are published only once a person approves it: 0 published is consistent.
    vam = MetaVaM(tmp_path)
    vam.capabilities.append({"provider_id": "toy", "kind": "plugin", "tool_count": 2})
    assert run(smoke.check_list_capabilities, vam)["passed"] is True


def test_a_partly_published_plugin_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.capabilities.append({"provider_id": "toy", "kind": "plugin", "tool_count": 2})
    vam.listed["vam_plugin_toy_one"] = {"type": "object"}
    assert run(smoke.check_list_capabilities, vam)["passed"] is False


def test_capabilities_without_the_protocol_listing_FAIL(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    ctx = vam.ctx()
    del ctx["list_tools"]
    assert asyncio.run(smoke.check_list_capabilities(vam.call, ctx))["passed"] is False


# --- list_tools -----------------------------------------------------------------------------------


def test_list_tools_schemas_equal_to_the_protocol_listing_PASS(tmp_path: Path) -> None:
    assert run(smoke.check_list_tools, MetaVaM(tmp_path))["passed"] is True


def test_a_list_tools_schema_that_differs_from_the_protocol_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def stale(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_list_tools" and not err:
            data[0]["input_schema"] = {"type": "object", "properties": {"old": {}}}
        return err, data

    assert asyncio.run(smoke.check_list_tools(stale, vam.ctx()))["passed"] is False


def test_list_tools_answering_with_the_wrong_tool_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def wrong(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_list_tools" and not err:
            # Right schema, wrong tool: the name is checked on its own.
            data[0]["name"] = "vam_core_some_other_tool"
        return err, data

    assert asyncio.run(smoke.check_list_tools(wrong, vam.ctx()))["passed"] is False


def test_list_tools_accepting_an_unknown_name_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def lenient(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_list_tools" and args.get("name") not in vam.listed:
            return False, []
        return await real(name, args)

    assert asyncio.run(smoke.check_list_tools(lenient, vam.ctx()))["passed"] is False


# --- invoke ---------------------------------------------------------------------------------------


def test_a_write_through_invoke_that_lands_PASSES_and_is_put_back(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    assert run(smoke.check_invoke, vam)["passed"] is True
    assert vam.scale == "1"


def test_an_invoke_that_reports_the_value_but_did_nothing_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.invoke_takes = False
    assert run(smoke.check_invoke, vam)["passed"] is False


def test_an_invoke_that_runs_an_unknown_tool_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def lenient(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_invoke" and args.get("name") != "vam_core_set_param":
            return False, {}
        return await real(name, args)

    assert asyncio.run(smoke.check_invoke(lenient, vam.ctx()))["passed"] is False


def test_invoke_with_an_unreadable_before_state_writes_nothing(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call
    writes: list[str] = []

    async def unreadable(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_storable_json":
            return True, "not_connected"
        if name in ("vam_invoke", "vam_core_set_param"):
            writes.append(name)
        return await real(name, args)

    assert asyncio.run(smoke.check_invoke(unreadable, vam.ctx()))["passed"] is False
    assert writes == []


def test_invoke_without_a_smoke_atom_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    ctx = vam.ctx()
    ctx["atom"] = ""
    assert asyncio.run(smoke.check_invoke(vam.call, ctx))["passed"] is False


# --- G-044: the invoke judge reads the reply set_param really gives ------------------------------


def test_the_fake_answers_in_the_dispatch_fixtures_set_param_shape() -> None:
    # The fixture is what the hub answers; if it ever stops carrying `value`, this fake (and the
    # judge) must be revisited rather than pass on a shape the hub no longer gives.
    assert set(SET_PARAM_REPLY) == {"value", "before", "undo"}
    assert set(LIVE_INVOKE_REPLY) == set(SET_PARAM_REPLY)


def test_the_live_invoke_reply_PASSES(tmp_path: Path) -> None:
    # The exact reply of the live run that the old judge failed: scale 1 -> 1.75, landed, put back.
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def live(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_invoke" and not err:
            data = copy.deepcopy(LIVE_INVOKE_REPLY)
        return err, data

    result = asyncio.run(smoke.check_invoke(live, vam.ctx()))
    assert result["passed"] is True, result
    assert vam.scale == "1"


def test_an_invoke_reply_naming_another_value_FAILS(tmp_path: Path) -> None:
    # The write landed (storable_json sees it), but the reply says something else was set.
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def misreported(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_invoke" and not err:
            data = {**data, "value": "1.5"}
        return err, data

    assert asyncio.run(smoke.check_invoke(misreported, vam.ctx()))["passed"] is False


def test_an_invoke_reply_without_a_value_FAILS(tmp_path: Path) -> None:
    # The dispatch fixture's `bad:value` case: an undo block and nothing read back.
    vam = MetaVaM(tmp_path)
    real = vam.call
    no_value = {"undo": {"recorded": False, "note": "no before-value"}}

    async def blank(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        return err, (copy.deepcopy(no_value) if name == "vam_invoke" and not err else data)

    assert asyncio.run(smoke.check_invoke(blank, vam.ctx()))["passed"] is False


@pytest.mark.parametrize(
    ("reply", "value"),
    [
        (LIVE_INVOKE_REPLY, "1.75"),
        ({"value": 0.5, "undo": {"recorded": False}}, "0.5"),  # a bare bridge reply, hub-wrapped
        ({"value": True}, "true"),
        ({"before": "1", "undo": {}}, None),
        ({"result": "1.75"}, None),  # get_param's client wrapping is not a set_param reply
        (1.75, None),  # the pre-G-034 bare value: set_param never answers so since
        ("1.75", None),
        (None, None),
        ({"value": None}, None),
    ],
)
def test_the_set_param_reader_takes_value_from_the_object_only(reply: Any, value: Any) -> None:
    assert smoke._set_value(reply) == value


# --- trust_list -----------------------------------------------------------------------------------


def test_trust_list_matching_the_trust_file_PASSES(tmp_path: Path) -> None:
    assert run(smoke.check_trust_list, MetaVaM(tmp_path))["passed"] is True


def test_a_trust_list_missing_an_approval_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.trust_reply["approved"] = []
    assert run(smoke.check_trust_list, vam)["passed"] is False


def test_a_trust_list_with_a_wrong_fingerprint_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.trust_reply["approved"][0]["fingerprint"] = "0" * 16
    assert run(smoke.check_trust_list, vam)["passed"] is False


def test_no_trust_file_means_nothing_approved(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.trust_file.unlink()
    assert run(smoke.check_trust_list, vam)["passed"] is False  # the reply still lists one
    vam.trust_reply["approved"] = []
    assert run(smoke.check_trust_list, vam)["passed"] is True


def test_a_malformed_trust_file_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.trust_file.write_text("{not json", encoding="utf-8")
    vam.trust_reply["approved"] = []
    assert run(smoke.check_trust_list, vam)["passed"] is False


# --- process --------------------------------------------------------------------------------------


def test_process_status_agreeing_with_tasklist_PASSES(tmp_path: Path) -> None:
    assert run(smoke.check_process, MetaVaM(tmp_path))["passed"] is True


def test_process_status_missing_a_vam_tasklist_sees_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.os_pids = {3556, 4000}
    assert run(smoke.check_process, vam)["passed"] is False
    vam.process["untracked"] = [4000]
    assert run(smoke.check_process, vam)["passed"] is True


def test_process_status_running_when_tasklist_sees_none_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.os_pids = set()
    assert run(smoke.check_process, vam)["passed"] is False


def test_process_status_disagreeing_with_the_lease_record_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.process["vam"]["pid"] = 4000
    vam.os_pids = {4000}
    assert run(smoke.check_process, vam)["passed"] is False


def test_process_check_without_a_process_list_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.os_pids = None
    assert run(smoke.check_process, vam)["passed"] is False


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('"VaM.exe","3556","Console","1","9,000,000 K"\r\n', {3556}),
        (
            '"VaM.exe","3556","Console","1","9 K"\r\n"vam.exe","12","Console","1","9 K"\r\n',
            {3556, 12},
        ),
        ("INFO: No tasks are running which match the specified criteria.\r\n", set()),
        ('"VaMX.exe","5","Console","1","9 K"\r\n', set()),
    ],
)
def test_tasklist_output_is_read_by_image_name(text: str, want: set[int]) -> None:
    assert smoke._parse_tasklist(text) == want


# --- every meta tool is covered -------------------------------------------------------------------


def test_the_meta_family_is_no_longer_pending() -> None:
    assert "meta" not in set(smoke.PENDING.values())
    covered = {t for tools in smoke.COVERS.values() for t in tools}
    assert {
        "vam_lease",
        "vam_list_capabilities",
        "vam_list_tools",
        "vam_invoke",
        "vam_trust_list",
        "vam_process",
    } <= covered


# --- every check, against a tool that reports an error but answers plausibly ----------------------


@pytest.mark.parametrize(
    ("check", "tool"),
    [
        ("check_lease", "vam_lease"),
        ("check_list_capabilities", "vam_list_capabilities"),
        ("check_list_tools", "vam_list_tools"),
        ("check_invoke", "vam_invoke"),
        ("check_trust_list", "vam_trust_list"),
        ("check_process", "vam_process"),
    ],
)
def test_a_tool_reporting_an_error_FAILS_even_with_a_plausible_reply(
    tmp_path: Path, check: str, tool: str
) -> None:
    vam = MetaVaM(tmp_path)

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await vam.call(name, args)
        known = args.get("name") in (None, "vam_core_set_param", *SCHEMAS)
        return (True if name == tool and known else err), data

    assert asyncio.run(getattr(smoke, check)(erring, vam.ctx()))["passed"] is False


def test_a_lease_nobody_holds_FAILS(tmp_path: Path) -> None:
    # The run holds the lease while it checks; a status (and file) with no holder is wrong.
    vam = MetaVaM(tmp_path)
    vam.lease["holder"] = None
    vam.lease["you"] = None
    doc = json.loads(vam.lease_file.read_text(encoding="utf-8"))
    doc["holder"] = None
    vam.lease_file.write_text(json.dumps(doc), encoding="utf-8")
    assert run(smoke.check_lease, vam)["passed"] is False


def test_an_adapter_whose_tools_are_not_published_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.listed = {k: v for k, v in vam.listed.items() if not k.startswith("vam_adapter_")}
    assert run(smoke.check_list_capabilities, vam)["passed"] is False


def test_a_capability_of_an_unknown_kind_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.capabilities.append({"provider_id": "odd", "kind": "core", "tool_count": 0})
    assert run(smoke.check_list_capabilities, vam)["passed"] is False


def test_list_tools_without_the_protocol_listing_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    ctx = vam.ctx()
    del ctx["list_tools"]
    assert asyncio.run(smoke.check_list_tools(vam.call, ctx))["passed"] is False


def test_an_invoke_reply_that_is_not_the_tools_reply_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def garbled(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        return err, ({} if name == "vam_invoke" and not err else data)

    assert asyncio.run(smoke.check_invoke(garbled, vam.ctx()))["passed"] is False


def test_an_invoke_whose_put_back_did_not_take_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def stuck(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_set_param":
            return False, _set_param_reply(float(args["value"]), vam.scale)
        return await real(name, args)

    assert asyncio.run(smoke.check_invoke(stuck, vam.ctx()))["passed"] is False


def test_trust_list_without_a_trust_path_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    ctx = vam.ctx()
    del ctx["trust_path"]
    assert asyncio.run(smoke.check_trust_list(vam.call, ctx))["passed"] is False


def test_no_vam_running_at_all_FAILS(tmp_path: Path) -> None:
    # A smoke run talks to a running VaM: a consistent "nothing is running" is still a failure.
    vam = MetaVaM(tmp_path)
    vam.os_pids = set()
    vam.process = {
        "vam": {"pid": None, "launched_by": None},
        "recordedIsRunning": False,
        "vr": VR_CLOSED,
    }
    vam.process["untracked"] = []
    doc = json.loads(vam.lease_file.read_text(encoding="utf-8"))
    doc["vam"] = {"pid": None, "launched_by": None}
    vam.lease_file.write_text(json.dumps(doc), encoding="utf-8")
    assert run(smoke.check_process, vam)["passed"] is False


def test_a_vam_the_user_started_is_listed_as_untracked(tmp_path: Path) -> None:
    # vam_process did not launch it, so nothing is recorded; status must still see it.
    vam = MetaVaM(tmp_path)
    vam.os_pids = {777}
    vam.process = {
        "vam": {"pid": None, "launched_by": None},
        "recordedIsRunning": False,
        "vr": VR_CLOSED,
    }
    vam.process["untracked"] = [777]
    doc = json.loads(vam.lease_file.read_text(encoding="utf-8"))
    doc["vam"] = {"pid": None, "launched_by": None}
    vam.lease_file.write_text(json.dumps(doc), encoding="utf-8")
    assert run(smoke.check_process, vam)["passed"] is True
    vam.process["untracked"] = []
    assert run(smoke.check_process, vam)["passed"] is False


def test_a_status_naming_another_holder_than_the_caller_FAILS(tmp_path: Path) -> None:
    # The file says this session holds it, but the status reply names someone else.
    vam = MetaVaM(tmp_path)
    vam.lease["holder"] = {**vam.lease["holder"], "session": "claude:9"}
    assert run(smoke.check_lease, vam)["passed"] is False


def test_a_recorded_vam_reported_not_running_while_it_runs_FAILS(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.process["recordedIsRunning"] = False
    assert run(smoke.check_process, vam)["passed"] is False


# --- review findings (smoke-meta review, 2026-11-16) ---------------------------------------------


def test_list_tools_answering_with_the_whole_catalogue_FAILS(tmp_path: Path) -> None:
    # The first row happens to be the tool asked for, but a by-name lookup must return ONE entry.
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def everything(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_list_tools" and not err:
            data = [*data, {**data[0], "name": "vam_core_other"}]
        return err, data

    assert asyncio.run(smoke.check_list_tools(everything, vam.ctx()))["passed"] is False


@pytest.mark.parametrize("check", ["check_list_tools", "check_invoke"])
def test_an_unknown_name_refused_for_another_reason_FAILS(tmp_path: Path, check: str) -> None:
    # lease_held is an error too, but not the not-found refusal under test.
    vam = MetaVaM(tmp_path)
    real = vam.call

    async def busy(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name in ("vam_list_tools", "vam_invoke") and args.get("name") == smoke.UNKNOWN_TOOL:
            return True, "[lease_held; retriable] another session holds the lease"
        return await real(name, args)

    assert asyncio.run(getattr(smoke, check)(busy, vam.ctx()))["passed"] is False


def test_the_fixture_refusals_are_for_the_name_the_check_sends() -> None:
    assert smoke.UNKNOWN_TOOL in SHAPES["vam_list_tools#unknown"]
    assert smoke.UNKNOWN_TOOL in SHAPES["vam_invoke#unknown"]
    assert smoke.LIST_TOOLS_NOT_FOUND in SHAPES["vam_list_tools#unknown"]
    assert SHAPES["vam_invoke#unknown"].startswith(smoke.INVOKE_NOT_FOUND)


def test_capabilities_reread_when_the_adapter_registers_mid_check(tmp_path: Path) -> None:
    # The first listing predates the VPB adapter; the capabilities and the next listing include it.
    vam = MetaVaM(tmp_path)
    full = dict(vam.listed)
    vam.listed = {k: v for k, v in full.items() if not k.startswith("vam_adapter_")}
    real = vam.call

    async def registers(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        vam.listed = full
        return await real(name, args)

    result = asyncio.run(smoke.check_list_capabilities(registers, vam.ctx()))
    assert result["passed"] is True
    assert vam.listings >= 3  # it read again after seeing the change


def test_capabilities_FAIL_when_the_catalogue_keeps_changing(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    full = dict(vam.listed)
    bare = {k: v for k, v in full.items() if not k.startswith("vam_adapter_")}

    async def flapping() -> dict[str, Any]:
        vam.listings += 1
        return dict(full if vam.listings % 2 else bare)

    ctx = {**vam.ctx(), "list_tools": flapping}
    result = asyncio.run(smoke.check_list_capabilities(vam.call, ctx))
    assert result["passed"] is False
    assert result["after"] == {"catalogueKeptChanging": True}


def test_an_install_without_adapters_passes_but_says_it_proved_little(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.capabilities = []
    vam.listed = {k: v for k, v in vam.listed.items() if not k.startswith("vam_adapter_")}
    result = run(smoke.check_list_capabilities, vam)
    assert result["passed"] is True and result["after"]["vacuous"] is True
    (tmp_path / "b").mkdir()
    assert run(smoke.check_list_capabilities, MetaVaM(tmp_path / "b"))["after"]["vacuous"] is False


def test_no_approvals_anywhere_passes_but_says_it_proved_little(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.trust_file.unlink()
    vam.trust_reply["approved"] = []
    result = run(smoke.check_trust_list, vam)
    assert result["passed"] is True and result["after"]["vacuous"] is True
    (tmp_path / "b").mkdir()
    assert run(smoke.check_trust_list, MetaVaM(tmp_path / "b"))["after"]["vacuous"] is False


def test_the_lease_file_named_by_the_environment_is_the_one_compared(tmp_path: Path) -> None:
    # VAM_MCP_LEASE_FILE moves the lease file away from the VaM root; the hub reports that path.
    vam = MetaVaM(tmp_path)
    moved = tmp_path / "elsewhere" / "lease.json"
    moved.parent.mkdir()
    vam.lease_file.replace(moved)
    vam.lease["path"] = str(moved)
    ctx = {**vam.ctx(), "lease_path": str(moved)}
    assert asyncio.run(smoke.check_lease(vam.call, ctx))["passed"] is True
    assert asyncio.run(smoke.check_process(vam.call, ctx))["passed"] is True
    assert run(smoke.check_lease, vam)["passed"] is False  # the root default is not that file


def test_tasklist_output_that_could_not_be_decoded_reads_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # subprocess hands back stdout=None when its reader thread fails to decode (review M-7).
    class Done:
        stdout = None

    monkeypatch.setattr(smoke.subprocess, "run", lambda *a, **k: Done())
    assert smoke._os_vam_pids() is None


def test_tasklist_that_cannot_run_reads_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_a: Any, **_k: Any) -> Any:
        raise FileNotFoundError("tasklist")

    monkeypatch.setattr(smoke.subprocess, "run", missing)
    assert smoke._os_vam_pids() is None


def test_tasklist_is_decoded_as_the_oem_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Done:
        stdout = '"VaM.exe","42","Console","1","9 K"\r\n'

    def fake(*_a: Any, **kw: Any) -> Any:
        seen.update(kw)
        return Done()

    monkeypatch.setattr(smoke.subprocess, "run", fake)
    assert smoke._os_vam_pids() == {42}
    assert seen.get("encoding") == "oem" and seen.get("errors") == "replace"


def test_capabilities_that_are_not_a_list_FAIL(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    vam.capabilities = {"error": "not a listing"}
    vam.listed = {k: v for k, v in vam.listed.items() if not k.startswith("vam_adapter_")}
    assert run(smoke.check_list_capabilities, vam)["passed"] is False


def test_capabilities_reread_when_the_adapter_is_withdrawn_mid_check(tmp_path: Path) -> None:
    # Caps were read while VPB was registered; it is withdrawn before the second listing. Comparing
    # those caps with the later listing would be a false FAIL: the check must read again.
    vam = MetaVaM(tmp_path)
    bare = {k: v for k, v in vam.listed.items() if not k.startswith("vam_adapter_")}
    real = vam.call

    async def withdrawn(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        err, data = await real(name, args)
        if name == "vam_list_capabilities":
            vam.listed = bare
            vam.capabilities = []
        return err, data

    assert asyncio.run(smoke.check_list_capabilities(withdrawn, vam.ctx()))["passed"] is True


@pytest.mark.parametrize("vr", [None, "text", {}, {"hmd": "maybe"}])
def test_a_status_without_a_vr_verdict_FAILS(tmp_path: Path, vr: Any) -> None:
    # Perf request G: status always carries a vr block with one of the four hmd verdicts.
    vam = MetaVaM(tmp_path)
    assert run(smoke.check_process, vam)["passed"] is True
    if vr is None:
        del vam.process["vr"]
    else:
        vam.process["vr"] = vr
    assert run(smoke.check_process, vam)["passed"] is False


# --- app scope: the BepInEx sample's tools are listed ---------------------------------------------

_APP_LABEL = (
    "tools on BepInEx plugin App Tools Sample 0.1.0 (holomancer.vammcp.apptoolssample)'s storable"
)


def _with_app_sample(vam: MetaVaM, *, waiting: bool = True) -> None:
    plugins = vam.root / "BepInEx" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    (plugins / "AppToolsSample.dll").write_bytes(b"MZ")
    row = {
        "package": "",
        "script": "vamMcp",
        "label": _APP_LABEL,
        "version": "0.1.0",
        "fingerprint": "f" * 16,
    }
    if waiting:
        tools = [{"name": "bump"}, {"name": "echo"}]
        vam.trust_reply["waiting"].append({**row, "toolCount": 2, "tools": tools})
    else:
        vam.trust_reply["approved"].append({**row, "inUse": True})


def test_app_tools_check_without_the_sample_is_a_vacuous_pass(tmp_path: Path) -> None:
    got = run(smoke.check_app_tools, MetaVaM(tmp_path))
    assert got["passed"] is True and got["after"]["vacuous"] is True


def test_app_tools_check_finds_the_waiting_sample(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    _with_app_sample(vam)
    got = run(smoke.check_app_tools, vam)
    assert got["passed"] is True and got["after"]["vacuous"] is False


def test_app_tools_check_finds_the_approved_sample(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    _with_app_sample(vam, waiting=False)
    assert run(smoke.check_app_tools, vam)["passed"] is True


def test_app_tools_check_FAILS_when_the_sample_is_installed_but_not_listed(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    _with_app_sample(vam)
    vam.trust_reply["waiting"] = []
    assert run(smoke.check_app_tools, vam)["passed"] is False


def test_app_tools_check_FAILS_on_a_tool_error(tmp_path: Path) -> None:
    vam = MetaVaM(tmp_path)
    _with_app_sample(vam)

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        _err, data = await vam.call(name, args)
        return True, data

    assert asyncio.run(smoke.check_app_tools(erring, vam.ctx()))["passed"] is False
