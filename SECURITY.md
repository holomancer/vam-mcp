# Security

VaM MCP lets an AI agent drive a running copy of Virt-A-Mate (VaM) on your machine. This page says
how to report a problem, what the security model is, and what it does not protect against. How to
set each permission is in [docs/PERMISSIONS.md](docs/PERMISSIONS.md).

## Reporting a vulnerability

Please report privately through GitHub's **private vulnerability reporting** on this repository
(the **Security** tab, then **Report a vulnerability**). Do not open a public issue for a security
problem. Include the version (`vam-mcp --version`), your MCP client and its version, your VaM
version, and the steps to reproduce.

If the **Report a vulnerability** button is missing, open an issue titled "security contact
request" with no details, and we will reply with a private channel.

Only the latest release gets fixes.

## Your MCP client is the gate

Every tool call goes through your MCP client's permission check. You can allow, ask or deny each
tool there, and VaM MCP does not second-guess an "always allow" you chose. Clients differ in what
they go by:

- **Claude Code** goes by tool name only. It asks about a tool until you allow it, and does not read
  the hints, so a rule that allows everything allows the destructive tools too.
- **Claude Desktop** with the `.mcpb` extension starts every tool at "Needs approval" and groups
  the tools by their hints. With a `claude_desktop_config.json` entry this is untested.
- For any other client, see its own documentation.

VaM MCP helps your client gate the right things in three ways.

**Hints describe the worst case.** Each tool is marked read-only or not, destructive or not,
idempotent or not, and open-world or not, by the worst it can do, with the reason beside it in
`src/vam_mcp/annotations.py`. One judgement call to know about: a capture (`vam_core_capture`, or a
`vam_core_camera` view-set) can replace an earlier image at the path it is given, and is not marked
destructive.

**A few tools can only be called by their own name.** `vam_invoke` calls any tool by name, so
allowing it allows every tool behind it: a rule on one tool holds only if `vam_invoke` is also on
ask or deny. The exceptions are `vam_core_audio_output`, `vam_core_install_package`,
`vam_trust_plugin`, `vam_core_camera_vr`, `vam_lease_human`, `vam_core_browser`, `vam_mcp_update`
and `vam_adapter_vpb_tag_delete`. `vam_invoke` and the `vam-mcp call` command refuse those, so a
rule on their names holds on its own.

**One decision, one tool.** Setting your sound (mute, unmute, volume, an audio device) goes
through `vam_core_audio_output`. The tools that set a value, fire an action or click a control refuse
such a change and name the mode that does it, so one rule in your client covers them all. A scene,
preset, plugin or button can still change your sound. Playing a sound is an ordinary control. In
detail:

- The modes cover every way VaM changes sound: a param, an action ("Unmute"), a plugin's sound
  command, a sound control in a panel (set or press), a volume ramp, and writing a trigger aimed at
  sound. The panel modes act only on a control whose own label (or, unlabelled, whose choices) names
  sound. A ramp does not put the volume back unless asked.
- A pose or `vam_core_storable_json` restore that carries a sound setting among other keys applies
  the rest and names the sound setting it left alone. A reset of a storable that holds a sound
  setting is refused.
- `vam_core_storable_json` refuses a trigger aimed at a sound setting, because the agent could fire
  it itself (a button, an atom moved into a collision trigger, a playing Timeline). Mode `trigger`
  of the sound tool writes one, and takes triggers only.
- UI controls are recognised by the words of their labels, which is a heuristic. A "Breast Volume"
  slider is a size, and a slap-sound plugin's "Breast Slap Volume" is missed the same way.
- Content you load can carry a volume, and `vam_core_press_button` fires whatever trigger the scene's
  author wired to a button. VaM MCP inspects neither (see below).

**Installing from the Hub** is only `vam_core_install_package`, among VaM MCP's own routes. It and
`vam_hub_resources` follow VaM's own switches (Preferences > Security): with "Enable Package
Downloader" or "Enable Hub" off they refuse, and nothing in VaM MCP can turn one on. If VaM's
in-game Hub browser is enabled, assume `vam_core_ui_click` can press its Download buttons, and set
that tool to ask.

## What VaM MCP enforces itself

No client can express these, so they hold whatever your client's settings say.

### Only this machine

The hub listens on 127.0.0.1. The in-VaM plugin dials the hub, and the two prove to each other that
they hold the same link token. The hub generates a token on start and writes it into the plugin's
config and into its own per-run `claude_mcp/bridge_info.json`, which only your account may read and
which goes when the hub stops. You can supply the token instead (`VAM_MCP_TOKEN`, or
`vam-mcp configure`); it is copied into `bridge_info.json` too when `VAM_MCP_VAM_ROOT` names the
install.

