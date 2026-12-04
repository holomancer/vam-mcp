# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Third-party trust boundary: off-by-default + per-plugin opt-in + timeout (P2-03, D-007, sec 8).

A third-party plugin provider is UNTRUSTED. Its tools are:

* **off by default** - not invocable until the user opts that specific plugin in (per-plugin, not a
  global "trust all plugins" switch);
* **trust-graduated against a CONTENT HASH, never the bare ``Creator.Package``** - an opt-in is
  persisted but bound to a hash of the script's DECLARED TOOLS (D-082, amending D-042: not its
  version), so an update that adds, removes or changes a tool lapses the opt-in and RE-PROMPTS,
  while a release with the same tools keeps it (Security NEW-2; signing that would make a bare name
  verifiable is deferred to D-007/P5);
* **time-bounded ON THE HUB SIDE ONLY** - the op-queue evicts a hung op as
  ``serial_queue_timeout``, which bounds how long the HUB waits. **It does NOT interrupt the
  plugin.** A plugin call executes synchronously on VaM's single Unity main thread, so a handler
  that blocks or spins freezes the whole VaM process and no hub-side timeout can stop it (security
  review BLOCKING-2). An earlier version of this docstring claimed the timeout protected against
  that; it does not.
* **watchdogged, NOT interruptible** (P2-10). The in-VaM bridge's CONNECTION thread keeps running
  while the main thread is wedged, so it detects a call past ``stallMs``, reports which provider
  froze the game (a ``ProviderStalled`` event, delivered DURING the freeze), and QUARANTINES that
  host so it can never be called again this session; the hub withdraws its tools to match. Be exact
  about the guarantee: this is **attribution + one-shot containment, not rescue**. The frozen frame
  is not recoverable, because managed code cannot preempt Unity's main thread. So the **human
  opt-in remains the only thing standing between a user and the FIRST hang** - which is precisely
  why it is off by default and keyed to the content hash.

**The MVRScript sandbox is NOT a containment boundary (P1-28, corrected 2026-07-25).** VaM's script
compiler rejects ``System.Reflection`` *specifically*, but ``System.Diagnostics.Process`` and
``System.Net``/``UnityWebRequest`` **compile and run fine** in an ordinary ``.cs``/``.cslist``
(observed live in a shipped third-party plugin). So an opted-in plugin can spawn a process or reach
the network, and NOTHING in the runtime stops it. The per-plugin **opt-in + the destructive floor +
the serial queue's bounded timeout are the only real boundaries** -- never reason as though
"it's only an MVRScript" implies safety. :func:`scan_plugin_risk` surfaces those capabilities so the
human opting in can see them; it is disclosure, not enforcement.

Pure logic + in-memory store (the daemon persists it); first-party (CORE/ADAPTER) is always trusted.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from vam_mcp.errors import D011Category
from vam_mcp.models import ProviderKind


class TrustError(RuntimeError):
    """A trust-store operation that must fail CLOSED (e.g. an unacknowledged injection flag)."""


#: Capabilities a third-party MVRScript CAN reach despite the sandbox (P1-28). Disclosure for the
#: human opt-in decision -- the sandbox blocks only Reflection, so these are genuinely reachable.
_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "process",
        re.compile(r"\bProcess\s*\.\s*Start\b|\bnew\s+Process\b|System\s*\.\s*Diagnostics"),
    ),
    (
        "network",
        re.compile(r"\bUnityWebRequest\b|\bWebClient\b|\bHttpClient\b|System\s*\.\s*Net\b"),
    ),
    (
        "filesystem",
        re.compile(r"\bFile\s*\.\s*(Write|Delete|Move|Copy)\b|\bDirectory\s*\.\s*Delete\b"),
    ),
)
_LINE_COMMENT = re.compile(r"^\s*//")


