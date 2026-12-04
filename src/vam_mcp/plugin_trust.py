# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Approving third-party plugins by asking the agent (pre-launch spec, section 3).

The MCP client is the only human gate (owner, 2026-11-15). A person approves a plugin by asking
their agent, and the client's prompt on ``vam_trust_plugin`` is the decision. This module is what
those two tools (and the ``trust pending`` file the CLI reads) are built on.

Two rules carry the safety, and both are about TEXT the agent sees:

- A waiting (unapproved) plugin is described by what VaM itself says it is, in a safe alphabet:
  its package (VaM's own name rules: letters, digits, ``_`` and ``-``), its script FILE name and
  class, and its version -- plus a fingerprint, how many tools it declares and how many were
  flagged, and those tools' names, titles and descriptions, so the person knows what they are
  approving (owner, 2026-11-15: approving blind is no approval). The tool text is the plugin's
  own: it reaches the agent only through the external-text scan every tool result passes
  (untrusted_text, spec 3b) -- descriptions cleaned and capped, names verbatim, flagged text
  marked. Input-schema strings that flag a tool are shown too, escaped (review M1: a person must
  see what they acknowledge). Never its output schemas (only after approval; the list says only
  that one was flagged), and never the script's folder path: VaM
  allows spaces and punctuation there, so an author could write a sentence aimed at the agent
  (review of this module, 2026-11-15).
- An approval names a FINGERPRINT from the list, which hashes the plugin's identity together with
  the hash of its declared tools. So the approval binds to exactly what the person saw: a plugin
  that changed after it was listed matches nothing and the approval is refused, and a fingerprint
  that matches more than one plugin is refused rather than guessed.

Grants themselves stay in :class:`~vam_mcp.trust.TrustStore`, bound to the declared tools and not
the version (D-082): a release with the same tools stays approved, and one that changes them is
listed again with ``changesSinceApproval`` (added, removed, changed tool names, from the tool
digests an approval records). Every call first re-reads the trust file the CLI also edits, and
every change is saved through the hub's merging file sync, so the CLI and every session agree.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from vam_mcp.bundle import command_line
from vam_mcp.manifest import flagged_schema_texts
from vam_mcp.models import ProviderKind, namespace_prefix
from vam_mcp.registry import ProviderRegistry
from vam_mcp.trust import TrustError, TrustStore, tool_digests
from vam_mcp.untrusted_text import escaped

__all__ = ["FINGERPRINT_LEN", "PluginTrust", "PluginTrustError", "fingerprint"]

#: Hex characters in a fingerprint: short enough to read, long enough never to collide by chance.
FINGERPRINT_LEN = 16
#: Cap on an identity field shown to the agent. VaM's own names are far shorter.
_IDENTITY_MAX = 64
#: Anything outside this alphabet is replaced before an identity field is shown to the agent.
_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9_.\-]")


class PluginTrustError(RuntimeError):
    """An approval or revocation was refused; the message says what to do instead."""


def fingerprint(subject: str, content_hash: str) -> str:
    """What the list shows and an approval names: identity and declared-tools hash together."""
    raw = f"{subject}\x1e{content_hash}".encode()
    return hashlib.sha256(raw).hexdigest()[:FINGERPRINT_LEN]


def _safe(text: str) -> str:
    return _UNSAFE_CHARS.sub("_", text)[:_IDENTITY_MAX]


def _identity(subject: str) -> dict[str, str]:
    """A trust subject (``Package:Custom/.../File.cs#Class``) as the list shows it: the package, and
    the script's FILE name and class, each in a safe alphabet. The folder path is dropped."""
    package, sep, rest = subject.partition(":")
    if not sep:
        package, rest = "", subject
    path, _, cls = rest.rpartition("#")
    if not path:
        path, cls = rest, ""
    filename = path.rsplit("/", 1)[-1]
    script = _safe(filename) + (f"#{_safe(cls)}" if cls else "")
    return {"package": _safe(package), "script": script}


def _version(text: str) -> str:
    return _safe(text)[:16]


