"""P3-17: an error must carry the diagnostic it points at.

THE DEFECT. `map_op_result` returned `content=None` on any failure, so every field a bridge op
attached to an error was deleted before the agent saw it. That is not a cosmetic loss:

  * `add_atom` fails with "The type is probably not valid -- see availableTypes" and ATTACHES
    availableTypes. The agent got the sentence and never the list -- told to consult a field that
    could not arrive.
  * It also pushed `mount_package` into reporting a failed mount as ok=true + status="not_found",
    because returning a typed error would have thrown away entryCount/failures/recoveryError. A
    guardrail that forces ops to lie about success is worse than the lost text.

These tests assert on the AGENT-VISIBLE value -- the rendered error text -- not on an intermediate
field. The whole bug was that an intermediate field existed and never reached the surface, so
asserting on one would reproduce the mistake rather than catch it.
"""

from __future__ import annotations

import pytest

from vam_mcp.errors import D011Category, map_op_result
from vam_mcp.router import HubToolError
from vam_mcp.server import _error_text


class TestMapOpResultKeepsContent:
    def test_a_failure_KEEPS_the_ops_own_content(self) -> None:
        resp = map_op_result(
            {
                "ok": False,
                "category": D011Category.ITEM_MISSING.value,
                "error": "The type is probably not valid -- see availableTypes",
                "content": {"availableTypes": ["Person", "Cube", "InvisibleLight"]},
            }
        )
        assert resp.ok is False
        assert resp.content == {"availableTypes": ["Person", "Cube", "InvisibleLight"]}

    def test_the_typed_failure_itself_is_unchanged(self) -> None:
        # Preserving content must not soften the verdict: this stays a typed failure, and the
        # fail-closed behaviour around it is what the rest of the guardrails depend on.
        resp = map_op_result({"ok": False, "category": "item_missing", "error": "nope"})
        assert resp.ok is False
        assert resp.category == "item_missing"
        assert resp.content is None  # nothing was attached; nothing is invented

    def test_a_success_is_untouched(self) -> None:
        resp = map_op_result({"ok": True, "content": {"x": 1}})
        assert resp.ok is True
        assert resp.content == {"x": 1}

    def test_an_unrecognised_category_still_fails_CLOSED(self) -> None:
        resp = map_op_result({"ok": True, "category": "not-a-real-category", "content": {"x": 1}})
        assert resp.ok is False
        assert resp.category == D011Category.INTERNAL.value


class TestTheAgentActuallySeesIt:
    """The rendered text is the only thing an MCP client gets on an error."""

    def test_the_available_types_REACH_the_agent(self) -> None:
        # The exact scenario from P3-14: the message says "see availableTypes", so the types have
        # to be in what the agent reads.
        exc = HubToolError(
            "add_atom: The type is probably not valid -- see availableTypes",
            "item_missing",
            details={"availableTypes": ["Person", "Cube", "InvisibleLight"]},
        )
        text = _error_text(exc)
        assert "availableTypes" in text
        assert "InvisibleLight" in text, text

    def test_the_original_message_survives(self) -> None:
        exc = HubToolError("add_atom: bad type", "item_missing", details={"availableTypes": ["A"]})
        # After the category prefix (audit 2026-11-12), the message itself is untouched.
        assert _error_text(exc).startswith("[item_missing; retriable] add_atom: bad type")

    @pytest.mark.parametrize("empty", [None, "", {}, []])
    def test_nothing_is_appended_when_there_is_nothing_to_say(self, empty: object) -> None:
        # An error with no diagnostic must read exactly as before, not gain an empty "details: {}".
        exc = HubToolError("plain failure", "internal", details=empty)
        assert _error_text(exc) == "[internal; not retriable] plain failure"

    def test_an_UNSERIALISABLE_diagnostic_does_not_replace_the_error(self) -> None:
        # A diagnostic that cannot be rendered must not cost the caller the error they were given.
        # `default=str` catches most things, so this forces the failure with a key that is not a
        # valid JSON object key at all.
        class Exploding:
            def __repr__(self) -> str:
                raise RuntimeError("boom")

        exc = HubToolError("real failure", "internal", details={Exploding(): 1})
        assert _error_text(exc).startswith("[internal; not retriable] real failure")

    def test_an_error_with_no_details_attribute_still_renders(self) -> None:
        # HubToolError is raised in a dozen places, several of which predate `details`.
        assert _error_text(HubToolError("no details here")) == "no details here"


