# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Discoverability budget (P1-16, SPEC sec 16): keep the LISTED tool surface within a token budget.

Progressive disclosure only works if the tool *list* stays small and each entry stays compact. This
module defines the ceilings and a pure checker; ``scripts/budget_check.py`` + ``tests/test_budget``
run it so a breach FAILS CI -- surface growth becomes a conscious decision, never silent bloat.

THREE ENFORCED budgets (SPEC sec 16 acceptance), plus one that is now ADVISORY:

* **total-listed ceiling** -- every tool a client would see (hub + all providers) stays bounded;
* **per-provider cap** -- one provider can't dominate the list (aligned with the manifest ABI cap);
* **per-tool char caps** -- name/title/description stay compact so a full listing is cheap to read.
  These three still FAIL CI. The char cap in particular is the direct lever on `tools/list` cost,
  so it matters MORE now that the count is unbounded, not less.
* **always-listed count -- NO LONGER ENFORCED** (user ruling 2026-07-29; see
  :data:`ALWAYS_LISTED_WATERMARK`). Measured and reported, never fatal.

Pure + dependency-light (only the tool model); no VaM, no I/O. ASCII-only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from vam_mcp.manifest import MAX_TOOLS_PER_PROVIDER
from vam_mcp.models import ProviderKind, ToolDefinition

#: The always-listed count at the moment the CAP WAS LIFTED (user ruling, 2026-07-29). This is a
#: REFERENCE POINT, NOT A CEILING -- exceeding it is expected and does not fail anything.
#:
#: WHY THE CAP WENT: it was never measured. SPEC sec 16 set the core target at ~12-15 and required
#: the real figures be "pinned in P1/P2 against real client token budgets" -- that measurement was
#: never done, and 24 was simply the count when the gate was written (20) plus 4 slack. Meanwhile
#: the blocked work wanted ~11-13 more tools, so the cap was structurally, not marginally, in the
#: way. Blocking a dozen capabilities on an unmeasured number is the wrong trade, ESPECIALLY when
#: nothing is unreachable: introspection-over-enumeration, MCP Resources, Prompts and the generic
#: `vam_invoke` all still hold the real line against a tool-per-param explosion.
#:
#: WHAT REPLACES IT: **P5-04**, at the end of tool build-out -- measure `tools/list` token cost,
#: apply best practice to shrink it, then test tool-pick success with subagents and decide from
#: DATA whether to merge or trim. That is the measurement SPEC sec 16 asked for in the first place.
#: Until then the count is reported by `scripts/budget_check.py` so growth stays visible.
ALWAYS_LISTED_WATERMARK = 24
#: Every tool a client could list (hub + all providers).
MAX_TOTAL_LISTED = 128
#: One provider's share of the list -- aligned with the manifest ABI's ``MAX_TOOLS_PER_PROVIDER``.
MAX_PROVIDER_TOOLS = MAX_TOOLS_PER_PROVIDER
#: D-034: the FIRST-PARTY core provider's own ceiling. The 64 above is the manifest ABI cap for
#: untrusted plugin providers; core never goes through a manifest, and reached it with P7-06.
#: A ceiling with NO headroom since step 12 (see below): growth is a conscious decision, and
#: P5-04's `tools/list` measurement decides any trimming. Plugin providers keep the ABI
#: cap unchanged.
#: 2026-11-15, a conscious raise from 80 to 84 for the pre-launch plan's middle stretch: the
#: client-gated grant tools (plugin list and approval, the VR viewpoint, the human lease) arrive
#: before the tool merges cut the surface to about 65 (the old arm tool is gone).
#: 2026-11-18, Task 10 step 12: lowered to the merged surface's count, 72 (from 82). It is now a
#: RATCHET (tests/test_budget.py): a new core tool means raising this on purpose, with a reason
#: here; a removed one means lowering it.
#: 2026-11-18, Task 13 item 2: raised to 73 for vam_core_audio_import (pre-launch spec 10:
#: bring a sound file into a scene). Its own tool, not a mode: it writes a file and the
#: scene's clip library, which neither audio_info (a read) nor audio_output (output
#: levels, client-gated) should carry.
#: Refusal audit phase 6b (#63) raised it by 2 to 75: vam_core_overwrite_look and its _commit.
#: "Update my saved look" had NO route (save_look refuses an existing name, and nothing deletes
#: a preset); a two-call op is the user gate the audit ruled for, and it cannot be a mode of
#: overwrite_scene because a commit token is bound to its wire op.
#: Refusal audit phase 6c (#12, #13) raised it to 76: vam_core_security_pref. VaM's security
#: settings had NO route; one tool for them (not a mode of a generic tool). It was client-gated
#: and could set them; since 2026-12-08 (D-085) it only READS them and is not gated by name.
#: Refusal audit phase 2b (#14) raised it to 77: vam_core_browser. A web page in a VaM browser
#: had NO route (the url rule refuses a web address in every url param); one client-gated tool,
#: so the address is in the user's prompt and a client can ask or deny it by name.
#: Perf request 7 (2026-11-20, spec frame-stats) raised it to 78: vam_core_frames. A start/
#: status/stop collector with its own lifecycle (a run outlives the call; the lease release ends
#: it), which vam_core_watch's single blocking modes must not carry (the vam-mcp verdict on
#: request 7, agreed with the performance session).
#: G-034 (2026-11-28, spec 2026-11-28-undo-design.md, D-059) raised it to 79: vam_core_undo.
#: D-039's pairs rule -- set_param / set_transform shipped without their partner -- and no
#: existing tool means "take back my last change": restore is a two-call scene replace (a commit
#: token is bound to its wire op), checkpoint saves a file, and a set_param mode could not undo
#: a transform.
#: G-035 (2026-11-28, spec person-export) raised it to 80: vam_core_export_person. It changes
#: morphs while it runs (MUTATE, holds the lease), so it cannot be a mode of the READ-class
#: vam_core_save -- a merge has ONE permission class, and a client that lets `save` through unasked
#: must never meet a morph-changing call under that name. No other tool means "write a Person's
#: geometry to files" (mesh_delta reads and writes nothing; capture is images of the view).
#: Update-channel plan Task 12 (2026-12-02) raised it to 81: vam_mcp_update. Installing a vam-mcp
#: release is client-gated by its own name (the version is in the prompt), so it cannot be a mode
#: of another tool, and no tool touched the hub's own software before.
#: G-031 (2026-12-03, owner-approved, D-079) raised it to 82: vam_hub_resources. Reading the Hub
#: website is no mode of an existing tool: vam_find_content and vam_describe_package read the
#: INSTALLED library (a mode reaching the network would give each two meanings and an open-world
#: hint), and vam_core_install_package writes and is client-gated by its own name. Its five modes
#: (search, overview, reviews, updates, detail) are one tool, not five.
#: 2026-12-08 (Hub feedback) lowered it to 81: vam_core_export_person was removed entirely.
MAX_CORE_PROVIDER_TOOLS = 81
#: Per-tool char caps -- a compact listing keeps the whole catalog cheap to scan.
MAX_NAME_CHARS = 64
MAX_TITLE_CHARS = 80
MAX_DESCRIPTION_CHARS = 400

