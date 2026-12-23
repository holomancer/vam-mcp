# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Mutation harness: break the production code one way at a time and confirm a test notices.

WHY SWEEPS ARE COMMITTED. A sweep run from a throwaway file leaves only a CLAIM ("9/9 killed") that
nobody can re-execute. Written down, it travels with the feature it protects, and anyone can re-run
the exact mutations.

WHAT A SWEEP ANSWERS, and what it does not. It answers "is this behaviour PROTECTED?" -- if the code
can be broken in an obvious way and every test still passes, the tests are describing the code
rather than constraining it. It does NOT measure coverage: a line can be executed by ten tests and
still survive every mutation, which is precisely the case worth knowing about.

THE FIVE RULES, each from a way a sweep can lie to you:

  1. ASSERT A CLEAN BASELINE FIRST. A suite that is already failing kills every mutation for free,
     and reports a perfect score that means nothing.
  2. ONE MUTATION AT A TIME, first occurrence only. Two at once cannot tell you which was noticed;
     replacing every occurrence turns a targeted question into a blunt one.
  3. A MISSING ANCHOR IS AN ERROR, never a silent skip. A `find` string that has drifted out of the
     source prints one fewer line, and the summary still reads "all killed".
  4. A NO-OP MUTATION IS REFUSED. Mutating a file into itself leaves the tests passing, which the
     naive reading calls a survivor and blames on the tests.
  5. RESTORE IN A `finally`, THEN VERIFY. A crashed runner or a Ctrl-C must not leave production
     source mutated on the user's disk -- and if the final run does not match the baseline, every
     result above it is suspect and the sweep says so instead of ending on a tidy summary.

A HAZARD THE RULES CANNOT COVER: a mutant that makes a test HANG hangs the sweep, and the only way
out is a kill that skips rule 5's `finally`, leaving the mutation on disk. So a test under a sweep
must put a DEADLINE on every blocking read -- a withheld message must fail the test, not stall it.
The harness backs that up: each mutant's run is stopped after `TIMEOUT_FACTOR` times the baseline's
run time, never less than `TIMEOUT_FLOOR_S`, its process tree killed and the source restored in the
`finally`, and it is counted KILLED with a TIMEOUT label. A hang is the mutation being noticed --
but the label says a test lacked a deadline, which is worth fixing too.

USAGE
    python scripts/mutate.py sweeps/<name>.json          # run one sweep, exit 1 on any survivor
    python scripts/mutate.py sweeps/<name>.json --list   # print the mutations without running

A SPEC is JSON, committed next to what it protects:

    {
      "command": ["dotnet", "test", "tests/csharp/", "--filter", "FullyQualifiedName~UiTreeTests"],
      "mutations": [
        {"name": "the owner filter stops narrowing",
         "file": "bepinex/UiOps.cs",
         "find": "if (ownerFilterActive)",
         "replace": "if (false)",
         "within": "UiTree"}
      ]
    }

Paths are relative to the repo root. `command` is run from the repo root with the mutation applied;
a NON-ZERO exit means a test failed, which is the mutation being KILLED -- the outcome you want.
A mutant that does not compile fails every test for free, so it is INVALID, not killed, and fails
the sweep: rewrite its `replace`.

`find` must match exactly once, and `within` names the function/method/class it lands in (the
nearest header above it; `python scripts/sweep_context.py --write` fills it). tests/
test_sweep_anchors.py checks both offline, so a refactor that moves the code fails CI instead of
leaving a mutant that silently probes nothing -- or probes the wrong thing.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import subprocess
import sys
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


#: A mutant's run may take this many times the baseline's before it is stopped...
TIMEOUT_FACTOR = 5
#: ...and never less than this: a fast baseline must not turn one slow run into a kill.
TIMEOUT_FLOOR_S = 120


#: Set for every run. `kill_tree` stops a run's whole process tree, and an MSBuild node or the C#
#: compiler server that the run reused could belong to another session's build: so no run starts or
#: reuses one. MSBuild reads environment variables as properties, so `UseSharedCompilation=false`
#: reaches every project the way `-p:` would.
RUN_ENVIRONMENT = {
    "MSBUILDDISABLENODEREUSE": "1",
    "UseSharedCompilation": "false",
    "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
}


class HarnessError(RuntimeError):
    """The sweep cannot be trusted to mean anything -- a dirty baseline, or a malformed spec."""


