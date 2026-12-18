# AGENTS.md - vam-mcp

Context for any AI agent (or person) working **on** vam-mcp's code. It is tool-agnostic on purpose,
so the project works with any agent runtime; `CLAUDE.md` only imports this file. vam-mcp is
maintained by Holomancer ([github.com/holomancer](https://github.com/holomancer)).

Read with it:

- [README.md](README.md): what vam-mcp is, and its three layers.
- [CONTRIBUTING.md](CONTRIBUTING.md): how to send a change (sign-off, licence, PRs).
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): setup, running the hub, the test tiers.
- [docs/TOOLS.md](docs/TOOLS.md): the generated catalogue of every published tool, with its
  permission class, effect and WIRE op name. **Read it before proposing a new tool.** The wire op
  name often differs from the tool name, so never infer the published surface from the C# dispatch.

---

## Writing for this repo

Comments, docstrings, docs, test names and commit messages say what the code does now and why, in
the present tense. They carry no internal reference numbers, no dates or names of who decided
something, no review labels, and no account of how the code got here (that goes in the commit
message). Never refer to a file or record that is not in the repo, and never to private planning
records. `scripts/hygiene_check.py` finds these.

---

## What we're building

A **productionised, community-facing MCP server** that exposes VaM's entire live control surface to
AI agents. Not a subset: **everything a human can do, an agent can understand and do.**

**North star:** a trivial-to-install MCP server that any agent can connect to, that faithfully
mirrors the full human control surface, and that any VaM plugin author can extend with their own
tools.

**Out of scope:** offline scene authoring (building scene JSON on disk). This project is pure
*live* MCP.

---

## Compatibility (since 1.0.0)

A change to a published name, argument, wire frame, file or setting needs a compatibility decision
of its own, and a breaking one says so in [CHANGELOG.md](CHANGELOG.md). Always defended:

- **The hub's state file and control protocol** (D-076): a newer vam-mcp can always stop and
  restart an older hub. Pinned by `tests/fixtures/hub_control/`.
- **The exact protocol check at the handshake.** Users update the hub and the plugin separately,
  so a version skew is never attached. Since 1.2 (D-094) a skewed peer that PROVES the token gets
  only the update-only link, and any other skewed peer is refused exactly as 1.1 refused it.
  Pinned by `tests/fixtures/update_only/` (never edited) for what the PEER observes: the
  bytes it receives, the hang-up, whether a session runs, the refusal reason and whether its
  nonce is spent. The hub's own log lines and health record match 1.1 too, except where D-094's
  security wave A changed them. Text a peer chose is made safe: a protocol that is not a plain
  word reads "(unreadable)", an unknown frame type is not repeated, and a refusal reason is one
  line of at most 400 characters. Hostile input that 1.1 met with an unhandled traceback is an
  ordinary refusal: deeply nested data reads "nested too deeply", a reset before the handshake
  is done reads "channel closed before handshake", and any other failure on the accept path is
  refused naming the exception's class, with the hub's own stack frames in the log line but
  never the exception's text. None of this changes what the peer observes.
- **Other people's MCP client eras.** The initialize-handshake and sessionless eras are both served.
- **VaM's and VPB's own formats and versions.**
- **A proxy or hub process that outlives a code update on disk** (G-038: the daemon owns its log).
- **Any branch that malformed or hostile input, a timeout, a departed session or VaM being closed
  also reaches.** Never a crash, never a silent allow. Before deleting old code, check it is not
  holding up a guard: two "compat" pieces were (D-069).

---

## The keystone problem (understand this before designing anything)

Extensibility crossed with the transport is the hard, defining problem, and getting it right makes
core control fall out for free:

- The MCP server is a process that agents connect to. VaM plugins live *inside* VaM.
- "A plugin registers a tool" therefore means: an in-VaM component must **publish a tool manifest**
  (name, JSON schema, description, safety class) that the MCP server discovers and **dynamically
  re-publishes as real MCP tools**, proxying each call back into VaM and returning the result.
- **Core VaM control is the first provider of this exact mechanism**, not a special case. Because
  core control is "just another registered tool provider", the extensibility story is proven by
  construction.
- MCP supports dynamic tool lists (`notifications/tools/list_changed`); the registration protocol
  maps onto MCP's own primitives rather than fighting them.

Every architectural decision is measured against: *does it keep this keystone clean?*

---

## Principles (hard rules)

1. **Ground before building: no unbacked assumptions.** The transport, the in-VaM mechanism (a
   BepInEx plugin, D-001) and where the agent runs were research-first decisions, settled by a live
   spike rather than assumed. A question that is still open is researched and decided, with its
   evidence, before code depends on it.
2. **Wrap VaM's own functions; never reimplement core VaM logic.** Preset load/save, atom add,
   appearance apply, scene load: drive VaM's native calls. Reimplementation adds risk and no value.
   Only write original code for capability VaM genuinely lacks.
3. **The MCP surface does not inherit bespoke shape** from the earlier prototypes it learned from.
   Ask of every idea: "does this scale beyond one user's setup, or is it bespoke ergonomics?" Keep
   the deterministic, generally valuable parts; drop the rest.
4. **Verify by effect, not by a success flag** (evidence rules 6 and 7 below).
5. **VaM API truth = the real assemblies**, not the installed plugin corpus (absence proves
   nothing). Verify against `Assembly-CSharp.dll` and the Unity module DLLs (compile-time checks or
   metadata reflection), and validate runtime facts *live*.
6. **Durable knowledge lives in the repo, versioned**: this file, `docs/`, the tests and the
   comments at the site. Not in an agent's host-bound memory. The project must be resumable by
   anyone, on any agent runtime, from the repo alone.
7. **Safety is a first-class design axis, not a bolt-on.** The server can drive someone's running
   VaM. Permissioning, preview-then-commit for destructive or irreversible ops, and a hard
   human-stop are designed in (D-005). **The audio rule is the hardest of these (D-048):** the
   product routes audio OUTPUT state (mute, unmute, volume, an audio device) through ONE tool,
   `vam_core_audio_output`, which every other route refuses with a pointer, so the user's MCP
   client gates it (ask / deny / allow). There is no server switch. Your own conduct is the same on
   anyone's VaM: never unmute, re-enable an audio device or raise the volume, and verify audio work
   by STATE (a read-back, a log line, a trigger count).
8. **PowerShell files are ASCII** (`.ps1` / `.psm1` / `.psd1`), **enforced** by
   `tests/test_source_encoding.py`. Windows PowerShell 5.1 reads a UTF-8 file as ANSI unless there
   is a BOM, so a stray em dash turns into mojibake or a parse error. Python is UTF-8 by language
   spec and C# is compiled from a declared encoding, so the rule is narrowed to PowerShell. The repo
   owns no PowerShell file today; the gate is for the first one someone adds, and a companion test
   makes that vacuity loud rather than letting a green tick read as protection that exists.

---

## Evidence discipline (earned, not theoretical)

Every rule below cost a real defect or a wasted run in this repo. Each one was violated by someone
reasoning carefully and confidently at the time. Code and tests cite them by number.

1. **Measure instead of defending a guess.** A cap set at 2,048 chars "comfortably above real
   descriptions" would have silently truncated four installed packages; one library scan refuted it
   (median 75, max 4,011). If a number is going in the code, the data is usually one command away.
2. **Never assert a check against the constant under test.** `assert x <= MAX_FOO` is circular: a
   mutation that RAISES `MAX_FOO` satisfies it. Pin a literal.
3. **A test that cannot poison its untrusted input only proves the happy shape.** Add the seam
   (`CountingOpener.api_entry`, `FileManager.Stub_UnregisterIsNoOp`). Related: **a stub kinder than
   reality hides the exact failure the check exists for**: a `.var` fixture with zip magic that was
   not an archive, an unregister that always succeeded, an item marked catalogued but never `active`.
4. **A mutation can survive because the test's DATA is too benign**, not because the code is right.
   A paid-licence test used `"PC"`, so a mutation leaking the licence string leaked nothing; the
   fixture had to be both paid AND poisoned.
5. **When a surviving mutation cannot be killed, say so IN THE CODE**, with the reason at the site.
   A comment claiming coverage that does not exist is worse than no comment.
6. **Verify by effect, never from the report's own say-so.** A setter returning void or a reply
   saying `active=true` is not proof; check the downstream state, a screenshot or a log line, and
   actually look at it. `stillMissing:[]` PASSED while `itemActive:false` FAILED in the same run;
   that disagreement is the only reason a health signal that lied was ever found.
7. **A transition check needs a before-state.** "Not present afterwards" passes trivially when it
   was never present. **A pass that could not have failed is not evidence.**
8. **Pre-register the null outcome.** NOT-OBSERVED and CANNOT-GRADE are results, not failures, and
   the driver's EXIT CODE must agree with its prose, or a cannot-grade reads as "the code is broken".
9. **Prefer the measurement over the heuristic.** An inferred "cannot tell" once overrode an
   `added == 1` that was sitting right there in the reply.
10. **Trace before asserting a risk**, and treat MOOT as a real outcome recorded with the reading
    that establishes it.
11. **Share a security check, never copy it.** Two copies is how one quietly stops matching the
    other (`untrusted_text.py` is shared by the manifest and package-metadata paths).
12. **Names must be OBSERVED, not guessed.** Thirty guessed package names produced a confident false
    "no absent candidate"; thirty guessed config keys produced "3 scenes" when the truth was 400.
13. **A single delay is a guess dressed as a constant.** Sweep it and record durations, so the next
    attempt can aim.
14. **Keep a failed run's write-up.** The reasoning that explains a failure is usually worth more
    than the green result that follows it.
15. **Leave the user's install as you found it**: restore in a `finally`, put back config flags and
    any package you moved aside, and delete anything installed to prove a point.
16. **A test that fails on `main` too is still a failure.** Find its cause before calling it
    "known" or "environment-only"; three update-check tests were waved off that way for days, and
    the cause was a broken test venv (see the dev-shell traps).

---

## Conventions

- **Decisions come before the code that depends on them.** Record a design decision with the
  evidence behind it; in a pull request, the body is where it goes.
- **Every fix ships with a test that failed first.** Glue or UI fixes move their logic into tested
  code.
- **A mutation sweep is a COMMITTED artifact** in `sweeps/`, beside the behaviour it protects
  ([docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#mutation-sweeps); in practice, below).
- **Research in parallel where it is independent** and returns a digest, but never parallelise
  anything that touches a single running VaM instance: that lane is strictly serial.
- **A change users notice updates the user docs in the same PR.** The project is public, so what
  people read must match what ships: [README.md](README.md) (install, the "More info" sections,
  the tool list), `bundle/README.txt` (inside the release zip), [docs/PERMISSIONS.md](docs/PERMISSIONS.md),
  [docs/SUPPORT.md](docs/SUPPORT.md) and the CHANGELOG. That covers new or changed behaviour, a
  default, a setting, a tool, anything a person sees in VaM, and anything that reaches the network
  or changes files by itself. [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) and docs/TOOLS.md alone
  are not enough: they are for developers. A release re-checks the lot (docs/RELEASING.md, step 2).

---

## How work lands: gates, CI, and the PR flow

### The local gates

Green before any commit. Each as its OWN command: a compound hides which one failed.

**Run them on BOTH supported interpreters, 3.11 and 3.12.** CI runs only 3.12 (D-074), so 3.11 is
gated locally or nowhere. Make one venv per interpreter, outside the repo and outside `%TEMP%` (see
the traps), with `--link-mode copy`, and check each imports the checkout you are in. Sweep specs
call `.venv/Scripts/python.exe` from the repo root, so make `.venv` a link to one of these venvs:

```
uv venv --python 3.11 <dir>/py311                                    # and again with 3.12
uv pip install --python <dir>/py311/Scripts/python.exe --link-mode copy -e ".[dev]"
<dir>/py311/Scripts/python.exe -c "import vam_mcp; print(vam_mcp.__file__)"
<dir>/py311/Scripts/python.exe -m mypy --platform win32 --python-version 3.11   # then with 3.12
```

The gates, with `.venv` standing for each of those venvs:

```
.venv/Scripts/python.exe -m pytest              # the suite
.venv/Scripts/python.exe -m mypy                # strict, bare (config picks the files)
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe -m ruff format --check .
.venv/Scripts/python.exe scripts/source_lint.py       # banned API in the in-VaM plugin
.venv/Scripts/python.exe scripts/budget_check.py      # tool-surface discoverability budget
.venv/Scripts/python.exe scripts/stub_freshness.py    # the C# stub AND the release's stand-in (bepinex/refs) still match VaM
.venv/Scripts/python.exe scripts/release_check.py     # when touching packaging/licensing/docs
.venv/Scripts/python.exe scripts/hygiene_check.py --paths <files you changed>   # no internal references
.venv/Scripts/python.exe scripts/reflection_names.py --vam-root <VaM>  # reflected names still exist
python scripts/build_plugin.py --check                # Roslyn (needs a .NET SDK; or --framework-csc) vs VaM's own Mono BCL
dotnet build bepinex/PluginCompileCheck.csproj         # C# type-check vs the committed stub
dotnet test tests/csharp/                              # the tier that EXECUTES the plugin
```

`hygiene_check.py` must report nothing for the files a change touches, until the whole repo is clean.

`stub_freshness`, `release_check` and `reflection_names` need a real VaM install
(`stub_freshness` also a Cecil probe script, `VAM_MCP_PROBE_API`, or it reports SKIPPED), so they are
LOCAL-ONLY (pytest runs reflection_names' live tests only where VaM and the .NET SDK are found).
`stub_freshness` grades the stand-in against the STOCK VaM it was recorded from. On a patched
install it needs the stock files (`VAM_MCP_STOCK_DIR`, or the patcher's `.bak` beside them), or
it exits 2, CANNOT GRADE ([bepinex/refs/README.md](bepinex/refs/README.md)).
**CI green is therefore not "all of them green"**: it is eight of them, on one Windows leg.

D-081: the release builds the plugin on a hosted runner against the generated stand-in in
`bepinex/refs/src`, and pytest (`tests/test_plugin_refs.py`) requires that build to make exactly
the references in `bepinex/refs/references.txt`. A plugin change that starts or stops using a
VaM, Unity, BepInEx or BCL type or member fails that test, naming it: re-record with
`python scripts/plugin_refs.py record --vam-root <VaM>` and commit `bepinex/refs/`. Never edit a
stand-in by hand ([bepinex/refs/README.md](bepinex/refs/README.md)): `bepinex/refs/stand-in.json`
records each one's sha256 and the .NET SDK the proof used, `plugin_refs.py check` fails on any
difference, and the release builds with exactly that SDK.

### Also gates (CI-relevant)

```
.venv/Scripts/python.exe scripts/wire_fixtures.py --check        # recorded wire frames still match
.venv/Scripts/python.exe scripts/package_check.py --install      # the wheel installs and imports
dotnet test tests/csharp-plugin/McpToolsSample.Tests.csproj      # the plugin-side sample's tests
pip-audit -r requirements.lock                                   # known vulnerabilities (CI runs it)
```

**Run the suite in parallel locally:** `pip install pytest-xdist` into each gate venv (local only;
it is not a project dependency and CI runs serially), then `python -m pytest -n auto`: about 2.5
minutes instead of 10+, with the same results as a serial run. Parametrize ids must be repeatable
across processes: an id built from a function's repr (`<function ... at 0x...>`) differs per worker
and xdist refuses to run. While iterating, run only the affected test files, and the full suite on
both Pythons once per commit.

pytest is configured quiet (`addopts = "-q"` in pyproject): a run ends with its count line
("N passed in Xs"). Do NOT add another `-q` on the command line: `-q -q` hides that line. Read the
exit code, and grep the output for `FAILED`. Never edit a worktree while its gates run: what they
report is then a mix of two trees.

### CI

What CI runs is in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): every PR, **Windows x Python 3.12
only** (D-070; VaM is a Windows-only game and the product refuses to start elsewhere, D-072). Path
code still judges a Windows path the same on any host (`NormalizeSeparators`, `looks_absolute`),
and its tests assert that directly. **A fix applied where it cannot persist (a licence header
hand-edited into a generated file made a local gate green) is not a fix, it is a way of not being
told.**

### The PR flow

Branch per change, a PR with the reasoning in its body, CI decides, the maintainer merges. Never
push straight to `main`, and a red or pending check stops a merge. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the sign-off every commit needs.

### Generated files: regenerate after a change

A tool, schema, description or spec-field change makes these stale. Regenerate, review the diff,
commit:

```
.venv/Scripts/python.exe scripts/surface_snapshot.py        # tests/fixtures/surface-snapshot.json
.venv/Scripts/python.exe scripts/tool_catalogue.py          # docs/TOOLS.md
.venv/Scripts/python.exe scripts/permission_profiles.py
.venv/Scripts/python.exe scripts/dispatch_equivalence.py --record   # tests/fixtures/dispatch/*.json
.venv/Scripts/python.exe scripts/wire_fixtures.py --record          # only when the wire changed
VAM_OP_EMPTY_RECORD=1 dotnet test tests/csharp/ --filter Each_op_reaches_the_handler  # a new bridge op
```

- After `wire_fixtures.py --record`, restore the reply fixtures that change every run (`git checkout`
  sender_manifests, sender_plugin_call, vam_core_checkpoint, vam_core_load_scene, vam_core_restore,
  and vam_core_set_param / vam_core_set_transform, whose undo epoch carries the bridge's per-run
  instance id).
- A new `CoreToolSpec` field must be classified in `scripts/surface_snapshot.py`. It goes in
  `CORE_FACTS` if it changes behaviour (and `test_surface_snapshot.py` then needs a sentinel for its
  type), or in `CORE_NOT_FACTS` with a reason.
- A dispatch-fixture diff is often the clearest statement of a behaviour change (e.g. `timeouts:
  30 -> 180` was the repair_scene fix). Read it rather than just accepting it.

### Adding a core tool: the checklist the gates enforce

- The description's first word comes from `VERBS` (`tests/test_descriptions.py`).
- `MAX_CORE_PROVIDER_TOOLS` (`budget.py`) is raised, with the reason, and the README tool count
  follows.
- A writer pins `target_param_literal` (the audio-reachability rule).
- It has a live smoke check in `scripts/live_smoke.py`, and its own family if it is stateful (the
  smoke `PENDING` ceiling is 0).
- A bool wire arg is read with `_Truthy`, never `AsBool` (`source_lint` enforces it).
- It is registered in the annotations, orders and untrusted-text lists, and gets wire probes.

### Sweeps in practice

- Run them in a separate worktree, serially (`git fetch ../<wt> <branch>; git checkout --detach
  FETCH_HEAD`), so a long C# sweep never blocks or reads a tree you are editing.
- Confirm with the sweep's own interpreter that `vam_mcp.__file__` is in the tree being mutated
  (the PYTHONPATH trap below).
- Each `find` must match exactly once, with `within` set to the enclosing function.
  `scripts/sweep_context.py --write` fills `within`; `tests/test_sweep_anchors.py` checks the
  anchors. When you move or rewrite code, re-point every sweep that anchored on it, including OTHER
  features' sweeps, which the anchor test will name.
- An invalid mutant is worse than none: a replace that does not compile is "killed" for free, and
  an equivalent mutant (same behaviour) can never be killed. Drop or rewrite both.
- An aborted run ("baseline is NOT clean") means a test already fails without any mutation. Fix
  the suite first.

### Trying a bridge build in your VaM

**Several sessions can share one hub and one VaM.** A change takes the VaM lease
([docs/lease/SPEC.md](docs/lease/SPEC.md)) and is refused with `lease_held` while another session
holds it. A hub you start for a test must use its own `VAM_MCP_PORT`, `VAM_MCP_STATE_DIR` and
`VAM_MCP_LEASE_FILE`, and `VAM_MCP_SELF_PROVISION=false`, or it touches the real install's state
and rewrites its bridge config (pytest's conftest guards this; a hub started by hand is not).

1. Build: `python scripts/build_plugin.py "$TEMP/VamMcpBridge-dev.dll" "bepinex/*.cs"`.
2. Take the lease (`vam_lease acquire`), THEN check VaM is closed: the DLL is file-locked while it
   runs, and another session may launch VaM into your gap.
3. Back up `<VaM>\BepInEx\plugins\VamMcpBridge.dll`, then copy the new one over it.
4. Restart the hub so it runs the same code: `python -m vam_mcp hub stop`, then call any vam tool
   (`vam_health` will do) from an MCP session. That session's proxy starts the hub again with its
   own settings, and the hub logs to `%LOCALAPPDATA%\vam-mcp\hub-8760.log`. Do not start
   `hub serve` by hand from an ordinary shell: it runs with that shell's environment, which may lack
   `VAM_MCP_VAM_ROOT` and the rest.
5. Release the lease LAST.

### Traps (each cost a session time)

- VaM re-poses its screenshot camera every frame: pin a pose in `Camera.onPreCull`, never just set
  it from a coroutine.
- Bash heredocs pass `\\r\\n`-style escapes through as REAL control characters into C# or Python
  source. Write edit scripts with a file-writing tool, or build backslashes with `chr(92)`. Then
  check with `grep -c $'\x01'` / `cat -A`.
- `python -` with an empty heredoc opens the interactive REPL and hangs the shell.
- In a worktree, run a shared venv's python with `PYTHONPATH=<worktree>/src`, or the tests import
  another checkout's code.
- **Install a shared venv's `-e` from a checkout that outlives you (the main one), never a
  worktree.** PYTHONPATH picks the code, but `update_check.install_kind()` reads the install's
  `direct_url.json`. Once that worktree is deleted it finds no `.git` and says `package`, and
  `test_this_checkout_is_seen_as_a_source_checkout`,
  `test_this_source_checkout_makes_zero_requests_with_the_real_source` and
  `test_doctor_shows_the_cached_check_and_why_none_is_made` fail on every branch, `main` included.
- **A venv under `%TEMP%` can silently lose files.** uv hard-links packages from its cache, and the
  links keep the cache's old modification times, so a temp clean-up can take them for stale and
  delete them mid-session; imports then fail with no change of yours. Make gate venvs outside
  `%TEMP%`, with `uv pip install --link-mode copy` (real copies, fresh mtimes).
