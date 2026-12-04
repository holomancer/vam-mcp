# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Plugin conflict and supersession ADVICE for `vam_core_plugin` mode add (G-037 item 3).

ADVICE, NEVER A REFUSAL. The prototype (vamctl `live-add-plugin`) blocked a role clash unless
forced; the owner ruled for vam-mcp that conflicts and supersession are reported in the reply and
the add proceeds (D-053: the user asked for this plugin; a reply that says what it will fight with
is the gate they control). Pure functions: the dispatcher reads the plugin lists and calls these.

IDENTITY IS THE CAPABILITY, NOT THE CREATOR (P-07): the plugin's entry-file name, normalised, so a
fork that keeps the class name (FloatParamRandomizerEE, RunRudolf's AlternativeFuta) is the same
capability. The tables are the prototype's (`vam-scene-builder/scripts/vamctl.py` PLUGIN_ROLES ..
PLUGIN_SCOPES; `vam-skills/vam-scene-builder/reference/plugins.md` sections 0-4) with one correction
from a later, deeper read: Deeper is SCENE/SESSION scope (`reference/plugins/deeper.md` section 2,
"Scope -- SCENE or SESSION (NOT atom)"), not atom. A wrong row costs one missed or spurious advice
line, never a refusal, which is why a table is acceptable here at all.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

#: capability -> the one role it occupies. Gaze is TWO axes (head / eyes) plus blink: two owners of
#: the same axis fight, Gaze (head) + Glance (eyes) is complementary by design (Gaze v1.5 notes).
PLUGIN_ROLES: Mapping[str, str] = {
    "embody": "possession",
    "passenger": "possession",
    "improvedpov": "possession",
    "snug": "possession",
    "tittymagic": "physics-bust",
    "bootymagic": "physics-glute",
    "macgrubergaze": "gaze-head",
    "gaze": "gaze-head",
    "easygaze": "gaze-head",
    "macgrubereyes": "gaze-blink",
    "vamtimeline.atomanimation": "animation",
    "timeline": "animation",
    "macgruberpostmagic": "postfx",
    "macgruberpostmagicexperimental": "postfx",
    "postprocessing": "postfx",
    "supershot": "capture",
    "vammoan": "audio-moan",
    "easymoan": "audio-moan",
    "deeperplugin": "penetration",
    "deeper": "penetration",
    "collidereditor": "colliders",
    "keybindings": "session-util",
    "browserassist": "session-util",
    "uiassist": "session-util",
}

#: Plugins that occupy several roles at once (a suite, or a two-role bundle).
SUITE_ROLES: Mapping[str, frozenset[str]] = {
    "bodylanguage": frozenset({"penetration", "audio-moan", "watch-detection", "touch", "pose"}),
    "realgaze": frozenset({"gaze-head", "gaze-eyes", "gaze-blink"}),
    "glance": frozenset({"gaze-eyes", "gaze-blink"}),
    "naturalis": frozenset({"physics-bust", "physics-glute"}),
}

#: capability -> the capabilities it replaces (same or another author).
PLUGIN_SUPERSEDES: Mapping[str, frozenset[str]] = {
    "embody": frozenset({"passenger", "improvedpov", "snug"}),
    "naturalis": frozenset({"tittymagic", "bootymagic"}),
}

#: Roles where two independent owners on one host genuinely fight (no config split).
EXCLUSIVE_ROLES: frozenset[str] = frozenset(
    {
        "possession",
        "physics-bust",
        "physics-glute",
        "postfx",
        "gaze-head",
        "gaze-eyes",
        "gaze-blink",
        "animation",
        "penetration",
        "audio-moan",
    }
)

#: Different roles that still fight per frame (last writer wins): advisory.
ADVISORY_PAIRS: Mapping[frozenset[str], str] = {
    frozenset({"gaze-head", "possession"}): (
        "a gaze-head plugin does not check possession, so it fights Embody/VR head control; "
        "disable the gaze while possessing"
    ),
    frozenset({"gaze-head", "animation"}): (
        "a gaze-head plugin and a Timeline clip animating the head fight every frame (jitter); "
        "use Timeline's Locked trigger or disable the gaze"
    ),
}

#: An overlap one setting resolves: (a, b) -> what to turn off so both run.
COEXIST_RESOLUTIONS: Mapping[frozenset[str], str] = {
    frozenset({"bodylanguage", "deeperplugin"}): (
        "they overlap on bulge: turn BodyLanguage's bulge off (Bulge Scale 0, or its bulge "
        "toggle) so Deeper owns bulging, and keep both"
    ),
}

#: package group -> the maintained fork to prefer (same class, another package: identity by
#: capability cannot see it).
PACKAGE_PREFERENCE: Mapping[str, str] = {
    "Stopper.AlternativeFuta": "RunRudolf.AlternativeFuta",
}

