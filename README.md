<p align="center"><img src="branding/logo_256.png" alt="VaM MCP" width="160"></p>

# VaM MCP

*This is free to use and create with. If it helps you make something, a free sub to your Patreon would be a lovely, thank you 😉*

Give your AI assistant of choice full control over VaM.

## How to install
`Replace C:\VaM with your own VaM folder. If its path has a space in it, put each path in single quotes and & first in PowerShell, like & 'D:\My Games\VaM\vam-mcp\python\python.exe' 'D:\My Games\VaM\vam-mcp\boot.py' doctor.`

<details>
<summary>Let your agent install VaM MCP</summary>

This needs an agent app that can run commands and edit files on your PC, like Claude Code, Cursor, Codex CLI or Gemini CLI. Paste this into your agent:
```text
Install VaM MCP into my Virt-A-Mate (VaM) on this Windows PC, using only the official sources below.
1. Ask me where my VaM folder is (the one with VaM.exe in it) and wait for my answer. Check VaM is closed before you change anything in that folder.
2. If the folder has no BepInEx\core folder yet, download BepInEx_win_x64_5.4.23.4.zip from https://github.com/BepInEx/BepInEx/releases/tag/v5.4.23.4, check its sha256 against the digest GitHub lists for that file on the release, and extract it into my VaM folder. Never BepInEx 6.
3. Download vam-mcp-<version>-win64.zip from the latest release at https://github.com/holomancer/vam-mcp/releases and check its sha256 against the digest GitHub lists for it on that release. If they differ, stop and tell me. Otherwise extract it into my VaM folder, keeping its folders.
4. Run <VaM>\vam-mcp\python\python.exe <VaM>\vam-mcp\boot.py configure --vam-root <VaM> --dry-run, adding --client-config <file> with your own MCP config file unless you're setting up Claude Desktop. Show me what it would change and run it again without --dry-run only once I say yes. If your MCP config isn't a JSON file with mcpServers in it, run <VaM>\vam-mcp\python\python.exe <VaM>\vam-mcp\boot.py connect <app> --vam-root <VaM> instead and show me what it prints before you add it.
5. Tell me to restart you (this app), then to start VaM.
```

</details>

