# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Operator configuration, outside the agent's reach: read from the environment (and the config
file), never from a tool argument, so nothing an agent can say reaches it.

What is left here is small on purpose. The MCP client is the only human gate (pre-launch spec
sections 1-2, owner ruling 2026-11-15), so the arm, the class switches and the package deny list
are gone. What remains: whether the hub may write the link token into VaM's plugin config
(`VAM_MCP_SELF_PROVISION`), and one warning for any `VAM_MCP_*` variable that no setting reads.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vam_mcp.policy import PolicyEngine

logger = logging.getLogger(__name__)

#: P4-15. Self-provisioning writes the link token into the VaM install's plugin config on startup,
#: so nobody has to run `vam-mcp configure`. DEFAULT ON, because the whole point is that a general
#: user never opens a terminal -- but a server that writes into a game folder is a surprise to
#: someone who did not ask for it, so it is switchable OFF.
ENV_SELF_PROVISION = "VAM_MCP_SELF_PROVISION"

#: Update-channel spec 7.1. Whether the hub checks for a new release once a day (DEFAULT ON). It
#: governs only the AUTOMATIC check: a typed `vam-mcp update` always checks.
ENV_UPDATE_CHECK = "VAM_MCP_UPDATE_CHECK"
#: Whether a release the daily check finds is applied without asking. DEFAULT ON since D-095
#: (owner, 2026-12-16), which reverses D-089's off: it makes this project's release process the root
#: of trust for code that runs in VaM (spec 7.5), and the owner chose that over updates that wait.
#: D-089: the hub's auto-update pass (`auto_update.run_pass`) acts on it, for the release bundle
#: only (1.2 spec A1). A release applied or staged is not tried again, a failed one is retried
#: after a day, a rolled-back version is never applied again by auto, and a release of another
#: wire protocol is never applied while VaM runs. Off whenever `update_check` is. Read live
#: (D-090): an edit to `config.toml` needs no hub restart.
ENV_AUTO_UPDATE = "VAM_MCP_AUTO_UPDATE"


def unknown_settings(env: Mapping[str, str] | None = None) -> list[str]:
    """The `VAM_MCP_*` variables set here that no setting reads, sorted: a typo, or a line left
    from an earlier version (pre-release cleanup A, D8). A blank value or a host placeholder
    counts as unset, as it does for every setting."""
    from vam_mcp.config_file import is_unset, known_variables

    source: Mapping[str, str] = os.environ if env is None else env
    known = known_variables()
    return sorted(
        name
        for name, value in source.items()
        if name.startswith("VAM_MCP_") and name not in known and not is_unset(value)
    )


_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
_FALSE_WORDS = frozenset({"0", "false", "no", "off"})


class OperatorConfigError(RuntimeError):
    """The operator's policy configuration could not be read as written.

    Raised rather than swallowed: a safety rule that was silently dropped is worse than one that
    was never written, because the operator believes it is in force.
    """


def build_policy(env: Mapping[str, str] | None = None, **kwargs: Any) -> PolicyEngine:
    """The PolicyEngine: the fixed write-deny list, no grants (the MCP client is the only human
    gate, pre-launch spec section 2) and no operator package list (section 4).

    The hub builds this once at startup, so it is where a `VAM_MCP_*` variable that nothing reads
    is named (D8): someone who set it believing it does something must be told it does not. One
    warning per variable, naming it and never its value (a value may be a token)."""
    for name in unknown_settings(env):
        logger.warning(
            "%s is not a VaM MCP setting, so it is ignored: check its spelling, or remove it",
            name,
        )
    return PolicyEngine(**kwargs)


def _read_bool(source: Mapping[str, str], name: str, *, default: bool) -> bool:
    """One tri-state read: absent -> ``default``; recognised word -> its value; anything else LOUD.

    Shared by every switch rather than copied, for the same reason `untrusted_text` is shared: two
    parsers for one safety input is how one of them quietly stops matching the other.
    """
    raw = source.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE_WORDS:
        return True
    if value in _FALSE_WORDS:
        return False
    raise OperatorConfigError(
        f"{name} must be one of {sorted(_TRUE_WORDS | _FALSE_WORDS)}, got {raw!r}. "
        "Refusing to guess: a safety switch that was silently misread is worse than one never set."
    )


def load_self_provision(env: Mapping[str, str] | None = None) -> bool:
    """May the hub write the link token into the VaM plugin config on startup (P4-15)?

    DEFAULT ON, unlike every other switch in this module -- and the asymmetry is deliberate. The
    others gate a CAPABILITY the agent gains, so absence must mean refusal. This one gates a SETUP
    STEP the user would otherwise have to perform in a terminal, and defaulting it off would
    reinstate exactly the friction it exists to remove.

    It is still switchable, because a server writing into a game folder is a surprise to someone who
    did not ask for it, and "I did not know it did that" is a fair complaint.
    """
    source: Mapping[str, str] = os.environ if env is None else env
    return _read_bool(source, ENV_SELF_PROVISION, default=True)


