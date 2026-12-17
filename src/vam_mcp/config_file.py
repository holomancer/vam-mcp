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
sees one set of values, and the hub's settings fingerprint covers them. The two update switches are
the exception: the hub re-reads those from the file while it runs (spec A6), so they are not in the
fingerprint, and the entry point names the keys the file supplied in `VAM_MCP_FILE_KEYS`.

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

import contextlib
import math
import os
import re
import tempfile
import tomllib
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from typing import Any

ENV_CONFIG = "VAM_MCP_CONFIG"
CONFIG_NAME = "config.toml"
#: Spec F1. Which `VAM_MCP_*` variables the FILE supplied, comma-separated, written by the entry
#: point beside the merge. Once merged, a file value looks like an environment value, and the hub
#: daemon the proxy spawns inherits only the environment; this marker is how the daemon still knows
#: which values to re-read from the file live (the update switches, spec A6) and which a real
#: environment variable pins. Absent (an older proxy spawned the daemon): every value present counts
#: as the environment's, the safe reading. Not a file key, and not part of the hub's fingerprint.
ENV_FILE_KEYS = "VAM_MCP_FILE_KEYS"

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
    """Every `VAM_MCP_*` variable vam-mcp reads: one per key here, the file's own path, the
    state directory it lives in, and the marker naming the keys the file supplied."""
    from vam_mcp.shared_hub import ENV_STATE_DIR

    return frozenset(
        {f"VAM_MCP_{key.upper()}" for key in KEYS} | {ENV_CONFIG, ENV_STATE_DIR, ENV_FILE_KEYS}
    )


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


_BOM = b"\xef\xbb\xbf"


def _read_toml(path: Path) -> tuple[bytes, str, dict[str, Any]] | None:
    """The one reader behind `load_config` and `set_bool`: (the BOM bytes, the text after them, the
    parsed table), or None when there is no file. Raises ConfigFileError for a file that cannot be
    read, is not UTF-8 or is not valid TOML. A leading BOM is accepted and reported:
    Windows PowerShell 5.1's Out-File / Set-Content -Encoding utf8 write one."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigFileError(f"{path} could not be read: {exc}") from exc
    bom = _BOM if raw.startswith(_BOM) else b""
    try:
        text = raw[len(bom) :].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigFileError(f"{path} is not UTF-8 text: save it as UTF-8 ({exc.reason})") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigFileError(f"{path} is not valid TOML: {exc}") from exc
    return bom, text, data


def load_config(path: Path) -> dict[str, str]:
    """The file's settings as `VAM_MCP_*` -> string; {} when there is no file."""
    read = _read_toml(path)
    if read is None:
        return {}
    data = read[2]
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


def file_keys(env: Mapping[str, str]) -> frozenset[str]:
    """The variables `VAM_MCP_FILE_KEYS` says the config file supplied; empty when it is absent,
    blank or a placeholder. Any text is accepted and nothing raises: a name it lists that no
    setting has simply matches nothing."""
    raw = env.get(ENV_FILE_KEYS)
    if raw is None or is_unset(raw):
        return frozenset()
    return frozenset(name.strip() for name in raw.split(",") if name.strip())


def apply_config_file(environ: MutableMapping[str, str] | None = None) -> Path | None:
    """Merge the config file into `environ` (default: this process's). Returns the file used, or
    None when there is none. Raises ConfigFileError on a bad file, or on a `VAM_MCP_CONFIG` that
    names a file that is not there.

    It also records the variables the file supplied in `VAM_MCP_FILE_KEYS` (spec F1), so the hub
    daemon this process spawns, which inherits `environ`, knows them. Those already listed are
    kept: the daemon runs this entry point again, when every file value is already present and the
    file supplies nothing new, and the list its proxy handed over must survive that."""
    target: MutableMapping[str, str] = os.environ if environ is None else environ
    path = config_path(target)
    if not path.exists():
        if not is_unset(target.get(ENV_CONFIG)):
            raise ConfigFileError(f"{ENV_CONFIG} names {path}, which does not exist")
        return None
    values = load_config(path)
    supplied = merge(values, target)
    target.update(supplied)
    # An inherited name never expires. Harmless today: every spawn passes on the environment it
    # was given, and no spawn site sets a switch itself. It would matter if one did (it would then
    # be pinned yet listed, so the file would wrongly win): such a site must drop the name too.
    listed = file_keys(target) | supplied.keys()
    if listed:
        target[ENV_FILE_KEYS] = ",".join(sorted(listed))
    return path


