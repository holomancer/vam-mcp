# AGENTS.md - vam-mcp

How to work on vam-mcp's code, for any AI agent or person. `CLAUDE.md` only imports this file.

Read with it:

- [README.md](README.md): what vam-mcp is and what it is for.
- [CONTRIBUTING.md](CONTRIBUTING.md): how to send a change (sign-off, licence, pull requests).
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): how it is put together, setup, configuration, working
  with your own VaM.
- [docs/TOOLS.md](docs/TOOLS.md): the generated catalogue of every published tool, with its
  permission class, effect and wire op name. Read it before proposing a new tool. The wire op name
  often differs from the tool name, so never infer the published tools from the C# dispatch.

## Writing for this repo

Everything in the repo says what the code does now and why, in the present tense. That means comments,
docstrings, docs, error messages, tool descriptions, workflow steps, and the names of tests, sweeps and
files. Commit messages and pull requests may also say what changed and why, but the other rules below
hold for them too.

- No internal reference numbers: no decision, backlog, plan or finding IDs.
- No names or dates of who decided or proved something ("proven live on ..."), and no review labels. State
  the fact, and the version it was measured on if that matters.
- No account of how the code got here, and no earlier prototype. History goes in the commit message or
  the pull request.
- Never name a file, record or tool that a reader of the repo cannot get, or what one person has installed.
- Looks, scenes, packages and creators in tests and examples are made up. Real ones do not appear. A
  public plugin is named only where the text is about that plugin.
- An image follows the same rules as text, is made by a committed script and shows no private page
  (the README's Hub ticket is there on purpose).
- A recording gets made-up times, process ids, paths and packages.
- No default path or count that comes from one PC.
- "Rule N" names its list, as in "evidence rule 2".
- A plan, a design note, a backlog or a list of findings does not belong in the repo. Put it in a
  GitHub issue, in the pull request, or in `AGENTS.local.md`, which git ignores.

`python scripts/hygiene_check.py` finds part of this, and CI fails a pull request with a hit. The rest,
such as a date or a prototype, only a reader can catch.

## What we're building

An MCP server that exposes VaM's live control surface to AI agents: anything a person can do in VaM,
an agent can understand and do. It is easy to install, any MCP client can connect to it, and any VaM
plugin author can add tools of their own.

Offline scene authoring (building scene JSON on disk) is out of scope. This project only drives a
running VaM.

## The design to keep: core control is one provider among others

The MCP server is a process that agents connect to, and VaM plugins live inside VaM. So "a plugin
registers a tool" means that something inside VaM publishes a manifest (name, JSON schema,
description, safety class), and the server discovers it, publishes it as a real MCP tool, and relays
each call into VaM and the result back.

Core VaM control is the first provider in that same registry, with the same kind of tool definition,
and not a separate path. MCP has dynamic tool lists (`notifications/tools/list_changed`), and plugin
tools use them. When you design something, ask whether it keeps this shape.

## Compatibility

A change to a published name, argument, wire frame, file or setting needs a compatibility decision
of its own, and a breaking one says so in [CHANGELOG.md](CHANGELOG.md). These always hold:

- **The hub's state file and control protocol.** A newer vam-mcp can always stop and restart an older
  hub. Pinned by `tests/fixtures/hub_control/`.
- **The exact protocol check at the handshake.** Users update the hub and the plugin separately, so
  two halves on different protocols are never attached as if they matched. A peer that proves the
  token but speaks another protocol gets only the update-only link. Any other is refused exactly as
  release 1.1 refuses it, and `tests/fixtures/update_only/` (never edited) pins what that peer
  observes: the bytes it receives, the hang-up, whether a session runs, the refusal reason and whether
  its nonce is spent.
- **Text a peer chose is made safe in the hub's log and health record.** A protocol that is not a plain
  word reads "(unreadable)", an unknown frame type is not repeated, and a refusal reason is one line of
  at most 400 characters. Hostile input is an ordinary refusal: deeply nested data reads "nested too
  deeply", a reset before the handshake is done reads "channel closed before handshake", and any other
  failure on the accept path names the exception's class, with the hub's own stack frames in the log
  line but never the exception's text.
- **Other people's MCP clients.** The initialize handshake and the sessionless protocol are both
  served.
- **VaM's and VPB's own formats and versions.**
- **A proxy or hub process that outlives a code update on disk.** The daemon opens its own log, for
  example, whatever handle its spawner gave it.
- **Any branch that malformed or hostile input, a timeout, a departed session or a closed VaM also
  reaches.** Never a crash, never a silent allow. Before deleting old code, check it is not holding up
  a guard.

## Principles

Code and tests cite these by number.

1. **Ground before building.** Research an open question and settle it with evidence before code
   depends on it. Record the decision and its evidence in the pull request.
