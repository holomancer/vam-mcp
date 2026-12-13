# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The arm is gone (pre-launch spec, section 2).

The MCP client's own prompt is the only human gate (owner, 2026-11-15). The arm -- an extra step an
agent took before an irreversible commit, off by default since 2026-11-13 and switchable back on by
`VAM_MCP_REQUIRE_ARM` -- is removed completely. What stays is meaning, not permission: the preview
and its single-use token, the refusal when the scene changed, and the automatic checkpoint.

An environment that still names a removed setting must not stop a working install: it is ignored,
with the one warning any unknown `VAM_MCP_*` variable gets (pre-release cleanup A, D8). A config
file naming one is refused like any unknown key (tests/test_config_file.py).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from vam_mcp.operator_config import build_policy
from vam_mcp.policy import PolicyEngine
from vam_mcp.router import hub_tool_definitions

ROOT = Path(__file__).resolve().parents[1]


def test_no_arm_tool_is_published() -> None:
    assert "vam_arm" not in {d.name for d in hub_tool_definitions()}


def test_the_policy_engine_holds_no_grants() -> None:
    engine = build_policy({"VAM_MCP_REQUIRE_ARM": "1", "VAM_MCP_ALLOW_UNSAFE": "true"})
    assert isinstance(engine, PolicyEngine)
    assert not hasattr(engine, "armory")


#: Where a mention of arming would be a current claim. Historical records are exempt and left as
#: they are: the archive, docs/audit, docs/evidence, docs/eval, older specs and plans, superseded
#: DECISIONS entries, CHANGELOG history, and the dated live probes in scripts/.
_CURRENT = [
    *sorted((ROOT / "src" / "vam_mcp").rglob("*.py")),
    *sorted((ROOT / "bepinex").glob("*.cs")),
    ROOT / "docs" / "DEVELOPMENT.md",
    ROOT / "SECURITY.md",
    ROOT / "docs" / "PERMISSIONS.md",
    ROOT / "docs" / "TOOLS.md",
    ROOT / "docs" / "SUPPORT.md",
    ROOT / "docs" / "COVERAGE.md",
    ROOT / "docs" / "lease" / "SPEC.md",
    ROOT / "examples" / "README.md",
    ROOT / "examples" / "VamMcpExampleTool.cs",
    ROOT / "scripts" / "tool_catalogue.py",
    ROOT / "scripts" / "live_smoke.py",
    ROOT / "scripts" / "task_eval.py",
    ROOT / "scripts" / "permission_profiles.py",
    # Final review (2026-11-18): current docs and the sample plugin package were not scanned.
    ROOT / "docs" / "ui-control-limits.md",
    ROOT / "AGENTS.md",
    ROOT / "AGENTS-INTERNAL.md",
    ROOT / "CONTRIBUTING.md",
    *sorted(
        p
        for p in (ROOT / "plugins").rglob("*")
        if p.is_file() and p.suffix in {".cs", ".cslist", ".json", ".md", ".txt"}
    ),
]
#: Files that stay in the private repo (P3-2): scanned there, absent from the public repo.
_PRIVATE = {
    ROOT / "AGENTS-INTERNAL.md",
    ROOT / "docs" / "COVERAGE.md",
    ROOT / "scripts" / "task_eval.py",
}
_CURRENT = [p for p in _CURRENT if p.exists() or p not in _PRIVATE]
#: The arming CONCEPT only: plain "arm" is also a body part in VaM (lArm, an arm controller).
_ARMING = re.compile(
    r"\bvam_arm\b|REQUIRE_ARM|require_arm|\bArmory\b|check_arm|NOT_ARMED|not_armed|human[-_ ]arm"
    r"|\b(un)?armed\b|\barming\b|\bdisarm|in-band arm|out-of-band arm|\barm step|\barm gate"
    r"|vam-mcp arm\b|\b(?:an|no) arm\b(?! (?:of|controller|bone|IK))"
    # A table cell or aside naming the arm as a step: "(+commit, arm)", "(arm)".
    r"|[(,]\s*arm\s*\)",
    re.IGNORECASE,
)


def _documents_the_removal(line: str) -> bool:
    """A line may name a removed setting only to say it is no longer read, or as an entry of a list
    of removed settings."""
    return (
        "no longer" in line.lower() or re.fullmatch(r'\s*"VAM_MCP_[A-Z_]+",\s*', line) is not None
    )


@pytest.mark.parametrize("path", _CURRENT, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_current_file_mentions_arming(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    hits = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(text.splitlines(), 1)
        if _ARMING.search(line) and not _documents_the_removal(line)
    ]
    # Phrases split across a line break (a wrapped comment) are caught on the joined text too.
    joined = re.sub(r"\s*\n\s*(?:#|//|\*)?\s*", " ", text)
    split = [
        m.group(0)
        for m in _ARMING.finditer(joined)
        if not any(m.group(0) in h for h in hits)
        and not _documents_the_removal(joined[max(0, m.start() - 120) : m.end() + 120])
    ]
    assert hits == [] and split == [], "\n".join([*hits[:10], *split[:10]])


def test_building_the_hub_policy_warns_about_a_removed_environment_setting(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The hub builds its policy at startup; a user who still sets VAM_MCP_REQUIRE_ARM=1 believing
    # it protects them must be told it does nothing (D8: as any unknown variable is).
    with caplog.at_level(logging.WARNING):
        build_policy({"VAM_MCP_REQUIRE_ARM": "1"})
    assert "VAM_MCP_REQUIRE_ARM" in caplog.text and "ignored" in caplog.text