class MutantTimedOut(Exception):
    """A run went past its spec's `timeout_s` and was stopped. For a mutant: KILLED, by TIMEOUT."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"stopped after {seconds:.0f} s")
        self.seconds = seconds


@dataclass(frozen=True)
class Mutation:
    """One break to introduce. `find` must appear in `file`; only the FIRST occurrence changes."""

    name: str
    file: str
    find: str
    replace: str


@dataclass(frozen=True)
class MutationSpec:
    root: Path
    command: list[str]
    mutations: list[Mutation]
    #: How long one run may take; None (the baseline) is unbounded. `run_sweep` sets it.
    timeout_s: float | None = None


@dataclass
class Outcome:
    """Where every mutation landed. A mutation in NO bucket would be invisible, so `run_sweep`
    puts each into exactly one and a test pins that."""

    killed: list[str] = field(default_factory=list)
    #: The kills that were a run stopped at its timeout (each also in `killed`).
    timed_out: list[str] = field(default_factory=list)
    survived: list[str] = field(default_factory=list)
    #: The mutant does not compile, so a failing run would say nothing about the tests.
    invalid: list[str] = field(default_factory=list)
    #: Anchor missing, file missing, or a no-op replacement -- the sweep could not ASK the question.
    errors: list[str] = field(default_factory=list)
    restored_clean: bool = True

    @property
    def ok(self) -> bool:
        """Every mutation killed, none unanswerable, and the tree back where it started."""
        if self.invalid:
            return False
        return not self.survived and not self.errors and self.restored_clean


#: Runs the spec's command and returns its exit code. Injected so the harness's own tests exercise
#: real file writes and restores WITHOUT paying for a real test run -- the subprocess is the slow,
#: external part, and it is the only part replaced.
Runner = Callable[[MutationSpec], int]


def resolve_command(spec: MutationSpec) -> list[str]:
    """The command with argv[0] resolved against the repo root when it names a file THERE.

    The Python sweep specs name `.venv/Scripts/python.exe`, and on Windows `cwd=` sets the CHILD's
    working directory, NOT the executable search path. Unresolved, the launch fails with a bare
    `FileNotFoundError: [WinError 2] The system cannot find the file specified`, naming neither the
    file nor the spec.

    A name that is not a path under the root (`dotnet`, `pytest`, `git`) is left exactly as it is,
    to be found on PATH -- rewriting those into repo-relative paths would break every spec that
    uses one.
    """
    if not spec.command:
        return []
    candidate = spec.root / spec.command[0]
    if candidate.exists():
        return [str(candidate), *spec.command[1:]]
    return list(spec.command)


#: The first failing test of the LAST real run, printed on the KILLED line. A kill that came from a
#: flaky test rather than from the mutation then names a test that has nothing to do with it.
LAST_FAILURE = ""


def failure_summary(output: str) -> str:
    """The first failing-test line of a pytest or dotnet run, or "" (at most 160 characters)."""
    lines = [line.strip() for line in output.splitlines()]
    for text in lines:
        if text.startswith(("FAILED ", "Failed ", "ERROR ")):
            return text[:160]
    # A broken import stops pytest before any test runs (exit 4): its "E " line names the cause.
    for text in lines:
        if text.startswith("E "):
            return text[:160]
    return ""


#: The C# compile error of the LAST real run, or "": the mutant did not build, so no test ran.
LAST_COMPILE_ERROR = ""

#: A build error as `dotnet test` prints it: <path>(line,col): error CS1002: <text> [<project>].
_CS_ERROR = re.compile(r"([^\\/\n]+\(\d+,\d+\): error CS\d+: .*?)\s+\[.*\.csproj\]$", re.MULTILINE)


def compile_error(command: list[str], output: str) -> str:
    """The first C# compile error of a `dotnet` run, or "". Another command's output is not read:
    a pytest run can print such a line as its test's own finding."""
    found = _CS_ERROR.search(output) if command[:1] == ["dotnet"] else None
    return found[1] if found else ""


def python_compile_error(mutation: Mutation, text: str) -> str:
    """Why the mutated Python file does not compile, or "" (also for any other kind of file)."""
    if not mutation.file.endswith(".py"):
        return ""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text, mutation.file, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as exc:
        return str(exc)
    return ""


