# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Phase 5 E-2 step 1 (audit 06 C2.1): a provider is identified by WHAT it is, not WHERE it sits.

The id used to come from the host slot -- `plugin#N_Class` on an atom -- so re-ordering a scene's
plugins, or loading the same plugin on another atom or in another scene, made it a NEW provider,
and the human's opt-in was gone. Now the bridge reports the plugin's url (VaM's own
`pluginURLJSON`, never manifest text) and the hub derives:
- a provider id (namespaces tool names) from the package + script path + host, WITHOUT the slot or
  the version;
- a trust SUBJECT (what a grant names): the package's SCRIPT (package + path + class) -- one grant
  for every host of it (review of E-1/E-2: a whole-package subject let two scripts fight over one
  grant and one flag set, and made two scripts of one .cslist collide);
- the version, which the grant hash binds (task 4).
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_discovery import _manifest
from vam_mcp.discovery import PluginOrigin, derive_provider_id, diff_manifests, parse_plugin_url
from vam_mcp.models import ProviderKind
from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import PluginManifestRegistered, ProviderUnregistered

URL = "Acme.EchoTools.12:/Custom/Scripts/Acme/EchoTools/Echo.cslist"
SUBJECT = "Acme.EchoTools:Custom/Scripts/Acme/EchoTools/Echo.cslist#Echo"


def _row(
    *,
    url: str | None = URL,
    atom: str = "Person",
    storable: str = "plugin#0_Echo",
    scope: str = "atom",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "atom": atom,
        "storable": storable,
        "scope": scope,
        "manifest": _manifest(),
        "callable": "true",
    }
    if url is not None:
        row["url"] = url
    return row


def _one(row: dict[str, Any]) -> PluginManifestRegistered:
    events = diff_manifests([row]).events
    assert len(events) == 1 and isinstance(events[0], PluginManifestRegistered)
    return events[0]


class TestParsingTheUrl:
    def test_a_package_url(self) -> None:
        assert parse_plugin_url(URL) == PluginOrigin(
            package="Acme.EchoTools", version="12", path="Custom/Scripts/Acme/EchoTools/Echo.cslist"
        )

    def test_latest_and_min_versions(self) -> None:
        latest = parse_plugin_url("Acme.EchoTools.latest:/Custom/Scripts/X.cs")
        assert latest is not None and latest.version == "latest"
        pinned_min = parse_plugin_url("Acme.EchoTools.min4:/Custom/Scripts/X.cs")
        assert pinned_min is not None and pinned_min.version == "min4"

    def test_a_local_unpackaged_script(self) -> None:
        assert parse_plugin_url("Custom/Scripts/Me/Thing.cs") == PluginOrigin(
            package="", version="", path="Custom/Scripts/Me/Thing.cs"
        )

    @pytest.mark.parametrize(
        "junk",
        [
            "",
            "SELF:/Custom/Scripts/X.cs",  # every package's own scripts: no identity, refuse
            "Acme.EchoTools:/Custom/Scripts/X.cs",  # no version
            "Acme.EchoTools.12:/../../etc/passwd",
            "Acme.EchoTools.12:/Custom/../../etc/x.cs",  # starts under Custom/, then climbs out
            "Custom/Scripts/../../../x.cs",
            "C:/Windows/evil.cs",
            "Acme.Echo.Tools.12:Custom/Scripts/X.cs",  # no ":/" separator
        ],
    )
    def test_anything_else_has_no_identity(self, junk: str) -> None:
        assert parse_plugin_url(junk) is None


class TestTheIdIsStableWhereItShouldBe:
    def test_reordering_the_plugins_keeps_the_id(self) -> None:
        first = _one(_row(storable="plugin#0_Echo")).provider_id
        assert _one(_row(storable="plugin#3_Echo")).provider_id == first

    def test_a_version_bump_keeps_the_id_and_reports_the_new_version(self) -> None:
        old = _one(_row())
        new = _one(_row(url=URL.replace(".12:", ".13:")))
        assert new.provider_id == old.provider_id
        assert (old.version, new.version) == ("12", "13")

    def test_another_atom_or_script_is_another_provider(self) -> None:
        base = _one(_row()).provider_id
        assert _one(_row(atom="Person#2")).provider_id != base
        other_script = URL.replace("Echo.cslist", "Other.cslist")
        assert _one(_row(url=other_script)).provider_id != base

    def test_the_id_is_readable_and_never_reserved(self) -> None:
        pid = _one(_row()).provider_id
        assert pid.startswith("acme-echotools-")
        assert pid not in ("core", "vpb")