def _scan_top_level(lines: list[str]) -> list[bool]:
    """For each line: does it START at the top level of the document, outside any multi-line string
    and any open array or inline table? A tiny scanner, not a parser: `set_bool` checks its own
    result with `tomllib` afterwards, so a mis-scan refuses rather than corrupts."""
    starts: list[bool] = []
    multi: str | None = None  # the open multi-line string's quote, if any
    depth = 0
    for line in lines:
        starts.append(multi is None and depth == 0)
        i, n = 0, len(line)
        while i < n:
            if multi is not None:
                if multi == '"""' and line[i] == "\\":
                    i += 2
                elif line.startswith(multi, i):
                    multi, i = None, i + 3
                else:
                    i += 1
                continue
            c = line[i]
            if c == "#":
                break
            if c in "\"'":
                if line.startswith(c * 3, i):
                    multi, i = c * 3, i + 3
                    continue
                i += 1  # a one-line string: to its closing quote
                while i < n and line[i] != c and line[i] != "\n":
                    i += 2 if (c == '"' and line[i] == "\\") else 1
                i += 1
                continue
            if c in "[{":
                depth += 1
            elif c in "]}":
                depth = max(0, depth - 1)
            i += 1
    return starts


def set_bool(path: Path, key: str, value: bool) -> None:
    """Set the boolean setting `key` in the config file at `path` to `value` (spec B5).

    Only the known boolean keys. The key's TOP-LEVEL line is rewritten in place (its indent,
    quoting, trailing comment and line ending stay); a key that is absent is added above the first
    table (above the comment lines that introduce it), so it stays top level. Every other byte
    is kept: comments, blank lines, CRLF or LF, a BOM. A missing file is created. The write is
    atomic (a temp file beside it, then `replace_retrying`), and
    nothing is written when anything is wrong: a file that is not UTF-8 or not valid TOML, a symlink
    (a replace would swap the link for a plain file, and writing through it would leave `path`), a
    line that is not a plain `true`/`false`, or a result `tomllib` does not read back as the old
    file with just this key changed. All of those raise ConfigFileError, which names the file and
    the key and never a value.

    Last writer wins against a hand edit made at the same moment: the replace is atomic, so the
    file is never half-written, but a change saved between this read and the replace is lost. The
    new file gets default attributes and ACLs, not the old file's.
    """
    from vam_mcp.bundle import replace_retrying

    if KEYS.get(key) != _BOOL:
        raise ConfigFileError(f"{path}: {key} is not a boolean setting this can write")
    if not isinstance(value, bool):
        raise ConfigFileError(f"{path}: {key} must be {_BOOL}, got a {type(value).__name__}")
    if path.is_symlink():
        raise ConfigFileError(f"{path} is a symlink; edit the file it points to by hand")
    bom, text, before = _read_toml(path) or (b"", "", {})

    literal = "true" if value else "false"
    lines = re.findall(r"[^\n]*\n|[^\n]+", text)
    starts = _scan_top_level(lines)
    name = re.escape(key)
    any_value = re.compile(rf"""[ \t]*(?:{name}|"{name}"|'{name}')[ \t]*=""")
    bool_line = re.compile(
        rf"""([ \t]*(?:{name}|"{name}"|'{name}')[ \t]*=[ \t]*)(?:true|false)"""
        r"([ \t]*(?:#[^\r\n]*)?(?:\r?\n)?)"
    )
    first_table = next(
        (i for i, line in enumerate(lines) if starts[i] and line.lstrip(" \t").startswith("[")),
        len(lines),
    )
    # A new key goes above the comment lines that introduce the first table, not between.
    insert_at = first_table
    while (
        first_table < len(lines)
        and insert_at > 0
        and starts[insert_at - 1]
        and lines[insert_at - 1].lstrip(" \t").startswith("#")
    ):
        insert_at -= 1
    for i in range(first_table):
        if not (starts[i] and any_value.match(lines[i])):
            continue
        found = bool_line.fullmatch(lines[i])
        if found is None:
            raise ConfigFileError(
                f"{path}: {key} is not a plain true or false; fix that line by hand"
            )
        lines[i] = found.group(1) + literal + found.group(2)
        break
    else:
        eol = "\r\n" if "\r\n" in text else "\n"
        if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
            lines[insert_at - 1] += eol
        lines.insert(insert_at, f"{key} = {literal}{eol}")
    new_text = "".join(lines)
    try:
        ok = tomllib.loads(new_text) == {**before, key: value}
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:
        raise ConfigFileError(f"{path}: {key} could not be changed safely; edit the file by hand")

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        os.close(fd)  # at once, so no later failure can leak it; the file is written by name
        try:
            Path(tmp).write_bytes(bom + new_text.encode("utf-8"))
            replace_retrying(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    except OSError as exc:
        raise ConfigFileError(f"{path} could not be written: {exc}") from exc
