# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P05-7: the hosted compile tier checks the plugin at C# 5.

VaM runs Mono 2.0 and the real build compiles at C# 5 (Roslyn with -langversion:5 by default since
Task 14a, or the .NET Framework csc, which stops at C# 5). The CI tier
compiled at `latest`, so C# 6+ syntax (interpolated strings, `?.`, `nameof`) passed every push and
failed only on a machine with VaM installed. Measured: at LangVersion 5 an interpolated string in a
plugin file fails the CI build with CS8026.
"""

from __future__ import annotations

import re
from pathlib import Path

CSPROJ = Path(__file__).resolve().parents[1] / "bepinex" / "PluginCompileCheck.csproj"


def test_the_ci_compile_tier_is_pinned_to_csharp_5() -> None:
    versions = re.findall(r"<LangVersion>([^<]+)</LangVersion>", CSPROJ.read_text(encoding="utf-8"))
    assert versions == ["5"], versions
