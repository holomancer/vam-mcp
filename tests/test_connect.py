# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-3 / D-047: `vam-mcp connect <client>` prints the exact snippet or install line each MCP
client needs, for a stdio install. It writes NOTHING -- configuring a client stays the user's act.
"""

from __future__ import annotations

import base64
import json
import tomllib
import urllib.parse

import pytest

from vam_mcp.cli import run_cli
from vam_mcp.connect import CLIENTS, launch_entry, snippet

ENTRY = {"command": r"C:\vam-mcp\.venv\Scripts\python.exe", "args": ["-m", "vam_mcp"]}
ENTRY_ENV = {**ENTRY, "env": {"VAM_MCP_VAM_ROOT": r"C:\Games\VaMX"}}


def _json_block(text: str) -> dict[str, object]:
    start, end = text.index("{"), text.rindex("}") + 1
    data: dict[str, object] = json.loads(text[start:end])
    return data


@pytest.mark.parametrize("client", ["claude-desktop", "cursor", "gemini"])
def test_the_mcpServers_clients_get_a_JSON_block_with_the_exact_entry(client: str) -> None:
    doc = _json_block(snippet(client, ENTRY_ENV))
    assert doc["mcpServers"]["vam"] == ENTRY_ENV  # type: ignore[index]


def test_vscode_gets_servers_with_type_stdio_and_the_add_mcp_command() -> None:
    text = snippet("vscode", ENTRY)
    assert "code --add-mcp" in text
    legacy = text[text.index(".vscode/mcp.json") : text.index("code --add-mcp")]
    block = _json_block(legacy)
    assert block["servers"]["vam"] == {"type": "stdio", **ENTRY}  # type: ignore[index]


def test_codex_gets_a_TOML_table() -> None:
    text = snippet("codex", ENTRY_ENV)
    toml_part = text[text.index("[mcp_servers.vam]") :]
    doc = tomllib.loads(toml_part)
    assert doc["mcp_servers"]["vam"] == ENTRY_ENV


def test_claude_code_gets_one_mcp_add_command() -> None:
    text = snippet("claude-code", ENTRY_ENV)
    assert "claude mcp add -e " in text and " --scope user vam -- " in text
    assert "-e VAM_MCP_VAM_ROOT=" in text and text.rstrip().endswith("-m vam_mcp")


def test_the_cursor_install_link_carries_the_entry_base64_then_url_encoded() -> None:
    # Cursor's documented order: JSON -> base64 -> URL-encode (the reverse is a known bug).
    text = snippet("cursor", ENTRY)
    link = next(w for w in text.split() if w.startswith("cursor://"))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
    assert query["name"] == ["vam"]
    assert json.loads(base64.b64decode(query["config"][0])) == ENTRY


def test_launch_entry_local_uses_THIS_python_and_uvx_the_published_package() -> None:
    import sys

    local = launch_entry("local", vam_root=None)
    assert local == {"command": sys.executable, "args": ["-m", "vam_mcp"]}
    from vam_mcp import __version__

    assert launch_entry("uvx", vam_root=r"C:\VaM") == {
        "command": "uvx",
        "args": ["--from", f"vam-mcp=={__version__}", "vam-mcp"],
        "env": {"VAM_MCP_VAM_ROOT": r"C:\VaM"},
    }


def test_every_listed_client_has_a_snippet() -> None:
    for client in CLIENTS:
        assert "vam" in snippet(client, ENTRY), client


def test_the_cli_lists_clients_and_refuses_an_unsupported_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run_cli(["connect"], env={}) == 0
    listing = capsys.readouterr().out
    assert all(c in listing for c in CLIENTS)
    assert run_cli(["connect", "chatgpt"], env={}) == 1
    err = capsys.readouterr().err
    assert "unsupported" in err.lower() and "expose VaM control to the internet" in err
    assert "D-047" not in err


def test_the_cli_prints_the_uvx_snippet(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(["connect", "cursor", "--via", "uvx"], env={}) == 0
    out = capsys.readouterr().out
    assert '"command": "uvx"' in out


def test_a_path_with_SPACES_is_double_quoted_for_cmd_powershell_and_bash() -> None:
    # Single quotes (POSIX shlex) do not quote in Windows cmd; double quotes work in all three.
    entry = {
        "command": r"C:\My Tools\vam-mcp\.venv\Scripts\python.exe",
        "args": ["-m", "vam_mcp"],
    }
    text = snippet("claude-code", entry)
    assert r'"C:\My Tools\vam-mcp\.venv\Scripts\python.exe" -m vam_mcp' in text
    assert "'" not in text


# --- review of c95c120 ---------------------------------------------------------------------------


def test_a_trailing_backslash_vam_root_is_normalised(tmp_path: object) -> None:
    # Review I1: `"C:\VaM\"` makes the closing quote literal in cmd and PowerShell, swallowing
    # `--` and the command into the env value.
    import pathlib

    root = pathlib.Path(str(tmp_path))
    entry = launch_entry("local", vam_root=str(root) + "\\")
    assert entry["env"]["VAM_MCP_VAM_ROOT"] == str(root.resolve())


def test_backslashes_before_a_closing_quote_are_doubled() -> None:
    # CommandLineToArgvW: 2n backslashes before a quote give n, so a value ending in `\` must
    # end in `\\"`.
    from vam_mcp.connect import _q

    assert _q("C:\\a b\\") == '"C:\\a b\\\\"'


def test_an_APOSTROPHE_is_quoted() -> None:
    # Review I2: PowerShell and bash cannot parse a bare `'`.
    entry = {"command": "C:\\Users\\O'Brien\\python.exe", "args": ["-m", "vam_mcp"]}
    assert '"C:\\Users\\O\'Brien\\python.exe"' in snippet("claude-code", entry)


@pytest.mark.parametrize("bad", ["D:\\$Games\\py.exe", "C:\\100%\\py.exe", "C:\\Hey!\\py.exe"])
def test_a_path_NO_one_line_can_quote_in_every_shell_gets_the_JSON_instead(bad: str) -> None:
    # `$` and backtick expand inside double quotes in PowerShell/bash, `%VAR%` in cmd, `!` in bash.
    text = snippet("claude-code", {"command": bad, "args": ["-m", "vam_mcp"]})
    assert "claude mcp add" not in text
    assert _json_block(text)["mcpServers"]["vam"]["command"] == bad  # type: ignore[index]


def test_the_double_dash_separates_the_env_flags_from_the_command() -> None:
    # Review M5: without it, the variadic `-e` swallows the command.
    text = snippet("claude-code", ENTRY_ENV)
    flags, command = text.split(" -- ", 1)
    assert "-e VAM_MCP_VAM_ROOT=" in flags and command.strip().endswith("-m vam_mcp")


def test_connect_and_configure_use_ONE_server_name() -> None:
    # Review I3: `vam` from connect beside `vam-mcp` from configure = two servers, duplicated tools.
    from vam_mcp.configure import SERVER_KEY
    from vam_mcp.connect import SERVER_NAME

    assert SERVER_KEY == SERVER_NAME == "vam"


def test_configure_and_uninstall_leave_a_users_own_vam_mcp_entry_alone() -> None:
    # Pre-release cleanup A (D3): only an earlier private version wrote a `vam-mcp` key, so one in a
    # client's config now is the user's own entry. Configure adds `vam` beside it; uninstall
    # removes `vam` only.
    from vam_mcp.configure import merge_client_config, remove_server_entry

    mine = {"command": "my-own-server"}
    old = {"mcpServers": {"vam-mcp": dict(mine), "other": {"command": "y"}}}
    merged = merge_client_config(old, {"command": "z", "args": []})
    servers = merged["mcpServers"]
    assert isinstance(servers, dict) and set(servers) == {"vam", "vam-mcp", "other"}
    assert servers["vam-mcp"] == mine
    gone, had = remove_server_entry(merged)
    left = gone["mcpServers"]
    assert had and isinstance(left, dict) and set(left) == {"vam-mcp", "other"}
    assert left["vam-mcp"] == mine
    untouched, had = remove_server_entry(old)
    assert not had and untouched["mcpServers"] == old["mcpServers"]


def test_uvx_pins_THIS_version_and_warns_it_is_not_published(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Review I4: an unregistered PyPI name can be taken by anyone; pin the version and say so.
    from vam_mcp import __version__

    entry = launch_entry("uvx", vam_root=None)
    assert entry["args"] == ["--from", f"vam-mcp=={__version__}", "vam-mcp"]
    assert run_cli(["connect", "codex", "--via", "uvx"], env={}) == 0
    assert "not published" in capsys.readouterr().err.lower()


def test_vscode_leads_with_the_COPILOT_user_file() -> None:
    # Review I5 (code.visualstudio.com/docs/agents/reference/mcp-configuration, 2026-11-11):
    # ~/.copilot/mcp-config.json `mcpServers`; the `servers` format is the deprecated Local harness.
    text = snippet("vscode", ENTRY)
    first = text.index("~/.copilot/mcp-config.json")
    assert first < text.index(".vscode/mcp.json")
    head = _json_block(text[first : text.index(".vscode/mcp.json")])
    assert head["mcpServers"]["vam"] == {"type": "stdio", **ENTRY}  # type: ignore[index]
    add = text[text.index("code --add-mcp") :]
    payload = json.loads(add[add.index("{") : add.rindex("}") + 1].replace("'", ""))
    assert payload["name"] == "vam" and payload["type"] == "stdio"


def test_a_vam_root_that_is_not_a_VaM_install_is_WARNED(
    tmp_path: object, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(["connect", "cursor", "--vam-root", str(tmp_path)], env={}) == 0
    assert "does not look like a VaM install" in capsys.readouterr().err


def test_a_non_ASCII_path_does_not_crash_a_cp1252_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review M2: `> out.txt` on Windows is cp1252; a Cyrillic path raised UnicodeEncodeError.
    import io
    import sys

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert (
        run_cli(["connect", "cursor", "--vam-root", "C:\\\u0418\u0433\u0440\u044b\\VaM"], env={})
        == 0
    )
    sys.stdout.flush()
    assert raw.getvalue()


@pytest.mark.parametrize(
    "alias", ["claude.ai", "claude-ai", "openai", "chatgpt-desktop", "claude-web"]
)
def test_the_cloud_clients_are_refused_with_the_reason_on_STDERR(
    alias: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(["connect", alias], env={}) == 1
    captured = capsys.readouterr()
    assert "unsupported" in captured.err.lower() and captured.out == ""


def test_codex_TOML_survives_a_character_outside_the_BMP() -> None:
    # Review M6: json.dumps' \\ud83d\\ude00 surrogate pair is not valid TOML.
    entry = {**ENTRY, "env": {"VAM_MCP_VAM_ROOT": "C:\\VaM \U0001f600"}}
    text = snippet("codex", entry)
    doc = tomllib.loads(text[text.index("[mcp_servers.vam]") :])
    assert doc["mcp_servers"]["vam"]["env"]["VAM_MCP_VAM_ROOT"] == "C:\\VaM \U0001f600"


def test_connect_help_says_uvx_needs_a_package_not_published_yet(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # vam-mcp is not on PyPI (docs/DEVELOPMENT.md), so --help must not offer uvx as if it worked.
    with pytest.raises(SystemExit):
        run_cli(["connect", "--help"], env={})
    out = " ".join(capsys.readouterr().out.split())
    assert "uvx: the published package, once VaM MCP is on PyPI (it is not yet)" in out
