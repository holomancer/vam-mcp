# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-034: per-change undo of a param, transform or morph change (spec 2026-11-28-undo-design.md).

The STACK lives here, in the hub, because the hub knows whose session a change was (the lease's
Claude session id). The bridge knows the SCENE: on a write the hub flags it reports the value the
write replaced and the scene and atom epochs it was made under, and on a revert it checks the
guards this module builds, in the frame it writes (bepinex/UndoOps.cs).

Pure bookkeeping and comparison: no I/O. CoreDispatcher records into it from the published path
and reverts through its own gated dispatch.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

SET_PARAM_TOOL: Final = "vam_core_set_param"
SET_TRANSFORM_TOOL: Final = "vam_core_set_transform"
UNDO_TOOL: Final = "vam_core_undo"
#: The published tools whose changes are recorded.
UNDOABLE_TOOLS: frozenset[str] = frozenset({SET_PARAM_TOOL, SET_TRANSFORM_TOOL})
#: The arguments that make a set_transform a MOVE (without one it is a read).
MOVE_ARGS: tuple[str, ...] = ("position", "rotation", "deltaPosition", "deltaRotation")
#: An agent needs a few levels; the checkpoint is the deep net. The prototype kept 200 in a file.
MAX_ENTRIES_PER_OWNER: Final = 100
#: Sessions come and go on a long-running hub; the least recently used stack goes first.
MAX_OWNERS: Final = 64
#: Wire fields the hub keeps to itself: the published reply never carries them.
INTERNAL_REPLY_KEYS: tuple[str, ...] = ("undoSceneEpoch", "undoAtomEpoch", "undoGuarded")
#: The bridge's own judges (bepinex/UndoOps.cs): a float 1e-4 relative, a position the transform
#: held tolerance, a rotation per Euler axis.
FLOAT_REL_TOL: Final = 1e-4
POSITION_TOL_M: Final = 0.02
ROTATION_TOL_DEG: Final = 2.0
NOTHING_TO_UNDO: Final = (
    f"{UNDO_TOOL}: nothing to undo for this session. Recorded: vam_core_set_param and a "
    "vam_core_set_transform that moves. A hub restart empties the stack; a change from an earlier "
    "scene or a removed atom is dropped when an undo reaches it; mode discard drops one"
)
KEPT_NOTE: Final = (
    " The change is still on the stack: fix the cause and undo again, force: true reverts over a "
    "newer change, mode discard drops it."
)
FROZEN_NOTE: Final = (
    "physics is frozen: the controller's TARGET is back at the before-pose and the body moves "
    "there when physics resumes; check it then (vam_core_watch mode hold)"
)
#: Why a change could not be recorded: the reply carried no usable before-value and epochs (a
#: malformed reply, or one that is not an object). The change happened; it cannot be undone.
NO_BEFORE_REASON: Final = (
    "VaM's reply did not carry a usable before-value for this change, so it cannot be undone: "
    "vam_core_checkpoint is the net for it"
)


def is_move(arguments: Mapping[str, Any]) -> bool:
    """A set_transform call that moves or turns (any of MOVE_ARGS supplied)."""
    return any(key in arguments for key in MOVE_ARGS)


def records(tool: str, arguments: Mapping[str, Any]) -> bool:
    """Is this published call one whose change goes on the undo stack?"""
    if tool == SET_PARAM_TOOL:
        return True
    return tool == SET_TRANSFORM_TOOL and is_move(arguments)


def strip_internal(content: Any) -> Any:
    """The reply without the hub-only wire fields."""
    if not isinstance(content, dict):
        return content
    return {k: v for k, v in content.items() if k not in INTERNAL_REPLY_KEYS}


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class UndoEntry:
    """One recorded change: what to put back, where, and under which scene / atom epoch."""

    id: int
    owner: str
    tool: str
    #: set_param: {atom | scope, storable, param}; set_transform: {atom, controller}.
    target: dict[str, Any]
    #: set_param: the value as get_param returns it; set_transform: {position, rotation}.
    before: Any
    #: What the change LEFT (the reply's read-back): the "changed since" check compares to it.
    after: Any
    scene_epoch: str
    #: The bridge's opaque "which atom object, removed how often" (bepinex/UndoOps.cs).
    atom_epoch: str
    #: The morph uid the param reached, when it was a morph.
    morph: str | None
    #: The range before VaM widened it (U-06), when it did.
    orig_range: tuple[float, float] | None
    recorded_at: str

    def summary(self) -> dict[str, Any]:
        """The entry as list and revert replies show it (no epochs: they are opaque)."""
        out: dict[str, Any] = {
            "id": self.id,
            "tool": self.tool,
            "target": dict(self.target),
            "before": self.before,
            "after": self.after,
            "recordedAt": self.recorded_at,
        }
        if self.morph is not None:
            out["morph"] = self.morph
        if self.orig_range is not None:
            out["rangeWidened"] = True
            out["origMin"], out["origMax"] = self.orig_range
        return out


