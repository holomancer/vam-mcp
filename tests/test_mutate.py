# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`scripts/mutate.py` -- the mutation harness, made repeatable.

WHY IT EXISTS. Every mutation sweep this project has run lived in a throwaway script and is gone.
The strongest check in the repo -- "break the production code one way at a time and confirm a test
notices" -- was therefore a HABIT, reproducible only by whoever remembered to do it, and a future
reader inherits the CLAIM with no way to re-execute it. A committed harness turns it into something
anyone can run and CI could gate on.

WHY THE HARNESS ITSELF NEEDS TESTS, and why they are the paranoid kind. A broken mutation tool is
worse than none: it reports KILLED for mutations it never applied, and a green sweep is exactly the
evidence someone will quote to justify shipping. So the properties asserted here are the ones whose
failure would produce a FALSE GREEN --

  * a dirty baseline must abort before anything is mutated (a suite already failing kills every
    mutation for free);
  * a `find` string that is not in the file is an ERROR, never a silent skip -- a skipped mutation
    that prints nothing reads as one that was killed;
  * a `replace` identical to `find` is refused, because a mutation that changes nothing proves
    nothing about the tests that survive it;
  * the file is restored even when the runner raises, and the restore is VERIFIED -- a harness that
    leaves production code mutated poisons every run after it, including the human's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.mutate import (
    HarnessError,
    Mutation,
    MutationSpec,
    Outcome,
    load_spec,
    resolve_command,
    run_sweep,
    subprocess_runner,
)


def _spec(tmp_path: Path, *mutations: Mutation) -> MutationSpec:
    return MutationSpec(root=tmp_path, command=["pretend"], mutations=list(mutations))


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


# --- the baseline gate ---------------------------------------------------------------------------


def test_a_DIRTY_baseline_aborts_before_anything_is_mutated() -> None:
    # A suite that is already failing kills every mutation for free, so a sweep run on top of one
    # reports a perfect score that means nothing at all. Abort, and say which it was.
    calls: list[str] = []

    def runner(_: MutationSpec) -> int:
        calls.append("run")
        return 1  # the baseline itself fails

    spec = MutationSpec(root=Path("."), command=["pretend"], mutations=[])
    with pytest.raises(HarnessError, match="baseline"):
        run_sweep(spec, runner)
    assert calls == ["run"]  # it stopped at the baseline rather than sweeping


def test_the_baseline_is_run_ONCE_not_per_mutation(tmp_path: Path) -> None:
    # Cheap to get wrong, and expensive: this suite's baseline is ~1s in python and ~15s in C#, so
    # a per-mutation baseline would triple the cost of every sweep for no information.
    path = _write(tmp_path, "prod.py", "value = 1\n")
    runs: list[str] = []

    def runner(_: MutationSpec) -> int:
        runs.append(path.read_text(encoding="utf-8"))
        return 0 if runs[-1] == "value = 1\n" else 1

    spec = _spec(
        tmp_path,
        Mutation(name="a", file="prod.py", find="value = 1", replace="value = 2"),
        Mutation(name="b", file="prod.py", find="value = 1", replace="value = 3"),
    )
    result = run_sweep(spec, runner)
    # baseline + one run per mutation + the restore check = 4
    assert len(runs) == 4
    assert result.killed == ["a", "b"]


# --- what a mutation must be ---------------------------------------------------------------------


def test_an_ANCHOR_THAT_IS_NOT_THERE_is_an_error_not_a_silent_skip(tmp_path: Path) -> None:
    # The failure mode this exists for: a `find` string that has drifted out of the source. A
    # harness that skips it quietly prints one fewer line, and the summary still reads "all killed".
    _write(tmp_path, "prod.py", "value = 1\n")
    spec = _spec(
        tmp_path, Mutation(name="stale", file="prod.py", find="value = 99", replace="value = 2")
    )
    result = run_sweep(spec, lambda _: 0)
    assert result.errors == ["stale"]
    assert result.killed == []
    assert not result.ok


def test_a_NO_OP_mutation_is_refused(tmp_path: Path) -> None:
    # "Mutate" a file into exactly itself and every test passes -- which the naive reading calls a
    # SURVIVOR and blames on the tests. The mutation proved nothing; refuse it at the source.
    _write(tmp_path, "prod.py", "value = 1\n")
    spec = _spec(
        tmp_path, Mutation(name="noop", file="prod.py", find="value = 1", replace="value = 1")
    )
    result = run_sweep(spec, lambda _: 0)
    assert result.errors == ["noop"]
    assert result.survived == []


