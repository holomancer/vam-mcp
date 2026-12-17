VaM MCP {version}

VaM MCP lets an AI app (Claude Desktop, Claude Code, Cursor, VS Code and others) see and drive a
running Virt-A-Mate. Full documentation: https://github.com/holomancer/vam-mcp

You extracted this zip into your VaM folder (the one with VaM.exe). It put:

- the VaM half in BepInEx\plugins\VamMcpBridge.dll (needs BepInEx 5.4.x; run VaM once first)
- the AI-app half in the vam-mcp folder, with its own Python, so nothing else needs installing
- the Claude Desktop extension, vam-mcp\vam-mcp-{version}.mcpb (if an older vam-mcp-*.mcpb is
  still there from an earlier version, use this one)

Claude Desktop
  Drag vam-mcp-{version}.mcpb onto Settings > Desktop app > Extensions, then set your VaM folder
  in the extension's settings. To stop it asking before every read-only tool: Settings > Desktop
  app > Extensions > Manage > VaM MCP, then Read-only tools > Always allow.

Any other AI app
  Open a terminal in your VaM folder and run (for Claude Code; use cursor, vscode, codex or
  gemini in place of claude-code for those apps):

    vam-mcp\python\python.exe vam-mcp\boot.py connect claude-code

  It prints the command or entry to add to that app.

Then start VaM and your AI app. VaM shows "VaM MCP" at the top left and links within 30 seconds.
If it doesn't, run vam-mcp\python\python.exe vam-mcp\boot.py doctor from the same folder.

Updates
  This install checks GitHub once a day and installs a new release by itself: the AI-app half
  as soon as nothing is using it, VaM's half once you close VaM. VaM's setup screen (F1, then
  "Open setup screen" under VaM MCP) shows what is waiting and has Update now and
  "Turn auto-update off". To undo an update, from the same folder:

    vam-mcp\python\python.exe vam-mcp\boot.py update --rollback

  A version you rolled back is never installed again by itself. Settings and more:
  https://github.com/holomancer/vam-mcp#more-info (Updates).

Licence: see LICENSE.txt.
