# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Discoverability budget: keep the LISTED tool surface within a token budget.

Progressive disclosure only works if the tool *list* stays small and each entry stays compact. This
module defines the ceilings and a pure checker; ``scripts/budget_check.py`` + ``tests/test_budget``
run it so a breach FAILS CI -- surface growth becomes a conscious decision, never silent bloat.

THREE ENFORCED budgets, plus one that is ADVISORY:

* **total-listed ceiling** -- every tool a client would see (hub + all providers) stays bounded;
* **per-provider cap** -- one provider can't dominate the list (aligned with the manifest ABI cap);
* **per-tool char caps** -- name/title/description stay compact so a full listing is cheap to read.
  These three still FAIL CI. The char cap in particular is the direct lever on `tools/list` cost,
  so it matters all the more because the tool count itself is unbounded.
* **always-listed count -- NOT ENFORCED** (see :data:`ALWAYS_LISTED_WATERMARK`). Measured and
  reported, never fatal.

Pure + dependency-light (only the tool model); no VaM, no I/O. ASCII-only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from vam_mcp.manifest import MAX_TOOLS_PER_PROVIDER
from vam_mcp.models import ProviderKind, ToolDefinition

#: A REFERENCE POINT for the always-listed count, NOT A CEILING -- exceeding it is expected and does
#: not fail anything.
#:
#: WHY THERE IS NO CAP: any number here would be unmeasured, and blocking capabilities on an
#: unmeasured number is the wrong trade, especially when nothing is unreachable:
#: introspection-over-enumeration, MCP Resources, Prompts and the generic `vam_invoke` all still
#: hold the line against a tool-per-param explosion. The right limit comes from measuring
#: `tools/list` token cost and tool-pick success; until then `scripts/budget_check.py` reports the
#: count so growth stays visible.
ALWAYS_LISTED_WATERMARK = 24
#: Every tool a client could list (hub + all providers).
MAX_TOTAL_LISTED = 128
#: One provider's share of the list -- aligned with the manifest ABI's ``MAX_TOOLS_PER_PROVIDER``.
MAX_PROVIDER_TOOLS = MAX_TOOLS_PER_PROVIDER
#: The FIRST-PARTY core provider's own ceiling. The 64 above is the manifest ABI cap for untrusted
#: plugin providers; core never goes through a manifest. This is a RATCHET (tests/test_budget.py):
#: it equals the published core tool count, so a new core tool means raising it on purpose, with
#: a reason here, and a removed one means lowering it. Plugin providers keep the ABI cap.
#:
#: Why some tools are tools of their own rather than modes of another:
#: * vam_core_audio_import writes a file and the scene's clip library, which neither audio_info (a
#:   read) nor audio_output (output levels, client-gated) should carry.
#: * vam_core_overwrite_look and its _commit: "update my saved look" has no other route (save_look
#:   refuses an existing name, and nothing deletes a preset). A two-call op is the user gate, and
#:   it cannot be a mode of overwrite_scene because a commit token is bound to its wire op.
#: * vam_core_security_pref: VaM's security settings need one tool of their own, not a mode of a
#:   generic one.
#: * vam_core_browser: a web page in a VaM browser needs a route (the url rule refuses a web
#:   address in every url param). It is client-gated, so the address is in the user's prompt and a
#:   client can ask or deny it by name.
#: * vam_core_frames: a start/status/stop collector with its own lifecycle (a run outlives the
#:   call; the lease release ends it), which vam_core_watch's single blocking modes must not carry.
#: * vam_core_undo: no other tool means "take back my last change". restore is a two-call scene
#:   replace, checkpoint saves a file, and a set_param mode could not undo a transform.
#: * vam_mcp_update: installing a vam-mcp release is client-gated by its own name (the version is
#:   in the prompt), so it cannot be a mode of another tool.
#: * vam_hub_resources: reading the Hub website is no mode of an existing tool.
#:   vam_find_content and vam_describe_package read the INSTALLED library (a mode reaching the
#:   network would give each two meanings and an open-world hint), and vam_core_install_package
#:   writes and is client-gated by its own name. Its five modes (search, overview, reviews,
#:   updates, detail) are one tool, not five.
MAX_CORE_PROVIDER_TOOLS = 81
#: Per-tool char caps -- a compact listing keeps the whole catalog cheap to scan.
MAX_NAME_CHARS = 64
MAX_TITLE_CHARS = 80
MAX_DESCRIPTION_CHARS = 400

