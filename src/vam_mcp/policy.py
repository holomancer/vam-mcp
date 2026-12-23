# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Server-side safety policy: the Tier-0/1 target-deny and invoke-flooring.

Enforcement, never advice. The MCP client's own prompt is the only human gate, so this module holds
no grants. It enforces meaning, not permission:

1. **Tier-0/1 structural target-deny (root of trust).** A curated, bounded write-deny set no tool
   may **ever** write, whoever asks: VaM's security prefs (``enablePlugins`` /
   ``allowPluginsNetworkAccess`` / ``alwaysAllowPluginsDownloadedFromHub`` / terms-accept), a
   ``bridgeToken`` param, and the names of a plugin's MCP interface (only the hub's plugin call path
   uses those). Reads are fine; writes are denied by construction, inside the
   ``set_param``/``invoke_action`` guardrail. (The in-game browser's address is a url param, which
   the bridge's url rule keeps off the network.)

2. **Invoke-flooring.** ``vam_invoke`` inherits the *target* tool's already-floored effective class
   and can never launder a destructive target down to the meta-tool's own weaker class.

Pure policy -- no I/O, no VaM; fully unit-testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from vam_mcp.errors import ErrorCategory
from vam_mcp.models import PermissionClass, ToolDefinition, effective_permission


@dataclass(frozen=True)
class PolicyDecision:
    """The outcome of a policy check; ``category`` carries the deny reason when denied."""

    allowed: bool
    category: ErrorCategory | None = None
    reason: str = ""


# --- Tier-0/1 structural target-deny -----------------------------------------------------------

#: Root-of-trust security-pref NAMES -- writing any expands the agent's authority. Matched EXACTLY,
#: because a substring match would also refuse a third-party plugin's own params
#: (`EnablePluginsOnLoad`). VaM's real preferences are UserPreferences properties, which the
#: generic tools cannot reach anyway; vam_core_security_pref only READS them, and changing one
#: is the user's own act in VaM's preferences. Lower-cased.
_ROOT_OF_TRUST_NAMES: frozenset[str] = frozenset(
    {
        "enableplugins",
        "allowpluginsnetworkaccess",
        "alwaysallowpluginsdownloadedfromhub",
        "termsofuseaccepted",
        "acceptedterms",
        "termsaccepted",
        "acceptplugin",
    }
)


@dataclass(frozen=True)
class WriteTarget:
    """A generic-surface write target: a JSONStorable id/type + the param (or action) being set."""

    storable: str
    param: str | None = None


#: The four names a plugin's MCP tools use on its own storable (manifest, call arguments, the call
#: action, the result). Only the hub's plugin call path may touch them: it checks the plugin is
#: approved, the arguments against the tool's schema, and that the answer belongs to this call.
#: Through the generic tools they would call an unapproved plugin around all of that, or read its
#: own text unscanned. Lower-case, matched exactly.
PLUGIN_INTERFACE_NAMES: frozenset[str] = frozenset(
    {"vammcpmanifest", "vammcpargs", "vammcpinvoke", "vammcpresult"}
)


def plugin_interface_denial(name: str | None) -> str | None:
    """The refusal for a param/action that is a plugin's MCP interface, or None."""
    if name is None or name.strip().lower() not in PLUGIN_INTERFACE_NAMES:
        return None
    return (
        f"{name!r} is a plugin's MCP tool interface; only the hub's plugin call path uses it. Call "
        "the plugin's tool by name once the user has approved the plugin (vam_trust_list, "
        "vam_trust_plugin)"
    )


@dataclass(frozen=True)
class TargetDenyList:
    """The bounded Tier-0/1 write-deny set.

    ``denies`` returns a reason when a write is structurally forbidden, else ``None``; checked
    for every class -- a denied target is refused whatever the op's class (root of trust). NOTE:
    the *indirect* pref-set path (a preset/scene JSON that sets ``enablePlugins`` on load) is caught
    by the separate auto-loading-content = destructive gate, not here.
    """

    def denies(self, target: WriteTarget) -> str | None:
        name = (target.param or "").strip().lower()
        # 1. Root-of-trust security prefs/actions (Tier-0/1) -- exact names, ANY storable path.
        if name in _ROOT_OF_TRUST_NAMES:
            return (
                f"{target.param!r} is one of VaM's security settings, which the generic tools "
                "never change. Changing one is the user's own act in VaM's preferences "
                "(vam_core_security_pref reads them). Accepting VaM's terms stays the user's own "
                "act"
            )
        # (2. No browser rule: a browser's address is the url param BrowserGUI.url, and the
        # bridge's url rule refuses a web address in any url param.)
        # 3. A bridge token param -- never agent-writable (safety self-tamper, Tier-0). Matched
        # EXACTLY: the bridge registers no storable and the real token is a file outside Saves,
        # so a substring match on a bridge name would only block unrelated plugins and atoms.
        if name == "bridgetoken":
            return "a bridge token is safety-critical (never agent-writable)"
        # (4. No audio rule: output state is its own tool, gated by the client.)
        # 5. A plugin's MCP tool interface: only the hub's plugin call path writes or fires it.
        return plugin_interface_denial(target.param)


# --- composed guardrail entry points -----------------------------------------------------------


@dataclass
class PolicyEngine:
    """The composed server-side guardrail -- the SINGLE gate every targeted op passes (deny-first).

    There is deliberately no deny-skipping variant: :meth:`authorize` always runs
    the Tier-0/1 target-deny, so a targeted write/invoke can never dodge the root-of-trust by
    reaching a weaker entry point. ``target`` is a required argument (``None`` only for a genuinely
    target-less op), forcing the caller to state intent rather than silently skipping the deny.
    """

    deny_list: TargetDenyList = field(default_factory=TargetDenyList)

    def authorize(self, target: WriteTarget | None) -> PolicyDecision:
        """Gate any op on the Tier-0/1 target-deny, whatever its class."""
        if target is not None:
            reason = self.deny_list.denies(target)
            if reason is not None:
                return PolicyDecision(False, ErrorCategory.PERMISSION_DENIED, reason)
        return PolicyDecision(True, reason="no deny rule applies")


def invoke_target_permission(target: ToolDefinition) -> PermissionClass:
    """The class ``vam_invoke`` must enforce: the TARGET's floored effective class.

    Belt-and-suspenders at the root of trust: rather than trust the stored
    ``target.permission``, RE-FLOOR from ``(kind, permission)`` via :func:`effective_permission`, so
    a mis-constructed ``kind=PLUGIN, permission=read`` definition (which the ``ToolDefinition``
    constructor does not catch) can never launder a plugin down to ``read``. For a correctly-floored
    target this is the identity; for a mis-floored one it re-applies the plugin→destructive floor.
    """
    return effective_permission(target.kind, target.permission)
