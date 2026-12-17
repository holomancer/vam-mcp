# Add tools to your VaM plugin (vam-mcp author guide)

Ship an MVRScript plugin, and an AI agent can call its tools, with **no changes to vam-mcp**. Your
plugin declares its tools; the hub discovers them, shows them to the agent once the user approves
your plugin, and relays the agent's calls to you.

The easy way is **`VamMcpTools.cs`**: one MIT-licensed file you copy into your plugin. It does the
plumbing (manifest, the four ABI storables, argument checking, errors, call ids, multi-frame jobs,
Keybindings) so you only describe your tools and write their code. **MCP Tools Sample**
(`plugins/mcp-tools-sample/`) is a complete plugin built with it. `VamMcpExampleTool.cs` in this
folder shows the raw ABI with no library, if you want to see what the library does for you.

> **Status:** proven live. The ABI was proven on 2026-11-13.
> The library and the sample were proven on 2026-11-18: four tools called and verified by
> effect, reset_note run through Keybindings, approval, two atoms, a session plugin, a scene
> change, a version bump, and the stall quarantine. The hub
> sweeps for manifests on every VaM attach, after any plugin or scene change, and every 10 seconds
> while connected, and a person's approval follows your script across scenes.

## Why declare tools

Today an agent reaches your plugin only through raw storables and action names it has to guess.
Declared tools give each operation a plain name, typed arguments, a description and a result. For
example:

- **Timeline:** "play the animation called X", "list the animations", "go to time T".
- **A plugin with profiles:** "list profiles", "possess with profile Y", "all off".
- **A voice or moan plugin:** "set arousal to 0.7", "say this line".
- **Embody:** "enter possession as atom A", "leave possession".
- **A scene's own game-logic plugin:** "start chapter 2", "what state is the scene in?".

## In five minutes, with the library

1. Copy `plugins/mcp-tools-sample/Custom/Scripts/Holomancer/MCPToolsSample/VamMcpTools.cs` into your
   plugin's folder and add it to your `.cslist`.
2. Describe your tools at the end of `Init()`, then call `Register()`:

   ```csharp
   using System.Collections.Generic;
   using VamMcpToolkit;
   ...
   VamMcpTools _tools;
   public override void Init()
   {
       _tools = new VamMcpTools(this, "MyPlugin");          // MyPlugin: your Keybindings namespace
       _tools.Tool("play").Title("Play an animation")
             .Description("Plays the named animation from its start.")
             .Mutate()
             .Arg("name", VamMcpTools.ArgType.String, true, "The animation's name.")
             .Handler(delegate (VamMcpTools.Args a)
             {
                 if (!Play(a.Str("name"))) return VamMcpTools.Error("no animation called " + a.Str("name"));
                 return VamMcpTools.Ok(null);
             });
       _tools.Register();
   }
   void Update() { if (_tools != null) _tools.Tick(); }        // needed for Job tools only
   void OnDestroy() { if (_tools != null) _tools.Dispose(); }
   ```

   The library checks required arguments and their types before your handler runs, refuses
   unknown arguments, and turns an exception into an error the agent can read. `Read()` and
   `Mutate()` say what the tool does (the default is destructive). `Output("{...}")` declares the
   result's JSON Schema (see `outputSchema` below).
