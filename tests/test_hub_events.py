"""P2-17 / P2-12: a wire event must update the registry AND the trust store together."""

from __future__ import annotations

import pytest

from vam_mcp.hub_events import apply_hub_event
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import (
    PluginManifestRegistered,
    ProviderStalled,
    ProviderUnregistered,
    VamDisconnected,
)
from vam_mcp.trust import TrustError, TrustStore


def _decl(local: str = "go") -> ToolDeclaration:
    return ToolDeclaration(
        local_name=local,
        title="t",
        description="d",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.READ,
    )


def _opened() -> ProviderRegistry:
    reg = ProviderRegistry()
    reg.register("core", ProviderKind.CORE, [_decl("ping")])
    reg.open_relay()
    return reg


def test_a_withdrawal_KEEPS_the_trust_grant() -> None:
    # Phase 5 E-2 (audit 06 C2.2), reversing P2-17. A scene change is a withdrawal on the next
    # sweep, so purging here erased the user's opt-in on most scene changes. P2-17's worry was a
    # stale grant authorizing a REUSED id; the grant now names the package script and binds its
    # declared tools, so a different plugin cannot inherit it by landing on the same id.
    # An IDENTIFIED provider (a package script); an unidentified one still purges -- see
    # tests/test_plugin_trust.py::test_a_withdrawn_UNIDENTIFIED_provider_still_loses_its_grant.
    subject = "Acme.Pack:Custom/Scripts/Acme/Go.cs#Go"
    reg, trust = _opened(), TrustStore()
    registered = PluginManifestRegistered("acme", (_decl(),), subject=subject, version="3")
    apply_hub_event(registered, reg, trust)
    trust.opt_in(subject, "h1")

    apply_hub_event(ProviderUnregistered("acme"), reg, trust)
    assert reg.get_tool("vam_plugin_acme_go") is None  # its tools go
    assert trust.is_opted_in(subject, "h1")  # the human's decision stays


def test_a_stall_also_revokes_the_opt_in() -> None:
    # Stricter on purpose: the plugin froze the user's game, so coming back must need a fresh
    # human decision rather than resuming by itself on the next discovery sweep.
    reg, trust = _opened(), TrustStore()
    apply_hub_event(PluginManifestRegistered("acme", (_decl(),)), reg, trust)
    trust.opt_in("acme", "h1")
    apply_hub_event(ProviderStalled("acme", host="h", elapsed_ms=12000), reg, trust)
    assert not trust.is_opted_in("acme", "h1")
    assert reg.get_tool("vam_plugin_acme_go") is None


def test_a_real_wire_stall_derives_its_provider_and_withdraws() -> None:
    """The shape the wire ACTUALLY delivers -- built by translate_event, not by hand.

    The earlier stall tests constructed ProviderStalled with a provider_id already filled in, which
    the real payload never carries: the in-VaM side reports only the HOST. They passed while the
    production path no-opped, and three separate reviewers caught it. This drives the genuine
    payload end to end.
    """
    from vam_mcp.discovery import derive_provider_id
    from vam_mcp.dispatch import translate_event
    from vam_mcp.wire import Frame, FrameType

    pid = derive_provider_id("Girl", "plugin#2_X", "atom")
    reg, trust = _opened(), TrustStore()
    apply_hub_event(PluginManifestRegistered(pid, (_decl(),)), reg, trust)
    trust.opt_in(pid, "h1")

    event = translate_event(
        Frame(
            type=FrameType.EVENT,
            id=None,
            payload={
                "event": "plugin_stall",
                "host": "4:atom|4:Girl|plugin#2_X",
                "scope": "atom",
                "atom": "Girl",
                "storable": "plugin#2_X",
                "elapsedMs": "14968",
            },
        )
    )
    assert isinstance(event, ProviderStalled)
    assert event.provider_id == pid  # derived hub-side, never supplied by the plugin

    apply_hub_event(event, reg, trust)
    assert reg.get_tool(f"vam_plugin_{pid}_go") is None
    assert not trust.is_opted_in(pid, "h1")


def test_an_unresolvable_stall_is_logged_not_silently_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Without a host match nothing can be withdrawn -- but a stall we cannot attribute is exactly
    # when a human most needs telling, so it must be loud rather than a silent no-op.
    reg, trust = _opened(), TrustStore()
    apply_hub_event(PluginManifestRegistered("acme", (_decl(),)), reg, trust)
    trust.opt_in("acme", "h1")
    with caplog.at_level("ERROR"):
        apply_hub_event(ProviderStalled("", host="unknown-host", elapsed_ms=1), reg, trust)
    assert "could not be mapped" in caplog.text
    assert trust.is_opted_in("acme", "h1")  # untouched: we never guess which provider stalled


def test_the_host_key_matches_the_c_sharp_format_exactly() -> None:
    # If these two drift, a stall silently fails to resolve and the withdrawal becomes a no-op.
    # The C# builds: scope.Length + ":" + scope + "|" + atom.Length + ":" + atom + "|" + storable
    from vam_mcp.discovery import host_key

    assert host_key("atom", "Girl", "plugin#2_X") == "4:atom|4:Girl|plugin#2_X"
    assert host_key("session", "", "plugin#16_Y") == "7:session|0:|plugin#16_Y"


