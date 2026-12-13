"""One set of tools per plugin; the agent picks the copy with `instance` (spec section 10).

Owner, 2026-12-11: a client remembers a permission by the tool's NAME, so a name depends only on
which plugin it is (creator + package, or a BepInEx GUID), never on what else is loaded. Every copy
of a plugin shares its tools and its approval; `instance` says which copy a call is for.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.test_discovery import _manifest
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.discovery import diff_manifests
from vam_mcp.errors import D011Category
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport, plugin_result
from vam_mcp.transport import PluginManifestRegistered, VamResponse
from vam_mcp.trust import TrustStore

URL = "Acme.EchoTools.12:/Custom/Scripts/Acme/EchoTools/Echo.cslist"


def _row(atom: str = "Person", url: str | None = URL, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "atom": atom,
        "storable": "plugin#0_Echo",
        "scope": "atom",
        "manifest": _manifest(),
        "callable": "true",
    }
    if url is not None:
        row["url"] = url
    row.update(over)
    return row


def _app_row(guid: str = "holomancer.vammcp.apptoolssample", **over: Any) -> dict[str, Any]:
    row = _row(atom=guid, url=None, storable="vamMcp", scope="app")
    row["plugin"] = {"name": "App Tools Sample", "version": "1.0.0"}
    row.update(over)
    return row


def _registered(rows: list[dict[str, Any]]) -> list[PluginManifestRegistered]:
    return [e for e in diff_manifests(rows).events if isinstance(e, PluginManifestRegistered)]


# --- the id is the plugin's identity -------------------------------------------------------------


def test_every_copy_of_a_plugin_is_ONE_provider_named_from_creator_and_package() -> None:
    (event,) = _registered([_row("Person"), _row("Person#2")])
    assert event.provider_id == "acme-echotools-echo"


def test_the_id_does_not_depend_on_what_else_is_loaded() -> None:
    alone = _registered([_row("Person")])[0].provider_id
    with_copy = _registered([_row("Person"), _row("Person#2")])[0].provider_id
    copy_only = _registered([_row("Person#2")])[0].provider_id
    other_creator = _row("Person#3", url=URL.replace("Acme.", "Other."))
    with_other = {e.provider_id for e in _registered([_row("Person"), other_creator])}
    assert alone == with_copy == copy_only
    assert alone in with_other and len(with_other) == 2


def test_the_class_is_left_out_when_it_is_the_package_name() -> None:
    url = "Acme.EchoTools.12:/Custom/Scripts/Acme/EchoTools.cs"
    (event,) = _registered([_row(url=url, storable="plugin#0_EchoTools")])
    assert event.provider_id == "acme-echotools"


def test_a_bepinex_plugin_is_named_from_its_guid() -> None:
    (event,) = _registered([_app_row()])
    assert event.provider_id == "holomancer-vammcp-apptoolssample"


def test_a_long_or_reserved_id_takes_a_digest_of_the_identity_not_of_the_scene() -> None:
    (vpb,) = _registered([_app_row(guid="VPB")])
    assert vpb.provider_id.startswith("vpb-") and vpb.provider_id != "vpb"
    long_guid = "a.very.long.bepinex.guid.that.goes.on.and.on"
    first = _registered([_app_row(guid=long_guid)])[0].provider_id
    again = _registered([_row("Person"), _app_row(guid=long_guid)])
    assert len(first) <= 41 and first in {e.provider_id for e in again}


def test_an_unidentified_plugin_stays_one_provider_per_slot() -> None:
    events = _registered([_row("Person", url=None), _row("Person#2", url=None)])
    assert len(events) == 2 and events[0].provider_id != events[1].provider_id
    alone = _registered([_row("Person", url=None)])[0].provider_id
    assert alone in {e.provider_id for e in events}


def test_a_copy_coming_or_going_never_withdraws_or_renames_the_plugin() -> None:
    from vam_mcp.transport import ProviderUnregistered

    both = diff_manifests([_row("Person"), _row("Person#2")])
    one = diff_manifests([_row("Person")], both.providers)
    assert set(one.providers) == set(both.providers)
    assert not [e for e in one.events if isinstance(e, ProviderUnregistered)]
    (provider,) = one.providers.values()
    assert [h.instance for h in provider.hosts] == ["Person"]


# --- instance ------------------------------------------------------------------------------------


def _schema(event: PluginManifestRegistered) -> dict[str, Any]:
    return dict(event.declarations[0].input_schema)


def test_a_scene_plugins_tools_take_an_optional_instance() -> None:
    (event,) = _registered([_row()])
    schema = _schema(event)
    assert schema["properties"]["instance"]["type"] == "string"
    assert "instance" not in schema.get("required", [])
    assert "text" in schema["properties"]  # the plugin's own arguments are kept


def test_a_bepinex_plugins_tools_have_no_instance() -> None:
    (event,) = _registered([_app_row()])
    assert "instance" not in _schema(event).get("properties", {})


def test_a_plugin_that_declares_its_own_instance_is_skipped_with_a_reason() -> None:
    doc = json.loads(_manifest())
    doc["tools"][0]["inputSchema"]["properties"]["instance"] = {"type": "string"}
    result = diff_manifests([_row(manifest=json.dumps(doc))])
    assert result.events == []
    ((_pid, reason),) = result.skipped
    assert "instance" in reason


def test_a_copy_at_another_version_with_other_tools_is_left_out_and_named() -> None:
    doc = json.loads(_manifest())
    doc["tools"].append(dict(doc["tools"][0], name="echo_lower"))
    newer = _row("Person#2", url=URL.replace(".12:", ".13:"), manifest=json.dumps(doc))
    result = diff_manifests([_row("Person"), newer])
    (event,) = [e for e in result.events if isinstance(e, PluginManifestRegistered)]
    assert {d.local_name for d in event.declarations} == {"echo_upper", "echo_lower"}
    (provider,) = result.providers.values()
    assert [h.instance for h in provider.hosts] == ["Person#2"]
    ((_pid, reason),) = result.skipped
    assert "Person" in reason and "12" in reason


def test_copies_with_the_same_tools_at_two_versions_are_both_kept() -> None:
    result = diff_manifests([_row("Person"), _row("Person#2", url=URL.replace(".12:", ".13:"))])
    (provider,) = result.providers.values()
    assert sorted(h.instance for h in provider.hosts) == ["Person", "Person#2"]
    assert result.skipped == []


@pytest.mark.parametrize("ref", ["latest", "min3"])
def test_a_latest_or_min_reference_outranks_a_numbered_copy(ref: str) -> None:
    # VaM loads the NEWEST installed version for `.latest` and `.minN`, so that copy is never older
    # than a pinned `.12` one; it must define the tools (final review minor).
    doc = json.loads(_manifest())
    doc["tools"].append(dict(doc["tools"][0], name="echo_lower"))
    newest = _row("Person#2", url=URL.replace(".12:", f".{ref}:"), manifest=json.dumps(doc))
    result = diff_manifests([_row("Person"), newest])
    (event,) = [e for e in result.events if isinstance(e, PluginManifestRegistered)]
    assert {d.local_name for d in event.declarations} == {"echo_upper", "echo_lower"}
    (provider,) = result.providers.values()
    assert [h.instance for h in provider.hosts] == ["Person#2"]


def test_every_copy_gets_its_own_instance_name_even_when_labels_meet() -> None:
    # An atom named `session` meets the session copy; a uid containing `/` meets the slot-suffixed
    # name of a plugin loaded twice on one atom. Each copy must stay addressable (final review).
    rows = [
        _row("session"),
        _row("", scope="session"),
        _row("Person"),
        _row("Person", storable="plugin#1_Echo"),
        _row("Person/plugin#0_Echo"),
    ]
    (provider,) = diff_manifests(rows).providers.values()
    names = [h.instance for h in provider.hosts]
    assert len(set(names)) == len(rows) == len(provider.routes)


def test_a_copys_plain_name_stays_with_it_when_another_copy_is_added() -> None:
    # Review of the minors fix: atom `Person/plugin#0_Echo` is named that. When `Person` loads a
    # second copy, Person's first copy takes the same slot name; the name must not move to it.
    before = [_row("Person"), _row("Person/plugin#0_Echo")]
    after = [*before, _row("Person", storable="plugin#1_Echo")]

    def named(rows: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        (provider,) = diff_manifests(rows).providers.values()
        return {h.instance: (h.atom, h.storable) for h in provider.hosts}

    held = "Person/plugin#0_Echo"
    assert named(before)[held] == named(after)[held]


# --- routing a call to the copy it names ---------------------------------------------------------


async def _call(rows: list[dict[str, Any]], arguments: dict[str, Any]) -> tuple[Any, list[Any]]:
    disc = diff_manifests(rows)
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    reg.open_relay()
    for ev in disc.events:
        reg.apply_event(ev)
    (provider,) = disc.providers.values()
    seen: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        seen.append(args)
        return plugin_result(args, {"status": "ok", "content": "HI"})

    transport = MockVamTransport()
    transport.on_call("plugin-call", handler)
    trust = TrustStore()
    trust.opt_in(provider.subject, "h1")
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=transport,
        queue=queue,
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=reg,
        trust=trust,
        provider_content_hash=lambda _p: "h1",
        plugin_routes={provider.provider_id: provider.routes},
    )
    try:
        tool = next(t.name for t in reg.list_tools() if t.provider_id == provider.provider_id)
        res = await disp.invoke("p", "c", tool, arguments)
    finally:
        await queue.aclose()
    return res, seen


async def test_one_copy_needs_no_instance() -> None:
    res, seen = await _call([_row("Person")], {"text": "hi"})
    assert res.ok, res.error
    assert seen[0]["atom"] == "Person"


async def test_the_named_instance_is_the_copy_called_and_the_plugin_never_sees_it() -> None:
    res, seen = await _call(
        [_row("Person"), _row("Person#2")], {"text": "hi", "instance": "Person#2"}
    )
    assert res.ok, res.error
    assert seen[0]["atom"] == "Person#2"
    assert "instance" not in json.loads(seen[0]["arguments"])


async def test_several_copies_and_no_instance_is_refused_with_the_copies_listed() -> None:
    res, seen = await _call([_row("Person"), _row("Person#2")], {"text": "hi"})
    assert not res.ok and res.category == D011Category.BAD_REQUEST.value
    assert "Person" in str(res.error) and "Person#2" in str(res.error) and seen == []


async def test_a_copy_left_out_for_other_tools_is_never_called() -> None:
    # Final review minor: the copy whose tools differ is not a host, so naming it is refused and
    # nothing reaches it, even though it is loaded.
    doc = json.loads(_manifest())
    doc["tools"].append(dict(doc["tools"][0], name="echo_lower"))
    newer = _row("Person#2", url=URL.replace(".12:", ".13:"), manifest=json.dumps(doc))
    res, seen = await _call([_row("Person"), newer], {"text": "hi", "instance": "Person"})
    assert not res.ok and res.category == D011Category.BAD_REQUEST.value
    assert "Person#2" in str(res.error) and seen == []


@pytest.mark.parametrize("instance", ["Person#9", ""])
async def test_an_unknown_instance_is_refused_with_the_copies_listed(instance: str) -> None:
    res, seen = await _call(
        [_row("Person"), _row("Person#2")], {"text": "hi", "instance": instance}
    )
    assert not res.ok and res.category == D011Category.BAD_REQUEST.value
    assert "Person#2" in str(res.error) and seen == []
