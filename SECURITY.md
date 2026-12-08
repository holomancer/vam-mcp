# Security

VaM MCP lets an AI agent drive a running copy of Virt-A-Mate (VaM) on your machine. This page says
how to report a problem, what the security model is, and what it does not protect against.

## Reporting a vulnerability

Please report privately through GitHub's **private vulnerability reporting** on this repository
(the **Security** tab, then **Report a vulnerability**). Do not open a public issue for a security
problem. Include the version (`vam-mcp --version`), your MCP client and its version, your VaM
version, and the steps to reproduce.

If the **Report a vulnerability** button is missing, open an issue titled "security contact
request" with no details, and we will reply with a private channel.

Only the latest release is supported with fixes (or `main`, until the first release).

## The security model

**Your MCP client is the gate** (decision D-047). The clients we have checked (Claude Code, and
Claude Desktop with a `.mcpb` extension) ask you before a tool runs unless you allow it; for other
clients, see their own documentation. You can allow, ask or deny each tool, and VaM MCP does not
second-guess an "always allow" you chose. To help your client gate the right things:

- **Each tool's hints describe its worst case as we assessed it** (read-only, destructive,
  idempotent, open-world), with the reason recorded per tool (`src/vam_mcp/annotations.py`). One
  judgement call to know about: a capture (`vam_core_capture`, either mode, or a
  `vam_core_camera` view-set) can replace an earlier image at the path it is given, and is not
  marked destructive. Claude Desktop groups a `.mcpb` extension's permission prompts by these
  hints (seen with a probe extension); for a `claude_desktop_config.json` entry this is untested.
  Claude Code gates by tool name only.
- **A rule on one tool holds only if `vam_invoke` is also on ask or deny.** `vam_invoke` calls any
  tool by name, so allowing it allows every tool behind it. The exceptions are
  `vam_core_audio_output`, `vam_core_install_package`, `vam_trust_plugin`, `vam_core_camera_vr`,
  `vam_lease_human` and `vam_core_browser`, which `vam_invoke` refuses, so a rule on their names
  holds on its own.
- **One decision, one tool.** Changing your sound (mute, unmute, volume, an audio device) goes
  through `vam_core_audio_output`, so you can deny or ask for that one tool; every other first-party
  tool refuses it and names the mode that does it (D-048). Its modes cover every way VaM changes
  sound: a param, an action ("Unmute"), a plugin's sound command, a sound control in
  a panel (set or press), a volume ramp, and writing a trigger aimed at sound. One name, so one
  rule in your client covers them all; `vam_invoke` refuses it and every mode's own name. The panel
  modes act only on a control whose own label (or, unlabelled, whose choices) names sound; a ramp
  does not put the volume back unless asked. A pose or `storable_json` restore that carries a sound
  setting among other keys applies the rest and names the sound setting it left alone; a reset of a
  storable that holds a sound setting is refused. `vam_core_storable_json` refuses a trigger aimed
  at a sound setting, since the agent could fire it itself (a button, an atom moved into a
  collision trigger, a playing Timeline): write it with mode `trigger`, which takes triggers only.
  UI
  controls are recognised by the WORDS of their labels (a "Breast Volume" slider is a size; a
  slap-sound plugin's "Breast Slap Volume" is missed the same way), a heuristic, and content you
  load can still carry a volume (see below). Among VaM MCP's own install paths, installing from the
  Hub is only `vam_core_install_package`. It and `vam_hub_resources` follow VaM's own Hub switches (Preferences > Security): with "Enable Package Downloader" or "Enable Hub" off they refuse, and nothing in VaM MCP can turn one on. If VaM's in-game Hub browser is enabled,
  `vam_core_ui_click` may be able to press its Download buttons (not verified live), so set that
  tool to ask.

**What VaM MCP still enforces itself**, because no client can express it:

- **Loopback only.** The hub listens on 127.0.0.1, and the in-VaM plugin, which dials the hub,
  must present a link token. The hub generates one on start and provisions it into the plugin's
  config and its own per-run `claude_mcp/bridge_info.json` (owner-only, removed when the hub
  stops), unless you supply one (`VAM_MCP_TOKEN`, or `vam-mcp configure`); a supplied one is
  copied into `bridge_info.json` too when `VAM_MCP_VAM_ROOT` names the install.
- **A write scope.** A tool that takes a file path can write only under `<VaM>/Saves`, never into
  `BepInEx` or `AddonPackages`, nor into VaM MCP's own `Saves/vam_mcp` (checkpoints, install
  records, imported audio, default screenshots: only the hub writes there), and a capture path
  must be an image. Three things write elsewhere
  by design: `vam_core_install_package` adds a `.var` to `AddonPackages` and unpacks older
  archives into `AddonPackages`, `Custom/` and `Saves/` (below), `vam_core_save` mode look writes into VaM's own
  preset folder, and the hub keeps its lease file and launch log beside the install. Tools that press VaM or plugin controls (`ui_click`, `ui_set`, `invoke_action`,
  `press_button`, `invoke_binding`) and plugins you add (`vam_core_plugin`) can make VaM or that plugin
  write wherever it normally writes.