2. **Wrap VaM's own functions; never reimplement core VaM logic.** Preset load and save, adding an
   atom, applying an appearance, loading a scene: drive VaM's native calls. Write original code only
   for what VaM lacks.
3. **Build for everyone's setup, not one person's.** Ask of every idea whether it works beyond one
   user's machine and habits. Keep the deterministic, generally useful parts.
4. **Verify by effect, not by a success flag** (evidence rules 6 and 7).
5. **The real assemblies are the truth about VaM's API**, not the plugins that happen to be installed:
   absence from those proves nothing. Check `Assembly-CSharp.dll` and the Unity module DLLs, and check
   run-time facts in a running VaM.
6. **Durable knowledge lives in the repo**: this file, `docs/`, the tests, and the comments at the
   site. Anyone, on any agent, can work from the repo alone.
7. **Safety is part of the design.** The server drives someone's running VaM. Tools declare their worst
   case, an irreversible operation previews before it commits, and a plugin's tools wait for the
   user's approval. The user's MCP client decides what runs; there is no switch on the server.
   [SECURITY.md](SECURITY.md) has the model, and a change that affects it updates that page.

   **The audio rule.** Audio output state (mute, unmute, volume, an audio device) is set only through
   `vam_core_audio_output`; the tools that set a value, fire an action or click a control refuse it and
   point there, so the user's MCP client can gate that one tool. A scene, preset, plugin or button can
   still change it. Playing a sound is an ordinary control. On anyone's VaM, never unmute, re-enable an
   audio device or raise the volume yourself, and check audio work by its state (a read-back, a log
   line, a trigger count).
8. **PowerShell files are ASCII** (`.ps1`, `.psm1`, `.psd1`), enforced by
   `tests/test_source_encoding.py`. Windows PowerShell 5.1 reads a UTF-8 file without a BOM as ANSI,
   so one stray dash becomes garbage or a parse error. The repo has no PowerShell file today; the test
   is there for the first one.

## Evidence rules

Code and tests cite these by number.

1. **Measure instead of defending a guess.** If a number is going in the code, the data is usually one
   command away.
2. **Never assert a check against the constant under test.** `assert x <= MAX_FOO` passes when someone
   raises `MAX_FOO`. Pin a literal.
3. **A test that cannot poison its untrusted input only proves the happy case.** Add the seam. A stub
   kinder than reality hides the failure the check exists for: an unregister that always succeeds, a
   `.var` fixture that is not really an archive.
4. **A mutation can survive because the test's data is too benign**, not because the code is right.
5. **When a surviving mutation cannot be killed, say so in the code**, with the reason, at the site. A
   comment claiming coverage that does not exist is worse than none.
6. **Verify by effect, never from the report's own say-so.** A setter that returns, or a reply saying
   `active=true`, is not proof. Check the downstream state, a screenshot or a log line, and look at it.
7. **A transition check needs a before-state.** "Not present afterwards" passes when it was never
   present. A pass that could not have failed is not evidence.
8. **Decide beforehand what a null outcome means.** NOT-OBSERVED and CANNOT-GRADE are results, not
   failures, and a script's exit code agrees with what it prints.
9. **Prefer a measurement over a heuristic.** Never let an inferred "cannot tell" override a count that
   is in the reply.
10. **Trace the code before asserting a risk.** "It cannot happen" is a valid outcome; write down the
    reading that shows it.
11. **Share a security check, never copy it.** Two copies drift apart. `untrusted_text.py` serves both
    the manifest and the package-metadata paths for this reason.
12. **Observe names, don't guess them.** A search for guessed package names or config keys gives a
    confident false "none".
13. **One delay is a guess.** Sweep it and record the durations.
14. **Keep a failed run's record.** What explains a failure is often worth more than the pass after it.
15. **Leave the user's install as you found it.** Restore in a `finally`, put back config flags and any
    package you moved aside, and delete anything you installed for a test.
16. **A test that fails on `main` too is still a failure.** Find its cause before calling it known or
    environment-only.

## Conventions

- **Every fix ships with a test that failed first.** A fix in glue or UI code moves its logic into
  tested code.
