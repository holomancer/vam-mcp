# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`scripts/mutate.py`, the mutation harness.

WHY IT EXISTS. "Break the production code one way at a time and confirm a test notices" is the
strongest check in the repo, and a committed harness lets anyone run it again.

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

import sys
from pathlib import Path
from typing import Any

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
    # Cheap to get wrong, and expensive: a per-mutation baseline would double the runs of every
    # sweep for no information.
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
    # A `find` string can drift out of the source. A harness that skips it quietly prints one fewer
    # line, and the summary still reads "all killed".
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
        # passing on the original, failing on the mutant. An always-failing stub aborts the sweep.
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
    """A harness with `except BaseException: failed = True` in place of the `finally` passes the
    KeyboardInterrupt test above: it still restores the file, and the interrupt still escapes --
    just from the restore CHECK a few lines later instead of from the mutation.

    What it really does is turn a CRASHED RUNNER into a kill: a test host that dies on every
    mutation would report a perfect sweep, the false green the harness must not give. So: a runner
    that raises ONCE, then behaves. The real code propagates; that version records a kill and
    carries on.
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


def test_a_mutant_that_does_not_COMPILE_is_INVALID_never_a_kill(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Every test that imports the file fails on the syntax error, so a non-zero exit says nothing
    # about whether any test protects the behaviour.
    prod = _write(tmp_path, "prod.py", "value = 1\n")
    spec = _spec(
        tmp_path,
        Mutation(name="broken", file="prod.py", find="value = 1", replace="value = "),
        Mutation(name="real", file="prod.py", find="value = 1", replace="value = 2"),
    )
    runs: list[str] = []

    def runner(s: MutationSpec) -> int:
        runs.append(prod.read_text(encoding="utf-8"))
        return 0 if _unmutated(s) else 1

    result = run_sweep(spec, runner)
    assert result.invalid == ["broken"]
    assert result.killed == ["real"]
    assert not result.ok
    assert "value = \n" not in runs  # the question was not asked, so no run was spent on it
    assert "INVALID  | broken | does not compile: " in capsys.readouterr().out


#: What `dotnet test` prints when a C# file does not compile (the tests never start).
_CS_BUILD_ERROR = (
    "  Determining projects to restore...\n"
    "  All projects are up-to-date for restore.\n"
    "C:\\repo\\bepinex\\UiOps.cs(29,14): error CS1525: Invalid expression term ';' "
    "[C:\\repo\\tests\\csharp\\VamMcp.Bridge.Tests.csproj]\n"
)


def test_a_CSHARP_mutant_that_does_not_compile_is_INVALID_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Only the build can tell, so the real runner reads it from the output of `dotnet test`.
    prod = _write(tmp_path, "Prod.cs", "int a = 1;\n")
    fake = _write(
        tmp_path,
        "fake.py",
        "import pathlib, sys\n"
        "text = pathlib.Path('Prod.cs').read_text()\n"
        "if text == 'int a = ;\\n':\n"
        f"    print({_CS_BUILD_ERROR!r})\n"
        "    sys.exit(1)\n"
        "if text == 'int a = 2;\\n':\n"
        "    print('  Failed VamMcp.Tests.A.B [1 ms]')\n"
        "    sys.exit(1)\n",
    )
    monkeypatch.setattr("scripts.mutate.resolve_command", lambda spec: [sys.executable, str(fake)])
    spec = MutationSpec(
        root=tmp_path,
        command=["dotnet", "test"],
        mutations=[
            Mutation(name="broken", file="Prod.cs", find="= 1;", replace="= ;"),
            Mutation(name="real", file="Prod.cs", find="= 1;", replace="= 2;"),
        ],
    )
    result = run_sweep(spec)
    assert result.invalid == ["broken"]
    assert result.killed == ["real"]
    assert not result.ok
    assert prod.read_text(encoding="utf-8") == "int a = 1;\n"
    assert "INVALID  | broken | does not compile: UiOps.cs(29,14): error CS1525: " in (
        capsys.readouterr().out
    )


def test_only_a_dotnet_build_line_reads_as_a_compile_error() -> None:
    # A pytest run can print a C# compile error that is itself the test's finding, and a failing
    # C# test can quote one: neither says the mutant does not compile.
    from scripts.mutate import compile_error

    assert compile_error(["dotnet", "test"], _CS_BUILD_ERROR) == (
        "UiOps.cs(29,14): error CS1525: Invalid expression term ';'"
    )
    assert compile_error([".venv/Scripts/python.exe", "-m", "pytest"], _CS_BUILD_ERROR) == ""
    quoted = '  Assert.Equal() Failure: "error CS1525: Invalid expression term"\n'
    assert compile_error(["dotnet", "test"], quoted) == ""
    assert compile_error(["dotnet", "test"], _CS_BUILD_ERROR.replace("error", "warning")) == ""


def test_main_names_an_INVALID_mutant_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import mutate

    (tmp_path / "sweep.json").write_text(
        '{"command": ["pytest"], "mutations": [{"name": "a", "file": "f", "find": "x", '
        '"replace": "y"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(mutate, "run_sweep", lambda spec: Outcome(invalid=["a"]))
    assert mutate.main([str(tmp_path / "sweep.json")]) == 1
    assert "0/1 killed | survived: none | invalid: a | errors: none" in capsys.readouterr().out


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
    """A spec names its interpreter relative to the repo root, as `.venv/Scripts/python.exe`,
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
    # A mutant can make a test print CJK or emoji. Decoded strictly, bytes the Windows code page
    # lacks leave `stdout` None, and the harness would crash mid-sweep.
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
    # A mutation that lands in NO bucket is invisible: it reads as "nothing to report".
    _write(tmp_path, "prod.py", "a = 1\nb = 2\n")
    spec = _spec(
        tmp_path,
        Mutation(name="killed", file="prod.py", find="a = 1", replace="a = 9"),
        Mutation(name="survivor", file="prod.py", find="b = 2", replace="b = 9"),
        Mutation(name="stale", file="prod.py", find="c = 3", replace="c = 9"),
        Mutation(name="broken", file="prod.py", find="b = 2", replace="b = "),
    )

    def runner(s: MutationSpec) -> int:
        text = (s.root / "prod.py").read_text(encoding="utf-8")
        return 1 if "a = 9" in text else 0

    result: Outcome = run_sweep(spec, runner)
    assert sorted(result.killed + result.survived + result.invalid + result.errors) == [
        "broken",
        "killed",
        "stale",
        "survivor",
    ]


