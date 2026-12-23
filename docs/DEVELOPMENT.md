# Developing VaM MCP

**An MCP server that lets any AI agent understand and drive [Virt-A-Mate](https://hub.virtamate.com/).**

[![CI](https://github.com/holomancer/vam-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/holomancer/vam-mcp/actions/workflows/ci.yml)

This is the developer's guide: how VaM MCP is put together, every way to install and configure it,
and how to build and test it. If you only want to use it, start with the [README](../README.md).

The hub speaks MCP over stdio, accepts the in-VaM plugin's connection, and
publishes 81 tools (85 with VPB installed). It runs on Windows only, as VaM does.

## What this is

VaM MCP exposes VaM's live control surface to AI agents through the
[Model Context Protocol](https://modelcontextprotocol.io). The goal: **anything a human can do in
VaM, an agent should be able to understand and do**, from setting a parameter to moving atoms,
driving the camera, loading and saving scenes, and taking screenshots.

It is designed in three layers:

1. **Core control.** The generic control surface: read and set any parameter, atoms, camera, scene,
   screenshots.
2. **Extended deterministic tools.** Higher-level operations that are hard to get right and useful
   to everyone: occlusion-aware camera framing, reliable on-demand content loading, lighting,
   saving and applying looks.
3. **Third-party tools.** A VaM plugin author adds a small amount of code to their plugin to
   register MCP tools of its own, without touching this project. The running hub discovers them (it
   looks through VaM's plugins while connected) and shows a plugin's tools once a person has
   approved that plugin. The author guide is [`examples/README.md`](../examples/README.md); a
   one-file helper library and a packaged sample plugin are in
   [`plugins/mcp-tools-sample/`](../plugins/mcp-tools-sample/).

Offline scene authoring (assembling scene JSON on disk) is out of scope: this project only drives a
running VaM.

## Installing it

VaM MCP is **two separate programs** on one machine, talking over loopback. They cannot be merged:
your MCP client launches the hub as a subprocess and speaks MCP over stdin/stdout, while the plugin
has to live inside VaM's own process to touch its objects at all. VaM runs Mono/.NET 3.5, where the
MCP SDK and modern TLS do not exist, and network I/O on Unity's main thread freezes the game.

| | what it is | how you install it |
|---|---|---|
| **The plugin** | a BepInEx DLL inside VaM | download `VamMcpBridge.dll`, copy it into `BepInEx/plugins/` |
| **The hub** | this Python MCP server: the tools and the safety rules | add it in your MCP client |

The release zip (next section) carries both. By hand, the install is three steps:

1. **Install BepInEx 5.4.x** (x64, Unity Mono build) into your VaM folder. The plugin is built
   against the BepInEx 5 API; BepInEx 6 is not supported. Run VaM once so it generates
   `BepInEx/config/` and `BepInEx/plugins/`.
2. **Copy `VamMcpBridge.dll`** into `<VaM>/BepInEx/plugins/`.
3. **Add the MCP server** in your client.

On first start the hub generates a link token and writes it into the plugin's config itself, so
there is nothing to copy and no command to run. If it finds more than one VaM install, or none
(detection only knows a few common folder names), it refuses rather than guessing: set
`VAM_MCP_VAM_ROOT` to your VaM folder. Turn this off with `VAM_MCP_SELF_PROVISION=false`.

### Quick start: the release zip

Each [release](https://github.com/holomancer/vam-mcp/releases/latest) has a zip,
`vam-mcp-<version>-win64.zip`, with both halves and its own Python, so nothing else needs
installing. (`python scripts/build_bundle.py --plugin <VamMcpBridge.dll>` builds the same zip from a
checkout.) It is laid out like your VaM folder:

```
BepInEx/plugins/VamMcpBridge.dll    the plugin
vam-mcp/python/                     python.org's embeddable Python 3.14, as shipped
vam-mcp/boot.py                     starts the version vam-mcp/current.json names
vam-mcp/app/<version>/              the hub and its dependencies
vam-mcp/vam-mcp-<version>.mcpb      the Claude Desktop extension
vam-mcp/README.txt, LICENSE.txt     the install steps and the licence
```

1. **Install BepInEx 5.4.x** into your VaM folder and run VaM once (see the plugin section below).
2. **Extract the zip into your VaM folder**, the folder that holds `VaM.exe`, keeping its folders.
3. **Point your AI app at the bundle's Python and `boot.py`**, with your VaM folder named. For a
   VaM in `D:\VaM`:

   ```json
   {
     "mcpServers": {
       "vam": {
         "command": "D:\\VaM\\vam-mcp\\python\\python.exe",
         "args": ["D:\\VaM\\vam-mcp\\boot.py"],
         "env": {"VAM_MCP_VAM_ROOT": "D:\\VaM"}
       }
     }
   }
   ```

   Or let VaM MCP write it: `D:\VaM\vam-mcp\python\python.exe D:\VaM\vam-mcp\boot.py configure
   --vam-root D:\VaM --dry-run` shows which files it would change (Claude Desktop's config, or the
   one `--client-config` names), and the same line without `--dry-run` merges in that entry, with
   a pinned link token beside `VAM_MCP_VAM_ROOT`. `... boot.py connect <app> --vam-root D:\VaM`
   prints the entry or install line for another AI app. The
   bundle has no `vam-mcp` command: wherever this page says `vam-mcp <command>`, run
   `D:\VaM\vam-mcp\python\python.exe D:\VaM\vam-mcp\boot.py <command>`.
4. **Start VaM, then your AI app.** The hub writes the link token into the plugin's config, and
   logs `VaM connected`.

That entry never changes: an update unpacks a new `vam-mcp/app/<version>/` beside the old one and
switches `current.json` (see "Updates" below).

### The developer path (a source checkout)

This runs the hub from a git clone, for working on VaM MCP itself:

```bash
python -m pip install -e .
vam-mcp                 # or: python -m vam_mcp
```

**Add it to your client:** `vam-mcp connect <client>` prints the exact snippet or install line
(it writes nothing). Clients: `claude-code`, `claude-desktop`, `cursor`, `vscode`, `codex`, `gemini`;
add `--vam-root <folder>` to pin the install. ChatGPT and claude.ai web are unsupported: their
connectors run in the vendor's cloud, which cannot reach a hub on your PC.

```bash
vam-mcp connect claude-code    # prints: claude mcp add --scope user vam -- <this python> -m vam_mcp
```

VaM MCP speaks MCP on **stdin/stdout**, so it is normally launched by your MCP client rather
than by hand. **Any number of sessions can use it at once:** each one attaches to one shared hub per
user, starting it in the background if none is running, so VaM's single link is shared. The hub
exits a couple of minutes after the last session leaves. `vam-mcp hub status` and `vam-mcp hub stop`
inspect and stop it; to restart it, run `hub stop` and then use VaM MCP from any session, which
starts a fresh one. Every hub appends to one log, `hub-<port>.log` in the state folder
(`%LOCALAPPDATA%\vam-mcp`). If the VaM port is held by something that is not the shared hub (for
example another VaM MCP that did not stop), the session still starts, and its `vam_health` tool
names the port and the process holding it.

**Sessions share the one running VaM through a lease**, so one cannot load a scene, move the camera
or change atoms under another's batch. Any call that changes VaM takes the lease automatically when
it is free. While another session holds it, the call is refused with a queue position and can be
retried. Reads never need it. Freezing the scene takes it like any other change. Stopping a motion or
a frame-time run is exempt: any session may stop one. Agents use the `vam_lease` tool to hold it
across a batch.

**When you want to drive VaM by hand**, ask your agent to take the lease for you (`vam_lease_human`,
which your client can ask you about) or run `vam-mcp lease human on`, and `off` when done: agents then
queue behind you instead of acting under your hands. It lapses on its own after 4 hours unless you
ask for a different time (`--hours`, at most 24). `vam-mcp lease status` shows who holds it. The
format is specified in [docs/lease/SPEC.md](lease/SPEC.md).

**Use an absolute command.** Clients launch the server with their own PATH, and a venv or
`pip install --user` usually leaves `vam-mcp` off it, so a bare `vam-mcp` can fail to start with
only a generic error. Point at the Python that has VaM MCP installed and run the module.

For **Claude Desktop** there is also an extension bundle, tested on a fresh VaM install; the `claude_desktop_config.json` entry below is untested (see
[docs/SUPPORT.md](SUPPORT.md)). Every tool starts at "Needs approval"; the extension's
page groups the read-only ones, so Settings > Desktop app > Extensions > Manage > VaM MCP, then
Read-only tools > Always allow, lets the reading tools through while everything else still asks.
The release zip carries it as `vam-mcp/vam-mcp-<version>.mcpb`; from a checkout,
`python scripts/build_mcpb.py` writes `dist/vam-mcp-<version>.mcpb` from the committed files (it
refuses a dirty tree), and `--validate` checks it with the official `mcpb` tool. Drag it onto
Settings > Desktop app > Extensions and, optionally, set the VaM folder in its settings. No Python
or uv install is needed: Claude Desktop uses a `uv` on your PATH if there is one and otherwise
downloads its own, and the bundle installs the exact dependency versions in `requirements.lock` on
Python 3.12. The first start needs internet access to fetch them. If the extension fails to install
or start, install uv yourself (`winget install astral-sh.uv`) and restart Claude Desktop. Before
updating or removing the extension, quit Claude Desktop and any other session using VaM MCP: the
shared hub runs from the extension's folder while it is up.

A Claude Desktop entry (`claude_desktop_config.json`) looks like:

```json
{
  "mcpServers": {
    "vam": {
      "command": "C:/path/to/vam-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "vam_mcp"]
    }
  }
}
```

In **Claude Code**, register it from a terminal (`--scope user` makes it available in every project;
the default scope is the current project only). `vam-mcp connect claude-code` prints this line for
your own install. Plugin approvals persist on their own (in `<state dir>/trust.json`); to add a
setting, put `--env KEY=value` before `--transport stdio`, or the CLI reads the name as another
`KEY=value` pair:

```bash
claude mcp add --transport stdio --scope user vam -- C:/path/to/vam-mcp/.venv/Scripts/python.exe -m vam_mcp
```

`claude mcp list` shows it; `claude mcp remove vam` takes it out again.

### The other half: the in-VaM plugin

The hub on its own does nothing to VaM. The plugin is a **BepInEx** plugin that lives inside the
game and dials out to the hub.

1. **Install BepInEx 5.4.x** (x64, Unity Mono build; BepInEx 6 is not supported) into your VaM
   folder. Run VaM once so it generates `BepInEx/config/` and `BepInEx/plugins/`.
2. **Download `VamMcpBridge.dll`** from the
   [latest release](https://github.com/holomancer/vam-mcp/releases/latest) and copy it into
   `<VaM>/BepInEx/plugins/`. It is prebuilt and attested ([RELEASING.md](RELEASING.md)), and one
   build fits every install of a given VaM version. Or
   [build it yourself](#building-the-plugin-yourself).
3. **Start VaM.** The hub has already written the link token into the plugin's config (see above),
   so normally there is nothing else to do. Run the configurator instead only when the hub could not
   write it itself (two installs, an unusual folder, or `VAM_MCP_SELF_PROVISION=false`), or when you
   want a fixed token pinned in your client config:

   ```bash
   vam-mcp configure --plugin-dll path/to/VamMcpBridge.dll    # --dry-run shows the diff first
   ```

   It finds your VaM install, generates one link token, and writes it to both places that read one:
   `<VaM>/BepInEx/config/vam.mcp.bridge.cfg` for the plugin, and `VAM_MCP_TOKEN` in your MCP
   client's config for the hub. Both files are
   **merged, not overwritten**: other MCP servers and other plugin settings are preserved. The DLL
   is copied into `BepInEx/plugins/`, and anything already there is backed up first.

   If more than one VaM install is found it refuses rather than guessing; pass `--vam-root`. A DLL
   that is missing, is not a Windows assembly, or is implausibly small is refused before a token is
   generated, so a mistyped path changes nothing.

   `--plugin-dll` is optional: omit it if you copied the DLL yourself, and the command still writes
   the token and says whether the plugin is there.

   Then start VaM: the plugin dials `127.0.0.1:8760` and the hub logs `VaM connected`.

   **When the plugin cannot reach a working setup, VaM tells you.** A VaM MCP window opens on the
   left of the screen saying what is wrong (your AI app is not running it yet, the plugin and the
   server do not match or are different versions, or no AI app is connected) and what to do, with a
   Copy button for each command. It never opens a link. Its Updates section ([below](#updates)) can
   start an update check or an update and change the two update settings; nothing else in it acts
   outside VaM. Drag it by its heading. Close it and a small VaM MCP badge at the top left keeps the
   state in a few words, with a **Details** button that brings the window back. VaM's F1 settings
   window (the BepInEx Configuration Manager) has two VaM MCP rows. **Setup screen**: its **Open
   setup screen** button shows the window in any state, even when everything works, and its toggle
   stops the window opening on its own. **Status badge**: *Always*, *With Menu* (the default: only
   while VaM's menu is showing) or *Off*. The plugin's other settings stay in
   `BepInEx/config/vam.mcp.bridge.cfg`, deliberately hidden from F1: `vam-mcp configure` writes the
   token and port there, and the rest are for troubleshooting. VaM's message log gets the same
   words, which is where to read them in VR: the window draws on the desktop only. (The commands it
   shows are the release zip's own, `vam-mcp\python\python.exe vam-mcp\boot.py ...`, run in a
   terminal opened in the VaM folder.)

   `vam-mcp uninstall` removes what `configure` added (the client-config entry and the plugin's
   token), leaving everything else; `--dry-run` shows it first.

**The link is authenticated.** A connection without the right token is refused, because any program
on the machine can reach a loopback port.

### Other commands

```bash
vam-mcp doctor                                   # check the setup, with a fix per problem; --json for an issue
vam-mcp vam launch --scene Saves/scene/X.json   # desktop-mode launch (agents: vam_process); refuses a second instance
vam-mcp vam status                               # who launched VaM, and any instance it did not
vam-mcp vam close                                # closes only the VaM this session launched
vam-mcp vam close --keep-logs run1               # ...after COPYING its logs to Saves/vam_mcp/runs/run1-<UTC>/
vam-mcp vam memory --seconds 30                  # VaM's and the system's memory through the OS (works while VaM hangs)
vam-mcp call vam_core_get_param '{"atom": "Person", "storable": "scale", "param": "scale"}'  # for scripts: one tool, JSON out
vam-mcp call --stream                            # for scripts: one JSON request per stdin line, one reply line each
```

`vam-mcp call` lets a script call any of the hub's tools through the same gates an agent meets,
the lease included: a change takes the lease when it is free and is refused with `lease_held`
(retriable) while another session holds it. It prints the result as JSON (or the hub's error
`{category, retriable, message}`) and exits 0 on a result, 1 on a refusal or failure, 2 on bad
arguments and 3 when there is no hub to reach or the connection is lost (130 on Ctrl+C). A
failure after the request was sent is exit 1, `internal`, because the call may have been applied.
Two things it will not do for you. The tools your MCP client gates by name (audio output, installs,
plugin approval, the human lease, the web browser, the VR camera,
VaM MCP updates, deleting or merging VPB tags and tag categories) are refused, because a script has
nobody to ask: ask your agent instead (for an update, `vam-mcp update` is the terminal's own route;
for VPB tags, VPB's own Tag Editor). And a two-call operation's
commit token belongs to the connection that previewed, so
run the preview and its `_commit` as two lines of one `--stream` (each line is
`{"tool": ..., "arguments": {...}}`, UTF-8). Run from a Claude session, a script shares that
session's lease, and its exit gives back only a lease that run took itself, and only while that
same hold stands and the session's vam server is not connected: a lease the session already held,
or took again since (through its vam server, a script or `vam_lease`), stays held; run by hand,
keep VaM across a batch by using `--stream`, with `vam_lease` acquire first
and release last. The undo stack (`vam_core_undo`) is kept the same way: per Claude session (the
lease's session id), not per connection. So a change a `vam-mcp call` makes from a Claude session
lands on that session's stack, shows in its `vam_core_undo {"mode": "list"}`, and can be taken
back from its MCP connection. Outside any Claude session, each `vam-mcp call` run is a session of
its own (`proc:<pid>` of the process it starts), so its changes can be taken back within that run
(one `--stream`) but not by the next run; set `VAM_LEASE_SESSION` to the same value for every run to
share one stack.
In Windows PowerShell 5.1 the JSON argument loses its inner double quotes on the
way to a program, so escape them (`'{\"atom\": \"Person\"}'`) or feed `--stream` from a
script.

`vam launch` records who started VaM in the lease, so `vam close` never closes a VaM someone else is
using. For the two-call operations (load, overwrite or restore a scene, overwrite a saved look, remove
an atom), your MCP client's own tool permissions decide whether it asks you first. Each still previews before it
commits, and loading or restoring checkpoints the open scene first. The commit names the target
again (so your client's prompt shows what will be replaced or deleted); its other options come from
the preview, except `autoCheckpoint: false` and `merge: true`, which it must repeat because they
change what is being approved. Installing content is one
call, `vam_core_install_package`: a Hub package by name, a Hub resource by its id (including older
`.vac` scenes and `.zip` archives attached on the Hub), or a `.var`, `.vac`, `.zip` or folder you
already have. Older folders (`Textures/`, `Import/morphs/` and the like) land in their modern
homes, and a record of every file written goes to `Saves/vam_mcp/installs/`. If the Hub will not
serve something (paid and not bought, or removed) it says so. An install never writes over a
different file unless you pass `replace: true`, and then it moves the old one to
`Saves/vam_mcp/replaced/`. Set your client to ask before that tool if you want a say.

### Updates

The hub checks this repository's GitHub releases once a day (the first check a minute after it
starts) and remembers the answer in `<state dir>/update-check.json`. When a release is newer than
the hub or the plugin, `vam_health` says so, with what to do, and your agent tells you once.
A release zip install also updates itself (`auto_update`, below, on by default). Otherwise, or
with `auto_update` turned off, it updates only when someone asks: an agent through the
`vam_mcp_update` tool (`vam_invoke` and `vam-mcp call` refuse it, so your AI app can ask you about it
by name, like installs and plugin approval), a person at a terminal (`vam-mcp update`, below), or a
person pressing Update now in VaM (below).

- `check` asks GitHub and changes nothing.
- `apply` takes the version `check` reported, which must be the latest. It downloads both halves
  and checks each against the size and sha256 the release lists (a file without a sha256 is never
  downloaded) before it switches either. The hub's new version is unpacked beside the old one,
  started once to check it runs, then named current; the shared hub restarts into it as soon as no
  call is running and no session holds the VaM lease. The plugin is swapped only while VaM is
  closed, under the lease, and the old DLL is kept outside `BepInEx/plugins`; with VaM running it
  waits, staged, and the hub installs it once VaM closes. The reply says what was applied, what is
  staged, what is left (close VaM, restart your AI app) and the sha256 of each file it checked.
- `rollback` puts back the previous hub version and the plugin the last update replaced. It needs
  no network.

From a terminal, the same update:

```bash
vam-mcp update              # check the latest release and report; changes nothing
vam-mcp update --apply      # download and verify both halves, then switch them
vam-mcp update --rollback   # put back what the last update replaced; no network
```

Only the release zip's hub updates itself. A hub installed with pip or uvx, a source checkout, or
Claude Desktop's extension is updated the way it was installed; `apply` says how, and still
updates the plugin. VaM MCP is not on PyPI, so a pip install's hub is reinstalled from the new
release's source (its Source code archive, or `git pull` in a checkout). Where `vam-mcp` is not
on PATH, run it as `python -m vam_mcp update` with the Python VaM MCP is installed in;
`vam_health`'s `update.how` spells the command for the install it runs from, and names none for
the extension.

**In VaM.** The setup screen (F1, then "Open setup screen" under VaM MCP) has an Updates section
while the plugin is linked to a 1.2 or newer hub: what is waiting, Update now, Check now, and the
two settings below as buttons that write `config.toml`. Update now runs the same `apply` as the
tool, for both halves, without asking your AI app: it is you pressing a button in your own VaM.
Check now asks GitHub at once, even with the daily check off or from a source checkout, and shows
what it found. A setting the environment sets can't be changed there, and the screen says so.
When a release is waiting and no AI app is connected, a small update panel opens by itself, once
per version and state; "Not now" keeps it shut for that version, though a failed update still
shows, and it never opens by itself for a version you rolled back from. When the hub has
installed a release and only waits to restart into it, the screen says "restarting", and Update
now asks it again to restart as soon as nothing is using it. A press gets its answer on the next
heartbeat. Check now waits five minutes between requests, Update now a minute between installs,
and each setting three seconds between writes.

**The two settings** (in `config.toml` or the environment, below):

- `update_check` (`VAM_MCP_UPDATE_CHECK`), **on** by default: the daily check. Off, the hub makes no
  request of its own; `vam_mcp_update`, `vam-mcp update` and Check now in VaM still check when
  asked, and what Check now finds is shown.
- `auto_update` (`VAM_MCP_AUTO_UPDATE`), **on** by default, and does nothing while `update_check`
  is off (VaM's setup screen then says it waits for the daily check). Turn it off with
  `auto_update = false` in `config.toml`, or the button in VaM's setup screen. On, the hub
  applies a release the daily check found, by itself, the same way `apply` does, with these
  limits:
  - Only the release zip's install. A pip, uvx, source or Claude Desktop extension install is
    updated the way it was installed; `vam_health` says so in `auto_update.blocked`, and VaM's
    setup screen shows no auto-update switch for such a hub.
  - A release that was applied or staged is not tried again. A failed one is retried after a
    day (a hub restart does not reset that wait), and a version you rolled back is never applied
    again by itself (a newer one is).
  - A release that speaks another wire protocol is never applied while VaM runs: it waits, held,
    and both halves are applied together once VaM is closed. One with another attach protocol
    waits while an AI app is attached, and its restart waits until every AI app has disconnected.
  - A release that does not say which protocol it speaks (1.1.0 and older) is never applied by
    itself; you can still apply it.

  `vam_health` shows an `auto_update` block while it is on or has done something: `on`, the last
  result (`applied`, `staged`, `held` with a `reason`, `failed` with an `error`) and when, the
  next try after a failure, and whether a restart waits for AI apps to disconnect. `vam-mcp doctor`
  shows the last result too. What it did is kept in `<state dir>/auto-update.json`.

Both settings take effect without restarting the hub: the hub reads them again before each check
and each auto-update pass, from `config.toml` when the file set them. A value set in the real
environment still wins. If `config.toml` becomes unreadable while the hub runs, each setting the
environment does not set counts as off until the file is fixed, and `vam_health` names the file in
`auto_update.config_error` (`vam-mcp doctor` says what is wrong with it).

No automatic check is made from a source checkout (a git clone installed with `-e`).

### Configuration

Every setting comes from the **environment** or the **config file**, never from a tool argument.
What a person decides per call (approving a plugin, the human lease, moving the view in VR) is a
tool with its own name, so their MCP client can ask them.

**The config file** is `config.toml` in the hub's state folder (`%LOCALAPPDATA%\vam-mcp`), or the file
`VAM_MCP_CONFIG` names. It takes the settings below without the
`VAM_MCP_` prefix, in lower case:

```toml
vam_root = "D:/Games/VaM"
self_provision = false
hub_linger = 60
```

A real environment variable wins over the file, and a blank one does not hide it. A typo, a wrong type,
broken TOML or a `VAM_MCP_CONFIG` naming a missing file stops the hub with a message naming the
setting (never its value), and `vam-mcp doctor` reports it; `doctor`, `hub stop` and `uninstall`
still run. `state_dir` cannot be set there, because the file lives in it. A token kept in the file
is as exposed as one in your MCP client's config: both are readable by anything running as you.

| Variable | Purpose |
|----------|---------|
| `VAM_MCP_CONFIG` | The config file to read instead of `<state dir>/config.toml`. Environment only. |
| `VAM_MCP_PORT` | Loopback port the in-VaM plugin dials (default `8760`). A malformed value is a hard error, not a silent default. |
| `VAM_MCP_HUB_LINGER` | Seconds the shared hub stays up after its last session detaches (default `120`), so restarting your client does not drop VaM's link. |
| `VAM_MCP_STATE_DIR` | Where the shared hub's attach file, its log, plugin approvals and the config file live (default: `%LOCALAPPDATA%\vam-mcp`). Environment only. |
| `VAM_MCP_LEASE_FILE` | Where the shared VaM lease lives (default: `<VaM>/claude_coord/vam_lease.json`, beside the install the hub resolved). With no VaM root known, nothing is gated and `vam_health` says so. |
| `VAM_MCP_TRUST_FILE` | Where plugin approvals are persisted (default `<state dir>/trust.json`, the file `vam_trust_plugin` and `vam-mcp trust` both use). |
| `VAM_MCP_TOKEN` | Shared secret the in-VaM plugin must present. **Unset means the hub generates one per start** and writes it into the plugin's config, never "no auth". A pinned one is also written to `<VaM>/claude_mcp/bridge_info.json` when `VAM_MCP_VAM_ROOT` is set. The token itself is never logged; if it cannot be provisioned, the hub's log says why and how to connect. |
| `VAM_MCP_VAM_ROOT` | Which VaM install to use. Needed when more than one is present **or when detection misses yours** (it only knows a few common folder names). Detection **refuses rather than guessing**, because writing the token into one install while you run the other fails silently. Without a known root, tools that write files refuse and the lease gates nothing. |
| `VAM_MCP_SELF_PROVISION` | Let the hub write the link token into `<VaM>/BepInEx/config/vam.mcp.bridge.cfg` and its per-run `<VaM>/claude_mcp/bridge_info.json` on startup, so there is no command to run (`true`/`false`, **default on**). It MERGES the config rather than overwriting it, removes its `bridge_info.json` when it stops (and a stale one that would shadow a pinned token), and **refuses if it finds more than one VaM install** rather than guessing. Two hubs on different ports sharing one install take turns: the later one's token wins. |
| `VAM_MCP_UPDATE_CHECK` | Let the hub ask GitHub once a day whether a newer VaM MCP has been released, and say so in `vam_health` (`true`/`false`, **default on**). The first check is a minute after the hub starts, the answer is remembered in `<state dir>/update-check.json`, and nothing is installed by it. It governs only this automatic check: `vam-mcp update` always checks. No check is made from a source checkout (a git clone installed with `-e`); the Claude Desktop extension is checked like any other install. |
| `VAM_MCP_AUTO_UPDATE` | Apply a release the daily check finds without asking (`true`/`false`, **default on**, and off whenever `VAM_MCP_UPDATE_CHECK` is). Only the release zip's install; a release applied or staged is not tried again and a failed one is retried after a day; a release of another wire protocol only while VaM is closed ("Updates" above). Read again before each pass, so a change in `config.toml` needs no restart. |

### Enabling a third-party plugin

Third-party VaM plugins can register their own MCP tools, and they are **off by default and
invisible** until you approve the plugin. Until then the agent sees what VaM says the plugin is
(package, script, version), a fingerprint, and the tools it declares: their names, titles and
descriptions, so you know what you are approving. That text is the plugin's own, and whoever
wrote it could have aimed it at the agent, so it passes the same scan as any outside text:
descriptions are cleaned and capped, a tool whose text looks like instructions is flagged, and any
flagged input-schema text is shown escaped.
Approving a plugin with flagged tools needs an explicit acknowledgement (`acknowledgeFlagged:
true`). The agent sees the tools' output schemas only after approval.

To approve one, ask your agent. It calls `vam_trust_list` (reads only) and then
`vam_trust_plugin` with the fingerprint the list showed. That tool is marked destructive and
open-world, and `vam_invoke` refuses it, so allowing `vam_invoke` does not allow it. Keep it on ask in
your MCP client. Revoking works the same way.

An approval is bound to the tools the plugin declares (their names, text, schemas and permission
class), not to its version: **an update that keeps those tools stays approved, and one that changes
any of them is listed again**, with which tools were added, removed or changed. If a tool's text
looks like instructions to an agent, approving needs
`acknowledgeFlagged: true` as well; the list shows the flagged text, including any from a tool's
input schema (an output schema is only named as flagged). An approval takes effect at once, and
connected clients are told their tool list changed.

The same can be done at a terminal, which also shows a waiting plugin's tool names:

```bash
vam-mcp trust pending
vam-mcp trust list
vam-mcp trust opt-in <plugin> --hash <hash from pending>
vam-mcp trust opt-out <plugin>
```

## Troubleshooting

Start with **`vam-mcp doctor`** in a terminal. It reads your settings, the VaM folder, BepInEx, the
plugin, its link token, the lease, the shared hub and whether VaM is running, and prints a fix
under each problem. When a release newer than this VaM MCP or the installed plugin is waiting, its
`updates` line says which half is behind, its fix gives the same routes as `vam_health`'s
`update.how`, and the verdict reads "all good; an update is waiting": news, not a problem, so the
exit code does not change. It writes nothing and never prints a token; it exits 1 when something
needs fixing, and `vam-mcp doctor --json` is the same report to paste into an issue (it contains
your folder paths, which can include your Windows user name: edit them out if you mind). Doctor
checks the terminal's own `VAM_MCP_*` settings; your MCP client may give the hub different ones,
and when a running hub was started with different settings, doctor says so.

When VaM is not connected, the `vam_health` tool names ONE cause and the action for it. The causes:

| Cause | What it means | What to do |
|---|---|---|
| `no_vam_root` | The hub does not know where VaM is installed. | Set `VAM_MCP_VAM_ROOT` (or pass `--vam-root` to `vam-mcp configure`). |
| `no_bepinex` | VaM is there, BepInEx is not. | Install BepInEx 5.4.x (x64, Unity Mono) and run VaM once. |
| `no_plugin` | BepInEx is there, `VamMcpBridge.dll` is not in `BepInEx/plugins/`. | Copy the DLL there, then start VaM. |
| `no_token` | The plugin has no link token, so it cannot authenticate. | Restart the hub so it provisions one, or run `vam-mcp configure`; then restart VaM. |
| `token_mismatch` | Hub and plugin hold DIFFERENT tokens; the plugin is refused. | Run `vam-mcp configure` to issue one token to both, then restart VaM. |
| `waiting_for_vam` | Everything is installed; VaM is simply not running. | Start VaM. If it is running, check its log for `VaM MCP`. |
| `refused_handshake` | VaM dialled in and the hub turned it away (a bad token or a protocol mismatch). | Follow the reason `vam_health` gives; usually re-run `vam-mcp configure` or update the plugin. |
| `update_only` | VaM proved the token but its plugin speaks another link protocol, so the hub linked it for updates only. | Update both halves (`vam_mcp_update`, or Update in VaM's setup screen), then restart VaM. |

If a tool you expect is missing, your client is showing the list it fetched when it connected:
`vam_list_tools` shows the live list, and `vam_invoke {name, arguments}` calls a tool by name.

## Safety

This project drives a running application on your machine on an agent's behalf. The full model, and
what it does not protect against, is in [SECURITY.md](../SECURITY.md). In short:

- Your MCP client is the gate. Every tool's hints describe its worst case, for a client that goes by
  hints. A rule on one tool holds only if `vam_invoke`, which calls most tools by name, is also on ask
  or deny.
- Five irreversible operations take two calls, a preview and then a commit with its single-use token:
  loading, overwriting or restoring a scene, overwriting a saved look, and removing an atom. Loading
  or restoring checkpoints first. Other tools can lose work in one call; their hints mark them
  destructive.
- Setting your sound is one tool, `vam_core_audio_output`, so you can deny or ask for it alone. The
  tools that set a value, fire an action or click a control refuse it (UI controls by a label
  heuristic). A scene, preset, plugin or button can still change it.
- Tools that take a path write only under `<VaM>/Saves`, with the exceptions SECURITY.md lists. The
  hub listens on loopback only, with a link token.
- One session at a time changes VaM. The lease coordinates cooperating sessions; it is not a security
  boundary.
- Third-party plugins are untrusted: off by default, and invisible until the user approves them. An
  approval is bound to the script and the tools it declares. VaM's script sandbox blocks
  `System.Reflection` but not process spawning or network access.
- A hung plugin cannot be rescued. The hub detects a stall on VaM's main thread, names the plugin and
  quarantines it, but the frozen frame is not recoverable.
- Configuration fails loudly. A malformed setting, config file or trust file stops the hub rather than
  starting with silently empty rules. A `VAM_MCP_*` variable that nothing reads (a typo, or a removed
  switch) is ignored with one warning naming it, never its value, and `vam-mcp doctor` lists it; a
  config-file key nothing reads stops the hub.

What gates what, with ready-made Claude Code permission profiles, is in
[docs/PERMISSIONS.md](PERMISSIONS.md). What it runs on, and which clients are tested, is in
[docs/SUPPORT.md](SUPPORT.md). Changes are in [CHANGELOG.md](../CHANGELOG.md).

## Repository map

| File | Purpose |
|------|---------|
| [docs/TOOLS.md](TOOLS.md) | Every published tool, generated from the code; readable with the server disconnected. |
| [docs/PERMISSIONS.md](PERMISSIONS.md) | What gates what, and ready-made client permission profiles. |
| [examples/README.md](../examples/README.md) | The plugin author guide: give your VaM plugin its own MCP tools. |
| [plugins/mcp-tools-sample/](../plugins/mcp-tools-sample/) | The helper library (`VamMcpTools.cs`, MIT) and the MCP Tools Sample plugin. |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | How to contribute: sign-off, licences, the gates. |
| [docs/RELEASING.md](RELEASING.md) | How a release is built and attested. |
| [docs/ui-control-limits.md](ui-control-limits.md) | What the `vam_core_ui_*` tools read and press, what their results mean, and what they cannot do. |
| [docs/lease/SPEC.md](lease/SPEC.md) | The lease file that lets sessions share one VaM: its format and rules. |
| [docs/vam-posing-facts.md](vam-posing-facts.md) | How a VaM Person behaves when you pose it. |
| [docs/recipes/dock-check.md](recipes/dock-check.md) | How to check a contact from three views. |
| [AGENTS.md](../AGENTS.md) | The rules, gates and traps for anyone, person or agent, changing the code. |
| [evals/README.md](../evals/README.md) | The two evals: can an agent finish real tasks, and does it pick the right tool. They call a model. |

## Development

Requirements: Python >= 3.11.

```bash
python -m pip install -e ".[dev]"
ruff check . && ruff format --check .   # lint + format gate
mypy                                    # strict type-check
pytest                                  # tests
python scripts/mutate.py sweeps/<name>.json    # mutation sweep (see below)
```

[AGENTS.md](../AGENTS.md#the-local-gates) lists every gate and what each needs.

### Working with your own VaM

Most of the work needs no VaM: the tests run the plugin against a committed stub. To try a change in
your own VaM:

- `VAM_MCP_VAM_ROOT` names the install the hub and the build script use.
- A hub you start for a test needs its own `VAM_MCP_PORT`, `VAM_MCP_STATE_DIR` and
  `VAM_MCP_LEASE_FILE`, and `VAM_MCP_SELF_PROVISION=false`. Without them it uses your real install's
  state and rewrites its plugin's config. (The test suite sets this up itself.)

To put a development build of the plugin into VaM:

1. Build it: `python scripts/build_plugin.py dist/VamMcpBridge.dll bepinex/*.cs`.
2. Take the lease (`vam_lease acquire`), then check VaM is closed. The DLL is locked while VaM runs,
   and without the lease another session may start VaM before you copy.
3. Back up `<VaM>\BepInEx\plugins\VamMcpBridge.dll`, then copy the new one over it.
4. Restart the hub so that it runs the same code: `python -m vam_mcp hub stop`, then call any tool
   (`vam_health` will do) from an MCP session. That session starts the hub again with its own
   settings. A `hub serve` started by hand gets your shell's environment instead, which may lack
   `VAM_MCP_VAM_ROOT` and the rest.
5. Release the lease last.

The [evals](../evals/README.md) run by hand only. The task eval reads your own VaM folder, scene and
plugin from `eval.local.json`, which git ignores.

Keep notes about your own setup in `AGENTS.local.md`, which git ignores. Never commit captures, logs,
recordings or scene names from your own VaM. If an agent tool keeps a planning folder of its own in the
checkout, add that folder to `.git/info/exclude`.

### How a change lands

One branch and one pull request per change. CI runs on every pull request to `main`. A change is
squash-merged with an explicit message, `gh pr merge --squash --subject "<title>" --body "<why>"`,
because GitHub's default message copies the text of every commit in the branch.
[CONTRIBUTING.md](../CONTRIBUTING.md) has the sign-off and the steps.

### Mutation sweeps

`pytest` says the tests pass. A sweep asks the harder question: **if the code were broken, would
anything notice?** `scripts/mutate.py` applies one break at a time from a committed JSON spec, runs
the named tests, and restores the file. A mutation that survives marks behaviour the tests do not
hold in place.

```bash
python scripts/mutate.py sweeps/bindings-op.json          # run it
python scripts/mutate.py sweeps/bindings-op.json --list   # just show the mutations
```

Specs live in [`sweeps/`](../sweeps/), one per behaviour they protect. A sweep is not a per-commit
gate, because a C# sweep re-runs the test host once per mutation and takes minutes. Run one when you
add a guard and want evidence that the tests hold it. A survivor can also mean the sweep's own command
leaves out the file holding the test it needs; the tool says so when it reports one.

A mutant that makes a test hang does not stall the sweep: each mutant's run is stopped after five
times the clean baseline's run time (never under two minutes) and counted KILLED with a `TIMEOUT`
label, and the summary line says how many kills were timeouts. A `TIMEOUT` kill still means a test
waited with no deadline, so give that wait one: the test should fail the mutation, not outlast it.

A mutant that does not compile is reported as `INVALID` with the compiler's message, never as KILLED,
and the sweep fails: rewrite its `replace`.

Stopping a run stops its whole process tree (`taskkill /T` on Windows), and so does interrupting
the sweep (Ctrl-C). An MSBuild node or the C# compiler server reused by a run would be in that
tree and might belong to another session's build, so `scripts/mutate.py` runs every command with
`MSBUILDDISABLENODEREUSE=1`, `UseSharedCompilation=false` (MSBuild reads it as the property, as
`-p:UseSharedCompilation=false` would set it) and `DOTNET_CLI_USE_MSBUILD_SERVER=0`. That is its
`RUN_ENVIRONMENT`, the one place to change it; the sweep specs need nothing.

### Building the plugin yourself

This builds the plugin against your own VaM install. The build references VaM's own Mono-2.0/3.5
assemblies rather than the framework's, which is what makes the compiler reject any .NET-4-only API
VaM could not run.

The build is **reproducible**. It uses Roslyn from a .NET SDK (`dotnet`; the newest stable
SDK, or the one `--sdk <version>` names) with `-deterministic+ -langversion:5`, and compiles the
sources in a fixed order:

```bash
python scripts/build_plugin.py --vam-root "<VaM>" "<VaM>/BepInEx/plugins/VamMcpBridge.dll" bepinex/*.cs
```

The same sources, SDK, VaM/BepInEx DLLs and output file name give a byte-identical DLL; change any
of them and the bytes change. It writes `VamMcpBridge.dll.buildinfo.json` beside the DLL: the SDK,
the SHA-256 of the compiler binaries, of every source in order, of every VaM/BepInEx reference and
of the output, plus the git commit. To check a release against the source, install that SDK and run
`python scripts/build_plugin.py --verify VamMcpBridge.dll.buildinfo.json`: it rebuilds from your
checkout, names any source that differs and any reference from another VaM version, and prints
MATCH or DIFFERENT.

No .NET SDK? `--framework-csc` builds with the compiler that ships with the Windows .NET Framework
(`C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`) instead. That DLL works the same in
VaM, but it is not reproducible and comes with no build record.

`--vam-root` is optional: without it the script uses `VAM_MCP_VAM_ROOT`, then the same detection
the hub uses, and refuses rather than guessing between two installs. A missing compiler, VaM folder
or reference is an error that names it, never a "successful" build with no DLL. `--check` compiles
everything (the plugin, `examples/`, the in-VaM test fixtures, the plugin-side sample) to temporary
DLLs.
Shells that do not expand `bepinex/*.cs` (PowerShell, cmd) are fine: the script expands it.

Pass the sources as a glob, not as a list of names: every `.cs` in `bepinex/` is part of the plugin,
one partial class spread over many files, and a missing one is a compile error.

The output path is positional; an unknown flag is an error. `vam-mcp configure` refuses a DLL under
32 KB, because a tiny assembly loads in VaM and does nothing.

### Continuous integration

CI ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)) runs on Windows with Python 3.12 for
every pull request to `main`, with no VaM:

- ruff, strict mypy and the Python tests;
- the hygiene check, which refuses internal references;
- the source lint, which refuses APIs VaM's sandbox or this project bans, and the tool-surface budget;
- a compile check of the plugin against a committed stub of VaM's API, the plugin's C# tests, and
  those of the helper library and sample plugin;
- `pip-audit` of the locked dependencies;
- a packaging check (`python scripts/package_check.py --install`): build the wheel and sdist, refuse
  any file that is not meant to ship, install the wheel into a fresh venv and run it.

Python 3.11 is supported but not run in CI, so run the gates on it locally. The test that compares the
plugin's build with the recorded one (`tests/test_plugin_refs.py`) needs one exact .NET SDK and is
skipped in CI; the release workflow installs that SDK and makes the same check. What a real VaM does
is checked live, through the MCP tools.

### Live scripts and images

These need a running VaM. Each one's docstring says how to run it and what it changes:

- over the bridge port, with the shared hub stopped: `scripts/live_verify.py`,
  `scripts/safety_model_live.py`, `scripts/ui_live.py`, `scripts/batch_paged_reads_live.py`,
  `scripts/ba_control_live.py`, `scripts/plugin_watchdog_live.py`,
  `scripts/client_and_withdrawal_live.py`, `scripts/impostor_hub.py`;
- through the hub: `scripts/live_smoke.py` and `scripts/smoke_probe.py`;
- on a test VaM folder: `scripts/live_update_e2e.py`.

`tests/fixtures/vam/` holds plugins to load into VaM by hand. `VamMcpOversizeFixture.cs` checks
that a manifest over the size limit is skipped without hiding the other plugins' tools.

| images | made by |
|---|---|
| `branding/logo_128.png`, `logo_256.png`, `logo_512.png`, `logo_1024.png` | `branding/icon-gen/gen_logo.py` |
| `branding/hub/01_how_it_connects.png` | `branding/hub/gen_diagram.py`, which pastes `logo_256.png` |
| `branding/hub/02_hub_rejection.webp` | a screenshot, no script |

## License

**The vam-mcp Licence 1.0** (SPDX `LicenseRef-vam-mcp-1.0`). VaM MCP is free to use, for your own
scenes or for paid work. You can change it for yourself or inside your own organisation, and you can
share copies as long as they're unchanged and free of charge. A changed copy can't be shared
with anyone else: send the change to me instead, as a pull request or a message, and if it's good it
goes into the next release for everyone. That keeps one VaM MCP, so nobody has to work out which
copy is the real one. If you use a changed copy and I ask for the change, you send it. Whatever you
make with VaM MCP, your scenes and your own plugins included, stays yours.

Because changed copies can't be shared, VaM MCP is source-available rather than open source: the
source is public so you can read exactly what it does. The full terms are in [`LICENSE`](../LICENSE).

Each file's `SPDX-License-Identifier` header says which licence it is under. The helper plugin authors
copy into their own plugins, `VamMcpTools.cs`, is **MIT**, as are the template in
[`examples/`](../examples/) and the sample plugin, so your plugin keeps your own licence. The MIT text is
at the end of `LICENSE`.
