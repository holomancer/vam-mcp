# Evals

The tests check the code. These two evals check what an AI agent makes of it. Both run headless
Claude Code sessions, so **they call a model and cost money**. They run only when a person starts them:
never in CI, and never as part of the tests.

**The task eval lets AI agents work in your own VaM, and nobody watches them.** The run works on a copy
of your scene, but nothing stops an agent from overwriting another scene, a look or a tag. Use a VaM
installed for testing, or back up `Saves` and `Custom` first.

| | Task eval | Tool-choice eval |
|---|---|---|
| Question | Can a fresh agent finish a real task in VaM? | Given only the tool list, does a fresh agent reach for the right tool? |
| Script | `scripts/task_eval.py` | `scripts/tool_choice.py` |
| Data | [tasks.json](tasks.json) (29 tasks) | [tool_choice.json](tool_choice.json) (30 phrasings) |
| Needs VaM | yes, open, and it changes it | no: a stand-in server lists the real tools and runs none |
| Agent sessions | one for each task | three for each phrasing |
| Most it can cost | 29 x $2 | 90 x $0.50 |

The last row is the cap each session gets (`--budget`), not what a run usually costs. Runs with
`--only` cost a part of it.

Both need this checkout installed (`python -m pip install -e ".[dev]"`) and the Claude Code CLI,
signed in. They look for `claude` on the PATH; `--claude <path>` names another one. Variables that
start with `CLAUDE` are not passed on to the agents, so a sign-in that lives in one does not work.
Nor are your Claude Code settings, with their permission rules, hooks and plugins. Of Claude Code's own
tools the agents get only the one that loads the vam tools. Both scripts exit with 0 only on a pass.
Results and transcripts go to `live-evidence/`, which git ignores. They hold names from your own VaM:
don't commit or share them.

## The task eval

```bash
python scripts/task_eval.py                              # every task
python scripts/task_eval.py --only status freeze         # some of them
```

Open VaM first: the run needs it, and no agent may start or close it.

For each task it reloads the scene, sets the stage, gives one new agent the prompt and nothing but the
`vam` server, and then checks the end state itself. What the agent says it did does not count.

### Settings: `eval.local.json`

Put this file at the root of the checkout. Git ignores it.

```json
{
  "vam_root": "C:/VaM",
  "scene": "Saves/scene/MyScene.json",
  "plugin": "Creator.Plugin.3:/Custom/Scripts/Creator/Plugin.cslist"
}
```

- `scene` (required) is a scene file under the VaM folder, not one inside a package. The run reads it
  once and works on a copy in another folder, so it must not use files beside it. It needs exactly
  one Person, standing, who wears at least two items of clothing with names a person would recognise,
  and no glasses.
- `vam_root` is the folder that holds `VaM.exe`. Without it, `VAM_MCP_VAM_ROOT` is used. A hub that is
  already running keeps the VaM folder it was started with, and the run stops if that is another one.
- `plugin` (optional) is a plugin script in an installed package, by its exact version. Its panel needs
  at least three controls with labels of six letters or more, and the scene must not already have it on
  the Person. Without `plugin`, the four `plugin-*` tasks are skipped and the run says so.

The `glasses` task also needs some glasses installed.

To use a hub of its own, set `VAM_MCP_PORT`, `VAM_MCP_STATE_DIR` and the rest
([how](../docs/DEVELOPMENT.md#working-with-your-own-vam)) before the run. The agents get the same hub.

### What a run does to your VaM

- First it copies your checkpoints to `live-evidence/<run>-checkpoints`. The copies stay. Delete them
  when you no longer need them; they can be large.
- Then it saves what VaM has open as a checkpoint named `before-task-eval` and prints its path. If
  either step fails, the run does not start.
- VaM keeps a limited number of checkpoints: 100 with a name and 20 without. `before-task-eval` and
  those that the agents save count, so VaM may delete your oldest ones. At the end the run lists them.
  To get one back, copy its file from the copies to `Saves/vam_mcp/checkpoints` and restore it with
  `vam_core_restore` right away: VaM may delete it again when the next checkpoint is saved.
- It loads its own copy of your scene before every task, and VaM still shows that copy at the end.
  Load your scene, or restore `before-task-eval`.
- For the tasks it writes `Saves/vam-mcp-eval`, `Saves/scene/vam-mcp-eval`,
  `Custom/Scripts/vam-mcp-eval`, the look preset `VamMcpEvalLook` and the package
  `VamMcpEval.EvalPackage.1.var`. It deletes them after each task, with everything in them, so don't
  save anything there during a run.
- If it finds that another session took VaM, or you stop the run while an agent works, it deletes
  nothing and names what is left. The next run refuses to start until you have deleted that.
- The agents may call the vam tools without asking. They never get the tools that a person should
  approve each time, such as `vam_core_audio_output`; two tasks are about such a tool and get that one.
- `approve-plugin` approves an example plugin made for the task, then takes the approval back. If the
  run says `NOT CLEANED UP` for it, take it back yourself: `vam-mcp trust list` shows
  `VamMcpEvalApprove.cs`, and `vam-mcp trust opt-out <plugin>` revokes it.

If another session takes the VaM lease, the run stops, and the summary's file name ends in
`-incomplete`. The tasks it did not reach are listed as not run, never as failed.

### Rules for tasks

1. A prompt reads like a person's request. It names no tools.
2. A check looks at the outcome, not at the action: the file exists, the value is set, the panel is
   closed. `tool_succeeded` is for a tool that checks its own effect, and is never the only check. A
   check that cannot read its evidence fails.
3. A task must not pass before the agent runs. The harness tries the checks after the setup, and a task
   that already passes counts as failed (`vacuous`). Use `setup` to stage the opposite state.
4. A task writes only to the paths in `EVAL_PATHS` (`scripts/task_eval.py`), which the run deletes.
   `cleanup` undoes what else the next scene reload does not reset, after a failure too.
5. A task names nobody's own content. It uses the placeholders that `tasks.json` lists.

When agents fail at something real, add a task that would have caught it.

## The tool-choice eval

```bash
python scripts/tool_choice.py                      # every phrasing, three runs each
python scripts/tool_choice.py --only p01 p07
```

An agent's answer is its first vam call that is not discovery, a look around or a careful preparation
(the docstring of `scripts/tool_choice.py` has the exact rule). Two of the three runs must agree, and
28 of the 30 phrasings must be right. The report names each miss and what the agents chose instead.

Run it before and after changing a tool's name, title or description. Models vary from run to run, so
one phrasing more or less proves nothing. A phrasing must not repeat its tool's name or title.