Or do it yourself:
1. If you don't have BepInEx 5.4 yet, download `BepInEx_win_x64_5.4.23.4.zip` from its [release page on GitHub](https://github.com/BepInEx/BepInEx/releases/tag/v5.4.23.4). BepInEx 6 won't work. BepInEx is a game-agnostic mod framework for Unity games.
2. Extract it directly into your VaM folder (the one with VaM.exe in it). Start VaM once so BepInEx makes its folders, then close it.
3. Download `vam-mcp-<version>-win64.zip` from the [latest release](https://github.com/holomancer/vam-mcp/releases/latest) and extract it directly into your VaM folder, keeping its folders. It brings its own Python, so there's nothing else to install.
4. Connect your AI app by following the relevant instructions below.
5. Start VaM, then your AI app, and ask it if VaM is connected.

### Connect your AI app
<details>
<summary>Claude Desktop</summary>

Drag `C:\VaM\vam-mcp\vam-mcp-<version>.mcpb` onto Settings > Desktop app > Extensions, then set your VaM folder in the extension's settings. Every tool starts at "Needs approval"; to let the read-only ones through, go to Settings > Desktop app > Extensions > Manage > VaM MCP, then Read-only tools > Always allow.

</details>

<details>
<summary>Claude Code</summary>

Run this in a terminal:
```powershell
claude mcp add --scope user --env VAM_MCP_VAM_ROOT=C:\VaM --transport stdio vam -- C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py
```
Then start Claude Code and type `/mcp` to see that vam is connected.

</details>

<details>
<summary>Cursor</summary>

Run this in PowerShell:
`C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py connect cursor --vam-root C:\VaM`
It prints a block of JSON with your paths already filled in. Open `C:\Users\<you>\.cursor\mcp.json` (make it if it isn't there) and paste the block in. If the file already has an *mcpServers* section, add only the *vam* entry next to the others. Restart Cursor and check that vam is switched on in its MCP list.

</details>

<details>
<summary>VS Code (Copilot)</summary>

Run this in PowerShell:
`C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py connect vscode --vam-root C:\VaM`
Use the first block of JSON it prints. Open `C:\Users\<you>\.copilot\mcp-config.json` (make it if it isn't there) and paste that block in, or only its *vam* entry if the file already has an *mcpServers* section. That's Copilot's own global config, the one VS Code calls Copilot Global. Restart VS Code.

</details>

<details>
<summary>Codex (CLI, desktop app or IDE extension)</summary>

Run this in a terminal:
```powershell
codex mcp add vam --env VAM_MCP_VAM_ROOT=C:\VaM -- C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py
```
The CLI, the desktop app and the IDE extension share that setting. Type `/mcp` in Codex to see it.

</details>

<details>
<summary>Gemini CLI</summary>

Run this in a terminal:
```powershell
gemini mcp add -s user -e VAM_MCP_VAM_ROOT=C:\VaM vam C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py
```
Type `/mcp` in Gemini CLI to see it. Gemini only starts it in a folder you've trusted, so run *gemini trust* in your working folder if it shows as disconnected.

</details>

## What it is
VaM MCP gives your AI agents 81 tools to control VaM with (85 with VPB). The MCP server itself doesn't contain an agent, so on its own it does nothing. Think of it as an API for every part of VaM, from scenes, looks and poses to lights, the camera, VaM's own menus, your plugins and the Hub, with some extra non-agentic smarts built in. It can take screenshots too, so your agent can look at what it did instead of asking you. You'll still have to teach your agent how to do a good job. I'm working on some skills for that as well, but they'll come later.

VaM MCP has two parts: an MCP server that runs on your PC and speaks MCP, the standard your AI app uses to call outside tools, and a BepInEx plugin inside VaM that the server talks to, so it can read and control VaM directly.

## Things you could do with your agent and VaM MCP

<details>
<summary>Find scenes for your setup, install them and tag them</summary>

*"Find me free and paid scenes I can play lying on my back with a VR tracker on my fleshlight. Search the Hub with several synonyms, one word at a time, and judge each scene by the creator's own description, not its tags or title, which often mislead. Check which ones I already have and whether my copy is out of date. Install the free ones with their dependencies, list the paid ones with links so I can decide, then tag every playable scene file in VPB using my existing tag names and show me what you tagged."*

</details>

<details>
<summary>Benchmark VaM on your PC and test the performance fixes</summary>

*"Baseline VaM on my PC with MacGruber's Benchmark. Load it from its package, take my session plugins out for that run only, because the benchmark won't start with them, and record every frame time alongside it, not just the average FPS, so hitches show up. Then test the CPU Performance Patch and each of my BepInEx plugins one at a time against that baseline. Swap DLLs only with VaM closed and keep backups. Tell me what actually helps and what doesn't."*

</details>

<details>
<summary>Set up possession for a scene</summary>

*"Set up Possession Manager in this scene so the tracker on my fleshlight drives her hips, and make that profile the scene's default. Use the plugin's own screens, check each link lands on the right controller, then reload the scene and confirm the default gets picked."*
Needs my Possession Manager plugin.

</details>

<details>
<summary>Tweak her body, then change your mind</summary>

*"Make her breasts a bit smaller, and tell me if that pushes any morph past its normal range."* Then: *"Hmm, no, put them back."*

</details>

<details>
<summary>Compare looks side by side</summary>

*"Put these four looks on people standing in a row so I can compare them. Space them about a metre apart so arms and hair don't overlap, light them so they aren't silhouettes, and wait for the textures to finish loading before you take the shot. Frame them all in one picture and tell me who's who from left to right."*

</details>

<details>
<summary>Try outfits on her</summary>

*"Try these three outfits on her and show me each one. After every change, check what she's actually wearing, because an item can fail to load without saying so, and use the same framing each time so I can compare them."*

</details>

<details>
<summary>Make appearance presets for looks that don't have one yet</summary>

*"Find the looks I have installed that don't have an appearance preset yet, and make one for each with a proper thumbnail: frame her from the head down with her whole head in shot, light her if the scene is dark, and never overwrite a preset that already exists."*

</details>

<details>
<summary>Build and test your own plugin</summary>

*"I'm writing a VaM plugin. Load it into a test scene, then after each change I make, reload it and read VaM's error log for compile errors. Drive it through its own settings and actions, and check by effect, with screenshots and read-backs, that it really does what I meant, not just that a call returned OK. When it works, turn those checks into a script I can re-run."*
This is how I build my own plugins: VaM MCP gives the agent the same view of VaM I have.

</details>

<details>
<summary>Find out why VaM crashed</summary>

*"VaM just crashed. Before I start it again, read the last run's logs and tell me what went wrong and which plugin was involved."*

</details>

Found a new use case, have a feature request or hit an issue? Please [open an issue](https://github.com/holomancer/vam-mcp/issues).

## More info
<details>
<summary>All 85 tools</summary>

Every tool VaM MCP offers, grouped by area. Your AI app shows them with these names in its permission prompts.

#### Connection and sharing
| Tool | What it does |
|---|---|
| `vam_health` | Is VaM connected, and if not, the one thing to fix |
| `vam_process` | Start, stop or check VaM, and read its logs after a crash |
| `vam_mcp_update` | Install, check for or roll back a vam-mcp release |
| `vam_lease` | Take or give back the lease that stops agents tripping over each other |
| `vam_lease_human` | Take VaM for yourself so every agent waits |
| `vam_list_capabilities` | What's available right now (core, VPB, approved plugins) |
| `vam_list_tools` | The live list of tools |
| `vam_invoke` | Call a tool your app's saved list is missing |
| `vam_trust_list` | Plugins that offer tools, approved or waiting |
| `vam_trust_plugin` | Approve or revoke one of those plugins |

#### Scenes
| Tool | What it does |
|---|---|
| `vam_core_load_scene`, `vam_core_load_scene_commit` | Preview, then load a scene |
| `vam_core_save` | Save the scene, a look or a preset to a new file |
| `vam_core_overwrite_scene`, `vam_core_overwrite_scene_commit` | Preview, then save over a scene file |
| `vam_core_checkpoint` | Snapshot the whole scene to roll back to |
| `vam_core_restore`, `vam_core_restore_commit` | Preview, then roll back to a checkpoint |
| `vam_core_diagnose_scene` | What's wrong with this scene |
| `vam_core_repair_scene` | Re-load missing content and check again |
| `vam_core_set_mode` | Freeze or unfreeze, switch Play and Edit mode |
| `vam_core_undo` | Take back the last setting or move |

#### Atoms and settings
| Tool | What it does |
|---|---|
| `vam_core_list_atoms` | List the scene's atoms |
| `vam_core_add_atom` | Add a person, light, shape or other atom |
| `vam_core_remove_atom`, `vam_core_remove_atom_commit` | Preview, then delete an atom |
| `vam_core_set_atom_state` | Turn an atom off or on, or hide it from the list |
| `vam_core_describe_atom` | Find which setting lives where on an atom |
| `vam_core_get_param` | Read any setting |
| `vam_core_set_param` | Change any setting, checked by reading it back |
| `vam_core_storable_json` | Read or restore a whole block of settings (triggers, Timeline data) |
| `vam_core_invoke_action` | Fire one of VaM's actions by name |
| `vam_core_command` | Run a VaM command, like select or rename |
| `vam_core_press_button` | Press a button atom in the scene |
| `vam_core_batch_read` | Several reads in one go |

#### People, looks and poses
| Tool | What it does |
|---|---|
| `vam_core_apply_preset` | Apply a look, pose, clothing or hair preset |
| `vam_core_overwrite_look`, `vam_core_overwrite_look_commit` | Preview, then save over a look (the old one is kept) |
| `vam_core_find_morphs` | Find a person's morphs by name or body region |
| `vam_core_wear` | Put clothing or hair on, or take it all off |
| `vam_core_worn_items` | What a person is wearing |
| `vam_core_pose_snapshot` | Read a whole pose |
| `vam_core_pose_apply` | Apply a whole pose in one step |
| `vam_core_get_transform` | Where a control handle is |
| `vam_core_set_transform` | Move or rotate a control handle |
| `vam_core_link_controller` | Link a hand or other controller to something, like a prop |
| `vam_core_list_body_parts` | Where the actual body parts are |
| `vam_core_joint_limits` | How far each joint can bend |
| `vam_core_motion` | Move a controller or a slider smoothly over time |

#### Camera, light and screenshots
| Tool | What it does |
|---|---|
| `vam_core_camera` | Place, orbit or frame the camera, and say what's visible |
| `vam_core_camera_vr` | Move the view while you're in VR (set your app to ask first) |
| `vam_core_capture` | Take a screenshot or a close-up without moving your view |
| `vam_core_add_light_rig` | Light a subject |
| `vam_core_markers` | Put small markers on points so a screenshot shows them |
| `vam_core_pixel_probe` | Read the colours at a few points of the finished frame |

#### Watching and measuring
| Tool | What it does |
|---|---|
| `vam_core_get_state` | Play or Edit mode, frozen, loading, selection, open panels |
| `vam_core_watch` | Watch a value over time, or check a change held |
| `vam_core_frames` | Measure frame times |
| `vam_core_mesh_delta` | Check a morph really changed the visible body |
| `vam_core_vam_log` | Read VaM's Message Log and Error Log |

#### Content and the Hub
| Tool | What it does |
|---|---|
| `vam_find_content` | Search what you have installed |
| `vam_describe_package` | What's inside an installed package |
| `vam_core_install_package` | Install from the Hub or from a file |
| `vam_core_mount_package` | Load a package's content into the running scene |
| `vam_hub_resources` | Search the Hub and read a resource's description, reviews, changelog and files |

#### Plugins
| Tool | What it does |
|---|---|
| `vam_core_list_plugins` | Plugins on an atom, the scene or the session |
| `vam_core_plugin` | Add or reload a plugin |
| `vam_core_remove_plugin` | Remove a plugin |
| `vam_core_bindings` | Commands a plugin offers through Keybindings |
| `vam_core_invoke_binding` | Run one of those commands |

#### VaM's own menus
| Tool | What it does |
|---|---|
| `vam_core_ui_tree` | List the buttons, sliders and toggles on screen |
| `vam_core_ui_click` | Click one |
| `vam_core_ui_set` | Set a toggle, slider, text field or colour |
| `vam_core_ui_scroll` | Scroll a plugin's panel |
| `vam_core_ui_panel` | Open or close a panel |
| `vam_core_ui_file` | Use VaM's open and save dialog |
| `vam_core_browser` | Open a page in a web browser atom (set your app to ask first) |
| `vam_core_security_pref` | Read VaM's security settings (it never changes one; that is yours to do in VaM's preferences) |

#### Sound
| Tool | What it does |
|---|---|
| `vam_core_audio_info` | What an atom is playing |
| `vam_core_audio_import` | Add a sound file to the scene |
| `vam_core_audio_output` | Mute, unmute, or change the volume or audio device (the tools that set a value, fire an action or click a control refuse and point here; a scene, preset, plugin or button can still change them) |

#### Only with VPB installed
| Tool | What it does |
|---|---|
| `vam_adapter_vpb_load_stats` | VPB's own timings of recent scene loads |
| `vam_adapter_vpb_tags` | Read VPB's tags, the items carrying them, and tag categories |
| `vam_adapter_vpb_tag_edit` | Tag or untag items, rename tags, and create, rename, recolour or fill tag categories |
| `vam_adapter_vpb_tag_delete` | Delete or merge tags, or delete a tag category (set your app to ask first) |

</details>

<details>
<summary>Updates</summary>

VaM MCP asks GitHub once a day whether there's a newer release. When there is, `vam_health` tells your agent, and VaM's setup screen (F1, then "Open setup screen" under VaM MCP) shows it in its Updates section.

If you installed from the release zip, new releases install by themselves. The AI-app half switches over as soon as nothing is using it. VaM's half waits until you close VaM, then goes in. If a new version gives you trouble, ask your agent to roll it back, or run `C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py update --rollback`. A version you rolled back is never installed again by itself.

To update only when you choose, press "Turn auto-update off" in the setup screen, or put `auto_update = false` in `%LOCALAPPDATA%\vam-mcp\config.toml`. You can then update with Update now in the setup screen, by asking your agent, which uses `vam_mcp_update` (set your AI app to ask first if you want a say each time), or with VaM closed, by running `C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py update --apply`. To stop the daily check as well, set `update_check = false`.

The Claude Desktop extension and pip, uvx or source installs don't install updates by themselves. Update them the way you installed them.

Coming from 1.1.0? It can't install updates by itself, so do this one by hand: ask your agent to update VaM MCP, or run `C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py update --apply`. Later releases then install by themselves.

</details>

<details>
<summary>Safety and privacy</summary>

![How VaM MCP connects](branding/hub/01_how_it_connects.png)

Tool permissions are managed in your AI app. Every tool is marked as read-only or not. In an app that reads those marks, like Claude Desktop, you can let the reading ones through and keep approving the rest. Claude Code goes by the tool's name instead, so set your permissions there per tool. Either way, you can let it do as much as you're comfortable with automatically.

Loading, overwriting or restoring a scene, saving over a look and deleting an atom happen in two steps, a preview and then the real thing, and loading or restoring saves a checkpoint of the open scene first. A look or package it replaces goes to `Saves/vam_mcp/replaced` instead of being deleted, but a scene file you let it save over is gone. Muting, unmuting and volume all go through one tool, so block that one if you never want it changing them (a scene or preset you load can still bring its own volume). Tools a plugin of yours offers stay hidden until you approve that plugin, and it needs your approval again if an update changes those tools. [SECURITY.md](SECURITY.md) has the details, and [docs/PERMISSIONS.md](docs/PERMISSIONS.md) has ready-made permission settings for Claude Code.

It only listens on your own PC, so ChatGPT and the claude.ai website can't use it, because their connectors run in the vendor's cloud. Once a day it asks GitHub for the latest release and, if you installed from the release zip, installs it by itself; Updates, above, says how to turn either off. An update is installed only after each file's size and sha256 match what the GitHub release lists. Anything a tool sends back goes to your AI app and on to whoever runs its model, screenshots and the names of your scenes and looks included.

If you want to use VaM yourself while an agent is connected, tell it. VaM MCP has a managed lease system to ensure multiple agents wait their turn. If you take the lease yourself, it runs out after 4 hours. An agent's runs out about 10 minutes after the agent stops. This lets you run multiple agents on multiple tasks, particularly helpful for development.

</details>

<details>
<summary>For plugin authors: integrate with VaM MCP</summary>

This is for ordinary VaM plugins, the script plugins you package in a .var. A BepInEx plugin can do it too, with the same file: the author guide has a section on it.

Even without doing anything, an agent can already use your plugin's actions, settings and Keybindings commands. Integrating goes further: your plugin can offer the agent tools of its own, with typed arguments and a real answer, like a scene's game logic offering "start chapter 2" and "what state is the scene in?", or an animation plugin offering "play the animation called intro and tell me when it ends".

Copy one helper file into your plugin, [VamMcpTools.cs](plugins/mcp-tools-sample/Custom/Scripts/Holomancer/MCPToolsSample/VamMcpTools.cs) (MIT licensed, so your plugin keeps your own licence), and declare each tool with a name, its arguments and a line of description. [The author guide](examples/README.md) walks through it, and [MCP Tools Sample](plugins/mcp-tools-sample) is a complete plugin built with it.

</details>

<details>
<summary>If it doesn't connect</summary>

When something's missing, VaM opens a panel that says which half and what to do about it, with a Copy button for each command. The *Details* button on the VaM MCP badge at the top left brings it back after you close it, and the same text goes to VaM's Message Log, which is how you'd read it in VR.

You can also run `C:\VaM\vam-mcp\python\python.exe C:\VaM\vam-mcp\boot.py doctor` in PowerShell. It checks the VaM folder, BepInEx, the plugin, its token and whether VaM is running, prints a fix under each problem and changes nothing. If a newer release is waiting, it says so and how to install it.

If you report a problem, paste what it prints with `--json` on the end. That has your folder paths in it, so edit your Windows user name out if you mind.

</details>

<details>
<summary>Licence</summary>

VaM MCP is free to use, for your own scenes or for paid work, and whatever you make with it is yours. Don't sell VaM MCP, charge for access to it, or put it in something you sell.

You can change it for yourself, but a changed copy can't be distributed. Send any improvements you want to share back to the project, as a pull request on GitHub, so that it can be shared with everyone. If I write and ask for the changes you're running, you have 30 days to send me the source. I want there to be one VaM MCP, so nobody has to work out which copy to install.

The LICENSE file in the download and on GitHub has the full terms. The one file that plugin authors copy into their own plugins, `VamMcpTools.cs`, is MIT, so your plugin keeps your licence.

The source is public on GitHub so you can read exactly what it does, but because changed copies can't be shared, it's source-available rather than open source.

</details>

<details>
<summary>Why isn't this on the VaM Hub?</summary>

![The VaM Hub support ticket: VaM staff say the Hub won't take resources that include AI instructions or that let an AI change VaM or files on the user's PC, and after a follow-up, that the decision is final.](branding/hub/02_hub_rejection.webp)

</details>

## Credits
VaM MCP is not made or endorsed by MeshedVR. It's built on [MCP](https://modelcontextprotocol.io), the open standard AI apps use to call outside tools, and on BepInEx. Plugin commands are found through AcidBubbles' Keybindings protocol where available (not a dependency - VaM MCP can interact with any plugin).

## For developers

Building from source, configuration, the repository map and the other developer material are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md). Every tool's arguments are in [docs/TOOLS.md](docs/TOOLS.md), and how to contribute is in [CONTRIBUTING.md](CONTRIBUTING.md).