def _tool_row(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    """One waiting tool as the list shows it. Flagged schema text (review M1) is shown ESCAPED,
    and the router's scan marks it like the description; an output schema's text is not shown
    before approval, only that it was flagged."""
    title, description, schema_texts, output_flagged = entry["texts"][name]
    row: dict[str, Any] = {
        "name": name,
        "title": title,
        "description": description,
        "flagged": name in entry["flagged"],
    }
    if schema_texts:
        row["flaggedSchemaText"] = [escaped(text) for text in schema_texts]
    if output_flagged:
        row["outputSchemaFlagged"] = True
    return row


def _changes(approved: dict[str, str] | None, current: dict[str, str]) -> dict[str, Any]:
    """What changed between the approved tools and these (D-082), by tool name, sorted.

    ``unrecorded`` when the grant carries no record (an old grant, or a CLI grant the hub never saw
    running): the hub then cannot say, and does not guess."""
    if approved is None:
        return {"unrecorded": True}
    return {
        "added": sorted(set(current) - set(approved)),
        "removed": sorted(set(approved) - set(current)),
        "changed": sorted(n for n in set(current) & set(approved) if current[n] != approved[n]),
    }


@dataclass
class PluginTrust:
    """Lists, approves and revokes third-party plugins for the two client-gated tools."""

    registry: ProviderRegistry
    trust: TrustStore
    #: provider id -> its declared-tools content hash ("" when it has none).
    content_hash: Callable[[str], str] | None
    #: Saves the trust state (merging with the file the CLI also edits); True when it was written.
    persist: Callable[[], bool]
    #: Re-reads the trust file if a person changed it at a terminal. Called before every list,
    #: approve and revoke, so none of them acts on a grant the CLI has just made or withdrawn.
    refresh: Callable[[], Any] = field(default=lambda: None)

    def pending_entries(self) -> list[dict[str, Any]]:
        """Every discovered plugin that is not approved, grouped by subject and hash.

        This is the full record the hub writes beside the trust file for `vam-mcp trust pending`
        (a person at a terminal may read a plugin's tool names there). It is NOT what the agent
        sees: :meth:`listing` projects it down to identity, counts, a fingerprint and each tool's
        name, title, description and flag (that text scanned on the way out by the router).

        ``flagged`` is per GROUP (one subject at one hash: one version of one script), from the
        providers in it, plus whatever the trust store still holds for the subject -- the safe
        side, since the store's flags are what an opt-in checks."""
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        flags: dict[tuple[str, str], set[str]] = {}
        for tool in self.registry.list_tools():
            if tool.kind is not ProviderKind.PLUGIN:
                continue
            pid = tool.provider_id
            subject = self.registry.subject_of(pid)
            digest = self.content_hash(pid) if self.content_hash is not None else ""
            if not digest or self.trust.is_opted_in(subject, digest):
                continue
            key = (subject, digest)
            entry = groups.setdefault(
                key,
                {
                    "subject": subject,
                    "version": self.registry.version_of(pid),
                    "hash": digest,
                    "providers": [],
                    "tools": [],
                    "texts": {},
                    "flagged": [],
                    "toolDigests": {},
                },
            )
            flags.setdefault(key, set(self.trust.quarantined_tools(subject))).update(
                self.registry.quarantined_of(pid)
            )
            if pid not in entry["providers"]:
                entry["providers"].append(pid)
            local = tool.name.removeprefix(namespace_prefix(ProviderKind.PLUGIN, pid))
            if local not in entry["tools"]:
                entry["tools"].append(local)
                # D-082: what an approval records, and what "what changed" diffs against later.
                entry["toolDigests"].update(tool_digests([replace(tool, name=local)]))
                # Review M1: the schema strings that flag it, so the acknowledgement is not blind.
                # INPUT text only: an output schema stays withheld until approval (it is named).
                entry["texts"][local] = (
                    tool.title or "",
                    tool.description or "",
                    flagged_schema_texts(tool.input_schema),
                    bool(flagged_schema_texts(tool.output_schema)),
                )
        entries = sorted(groups.values(), key=lambda e: (e["subject"], e["hash"]))
        for entry in entries:
            entry["providers"].sort()
            entry["tools"].sort()
            entry["flagged"] = sorted(flags[(entry["subject"], entry["hash"])])
        return entries

    def _approved(self) -> list[tuple[str, str]]:
        opted: dict[str, str] = self.trust.snapshot()["optedIn"]
        return sorted(opted.items())

    def _current_version(self, subject: str, digest: str) -> str | None:
        """The version of a discovered provider running this exact approved plugin, if any."""
        for pid in self.registry.provider_ids():
            if self.registry.provider_kind(pid) is not ProviderKind.PLUGIN:
                continue
            if self.registry.subject_of(pid) != subject:
                continue
            if self.content_hash is not None and self.content_hash(pid) == digest:
                return self.registry.version_of(pid)
        return None

    def listing(self) -> dict[str, Any]:
        """What ``vam_trust_list`` returns: approved and waiting plugins; a waiting plugin's tool
        text as declared (the router's external-text scan cleans and flags it on the way out)."""
        self.refresh()
        approved = []
        for subject, digest in self._approved():
            version = self._current_version(subject, digest)
            approved.append(
                {
                    **_identity(subject),
                    "version": _version(version or ""),
                    "inUse": version is not None,
                    "fingerprint": fingerprint(subject, digest),
                }
            )
        granted = self.trust.snapshot()["optedIn"]
        waiting = []
        for entry in self.pending_entries():
            row: dict[str, Any] = {
                **_identity(entry["subject"]),
                "version": _version(entry["version"]),
                "toolCount": len(entry["tools"]),
                "flaggedToolCount": len(entry["flagged"]),
                "fingerprint": fingerprint(entry["subject"], entry["hash"]),
                "tools": [_tool_row(name, entry) for name in entry["tools"]],
            }
            if entry["subject"] in granted:
                # D-082: approved before, at another declared surface: say what changed.
                row["changesSinceApproval"] = _changes(
                    self.trust.approved_tools(entry["subject"]), entry["toolDigests"]
                )
            waiting.append(row)
        return {"approved": approved, "waiting": waiting}

    def _matches(self, print_: str) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
        """The approved grants and waiting plugins this fingerprint names; refuses ambiguity."""
        approved = [(s, d) for s, d in self._approved() if fingerprint(s, d) == print_]
        waiting = [
            e for e in self.pending_entries() if fingerprint(e["subject"], e["hash"]) == print_
        ]
        if len(approved) + len(waiting) > 1:
            raise PluginTrustError(
                "that fingerprint matches more than one plugin, so it cannot say which one is "
                f"meant. Approve or revoke it at a terminal with `{command_line('trust')}`, which "
                "names the plugin in full."
            )
        return approved, waiting

    def _saved(self) -> dict[str, Any]:
        if self.persist():
            return {"saved": True}
        return {
            "saved": False,
            "savedNote": "applied in this hub but not written to the trust file (none is set, or "
            "it was busy), so it lasts until the hub restarts; repeating the call saves it.",
        }

    def approve(self, print_: str, *, acknowledge_flagged: bool = False) -> dict[str, Any]:
        """Approve the waiting plugin the list showed with this fingerprint."""
        self.refresh()
        approved, waiting = self._matches(print_)
        if approved:
            return {"approved": True, "alreadyApproved": True, **_identity(approved[0][0])}
        if not waiting:
            raise PluginTrustError(
                "no waiting plugin has that fingerprint: it may have changed or gone since it was "
                "listed. Call vam_trust_list again and approve what it shows now."
            )
        entry = waiting[0]
        earlier = self.trust.snapshot()["optedIn"].get(entry["subject"])
        try:
            # The trust store is the one gate on flags (its flags are the union over every live
            # copy of the script, so the list's count never shows fewer than it checks).
            self.trust.opt_in(
                entry["subject"],
                entry["hash"],
                tools=entry["toolDigests"],
                acknowledge_quarantined=acknowledge_flagged,
            )
        except TrustError:
            raise PluginTrustError(
                f"{len(entry['flagged']) or 'some'} of this plugin's tools have text that looks "
                "like instructions to an agent. Approve it only if the user trusts its author, by "
                "calling again with acknowledgeFlagged: true."
            ) from None
        result: dict[str, Any] = {
            "approved": True,
            **_identity(entry["subject"]),
            "toolCount": len(entry["tools"]),
            "note": "its tools appear in the tool list now; your client may need to refresh it",
        }
        if earlier is not None and earlier != entry["hash"]:
            # One approval per script: approving these tools withdraws the earlier tools' approval.
            result["replacedEarlierApproval"] = True
        return {**result, **self._saved()}

    def revoke(self, print_: str) -> dict[str, Any]:
        """Withdraw the approval the list showed with this fingerprint."""
        self.refresh()
        approved, _ = self._matches(print_)
        if not approved:
            raise PluginTrustError(
                "no approved plugin has that fingerprint, so there is nothing to revoke (it is not "
                "approved). vam_trust_list shows the approved ones."
            )
        subject = approved[0][0]
        self.trust.opt_out(subject)
        return {"revoked": True, **_identity(subject), **self._saved()}
