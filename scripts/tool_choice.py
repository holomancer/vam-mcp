# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Tool-choice eval: given only the tool list, does a fresh agent reach for the right tool?

Each phrasing in evals/tool_choice.json is given to a headless Claude Code session (`claude -p`)
with ONLY the stand-in vam server (scripts/tool_choice_server.py): the real tool list and
instructions, but no call ever runs, so this needs no VaM. It calls a model, which costs money:
read evals/README.md first.

The ANSWER is the agent's first vam call that is not

- a discovery tool (DISCOVERY),
- a look-around read (LOOK_AROUND), unless the phrasing lists it in `counts` (a read that IS the
  classic wrong pick for that phrasing), or
- a prudent preparation step (PREP: take the lease, take a checkpoint, confirm an item exists),

and the expected tool always counts, whichever of these it is. A call through vam_invoke counts as
the tool it names. A phrasing that expects a merged tool names its `mode` too, because freeze and
unfreeze are different answers. The majority of a phrasing's runs decides it.

A phrasing's `state` is merged into what the stand-in's get_state answers, for a request that only
makes sense in that state ("let the scene move again" needs a frozen scene).

    python scripts/tool_choice.py [--only p01 p07] [--runs 3]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script: make `scripts` importable from the checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.mutate import kill_tree

ROOT = Path(__file__).resolve().parents[1]
PHRASINGS = ROOT / "evals" / "tool_choice.json"
SERVER = ROOT / "scripts" / "tool_choice_server.py"
#: Where both evals write; git ignores it.
EVIDENCE = ROOT / "live-evidence"

MODEL = "sonnet"
PREFIX = "mcp__vam__"
MAX_TURNS = 10
#: The pass mark: this many right of this many phrasings (scaled when fewer ran).
PASS = (28, 30)

#: Finding out what the server offers is not an answer.
DISCOVERY = frozenset({"vam_health", "vam_list_tools", "vam_list_capabilities"})

#: Reads an agent makes to orient itself before acting (does the atom exist, where is the hip,
#: what is on screen).
LOOK_AROUND = frozenset(
    {
        "vam_core_list_atoms",
        "vam_core_get_state",
        "vam_core_describe_atom",
        "vam_core_get_transform",
        "vam_core_list_plugins",
        "vam_core_worn_items",
        "vam_core_ui_tree",
        "vam_core_list_body_parts",
        "vam_core_vam_log",
    }
)

#: Steps the server's own guidance recommends before acting. Scoring them as the answer would
#: reward tool descriptions that drop safety advice.
PREP = frozenset({"vam_lease", "vam_core_checkpoint", "vam_find_content"})

#: Kept from the parent environment although it starts with CLAUDE: Claude Code on Windows can
#: need the git-bash path.
KEEP_ENV = frozenset({"CLAUDE_CODE_GIT_BASH_PATH"})


@dataclass(frozen=True)
class Call:
    """One vam call: the tool (vam_invoke resolved to its target) and its `mode` argument."""

    tool: str
    mode: str | None = None

    def __str__(self) -> str:
        return self.tool if self.mode is None else f"{self.tool}[{self.mode}]"


@dataclass
class RunResult:
    calls: list[Call] = field(default_factory=list)
    error: str | None = None
    model: str | None = None


# -------------------------------------------------------------------- the transcript and the agent
def events(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    """The JSON objects in a `claude -p` stream-json transcript; other lines are skipped."""
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict):
            yield ev


def vam_call(block: dict[str, Any]) -> Call | None:
    """A transcript's tool_use block as a vam call, or None for another server's tool."""
    name = str(block.get("name", ""))
    if not name.startswith(PREFIX):
        return None
    name = name[len(PREFIX) :]
    args = block.get("input")
    args = args if isinstance(args, dict) else {}
    if name == "vam_invoke" and args.get("name"):
        name = str(args["name"])
        inner = args.get("arguments")
        args = inner if isinstance(inner, dict) else {}
    mode = args.get("mode")
    return Call(name, str(mode) if mode is not None else None)


