# What VaM MCP runs on

What has been tested, and with which versions. "Untested" means nobody has run it, not that it fails.

## The game side

| | tested | notes |
|---|---|---|
| **OS** | Windows 11 | VaM runs on Windows only, and so does VaM MCP. |
| **VaM** | 1.22.0.13 | The plugin is compiled against VaM's own `Assembly-CSharp.dll`, so an older VaM may lack members it calls. `scripts/stub_freshness.py` checks the committed API stub against a local install; it is a maintainer tool that also needs a .NET SDK. |
| **VR mode** | unit tests only | Everyday use is in desktop mode. Moving the view in VR is `vam_core_camera_vr`; the ordinary camera refuses it. |
| **BepInEx** | 5.4.23.4 (x64, Unity Mono) | BepInEx 6 is not supported. |
| **VPB** | 0.32.688 | Optional. When present, on-demand (disabled) packages are mounted through VPB's own loader. Running without VPB is untested. |

## The hub side

| | tested | notes |
|---|---|---|
| **Python** | 3.14 (live use, and the release zip's Python); 3.12 (CI, Windows); 3.11 (local runs of the gates) | `requires-python >= 3.11`; 3.13 is untested. |
| **MCP SDK** | `mcp` 2.3.0 | Pinned `>=2.3,<3`. Both protocol eras are served (the initialize handshake and the 2026-07-28 sessionless era), and both are tested in-process. The sessionless era has not been tested with a third-party client. |

## MCP clients

Stdio is the supported transport for every client. `vam-mcp connect <client>` prints each client's
snippet.

| client | status |
|---|---|
| **Claude Code** 2.1.x | **Tested daily** (the project is developed with it). It gates tools by name only and ignores the hints, so set `permissions.ask/deny` on `mcp__vam__<tool>` for what you want to decide. `mcp__vam__vam_invoke` reaches every tool except the eight that have to be called by name ([PERMISSIONS.md](PERMISSIONS.md#your-mcp-client-is-the-gate)). |
| **Claude Desktop** | The `.mcpb` extension, Windows: installed by drag and drop on a fresh VaM, linked, VaM folder set in its settings. Its permission screen groups tools by the read-only / destructive hints, all starting at "Needs approval". A `claude_desktop_config.json` entry has not been checked. |
| Cursor, VS Code, Codex, Gemini CLI | **Untested.** Snippets follow each vendor's documentation. By its documentation, Codex in its `writes` mode treats tools hinted read-only as read-only, which can mean those run without asking. |
| ChatGPT, claude.ai web/mobile | **Unsupported.** Their connectors run in the vendor's cloud, so using them would mean opening control of your VaM to the internet. |