#: Per-PROPERTY description cap.
#:
#: Property descriptions are the larger share of a `tools/list` payload, so `MAX_DESCRIPTION_CHARS`
#: alone polices only the smaller half of the prose.
#:
#: THIS IS A DRIFT GUARD, NOT A DIET. The long property descriptions earn their length by carrying
#: the addressed-path example or the measured default that prevents a failed call -- a retry costs
#: far more tokens than the prose saves. So the cap sits ABOVE the longest one today rather than
#: below it: nothing is trimmed, and an 800-char essay added later cannot land unnoticed. Proven to
#: fire by a test, because a ceiling nothing can reach is a ceiling nobody has checked.
MAX_PROPERTY_DESCRIPTION_CHARS = 500


@dataclass(frozen=True)
class BudgetViolation:
    """One breached budget: ``kind`` is the budget name, ``detail`` the specific overflow."""

    kind: str
    detail: str


def check_tool_budget(tools: Sequence[ToolDefinition]) -> list[BudgetViolation]:
    """Return every ENFORCED budget violation in ``tools`` (empty == within budget).

    The always-listed COUNT is deliberately not among them (see
    :data:`ALWAYS_LISTED_WATERMARK`); use :func:`always_listed_count` to report it. The
    function takes no ``always_listed_count`` argument: a parameter that silently does nothing is
    how a lifted check gets mistaken for a live one.
    """
    out: list[BudgetViolation] = []

    if len(tools) > MAX_TOTAL_LISTED:
        out.append(
            BudgetViolation("total_listed", f"{len(tools)} tools exceeds {MAX_TOTAL_LISTED}")
        )

    # Keyed on the REGISTRY kind, which a plugin cannot claim -- not on the name "core", which it
    # could. A provider counts as core only if EVERY tool it lists is CORE (fail toward the ABI
    # cap).
    core_only = {t.provider_id for t in tools if t.kind is ProviderKind.CORE} - {
        t.provider_id for t in tools if t.kind is not ProviderKind.CORE
    }
    for provider_id, count in Counter(t.provider_id for t in tools).items():
        cap = MAX_CORE_PROVIDER_TOOLS if provider_id in core_only else MAX_PROVIDER_TOOLS
        if count > cap:
            out.append(
                BudgetViolation(
                    "provider_tools",
                    f"provider {provider_id!r} has {count} tools, exceeds {cap}",
                )
            )

    for tool in tools:
        if len(tool.name) > MAX_NAME_CHARS:
            out.append(
                BudgetViolation("name_chars", f"{tool.name!r} name is {len(tool.name)} chars")
            )
        if len(tool.title) > MAX_TITLE_CHARS:
            out.append(
                BudgetViolation("title_chars", f"{tool.name!r} title is {len(tool.title)} chars")
            )
        if len(tool.description) > MAX_DESCRIPTION_CHARS:
            out.append(
                BudgetViolation(
                    "description_chars",
                    f"{tool.name!r} description is {len(tool.description)} chars",
                )
            )
        properties = tool.input_schema.get("properties")
        if isinstance(properties, dict):
            for prop, spec in properties.items():
                if not isinstance(spec, dict):
                    continue
                text = spec.get("description")
                if isinstance(text, str) and len(text) > MAX_PROPERTY_DESCRIPTION_CHARS:
                    out.append(
                        BudgetViolation(
                            "property_description_chars",
                            f"{tool.name!r} property {prop!r} description is {len(text)} chars",
                        )
                    )

    return out


def always_listed_count() -> int:
    """How many tools the hub always lists. REPORTED, never enforced: whether this
    number costs anything a client actually notices is a measurement, not a rule."""
    from vam_mcp.router import hub_tool_definitions

    return len(hub_tool_definitions())


def check_hub_budget() -> list[BudgetViolation]:
    """Check the always-present hub surface (:func:`~vam_mcp.router.hub_tool_definitions`)."""
    from vam_mcp.router import hub_tool_definitions

    return check_tool_budget(hub_tool_definitions())