@dataclass(frozen=True)
class UpdateSettings:
    """The two update switches, as the hub applies them. ``off_by`` names what turned the automatic
    check off ("" while it is on): the variable, or, from :func:`live_update_settings`, the config
    file's path when that file could not be read. ``file_error`` says why it could not ("" when it
    could, or was not needed): the fixed :class:`~vam_mcp.config_file.ConfigFileError` text, which
    names the file and the setting, never a value. ``auto_stored`` is `auto_update` as the file or
    the environment sets it, before the check being off forces ``auto`` off (D-093): what VaM's
    switch shows, so turning the check back on never starts installing unannounced."""

    check: bool
    auto: bool
    off_by: str
    file_error: str = ""
    auto_stored: bool = False


def load_update_settings(env: Mapping[str, str] | None = None) -> UpdateSettings:
    """`update_check` (default ON) and `auto_update` (default ON, D-095), update-channel spec 7.1.

    Auto-update without the check is off: nothing can be applied that was never looked for. A
    blank value or a host placeholder (`${user_config.update_check}`) counts as unset, like every
    setting the config file and a Claude Desktop extension can supply. Raises
    :class:`OperatorConfigError` naming a value it does not recognise.
    """
    from vam_mcp.config_file import is_unset

    source: Mapping[str, str] = os.environ if env is None else env
    present = {
        name: source[name]
        for name in (ENV_UPDATE_CHECK, ENV_AUTO_UPDATE)
        if name in source and not is_unset(source[name])
    }
    check = _read_bool(present, ENV_UPDATE_CHECK, default=True)
    auto = _read_bool(present, ENV_AUTO_UPDATE, default=True)
    if not check:
        return UpdateSettings(check=False, auto=False, off_by=ENV_UPDATE_CHECK, auto_stored=auto)
    return UpdateSettings(check=True, auto=auto, off_by="", auto_stored=auto)


def _variable(key: str) -> str:
    """`auto_update` (the file's key) or `VAM_MCP_AUTO_UPDATE` (the variable): the variable."""
    return key if key.startswith("VAM_MCP_") else f"VAM_MCP_{key.upper()}"


def env_overrides(env: Mapping[str, str], key: str) -> bool:
    """Does a real environment variable set `key`, so the config file cannot change it (spec A6)?

    `key` is the variable (`VAM_MCP_AUTO_UPDATE`) or the file's key (`auto_update`). A value
    present that `VAM_MCP_FILE_KEYS` does not list came from the environment, and wins. With no
    marker at all (an older proxy started this hub), every value present counts as the
    environment's: the safe reading, since a change the file cannot make is refused, not lost. A
    blank value or a host placeholder is unset, as everywhere."""
    from vam_mcp.config_file import file_keys, is_unset

    name = _variable(key)
    if is_unset(env.get(name)):
        return False
    return name not in file_keys(env)


#: The last reason a live read could not use the config file, so a broken file is logged once,
#: not on every pass.
_file_problem: list[str] = [""]


def live_update_settings(env: Mapping[str, str], *, config_path: Path | None) -> UpdateSettings:
    """`update_check` and `auto_update` as they are NOW (spec A6, D-090), for a hub that has been
    running.

    For each switch: a value the environment sets wins (:func:`env_overrides`); otherwise the
    config file is read again, so an edit (or a value the file has gained or lost since the hub
    started) takes effect without a restart. `config_path` None means where `env` says the file
    is. A missing file supplies nothing, leaving the defaults.

    It never raises, and never turns anything on that it cannot read. A file that is no longer
    valid (bad TOML, a wrong type, an unknown key) counts as "false" for EVERY switch the
    environment does not pin, whether or not the file set it (what it meant cannot be known);
    the result then names the file, not a variable: ``off_by`` is its path when the check is one
    of those switches, and ``file_error`` says what is wrong with it. A word the environment's
    value does not match turns both off, as `update_check.health_info` does, with ``off_by``
    naming that variable. The file's problem is logged once until it changes.
    """
    import dataclasses

    from vam_mcp.config_file import ConfigFileError, load_config
    from vam_mcp.config_file import config_path as default_path

    names = (ENV_UPDATE_CHECK, ENV_AUTO_UPDATE)
    values = {name: env[name] for name in names if env_overrides(env, name)}
    unpinned = [name for name in names if name not in values]
    broken: tuple[Path, str] | None = None
    if unpinned:
        path = config_path if config_path is not None else default_path(env)
        try:
            loaded = load_config(path)
        except ConfigFileError as exc:
            if _file_problem[0] != str(exc):
                logger.warning(
                    "%s; the update switches it sets count as off until it is fixed", exc
                )
            _file_problem[0] = str(exc)
            loaded = dict.fromkeys(unpinned, "false")
            broken = (path, str(exc))
        else:
            _file_problem[0] = ""
        values.update({name: loaded[name] for name in unpinned if name in loaded})
    try:
        settings = load_update_settings(values)
    except OperatorConfigError:
        # Only an environment value can hold a word (the file's are typed booleans): name it.
        bad = next((n for n in names if n in values and not _is_word(values[n])), ENV_UPDATE_CHECK)
        return UpdateSettings(check=False, auto=False, off_by=bad)
    if broken is None:
        return settings
    path, problem = broken
    off_by = str(path) if ENV_UPDATE_CHECK in unpinned else settings.off_by
    return dataclasses.replace(settings, off_by=off_by, file_error=problem)


def _is_word(raw: str) -> bool:
    """Is `raw` a word :func:`_read_bool` reads (blank counts: it is the default)?"""
    try:
        _read_bool({"x": raw}, "x", default=False)
    except OperatorConfigError:
        return False
    return True