def test_a_kill_names_the_test_that_failed() -> None:
    # A rare flaky failure counts as a kill. Naming the failing test on the KILLED line makes such a
    # kill visible (its test has nothing to do with the mutation).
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


# --- a mutant that hangs -------------------------------------------------------------------------
# A mutation can make a test wait forever. So each mutant's run is stopped at a multiple of the
# baseline's time, with a floor, and counted KILLED with a TIMEOUT label (a hang is the mutation
# being noticed, loudly).


class _Clock:
    def __init__(self, *steps: float) -> None:
        self._steps = list(steps)
        self.now = 0.0

    def __call__(self) -> float:
        if self._steps:
            self.now += self._steps.pop(0)
        return self.now


def test_a_mutant_run_gets_a_multiple_of_the_baseline_as_its_timeout(tmp_path: Path) -> None:
    from scripts.mutate import TIMEOUT_FACTOR

    _write(tmp_path, "prod.py", "a = 1\n")
    spec = _spec(tmp_path, Mutation(name="m", file="prod.py", find="a = 1", replace="a = 9"))
    seen: list[float | None] = []

    def runner(s: MutationSpec) -> int:
        seen.append(s.timeout_s)
        return 1 if "a = 9" in (s.root / "prod.py").read_text(encoding="utf-8") else 0

    run_sweep(spec, runner, clock=_Clock(0.0, 100.0))  # the baseline took 100 s
    assert TIMEOUT_FACTOR == 5
    assert seen == [None, 500.0, 500.0]  # the baseline unbounded; the mutant and the restore check


def test_a_fast_baseline_gets_the_floor(tmp_path: Path) -> None:
    from scripts.mutate import TIMEOUT_FLOOR_S

    _write(tmp_path, "prod.py", "a = 1\n")
    spec = _spec(tmp_path, Mutation(name="m", file="prod.py", find="a = 1", replace="a = 9"))
    seen: list[float | None] = []

    def runner(s: MutationSpec) -> int:
        seen.append(s.timeout_s)
        return 1 if "a = 9" in (s.root / "prod.py").read_text(encoding="utf-8") else 0

    run_sweep(spec, runner, clock=_Clock(0.0, 2.0))
    assert TIMEOUT_FLOOR_S == 120
    assert seen[1:] == [120.0, 120.0]