3. Run **`vam-mcp plugin check manifest.json`** on your manifest. To get it, log it once after
   `Register()` with `SuperController.LogMessage(_tools.ManifestJson);` and copy it from VaM's
   message log. (The hub refuses an agent's read of `vamMcpManifest`.) The check runs the hub's own parser, prints the published names, and warns about anything the
   hub will flag, drop or skip. Run `--strict` in CI.
4. Load your plugin in VaM and ask your agent to approve it (`vam_trust_list`, then
   `vam_trust_plugin`; your MCP client asks you first). Then the agent can call it. Every plugin
   tool counts as destructive to the hub, so a careful client asks before each call.
5. Try a tool yourself through the running hub: **`vam-mcp plugin call <provider-id> <tool>
   '{"name": "intro"}'`** prints what an agent would get. It meets the same gates an agent does, so
   an unapproved plugin's tool is "not found". Exit codes: 0 a result, 1 refused or failed, 2 bad
   arguments, 3 no hub to reach. To drive the hub's own tools from a test script around your
   plugin (add an atom, set a param, read the result back), use **`vam-mcp call <tool> '<json>'`**,
   or `vam-mcp call --stream` for several calls on one connection; see the README.

**Anything slower than a frame is a Job.** `.Job(delegate (VamMcpTools.Args a) { return new MyJob(...); })`
answers the agent "pending" at once; your job's `Step()` runs once per `Tick()` until it returns
`VamMcpTools.Ok(...)` or `Error(...)`. One job runs at a time per plugin; a second call meanwhile is
refused as busy. A handler that blocks freezes the whole game (see below).

**Calls of a Job tool that finish at once (library version 2).** When some calls of a Job tool are
done on their first step, such as a mode that only reads, or an undo, mark them with
`.InstantWhen(delegate (VamMcpTools.Args a) { return a.Str("mode") == "status"; })`. Such a call
runs and answers at once, even while another job of your plugin is running, instead of being
refused as busy. Its job must then really finish on its first `Step()`. A plugin built with
version 1 of the library behaves as before.

**Keybindings commands (optional).** `.KeybindingCommand()` also publishes an argument-less tool as a
Keybindings command (Keybindings carries actions only). Add this to your plugin, because Keybindings
asks your script, not the library:

```csharp
public void OnBindingsListRequested(List<object> bindings) { _tools.AddBindings(bindings); }
```

A Keybindings command needs no approval. Anyone can run it, and so can the agent (through
`vam_core_bindings` and `vam_core_invoke_binding`), before and without the user approving your
plugin. So offer only what you are happy to expose. It is off unless you ask for it.

**Who can call your tools.** An agent, once the user approves your plugin. But `vamMcpInvoke` is an
ordinary VaM action, so a scene trigger or another plugin can also write `vamMcpArgs` and fire it,
with no approval. (The library clears the arguments after each call, so firing it again does not
replay the last one.) Write each tool so it is safe whoever calls it.

## Packaging and versioning

Ship your plugin as a `.var` (VaM's package format): `meta.json` plus your `Custom/Scripts/...`
folder. `scripts/package_sample.py` builds the sample's (`python scripts/package_sample.py`) and checks
its layout and the rules below (the same ones `scripts/source_lint.py` applies). It never reuses a package
number, and never goes at or below the last released one (`plugins/mcp-tools-sample/RELEASED`). **Bump the package version on every release.** A
person's approval binds the tools you declare, not your version, so an update that keeps every
tool's name, text, schemas and permission class keeps their approval, and one that changes any of
them is approved again (their agent is told which tools were added, removed or changed). Change
your tools' text only when you mean it: that re-approval is what protects people from an update
that steers their agent, so please don't work around it.

The rules VaM's sandbox and compiler set, which the library follows:
- no `System.Reflection` and no `GetType()`;
- no `.Keys`/`.Values` enumeration of a dictionary (VaM's in-game compiler cannot);
- **no `enum` declarations**: VaM's script compiler crashes the whole game on one (seen live while
  building the sample, and in another plugin before it). Use int constants in a static class,
  as `VamMcpTools.ArgType` does;
- no auto-properties (`{ get; set; }`): banned together with enums in another plugin after the
  same crash, never proven safe on their own. Write the property with a body;
- C# 5 language features only.

## From a BepInEx plugin

A BepInEx plugin (one in `BepInEx/plugins`) can publish tools the same way, with the same
library file. It has no atom to sit on, so it hosts the four storables on a `JSONStorable` of its
own, and vam-mcp finds it there.

```csharp
public class MyMcpStorable : JSONStorable { }   // declared in YOUR plugin's DLL

[BepInPlugin("you.yourplugin", "Your Plugin", "1.0.0")]
public class YourPlugin : BaseUnityPlugin
{
    VamMcpTools _tools;

    void Start()
    {
        var host = gameObject.AddComponent<MyMcpStorable>();
        host.overrideId = "vamMcp";              // a stable name; see below
        _tools = new VamMcpTools(host, "YourPlugin");
        // _tools.Read("...") / .Mutate("...") as in the five-minute example
        _tools.Register();
    }

    void Update() { if (_tools != null) _tools.Tick(); }   // for job tools
    void OnDestroy() { if (_tools != null) _tools.Dispose(); }
}
```

`plugins/app-tools-sample/AppToolsSample.cs` is a complete one (an `echo` read tool and a `bump`
write tool).

Things that are different from a scene plugin:

- **Set `overrideId`.** Every BepInEx 5 plugin shares one GameObject, `BepInEx_Manager`, and a
  storable's `storeId` is its GameObject's name unless `overrideId` is set. Without it, every
  plugin's storable would be called `BepInEx_Manager`.
- **Declare the storable class in your plugin's own DLL.** vam-mcp decides which plugin a storable
  belongs to by the assembly that defines its class, never by any name or text. A storable class in
  a second DLL is not found. A DLL that holds two BepInEx plugins is skipped, since vam-mcp cannot
  tell which one owns it. Two storables of one plugin with the same `overrideId` are both skipped.
- **Register the invoke callback from your own code** (the library does). Before each call vam-mcp
  checks that the callback is code from your DLL, so a scene script cannot swap it and run under
  your approval.
- **No Keybindings commands.** Keybindings finds commands on an MVRScript; asking for one on a
  BepInEx host fails at `Register()`.
- **The sandbox rules above do not apply** (BepInEx plugins are not sandboxed), but the library
  keeps them, so the same file still compiles in a scene plugin.
- **What the user sees.** The approval list says "tools on BepInEx plugin <name> <version>
  (<GUID>)'s storable", from your `BepInPlugin` attribute. A version bump that keeps your tools
  keeps the approval.

The library is MIT-licensed and a single file, so a GPL project can include it. Keep its licence
notice: in the file, or, if your project does not keep comments in source, in your third-party
notices file. That choice is yours.

## Zero integration: make your plugin agent-friendly without this ABI

Most plugins never need the ABI below. An agent driving VaM through vam-mcp already reaches a
plugin's ordinary surface, with no dependency on vam-mcp at all:

- **Registered actions** (`JSONStorableAction`) are listed and fired by `vam_core_invoke_action`.
  Name them as verbs that say what they do (`Start Recording`, not `btn3`). An agent picks an action
  by its name, and so do VaM's own triggers.
- **Params** (`JSONStorableFloat/Bool/String/StringChooser`) are read and set by `vam_core_get_param`
  / `vam_core_set_param`. Expose state you want observable as a readable param, not only as UI.
  A set is verified by reading it back, so state an agent can read is state it can trust.
- **Keybindings commands.** If you publish commands through acidbubbles' Keybindings
  actions-provider protocol (`OnActionsProviderAvailable` / `OnBindingsListRequested`), as
  BrowserAssist, Timeline and Embody do, `vam_core_bindings` lists them and `vam_core_invoke_binding`
  runs them, including commands that have no widget at all.
- **Avoid UI-only buttons.** A button whose handler is not also an action, param or binding can only
  be reached by clicking the UI (`vam_core_ui_click`), which is slower and depends on the panel's
  layout.
- **Your saved state** is reachable as a whole through `vam_core_storable_json`, VaM's own per-storable
  save/restore, so data stored in your storable's JSON is readable and restorable too.

What this cannot do, and the ABI can: pass structured arguments to one call, return a structured
result, and describe your tools to the agent in your own words. An action takes no arguments and
reports only that it RAN, not what it achieved.

**Do not ship your own MCP server inside VaM.** vam-mcp serialises every operation onto VaM's single
Unity main thread through one queue. A second server driving the same thread has no such queue and
races it, and nothing in vam-mcp can protect a user from that. Use this ABI instead.

## The 4-storable ABI

Register exactly these four members in `Init()`. The names are the contract.

| Member | Type | Direction | Purpose |
|---|---|---|---|
| `vamMcpManifest` | `JSONStorableString` | hub reads | your manifest JSON; **must** contain `"vam_mcp_manifest": true` |
| `vamMcpArgs` | `JSONStorableString` | hub writes | the call arguments, as a JSON object |
| `vamMcpInvoke` | `JSONStorableAction` | hub fires | execute the call |
| `vamMcpResult` | `JSONStorableString` | hub reads | `{"status":"ok"\|"error"\|"pending", "content":…, "error":…}` |

Only a storable carrying the **explicit marker** is enumerated — the hub never infers tools from
your other params.

What the agent gets from `vamMcpResult`:

- `"ok"`: your `content` itself, as structured data. The hub opens the envelope; there is no JSON
  string inside a JSON string.
- `"error"`: an MCP **error** (category `provider_error`) carrying your `error` message. A
  non-string `error` is shown as JSON. The message is untrusted text to the agent: hidden
  characters are stripped, it is capped, and text that reads like an instruction is marked.
- Anything else (not JSON, no `status`, an unknown status) is also an error, never a success.

## Manifest shape

```json
{
  "vam_mcp_manifest": true,
  "abiVersion": 1,
  "tools": [{
    "name": "echo_upper",
    "title": "Echo upper",
    "description": "Returns the given text converted to upper case.",
    "permissionClass": "read",
    "inputSchema": {"type":"object","properties":{"text":{"type":"string"}},"required":["text"]}
  }]
}
```

**`outputSchema` (optional).** Once a person approves your plugin, the hub publishes your tool's
output schema, and both the hub and the agent's client check every result against it. A result
that does not match is a `provider_error`, not a failed call. The hub publishes a REBUILT subset:

- It keeps only cheap, portable keywords: `type`, `properties`, `required`,
  `additionalProperties`, `items`, `enum`, `const`, `default`, `title`, `description`, the numeric
  and length bounds, `uniqueItems`, and `anyOf`/`oneOf`/`allOf`.
- It drops `pattern`, `format`, `$ref`/`$id`/anchors, conditionals and the rest. Dropping only
  loosens the schema.
- A top level that is not `"type": "object"`, or a schema deeper than 16 or bigger than 500 nodes,
  is not published at all.
- The hub may add `untrusted` (and rename your own `untrusted` to `untrustedFromSource`) to a
  result whose text it flags. The published schema allows both, even when it is closed.

`plugin check` warns about anything dropped or refused.

`name` must match `[A-Za-z0-9_-]+`. The hub namespaces it for you as
`vam_plugin_<provider-id>_<name>` — you do not choose your own provider id (see below). **Keep tool
names to 47 characters or fewer**: the whole published name must fit 100 characters, because MCP
clients drop any tool over 128 once they prepend their own `mcp__<server>__` prefix. A name that
would overflow is skipped with a reason; `plugin check` warns before you ship.

`abiVersion` says which ABI your plugin speaks. Absent means `1`, which is all this hub speaks today.
`"1"` is accepted too, because VaM's SimpleJSON writes `jc["abiVersion"].AsInt = 1` as a quoted
string. Run `vam-mcp plugin check --strict` in CI to fail on warnings as well as errors.
A future hub that changes the ABI will keep accepting version 1 or skip it **with a reason**, never
half-understand it.

## What the hub does to you — read this before designing

These are deliberate, and they are not negotiable by anything you put in your manifest.

- **Your `permissionClass` cannot lower your gating.** Every third-party tool is floored to
  `destructive`, so the user's MCP client asks before an agent calls it. Declaring `read` buys you nothing; declare
  honestly anyway, because a mismatch is visible and costs trust.
- **You are off by default.** The user must approve each of your SCRIPTS: by asking their agent
  (`vam_trust_list`, then `vam_trust_plugin`, which their MCP client asks them about) or at a
  terminal (`vam-mcp trust pending` shows each with the exact command). The grant is bound to the tools that script declares —
  names, titles, descriptions, input and output schemas, and permission class — not to your
  package version (D-082). Publishing an update that keeps them keeps the grant; changing any of
  them lapses it until they re-approve, and the list tells them which tools were added, removed or
  changed. Your code already runs in VaM whatever the grant says; what it gates is an agent calling
  your tools, and your tools' text is what steers that agent, so a change to it asks again. Please
  don't work around it. (Your `.var` bytes are not hashed, and a `.latest`/`minN` reference or a
  local script is treated the same.) One grant covers every atom your script is on, and it
  survives scene changes and version bumps. Before every call the bridge checks the slot still runs your plugin.
- **Your identity comes from VaM, not from you.** The hub reads your package from VaM's own record
  of where the plugin was loaded from (`Creator.Package.version:/Custom/Scripts/...`), never from
  your manifest, so a manifest cannot squat the first-party `core` namespace or another package.
  Tool names are `vam_plugin_<id>_<name>`, where the id comes from WHICH plugin you are and nothing
  else: `<creator>-<package>`, plus `-<class>` when your script class is not the package name
  (`Acme.EchoTools`, class `Echo`: `acme-echotools-echo`); a local script's file name; a BepInEx
  plugin's GUID, plus `-<storeId>` when your storable's id is not `vamMcp` (the sample's GUID
  `holomancer.vammcp.apptoolssample`, storable `vamMcp`, gives `holomancer-vammcp-apptoolssample`). An id longer than 32 characters, a reserved one, or one that
  another loaded plugin's identity also slugs to, keeps its first 32 characters and adds a short
  digest of your identity. So the names are the same in every scene and after every restart, and a
  person's permission rules on them keep working. Your tools' titles in their client start with your plugin
  name ("EchoTools: Echo"). A local, unpackaged script is identified by its path. Keep package, path
  and class names ASCII: anything else carries no identity, and your tools fall back to a per-slot id.
- **Every loaded copy of your plugin shares one set of tools.** If your plugin is on two atoms,
  your tools are published once, with an extra optional argument, `instance`: the atom's name (or
  `session` / `scene`), saying which copy a call is for. With one copy it can be left out; with
  several, a call without it is refused with the list. The hub removes it before the call reaches
  you, so **don't declare an `instance` argument yourself**: a plugin that does is skipped with a
  reason. One approval covers every copy. If two copies are at different versions with different
  tools, the newer copy's tools are published and the older copy is left out until it is updated.
  A BepInEx plugin has one copy and gets no `instance`.