### A write scope

A tool that takes a file path can write only under `<VaM>/Saves`, never into `BepInEx` or
`AddonPackages`, nor into VaM MCP's own `Saves/vam_mcp` (checkpoints, install records, imported
audio, default screenshots), where only the hub writes. A capture path must be an image. These write
elsewhere by design:

- `vam_core_install_package` adds a `.var` to `AddonPackages` and unpacks older archives into
  `AddonPackages`, `Custom/` and `Saves/`.
- `vam_core_mount_package` with `enable: true` removes a disabled package's `.disabled` marker.
- `vam_core_save` and `vam_core_overwrite_look` write looks and presets into VaM's own preset
  folders.
- `vam_core_ui_file` can save into `Custom/` as well as `Saves/`, through VaM's own file dialog.
- `vam_mcp_update` and auto-update replace VaM MCP's own files: its folder and its plugin DLL.
- The hub keeps its lease file, launch log and link token beside the install.

Tools that press VaM's or a plugin's controls (`vam_core_ui_click`, `vam_core_ui_set`,
`vam_core_invoke_action`, `vam_core_press_button`, `vam_core_invoke_binding`), the VPB tag tools,
and plugins you add (`vam_core_plugin`) make VaM or that plugin write wherever it normally writes.

### No web address where VaM expects a file

A url spot takes only a file: a path inside the install, a package address
(`Creator.Package.Version:/...`, `SELF:/...`), or an absolute path on a local drive (`C:/...`). The
url spots are:

- a url param (a browser's address is `BrowserGUI.url`, an image panel's is its image url, and a
  plugin slot `plugin#N` is one too), and that param's own text box in VaM's UI;
- a `vam_core_storable_json` trigger action aimed at a url param;
- the scene audio library's `clips[].url`.

A web address (`://`, `//`, `www.`, `http:`, `javascript:`, `data:` and the like, with control
characters and `\` read as a browser would), a bare host such as `hub.virtamate.com` (VaM's browser
reads the host from a scheme-less url) and a network share are refused at every one of them,
through every tool. A file-path action (`vam_core_invoke_action`) takes a file in the install only,
since an action may write. So no generic tool can point VaM's web browser, an image panel or the
audio library at the network.

Ordinary text is not a url spot. A string param, a plugin's text field or one of VaM's own text
fields takes a web address, because a device server's `ws://127.0.0.1:12345` is something you may
well ask an agent to type.

The one route for a web page is `vam_core_browser`. It opens an `http(s)://` address with no user
name or password, or a local page (`file:///<drive>:/...`, never a network share), in a WebBrowser
or WebPanel atom. It has its own name so that your client can ask about each address, and it accepts
only printable ASCII, so the prompt shows what loads. VaM's own web browser setting applies, and so
does its site list, which this tool checks twice: on the address, as VaM does, and on the site the
address really names (its last two labels and port). VaM's own check reads the 2nd and 3rd labels
and does not stop at `?` or `#`, so `https://x.virtamate.com.example.com/` passes it; a person
typing into VaM's address bar still meets only that weaker check. When either check blocks a page,
nothing changes. A local page skips the site list, as it does in VaM.

What is left open: a value already at a url spot of the same storable (a person put it there)
round-trips through `vam_core_storable_json`; a plugin that reads a string as an address connects
where that string says; and pressing a browser atom's own buttons (Home, a link on its page) can
still navigate, within VaM's site list.

### Two calls for an irreversible operation

Loading, overwriting or restoring a scene, overwriting a saved look, and removing an atom take two
calls. The first previews, changing nothing, and returns a single-use token. The token lasts 15
minutes and is bound to the preview's arguments and to the scene's atom list: adding, removing or
renaming an atom invalidates it, a param change does not.

The commit acts only with that token, and must name the target again (the scene, look, atom or
checkpoint), so your client's prompt shows what will be replaced or deleted. Options it leaves out
come from the preview, except `autoCheckpoint: false` and `merge: true`, which it must repeat
because they change what is being approved. An option it gives that differs from the preview (other
than `timeout`) is refused.

Loading or restoring checkpoints the open scene first unless the caller passes
`autoCheckpoint: false`. Other tools can lose work in one call (pressing a control, the file dialog,
applying a preset, removing a plugin); their hints mark them destructive.

### One session at a time changes VaM

The lease keeps two agents from trampling each other. Freezing the scene takes it like any other
change. It is coordination between cooperating sessions, not a security boundary: only sessions
attached to the hub honour it, and with no VaM folder known it gates nothing.

### Checks on what is installed

An install from the Hub or from a file you have needs HTTPS to the Hub, the size the Hub declared, a
real `.var` (a ZIP with `meta.json`), a safe file name and a full local path, and never writes over
a different file unless `replace: true` says to, which moves the old file to
`Saves/vam_mcp/replaced/`. A `\\server\share` path is refused unless `network: true` is given, and
so are a mapped network drive and a symlink or junction that leads to a share, each recognised
without opening the share. VaM MCP does not decide which packages may be installed: what the Hub
serves, or you have as a file, can be installed. The tool has its own name so that your client can
ask first.

Older archives (`.vac`, loose `.zip`, folders) are unpacked by VaM MCP, not by VaM, under stricter
rules than VaM's own. The whole archive is refused if any entry:

- is absolute, names a drive or network path, or climbs out with `..`;
- holds a NUL, `:` or another character Windows refuses, or uses a reserved Windows or short name;
- is a link, or is too long;
- lands in VaM MCP's own `Saves/vam_mcp/`, or collides with another entry.

An archive is capped at 20,000 entries (read before its index is parsed) and 4 GiB. Nothing is
written until all of it passes, and what an install wrote (files, folders, its record) is removed if
a later step fails. Plugin code (`.cs`, `.cslist`, `.dll`) is named in the result wherever it lands,
because a scene can load it without VaM's per-package prompt. Dependency names from an archive are
passed on only when they look like a package name.

### VaM MCP's private files stay private

An install or a sound import does not copy VaM MCP's private files from where VaM MCP keeps them,
nor a live link token from anywhere.

**By place:** the link token's folder (`<VaM>/claude_mcp`), the plugin's config
(`BepInEx/config/vam.mcp.bridge.cfg`), the hub's state folder (`%LOCALAPPDATA%\vam-mcp` and the one
`VAM_MCP_STATE_DIR` names), the trust file, `config.toml`, and Claude Desktop's config. A source
that is one of them, is inside one, or is a folder that holds one (the VaM folder itself) is
refused, naming the place and never what is in it. It is recognised by where the path leads and by
the file's identity, so another spelling, a junction, a symlink, a hard link, a subst drive or this
computer's own share does not get round it. It is checked again on the file that actually opened,
and a path that cannot be resolved is refused.