- **A mutation sweep is committed** in `sweeps/`, for the behaviour it protects
  ([how sweeps work](docs/DEVELOPMENT.md#mutation-sweeps); in practice, below).
- **Only one thing at a time touches a running VaM.** Research can run in parallel; live checks cannot.
- **A change users notice updates the user docs in the same pull request**: [README.md](README.md)
  (install, the "More info" sections, the tool list), `bundle/README.txt` (inside the release zip),
  [docs/PERMISSIONS.md](docs/PERMISSIONS.md), [docs/SUPPORT.md](docs/SUPPORT.md) and the CHANGELOG. That
  covers new or changed behaviour, a default, a setting, a tool, anything a person sees in VaM, and
  anything that reaches the network or changes files by itself. docs/DEVELOPMENT.md and docs/TOOLS.md
  alone are not enough: they are for developers. Every release checks them all again
  ([docs/RELEASING.md](docs/RELEASING.md), step 2).

## The local gates

Green before any commit. Run each as its own command, because a compound hides which one failed.

**Run them on both supported interpreters, 3.11 and 3.12.** CI runs only 3.12, so nothing else checks
3.11. Make one venv per interpreter, outside the repo and outside `%TEMP%` (see the traps), and check
that each imports the checkout you are in. Sweep specs call `.venv/Scripts/python.exe` from the repo
root, so make `.venv` a link to one of these venvs:

```
uv venv --python 3.11 <dir>/py311                                    # and again with 3.12
uv pip install --python <dir>/py311/Scripts/python.exe --link-mode copy -e ".[dev]"
<dir>/py311/Scripts/python.exe -c "import vam_mcp; print(vam_mcp.__file__)"
<dir>/py311/Scripts/python.exe -m mypy --platform win32 --python-version 3.11   # then with 3.12
```

The gates, with `.venv` standing for each of those venvs:

```
.venv/Scripts/python.exe -m pytest              # the suite
.venv/Scripts/python.exe -m mypy                # strict (the config picks the files)
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe -m ruff format --check .
.venv/Scripts/python.exe scripts/source_lint.py --check    # banned APIs in the in-VaM plugin
.venv/Scripts/python.exe scripts/budget_check.py           # size of the published tool list
.venv/Scripts/python.exe scripts/release_check.py          # version, changelog, licence headers, docs
.venv/Scripts/python.exe scripts/wire_fixtures.py --check  # recorded wire frames still match
.venv/Scripts/python.exe scripts/package_check.py --install     # the wheel installs and runs (needs uv)
.venv/Scripts/python.exe scripts/hygiene_check.py          # no internal references
dotnet build bepinex/PluginCompileCheck.csproj                  # C# type-check against the committed stub
dotnet test tests/csharp/VamMcp.Bridge.Tests.csproj             # runs the plugin's code on the stub
dotnet test tests/csharp-plugin/McpToolsSample.Tests.csproj     # the helper library and the sample plugin
pip-audit -r requirements.lock                                  # known vulnerabilities
```

With VaM installed, also run these. No hosted runner can, so CI being green does not cover them:

```
python scripts/build_plugin.py --check                                 # compile against VaM's own assemblies
.venv/Scripts/python.exe scripts/stub_freshness.py                     # the stub and the stand-in still match VaM
.venv/Scripts/python.exe scripts/reflection_names.py --vam-root <VaM>  # reflected names still exist
```

`stub_freshness` reads the VaM in `VAM_MCP_VAM_ROOT`, else the one it detects, with the repo's own
reader (`scripts/reflection_names_tool`), so it needs a .NET SDK too. Without VaM or an SDK it reports
SKIPPED; when the reader fails, or it cannot pick one VaM, it exits 2, CANNOT GRADE. It grades the stand-in with the SDK
`bepinex/refs/stand-in.json` names, against the stock VaM it was recorded from. On a patched install it
needs the stock files (`VAM_MCP_STOCK_DIR`, or the patcher's `.bak` beside them), or it exits 2 as well
([bepinex/refs/README.md](bepinex/refs/README.md)).

Install `pytest-xdist` in each gate venv to run the suite in parallel (`python -m pytest -n auto`); it
is not a project dependency, and CI runs serially. A parametrize id has to be the same in every
process, so never build one from a function's repr. While iterating, run only the affected test files,
and the full suite on both Pythons once per commit.

pytest is configured quiet (`addopts = "-q"`). Do not add another `-q`: it hides the final count line.
Read the exit code, and search the output for `FAILED`. Never edit a worktree while its gates run.

### The plugin's references

The release builds the plugin on a hosted runner that has no VaM, against the generated stand-in in
`bepinex/refs/src`, and requires that build to make exactly the references in
`bepinex/refs/references.txt`. A plugin change that starts or stops using a VaM, Unity, BepInEx or BCL
type or member fails that check, which names it. Record again and commit `bepinex/refs/`:

```
python scripts/plugin_refs.py record --vam-root <VaM> --sdk <the version in bepinex/refs/stand-in.json>
```

`tests/test_plugin_refs.py` makes the same check, but only with the exact .NET SDK
`bepinex/refs/stand-in.json` names; without it those tests are skipped, and CI does not install it. So
run them with that SDK before you send a plugin change, or the release job is the first to notice.
Never edit a stand-in by hand: `stand-in.json` records each file's sha256, and the check fails on any
difference.

## CI and pull requests

[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#continuous-integration) lists what CI runs, on Windows with
Python 3.12, for every pull request. VaM is a Windows program, and vam-mcp refuses to start elsewhere.
Path code still judges a Windows path the same on any host, and its tests assert that directly.

One branch and one pull request per change, with the reasoning in its body. Never push straight to
`main`, and don't merge on a red or pending check. The maintainer squash-merges with an explicit
message ([how a change lands](docs/DEVELOPMENT.md#how-a-change-lands)).

## Generated files

A tool, schema, description or spec-field change makes these stale. Regenerate, read the diff, commit.
A hand edit in a generated file is lost at the next run; fix what it is generated from.

```
.venv/Scripts/python.exe scripts/surface_snapshot.py        # tests/fixtures/surface-snapshot.json
.venv/Scripts/python.exe scripts/tool_catalogue.py          # docs/TOOLS.md
.venv/Scripts/python.exe scripts/permission_profiles.py     # docs/permissions/, a block in docs/PERMISSIONS.md
.venv/Scripts/python.exe scripts/dispatch_equivalence.py --record   # tests/fixtures/dispatch/*.json
.venv/Scripts/python.exe scripts/wire_fixtures.py --record          # only when the wire changed
VAM_OP_EMPTY_RECORD=1 dotnet test tests/csharp/ --filter Each_op_reaches_the_handler  # a new bridge op
```

- After `wire_fixtures.py --record`, restore the reply fixtures that change on every run with `git
  checkout`: sender_manifests, sender_plugin_call, vam_core_checkpoint, vam_core_load_scene,
  vam_core_restore, vam_core_set_param and vam_core_set_transform (the last two carry the bridge's
  per-run instance id).
- A new `CoreToolSpec` field is classified in `scripts/surface_snapshot.py`: in `CORE_FACTS` if it
  changes behaviour (`test_surface_snapshot.py` then needs a sentinel for its type), or in
  `CORE_NOT_FACTS` with a reason.
- A dispatch-fixture diff is often the clearest statement of a behaviour change. Read it.

## Adding a core tool

The gates enforce this list:

- The description's first word comes from `VERBS` (`tests/test_descriptions.py`).
- `MAX_CORE_PROVIDER_TOOLS` (`budget.py`) is raised, with the reason, and the tool count in the README
  and docs/DEVELOPMENT.md follows.
- A writer pins `target_param_literal` (the audio-reachability rule).
- It has a live smoke check in `scripts/live_smoke.py`, and its own family if it is stateful.
  No tool may be left pending there.
- A bool wire argument is read with `_Truthy`, never `AsBool` (`source_lint` enforces it).
- It is registered in the annotations, orders and untrusted-text lists, and gets wire probes.

## Sweeps in practice

- Run them in a separate worktree, one at a time, so a long C# sweep never blocks or reads a tree you
  are editing.
- Confirm with the sweep's own interpreter that `vam_mcp.__file__` is in the tree being mutated.
- Each `find` matches exactly once, with `within` set to the enclosing function.
  `scripts/sweep_context.py --write` fills `within`, and `tests/test_sweep_anchors.py` checks the
  anchors. When you move or rewrite code, re-point every sweep anchored on it; the test names them.
- An invalid mutant is worse than none. One that does not compile fails every test for free:
  `mutate.py` reports it as INVALID and fails the sweep. One that behaves the same can never be
  killed. Rewrite or drop both.
- "Baseline is NOT clean" means a test already fails without any mutation. Fix the suite first.

## Sharing a running VaM

Several sessions can share one hub and one VaM. A change takes the VaM lease
([docs/lease/SPEC.md](docs/lease/SPEC.md)) and is refused with `lease_held` while another session holds
it. Before you start a hub for a test, or put a development build of the plugin into VaM, read
[Working with your own VaM](docs/DEVELOPMENT.md#working-with-your-own-vam): a test hub without its own
port, state folder and lease file changes the real install.

## Traps

- VaM re-poses its screenshot camera every frame. Pin a pose in `Camera.onPreCull`, never just set it
  from a coroutine.
- A shell heredoc can turn `\\r\\n`-style escapes into real control characters in C# or Python source.
  Write edit scripts with a file-writing tool, then check with `cat -A`.
- `python -` with an empty heredoc opens the interactive prompt and hangs the shell.
- In a worktree, run a shared venv's Python with `PYTHONPATH=<worktree>/src`, or the tests import
  another checkout's code.
- Install a shared venv's `-e` from a checkout that outlives you, never from a worktree. `PYTHONPATH`
  picks the code, but `update_check.install_kind()` reads the install's `direct_url.json`. Once that
  worktree is deleted it says `package`, and the source-checkout tests in the update-check and doctor
  suites fail on every branch.
- A venv under `%TEMP%` can silently lose files. uv hard-links packages from its cache and the links
  keep the cache's old modification times, so a temp clean-up takes them for stale and deletes them.
  Make gate venvs elsewhere, with `uv pip install --link-mode copy`.