class TestTheSubjectIsThePackage:
    def test_two_hosts_of_one_package_share_ONE_subject(self) -> None:
        a = _one(_row(atom="Person"))
        b = _one(_row(atom="Person#2"))
        assert a.provider_id != b.provider_id
        assert a.subject == b.subject == SUBJECT

    def test_a_local_script_is_its_own_subject(self) -> None:
        reg = _one(_row(url="Custom/Scripts/Me/Thing.cs"))
        assert reg.subject == "local:Custom/Scripts/Me/Thing.cs#Echo"
        assert reg.version == ""

    @pytest.mark.parametrize(
        "url",
        [
            None,
            "SELF:/Custom/Scripts/X.cs",
            # Display spoofing (review): a right-to-left override or a zero-width character can
            # make a look-alike of a trusted package in `trust pending`. ASCII-only identity.
            "Acme.Echo\u202eTools.12:/Custom/Scripts/X.cs",
            "Acme.Echo\u200bTools.12:/Custom/Scripts/X.cs",
            "Acme.EchoTools.12:/Custom/Scripts/X\u202e.cs",
        ],
    )
    def test_without_an_identity_it_falls_back_to_the_HOST(self, url: str | None) -> None:
        reg = _one(_row(url=url))
        assert reg.provider_id == derive_provider_id("Person", "plugin#0_Echo", "atom")
        assert reg.subject == reg.provider_id
        assert reg.version == ""

    def test_the_event_names_its_host_for_the_stall_join(self) -> None:
        reg = _one(_row())
        assert reg.host_key == "4:atom|6:Person|plugin#0_Echo"


class TestOneGrantIsOneScript:
    def test_two_scripts_of_ONE_cslist_are_two_providers_not_a_collision(self) -> None:
        # Review I7: a .cslist can register several MVRScripts under one url; excluding the slot
        # from the id made the second one a "collision" and silently dropped it.
        result = diff_manifests([_row(storable="plugin#0_Echo"), _row(storable="plugin#0_Other")])
        assert result.skipped == []
        a, b = result.events
        assert isinstance(a, PluginManifestRegistered) and isinstance(b, PluginManifestRegistered)
        assert a.provider_id != b.provider_id
        assert a.subject != b.subject

    def test_two_scripts_of_one_package_are_two_subjects(self) -> None:
        # Review I1: one subject per package let script B's registration pop script A's
        # injection flags, and granting B overwrite A's grant.
        a = _one(_row(url=URL))
        b = _one(_row(url=URL.replace("Echo.cslist", "Other.cslist")))
        assert a.subject != b.subject

    def test_the_class_comes_from_the_storeId_without_its_slot_number(self) -> None:
        assert (
            _one(_row(storable="plugin#0_Echo")).subject
            == _one(_row(storable="plugin#7_Echo")).subject
        )

    @pytest.mark.parametrize("storable", ["plugin#0_Ech\u202eo", "not-a-plugin-slot"])
    def test_an_unusable_class_falls_back_to_the_host(self, storable: str) -> None:
        reg = _one(_row(storable=storable))
        assert reg.provider_id == derive_provider_id("Person", storable, "atom")
        assert reg.subject == reg.provider_id


class TestTheRegistryKeepsIt:
    def _registry(self) -> ProviderRegistry:
        reg = ProviderRegistry()
        reg.open_relay()
        return reg

    def test_subject_version_and_host_are_recorded(self) -> None:
        reg = self._registry()
        event = _one(_row())
        reg.apply_event(event)
        assert reg.subject_of(event.provider_id) == SUBJECT
        assert reg.version_of(event.provider_id) == "12"
        assert reg.provider_for_host(event.host_key) == event.provider_id
        assert reg.provider_kind(event.provider_id) is ProviderKind.PLUGIN

    def test_an_unknown_provider_is_its_own_subject_with_no_version(self) -> None:
        reg = self._registry()
        assert reg.subject_of("nobody") == "nobody"
        assert reg.version_of("nobody") == ""
        assert reg.provider_for_host("4:atom|1:X|s") is None

    def test_a_withdrawal_drops_the_host_index(self) -> None:
        reg = self._registry()
        event = _one(_row())
        reg.apply_event(event)
        reg.apply_event(ProviderUnregistered(provider_id=event.provider_id))
        assert reg.provider_for_host(event.host_key) is None


def test_a_NAMESPACED_script_class_is_still_an_identity() -> None:
    # Found LIVE (2026-11-13): VaM names a plugin script's storable `plugin#N_<Namespace>.<Class>`
    # (here `plugin#1_VamMcpExample.VamMcpExampleTool`). The class pattern allowed no dot, so every
    # namespaced plugin -- most real ones -- fell back to the SLOT identity and lost its grant on
    # every scene change. Every unit fixture had used a bare class name.
    url = "Custom/Scripts/vam-mcp-livetest/VamMcpExampleTool.cs"
    reg = _one(_row(url=url, storable="plugin#1_VamMcpExample.VamMcpExampleTool"))
    assert reg.subject == f"local:{url}#VamMcpExample.VamMcpExampleTool"
    moved = _one(_row(url=url, storable="plugin#4_VamMcpExample.VamMcpExampleTool"))
    assert moved.provider_id == reg.provider_id  # re-ordering still keeps it


@pytest.mark.parametrize("storable", ["plugin#0_.Echo", "plugin#0_Echo.", "plugin#0_A..B"])
def test_a_malformed_dotted_class_is_not_an_identity(storable: str) -> None:
    reg = _one(_row(storable=storable))
    assert reg.subject == reg.provider_id