**By content:** a token can also sit in a config written anywhere (`vam-mcp configure
--client-config`, or `~/.claude.json` after `claude mcp add --env`). So every file an install would
place is read first, after decompression and inside a `.var`, and one holding a link token in use
now (the plugin's, the pinned one, a running hub's) is refused without naming the token.

Not covered: an old token, a token under 16 characters, a token inside an archive that is itself one
of the placed files, the trust file or `config.toml` copied somewhere else, and a way to this disk
that Windows reports as another disk (a WSL share, a WebDAV server on this computer, a mirror drive)
unless the file holds a live token.

### Third-party plugins wait for your approval

Third-party VaM plugins are untrusted: their tools are invisible until you approve the plugin, by
asking your agent (`vam_trust_plugin`, which has its own name so that your client can ask you) or at
a terminal (`vam-mcp trust opt-in`). The approval is bound to the plugin's script and to what it
declares (every tool's name, text, schemas and permission class), not to its version: an update that
changes any of those has to be approved again.

Before approval, `vam_trust_list` shows the agent the declared tools' names, titles and descriptions.
That is the plugin's own text, so it is cleaned, capped, and flagged when it looks like
instructions, and the list adds any flagged input-schema text, escaped. Approving a plugin with
flagged tools needs `acknowledgeFlagged: true`, and the agent gets the tools' output schemas only
after approval (a flagged one is named, its text withheld). Plugin tools always count as destructive
and open-world.

Approval admits the plugin's typed tools and their text. It does not wall the plugin off: like any
VaM plugin's, its ordinary settings and actions stay reachable through the generic tools
(`vam_core_set_param`, `vam_core_invoke_action`), and any Keybindings commands it publishes through
`vam_core_invoke_binding`. Its MCP tool interface itself (`vamMcpArgs`, `vamMcpInvoke`,
`vamMcpResult`, `vamMcpManifest`) is refused to the generic tools, including a trigger aimed at it
and a `vam_core_storable_json` read of it, so its MCP tools cannot be called around the approval.

### A setup screen with fixed text

When part of the setup is missing, the setup screen inside VaM shows what, with commands to copy.
Its words are fixed. The only values in it from outside the plugin are the port from its own
settings and version numbers checked to be digits and dots. It never opens a link. Its only
actions on the outside are in the Updates section, where you can have the hub ask GitHub for a release
or install one, and turn the daily check and auto-update on or off.

## Which routes run plugin code

Several tools run plugin code, as VaM itself does. None is refused, because refusing them would
leave no way to load a plugin preset with its settings; set them to ask if that matters to you.

- `vam_core_plugin` (add, reload), marked destructive and open-world.
- `vam_core_apply_preset` with a preset that lists plugins: a Person's general preset can carry a
  `PluginManager`, and loading it adds those plugins.
- Loading a scene that lists plugins: `vam_core_load_scene_commit`, `vam_core_restore_commit`, or
  picking a scene in VaM's file dialog (`vam_core_ui_file` select). VaM's file dialog confirms a
  file anywhere in the install; outside `Saves/` it needs that file named as `target`, so that it
  is in the call your client shows, and a save there stays in `Saves/` or `Custom/`.
- A `vam_core_storable_json` restore of a `PluginManager` storable's `plugins` (atom, scene or
  session), which copies a plugin stack with its settings.