#: capability -> the scopes it is known to work at.
PLUGIN_SCOPES: Mapping[str, frozenset[str]] = {
    **{
        cap: frozenset({"atom"})
        for cap in (
            "embody",
            "naturalis",
            "tittymagic",
            "bootymagic",
            "vammoan",
            "easymoan",
            "glance",
            "macgrubergaze",
            "bodylanguage",
            "easygaze",
            "realgaze",
            "vamtimeline.atomanimation",
            "timeline",
            "collidereditor",
        )
    },
    # reference/plugins/deeper.md section 2: "mainly designed to be a SESSION plugin"; scene works.
    "deeperplugin": frozenset({"scene", "session"}),
    "deeper": frozenset({"scene", "session"}),
    **{
        cap: frozenset({"scene"})
        for cap in (
            "macgruberpostmagic",
            "macgruberpostmagicexperimental",
            "postprocessing",
            "supershot",
        )
    },
    **{cap: frozenset({"session"}) for cap in ("keybindings", "browserassist", "uiassist")},
}

#: Hosts whose plugins act on the whole scene.
_GLOBAL_HOSTS = frozenset({"scene", "session"})

_ENTRY_EXT = re.compile(r"\.(cslist|cs|dll)$", re.IGNORECASE)
_RLS = re.compile(r"\.rls$", re.IGNORECASE)
_FORK_SUFFIX = re.compile(r"(ee|extra)$")
_NOT_NAME = re.compile(r"[^a-z0-9.]")
_VERSION = re.compile(r"\.(\d+|latest|min\d+)$")

#: A fork suffix is stripped only when this much of the name remains ("Knee" is not "Kn" + EE).
MIN_FORK_BASE = 4


def _known(cap: str) -> bool:
    return cap in PLUGIN_ROLES or cap in SUITE_ROLES or cap in PLUGIN_SCOPES


def capability(url: str) -> str:
    """The plugin's capability key: its entry file, without .cs/.cslist/.dll or a '.rls' release
    suffix, lower case. An EE/Extra fork suffix is dropped only when what remains is a KNOWN
    capability and at least MIN_FORK_BASE long (review M1: 'CameraExtra' is not a fork of
    'Camera'). Trailing digits stay (HeelAdjust2)."""
    tail = url.rsplit("/", 1)[-1]
    tail = _RLS.sub("", _ENTRY_EXT.sub("", tail))
    base = _NOT_NAME.sub("", tail.lower())
    if _known(base):
        return base
    stripped = _FORK_SUFFIX.sub("", base)
    if stripped != base and len(stripped) >= MIN_FORK_BASE and _known(stripped):
        return stripped
    return base


def _atom_only(cap: str) -> bool:
    return PLUGIN_SCOPES.get(cap) == frozenset({"atom"})


def _same_plugin(cap: str, candidate_url: str, url: str) -> bool:
    """The same capability. A name the tables do not know is only an entry-file name -- many
    unrelated plugins ship 'ADD_ME.cslist' or 'Plugin.cs' (review M1) -- so it must also come from
    the same package (any version)."""
    if cap != capability(url):
        return False
    return _known(cap) or _group(candidate_url) == _group(url)


def roles(cap: str) -> frozenset[str]:
    """The roles a capability occupies: a suite's several, a single plugin's one, else none."""
    if cap in SUITE_ROLES:
        return SUITE_ROLES[cap]
    role = PLUGIN_ROLES.get(cap) or PLUGIN_ROLES.get(re.sub(r"\d+$", "", cap))
    return frozenset({role}) if role else frozenset()


def _group(url: str) -> str:
    package = url.split(":/", 1)[0] if ":/" in url else ""
    return _VERSION.sub("", package)


def _finding(kind: str, host: str, row: Mapping[str, Any] | None, message: str) -> dict[str, str]:
    return {
        "kind": kind,
        "host": host,
        "uid": str(row.get("uid", "")) if row else "",
        "url": str(row.get("url", "")) if row else "",
        "message": message,
    }