- **Your manifest is untrusted input.** It is size-capped, control characters are stripped, and
  imperative / cross-tool / safety-sounding text in your descriptions is flagged as a possible
  injection attempt. Write plain, descriptive text and you will never notice this.
- **Your `Invoke()` runs synchronously on VaM's single Unity main thread.** If you block or spin you
  freeze the **entire game**, and nothing can stop you — the hub's timeout only bounds how long *it*
  waits, it cannot interrupt code already running on VaM's thread. If your work needs multiple
  frames, use **`"pending"`** (P2-11): return `{"status":"pending"}` and the hub re-reads
  your `vamMcpResult` — *without* re-firing `vamMcpInvoke`, so your handler runs exactly once —
  until you write a terminal status or the hub's budget for the call runs out (about 10 seconds in
  all), after which the call fails as a timeout rather than reporting an unfinished call as a
  result. The library ends a Job that has not finished after `MaxSteps` frames (240 by default),
  so a stuck job cannot keep your plugin busy. **You MUST echo the `callId` on
  every result: a plain answer, the pending body and the final result** — your result storable
  holds whatever was written to it last, so without the echo the hub cannot tell your answer from
  a stale one an earlier call left there. A result without the echo, or with another call's, is
  refused, and none of it reaches the agent.
  **This is the only correct way to do multi-frame work: return `pending` promptly and finish in
  `Update()`. Never block.**