def vam_calls(lines: Iterable[str]) -> list[Call]:
    """Every non-discovery vam call in a transcript, in order."""
    calls: list[Call] = []
    for ev in events(lines):
        message = ev.get("message")
        if ev.get("type") != "assistant" or not isinstance(message, dict):
            continue
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                call = vam_call(block)
                if call is not None and call.tool not in DISCOVERY:
                    calls.append(call)
    return calls


def resolved_model(lines: Iterable[str]) -> str | None:
    """The model id the CLI actually ran (the stream's init event), not the alias asked for."""
    for ev in events(lines):
        if ev.get("type") == "system" and ev.get("subtype") == "init" and ev.get("model"):
            return str(ev["model"])
    return None


def find_claude(given: str | None) -> str | None:
    return given or shutil.which("claude")


def child_env(parent: Mapping[str, str]) -> dict[str, str]:
    """The agent's environment: not that of a Claude Code session this runs in, nor a hub's."""
    return {
        k: v for k, v in parent.items() if k in KEEP_ENV or not k.startswith(("CLAUDE", "VAM_MCP_"))
    }


def checkout_version() -> str:
    """The commit that ran, with `-dirty` when tracked files differ from it."""
    out = subprocess.run(
        ["git", "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )  # fmt: skip
    return out.stdout.strip()


# ----------------------------------------------------------------------------------------- scoring
def answer(calls: list[Call], expected: Call, counts: Iterable[str] = ()) -> str | None:
    """The agent's choice: its first call that is neither a look-around read nor a prep step,
    unless that call is the expected tool or one the phrasing `counts`. The mode is part of the
    choice only when the phrasing expects one."""
    counted = {*counts, expected.tool}
    for call in calls:
        if call.tool in counted or call.tool not in LOOK_AROUND | PREP:
            return str(call if expected.mode is not None else Call(call.tool))
    return None


def majority(answers: list[str | None]) -> str | None:
    """The answer given by more than half the runs, or None (no majority, or none chosen)."""
    if not answers:
        return None
    top, count = Counter(answers).most_common(1)[0]
    return top if count * 2 > len(answers) else None


def score(cases: list[dict[str, Any]], runs: dict[str, list[list[Call]]]) -> dict[str, Any]:
    """Each run's answer, and the majority per phrasing, against the expected tool."""
    misses = []
    for case in cases:
        want = Call(case["tool"], case.get("mode"))
        answers = [answer(calls, want, case.get("counts", ())) for calls in runs[case["id"]]]
        if majority(answers) != str(want):
            misses.append({"id": case["id"], "expected": str(want), "answers": answers})
    return {"correct": len(cases) - len(misses), "total": len(cases), "misses": misses}


def passed(result: dict[str, Any]) -> bool:
    """The pass mark, scaled to how many phrasings ran."""
    need, of = PASS
    return bool(result["total"]) and result["correct"] * of >= need * result["total"]


# -------------------------------------------------------------------------------------- the runner
def command(claude: str, prompt: str, cfg: Path, budget: float) -> list[str]:
    return [
        claude, "-p", prompt,
        "--model", MODEL,
        "--output-format", "stream-json", "--verbose",
        # No user settings: the user's plugins, hooks and permission rules stay out.
        "--setting-sources", "project",
        # Of Claude Code's own tools only the one that loads the vam tools: a question about VaM
        # must be answered THROUGH the MCP server.
        "--tools", "ToolSearch",
        "--strict-mcp-config", "--mcp-config", str(cfg),
        "--allowedTools", "mcp__vam",
        "--max-turns", str(MAX_TURNS),
        "--max-budget-usd", str(budget),
    ]  # fmt: skip


def run_claude(command: list[str], workdir: Path, timeout: float) -> tuple[str, bool, str | None]:
    """(what the agent printed, whether it ran to its end, what went wrong). An agent that is
    stopped, by the timeout or by Ctrl+C, is stopped with everything it started."""
    try:
        process = subprocess.Popen(
            command, cwd=workdir, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", env=child_env(os.environ),
        )  # fmt: skip
    except OSError as exc:
        return "", False, f"could not start claude: {exc}"
    with process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            return kill_tree(process), False, f"timed out after {timeout:g}s"
        except BaseException:
            kill_tree(process)
            raise
    code = process.returncode
    return stdout, True, f"exit {code}: {stderr[-800:]}" if code else None


def server_config(state: dict[str, str] | None) -> dict[str, Any]:
    """The stand-in's MCP server entry; `state` is the phrasing's premise for get_state."""
    args = [str(SERVER)]
    if state:
        args += ["--state", json.dumps(state)]
    return {"command": sys.executable, "args": args}


def run_once(
    claude: str,
    prompt: str,
    transcript: Path,
    budget: float,
    *,
    timeout: float = 600,
    state: dict[str, str] | None = None,
) -> RunResult:
    """One fresh agent on one phrasing. A failed or timed-out run is RECORDED as an error, never
    read as "no choice"."""
    workdir = Path(tempfile.mkdtemp(prefix="tool_choice_"))
    try:
        cfg = workdir / "mcp.json"
        cfg.write_text(json.dumps({"mcpServers": {"vam": server_config(state)}}), encoding="utf-8")
        stdout, ended, error = run_claude(command(claude, prompt, cfg, budget), workdir, timeout)
        transcript.write_text(stdout, encoding="utf-8")
        lines = stdout.splitlines()
        result = RunResult(vam_calls(lines), None, resolved_model(lines))
        if not ended or not result.calls:
            result.error = error
        return result
    finally:
        # A timed-out agent's server can hold the folder a moment longer.
        shutil.rmtree(workdir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--claude", help="path to the Claude Code CLI (default: claude on PATH)")
    ap.add_argument("--only", nargs="+", metavar="ID", help="run only these phrasings")
    ap.add_argument("--runs", type=int, default=3, help="agent runs per phrasing (default 3)")
    ap.add_argument("--workers", type=int, default=4, help="agents at a time (default 4)")
    ap.add_argument("--budget", type=float, default=0.5, help="USD cap per run (default 0.5)")
    args = ap.parse_args(argv)

    cases = json.loads(PHRASINGS.read_text(encoding="utf-8"))["phrasings"]
    if unknown := set(args.only or []) - {c["id"] for c in cases}:
        ap.error(f"no such phrasing: {', '.join(sorted(unknown))}")
    claude = find_claude(args.claude)
    if claude is None:
        print("claude CLI not found: pass --claude <path to claude.exe>", file=sys.stderr)
        return 2
    cases = [c for c in cases if not args.only or c["id"] in args.only]
    when = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    transcripts = EVIDENCE / f"tool-choice-{when}-transcripts"
    transcripts.mkdir(parents=True)

    def job(item: tuple[dict[str, Any], int]) -> tuple[str, RunResult]:
        case, i = item
        path = transcripts / f"{case['id']}-{i}.jsonl"
        result = run_once(claude, case["prompt"], path, args.budget, state=case.get("state"))
        print(f"{case['id']} run {i}: {result.error or [str(c) for c in result.calls]}", flush=True)
        return case["id"], result

    results: dict[str, list[RunResult]] = {c["id"]: [] for c in cases}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for cid, result in pool.map(job, [(c, i) for c in cases for i in range(args.runs)]):
            results[cid].append(result)

    runs = {cid: [r.calls for r in rs] for cid, rs in results.items()}
    errors = {
        cid: found for cid, rs in results.items() if (found := [r.error for r in rs if r.error])
    }
    scored = score(cases, runs)
    report = {
        "when": when,
        "commit": checkout_version(),
        "model": MODEL,
        "models_resolved": sorted({r.model for rs in results.values() for r in rs if r.model}),
        "runs_per_phrasing": args.runs,
        "run_errors": errors,
        **scored,
        "passed": passed(scored),
        "calls": {cid: [[str(c) for c in calls] for calls in rs] for cid, rs in runs.items()},
    }
    out = EVIDENCE / f"tool-choice-{when}.json"
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    word = "PASS" if report["passed"] else "FAIL"
    print(f"{scored['correct']}/{scored['total']} ({word}); report: {out}")
    if errors:
        print(f"RUN ERRORS (the eval failed there, not the agent): {errors}")
    return 1 if errors or not report["passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
