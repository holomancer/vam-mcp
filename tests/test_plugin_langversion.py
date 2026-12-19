# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hosted compile tier checks the plugin at C# 5.

VaM runs Mono 2.0 and the real build compiles at C# 5 (scripts/build_plugin.py passes
-langversion:5). With the CI tier at `latest`, C# 6+ syntax (interpolated strings, `?.`, `nameof`)
would pass there and fail only on a machine with VaM installed.
"""

from __future__ import annotations

import re
from pathlib import Path

CSPROJ = Path(__file__).resolve().parents[1] / "bepinex" / "PluginCompileCheck.csproj"


def test_the_ci_compile_tier_is_pinned_to_csharp_5() -> None:
    versions = re.findall(r"<LangVersion>([^<]+)</LangVersion>", CSPROJ.read_text(encoding="utf-8"))
    assert versions == ["5"], versions
