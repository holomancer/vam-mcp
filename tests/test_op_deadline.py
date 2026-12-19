"""The hub's deadline must follow the op's CLASS and respect the caller's budget.

A SLOW op held to the MUTATE tier would get a TIMEOUT while VaM is still doing the work, and a tool
that tells its caller to RAISE `timeout` (such as wearing an item) would give advice that changes
nothing if the hub's deadline ignored that `timeout`.

The caller's `timeout` is the budget the PLUGIN spends waiting for a mesh, and the hub's deadline is
how long it waits for the plugin's reply. Two different clocks. If they are equal the hub gives up
at the exact moment the plugin finishes, so any op that uses its full budget always looks like a
failure.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from vam_mcp.errors import (
    MAX_OP_SECONDS,
    OP_DEADLINE_MARGIN_SECONDS,
    TIMEOUT_TIERS,
    OpClass,
    caller_budget,
    transport_deadline,
)


class TestTransportDeadline:
    def test_a_SLOW_op_is_not_cut_off_at_the_MUTATE_tier(self) -> None:
        assert transport_deadline(OpClass.SLOW, None) == TIMEOUT_TIERS[OpClass.SLOW]
        assert transport_deadline(OpClass.SLOW, None) > TIMEOUT_TIERS[OpClass.MUTATE]

    def test_each_class_gets_its_OWN_tier(self) -> None:
        for op_class in (OpClass.READ, OpClass.MUTATE, OpClass.SLOW):
            assert transport_deadline(op_class, None) == TIMEOUT_TIERS[op_class]

    def test_the_hub_OUTLASTS_the_callers_in_VaM_budget(self) -> None:
        # Two clocks: a hub deadline equal to the plugin's budget means the plugin can never use all
        # of it, so this asserts a STRICT inequality rather than "close enough".
        for budget in (5.0, 15.0, 60.0):
            assert transport_deadline(OpClass.SLOW, budget) > budget

    def test_a_caller_asking_for_60s_is_actually_waited_on_for_60s(self) -> None:
        assert transport_deadline(OpClass.SLOW, 60.0) >= 60.0 + OP_DEADLINE_MARGIN_SECONDS

    def test_a_caller_budget_never_SHORTENS_the_tier(self) -> None:
        # A tiny budget must not make a SLOW op stricter than its class allows, or a caller could
        # accidentally make content loading flakier by being conservative.
        assert transport_deadline(OpClass.SLOW, 1.0) == TIMEOUT_TIERS[OpClass.SLOW]

    def test_an_absurd_budget_is_CAPPED(self) -> None:
        # A ceiling, rather than ignoring the caller: the lane is shared, so an unbounded wait is a
        # denial of service against every other client.
        assert transport_deadline(OpClass.SLOW, 10_000.0) == MAX_OP_SECONDS

    def test_a_nonsense_budget_falls_back_to_the_tier(self) -> None:
        for bad in (0.0, -5.0, None):
            assert transport_deadline(OpClass.MUTATE, bad) == TIMEOUT_TIERS[OpClass.MUTATE]


class TestCallerBudget:
    def test_it_reads_a_numeric_timeout(self) -> None:
        assert caller_budget({"timeout": 45}) == 45.0
        assert caller_budget({"timeout": 12.5}) == 12.5

    def test_a_tool_without_a_timeout_has_no_budget(self) -> None:
        assert caller_budget({"atom": "Person"}) is None

    def test_a_BOOL_is_not_a_budget(self) -> None:
        # bool is a subclass of int in Python, so `timeout: true` would otherwise become 1.0 second
        # and make every op instantly time out -- the same class of trap as bool("false").
        assert caller_budget({"timeout": True}) is None
        assert caller_budget({"timeout": False}) is None

    def test_a_STRING_timeout_is_not_silently_parsed(self) -> None:
        # Wire scalars arrive as strings elsewhere in this codebase, so guessing here would be
        # plausible -- but a deadline derived from an unvalidated string is worse than no deadline.
        assert caller_budget({"timeout": "60"}) is None

    def test_a_nonpositive_timeout_is_ignored(self) -> None:
        assert caller_budget({"timeout": 0}) is None
        assert caller_budget({"timeout": -3}) is None


def test_the_tier_invariant_holds() -> None:
    assert (
        TIMEOUT_TIERS[OpClass.SLOW] >= TIMEOUT_TIERS[OpClass.MUTATE] >= TIMEOUT_TIERS[OpClass.READ]
    )


class TestTheDispatcherActuallyUsesIt:
    """The helper being right is not enough: the dispatcher has to PASS it.

    A dispatcher that forwards ``timeout=None`` leaves the transport on its own default regardless
    of everything above. These assert the wiring, by recording what the transport was actually
    handed.
    """

    @staticmethod
    def _dispatcher(recorder: list[float | None]) -> object:

        from vam_mcp.core_tools import CoreDispatcher
        from vam_mcp.models import ProviderKind
        from vam_mcp.op_queue import SerialOpQueue
        from vam_mcp.policy import PolicyEngine
        from vam_mcp.registry import ProviderRegistry
        from vam_mcp.transport import VamEvent, VamResponse
        from vam_mcp.trust import TrustStore

        class Recording:
            connected = True

            async def call(
                self,
                tool: str,
                arguments: dict[str, object],
                *,
                timeout: float | None = None,
            ) -> VamResponse:
                recorder.append(timeout)
                return VamResponse(ok=True, content={"ok": True})

            def events(self) -> AsyncIterator[VamEvent]:  # pragma: no cover - unused here
                raise NotImplementedError

        registry = ProviderRegistry()
        registry.register("core", ProviderKind.CORE, [])
        queue = SerialOpQueue()
        queue.start()  # caller must already be inside a running loop
        return CoreDispatcher(
            transport=Recording(),
            queue=queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=registry,
            trust=TrustStore(),
        )

    def test_a_slow_content_op_gets_more_than_the_MUTATE_tier(self) -> None:
        import asyncio

        seen: list[float | None] = []

        async def go() -> None:
            dispatcher = self._dispatcher(seen)
            await dispatcher.dispatch(  # type: ignore[attr-defined]
                "p",
                "c",
                "vam_core_wear_item",
                {"atom": "Person", "item": "Creator.Pack.1:/Custom/Clothing/Female/X/X.vam"},
            )
            await dispatcher.queue.aclose()  # type: ignore[attr-defined]

        asyncio.run(go())
        assert seen, "the transport was never called"
        assert seen[0] is not None
        assert seen[0] > TIMEOUT_TIERS[OpClass.MUTATE], (
            f"a SLOW content op was still cut off at the MUTATE tier: {seen[0]}s"
        )

    def test_a_callers_own_timeout_extends_the_hub_deadline(self) -> None:
        import asyncio

        seen: list[float | None] = []

        async def go() -> None:
            dispatcher = self._dispatcher(seen)
            await dispatcher.dispatch(  # type: ignore[attr-defined]
                "p",
                "c",
                "vam_core_wear_item",
                {
                    "atom": "Person",
                    "item": "Creator.Pack.1:/Custom/Clothing/Female/X/X.vam",
                    "timeout": 60,
                },
            )
            await dispatcher.queue.aclose()  # type: ignore[attr-defined]

        asyncio.run(go())
        assert seen and seen[0] is not None
        # Strictly greater than the caller's own budget -- the two-clocks rule.
        assert seen[0] > 60.0, f"the hub would give up before the plugin's own budget: {seen[0]}s"


class TestFindMorphsIsPublishedAsARead:
    """A search must not be classed as a mutation, or it would need the lease."""

    def test_it_is_published(self) -> None:
        from vam_mcp.router import hub_tool_definitions

        assert "vam_core_find_morphs" in {d.name for d in hub_tool_definitions()}

    def test_it_is_a_READ_and_carries_no_write_target(self) -> None:
        from vam_mcp.core_tools import CORE_TOOLS, _write_target
        from vam_mcp.models import PermissionClass

        spec = CORE_TOOLS["vam_core_find_morphs"]
        assert spec.declared is PermissionClass.READ
        assert spec.writes is False
        # Assert the BEHAVIOUR, not the field. `target_storable_arg` keeps its default here and is
        # simply inert -- _write_target short-circuits on `writes`. What matters is that a SEARCH
        # has no write target for the deny list to judge.
        assert _write_target(spec, {"atom": "Person", "keyword": "cheek"}) is None

    def test_the_description_points_at_the_ROUND_TRIP_field(self) -> None:
        # A returned name must work in set_param. If the description does not name the field that
        # carries it, an agent will reach for displayName, the name that does not reliably resolve.
        from vam_mcp.router import hub_tool_definitions

        d = next(t for t in hub_tool_definitions() if t.name == "vam_core_find_morphs")
        assert "paramName" in d.description
        assert "set_param" in d.description
