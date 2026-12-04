# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Self-healing scene load: verify the intended content actually rendered (P1-24).

A bridge `SuperController.Load` does **not** force VPB's coalesced package-index refresh the way a
VDS launch does, so a scene's **ENABLED** clothing/hair can register late and **silently drop** --
observed in the sibling project at 34 of 38 items, and **hair logs no "is missing" at all**. A load
that reports success is therefore not evidence the scene rendered: the only trustworthy signal is
asking VaM which items are actually active.

The flow this module owns (pure; the transport call is injected):

1. parse the scene file's intended ``geometry.clothing[]`` / ``hair[]`` per Person;
2. map **file-Persons to live-Persons BY ORDER** -- load-time uid renames (``Person#2`` -> ``Guy``)
   make name-matching wrong, and order is what survives;
3. ask the read-only ``content-status`` op which items rendered;
4. report the gaps, separating **not-installed** (report, do not retry -- retrying cannot fix a
   missing package) from **dropped** (recoverable).

Deliberately does NOT auto-recover here: recovery is a MUTATION and must flow through the gated
dispatch like any other, so this module produces the verdict and the caller decides. ASCII-only.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The geometry keys that carry per-Person content, mapped to the wire `kind`.
CONTENT_KINDS: tuple[tuple[str, str], ...] = (("clothing", "clothing"), ("hair", "hair"))


@dataclass(frozen=True)
class IntendedItem:
    """One item the scene FILE says a Person should be wearing."""

    person_index: int
    kind: str
    item_id: str


@dataclass
class VerifyReport:
    """The verdict. ``dropped`` is recoverable; ``not_installed`` is not (report, never retry)."""

    checked: int = 0
    active: list[IntendedItem] = field(default_factory=list)
    dropped: list[IntendedItem] = field(default_factory=list)
    not_installed: list[IntendedItem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when nothing DROPPED; a not-installed package is a content fact, not a failure."""
        return not self.dropped

    def summary(self) -> str:
        return (
            f"{len(self.active)}/{self.checked} rendered; {len(self.dropped)} dropped; "
            f"{len(self.not_installed)} not installed"
        )


def parse_intended(scene: Mapping[str, Any]) -> list[IntendedItem]:
    """Extract intended clothing/hair per Person, indexed BY ORDER (uids get renamed on load)."""
    out: list[IntendedItem] = []
    atoms = scene.get("atoms")
    if not isinstance(atoms, list):
        return out
    person_index = -1
    for atom in atoms:
        if not isinstance(atom, dict) or atom.get("type") != "Person":
            continue
        person_index += 1
        for storable in atom.get("storables", []) or []:
            if not isinstance(storable, dict) or storable.get("id") != "geometry":
                continue
            for key, kind in CONTENT_KINDS:
                for entry in storable.get(key, []) or []:
                    if isinstance(entry, dict) and entry.get("id"):
                        out.append(IntendedItem(person_index, kind, str(entry["id"])))
    return out


def load_scene_file(path: str | Path) -> Mapping[str, Any]:
    """Read a scene JSON; a malformed/absent file yields an empty scene rather than raising."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def map_persons(
    intended: Sequence[IntendedItem], live_person_uids: Sequence[str]
) -> list[str | None]:
    """Resolve each item's live atom uid BY ORDER; ``None`` when the scene has extra Persons."""
    return [
        live_person_uids[i.person_index] if i.person_index < len(live_person_uids) else None
        for i in intended
    ]


async def verify_content(
    intended: Sequence[IntendedItem],
    live_person_uids: Sequence[str],
    call: Callable[[str, dict[str, Any]], Awaitable[Any]],
) -> VerifyReport:
    """Ask the read-only ``content-status`` op which intended items actually rendered.

    ``call(tool, arguments)`` returns the transport's ``VamResponse``-shaped result. A transport
    failure yields an empty report rather than a false "all good" -- absence of evidence is never
    evidence the content loaded.
    """
    report = VerifyReport()
    if not intended:
        return report
    uids = map_persons(intended, live_person_uids)
    items = [
        {"atom": uid, "item": it.item_id, "kind": it.kind}
        for it, uid in zip(intended, uids, strict=True)
        if uid is not None
    ]
    keyed = [it for it, uid in zip(intended, uids, strict=True) if uid is not None]
    if not items:
        return report

    resp = await call("content-status", {"items": items})
    content = getattr(resp, "content", None)
    rows = content.get("results") if isinstance(content, dict) else None
    if not getattr(resp, "ok", False) or not isinstance(rows, list):
        return report  # no evidence -> report nothing as verified, never assume success

    report.checked = len(keyed)
    for item, row in zip(keyed, rows, strict=False):
        if not isinstance(row, dict):
            continue
        found = _truthy(row.get("found"))
        active = _truthy(row.get("active"))
        if active:
            report.active.append(item)
        elif not found:
            report.not_installed.append(item)  # no matching param at all -> package absent
        else:
            report.dropped.append(item)  # present but inactive -> the silent-drop case
    return report


def _truthy(raw: Any) -> bool:
    """SimpleJSON serializes bools as quoted strings, so never use bare ``bool()``."""
    return raw is True or (isinstance(raw, str) and raw.strip().lower() == "true")
