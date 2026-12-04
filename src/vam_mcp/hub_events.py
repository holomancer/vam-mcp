# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The ONE place a VaM->hub event is folded into hub state (registry + trust together).

Why this exists rather than calling ``registry.apply_event`` directly: a withdrawal has to update
TWO stores, and a caller that remembers only the registry leaves a trust grant alive for a provider
that no longer exists (P2-17). That is inert on its own, but it is stored fuel -- if a provider id
is ever reused or an identity bug lets one host resolve to another's id, the stale grant is what
turns a mistake into a silent authorization. Splitting the update across call sites is exactly how
one of them ends up forgotten, so the composed operation gets a name and the parts are not the
intended entry point.

ASCII-only.
"""

from __future__ import annotations

import dataclasses
import logging

from vam_mcp.registry import ProviderRegistry
from vam_mcp.transport import (
    PluginManifestRegistered,
    ProviderStalled,
    ProviderUnregistered,
    VamEvent,
)
from vam_mcp.trust import TrustStore

logger = logging.getLogger(__name__)


def apply_hub_event(
    event: VamEvent,
    registry: ProviderRegistry,
    trust: TrustStore,
) -> None:
    """Fold one wire event into the registry AND the trust store.

    A provider that STALLS loses its opt-in: the plugin froze the user's game, so re-enabling it
    must be a fresh human decision rather than something that resumes by itself on the next sweep.
    The grant purged is its SUBJECT's (its package), so no other host of that package keeps it.

    A provider that merely WITHDRAWS keeps it (Phase 5 E-2, audit 06 C2.2, reversing P2-17). A scene
    change is a withdrawal on the next sweep, so purging erased the user's opt-in on most scene
    changes. P2-17's worry was a stale grant authorizing a REUSED id; the grant now names the
    package script and binds its declared tools (D-082), so another plugin cannot inherit it so.

    A ``plugin_stall`` names only its HOST on the wire. The registry's host index resolves it, with
    ``translate_event``'s host-derived id as the fallback for an unidentified plugin. If neither
    resolves, the event is logged loudly and nothing is withdrawn -- we never guess.
    """
    if isinstance(event, ProviderStalled):
        resolved = registry.provider_for_host(event.host) or event.provider_id
        if resolved != event.provider_id:
            event = dataclasses.replace(event, provider_id=resolved)
        if not event.provider_id:
            # Unresolvable: still LOUD, never silent. A stall we cannot attribute is exactly when a
            # human most needs to know the game froze and which host did it.
            logger.error(
                "plugin_stall from host %r could not be mapped to a provider; its tools remain "
                "published and its opt-in remains granted. VaM has quarantined it in-process.",
                event.host,
            )
            return
        if not registry.has_provider(event.provider_id):
            # The host index missed AND the host-derived fallback names nothing registered: the
            # stall belongs to no provider the hub knows. Say so instead of a silent no-op opt-out.
            logger.warning(
                "plugin_stall from host %r matches no registered provider; nothing withdrawn. "
                "VaM has quarantined it in-process.",
                event.host,
            )
            return
        # Read BEFORE the registry drops the provider: the grant to purge is the SUBJECT's.
        subject = registry.subject_of(event.provider_id)
        registry.apply_event(event)
        trust.opt_out(subject)
        return
    if isinstance(event, ProviderUnregistered) and not registry.is_identified(event.provider_id):
        # Review of E-1/E-2 (I3). D-042 keeps a grant across a withdrawal because a PACKAGE
        # grant cannot be inherited through a reused id. An UNIDENTIFIED provider (no usable url:
        # SELF:/, a bare storable, a row with no url) is keyed to its SLOT, which a different plugin
        # can occupy next scene -- so P2-17's purge still applies to it.
        subject = registry.subject_of(event.provider_id)
        registry.apply_event(event)
        trust.opt_out(subject)
        return
    registry.apply_event(event)
    if isinstance(event, PluginManifestRegistered):
        # P2-12's LAST MILE. The flags were computed at parse time and dropped at the event
        # boundary, so `opt_in`'s acknowledgement requirement could never fire in production --
        # a control that cannot trigger is not a control. Recorded here, on the same path that
        # registers the provider, so the two can never disagree. Keyed like the grant: by SUBJECT.
        # The UNION over every live provider of this subject: keyed by subject, the last
        # registration used to overwrite, so a clean host registering after a flagged one
        # washed the flag out and the flagged version was granted with no acknowledgement
        # (review of the plugin approval tools, 2026-11-15).
        subject = event.subject or event.provider_id
        flagged = {
            name
            for pid in registry.provider_ids()
            if registry.subject_of(pid) == subject
            for name in registry.quarantined_of(pid)
        }
        trust.note_quarantined(subject, sorted(flagged))
    # A VamDisconnected does NOT purge grants: the link dropping says nothing about the user's
    # decision, and re-prompting on every reconnect would train them to click through the prompt --
    # which is the failure mode the opt-in exists to avoid.
