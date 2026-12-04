"""P4-05: the composition root, and the P4-03 clause that only it can make testable.

The headline test is `test_an_opt_in_SURVIVES_a_restart`. P4-03 built persistence but could not
verify its own acceptance ("an opt-in survives a hub restart") because nothing in src/ constructed a
TrustStore -- there was no owner to load it. Building the hub twice around one file IS a restart at
the application level, and the assertion goes through the REAL visibility gate rather than reading
the store back.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.registry import ProviderRegistry
from vam_mcp.testing import MockVamTransport
from vam_mcp.trust_persistence import ENV_TRUST_FILE, TRUST_FILE_VERSION, TrustPersistenceError

PLUGIN = "acme"
HASH = "c" * 64


def declare(local_name: str = "do_thing") -> list[ToolDeclaration]:
    return [
        ToolDeclaration(
            local_name=local_name,
            title="Do a thing",
            description="third-party tool",
            input_schema={"type": "object"},
            declared_permission=PermissionClass.READ,
        )
    ]


def hub(tmp_path: Path | None = None, **kw: Any) -> Any:
    env = {ENV_TRUST_FILE: str(tmp_path)} if tmp_path is not None else {}
    app = build_hub(
        MockVamTransport(),
        env=env,
        now=lambda: 0.0,
        provider_content_hash=lambda _pid: HASH,
        start_queue=False,
        **kw,
    )
    return app


def register_plugin(registry: ProviderRegistry) -> None:
    registry.register(PLUGIN, ProviderKind.PLUGIN, declare())


def plugin_visible(app: Any) -> bool:
    return any(t.provider_id == PLUGIN for t in app.router.visible_tools())


class TestTheHubIsActuallyAssembled:
    def test_the_dispatcher_HAS_a_trust_store(self) -> None:
        # The gap P4-04 named: CoreDispatcher.trust defaults to None, and `invoke` REFUSES outright
        # without it -- so an unassembled hub cannot dispatch a plugin tool at all.
        app = hub()
        assert app.dispatcher.trust is not None
        assert app.dispatcher.trust is app.trust

    def test_the_router_and_dispatcher_share_ONE_registry(self) -> None:
        # Two registries would let a tool be dispatchable while invisible, or the reverse -- the
        # visibility gate would then be describing a different world from the one calls run in.
        app = hub()
        assert app.router.registry is app.registry
        assert app.dispatcher.registry is app.registry

    def test_the_policy_holds_the_fixed_write_deny_list(self) -> None:
        # The policy is built by the hub, never from a caller argument; what it holds now is the
        # fixed root-of-trust deny list (no operator package list since the pre-launch spec).
        from vam_mcp.policy import WriteTarget

        app = build_hub(MockVamTransport(), start_queue=False)
        assert app.dispatcher.policy.deny_list.denies(
            WriteTarget("UserPreferences", "enablePlugins")
        )

    def test_the_clock_is_SERVER_owned_by_default(self) -> None:
        # An arm-gate expiry a caller could influence is not a gate; assert a clock exists and is
        # not something handed in from outside the process.
        app = build_hub(MockVamTransport(), start_queue=False)
        assert callable(app.dispatcher.now)
        assert isinstance(app.dispatcher.now(), float)


class TestTrustSurvivesARestart:
    def test_an_opt_in_SURVIVES_a_restart(self, tmp_path: Path) -> None:
        # THE P4-03 ACCEPTANCE CLAUSE, testable for the first time. Building the hub twice around
        # one file is a restart at the application level. Asserted through the real visibility
        # gate -- a third-party tool is INVISIBLE until its plugin is opted in -- rather than by
        # reading the store back, which would only prove serialisation.
        first = hub(tmp_path / "trust.json")
        register_plugin(first.registry)
        assert plugin_visible(first) is False  # off by default

        first.trust.opt_in(PLUGIN, HASH)
        assert first.persist_trust() is True

        second = hub(tmp_path / "trust.json")  # the "restart"
        register_plugin(second.registry)
        assert plugin_visible(second) is True

    def test_a_plugin_never_opted_in_stays_invisible_across_a_restart(self, tmp_path: Path) -> None:
        # The other direction. Without it, a build that trusted everything would pass the test
        # above and look like working persistence.
        first = hub(tmp_path / "trust.json")
        assert first.persist_trust() is True

        second = hub(tmp_path / "trust.json")
        register_plugin(second.registry)
        assert plugin_visible(second) is False

    def test_a_CHANGED_plugin_does_not_inherit_the_grant_across_a_restart(
        self, tmp_path: Path
    ) -> None:
        # Persisting the decision must not persist it for a DIFFERENT build of the plugin.
        first = hub(tmp_path / "trust.json")
        first.trust.opt_in(PLUGIN, HASH)
        first.persist_trust()

        changed = build_hub(
            MockVamTransport(),
            env={ENV_TRUST_FILE: str(tmp_path / "trust.json")},
            provider_content_hash=lambda _pid: "d" * 64,  # the .var changed
            start_queue=False,
        )
        register_plugin(changed.registry)
        assert any(t.provider_id == PLUGIN for t in changed.registry.list_tools())
        assert plugin_visible(changed) is False

    def test_with_NO_configured_path_nothing_is_persisted(self, tmp_path: Path) -> None:
        # An operator who did not ask for a file keeps in-memory behaviour rather than getting one
        # written somewhere they never chose.
        app = hub()
        app.trust.opt_in(PLUGIN, HASH)

        assert app.trust_path is None
        assert app.persist_trust() is False
        assert list(tmp_path.iterdir()) == []


class TestAStartupFailureIsLOUD:
    def test_a_CORRUPT_trust_file_refuses_to_build(self, tmp_path: Path) -> None:
        # Fail loud, not "start empty because empty is safe": a silent empty start is
        # indistinguishable from a first run, so the user re-approves everything -- and a TAMPERED
        # file would look identical.
        path = tmp_path / "trust.json"
        path.write_text("{ this is not json", encoding="utf-8")

        with pytest.raises(TrustPersistenceError):
            hub(path)

    def test_an_UNKNOWN_version_refuses_to_build(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        path.write_text(json.dumps({"version": 999, "optedIn": {PLUGIN: HASH}}), encoding="utf-8")

        with pytest.raises(TrustPersistenceError):
            hub(path)

    def test_a_MISSING_file_is_a_normal_first_run(self, tmp_path: Path) -> None:
        app = hub(tmp_path / "never-written.json")
        register_plugin(app.registry)

        assert plugin_visible(app) is False  # empty store grants nothing
        assert app.trust_path is not None  # but persistence is configured for next time

    def test_the_first_run_can_then_be_SAVED(self, tmp_path: Path) -> None:
        # The missing-file path must leave a usable store, not a crippled one.
        app = hub(tmp_path / "trust.json")
        app.trust.opt_in(PLUGIN, HASH)
        assert app.persist_trust() is True
        assert json.loads((tmp_path / "trust.json").read_text(encoding="utf-8"))["version"] == (
            TRUST_FILE_VERSION
        )


def test_the_PRODUCTION_hub_has_the_third_party_relay_open() -> None:
    # Phase 5 E-1 (audit 06 C1 break 2): nothing in src/ ever opened it, so every plugin manifest
    # was refused however it arrived.
    app = build_hub(MockVamTransport(), start_queue=False)
    assert app.registry.relay_open