def _truthy(raw: Any) -> bool:
    return raw is True or (isinstance(raw, str) and raw.strip().lower() == "true")


def _float(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _target(tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        ("atom", "scope", "storable", "param") if tool == SET_PARAM_TOOL else ("atom", "controller")
    )
    return {k: arguments[k] for k in keys if k in arguments}


def xyz(raw: Any) -> dict[str, float] | None:
    """An {x, y, z} of finite numbers (the bridge sends them as strings), or None."""
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, float] = {}
    for axis in ("x", "y", "z"):
        value = _float(raw.get(axis))
        if value is None:
            return None
        out[axis] = value
    return out


def _pose(raw: Any) -> dict[str, dict[str, float]] | None:
    if not isinstance(raw, Mapping):
        return None
    position, rotation = xyz(raw.get("position")), xyz(raw.get("rotation"))
    if position is None or rotation is None:
        return None
    return {"position": position, "rotation": rotation}


def _after(tool: str, content: Mapping[str, Any]) -> Any:
    if tool == SET_PARAM_TOOL:
        return content.get("value")
    return {"position": xyz(content.get("achieved")), "rotation": xyz(content.get("rotation"))}


def _orig_range(content: Mapping[str, Any]) -> tuple[float, float] | None:
    if not _truthy(content.get("rangeWidened")):
        return None
    lo, hi = _float(content.get("origMin")), _float(content.get("origMax"))
    return (lo, hi) if lo is not None and hi is not None else None


def _morph(content: Mapping[str, Any]) -> str | None:
    morph = content.get("morph")
    if isinstance(morph, Mapping) and isinstance(morph.get("uid"), str) and morph["uid"]:
        return str(morph["uid"])
    return None


def _host(entry: UndoEntry) -> Any:
    """What an atom epoch belongs to: the atom, or for a scope target (no uid) its scope's host --
    a session-scope and a scene-scope entry are on different atoms (round 2 m2)."""
    atom = entry.target.get("atom")
    return atom if atom else ("scope", entry.target.get("scope"))


