# What VaM MCP runs on

Stated as tested, not as hoped. "Untested" means nobody has run it, not that it fails.

## The game side

| | tested | notes |
|---|---|---|
| **OS** | Windows 11 | VaM is Windows-only; launching and closing VaM (`vam_process`) is Windows-only by design. |
| **VaM** | 1.22.0.13 | Recorded on 2026-10-08. The plugin is compiled against VaM's own `Assembly-CSharp.dll`, so an older VaM may lack members it calls. `scripts/stub_freshness.py` checks the committed API stub against a local install, and is a maintainer tool that also needs a Cecil probe script (`VAM_MCP_PROBE_API`). |
| **VR mode** | untested live | Desktop mode is what is exercised. Moving the view in VR (`vam_core_camera_vr`; the ordinary camera refuses it) is unit-tested only. |
| **BepInEx** | 5.4.23.4 (x64, Unity Mono) | BepInEx 6 is not supported. |
| **VPB** | 0.32.688 | Optional. When present, on-demand (disabled) packages are mounted through VPB's own loader. Running without VPB is untested. |

## The hub side

| | tested | notes |
|---|---|---|
| **Python** | 3.14 (live use); 3.11 and 3.12 (CI, Windows) | `requires-python >= 3.11`; 3.13 is untested. |
| **MCP SDK** | `mcp` 2.3.0 | Pinned `>=2.3,<3`. Both protocol eras are served (the initialize handshake and the 2026-07-28 sessionless era), tested in-process; no third-party client has been run against the sessionless era. |

## MCP clients

Stdio is the supported transport for every client (D-047). `vam-mcp connect <client>` prints each
client's snippet.

| client | status |
|---|---|
| **Claude Code** 2.1.x | **Tested daily** (the project is developed with it). It gates tools by NAME only and ignores the hints, so set `permissions.ask/deny` on `mcp__vam__<tool>` for what you want to decide, and remember that `mcp__vam__vam_invoke` reaches every tool except `vam_core_audio_output` and `vam_core_install_package`. |
| **Claude Desktop** | The `.mcpb` extension, Windows, 2026-12-04: installed by drag and drop on a fresh VaM, linked, VaM folder set in its settings. Its permission screen groups tools by the read-only / destructive hints, all starting at "Needs approval". A `claude_desktop_config.json` entry has not been checked. |
| Cursor, VS Code, Codex, Gemini CLI | **Untested.** Snippets follow each vendor's documentation. Per their docs (D-047), ChatGPT and Codex in its `writes` mode treat tools hinted read-only as read-only, which can mean those run without asking. |
| ChatGPT, claude.ai web/mobile | **Unsupported by decision**: their connectors run from the vendor's cloud, which would expose VaM control to the internet (D-047). |