def test_a_MISSING_FILE_is_an_error(tmp_path: Path) -> None:
    spec = _spec(tmp_path, Mutation(name="gone", file="nope.py", find="a", replace="b"))
    result = run_sweep(spec, lambda _: 0)
    assert result.errors == ["gone"]


def test_only_the_FIRST_occurrence_is_replaced(tmp_path: Path) -> None:
    # One mutation should change ONE thing. Replacing every occurrence turns a targeted question
    # ("does anything notice this branch flipping?") into a blunt one, and a test that fails
    # somewhere else entirely then reads as a kill.
    path = _write(tmp_path, "prod.py", "x = 1\ny = 1\n")
    seen: list[str] = []

    def runner(_: MutationSpec) -> int:
        text = path.read_text(encoding="utf-8")
        seen.append(text)
        # A clean baseline is the harness's own precondition, so this has to model a real suite:
        # passing on the original, failing on the mutant. An always-failing stub aborts the sweep --
        # which is the harness refusing an incoherent test, and it did exactly that here.
        return 0 if text == "x = 1\ny = 1\n" else 1

    spec = _spec(tmp_path, Mutation(name="one", file="prod.py", find="= 1", replace="= 2"))
    run_sweep(spec, runner)
    assert seen[1] == "x = 2\ny = 1\n"


# --- restoration, which is the part that must never fail -----------------------------------------


def test_the_file_is_restored_after_each_mutation(tmp_path: Path) -> None:
    path = _write(tmp_path, "prod.py", "value = 1\n")
    spec = _spec(
        tmp_path,
        Mutation(name="a", file="prod.py", find="value = 1", replace="value = 2"),
        Mutation(name="b", file="prod.py", find="value = 1", replace="value = 3"),
    )
    run_sweep(spec, lambda s: 0 if _unmutated(s) else 1)
    assert path.read_text(encoding="utf-8") == "value = 1\n"


def test_the_file_is_restored_even_when_the_RUNNER_RAISES(tmp_path: Path) -> None:
    # Ctrl-C, a crashed test host, a bug in the runner -- all leave the working tree MUTATED unless
    # the restore is in a `finally`. That is production source on the user's disk, and the next
    # thing they run would be testing code nobody wrote.
    path = _write(tmp_path, "prod.py", "value = 1\n")

    def runner(_: MutationSpec) -> int:
        raise KeyboardInterrupt

    spec = _spec(
        tmp_path, Mutation(name="a", file="prod.py", find="value = 1", replace="value = 2")
    )
    with pytest.raises(KeyboardInterrupt):
        run_sweep(spec, runner)
    assert path.read_text(encoding="utf-8") == "value = 1\n"


def test_a_RAISING_runner_is_never_counted_as_a_KILL(tmp_path: Path) -> None:
    """FOUND BY THE HARNESS RUNNING ON ITSELF, and it is the hole that mattered most.

    A mutation replacing the `finally` with `except BaseException: failed = True` SURVIVED every
    other test here. The KeyboardInterrupt test above could not see it: the mutant still restores
    the file, and the interrupt still escapes -- just from the restore CHECK a few lines later
    instead of from the mutation. Same observable outcome, different mechanism.

    What the mutant really does is turn a CRASHED RUNNER into a kill. A test host that dies on every
    mutation would then report a perfect sweep, which is the exact false green this harness exists
    to prevent -- and it would be quoted as evidence. So: a runner that raises ONCE, then behaves.
    The real code propagates; the mutant records a kill and carries on.
    """
    _write(tmp_path, "prod.py", "value = 1\n")
    state = {"raised": False}

    def runner(spec: MutationSpec) -> int:
        if not _unmutated(spec) and not state["raised"]:
            state["raised"] = True
            raise RuntimeError("the test host crashed")
        return 0 if _unmutated(spec) else 1

    spec = _spec(
        tmp_path,
        Mutation(name="a", file="prod.py", find="value = 1", replace="value = 2"),
        Mutation(name="b", file="prod.py", find="value = 1", replace="value = 3"),
    )
    with pytest.raises(RuntimeError, match="crashed"):
        run_sweep(spec, runner)
    # ...and the file is STILL restored, which is the `finally` doing both jobs at once.
    assert (tmp_path / "prod.py").read_text(encoding="utf-8") == "value = 1\n"