- **No web addresses at a url spot.** A url spot takes only a file: a path inside the install,
  a package address (`Creator.Package.Version:/...`, `SELF:/...`), or an absolute path on a local
  drive (`C:/...`). The url spots are a url param (a browser's address is `BrowserGUI.url`, an
  image panel's is its image url, a plugin slot `plugin#N` is one too), a url param's own text box
  in VaM's UI, a `storable_json` trigger action aimed at a url param, and the scene audio
  library's `clips[].url`. A web address (`://`, `//`, `www.`, `http:`, `javascript:`, `data:` and
  the like, with control characters and `\` read as a browser would), a bare host such as
  `hub.virtamate.com` (VaM's browser reads the host from a scheme-less url) and a network share
  are refused at every one of them, through `set_param`, `storable_json` and `ui_set` alike. A
  file-path action (`invoke_action`) takes a file in the install only, since an action may write.
  Text is text: a string param, a plugin's text field or one of VaM's own text fields takes a web
  address, because a device server's `ws://127.0.0.1:12345` is what the user asked to type
  (refusal audit phase 2, D-053). So no generic tool can point VaM's web browser, an image panel
  or the audio library at the network. The one route for a web page is `vam_core_browser`
  (phase 2b): it opens an `http(s)://` address with no user name or password, or a local page
  (`file:///<drive>:/...`, never a network share), in a WebBrowser or WebPanel atom; your client
  asks about that exact address every time, and only printable ASCII is accepted, so the prompt
  shows what loads. VaM's own web browser setting applies, and so does its site list, which this
  tool checks twice: on the address, as VaM does, and on the site the address really names (its
  last two labels and port). VaM's own check reads the 2nd and 3rd labels and does not stop at
  `?` or `#`, so `https://x.virtamate.com.example.com/` passes it; a person typing into VaM's
  address bar still meets that weaker check. A page either check would block changes nothing.
  A local page skips the site list, as it does in VaM. Residuals: a value already at a url spot of the same storable
  (a human put it there) round-trips through `storable_json`; a plugin that reads a string as an
  address connects where that string says; pressing a browser atom's own buttons (Home, a link
  on its page) can still navigate, within VaM's domain allow-list.
- **Four irreversible operations take two calls**: loading, overwriting or restoring a scene, and
  removing an atom. Each first PREVIEWS (changing nothing) and returns a single-use, two-minute
  token bound to the preview's arguments and to the scene's atom list: adding, removing or renaming
  an atom invalidates it, a param change does not. The COMMIT acts only with that token, and must
  name the target again (the scene, atom, checkpoint or path), so your client's prompt shows what
  will be replaced or deleted. Options it leaves out come from the preview, except
  `autoCheckpoint: false` and `merge: true`, which it must repeat because they change what is being
  approved; an option it gives that differs from the preview (other than `timeout`) is refused. Loading or restoring checkpoints the open scene first unless the caller passes
  `autoCheckpoint:false`. Other tools can lose work in one call (pressing a control, the file
  dialog, applying a preset, removing a plugin); their hints mark them destructive.
- **One session at a time changes VaM** (the lease), so two agents do not trample each other.
  Freezing the scene takes the lease like any other change (D-051). The lease
  is coordination between cooperating sessions, not a security boundary: only sessions attached to
  the hub honour it, and with no VaM folder known it gates nothing.
- **Installs keep their integrity checks**, from the Hub or from a file you have: HTTPS to the
  Hub, the size it declared, a real `.var` (a ZIP with `meta.json`), a safe file name, a full local
  path (a `\\server\share` network path is refused, and so are a mapped network drive and a
  symlink or junction that leads to a share, each read without opening the share), and
  never writing over a different file. VaM MCP does not decide
  which packages may be installed: if the Hub serves it (or you have the file), it can be
  installed, and your client asks first.
