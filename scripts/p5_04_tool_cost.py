# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P5-04 part 1+2: what the published `tools/list` payload actually costs.

WHY THIS EXISTS. SPEC sec 16 required the tool-count figures be "pinned against real client token
budgets" and that was never done -- the cap shipped as a guess and blocked ~11-13 tools' worth of
capability until the user removed it (D-020). This is the measurement that was deferred to, taken
once, on the real surface.

IT MEASURES THE REAL PAYLOAD, not a model of it: `router.hub_tool_definitions()` is the same source
`budget_check.py` counts and the same list the hub publishes, serialised the way MCP sends it
(`name`/`title`/`description`/`inputSchema`/`outputSchema`), with `json.dumps` separators matching a
compact wire encoding.

ON TOKENISERS, STATED RATHER THAN GLOSSED. The acceptance asks for "the client's own tokeniser, not
an estimate". Claude's tokeniser is not available offline and this machine has no API key, so:

* **Characters and bytes are EXACT** and tokeniser-independent. Every before/after comparison in
  part 2 is therefore exact, because the reduction is judged on a delta, not an absolute.
* **Token counts use `tiktoken` (o200k_base) IF it is importable**, and are labelled a PROXY. It
  is a real BPE over the same JSON+English text, not a chars/4 rule of thumb -- but it is OpenAI's,
  not Anthropic's, so the absolute number carries an error the write-up must not hide.
* If `tiktoken` is absent the script still runs and reports characters only, saying so.

Usage: python scripts/p5_04_tool_cost.py [--json <path>]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from vam_mcp.models import ToolDefinition  # noqa: E402
from vam_mcp.router import hub_tool_definitions  # noqa: E402

#: How MCP serialises a tool on the wire. Compact separators: a client counts what is SENT, and
#: pretty-printing would inflate every number with whitespace nobody transmits.
_SEPARATORS = (",", ":")


def _counter() -> tuple[Any, str]:
    """A token counter and what it actually is. Never silently substitutes an estimate."""
    try:
        import tiktoken
    except ImportError:
        return None, "unavailable (characters only)"
    try:
        enc = tiktoken.get_encoding("o200k_base")
    except Exception as exc:  # noqa: BLE001 - a download failure is one reportable outcome
        return None, f"unavailable ({type(exc).__name__}: {exc})"
    return enc, "tiktoken o200k_base -- a PROXY: real BPE, but OpenAI's, not Anthropic's"


def wire_tool(tool: ToolDefinition) -> dict[str, Any]:
    """One tool exactly as `tools/list` publishes it."""
    entry: dict[str, Any] = {
        "name": tool.name,
        "title": tool.title,
        "description": tool.description,
        "inputSchema": tool.input_schema,
    }
    if tool.output_schema is not None:
        entry["outputSchema"] = tool.output_schema
    return entry


@dataclass(frozen=True)
class Part:
    """One field's share of the payload."""

    chars: int
    tokens: int | None


def _measure(text: str, enc: Any) -> Part:
    return Part(chars=len(text), tokens=None if enc is None else len(enc.encode(text)))


def measure(tools: Sequence[ToolDefinition]) -> dict[str, Any]:
    """Per-tool and total cost, BROKEN DOWN so the expensive part is identified, not assumed."""
    enc, tokeniser = _counter()
    payload = json.dumps([wire_tool(t) for t in tools], separators=_SEPARATORS)
    whole = _measure(payload, enc)

    rows: list[dict[str, Any]] = []
    field_chars = {"name": 0, "title": 0, "description": 0, "inputSchema": 0, "outputSchema": 0}
    field_tokens = dict.fromkeys(field_chars, 0)
    for tool in tools:
        entry = wire_tool(tool)
        per_field = {
            key: _measure(
                value if isinstance(value, str) else json.dumps(value, separators=_SEPARATORS), enc
            )
            for key, value in entry.items()
        }
        one = json.dumps(entry, separators=_SEPARATORS)
        row = {
            "name": tool.name,
            "chars": len(one),
            "tokens": None if enc is None else len(enc.encode(one)),
            "fields": {k: {"chars": v.chars, "tokens": v.tokens} for k, v in per_field.items()},
        }
        rows.append(row)
        for key, part in per_field.items():
            field_chars[key] += part.chars
            if part.tokens is not None:
                field_tokens[key] += part.tokens

    rows.sort(key=lambda r: r["chars"], reverse=True)
    return {
        "tokeniser": tokeniser,
        "tools": len(tools),
        "total": {"chars": whole.chars, "tokens": whole.tokens},
        "byField": {
            key: {"chars": field_chars[key], "tokens": None if enc is None else field_tokens[key]}
            for key in field_chars
        },
        "perTool": rows,
    }


def report(data: dict[str, Any]) -> None:
    total = data["total"]
    print(f"tokeniser: {data['tokeniser']}")
    print(f"tools: {data['tools']}")
    tok = "n/a" if total["tokens"] is None else f"{total['tokens']:,}"
    print(f"tools/list payload: {total['chars']:,} chars, {tok} tokens")
    print("\nby field (share of the whole payload):")
    for key, part in sorted(data["byField"].items(), key=lambda kv: -kv[1]["chars"]):
        if part["chars"] == 0:
            continue
        share = 100.0 * part["chars"] / total["chars"]
        ptok = "" if part["tokens"] is None else f", {part['tokens']:,} tokens"
        print(f"  {key:<13} {part['chars']:>7,} chars ({share:4.1f}%){ptok}")
    print("\nten most expensive tools:")
    for row in data["perTool"][:10]:
        rtok = "" if row["tokens"] is None else f" / {row['tokens']:>4,} tok"
        print(f"  {row['name']:<34} {row['chars']:>5,} chars{rtok}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the tools/list payload cost (P5-04).")
    parser.add_argument("--json", help="also write the raw measurement here")
    args = parser.parse_args(list(argv) if argv is not None else None)

    data = measure(hub_tool_definitions())
    report(data)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        print(f"\nraw -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