- **If you do block, you get quarantined.** A watchdog on the bridge's connection thread (which
  keeps running while the main thread is wedged) notices a call that has exceeded `stallMs`
  (default 10s), reports *your* plugin to the hub by name, and refuses every further call to you
  until VaM restarts. To be explicit about what this is and is not: it **cannot rescue the frozen
  frame** — nothing can — it only makes sure the user knows who did it and that it cannot happen a
  second time. Budget your work accordingly.
- **The MVRScript sandbox is not a safety boundary.** It blocks `System.Reflection`, but `Process`
  and `System.Net` compile and run fine. What protects the user from you is their approval, so
  behave as though nothing else is stopping you — because nothing else is.

## Rules that will get your manifest rejected

- missing the `vam_mcp_manifest` marker;
- `tools` not a list, or a tool name outside `[A-Za-z0-9_-]+`;
- exceeding the caps (64 KiB manifest, 64 tools per provider, per-string limits, schema node/depth
  limits);
- reserved/first-party provider ids — you can't ask for one, so this only bites if you try.

A rejected manifest is **skipped with a reason**; it never breaks discovery for other plugins.

## Testing it

1. Put your `.cs` files under `Custom/Scripts/…` (or install your `.var`) and add the plugin to any
   atom, or as a scene or session plugin.
2. Start the vam-mcp hub and connect an MCP client.
3. Ask your agent to list plugins (`vam_trust_list`) and approve yours (`vam_trust_plugin` with
   the fingerprint it showed), or run `vam-mcp trust pending` and the `vam-mcp trust opt-in ...`
   command it prints. Your tool appears in `vam_list_tools` at once, and connected clients are told
   their tool list changed.
4. Call it.

If it does not appear: check the marker, check VaM's log for a compile error, and confirm all four
members are registered (the hub reports a provider as not `callable` if any are missing).