class TestThroughTheRealServerPath:
    """End to end, because the renderer being right is not the same as it being USED.

    A mutation that reverted `raise RuntimeError(_error_text(exc))` back to `str(exc)` left every
    test above green -- they call the renderer directly, so they prove it formats correctly and say
    nothing about whether anything calls it. That is the same shape as the bugs this project keeps
    finding, so the claim is re-tested where an MCP client actually stands: the text of the
    isError result.
    """

    @pytest.mark.asyncio
    async def test_a_failing_tool_returns_its_diagnostic_IN_THE_ERROR_TEXT(self) -> None:
        from vam_mcp.core_tools import CoreDispatcher
        from vam_mcp.models import ProviderKind
        from vam_mcp.op_queue import SerialOpQueue
        from vam_mcp.policy import PolicyEngine
        from vam_mcp.registry import ProviderRegistry
        from vam_mcp.router import HubRouter
        from vam_mcp.server import build_gated_server
        from vam_mcp.testing import MockVamTransport
        from vam_mcp.testing.mcp_connect import connect
        from vam_mcp.transport import VamResponse
        from vam_mcp.trust import TrustStore

        class Failing(MockVamTransport):
            """Fails the way the in-VaM bridge does: a typed error WITH a diagnostic attached."""

            async def call(
                self, tool: str, arguments: dict[str, object], **kwargs: object
            ) -> VamResponse:
                return map_op_result(
                    {
                        "ok": False,
                        "category": "item_missing",
                        "error": "add_atom: type not valid -- see availableTypes",
                        "content": {"availableTypes": ["Person", "Cube", "InvisibleLight"]},
                    }
                )

        registry = ProviderRegistry()
        registry.register("core", ProviderKind.CORE, [])
        queue = SerialOpQueue()
        queue.start()
        dispatcher = CoreDispatcher(
            transport=Failing(),
            queue=queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=registry,
            trust=TrustStore(),
        )
        server = build_gated_server(HubRouter(dispatcher, registry), principal="p", client_id="c")
        try:
            async with connect(server) as client:
                result = await client.call_tool(
                    "vam_core_get_param",
                    {"atom": "Mia", "storable": "geometry", "param": "nope"},
                )
        finally:
            await queue.aclose()

        assert result.is_error
        text = "".join(getattr(b, "text", "") for b in result.content)
        assert "availableTypes" in text, text
        assert "InvisibleLight" in text, text


class TestMountPackageFailsHonestly:
    """P3-27: a mount that did not mount is a failure, and still says why.

    It used to return ok=true + status="not_found" purely because a typed error discarded its
    content -- the op had to choose between an honest verdict and a usable one. P3-17 removed that
    trade, and a success-shaped envelope for an intent that failed is the worse default: an agent
    that branches on isError, which most scaffolds do, would sail straight past it.

    Asserted through the REAL server path. Checking an intermediate field here would repeat the
    mistake P3-17's own tests made.
    """

    @pytest.mark.asyncio
    async def test_a_failed_mount_is_an_ERROR_that_still_carries_its_diagnostics(self) -> None:
        from vam_mcp.core_tools import CoreDispatcher
        from vam_mcp.models import ProviderKind
        from vam_mcp.op_queue import SerialOpQueue
        from vam_mcp.policy import PolicyEngine
        from vam_mcp.registry import ProviderRegistry
        from vam_mcp.router import HubRouter
        from vam_mcp.server import build_gated_server
        from vam_mcp.testing import MockVamTransport
        from vam_mcp.testing.mcp_connect import connect
        from vam_mcp.transport import VamResponse
        from vam_mcp.trust import TrustStore

        class NotMounted(MockVamTransport):
            """The shape the plugin now sends for a package that never became resolvable."""

            async def call(
                self, tool: str, arguments: dict[str, object], **kwargs: object
            ) -> VamResponse:
                return map_op_result(
                    {
                        "ok": False,
                        "category": "item_missing",
                        "error": "mount_package: 'Nobody.Missing.1' did not become resolvable",
                        "content": {
                            "status": "not_found",
                            "mounted": False,
                            "entryCount": 0,
                            "retryable": False,
                            "failures": ["package 'Nobody.Missing.1' is not installed"],
                            "recoveryError": "no .var path known",
                        },
                    }
                )

        registry = ProviderRegistry()
        registry.register("core", ProviderKind.CORE, [])
        queue = SerialOpQueue()
        queue.start()
        dispatcher = CoreDispatcher(
            transport=NotMounted(),
            queue=queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=registry,
            trust=TrustStore(),
        )
        server = build_gated_server(HubRouter(dispatcher, registry), principal="p", client_id="c")
        try:
            async with connect(server) as client:
                result = await client.call_tool(
                    "vam_core_mount_package", {"package": "Nobody.Missing.1"}
                )
        finally:
            await queue.aclose()

        # The verdict an agent branches on.
        assert result.is_error
        text = "".join(getattr(b, "text", "") for b in result.content)
        # ...and the diagnostics that made the old ok=true worth keeping.
        assert "not installed" in text, text
        assert "no .var path known" in text, text
        # The op's OWN retry advice survives, which matters because the D-011 category
        # (item_missing) is classed retriable while this particular failure is not. The specific
        # signal reaches the caller alongside the coarse one.
        assert "retryable" in text, text