def subprocess_runner(spec: MutationSpec) -> int:
    """The real runner: the spec's command, from the repo root, output suppressed.

    Output is captured rather than streamed because a sweep runs the suite once per mutation and
    the failures are EXPECTED -- printing them would bury the one line that matters.
    """
    command = resolve_command(spec)
    try:
        # errors="replace": a test that prints text the console code page lacks (CJK, emoji)
        # must not make the decoder fail and leave stdout None mid-sweep.
        process = subprocess.Popen(
            command,
            cwd=spec.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env={**os.environ, **RUN_ENVIRONMENT},
        )
    except OSError as exc:
        # A traceback here would blame the harness for the spec's command. Name both.
        raise HarnessError(
            f"cannot run {command[0]!r} (from {spec.root}): {exc}. Give a command on PATH, or a "
            "path relative to the repo root."
        ) from exc
    global LAST_FAILURE, LAST_COMPILE_ERROR
    with process:
        try:
            stdout, stderr = process.communicate(timeout=spec.timeout_s)
        except subprocess.TimeoutExpired as exc:
            kill_tree(process)
            LAST_FAILURE = ""
            raise MutantTimedOut(spec.timeout_s or 0.0) from exc
        except BaseException:
            # Ctrl-C (or anything else) mid-run: the run is stopped too, never left reading a
            # tree the `finally` in `run_sweep` is about to restore.
            kill_tree(process)
            raise
    LAST_FAILURE = failure_summary(stdout + "\n" + stderr)
    LAST_COMPILE_ERROR = compile_error(spec.command, stdout + "\n" + stderr)
    return process.returncode


def kill_tree(process: subprocess.Popen[str]) -> str:
    """Stop a run that went past its timeout, with everything it started: a test host left
    holding the output pipes would block the harness as surely as the hang did. Only this run's
    own process tree, by its pid. Returns what it had printed."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    with contextlib.suppress(OSError):
        process.kill()
    try:
        return process.communicate(timeout=30)[0] or ""
    except subprocess.TimeoutExpired:
        # Something it started still holds the output pipes. Said, not leaked.
        _say(f"could not collect the stopped run's output (pid {process.pid}) within 30 s")
        return ""


def mutant_timeout_s(baseline_s: float) -> float:
    """How long a mutant's run may take, from how long the clean baseline took."""
    return float(max(TIMEOUT_FLOOR_S, TIMEOUT_FACTOR * baseline_s))


def _run_mutant(runner: Runner, spec: MutationSpec) -> tuple[bool, bool]:
    """Run a mutant: (killed, by TIMEOUT). A run stopped at its timeout is a kill."""
    try:
        return runner(spec) != 0, False
    except MutantTimedOut:
        return True, True


