"""P2-03 third-party trust boundary: off-by-default, per-plugin opt-in keyed to the .var hash."""

from __future__ import annotations

import asyncio

import pytest

from vam_mcp.errors import D011Category, OpClass
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import OpQueueError, SerialOpQueue
from vam_mcp.trust import (
    TrustStore,
    authorize_provider,
    var_content_hash,
)

HASH_V1 = var_content_hash("acme-plugin-v1-bytes")
HASH_V2 = var_content_hash("acme-plugin-v2-bytes")


# --- content-hash keying -----------------------------------------------------------------------


def test_content_hash_is_stable_and_change_sensitive() -> None:
    assert var_content_hash("abc") == var_content_hash(b"abc")  # str/bytes agree
    assert var_content_hash("abc") != var_content_hash("abc ")  # any change flips the key


# --- opt-in store ------------------------------------------------------------------------------


def test_opt_in_is_bound_to_the_content_hash() -> None:
    store = TrustStore()
    assert not store.is_opted_in("acme", HASH_V1)  # off by default
    store.opt_in("acme", HASH_V1)
    assert store.is_opted_in("acme", HASH_V1)
    assert not store.is_opted_in("acme", HASH_V2)  # a different .var version is NOT covered


def test_opt_out_revokes() -> None:
    store = TrustStore()
    store.opt_in("acme", HASH_V1)
    store.opt_out("acme")
    assert not store.is_opted_in("acme", HASH_V1)


# --- authorize_provider ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [ProviderKind.CORE, ProviderKind.ADAPTER])
def test_first_party_is_always_trusted(kind: ProviderKind) -> None:
    decision = authorize_provider(kind, "core", "anything", TrustStore())
    assert decision.allowed
    assert not decision.needs_opt_in


def test_un_opted_in_plugin_tool_is_refused() -> None:
    decision = authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, TrustStore())
    assert not decision.allowed
    assert decision.needs_opt_in
    assert decision.category is D011Category.PERMISSION_DENIED


def test_opted_in_plugin_is_allowed_for_that_version() -> None:
    store = TrustStore()
    store.opt_in("acme", HASH_V1)
    assert authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, store).allowed


def test_a_var_hash_change_requires_re_opt_in() -> None:
    # Opted in for v1; the plugin updates (v2 hash) -> refused until the user opts the new version.
    store = TrustStore()
    store.opt_in("acme", HASH_V1)
    updated = authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V2, store)
    assert not updated.allowed
    assert updated.needs_opt_in
    store.opt_in("acme", HASH_V2)  # user re-opts-in the new version
    assert authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V2, store).allowed


def test_downgrade_to_a_previously_trusted_var_is_refused() -> None:
    # Opted into v2; an attacker re-serves the once-trusted OLD v1 -> refused (only v2 remembered).
    store = TrustStore()
    store.opt_in("acme", HASH_V2)
    assert not authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, store).allowed


def test_opt_out_refuses_through_the_public_gate() -> None:
    store = TrustStore()
    store.opt_in("acme", HASH_V1)
    store.opt_out("acme")
    assert not authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, store).allowed


def test_an_empty_content_hash_is_never_a_valid_grant() -> None:
    store = TrustStore()
    store.opt_in("acme", "")  # a degenerate/empty hash must never authorize
    assert not store.is_opted_in("acme", "")
    assert not authorize_provider(ProviderKind.PLUGIN, "acme", "", store).allowed


def test_kind_is_trusted_so_the_caller_must_pass_the_registry_kind() -> None:
    # Documents the MAJOR-2 caller contract: CORE/ADAPTER are trusted UNCONDITIONALLY, so a plugin
    # presented (wrongly) as CORE would be allowed -> the caller MUST pass registry.provider_kind.
    store = TrustStore()  # 'acme' is NOT opted in
    assert authorize_provider(ProviderKind.CORE, "acme", HASH_V1, store).allowed  # trusts the kind
    assert not authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, store).allowed


# --- per-call timeout: a hung plugin call cannot DoS the serial lane ---------------------------


async def test_a_hung_plugin_call_is_cancelled_by_the_queue_timeout() -> None:
    # The trust boundary requires plugin calls run under a bounded timeout so a hung handler is
    # evicted rather than freezing the single serial VaM lane.
    q = SerialOpQueue()
    q.start()

    async def hung_plugin_handler() -> None:
        await asyncio.Event().wait()  # never returns

    with pytest.raises(OpQueueError) as exc:
        await q.submit("agent", OpClass.MUTATE, hung_plugin_handler, timeout=0.05)
    assert exc.value.category is D011Category.SERIAL_QUEUE_TIMEOUT
    # the lane survives: a subsequent op still runs
    assert await q.submit("agent", OpClass.READ, _ok) == "ok"
    await q.aclose()


async def _ok() -> str:
    return "ok"


# --- P1-28: the MVRScript sandbox is NOT a containment boundary ----------------------------------


def test_risk_scan_surfaces_process_network_and_filesystem_reach() -> None:
    # The sandbox blocks Reflection SPECIFICALLY; Process and System.Net compile and run fine, so an
    # opted-in plugin genuinely reaches them. Disclosure for the human opt-in decision.
    from vam_mcp.trust import scan_plugin_risk

    src = """
    using System.Net;
    void Go() {
        System.Diagnostics.Process.Start("cmd");
        var r = UnityWebRequest.Get("http://example.com");
        File.Delete(path);
    }
    """
    assert scan_plugin_risk(src) == ["filesystem", "network", "process"]


def test_risk_scan_ignores_commented_mentions() -> None:
    from vam_mcp.trust import scan_plugin_risk

    assert scan_plugin_risk("// we never call Process.Start here") == []


def test_a_clean_plugin_scans_empty_but_that_is_not_a_safety_claim() -> None:
    from vam_mcp.trust import scan_plugin_risk

    assert scan_plugin_risk("float x = GetFloatParamValue('a');") == []


# --- Phase 5 E-2 (grounding found it): the hash must cover tool NAMES and PERMISSIONS ---------


def _definition(name: str, permission: str) -> object:
    from vam_mcp.models import PermissionClass, ToolDefinition

    return ToolDefinition(
        name=name,
        title="t",
        description="d",
        input_schema={"type": "object"},
        permission=PermissionClass(permission),
        provider_id="p",
        kind=ProviderKind.PLUGIN,
    )


def test_the_PRODUCTION_hash_input_covers_tool_names_and_permissions() -> None:
    # The hub hashes the registry's ToolDefinitions, whose fields are `name` / `permission`; the
    # hash read `local_name` / `declared_permission` with "" defaults, so a plugin could RENAME a
    # tool or RAISE its permission class without lapsing the human's grant.
    from vam_mcp.trust import declarations_content_hash

    base = declarations_content_hash([_definition("vam_plugin_p_go", "read")])
    renamed = declarations_content_hash([_definition("vam_plugin_p_delete_all", "read")])
    escalated = declarations_content_hash([_definition("vam_plugin_p_go", "destructive")])
    assert base != renamed
    assert base != escalated
