# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Can the PRODUCTION-BUILT hub actually serve every tool it publishes?

THIS FILE EXISTS BECAUSE THE SAME BUG SHIPPED THREE TIMES, and each time every test passed.

    * `provider_content_hash` was None in production until P4-10, so no plugin could ever become
      visible however many times a human opted it in.
    * `arm_out_of_band` had only test drivers until P2-26, so three permission classes were not
      "gated behind a ceremony", they were simply off.
    * `commit_tokens` + `scene_hash` were never passed by `build_hub`, so EVERY irreversible op --
      load_scene, remove_atom, restore, install_package, overwrite_scene -- raised
      "irreversible ops require a commit-token store + scene-hash resolver" before doing anything.
      No token was ever issued, so the `_commit` half was unreachable too: five published tools,
      dead on arrival for any client following the documented setup. Found by a real client session,
      not by this suite.

THE COMMON SHAPE: a dependency that is OPTIONAL on the dataclass, supplied by every test because
each test constructs the dispatcher by hand, and forgotten in the ONE place that matters. Tests that
build their own dispatcher cannot see it -- they are kinder than production by construction.

SO THESE TESTS BUILD THE HUB THE WAY PRODUCTION DOES and ask what it can actually do. A new
optional dependency added to `CoreDispatcher` and forgotten in `build_hub` fails here.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.core_tools import CORE_TOOLS, IRREVERSIBLE_OPS
from vam_mcp.errors import D011Category
from vam_mcp.paths import WriteScope
from vam_mcp.testing.mock_transport import MockVamTransport
from vam_mcp.transport import VamResponse

#: Per-op arguments that are VALID rather than merely present. A path-bearing op needs a path inside
#: the write scope, so a shared placeholder would fail on scope rather than on wiring -- testing the
#: guard instead of the thing under test.
_PROBE_ARGS: dict[str, dict[str, object]] = {
    "vam_core_load_scene": {"path": "Saves/scene/probe.json"},
    "vam_core_overwrite_scene": {"path": "Saves/scene/probe.json"},
    "vam_core_overwrite_look": {"name": "probe", "atom": "Person"},
    "vam_core_remove_atom": {"atom": "Person"},
    "vam_core_restore": {"checkpoint": "Saves/vam_mcp/checkpoints/probe.json"},
}


def _scope(tmp_path: Any) -> WriteScope:
    """A REAL scope on a temp root, injected -- so this suite never depends on, or writes near, the
    developer's own VaM install."""
    root = tmp_path
    (root / "Saves").mkdir(exist_ok=True)
    return WriteScope(vam_root=root)


def _atoms(items: list[dict[str, str]]) -> MockVamTransport:
    t = MockVamTransport()

    async def list_atoms(args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"items": items})

    t.on_call("list_atoms", list_atoms)
    return t


# --- the wiring itself ---------------------------------------------------------------------------


def test_the_production_hub_supplies_EVERY_dependency_its_irreversible_ops_need() -> None:
    # The check that was missing. Both are Optional on the dataclass, and `preview_irreversible`
    # raises outright when either is None -- so "it type-checks" proved nothing.
    app = build_hub(_atoms([]), start_queue=False)
    assert app.dispatcher.commit_tokens is not None, (
        "no commit-token store: every irreversible op raises before doing anything"
    )
    assert app.dispatcher.scene_hash is not None, (
        "no scene-hash resolver: every irreversible op raises before doing anything"
    )
    # And the one that shipped broken before this file existed, so its fix cannot silently regress.
    assert app.dispatcher.provider_content_hash is not None


def test_every_published_irreversible_op_can_reach_its_PREVIEW_on_a_production_hub(
    tmp_path: Any,
) -> None:
    """The end-to-end version, and the one that actually answers the user's question.

    Asserting the fields are non-None is necessary but not sufficient -- a resolver that raises, or
    a store that refuses to issue, would pass that and fail in a real session exactly as before. So
    every irreversible op the hub PUBLISHES is previewed for real, and must come back with a token.
    """
    app = build_hub(
        _atoms([{"id": "Person", "type": "Person"}]),
        write_scope=_scope(tmp_path),
        start_queue=False,
    )

    async def preview_all() -> None:
        for name, spec in IRREVERSIBLE_OPS.items():
            args = _PROBE_ARGS.get(name)
            assert args is not None, (
                f"{name} is published but this test has no probe arguments for it -- add them, "
                "rather than letting a new irreversible op go unchecked"
            )
            assert set(spec.required) <= set(args), f"{name}: probe args miss a required key"
            res = await app.dispatcher.preview_irreversible("p", name, dict(args))
            assert res.ok, f"{name} could not be previewed on a production hub: {res.error}"
            assert isinstance(res.content, dict)
            assert res.content["commit_token"], f"{name} issued an empty token"

    asyncio.run(preview_all())


