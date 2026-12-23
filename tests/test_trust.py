"""The third-party trust boundary: off by default, opt-in per plugin, bound to a content hash."""

from __future__ import annotations

import asyncio

import pytest

from vam_mcp.errors import ErrorCategory, OpClass
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import OpQueueError, SerialOpQueue
from vam_mcp.trust import (
    TrustStore,
    authorize_provider,
    var_content_hash,
)

# The store only compares hashes. What the hub hashes is a plugin's declared tools
# (declarations_content_hash, the last test below), not its .var.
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
    assert not store.is_opted_in("acme", HASH_V2)  # another hash is NOT covered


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
    assert decision.category is ErrorCategory.PERMISSION_DENIED


def test_opted_in_plugin_is_allowed_for_that_hash() -> None:
    store = TrustStore()
    store.opt_in("acme", HASH_V1)
    assert authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, store).allowed


def test_a_hash_change_requires_re_opt_in() -> None:
    # Opted in at v1's hash; an update changes it -> refused until the user opts in again.
    store = TrustStore()
    store.opt_in("acme", HASH_V1)
    updated = authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V2, store)
    assert not updated.allowed
    assert updated.needs_opt_in
    store.opt_in("acme", HASH_V2)  # the user opts in at the new hash
    assert authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V2, store).allowed


def test_an_earlier_hash_is_not_covered_by_a_grant_for_a_later_one() -> None:
    # Opted in at v2's hash; serving v1 instead is refused.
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
    # The caller's contract: CORE/ADAPTER are trusted UNCONDITIONALLY, so a plugin presented
    # (wrongly) as CORE would be allowed -> the caller MUST pass registry.provider_kind.
    store = TrustStore()  # 'acme' is NOT opted in
    assert authorize_provider(ProviderKind.CORE, "acme", HASH_V1, store).allowed  # trusts the kind
    assert not authorize_provider(ProviderKind.PLUGIN, "acme", HASH_V1, store).allowed


# --- per-call timeout: a hung plugin call cannot hold the hub's serial lane --------------------


async def test_a_hung_plugin_call_is_cancelled_by_the_queue_timeout() -> None:
    # A plugin call runs under a bounded timeout, so one that never answers is evicted instead of
    # holding the hub's single serial lane. That bounds how long the HUB waits; it does not stop the
    # plugin's own code inside VaM.
    q = SerialOpQueue()
    q.start()

    async def hung_plugin_handler() -> None:
        await asyncio.Event().wait()  # never returns

    with pytest.raises(OpQueueError) as exc:
        await q.submit("agent", OpClass.MUTATE, hung_plugin_handler, timeout=0.05)
    assert exc.value.category is ErrorCategory.SERIAL_QUEUE_TIMEOUT
    # the lane survives: a subsequent op still runs
    assert await q.submit("agent", OpClass.READ, _ok) == "ok"
    await q.aclose()


async def _ok() -> str:
    return "ok"


# --- the MVRScript sandbox is NOT a containment boundary -----------------------------------------


def test_risk_scan_surfaces_process_network_and_filesystem_reach() -> None:
    # The sandbox blocks Reflection SPECIFICALLY; Process and System.Net compile and run fine, so a
    # plugin can reach them. The scan only lists them: nothing in the approval flow calls it.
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


# --- the hash covers tool NAMES and PERMISSIONS ------------------------------------------------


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
    # The hub hashes the registry's ToolDefinitions, whose fields are `name` / `permission`; a
    # plugin's own declarations have `local_name` / `declared_permission`. A hash that read only
    # those would let a plugin RENAME a tool or RAISE its permission class and keep the grant.
    from vam_mcp.trust import declarations_content_hash

    base = declarations_content_hash([_definition("vam_plugin_p_go", "read")])
    renamed = declarations_content_hash([_definition("vam_plugin_p_delete_all", "read")])
    escalated = declarations_content_hash([_definition("vam_plugin_p_go", "destructive")])
    assert base != renamed
    assert base != escalated
