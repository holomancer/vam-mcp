# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One config file instead of environment variables only (P3-6, D-049).

`config.toml` in the hub's state directory (`%LOCALAPPDATA%\\vam-mcp` on Windows), or the file
`VAM_MCP_CONFIG` names, sets the same things as the `VAM_MCP_*` variables, keyed WITHOUT the prefix:

    vam_root = "D:/Games/VaM"
    self_provision = false
    hub_linger = 60

A real environment variable wins over the file. A BLANK variable or a host placeholder
(`${user_config.vam_root}`, which a Claude Desktop extension passes for a setting the user left
empty) counts as unset, so the file still applies.

It is merged into the process environment at the entry point, before anything reads a setting --
so every loader, and the shared hub daemon the process spawns (which inherits the environment),
sees one set of values, and the hub's settings fingerprint covers them.

Operator input fails LOUDLY, like every other setting: an unknown key (a typo), a wrong type, a
non-finite number, bad TOML or bad UTF-8 is an error naming the setting -- never a silently ignored
line -- and a `VAM_MCP_CONFIG` that names a missing file is an error too, since the operator asked
for it. Error messages name the setting and the expected type, never the value (a token must not
reach a log). `state_dir` is not a key: the file lives in the state directory. By default the file
sits outside VaM's `Saves`, so no agent tool can write it.

Every `VAM_MCP_*` setting in the code has a key here; `tests/test_config_file.py` scans the source
for the constants, so a new setting fails the suite until it is added. `known_variables` is that
list as variables, plus the two that say where the file is; the hub warns about any other
`VAM_MCP_*` variable by name (`operator_config.unknown_settings`).
"""

from __future__ import annotations

import math
import os
import tomllib
from collections.abc import Mapping, MutableMapping
from pathlib import Path

ENV_CONFIG = "VAM_MCP_CONFIG"
CONFIG_NAME = "config.toml"

_BOOL = "a boolean (true or false)"
_INT = "a whole number"
_NUM = "a finite number"
_STR = "a string"


def _keys() -> dict[str, str]:
    """key -> the kind of value it takes, from the code's own variable constants."""
    from vam_mcp.configure import ENV_VAM_ROOT
    from vam_mcp.lease_gate import ENV_LEASE_FILE
    from vam_mcp.operator_config import ENV_AUTO_UPDATE, ENV_SELF_PROVISION, ENV_UPDATE_CHECK
    from vam_mcp.runtime import ENV_PORT, ENV_TOKEN
    from vam_mcp.shared_hub import ENV_LINGER
    from vam_mcp.trust_persistence import ENV_TRUST_FILE

    kinds = {
        ENV_PORT: _INT,
        ENV_TOKEN: _STR,
        ENV_TRUST_FILE: _STR,
        ENV_SELF_PROVISION: _BOOL,
        ENV_VAM_ROOT: _STR,
        ENV_LINGER: _NUM,
        ENV_LEASE_FILE: _STR,
        ENV_UPDATE_CHECK: _BOOL,
        ENV_AUTO_UPDATE: _BOOL,
    }
    return {name.removeprefix("VAM_MCP_").lower(): kind for name, kind in kinds.items()}


KEYS: dict[str, str] = _keys()


def known_variables() -> frozenset[str]:
    """Every `VAM_MCP_*` variable vam-mcp reads: one per key here, the file's own path, and the
    state directory it lives in."""
    from vam_mcp.shared_hub import ENV_STATE_DIR

    return frozenset({f"VAM_MCP_{key.upper()}" for key in KEYS} | {ENV_CONFIG, ENV_STATE_DIR})


class ConfigFileError(ValueError):
    """The config file cannot be used; the message names the file and the offending setting."""


def is_unset(value: str | None) -> bool:
    text = (value or "").strip()
    return not text or text.startswith("${")


def config_path(env: Mapping[str, str] | None = None) -> Path:
    from vam_mcp.shared_hub import state_dir

    source = os.environ if env is None else env
    explicit = source.get(ENV_CONFIG) or ""
    return Path(explicit.strip()) if not is_unset(explicit) else state_dir(source) / CONFIG_NAME


def _as_string(key: str, value: object, kind: str, path: Path) -> str:
    # The VALUE is never in the message: a mistyped token must not end up on stderr or in doctor.
    bad = ConfigFileError(f"{path}: {key} must be {kind}, got a {type(value).__name__}")
    if kind == _BOOL:
        if not isinstance(value, bool):
            raise bad
        return "true" if value else "false"
    if kind == _INT:
        if isinstance(value, bool) or not isinstance(value, int):
            raise bad
        return str(value)
    if kind == _NUM:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise bad
        if not math.isfinite(value):
            raise ConfigFileError(f"{path}: {key} must be {kind}, not infinity or nan")
        return str(value)
    if not isinstance(value, str):
        raise bad
    return value


def load_config(path: Path) -> dict[str, str]:
    """The file's settings as `VAM_MCP_*` -> string; {} when there is no file."""
    try:
        # utf-8-sig: Windows PowerShell 5.1's Out-File / Set-Content -Encoding utf8 write a BOM.
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as exc:
        raise ConfigFileError(f"{path} is not UTF-8 text: save it as UTF-8 ({exc.reason})") from exc
    except OSError as exc:
        raise ConfigFileError(f"{path} could not be read: {exc}") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigFileError(f"{path} is not valid TOML: {exc}") from exc
    out: dict[str, str] = {}
    for key, value in data.items():
        if key == "state_dir":
            raise ConfigFileError(
                f"{path}: state_dir cannot be set here, because this file lives in the state "
                "directory; set the VAM_MCP_STATE_DIR environment variable instead"
            )
        kind = KEYS.get(key)
        if kind is None:
            known = ", ".join(sorted(KEYS))
            raise ConfigFileError(f"{path}: unknown setting {key!r} (known: {known})")
        out[f"VAM_MCP_{key.upper()}"] = _as_string(key, value, kind, path)
    return out


def merge(values: Mapping[str, str], env: Mapping[str, str]) -> dict[str, str]:
    """The file values that apply: those whose variable is unset, blank or a host placeholder (the
    environment wins over the file)."""
    return {key: value for key, value in values.items() if is_unset(env.get(key))}


def apply_config_file(environ: MutableMapping[str, str] | None = None) -> Path | None:
    """Merge the config file into `environ` (default: this process's). Returns the file used, or
    None when there is none. Raises ConfigFileError on a bad file, or on a `VAM_MCP_CONFIG` that
    names a file that is not there."""
    target: MutableMapping[str, str] = os.environ if environ is None else environ
    path = config_path(target)
    if not path.exists():
        if not is_unset(target.get(ENV_CONFIG)):
            raise ConfigFileError(f"{ENV_CONFIG} names {path}, which does not exist")
        return None
    values = load_config(path)
    target.update(merge(values, target))
    return path
