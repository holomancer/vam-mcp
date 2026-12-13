# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Generate `docs/TOOLS.md`: the published tool surface, readable with the MCP server DISCONNECTED.

WHY (P6-08, sibling request 2026-10-08). The tool descriptions are only visible to a session whose
server is connected -- and under G-005 most sessions' servers were not. A sibling session proposed
five verification tools and then found they already existed; it had read the C# dispatch, where
WIRE op names differ from PUBLISHED tool names, and got `batch` wrong. A committed catalogue is the
place to check before proposing a tool, and because it is GENERATED from the hub's own definitions
(the same `hub_tool_definitions()` the server lists) it cannot describe a tool that does not exist.
`tests/test_tool_catalogue.py` fails when the committed file drifts from the code.

THE "LIVE EVIDENCE" COLUMN IS DERIVED, NOT CLAIMED. Nothing in this repo records per-tool live
status in a machine-readable way, and hand-typing "live-verified" next to 60 tools would be 60
unfalsifiable claims. So the column reports what can be checked: which committed files under
`docs/evidence/` (each one a recorded live run) NAME the tool. Files that name most of the surface
are whole-surface listings (a `tools/list` dump, a cost measurement), not runs of each tool, and are
excluded. NAMED IS NOT VERIFIED -- the column says where to look, and the file says what was shown.

USAGE
    python scripts/tool_catalogue.py            # rewrite docs/TOOLS.md
    python scripts/tool_catalogue.py --check    # exit 1 if docs/TOOLS.md is stale
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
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
EVIDENCE_DIR = ROOT / "docs" / "evidence"

#: A JSON array of five or more tool names is a LISTING (an acceptance criterion's `tools/list`
#: detail, say), not a run of each tool, so it is cut out before matching. Measured 2026-10-08: both
#: phase-exit records carry one -- the earlier of them of the 24-tool surface that existed then,
#: which a whole-file threshold could never have recognised as a listing.
_LISTING_ARRAY = re.compile(r'\[\s*"vam_[a-z_]+"(?:\s*,\s*"vam_[a-z_]+"){4,}\s*,?\s*\]')
#: Backstop for listings in OTHER shapes: a file that still names at least this fraction of the
#: surface after arrays are stripped is a whole-surface record (the P5-04 per-tool cost table names
#: every tool as an object key), not a run of each tool.
LISTING_FRACTION = 0.5


#: P8-08: meta-tools whose class is `read` for VaM -- they touch nothing there -- but which do
#: change the HUB's state. The permission column alone read as "harmless read".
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
    evidence: tuple[str, ...]


def first_sentence(text: str, limit: int = 180) -> str:
    """The description's first sentence, flattened to one table cell."""
    flat = " ".join(text.split())
    m = re.search(r"(?<=[.!?])\s", flat)
    sentence = flat[: m.start()] if m else flat
    if len(sentence) > limit:
        sentence = sentence[: limit - 3].rstrip() + "..."
    return sentence.replace("|", "\\|")


def hints_of(tool: ToolDefinition, published: set[str]) -> str:
    """PM-2: the four hints a client is sent, as `RDIO` letters (`.` where false)."""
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
        # A merged tool (Task 10): its members' effects and wire ops, never "composite".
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


def _word(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w]){re.escape(term)}(?![\w])")


def evidence_index(
    texts: Mapping[str, str],
    names: Sequence[str],
    aliases: Mapping[str, str] | None = None,
    listing_fraction: float = LISTING_FRACTION,
) -> dict[str, tuple[str, ...]]:
    """tool name -> evidence files naming it, with listings cut out first.

    A tool is also credited when a file names its WIRE op (`aliases`), because most live runs were
    recorded at the bridge level before the MCP surface existed. Only distinctive wire names count
    (containing an underscore): `get` or `invoke` would match prose in every file. Whole-word match,
    so `vam_core_remove_atom` is not credited for `vam_core_remove_atom_commit`.
    """
    terms: dict[str, list[re.Pattern[str]]] = {n: [_word(n)] for n in names}
    for n, wire in (aliases or {}).items():
        if n in terms and "_" in wire:
            terms[n].append(_word(wire))
    named: dict[str, set[str]] = {}
    for fname, raw in texts.items():
        text = _LISTING_ARRAY.sub("[]", raw)
        hits = {n for n, pats in terms.items() if any(p.search(text) for p in pats)}
        if names and len(hits) >= listing_fraction * len(names):
            continue
        named[fname] = hits
    return {n: tuple(sorted(f for f, hits in named.items() if n in hits)) for n in names}


def read_evidence(directory: Path) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    return {
        p.name: p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(directory.glob("*.json"))
    }


def build_rows(defs: Iterable[ToolDefinition], texts: Mapping[str, str]) -> list[Row]:
    defs = sorted(defs, key=lambda d: d.name)
    published = {d.name for d in defs}
    # A merged tool's members are credited by THEIR wire ops too (a bridge-level run names
    # game_mode, not set_mode): they join the alias table under their own names.
    members = {m: merged for merged, mg in MERGES.items() for m in mg.modes.values()}
    wires = {d.name: effect_of(d.name)[1] for d in defs} | {m: effect_of(m)[1] for m in members}
    # A wire op shared by several tools (audio_output reuses set_param's; a two-call pair shares
    # one) is credited only to the tool NAMED after it and its `_commit` twin: a record naming
    # `set_param` is set_param's run, not audio_output's.
    shared = {w for w in wires.values() if list(wires.values()).count(w) > 1}
    wires = {
        n: w
        for n, w in wires.items()
        if w not in shared or n.removesuffix(_COMMIT_SUFFIX) == f"vam_core_{w}"
    }
    # A merged tool is credited with its members' evidence too (their runs predate the merge).
    index = evidence_index(texts, [d.name for d in defs] + sorted(members), aliases=wires)
    for member, merged in members.items():
        if merged in index:
            index[merged] = tuple(sorted(set(index[merged]) | set(index[member])))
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
                evidence=index[d.name],
            )
        )
    return rows


def _evidence_cell(files: tuple[str, ...]) -> str:
    if not files:
        return "none"
    shown = ", ".join(f"`{f}`" for f in files[:2])
    more = f" +{len(files) - 2}" if len(files) > 2 else ""
    return f"{len(files)}: {shown}{more}"


def render(rows: Sequence[Row]) -> str:
    adapters = sum(1 for r in rows if r.name.startswith("vam_adapter_"))
    # Task 14d: the count includes first-party adapter tools that are published only while their
    # app (VPB) is installed, so a reader without it sees fewer.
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
    return render(build_rows(defs, read_evidence(EVIDENCE_DIR)))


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