class UndoLedger:
    """Every session's undo stack, bounded on both axes. Not thread-safe: the hub calls it from
    its one event loop."""

    def __init__(self, now: Callable[[], datetime] = _utc_now) -> None:
        self._now = now
        self._stacks: OrderedDict[str, list[UndoEntry]] = OrderedDict()
        self._next_id = 1

    def record(
        self, owner: str, tool: str, arguments: Mapping[str, Any], content: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Record a change from its reply. Returns the published `undo` block: recorded (id,
        depth, and droppedOldest when the cap pushed one out), or not recorded and why."""
        before = content.get("before")
        if tool == SET_TRANSFORM_TOOL:
            # G-02: a pose that does not read as numbers is no pose to put back -- never 0.
            before = _pose(before)
        scene = content.get("undoSceneEpoch")
        atom_epoch = content.get("undoAtomEpoch")
        if (
            "before" not in content
            or before is None
            or not isinstance(scene, str)
            or not scene
            or not isinstance(atom_epoch, str)
            or not atom_epoch
        ):
            return {"recorded": False, "note": NO_BEFORE_REASON}
        entry = UndoEntry(
            id=self._next_id,
            owner=owner,
            tool=tool,
            target=_target(tool, arguments),
            before=before,
            after=_after(tool, content),
            scene_epoch=scene,
            atom_epoch=atom_epoch,
            morph=_morph(content) if tool == SET_PARAM_TOOL else None,
            orig_range=_orig_range(content) if tool == SET_PARAM_TOOL else None,
            recorded_at=self._now().isoformat(timespec="seconds"),
        )
        self._next_id += 1
        stack = self._stack(owner)
        stack.append(entry)
        block: dict[str, Any] = {"recorded": True, "id": entry.id, "depth": len(stack)}
        if len(stack) > MAX_ENTRIES_PER_OWNER:
            del stack[0]
            block["depth"] = len(stack)
            block["droppedOldest"] = 1
        return block

    def _stack(self, owner: str) -> list[UndoEntry]:
        stack = self._stacks.get(owner)
        if stack is None:
            stack = []
            self._stacks[owner] = stack
            while len(self._stacks) > MAX_OWNERS:
                self._stacks.popitem(last=False)
        self._stacks.move_to_end(owner)
        return stack

    def top(self, owner: str) -> UndoEntry | None:
        stack = self._stacks.get(owner)
        return stack[-1] if stack else None

    def entries(self, owner: str) -> list[UndoEntry]:
        """Newest first."""
        return list(reversed(self._stacks.get(owner, [])))

    def depth(self, owner: str) -> int:
        return len(self._stacks.get(owner, []))

    def owners(self) -> list[str]:
        """The owners with a stack, least recently used first."""
        return list(self._stacks)

    def pop(self, owner: str, entry_id: int) -> None:
        """Remove that entry (the newest, normally). An id no longer there is a no-op."""
        stack = self._stacks.get(owner)
        if stack:
            self._stacks[owner] = [e for e in stack if e.id != entry_id]

    def drop_stale(
        self, owner: str, entry: UndoEntry, stale: str, current: str | None = None
    ) -> int:
        """Drop what can never succeed again, after the bridge refused `entry` as stale.

        `current` is the bridge's epoch NOW (scene or atom, as `stale` says). "scene": every entry
        of this owner not made under the current scene (all earlier scenes at once, review m3).
        "atom": this owner's entries for that atom, in the entry's scene, not made under the
        atom's current epoch. Without `current` (a reply that did not say), only the entry's own
        epoch goes. Returns how many went; an owner with no stack is left without one."""
        stack = self._stacks.get(owner)
        if not stack:
            return 0

        def gone(e: UndoEntry) -> bool:
            if stale == "scene":
                return e.scene_epoch != current if current else e.scene_epoch == entry.scene_epoch
            if stale != "atom" or e.scene_epoch != entry.scene_epoch:
                return False
            if _host(e) != _host(entry):
                return False
            return e.atom_epoch != current if current else e.atom_epoch == entry.atom_epoch

        keep = [e for e in stack if not gone(e)]
        self._stacks[owner] = keep
        return len(stack) - len(keep)


def revert_request(entry: UndoEntry, *, force: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """The revert of `entry` as (its tool's published arguments, the hub-only wire guards).

    The guards are what the bridge checks in the frame it writes (bepinex/UndoOps.cs): the same
    scene and atom epoch always; the value / pose the change left unless `force`; the morph it
    reached; and the range to restore when VaM widened it. A transform goes back to the ABSOLUTE
    before-pose, even after a delta (U-04)."""
    guards: dict[str, Any] = {
        "undoExpectSceneEpoch": entry.scene_epoch,
        "undoExpectAtomEpoch": entry.atom_epoch,
    }
    if entry.tool == SET_PARAM_TOOL:
        if not force and entry.after is not None:
            guards["undoExpectValue"] = entry.after
        if entry.morph is not None:
            guards["undoExpectMorph"] = entry.morph
        if entry.orig_range is not None:
            guards["undoRestoreMin"], guards["undoRestoreMax"] = entry.orig_range
        return {**entry.target, "value": entry.before}, guards
    after = entry.after if isinstance(entry.after, Mapping) else {}
    if not force:
        for part, guard in (("position", "undoExpectPosition"), ("rotation", "undoExpectRotation")):
            if after.get(part) is not None:
                guards[guard] = dict(after[part])
    args = {
        **entry.target,
        "position": dict(entry.before["position"]),
        "rotation": dict(entry.before["rotation"]),
    }
    return args, guards


def _near(a: float, b: float) -> bool:
    """The bridge's NearlyEqual: 1e-4 relative, absolute below 1 (G-10: never "approximately")."""
    return abs(a - b) <= FLOAT_REL_TOL * max(1.0, abs(a), abs(b))


def _hsv(raw: Mapping[str, Any]) -> tuple[float, float, float] | None:
    h, s, v = (_float(raw.get(k)) for k in ("h", "s", "v"))
    if h is None or s is None or v is None:
        return None
    return h, s, v


def same_value(before: Any, read: Any) -> bool:
    """Is the read-back the before-value? Per kind, as the bridge judges a read-back: a colour in
    HSV (hue ignored without saturation), a vector per component, a number relatively, a bool
    case-blind, other text exactly."""
    if isinstance(before, Mapping):
        if not isinstance(read, Mapping):
            return False
        if all(k in before for k in ("h", "s", "v")):
            b, r = _hsv(before), _hsv(read)
            if b is None or r is None:
                return False
            if not (_near(b[1], r[1]) and _near(b[2], r[2])):
                return False
            return (b[1] <= 1e-4 and r[1] <= 1e-4) or _near(b[0], r[0])
        bx, rx = xyz(before), xyz(read)
        if bx is not None:
            return rx is not None and all(_near(bx[k], rx[k]) for k in "xyz")
        return dict(before) == dict(read)
    bf, rf = _float(before), _float(read)
    if bf is not None and rf is not None:
        return _near(bf, rf)
    if _is_bool_text(before):
        return str(before).strip().lower() == str(read).strip().lower()
    return str(before) == str(read)


def _is_bool_text(raw: Any) -> bool:
    return isinstance(raw, bool) or (
        isinstance(raw, str) and raw.strip().lower() in ("true", "false")
    )


def _angle_near(a: float, b: float, tol: float) -> bool:
    d = (a - b) % 360.0
    if d >= 180.0:
        d -= 360.0
    return abs(d) <= tol


def verify_revert(entry: UndoEntry, content: Mapping[str, Any]) -> tuple[str | None, str]:
    """Judge a revert's reply against the entry's before-state (G-04: never by ok). Returns
    (None, "") when it is back, else (the problem, its D-011 category)."""
    if not _truthy(content.get("undoGuarded")):
        return (
            "VaM's plugin did not confirm it checked the scene, the atom and the value before "
            "writing, so the before-value may have been written unguarded: read the target back",
            "indeterminate",
        )
    if entry.tool == SET_PARAM_TOOL:
        return _verify_param(entry, content)
    frozen = _truthy(content.get("physicsFrozen"))
    stayed = _truthy(content.get("targetStored")) if frozen else _truthy(content.get("held"))
    if not stayed:
        note = content.get("note") or "it did not hold"
        return f"the controller did not stay at the before-pose: {note}", "readback_mismatch"
    want = entry.before
    achieved, rotation = xyz(content.get("achieved")), xyz(content.get("rotation"))
    if achieved is None or rotation is None:
        return "VaM's reply did not say where the controller ended up", "readback_mismatch"
    off = math.dist([achieved[k] for k in "xyz"], [want["position"][k] for k in "xyz"])
    if off > POSITION_TOL_M:
        return (
            f"the controller ended {off:.3f} m from the before-position "
            f"(more than {POSITION_TOL_M:g} m)",
            "readback_mismatch",
        )
    if not all(_angle_near(rotation[k], want["rotation"][k], ROTATION_TOL_DEG) for k in "xyz"):
        return (
            f"the controller's rotation reads {rotation}, not the before-rotation "
            f"{want['rotation']} (within {ROTATION_TOL_DEG:g} degrees per axis)",
            "readback_mismatch",
        )
    return None, ""


def _verify_param(entry: UndoEntry, content: Mapping[str, Any]) -> tuple[str | None, str]:
    read = content.get("value")
    if not same_value(entry.before, read):
        return f"VaM read back {read!r}, not the before-value {entry.before!r}", "readback_mismatch"
    if entry.orig_range is None:
        return None, ""
    lo, hi = entry.orig_range
    got_lo, got_hi = _float(content.get("min")), _float(content.get("max"))
    if (
        _truthy(content.get("rangeRestored"))
        and got_lo is not None
        and got_hi is not None
        and _near(got_lo, lo)
        and _near(got_hi, hi)
    ):
        return None, ""
    why = content.get("rangeNote") or "VaM did not report it restored"
    return (
        f"the value is back but the range is not: it reads [{content.get('min')}, "
        f"{content.get('max')}], the range before the change was [{lo:g}, {hi:g}] ({why})",
        "readback_mismatch",
    )