def load_spec(path: Path, *, root: Path = REPO_ROOT) -> MutationSpec:
    """Read a sweep from JSON, refusing anything half-understood.

    A spec missing its `mutations` would sweep NOTHING and exit 0 -- the most convincing false green
    available, because it looks exactly like a perfect run.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HarnessError(f"{path}: cannot read spec: {exc}") from exc
    if not isinstance(raw, dict):
        raise HarnessError(f"{path}: spec must be a JSON object")

    command = raw.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
        raise HarnessError(f"{path}: 'command' must be a non-empty list of strings")

    entries = raw.get("mutations")
    if not isinstance(entries, list) or not entries:
        raise HarnessError(f"{path}: 'mutations' must be a non-empty list")

    mutations: list[Mutation] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise HarnessError(f"{path}: mutation {index} must be an object")
        missing = [
            k for k in ("name", "file", "find", "replace") if not isinstance(entry.get(k), str)
        ]
        if missing:
            raise HarnessError(f"{path}: mutation {index} is missing {missing}")
        mutations.append(
            Mutation(
                name=entry["name"], file=entry["file"], find=entry["find"], replace=entry["replace"]
            )
        )
    return MutationSpec(root=root, command=command, mutations=mutations)


def run_sweep(
    spec: MutationSpec,
    runner: Runner = subprocess_runner,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> Outcome:
    """Apply each mutation in turn, run the command, restore, and report where each landed."""
    started = clock()
    if runner(spec) != 0:
        raise HarnessError(
            "baseline is NOT clean: the command fails before anything is mutated, so every "
            "mutation would be 'killed' for free. Fix the suite first."
        )
    baseline_s = clock() - started
    spec = dataclasses.replace(spec, timeout_s=mutant_timeout_s(baseline_s))
    _say(f"baseline took {baseline_s:.0f} s; a run is stopped after {spec.timeout_s:.0f} s")

    outcome = Outcome()
    for mutation in spec.mutations:
        target = spec.root / mutation.file
        try:
            original = target.read_text(encoding="utf-8")
        except OSError:
            outcome.errors.append(mutation.name)
            _say(f"ERROR    | {mutation.name} | no such file: {mutation.file}")
            continue

        if mutation.find not in original:
            outcome.errors.append(mutation.name)
            _say(f"ERROR    | {mutation.name} | anchor not found in {mutation.file}")
            continue

        mutated = original.replace(mutation.find, mutation.replace, 1)
        if mutated == original:
            # Rule 4. Reached when `replace` equals `find`; the tests would pass and the naive
            # reading would call that a survivor.
            outcome.errors.append(mutation.name)
            _say(f"ERROR    | {mutation.name} | replacement changes nothing")
            continue

        broken = python_compile_error(mutation, mutated)
        if broken:
            outcome.invalid.append(mutation.name)
            _say(f"INVALID  | {mutation.name} | does not compile: {broken}")
            continue

        global LAST_FAILURE, LAST_COMPILE_ERROR
        LAST_COMPILE_ERROR = ""
        LAST_FAILURE = ""  # an injected runner never sets it: no stale name from an earlier run
        try:
            _write(target, mutated)
            failed, timed_out = _run_mutant(runner, spec)
        finally:
            # Rule 5. Production source on the user's disk -- restored whatever happened above,
            # including a KeyboardInterrupt.
            _write(target, original)

        if failed and timed_out:
            outcome.killed.append(mutation.name)
            outcome.timed_out.append(mutation.name)
            _say(f"KILLED   | {mutation.name} | TIMEOUT after {spec.timeout_s:.0f} s")
        elif failed and LAST_COMPILE_ERROR:
            outcome.invalid.append(mutation.name)
            _say(f"INVALID  | {mutation.name} | does not compile: {LAST_COMPILE_ERROR}")
        elif failed:
            outcome.killed.append(mutation.name)
            _say(f"KILLED   | {mutation.name}" + (f" | by {LAST_FAILURE}" if LAST_FAILURE else ""))
        else:
            outcome.survived.append(mutation.name)
            _say(f"SURVIVED | {mutation.name}")

    # A restore check that hangs is a failed one: the tree is not shown to be where it started.
    outcome.restored_clean = _run_mutant(runner, spec) == (False, False)
    if not outcome.restored_clean:
        _say(
            "!! RESTORE CHECK FAILED: the suite does not pass with every mutation reverted. The "
            "tree is not where it started, so every result above is suspect."
        )
    return outcome


def _write(path: Path, text: str) -> None:
    # newline="" so a restore is byte-identical on Windows: the default would rewrite "\n" as
    # "\r\n" and leave every swept file "modified" in git.
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _say(message: str) -> None:
    print("[mutate] " + message, flush=True)


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help"}:
        print(__doc__)
        return 0 if argv else 2

    spec_path = Path(argv[0])
    if not spec_path.is_absolute():
        spec_path = REPO_ROOT / spec_path
    spec = load_spec(spec_path)

    if "--list" in argv[1:]:
        for mutation in spec.mutations:
            print(f"  {mutation.name}  ({mutation.file})")
        print(f"--- {len(spec.mutations)} mutation(s); command: {' '.join(spec.command)} ---")
        return 0

    _say(f"{len(spec.mutations)} mutation(s) | {' '.join(spec.command)}")
    outcome = run_sweep(spec)
    total = len(spec.mutations)
    timeouts = f" ({len(outcome.timed_out)} by TIMEOUT)" if outcome.timed_out else ""
    _say(
        f"--- {len(outcome.killed)}/{total} killed{timeouts}"
        f" | survived: {', '.join(outcome.survived) or 'none'}"
        f" | invalid: {', '.join(outcome.invalid) or 'none'}"
        f" | errors: {', '.join(outcome.errors) or 'none'} ---"
    )
    if outcome.survived:
        _say(
            "A SURVIVOR means the code was broken and every test in THIS COMMAND still passed. "
            "TWO CAUSES, and they mean opposite things: (1) the behaviour is genuinely unprotected "
            "-- add the test that should have failed, or, if it truly cannot be killed, say so IN "
            "THE CODE next to the behaviour; or (2) THE SWEEP IS MIS-SCOPED -- the test that "
            "protects it lives in a file this command does not run. Check (2) first by re-running "
            "the one mutation against the wider suite: a sweep that quietly excludes the guard it "
            "is meant to probe reports a hole that is not there, which costs trust in every other "
            "line above."
        )
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except HarnessError as exc:
        _say("ABORTED: " + str(exc))
        sys.exit(2)