def test_the_reported_repro_load_scene_now_issues_a_token(tmp_path: Any) -> None:
    # The exact call from the report: a package-addressed scene ref with a timeout. It used to fail
    # with "irreversible ops require a commit-token store + scene-hash resolver".
    app = build_hub(
        _atoms([{"id": "Person", "type": "Person"}]),
        write_scope=_scope(tmp_path),
        start_queue=False,
    )
    scene = "KittyMocap.KM344_Fuck_a_Little_Fairy.1:/Saves/scene/4/KM344 Fuck a Little Fairy.json"

    async def go() -> None:
        res = await app.dispatcher.preview_irreversible(
            "p", "vam_core_load_scene", {"path": scene, "timeout": 240}
        )
        assert res.ok, res.error
        assert isinstance(res.content, dict) and res.content["commit_token"]

    asyncio.run(go())


# --- the scene hash the wiring installs -----------------------------------------------------------


def test_the_scene_hash_CHANGES_when_the_atom_set_does() -> None:
    # Otherwise the token would bind to a constant and STALE_SCENE could never fire -- a two-call
    # flow whose second half checks nothing.
    one = build_hub(_atoms([{"id": "Person", "type": "Person"}]), start_queue=False)
    two = build_hub(
        _atoms([{"id": "Person", "type": "Person"}, {"id": "Cube", "type": "Cube"}]),
        start_queue=False,
    )
    assert one.dispatcher.scene_hash is not None and two.dispatcher.scene_hash is not None

    async def go() -> tuple[str, str]:
        assert one.dispatcher.scene_hash is not None
        assert two.dispatcher.scene_hash is not None
        return await one.dispatcher.scene_hash(), await two.dispatcher.scene_hash()

    a, b = asyncio.run(go())
    assert a != b


def test_the_scene_hash_is_STABLE_under_mere_reordering() -> None:
    # VaM promises no enumeration order (the plugin's own settle gate sorts for this reason). A hash
    # that moved with the order would refuse every commit for no reason.
    forward = build_hub(
        _atoms([{"id": "A", "type": "Person"}, {"id": "B", "type": "Cube"}]), start_queue=False
    )
    reverse = build_hub(
        _atoms([{"id": "B", "type": "Cube"}, {"id": "A", "type": "Person"}]), start_queue=False
    )

    async def go() -> tuple[str, str]:
        assert forward.dispatcher.scene_hash is not None
        assert reverse.dispatcher.scene_hash is not None
        return await forward.dispatcher.scene_hash(), await reverse.dispatcher.scene_hash()

    a, b = asyncio.run(go())
    assert a == b


def test_an_UNREADABLE_scene_yields_a_hash_that_can_never_match_ITSELF() -> None:
    """Two failures to look at the scene must not add up to "it did not change".

    A fixed sentinel would compare equal to itself, so a preview and a commit both taken while VaM
    was down would agree and the token would redeem. The resolver returns a fresh value per call, so
    the honest outcome -- refuse -- is the only one available.
    """
    t = MockVamTransport()

    async def broken(args: dict[str, Any]) -> VamResponse:
        # CARRYING CONTENT ON A FAILURE IS A REAL SHAPE, not a contrived one: P3-17 made the hub
        # keep an error's diagnostic content precisely so a failing op could still say something
        # useful. The first version of this fixture returned content=None, which let the
        # `isinstance` arm catch it and a mutation deleting the `reply.ok` check SURVIVE -- the
        # fixture was kinder than reality, so the check it was meant to pin went untested.
        return VamResponse(
            ok=False,
            content={"items": [{"id": "Stale", "type": "Person"}], "partial": True},
            error="link down",
            category=D011Category.VAM_NOT_CONNECTED,
        )

    t.on_call("list_atoms", broken)
    app = build_hub(t, start_queue=False)

    async def go() -> tuple[str, str]:
        assert app.dispatcher.scene_hash is not None
        return await app.dispatcher.scene_hash(), await app.dispatcher.scene_hash()

    a, b = asyncio.run(go())
    assert a != b
    assert a.startswith("unreadable-scene:")


def test_a_TRANSPORT_that_raises_does_not_take_the_hub_down() -> None:
    # The resolver runs on the path to a refusal, so an exception here would turn "you cannot do
    # that" into a crash.
    t = MockVamTransport()

    async def explode(args: dict[str, Any]) -> VamResponse:
        raise RuntimeError("socket went away mid-read")

    t.on_call("list_atoms", explode)
    app = build_hub(t, start_queue=False)

    async def go() -> str:
        assert app.dispatcher.scene_hash is not None
        return await app.dispatcher.scene_hash()

    assert asyncio.run(go()).startswith("unreadable-scene:")


# --- the general guard ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(IRREVERSIBLE_OPS))
def test_each_irreversible_op_is_actually_published(name: str) -> None:
    # A tool that exists in the table but not in the published surface would be untestable from a
    # client and equally broken; the report was about tools that ARE published.
    from vam_mcp.router import hub_tool_definitions

    published = {d.name for d in hub_tool_definitions()}
    assert name in published
    assert name + "_commit" in published


def test_no_core_tool_names_an_op_the_irreversible_table_also_claims() -> None:
    # The two tables dispatch differently (one through `dispatch`, one through the two-call flow).
    # A name in both would resolve by whichever lookup ran first -- and the gated one might lose.
    assert set(CORE_TOOLS) & set(IRREVERSIBLE_OPS) == set()