- A preset store's load action through `vam_core_invoke_action` (`LoadPresetWithPath`, or
  `LoadPreset` on the chosen preset), which is the same load as `vam_core_apply_preset`, and a
  plugin's own file action, its path inside the VaM install or a package address. VaM's own scene
  load is not run this way: the refusal points at `vam_core_load_scene`, which previews and
  checkpoints first.
- `vam_core_set_param` on a plugin slot (`plugin#N` on a `PluginManager`), a url param: VaM compiles
  the script the path names, from the install, a package or a local drive, as `vam_core_plugin` add
  does.

A preset load or a `PluginManager` restore says in its reply which plugins it added and which it
removed.

## Permissions you can give without a terminal

Approving a plugin, moving your view in VR, opening a web page in VaM, installing an update and
taking VaM for yourself are ordinary tools with their own names (`vam_trust_plugin`,
`vam_core_camera_vr`, `vam_core_browser`, `vam_mcp_update`, `vam_lease_human`), so your client can
ask you about each. The human lease lapses after 4 hours unless you set another time. A plugin tool
that declares audio or network use is gated by your client like any other plugin tool.

## What it does not protect against

- **A client you set to "always allow".** That is your setting.
- **Text the agent reads from VaM.** Scene and atom names, plugin UI text, log lines and Hub
  descriptions are written by whoever made that content, and can carry instructions aimed at the
  agent (prompt injection). VaM MCP strips hidden characters from prose (descriptions, log lines,
  plugin messages) and caps it. Names, ids and paths come back unchanged, but any holding hidden or
  instruction-like content is flagged, with an escaped copy, in an `untrusted` field on the result.
  That lowers the risk; it does not remove it. Gate the tools that change things accordingly.
- **Files the agent names.** `vam_core_install_package` (its `file` argument) and
  `vam_core_audio_import` copy a file from any full local path into VaM.
  - `vam_core_install_package` reads a network share only with `network: true`, which is in the
    call your client shows beside the path: Windows offers your credentials to that server. A
    device, pipe or stream path is never a share. `vam_invoke` refuses this tool, so a rule on its
    name holds on its own.
  - `vam_core_audio_import` never reads a share. It accepts only a file whose bytes are audio and
    writes only under `Saves/vam_mcp/audio/`. It is an ordinary tool: the careful profile allows it
    and `vam_invoke` reaches it, so set it to ask if that matters to you.
- **An approved plugin's own code.** VaM's script sandbox blocks `System.Reflection` but not process
  spawning or network access. That code runs inside VaM whatever the approval says; what the
  approval gates is the agent calling the plugin's tools. An update with the same tools keeps the
  approval, so its new code is called under it.
- **Content that carries state.** A preset, a scene or Timeline data can set a volume or anything
  else it contains when loaded, and a scene's button can do anything a trigger can when pressed; VaM
  MCP does not inspect them.
- **Another program running as you.** The in-VaM plugin listens on nothing (it dials the hub), but
  a program running under your account can read the link token from
  `BepInEx/config/vam.mcp.bridge.cfg` or `claude_mcp/bridge_info.json` and stand in for the hub,
  bypassing every hub rule.
- **A hung plugin.** VaM runs plugins on its one main thread. The hub detects a stall and says which
  plugin caused it, but cannot rescue the frame.

VaM's own security settings (plugins, the web browser, non-whitelisted sites, the Hub) are yours to
change in VaM's preferences. VaM refuses a plugin script that calls their setters, and VaM MCP never
changes one: `vam_core_security_pref` only reads them.