def var_content_hash(data: bytes | str) -> str:
    """Hash a ``.var``'s content to key trust to the exact version (any change -> a new key)."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def declarations_content_hash(declarations: Iterable[Any]) -> str:
    """Hash the tools a provider ADVERTISES, so any change to them lapses its opt-in.

    WHAT THIS IS AND IS NOT, because the difference matters. `var_content_hash` hashes a `.var`'s
    bytes, which is what this module's docstring describes and what a signed-package world would
    use. The hub never sees those bytes: a plugin arrives as a manifest over the wire, so the only
    content it can honestly hash is the DECLARATIONS it was shown. That still delivers the property
    the opt-in depends on -- "any plugin UPDATE (new or changed tools -> a different hash) lapses
    the opt-in and RE-PROMPTS" -- but it binds the grant to the ADVERTISED SURFACE, not to the
    package's identity. A plugin whose tool list is unchanged while its code changed keeps its
    grant, and signing (D-007/P5) is what would close that; it is deferred, not solved here.

    A provider with NO declarations hashes to "" -- never a grant, because `is_opted_in` refuses an
    empty hash. That is deliberate: an unknown provider must not collide with an empty-set hash.

    D-082 (owner, 2026-12-04): this hash, ALONE, is what a grant binds. The package version is no
    longer mixed in, so a release with the same declared tools keeps the person's approval. The
    code already runs inside VaM whatever the grant says; what the grant gates is an AI calling
    these tools, and the steering risk is exactly the text and schemas hashed here.
    """
    fields = [_declaration_fields(declaration) for declaration in declarations]
    if not fields:
        return ""
    # SORTED, so a re-ordered manifest is the same plugin and does not spuriously re-prompt.
    payload = json.dumps(sorted(fields), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _declaration_fields(declaration: Any) -> list[str]:
    """One tool's part of the declared surface: every field the grant binds."""
    # BOTH shapes: a `ToolDeclaration` (`local_name`, `declared_permission`) and the registry's
    # `ToolDefinition` (`name`, `permission`), which is what production hashes. Reading only the
    # first left a renamed tool or a RAISED permission class hashing identically, so the human's
    # grant silently covered a surface they never saw (found grounding Phase 5 E-2).
    name = getattr(declaration, "local_name", None) or getattr(declaration, "name", "")
    permission = getattr(declaration, "declared_permission", None) or getattr(
        declaration, "permission", ""
    )
    return [
        str(name),
        str(getattr(declaration, "title", "")),
        str(getattr(declaration, "description", "")),
        str(getattr(permission, "value", "")),
        json.dumps(getattr(declaration, "input_schema", None), sort_keys=True, default=str),
        json.dumps(getattr(declaration, "output_schema", None), sort_keys=True, default=str),
    ] + (
        # Review of refusal audit 6c, M1: requires_polling picks the 30 s queue tier for an
        # approved plugin, so adding it is a surface the user must see. Only when TRUE, so a
        # grant for a plugin that never asked for it is unchanged.
        ["requiresPolling"] if getattr(declaration, "requires_polling", False) else []
    )


def tool_digests(declarations: Iterable[Any]) -> dict[str, str]:
    """Each declared tool's own digest, by name: what `vam_trust_list` diffs to say WHAT changed.

    The same fields as :func:`declarations_content_hash`, so a tool listed as "changed" is exactly
    one whose change lapsed the grant. Display only (D-082): a digest never grants anything.
    """
    out: dict[str, str] = {}
    for declaration in declarations:
        fields = _declaration_fields(declaration)
        payload = json.dumps(fields, sort_keys=True).encode("utf-8")
        out[fields[0]] = hashlib.sha256(payload).hexdigest()
    return out


def legacy_grant_hash(version: str, surface: str) -> str:
    """The grant hash D-042 used, ``sha256(version, surface)``: kept ONLY to re-key old grants.

    No version (a local script) or no surface (no tools) was stored as the surface itself, so that
    stays. An owner-requested exception to D-069 (D-082); delete it once no trust file holds one.
    """
    if not surface or not version:
        return surface
    return hashlib.sha256(f"{version}\x1e{surface}".encode()).hexdigest()


@dataclass(frozen=True)
class TrustDecision:
    """The outcome of a provider trust check."""

    allowed: bool
    needs_opt_in: bool = False  # True when the user must (re-)opt-in before this plugin is usable
    category: D011Category | None = None
    reason: str = ""