def test_a_mutant_that_HANGS_is_stopped_and_counted_KILLED_by_TIMEOUT(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.mutate import MutantTimedOut

    prod = _write(tmp_path, "prod.py", "a = 1\n")
    spec = _spec(tmp_path, Mutation(name="hangs", file="prod.py", find="a = 1", replace="a = 9"))

    def runner(s: MutationSpec) -> int:
        if "a = 9" in (s.root / "prod.py").read_text(encoding="utf-8"):
            raise MutantTimedOut(s.timeout_s or 0.0)
        return 0

    result = run_sweep(spec, runner, clock=_Clock(0.0, 1.0))
    assert result.killed == ["hangs"] and result.timed_out == ["hangs"]
    assert result.ok
    assert prod.read_text(encoding="utf-8") == "a = 1\n"
    assert "KILLED   | hangs | TIMEOUT after 120 s" in capsys.readouterr().out


def test_a_restore_check_that_HANGS_is_a_failed_restore(tmp_path: Path) -> None:
    from scripts.mutate import MutantTimedOut

    _write(tmp_path, "prod.py", "a = 1\n")
    spec = _spec(tmp_path, Mutation(name="m", file="prod.py", find="a = 1", replace="a = 9"))
    calls = {"n": 0}

    def runner(s: MutationSpec) -> int:
        calls["n"] += 1
        if calls["n"] == 3:
            raise MutantTimedOut(s.timeout_s or 0.0)
        return 1 if "a = 9" in (s.root / "prod.py").read_text(encoding="utf-8") else 0

    result = run_sweep(spec, runner, clock=_Clock(0.0, 1.0))
    assert result.killed == ["m"] and result.timed_out == []
    assert not result.restored_clean and not result.ok


def test_the_real_runner_stops_a_command_at_its_timeout(tmp_path: Path) -> None:
    import time

    from scripts.mutate import MutantTimedOut

    spec = MutationSpec(
        root=tmp_path,
        command=[sys.executable, "-c", "import time; time.sleep(45)"],
        mutations=[],
        timeout_s=1.0,
    )
    started = time.monotonic()
    with pytest.raises(MutantTimedOut):
        subprocess_runner(spec)
    assert time.monotonic() - started < 30


# --- an interrupted sweep, a child that will not die, and shared build servers ------------------

#: Sleeps while the swept file holds the mutation, exits 0 otherwise.
_SLEEPS_WHEN_MUTATED = (
    "import sys, time\nsys.exit(0) if open('prod.py').read() != 'a = 9\\n' else time.sleep(60)\n"
)


def test_an_INTERRUPTED_run_kills_its_child_and_still_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ctrl-C during a mutant's run: the source is restored AND the run's process is stopped, not
    # left running with the mutated code.
    import subprocess

    prod = _write(tmp_path, "prod.py", "a = 1\n")
    started: list[subprocess.Popen[str]] = []

    real_popen = subprocess.Popen

    class Interrupted(real_popen):  # type: ignore[misc,valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            started.append(self)

        def communicate(self, *args: Any, **kwargs: Any) -> Any:
            if len(started) == 2 and self is started[1]:
                import time

                time.sleep(1.0)  # the child is running, sleeping on the mutated file
                raise KeyboardInterrupt
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Interrupted)
    spec = MutationSpec(
        root=tmp_path,
        command=[sys.executable, "-c", _SLEEPS_WHEN_MUTATED],
        mutations=[Mutation(name="m", file="prod.py", find="a = 1", replace="a = 9")],
    )
    try:
        with pytest.raises(KeyboardInterrupt):
            run_sweep(spec)
        assert prod.read_text(encoding="utf-8") == "a = 1\n"
        assert started[1].poll() is not None  # stopped, not left sleeping
    finally:
        for process in started:
            if process.poll() is None:
                process.kill()
                process.wait()


def test_a_child_whose_output_cannot_be_collected_after_the_kill_is_SAID(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import subprocess

    from scripts.mutate import _kill_tree

    class Stuck(subprocess.Popen):  # type: ignore[type-arg]
        def communicate(self, *args: object, **kwargs: object) -> tuple[str, str]:
            raise subprocess.TimeoutExpired(self.args, 30)

    process = Stuck([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _kill_tree(process)
        assert process.wait(timeout=30) is not None
        assert "could not collect the stopped run's output" in capsys.readouterr().out
    finally:
        if process.poll() is None:
            process.kill()


def test_a_run_never_reuses_a_shared_build_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # taskkill /T stops a run's whole tree; an MSBuild node or the compiler server another session
    # shares would be in it. So no run starts or reuses one.
    # The opposite values first: under a sweep this test runs in a child of mutate.py, which
    # already set them, so a run that merely inherited its parent's would pass by accident.
    monkeypatch.setenv("MSBUILDDISABLENODEREUSE", "0")
    monkeypatch.setenv("UseSharedCompilation", "true")
    monkeypatch.setenv("DOTNET_CLI_USE_MSBUILD_SERVER", "1")
    check = (
        "import os, sys\n"
        "ok = os.environ.get('MSBUILDDISABLENODEREUSE') == '1'"
        " and os.environ.get('UseSharedCompilation') == 'false'"
        " and os.environ.get('DOTNET_CLI_USE_MSBUILD_SERVER') == '0'\n"
        "sys.exit(0 if ok else 7)\n"
    )
    spec = MutationSpec(root=tmp_path, command=[sys.executable, "-c", check], mutations=[])
    assert subprocess_runner(spec) == 0
