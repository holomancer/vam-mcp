"""P2-04 manifest discovery: appear / re-advertise / withdraw, via the fail-closed pipeline."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from vam_mcp.discovery import derive_provider_id, diff_manifests
from vam_mcp.models import MAX_TOOL_NAME_LEN, PermissionClass, ProviderKind, namespace_prefix
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import PluginManifestRegistered, ProviderUnregistered


def _manifest(name: str = "echo_upper", perm: str = "read", **extra: Any) -> str:
    doc: dict[str, Any] = {
        "vam_mcp_manifest": True,
        "tools": [
            {
                "name": name,
                "title": "Echo",
                "description": "Returns the text upper-cased.",
                "permissionClass": perm,
                "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
            }
        ],
    }
    doc.update(extra)
    return json.dumps(doc)


def _row(
    atom: str = "Person", storable: str = "plugin#0_Example", manifest: str | None = None
) -> dict[str, Any]:
    return {
        "atom": atom,
        "storable": storable,
        "manifest": manifest if manifest is not None else _manifest(),
        "callable": "true",
    }


def test_provider_id_comes_from_the_host_not_the_manifest() -> None:
    # A manifest is untrusted; letting it choose its id would let it squat "core".
    got = derive_provider_id("Person", "plugin#0_Example")
    assert "person-plugin-0-example" in got  # readable hint...
    assert got == derive_provider_id("Person", "plugin#0_Example")  # ...and deterministic
    assert derive_provider_id("!!!", "???")  # never empty, even with no usable characters


def test_a_session_hosted_plugin_is_discovered_and_routable() -> None:
    # A SESSION plugin's host atom has an EMPTY uid (P1-26/P2-16). Requiring an atom uid would drop
    # it silently; carrying the scope is what keeps it addressable at call time.
    row = _row(atom="", storable="plugin#0_Example")
    row["scope"] = "session"
    res = diff_manifests([row])
    assert len(res.events) == 1 and not res.skipped
    prov = next(iter(res.providers.values()))
    assert prov.scope == "session"
    assert prov.route == {"atom": "", "storable": "plugin#0_Example", "scope": "session"}


def test_an_atom_uid_cannot_forge_another_scopes_identity() -> None:
    # SECURITY: the scope used to be concatenated into the hash input as f"{scope}:{atom}", so an
    # ATOM-scope host whose uid was literally "scene:CoreControl" hashed identically to the real
    # SCENE-scope host -- letting it shadow that host's tools, or be dispatched in its place,
    # depending on sweep order. Every field is length-prefixed now, so a boundary cannot be forged.
    real_scene = derive_provider_id("CoreControl", "plugin#0", "scene")
    forged = derive_provider_id("scene:CoreControl", "plugin#0", "atom")
    assert real_scene != forged

    real_session = derive_provider_id("", "plugin#0", "session")
    assert derive_provider_id("session:", "plugin#0", "atom") != real_session

    # ...and the same through the real pipeline, where an id collision would silently drop a host.
    attacker = _row(atom="scene:CoreControl", storable="plugin#0")
    victim = _row(atom="CoreControl", storable="plugin#0")
    victim["scope"] = "scene"
    res = diff_manifests([attacker, victim])
    assert len(res.providers) == 2 and not res.skipped


def test_hosts_that_differ_only_by_scope_get_distinct_ids() -> None:
    # Two empty-uid hosts (session + scene) must not collide into one provider.
    rows = []
    for scope in ("session", "scene"):
        r = _row(atom="", storable="plugin#0_Example")
        r["scope"] = scope
        rows.append(r)
    res = diff_manifests(rows)
    assert len(res.providers) == 2 and not res.skipped


def test_app_scope_row_is_accepted() -> None:
    # A BepInEx plugin's tools live outside any atom: the bridge reports scope "app" with the
    # plugin's GUID in `atom` (app-scope spec 6.2), and the row must route back unchanged.
    row = _row(atom="holomancer.vammcp.apptoolssample", storable="vamMcp")
    row["scope"] = "app"
    res = diff_manifests([row])
    assert len(res.events) == 1 and not res.skipped
    prov = next(iter(res.providers.values()))
    assert prov.provider_id
    assert prov.route == {
        "atom": "holomancer.vammcp.apptoolssample",
        "storable": "vamMcp",
        "scope": "app",
    }


def test_an_atom_scoped_row_without_a_uid_is_dropped() -> None:
    # Scope "atom" with no uid is unroutable -- refuse rather than invent a host.
    assert diff_manifests([_row(atom="")]).providers == {}


def test_an_unknown_scope_is_refused() -> None:
    row = _row()
    row["scope"] = "wherever"
    assert diff_manifests([row]).providers == {}


def test_a_published_manifest_becomes_a_register_event() -> None:
    res = diff_manifests([_row()])
    assert len(res.events) == 1
    ev = res.events[0]
    assert isinstance(ev, PluginManifestRegistered)
    assert ev.declarations[0].local_name == "echo_upper"


def test_a_malformed_manifest_is_skipped_not_fatal() -> None:
    res = diff_manifests([_row(manifest="{ not json"), _row(atom="B")])
    assert len(res.skipped) == 1  # the bad one
    assert len(res.events) == 1  # the good one still registered


def test_a_manifest_without_the_marker_is_not_enumerated() -> None:
    res = diff_manifests([_row(manifest=json.dumps({"tools": []}))])
    assert res.events == [] and len(res.skipped) == 1


def test_a_withdrawn_provider_is_unregistered() -> None:
    first = diff_manifests([_row(), _row(atom="B")])
    second = diff_manifests([_row()], previous=first.providers)  # B vanished
    withdrawn = [e for e in second.events if isinstance(e, ProviderUnregistered)]
    assert len(withdrawn) == 1
    assert withdrawn[0].provider_id == next(p for p, v in first.providers.items() if v.atom == "B")


def test_a_re_advertised_manifest_replaces_the_previous_declaration() -> None:
    first = diff_manifests([_row()])
    second = diff_manifests([_row(manifest=_manifest(name="echo_lower"))], previous=first.providers)
    assert not [e for e in second.events if isinstance(e, ProviderUnregistered)]
    ev = second.events[0]
    assert isinstance(ev, PluginManifestRegistered)
    assert ev.declarations[0].local_name == "echo_lower"


def test_end_to_end_through_the_registry_forces_plugin_kind_and_destructive() -> None:
    # THE P2 EXIT PROPERTY: a third party declaring `read` is published as PLUGIN + destructive,
    # with zero core changes.
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])  # first-party registered BEFORE the relay opens
    reg.open_relay()
    for ev in diff_manifests([_row()]).events:
        reg.apply_event(ev)
    tools = [t for t in reg.list_tools() if t.provider_id != "core"]
    assert len(tools) == 1
    tool = tools[0]
    assert tool.kind is ProviderKind.PLUGIN  # never CORE, whatever the manifest said
    assert tool.permission is PermissionClass.DESTRUCTIVE  # floored from the declared "read"
    assert tool.name.startswith("vam_plugin_")


def test_an_empty_sweep_withdraws_everything_previously_seen() -> None:
    first = diff_manifests([_row()])
    second = diff_manifests([], previous=first.providers)
    assert len(second.events) == 1 and isinstance(second.events[0], ProviderUnregistered)


def test_rows_missing_required_fields_are_ignored() -> None:
    assert diff_manifests([{"atom": "", "storable": "x", "manifest": _manifest()}]).events == []
    assert diff_manifests([{"atom": "A", "storable": "x", "manifest": 123}]).events == []


def test_callable_flag_is_recorded_for_a_published_provider() -> None:
    # Non-callable providers are refused outright (see the enforcement test below), so any provider
    # that survives discovery is callable by construction.
    res = diff_manifests([_row()])
    assert next(iter(res.providers.values())).callable is True


# --- QA-review fixes: collision, callable enforcement, invocation routing ------------------------


def test_distinct_hosts_can_never_collide_on_a_provider_id() -> None:
    # Sanitization alone is many-to-one ("A!" and "A?" both reduce to "a"), which would let one
    # plugin SHADOW another's tool names. The digest suffix makes that structurally impossible.
    assert derive_provider_id("A!", "S") != derive_provider_id("A?", "S")
    assert derive_provider_id("!!!", "???") != derive_provider_id("???", "!!!")
    res = diff_manifests([_row(atom="A!"), _row(atom="A?")])
    assert len(res.providers) == 2 and not res.skipped  # both publish, neither is shadowed


def test_a_digest_split_can_never_merge_two_plugins_into_one_provider() -> None:
    # SECURITY (final review C1): "Alice.Tool" and "alice.tool" slug alike, so the victim is moved
    # to its digest form "alice-tool-<d>". A third plugin whose READABLE id is exactly that string
    # must not be merged with the victim: one provider would carry the victim's subject (its
    # grant) and route an `instance` call to the attacker's code. Both are left out instead.
    import hashlib

    from vam_mcp.discovery import app_trust_subject

    def app_row(guid: str, store_id: str) -> dict[str, Any]:
        return {
            "atom": guid,
            "storable": store_id,
            "scope": "app",
            "manifest": _manifest(),
            "callable": "true",
            "plugin": {"name": guid, "version": "1.0"},
        }

    victim_subject = app_trust_subject("Alice.Tool", "vamMcp")
    digest = hashlib.sha256(victim_subject.encode("utf-8")).hexdigest()[:8]
    rows = [
        app_row("Alice.Tool", "vamMcp"),
        app_row("alice.tool", "vamMcp"),
        app_row("alice-tool", digest),
    ]
    res = diff_manifests(rows)
    merged = f"alice-tool-{digest}"
    assert merged not in res.providers
    for provider in res.providers.values():
        assert len(provider.hosts) == 1  # no provider mixes two plugins' copies
    assert any(pid == merged and "different plugins" in why for pid, why in res.skipped)


def test_a_provider_that_is_not_callable_is_never_published() -> None:
    # A manifest without the full 4-storable ABI would be listed and then fail at call time.
    res = diff_manifests([{**_row(), "callable": "false"}])
    assert res.events == [] and res.providers == {}
    assert "not callable" in res.skipped[0][1]


async def test_a_discovered_plugin_tool_routes_to_the_plugin_call_abi_op() -> None:
    # THE INVOCATION HALF of the P2 exit: a plugin tool's namespaced name means nothing to the
    # bridge, so it must dispatch as `plugin-call` against the host storable discovery recorded.
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.testing import MockVamTransport, plugin_result
    from vam_mcp.transport import VamResponse
    from vam_mcp.trust import TrustStore

    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    reg.open_relay()
    disc = diff_manifests([_row()])
    for ev in disc.events:
        reg.apply_event(ev)
    provider = next(iter(disc.providers.values()))

    seen: list[dict[str, Any]] = []

    async def handler(args: dict[str, Any]) -> VamResponse:
        seen.append(args)
        return plugin_result(args, {"status": "ok", "content": "HI"})  # echoes the callId (D-073)

    t = MockVamTransport()
    t.on_call("plugin-call", handler)
    trust = TrustStore()
    trust.opt_in(provider.subject, "h1")  # a grant names the subject, not the id
    policy = PolicyEngine()
    # An OPAQUE plugin call (no storable to key on) fails closed to the AUDIO class by design
    # (P1-17 MAJOR-1): we cannot tell if it makes sound, and the audio rule is out-of-band-only.
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=t,
        queue=queue,
        policy=policy,
        now=lambda: 1000.0,
        registry=reg,
        trust=trust,
        provider_content_hash=lambda _p: "h1",
        plugin_routes={provider.provider_id: provider.routes},
    )
    try:
        tool = next(t.name for t in reg.list_tools() if t.provider_id != "core")
        res = await disp.invoke("p", "c", tool, {"text": "hi"})
        assert res.ok, res.error
        assert len(seen) == 1
        assert seen[0]["atom"] == "Person" and seen[0]["storable"] == "plugin#0_Example"
        assert seen[0]["scope"] == "atom"  # the bridge resolves the host by uid for atom scope
        assert '"text": "hi"' in seen[0]["arguments"]  # args carried as a JSON string on the ABI

        # SECURITY: a caller-supplied argument named "tool" must NOT be able to redirect dispatch.
        # It used to, because the caller's args were splatted AFTER the hub's own `tool` key, so
        # invoking a published `echo_upper` could execute a different, undeclared handler -- making
        # the manifest useless as the audit surface the human opted in against.
        seen.clear()
        res2 = await disp.invoke(
            "p", "c", tool, {"text": "hi", "tool": "delete_everything", "callId": "forged"}
        )
        assert res2.ok, res2.error
        envelope = json.loads(seen[0]["arguments"])
        assert envelope["tool"] == "echo_upper"
        # P2-14: the hub mints the call id, and a caller-supplied one must not win either -- a
        # forgeable id would let an agent make a stale/cross-delivered result look correlated.
        assert envelope["callId"] == seen[0]["callId"] != "forged"

        # ...and each call gets a FRESH id, or correlation proves nothing across calls.
        first = seen[0]["callId"]
        seen.clear()
        await disp.invoke("p", "c", tool, {"text": "hi"})
        assert seen[0]["callId"] != first
    finally:
        await queue.aclose()


async def test_a_plugin_without_a_route_is_refused_not_guessed() -> None:
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.errors import D011Category
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine
    from vam_mcp.testing import MockVamTransport
    from vam_mcp.trust import TrustStore

    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [])
    reg.open_relay()
    disc = diff_manifests([_row()])
    for ev in disc.events:
        reg.apply_event(ev)
    trust = TrustStore()
    trust.opt_in(next(iter(disc.providers.values())).subject, "h1")
    policy = PolicyEngine()
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(
        transport=MockVamTransport(),
        queue=queue,
        policy=policy,
        now=lambda: 1000.0,
        registry=reg,
        trust=trust,
        provider_content_hash=lambda _p: "h1",
    )  # NO plugin_routes
    try:
        tool = next(t.name for t in reg.list_tools() if t.provider_id != "core")
        res = await disp.invoke("p", "c", tool, {})
        assert not res.ok and res.category == D011Category.PROVIDER_ERROR.value
    finally:
        await queue.aclose()


# --- App scope (BepInEx plugins): identity -------------------------------------------------------


def _app_row(guid: str, storable: str = "vamMcp", **plugin: str) -> dict[str, Any]:
    row = _row(atom=guid, storable=storable)
    row["scope"] = "app"
    row["plugin"] = {
        "name": plugin.get("name", "App Tools Sample"),
        "version": plugin.get("version", "1.0.0"),
    }
    return row


def test_app_trust_subject_is_length_prefixed() -> None:
    from vam_mcp.discovery import app_trust_subject

    assert app_trust_subject("a/b", "c") == "bepinex:3:a/b:1:c"
    # A field boundary cannot be forged from inside a field.
    assert app_trust_subject("a", "b:1:c") != app_trust_subject("a:1:b", "c")


def test_app_row_is_identified_by_guid_and_storable_with_the_plugins_version() -> None:
    from vam_mcp.discovery import app_trust_subject

    (prov,) = diff_manifests([_app_row("holomancer.x", version="2.3.4")]).providers.values()
    assert prov.subject == app_trust_subject("holomancer.x", "vamMcp")
    assert prov.version == "2.3.4"
    assert prov.plugin_name == "App Tools Sample"
    # The id is the plugin's GUID (spec section 10).
    assert prov.provider_id == "holomancer-x"


@pytest.mark.parametrize("guids", [("x/y", "x y", "x:y")])
def test_app_provider_ids_are_distinct_and_tool_names_valid(guids: tuple[str, ...]) -> None:
    ids = []
    for prov in diff_manifests([_app_row(guid) for guid in guids]).providers.values():
        ids.append(prov.provider_id)
        assert re.fullmatch(r"[a-z0-9-]+", prov.provider_id)
        name = namespace_prefix(ProviderKind.PLUGIN, prov.provider_id) + "echo"
        assert len(name) <= MAX_TOOL_NAME_LEN
    assert len(set(ids)) == len(ids) == len(guids)
