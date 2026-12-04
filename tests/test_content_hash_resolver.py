"""P4-10: without a content-hash resolver the whole plugin opt-in is INERT.

Found while preparing P4-07, by grepping for a production caller before building on it -- the fifth
time in this repo that a component turned out to have none. `run_hub` built the hub without a
`provider_content_hash`, so `is_tool_visible` fell back to an empty hash and `is_opted_in` refuses
an empty hash. A human could opt a plugin in as many times as they liked and it would never become
visible, and `invoke` refuses outright when the resolver is None.

Asserted through the REAL visibility gate, because that is what a client sees.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.app import build_hub
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.testing import MockVamTransport
from vam_mcp.trust import declarations_content_hash

PLUGIN = "acme"


def decl(name: str = "do_thing", description: str = "a tool") -> ToolDeclaration:
    return ToolDeclaration(
        local_name=name,
        title="A tool",
        description=description,
        input_schema={"type": "object"},
        declared_permission=PermissionClass.READ,
    )


def hub_with_plugin(*, description: str = "a tool") -> Any:
    app = build_hub(MockVamTransport(), env={}, start_queue=False)
    app.registry.register("core", ProviderKind.CORE, [decl("noop")])
    app.registry.open_relay()
    app.registry.register(PLUGIN, ProviderKind.PLUGIN, [decl(description=description)])
    return app


def visible(app: Any) -> bool:
    return any(t.provider_id == PLUGIN for t in app.router.visible_tools())


class TestTheOptInCanActuallyTakeEffect:
    def test_the_hub_HAS_a_resolver_by_default(self) -> None:
        # It was None in production. `invoke` refuses outright without one, so this is not a
        # nicety -- it is the difference between a usable plugin surface and a dead one.
        app = build_hub(MockVamTransport(), env={}, start_queue=False)
        assert app.dispatcher.provider_content_hash is not None

    def test_an_opted_in_plugin_BECOMES_VISIBLE(self) -> None:
        # The end-to-end claim, through the gate a client actually sees. This is what could not
        # happen at all before: the resolver returned nothing, so the grant never matched.
        app = hub_with_plugin()
        assert visible(app) is False

        assert app.dispatcher.provider_content_hash is not None
        app.trust.opt_in(PLUGIN, app.dispatcher.provider_content_hash(PLUGIN))

        assert visible(app) is True

    def test_a_plugin_that_CHANGES_ITS_TOOLS_loses_the_grant(self) -> None:
        # The property the opt-in depends on: an update re-prompts rather than inheriting trust.
        app = hub_with_plugin()
        assert app.dispatcher.provider_content_hash is not None
        app.trust.opt_in(PLUGIN, app.dispatcher.provider_content_hash(PLUGIN))
        assert visible(app) is True

        # The plugin re-registers with different advertised text.
        app.registry.register(
            PLUGIN, ProviderKind.PLUGIN, [decl(description="now does something else")], replace=True
        )

        assert visible(app) is False

    def test_an_UNKNOWN_provider_hashes_to_nothing_and_is_never_granted(self) -> None:
        # An unknown provider must not collide with the empty-set hash and inherit a grant.
        app = hub_with_plugin()
        assert app.dispatcher.provider_content_hash is not None
        assert app.dispatcher.provider_content_hash("never-heard-of-it") == ""


class TestTheHashItself:
    def test_it_is_STABLE_across_calls(self) -> None:
        # An unstable hash would lapse every grant on every recomputation -- re-prompting the user
        # constantly, which is the habit the whole trust design exists to avoid.
        app = hub_with_plugin()
        assert app.dispatcher.provider_content_hash is not None
        first = app.dispatcher.provider_content_hash(PLUGIN)
        assert first == app.dispatcher.provider_content_hash(PLUGIN)
        assert first != ""

    def test_REORDERING_the_same_tools_does_not_change_it(self) -> None:
        # A manifest that lists the same tools in another order is the same plugin; re-prompting
        # for that would be noise the user learns to click through.
        a, b = decl("alpha"), decl("beta")
        assert declarations_content_hash([a, b]) == declarations_content_hash([b, a])

    def test_changing_the_PERMISSION_changes_it(self) -> None:
        # A tool that quietly upgrades itself from READ to DESTRUCTIVE must not keep a grant the
        # human gave the read-only version.
        mild = decl()
        harsh = ToolDeclaration(
            local_name=mild.local_name,
            title=mild.title,
            description=mild.description,
            input_schema=mild.input_schema,
            declared_permission=PermissionClass.DESTRUCTIVE,
        )
        assert declarations_content_hash([mild]) != declarations_content_hash([harsh])

    def test_an_EMPTY_declaration_set_hashes_to_nothing(self) -> None:
        assert declarations_content_hash([]) == ""