- **Older archives (`.vac`, loose `.zip`, folders) are unpacked by VaM MCP, not by VaM**, under
  stricter rules than VaM's own: the whole archive is refused if any entry is absolute, names a
  drive or network path, climbs out with `..`, holds a NUL, `:` or another character Windows
  refuses, uses a reserved Windows or short name, is a link, is too long, lands in VaM MCP's own
  `Saves/vam_mcp/`, or collides with another entry; it is capped at 20,000 entries (read before
  the archive's index is parsed) and 4 GiB. Nothing is written until all of it passes, and what an
  install wrote (files, folders, its record) is removed if a later step fails. Plugin code (`.cs`,
  `.cslist`, `.dll`) is named in the result wherever it lands, because a scene can load it
  without VaM's per-package prompt. Dependency names from an archive are passed on only when they
  look like a package name.
- **An install or a sound import does not copy VaM MCP's private files from where VaM MCP keeps
  them, nor a live link token from anywhere** (D-071). By place: the link token's folder
  (`<VaM>/claude_mcp`), the plugin's config (`BepInEx/config/vam.mcp.bridge.cfg`), the hub's state
  folder (`%LOCALAPPDATA%\vam-mcp` and the one `VAM_MCP_STATE_DIR` names), the trust file,
  `config.toml`, and Claude Desktop's config. A source that is one of them, is inside one, or is a
  folder that holds one (the VaM folder itself) is refused, naming the place and never what is in
  it. It is recognised by where the path leads and by the file's identity, so another spelling, a
  junction, a symlink, a hard link, a subst drive or this computer's own share does not get round
  it; it is checked again on the file that actually opened; and a path that cannot be resolved is
  refused. By content, for a config written anywhere (`vam-mcp configure --client-config`,
  `~/.claude.json` after `claude mcp add --env`): every file an install would place, after
  decompression and inside a `.var`, is read first, and one holding a link token that is in use
  now (the plugin's, the pinned one, a running hub's) is refused without naming the token. Not
  covered: an old token, a token under 16 characters, a token inside an archive that is itself one
  of the placed files, the trust file or `config.toml` copied somewhere else, and a way to this disk
  that Windows reports as another disk (a WSL share, a WebDAV server on this computer, a mirror
  drive) unless the file holds a live token.
- **Third-party VaM plugins are untrusted**: their tools are invisible until you approve the
  plugin, by asking your agent (`vam_trust_plugin`, which your client asks you about and
  `vam_invoke` refuses) or at a terminal (`vam-mcp trust opt-in`). The approval is bound to the
  plugin's script and its declared surface (every tool's name, text, schemas and permission class),
  not its version: an update that changes any of those is asked about again. Before it, `vam_trust_list` shows the agent the
  declared tools' names, titles and descriptions (the plugin's own text, so it passes the
  external-text scan: cleaned, capped, and flagged when it looks like instructions), plus any
  flagged input-schema text, escaped; approving a plugin with flagged tools needs
  `acknowledgeFlagged: true`, and the agent gets the tools' output schemas only after approval (a
  flagged one is named, its text withheld). Plugin tools always count as destructive and open-world. The hub discovers plugins
  while it is connected to VaM (proven live 2026-11-13), so an approved plugin's tools do reach an
  agent. What approval covers: it admits the plugin's typed tools and their text. It does not wall
  the plugin off: like any VaM plugin, its ordinary settings and actions stay reachable through the
  generic tools (`set_param`, `invoke_action`, each gated by your client), and any Keybindings
  commands it publishes through `vam_core_invoke_binding`. Its MCP tool interface itself
  (`vamMcpArgs`, `vamMcpInvoke`, `vamMcpResult`, `vamMcpManifest`) is refused to the generic
  tools, including a trigger aimed at it and a storable_json read of it, so its MCP tools cannot
  be called around the approval.