class TrustStore:
    """Per-plugin opt-in, keyed ``provider_id -> the content hash it was opted in at``.

    A plugin is trusted only while its CURRENT hash equals the opted-in hash; an update that changes
    its declared tools (a different hash) is treated as un-opted-in until the user opts it in again.
    """

    def __init__(self) -> None:
        self._opted: dict[str, str] = {}
        self._flagged: dict[str, tuple[str, ...]] = {}
        #: D-082: each grant's approved tools, ``name -> digest`` (:func:`tool_digests`), so the
        #: list can say what changed when the declared surface moves on. Display only: not a grant.
        self._tools: dict[str, dict[str, str]] = {}
        #: D-082 bookkeeping not yet in the file: ``subject -> (the grant it was derived from, the
        #: grant now, the tool record)``. NOT a decision (review I1): a merge applies it only while
        #: the file still holds the grant it was derived from, so a CLI revoke or re-grant stands.
        self._reconciled: dict[str, tuple[str, str, dict[str, str]]] = {}
        #: Phase 5 E-2: what THIS process changed since its last sync with the trust file -- grants
        #: made and grants revoked -- so a merge applies exactly these over the file's state and
        #: keeps every change another process (the human's CLI) made meanwhile.
        self._granted_since_sync: dict[str, str] = {}
        self._revoked_since_sync: set[str] = set()
        #: P0-4: called after a grant or a revoke -- each can change which tools a
        #: client is shown, so the hub tells connected clients their list changed.
        self.on_change: Callable[[], None] | None = None

    def note_quarantined(self, provider_id: str, tool_names: Iterable[str]) -> None:
        """Record which of a provider's tools tripped the injection heuristic (P2-12).

        ``parse_manifest`` has always computed this and discovery used to DISCARD it, so the flag
        reached no human and gated nothing. Recording it here is what lets ``opt_in`` REQUIRE an
        explicit acknowledgement -- a warning nobody has to answer is not a control.
        """
        names = tuple(tool_names)
        if names:
            self._flagged[provider_id] = names
        else:
            self._flagged.pop(provider_id, None)

    def quarantined_tools(self, provider_id: str) -> tuple[str, ...]:
        """Flagged tool names, for the human opt-in prompt to display."""
        return self._flagged.get(provider_id, ())

    def opt_in(
        self,
        provider_id: str,
        content_hash: str,
        *,
        tools: Mapping[str, str] | None = None,
        acknowledge_quarantined: bool = False,
    ) -> None:
        """The user opts a plugin script in at one declared surface (D-082: any version of it).

        ``tools`` records what was approved (:func:`tool_digests`), for "what changed" later. A
        grant at a NEW hash without it drops the old record, which describes something else now.

        A HUMAN decision: reachable only through paths a person controls -- the CLI, or the
        `vam_trust_plugin` tool, which is marked destructive and open-world so every MCP client
        asks before it runs, and which `vam_invoke` refuses (owner ruling 2026-11-15: the client
        is the only human gate; this replaced "never an MCP tool").

        If any of the provider's tools carry an injection flag, the caller MUST pass
        ``acknowledge_quarantined=True`` (P2-12). Failing CLOSED here is the point: a prompt that
        renders a warning and proceeds regardless is indistinguishable from no warning, so the
        acknowledgement has to be a separate, deliberate act by the human.
        """
        flagged = self._flagged.get(provider_id, ())
        if flagged and not acknowledge_quarantined:
            raise TrustError(
                f"plugin {provider_id!r} has tools whose text tripped an injection flag "
                f"({', '.join(flagged)}); the human must acknowledge them to opt in"
            )
        changed = self._opted.get(provider_id) != content_hash
        self._opted[provider_id] = content_hash
        if tools is not None:
            self._tools[provider_id] = dict(tools)
        elif changed:
            self._tools.pop(provider_id, None)
        self._reconciled.pop(provider_id, None)  # the person's decision supersedes bookkeeping
        self._granted_since_sync[provider_id] = content_hash
        self._revoked_since_sync.discard(provider_id)
        if changed:  # the same version again shows the client nothing new (review M2)
            self._fire_change()

    def approved_tools(self, provider_id: str) -> dict[str, str] | None:
        """The tools the person approved for this grant (``name -> digest``); None if unrecorded."""
        tools = self._tools.get(provider_id)
        return dict(tools) if tools is not None else None

    def record_tools(self, provider_id: str, content_hash: str, tools: Mapping[str, str]) -> bool:
        """Record the tools of the grant at ``content_hash`` (a CLI grant, seen running later).

        Only while that IS the grant: a record must describe what was approved. Kept for the next
        sync as bookkeeping (:meth:`peek_reconciled`), never as a decision. True when it changed.
        """
        if self._opted.get(provider_id) != content_hash or self._tools.get(provider_id) == tools:
            return False
        self._tools[provider_id] = dict(tools)
        self._reconciled[provider_id] = (content_hash, content_hash, dict(tools))
        return True

    def rekey(self, provider_id: str, old: str, new: str, tools: Mapping[str, str]) -> bool:
        """Re-express the grant at ``old`` as ``new`` (D-082's migration); True when it did.

        Acts only when the stored grant is exactly ``old``. No injection-flag acknowledgement is
        asked: the person made this decision already, and this records it under the new rule.
        Kept for the next sync as bookkeeping derived from ``old`` (:meth:`peek_reconciled`).
        """
        if not old or not new or self._opted.get(provider_id) != old:
            return False
        self._opted[provider_id] = new
        self._tools[provider_id] = dict(tools)
        self._reconciled[provider_id] = (old, new, dict(tools))
        if new != old:
            self._fire_change()
        return True

    def peek_reconciled(self) -> dict[str, tuple[str, str, dict[str, str]]]:
        """Re-keys and tool records not yet in the file: ``subject -> (from, to, tools)``."""
        return {s: (old, new, dict(t)) for s, (old, new, t) in self._reconciled.items()}

    def clear_reconciled(self) -> None:
        """Forget them: the file now holds what each could still apply to."""
        self._reconciled = {}

    def opt_out(self, provider_id: str) -> None:
        had_grant = self._opted.pop(provider_id, None) is not None
        self._tools.pop(provider_id, None)
        self._reconciled.pop(provider_id, None)
        self._granted_since_sync.pop(provider_id, None)
        if had_grant:
            self._revoked_since_sync.add(provider_id)
        # The injection flags STAY (P3-4 sweep): dropping them here let `trust opt-out` wash a
        # flag out, so the next opt-in needed no --acknowledge-flagged -- the class D-042 fixed for
        # registrations. Every registration re-records the flags, so a stale one costs at most one
        # needless acknowledgement.
        # Review M2: every stall or withdrawal of a never-granted plugin lands here; telling every
        # client to re-list for those was noise.
        if had_grant:
            self._fire_change()

    def peek_changes(self) -> tuple[dict[str, str], set[str]]:
        """The grants and revocations made since the last file sync, WITHOUT forgetting them."""
        return dict(self._granted_since_sync), set(self._revoked_since_sync)

    def take_changes(self) -> tuple[dict[str, str], set[str]]:
        """Hand over (and forget) the grants and revocations made since the last file sync."""
        granted, self._granted_since_sync = self._granted_since_sync, {}
        revoked, self._revoked_since_sync = self._revoked_since_sync, set()
        return granted, revoked

    @property
    def has_unsynced_changes(self) -> bool:
        return bool(self._granted_since_sync or self._revoked_since_sync or self._reconciled)

    def _fire_change(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def snapshot(self) -> dict[str, Any]:
        """The store's whole state, as plain data. PURE -- no I/O, which is the point.

        This module's docstring promises "pure logic + in-memory store (the daemon persists it)",
        and `policy.py` was kept honest about the same claim by moving its loader out to
        `operator_config.py`. So persistence lives in `trust_persistence.py` and reaches the state
        through here, rather than reading private attributes or quietly turning this module into an
        I/O module.
        """
        return {
            "optedIn": dict(self._opted),
            "quarantined": {k: list(v) for k, v in self._flagged.items()},
            "approvedTools": {k: dict(v) for k, v in self._tools.items()},
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        """Replace the store's state wholesale from `snapshot`-shaped data.

        WHOLESALE, NOT MERGED, and REPLACING rather than adding: a restore that merged into an
        existing store could leave a grant behind that the persisted state had revoked. Callers get
        exactly what was saved, or an exception -- never a mixture.

        Every value is validated here because the file it came from is on disk and may have been
        edited, truncated by a crash, or replaced. A grant is an execution right, so a malformed
        entry must raise rather than be coerced into something plausible.
        """
        opted_raw = state.get("optedIn", {})
        flagged_raw = state.get("quarantined", {})
        if not isinstance(opted_raw, Mapping) or not isinstance(flagged_raw, Mapping):
            raise TrustError("trust state must map 'optedIn' and 'quarantined' to objects")

        opted: dict[str, str] = {}
        for provider, digest in opted_raw.items():
            if not isinstance(provider, str) or not isinstance(digest, str) or not digest:
                raise TrustError(f"trust state has a malformed opt-in entry for {provider!r}")
            opted[provider] = digest

        flagged: dict[str, tuple[str, ...]] = {}
        for provider, names in flagged_raw.items():
            if (
                not isinstance(provider, str)
                or isinstance(names, str)
                or not isinstance(names, Iterable)
            ):
                raise TrustError(f"trust state has a malformed quarantine entry for {provider!r}")
            tools = tuple(names)
            if not all(isinstance(n, str) for n in tools):
                raise TrustError(f"trust state has a non-string tool name for {provider!r}")
            if tools:
                flagged[provider] = tools

        # D-082: optional (a file written before it has none). Malformed fails loud like the rest;
        # a record for a subject with no grant describes nothing and is dropped.
        records_raw = state.get("approvedTools", {})
        if not isinstance(records_raw, Mapping):
            raise TrustError("trust state must map 'approvedTools' to an object")
        records: dict[str, dict[str, str]] = {}
        for provider, record in records_raw.items():
            if not isinstance(provider, str) or not isinstance(record, Mapping):
                raise TrustError(f"trust state has a malformed tool record for {provider!r}")
            if not all(isinstance(k, str) and isinstance(v, str) for k, v in record.items()):
                raise TrustError(f"trust state has a malformed tool record for {provider!r}")
            if provider in opted:
                records[provider] = dict(record)

        self._opted = opted
        self._flagged = flagged
        self._tools = records

    def is_opted_in(self, provider_id: str, content_hash: str) -> bool:
        """True only if opted in AND the current hash matches the opted-in version."""
        if not content_hash:  # an empty/absent hash is never a valid grant (review MINOR-1)
            return False
        return self._opted.get(provider_id) == content_hash


def scan_plugin_risk(source: str) -> list[str]:
    """Capabilities this third-party plugin source can reach (sorted, de-duplicated).

    DISCLOSURE, not enforcement: the result is shown to the human deciding whether to opt a plugin
    in. An empty list means "no risky pattern matched", NOT "this plugin is safe" -- a determined
    plugin can obfuscate, and the sandbox does not contain any of these anyway.
    """
    found: set[str] = set()
    for line in source.splitlines():
        if _LINE_COMMENT.match(line):
            continue  # a mention inside a comment is documentation, not a call
        for name, pattern in _RISK_PATTERNS:
            if pattern.search(line):
                found.add(name)
    return sorted(found)


def authorize_provider(
    kind: ProviderKind,
    provider_id: str,
    content_hash: str,
    store: TrustStore,
) -> TrustDecision:
    """Gate a provider: first-party trusted; a plugin needs a matching opt-in.

    ``kind`` MUST be the REGISTRY-assigned kind (``registry.provider_kind(provider_id)``), never a
    manifest-relayed or otherwise-derived one (review MAJOR-2): CORE/ADAPTER are trusted here
    UNCONDITIONALLY, so passing a plugin as CORE would fully bypass this gate. The registry forces
    PLUGIN for every wire provider, so the registry kind is the safe source.

    Refusal carries ``needs_opt_in`` so the caller can prompt the user; a plugin whose content hash
    changed since opt-in is refused (needs re-opt-in), NOT silently trusted on the old grant.
    """
    if kind in (ProviderKind.CORE, ProviderKind.ADAPTER):
        return TrustDecision(True, reason=f"{kind.value} is first-party")
    if store.is_opted_in(provider_id, content_hash):
        return TrustDecision(True, reason=f"plugin {provider_id!r} opted in for these tools")
    return TrustDecision(
        False,
        needs_opt_in=True,
        category=D011Category.PERMISSION_DENIED,
        reason=f"plugin {provider_id!r} is off by default; user opt-in required for its tools",
    )