def test_a_FAILED_RESTORE_is_reported_LOUDLY(tmp_path: Path) -> None:
    # The sweep re-runs the suite at the end. If that final run does not match the baseline, the
    # tree is not back where it started -- and every result printed above it is suspect. Say so
    # rather than ending on a tidy summary.
    _write(tmp_path, "prod.py", "value = 1\n")
    state = {"runs": 0}

    def runner(_: MutationSpec) -> int:
        state["runs"] += 1
        if state["runs"] == 1:
            return 0  # clean baseline
        return 1  # ...and never clean again, including the restore check

    spec = _spec(
        tmp_path, Mutation(name="a", file="prod.py", find="value = 1", replace="value = 2")
    )
    result = run_sweep(spec, runner)
    assert not result.restored_clean
    assert not result.ok


# --- the verdict ----------------------------------------------------------------------------------


def test_a_SURVIVOR_makes_the_sweep_fail(tmp_path: Path) -> None:
    # The whole point. A mutation nothing notices means the behaviour is unprotected, and the exit
    # code has to carry that or CI cannot gate on it.
    _write(tmp_path, "prod.py", "value = 1\n")
    spec = _spec(
        tmp_path, Mutation(name="unnoticed", file="prod.py", find="value = 1", replace="value = 2")
    )
    result = run_sweep(spec, lambda _: 0)  # tests pass even mutated
    assert result.survived == ["unnoticed"]
    assert not result.ok


def test_every_mutation_KILLED_and_a_clean_restore_is_the_only_way_to_pass(tmp_path: Path) -> None:
    _write(tmp_path, "prod.py", "value = 1\n")
    spec = _spec(
        tmp_path, Mutation(name="a", file="prod.py", find="value = 1", replace="value = 2")
    )
    result = run_sweep(spec, lambda s: 0 if _unmutated(s) else 1)
    assert result.ok
    assert result.killed == ["a"]
    assert result.restored_clean


def _unmutated(spec: MutationSpec) -> bool:
    return (spec.root / "prod.py").read_text(encoding="utf-8") == "value = 1\n"


# --- launching the command ------------------------------------------------------------------------


def test_a_RELATIVE_interpreter_is_resolved_against_the_repo_root(tmp_path: Path) -> None:
    """Found by running the harness, not by reasoning about it.

    Every CI gate in this repo names `.venv/Scripts/python.exe`, so that is what a spec will say --
    and on Windows `subprocess.run(cwd=...)` applies cwd to the CHILD's working directory, NOT to
    the executable lookup. The launch fails with a bare `FileNotFoundError: [WinError 2] The system
    cannot find the file specified`, which names neither the file nor the spec. Resolving argv[0]
    against the root is what makes a committed spec portable to whoever checks the repo out.
    """
    tool = tmp_path / "bin" / "runner.exe"
    tool.parent.mkdir()
    tool.write_text("", encoding="utf-8")
    spec = MutationSpec(root=tmp_path, command=["bin/runner.exe", "--flag"], mutations=[])

    assert resolve_command(spec) == [str(tool), "--flag"]


def test_a_command_that_is_NOT_a_repo_path_is_left_alone(tmp_path: Path) -> None:
    # `dotnet`, `pytest`, `git` -- found on PATH, and rewriting them into a repo-relative path that
    # does not exist would break every spec that uses one.
    spec = MutationSpec(root=tmp_path, command=["dotnet", "test"], mutations=[])
    assert resolve_command(spec) == ["dotnet", "test"]


def test_a_command_that_cannot_be_LAUNCHED_aborts_with_a_readable_error(tmp_path: Path) -> None:
    # Not a traceback. The runner is the one part of a sweep the author controls least, and
    # "[WinError 2] The system cannot find the file specified" names neither the file nor the spec.
    spec = MutationSpec(root=tmp_path, command=["definitely-not-a-real-binary-xyz"], mutations=[])
    with pytest.raises(HarnessError, match="cannot run"):
        subprocess_runner(spec)


