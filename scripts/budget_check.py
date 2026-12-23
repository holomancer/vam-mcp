# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Discoverability budget gate: fail CI if an ENFORCED tool budget overflows.

Runs :func:`vam_mcp.budget.check_hub_budget` over the always-listed hub tools. Pure Python, no VaM,
so it runs on hosted CI like source_lint.

Three budgets fail the run: the total listed, each provider's share, and the per-tool char caps.
The always-listed COUNT is only reported, against a reference point (`ALWAYS_LISTED_WATERMARK` in
vam_mcp/budget.py says why it is no cap), so its growth shows on every run.

Usage: python scripts/budget_check.py   (exit 1 on any ENFORCED budget violation)
"""

from __future__ import annotations

import sys

from vam_mcp.budget import ALWAYS_LISTED_WATERMARK, always_listed_count, check_hub_budget


def main() -> int:
    listed = always_listed_count()
    delta = listed - ALWAYS_LISTED_WATERMARK
    trend = "at" if delta == 0 else (f"+{delta} over" if delta > 0 else f"{-delta} under")
    print(f"always-listed tools: {listed} ({trend} the {ALWAYS_LISTED_WATERMARK} watermark)")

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
