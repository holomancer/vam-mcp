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
#: Whether a release the daily check finds is applied without asking (DEFAULT OFF, decided): it
#: makes this project's release process the root of trust for code that runs in VaM (spec 7.5).
#: Only read and reported so far; nothing applies an update automatically yet.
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
    """The two update switches, as the hub applies them. ``off_by`` names the variable that turned
    the automatic check off ("" while it is on)."""

    check: bool
    auto: bool
    off_by: str


def load_update_settings(env: Mapping[str, str] | None = None) -> UpdateSettings:
    """`update_check` (default ON) and `auto_update` (default OFF), update-channel spec 7.1.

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
    auto = _read_bool(present, ENV_AUTO_UPDATE, default=False)
    if not check:
        return UpdateSettings(check=False, auto=False, off_by=ENV_UPDATE_CHECK)
    return UpdateSettings(check=True, auto=auto, off_by="")
