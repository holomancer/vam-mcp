# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam-mcp connect <client>`: the snippet or install line each MCP client needs (P3-3, D-047).

Stdio first, for every client (D-047 decision 5): it is the only route with a per-session identity
in every client. This PRINTS and writes nothing -- adding a server to a client is the user's act,
and each client keeps its own config in its own format (checked against each vendor's docs,
2026-11-15):

- Claude Code: `claude mcp add -e K=V --scope user <name> -- <cmd> <args>`: options before the
  name, `--scope` last of them (code.claude.com/docs/en/mcp).
- Claude Desktop: `claude_desktop_config.json` `mcpServers` (or the `.mcpb` extension).
- Cursor: `~/.cursor/mcp.json` `mcpServers`, plus a one-click install link whose `config` is the
  entry's JSON, base64-encoded (cursor.com/docs/mcp/install-links), then URL-encoded so a `+` in
  the base64 survives the query string.
- VS Code: the Copilot harness's `~/.copilot/mcp-config.json` `mcpServers` with `type: stdio`
  (code.visualstudio.com/docs/agents/reference/mcp-configuration); the editor-managed `servers`
  format (`.vscode/mcp.json`, `code --add-mcp`) belongs to the Local harness, which that page says
  is deprecated and removed in February 2027, so it is printed second.
- Codex: `~/.codex/config.toml` `[mcp_servers.<name>]` (developers.openai.com/codex/mcp).
- Gemini CLI: `~/.gemini/settings.json` `mcpServers`.

