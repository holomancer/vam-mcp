# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-14: why is the link down, and what does the user DO about it?

This is a TWO-COMPONENT product -- a Python hub and an in-VaM BepInEx plugin -- and the halves ship
through different channels, so "installed one and not the other" is a state real users reach. Before
this module the hub's answer was `vam_connected: false` with no hint field, and any tool call raised
`cannot call 'X': VaM not connected`. Neither says WHY or what to do next. P4-01's own
note predicted exactly this: "a reader could start the hub and watch it sit at connected:false
forever". It was fixed in the README and never in the product.

THE POINT IS EVIDENCE, NOT A CHATTIER MESSAGE. Everything here is decided by LOOKING: is there a
VaM install, is BepInEx there, is the plugin DLL in its plugins directory, does the plugin's config
carry a token, and does that token match the hub's. Each answer eliminates one cause, so the report
can name a SINGLE next action instead of listing everything that might be wrong.

WHAT IT DELIBERATELY DOES NOT DO:

* **It never looks for a VaM PROCESS.** Process enumeration is OS-specific, and "VaM is running" is
  not actually the question -- a running VaM with no plugin is indistinguishable from a closed one
  from the hub's side, and both have the same fix (install the plugin, then start VaM). Naming the
  file evidence covers both without a platform dependency.
* **It never reports the token VALUES**, only whether they match. A diagnosis that printed the
  shared secret would be a worse problem than the one it solves.
* **It is only consulted when the link is DOWN.** A connected hub says nothing about any of this;
  paying filesystem checks on a healthy call, or reporting install advice to someone whose link
  works, would be noise.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from vam_mcp.bundle import command_line
from vam_mcp.configure import BRIDGE_CFG_RELATIVE, looks_like_vam_root
from vam_mcp.updater import PLUGIN_NAME

#: BepInEx's own loader, relative to the VaM root. Its ABSENCE is the one cause the user cannot fix
#: by copying our DLL: without BepInEx nothing loads the plugin at all.
BEPINEX_CORE_RELATIVE = ("BepInEx", "core", "BepInEx.dll")

#: Where the plugin DLL has to be for BepInEx 5.4.x to load it.
PLUGIN_RELATIVE = ("BepInEx", "plugins", "VamMcpBridge.dll")


class LinkCause(StrEnum):
    """The single most-specific cause the evidence supports."""

    CONNECTED = "connected"  # nothing to diagnose
    NO_VAM_ROOT = "no_vam_root"  # we cannot even find an install to inspect
    NO_BEPINEX = "no_bepinex"  # VaM is there, BepInEx is not
    NO_PLUGIN = "no_plugin"  # BepInEx is there, our DLL is not
    NO_TOKEN = "no_token"  # plugin present, never configured
    TOKEN_MISMATCH = "token_mismatch"  # both configured, with DIFFERENT secrets
    WAITING_FOR_VAM = "waiting_for_vam"  # everything installed: VaM is simply not running yet
    #: VaM DIALLED and THIS HUB rejected it. The only cause here that is OBSERVED rather than
    #: inferred, which is why it outranks every check below -- see `diagnose_link`.
    REFUSED_HANDSHAKE = "refused_handshake"


#: The action for each cause. Written as an INSTRUCTION, not a description of the problem: the whole
#: complaint about the old behaviour was that it named a state and left the user to infer a fix.
#: `{configure}` is the configure command THIS install has (:func:`action_for` fills it in): the
#: release bundle has no `vam-mcp` command.
_ACTIONS: dict[LinkCause, str] = {
    LinkCause.NO_VAM_ROOT: (
        "No VaM install found to inspect. Pass --vam-root to `{configure}`, or set the "
        "install path in your client config, then re-run it."
    ),
    LinkCause.NO_BEPINEX: (
        "BepInEx is not installed in this VaM. Install BepInEx 5.4.x (NOT 6 -- it is an IL2CPP "
        "loader and will not work here), run VaM once so it generates BepInEx/config/, then "
        "re-run `{configure}`."
    ),
    LinkCause.NO_PLUGIN: (
        "BepInEx is installed but VamMcpBridge.dll is not in BepInEx/plugins/. Build and copy it "
        "there (see the README's build command), then start VaM."
    ),
    LinkCause.NO_TOKEN: (
        "The plugin is installed but has no link token, so it cannot authenticate. Run "
        "`{configure}` -- it writes the same token to the plugin config and your client "
        "config -- then restart VaM."
    ),
    LinkCause.TOKEN_MISMATCH: (
        "The hub and the plugin are using DIFFERENT link tokens, so the plugin's connection is "
        "refused. Run `{configure}` to re-issue one token to both, then restart VaM."
    ),
    LinkCause.WAITING_FOR_VAM: (
        "Everything is installed and configured -- the hub is just waiting for VaM. Start VaM; the "
        "plugin dials the hub on startup. If VaM is already running, check its log for "
        f"'{PLUGIN_NAME}' to confirm BepInEx loaded the plugin."
    ),
}