#: Per-PROPERTY description cap, added by P5-04's measurement rather than by taste.
#:
#: THE MEASUREMENT FOUND THE CAPS WERE GOVERNING THE SMALLER HALF OF THE PROSE. In the real
#: 40-tool payload, tool descriptions are 8,961 chars and PROPERTY descriptions are 10,022 -- the
#: larger share, ungoverned until now, while `MAX_DESCRIPTION_CHARS` policed the smaller one.
#:
#: THIS IS A DRIFT GUARD, NOT A DIET. Today's property descriptions are healthy (mean 81 chars, only
#: 8 of 102 over 200) and the long ones earn their length by carrying the addressed-path example
#: or the measured default that prevents a failed call -- a retry costs far more tokens than the
#: prose saves. So the cap sits ABOVE today's maximum (442) rather than below it: nothing is
#: trimmed, and an 800-char essay added later cannot land unnoticed. Proven to fire by a test,
#: because a ceiling nothing can reach is a ceiling nobody has checked.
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
    ``always_listed_count`` parameter was REMOVED rather than left as an ignored argument -- a
    parameter that silently does nothing is how a lifted check gets mistaken for a live one.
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
    """How many tools the hub always lists. REPORTED, never enforced -- P5-04 measures whether this
    number costs anything a client actually notices."""
    from vam_mcp.router import hub_tool_definitions

    return len(hub_tool_definitions())


def check_hub_budget() -> list[BudgetViolation]:
    """Check the always-present hub surface (:func:`~vam_mcp.router.hub_tool_definitions`)."""
    from vam_mcp.router import hub_tool_definitions

    return check_tool_budget(hub_tool_definitions())