Unsupported by decision (D-047 decision 7): ChatGPT and claude.ai web/mobile, whose connectors are
called from the vendor's cloud -- that would mean exposing VaM control to the internet.
"""

from __future__ import annotations

import base64
import json
import re
import shlex
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from vam_mcp import __version__
from vam_mcp.bundle import self_command

#: The ONE server name, shared with `vam-mcp configure` / `uninstall` (review I3): two names would
#: give a client two servers with duplicated tools. Also what `mcp__vam__<tool>` rules key on.
SERVER_NAME = "vam"

CLIENTS: tuple[str, ...] = (
    "claude-code",
    "claude-desktop",
    "cursor",
    "vscode",
    "codex",
    "gemini",
)

_CLOUD = (
    "its connectors run from the vendor's cloud, which would expose VaM control to the internet "
    "(D-047); use Claude Desktop, Claude Code or another local client"
)
#: client (and its common spellings) -> why it is not offered.
UNSUPPORTED: Mapping[str, str] = {
    name: _CLOUD
    for name in ("chatgpt", "chatgpt-desktop", "openai", "claude-web", "claude.ai", "claude-ai")
}

#: Characters no single command line can carry safely in cmd, PowerShell AND bash: `$` and a
#: backtick expand inside double quotes in PowerShell/bash, `%VAR%` in cmd, `!` in interactive bash.
_UNQUOTABLE = frozenset("$`%!")
_SAFE = re.compile(r"[A-Za-z0-9_\-.:\\/=+,]+")


class UnquotableError(ValueError):
    """A value that no one-line command can quote for every Windows/POSIX shell."""


def launch_entry(via: str, *, vam_root: str | None) -> dict[str, Any]:
    """The stdio launch stanza. `local`: THIS interpreter running the package (a checkout, a pip
    install, or the release bundle, whose entry is its Python and `boot.py` and never changes
    across updates); `uvx`: the published package at THIS version (pinned, so a later release or a
    hijacked name does not silently reach a user, review I4)."""
    if via == "uvx":
        entry: dict[str, Any] = {
            "command": "uvx",
            "args": ["--from", f"vam-mcp=={__version__}", "vam-mcp"],
        }
    elif via == "local":
        command = self_command()
        entry = {"command": command[0], "args": command[1:]}
    else:
        raise ValueError(f"--via must be 'local' or 'uvx', not {via!r}")
    if vam_root:
        # Review I1/M1: absolute, and no trailing separator -- `"C:\VaM\"` escapes its own closing
        # quote on a Windows command line.
        entry["env"] = {"VAM_MCP_VAM_ROOT": str(Path(vam_root).expanduser().resolve())}
    return entry


def _servers_json(key: str, entry: Mapping[str, Any]) -> str:
    return json.dumps({key: {SERVER_NAME: dict(entry)}}, indent=2, ensure_ascii=False)


def _cursor_link(entry: Mapping[str, Any]) -> str:
    encoded = base64.b64encode(json.dumps(dict(entry)).encode("utf-8")).decode("ascii")
    query = urllib.parse.urlencode({"name": SERVER_NAME, "config": encoded})
    return f"cursor://anysphere.cursor-deeplink/mcp/install?{query}"


def _toml_string(value: str) -> str:
    # ensure_ascii=False: an astral character would otherwise become a surrogate-pair escape,
    # which TOML rejects (review M6). A JSON string is otherwise a valid TOML basic string.
    return json.dumps(value, ensure_ascii=False)


def _codex_toml(entry: Mapping[str, Any]) -> str:
    lines = [f"[mcp_servers.{SERVER_NAME}]", f"command = {_toml_string(entry['command'])}"]
    lines.append("args = [" + ", ".join(_toml_string(a) for a in entry["args"]) + "]")
    env = entry.get("env")
    if env:
        pairs = ", ".join(f"{k} = {_toml_string(v)}" for k, v in env.items())
        lines.append(f"env = {{ {pairs} }}")
    return "\n".join(lines)


def _q(value: str) -> str:
    """Quote one argument so cmd, PowerShell and bash all read it back unchanged, or raise
    UnquotableError. Double quotes, only when needed; backslashes that run up to a quote (or the
    closing quote) are doubled, per CommandLineToArgvW (review I1/I2)."""
    if any(c in _UNQUOTABLE for c in value):
        raise UnquotableError(value)
    if value and _SAFE.fullmatch(value):
        return value
    out: list[str] = []
    backslashes = 0
    for c in value:
        if c == "\\":
            backslashes += 1
            continue
        if c == '"':
            out.append("\\" * (2 * backslashes + 1) + '"')
        else:
            out.append("\\" * backslashes + c)
        backslashes = 0
    out.append("\\" * (2 * backslashes))
    return '"' + "".join(out) + '"'


def _claude_code(entry: Mapping[str, Any]) -> str:
    env = entry.get("env") or {}
    flags = "".join(f" -e {k}={_q(str(v))}" for k, v in env.items())
    command = " ".join(_q(str(p)) for p in [entry["command"], *entry["args"]])
    # `claude mcp add [options] <name> -- <command> [args...]` (code.claude.com/docs/en/mcp):
    # every option before the name, and `--scope user` last among them, so an `-e K=V` never sits
    # directly before the name (the CLI would read the name as another KEY=value).
    return f"claude mcp add{flags} --scope user {SERVER_NAME} -- {command}"


def snippet(client: str, entry: Mapping[str, Any]) -> str:
    """What to paste or run for `client`. Raises KeyError for an unknown client."""
    if client == "claude-code":
        try:
            return "Run:\n\n" + _claude_code(entry) + "\n"
        except UnquotableError as exc:
            return (
                f"No one-line command can quote {str(exc)!r} for every shell ($, `, % or ! would "
                "expand). Add this to your user config (~/.claude.json) or a project .mcp.json "
                "instead:\n\n" + _servers_json("mcpServers", entry) + "\n"
            )
    if client == "claude-desktop":
        return (
            "Add to claude_desktop_config.json (Settings > Developer > Edit Config), then restart "
            "Claude Desktop:\n\n" + _servers_json("mcpServers", entry) + "\n"
        )
    if client == "cursor":
        return (
            "Add to ~/.cursor/mcp.json:\n\n"
            + _servers_json("mcpServers", entry)
            + "\n\nor open this install link:\n\n"
            + _cursor_link(entry)
            + "\n"
        )
    if client == "vscode":
        vscode_entry = {"type": "stdio", **dict(entry)}
        add = json.dumps({"name": SERVER_NAME, **vscode_entry}, ensure_ascii=False)
        return (
            "Add to ~/.copilot/mcp-config.json (VS Code's Copilot harness; a workspace .mcp.json "
            "takes the same shape):\n\n"
            + _servers_json("mcpServers", vscode_entry)
            + "\n\nOlder, editor-managed format (the Local harness, removed February 2027): "
            ".vscode/mcp.json\n\n"
            + _servers_json("servers", vscode_entry)
            + "\n\nor, in a POSIX shell (bash, zsh):\n\ncode --add-mcp "
            + shlex.quote(add)
            + "\n"
        )
    if client == "codex":
        return "Add to ~/.codex/config.toml:\n\n" + _codex_toml(entry) + "\n"
    if client == "gemini":
        return "Add to ~/.gemini/settings.json:\n\n" + _servers_json("mcpServers", entry) + "\n"
    raise KeyError(client)