def action_for(cause: LinkCause) -> str:
    """The action for `cause`, naming the configure command this install has."""
    return _ACTIONS[cause].format(configure=command_line("configure"))


#: G-030: how long a REPEATED refusal (same reason and detail) stays out of the hub log. The plugin
#: retries every 30 s for as long as VaM runs, and on 2026-11-16 that wrote 100 identical WARNING
#: lines in 50 minutes. One line per cause, then one every ten minutes with a count, says the same.
REFUSAL_LOG_REPEAT_S = 600.0

#: How many distinct causes the throttle remembers. A local dialer controls part of some reasons
#: ("malformed handshake frame: ..."), so the table is bounded; the oldest-logged cause goes first.
REFUSAL_CAUSES_KEPT = 64


@dataclass
class _CauseState:
    logged_at: float
    #: Refusals of this cause since its last logged line, that line's own refusal excluded.
    unlogged: int = 0


class RefusalLog:
    """What THIS HUB has turned away, kept so it can be reported instead of only logged.

    Process-wide because that is what it describes -- one hub, one listening socket -- and cleared
    by a successful connect so a refusal can never outlive the problem it described. `diagnose_link`
    itself stays a PURE function taking the record as an argument, so the diagnosis is testable
    without touching this at all.

    It also decides which refusals reach the LOG (G-030), per cause: `record` says whether this one
    should be logged, and `clear` how many were refused before the link came up. Only the event
    loop touches it (net._serve_connection), so it needs no lock.
    """

    def __init__(
        self,
        *,
        repeat_s: float = REFUSAL_LOG_REPEAT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._last: RefusalRecord | None = None
        self.count = 0
        self._repeat_s = repeat_s
        self._clock = clock
        self._causes: dict[tuple[str, str], _CauseState] = {}
        self._since_success = 0
        #: Bumped by every `clear()`. A refusal explained in a worker thread passes the generation
        #: it started in, so one that finishes after a later dial-in authenticated is dropped.
        self.generation = 0

    def record(
        self,
        reason: str,
        peer_protocol: str = "",
        detail: str = "",
        *,
        generation: int | None = None,
    ) -> int | None:
        """Keep this refusal and say whether to LOG it.

        Returns None for a repeat of a cause (reason and detail) logged less than the window ago;
        0 for a cause never logged since the last success; otherwise how many refusals of this cause
        there have been since its last logged line, this one included (so at least 1).

        A `generation` older than the current one means a dial-in authenticated while this refusal
        was being explained: the refusal no longer describes the link, so it is dropped (None).
        """
        if generation is not None and generation != self.generation:
            return None
        self._last = RefusalRecord(reason=reason, peer_protocol=peer_protocol, detail=detail)
        self.count += 1
        self._since_success += 1
        now = self._clock()
        cause = (reason, detail)
        state = self._causes.get(cause)
        if state is not None and now - state.logged_at < self._repeat_s:
            state.unlogged += 1
            return None
        if state is None:
            if len(self._causes) >= REFUSAL_CAUSES_KEPT:
                oldest = min(self._causes, key=lambda c: self._causes[c].logged_at)
                del self._causes[oldest]
            self._causes[cause] = _CauseState(logged_at=now)
            return 0
        since = state.unlogged + 1
        state.logged_at, state.unlogged = now, 0
        return since

    def clear(self) -> int:
        """A handshake succeeded (or a test resets): forget the refusal, and return how many
        dial-ins were refused since the last success, so the hub can say the link came back."""
        refused = self._since_success
        self._last = None
        self._causes.clear()
        self._since_success = 0
        self.generation += 1
        return refused

    @property
    def last(self) -> RefusalRecord | None:
        return self._last


#: The hub's own refusal log. One process, one listener, one record.
REFUSALS = RefusalLog()


class EffectiveToken:
    """The token this hub verifies handshakes with. Without VAM_MCP_TOKEN the hub mints
    one at start (runtime.run_hub), which the environment does not hold -- so the diagnosis
    must be told it, or a stale provisioned token reads as "start VaM" (Task 13 review)."""

    def __init__(self) -> None:
        self.value = ""


#: Set by runtime.run_hub once its token is known.
HUB_TOKEN = EffectiveToken()


def _protocols_match(refusal: RefusalRecord, hub_protocol: str) -> bool:
    """True unless the peer NAMED a version and it differs from ours. An absent claim is not a
    mismatch -- reporting one would put the reader back on the version theory that was already
    wrong once."""
    return not (refusal.peer_protocol and hub_protocol and refusal.peer_protocol != hub_protocol)


def _refusal_action(refusal: RefusalRecord, hub_protocol: str) -> str:
    """What to DO about a refusal, with the hub's own reason in it.

    Saying only "refused" would repeat the original complaint one level down: a state named, and
    the diagnosis left to the reader.
    """
    detail = refusal.reason or "no reason recorded"
    versions = ""
    if refusal.peer_protocol or hub_protocol:
        versions = (
            f" The plugin claimed protocol {refusal.peer_protocol or '(none)'}; "
            f"this hub speaks {hub_protocol or '(unset)'}."
        )
    if not _protocols_match(refusal, hub_protocol):
        fix = (
            " The two halves are different builds: install the plugin DLL from the same VaM MCP "
            "checkout as this hub, then restart VaM."
        )
    elif refusal.detail:
        # G-030: the hub checked the proof against the files the plugin reads, and the detail says
        # what that found AND what to do about it. The generic advice below could contradict it
        # (a restart does not help a plugin that never reads the carrier).
        fix = f" {refusal.detail}"
    else:
        fix = (
            " The versions agree, so this is a TOKEN mismatch: when the hub knows the install it "
            "writes its token to <vam_root>/claude_mcp/bridge_info.json, which the plugin "
            "prefers over its BepInEx config. Restarting the hub re-issues one; the plugin picks "
            "it up on its next retry (~30s) with no VaM restart. Set VAM_MCP_TOKEN to pin it."
        )
    return f"VaM DID dial in and this hub refused it: {detail}.{versions}{fix}"


@dataclass(frozen=True)
class RefusalRecord:
    """A dial-in THIS HUB rejected: the reason it gave, and the protocol the peer claimed.

    The hub already knew all of this and threw it away -- it logged the rejection and then reported
    "waiting for VaM" to the caller. Keeping it is the whole fix.
    """

    reason: str
    #: What the peer said its protocol version was, when it said anything. Kept so a skew message
    #: can print BOTH numbers: a reader should be able to check the version theory rather than
    #: test it by rebuilding.
    peer_protocol: str = ""
    #: G-030: what the hub could tell about a refused PROOF -- which token source it matches
    #: (`explain_refused_proof`). Empty when there was nothing to say.
    detail: str = ""


@dataclass(frozen=True)
class LinkDiagnosis:
    """Why the link is down, what to do, and the evidence behind it."""

    cause: LinkCause
    action: str
    #: Each check and what it found, so a user (or a bug report) can see what was actually looked
    #: at rather than trusting the conclusion -- what makes a WRONG diagnosis debuggable.
    evidence: tuple[tuple[str, bool], ...] = ()

    @property
    def connected(self) -> bool:
        return self.cause is LinkCause.CONNECTED


def _cfg_token(vam_root: Path) -> str | None:
    """The token from the plugin's own config, or None when there is none to read.

    Parses only what it needs: the `token` key under `[bridge]`. Reusing the full merge logic from
    `configure` would mean depending on a WRITER to read, and a malformed file must degrade to "no
    token" (an actionable cause) rather than raising out of a diagnosis.
    """
    path = vam_root.joinpath(*BRIDGE_CFG_RELATIVE)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_bridge = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_bridge = line.lower() == "[bridge]"
            continue
        if not in_bridge or line.startswith(("#", ";")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip().lower() == "token":
            token = value.strip()
            return token or None
    return None


def _provisioned_token(vam_root: Path) -> str | None:
    """The token the hub provisioned for the plugin (claude_mcp/bridge_info.json), or None.

    The plugin PREFERS this one over its config token (VamMcpBridge.HandshakeToken), so the
    diagnosis must too (Task 13 follow-up: reading only the config, it told a working install to
    run `vam-mcp configure`). An unreadable or malformed file is "no provisioned token", as it is
    to the plugin.
    """
    import json

    from vam_mcp.auth import BRIDGE_INFO_NAME
    from vam_mcp.paths import hub_store_dir

    try:
        path = hub_store_dir(vam_root) / BRIDGE_INFO_NAME
        # utf-8-sig: C#'s File.ReadAllText strips a BOM, and PowerShell 5.1 writes one.
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    token = doc.get("token") if isinstance(doc, dict) else None
    return token if isinstance(token, str) and token else None


def _read_carrier(vam_root: Path) -> tuple[str | None, int | None]:
    """The carrier's token and the pid it names, from ONE read -- two reads could pair one hub's
    token with another hub's pid. (None, None) when it is absent or unreadable."""
    import json

    from vam_mcp.auth import BRIDGE_INFO_NAME
    from vam_mcp.paths import hub_store_dir

    try:
        doc = json.loads(
            (hub_store_dir(vam_root) / BRIDGE_INFO_NAME).read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError):
        return None, None
    if not isinstance(doc, dict):
        return None, None
    token, pid = doc.get("token"), doc.get("pid")
    return (
        token if isinstance(token, str) and token else None,
        pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
    )


def has_usable_proof(payload: Mapping[str, object]) -> bool:
    """Whether a handshake carries a proof that can be checked: str `proof`, `nonce` and `ts`."""
    return all(isinstance(payload.get(k), str) for k in ("proof", "nonce", "ts"))


def proves_token(payload: Mapping[str, object], token: str | None) -> bool:
    """Whether the handshake's proof was made with `token`. False for no usable proof or token."""
    from vam_mcp.auth import verify_proof

    if not token or not has_usable_proof(payload):
        return False
    return verify_proof(token, f"{payload['nonce']}.{payload['ts']}", str(payload["proof"]))


def explain_refused_proof(
    payload: Mapping[str, object], *, hub_token: str, vam_root: Path | None
) -> str:
    """G-030: WHICH token did the plugin prove, and what to do about it? For the log and vam_health.

    "proof verification failed" says only that the token was wrong. The plugin reads its token from
    two files -- the carrier, else its BepInEx config -- and the hub can read both and check the
    proof against each, so it can name the file instead of leaving "which token, from where?" to a
    two-day investigation (2026-11-16: a test fixture had put an older hub's token back into the
    carrier). Names FILES only: never a token, not even a fingerprint of one.

    Returns "" when there is nothing to say: no install known, no usable proof, or a proof that IS
    this hub's (a protocol or role refusal, where the token is not the story).
    """
    from vam_mcp.auth import BRIDGE_INFO_NAME
    from vam_mcp.paths import hub_store_dir

    if vam_root is None or not has_usable_proof(payload) or proves_token(payload, hub_token):
        return ""
    carrier = hub_store_dir(vam_root) / BRIDGE_INFO_NAME
    cfg = vam_root.joinpath(*BRIDGE_CFG_RELATIVE)
    carrier_token, pid = _read_carrier(vam_root)
    cfg_token = _cfg_token(vam_root)
    named = f", which names pid {pid}" if pid is not None else ""

    if carrier_token is not None and carrier_token != hub_token:
        if proves_token(payload, carrier_token):
            same = (
                f" ({cfg} holds the same token, so VaM may have read either)"
                if cfg_token == carrier_token
                else ""
            )
            return (
                f"VaM proved the token in {carrier}{named}{same}, and that token is not this "
                "hub's: the file changed after this hub wrote it, or another hub wrote it. "
                "Restart this hub to write its own token there; the plugin reads it again on its "
                "next retry."
            )
        carrier_state = f"holds a token that is not this hub's{named}"
    elif carrier_token is not None:
        carrier_state = "holds this hub's token"
    else:
        carrier_state = "does not exist" if not carrier.exists() else "has no readable token"

    if proves_token(payload, cfg_token):
        if carrier_token is not None:
            # The plugin reads the carrier FIRST, so proving the config token beside one means the
            # plugin did not read it -- a hub restart alone does not change that.
            restart = (
                ""
                if carrier_token == hub_token
                else " Then restart this hub, so that file holds its token."
            )
            return (
                f"VaM proved the token in its BepInEx config ({cfg}), not this hub's. The plugin "
                f"reads {carrier} first, and that file {carrier_state}, so the plugin did not "
                "read it: the plugin is from another VaM MCP version, the VaM dialling is "
                "another install, it "
                "dialled before the file was "
                "written, or the read failed. Install the plugin from the same VaM MCP checkout as "
                f"this hub, and check which VaM is running.{restart}"
            )
        return (
            f"VaM proved the token in its BepInEx config ({cfg}), not this hub's; {carrier} "
            f"{carrier_state}. Restart this hub with VAM_MCP_VAM_ROOT set to this install, so it "
            "writes its own token to that file."
        )
    cfg_state = "has a token" if cfg_token is not None else "has no token"
    return (
        f"VaM's proof matches no token this hub can read: {carrier} {carrier_state}; {cfg} "
        f"{cfg_state}. The VaM dialling is another install, or a file changed after VaM read it. "
        "Check which VaM is running, then restart this hub."
    )


def diagnose_link(
    *,
    connected: bool,
    vam_root: Path | None,
    hub_token: str | None = None,
    last_refusal: RefusalRecord | None = None,
    hub_protocol: str = "",
) -> LinkDiagnosis:
    """Diagnose a DOWN link, most-specific cause first.

    ``vam_root`` None means the hub was never told where VaM is, which is itself a cause. A
    connected link short-circuits: none of the checks below run, because there is nothing to
    explain and the cheapest correct answer to "why is it down" is "it isn't".

    AN OBSERVATION BEATS AN INFERENCE. Everything below ``last_refusal`` is deduced from files on
    disk, and those deductions can be wrong (the token check reads the token the plugin will send:
    the provisioned one, else its config's -- it once read the config alone).
    A refusal is not deduced: this hub either rejected a handshake or it did not. So it is checked
    first, and it is why the reported "waiting for VaM, go start VaM" could be said to someone
    whose VaM was running and being turned away every thirty seconds.
    """
    if connected:
        return LinkDiagnosis(LinkCause.CONNECTED, "", ())

    if last_refusal is not None:
        return LinkDiagnosis(
            LinkCause.REFUSED_HANDSHAKE,
            _refusal_action(last_refusal, hub_protocol),
            (
                ("vamDialledIn", True),
                ("hubRefusedIt", True),
                ("protocolsMatch", _protocols_match(last_refusal, hub_protocol)),
            ),
        )

    if vam_root is None or not looks_like_vam_root(vam_root):
        return LinkDiagnosis(
            LinkCause.NO_VAM_ROOT,
            action_for(LinkCause.NO_VAM_ROOT),
            (("vamRootFound", False),),
        )

    has_bepinex = vam_root.joinpath(*BEPINEX_CORE_RELATIVE).exists()
    has_plugin = vam_root.joinpath(*PLUGIN_RELATIVE).exists()
    # The token the plugin will actually send: the provisioned one, else its config's.
    provisioned = _provisioned_token(vam_root)
    plugin_token = provisioned if provisioned is not None else _cfg_token(vam_root)
    # ORDERED most-specific-cause-first, and the order is causal rather than cosmetic: without
    # BepInEx the plugin cannot load, so reporting a missing token would send the user to fix the
    # wrong thing.
    evidence: tuple[tuple[str, bool], ...] = (
        ("vamRootFound", True),
        ("bepinexInstalled", has_bepinex),
        ("pluginDllPresent", has_plugin),
        ("pluginTokenConfigured", plugin_token is not None),
        ("pluginTokenProvisioned", provisioned is not None),
        ("hubTokenConfigured", bool(hub_token)),
        ("tokensMatch", bool(hub_token) and plugin_token == hub_token),
    )
    action: str | None = None
    if not has_bepinex:
        cause = LinkCause.NO_BEPINEX
    elif not has_plugin:
        cause = LinkCause.NO_PLUGIN
    elif plugin_token is None:
        cause = LinkCause.NO_TOKEN
    elif hub_token and plugin_token != hub_token:
        cause = LinkCause.TOKEN_MISMATCH
        if provisioned is not None:
            # `vam-mcp configure` rewrites the plugin's CONFIG, never this file, which the
            # plugin reads first: advising it would loop (Task 13 review).
            from vam_mcp.auth import BRIDGE_INFO_NAME
            from vam_mcp.paths import hub_store_dir

            stale = hub_store_dir(vam_root) / BRIDGE_INFO_NAME
            action = (
                f"The plugin sends the token in {stale}, left by an earlier hub run, not "
                "this hub's. Delete that file, then restart VaM (it then uses its config "
                f"token; run `{command_line('configure')}` if that one is wrong too)."
            )
    else:
        # Everything checkable is in place, so the remaining explanation is that VaM is not running
        # (or has not finished starting). Stated as the LEAST alarming cause on purpose: it is also
        # the most common one, and telling a correctly-installed user to reinstall would be wrong.
        cause = LinkCause.WAITING_FOR_VAM
    return LinkDiagnosis(cause, action or action_for(cause), evidence)