- **Which routes run plugin code.** Several do, as they do in VaM itself:
  - `vam_core_plugin` (add, reload), marked destructive and open-world;
  - `vam_core_apply_preset` with a preset that lists plugins: a Person's general preset can carry a
    `PluginManager`, and loading it adds those plugins;
  - loading a scene that lists plugins: `vam_core_load_scene_commit`, `vam_core_restore_commit`, or
    picking a scene in VaM's file dialog (`vam_core_ui_file` select), each a destructive commit
    your client gates. VaM's file dialog confirms a file anywhere in the install; outside `Saves/`
    it needs that file named as `target`, which your client shows, and a save there stays in
    `Saves/` or `Custom/`.

  - a `vam_core_storable_json` restore of a `PluginManager` storable's `plugins` (atom, scene or
    session), which copies a plugin stack with its settings;
  - a preset store's load action through `vam_core_invoke_action` (`LoadPresetWithPath`, or
    `LoadPreset` on the chosen preset), the same load as `vam_core_apply_preset`, and a plugin's own
    file action, its path inside the VaM install or a package address. VaM's own scene load is
    not run this way: it points at `vam_core_load_scene`, which previews and checkpoints first;
  - `vam_core_set_param` on a plugin slot (`plugin#N` on a `PluginManager`), a url param: VaM
    compiles the script the path names, from the install, a package or a local drive, as
    `vam_core_plugin` add does.

  None of these is refused: each is a tool your client asks you about, and refusing them left no
  way to load a plugin preset WITH its settings (refusal audit, 2026-11-18). A preset load or a
  PluginManager restore says in its reply which plugins it added and which it removed.

**The in-VaM setup screen shows only fixed text.** When part of the setup is missing it shows
what, with commands to copy; it never opens a link or runs anything, and the only
values in it from outside the plugin are the port from its own settings and a protocol version
checked to be digits and dots.

**No grant needs a terminal.** Plugin approval, moving your view in VR, opening a web page in
VaM and the "human" lease are tools your client asks you about
(`vam_trust_plugin`, `vam_core_camera_vr`, `vam_core_browser`,
`vam_lease_human`;
the human lease lapses after 4 hours unless you set another time). A plugin tool that declares
audio or network use is gated by your client like any other plugin tool; the old switches for
those classes are no longer read.

## What it does NOT protect against

- **A client you set to "always allow".** That is your setting (D-047).
- **Text the agent reads from VaM.** Scene and atom names, plugin UI text, log lines and Hub
  descriptions are written by whoever made that content, and can carry instructions aimed at the
  agent (prompt injection). VaM MCP strips hidden characters from prose (descriptions, log lines,
  plugin messages) and caps it; names, ids and paths come back unchanged, but any holding hidden or
  instruction-like content is flagged, with an escaped copy, in an `untrusted` field on the result.
  That lowers the risk; it does not remove it. Gate the tools that change things accordingly.
- **Files the agent names.** `vam_core_install_package` (its `file` argument) and
  `vam_core_audio_import` copy a file from any full local path you or the agent name into VaM.
  `vam_core_install_package` reads a network share (a `\\server\share\...` path, a mapped network
  drive or a link to one) only with `network: true`, which your client shows beside the path:
  Windows offers your credentials to that server. A device, pipe or stream path is never a share.
  `vam_core_audio_import` never reads a share: it is not gated by your client. The install is
  gated by your client on its own, and `vam_invoke`
  refuses it. `vam_core_audio_import` accepts only a file whose bytes are audio, writes only under
  `Saves/vam_mcp/audio/`, and is an ordinary tool: the careful profile allows it, and `vam_invoke`
  reaches it, so set it to ask if that matters to you.
- **An opted-in plugin's own code.** VaM's script sandbox blocks `System.Reflection` but not process
  spawning or network access; the opt-in is the boundary. The trust hash covers a plugin's declared
  surface, not its version or package bytes (D-082): an update with the same tools keeps the
  approval, so its new code is called under it. That code runs inside VaM whatever the approval
  says; what the approval gates is the agent calling its tools, and a change to their text or
  schemas asks again.
- **Content that carries state.** A preset, a scene or Timeline data can set a volume or anything
  else it contains when loaded; VaM MCP does not inspect it (D-048 lists these residuals).
- **Another program running as you.** The in-VaM plugin listens on nothing (it dials the hub), but
  a program running under your account can read the link token from
  `BepInEx/config/vam.mcp.bridge.cfg` or `claude_mcp/bridge_info.json` and stand in for the hub,
  bypassing every hub rule.
- **A plugin changing VaM's web or Hub settings.** VaM's own setters for its plugin settings
  refuse a call from an MVRScript plugin, but the web browser, non-whitelisted domains and Hub
  setters do not (IL, 2026-11-19), so an approved plugin's own code could change those. VaM MCP
  never changes any of VaM's security settings: `vam_core_security_pref` only reads them, and
  switching one on or off is your own act in VaM's preferences.
- **A hung plugin.** VaM runs plugins on its one main thread; the hub detects and attributes a
  stall but cannot rescue the frame.