def findings(
    candidate_url: str,
    candidate_scope: str,
    candidate_host: str,
    lists: Mapping[str, Sequence[Mapping[str, Any]] | None],
) -> list[dict[str, str]]:
    """Advice for adding `candidate_url` at `candidate_host`, against the plugin lists read BEFORE
    the add (`host -> rows`, None for a list that could not be read). Hosts other than the
    candidate's are the session and scene: an atom-scoped plugin on another Person is normal."""
    cap = capability(candidate_url)
    mine = roles(cap)
    out: list[dict[str, str]] = []
    for host, rows in lists.items():
        if not rows:
            continue
        same_host = host == candidate_host
        # A scene or session plugin acts on EVERY Person, so its roles meet the candidate's
        # wherever the candidate runs (review I6: Deeper is scene/session, BodyLanguage atom).
        shares_scene = same_host or host in _GLOBAL_HOSTS or candidate_host in _GLOBAL_HOSTS
        for row in rows:
            url = str(row.get("url", ""))
            if not url:
                continue
            other = capability(url)
            theirs = roles(other)
            # The scene's host is an ATOM (CoreControl), and an atom-only plugin there animates its
            # own targets, not the Person's (re-review N1: a scene Timeline beside a Person's is
            # normal). The prototype's guard: atom-scoped capabilities meet only on one host.
            if host == "scene" and not same_host and _atom_only(cap) and _atom_only(other):
                continue
            if _same_plugin(cap, candidate_url, url):
                where = f"on {host!r}" if same_host else f"at {host} scope too"
                out.append(
                    _finding(
                        "duplicate",
                        host,
                        row,
                        f"{cap!r} is already {where} ({row.get('uid', '')}): two instances "
                        "drive the same things twice. Remove one with vam_core_remove_plugin.",
                    )
                )
                continue
            if other in PLUGIN_SUPERSEDES.get(cap, frozenset()):
                out.append(
                    _finding(
                        "supersedes",
                        host,
                        row,
                        f"{cap!r} replaces {other!r} ({row.get('uid', '')} on {host!r}); "
                        "remove the old one with vam_core_remove_plugin.",
                    )
                )
            if cap in PLUGIN_SUPERSEDES.get(other, frozenset()):
                out.append(
                    _finding(
                        "supersededBy",
                        host,
                        row,
                        f"{other!r} ({row.get('uid', '')} on {host!r}) already replaces {cap!r}; "
                        "the new one is probably not needed.",
                    )
                )
            if other == cap or not shares_scene:
                continue
            shared = sorted(mine & theirs & EXCLUSIVE_ROLES)
            if shared:
                resolution = COEXIST_RESOLUTIONS.get(frozenset({cap, other}))
                if resolution:
                    message = f"{cap!r} and {other!r}: {resolution}."
                    out.append(_finding("coexist", host, row, message))
                else:
                    out.append(
                        _finding(
                            "roleClash",
                            host,
                            row,
                            f"{cap!r} and {other!r} ({row.get('uid', '')} on {host!r}) both own "
                            f"{', '.join(shared)} and will fight; keep one.",
                        )
                    )
            for pair, why in ADVISORY_PAIRS.items():
                first, second = sorted(pair)
                if (first in mine and second in theirs) or (second in mine and first in theirs):
                    out.append(_finding("advisory", host, row, f"{cap!r} with {other!r}: {why}."))
    preferred = PACKAGE_PREFERENCE.get(_group(candidate_url))
    if preferred:
        out.append(
            _finding(
                "fork",
                candidate_host,
                None,
                f"{_group(candidate_url)} has a maintained fork, {preferred}; use it if installed.",
            )
        )
    valid = PLUGIN_SCOPES.get(cap)
    # The scene's host is the CoreControl ATOM, so it satisfies "atom" too (a scene Timeline).
    at = {candidate_scope, "atom"} if candidate_scope == "scene" else {candidate_scope}
    if valid and not (valid & at):
        out.append(
            _finding(
                "scope",
                candidate_host,
                None,
                f"{cap!r} is known to work at {'/'.join(sorted(valid))} scope, not "
                f"{candidate_scope!r}; it may not behave as intended.",
            )
        )
    return out


def hosts_to_read(target: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The plugin lists an add is checked against, as (host label, list_plugins arguments): the
    candidate's own host, then the session and the scene (each once)."""
    scope = target.get("scope")
    own = str(target.get("atom")) if scope == "atom" else str(scope)
    if own == "CoreControl":
        # The scene's host IS the CoreControl atom: one list, under the scene's label.
        own, target = "scene", {"scope": "scene"}
    out: list[tuple[str, dict[str, Any]]] = [(own, dict(target))]
    for label in ("session", "scene"):
        if label != own:
            out.append((label, {"scope": label}))
    return out


def check_status(
    lists: Mapping[str, Sequence[Mapping[str, Any]] | None], why: Mapping[str, str]
) -> str:
    """`done`, `partial: ...` or `skipped: ...` -- an unread list is SAID (P-11), because advice
    built on a list that could not be read is silence, not a clean bill."""
    if not lists:
        return "skipped: no plugin host was named to read"
    missing = [host for host, rows in lists.items() if rows is None]
    if not missing:
        return "done"
    detail = "; ".join(f"{host}: {why.get(host, 'no answer')}" for host in missing)
    if len(missing) == len(lists):
        return f"skipped: could not read any plugin list ({detail})"
    return f"partial: could not read the {', '.join(missing)} plugins ({detail})"
