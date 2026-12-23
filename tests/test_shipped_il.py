# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The SHIPPED build makes no GUILayoutOption array per frame.

A GUILayout call that leaves out its `params GUILayoutOption[]` makes the compiler build the empty
array. Against net10.0, where the C# tests run, that is the shared `Array.Empty<T>()`, so
AllocProbe sees nothing. Against VaM's mscorlib, which has no `Array.Empty`, it is
`newarr GUILayoutOption` on every call, every frame. source_lint's layout rule catches the usual
shape by its NAME (the last argument is `...Options`); this reads the IL of the plugin as the
release builds it (scripts/build_plugin.py, against VaM, the proven SDK), so no name can get past.

LOCAL-ONLY, like reflection_names' live tests: it needs a VaM install and the .NET SDK, and skips
with that reason where either is missing.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from scripts import build_plugin as bp
from scripts import plugin_refs as pr

VAM = Path("C:/Games/VaMX")
_NO_LOCAL_VAM = not (VAM / "VaM_Data" / "Managed" / "Assembly-CSharp.dll").is_file() or (
    shutil.which("dotnet") is None
)
_REASON = "needs a local VaM install and the .NET SDK (like build_plugin)"

#: The only methods allowed to build a GUILayoutOption array, each because it builds one and
#: CACHES it (a static constructor is allowed too: it runs once). A new entry needs the same proof.
CACHED: dict[str, str] = {
    # _copyOptions: only when the font size changes (it returns early otherwise).
    "EnsureSetupStyles": "the Copy button's width, rebuilt with the styles",
    # _panelOptions: only when `_panelOptions == null || _panelOptionsWidth != width`.
    "DrawSetupPanel": "the setup window's width, rebuilt when the width changes",
    # _scrollOptions: only when the message, the width or the screen height changes.
    "MeasurePanel": "the text area's height, rebuilt when what it measures changes",
    # _updateOptions: only when `_updateOptions == null || _updateOptionsWidth != width`.
    "DrawUpdatePanel": "the update panel's width, rebuilt when the width changes",
}

_TYPE = re.compile(r"^type 0x[0-9a-f]+ (\S+)")
_METHOD = re.compile(r"^  method 0x[0-9a-f]+ impl=0x[0-9a-f]+ .*::([^:(]+)\(")
_NEWARR = re.compile(r"^    IL_[0-9a-f]+: newarr \[[^\]]*\]UnityEngine\.GUILayoutOption$")


def layout_array_sites(il: str) -> list[tuple[str, str]]:
    """(type, method) for every `newarr GUILayoutOption` in a PluginRefs `il` dump."""
    sites: list[tuple[str, str]] = []
    type_name = method = ""
    for line in il.splitlines():
        found_type = _TYPE.match(line)
        if found_type:
            type_name, method = found_type.group(1), ""
            continue
        found_method = _METHOD.match(line)
        if found_method:
            method = found_method.group(1)
            continue
        if _NEWARR.match(line):
            sites.append((type_name, method))
    return sites


def per_frame_sites(sites: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The sites neither in a static constructor nor in a CACHED method of the bridge."""
    return [
        (t, m)
        for t, m in sites
        if m != ".cctor" and not (t.endswith("VamMcpBridge") and m in CACHED)
    ]


def _build_and_read(sources: list[str], out: Path) -> str:
    csc = bp.roslyn_csc(bp.proven_sdk())
    if csc is None:
        pytest.skip(f"the release's .NET SDK ({bp.proven_sdk()}) is not installed")
    assert (
        bp.build(sources, str(out), vam_root=VAM, csc=csc, deterministic=True, record=False) == 0
    ), "the plugin did not build against VaM"
    done = pr._run_tool("il", str(out))
    assert done.returncode == 0, done.stderr[-800:]
    return done.stdout


@pytest.fixture(scope="module")
def shipped_il(tmp_path_factory: pytest.TempPathFactory) -> str:
    out = tmp_path_factory.mktemp("shipped") / pr.DLL_NAME
    return _build_and_read(pr.plugin_sources(), out)


def test_the_reader_finds_a_site_in_a_dump() -> None:
    # The parser on its own, against the dump's exact shapes (no VaM needed).
    il = (
        "type 0x100001 VamMcp.VamMcpBridge"
        " extends [UnityEngine.CoreModule]UnityEngine.MonoBehaviour\n"
        "  method 0x81 impl=0x0 instance [mscorlib]System.Void [self]VamMcp.VamMcpBridge::Draw()\n"
        "    IL_0000: ldc.i4.0\n"
        "    IL_0001: newarr [UnityEngine.IMGUIModule]UnityEngine.GUILayoutOption\n"
        "  method 0x91 impl=0x0 [mscorlib]System.Void [self]VamMcp.VamMcpBridge::.cctor()\n"
        "    IL_0000: newarr [UnityEngine.IMGUIModule]UnityEngine.GUILayoutOption\n"
        "    IL_0006: newarr [mscorlib]System.String\n"
    )
    sites = layout_array_sites(il)
    assert sites == [("VamMcp.VamMcpBridge", "Draw"), ("VamMcp.VamMcpBridge", ".cctor")]
    assert per_frame_sites(sites) == [("VamMcp.VamMcpBridge", "Draw")]


@pytest.mark.skipif(_NO_LOCAL_VAM, reason=_REASON)
def test_the_shipped_build_makes_no_layout_array_per_frame(shipped_il: str) -> None:
    sites = layout_array_sites(shipped_il)
    assert per_frame_sites(sites) == [], "a GUILayoutOption array built per call"
    # The instrument works, and the allowlist is not stale: every cached builder, and NoOptions'
    # static constructor, is seen.
    assert {m for _, m in sites} == {".cctor", *CACHED}


@pytest.mark.skipif(_NO_LOCAL_VAM, reason=_REASON)
def test_a_planted_zero_options_call_is_caught(tmp_path: Path) -> None:
    # A temp COPY of the plugin source with one layout call that passes no options: the shape the
    # check exists for, named so no lint convention would notice. The tree is never touched.
    src = tmp_path / "src"
    src.mkdir()
    for path in pr.plugin_sources():
        shutil.copy(path, src / Path(path).name)
    (src / "Planted.cs").write_text(
        "namespace VamMcp\n{\n    public partial class VamMcpBridge\n    {\n"
        '        void PlantedDraw() { UnityEngine.GUILayout.Label("planted"); }\n'
        "    }\n}\n",
        encoding="utf-8",
    )
    il = _build_and_read(sorted(str(p) for p in src.glob("*.cs")), tmp_path / pr.DLL_NAME)
    assert per_frame_sites(layout_array_sites(il)) == [("VamMcp.VamMcpBridge", "PlantedDraw")]