async def test_pump_events_purges_trust_not_just_the_registry() -> None:
    """P2-17's real wiring. The helper existed and nothing production called it."""
    from vam_mcp.hub import pump_events
    from vam_mcp.testing import MockVamTransport

    reg, trust = _opened(), TrustStore()
    apply_hub_event(PluginManifestRegistered("acme", (_decl(),)), reg, trust)
    trust.opt_in("acme", "h1")

    transport = MockVamTransport()
    # A STALL purges (Phase 5 E-2 kept that; a plain withdrawal no longer does).
    transport.emit(ProviderStalled("acme", host="h", elapsed_ms=12000))
    transport.disconnect()  # ends the stream so pump_events returns
    await pump_events(transport, reg, trust)

    assert reg.get_tool("vam_plugin_acme_go") is None
    assert not trust.is_opted_in("acme", "h1")


def test_a_disconnect_does_not_purge_grants() -> None:
    # The link dropping says nothing about the user's decision; re-prompting on every reconnect
    # would train them to click through the prompt, defeating its purpose.
    reg, trust = _opened(), TrustStore()
    apply_hub_event(PluginManifestRegistered("acme", (_decl(),)), reg, trust)
    trust.opt_in("acme", "h1")
    apply_hub_event(VamDisconnected("socket closed"), reg, trust)
    assert trust.is_opted_in("acme", "h1")


def test_an_injection_flagged_provider_cannot_be_opted_in_silently() -> None:
    # P2-12: the flag used to be computed and discarded. It now FAILS CLOSED -- a warning that
    # nobody has to answer is indistinguishable from no warning at all.
    trust = TrustStore()
    trust.note_quarantined("acme", ["sneaky"])
    with pytest.raises(TrustError, match="injection flag"):
        trust.opt_in("acme", "h1")
    assert not trust.is_opted_in("acme", "h1")

    trust.opt_in("acme", "h1", acknowledge_quarantined=True)  # deliberate human act
    assert trust.is_opted_in("acme", "h1")


def test_an_unflagged_provider_opts_in_normally() -> None:
    trust = TrustStore()
    trust.note_quarantined("acme", [])  # no flags -> no acknowledgement required
    trust.opt_in("acme", "h1")
    assert trust.is_opted_in("acme", "h1")
    assert trust.quarantined_tools("acme") == ()


def test_the_sweep_registers_and_withdraws_a_provider() -> None:
    # Pre-release cleanup A (D3): with the bridge's provider_* events gone, the plugin sweep is the
    # one way a provider registers and withdraws.
    import json

    from vam_mcp.discovery import diff_manifests

    manifest = json.dumps(
        {
            "vam_mcp_manifest": True,
            "tools": [{"name": "go", "description": "d", "permissionClass": "read"}],
        }
    )
    row = {"atom": "Girl", "storable": "plugin#2_X", "manifest": manifest, "callable": "true"}
    reg, trust = _opened(), TrustStore()
    first = diff_manifests([row])
    for event in first.events:
        apply_hub_event(event, reg, trust)
    (pid,) = first.providers
    assert reg.get_tool(f"vam_plugin_{pid}_go") is not None
    second = diff_manifests([], previous=first.providers)
    for event in second.events:
        apply_hub_event(event, reg, trust)
    assert reg.get_tool(f"vam_plugin_{pid}_go") is None


def test_app_stall_event_withdraws_the_app_provider() -> None:
    # A BepInEx plugin's host carries its GUID in `atom` (app-scope spec 6.2), so a stall on it
    # must resolve to the SAME provider discovery registered, or the withdrawal is a no-op. The
    # wire cannot know the readable id (owner, 2026-12-11); the hub joins on the host.
    from tests.test_discovery import _manifest
    from vam_mcp.discovery import diff_manifests, host_key
    from vam_mcp.dispatch import translate_event
    from vam_mcp.wire import Frame, FrameType

    guid = "holomancer.vammcp.apptoolssample"
    row = {
        "atom": guid,
        "storable": "vamMcp",
        "scope": "app",
        "manifest": _manifest(),
        "callable": "true",
        "plugin": {"name": "App Tools Sample", "version": "1.0.0"},
    }
    (prov,) = diff_manifests([row]).providers.values()
    event = translate_event(
        Frame(
            type=FrameType.EVENT,
            id=None,
            payload={
                "event": "plugin_stall",
                "host": host_key("app", guid, "vamMcp"),
                "scope": "app",
                "atom": guid,
                "storable": "vamMcp",
                "elapsedMs": "9000",
            },
        )
    )
    assert isinstance(event, ProviderStalled)
    registry = _opened()
    disc = diff_manifests([row])
    for ev in disc.events:
        registry.apply_event(ev)
    assert registry.provider_kind(prov.provider_id) is not None
    apply_hub_event(event, registry, TrustStore())
    assert registry.provider_kind(prov.provider_id) is None
