# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One-off move for pre-launch spec 6a (Task 9 step 3): the bridge's op switch -> one registry.

Reads `VamMcpBridge.Dispatch`'s `switch` and the `BatchableTools` allow-list from
bepinex/VamMcpBridge.cs, writes bepinex/OpRegistry.cs (one `Op` per case: wire name, batch flag,
handler -- the case's own return expression, unchanged but for naming the instance), and replaces
the switch and the list with registry lookups. Kept in the repository so the review can re-run it
against the pre-move source and compare.

Usage: python scripts/extract_op_registry.py
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BRIDGE = REPO / "bepinex" / "VamMcpBridge.cs"
OUT = REPO / "bepinex" / "OpRegistry.cs"

#: The comments that stood in the BatchableTools list, moved onto the entry each one explains.
BATCH_NOTES = {
    "engagement": [
        "NOT batchable: sync for a single read but a coroutine for mode=window (like",
        "`transform`); published only as sample's engagement metric (D-039).",
    ],
    "get_state": [
        "P1-10: one bounded synchronous pass over VaM state, no coroutine, no frame waits.",
    ],
    "list_body_parts": [
        "P4-20: the reads a live OBSERVER wants in one frame (with audio_info, worn_items,",
        "diagnose_scene and list_plugins beside it). Each is one bounded pass with no",
        "coroutine and no frame waits, so none can register a pending reply that would answer",
        "over the batch's request id. `list_body_parts` is the one that motivated batching at",
        "all: sampling a contact geometry means reading two atoms' body parts AT ONE INSTANT,",
        "which N round trips cannot give you.",
    ],
    "vam_log": ["VaM's message/error log: one synchronous read of two strings and two counts."],
    "pose_snapshot": [
        "P7-06: one bounded synchronous pass, read only -- and batching it is what gives TWO",
        "people's poses at the same instant, the input a contact pose needs.",
    ],
    "joint_limits": ["P7-08: one synchronous pass over the physics model, read only."],
    "batch": [
        "The request id reaches only the batched ops, all synchronous (the batch flag), which",
        "never use it: a batch answers in this frame. An async op that slipped onto the list",
        "would use it, and BatchOp's backstop reports that case.",
    ],
    "transform": [
        "NOT batchable: it is the wire op for BOTH get_transform (sync) and set_transform",
        "(multi-frame). Admitting it for the read would admit the async write, whose deferred",
        "reply would answer over the BATCH's request id. The batch flag is the bridge's",
        "INDEPENDENT guard against a mistaken hub, so the read is excluded hub-side instead.",
    ],
}

HEADER = """// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Pre-launch spec 6a (Task 9 step 3): every op the bridge answers, declared in ONE place -- its
// wire name, whether it may travel inside a `batch`, and the handler that runs it. Dispatch and
// BatchOp both read this table; there is no second list to keep in step with it.
//
// Moved from the `switch` in VamMcpBridge.Dispatch and the BatchableTools allow-list by
// scripts/extract_op_registry.py. The handlers are unchanged: each entry calls exactly what its
// `case` returned. The allow-list's comments sit on the entries they explain, reworded to fit.
using System;
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        /// <summary>One bridge op: its wire name, whether a batch may carry it, and its
        /// handler (the bridge instance, the op's arguments, the request id).</summary>
        sealed class Op
        {
            public readonly string Name;
            public readonly bool Batchable;
            public readonly Func<VamMcpBridge, JSONNode, string, JSONNode> Run;

            public Op(
                string name, bool batchable, Func<VamMcpBridge, JSONNode, string, JSONNode> run)
            {
                Name = name;
                Batchable = batchable;
                Run = run;
            }
        }

        /// <summary>
        /// P2-09: `batchable` is an ALLOW-list flag, not a deny-list of async ops, and the
        /// direction matters: a deny-list fails OPEN the day someone adds a new async op and
        /// forgets to list it, whereas an op declared `false` is simply not batchable until someone
        /// decides it is. Deliberately narrow -- the synchronous read/write primitives a composite
        /// actually bursts, not every op that happens to be synchronous today. The batchable ops
        /// come first, as the allow-list did.
        /// </summary>
        static readonly Op[] Ops = {
"""

FOOTER = """        };

        /// <summary>The registry by wire name. Built once; a name declared twice fails here, at
        /// type load (which would stop the plugin loading in VaM), so OpRegistryTests catches it
        /// before it can ship, and the exception names the op.</summary>
        static readonly Dictionary<string, Op> OpsByName = IndexOps(Ops);

        static Dictionary<string, Op> IndexOps(Op[] ops)
        {
            var byName = new Dictionary<string, Op>(StringComparer.Ordinal);
            for (int i = 0; i < ops.Length; i++)
            {
                if (byName.ContainsKey(ops[i].Name))
                    throw new InvalidOperationException(
                        "vam-mcp op registry: '" + ops[i].Name + "' is declared twice");
                byName.Add(ops[i].Name, ops[i]);
            }
            return byName;
        }

        static Op FindOp(string tool)
        {
            Op op;
            return tool != null && OpsByName.TryGetValue(tool, out op) ? op : null;
        }
    }
}
"""

_BATCH_LIST = "        static readonly string[] BatchableTools = {"


def _batch_list_span(src: str) -> tuple[int, int]:
    """The BatchableTools field with its doc comment, and the blank line after it."""
    k = src.index(_BATCH_LIST)
    start = src.rindex("        /// <summary>", 0, k)
    end = src.index("        };\n", k) + len("        };\n\n")
    return start, end


def main() -> None:
    src = BRIDGE.read_text(encoding="utf-8")
    fn = src.index("        JSONNode Dispatch(JSONNode payload")
    if "            switch (tool)\n" not in src[fn : fn + 2000]:
        raise SystemExit(
            "VamMcpBridge.Dispatch has no switch: already moved. Run this against the pre-move "
            "source (git checkout 651a92d -- bepinex/VamMcpBridge.cs)."
        )
    start = src.index("            switch (tool)\n", fn)
    end = src.index("            }\n        }\n", src.index("                default:", start))
    end += len("            }\n")
    cases = re.findall(r'case "([^"]+)":([^\n]*)\n\s+return ([^;]+);', src[start:end])
    # Every label must become an entry: a stacked label or a block body would not match above.
    labels = re.findall(r'case "([^"]+)":', src[start:end])
    if len(labels) != len(cases):
        raise SystemExit(f"{len(labels)} case labels but {len(cases)} single-return cases")
    b_start, b_end = _batch_list_span(src)
    body = re.sub(r"//[^\n]*", "", src[src.index(_BATCH_LIST) : b_end])
    batch_order = re.findall(r'"([^"]+)"', body)
    batchable = set(batch_order)
    missing = batchable - {n for n, _, _ in cases}
    assert not missing, missing
    # The batchable ops first, in the allow-list's own order (so it still reads as one block, and
    # the surface snapshot's `wire_ops_batchable` keeps its order); then the rest in switch order.
    cases.sort(key=lambda c: batch_order.index(c[0]) if c[0] in batchable else len(batch_order))
    lines = []
    for name, comment, expr in cases:
        call = re.sub(r"\bargs\b", "a", expr)
        call = re.sub(r"\brequestId\b", "id", call)
        call = re.sub(r"^(\w+)\(", r"b.\1(", call)  # the handler is an instance method
        if comment.strip():
            lines.append("            " + comment.strip())
        lines += ["            // " + text for text in BATCH_NOTES.get(name, [])]
        flag = "true" if name in batchable else "false"
        lines.append(f'            new Op("{name}", {flag}, (b, a, id) => {call}),')
    OUT.write_bytes((HEADER + "\n".join(lines) + "\n" + FOOTER).encode("utf-8"))

    dispatch = (
        "            Op op = FindOp(tool);\n"
        "            if (op != null) return op.Run(this, args, requestId);\n"
        "            // G-012: the VPB tag adapter's wire ops carry their full tool names.\n"
        "            JSONNode vpbTags = VpbTagDispatch(tool, args);\n"
        "            if (vpbTags != null) return vpbTags;\n"
        '            return Err("indeterminate", "unknown tool \'" + tool + "\'");\n'
    )
    src = src[:start] + dispatch + src[end:]
    b_start, b_end = _batch_list_span(src)
    src = src[:b_start] + src[b_end:]
    old = (
        "            for (int i = 0; i < BatchableTools.Length; i++)\n"
        "                if (BatchableTools[i] == tool) return true;\n"
        "            return false;\n"
    )
    assert src.count(old) == 1
    new = "            Op op = FindOp(tool);\n            return op != null && op.Batchable;\n"
    BRIDGE.write_bytes(src.replace(old, new).encode("utf-8"))
    print(f"moved {len(cases)} ops ({len(batchable)} batchable) into {OUT.name}")


if __name__ == "__main__":
    main()