class TestTheCategoryReachesTheAgent:
    """Audit 2026-11-12 (01 I3, 02 C2): the D-011 category and whether a retry can help were
    dropped at the MCP boundary -- SPEC section 4 promised both, and the agent got only prose."""

    def test_the_error_text_leads_with_the_category_and_retriability(self) -> None:
        exc = HubToolError("no atom 'Mia'", category="item_missing")
        text = _error_text(exc)
        assert text.startswith("[item_missing; retriable] "), text
        assert "no atom 'Mia'" in text

    def test_a_non_retriable_category_says_so(self) -> None:
        text = _error_text(HubToolError("refused", category="permission_denied"))
        assert text.startswith("[permission_denied; not retriable] "), text

    def test_a_lease_refusal_is_retriable_in_text_AND_structure(self) -> None:
        # G-032: `lease_held` sits beside the D-011 enum (D-032), so deriving retriable from the
        # enum alone said "[lease_held; not retriable]" live, while D-032 and the server's own
        # instructions call it retriable. A script branching on `retriable` would give up.
        from vam_mcp.server import _error_structure

        exc = HubToolError("VaM is leased to Peer", category="lease_held")
        assert _error_text(exc).startswith("[lease_held; retriable] "), _error_text(exc)
        assert _error_structure(exc)["retriable"] is True

    def test_an_unknown_category_stays_not_retriable(self) -> None:
        from vam_mcp.server import _error_structure

        exc = HubToolError("x", category="made_up")
        assert _error_text(exc).startswith("[made_up; not retriable] ")
        assert _error_structure(exc)["retriable"] is False

    def test_an_error_with_no_category_is_not_given_one(self) -> None:
        # Inventing a category would be the fabrication this exists to stop.
        assert _error_text(HubToolError("plain failure")) == "plain failure"

    def test_details_still_follow_the_message(self) -> None:
        exc = HubToolError("bad", category="not_found", details={"availableTypes": ["Person"]})
        text = _error_text(exc)
        assert text.startswith("[not_found; not retriable] bad | details: ")
        assert "availableTypes" in text


class TestToolErrorsAreReturnedNotRaised:
    """Audit 2026-11-12, P0-9 (07 Q8). On SDK 2.x a tool error RAISED from the handler becomes a
    JSON-RPC error that modern clients see as a masked "Internal server error" -- erasing the
    message and the [category; retriable] prefix. Returning an explicit isError result works on
    1.x and 2.x alike. Pinned by making the SDK's raised-error path unusable: if the server still
    raises, this test fails today, on 1.x, instead of silently degrading after the migration."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["legacy", "auto"])
    async def test_a_tool_error_never_takes_the_raised_exception_path(self, mode: str) -> None:
        # SDK 2.x (P2-1): the 1.x hook this monkeypatched is gone. raise_exceptions=True is the
        # stricter pin -- ANY exception raised in a handler fails the test -- and it runs in BOTH
        # eras, including the modern one where a raised error is masked to "Internal server error".
        from vam_mcp.core_tools import CoreDispatcher
        from vam_mcp.models import ProviderKind
        from vam_mcp.op_queue import SerialOpQueue
        from vam_mcp.policy import PolicyEngine
        from vam_mcp.registry import ProviderRegistry
        from vam_mcp.router import HubRouter
        from vam_mcp.server import build_gated_server
        from vam_mcp.testing import MockVamTransport
        from vam_mcp.testing.mcp_connect import connect
        from vam_mcp.transport import VamResponse
        from vam_mcp.trust import TrustStore

        class Failing(MockVamTransport):
            async def call(
                self, tool: str, arguments: dict[str, object], **kwargs: object
            ) -> VamResponse:
                return map_op_result(
                    {"ok": False, "category": "not_found", "error": "no such param"}
                )

        registry = ProviderRegistry()
        registry.register("core", ProviderKind.CORE, [])
        queue = SerialOpQueue()
        queue.start()
        dispatcher = CoreDispatcher(
            transport=Failing(),
            queue=queue,
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=registry,
            trust=TrustStore(),
        )
        server = build_gated_server(HubRouter(dispatcher, registry), principal="p", client_id="c")
        try:
            async with connect(server, mode, raise_exceptions=True) as client:
                result = await client.call_tool(
                    "vam_core_get_param", {"atom": "Mia", "storable": "s", "param": "nope"}
                )
        finally:
            await queue.aclose()

        assert result.is_error
        text = "".join(getattr(b, "text", "") for b in result.content)
        assert text.startswith("[not_found; not retriable] "), text
