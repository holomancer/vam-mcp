# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Generate `docs/TOOLS.md`: the published tool surface, readable with the MCP server DISCONNECTED.

WHY. The tool descriptions are only visible to a session whose server is connected, and the C#
dispatch is no substitute: WIRE op names differ from PUBLISHED tool names. A committed catalogue is
the place to check before proposing a tool, and because it is GENERATED from the hub's own
definitions (the same `hub_tool_definitions()` the server lists) it cannot describe a tool that does
not exist. `tests/test_tool_catalogue.py` fails when the committed file drifts from the code.

USAGE
    python scripts/tool_catalogue.py            # rewrite docs/TOOLS.md
    python scripts/tool_catalogue.py --check    # exit 1 if docs/TOOLS.md is stale
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from vam_mcp.annotations import tool_annotations  # noqa: E402 - path set up above
from vam_mcp.core_tools import CORE_TOOLS, IRREVERSIBLE_OPS  # noqa: E402
from vam_mcp.models import ProviderKind, ToolDefinition  # noqa: E402
from vam_mcp.registry import ProviderRegistry  # noqa: E402
from vam_mcp.router import _COMMIT_SUFFIX, hub_tool_definitions  # noqa: E402
from vam_mcp.tools.merges import MERGES  # noqa: E402
from vam_mcp.vpb_adapter import PROVIDER_ID as VPB_ID  # noqa: E402
from vam_mcp.vpb_adapter import tool_declarations as vpb_tools  # noqa: E402

OUTPUT = ROOT / "docs" / "TOOLS.md"

#: Meta-tools whose class is `read` for VaM -- they touch nothing there -- but which do change the
#: HUB's state. The permission column alone would read as "harmless read".
_HUB_STATE_META_TOOLS: dict[str, str] = {
    "vam_lease": "who holds the shared VaM lease",
}


@dataclass(frozen=True)
class Row:
    name: str
    title: str
    permission: str
    hints: str
    effect: str
    wire: str
    purpose: str


def first_sentence(text: str, limit: int = 180) -> str:
    """The description's first sentence, flattened to one table cell."""
    flat = " ".join(text.split())
    m = re.search(r"(?<=[.!?])\s", flat)
    sentence = flat[: m.start()] if m else flat
    if len(sentence) > limit:
        sentence = sentence[: limit - 3].rstrip() + "..."
    return sentence.replace("|", "\\|")


def hints_of(tool: ToolDefinition, published: set[str]) -> str:
    """The four hints a client is sent, as `RDIO` letters (`.` where false)."""
    a = tool_annotations(tool, published)
    flags = (
        ("R", a.read_only_hint),
        ("D", a.destructive_hint),
        ("I", a.idempotent_hint),
        ("O", a.open_world_hint),
    )
    return "".join(letter if value else "." for letter, value in flags)


#: Hub-handled tools that do file work on this computer and then send ONE wire op.
_HUB_FILE_THEN_OP: dict[str, tuple[str, str]] = {
    "vam_core_audio_import": ("hub copies the file into Saves/, then writes", "audio_import"),
}


def effect_of(name: str) -> tuple[str, str]:
    """(effect, wire op) from the hub's own registries -- never from the description's wording."""
    merge = MERGES.get(name)
    if merge is not None:
        # A merged tool: its members' effects and wire ops, never "composite".
        members = list(dict.fromkeys(merge.modes.values()))
        effects = list(dict.fromkeys(effect_of(m)[0] for m in members))
        wires = list(dict.fromkeys(effect_of(m)[1] for m in members))
        return f"{'; '.join(effects)} ({len(merge.modes)} modes)", "/".join(wires)
    if name in CORE_TOOLS:
        spec = CORE_TOOLS[name]
        bits = []
        if spec.writes:
            bits.append("writes")
        elif spec.slow_read:
            bits.append("slow read")
        else:
            bits.append("read")
        if spec.audio_gated:
            bits.append("audio-gated")
        return ", ".join(bits), spec.wire_tool
    if name.endswith(_COMMIT_SUFFIX) and name[: -len(_COMMIT_SUFFIX)] in IRREVERSIBLE_OPS:
        return (
            "irreversible: COMMIT (needs the token from the preview)",
            IRREVERSIBLE_OPS[name[: -len(_COMMIT_SUFFIX)]].wire_tool,
        )
    if name in IRREVERSIBLE_OPS:
        return "irreversible: PREVIEW (returns a token)", IRREVERSIBLE_OPS[name].wire_tool
    if name in _HUB_FILE_THEN_OP:
        return _HUB_FILE_THEN_OP[name]
    if name.startswith("vam_core_"):
        # Routed by the hub to a dedicated dispatcher path that sequences several VaM ops (camera
        # placement + visibility, a light rig, a bounded batch of reads) -- not a single wire op.
        return "composite (hub sequences several ops)", "-"
    if name.startswith("vam_adapter_"):
        return "first-party adapter (needs its app, e.g. VPB)", "-"
    if name in _HUB_STATE_META_TOOLS:
        return f"hub meta-tool; changes hub state: {_HUB_STATE_META_TOOLS[name]}", "-"
    return "hub meta-tool", "-"


