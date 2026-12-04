"""P1-16 sec16 discoverability budget: each ENFORCED ceiling fires on overflow (the CI gate),
and the always-listed COUNT deliberately does NOT (user ruling 2026-07-29 -- it was never measured
and was blocking ~11-13 tools of real capability; P5-04 measures its true cost instead)."""

from __future__ import annotations

from vam_mcp.budget import (
    ALWAYS_LISTED_WATERMARK,
    MAX_DESCRIPTION_CHARS,
    MAX_PROPERTY_DESCRIPTION_CHARS,
    MAX_PROVIDER_TOOLS,
    MAX_TOTAL_LISTED,
    BudgetViolation,
    check_hub_budget,
    check_tool_budget,
)
from vam_mcp.models import PermissionClass, ProviderKind, ToolDefinition


def _tool(
    name: str,
    *,
    provider: str = "core",
    description: str = "d",
    title: str = "t",
    kind: ProviderKind = ProviderKind.CORE,
) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        title=title,
        description=description,
        input_schema={"type": "object"},
        permission=PermissionClass.READ,
        provider_id=provider,
        kind=kind,
    )


def test_the_shipped_hub_surface_is_within_budget() -> None:
    # The ENFORCED budgets (total, per-provider, per-tool chars) must still hold. The COUNT is no
    # longer among them, so this no longer asserts a ceiling on len(hub_tool_definitions()).
    assert check_hub_budget() == []


# INVERTED, not deleted. This test used to assert that exceeding the count FAILS; the user ruled
# the cap away on 2026-07-29, so the same measurement must now come out the other way. Keeping it
# inverted means a silent RE-INTRODUCTION of the cap breaks a test instead of quietly re-blocking
# the tool build-out. The pre-ruling watermark (24) stays in the assertion as the reference point.
def test_exceeding_the_always_listed_WATERMARK_is_NOT_a_violation() -> None:
    tools = [_tool(f"vam_core_t{i}") for i in range(ALWAYS_LISTED_WATERMARK + 12)]
    kinds = {v.kind for v in check_tool_budget(tools)}
    assert "always_listed" not in kinds
    # And nothing else fires either: 36 core tools is well inside the total/provider ceilings, so
    # this is a clean read on the count alone rather than a pass borrowed from another budget.
    assert kinds == set()


def test_total_listed_overflow_is_flagged() -> None:
    tools = [_tool(f"vam_plugin_p_t{i}", provider=f"p{i}") for i in range(MAX_TOTAL_LISTED + 1)]
    kinds = {v.kind for v in check_tool_budget(tools)}
    assert "total_listed" in kinds


def test_per_provider_overflow_is_flagged() -> None:
    # A PLUGIN provider (as its name says): the fixture used to default to CORE, which D-034's
    # kind-keyed core ceiling would then (correctly) let through.
    tools = [
        _tool(f"vam_plugin_hog_t{i}", provider="hog", kind=ProviderKind.PLUGIN)
        for i in range(MAX_PROVIDER_TOOLS + 1)
    ]
    violations = check_tool_budget(tools)
    assert any(v.kind == "provider_tools" and "hog" in v.detail for v in violations)


def test_the_FIRST_PARTY_core_provider_has_its_own_explicit_ceiling() -> None:
    # D-034: the 64 is the MANIFEST ABI cap for untrusted plugin providers; core is first-party and
    # never goes through a manifest. It gets its own ceiling -- still one, so growth past it is
    # a conscious decision, and P5-04's measurement decides any trimming.
    from vam_mcp.budget import MAX_CORE_PROVIDER_TOOLS

    # NOT `MAX_PROVIDER_TOOLS < ...`: the ceiling ratchets at the published core count (below), so
    # a legitimate trim to 64 or fewer must not contradict this test (step 12 review M-1).
    assert MAX_CORE_PROVIDER_TOOLS <= MAX_TOTAL_LISTED
    within = [_tool(f"vam_core_t{i}", provider="core") for i in range(MAX_CORE_PROVIDER_TOOLS)]
    assert {v.kind for v in check_tool_budget(within)} == set()
    over = [_tool(f"vam_core_t{i}", provider="core") for i in range(MAX_CORE_PROVIDER_TOOLS + 1)]
    assert any(v.kind == "provider_tools" for v in check_tool_budget(over))


