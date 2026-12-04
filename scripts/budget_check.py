# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-16 discoverability budget gate: fail CI if an ENFORCED tool budget overflows.

Runs :func:`vam_mcp.budget.check_hub_budget` over the always-listed hub tools. Pure Python, no VaM
-- runs on hosted CI like source_lint.

**The always-listed COUNT is reported, not enforced** (user ruling 2026-07-29): the cap was never
measured, and it was blocking ~11-13 tools' worth of real capability. The three budgets that still
FAIL are total-listed, per-provider, and the per-tool char caps -- the last of which is the direct
lever on `tools/list` cost, so it matters MORE now that the count is free, not less. **P5-04**
measures the count's real cost at the end of tool build-out and decides from data.

Printing the count on every run is the point: growth stays visible, so P5-04 starts from a trend
rather than a single reading.

Usage: python scripts/budget_check.py   (exit 1 on any ENFORCED budget violation)
"""

from __future__ import annotations

import sys

from vam_mcp.budget import ALWAYS_LISTED_WATERMARK, always_listed_count, check_hub_budget


def main() -> int:
    listed = always_listed_count()
    delta = listed - ALWAYS_LISTED_WATERMARK
    trend = "at" if delta == 0 else (f"+{delta} over" if delta > 0 else f"{-delta} under")
    print(f"always-listed tools: {listed} ({trend} the {ALWAYS_LISTED_WATERMARK} watermark; P5-04)")

    violations = check_hub_budget()
    for v in violations:
        print(f"BUDGET {v.kind}: {v.detail}")
    if violations:
        print(f"--- discoverability budget FAILED: {len(violations)} violation(s) ---")
        return 1
    print("--- discoverability budget OK ---")
    return 0


if __name__ == "__main__":
    sys.exit(main())