def build_rows(defs: Iterable[ToolDefinition]) -> list[Row]:
    defs = sorted(defs, key=lambda d: d.name)
    published = {d.name for d in defs}
    rows = []
    for d in defs:
        effect, wire = effect_of(d.name)
        rows.append(
            Row(
                name=d.name,
                title=d.title,
                permission=d.permission.value,
                hints=hints_of(d, published),
                effect=effect,
                wire=wire,
                purpose=first_sentence(d.description),
            )
        )
    return rows


def render(rows: Sequence[Row]) -> str:
    adapters = sum(1 for r in rows if r.name.startswith("vam_adapter_"))
    # The count includes first-party adapter tools that are published only while their app (VPB) is
    # installed, so a reader without it sees fewer.
    adapter_note = (
        f"{adapters} of them only while their app (VPB) is installed"
        if adapters
        else "all of them always published"
    )
    lines = [
        "<!-- GENERATED by scripts/tool_catalogue.py -- do not edit by hand. -->",
        "# VaM MCP tool catalogue",
        "",
        "Every tool the hub publishes, generated from the same definitions the server lists, so "
        "it is readable when the MCP server is NOT connected. **Check here before proposing a new "
        "tool.** `tests/test_tool_catalogue.py` fails when this file drifts from the code; "
        "regenerate with `python scripts/tool_catalogue.py`.",
        "",
        f"**{len(rows)} tools**, {adapter_note}. Plugin tools registered at runtime by "
        "third-party VaM plugins (scene and session plugins, and BepInEx plugins such as VPB) "
        "are not listed: they are invisible until the user approves the plugin "
        "(`vam_trust_plugin`).",
        "",
        "Columns:",
        "",
        "- **Class**: the permission class the hub gates the call on (`read`, `mutate`, "
        "`destructive`, ...).",
        "- **Hints**: what a CLIENT is told, and what it can gate on (Claude Desktop groups its "
        "permission prompts by them): `R` read-only, `D` destructive, `I` idempotent, `O` "
        "open-world, `.` where false. Each tool's WORST case, with its reason in "
        "`src/vam_mcp/annotations.py` (`TOOL_HINTS`). It can differ from Class: a preview is "
        "class `destructive` (it is gated with its commit) but changes nothing, so `R`.",
        "- **Effect**: from the hub's own registries, not the description: `read` / `writes` / "
        "`slow read` (multi-frame, changes nothing), `audio-gated`, or one half of an "
        "irreversible two-call pair.",
        "- **Wire op**: the op name the in-VaM plugin dispatches. It often DIFFERS from the tool "
        "name -- do not infer the published surface from the C# dispatch.",
        "",
        "| Tool | Title | Class | Hints | Effect | Wire op | Purpose |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| `{r.name}` | {r.title} | {r.permission} | `{r.hints}` | {r.effect} | `{r.wire}` | "
            f"{r.purpose} |"
        )
    return "\n".join(lines) + "\n"


def adapter_tool_definitions() -> list[ToolDefinition]:
    """The first-party adapters' tools (VPB tags), published when their app is present."""
    registry = ProviderRegistry()
    registry.register(VPB_ID, ProviderKind.ADAPTER, vpb_tools())
    return registry.list_tools()


def generate() -> str:
    defs = [*hub_tool_definitions(), *adapter_tool_definitions()]
    return render(build_rows(defs))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if docs/TOOLS.md is stale")
    args = parser.parse_args(argv)
    text = generate()
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != text:
            print(f"{OUTPUT.relative_to(ROOT)} is stale: run python scripts/tool_catalogue.py")
            return 1
        print(f"{OUTPUT.relative_to(ROOT)} is current")
        return 0
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