def test_the_core_ceiling_is_TODAYS_core_count_so_the_merge_gain_cannot_erode() -> None:
    # Task 10 step 12: the tool merges cut the core surface from 82 to 72. The ceiling is a
    # RATCHET at the published count: a new core tool fails here until the ceiling is raised on
    # purpose (with a reason in budget.py), and a removed one until the ceiling comes down with it.
    from vam_mcp.budget import MAX_CORE_PROVIDER_TOOLS
    from vam_mcp.core_tools import CORE_PROVIDER_ID
    from vam_mcp.router import hub_tool_definitions

    core = [t for t in hub_tool_definitions() if t.kind is ProviderKind.CORE]
    # check_tool_budget caps per PROVIDER id; count the same thing it caps (review M-2).
    assert {t.provider_id for t in core} == {CORE_PROVIDER_ID}
    assert MAX_CORE_PROVIDER_TOOLS == len(core), (
        f"{len(core)} core tools are published but the ceiling is {MAX_CORE_PROVIDER_TOOLS}: "
        "raise it consciously for a new tool (say why in budget.py), lower it for a removed one"
    )


def test_the_core_ceiling_is_keyed_on_KIND_not_on_a_provider_name() -> None:
    # Review of P7-07: a plugin could register a provider literally named "core". The ceiling is
    # keyed on the REGISTRY kind, which a plugin cannot claim.
    impostor = [
        ToolDefinition(
            name=f"vam_plugin_core_t{i}",
            title="t",
            description="d",
            input_schema={"type": "object"},
            permission=PermissionClass.READ,
            provider_id="core",
            kind=ProviderKind.PLUGIN,
        )
        for i in range(MAX_PROVIDER_TOOLS + 1)
    ]
    assert any(v.kind == "provider_tools" for v in check_tool_budget(impostor))


def test_per_description_char_cap_is_flagged() -> None:
    tools = [_tool("vam_core_wordy", description="x" * (MAX_DESCRIPTION_CHARS + 1))]
    assert any(v.kind == "description_chars" for v in check_tool_budget(tools))


def test_name_and_title_char_caps_are_flagged() -> None:
    long_name = "vam_core_" + "n" * 80
    long_title = "T" * 200
    violations = check_tool_budget([_tool(long_name, title=long_title)])
    kinds = {v.kind for v in violations}
    assert {"name_chars", "title_chars"} <= kinds


def test_a_within_budget_set_is_clean() -> None:
    assert check_tool_budget([_tool("vam_core_ok")]) == []


def test_budget_violation_is_a_frozen_record() -> None:
    v = BudgetViolation("kind", "detail")
    assert (v.kind, v.detail) == ("kind", "detail")


# --- P5-04: the per-PROPERTY description cap -------------------------------------------------
#
# Added because the measurement found the caps were governing the SMALLER half of the prose: in the
# real 40-tool payload, tool descriptions are 8,961 chars and property descriptions are 10,022.
# The cap is set ABOVE today's maximum (442), so it trims nothing and only stops drift -- which
# makes proving it can FIRE the whole point, since a ceiling nothing reaches is one nobody checked.


def _tool_with_property_description(text: str) -> ToolDefinition:
    return ToolDefinition(
        name="vam_core_x",
        title="t",
        description="d",
        input_schema={
            "type": "object",
            "properties": {"item": {"type": "string", "description": text}},
        },
        permission=PermissionClass.READ,
        provider_id="core",
        kind=ProviderKind.CORE,
    )


def test_an_OVERLONG_property_description_FAILS_the_budget() -> None:
    over = "x" * (MAX_PROPERTY_DESCRIPTION_CHARS + 1)
    violations = check_tool_budget([_tool_with_property_description(over)])
    assert [v.kind for v in violations] == ["property_description_chars"]
    assert "'item'" in violations[0].detail, "the failure must name WHICH property"


def test_a_property_description_AT_the_cap_passes() -> None:
    # The boundary, so the check is a ceiling rather than an off-by-one.
    at = "x" * MAX_PROPERTY_DESCRIPTION_CHARS
    assert check_tool_budget([_tool_with_property_description(at)]) == []


def test_todays_LONGEST_real_property_description_is_comfortably_under_the_cap() -> None:
    # The cap must not be a diet in disguise. Measured 2026-07-30: the longest real one is 442 chars
    # (mount_package.verifyItem), and it earns its length -- it carries the addressed-path example
    # that prevents a failed call. If this ever fails, someone lowered the cap onto live prose.
    from vam_mcp.router import hub_tool_definitions

    longest = max(
        (
            len(spec["description"])
            for tool in hub_tool_definitions()
            for spec in (tool.input_schema.get("properties") or {}).values()
            if isinstance(spec, dict) and isinstance(spec.get("description"), str)
        ),
        default=0,
    )
    assert longest < MAX_PROPERTY_DESCRIPTION_CHARS


def test_a_NON_STRING_property_spec_does_not_crash_the_check() -> None:
    # JSON Schema allows booleans as subschemas (`{"properties": {"x": true}}`), and a budget check
    # that raised on one would take CI down for a legal schema.
    tool = ToolDefinition(
        name="vam_core_y",
        title="t",
        description="d",
        input_schema={"type": "object", "properties": {"x": True}},
        permission=PermissionClass.READ,
        provider_id="core",
        kind=ProviderKind.CORE,
    )
    assert check_tool_budget([tool]) == []