def test_output_the_console_code_page_cannot_decode_still_reports(tmp_path: Path) -> None:
    # #315 found it: a mutant made a test print CJK and emoji, the text decoder failed on bytes
    # the Windows code page lacks, `stdout` came back None and the harness crashed mid-sweep.
    import sys

    script = tmp_path / "noisy.py"
    lines = [
        "import sys",
        "sys.stdout.buffer.write(bytes([0x81, 0x8d, 0x8f, 0x90, 0x9d, 0xe4, 0xb8, 0xad]))",
        "sys.exit(3)",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    spec = MutationSpec(root=tmp_path, command=[sys.executable, str(script)], mutations=[])
    assert subprocess_runner(spec) == 3


# --- the spec file --------------------------------------------------------------------------------


def test_a_spec_is_loaded_from_JSON_so_a_sweep_is_COMMITTED_beside_what_it_protects(
    tmp_path: Path,
) -> None:
    # A sweep that lives in someone's shell history protects nothing. Written down, it travels with
    # the feature and the next person can re-run the exact mutations that were claimed.
    (tmp_path / "sweep.json").write_text(
        """
        {
          "command": ["pytest", "-q", "tests/test_thing.py"],
          "mutations": [
            {"name": "guard removed", "file": "src/thing.py",
             "find": "if guard:", "replace": "if False:"}
          ]
        }
        """,
        encoding="utf-8",
    )
    spec = load_spec(tmp_path / "sweep.json", root=tmp_path)
    assert spec.command == ["pytest", "-q", "tests/test_thing.py"]
    assert spec.mutations == [
        Mutation(name="guard removed", file="src/thing.py", find="if guard:", replace="if False:")
    ]


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("no command", '{"mutations": []}'),
        ("no mutations", '{"command": ["pytest"]}'),
        ("empty mutations", '{"command": ["pytest"], "mutations": []}'),
        (
            "mutation missing find",
            '{"command": ["pytest"], "mutations": [{"name": "a", "file": "f", "replace": "b"}]}',
        ),
        ("command is a string", '{"command": "pytest", "mutations": [{"name": "a"}]}'),
    ],
)
def test_a_MALFORMED_spec_is_refused_rather_than_half_understood(
    tmp_path: Path, label: str, body: str
) -> None:
    # A spec missing its mutations would otherwise sweep NOTHING and exit 0 -- the most convincing
    # false green available, since it looks exactly like a perfect run.
    (tmp_path / "sweep.json").write_text(body, encoding="utf-8")
    with pytest.raises(HarnessError):
        load_spec(tmp_path / "sweep.json", root=tmp_path)


def test_an_outcome_names_every_mutation_exactly_once(tmp_path: Path) -> None:
    # A mutation that lands in NO bucket is invisible, which is the same defect
    # `scripts/backlog_status.py` exists to prevent in the backlog: a category nothing matches
    # reads as "nothing to report".
    _write(tmp_path, "prod.py", "a = 1\nb = 2\n")
    spec = _spec(
        tmp_path,
        Mutation(name="killed", file="prod.py", find="a = 1", replace="a = 9"),
        Mutation(name="survivor", file="prod.py", find="b = 2", replace="b = 9"),
        Mutation(name="stale", file="prod.py", find="c = 3", replace="c = 9"),
    )

    def runner(s: MutationSpec) -> int:
        text = (s.root / "prod.py").read_text(encoding="utf-8")
        return 1 if "a = 9" in text else 0

    result: Outcome = run_sweep(spec, runner)
    assert sorted(result.killed + result.survived + result.errors) == [
        "killed",
        "stale",
        "survivor",
    ]


def test_a_kill_names_the_test_that_failed() -> None:
    # Review of Task 9 step 2c, M5: a rare flaky failure counted as a kill. Naming the failing test
    # on the KILLED line makes such a kill visible (its test has nothing to do with the mutation).
    from scripts.mutate import failure_summary

    pytest_out = (
        "....F.\n=========== short test summary info ===========\n"
        "FAILED tests/test_x.py::test_y - AssertionError: boom\n1 failed, 5 passed\n"
    )
    assert failure_summary(pytest_out) == "FAILED tests/test_x.py::test_y - AssertionError: boom"
    assert failure_summary("  Failed VamMcp.Tests.A.B [1 ms]\n") == "Failed VamMcp.Tests.A.B [1 ms]"
    assert failure_summary("ERROR tests/test_z.py - ImportError\n") == (
        "ERROR tests/test_z.py - ImportError"
    )
    # A broken import stops pytest before any test runs (exit 4): only its "E " line names it.
    conftest = "ImportError while loading conftest\n...\nE   ValueError: no record: ['x']\n"
    assert failure_summary(conftest) == "E   ValueError: no record: ['x']"
    assert failure_summary("all good\n") == ""
    assert len(failure_summary("FAILED " + "x" * 500)) == 160
