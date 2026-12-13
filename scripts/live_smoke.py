# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Live smoke suite, driven through the MCP itself (audit 2026-11-12, P05-5).

Spawns `python -m vam_mcp` with the SDK's stdio client -- exactly what an MCP client does -- so
a run exercises the proxy, the shared hub, the lease, the router and the in-VaM plugin
end to end. Stock content only (Cube and Person atoms), so it runs on any install.

The run REPLACES the open scene, and puts it back. First, before anything changes, it saves a copy
of the open scene to Saves/vam_mcp_smoke/user-copies/user-scene-<time>.json (kept: the harness
never deletes a copy). It then opens VaM's New scene, because every family is placed for it (the
Person beside the New scene's own, an empty spot to aim at, the Cube out of reach of its lights;
G-044). The scene checks run last, and the final check loads the copy back and puts the Play/Edit
mode and the freeze back. A saved scene does not carry everything: plugin runtime state (a
Timeline playhead, possession), physics and cloth state, and the scene's original file name are
lost; VaM then names the open scene after the copy. Pass --no-scene to skip every check that
saves or replaces the open scene: the run then uses the open scene as it is, so open VaM's New
scene first -- on any other scene add_person may find "the spot is not clear", and every Person
check after it then fails with it.

EVERY CHECK JUDGES ITS TOOL BY AN INDEPENDENT AFTER-STATE, and every check that changes something
reads a before-state first. "ok:true" from the action is never the evidence: a move is judged by a
fresh get_transform, an add/remove by list_atoms, a screenshot by the file on disk; a read-only
check (the meta family) has no before-state and is judged by another reader. The result is written
as SHA-stamped evidence.

Usage (VaM running with any scene open, which is saved and put back -- with --no-scene, VaM's New
scene; take the lease's turn like any other session):
    python scripts/live_smoke.py --vam-root C:/Games/VaMX [--evidence docs/evidence/live-smoke.json]
        [--no-scene]
    python scripts/live_smoke.py --list
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import csv
import glob
import hashlib
import io
import itertools
import json
import math
import os
import secrets
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

Call = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, Any]]]

SMOKE_ATOM = "SmokeCube"

#: check name -> the published tools it exercises (pre-launch spec 8: every tool has a check).
COVERS: dict[str, tuple[str, ...]] = {}
#: check -> {merged tool: the modes it drives} (see covers).
COVERS_MODES: dict[str, dict[str, tuple[str, ...]]] = {}


def covers(*tools: str, modes: dict[str, tuple[str, ...]] | None = None) -> Callable[[Any], Any]:
    """Declare the tools a check exercises; tests/test_smoke_coverage.py adds them up. For a
    merged tool (Task 10), `modes` names the modes the check drives: coverage is per mode, so
    a mode cannot lose its live check while the tool's name stays covered (review of step 6)."""

    def mark(fn: Any) -> Any:
        COVERS[fn.__name__] = tools
        if modes:
            COVERS_MODES[fn.__name__] = dict(modes)
        return fn

    return mark


#: Tools a smoke run must never drive, and why. They are exactly the client-gated tools: each
#: exists so the user's MCP client asks a person first, and the smoke harness is a client that
#: asks nobody, so calling one from here would skip the one human gate it is published behind.
#: tests/test_smoke_coverage.py pins this set and checks that no smoke check calls any of them.
NO_SMOKE: dict[str, str] = {
    "vam_core_camera_vr": (
        "its own behaviour needs a VR headset, and run while the user is in VR it would move "
        "their head with nobody asked; desktop camera moves are covered by vam_core_camera"
    ),
    "vam_lease_human": (
        "'on' blocks every peer session, and 'off' cannot tell whose human lease it ends, so it "
        "could end one the user set"
    ),
    "vam_core_browser": (
        "it reaches the internet, which a smoke run must not do unasked; refusal audit 2b's live "
        "check opens a whitelisted page in a WebBrowser atom by asking"
    ),
    "vam_trust_plugin": (
        "writes the user's persistent trust store (a revoke could undo the user's own approval), "
        "and stock content publishes no plugin tools; plan Task 2's live check approves, calls "
        "and revokes the test plugin by asking"
    ),
    "vam_core_audio_output": (
        "client-gated: it is published so a person is asked before audio output state changes, "
        "and a smoke run asks nobody"
    ),
    "vam_mcp_update": (
        "it downloads a release from GitHub and replaces the hub's version and VaM's plugin, "
        "which a smoke run must not do unasked; check, apply and rollback are tried by hand "
        "against a real release (docs/RELEASING.md)"
    ),
    "vam_core_install_package": (
        "writes into the user's AddonPackages, Custom/ and Saves/; every route (a Hub name the "
        "Hub does not serve, a local .var, a loose .zip, a Hub resource id) was run live and "
        "cleaned up by hand: docs/evidence/task15-installs-live-2026-11-18.json"
    ),
}

#: The families PENDING entries may name (one PR per family; Task 8 plan).
FAMILIES = frozenset(
    {
        "atoms",
        "params",
        "posing",
        "capture",
        "sampling",
        "scene",
        "content",
        "plugins",
        "ui",
        "misc",
        "meta",
    }
)
#: PENDING may only shrink: each family PR lowers this to the new count.
PENDING_CEILING = 0

#: Tools whose smoke checks are still to be written, by family (one PR per family; Task 8 plan).
#: scripts/release_check.py fails while this is not empty (a release gate, Task 15). Empty since
#: the misc family: every published tool has a check or a NO_SMOKE reason.
PENDING: dict[str, str] = {}


def parse_result(res: Any) -> tuple[bool, Any]:
    """A tool result as a check sees it: (isError, the first text content parsed as JSON, else the
    text). scripts/smoke_probe.py prints replies through this same function."""
    text = res.content[0].text if res.content and hasattr(res.content[0], "text") else ""
    try:
        data: Any = json.loads(text)
    except ValueError:
        data = text
    return bool(res.is_error), data


def lease_granted(err: bool, reply: Any) -> bool:
    """Did `vam_lease acquire` actually grant the lease? Anything else stops the run."""
    return (not err) and isinstance(reply, dict) and reply.get("granted") is True


#: G-046 (1): how many times the run reads an UNKNOWN lease status before giving up, and the pause
#: between reads. Each hub read already retries a held file for 1 s (D-064), so this rides out a
#: longer spell -- a scanner or backup holding the file -- not the replace race.
LEASE_STATUS_TRIES = 5
LEASE_STATUS_PAUSE_S = 1.0


def lease_status_known(status: Any) -> bool:
    """Does this `vam_lease status` view say who holds the lease? Not when it is no object, or says
    `readable: false` (G-045 / D-064): its missing holder then means UNKNOWN, never free."""
    return isinstance(status, dict) and status.get("readable") is not False


def release_after_run(status_before: Any) -> bool:
    """Should the run release the lease at the end? Not when its caller held it already.

    Every MCP client started from one Claude session shares that session's lease identity
    (claude:<pid>), so the run's `acquire` is a no-op for a caller that holds the lease, and a
    closing `release` would drop the CALLER's hold (Task 13 follow-up). An UNKNOWN status (G-046
    (1)) does not release either: the caller may hold it. `under_the_lease` never gets that far
    with one; this is the rule should anything else ask.
    """
    if not lease_status_known(status_before):
        return False
    holder = status_before.get("holder")
    me = status_before.get("you")
    held_by_me = isinstance(holder, dict) and bool(me) and holder.get("session") == me
    return not held_by_me


def _check(name: str, before: Any, action: Any, after: Any, passed: bool, observer: str) -> dict:
    return {
        "check": name,
        "before": before,
        "action": action,
        "after": after,
        "observer": observer,
        "passed": bool(passed),
    }


def _atom_uids(listing: Any) -> list[str]:
    """The uids in a list_atoms reply: `items[].id` (shape captured live, 2026-11-12). An
    unrecognised shape reads as EMPTY, which fails both atom checks rather than passing them:
    add needs the atom present after, remove needs it present before."""
    items = listing.get("items", []) if isinstance(listing, dict) else []
    return [str(a.get("id", "")) for a in items if isinstance(a, dict)]


@covers("vam_health")
async def check_health(call: Call, _ctx: dict[str, Any]) -> dict:
    err, data = await call("vam_health", {})
    connected = (not err) and isinstance(data, dict) and data.get("vam_connected") is True
    # Corroborated by a real bridge read: a health reply saying "connected" while nothing answers
    # must fail. list_atoms goes to VaM and back.
    read_err, listing = await call("vam_core_list_atoms", {})
    answered = (not read_err) and isinstance(listing, dict) and "items" in listing
    return _check(
        "health",
        None,
        "vam_health",
        {"health": data, "listAtomsAnswered": answered},
        connected and answered,
        "vam_health.vam_connected + a list_atoms round trip",
    )


@covers("vam_core_add_atom", "vam_core_list_atoms")
async def check_add_atom(call: Call, ctx: dict[str, Any]) -> dict:
    _, before = await call("vam_core_list_atoms", {"keyword": SMOKE_ATOM})
    err, action = await call(
        "vam_core_add_atom",
        {"type": "Cube", "id": SMOKE_ATOM, "position": {"x": 3.0, "y": 1.2, "z": 1.0}},
    )
    created = action.get("created", "") if isinstance(action, dict) else ""
    ctx["atom"] = created
    _, after = await call("vam_core_list_atoms", {"keyword": SMOKE_ATOM})
    passed = (not err) and bool(created) and created in _atom_uids(after)
    passed = passed and created not in _atom_uids(before)
    return _check("add_atom", before, action, after, passed, "list_atoms (fresh listing)")


@covers("vam_core_set_transform", "vam_core_get_transform")
async def check_move(call: Call, ctx: dict[str, Any]) -> dict:
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("move")
    _, before = await call("vam_core_get_transform", {"atom": atom})
    pos = before.get("position", {}) if isinstance(before, dict) else {}
    target = {
        "x": float(pos.get("x", 0)) + 0.25,
        "y": float(pos.get("y", 0)),
        "z": float(pos.get("z", 0)),
    }
    err, action = await call(
        "vam_core_set_transform", {"atom": atom, "controller": "control", "position": target}
    )
    _, after = await call("vam_core_get_transform", {"atom": atom})
    got = after.get("position", {}) if isinstance(after, dict) else {}
    drift = sum((float(got.get(k, 1e9)) - target[k]) ** 2 for k in "xyz") ** 0.5
    moved = abs(float(got.get("x", 0)) - float(pos.get("x", 0))) > 0.1
    # Corroborated through a different code path: get_transform echoing the last commanded target
    # would otherwise pass (a readback is not an effect). list_atoms reports each atom's position.
    _, listing = await call("vam_core_list_atoms", {"keyword": atom})
    listed = (
        next(
            (
                a.get("position", {})
                for a in (listing or {}).get("items", [])
                if a.get("id") == atom
            ),
            {},
        )
        if isinstance(listing, dict)
        else {}
    )
    listed_drift = sum((float(listed.get(k, 1e9)) - target[k]) ** 2 for k in "xyz") ** 0.5
    passed = (not err) and moved and drift < 0.02 and listed_drift < 0.05
    return _check(
        "move",
        before,
        action,
        {"getTransform": after, "listAtoms": listed},
        passed,
        "get_transform (fresh) + list_atoms position",
    )


def _atom_entry(listing: Any, atom: str) -> dict[str, Any]:
    items = listing.get("items", []) if isinstance(listing, dict) else []
    return next((a for a in items if isinstance(a, dict) and a.get("id") == atom), {})


def _flag(value: Any) -> bool:
    return value is True or str(value).lower() == "true"


#: A float param every atom's `control` storable has (FreeControllerV3.Init registers it).
STOCK_CONTROL_PARAM = "holdPositionSpring"


def _smoke_atom(ctx: dict[str, Any]) -> str:
    """The atom THIS run added. Empty when add_atom failed: an atom-scoped check then fails rather
    than act on a guessed name that could be one of the user's own atoms."""
    return str(ctx.get("atom") or "")


def _no_atom(name: str) -> dict:
    return _check(name, None, None, None, False, "no smoke atom (add_atom failed)")


@covers("vam_core_set_atom_state")
async def check_atom_state(call: Call, ctx: dict[str, Any]) -> dict:
    """Turn the smoke atom off and on, then hide and show it; list_atoms' `on` and `hidden` (read
    from VaM separately) must follow every step. Each step is undone in a finally, back to the
    value it had before."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("set_atom_state")
    _, before = await call("vam_core_list_atoms", {"keyword": atom})
    was = _atom_entry(before, atom)
    steps: list[tuple[str, bool, bool]] = []  # (flag, observed after set, observed after undo)
    errors: list[bool] = []
    for flag, value in (("on", False), ("hidden", True)):
        original = _flag(was.get(flag, flag == "on"))
        try:
            err, _ = await call("vam_core_set_atom_state", {"atom": atom, flag: value})
            errors.append(err)
            _, after = await call("vam_core_list_atoms", {"keyword": atom})
            observed = _flag(_atom_entry(after, atom).get(flag))
        finally:
            err2, _ = await call("vam_core_set_atom_state", {"atom": atom, flag: original})
            errors.append(err2)
        _, undone = await call("vam_core_list_atoms", {"keyword": atom})
        steps.append(
            (flag, observed == value, _flag(_atom_entry(undone, atom).get(flag)) == original)
        )
    passed = bool(was) and not any(errors) and all(ok and back for _f, ok, back in steps)
    return _check(
        "set_atom_state (off/on, hide/show)",
        before,
        [{"flag": f, "took": ok, "undone": back} for f, ok, back in steps],
        None,
        passed,
        "list_atoms on/hidden flags",
    )


@covers("vam_core_describe_atom")
async def check_describe_atom(call: Call, ctx: dict[str, Any]) -> dict:
    """List the smoke atom's float params on `control`: a known stock one must be in the listing
    and read back through get_param. A storable-level listing is a list of NAMES (strings)."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("describe_atom")
    err, action = await call(
        "vam_core_describe_atom",
        {"atom": atom, "storable": "control", "category": "float", "limit": 200},
    )
    items = action.get("items", []) if isinstance(action, dict) else []
    names = [str(i) for i in items if isinstance(i, str)]
    listed = STOCK_CONTROL_PARAM in names
    read_err, read = await call(
        "vam_core_get_param", {"atom": atom, "storable": "control", "param": STOCK_CONTROL_PARAM}
    )
    passed = (not err) and listed and not read_err
    return _check(
        "describe_atom",
        None,
        action,
        read,
        passed,
        f"{STOCK_CONTROL_PARAM} listed, and readable via get_param",
    )


@covers("vam_core_get_state")
async def check_get_state(call: Call, ctx: dict[str, Any]) -> dict:
    """get_state must report a selection the check itself makes (vam_core_command select), and
    report it gone after clear_selection. Both fields must be present; the selection is cleared
    in a finally."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("get_state")
    _, before = await call("vam_core_get_state", {})
    try:
        await call("vam_core_command", {"command": "select", "atom": atom})
        err, during = await call("vam_core_get_state", {})
    finally:
        await call("vam_core_command", {"command": "clear_selection"})
    _, after = await call("vam_core_get_state", {})

    def selected(state: Any) -> str:
        sel = state.get("selection", {}) if isinstance(state, dict) else {}
        return str(sel.get("atom", "")) if isinstance(sel, dict) else ""

    present = isinstance(during, dict) and "ready" in during and "loading" in during
    passed = (
        (not err)
        and present
        and _flag(during.get("ready"))
        and not _flag(during.get("loading"))
        and selected(during) == atom
        and selected(after) != atom
    )
    return _check(
        "get_state",
        before,
        {"select": atom, "state": during},
        after,
        passed,
        "the selection the check made, then cleared",
    )


#: The smoke Cube's `scale` storable and float param (grounded live, 2026-11-16).
SCALE = {"storable": "scale", "param": "scale"}


def _result(reply: Any) -> str:
    """A get_param reply as a string. The smoke harness reads the tool result's TEXT, which is the
    bare value (live, 2026-11-16: `1.5`; still so in the dispatch fixture); some MCP clients show
    the same result wrapped as {"result": value}, so both are read. NOT for a set_param reply:
    that is an object since G-034 (read it with `_set_value`)."""
    if isinstance(reply, dict):
        return str(reply.get("result", ""))
    if reply is None:
        return ""
    if isinstance(reply, bool):
        return "true" if reply else "false"
    return str(reply)


def _set_value(reply: Any) -> str | None:
    """The value a set_param reply read back, as a string; None when the reply carries none.

    G-044: since G-034 (#288, vam_core_undo) every set_param the router serves records an undo
    entry, so its reply is always an OBJECT: `value` (VaM's read-back), `before` and the `undo`
    block (tests/fixtures/dispatch/vam_core_set_param.json; live 2026-11-28:
    `{"value": "1.75", "before": "1", "undo": {...}}`). A bridge reply that is a bare value
    is wrapped by the hub as `{"value": ...}` too. Anything else -- a bare value, an object
    without `value` -- is not a set_param reply, and reads as None so the judge fails rather
    than compare ""."""
    if not isinstance(reply, dict) or reply.get("value") is None:
        return None
    value = reply["value"]
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _same(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-4
    except (TypeError, ValueError):
        return False


async def _stored(call: Call, atom: str, storable: str, param: str) -> str | None:
    """A param as storable_json reads it (a different bridge path from get_param); None when the
    read fails, so a check never acts on a before-state it could not see."""
    err, doc = await call(
        "vam_core_storable_json", {"mode": "get", "atom": atom, "storable": storable}
    )
    body = doc.get("json", {}) if isinstance(doc, dict) else {}
    if err or not isinstance(body, dict) or param not in body:
        return None
    return str(body[param])


async def _stored_scale(call: Call, atom: str) -> str | None:
    return await _stored(call, atom, "scale", "scale")


def _unreadable(name: str) -> dict:
    return _check(name, None, None, None, False, "the before-state could not be read; nothing done")


@covers("vam_core_set_param", "vam_core_get_param")
async def check_set_param(call: Call, ctx: dict[str, Any]) -> dict:
    """Set the smoke Cube's scale; storable_json must see the new value and get_param must agree
    with it. Put back in a finally."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("set_param")
    before = await _stored_scale(call, atom)
    if before is None:
        return _unreadable("set_param")
    target = f"{float(before) + 0.5:g}"
    try:
        err, action = await call(
            "vam_core_set_param", {"atom": atom, **SCALE, "value": float(target)}
        )
        stored = await _stored_scale(call, atom)
        read_err, read = await call("vam_core_get_param", {"atom": atom, **SCALE})
    finally:
        await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(before)})
    after = await _stored_scale(call, atom)
    passed = (
        not err
        and not read_err
        and _same(stored, target)
        and _same(_result(read), stored)
        and _same(after, before)
    )
    return _check(
        "set_param + get_param",
        before,
        action,
        {"stored": stored, "getParam": read, "putBack": after},
        passed,
        "storable_json get (and get_param agreeing with it)",
    )


async def _undo_ids(call: Call) -> list[int] | None:
    """This session's undo entry ids, newest first (vam_core_undo mode list), or None when
    unreadable."""
    err, listed = await call("vam_core_undo", {"mode": "list"})
    entries = listed.get("entries") if isinstance(listed, dict) and not err else None
    if not isinstance(entries, list):
        return None
    ids = [e.get("id") for e in entries if isinstance(e, dict)]
    return ids if all(isinstance(i, int) for i in ids) else None


@covers("vam_core_undo")
async def check_undo(call: Call, ctx: dict[str, Any]) -> dict:
    """G-034: change the smoke Cube's scale, then undo it. storable_json must see the change and
    then the old value back, and the reply must name the change it reverted. Whatever happened, the
    finally puts the scale back and discards the entries this check added (a failed undo keeps its
    entry, and the put-back adds one), recognised by id: at the stack's cap the depth never rises,
    so a depth would not show them (review round 2)."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("undo")
    before = await _stored_scale(call, atom)
    if before is None:
        return _unreadable("undo")
    target = f"{float(before) + 0.5:g}"
    errors: dict[str, bool] = {}
    undone: Any = None
    changed = after = None
    start_ids = await _undo_ids(call)
    try:
        errors["set"], _ = await call(
            "vam_core_set_param", {"atom": atom, **SCALE, "value": float(target)}
        )
        changed = await _stored_scale(call, atom)
        errors["undo"], undone = await call("vam_core_undo", {})
        after = await _stored_scale(call, atom)
    finally:
        if not _same(await _stored_scale(call, atom), before):
            await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(before)})
        # Bounded: the set and the put-back add at most two entries this check owns, and they are
        # the newest; discard stops at the first entry that was there before.
        for _ in range(2):
            ids = await _undo_ids(call)
            if start_ids is None or not ids or ids[0] in start_ids:
                break
            await call("vam_core_undo", {"mode": "discard"})
    put_back = await _stored_scale(call, atom)
    end_ids = await _undo_ids(call)
    reverted = undone.get("reverted") if isinstance(undone, dict) else None
    passed = (
        not any(errors.values())
        and _same(changed, target)
        and _same(after, before)
        and isinstance(reverted, dict)
        and _same(reverted.get("before"), before)
        and _same(put_back, before)
        and start_ids is not None
        and end_ids is not None
        and not set(end_ids) - set(start_ids)
    )
    return _check(
        "undo (set_param, then revert)",
        before,
        {"undo": undone, "errors": errors, "stackIds": start_ids},
        {"changed": changed, "afterUndo": after, "putBack": put_back, "stackIds": end_ids},
        passed,
        "storable_json get of the scale before, after the set and after the undo",
    )


#: G-032: the lease session the CLI check's SECOND write claims, so it meets the lease as a peer
#: session would (a script run by hand, or another Claude session) while this run holds it.
CLI_PEER_SESSION = "smoke-cli-peer"


async def run_vam_mcp_cli(argv: list[str], env: dict[str, str]) -> tuple[int, Any, str]:
    """Run `python -m vam_mcp <argv>` as a script would, with `env` over this process's
    environment; (exit code, stdout parsed as JSON else its text, the tail of stderr -- the
    reason, kept in the evidence)."""

    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - our own module, fixed argv
            [sys.executable, "-m", "vam_mcp", *argv],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, **env},
            check=False,
        )

    done = await asyncio.to_thread(run)
    try:
        out: Any = json.loads(done.stdout)
    except ValueError:
        out = done.stdout.strip()
    return done.returncode, out, (done.stderr or "").strip()[-300:]


@covers("vam_core_get_param")
async def check_cli_call(call: Call, ctx: dict[str, Any]) -> dict:
    """G-032: `vam-mcp call`, the route a SCRIPT takes, reaches the same hub with the same lease.
    Three legs:
    - a CLI write as THIS run's lease session (`VAM_LEASE_SESSION`), judged by storable_json and
      get_param reading the new scale over MCP, not by the CLI's reply;
    - the same write as a PEER session: exit 1, `lease_held`, retriable, AND the scale read back
      unchanged over MCP;
    - a client-gated tool (`vam_core_audio_output {}`): refused by the CLI, `permission_denied`.
      This leg is judged by the refusal itself: a refused call changes nothing, so there is no
      after-state to read. A regression that forwarded it would come back `bad_request` (the
      empty arguments), which fails the leg and changes nothing either.
    The scale is put back in a finally."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("cli call")
    _, status = await call("vam_lease", {"mode": "status"})
    you = status.get("you") if isinstance(status, dict) else None
    before = await _stored_scale(call, atom)
    if before is None or not you:
        return _unreadable("cli call")
    run = ctx.get("run_cli") or run_vam_mcp_cli
    target, peer_target = f"{float(before) + 0.25:g}", f"{float(before) + 0.75:g}"

    def set_scale(value: str) -> list[str]:
        return [
            "call",
            "vam_core_set_param",
            json.dumps({"atom": atom, **SCALE, "value": float(value)}),
        ]

    try:
        code, out, err = await run(set_scale(target), {"VAM_LEASE_SESSION": you})
        stored = await _stored_scale(call, atom)
        read_err, read = await call("vam_core_get_param", {"atom": atom, **SCALE})
        peer_code, peer, peer_err = await run(
            set_scale(peer_target), {"VAM_LEASE_SESSION": CLI_PEER_SESSION}
        )
        after_peer = await _stored_scale(call, atom)
        gated_code, gated, gated_err = await run(
            ["call", "vam_core_audio_output", "{}"], {"VAM_LEASE_SESSION": you}
        )
    finally:
        await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(before)})
    put_back = await _stored_scale(call, atom)
    peer_doc = peer if isinstance(peer, dict) else {}
    gated_doc = gated if isinstance(gated, dict) else {}
    passed = (
        code == 0
        and _same(stored, target)
        and not read_err
        and _same(_result(read), target)
        and peer_code == 1
        and peer_doc.get("category") == "lease_held"
        and peer_doc.get("retriable") is True
        and _same(after_peer, target)
        and gated_code == 1
        and gated_doc.get("category") == "permission_denied"
        and _same(put_back, before)
    )
    return _check(
        "vam-mcp call (CLI)",
        before,
        {
            "write": [code, out, err],
            "peer": [peer_code, peer, peer_err],
            "gated": [gated_code, gated, gated_err],
        },
        {"stored": stored, "getParam": read, "afterPeer": after_peer, "putBack": put_back},
        passed,
        "storable_json + get_param over MCP for the writes; the refusal itself for the gated leg",
    )


@covers("vam_core_storable_json")
async def check_storable_json(call: Call, ctx: dict[str, Any]) -> dict:
    """Restore the scale key through storable_json; get_param must then read it. Put back."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("storable_json")
    before = await _stored_scale(call, atom)
    if before is None:
        return _unreadable("storable_json")
    target = f"{float(before) + 0.25:g}"
    try:
        err, action = await call(
            "vam_core_storable_json",
            {"mode": "restore", "atom": atom, "storable": "scale", "json": {"scale": target}},
        )
        _, read = await call("vam_core_get_param", {"atom": atom, **SCALE})
        stored = await _stored_scale(call, atom)
    finally:
        await call(
            "vam_core_storable_json",
            {"mode": "restore", "atom": atom, "storable": "scale", "json": {"scale": before}},
        )
    after = await _stored_scale(call, atom)
    complete = isinstance(action, dict) and _flag(action.get("complete"))
    passed = (
        not err
        and complete
        and _same(_result(read), target)
        and _same(stored, target)
        and _same(after, before)
    )
    return _check(
        "storable_json (restore, get)",
        before,
        action,
        {"getParam": read, "stored": stored, "putBack": after},
        passed,
        "get_param of the restored key",
    )


@covers("vam_core_invoke_action")
async def check_invoke_action(call: Call, ctx: dict[str, Any]) -> dict:
    """VaM's own SaveToStore1 / RestoreAllFromStore1 on the scale storable: save a value, change it,
    restore it; storable_json must show the change took and then the saved value back. Put back in
    a finally."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("invoke_action")
    before = await _stored_scale(call, atom)
    if before is None:
        return _unreadable("invoke_action")
    saved = f"{float(before) + 0.25:g}"
    changed = f"{float(before) + 0.5:g}"
    errors: list[bool] = []
    try:
        err, _ = await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(saved)})
        errors.append(err)
        err, _ = await call(
            "vam_core_invoke_action", {"atom": atom, "storable": "scale", "action": "SaveToStore1"}
        )
        errors.append(err)
        err, _ = await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(changed)})
        errors.append(err)
        # The state the restore is tested FROM: without it, a restore that did nothing after a
        # change that did not take would read back the saved value and pass.
        pre_restore = await _stored_scale(call, atom)
        err, action = await call(
            "vam_core_invoke_action",
            {"atom": atom, "storable": "scale", "action": "RestoreAllFromStore1"},
        )
        errors.append(err)
        restored = await _stored_scale(call, atom)
    finally:
        await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(before)})
    after = await _stored_scale(call, atom)
    passed = (
        not any(errors)
        and _same(pre_restore, changed)
        and _same(restored, saved)
        and _same(after, before)
    )
    return _check(
        "invoke_action (SaveToStore1, RestoreAllFromStore1)",
        before,
        action,
        {"preRestore": pre_restore, "restored": restored, "putBack": after},
        passed,
        "storable_json get: the change took, then the saved value came back",
    )


@covers("vam_core_batch_read")
async def check_batch_read(call: Call, ctx: dict[str, Any]) -> dict:
    """Two reads in one batch must equal the same two reads made one at a time, and the control
    read must match storable_json's view of it (so get_param itself is cross-checked)."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("batch_read")
    reads = [
        {"atom": atom, **SCALE},
        {"atom": atom, "storable": "control", "param": STOCK_CONTROL_PARAM},
    ]
    singles = [_result((await call("vam_core_get_param", r))[1]) for r in reads]
    err, batch = await call(
        "vam_core_batch_read",
        {"ops": [{"tool": "vam_core_get_param", "arguments": r} for r in reads]},
    )
    results = batch.get("results", []) if isinstance(batch, dict) else []
    batched = [str(r.get("content", "")) for r in results if isinstance(r, dict)]
    control = await _stored(call, atom, "control", STOCK_CONTROL_PARAM)
    passed = (
        not err
        and len(batched) == len(singles)
        and all(r.get("ok") is True for r in results)
        and all(_same(a, b) for a, b in zip(batched, singles, strict=False))
        and _same(singles[1], control)
    )
    return _check(
        "batch_read",
        singles,
        batch,
        {"batched": batched, "controlStored": control},
        passed,
        "the same reads one at a time, and storable_json for the control read",
    )


# --- meta family: each meta tool judged by something outside the hub's reply ---------------------
#
# HOW INDEPENDENT EACH OBSERVER IS (review M-4): the protocol's tools/list, tasklist and
# storable_json are separate readers. The lease FILE is the same file the hub's lease and process
# status read, so comparing with it shows the hub reported the file faithfully, nothing more. The
# trust file is resolved in THIS process's environment; a shared hub started by another session with
# a different VAM_MCP_TRUST_FILE would read another file (review M-3).

#: Tools whose list_tools schema is compared with the protocol's tools/list.
SCHEMA_PROBES = ("vam_core_get_state", "vam_core_set_param")
#: A name no tool has: list_tools and invoke must both refuse it as NOT FOUND.
UNKNOWN_TOOL = "vam_core_no_such_tool_smoke"
#: The refusals seen live for an unknown name (fixture live-shapes-meta-2026-11-16.json). Any other
#: error (lease_held, not_connected, a schema error) is not the refusal being tested (review M-6).
LIST_TOOLS_NOT_FOUND = "no published tool named"
INVOKE_NOT_FOUND = "[not_found;"
#: Published-name prefix per provider kind (models.namespace_prefix, D-009).
_KIND_PREFIX = {"adapter": "vam_adapter_{}_", "plugin": "vam_plugin_{}_"}
#: How many times the capabilities check re-reads when the catalogue changed under it.
_LISTING_TRIES = 3
#: Length of a trust fingerprint (plugin_trust.FINGERPRINT_LEN), recomputed here, not imported.
_FINGERPRINT_LEN = 16


def _read_json(path: Path) -> Any:
    """A JSON file's content; None when it is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _lease_file(ctx: dict[str, Any]) -> Path:
    """The lease file the hub uses: VAM_MCP_LEASE_FILE when set, else under the VaM root (as
    doctor.py resolves it). `_live` passes it as ctx["lease_path"]."""
    if ctx.get("lease_path"):
        return Path(ctx["lease_path"])
    return Path(ctx["vam_root"]) / "claude_coord" / "vam_lease.json"


def _same_path(a: str, b: Path) -> bool:
    try:
        return Path(a).resolve() == b.resolve()
    except OSError:
        return False


@covers("vam_lease")
async def check_lease(call: Call, ctx: dict[str, Any]) -> dict:
    """The run holds the lease, so status must name this session as holder, and the lease FILE must
    say the same holder and generation (the hub reads that file too: see the note above)."""
    err, status = await call("vam_lease", {"mode": "status"})
    observed = _lease_file(ctx)
    on_disk = _read_json(observed)
    reply = status if isinstance(status, dict) else {}
    you = reply.get("you")
    holder = (reply.get("holder") or {}).get("session")
    disk = on_disk if isinstance(on_disk, dict) else {}
    disk_holder = (disk.get("holder") or {}).get("session")
    same_file = bool(reply.get("path")) and _same_path(str(reply.get("path")), observed)
    passed = (
        not err
        and bool(you)
        and holder == you
        and disk_holder == you
        and disk.get("generation") == reply.get("generation")
        and same_file
    )
    return _check(
        "lease (status)",
        None,
        status,
        {"file": str(observed), "holder": disk_holder, "generation": disk.get("generation")},
        passed,
        "the lease file on disk (the file the hub reads)",
    )


async def _listing(ctx: dict[str, Any]) -> dict[str, Any] | None:
    """The protocol's tools/list NOW (name -> input schema); None when the run has no lister."""
    lister = ctx.get("list_tools")
    if lister is None:
        return None
    listed = await lister()
    return listed if isinstance(listed, dict) else None


def _extension_names(listed: dict[str, Any]) -> set[str]:
    return {n for n in listed if n.startswith(("vam_adapter_", "vam_plugin_"))}


@covers("vam_list_capabilities")
async def check_list_capabilities(call: Call, ctx: dict[str, Any]) -> dict:
    """Each provider's tool_count must match the tools the PROTOCOL lists under its prefix (a plugin
    a person has not approved publishes none, so 0 is consistent for one), and every adapter or
    plugin tool the protocol lists must belong to a listed provider.

    The listing is read just before AND just after the capabilities: the VPB adapter registers once
    per VaM connection (after a few pings) and a plugin can connect mid-run, so the two may differ;
    then it reads again, up to _LISTING_TRIES times (review I-2)."""
    for _ in range(_LISTING_TRIES):
        first = await _listing(ctx)
        err, caps = await call("vam_list_capabilities", {})
        listed = await _listing(ctx)
        if first is None or listed is None:
            return _check(
                "list_capabilities", None, caps, None, False, "no protocol listing to compare"
            )
        if _extension_names(first) == _extension_names(listed):
            break
    else:
        return _check(
            "list_capabilities",
            None,
            caps,
            {"catalogueKeptChanging": True},
            False,
            f"the protocol listing changed in each of {_LISTING_TRIES} reads",
        )
    rows = caps if isinstance(caps, list) else []
    counts: dict[str, Any] = {}
    claimed: set[str] = set()
    consistent = not err and isinstance(caps, list)
    for row in rows:
        kind = str(row.get("kind", "")) if isinstance(row, dict) else ""
        template = _KIND_PREFIX.get(kind)
        if template is None:
            consistent = False
            continue
        prefix = template.format(row.get("provider_id", ""))
        names = {n for n in listed if n.startswith(prefix)}
        claimed |= names
        counts[prefix] = {"claimed": row.get("tool_count"), "published": len(names)}
        allowed = {row.get("tool_count")} | ({0} if kind == "plugin" else set())
        consistent = consistent and len(names) in allowed
    stray = sorted(n for n in _extension_names(listed) if n not in claimed)
    return _check(
        "list_capabilities",
        None,
        caps,
        {
            "perProvider": counts,
            "unclaimed": stray,
            # Nothing to compare (no adapter, no plugin): a pass here proves little (review M-1).
            "vacuous": not rows and not _extension_names(listed),
        },
        consistent and not stray,
        "the protocol's tools/list, by provider prefix",
    )


@covers("vam_list_tools")
async def check_list_tools(call: Call, ctx: dict[str, Any]) -> dict:
    """list_tools{name} must return exactly that one tool with the input schema the protocol's
    tools/list carries, and must refuse a name no tool has as not found."""
    replies: dict[str, Any] = {}
    matched: dict[str, bool] = {}
    for name in SCHEMA_PROBES:
        err, reply = await call("vam_list_tools", {"name": name})
        replies[name] = reply
        matched[name] = not err
    unknown_err, unknown = await call("vam_list_tools", {"name": UNKNOWN_TOOL})
    replies[UNKNOWN_TOOL] = unknown
    listed = await _listing(ctx)
    protocol = {n: listed.get(n) for n in SCHEMA_PROBES} if listed is not None else None
    for name in SCHEMA_PROBES:
        reply = replies[name]
        entry = reply[0] if isinstance(reply, list) and len(reply) == 1 else None
        matched[name] = (
            matched[name]
            and isinstance(entry, dict)
            and entry.get("name") == name
            and protocol is not None
            and protocol.get(name) is not None
            and entry.get("input_schema") == protocol[name]
        )
    refused = unknown_err and LIST_TOOLS_NOT_FOUND in str(unknown)
    return _check(
        "list_tools (by name)",
        None,
        replies,
        {"protocolSchemas": protocol, "matched": matched, "unknownRefused": refused},
        all(matched.values()) and refused,
        "the protocol's tools/list input schemas",
    )


@covers("vam_invoke")
async def check_invoke(call: Call, ctx: dict[str, Any]) -> dict:
    """A set_param made THROUGH vam_invoke must land (storable_json sees it) and its reply must be
    set_param's own, naming the value set (G-044: an object, read with `_set_value`); invoking a
    name no tool has must be refused as not found. Put back in a finally."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("invoke")
    before = await _stored_scale(call, atom)
    if before is None:
        return _unreadable("invoke")
    target = f"{float(before) + 0.75:g}"
    try:
        err, action = await call(
            "vam_invoke",
            {
                "name": "vam_core_set_param",
                "arguments": {"atom": atom, **SCALE, "value": float(target)},
            },
        )
        stored = await _stored_scale(call, atom)
    finally:
        await call("vam_core_set_param", {"atom": atom, **SCALE, "value": float(before)})
    after = await _stored_scale(call, atom)
    unknown_err, unknown = await call("vam_invoke", {"name": UNKNOWN_TOOL, "arguments": {}})
    refused = unknown_err and str(unknown).startswith(INVOKE_NOT_FOUND)
    passed = (
        not err
        and _same(_set_value(action), target)
        and _same(stored, target)
        and _same(after, before)
        and refused
    )
    return _check(
        "invoke (a set_param by name)",
        before,
        action,
        {"stored": stored, "putBack": after, "unknownRefused": refused, "unknown": unknown},
        passed,
        "storable_json get",
    )


def _fingerprint(subject: str, digest: str) -> str:
    """The trust fingerprint, recomputed here rather than imported from the code under test
    (review M-5): sha256 of subject, a record separator, and the content hash; first 16 hex."""
    raw = f"{subject}\x1e{digest}".encode()
    return hashlib.sha256(raw).hexdigest()[:_FINGERPRINT_LEN]


@covers("vam_trust_list")
async def check_trust_list(call: Call, ctx: dict[str, Any]) -> dict:
    """The approved list must be exactly the trust FILE's approvals (no file: none approved). The
    file is the one THIS process resolves; see the note above the meta family."""
    err, reply = await call("vam_trust_list", {})
    path = ctx.get("trust_path")
    if not path:
        return _check("trust_list", None, reply, None, False, "no trust file path to compare")
    target = Path(path)
    doc = _read_json(target) if target.exists() else {"optedIn": {}}
    opted = doc.get("optedIn") if isinstance(doc, dict) else None
    approved = reply.get("approved") if isinstance(reply, dict) else None
    if not isinstance(opted, dict) or not isinstance(approved, list):
        return _check("trust_list", None, reply, {"file": str(target)}, False, "unreadable")
    expected = sorted(_fingerprint(str(s), str(d)) for s, d in opted.items())
    got = sorted(str(a.get("fingerprint", "")) for a in approved if isinstance(a, dict))
    return _check(
        "trust_list",
        None,
        reply,
        # Nothing approved and nothing listed: a pass here proves little (review M-1).
        {"file": str(target), "fileFingerprints": expected, "vacuous": not expected and not got},
        not err and got == expected,
        "the trust file on disk (resolved in the smoke process's environment)",
    )


#: App scope (D-087): the sample BepInEx plugin, and how the trust list names it.
APP_SAMPLE_DLL = Path("BepInEx") / "plugins" / "AppToolsSample.dll"
APP_SAMPLE_LABEL = "tools on BepInEx plugin App Tools Sample "
APP_SAMPLE_GUID = "(holomancer.vammcp.apptoolssample)'s storable"


@covers("vam_trust_list")
async def check_app_tools(call: Call, ctx: dict[str, Any]) -> dict:
    """With the sample BepInEx plugin installed, vam_trust_list must list it (waiting or approved)
    by its BepInEx identity, waiting with exactly its echo and bump tools. Without it installed,
    nothing may be listed under its name (a vacuous pass, said so). Approving is the user's, so
    this never calls the tools."""
    installed = (Path(str(ctx.get("vam_root") or "")) / APP_SAMPLE_DLL).exists()
    err, reply = await call("vam_trust_list", {})

    def ours(row: Any) -> bool:
        label = str(row.get("label", "")) if isinstance(row, dict) else ""
        return label.startswith(APP_SAMPLE_LABEL) and label.endswith(APP_SAMPLE_GUID)

    approved = reply.get("approved") if isinstance(reply, dict) else None
    waiting = reply.get("waiting") if isinstance(reply, dict) else None
    rows = [r for r in [*(approved or []), *(waiting or [])] if ours(r)]
    tools_ok = all(
        sorted(str(t.get("name")) for t in r.get("tools", [])) == ["bump", "echo"]
        for r in rows
        if r in (waiting or [])
    )
    return _check(
        "app_tools",
        {"installed": installed},
        reply,
        {"vacuous": not installed, "rows": rows},
        not err and (len(rows) == 1 and tools_ok if installed else not rows),
        "vam_trust_list's label, from the plugin's BepInPlugin attribute",
    )


def _parse_tasklist(text: str) -> set[int]:
    """VaM.exe pids from `tasklist /FO CSV /NH` output; other images and INFO lines are ignored."""
    pids: set[int] = set()
    for row in csv.reader(io.StringIO(text)):
        if len(row) >= 2 and row[0].strip().lower() == "vam.exe" and row[1].strip().isdigit():
            pids.add(int(row[1]))
    return pids


def _os_vam_pids() -> set[int] | None:
    """Running VaM.exe pids from tasklist (vam_process uses the Toolhelp snapshot instead); None
    when tasklist cannot run or its output cannot be read, so the check fails rather than guessing.
    tasklist writes the OEM code page (review M-7)."""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq VaM.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            encoding="oem",
            errors="replace",
            check=True,
            timeout=30,
        ).stdout
    except (OSError, LookupError, subprocess.SubprocessError):
        return None
    return _parse_tasklist(out) if isinstance(out, str) else None


#: G-031: Acid Bubbles' Timeline, a long-standing free plugin with many reviews and updates.
HUB_PROBE_RESOURCE = "94"
HUB_PROBE_PACKAGE = "AcidBubbles.Timeline"
#: An id the Hub has no resource for (measured 2026-12-03: API status error, page 404).
HUB_NO_RESOURCE = "99999999"
#: Entries per Hub page (measured 2026-12-03): what the page counts are checked against.
HUB_REVIEWS_PER_PAGE = 20
HUB_UPDATES_PER_PAGE = 10


def _hub_api_detail(resource: str) -> dict[str, Any] | None:
    """The Hub API's own getResourceDetail, read here and parsed here: the observer the tool's
    PAGE reading (reviews and updates) is judged against. None when it cannot be read."""
    from vam_mcp.hub_install import HUB_API, consent_read_opener

    try:
        got = consent_read_opener()(
            f"{HUB_API}?source=VaM&action=getResourceDetail&resource_id={resource}"
        )
        body = json.loads(got.body.decode("utf-8"))
    except (OSError, ValueError, RuntimeError):
        return None
    return body if isinstance(body, dict) else None


@covers("vam_hub_resources")
async def check_hub_resources(call: Call, ctx: dict[str, Any]) -> dict:
    """Read the Hub (G-031): the reviews and updates PAGES the tool parses must count what the
    Hub API itself says (read here, apart from the tool), detail must name the package, a search
    must find the resource with the same title, the overview must be the creator's text, and an
    id the Hub does not have must be an error, never an empty answer."""
    rid = HUB_PROBE_RESOURCE
    # The real run puts the observer in ctx; a harness without one gets no observer (and fails
    # plainly) rather than a request to the real Hub.
    observe = ctx.get("hub_api_detail")
    api = observe(rid) if callable(observe) else None
    _, detail = await call("vam_hub_resources", {"mode": "detail", "resource": rid})
    _, reviews = await call("vam_hub_resources", {"mode": "reviews", "resource": rid})
    _, updates = await call("vam_hub_resources", {"mode": "updates", "resource": rid})
    _, found = await call(
        "vam_hub_resources",
        {
            "mode": "search",
            "keyword": "timeline",
            "kind": "plugin",
            "sort": "updated",
            "limit": 100,
        },
    )
    _, overview = await call("vam_hub_resources", {"mode": "overview", "resource": rid})
    miss_err, miss = await call(
        "vam_hub_resources", {"mode": "detail", "resource": HUB_NO_RESOURCE}
    )

    def num(doc: Any, key: str) -> int | None:
        value = doc.get(key) if isinstance(doc, dict) else None
        return int(value) if isinstance(value, (int, str)) and str(value).isdigit() else None

    def pages(count: int | None, per: int) -> int | None:
        return None if count is None else -(-count // per)

    title = detail.get("title") if isinstance(detail, dict) else None
    items = found.get("items") if isinstance(found, dict) else None
    hit = next((i for i in items or [] if isinstance(i, dict) and i.get("resource") == rid), None)
    want = {
        "reviewPages": pages(num(api, "review_count"), HUB_REVIEWS_PER_PAGE),
        "updatePages": pages(num(api, "update_count"), HUB_UPDATES_PER_PAGE),
    }
    got = {"reviewPages": num(reviews, "pages"), "updatePages": num(updates, "pages")}
    evidence = {
        "pagesMatchTheApi": None not in want.values() and got == want,
        "packageNamed": isinstance(detail, dict)
        and HUB_PROBE_PACKAGE in detail.get("packages", []),
        "searchFindsIt": hit is not None and bool(title) and hit.get("title") == title,
        "overviewIsText": isinstance(overview, dict) and len(str(overview.get("text", ""))) > 100,
        "unknownIsAnError": miss_err and HUB_NO_RESOURCE in str(miss),
    }
    return _check(
        "hub_resources",
        {"api": want},
        {"pages": got, "title": title, "searchHit": hit},
        evidence,
        all(evidence.values()),
        "the Hub API's own review and update counts, read apart from the tool",
    )


@covers("vam_process")
async def check_process(call: Call, ctx: dict[str, Any]) -> dict:
    """status must agree with tasklist (the recorded VaM runs, every other VaM is listed as
    untracked; tasklist is the independent reader here) and with the lease file's record of which
    VaM it launched (the file status itself reads)."""
    err, reply = await call("vam_process", {"mode": "status"})
    os_pids = ctx.get("os_vam_pids", _os_vam_pids)()
    record = _read_json(_lease_file(ctx))
    status = reply if isinstance(reply, dict) else {}
    pid = (status.get("vam") or {}).get("pid")
    disk_pid = (record.get("vam") or {}).get("pid") if isinstance(record, dict) else None
    untracked = status.get("untracked")
    vr = status.get("vr")
    passed = (
        not err
        and os_pids is not None
        and bool(os_pids)
        and pid == disk_pid
        and status.get("recordedIsRunning") is (pid in os_pids)
        and isinstance(untracked, list)
        and set(untracked) == os_pids - {pid}
    )
    # Perf request G: a vr block with one of the four headset verdicts, whatever VR is doing.
    vr_ok = isinstance(vr, dict) and vr.get("hmd") in (
        "connected",
        "standby",
        "not_found",
        "unknown",
    )
    passed = passed and vr_ok
    return _check(
        "process (status)",
        None,
        reply,
        {"tasklist": sorted(os_pids) if os_pids is not None else None, "leasePid": disk_pid},
        passed,
        "tasklist + the lease file's VaM record",
    )


# --- posing family: a stock Person, judged by anatomy (list_body_parts) and other readers ---------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-posing-2026-11-16.json). POSING NEEDS
# RUNNING PHYSICS: with no scene loaded VaM keeps autoSimulation off, and an added Person's bodies
# stay where they spawned (every body 2.24 m from its target, frozen). Running physics is
# necessary, not sufficient: right after an add the bodies have not followed the root yet (live: the
# lHand still 1.8 m away); pose_apply's freeze-pose-settle cycle is what pulls them in. So
# check_add_person only adds a Person while physics runs, on a clear spot, and pose_apply is judged
# by the TRANSITION.
#
# READS: `_atom_at` and `_part` say whether the read WORKED, apart from what it found, so an
# unreadable listing is never taken for "absent" or "did not move" (review I-3, I-4).

SMOKE_PERSON = "SmokePerson"
#: Where the smoke Person stands: beside VaM's default Person, which sits at the origin.
PERSON_AT = (-2.0, 0.0, 1.0)
#: Nothing else may stand this close (horizontally) to PERSON_AT, or the bodies fight.
CLEAR_RADIUS_M = 1.0
HAND = "lHandControl"
HAND_BODY = "lHand"
#: The hand target, relative to PERSON_AT: forward-left at chest height, inside the arm's reach.
HAND_OFFSET = (-0.4, 1.7, 0.3)
#: How far the hand is raised to show a linked Cube following it.
LIFT = 0.2
#: pose_apply does not always SETTLE in its window (live: settled=false, the lHand body read 2.3 cm,
#: then 6.3 cm and 7.7 cm from the target seconds later), so the body must end within this ...
BODY_REACH_M = 0.15
#: ... AND have come at least this much closer than it was before the pose.
BODY_APPROACH_M = 0.2
#: A controller target read back by two readers must agree this closely.
SAME_TARGET_M = 0.002
#: Positions come back rounded to ~7 significant digits, so equal distances (lElbowControl and
#: lForeArm share a point) can recompute in either order: ties within this are not misordered.
DISTANCE_TIE_M = 1e-4
#: Adjacent bones of an adult Person are well under this apart (live: none over 0.5 m).
JOINT_PAIR_MAX_M = 0.5
#: Where the Cube is put before it is linked, relative to the hand target: a short lever arm, in
#: front of the hand. Live: here its collider nudges the hand ~5 cm, which the travel-along-the-hand
#: judgment tolerates; on the hand's OUTER side (-x) the linked Cube dragged the hand into the chest
#: (0.52 m for a 0.2 m lift) and then moved 0.1 m after the unlink -- a false FAIL.
CUBE_NEAR_HAND = (0.0, 0.0, 0.15)
#: The motion run: a sine on the smoke Cube along world x.
MOTION = {"amplitude": 0.15, "hz": 1.0, "seconds": 3.0}
#: The Cube must travel at least this far along x while the motion runs, and less than this off it.
MOTION_MIN_TRAVEL_M = 0.05
MOTION_MAX_OFF_AXIS_M = 0.01
#: How many position samples / status polls the motion check makes before giving up.
MOTION_POLLS = 40
MOTION_POLL_S = 0.1

Vec = tuple[float, float, float]


def _vec(d: Any) -> Vec | None:
    """An {x,y,z} reply (numbers or numeric strings) as a tuple; None when it is not one."""
    if not isinstance(d, dict):
        return None
    try:
        return (float(d["x"]), float(d["y"]), float(d["z"]))
    except (KeyError, TypeError, ValueError):
        return None


def _xyz(v: Vec) -> dict[str, float]:
    return {"x": v[0], "y": v[1], "z": v[2]}


def _plus(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _gap(a: Vec | None, b: Vec | None) -> float:
    """Distance between two points; infinite when either could not be read. Use it ONLY in `<`
    comparisons: in a `>` comparison infinity would make an unread value pass."""
    if a is None or b is None:
        return float("inf")
    return math.dist(a, b)


def _along(a1: Vec | None, a0: Vec | None, b1: Vec | None, b0: Vec | None) -> float:
    """How far a moved (a0 -> a1) in the direction b moved (b0 -> b1); 0 when unreadable or b
    did not move."""
    if a1 is None or a0 is None or b1 is None or b0 is None:
        return 0.0
    db = (b1[0] - b0[0], b1[1] - b0[1], b1[2] - b0[2])
    norm = math.hypot(*db)
    if norm == 0:
        return 0.0
    da = (a1[0] - a0[0], a1[1] - a0[1], a1[2] - a0[2])
    return (da[0] * db[0] + da[1] * db[1] + da[2] * db[2]) / norm


def _hand_target() -> Vec:
    return _plus(PERSON_AT, HAND_OFFSET)


def _smoke_person(ctx: dict[str, Any]) -> str:
    return str(ctx.get("person") or "")


def _no_person(name: str) -> dict:
    return _check(
        name, None, None, None, False, "no smoke Person (check_add_person did not add one)"
    )


async def _part(call: Call, atom: str, name: str) -> Vec | None:
    """One body part's world position from list_body_parts (anatomy); None when unreadable."""
    err, reply = await call("vam_core_list_body_parts", {"atom": atom, "keyword": name})
    parts = reply.get("parts") if isinstance(reply, dict) and not err else None
    for p in parts if isinstance(parts, list) else []:
        if isinstance(p, dict) and p.get("name") == name:
            return _vec(p.get("position"))
    return None


async def _handle(call: Call, atom: str, controller: str) -> Vec | None:
    """A controller's position from get_transform; None when unreadable."""
    err, reply = await call("vam_core_get_transform", {"atom": atom, "controller": controller})
    return None if err or not isinstance(reply, dict) else _vec(reply.get("position"))


async def _atoms_listing(call: Call, keyword: str = "") -> dict[str, Vec | None] | None:
    """Every listed atom's position (by id), or None when the listing itself could not be read."""
    args = {"keyword": keyword} if keyword else {}
    err, listing = await call("vam_core_list_atoms", args)
    items = listing.get("items") if isinstance(listing, dict) and not err else None
    if not isinstance(items, list):
        return None
    return {str(a.get("id")): _vec(a.get("position")) for a in items if isinstance(a, dict)}


async def _atom_at(call: Call, atom: str) -> tuple[bool, Vec | None]:
    """(readable, position): position None means NOT LISTED -- only when readable is True."""
    listed = await _atoms_listing(call, atom)
    if listed is None:
        return False, None
    return True, listed.get(atom)


async def _physics_running(call: Call) -> tuple[bool, Any]:
    _, state = await call("vam_core_get_state", {})
    running = (
        isinstance(state, dict)
        and _flag(state.get("autoSimulation"))
        and not _flag(state.get("frozen"))
    )
    return running, state


@covers("vam_core_add_atom")
async def check_add_person(call: Call, ctx: dict[str, Any]) -> dict:
    """Add a stock Person beside the scene's own: only while physics runs, only on a clear spot,
    and never on top of a SmokePerson an earlier run left behind (VaM would suffix the new id and
    place both bodies in one spot)."""
    running, state = await _physics_running(call)
    if not running:
        return _check(
            "add_person",
            state,
            None,
            None,
            False,
            "physics is not running (no scene loaded, or the scene is frozen): nothing was added",
        )
    everything = await _atoms_listing(call)
    if everything is None:
        return _unreadable("add_person")
    if SMOKE_PERSON in everything:
        return _check(
            "add_person",
            everything[SMOKE_PERSON],
            None,
            None,
            False,
            f"a {SMOKE_PERSON} from an earlier run is still in the scene; remove it first",
        )
    crowd = sorted(
        uid
        for uid, pos in everything.items()
        if pos is not None
        and math.hypot(pos[0] - PERSON_AT[0], pos[2] - PERSON_AT[2]) < CLEAR_RADIUS_M
    )
    if crowd:
        return _check(
            "add_person",
            {"near": crowd},
            None,
            None,
            False,
            "the spot is not clear (a scene other than VaM's New scene? With --no-scene the run "
            "uses the open scene as it is: open the New scene first): nothing was added",
        )
    err, action = await call(
        "vam_core_add_atom", {"type": "Person", "id": SMOKE_PERSON, "position": _xyz(PERSON_AT)}
    )
    created = str(action.get("created", "")) if isinstance(action, dict) and not err else ""
    if created:
        # Kept for clean-up even if the read below fails, so a Person is never left behind.
        ctx["person_created"] = created
    readable, after = await _atom_at(call, created) if created else (False, None)
    if readable and after is not None:
        ctx["person"] = created
    # An unreadable listing leaves `after` None, which _gap turns into a failure.
    passed = created == SMOKE_PERSON and _gap(after, PERSON_AT) < 0.01
    return _check("add_person", None, action, after, passed, "list_atoms (fresh listing)")


@covers("vam_core_pose_apply", "vam_core_pose_snapshot")
async def check_pose_apply(call: Call, ctx: dict[str, Any]) -> dict:
    """Pose the left hand; the hand BODY (list_body_parts) must come at least BODY_APPROACH_M closer
    to the target and end within BODY_REACH_M. pose_snapshot must then show that target --
    matching get_transform -- and the body list_body_parts sees."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("pose_apply")
    before = await _part(call, person, HAND_BODY)
    if before is None:
        return _unreadable("pose_apply")
    target = _hand_target()
    err, action = await call(
        "vam_core_pose_apply",
        {
            "atom": person,
            "controllers": [{"controller": HAND, "position": _xyz(target), "positionState": "On"}],
        },
    )
    body = await _part(call, person, HAND_BODY)
    snap_err, snap = await call("vam_core_pose_snapshot", {"atom": person})
    rows = snap.get("controllers") if isinstance(snap, dict) and not snap_err else None
    row = next(
        (
            r
            for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and r.get("controller") == HAND
        ),
        None,
    )
    snap_target = _vec(row.get("position")) if row else None
    snap_body_row = row.get("body") if row else None
    snap_body = _vec(snap_body_row.get("position")) if isinstance(snap_body_row, dict) else None
    handle = await _handle(call, person, HAND)
    applied = isinstance(action, dict) and str(action.get("applied")) == "1"
    approach = _gap(before, target) - _gap(body, target)
    passed = (
        not err
        and applied
        and _gap(body, target) < BODY_REACH_M
        and body is not None
        and approach >= BODY_APPROACH_M
        and _gap(snap_target, target) < SAME_TARGET_M
        and _gap(snap_target, handle) < SAME_TARGET_M
        and _gap(snap_body, body) < 0.01
    )
    return _check(
        "pose_apply + pose_snapshot",
        before,
        action,
        {
            "body": body,
            "approachM": approach if body is not None else None,
            "snapshotTarget": snap_target,
            "snapshotBody": snap_body,
            "handle": handle,
        },
        passed,
        "list_body_parts (anatomy) + get_transform (the handle)",
    )


def _distances(rows: list[dict[str, Any]], point: Vec) -> dict[str, float]:
    return {str(p.get("name")): _gap(_vec(p.get("position")), point) for p in rows}


@covers("vam_core_list_body_parts")
async def check_list_body_parts(call: Call, ctx: dict[str, Any]) -> dict:
    """Rank parts near where the hand handle IS (get_transform): the reported distances must be the
    distances of the reported positions, nearest first (ties allowed), the returned parts must be
    the nearest ones of the FULL listing, and the hand handle's position must be get_transform's."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("list_body_parts")
    point = await _handle(call, person, HAND)
    if point is None:
        return _unreadable("list_body_parts")
    err, reply = await call(
        "vam_core_list_body_parts", {"atom": person, "near": _xyz(point), "limit": 4}
    )
    parts = reply.get("parts") if isinstance(reply, dict) else None
    rows = [p for p in parts if isinstance(p, dict)] if isinstance(parts, list) else []
    recomputed = [_gap(_vec(p.get("position")), point) for p in rows]
    reported = []
    for p in rows:
        try:
            reported.append(float(p.get("distance", "nan")))
        except (TypeError, ValueError):
            reported.append(float("nan"))
    honest = len(rows) >= 2 and all(
        abs(r - c) < 0.001 for r, c in zip(reported, recomputed, strict=True)
    )
    ordered = all(a <= b + DISTANCE_TIE_M for a, b in itertools.pairwise(recomputed))
    full_err, full = await call("vam_core_list_body_parts", {"atom": person, "limit": 200})
    full_parts = full.get("parts") if isinstance(full, dict) and not full_err else None
    everyone = _distances(
        [p for p in full_parts if isinstance(p, dict)] if isinstance(full_parts, list) else [],
        point,
    )
    chosen = {str(p.get("name")) for p in rows}
    rest = [d for n, d in everyone.items() if n not in chosen]
    nearest = (
        bool(everyone)
        and chosen <= set(everyone)
        and all(everyone[n] <= min(rest, default=float("inf")) + DISTANCE_TIE_M for n in chosen)
    )
    listed_handle = next((_vec(p.get("position")) for p in rows if p.get("name") == HAND), None)
    passed = (
        not err and honest and ordered and nearest and _gap(listed_handle, point) < SAME_TARGET_M
    )
    return _check(
        "list_body_parts (near)",
        point,
        reply,
        {
            "recomputedDistances": recomputed,
            "nearestOfAll": nearest,
            "partsInFullListing": len(everyone),
        },
        passed,
        "distances recomputed from the positions, the full listing, and get_transform",
    )


@covers("vam_core_joint_limits")
async def check_joint_limits(call: Call, ctx: dict[str, Any]) -> dict:
    """VaM has no second reader of joint LIMITS, so this checks what can be seen: every joint pair
    whose bodies list_body_parts names are neighbours (under 0.5 m apart, the lHand-lForeArm pair
    among them), the count matches, every limit is a plausible angle in DEGREES (lowX <= highX,
    symmetric Y/Z non-negative, all within [-180, 180], some above 5) and the lHand's X range is
    not empty. Joints whose bodies list_body_parts does not name are counted, not checked."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("joint_limits")
    err, reply = await call("vam_core_joint_limits", {"atom": person})
    joints = reply.get("joints") if isinstance(reply, dict) else None
    rows = [j for j in joints if isinstance(j, dict)] if isinstance(joints, list) else []
    _, parts_reply = await call("vam_core_list_body_parts", {"atom": person, "limit": 200})
    parts = parts_reply.get("parts") if isinstance(parts_reply, dict) else None
    where = {
        str(p.get("name")): _vec(p.get("position"))
        for p in (parts if isinstance(parts, list) else [])
        if isinstance(p, dict)
    }
    pairs = {}
    for j in rows:
        a, b = str(j.get("body")), str(j.get("connectedBody"))
        if where.get(a) is not None and where.get(b) is not None:
            pairs[f"{a}-{b}"] = round(_gap(where[a], where[b]), 4)
    far = {k: v for k, v in pairs.items() if v > JOINT_PAIR_MAX_M}
    well_formed = True  # no joints at all fails below: the lHand-lForeArm pair is required
    widest = 0.0
    hand_range = 0.0
    for j in rows:
        lim = j.get("limitsDeg") if isinstance(j.get("limitsDeg"), dict) else {}
        try:
            values = [float(lim[k]) for k in ("lowX", "highX", "y", "z")]
        except (KeyError, TypeError, ValueError):
            well_formed = False
            continue
        low, high, y, z = values
        well_formed = (
            well_formed
            and low <= high
            and y >= 0
            and z >= 0
            and all(-180.0 <= v <= 180.0 for v in values)
        )
        widest = max(widest, *(abs(v) for v in values))
        if j.get("body") == HAND_BODY:
            hand_range = high - low
    count_ok = (
        str((reply or {}).get("count", "")) == str(len(rows)) if isinstance(reply, dict) else False
    )
    passed = (
        not err
        and well_formed
        and count_ok
        and widest > 5.0
        and hand_range > 0.0
        and f"{HAND_BODY}-lForeArm" in pairs
        and not far
    )
    return _check(
        "joint_limits",
        None,
        {"count": len(rows)},
        {"pairsChecked": len(pairs), "notChecked": len(rows) - len(pairs), "far": far},
        passed,
        "list_body_parts: each joint's two bodies are neighbours (limit angles have no 2nd reader)",
    )


@covers("vam_core_link_controller")
async def check_link_controller(call: Call, ctx: dict[str, Any]) -> dict:
    """Parent the smoke Cube to the hand: raising the hand must carry the Cube ALONG the hand's
    travel (list_atoms). Unlink, then lower the hand: the Cube must stay. The unlink and the
    lowering run in a finally, so neither the link nor a raised hand outlives a failure.

    The Cube is put CUBE_NEAR_HAND from the hand first. Live, a Cube 5.6 m away swung 0.6 m
    sideways when the hand rose 0.18 m: the link carries the hand's small rotation over the whole
    lever arm, so only a short arm makes "moved with the hand" checkable."""
    person, cube = _smoke_person(ctx), _smoke_atom(ctx)
    if not person or not cube:
        return _no_person("link_controller") if not person else _no_atom("link_controller")
    readable, home = await _atom_at(call, cube)
    if not readable or home is None:
        return _unreadable("link_controller")
    try:
        return await _link_and_unlink(call, person, cube)
    finally:
        # Put the Cube back where it was: carried up with the hand, it sat exactly where the next
        # check raises the hand, and blocked it (live 2026-11-16: 9.7 cm of a 20 cm lift).
        await call(
            "vam_core_set_transform",
            {"atom": cube, "controller": "control", "position": _xyz(home)},
        )


async def _link_and_unlink(call: Call, person: str, cube: str) -> dict:
    """check_link_controller's body: place, link, raise, unlink, lower, judge."""
    target = _hand_target()
    raised = _plus(target, (0.0, LIFT, 0.0))
    near = _plus(target, CUBE_NEAR_HAND)
    place_err, _ = await call(
        "vam_core_set_transform",
        {"atom": cube, "controller": "control", "position": _xyz(near)},
    )
    readable, cube_before = await _atom_at(call, cube)
    hand_before = await _part(call, person, HAND_BODY)
    if place_err or not readable or cube_before is None or hand_before is None:
        return _unreadable("link_controller")
    if _gap(cube_before, near) >= 0.02:
        return _check(
            "link_controller (parent, unlink)",
            {"cube": cube_before, "wanted": near},
            None,
            None,
            False,
            "the Cube could not be put beside the hand: nothing was linked",
        )
    errors: list[bool] = []
    action: Any = None
    unlinked: Any = None
    hand_raised = cube_carried = None
    try:
        err, action = await call(
            "vam_core_link_controller",
            {
                "atom": cube,
                "controller": "control",
                "mode": "parent",
                "to": f"{person}:{HAND_BODY}",
            },
        )
        errors.append(err)
        err, _ = await call(
            "vam_core_pose_apply",
            {"atom": person, "controllers": [{"controller": HAND, "position": _xyz(raised)}]},
        )
        errors.append(err)
        hand_raised = await _part(call, person, HAND_BODY)
        cube_carried = (await _atom_at(call, cube))[1]
    finally:
        err, unlinked = await call(
            "vam_core_link_controller", {"atom": cube, "controller": "control", "mode": "unlink"}
        )
        errors.append(err)
        err, _ = await call(
            "vam_core_pose_apply",
            {"atom": person, "controllers": [{"controller": HAND, "position": _xyz(target)}]},
        )
        errors.append(err)
    hand_lowered = await _part(call, person, HAND_BODY)
    cube_left = (await _atom_at(call, cube))[1]
    reads = (hand_raised, cube_carried, hand_lowered, cube_left)
    if any(r is None for r in reads):
        return _check(
            "link_controller (parent, unlink)",
            {"cube": cube_before, "hand": hand_before},
            {"link": action, "unlink": unlinked},
            {"reads": reads},
            False,
            "a hand or Cube read failed after the link (unlinked anyway)",
        )
    hand_rise = _gap(hand_raised, hand_before)
    hand_fall = _gap(hand_lowered, hand_raised)
    carried = _along(cube_carried, cube_before, hand_raised, hand_before)
    passed = (
        not any(errors)
        and hand_rise > LIFT / 2
        and carried > hand_rise / 2
        and hand_fall > LIFT / 2
        and _gap(cube_left, cube_carried) < 0.01
    )
    return _check(
        "link_controller (parent, unlink)",
        {"cube": cube_before, "hand": hand_before},
        {"link": action, "unlink": unlinked},
        {
            "cubeCarried": cube_carried,
            "carriedAlongHandM": carried,
            "cubeAfterUnlink": cube_left,
            "handRiseM": hand_rise,
        },
        passed,
        "list_atoms for the Cube + list_body_parts for the hand",
    )


async def _await_restore(call: Call, sleep: Any) -> tuple[bool, Any]:
    """Poll motion status until the stopped driver reports its target restored (it restores over
    a few frames after a stop). Returns (restored, the last status reply), so a check can record
    the reply that confirmed it -- or the last one, when it never did within MOTION_POLLS polls."""
    status: Any = None
    for _ in range(MOTION_POLLS):
        _, status = await call("vam_core_motion", {"mode": "status"})
        if isinstance(status, dict) and status.get("restored") is True:
            return True, status
        await sleep(MOTION_POLL_S)
    return False, status


#: The frames smoke window: long enough to collect a few hundred frames, short enough for a smoke.
FRAMES_POLLS = 20
FRAMES_POLL_S = 0.1


@covers("vam_core_frames")
async def check_frames(call: Call, ctx: dict[str, Any]) -> dict:
    """Spec 2026-11-20 frame-stats: start a collector, let VaM render for a moment, read the cheap
    running status, stop, and require the full report -- frames counted, percentiles present, the
    run stopped by the stop (not by itself), and units saying PerfMon's total is not the frame
    time. Started and stopped inside one try/finally."""
    sleep = ctx.get("sleep", asyncio.sleep)
    err, start, stop_err, stopped = True, None, True, None
    running: Any = None
    try:
        err, start = await call("vam_core_frames", {"mode": "start", "maxSeconds": 30})
        for _ in range(FRAMES_POLLS if not err else 0):
            await sleep(FRAMES_POLL_S)
        _, running = await call("vam_core_frames", {"mode": "status"})
    finally:
        stop_err, stopped = await call("vam_core_frames", {"mode": "stop"})
    window = stopped.get("window") if isinstance(stopped, dict) else None
    passed = (
        not err
        and not stop_err
        and isinstance(window, dict)
        and int(str(window.get("frames", 0))) > 0
        and "p50Ms" in window
        and str(stopped.get("stopReason", "")) == "stopped"
        and "not the frame time" in str(stopped.get("units", ""))
    )
    return _check(
        "frames (start, status, stop)",
        None,
        {"start": start, "status": running},
        stopped,
        passed,
        "the bridge's own frames report",
    )


@covers("vam_core_motion")
async def check_motion(call: Call, ctx: dict[str, Any]) -> dict:
    """A sine on the smoke Cube along x (physics must be running): get_transform must see it
    travel, only along x; after stop, status must say restored and the Cube must be back where it
    started. Started and stopped inside one try/finally."""
    cube = _smoke_atom(ctx)
    if not cube:
        return _no_atom("motion")
    running, state = await _physics_running(call)
    if not running:
        return _check("motion", state, None, None, False, "physics is not running: not driven")
    sleep = ctx.get("sleep", asyncio.sleep)
    start = await _handle(call, cube, "control")
    if start is None:
        return _unreadable("motion")
    travel = 0.0
    off_axis = 0.0
    status: Any = None
    err, action, stop_err, stopped = True, None, True, None
    started = False
    try:
        err, action = await call(
            "vam_core_motion",
            {
                "mode": "start",
                "atom": cube,
                "controller": "control",
                "axis": {"x": 1.0, "y": 0.0, "z": 0.0},
                "profile": {"kind": "sine", "amplitude": MOTION["amplitude"], "hz": MOTION["hz"]},
                "seconds": MOTION["seconds"],
            },
        )
        started = not err and isinstance(action, dict) and action.get("started") is True
        for _ in range(MOTION_POLLS if started else 0):
            _, status = await call("vam_core_motion", {"mode": "status"})
            now = await _handle(call, cube, "control")
            if now is not None:
                travel = max(travel, abs(now[0] - start[0]))
                off_axis = max(off_axis, abs(now[1] - start[1]), abs(now[2] - start[2]))
            if travel > MOTION_MIN_TRAVEL_M:
                break
            await sleep(MOTION_POLL_S)
    finally:
        stop_err, stopped = await call("vam_core_motion", {"mode": "stop"})
    restored, restore_status = (await _await_restore(call, sleep)) if started else (False, None)
    end = await _handle(call, cube, "control")
    # `started` (which needs `not err`) is implied: nothing is polled, so nothing travels, unless
    # the start was a clean, confirmed start.
    passed = (
        not stop_err
        and travel > MOTION_MIN_TRAVEL_M
        and off_axis < MOTION_MAX_OFF_AXIS_M
        and restored
        and _gap(end, start) < SAME_TARGET_M
    )
    return _check(
        "motion (sine, stop, restore)",
        start,
        {"start": action, "stop": stopped, "status": status, "restoreStatus": restore_status},
        {"travelM": travel, "offAxisM": off_axis, "restored": restored, "end": end},
        passed,
        "get_transform samples during the run and after the restore",
    )


@covers("vam_core_remove_atom", "vam_core_remove_atom_commit")
async def check_remove_person(call: Call, ctx: dict[str, Any]) -> dict:
    """Remove the smoke Person (two-call); a readable list_atoms must show it before and not
    after. Also removes a Person whose post-add read failed (ctx person_created), so none is left
    behind."""
    person = _smoke_person(ctx) or str(ctx.get("person_created") or "")
    if not person:
        return _no_person("remove_person")
    readable_before, before = await _atom_at(call, person)
    err, preview = await call("vam_core_remove_atom", {"atom": person})
    token = preview.get("commit_token", "") if isinstance(preview, dict) else ""
    err2, action = await call(
        "vam_core_remove_atom_commit", {"atom": person, "commit_token": token}
    )
    readable_after, after = await _atom_at(call, person)
    passed = (
        not err
        and not err2
        and readable_before
        and before is not None
        and readable_after
        and after is None
    )
    if passed:
        ctx.pop("person", None)
        ctx.pop("person_created", None)
    return _check("remove_person (two-call)", before, action, after, passed, "list_atoms (fresh)")


#: The posing family in run order: the Person is added first and removed last.
POSING_SETUP = [
    check_add_person,
    check_pose_apply,
    check_list_body_parts,
    check_joint_limits,
    check_link_controller,
    check_motion,
]
POSING_CHECKS = [*POSING_SETUP, check_remove_person]


# --- capture family: the camera, markers, pixels, zoom shots and surface deltas -------------------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-capture-2026-11-16.json). The three
# view tools are judged through the RENDERED FRAME: a camera placed to look at an empty spot sees
# black there, a magenta marker put on the spot reads magenta while a control point beside it does
# not, and the spot is black again once cleared. The camera is placed with auto_reset FALSE (its
# default puts the view back as the call returns, so a probe after it would read the user's old
# view) and reset in a finally. DESKTOP ONLY: in VR the camera refuses to be moved by design, and
# this check then fails at the place. These run while the posing family's Person exists.
#
# The check clears only its OWN marker (`markers clear {ids}`), so a peer session's markers stay;
# only when the add's reply was lost (its id unknown) does it fall back to clearing all.
# One thing it cannot fix and does not try to: a reset returns to the view from before
# the bridge's first move since the last reset -- so the check fails, loudly, if the user's view
# does not come back, rather than move the camera again (which would leave a snapshot of the wrong
# view pending for the next reset).

#: An empty spot in VaM's New scene (it renders black), and where the camera looks at it from.
CAPTURE_POINT = (1.5, 1.0, 1.5)
CAPTURE_FROM = (1.5, 1.0, 3.0)
#: On screen beside the marker (0.6 m to its left): it must NOT read magenta while the marker is up,
#: or a probe reading the screen centre whatever point it was given would pass.
CAPTURE_CONTROL = (0.9, 1.0, 1.5)
MARKER_COLOUR = "#FF00FF"
MARKER_SIZE_M = 0.3
#: The placed camera must be this close to CAPTURE_FROM (VaM shifts the view 0.15 m while its HUD
#: is open) and aimed within this angle of CAPTURE_POINT.
PLACED_WITHIN_M = 0.2
PLACED_AIM_DEG = 10.0
#: The user's camera counts as untouched when it is back within these.
SAME_VIEW_M = 0.001
SAME_VIEW_DEG = 0.1
ZOOM_PATH = "Saves/vam_mcp_smoke/zoom.jpg"
#: A real 768 px JPEG of the Person's head was ~50 KB live; a few bytes is a broken write.
ZOOM_MIN_BYTES = 1000
#: zoom_shot must aim at the head list_body_parts reports, this closely.
ZOOM_TARGET_M = 0.02
ZOOM_AIM_DEG = 1.0
#: mesh_delta's region around a part.
MESH_RADIUS_M = 0.1
#: The foot's region, measured while the hand moves, must move less than this fraction of the hand's
#: surface. Not an absolute limit: moving a limb shifts the whole body slightly in the hip frame
#: (live: 8.5 mm at the foot for 193 mm at the hand, 4.4%). A region filter that is ignored reports
#: the global maximum for the foot too -- a ratio near 1.
STILL_RATIO = 0.1
#: The hand's surface must move between half and twice as far as the hand body (live: 1.19x).
SURFACE_RATIO = (0.5, 2.0)
NO_BEFORE = "no 'before' snapshot"


def _num(reply: Any, key: str) -> float | None:
    """A number from a reply (number or numeric string); None when absent or unreadable."""
    if not isinstance(reply, dict):
        return None
    try:
        return float(reply[key])
    except (KeyError, TypeError, ValueError):
        return None


def _rgb(row: Any) -> tuple[float, float, float] | None:
    """A pixel_probe point's colour (0..1 floats); None when it has none (off screen, or
    unreadable)."""
    rgb = row.get("rgb") if isinstance(row, dict) else row
    if not isinstance(rgb, list) or len(rgb) != 3:
        return None
    try:
        return (float(rgb[0]), float(rgb[1]), float(rgb[2]))
    except (TypeError, ValueError):
        return None


def _magenta(row: Any) -> bool:
    """Is this pixel the marker's magenta (#FF00FF, read back as [1, 0, 1])?"""
    c = _rgb(row)
    return c is not None and c[0] >= 0.8 and c[1] <= 0.2 and c[2] >= 0.8


async def _probe_point(call: Call, point: Vec) -> Any:
    """The probed row for one world point, or None when the probe failed or it is off screen."""
    err, reply = await call("vam_core_pixel_probe", {"points": [{"world": _xyz(point)}]})
    rows = reply.get("points") if isinstance(reply, dict) and not err else None
    row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
    return row if row is not None and _flag(row.get("onScreen")) else None


View = tuple[Vec, Vec]  # (position, forward)


async def _view(call: Call) -> View | None:
    """The user's camera (position, forward) from camera get; None when unreadable. The forward
    vector, not Euler angles, so two readings of one view cannot alias."""
    err, reply = await call("vam_core_camera", {"mode": "get"})
    if err or not isinstance(reply, dict):
        return None
    pos, fwd = _vec(reply.get("position")), _vec(reply.get("forward"))
    return (pos, fwd) if pos is not None and fwd is not None else None


def _angle_deg(a: Vec, b: Vec) -> float:
    na, nb = math.hypot(*a), math.hypot(*b)
    if na == 0 or nb == 0:
        return 180.0
    dot = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / (na * nb)
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


def _same_view(a: View | None, b: View | None) -> bool:
    if a is None or b is None:
        return False
    return _gap(a[0], b[0]) < SAME_VIEW_M and _angle_deg(a[1], b[1]) < SAME_VIEW_DEG


def _aimed_at(view: View | None, point: Vec) -> bool:
    if view is None:
        return False
    to_point = (point[0] - view[0][0], point[1] - view[0][1], point[2] - view[0][2])
    return _angle_deg(view[1], to_point) < PLACED_AIM_DEG


def _marker_ids(reply: Any) -> list[str]:
    """The ids a `markers add` reply handed out; [] when the reply was lost or unreadable."""
    rows = reply.get("markers") if isinstance(reply, dict) else None
    return [str(r["id"]) for r in rows or [] if isinstance(r, dict) and r.get("id")]


def _clear_ours(ids: list[str]) -> dict[str, Any]:
    """Clear just these markers -- or, when the add's ids are unknown, all of them (a lost add
    reply would otherwise leave the check's marker up)."""
    return {"mode": "clear", "ids": ids} if ids else {"mode": "clear"}


@covers("vam_core_camera", "vam_core_markers", "vam_core_pixel_probe")
async def check_camera_markers_pixels(call: Call, ctx: dict[str, Any]) -> dict:
    """Place the camera on an empty spot (camera get confirms where it went and where it looks):
    the frame is black there; a magenta marker on it reads magenta while a control point beside it
    does not; cleared, black again. Reset must put the user's view back exactly. The marker and the
    view are put back in a finally."""
    _, ui = await call("vam_core_get_state", {})
    before = await _view(call)
    if before is None:
        return _unreadable("camera + markers + pixel_probe")
    errors: dict[str, bool] = {}
    rows: dict[str, Any] = {"empty": None, "marker": None, "control": None, "cleared": None}
    placed: Any = None
    placed_view: View | None = None
    marker_up = False
    marker_ids: list[str] = []
    try:
        errors["place"], placed = await call(
            "vam_core_camera",
            {
                "mode": "place",
                "position": _xyz(CAPTURE_FROM),
                "lookAt": _xyz(CAPTURE_POINT),
                "auto_reset": False,
            },
        )
        placed_view = await _view(call)
        rows["empty"] = await _probe_point(call, CAPTURE_POINT)
        if not errors["place"] and rows["empty"] is not None:
            marker_up = True  # before the call: a dropped reply must still clear it
            errors["add"], added = await call(
                "vam_core_markers",
                {
                    "mode": "add",
                    "points": [{"world": _xyz(CAPTURE_POINT)}],
                    "size": MARKER_SIZE_M,
                    "color": MARKER_COLOUR,
                    "ttl": 60,
                },
            )
            marker_ids = _marker_ids(added)
            rows["marker"] = await _probe_point(call, CAPTURE_POINT)
            rows["control"] = await _probe_point(call, CAPTURE_CONTROL)
            errors["clear"], _ = await call("vam_core_markers", _clear_ours(marker_ids))
            marker_up = errors["clear"]
            rows["cleared"] = await _probe_point(call, CAPTURE_POINT)
    finally:
        if marker_up:
            await call("vam_core_markers", _clear_ours(marker_ids))
        errors["reset"], _ = await call("vam_core_camera", {"mode": "reset"})
    after = await _view(call)
    went = (
        placed_view is not None
        and _gap(placed_view[0], CAPTURE_FROM) < PLACED_WITHIN_M
        and _aimed_at(placed_view, CAPTURE_POINT)
    )
    passed = (
        not any(errors.values())
        and went
        # rows["empty"] is not None is implied: without it no marker is added, so no magenta.
        and not _magenta(rows["empty"])
        and _magenta(rows["marker"])
        and rows["control"] is not None
        and not _magenta(rows["control"])
        and rows["cleared"] is not None
        and not _magenta(rows["cleared"])
        and _same_view(after, before)
    )
    return _check(
        "camera + markers + pixel_probe",
        {"view": before, "ui": ui},
        {"place": placed, "errors": errors},
        {"placedView": placed_view, "pixels": rows, "viewAfterReset": after},
        passed,
        "camera get (where it went, and back), and the rendered frame at the target and beside it",
    )


@covers("vam_core_capture", modes={"vam_core_capture": ("zoom",)})
async def check_zoom_shot(call: Call, ctx: dict[str, Any]) -> dict:
    """A zoomed shot of the smoke Person's head: the file must be written (a real image's size),
    it must aim at the head list_body_parts reports, and the user's camera must not have moved."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("zoom_shot")
    target = Path(ctx["vam_root"]) / ZOOM_PATH
    if target.exists():
        target.unlink()
    before = await _view(call)
    head = await _part(call, person, "head")
    if before is None or head is None:
        return _unreadable("zoom_shot")
    err, action = await call(
        "vam_core_capture",
        {"mode": "zoom", "path": ZOOM_PATH, "target": {"atom": person, "bodyPart": "head"}},
    )
    after = await _view(call)
    size = target.stat().st_size if target.exists() else 0
    aimed = _vec(action.get("target")) if isinstance(action, dict) else None
    aim_err = _num(action, "aimErrorDeg")
    # Live 2026-11-19: fromLive came back as a list beside an {x,y,z} from; every vector in the
    # reply must be the {x,y,z} object the inputs take.
    shaped = isinstance(action, dict) and all(
        isinstance(action.get(k), dict) for k in ("from", "fromLive", "target")
    )
    passed = (
        not err
        and shaped
        and size > ZOOM_MIN_BYTES
        and _gap(aimed, head) < ZOOM_TARGET_M
        and aim_err is not None
        and aim_err < ZOOM_AIM_DEG
        and _same_view(after, before)
    )
    return _check(
        "zoom_shot",
        {"view": before, "head": head},
        action,
        {"bytes": size, "viewAfter": after},
        passed,
        "the file on disk, list_body_parts for the head, camera get (the view must not move)",
    )


async def _mesh_after(call: Call, atom: str, part: str) -> tuple[bool, Any]:
    return await call(
        "vam_core_mesh_delta",
        {"atom": atom, "phase": "after", "nearBodyPart": part, "radius": MESH_RADIUS_M},
    )


def _movement(reply: Any) -> tuple[int, float] | None:
    """(vertices compared, max movement) from a mesh_delta after; None when unreadable."""
    if not isinstance(reply, dict):
        return None
    try:
        return int(reply["count"]), float(reply["maxMovement"])
    except (KeyError, TypeError, ValueError):
        return None


def _hand_target_now(snap: Any) -> Vec | None:
    rows = snap.get("controllers") if isinstance(snap, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("controller") == HAND:
            return _vec(row.get("position"))
    return None


@covers("vam_core_mesh_delta")
async def check_mesh_delta(call: Call, ctx: dict[str, Any]) -> dict:
    """An after with no before must be refused as such, never a zero. Raising the hand must move
    the hand's surface between half and twice as far as list_body_parts sees the hand move; while
    the hand goes back DOWN, the foot's region must not move. Each region must be a part of the
    body, not all of it. The hand goes back to where it was in a finally, and a before is never
    left pending."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("mesh_delta")
    lone_err, lone = await call("vam_core_mesh_delta", {"atom": person, "phase": "after"})
    hand_before = await _part(call, person, HAND_BODY)
    snap_err, snap = await call("vam_core_pose_snapshot", {"atom": person})
    home = _hand_target_now(snap) if not snap_err else None
    if hand_before is None or home is None:
        return _unreadable("mesh_delta")
    raised = _plus(home, (0.0, LIFT, 0.0))
    errors: dict[str, bool] = {}
    whole: Any = None
    moved: Any = None
    still: Any = None
    hand_after: Vec | None = None
    pending = False
    try:
        errors["before"], whole = await call(
            "vam_core_mesh_delta", {"atom": person, "phase": "before"}
        )
        if not errors["before"]:
            pending = True
            errors["raise"], _ = await call(
                "vam_core_pose_apply",
                {"atom": person, "controllers": [{"controller": HAND, "position": _xyz(raised)}]},
            )
            hand_after = await _part(call, person, HAND_BODY)
            pending = False
            errors["after"], moved = await _mesh_after(call, person, HAND_BODY)
            errors["still_before"], _ = await call(
                "vam_core_mesh_delta", {"atom": person, "phase": "before"}
            )
            pending = not errors["still_before"]
    finally:
        errors["lower"], _ = await call(
            "vam_core_pose_apply",
            {"atom": person, "controllers": [{"controller": HAND, "position": _xyz(home)}]},
        )
        if pending:
            # Consumed here so it can never pair with a later run's after.
            pending = False
            errors["still_after"], still = await _mesh_after(call, person, "lFoot")
    hand_moved = _gap(hand_after, hand_before) if hand_after is not None else 0.0
    total = _num(whole, "count")
    surface = _movement(moved)
    quiet = _movement(still)
    refused = lone_err and "[bad_request" in str(lone) and NO_BEFORE in str(lone)
    passed = (
        refused
        and not any(errors.values())
        and hand_moved > LIFT / 2
        and total is not None
        and surface is not None
        and 0 < surface[0] < total
        and SURFACE_RATIO[0] * hand_moved <= surface[1] <= SURFACE_RATIO[1] * hand_moved
        and quiet is not None
        and 0 < quiet[0] < total
        and quiet[1] < STILL_RATIO * surface[1]
    )
    return _check(
        "mesh_delta (before/after, near a part)",
        {"hand": hand_before, "handTarget": home},
        {"afterWithoutBefore": lone, "errors": errors},
        {"handMovedM": hand_moved, "handSurface": surface, "footSurface": quiet, "vertices": total},
        passed,
        "list_body_parts for how far the hand moved; the foot's region while the hand moved back",
    )


#: The capture family in run order. They run while the posing family's Person exists.
CAPTURE_CHECKS = [check_camera_markers_pixels, check_zoom_shot, check_mesh_delta]


# --- sampling family: each sampler judged against a value whose behaviour is KNOWN ----------------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-sampling-2026-11-16.json).
# vam_core_motion drives the smoke Cube's `scale` as a sine (value = start + profile), so the truth
# is known: it swings by 2 x SWING_AMPLITUDE and never reaches start + 5. Physics ran at ~49% of
# real time, so the swing is sampled on the SIM clock and the drive is long. Everything after the
# before-state read runs inside a try whose finally stops the drive, waits for its restore, and
# always puts the scale back.

SWING_AMPLITUDE = 0.5
#: Sampled on the sim clock: 1.5 simulated seconds is more than one 1 Hz period at any frame rate.
SWING_WINDOW_S = 1.5
#: Long enough (sim seconds) to outlast every tool call made while it runs (live: ~8 s real).
DRIVE_S = 15.0
#: A short drive that ends ON ITS OWN while wait_until_stable watches (sim seconds). Long enough
#: that the watch starts while it still moves, even after a slow round trip (review M7).
SETTLE_DRIVE_S = 3.0
#: The settle watch must have seen the drive move the value by at least this, not a last wisp.
SETTLE_SEEN = 0.1 * SWING_AMPLITUDE
#: A still value must vary by no more than this.
STILL_RANGE = 1e-4
#: The plain write watch_hold must see hold, relative to the start value.
HOLD_DELTA = 0.3
#: wait_until's unreachable call must have waited (most of) its window before timing out.
UNMET_WINDOW_S = 1.0


def _said_false(value: Any) -> bool:
    """A flag that says false -- not merely 'not true': a missing or renamed key is not false."""
    return value is False or str(value).lower() == "false"


async def _drive_scale(call: Call, s: dict[str, Any]) -> tuple[bool, Any]:
    return await call(
        "vam_core_motion",
        {
            "mode": "start",
            **s,
            "profile": {"kind": "sine", "amplitude": SWING_AMPLITUDE, "hz": 1.0},
            "seconds": DRIVE_S,
        },
    )


@covers("vam_core_watch", modes={"vam_core_watch": ("sample", "until", "stable", "hold")})
async def check_sampling(call: Call, ctx: dict[str, Any]) -> dict:
    """Against the smoke Cube's scale, still and then driven by a sine of known amplitude: sample
    sees STILL, then the swing; wait_until, started at a trough, has to WAIT for a crest the swing
    reaches, and waits out its window on one it cannot reach; wait_until_stable refuses the swing
    and settles as the stopped drive restores the value; watch_hold sees the driven value
    overwritten and a plain write hold (confirmed by storable_json)."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("sampling")
    running, state = await _physics_running(call)
    if not running:
        return _check("sampling", state, None, None, False, "physics is not running: not driven")
    before = await _stored_scale(call, atom)
    if before is None:
        return _unreadable("sampling")
    start = float(before)
    sleep = ctx.get("sleep", asyncio.sleep)
    s = {"atom": atom, **SCALE}
    crest = start + 0.8 * SWING_AMPLITUDE
    trough = start - 0.8 * SWING_AMPLITUDE
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    started = False
    restored = False
    finished = False  # the checks ran to the end: only then is the settle worth measuring
    try:
        errors["still"], got["still"] = await call(
            "vam_core_watch", {"mode": "sample", **s, "seconds": 1}
        )
        errors["write"], _ = await call("vam_core_set_param", {**s, "value": start + HOLD_DELTA})
        errors["held"], got["held"] = await call(
            "vam_core_watch",
            {"mode": "hold", **s, "expected": start + HOLD_DELTA, "tolerance": 0.001, "frames": 20},
        )
        got["heldStored"] = await _stored_scale(call, atom)
        errors["unwrite"], _ = await call("vam_core_set_param", {**s, "value": start})
        errors["drive"], got["drive"] = await _drive_scale(call, s)
        started = (
            not errors["drive"]
            and isinstance(got["drive"], dict)
            and got["drive"].get("started") is True
        )
        if started:
            errors["moving"], got["moving"] = await call(
                "vam_core_watch", {"mode": "sample", **s, "seconds": SWING_WINDOW_S, "clock": "sim"}
            )
            errors["trough"], got["trough"] = await call(
                "vam_core_watch", {"mode": "until", **s, "op": "le", "value": trough, "seconds": 8}
            )
            errors["met"], got["met"] = await call(
                "vam_core_watch", {"mode": "until", **s, "op": "ge", "value": crest, "seconds": 8}
            )
            errors["unmet"], got["unmet"] = await call(
                "vam_core_watch",
                {"mode": "until", **s, "op": "ge", "value": start + 5.0, "seconds": UNMET_WINDOW_S},
            )
            errors["unsettled"], got["unsettled"] = await call(
                "vam_core_watch", {"mode": "stable", **s, "tolerance": 0.001, "seconds": 2}
            )
            errors["overwritten"], got["overwritten"] = await call(
                "vam_core_watch",
                {"mode": "hold", **s, "expected": start, "tolerance": 0.001, "frames": 20},
            )
        finished = True
    finally:
        try:
            errors["stop"], got["stop"] = await call("vam_core_motion", {"mode": "stop"})
            if started:
                restored, got["restoreStatus"] = await _await_restore(call, sleep)
            if restored and finished:
                # A short drive that ends ON ITS OWN while wait_until_stable watches from its
                # start: the value is certainly moving when the watch begins, so "stable" must
                # come from judging a trailing window. (Catching the stop's restore instead was a
                # race: live, it had sometimes finished before the first sample.)
                errors["settleDrive"], got["settleDrive"] = await call(
                    "vam_core_motion",
                    {
                        "mode": "start",
                        **s,
                        "profile": {"kind": "sine", "amplitude": SWING_AMPLITUDE, "hz": 1.0},
                        "seconds": SETTLE_DRIVE_S,
                    },
                )
                errors["settled"], got["settled"] = await call(
                    "vam_core_watch", {"mode": "stable", **s, "tolerance": 0.001, "seconds": 10}
                )
                restored, got["settleRestore"] = await _await_restore(call, sleep)
        finally:
            errors["putBack"], _ = await call("vam_core_set_param", {**s, "value": start})
    after = await _stored_scale(call, atom)

    still_range = _num(got.get("still"), "range")
    still_mean = _num(got.get("still"), "mean")
    swing = _num(got.get("moving"), "range")
    lo, hi = _num(got.get("moving"), "min"), _num(got.get("moving"), "max")
    met = got.get("met") if isinstance(got.get("met"), dict) else {}
    unmet = got.get("unmet") if isinstance(got.get("unmet"), dict) else {}
    reached = _num(met, "reachedValue")
    waited = _num(met, "secondsToMet")
    met_samples = _num(met, "samples")
    unmet_seconds = _num(unmet, "seconds")
    settled = got.get("settled") if isinstance(got.get("settled"), dict) else {}
    settled_range = _num(settled, "range")
    settled_at = _num(settled, "last")
    overwritten = got.get("overwritten") if isinstance(got.get("overwritten"), dict) else {}
    verdicts = {
        "sample": still_range is not None
        and still_range <= STILL_RANGE
        and still_mean is not None
        and abs(still_mean - start) <= STILL_RANGE
        and swing is not None
        and swing >= SWING_AMPLITUDE
        and lo is not None
        and hi is not None
        and lo >= start - SWING_AMPLITUDE - 0.01
        and hi <= start + SWING_AMPLITUDE + 0.01,
        "wait_until": met.get("met") is True
        and reached is not None
        and reached >= crest
        and waited is not None
        and waited > 0
        and met_samples is not None
        and met_samples >= 2
        and unmet.get("met") is False
        and unmet.get("timedOut") is True
        and unmet_seconds is not None
        and unmet_seconds >= 0.9 * UNMET_WINDOW_S,
        "wait_until_stable": isinstance(got.get("unsettled"), dict)
        and got["unsettled"].get("stable") is False
        and settled.get("stable") is True
        and settled_range is not None
        # It watched the short drive move the value, so "stable" judged a trailing window, not
        # the whole run.
        and settled_range >= SETTLE_SEEN
        and settled_at is not None
        and abs(settled_at - start) <= STILL_RANGE,
        "watch_hold": isinstance(got.get("held"), dict)
        and _flag(got["held"].get("held"))
        and _same(got.get("heldStored"), start + HOLD_DELTA)
        and _said_false(overwritten.get("held"))
        and (_num(overwritten, "badFrames") or 0) > 0,
        "putBack": restored and _same(after, start),
    }
    passed = started and not any(errors.values()) and all(verdicts.values())
    return _check(
        "sampling (sample, wait_until, wait_until_stable, watch_hold)",
        before,
        {"errors": errors},
        {"verdicts": verdicts, "replies": got, "after": after},
        passed,
        "a sine of known amplitude driven by vam_core_motion, and storable_json",
    )


#: G-036 (spec 2026-11-27 frame-trace): the trace's desktop acceptance, run as a smoke. The smoke
#: Cube's ROOT is driven (the archived ledger: a sprung limb controller achieves ~10% of a commanded
#: move, the root 100%) by a sine of known amplitude and frequency, and the trace must give both
#: back from the CSV -- an instrument validated against a value we set, not one it reports.
#: How long the trace runs, in SIMULATED seconds (G-044 review): the motion and `st` run on
#: simulated time, so at physicsSpeed 0.5 that is 8 wall seconds. MEASURED, not predicted: the
#: harness polls the motion's own `elapsed` (simulated seconds, MotionOps) until it reaches this,
#: or the motion stops, or TRACE_MAX_WALL_S of wall time pass. A physicsSpeed read up front would
#: often be stale by the frames family (the heartbeat pauses while the link is busy; review round
#: 2), and a missing reading would quietly have meant 4 wall seconds again.
TRACE_SIM_S = 4.0
TRACE_MAX_WALL_S = 20.0
#: The trace's own cap is the wall cap plus this, so the harness's stop is what ends the run (and
#: the check requires it: the stop must report stopReason "stopped"). Generous on purpose (review
#: round 5): the last poll, the stop's round trip and any stall on the shared link all come after
#: the wall cap, and the trace's rows are preallocated (FrameTraceOps), so a long cap costs
#: memory only (its limit is 300 s). 5 s would let a slow VaM's trace end itself.
TRACE_MAX_HEADROOM_S = 40
#: `seconds` is simulated time too (MotionOps), and outlasts TRACE_SIM_S.
TRACE_MOTION = {"amplitude": 0.15, "hz": 1.0, "seconds": 6.0}
TRACE_P2P_TOL_M = 0.03
TRACE_PERIOD_TOL_S = 0.1
TRACE_OFF_AXIS_M = 0.01
#: The trace's first pose against get_transform's reading of the same controller, before anything
#: moves: the independent check that the trace reads what it says it reads.
TRACE_START_AGREES_M = 0.001
TRACE_POLL_S = 0.2
#: How far the trace's simulated span may fall short of the motion's own `elapsed` (review round
#: 3). The trace starts before the motion and stops after the last status poll, so its `st` span
#: CONTAINS the motion's run; it is short of it only by the part of a frame not yet written (2
#: physics steps, 0.028 s at 72 Hz). One poll interval at real time is the allowance; a trace that
#: lost rows, or an `st` that under-reports, is short by far more. The span may be LONGER than
#: `elapsed` only by the time outside the kept reading (review rounds 5 and 6): the trace's start
#: to the motion's, and the start of the poll whose `elapsed` is kept to the stop (so polls that
#: erred after it count too). The harness MEASURES both on its wall clock, and they
#: bound the simulated time there (Unity caps Time.time's step per frame, so sim time never
#: outruns wall time at a time scale of 1; should a run ever show physicsSpeed above 1, its own
#: speed scales the allowance, tested at 1.5). An `elapsed` that under-reports, or a driver
#: that never ticks, leaves the span far longer than that.
TRACE_SIM_AGREES_S = 0.2
#: How far either way the cross-correlation searches for the target's lag, in rows.
TRACE_MAX_LAG_ROWS = 30


def _upward_crossings(t: list[float], x: list[float], centre: float) -> list[float]:
    """Times where x rises through centre, linearly interpolated between rows."""
    out = []
    for i in range(1, len(x)):
        a, b = x[i - 1] - centre, x[i] - centre
        if a < 0.0 <= b and b != a:
            out.append(t[i - 1] + (t[i] - t[i - 1]) * (-a / (b - a)))
    return out


def _lag_rows(src: list[float], tgt: list[float]) -> int | None:
    """The shift (rows) of tgt behind src with the highest correlation; None when either is flat."""
    n = len(src)
    ms, mt = sum(src) / n, sum(tgt) / n
    a = [v - ms for v in src]
    b = [v - mt for v in tgt]
    if not any(abs(v) > 1e-9 for v in a) or not any(abs(v) > 1e-9 for v in b):
        return None
    best, best_score = None, float("-inf")
    for lag in range(-TRACE_MAX_LAG_ROWS, TRACE_MAX_LAG_ROWS + 1):
        pairs = [(a[i], b[i + lag]) for i in range(n) if 0 <= i + lag < n]
        if len(pairs) < n // 2:
            continue
        score = sum(p * q for p, q in pairs) / len(pairs)
        if score > best_score:
            best, best_score = lag, score
    return best


def _period(clock: list[float], x: list[float], centre: float) -> float | None:
    """The mean time between upward crossings of centre, on `clock`; None with fewer than two."""
    ups = _upward_crossings(clock, x, centre)
    return (ups[-1] - ups[0]) / (len(ups) - 1) if len(ups) >= 2 else None


def _rises(clock: list[float]) -> bool:
    """Strictly rising: the wall clock `t` (a double Stopwatch), which every frame advances."""
    return all(clock[i] > clock[i - 1] for i in range(1, len(clock)))


def _advances(clock: list[float]) -> bool:
    """Never steps back, and rises over the run: the simulated clock `st`. Not strict on purpose
    (G-044 review): `st` is float32 Time.time, so after hours of uptime two fast frames can share
    one value (MotionOps keeps its own clock in a double for the same reason). A held row breaks
    no crossing, which interpolates on x; a step back would."""
    steady = all(clock[i] >= clock[i - 1] for i in range(1, len(clock)))
    return steady and clock[-1] > clock[0]


def trace_csv_summary(text: str) -> dict[str, Any]:
    """What a trace CSV shows: rows, the source's x peak-to-peak and period (upward crossings of
    its mid-line), its largest off-axis excursion, whether each clock moves forward, and the
    target's lag behind the source in rows. An unreadable figure is None, never 0 (the archived
    ledger: a reader that failed must not look like a legitimate zero). A file without the `st`
    column is unreadable as a whole: nothing falls back to the wall clock.

    G-044: the period is measured on `st`, the SIMULATED clock, because that is the clock
    vam_core_motion's sine runs on (MotionOps advances it by Time.fixedDeltaTime per physics tick)
    and `st` is Time.time (FrameTraceOps). `t` is the wall clock. With VaM's desktop defaults
    (physics 72 Hz, at most 2 steps a rendered frame) the simulation falls behind it below 36 fps,
    and a 1 Hz sine measured on `t` came out 1.157 s and 1.176 s live at ~31 fps. Reported beside
    it as context, not graded: that wall-clock period, `physicsSpeed` (simulated seconds per wall
    second over the run, the figure vam_health.runtime gives the same name) and `simSeconds` (the
    simulated time the run covered)."""
    rows = list(csv.DictReader(io.StringIO(text)))
    out: dict[str, Any] = {
        "rows": len(rows),
        "sxPeakToPeak": None,
        "offAxisM": None,
        "periodS": None,
        "periodWallS": None,
        "physicsSpeed": None,
        "simSeconds": None,
        "tRises": None,
        "stAdvances": None,
        "lagRows": None,
    }
    if len(rows) < 3:
        return out
    try:
        t = [float(r["t"]) for r in rows]
        st = [float(r["st"]) for r in rows]
        sx = [float(r["sx"]) for r in rows]
        sy = [float(r["sy"]) for r in rows]
        sz = [float(r["sz"]) for r in rows]
        tx = [float(r["tx"]) for r in rows]
    except (KeyError, TypeError, ValueError):
        return out
    lo, hi = min(sx), max(sx)
    centre = (lo + hi) / 2.0
    out["sxPeakToPeak"] = hi - lo
    out["offAxisM"] = max(max(abs(v - sy[0]) for v in sy), max(abs(v - sz[0]) for v in sz))
    out["tRises"] = _rises(t)
    out["stAdvances"] = _advances(st)
    out["periodS"] = _period(st, sx, centre)
    out["periodWallS"] = _period(t, sx, centre)
    out["simSeconds"] = st[-1] - st[0]
    wall = t[-1] - t[0]
    if wall > 0.0:
        out["physicsSpeed"] = out["simSeconds"] / wall
    out["lagRows"] = _lag_rows(sx, tx)
    return out


#: How many periods the MOTION must run (its own `elapsed`, not the trace's span, which also holds
#: the rest rows: review round 4) for the period to be graded at all (G-044 review). The period is
#: read from upward crossings; the sine starts at its centre, so the first one counted is at 1
#: period and the second at 2, and a quarter period more makes sure the second is in. The run
#: lasts TRACE_SIM_S of simulated time when it can, so only a VaM below TRACE_SIM_S /
#: TRACE_MAX_WALL_S (0.2) of real time is cut short by the wall cap, and only below ~0.11 does
#: that leave under 2.25 periods.
TRACE_MIN_PERIODS = 2.25
#: How many periods the motion must run for the sine's whole peak-to-peak to show: its crest is
#: at a quarter period and its trough at three quarters (review round 4). A capped run shorter
#: than that is held to what the sine must have shown by then (`_p2p_judged`, review round 5).
TRACE_P2P_PERIODS = 0.75
TRACE_CREST_PERIODS = 0.25
#: The poll count that goes with TRACE_MAX_WALL_S: a second cap for a clock that does not move
#: with the sleeps (a test's no-op sleep against the real clock would otherwise poll for 20 s).
TRACE_MAX_POLLS = round(TRACE_MAX_WALL_S / TRACE_POLL_S)
#: Why the trace run ended (`end` in the evidence). Only END_CAP can make a run CANNOT GRADE.
END_REACHED = "simulated time reached"
END_STOPPED = "motion stopped"
END_CAP = "wall cap"
END_NOT_STARTED = "not started"


def _p2p_judged(p2p: float | None, ran_periods: float | None) -> bool:
    """Whether the source's x peak-to-peak is what the commanded sine must have shown after the
    motion ran `ran_periods` periods: all of 2 x amplitude from TRACE_P2P_PERIODS on. Before that
    (only a capped, very slow run gets here) at least the amplitude once the crest has shown, and
    never more than 2 x amplitude (review round 5): a flat or oversized source is a defect however
    short the run. The trace's tail after the last poll only adds swing, never removes it."""
    if p2p is None or ran_periods is None:
        return False
    amp = TRACE_MOTION["amplitude"]
    if ran_periods >= TRACE_P2P_PERIODS:
        return abs(p2p - 2.0 * amp) < TRACE_P2P_TOL_M
    floor = amp if ran_periods >= TRACE_CREST_PERIODS else 0.0
    return floor - TRACE_P2P_TOL_M < p2p < 2.0 * amp + TRACE_P2P_TOL_M


def _trace_cannot_grade(summary: dict[str, Any], motion_elapsed: float | None) -> str | None:
    """Why a readable trace cannot be graded (it covered too little simulated time), or None.
    The caller asks only when every other clause passed AND the run ended on the wall cap with
    the motion still running (review round 3): a motion that stopped early, or a trace whose
    simulated span disagrees with the motion's own `elapsed` either way (review round 5), is a
    defect, never "VaM ran too slow". An unreadable trace is not "cannot grade" either: it fails
    as unreadable. The need is judged on the motion's own `elapsed` (review round 4):
    `simSeconds` also counts the rest rows before the motion starts (one round trip), so it is the
    trace's span, reported as context. The reason does not repeat the verdict: the key that holds
    it, and the console line, say it."""
    need = TRACE_MIN_PERIODS / TRACE_MOTION["hz"]
    if motion_elapsed is None or motion_elapsed >= need:
        return None
    span, speed = summary.get("simSeconds"), summary.get("physicsSpeed")
    spans = "an unknown" if span is None else f"{span:.2f}"
    rate = "unknown" if speed is None else f"{speed:.2g}"
    return (
        f"the trace spans {spans} simulated s (physicsSpeed {rate}) and the motion ran "
        f"{motion_elapsed:.2f} of {TRACE_SIM_S:g} simulated s in the {TRACE_MAX_WALL_S:g} wall s "
        f"cap, under the {need:g} s the period needs; VaM ran too slow (unfocused?), so the sine "
        "says nothing about the trace. Every clause the run could judge passed"
    )


@covers("vam_core_frames")
async def check_frames_trace(call: Call, ctx: dict[str, Any]) -> dict:
    """G-036: trace the smoke Cube's root against its body while vam_core_motion drives the root
    along x with a known sine, and recover the sine from the CSV: peak-to-peak 2 x amplitude,
    period 1/hz on the simulated clock `st` (the motion's own; G-044), nothing off the axis, t
    rising and st advancing. The run lasts until the motion's own `elapsed` reaches TRACE_SIM_S
    simulated seconds (capped at TRACE_MAX_WALL_S of wall time); a motion that stops before that
    fails the check, with its last status (and stopReason) in the evidence, and so does a trace
    that ended itself (its stop's stopReason is not "stopped", or it lost an endpoint). The
    trace's simulated span must agree with the motion's `elapsed` both ways (simAgrees): it
    covers it (a trace that lost rows, or an `st` that under-reports, does not) and exceeds it by
    no more than the wall time the harness measured outside the kept reading (an `elapsed` that
    under-reports, or a driver that never ticks, does). That time is the trace's start to the
    motion's plus the start of the poll whose `elapsed` is kept to the stop, so the evidence's
    `outsidePollsWallS` includes any failed polls after that one. The summary also reports the
    wall-clock period, physicsSpeed and simSeconds, so a run where VaM ran slow says so. A run
    the wall cap cut short of TRACE_MIN_PERIODS of motion while the motion was still running,
    with nothing else it could judge wrong and no period read wrong, CANNOT be graded:
    `gradeable` false, a result and not a failure (AGENTS evidence rule 8); under
    TRACE_P2P_PERIODS its peak-to-peak is held to what the sine must have shown by then. The
    trace's first pose must match get_transform's reading of the same controller taken just
    before (an independent reader). The trace starts BEFORE the motion so that first pose is
    still the rest pose. Both runs are stopped in a finally."""
    cube = _smoke_atom(ctx)
    if not cube:
        return _no_atom("frames trace")
    running, state = await _physics_running(call)
    if not running:
        return _check("frames trace", state, None, None, False, "physics is not running")
    sleep = ctx.get("sleep", asyncio.sleep)
    rest = await _handle(call, cube, "control")
    if rest is None:
        return _unreadable("frames trace")
    clock = ctx.get("clock", time.monotonic)
    err, start, m_err, m_start = True, None, True, None
    stop_err, stopped, polls, motion_elapsed = True, None, 0, None
    last_motion: Any = None
    end = END_NOT_STARTED
    # The wall cap counts from before the trace starts (review round 5), so the trace's own
    # maxSeconds, counted from its start, always has the whole headroom after the cap.
    t_start = clock()
    deadline = t_start + TRACE_MAX_WALL_S
    t_motion = t_read = t_stop = t_start
    try:
        err, start = await call(
            "vam_core_frames",
            {
                "mode": "start",
                "maxSeconds": math.ceil(TRACE_MAX_WALL_S) + TRACE_MAX_HEADROOM_S,
                "trace": {"source": f"{cube}:control", "target": f"{cube}:object"},
            },
        )
        if not err:
            m_err, m_start = await call(
                "vam_core_motion",
                {
                    "mode": "start",
                    "atom": cube,
                    "controller": "control",
                    "axis": {"x": 1.0, "y": 0.0, "z": 0.0},
                    "profile": {
                        "kind": "sine",
                        "amplitude": TRACE_MOTION["amplitude"],
                        "hz": TRACE_MOTION["hz"],
                    },
                    "seconds": TRACE_MOTION["seconds"],
                },
            )
        t_motion = t_read = clock()
        if not m_err:
            end = END_CAP  # unless a poll below says otherwise
        while not m_err and polls < TRACE_MAX_POLLS:
            now = clock()
            if now >= deadline:
                break
            await sleep(TRACE_POLL_S)
            polls += 1
            await call("vam_core_frames", {"mode": "status"})
            _, motion = await call("vam_core_motion", {"mode": "status"})
            if isinstance(motion, dict):
                last_motion = motion
            # The last READABLE reading: one status call that errs does not forget the run.
            elapsed = _num(motion, "elapsed")
            if elapsed is not None:
                motion_elapsed = elapsed
                # The poll whose reading is kept began here; the tail is measured from it
                # (review round 6), so polls that erred after it count as outside time.
                t_read = now
            if elapsed is not None and elapsed >= TRACE_SIM_S:
                end = END_REACHED
                break
            if isinstance(motion, dict) and motion.get("running") is False:
                end = END_STOPPED
                break
    finally:
        stop_err, stopped = await call("vam_core_frames", {"mode": "stop"})
        t_stop = clock()
        await call("vam_core_motion", {"mode": "stop"})
    # The wall time the trace ran outside the motion's kept reading: its start to the motion's,
    # and the start of the poll whose `elapsed` is kept to the stop (review rounds 5 and 6).
    # Measured, so a stall or a run of failed polls there widens the allowance by itself.
    outside = (t_motion - t_start) + (t_stop - t_read)
    if not m_err:
        await _await_restore(call, sleep)
    trace = stopped.get("trace") if isinstance(stopped, dict) else None
    trace = trace if isinstance(trace, dict) else {}
    first = start.get("trace", {}).get("sourceStart") if isinstance(start, dict) else None
    summary: dict[str, Any] = {}
    path = trace.get("absolutePath")
    if isinstance(path, str) and Path(path).is_file():
        summary = trace_csv_summary(Path(path).read_text(encoding="utf-8"))
    p2p, period, off = summary.get("sxPeakToPeak"), summary.get("periodS"), summary.get("offAxisM")
    span, speed = summary.get("simSeconds"), summary.get("physicsSpeed")
    # The trace and the motion agree on how much simulated time passed (reviews rounds 3 and 5):
    # the span covers the motion's run (it starts before it and stops after the kept reading),
    # and exceeds it only by the time outside that reading, which is at most that much wall time.
    beyond = outside * max(1.0, speed if speed is not None else 1.0)
    sim_agrees = (
        motion_elapsed is not None
        and span is not None
        and span >= motion_elapsed - TRACE_SIM_AGREES_S
        and span <= motion_elapsed + TRACE_SIM_AGREES_S + beyond
    )
    ran = None if motion_elapsed is None else motion_elapsed * TRACE_MOTION["hz"]
    # Every clause a short run cannot explain; the period is graded below.
    others = (
        not err
        and not m_err
        and not stop_err
        # The harness's stop ended the trace, not a cap, a capacity, an error or a lost endpoint
        # (FrameOps / FrameTraceOps; review round 4): a run that ended itself is a defect.
        and isinstance(stopped, dict)
        and str(stopped.get("stopReason", "")) == "stopped"
        and "lost" not in trace
        # The motion ran as commanded: it outlasts TRACE_SIM_S, so stopping first is a defect.
        and end != END_STOPPED
        and sim_agrees
        and str(trace.get("written", "")).lower() == "true"
        and _gap(_vec(first), rest) < TRACE_START_AGREES_M
        and _p2p_judged(p2p, ran)
        and off is not None
        and off < TRACE_OFF_AXIS_M
        and summary.get("tRises") is True
        # The period's own clock: a sim clock that steps back or never moves makes it meaningless.
        and summary.get("stAdvances") is True
    )
    # The peak-to-peak is judged in `others`: a run that is graded at all ran past
    # TRACE_P2P_PERIODS (it reached TRACE_SIM_S, or the cap left it over TRACE_MIN_PERIODS), so
    # there it is held to the whole 2 x amplitude.
    period_ok = period is not None and abs(period - 1.0 / TRACE_MOTION["hz"]) < TRACE_PERIOD_TOL_S
    passed = others and period_ok
    # A period that WAS read and is wrong is a defect, however short the run (review round 6):
    # from TRACE_P2P_PERIODS on the mid-line is right, so a correct sine's crossings read ~1/hz
    # even from one period's worth. Only a missing period, or a right one from too short a run,
    # can be CANNOT GRADE.
    period_unjudged = period is None or period_ok
    # Pre-registered null outcome (AGENTS evidence rule 8): a result, not a failure, so it is
    # `gradeable` false and does not fail the run (run_verdict). Only when nothing else failed
    # and the wall cap, not the motion, ended a run still short of TRACE_SIM_S: a real defect
    # never reads as "VaM ran too slow" (review rounds 2, 3 and 6). `end == END_CAP` is belt and
    # braces, so the sweep has no mutant for it (one would be equivalent): `others` already rules
    # out a stopped motion and one that never started, and a run that reached TRACE_SIM_S ran
    # more than TRACE_MIN_PERIODS.
    cannot_grade = (
        _trace_cannot_grade(summary, motion_elapsed)
        if others and period_unjudged and end == END_CAP
        else None
    )
    result = _check(
        "frames trace (a known sine, recovered from the CSV)",
        {"rest": rest},
        {
            "start": start,
            "motion": m_start,
            "stop": stopped,
            "polls": polls,
            "end": end,
            "motionElapsedS": motion_elapsed,
            "outsidePollsWallS": round(outside, 3),
            "lastMotion": last_motion,
        },
        {
            "summary": summary,
            "sourceStart": first,
            "simAgrees": sim_agrees,
            "cannotGrade": cannot_grade,
        },
        passed and cannot_grade is None,
        "the trace CSV on disk against the commanded sine and get_transform",
    )
    result["gradeable"] = cannot_grade is None
    return result


#: The sampling family in run order (needs the smoke Cube and running physics). G-036: the trace
#: check drives the Cube too.
SAMPLING_CHECKS = [check_sampling, check_frames_trace]
#: Spec 2026-11-20 frame-stats: needs no atom and no running physics, so a family of its own.
FRAMES_CHECKS = [check_frames]


@covers("vam_core_capture", modes={"vam_core_capture": ("view",)})
async def check_screenshot(call: Call, ctx: dict[str, Any]) -> dict:
    target = Path(ctx["vam_root"]) / "Saves" / "vam_mcp_smoke" / "smoke.jpg"
    if target.exists():
        target.unlink()
    before = {"exists": target.exists()}
    err, action = await call("vam_core_capture", {"mode": "view", "path": str(target)})
    after = {"exists": target.exists(), "bytes": target.stat().st_size if target.exists() else 0}
    blank = isinstance(action, dict) and str(action.get("blankFrame", "")).lower() == "true"
    passed = (not err) and after["exists"] and after["bytes"] > 1000 and not blank
    return _check("screenshot", before, action, after, passed, "the file on disk + blankFrame")


@covers("vam_core_remove_atom", "vam_core_remove_atom_commit")
async def check_remove_atom(call: Call, ctx: dict[str, Any]) -> dict:
    atom = ctx.get("atom") or SMOKE_ATOM
    _, before = await call("vam_core_list_atoms", {"keyword": SMOKE_ATOM})
    err, preview = await call("vam_core_remove_atom", {"atom": atom})
    token = preview.get("commit_token", "") if isinstance(preview, dict) else ""
    err2, action = await call("vam_core_remove_atom_commit", {"atom": atom, "commit_token": token})
    _, after = await call("vam_core_list_atoms", {"keyword": SMOKE_ATOM})
    passed = not err and not err2 and atom in _atom_uids(before) and atom not in _atom_uids(after)
    return _check("remove_atom (two-call)", before, action, after, passed, "list_atoms (fresh)")


# --- content family: the index, packages, wearing, morphs and looks ------------------------------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-content-2026-11-16.json); reworked
# after review (vam-mcp-content-review-2026-11-16.md). Runs on the smoke Person, in WHATEVER scene
# the user has open (beside their own Persons), before the smoke Person is removed. wear_item
# refuses a stock item name (it needs a full addressed path), so the item is a PACKAGED clothing
# item of the smoke Person's gender (read from its character) from vam_find_content -- only one
# whose package FILE on disk holds it (the .var zip is the independent observer) and that needs no
# mount, so no user package state changes. Worn-ness is judged by the Person's own `clothing:<uid>`
# toggle on the geometry storable (get_param), which exists only once the item is in that Person's
# catalog, and by worn_items. Every mount_package names the smoke Person, so no other Person's
# catalog is rebuilt, and never names a path its installed package lacks (that makes the bridge
# re-register the user's package). Everything put on is taken off, every morph is put back, and the
# look preset (a timestamped name, refused if it exists) is deleted with any thumbnail beside it.

#: A search no installed item can match: vam_find_content must find nothing.
NO_SUCH_CONTENT = "zz-no-such-smoke-content-qx"
#: How many indexed items to try before giving up on finding one whose .var holds it.
CONTENT_SCAN = 50
#: A package that is not installed: mount_package must refuse it as item_missing.
NO_SUCH_PACKAGE = "Nobody.NoSuchSmokePackage.1"
#: find_morphs query: built-in breast morphs exist on every Person.
MORPH_QUERY = "breast"
#: The morph is moved by this much (inside its range), then put back.
MORPH_STEP = 0.5
#: A preset loads over several frames: read back up to this many times, a second apart.
PRESET_READS = 10
#: Pages of describe_package to read before calling the listing endless.
DESCRIBE_PAGES = 100
#: A first wear can take ~15 s to load the mesh (live); wear_item suggests 30.
WEAR_TIMEOUT_S = 30
APPEARANCE_DIR = "Custom/Atom/Person/Appearance"


def _var_file(ctx: dict[str, Any], package: str) -> Path | None:
    """The package's .var under AddonPackages (any depth); None when it is not there. The name is
    matched literally: package names can hold glob characters ("Nial.[Scenes]_...")."""
    cache = ctx.setdefault("var_files", {})
    if package not in cache:
        root = _file(ctx, "AddonPackages")
        pattern = glob.escape(f"{package}.var")
        found = next(iter(root.rglob(pattern)), None) if root.is_dir() else None
        cache[package] = found
    found_path: Path | None = cache[package]
    return found_path


def _var_holds(ctx: dict[str, Any], ref: str) -> bool:
    """Whether the package file on disk holds the item `ref` (Creator.Pkg.N:/inner/path)."""
    package, sep, inner = ref.partition(":/")
    path = _var_file(ctx, package) if sep else None
    if path is None:
        return False
    try:
        with zipfile.ZipFile(path) as z:
            return inner in z.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def _content_item(ctx: dict[str, Any]) -> str:
    return str(ctx.get("content_item") or "")


def _no_item(name: str) -> dict:
    return _check(
        name, None, None, None, False, "no installed item (check_find_content found none)"
    )


async def _person_gender(call: Call, person: str) -> str:
    """ "male" when the Person's character is a Male one (VaM's stock names say so), else "female"
    (VaM's default; a custom character name says nothing, and a wrong guess FAILs the wear)."""
    if not person:
        return "female"
    err, character = await call(
        "vam_core_get_param",
        {"atom": person, "storable": "geometry", "param": "characterSelection"},
    )
    return "male" if not err and str(character).lower().startswith("male") else "female"


async def _described(call: Call, package: str, ref: str) -> tuple[bool, bool]:
    """(readable, listed): whether describe_package lists `ref`, paging through every item."""
    offset = 0
    for _ in range(DESCRIBE_PAGES):
        err, reply = await call(
            "vam_describe_package",
            {"package": package, "kind": "clothing", "limit": 200, "offset": offset},
        )
        items = reply.get("items") if isinstance(reply, dict) and not err else None
        if not isinstance(items, list):
            return False, False
        if any(isinstance(i, dict) and i.get("ref") == ref for i in items):
            return True, True
        offset += len(items)
        total = _num(reply, "totalItems")
        if not items or total is None or offset >= total:
            return True, False
    return False, False  # a listing that never ends is not a listing


@covers("vam_find_content", "vam_describe_package")
async def check_find_content(call: Call, ctx: dict[str, Any]) -> dict:
    """Find installed clothing of the smoke Person's gender: the item chosen must be one whose
    package FILE on disk holds it and that needs no mount, and describe_package must list it. A
    search nothing can match must find nothing."""
    gender = await _person_gender(call, _smoke_person(ctx))
    err, found = await call(
        "vam_find_content",
        {"kind": "clothing", "gender": gender, "addressableOnly": True, "limit": CONTENT_SCAN},
    )
    items = found.get("items") if isinstance(found, dict) and not err else None
    if not isinstance(items, list):
        return _unreadable("find_content + describe_package")
    chosen = next(
        (
            i
            for i in items
            if isinstance(i, dict)
            and i.get("wearable") is True
            and i.get("needsMount") is False
            and _var_holds(ctx, str(i.get("ref", "")))
        ),
        None,
    )
    ref = str(chosen.get("ref")) if chosen else ""
    package = str(chosen.get("package")) if chosen else ""
    _, miss = await call(
        "vam_find_content", {"kind": "clothing", "keyword": NO_SUCH_CONTENT, "limit": 5}
    )
    described = await _described(call, package, ref) if chosen else (False, False)
    # Not separate clauses: with no item chosen, `described` is (False, False); an error reply is
    # a message with no `total`. Both already fail below.
    passed = _num(miss, "total") == 0 and described == (True, True)
    if passed:
        ctx["content_item"] = ref
        ctx["content_package"] = package
    return _check(
        "find_content + describe_package",
        {"gender": gender},
        {"total": found.get("total"), "chosen": chosen, "noMatch": miss},
        {"inPackageFile": bool(chosen), "describeLists": described[1]},
        passed,
        "the package's .var on disk, and describe_package",
    )


@covers("vam_core_mount_package")
async def check_mount_package(call: Call, ctx: dict[str, Any]) -> dict:
    """mount_package, scoped to the smoke Person: the item its package file holds must resolve to
    that very uid, completely, and the Person's own toggle for it must then be readable (the item
    is in its catalog). A package that is not installed must be refused as item_missing. NOT
    exercised: mounting a package that was not mounted (the item's package is already enabled, so
    no user package state changes)."""
    person, ref = _smoke_person(ctx), _content_item(ctx)
    package = str(ctx.get("content_package") or "")
    if not person:
        return _no_person("mount_package")
    if not ref:
        return _no_item("mount_package")
    err, real = await call(
        "vam_core_mount_package",
        {"package": package, "verifyItem": ref, "kind": "clothing", "atom": person},
    )
    toggle = await _toggle(call, person, ref)
    _, missing = await call(
        "vam_core_mount_package",
        {
            "package": NO_SUCH_PACKAGE,
            "verifyItem": f"{NO_SUCH_PACKAGE}:/Custom/Clothing/x.vam",
            "kind": "clothing",
            "atom": person,
            "timeout": 3,
        },
    )
    reply = real if isinstance(real, dict) else {}
    # With verifyItem, `mounted` is the bridge's "the item resolved on a Person's catalog";
    # `verifiedByItem` only says verifyItem was passed, so it is not read.
    passed = (
        not err
        and _flag(reply.get("mounted"))
        and reply.get("resolvedUid") == ref
        and _flag(reply.get("complete"))
        and toggle is not None
        # Only an error reply carries a "[category" prefix, so this is also "it was refused".
        and "[item_missing" in str(missing)
    )
    return _check(
        "mount_package (verifyItem)",
        {"item": ref},
        {"real": real, "missing": missing},
        {"toggleReadable": toggle is not None},
        passed,
        "the item's toggle on the smoke Person, and the not-installed refusal's category",
    )


async def _toggle(call: Call, atom: str, uid: str, kind: str = "clothing") -> bool | None:
    """The Person's own on/off toggle for an item (geometry `clothing:<uid>`); None if unread."""
    err, value = await call(
        "vam_core_get_param", {"atom": atom, "storable": "geometry", "param": f"{kind}:{uid}"}
    )
    if err or not (value is True or value is False or str(value).lower() in ("true", "false")):
        return None
    return _flag(value)


async def _worn_uids(call: Call, atom: str) -> dict[str, str] | None:
    """uid -> kind for what worn_items says is on; None when unreadable."""
    err, reply = await call("vam_core_worn_items", {"atom": atom})
    items = reply.get("items") if isinstance(reply, dict) and not err else None
    if not isinstance(items, list):
        return None
    return {str(i.get("uid")): str(i.get("kind")) for i in items if isinstance(i, dict)}


async def _storables_exist(call: Call, atom: str, storables: Any) -> bool:
    """Every storable the reply names exists on the atom (describe_atom can read it). An empty
    list claims nothing, so there is nothing to confirm (an item can have no material storable);
    a reply without the list at all is not the shape wear_item sends, so False."""
    if not isinstance(storables, list):
        return False
    for sid in storables:
        err, _ = await call("vam_core_describe_atom", {"atom": atom, "storable": str(sid)})
        if err:
            return False
    return True


@covers("vam_core_wear", "vam_core_worn_items", modes={"vam_core_wear": ("item",)})
async def check_wear_item(call: Call, ctx: dict[str, Any]) -> dict:
    """Put the item on: wear (mode item) must say worn, the storables it names must exist on the
    Person, the Person's own toggle must read on and worn_items must list it. Take it off: the
    toggle must read off and worn_items must not list it. Taken off in a finally."""
    person, ref = _smoke_person(ctx), _content_item(ctx)
    if not person:
        return _no_person("wear item + worn_items")
    if not ref:
        return _no_item("wear item + worn_items")
    before = await _worn_uids(call, person)
    if before is None or ref in before:
        return _unreadable("wear item + worn_items")
    errors: dict[str, bool] = {}
    worn_now: Any = None
    try:
        errors["wear"], action = await call(
            "vam_core_wear",
            {"mode": "item", "atom": person, "item": ref, "timeout": WEAR_TIMEOUT_S},
        )
        reply = action if isinstance(action, dict) else {}
        subs = await _storables_exist(call, person, reply.get("subStorables"))
        on = await _toggle(call, person, ref)
        listed_on = await _worn_uids(call, person)
        errors["remove"], _ = await call(
            "vam_core_wear", {"mode": "item", "atom": person, "item": ref, "worn": False}
        )
        off = await _toggle(call, person, ref)
        worn_now = await _worn_uids(call, person)
    finally:
        if worn_now is None or ref in worn_now:
            await call(
                "vam_core_wear", {"mode": "item", "atom": person, "item": ref, "worn": False}
            )
    passed = (
        not any(errors.values())
        and _flag(reply.get("worn"))  # the tool's own claim must agree with the observers
        and subs
        and on is True
        and listed_on is not None
        and ref in listed_on
        and off is False
        and worn_now is not None
        and ref not in worn_now
    )
    return _check(
        "wear item + worn_items",
        sorted(before),
        action,
        {"toggleOn": on, "toggleOff": off, "listedOn": ref in (listed_on or {}), "subs": subs},
        passed,
        "the Person's geometry clothing toggle (get_param), worn_items, and describe_atom",
    )


def _morph_target(value: float, lo: float, hi: float) -> float | None:
    """Where to move a morph by MORPH_STEP inside [lo, hi]: up if there is room, else down; None
    when there is room neither way (VaM would clamp the write)."""
    if value + MORPH_STEP <= hi:
        return value + MORPH_STEP
    if value - MORPH_STEP >= lo:
        return value - MORPH_STEP
    return None


def _pick_morph(rows: list[Any]) -> dict | None:
    """A settable morph that is not a pose control, with room to move MORPH_STEP from its value."""
    for m in rows:
        # Every field arrives as a string ("false" is truthy): read flags with _flag.
        if not isinstance(m, dict) or not _flag(m.get("settable")) or _flag(m.get("poseControl")):
            continue
        try:
            value, lo, hi = float(m["value"]), float(m["min"]), float(m["max"])
        except (KeyError, TypeError, ValueError):
            continue
        if _morph_target(value, lo, hi) is not None:
            return m
    return None


async def _morph_value(call: Call, atom: str, morph: dict) -> float | None:
    """find_morphs' own reading of one morph: queried by its display name (exact), and the row
    taken by UID, because display names are not unique. None when unreadable."""
    err, reply = await call(
        "vam_core_find_morphs",
        {"atom": atom, "keyword": str(morph.get("displayName")), "exact": True},
    )
    rows = reply.get("morphs") if isinstance(reply, dict) and not err else None
    uid = morph.get("uid")
    row = next((m for m in rows or [] if isinstance(m, dict) and m.get("uid") == uid), None)
    try:
        return float(row["value"]) if row else None
    except (TypeError, ValueError):
        return None


async def _param_value(call: Call, atom: str, param: str) -> float | None:
    err, value = await call(
        "vam_core_get_param", {"atom": atom, "storable": "geometry", "param": param}
    )
    try:
        return None if err else float(value)
    except (TypeError, ValueError):
        return None


@covers("vam_core_find_morphs")
async def check_find_morphs(call: Call, ctx: dict[str, Any]) -> dict:
    """find_morphs must name a morph's param and read its value as get_param does, before and after
    a set_param moves it. The morph is put back in a finally."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("find_morphs")
    err, found = await call("vam_core_find_morphs", {"atom": person, "keyword": MORPH_QUERY})
    morph = _pick_morph(found.get("morphs") or []) if isinstance(found, dict) and not err else None
    if morph is None:
        return _unreadable("find_morphs")
    uid, param = str(morph.get("uid")), str(morph.get("paramName"))
    start = await _param_value(call, person, param)
    listed = await _morph_value(call, person, morph)
    target = (
        _morph_target(start, float(morph["min"]), float(morph["max"]))
        if start is not None
        else None
    )
    if start is None or target is None:
        return _unreadable("find_morphs")
    after: dict[str, Any] = {}
    try:
        set_err, _ = await call(
            "vam_core_set_param",
            {"atom": person, "storable": "geometry", "param": param, "value": target},
        )
        after["param"] = await _param_value(call, person, param)
        after["found"] = await _morph_value(call, person, morph)
    finally:
        back_err, _ = await call(
            "vam_core_set_param",
            {"atom": person, "storable": "geometry", "param": param, "value": start},
        )
    back = await _param_value(call, person, param)
    passed = (
        _same(listed, start)
        and not set_err
        and _same(after["param"], target)
        and _same(after["found"], target)
        and not back_err
        and _same(back, start)
    )
    return _check(
        "find_morphs (agrees with get_param)",
        {"morph": uid, "param": param, "get_param": start, "find_morphs": listed},
        {"set": target},
        {**after, "putBack": back},
        passed,
        "get_param on the param find_morphs names",
    )


@covers(
    "vam_core_save",
    "vam_core_wear",
    "vam_core_apply_preset",
    modes={"vam_core_wear": ("remove_all",), "vam_core_save": ("look",)},
)
async def check_look_round_trip(call: Call, ctx: dict[str, Any]) -> dict:
    """Put the known item on, save the Person's look (the reply must name the expected .vap, the
    file must name every worn clothing item; a second save of the same name must be refused), strip
    their clothing (each item the strip removed must read off), apply the preset (each must read on
    again). Judged on what the strip could remove (a locked item stays on, and is skipped). The item
    is taken off and the preset (and any thumbnail) deleted in a finally."""
    person, ref = _smoke_person(ctx), _content_item(ctx)
    if not person:
        return _no_person("save_look + wear remove_all + apply_preset")
    if not ref:
        return _no_item("save_look + wear remove_all + apply_preset")
    name = f"vam_mcp_smoke_{_stamp(ctx)}"
    rel = f"{APPEARANCE_DIR}/Preset_{name}.vap"
    if _file(ctx, rel).exists():
        return _check(
            "save_look + wear remove_all + apply_preset",
            rel,
            None,
            None,
            False,
            "a preset of that name exists: not touched",
        )
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    stripped: dict[str, bool | None] = {}
    restored: dict[str, bool | None] = {}
    saved_ids: set[str] = set()
    clothing: list[str] = []
    before: dict[str, bool | None] = {}
    again_err = False
    try:
        errors["wear"], _ = await call(
            "vam_core_wear",
            {"mode": "item", "atom": person, "item": ref, "timeout": WEAR_TIMEOUT_S},
        )
        worn = await _worn_uids(call, person)
        clothing = sorted(u for u, k in (worn or {}).items() if k == "clothing")
        before = {u: await _toggle(call, person, u) for u in clothing}
        # The observer must see the clothing ON before anything is stripped, or a strip could
        # never be confirmed as put back.
        if ref in clothing and all(v is True for v in before.values()):
            errors["save"], got["save"] = await call(
                "vam_core_save", {"mode": "look", "atom": person, "name": name, "thumbnail": False}
            )
            again_err, got["saveAgain"] = await call(
                "vam_core_save", {"mode": "look", "atom": person, "name": name, "thumbnail": False}
            )
            doc = _read_json(_file(ctx, rel))
            saved_ids = {
                str(c.get("id"))
                for st in (doc.get("storables") or [] if isinstance(doc, dict) else [])
                if isinstance(st, dict) and st.get("id") == "geometry"
                for c in st.get("clothing") or []
                if isinstance(c, dict)
            }
            save = got["save"] if isinstance(got["save"], dict) else {}
            if not errors["save"] and save.get("preset") == rel and set(clothing) <= saved_ids:
                # includeNonReal: the item put on can be a decal-like "non-real" clothing item,
                # which the strip otherwise leaves on (live). Safe: it is the smoke Person.
                errors["strip"], got["strip"] = await call(
                    "vam_core_wear",
                    {
                        "mode": "remove_all",
                        "atom": person,
                        "kind": "clothing",
                        "includeNonReal": True,
                    },
                )
                strip = got["strip"] if isinstance(got["strip"], dict) else {}
                kept = {  # locked: stays on. Live, each row is an object {uid, ...}.
                    str(row.get("uid")) if isinstance(row, dict) else str(row)
                    for row in strip.get("stillWorn") or []
                }
                judged = [u for u in clothing if u not in kept]
                stripped = {u: await _toggle(call, person, u) for u in judged}
                errors["apply"], got["apply"] = await call(
                    "vam_core_apply_preset", {"atom": person, "path": rel}
                )
                sleep = ctx.get("sleep", asyncio.sleep)
                for _ in range(PRESET_READS):
                    restored = {u: await _toggle(call, person, u) for u in judged}
                    if all(v is True for v in restored.values()):
                        break
                    await sleep(1.0)
    finally:
        await call("vam_core_wear", {"mode": "item", "atom": person, "item": ref, "worn": False})
        for suffix in (".vap", ".jpg"):
            path = _file(ctx, f"{APPEARANCE_DIR}/Preset_{name}{suffix}")
            if path.exists():
                path.unlink()
    refused = again_err and "[precondition_failed" in str(got.get("saveAgain"))
    # The strip (and so `stripped` and `restored`) only ran when the save named the expected .vap
    # and the file named every worn item, so a `stripped` holding the item says all of that.
    passed = (
        not any(errors.values())
        and refused
        and ref in stripped
        and all(v is False for v in stripped.values())
        and all(v is True for v in restored.values())
    )
    return _check(
        "save_look + wear remove_all + apply_preset",
        {"clothing": clothing, "toggles": before},
        {"errors": errors, "replies": got},
        {"inPreset": sorted(saved_ids), "stripped": stripped, "restored": restored},
        passed,
        "the .vap on disk, and the Person's geometry clothing toggles",
    )


@covers("vam_core_overwrite_look", "vam_core_overwrite_look_commit")
async def check_overwrite_look(call: Call, ctx: dict[str, Any]) -> dict:
    """Refusal audit phase 6b (#63): save a smoke look, then replace it through the two-call
    overwrite: the reply's movedAside must exist under Saves/vam_mcp/replaced/ holding the OLD
    file's bytes, and the preset must be rewritten. Both files are deleted in a finally."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("overwrite_look")
    name = f"vam_mcp_smoke_ow_{_stamp(ctx)}"
    rel = f"{APPEARANCE_DIR}/Preset_{name}.vap"
    if (_file(ctx, rel)).exists():  # never touch a preset this run did not make
        return _check("overwrite_look", rel, None, None, False, "a preset of that name exists")
    aside = ""
    try:
        save_err, _ = await call(
            "vam_core_save", {"mode": "look", "atom": person, "name": name, "thumbnail": False}
        )
        old = _file(ctx, rel).read_bytes() if _file(ctx, rel).exists() else b""
        err, action = await _two_call(
            call, "vam_core_overwrite_look", {"atom": person, "name": name, "thumbnail": False}
        )
        aside = str(action.get("movedAside") or "") if isinstance(action, dict) else ""
        kept = _file(ctx, aside).read_bytes() if aside and _file(ctx, aside).exists() else None
        passed = (
            not save_err
            and bool(old)
            and not err
            and aside.startswith("Saves/vam_mcp/replaced/")
            and kept == old
            and _file(ctx, rel).exists()
        )
        return _check(
            "overwrite_look (two-call)",
            {"saved": bool(old)},
            action,
            {"asideHoldsTheOld": kept == old},
            passed,
            "the preset file and the replaced/ copy on disk",
        )
    finally:
        for leftover in (rel, rel[:-4] + ".jpg", aside):
            if leftover:
                with contextlib.suppress(OSError):
                    _file(ctx, leftover).unlink()


#: The content family in run order (needs the smoke Person; runs before it is removed).
CONTENT_CHECKS = [
    check_find_content,
    check_mount_package,
    check_wear_item,
    check_find_morphs,
    check_look_round_trip,
    check_overwrite_look,
]


# --- plugins family: add, list, keybindings, reload, remove --------------------------------------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-plugins-2026-11-16.json). The harness
# installs its OWN plugin -- tests/fixtures/vam/VamMcpSmokePlugin.cs, copied to PLUGIN_DIR with its
# build number filled in -- and hosts it on the smoke Cube, so nothing of the user's is loaded or
# changed. A plugin is judged by its own param read through get_param: the param's NAME carries the
# build, so a reload is proven by the new name appearing and the old one going -- read before the
# reload too, so the reload (not the file write) is what swapped it. The keybinding is judged by
# the count it bumps. PLUGIN_DIR is ours: a folder there holding anything else is never touched,
# and the remove check deletes our file and the folder at the end, after removing the plugin, even
# when an earlier check failed or raised. (An interrupted run -- Ctrl-C -- leaves the plugin on the
# smoke Cube and the folder behind, as it leaves the Cube itself; the next run reuses the folder.)
# The deliberately broken source puts ONE compile error for VamMcpSmokePlugin.cs in VaM's log, and
# the vam_log check has the plugin write one "vam_mcp smoke log <random>" line to each of VaM's
# Message Log and Error Log (the plugin's own smokeLog / smokeLogError actions).

PLUGIN_DIR = "Custom/Scripts/vam_mcp_smoke"
PLUGIN_FILE = "VamMcpSmokePlugin.cs"
PLUGIN_URL = f"{PLUGIN_DIR}/{PLUGIN_FILE}"
#: The fixture source, valid C# as committed; BUILD_LINE in it is replaced by the build number.
PLUGIN_SOURCE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "vam" / PLUGIN_FILE
#: The plugin's storable is "<plugin uid>" + this (live: plugin#0_VamMcpSmoke.VamMcpSmokePlugin).
PLUGIN_STORABLE_SUFFIX = "_VamMcpSmoke.VamMcpSmokePlugin"
#: The one command the plugin publishes through the Keybindings protocol.
PLUGIN_COMMAND = "vam_mcp smoke bump"
#: A source that cannot compile: the reload must fail, and say so.
BROKEN_SOURCE = "this is not C# at all {\n"
BUILD_LINE = "const int Build = 0;"
#: Seconds reload_plugin may wait for a recompile.
RELOAD_TIMEOUT_S = 10
#: A broken source is reported as soon as the wait ends: no reason to wait long for it.
BROKEN_RELOAD_TIMEOUT_S = 3


def _folder_ours(ctx: dict[str, Any], folder_rel: str, file_name: str) -> bool:
    """The harness's own script folder is absent, or holds nothing but its one file."""
    folder = _file(ctx, folder_rel)
    if not folder.exists():
        return True
    return folder.is_dir() and all(p.name == file_name for p in folder.iterdir())


def _remove_owned_dir(ctx: dict[str, Any], folder_rel: str, file_name: str) -> None:
    """Delete the harness's one file and its folder -- only when the folder holds nothing else."""
    if not _folder_ours(ctx, folder_rel, file_name):
        return
    target = _file(ctx, f"{folder_rel}/{file_name}")
    if target.exists():
        target.unlink()
    folder = _file(ctx, folder_rel)
    if folder.is_dir():
        folder.rmdir()


def _plugin_folder_ours(ctx: dict[str, Any]) -> bool:
    return _folder_ours(ctx, PLUGIN_DIR, PLUGIN_FILE)


def _write_plugin(ctx: dict[str, Any], build: int) -> bool:
    """Install the fixture plugin as build `build`; False (nothing written) if the folder is not
    ours or the fixture cannot be read."""
    if not _plugin_folder_ours(ctx):
        return False
    try:
        source = PLUGIN_SOURCE.read_text(encoding="utf-8")
    except OSError:
        return False
    if source.count(BUILD_LINE) != 1:
        return False
    return _write_plugin_text(ctx, source.replace(BUILD_LINE, f"const int Build = {build};"))


def _write_plugin_text(ctx: dict[str, Any], text: str) -> bool:
    if not _plugin_folder_ours(ctx):
        return False
    target = _file(ctx, PLUGIN_URL)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return True


def _remove_plugin_dir(ctx: dict[str, Any]) -> None:
    _remove_owned_dir(ctx, PLUGIN_DIR, PLUGIN_FILE)


async def _plugin_rows(call: Call, atom: str) -> list[dict] | None:
    """The atom's plugin rows from list_plugins; None when unreadable."""
    err, reply = await call("vam_core_list_plugins", {"scope": "atom", "atom": atom})
    rows = reply.get("plugins") if isinstance(reply, dict) and not err else None
    if not isinstance(rows, list):
        return None
    return [r for r in rows if isinstance(r, dict)]


async def _plugin_param(call: Call, atom: str, storable: str, param: str) -> tuple[bool, Any]:
    return await call("vam_core_get_param", {"atom": atom, "storable": storable, "param": param})


def _no_plugin(name: str) -> dict:
    return _check(
        name, None, None, None, False, "no smoke plugin (check_add_plugin did not add it)"
    )


@covers("vam_core_plugin", "vam_core_list_plugins", modes={"vam_core_plugin": ("add",)})
async def check_add_plugin(call: Call, ctx: dict[str, Any]) -> dict:
    """Install the fixture plugin (build 1) and add it to the smoke Cube: list_plugins must show it
    running (a script controller, its storable listed), and get_param must read its smokeBuild1."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("add_plugin + list_plugins")
    if not _plugin_folder_ours(ctx):
        return _check(
            "add_plugin + list_plugins",
            PLUGIN_DIR,
            None,
            None,
            False,
            f"{PLUGIN_DIR} holds files that are not this harness's: not touched",
        )
    before = await _plugin_rows(call, atom)
    if before is None or any(r.get("url") == PLUGIN_URL for r in before):
        return _unreadable("add_plugin + list_plugins")
    if not _write_plugin(ctx, 1):
        return _unreadable("add_plugin + list_plugins")
    err, action = await call(
        "vam_core_plugin", {"mode": "add", "scope": "atom", "atom": atom, "url": PLUGIN_URL}
    )
    uid = str(action.get("uid") or "") if isinstance(action, dict) and not err else ""
    after = await _plugin_rows(call, atom)
    # A failed add can still leave an entry (live: "entry was created but no script controller
    # appeared", its uid only in the error): find it by our URL, so the remove check cleans it up.
    ours = [r for r in after or [] if r.get("url") == PLUGIN_URL]
    cleanup_uid = uid or (str(ours[0].get("uid") or "") if len(ours) == 1 else "")
    if cleanup_uid:
        ctx["plugin_uid"] = cleanup_uid
    row = next((r for r in after or [] if r.get("uid") == uid and r.get("url") == PLUGIN_URL), None)
    storable = f"{uid}{PLUGIN_STORABLE_SUFFIX}"
    listed = row is not None and storable in (row.get("storables") or [])
    running = row is not None and (_num(row, "scriptControllers") or 0) >= 1
    build_err, build = await _plugin_param(call, atom, storable, "smokeBuild1")
    # No separate `err` clause: a uid is only taken from a reply without an error.
    passed = bool(uid) and running and listed and not build_err and _same(build, 1)
    if passed:
        ctx["plugin_storable"] = storable
    return _check(
        "add_plugin + list_plugins",
        before,
        action,
        {"row": row, "smokeBuild1": build},
        passed,
        "list_plugins, and the plugin's own param via get_param",
    )


@covers("vam_core_bindings", "vam_core_invoke_binding")
async def check_bindings(call: Call, ctx: dict[str, Any]) -> dict:
    """bindings must list the command the plugin publishes; invoke_binding must run it, which
    get_param sees as the plugin's smokeCount going up by exactly one."""
    atom, storable = _smoke_atom(ctx), str(ctx.get("plugin_storable") or "")
    if not atom or not storable:
        return _no_plugin("bindings + invoke_binding")
    err, listing = await call("vam_core_bindings", {"atom": atom, "storable": storable})
    providers = listing.get("providers") if isinstance(listing, dict) and not err else None
    commands = [
        c
        for p in providers or []
        if isinstance(p, dict) and p.get("storable") == storable
        for c in p.get("commands") or []
    ]
    _, count = await _plugin_param(call, atom, storable, "smokeCount")
    inv_err, action = await call(
        "vam_core_invoke_binding", {"atom": atom, "storable": storable, "name": PLUGIN_COMMAND}
    )
    _, after = await _plugin_param(call, atom, storable, "smokeCount")
    try:
        bumped = float(after) == float(count) + 1
    except (TypeError, ValueError):
        bumped = False
    passed = (
        # No separate read-error clauses: an error reply is a message, never a number, so
        # `bumped` is already false.
        PLUGIN_COMMAND in commands and not inv_err and bumped
    )
    return _check(
        "bindings + invoke_binding",
        {"commands": commands, "smokeCount": count},
        action,
        {"smokeCount": after},
        passed,
        "the plugin's smokeCount via get_param",
    )


#: The line the vam_log check has the plugin write starts with this; a random tail makes it unique.
LOG_LINE_PREFIX = "vam_mcp smoke log"
#: How many newer lines vam_log may return to the check.
LOG_LIMIT = 50


def _vam_log_files(ctx: dict[str, Any]) -> list[Path]:
    """VaM's own log files: the -logFile a launch names (vam_process puts it in <VaM>/logs/), and
    Unity's default output_log.txt for a VaM started without one."""
    if ctx.get("log_files") is not None:
        return [Path(p) for p in ctx["log_files"]]
    root = Path(str(ctx.get("vam_root") or ""))
    files = sorted((root / "logs").glob("*.log")) if root.parts else []
    local_low = Path(os.environ.get("USERPROFILE", "~")).expanduser() / "AppData" / "LocalLow"
    return [*files, local_low / "MeshedVR" / "VaM" / "output_log.txt"]


def _reading(reply: Any, key: str) -> float:
    """A number from a reply, NaN when unreadable: NaN fails every comparison, so an unreadable
    reading can never satisfy a check (and needs no separate 'is it readable' clause)."""
    value = _num(reply, key)
    return math.nan if value is None else value


def _log_lines(reply: Any, key: str) -> list[str]:
    """vam_log's message or error lines; [] when unreadable (a line can then not be found)."""
    lines = reply.get(key) if isinstance(reply, dict) else None
    return [str(x) for x in lines] if isinstance(lines, list) else []


def _lines_in_files(paths: list[Path], text: str) -> int:
    """How many lines of these files hold `text` (unreadable files count none)."""
    found = 0
    for path in paths:
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                found += sum(1 for line in f if text in line)
        except OSError:
            continue
    return found


@covers("vam_core_vam_log", "vam_core_invoke_action")
async def check_vam_log(call: Call, ctx: dict[str, Any]) -> dict:
    """The smoke plugin writes a line unique to this call to VaM's Message Log and Error Log.
    vam_log asked for what came after its own earlier counts must return exactly that line (the
    error with VaM's '!> ' mark), the counts must go up, a read after the NEW counts must not
    return it again, and VaM's log file must hold it twice -- a reader vam_log does not use."""
    atom, storable = _smoke_atom(ctx), str(ctx.get("plugin_storable") or "")
    if not atom or not storable:
        return _no_plugin("vam_log")
    line = f"{LOG_LINE_PREFIX} {secrets.token_hex(6)}"
    errors: dict[str, bool] = {}
    errors["before"], before = await call("vam_core_vam_log", {"limit": 1})
    m0, e0 = _num(before, "messageCount"), _num(before, "errorCount")
    if errors["before"] or m0 is None or e0 is None:
        return _unreadable("vam_log")
    errors["set"], _ = await call(
        "vam_core_set_param",
        {"atom": atom, "storable": storable, "param": "smokeLogText", "value": line},
    )
    target = {"atom": atom, "storable": storable}
    errors["message"], _ = await call("vam_core_invoke_action", {**target, "action": "smokeLog"})
    errors["error"], _ = await call("vam_core_invoke_action", {**target, "action": "smokeLogError"})
    since = {"afterMessageCount": int(m0), "afterErrorCount": int(e0), "limit": LOG_LIMIT}
    errors["after"], after = await call("vam_core_vam_log", since)
    m1, e1 = _reading(after, "messageCount"), _reading(after, "errorCount")
    messages, logged = _log_lines(after, "messages"), _log_lines(after, "errors")
    later: Any = None
    if not math.isnan(m1) and not math.isnan(e1):
        errors["later"], later = await call(
            "vam_core_vam_log",
            {"afterMessageCount": int(m1), "afterErrorCount": int(e1), "limit": LOG_LIMIT},
        )
    # Unread (counts unreadable) it is empty -- and the count clauses below fail on their own.
    again = [*_log_lines(later, "messages"), *_log_lines(later, "errors")]
    files = _vam_log_files(ctx)
    in_files = _lines_in_files(files, line)
    passed = (
        not any(errors.values())
        and line in messages
        and "!> " + line in logged  # VaM's own error mark
        and m1 >= m0 + 1  # NaN (unreadable) fails
        and e1 >= e0 + 1
        and not any(line in x for x in again)  # the after-counts filter really filters
        and in_files >= 2  # VaM's log file shows the message and the error line
    )
    return _check(
        "vam_log",
        {"messageCount": m0, "errorCount": e0, "line": line},
        {"errors": errors},
        {
            "messageCount": m1,
            "errorCount": e1,
            "messages": messages,
            "errors": logged,
            "afterNewCounts": again,
            "linesInLogFiles": in_files,
            "logFiles": [str(f) for f in files],
        },
        passed,
        "VaM's log file (a reader vam_log does not use), and vam_log's own counts moving",
    )


@covers("vam_core_plugin", modes={"vam_core_plugin": ("reload",)})
async def check_reload_plugin(call: Call, ctx: dict[str, Any]) -> dict:
    """Rewrite the plugin as build 2; before the reload get_param must still read smokeBuild1
    and not find smokeBuild2, after it the reverse. Break the source and reload: refused as a
    provider_error, and the plugin's storable gone (no script running). Restore build 3 and
    reload: it must run again (smokeBuild3)."""
    atom, uid = _smoke_atom(ctx), str(ctx.get("plugin_uid") or "")
    storable = str(ctx.get("plugin_storable") or "")
    if not atom or not uid or not storable:
        return _no_plugin("reload_plugin")
    target = {"scope": "atom", "atom": atom, "uid": uid, "timeout": RELOAD_TIMEOUT_S}
    reload = {"mode": "reload", **target}
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    if not _write_plugin(ctx, 2):
        return _check(
            "reload_plugin (recompiles from disk)",
            PLUGIN_DIR,
            None,
            None,
            False,
            f"{PLUGIN_DIR} no longer holds only this harness's file: nothing written",
        )
    _, got["build1Before"] = await _plugin_param(call, atom, storable, "smokeBuild1")
    _, got["build2Before"] = await _plugin_param(call, atom, storable, "smokeBuild2")
    errors["reload2"], got["reload2"] = await call("vam_core_plugin", reload)
    errors["build2"], got["build2"] = await _plugin_param(call, atom, storable, "smokeBuild2")
    _, got["build1Gone"] = await _plugin_param(call, atom, storable, "smokeBuild1")
    _write_plugin_text(ctx, BROKEN_SOURCE)
    _, got["broken"] = await call("vam_core_plugin", {**reload, "timeout": BROKEN_RELOAD_TIMEOUT_S})
    _, got["brokenStorable"] = await _plugin_param(call, atom, storable, "smokeCount")
    _write_plugin(ctx, 3)
    errors["reload3"], got["reload3"] = await call("vam_core_plugin", reload)
    errors["build3"], got["build3"] = await _plugin_param(call, atom, storable, "smokeBuild3")
    reload2 = got["reload2"] if isinstance(got["reload2"], dict) else {}
    passed = (
        not any(errors.values())
        and _same(got["build1Before"], 1)  # the write alone did not swap it
        and "[not_found" in str(got["build2Before"])
        and _flag(reload2.get("reloaded"))
        and _same(got["build2"], 2)
        and "[not_found" in str(got["build1Gone"])  # the old build's param is gone
        # Only an error reply carries a "[category" prefix: this is also "it was refused".
        and "[provider_error" in str(got["broken"])
        and "[item_missing" in str(got["brokenStorable"])  # and no script left running
        and _same(got["build3"], 3)
    )
    return _check(
        "reload_plugin (recompiles from disk)",
        {"uid": uid},
        {"errors": errors},
        got,
        passed,
        "the build-named param via get_param, before and after each reload (the broken source "
        "logs one compile error in VaM)",
    )


@covers("vam_core_remove_plugin")
async def check_remove_plugin(call: Call, ctx: dict[str, Any]) -> dict:
    """Remove the plugin: list_plugins must no longer show it, its storable must be gone, and a
    second remove must be refused as not_found. Our plugin file and folder are deleted after,
    whatever happened before."""
    atom, uid = _smoke_atom(ctx), str(ctx.get("plugin_uid") or "")
    try:
        if not atom or not uid:
            return _no_plugin("remove_plugin")
        storable = f"{uid}{PLUGIN_STORABLE_SUFFIX}"
        target = {"scope": "atom", "atom": atom, "uid": uid}
        before = await _plugin_rows(call, atom)
        listed = before is not None and any(r.get("uid") == uid for r in before)
        err, action = await call("vam_core_remove_plugin", target)
        rows = await _plugin_rows(call, atom)
        _, param = await _plugin_param(call, atom, storable, "smokeCount")
        _, again = await call("vam_core_remove_plugin", target)
    finally:
        _remove_plugin_dir(ctx)
    passed = (
        listed  # a listing that never showed it cannot show it gone
        and not err
        and rows is not None
        and not any(r.get("uid") == uid for r in rows or [])
        and "[item_missing" in str(param)  # its storable went with it
        and "[not_found" in str(again)  # a refusal, of the right kind
    )
    return _check(
        "remove_plugin",
        {"uid": uid},
        action,
        {"rows": rows, "storableAfter": param, "secondRemove": again},
        passed,
        "list_plugins, and get_param on the plugin's storable",
    )


#: The plugins family in run order (needs the smoke Cube; runs before it is removed).
PLUGIN_CHECKS = [
    check_add_plugin,
    check_bindings,
    check_vam_log,
    check_reload_plugin,
    check_remove_plugin,
]


# --- ui family: plugin panels, widgets, scrolling, the file dialog, scene buttons ----------------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-ui-2026-11-16.json). The harness
# installs the repo's UI fixture plugin (tests/fixtures/vam/VamMcpUiFixture.cs) into UI_DIR and
# hosts it on the smoke Cube at ATOM scope: a session-scope plugin's panel stays hidden on a profile
# with BrowserAssist (scripts/ui_live.py). Every tool is judged by an independent reader -- the
# panel by get_state.openPanels, a click or a set by get_param on the fixture's own params, the file
# dialog by get_state.fileBrowserOpen, a scene button by the count its authored trigger bumps. Only
# ui_scroll has no second reader: it is judged by its read-back moving between, and agreeing across,
# three modes. UI_DIR is ours (anything else there is never touched); the last check removes the
# UIButton atom, the plugin and the folder in a finally. The file dialog is always cancelled in a
# finally.

UI_DIR = "Custom/Scripts/vam_mcp_smoke_ui"
UI_FILE = "VamMcpUiFixture.cs"
UI_URL = f"{UI_DIR}/{UI_FILE}"
UI_SOURCE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "vam" / UI_FILE
UI_STORABLE_SUFFIX = "_VamMcpUiFixture.VamMcpUiFixture"
#: The fixture's widgets the checks drive, by label.
UI_LABELS = ("PingAction", "TestToggle", "TestSlider", "TestText", "Open Scene Browser")
#: The scene button the press check adds and removes.
UI_BUTTON = "SmokeButton"
UI_BUTTON_AT = (3.0, 1.0, 2.0)
#: Where ui_file navigates: a folder every install has -- or, when the dialog already opened
#: there (VaM opens it at the last loaded scene's folder), UI_FILE_GOTO_ELSE.
UI_FILE_GOTO = "Saves/scene"
UI_FILE_GOTO_ELSE = "Saves"


def _ui_folder_ours(ctx: dict[str, Any]) -> bool:
    return _folder_ours(ctx, UI_DIR, UI_FILE)


def _remove_ui_dir(ctx: dict[str, Any]) -> None:
    _remove_owned_dir(ctx, UI_DIR, UI_FILE)


def _no_ui(name: str) -> dict:
    return _check(name, None, None, None, False, "no UI fixture (check_ui_panel did not add it)")


async def _open_panels(call: Call) -> list[dict] | None:
    err, state = await call("vam_core_get_state", {})
    panels = state.get("openPanels") if isinstance(state, dict) and not err else None
    return [p for p in panels if isinstance(p, dict)] if isinstance(panels, list) else None


async def _ui_open(call: Call, atom: str, storable: str) -> dict[str, dict] | None:
    """Open the fixture's panel and read its widgets (label -> row); None when either fails."""
    err, _ = await call(
        "vam_core_ui_panel", {"mode": "open", "scope": "atom", "atom": atom, "storable": storable}
    )
    if err:
        return None
    t_err, tree = await call(
        "vam_core_ui_tree", {"scope": "atom", "atom": atom, "storable": storable}
    )
    rows = tree.get("widgets") if isinstance(tree, dict) and not t_err else None
    if not isinstance(rows, list):
        return None
    return {str(r.get("label")): r for r in rows if isinstance(r, dict)}


def _ui_path(reply: Any) -> str:
    """A ui_file reply's currentPath, '/'-separated with no trailing slash; '' when unreadable."""
    path = reply.get("currentPath") if isinstance(reply, dict) else None
    return str(path).replace("\\", "/").rstrip("/") if isinstance(path, str) else ""


async def _ui_param(call: Call, atom: str, storable: str, param: str) -> Any:
    err, value = await call(
        "vam_core_get_param", {"atom": atom, "storable": storable, "param": param}
    )
    return None if err else value


@covers("vam_core_ui_panel", "vam_core_ui_tree", modes={"vam_core_ui_panel": ("open", "close")})
async def check_ui_panel(call: Call, ctx: dict[str, Any]) -> dict:
    """Install the UI fixture on the smoke Cube. ui_panel open must open its panel (get_state lists
    it), ui_tree scoped to it must list its widgets owned by it (PingAction preferring its action,
    exactly), and ui_panel close must close it (get_state no longer lists it)."""
    atom = _smoke_atom(ctx)
    if not atom:
        return _no_atom("ui_panel open + ui_tree + ui_panel close")
    if not _ui_folder_ours(ctx):
        return _check(
            "ui_panel open + ui_tree + ui_panel close",
            UI_DIR,
            None,
            None,
            False,
            f"{UI_DIR} holds files that are not this harness's: not touched",
        )
    try:
        source = UI_SOURCE.read_text(encoding="utf-8")
    except OSError:
        return _unreadable("ui_panel open + ui_tree + ui_panel close")
    target = _file(ctx, UI_URL)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    add_err, added = await call(
        "vam_core_plugin", {"mode": "add", "scope": "atom", "atom": atom, "url": UI_URL}
    )
    uid = str(added.get("uid") or "") if isinstance(added, dict) and not add_err else ""
    if not uid:
        rows = await _plugin_rows(call, atom)
        ours = [r for r in rows or [] if r.get("url") == UI_URL]
        uid = str(ours[0].get("uid") or "") if len(ours) == 1 else ""
    if uid:
        ctx["ui_uid"] = uid  # the press check removes it
    if add_err or not uid:
        return _check(
            "ui_panel open + ui_tree + ui_panel close",
            None,
            added,
            None,
            False,
            "the UI fixture did not load",
        )
    storable = f"{uid}{UI_STORABLE_SUFFIX}"
    me = {"scope": "atom", "atom": atom, "storable": storable}
    before = await _open_panels(call)
    if before is None or me in before:
        return _unreadable("ui_panel open + ui_tree + ui_panel close")
    widgets = await _ui_open(call, atom, storable)
    opened = await _open_panels(call)
    close_err, closed = await call("vam_core_ui_panel", {"mode": "close", **me})
    after = await _open_panels(call)
    owned = widgets is not None and all(
        label in widgets and (widgets[label].get("owner") or {}).get("storable") == storable
        for label in UI_LABELS
    )
    prefer = ((widgets or {}).get("PingAction") or {}).get("prefer") or {}
    passed = (
        me in (opened or [])  # an unreadable listing (None) shows nothing open
        and owned
        and prefer.get("action") == "PingAction"
        and prefer.get("confidence") == "exact"
        and not close_err
        # An unreadable listing counts as still open: "gone" must be read, not inferred.
        and me not in (after if isinstance(after, list) else [me])
    )
    if passed:
        ctx["ui_storable"] = storable
    return _check(
        "ui_panel open + ui_tree + ui_panel close",
        before,
        {"widgets": sorted(widgets or {}), "closed": closed},
        {"opened": opened, "after": after, "prefer": prefer},
        passed,
        "get_state.openPanels, and the tree's owner field",
    )


@covers("vam_core_ui_click", "vam_core_ui_set")
async def check_ui_click_set(call: Call, ctx: dict[str, Any]) -> dict:
    """ui_click on PingAction must bump the fixture's PingCount by one; a click whose label does not
    match its ref must be refused and fire nothing. ui_set on the toggle, the slider and the text
    field must each land, as get_param reads them."""
    atom, storable = _smoke_atom(ctx), str(ctx.get("ui_storable") or "")
    if not atom or not storable:
        return _no_ui("ui_click + ui_set")
    widgets = await _ui_open(call, atom, storable)
    if widgets is None or not all(label in widgets for label in UI_LABELS):
        return _unreadable("ui_click + ui_set")
    ref = {label: str(widgets[label].get("ref")) for label in UI_LABELS}
    got: dict[str, Any] = {}
    errors: dict[str, bool] = {}
    text = "vam_mcp smoke text"
    # Every before-value is READ (an unreadable one is never taken for False or for "not there").
    toggle_raw = await _ui_param(call, atom, storable, "TestToggle")
    slider0 = await _ui_param(call, atom, storable, "TestSlider")
    text0 = await _ui_param(call, atom, storable, "TestText")
    if toggle_raw is None or slider0 is None or text0 is None:
        await call(
            "vam_core_ui_panel",
            {"mode": "close", "scope": "atom", "atom": atom, "storable": storable},
        )
        return _unreadable("ui_click + ui_set")
    toggle0 = _flag(toggle_raw)
    count0 = await _ui_param(call, atom, storable, "PingCount")
    errors["click"], got["click"] = await call(
        "vam_core_ui_click", {"ref": ref["PingAction"], "label": "PingAction"}
    )
    count1 = await _ui_param(call, atom, storable, "PingCount")
    wrong_err, got["wrongLabel"] = await call(
        "vam_core_ui_click", {"ref": ref["PingAction"], "label": "TestToggle"}
    )
    count2 = await _ui_param(call, atom, storable, "PingCount")
    errors["toggle"], _ = await call(
        "vam_core_ui_set", {"ref": ref["TestToggle"], "label": "TestToggle", "value": not toggle0}
    )
    errors["slider"], _ = await call(
        "vam_core_ui_set", {"ref": ref["TestSlider"], "label": "TestSlider", "value": 0.75}
    )
    errors["text"], _ = await call(
        "vam_core_ui_set", {"ref": ref["TestText"], "label": "TestText", "value": text}
    )
    toggle = await _ui_param(call, atom, storable, "TestToggle")
    slider = await _ui_param(call, atom, storable, "TestSlider")
    got_text = await _ui_param(call, atom, storable, "TestText")
    await call(
        "vam_core_ui_panel", {"mode": "close", "scope": "atom", "atom": atom, "storable": storable}
    )
    try:
        bumped = float(count1) == float(count0) + 1 and float(count2) == float(count1)
    except (TypeError, ValueError):
        bumped = False
    passed = (
        not any(errors.values())
        and bumped
        and wrong_err  # the mismatched label was refused...
        and toggle is not None  # an unreadable after-read is not "off"
        and _flag(toggle) == (not toggle0)
        and not _same(slider0, 0.75)  # a value already at its target proves no set
        and _same(slider, 0.75)
        # No `text0 != text`: the text field's widget LABEL is its text, so a field already
        # holding `text` is not found under "TestText" and the check stops unreadable above.
        and got_text == text
    )
    return _check(
        "ui_click + ui_set",
        {"PingCount": count0, "TestToggle": toggle0, "TestSlider": slider0, "TestText": text0},
        {"errors": errors, "replies": got},
        {
            "PingCount": [count1, count2],
            "TestToggle": toggle,
            "TestSlider": slider,
            "TestText": got_text,
        },
        passed,
        "the fixture's own params via get_param",
    )


@covers("vam_core_ui_scroll")
async def check_ui_scroll(call: Call, ctx: dict[str, Any]) -> dict:
    """The fixture's panel is taller than its view (a 2000 px spacer). ui_scroll to the bottom must
    read back the bottom with PingAction (near the top) OUT of view, to PingAction must put it in
    view, and to the top must read back the top. No other reader sees a scroll position: the
    read-backs (position and widgetInView) must MOVE and agree."""
    atom, storable = _smoke_atom(ctx), str(ctx.get("ui_storable") or "")
    if not atom or not storable:
        return _no_ui("ui_scroll")
    widgets = await _ui_open(call, atom, storable)
    if widgets is None or "PingAction" not in widgets:
        return _unreadable("ui_scroll")
    panel = {"scope": "atom", "atom": atom, "storable": storable}
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    ping = {"ref": str(widgets["PingAction"].get("ref")), "label": "PingAction"}
    errors["bottom"], got["bottom"] = await call("vam_core_ui_scroll", {**panel, "to": "bottom"})
    # With `to`, a ref only names the widget to report: at the bottom PingAction (near the top)
    # must read OUT of view, so widgetInView moves too -- not a flag that is always true.
    errors["refBottom"], got["refBottom"] = await call(
        "vam_core_ui_scroll", {**ping, "to": "bottom"}
    )
    errors["ref"], got["ref"] = await call("vam_core_ui_scroll", ping)
    errors["top"], got["top"] = await call("vam_core_ui_scroll", {**panel, "to": "top"})
    await call("vam_core_ui_panel", {"mode": "close", **panel})
    bottom = got["bottom"] if isinstance(got["bottom"], dict) else {}
    ref_bottom = got["refBottom"] if isinstance(got["refBottom"], dict) else {}
    to_ref = got["ref"] if isinstance(got["ref"], dict) else {}
    top = got["top"] if isinstance(got["top"], dict) else {}
    low, mid, high = _num(bottom, "position"), _num(to_ref, "position"), _num(top, "position")
    passed = (
        not any(errors.values())
        and _flag(bottom.get("scrollable"))
        and low is not None
        and low <= 0.01
        and _said_false(ref_bottom.get("widgetInView"))
        and _flag(to_ref.get("widgetInView"))
        and mid is not None
        and mid >= 0.9  # PingAction sits near the top of the panel
        and high is not None
        and high > mid  # above PingAction's own spot: the very top
    )
    return _check(
        "ui_scroll",
        None,
        {"errors": errors},
        got,
        passed,
        "ui_scroll's own read-back, position and widgetInView moving between modes "
        "(no other reader exists)",
    )


@covers("vam_core_ui_file")
async def check_ui_file(call: Call, ctx: dict[str, Any]) -> dict:
    """Open VaM's file dialog with the fixture's 'Open Scene Browser' button (get_state must report
    it open), navigate it to a folder it did NOT open at (ui_file must read the move), and cancel it
    (get_state must report it closed). Cancelled in a finally; a dialog the user already has open
    is never touched."""
    atom, storable = _smoke_atom(ctx), str(ctx.get("ui_storable") or "")
    if not atom or not storable:
        return _no_ui("ui_file")
    state_err, state = await call("vam_core_get_state", {})
    if state_err or not isinstance(state, dict):
        return _unreadable("ui_file")
    if _flag(state.get("fileBrowserOpen")):
        # The user's own dialog: opening ours over it and cancelling would lose their half-done
        # save or load.
        return _check(
            "ui_file (open, goto, cancel)",
            {"fileBrowserOpen": True},
            None,
            None,
            False,
            "a file dialog is already open (the user's?): not touched",
        )
    widgets = await _ui_open(call, atom, storable)
    if widgets is None or "Open Scene Browser" not in widgets:
        return _unreadable("ui_file")
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    opened = closed_state = None
    start = target = ""
    try:
        errors["open"], _ = await call(
            "vam_core_ui_click",
            {"ref": str(widgets["Open Scene Browser"].get("ref")), "label": "Open Scene Browser"},
        )
        errors["openedState"], opened = await call("vam_core_get_state", {})
        # VaM opens the dialog at the last scene's folder -- often UI_FILE_GOTO itself -- so the
        # goto aims somewhere the dialog is NOT, or a goto that did nothing would read as done.
        errors["start"], got["start"] = await call("vam_core_ui_file", {"mode": "state"})
        start = _ui_path(got["start"])
        target = UI_FILE_GOTO if start != UI_FILE_GOTO else UI_FILE_GOTO_ELSE
        errors["goto"], got["goto"] = await call(
            "vam_core_ui_file", {"mode": "goto", "path": target}
        )
        errors["state"], got["state"] = await call("vam_core_ui_file", {"mode": "state"})
    finally:
        errors["cancel"], got["cancel"] = await call("vam_core_ui_file", {"mode": "cancel"})
        errors["closedState"], closed_state = await call("vam_core_get_state", {})
    passed = (
        not any(errors.values())
        and isinstance(opened, dict)
        and _flag(opened.get("fileBrowserOpen"))
        and start != ""  # where it started was read
        and _ui_path(got["state"]) == target
        and isinstance(closed_state, dict)
        and closed_state.get("fileBrowserOpen") is not None
        and not _flag(closed_state.get("fileBrowserOpen"))
    )
    return _check(
        "ui_file (open, goto, cancel)",
        {"fileBrowserOpen": state.get("fileBrowserOpen"), "dialogStartedAt": start},
        {"errors": errors, "goto": target},
        {
            "opened": (opened or {}).get("fileBrowserOpen") if isinstance(opened, dict) else None,
            "replies": got,
            "closed": (closed_state or {}).get("fileBrowserOpen")
            if isinstance(closed_state, dict)
            else None,
        },
        passed,
        "get_state.fileBrowserOpen, and ui_file's own state read",
    )


@covers("vam_core_press_button")
async def check_press_button(call: Call, ctx: dict[str, Any]) -> dict:
    """Add a UIButton atom, author its trigger to fire the fixture's PingAction (storable_json
    restore, read back), and press it: the fixture's PingCount must go up by one. The button, the
    fixture plugin and its folder are removed in a finally, and the removals are READ back: a
    button or plugin still listed afterwards FAILS the check and is named."""
    atom, storable = _smoke_atom(ctx), str(ctx.get("ui_storable") or "")
    uid = str(ctx.get("ui_uid") or "")
    button = ""
    cleanup: dict[str, bool] = {}
    try:
        if not atom or not storable:
            return _no_ui("press_button")
        listed = await _atoms_listing(call, UI_BUTTON)
        if listed is None:
            return _unreadable("press_button")
        if UI_BUTTON in listed:
            return _check(
                "press_button",
                {"atoms": sorted(listed)},
                None,
                None,
                False,
                f"a {UI_BUTTON} is already in the scene (left by an earlier run?): remove it",
            )
        add_err, added = await call(
            "vam_core_add_atom",
            {"type": "UIButton", "id": UI_BUTTON, "position": _xyz(UI_BUTTON_AT)},
        )
        button = str(added.get("created") or "") if isinstance(added, dict) and not add_err else ""
        if not button:
            return _check(
                "press_button", None, added, None, False, "the UIButton atom was not added"
            )
        action = {"receiverAtom": atom, "receiver": storable, "receiverTargetName": "PingAction"}
        trigger = {"startActions": [action], "transitionActions": [], "endActions": []}
        restore_err, _ = await call(
            "vam_core_storable_json",
            {
                "atom": button,
                "storable": "Trigger",
                "mode": "restore",
                "json": {"id": "Trigger", "trigger": trigger},
            },
        )
        read_err, read = await call(
            "vam_core_storable_json", {"atom": button, "storable": "Trigger", "mode": "get"}
        )
        authored = (
            (((read or {}).get("json") or {}).get("trigger") or {})
            if isinstance(read, dict) and not read_err
            else {}
        )
        wired = not restore_err and any(
            isinstance(a, dict) and a.get("receiverTargetName") == "PingAction"
            for a in authored.get("startActions") or []
        )
        count0 = await _ui_param(call, atom, storable, "PingCount")
        press_err, pressed = await call("vam_core_press_button", {"atom": button})
        count1 = await _ui_param(call, atom, storable, "PingCount")
    finally:
        if button:
            err, preview = await call("vam_core_remove_atom", {"atom": button})
            token = preview.get("commit_token", "") if isinstance(preview, dict) and not err else ""
            # A refused preview leaves the button listed: `left` below names it.
            if token:
                cleanup["removeButton"], _ = await call(
                    "vam_core_remove_atom_commit", {"atom": button, "commit_token": token}
                )
        if atom and uid:
            cleanup["removePlugin"], _ = await call(
                "vam_core_remove_plugin", {"scope": "atom", "atom": atom, "uid": uid}
            )
        _remove_ui_dir(ctx)
    # What was taken away is READ back: a button or plugin left in the user's scene is a FAIL
    # that names it, whatever the press did.
    left: list[str] = []
    still = await _atoms_listing(call, button)
    if still is None or button in still:  # listed at all, wherever it stands
        left.append(button)
    rows = await _plugin_rows(call, atom)
    if rows is None or any(r.get("uid") == uid for r in rows):
        left.append(f"{atom}/{uid}")
    try:
        bumped = float(count1) == float(count0) + 1
    except (TypeError, ValueError):
        bumped = False
    passed = wired and not press_err and bumped and not any(cleanup.values()) and not left
    return _check(
        "press_button",
        {"PingCount": count0, "triggerWired": wired},
        pressed,
        {"PingCount": count1, "cleanupErrors": cleanup, "leftBehind": left},
        passed,
        "the fixture's PingCount via get_param, bumped by the button's authored trigger; "
        "list_atoms + list_plugins for what was removed",
    )


#: The ui family in run order (needs the smoke Cube; runs before it is removed). A Ctrl-C (or a
#: cancelled task) mid-family is not an Exception, so run_these does not catch it: the plugin,
#: the button and the folder can then stay behind -- the same exposure as the plugins family.
UI_CHECKS = [check_ui_panel, check_ui_click_set, check_ui_scroll, check_ui_file, check_press_button]


# --- misc family: audio_info, command, add_light_rig (vam_log runs in the plugins family) ---------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-misc-2026-11-16.json). Each is judged
# by a reader other than its own reply:
#   audio_info -- the smoke Person's head-audio PITCH set through set_param must read back through
#     audio_info, then is put back. Pitch, not volume, and nothing is ever played.
#   command -- get_state for the selection, hidden atoms and the physics hold (frozen while held,
#     then free again); list_atoms for a rename; set_parent by EFFECT: a child Cube follows its
#     parent's move, and stops following once the parent is cleared. exit_isolate_edit has no
#     reader beyond its own reply (nothing is isolated, and get_state does not show isolation).
#   add_light_rig -- the rendered frame: the smoke Cube parked where the scene's lights do not
#     reach gets brighter under the rig, while empty space beside it stays black; each light is
#     listed as an InvisibleLight and reads ForcePixel. Lights, camera and Cube are put back.
# Everything these change is put back in a finally (selection, hidden atoms, names, parents, the
# Cube's place, the pitch, the camera), and atoms they add are removed and read back as gone --
# found by LISTING (keyword), not by trusting the tool's own reply. One thing cannot be put back:
# reset_physics resets physics for the WHOLE scene (cloth, hair and soft bodies settle again).

AUDIO_SOURCE = "HeadAudioSource"
#: The pitch the audio check sets (or AUDIO_PITCH_ELSE when the head is already there).
AUDIO_PITCH = 1.25
AUDIO_PITCH_ELSE = 0.8
#: The name the rename check gives the smoke Cube, and takes back.
RENAMED_CUBE = "SmokeCubeRenamed"
#: The second Cube the parent check moves.
PARENT_CUBE = "SmokeParentCube"
PARENT_AT = (4.0, 1.0, 2.0)
PARENT_SHIFT = (0.5, 0.0, 0.0)
#: How far a child may stray from its parent's move. Live, a Cube parented to another Cube
#: wobbles a few cm as physics settles (one probe drifted ~0.2 m while parented), so the child is
#: read right before and right after each parent move, after PARENT_SETTLE_S, and judged by its
#: displacement ALONG the move: about PARENT_SHIFT while parented, about nothing once cleared.
FOLLOW_TOLERANCE_M = 0.1
PARENT_SETTLE_S = 1.0
#: Where a Cube put back must be, this closely.
PUT_BACK_WITHIN_M = 0.02
#: Physics frames the reset holds: long enough that the next get_state still sees the hold.
RESET_FRAMES = 120
#: get_state polls (one a second) for the hold to end.
RESET_POLLS = 15
#: Where the light check parks the smoke Cube: outside the reach of the New scene's own lights.
DARK_AT = (6.0, 1.0, 6.0)
DARK_FROM = (6.0, 1.0, 7.5)
LIGHT_PREFIX = "SmokeLight"
#: The parked Cube must get at least this much brighter under the rig (live 0.187 -> 0.316).
LIT_RISE = 0.05
#: Every atom the misc checks add or rename starts with this, so ONE keyword listing (list_atoms
#: is paged, and a big user scene can push the smoke atoms off its first page) sees them all.
SMOKE_KEYWORD = "Smoke"


def _selection(state: Any) -> dict[str, str] | None:
    sel = state.get("selection") if isinstance(state, dict) else None
    if not isinstance(sel, dict):
        return None
    return {"atom": str(sel.get("atom") or ""), "controller": str(sel.get("controller") or "")}


async def _state(call: Call) -> dict[str, Any] | None:
    err, state = await call("vam_core_get_state", {})
    return state if isinstance(state, dict) and not err else None


async def _remove_atom_two_call(call: Call, atom: str) -> bool:
    """Remove an atom the check added; True when both calls went through."""
    err, preview = await call("vam_core_remove_atom", {"atom": atom})
    token = preview.get("commit_token", "") if isinstance(preview, dict) and not err else ""
    if not token:
        return False
    c_err, _ = await call("vam_core_remove_atom_commit", {"atom": atom, "commit_token": token})
    return not c_err


async def _put_cube(call: Call, atom: str, where: Vec) -> None:
    await call(
        "vam_core_set_transform", {"atom": atom, "controller": "control", "position": _xyz(where)}
    )


async def _listed_position(call: Call, atom: str) -> Vec | None:
    return (await _atoms_listing(call, atom) or {}).get(atom)


def _length(v: Vec) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _moved_along(a: Vec | None, b: Vec | None, direction: Vec) -> float:
    """How far a -> b went along `direction` (metres); NaN when either end is unreadable."""
    if a is None or b is None:
        return math.nan
    n = _length(direction)
    return sum((b[i] - a[i]) * direction[i] for i in range(3)) / n


async def _head_pitch(call: Call, person: str) -> tuple[Any, float | None]:
    """(audio_info reply, the head source's pitch in it) -- pitch None when unreadable."""
    err, reply = await call("vam_core_audio_info", {"atom": person})
    sources = reply.get("sources") if isinstance(reply, dict) and not err else None
    head = next(
        (s for s in sources or [] if isinstance(s, dict) and s.get("name") == AUDIO_SOURCE), None
    )
    return reply, _num(head, "pitch")


def _none_playing(reply: Any) -> bool:
    sources = reply.get("sources") if isinstance(reply, dict) else None
    return isinstance(sources, list) and all(
        isinstance(s, dict) and _said_false(s.get("playing")) for s in sources
    )


@covers("vam_core_audio_info")
async def check_audio_info(call: Call, ctx: dict[str, Any]) -> dict:
    """Set the smoke Person's head-audio pitch through set_param: audio_info must read it (and
    get_param agree), with nothing playing before or after. The pitch is put back in a finally.
    Nothing is ever played."""
    person = _smoke_person(ctx)
    if not person:
        return _no_person("audio_info")
    first, p0 = await _head_pitch(call, person)
    g_err, g0 = await call(
        "vam_core_get_param", {"atom": person, "storable": AUDIO_SOURCE, "param": "pitch"}
    )
    if p0 is None or g_err or not _same(g0, p0):
        return _unreadable("audio_info")
    target = AUDIO_PITCH if not _same(p0, AUDIO_PITCH) else AUDIO_PITCH_ELSE
    pitch = {"atom": person, "storable": AUDIO_SOURCE, "param": "pitch"}
    try:
        set_err, _ = await call("vam_core_set_param", {**pitch, "value": target})
        after, p1 = await _head_pitch(call, person)
        _, g1 = await call("vam_core_get_param", pitch)
    finally:
        await call("vam_core_set_param", {**pitch, "value": p0})
    _, back = await call("vam_core_get_param", pitch)
    passed = (
        # No separate read-error clauses: an error reply is a message, never a number, so _same
        # is already false for it (and p1 is None when audio_info could not be read).
        not set_err
        and _same(p1, target)
        and _same(g1, target)  # the two readers agree
        and _none_playing(first)
        and _none_playing(after)
        and _same(back, p0)  # put back
    )
    return _check(
        "audio_info (agrees with set_param; nothing played)",
        {"pitch": p0},
        {"set": target},
        {"audioInfo": p1, "getParam": g1, "putBack": back},
        passed,
        "get_param on the head audio source, and every source's playing flag",
    )


SECURITY_PREFS = (
    "enableWebBrowser",
    "allowNonWhitelistDomains",
    "enableWebBrowserProfile",
    "enableWebMisc",
    "enableHub",
    "enableHubDownloader",
    "enablePlugins",
    "allowPluginsNetworkAccess",
    "alwaysAllowPluginsDownloadedFromHub",
)


def _security_prefs(reply: Any) -> dict[str, Any]:
    prefs = reply.get("prefs") if isinstance(reply, dict) else None
    return prefs if isinstance(prefs, dict) else {}


@covers("vam_core_security_pref")
async def check_security_pref(call: Call, _ctx: dict[str, Any]) -> dict:
    """Read all nine of VaM's security settings, read one by name (it must agree), then send a
    write (a `value`): it must be refused and all nine must read the same after. The tool never
    changes a setting, so nothing here needs putting back."""
    err0, all0 = await call("vam_core_security_pref", {})
    prefs0 = _security_prefs(all0)
    one_err, one = await call("vam_core_security_pref", {"pref": "enablePlugins"})
    write_err, _ = await call("vam_core_security_pref", {"pref": "enablePlugins", "value": True})
    err1, all1 = await call("vam_core_security_pref", {})
    prefs1 = _security_prefs(all1)
    passed = (
        not err0
        and set(prefs0) == set(SECURITY_PREFS)
        and not one_err
        and _security_prefs(one) == {"enablePlugins": prefs0.get("enablePlugins")}
        and bool(write_err)  # a write attempt is refused
        and not err1
        and prefs1 == prefs0  # and changed nothing
    )
    return _check(
        "security_pref (reads all nine; a write is refused and changes nothing)",
        prefs0,
        {"write": "enablePlugins=true"},
        {"refused": bool(write_err), "unchanged": prefs1 == prefs0},
        passed,
        "the nine settings read before and after",
    )


NETWORK_LABEL = "Allow Plugins Network Access"


async def _ui_row(call: Call, label: str) -> dict | None:
    """The on-screen widget with exactly this label (VaM's own menus included), else None."""
    err, tree = await call("vam_core_ui_tree", {"keyword": label, "limit": 40})
    rows = tree.get("widgets") if isinstance(tree, dict) and not err else None
    hits = [r for r in rows or [] if isinstance(r, dict) and r.get("label") == label]
    return hits[0] if hits else None


@covers("vam_core_ui_tree")
async def check_ui_refuses_network_toggle(call: Call, _ctx: dict[str, Any]) -> dict:
    """VaM's plugin network-access toggle (Preferences > Security) is refused by the UI tools, by
    name and place with no reflection: ui_set on it must be an error and the toggle must read the
    same after. The Security sub-tab selector (a toggle labelled "Security") is set first, as it
    only switches the tab and must stay settable. Needs the preferences panel open."""
    row = await _ui_row(call, NETWORK_LABEL)
    if row is None:
        tab = await _ui_row(call, "Security")
        if tab is not None:
            await call(
                "vam_core_ui_set", {"ref": str(tab.get("ref")), "label": "Security", "value": True}
            )
            row = await _ui_row(call, NETWORK_LABEL)
    if row is None:
        return _check(
            "ui_set refuses the plugin network-access toggle",
            None,
            None,
            None,
            False,
            "the toggle is not on screen: open VaM's Preferences > Security tab first",
        )
    before = row.get("value")
    err, reply = await call(
        "vam_core_ui_set", {"ref": str(row.get("ref")), "label": NETWORK_LABEL, "value": True}
    )
    after = await _ui_row(call, NETWORK_LABEL)
    return _check(
        "ui_set refuses the plugin network-access toggle",
        {"value": before},
        {"ui_set": NETWORK_LABEL},
        {
            "refused": bool(err),
            "reply": reply,
            "value": None if after is None else after.get("value"),
        },
        bool(err) and after is not None and after.get("value") == before,
        "the toggle's value before and after, read from vam_core_ui_tree",
    )


@covers("vam_core_command")
async def check_command_select(call: Call, ctx: dict[str, Any]) -> dict:
    """select / clear_selection judged by get_state.selection; rename_atom by list_atoms (the new
    name listed, the old one gone, and back again); show_hidden_atoms by get_state. The user's
    selection, the hidden-atoms setting and the Cube's name are put back in a finally."""
    atom = _smoke_atom(ctx)
    name = "command (select, clear, rename, show hidden)"
    if not atom:
        return _no_atom(name)
    state0 = await _state(call)
    sel0 = _selection(state0)
    hidden_raw = state0.get("showHiddenAtoms") if state0 is not None else None
    listed0 = await _atoms_listing(call, SMOKE_KEYWORD)
    if sel0 is None or hidden_raw is None or listed0 is None or atom not in listed0:
        return _unreadable(name)
    if RENAMED_CUBE in listed0:
        return _check(
            name,
            {"atoms": sorted(listed0)},
            None,
            None,
            False,
            f"an atom named {RENAMED_CUBE} is already in the scene: not touched",
        )
    hidden0 = _flag(hidden_raw)
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    renamed_as = ""
    try:
        errors["select"], _ = await call("vam_core_command", {"command": "select", "atom": atom})
        got["selected"] = _selection(await _state(call))
        errors["clear"], _ = await call("vam_core_command", {"command": "clear_selection"})
        got["cleared"] = _selection(await _state(call))
        # Set BEFORE the call: a rename that raises after VaM applied it is still put back.
        renamed_as = RENAMED_CUBE
        errors["rename"], got["rename"] = await call(
            "vam_core_command", {"command": "rename_atom", "atom": atom, "name": RENAMED_CUBE}
        )
        rename = got["rename"] if isinstance(got["rename"], dict) else {}
        # VaM may adjust a taken name: whatever it really used is what gets renamed back.
        renamed_as = str(rename.get("renamedTo") or RENAMED_CUBE)
        got["renamedListing"] = sorted((await _atoms_listing(call, SMOKE_KEYWORD)) or {})
        errors["renameBack"], _ = await call(
            "vam_core_command", {"command": "rename_atom", "atom": renamed_as, "name": atom}
        )
        if not errors["renameBack"]:
            renamed_as = ""
        got["backListing"] = sorted((await _atoms_listing(call, SMOKE_KEYWORD)) or {})
        errors["hidden"], _ = await call(
            "vam_core_command", {"command": "show_hidden_atoms", "on": not hidden0}
        )
        flipped = await _state(call)
        got["hiddenFlipped"] = flipped.get("showHiddenAtoms") if flipped is not None else None
    finally:
        if renamed_as:
            await call(
                "vam_core_command", {"command": "rename_atom", "atom": renamed_as, "name": atom}
            )
        await call("vam_core_command", {"command": "show_hidden_atoms", "on": hidden0})
        if sel0["atom"]:
            back = {"command": "select", "atom": sel0["atom"]}
            if sel0["controller"]:
                back["controller"] = sel0["controller"]
            await call("vam_core_command", back)
        else:
            await call("vam_core_command", {"command": "clear_selection"})
    state1 = await _state(call)
    hidden1 = state1.get("showHiddenAtoms") if state1 is not None else None
    rename = got["rename"] if isinstance(got["rename"], dict) else {}
    passed = (
        not any(errors.values())
        and (got["selected"] or {}).get("atom") == atom
        and (got["cleared"] or {}).get("atom") == ""
        # No renamedTo / adjusted clauses: an adjusted or misreported name is not listed as
        # RENAMED_CUBE below, and the rename back from it fails.
        and RENAMED_CUBE in got["renamedListing"]
        and atom not in got["renamedListing"]
        and atom in got["backListing"]
        and RENAMED_CUBE not in got["backListing"]
        and got["hiddenFlipped"] is not None
        and _flag(got["hiddenFlipped"]) == (not hidden0)
        and _selection(state1) == sel0  # the user's selection is back
        and hidden1 is not None
        and _flag(hidden1) == hidden0
    )
    return _check(
        name,
        {"selection": sel0, "showHiddenAtoms": hidden0},
        {"errors": errors},
        {**got, "selectionAfter": _selection(state1)},
        passed,
        "get_state (selection, showHiddenAtoms) and list_atoms",
    )


@covers("vam_core_command")
async def check_command_parent(call: Call, ctx: dict[str, Any]) -> dict:
    """set_parent judged by EFFECT: parenting does not move the smoke Cube; parented to a second
    Cube, it follows that Cube's move; cleared, it stays where it is when the parent moves back.
    set_parent to a missing atom is refused. reset_physics: get_state shows the hold (frozen) and
    then shows it end. exit_isolate_edit with nothing isolated reports nothing isolated. Every
    second Cube listed afterwards is removed, and the smoke Cube put back, in a finally."""
    atom = _smoke_atom(ctx)
    name = "command (set_parent, reset_physics, exit_isolate_edit)"
    if not atom:
        return _no_atom(name)
    listed0 = await _atoms_listing(call, SMOKE_KEYWORD)
    state0 = await _state(call)
    if listed0 is None or listed0.get(atom) is None or state0 is None:
        return _unreadable(name)
    if any(a.startswith(PARENT_CUBE) for a in listed0):
        return _check(
            name,
            {"atoms": sorted(listed0)},
            None,
            None,
            False,
            f"a {PARENT_CUBE} is already in the scene (left by an earlier run?): remove it",
        )
    if _flag(state0.get("frozen")):
        # VaM's freeze flag is already up, so the hold could not show: not testable.
        return _check(name, state0, None, None, False, "the scene is frozen: the hold cannot show")
    pos0 = listed0[atom]
    assert pos0 is not None
    sleep = ctx.get("sleep", asyncio.sleep)
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    parented = False
    try:
        errors["add"], add = await call(
            "vam_core_add_atom", {"type": "Cube", "id": PARENT_CUBE, "position": _xyz(PARENT_AT)}
        )
        parent = str(add.get("created") or "") if isinstance(add, dict) else ""
        # A taken id is adjusted by add_atom: then this is not the Cube the check meant to add.
        errors["adjusted"] = parent != PARENT_CUBE
        # No settle here on purpose: an agent parents straight after adding, and add_atom must not
        # reply before the new atom's body has arrived (bug B3 dragged the child 3.2 m).
        got["childStart"] = await _listed_position(call, atom)
        parented = True  # before the call: a set_parent that raises after applying is undone
        errors["parent"], _ = await call(
            "vam_core_command", {"command": "set_parent", "atom": atom, "parent": parent}
        )
        moved_to = _plus(PARENT_AT, PARENT_SHIFT)
        await sleep(PARENT_SETTLE_S)
        got["childBefore"] = await _listed_position(call, atom)
        errors["moveParent"], _ = await call(
            "vam_core_set_transform",
            {"atom": parent, "controller": "control", "position": _xyz(moved_to)},
        )
        await sleep(PARENT_SETTLE_S)
        got["followed"] = await _listed_position(call, atom)
        errors["unparent"], _ = await call(
            "vam_core_command", {"command": "set_parent", "atom": atom, "parent": ""}
        )
        parented = errors["unparent"]
        await sleep(PARENT_SETTLE_S)
        got["childCleared"] = await _listed_position(call, atom)
        errors["moveBack"], _ = await call(
            "vam_core_set_transform",
            {"atom": parent, "controller": "control", "position": _xyz(PARENT_AT)},
        )
        await sleep(PARENT_SETTLE_S)
        got["stayed"] = await _listed_position(call, atom)
        _, got["missingParent"] = await call(
            "vam_core_command",
            {"command": "set_parent", "atom": atom, "parent": f"{PARENT_CUBE}Missing"},
        )
        errors["reset"], got["reset"] = await call(
            "vam_core_command", {"command": "reset_physics", "frames": RESET_FRAMES}
        )
        held = await _state(call)
        got["heldFrozen"] = held.get("frozen") if held is not None else None
        got["released"] = False
        for _ in range(RESET_POLLS):
            await sleep(1.0)
            now = await _state(call)
            if now is not None and _said_false(now.get("frozen")):
                got["released"] = True
                break
        errors["isolate"], got["isolate"] = await call(
            "vam_core_command", {"command": "exit_isolate_edit"}
        )
    finally:
        if parented:
            await call("vam_core_command", {"command": "set_parent", "atom": atom, "parent": ""})
        # Remove whatever the check added, as LISTED (the guard above proved none was there):
        # not only what add_atom's reply named.
        ours = await _atoms_listing(call, PARENT_CUBE) or {}
        removed = [await _remove_atom_two_call(call, uid) for uid in sorted(ours)]
        await _put_cube(call, atom, pos0)
    listed1 = await _atoms_listing(call, SMOKE_KEYWORD)
    with_parent = _moved_along(got.get("childBefore"), got.get("followed"), PARENT_SHIFT)
    without = _moved_along(got.get("childCleared"), got.get("stayed"), PARENT_SHIFT)
    got["movedWithParent"], got["movedOnceCleared"] = with_parent, without
    got["jumpOnParent"] = _gap(got.get("childStart"), got.get("childBefore"))
    reset = got["reset"] if isinstance(got["reset"], dict) else {}
    isolate = got["isolate"] if isinstance(got["isolate"], dict) else {}
    passed = (
        # No "something was removed" clause: a parent Cube that was not added fails set_parent.
        not any(errors.values())
        and all(removed)
        and got["jumpOnParent"] < FOLLOW_TOLERANCE_M  # parenting itself does not move it
        and abs(with_parent - _length(PARENT_SHIFT)) < FOLLOW_TOLERANCE_M  # it moved with it
        and abs(without) < FOLLOW_TOLERANCE_M  # and stopped once cleared (the parent moved back)
        and "[not_found" in str(got["missingParent"])
        and _flag(reset.get("verified"))
        and _flag(got["heldFrozen"])  # get_state saw the hold...
        and got["released"]  # ...and saw it end
        and isolate.get("isolatedAtom") == ""
        and listed1 is not None
        and not any(a.startswith(PARENT_CUBE) for a in listed1)
        and _gap(listed1.get(atom), pos0) < PUT_BACK_WITHIN_M  # the Cube is back
    )
    return _check(
        name,
        {"cube": pos0, "frozen": state0.get("frozen")},
        {"errors": errors},
        {**got, "atomsAfter": sorted(listed1 or {})},
        passed,
        "list_atoms positions (parenting does not move it; it follows its parent), "
        "get_state.frozen for the hold",
    )


async def _luminance(call: Call, point: Vec) -> float:
    """A point's rendered luminance; NaN (fails every comparison) when unreadable or off screen."""
    return _reading(await _probe_point(call, point), "luminance")


@covers("vam_core_add_light_rig")
async def check_add_light_rig(call: Call, ctx: dict[str, Any]) -> dict:
    """Park the smoke Cube where the scene's lights do not reach and look at it: under the rig it
    must get brighter, and with the rig's own lights switched off it must fall back -- so the rise
    came from THESE lights. The rig's lights must be listed as InvisibleLights and read ForcePixel.
    Every light listed under the rig's prefix afterwards is removed (read back as gone), the camera
    reset (read back as the user's view) and the Cube put back, in a finally."""
    atom = _smoke_atom(ctx)
    name = "add_light_rig (its lights light the subject)"
    if not atom:
        return _no_atom(name)
    listed0 = await _atoms_listing(call, SMOKE_KEYWORD)
    view0 = await _view(call)
    if listed0 is None or listed0.get(atom) is None or view0 is None:
        return _unreadable(name)
    leftovers = sorted(a for a in listed0 if a.startswith(LIGHT_PREFIX))
    if leftovers:
        return _check(
            name,
            {"lights": leftovers},
            None,
            None,
            False,
            f"{', '.join(leftovers)} already in the scene (left by an earlier run?): remove them",
        )
    pos0 = listed0[atom]
    assert pos0 is not None
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    created: list[str] = []
    try:
        errors["park"], _ = await call(
            "vam_core_set_transform",
            {"atom": atom, "controller": "control", "position": _xyz(DARK_AT)},
        )
        errors["place"], _ = await call(
            "vam_core_camera",
            {
                "mode": "place",
                "position": _xyz(DARK_FROM),
                "lookAt": _xyz(DARK_AT),
                "auto_reset": False,
            },
        )
        got["dark"] = await _luminance(call, DARK_AT)
        errors["rig"], got["rig"] = await call(
            "vam_core_add_light_rig", {"aim": _xyz(DARK_AT), "idPrefix": LIGHT_PREFIX}
        )
        rig = got["rig"] if isinstance(got["rig"], dict) else {}
        created = [str(u) for u in rig.get("created") or []]
        got["lit"] = await _luminance(call, DARK_AT)
        _, lights = await call("vam_core_list_atoms", {"keyword": LIGHT_PREFIX})
        rows = lights.get("items") if isinstance(lights, dict) else None
        got["listed"] = {str(r.get("id")): r.get("type") for r in rows or [] if isinstance(r, dict)}
        got["renderType"] = {}
        for uid in created:
            r_err, render = await call(
                "vam_core_get_param", {"atom": uid, "storable": "Light", "param": "renderType"}
            )
            got["renderType"][uid] = None if r_err else render
            errors[f"off:{uid}"], _ = await call(
                "vam_core_set_param",
                {"atom": uid, "storable": "Light", "param": "on", "value": False},
            )
        got["off"] = await _luminance(call, DARK_AT)
    finally:
        # Every light under the rig's prefix, as LISTED (the guard above proved none was there):
        # a rig call that raised after adding lights left them unnamed in any reply.
        ours = await _atoms_listing(call, LIGHT_PREFIX) or {}
        removed = [await _remove_atom_two_call(call, uid) for uid in sorted(ours)]
        errors["reset"], _ = await call("vam_core_camera", {"mode": "reset"})
        await _put_cube(call, atom, pos0)
    view1 = await _view(call)
    listed1 = await _atoms_listing(call, SMOKE_KEYWORD)
    rig = got["rig"] if isinstance(got["rig"], dict) else {}
    dark, lit, off = got["dark"], got["lit"], got["off"]
    passed = (
        not any(errors.values())
        and _flag(rig.get("complete"))
        and rig.get("failures") == []
        and len(created) == 3
        and all(got["listed"].get(uid) == "InvisibleLight" for uid in created)
        and all(got["renderType"].get(uid) == "ForcePixel" for uid in created)
        and lit - dark >= LIT_RISE  # the subject got brighter (NaN, unreadable, fails)...
        and lit - off >= LIT_RISE  # ...and fell back with these lights off: they lit it
        # Every created light is listed (above), so all three are among those removed.
        and all(removed)
        and listed1 is not None
        and not any(a.startswith(LIGHT_PREFIX) for a in listed1)
        and _gap(listed1.get(atom), pos0) < PUT_BACK_WITHIN_M
        and _same_view(view1, view0)
    )
    return _check(
        name,
        {"cube": pos0, "view": view0},
        {"errors": errors, "rig": got["rig"]},
        {**got, "atomsAfter": sorted(listed1 or {}), "viewAfter": view1},
        passed,
        "the rendered frame (pixel_probe on the subject: dark, lit, lights off again), "
        "list_atoms and get_param for the lights",
    )


#: The misc checks that need the smoke Cube (after the ui family, before the Cube is removed).
MISC_CUBE_CHECKS = [check_command_select, check_command_parent, check_add_light_rig]


# --- scene family: save, overwrite, checkpoint/restore, freeze, mode, load, diagnose/repair -------
#
# Grounded live 2026-11-16 (tests/fixtures/smoke/live-shapes-scene-2026-11-16.json); reworked after
# the independent review (vam-mcp-scene-review-2026-11-16.md). These REPLACE the open scene, so:
#   1. check_user_scene_saved runs FIRST in the whole run, before anything changes the scene. It
#      records the open scene's name, mode and freeze, saves a copy under a NEW timestamped name in
#      USER_COPY_DIR and checks that copy holds every atom listed. Without a good copy nothing is
#      ever replaced. The copy is NEVER deleted (by this run or any later one): it is the user's.
#      check_new_scene_first then opens VaM's New scene for every later family (G-044).
#   2. The scene family runs LAST and works on VaM's New scene plus one Cube, never the user's own
#      content: diagnose then judges a scene we built, not the user's dependencies.
#   3. check_put_back_user_scene is the very last check. It runs whenever anything was replaced,
#      even when an earlier scene check failed or raised, and loads the copy back once. It calls
#      the user's scene back only when VaM says the load finished, the scene name is the copy, the
#      smoke Cube is gone and every one of the user's atoms (all pages) is there. It then puts the
#      mode and freeze back. Every smoke file lives in one per-run folder, deleted at the end.
# What a saved scene cannot carry (plugin runtime state, physics, the scene's original path) is not
# restored; the docstring at the top says so.

SCENE_DIR = "Saves/vam_mcp_smoke"
#: The user's scene copies. Never deleted by the harness.
USER_COPY_DIR = f"{SCENE_DIR}/user-copies"
#: Each run's smoke files go in their own folder, removed at the end of the run.
RUN_DIR_PREFIX = "run-"
CHECKPOINT_DIR = "Saves/vam_mcp/checkpoints"
#: The bridge keeps this many checkpoints and prunes the oldest beyond it (MaxCheckpointsKept).
CHECKPOINTS_KEPT = 20
SCENE_CUBE = "SmokeSceneCube"
SCENE_CUBE_AT = (2.5, 1.0, 2.0)
SCENE_CUBE_STEP = (0.5, 0.0, 0.0)
#: A scene plugin from a package that does not exist: loaded, it is listed but never runs.
STALLED_PLUGIN = "Nobody.NoSuchSmokePackage.1:/Custom/Scripts/NoSuch.cs"
#: list_atoms pages: the bridge caps a page at 100.
ATOM_PAGE = 100


def _file(ctx: dict[str, Any], rel: str) -> Path:
    return Path(ctx["vam_root"]) / rel


def _stamp(ctx: dict[str, Any]) -> str:
    """One timestamp per run: names the user's copy and the run's smoke folder."""
    if not ctx.get("stamp"):
        ctx["stamp"] = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
    return str(ctx["stamp"])


def _run_dir(ctx: dict[str, Any]) -> str:
    return f"{SCENE_DIR}/{RUN_DIR_PREFIX}{_stamp(ctx)}"


def _smoke_scene(ctx: dict[str, Any]) -> str:
    return f"{_run_dir(ctx)}/smoke-scene.json"


def _broken_scene(ctx: dict[str, Any]) -> str:
    return f"{_run_dir(ctx)}/smoke-broken.json"


def _scene_atom_at(doc: Any, uid: str) -> Vec | None:
    """An atom's position in a SCENE FILE (its control storable); None when absent."""
    for a in _scene_atoms(doc):
        if a.get("id") != uid:
            continue
        for st in a.get("storables") or []:
            if isinstance(st, dict) and st.get("id") == "control":
                return _vec(st.get("position"))
    return None


def _scene_atoms(doc: Any) -> list[dict]:
    atoms = doc.get("atoms") if isinstance(doc, dict) else None
    return [a for a in atoms if isinstance(a, dict)] if isinstance(atoms, list) else []


def _user_scene(ctx: dict[str, Any]) -> str:
    return str(ctx.get("user_scene") or "")


def _no_user_scene(name: str) -> dict:
    return _check(
        name, None, None, None, False, "the user's scene was not saved first: nothing replaced"
    )


async def _two_call(call: Call, tool: str, args: dict[str, Any]) -> tuple[bool, Any]:
    """Preview then commit with its token; (error, the commit's reply)."""
    err, preview = await call(tool, args)
    token = preview.get("commit_token", "") if isinstance(preview, dict) and not err else ""
    if not token:
        return True, preview
    return await call(f"{tool}_commit", {**args, "commit_token": token})


def _load_finished(reply: Any) -> bool:
    """A load/restore reply that says the scene finished loading: ready, and uids settled when
    reported. ready=false is NOT an error reply (the bridge's wait ran out, the scene may still be
    loading), so it has to be read."""
    return (
        isinstance(reply, dict)
        and _flag(reply.get("ready"))
        and (reply.get("uidStable") is None or _flag(reply.get("uidStable")))
    )


async def _all_atoms(call: Call) -> dict[str, Vec | None] | None:
    """EVERY atom, all pages (a page holds at most ATOM_PAGE, sorted by uid); None if unreadable."""
    found: dict[str, Vec | None] = {}
    offset = 0
    for _ in range(1000):
        err, page = await call("vam_core_list_atoms", {"offset": offset, "limit": ATOM_PAGE})
        items = page.get("items") if isinstance(page, dict) and not err else None
        if not isinstance(items, list):
            return None
        for a in items:
            if isinstance(a, dict):
                found[str(a.get("id"))] = _vec(a.get("position"))
        offset += len(items)
        total = _num(page, "total")
        if not items or (total is not None and offset >= total):
            return found
        if total is None and len(items) < ATOM_PAGE:
            return found
    return None  # a listing that never ends is not a listing


def _same_scene(a: Any, b: str) -> bool:
    return str(a or "").replace("\\", "/").casefold() == b.replace("\\", "/").casefold()


#: G-044: a Cube added to the open scene just before the New scene loads, so the load is judged by
#: a transition (the marker gone) and not only by its own reply. Below the floor, out of sight.
NEW_SCENE_MARKER = "SmokeNewSceneMarker"
NEW_SCENE_MARKER_AT = (0.0, -2.0, 0.0)


@covers("vam_core_save", modes={"vam_core_save": ("scene",)})
async def check_user_scene_saved(call: Call, ctx: dict[str, Any]) -> dict:
    """FIRST: record the open scene's name, mode and freeze, and save a copy of it under a new
    name. The copy must hold every atom VaM lists, and its save must report nothing dropped. Only
    then may a later check replace the open scene."""
    _, state = await call("vam_core_get_state", {})
    atoms = await _all_atoms(call)
    if atoms is None or not isinstance(state, dict):
        return _unreadable("the user's scene saved first")
    ctx["user_state"] = {
        k: state.get(k) for k in ("scene", "gameMode", "frozen", "autoSimulation", "loading")
    }
    leftover = sorted({SCENE_CUBE, NEW_SCENE_MARKER} & set(atoms))
    if leftover:
        # A marker too (G-044 review): saved into this copy, it would stop the New scene and come
        # back with every put-back, run after run.
        return _check(
            "the user's scene saved first",
            sorted(atoms),
            None,
            None,
            False,
            f"{' and '.join(leftover)} from an earlier run {'are' if len(leftover) > 1 else 'is'} "
            "in the open scene: that run did not "
            f"put the user's scene back. Their copy is in {USER_COPY_DIR}; load it, then run "
            "again. Nothing saved, nothing will be replaced.",
        )
    copy_rel = f"{USER_COPY_DIR}/user-scene-{_stamp(ctx)}.json"
    if _file(ctx, copy_rel).exists():
        return _check(
            "the user's scene saved first", None, None, copy_rel, False, "the copy's name is taken"
        )
    err, action = await call("vam_core_save", {"mode": "scene", "path": copy_rel})
    reply = action if isinstance(action, dict) else {}
    hooks = reply.get("saveHooks") if isinstance(reply.get("saveHooks"), dict) else {}
    in_file = {str(a.get("id")) for a in _scene_atoms(_read_json(_file(ctx, copy_rel)))}
    missing = sorted(set(atoms) - in_file)
    good = (
        not err
        and not reply.get("droppedStorables")
        and not hooks.get("afterErrors")
        and bool(in_file)
        and not missing
    )
    if good:
        ctx["user_scene"] = copy_rel
        ctx["user_atoms"] = sorted(atoms)
    return _check(
        "the user's scene saved first",
        {"openScene": state.get("scene"), "atoms": len(atoms)},
        action,
        {"copy": copy_rel, "missingFromCopy": missing},
        good,
        "the copy on disk holds every listed atom; nothing dropped",
    )


@covers("vam_core_load_scene", "vam_core_load_scene_commit")
async def check_new_scene_first(call: Call, ctx: dict[str, Any]) -> dict:
    """SECOND, right after the user's copy: open VaM's New scene, so every later check runs on
    the scene it is placed for.

    G-044, why the harness does this itself rather than asking for the New scene in the usage:
    the posing family puts a Person beside the New scene's own (PERSON_AT, a clear spot there),
    the capture family aims at an empty spot of it and the light check parks the Cube out of
    reach of its lights. Run live on a loaded scene, add_person found "the spot is not clear" and
    the Person checks after it cascaded (G-044 report). The run already saves the user's scene
    first and loads it back last, so opening the New scene costs one load (~11 s live: waitedSec
    9.1 + uidSettleSec 1.9, docs/evidence/live-smoke-2026-11-28-g044-before.json) and puts every
    run on the scene VaM opens as New -- its stock one unless the user changed it. With
    --no-scene this does not run, and the usage asks for the New scene instead. D-066.

    Judged by a transition: a marker Cube is added and listed, the New scene loads (two-call),
    and the marker is then gone, VaM says the load finished and is not loading, and the scene has
    no file name. Nothing is done without the user's copy, or when a marker from an earlier run
    is already there. Whatever the load did, the marker is removed in a finally when it is still
    listed (AGENTS rule 15): left in the scene, it would be saved into the next run's copy."""
    name = "the New scene loaded first"
    if not _user_scene(ctx):
        return _no_user_scene(name)
    before = await _atoms_listing(call, NEW_SCENE_MARKER)
    if before is None or NEW_SCENE_MARKER in before:
        return _check(
            name,
            before,
            None,
            None,
            False,
            f"a {NEW_SCENE_MARKER} is already in the open scene, or the listing could not be "
            f"read: nothing was replaced. The user's copy is in {USER_COPY_DIR}",
        )
    ctx["scene_touched"] = True  # set BEFORE the first change: the put-back must run
    add_err, added, marked, loaded, after = True, None, None, None, None
    err, state = True, {}
    removed: str | None = None
    try:
        add_err, added = await call(
            "vam_core_add_atom",
            {"type": "Cube", "id": NEW_SCENE_MARKER, "position": _xyz(NEW_SCENE_MARKER_AT)},
        )
        marked = await _atoms_listing(call, NEW_SCENE_MARKER)
        err, loaded = await _two_call(
            call, "vam_core_load_scene", {"new": True, "autoCheckpoint": False}
        )
        _, got = await call("vam_core_get_state", {})
        state = got if isinstance(got, dict) else {}
        after = await _atoms_listing(call, NEW_SCENE_MARKER)
    finally:
        left = after if after is not None else await _atoms_listing(call, NEW_SCENE_MARKER)
        if left is None or NEW_SCENE_MARKER in left:
            await _remove_atom_two_call(call, NEW_SCENE_MARKER)
            # Judged by a listing, not by the removal's own reply (AGENTS evidence rule 6).
            gone = await _atoms_listing(call, NEW_SCENE_MARKER)
            if gone is None:
                removed = "unknown"
            else:
                removed = "still there" if NEW_SCENE_MARKER in gone else "removed"
    passed = (
        not add_err
        and marked is not None
        and NEW_SCENE_MARKER in marked
        and not err
        and _load_finished(loaded)
        and "scene" in state
        and not _flag(state.get("loading"))
        and str(state.get("scene") or "") == ""
        and after is not None
        and NEW_SCENE_MARKER not in after
    )
    return _check(
        name,
        {"markerAdded": added, "markerListed": marked is not None and NEW_SCENE_MARKER in marked},
        loaded,
        {
            "scene": state.get("scene"),
            "loading": state.get("loading"),
            "markerAfter": after,
            # None: nothing to remove. Otherwise a removal was tried (the marker was listed, or
            # no listing could say) and a listing after it read "removed", "still there", or
            # nothing ("unknown").
            "markerRemoved": removed,
        },
        passed,
        "list_atoms: the marker added before the load is gone after it; get_state",
    )


@covers("vam_core_save", modes={"vam_core_save": ("scene",)})
async def check_save_scene(call: Call, ctx: dict[str, Any]) -> dict:
    """Load VaM's New scene (two-call), add a Cube, save the smoke scene: the FILE must hold the
    Cube where it stands, and a second save to the same path must be refused."""
    if not _user_scene(ctx):
        return _no_user_scene("save_scene")
    smoke_rel = _smoke_scene(ctx)
    ctx["scene_touched"] = True  # set BEFORE the first replacement: the put-back must run
    _, new = await _two_call(call, "vam_core_load_scene", {"new": True, "autoCheckpoint": False})
    add_err, _ = await call(
        "vam_core_add_atom", {"type": "Cube", "id": SCENE_CUBE, "position": _xyz(SCENE_CUBE_AT)}
    )
    err, action = await call("vam_core_save", {"mode": "scene", "path": smoke_rel})
    again_err, again = await call("vam_core_save", {"mode": "scene", "path": smoke_rel})
    saved = _scene_atom_at(_read_json(_file(ctx, smoke_rel)), SCENE_CUBE)
    refused = again_err and "[precondition_failed" in str(again)
    # No separate check of new_err: an error reply is a message, never a finished load.
    passed = (
        _load_finished(new)
        and not add_err
        and not err
        and _gap(saved, SCENE_CUBE_AT) < 0.01
        and refused
    )
    return _check(
        "save_scene",
        {"newScene": new},
        action,
        {"cubeInFile": saved, "secondSaveRefused": refused},
        passed,
        "the scene file on disk",
    )


@covers("vam_core_overwrite_scene", "vam_core_overwrite_scene_commit")
async def check_overwrite_scene(call: Call, ctx: dict[str, Any]) -> dict:
    """Move the Cube and overwrite the smoke scene (two-call): the FILE must now hold the Cube at
    its new place."""
    if not _user_scene(ctx):
        return _no_user_scene("overwrite_scene")
    smoke_rel = _smoke_scene(ctx)
    before = _scene_atom_at(_read_json(_file(ctx, smoke_rel)), SCENE_CUBE)
    if before is None:
        return _unreadable("overwrite_scene")
    moved = _plus(before, SCENE_CUBE_STEP)
    move_err, _ = await call(
        "vam_core_set_transform",
        {"atom": SCENE_CUBE, "controller": "control", "position": _xyz(moved)},
    )
    err, action = await _two_call(call, "vam_core_overwrite_scene", {"path": smoke_rel})
    after = _scene_atom_at(_read_json(_file(ctx, smoke_rel)), SCENE_CUBE)
    replaced = isinstance(action, dict) and _flag(action.get("replaced"))
    passed = not move_err and not err and replaced and _gap(after, moved) < 0.01
    return _check(
        "overwrite_scene (two-call)", before, action, after, passed, "the scene file on disk"
    )


def _checkpoints(ctx: dict[str, Any]) -> list[Path]:
    folder = _file(ctx, CHECKPOINT_DIR)
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def _our_checkpoint(path: str) -> bool:
    """Only a smoke checkpoint the bridge named from our label may be deleted."""
    norm = path.replace("\\", "/")
    name = norm.removeprefix(f"{CHECKPOINT_DIR}/")
    return (
        norm.startswith(f"{CHECKPOINT_DIR}/smoke_")
        and name.endswith(".json")
        and "/" not in name  # so no "..", no subfolder: only a file directly in the folder
    )


@covers("vam_core_checkpoint", "vam_core_restore", "vam_core_restore_commit")
async def check_checkpoint_restore(call: Call, ctx: dict[str, Any]) -> dict:
    """Checkpoint (its file must exist), move the Cube, restore (two-call): the restore must say
    the scene finished loading and list_atoms must show the Cube back where it was. The checkpoint
    file is deleted after. Not run when CHECKPOINTS_KEPT checkpoints exist: a new one would make
    the bridge prune the user's oldest."""
    if not _user_scene(ctx):
        return _no_user_scene("checkpoint + restore")
    existing = _checkpoints(ctx)
    if len(existing) >= CHECKPOINTS_KEPT:
        return _check(
            "checkpoint + restore (two-call)",
            len(existing),
            None,
            None,
            False,
            f"not runnable: {len(existing)} checkpoints exist and a new one would prune the "
            "user's oldest; nothing done",
        )
    readable, at = await _atom_at(call, SCENE_CUBE)
    if not readable or at is None:
        return _unreadable("checkpoint + restore")
    err, cp = await call("vam_core_checkpoint", {"label": "smoke"})
    path = str(cp.get("checkpoint", "")) if isinstance(cp, dict) and not err else ""
    on_disk = bool(path) and _file(ctx, path).exists()
    errors: dict[str, bool] = {"checkpoint": err}
    action: Any = None
    try:
        errors["move"], _ = await call(
            "vam_core_set_transform",
            {
                "atom": SCENE_CUBE,
                "controller": "control",
                "position": _xyz(_plus(at, SCENE_CUBE_STEP)),
            },
        )
        _, moved = await _atom_at(call, SCENE_CUBE)
        restore_err, action = (True, None)
        if on_disk:
            restore_err, action = await _two_call(
                call, "vam_core_restore", {"checkpoint": path, "autoCheckpoint": False}
            )
        errors["restore"] = restore_err
    finally:
        if path and _our_checkpoint(path) and _file(ctx, path).exists():
            _file(ctx, path).unlink()
    _, back = await _atom_at(call, SCENE_CUBE)
    passed = (
        not any(errors.values())  # with no checkpoint file, the restore is an error too
        and _load_finished(action)
        and moved is not None  # an unread position is not a move (_gap would say infinity)
        and _gap(moved, at) > 0.1
        and _gap(back, at) < 0.01
    )
    return _check(
        "checkpoint + restore (two-call)",
        at,
        {"checkpoint": cp, "restore": action},
        {"moved": moved, "back": back, "checkpointOnDisk": on_disk},
        passed,
        "the checkpoint file on disk + list_atoms",
    )


#: Task 13 item 2: where vam_core_audio_import puts its copies (vam_mcp.audio_import.AUDIO_DIR).
AUDIO_IMPORT_DIR = "Saves/vam_mcp/audio"


def _silent_wav(path: Path) -> None:
    """A tenth of a second of silence: a real .wav VaM loads, and nothing to hear."""
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b"\x00\x00" * 2205)


def _scene_clip_uids(info: Any) -> set[str] | None:
    """The uids in audio_info's scene clip library; None when it could not be read."""
    lib = info.get("sceneClips") if isinstance(info, dict) else None
    clips = lib.get("clips") if isinstance(lib, dict) else None
    if not isinstance(clips, list):
        return None
    return {str(c.get("uid")) for c in clips if isinstance(c, dict)}


@covers("vam_core_audio_import")
async def check_audio_import(call: Call, ctx: dict[str, Any]) -> dict:
    """Checkpoint, import a generated silent .wav: the reply must say VaM loaded it and
    audio_info must list it in the scene's clip library; then restore (two-call) and the clip must
    be gone again. The copy under Saves/vam_mcp/audio/, the source file and the checkpoint are
    deleted after. Plays nothing. Not run when CHECKPOINTS_KEPT checkpoints exist."""
    name = "audio_import (the clip is in the scene's library, and gone after a restore)"
    if not _user_scene(ctx):
        return _no_user_scene(name)
    if len(_checkpoints(ctx)) >= CHECKPOINTS_KEPT:
        return _check(name, None, None, None, False, "not runnable: a checkpoint would prune")
    clip = f"vam_mcp_smoke_{_stamp(ctx)}.wav"
    _, info0 = await call("vam_core_audio_info", {"atom": SCENE_CUBE})
    before = _scene_clip_uids(info0)
    if before is None:
        return _unreadable(name)
    import tempfile

    source = Path(tempfile.gettempdir()) / clip  # the user's file: anywhere outside VaM
    copy = _file(ctx, f"{AUDIO_IMPORT_DIR}/{clip}")
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    path = ""
    try:
        _silent_wav(source)
        err, cp = await call("vam_core_checkpoint", {"label": "smoke"})
        path = str(cp.get("checkpoint", "")) if isinstance(cp, dict) and not err else ""
        errors["checkpoint"] = err or not path
        # No checkpoint, no import: without one the clip could not be taken out again.
        if not errors["checkpoint"]:
            errors["import"], got["import"] = await call(
                "vam_core_audio_import", {"file": str(source)}
            )
            _, info1 = await call("vam_core_audio_info", {"atom": SCENE_CUBE})
            got["listed"] = _scene_clip_uids(info1)
            got["copied"] = copy.is_file()
            errors["restore"], got["restore"] = await _two_call(
                call, "vam_core_restore", {"checkpoint": path, "autoCheckpoint": False}
            )
            _, info2 = await call("vam_core_audio_info", {"atom": SCENE_CUBE})
            got["after"] = _scene_clip_uids(info2)
    finally:
        made = got.get("import") if isinstance(got.get("import"), dict) else {}
        ours = [source]
        if made.get("copied") is True:  # only a copy this run made, never one already there
            ours.append(copy)
        if path and _our_checkpoint(path):
            ours.append(_file(ctx, path))
        for leftover in ours:
            if leftover.is_file():
                leftover.unlink()
    reply = got.get("import") if isinstance(got.get("import"), dict) else {}
    listed, after = got.get("listed"), got.get("after")
    passed = (
        not any(errors.values())
        and reply.get("uid") == clip
        and reply.get("ready") is True
        and reply.get("copied") is True
        and got.get("copied") is True
        and isinstance(listed, set)
        and clip in listed
        and _load_finished(got.get("restore"))
        and isinstance(after, set)
        and clip not in after
        and after == before
    )
    return _check(
        name,
        sorted(before),
        {"import": reply, "restore": got.get("restore")},
        {"listed": sorted(listed or []), "after": sorted(after or []), "copy": got.get("copied")},
        passed,
        "audio_info's scene clip library before, after the import and after the restore",
    )


def _masked(reply: Any) -> bool:
    """A freeze reply whose `frozen` says nothing about the flag: loading or physics off hold it."""
    return isinstance(reply, dict) and _flag(reply.get("flagMasked"))


@covers("vam_core_set_mode", modes={"vam_core_set_mode": ("freeze", "unfreeze")})
async def check_set_mode_freeze(call: Call, ctx: dict[str, Any]) -> dict:
    """On the smoke scene: set_mode freeze must freeze animation and unfreeze lift it, as
    get_state reports. A freeze held by something else (flagMasked) cannot be tested: FAIL, said
    so. The user's own freeze is put back by the put-back check."""
    if not _user_scene(ctx):
        return _no_user_scene("set_mode freeze + unfreeze")
    _, state = await call("vam_core_get_state", {})
    if not isinstance(state, dict) or "frozen" not in state:
        return _unreadable("set_mode freeze + unfreeze")
    stop_err, stop = await call("vam_core_set_mode", {"mode": "freeze"})
    _, stopped = await call("vam_core_get_state", {})
    play_err, play = await call("vam_core_set_mode", {"mode": "unfreeze"})
    _, played = await call("vam_core_get_state", {})
    masked = _masked(stop) or _masked(play)
    passed = (
        not stop_err
        and not play_err
        and not masked
        and isinstance(stopped, dict)
        and _flag(stopped.get("frozen"))
        and isinstance(played, dict)
        and played.get("frozen") is not None
        and not _flag(played.get("frozen"))
    )
    return _check(
        "set_mode freeze + unfreeze",
        state,
        {"stop": stop, "play": play},
        {"afterStop": stopped, "afterPlay": played, "notTestable": masked},
        passed,
        "get_state frozen (a masked freeze is not testable)",
    )


@covers("vam_core_set_mode", modes={"vam_core_set_mode": ("play_mode", "edit_mode")})
async def check_set_mode_play_edit(call: Call, ctx: dict[str, Any]) -> dict:
    """On the smoke scene: switch to the other mode, get_state must report it; switch back,
    get_state must report the mode it had."""
    if not _user_scene(ctx):
        return _no_user_scene("set_mode play_mode/edit_mode")
    _, state = await call("vam_core_get_state", {})
    mode = str(state.get("gameMode", "")) if isinstance(state, dict) else ""
    if mode not in ("play", "edit"):
        return _unreadable("set_mode play_mode/edit_mode")
    other = "edit" if mode == "play" else "play"
    try:
        err, action = await call("vam_core_set_mode", {"mode": f"{other}_mode"})
        _, switched = await call("vam_core_get_state", {})
    finally:
        back_err, _ = await call("vam_core_set_mode", {"mode": f"{mode}_mode"})
    _, after = await call("vam_core_get_state", {})
    passed = (
        not err
        and not back_err
        and isinstance(switched, dict)
        and switched.get("gameMode") == other
        and isinstance(after, dict)
        and after.get("gameMode") == mode
    )
    return _check(
        "set_mode play_mode/edit_mode",
        mode,
        action,
        {"switched": switched, "back": after},
        passed,
        "get_state",
    )


def _broken_copy(doc: Any) -> Any:
    """A COPY of the scene with a scene plugin from a package that does not exist, in the next
    free plugin#N (a plugin already there, and its settings storable, are left alone). None when
    the scene has no CoreControl."""
    out = copy.deepcopy(doc)
    for a in _scene_atoms(out):
        if a.get("id") != "CoreControl":
            continue
        storables = a.get("storables")
        if not isinstance(storables, list):
            storables = a["storables"] = []
        pm = next(
            (s for s in storables if isinstance(s, dict) and s.get("id") == "PluginManager"),
            None,
        )
        if pm is None:
            pm = {"id": "PluginManager"}
            storables.append(pm)
        plugins = pm.get("plugins")
        if not isinstance(plugins, dict):
            plugins = pm["plugins"] = {}
        n = next(i for i in itertools.count() if f"plugin#{i}" not in plugins)
        plugins[f"plugin#{n}"] = STALLED_PLUGIN
        return out
    return None


@covers(
    "vam_core_load_scene",
    "vam_core_load_scene_commit",
    "vam_core_diagnose_scene",
    "vam_core_repair_scene",
)
async def check_load_diagnose_repair(call: Call, ctx: dict[str, Any]) -> dict:
    """Load the smoke scene (two-call): it must finish loading, list_atoms must show the Cube where
    the file holds it, and diagnose must call it healthy. Load a copy with a plugin from a package
    that does not exist: diagnose must name the plugin and call it unhealthy, and repair must not
    call it fixed. The user's scene is put back by the next check."""
    if not _user_scene(ctx):
        return _no_user_scene("load + diagnose + repair")
    smoke_rel, broken_rel = _smoke_scene(ctx), _broken_scene(ctx)
    doc = _read_json(_file(ctx, smoke_rel))
    expect = _scene_atom_at(doc, SCENE_CUBE)
    broken = _broken_copy(doc) if expect is not None else None
    if expect is None or broken is None:
        return _unreadable("load + diagnose + repair")
    _file(ctx, broken_rel).write_text(json.dumps(broken), encoding="utf-8")
    errors: dict[str, bool] = {}
    got: dict[str, Any] = {}
    errors["load"], got["load"] = await _two_call(
        call, "vam_core_load_scene", {"path": smoke_rel, "autoCheckpoint": False}
    )
    _, loaded_at = await _atom_at(call, SCENE_CUBE)
    errors["diagnose"], got["diagnose"] = await call("vam_core_diagnose_scene", {})
    errors["loadBroken"], got["loadBroken"] = await _two_call(
        call, "vam_core_load_scene", {"path": broken_rel, "autoCheckpoint": False}
    )
    errors["diagnoseBroken"], got["diagnoseBroken"] = await call("vam_core_diagnose_scene", {})
    errors["repair"], got["repair"] = await call("vam_core_repair_scene", {"timeout": 30})
    healthy = got["diagnose"] if isinstance(got["diagnose"], dict) else {}
    sick = got["diagnoseBroken"] if isinstance(got["diagnoseBroken"], dict) else {}
    repair = got["repair"] if isinstance(got["repair"], dict) else {}
    named = [
        p
        for p in (sick.get("plugins") or [])
        if isinstance(p, dict) and p.get("url") == STALLED_PLUGIN
    ]
    # Review of the plugin comparison: VaM keeps an entry for a plugin whose package is missing,
    # so it is a 'plugins' row whose reason says its file does not exist -- and it is NOT also
    # reported as declared-but-not-loaded.
    passed = (
        not any(errors.values())
        and _load_finished(got["load"])
        and _load_finished(got["loadBroken"])
        and _gap(loaded_at, expect) < 0.01
        and _flag(healthy.get("healthy"))
        and _said_false(sick.get("healthy"))
        and len(named) == 1
        and all("does not exist" in str(p.get("reason", "")) for p in named)
        and sick.get("pluginsNotLoaded") == []
        and _said_false(repair.get("fixed"))
    )
    return _check(
        "load + diagnose + repair",
        {"expectCube": expect},
        {"errors": errors},
        {"cubeLoadedAt": loaded_at, "replies": got},
        passed,
        "list_atoms after each load, and the plugin we put in the file",
    )


def _remove_run_dir(ctx: dict[str, Any]) -> None:
    """Delete this run's smoke folder, and only it: a folder directly under SCENE_DIR named for
    this run's stamp. The user's copies live elsewhere and are never touched."""
    folder = _file(ctx, _run_dir(ctx))
    base = _file(ctx, SCENE_DIR).resolve()
    if (
        folder.is_dir()
        and folder.resolve().parent == base
        and folder.name.startswith(RUN_DIR_PREFIX)
    ):
        shutil.rmtree(folder, ignore_errors=True)


async def _put_back_mode_and_freeze(call: Call, ctx: dict[str, Any]) -> tuple[bool, Any]:
    """Put the user's Play/Edit mode back, then their freeze flag when it was KNOWN: a freeze held
    by loading or physics-off (masked) says nothing about the flag, so the flag is left alone.
    Mode first, because VaM's auto-freeze-on-Edit can change the freeze. (ok, the state after)."""
    was = ctx.get("user_state") or {}
    _, now = await call("vam_core_get_state", {})
    now = now if isinstance(now, dict) else {}
    mode = str(was.get("gameMode") or "")
    if mode in ("play", "edit") and now.get("gameMode") != mode:
        await call("vam_core_set_mode", {"mode": f"{mode}_mode"})
    flag_known = _flag(was.get("autoSimulation")) and not _flag(was.get("loading"))
    if flag_known:
        _, now = await call("vam_core_get_state", {})
        now = now if isinstance(now, dict) else {}
        want = _flag(was.get("frozen"))
        if _flag(now.get("frozen")) != want:
            await call("vam_core_set_mode", {"mode": "freeze" if want else "unfreeze"})
    _, now = await call("vam_core_get_state", {})
    now = now if isinstance(now, dict) else {}
    ok = (mode not in ("play", "edit") or now.get("gameMode") == mode) and (
        not flag_known or _flag(now.get("frozen")) == _flag(was.get("frozen"))
    )
    return ok, now


@covers("vam_core_load_scene", "vam_core_load_scene_commit")
async def check_put_back_user_scene(call: Call, ctx: dict[str, Any]) -> dict:
    """LAST, and whenever anything was replaced: load the user's copy back (two-call). Their scene
    is back only when the load finished, VaM's scene name is the copy, no smoke Cube is listed and
    every one of their atoms is (all pages). Then their mode and freeze are put back. The run's
    smoke folder is deleted; the user's copy is KEPT, and its path reported."""
    user = _user_scene(ctx)
    was = ctx.get("user_state") or {}
    if not ctx.get("scene_touched") or not user:
        _remove_run_dir(ctx)
        # Not a pass: with no copy saved the scene family did nothing, so nothing was tested here.
        return _check(
            "the user's scene put back",
            None,
            None,
            None,
            False,
            "the user's scene was not saved first: nothing was replaced, nothing to put back",
        )
    try:
        err, reply = await _two_call(
            call, "vam_core_load_scene", {"path": user, "autoCheckpoint": False}
        )
        _, state = await call("vam_core_get_state", {})
        state = state if isinstance(state, dict) else {}
        cubes = await _atoms_listing(call, SCENE_CUBE)
        back = await _all_atoms(call)
        user_back = (
            not err
            and _load_finished(reply)
            and _same_scene(state.get("scene"), user)
            and not _flag(state.get("loading"))
            and cubes is not None
            and not cubes
            # Not a separate guard: an unreadable listing (None) fails the subset test below,
            # because a saved copy always holds at least CoreControl.
            and set(ctx.get("user_atoms", [])) <= set(back or ())
        )
        state_back, now = await _put_back_mode_and_freeze(call, ctx) if user_back else (False, None)
    finally:
        _remove_run_dir(ctx)
    return _check(
        "the user's scene put back",
        {"openSceneBefore": was.get("scene"), "modeBefore": was.get("gameMode")},
        reply,
        {
            "copyKeptAt": user,
            "sceneNow": state.get("scene"),
            "smokeCubes": sorted(cubes or []),
            "userAtomsMissing": sorted(set(ctx.get("user_atoms", [])) - set(back or [])),
            "stateNow": now,
        },
        user_back and state_back,
        "get_state, and every list_atoms page after the load",
    )


#: Saved FIRST in the run, before anything changes the scene; then the New scene is opened for
#: every later check (G-044).
SCENE_SETUP = [check_user_scene_saved, check_new_scene_first]
#: The scene family, run LAST: it replaces the open scene; the put-back is the very last check.
SCENE_CHECKS = [
    check_save_scene,
    check_overwrite_scene,
    check_checkpoint_restore,
    check_audio_import,
    check_set_mode_freeze,
    check_set_mode_play_edit,
    check_load_diagnose_repair,
    check_put_back_user_scene,
]


def scene_note(results: list[dict]) -> str:
    """One line for stdout: which scene was open, and where its copy is kept."""
    for r in results:
        if r.get("check") == "the user's scene put back" and isinstance(r.get("after"), dict):
            before = r.get("before") if isinstance(r.get("before"), dict) else {}
            name = before.get("openSceneBefore")
            was = repr(name) if name else "an unsaved scene (no file name)"
            return (
                f"the open scene was {was}; it was reloaded from the copy kept at "
                f"{r['after'].get('copyKeptAt')}"
            )
    return ""


CHECKS = [
    check_health,
    *SCENE_SETUP,
    check_add_atom,
    check_move,
    check_atom_state,
    check_describe_atom,
    check_get_state,
    check_set_param,
    check_undo,
    check_cli_call,
    check_storable_json,
    check_invoke_action,
    check_batch_read,
    check_invoke,
    check_lease,
    check_list_capabilities,
    check_list_tools,
    check_trust_list,
    check_app_tools,
    check_security_pref,
    check_ui_refuses_network_toggle,
    check_hub_resources,
    check_process,
    *POSING_SETUP,
    *CAPTURE_CHECKS,
    *SAMPLING_CHECKS,
    *FRAMES_CHECKS,
    *CONTENT_CHECKS,
    check_audio_info,
    check_remove_person,
    *PLUGIN_CHECKS,
    *UI_CHECKS,
    *MISC_CUBE_CHECKS,
    check_screenshot,
    check_remove_atom,
    *SCENE_CHECKS,
]


def checks_for(ctx: dict[str, Any]) -> list[Any]:
    """The checks a run makes: all of them, or with `no_scene` none that saves or replaces the open
    scene (the user's copy, the scene family and the put-back)."""
    if ctx.get("no_scene"):
        skip = {*SCENE_SETUP, *SCENE_CHECKS}
        return [fn for fn in CHECKS if fn not in skip]
    return list(CHECKS)


async def run_these(call: Call, ctx: dict[str, Any], fns: list[Any]) -> list[dict]:
    """Run checks in order. A check that raises is recorded as FAILED, never skipped, and the run
    goes on: the put-back must still run after a scene check raised."""
    results = []
    for fn in fns:
        try:
            result = await fn(call, ctx)
        except Exception as exc:  # noqa: BLE001 -- a smoke run must report, not stop
            result = _check(fn.__name__, None, None, repr(exc), False, "exception")
        result["fn"] = fn.__name__
        # Named in the evidence, so the tool catalogue credits every tool a check exercised.
        result["covers"] = list(COVERS.get(fn.__name__, ()))
        results.append(result)
    return results


async def run_checks(call: Call, ctx: dict[str, Any]) -> list[dict]:
    """Run every check the context asks for, in order.

    G-044 review: the user's scene is replaced from the New-scene check on, for the whole run, so
    a run that stops part-way (Ctrl-C, a cancelled task: not an Exception, so run_these does not
    catch it) still loads their copy back here, and the copy's path is said on stderr as soon as
    it is saved, before anything is replaced."""
    fns = checks_for(ctx)
    results: list[dict] = []
    try:
        for fn in fns:
            results += await run_these(call, ctx, [fn])
            if fn is check_user_scene_saved and _user_scene(ctx):
                print(f"the open scene is saved at {_user_copy_path(ctx)}", file=sys.stderr)
    finally:
        put_back = check_put_back_user_scene
        ran = {r.get("fn") for r in results}
        # `scene_touched` is belt and braces: the put-back returns without loading when it is
        # unset (and --no-scene never sets it), so a mutant dropping it here is equivalent.
        if put_back.__name__ not in ran and ctx.get("scene_touched"):
            # An aborted run writes no evidence: the outcome is said here (review round 2). A
            # put-back that raises (the session died) is said too, and swallowed, so the abort's
            # own error is the one that propagates (review round 3). Only Exception: a second
            # Ctrl-C during the put-back still stops it.
            try:
                back = await put_back(call, ctx)
                failure = None if back["passed"] else ""
            except Exception as exc:  # noqa: BLE001 -- report, then let the abort propagate
                failure = f" ({exc!r})"
            if failure is None:
                said = f"PASS: the user's scene was put back from {_user_copy_path(ctx)}"
            else:
                said = (
                    f"FAIL: the user's scene was NOT put back; load {_user_copy_path(ctx)}{failure}"
                )
            print(f"after the aborted run, {said}", file=sys.stderr)
    return results


def _user_copy_path(ctx: dict[str, Any]) -> Path:
    """The user's copy as a full path: its own path is relative to VaM's root, not the cwd."""
    return _file(ctx, _user_scene(ctx))


async def _live(vam_root: str, no_scene: bool = False) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    # The WHOLE environment, as `vam-mcp call` passes it (G-032 review): the SDK's default keeps a
    # few variables only, so VAM_MCP_* set in the shell would reach the CLI check's proxy and not
    # this one, and the two could attach to different hubs.
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "vam_mcp"], env=dict(os.environ)
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
            return parse_result(await session.call_tool(name, arguments))

        async def list_tools() -> dict[str, Any]:
            return {t.name: t.input_schema for t in (await session.list_tools()).tools}

        async def run() -> list[dict]:
            from vam_mcp.lease_gate import ENV_LEASE_FILE
            from vam_mcp.trust_persistence import resolve_trust_path

            ctx = {
                "vam_root": vam_root,
                # The protocol's own listing, read when a check asks: what an MCP client sees.
                "list_tools": list_tools,
                # The file the hub persists approvals to, read as the trust_list observer.
                "trust_path": str(resolve_trust_path()),
                # The lease file as the hub resolves it (doctor.py does the same).
                "lease_path": os.environ.get(ENV_LEASE_FILE, "").strip() or None,
                "no_scene": no_scene,
                # The Hub API read apart from the tool: the hub_resources observer (G-031).
                "hub_api_detail": _hub_api_detail,
            }
            return await run_checks(call, ctx)

        return await under_the_lease(call, run)


async def under_the_lease(
    call: Call,
    body: Callable[[], Awaitable[list[dict]]],
    *,
    pause: float = LEASE_STATUS_PAUSE_S,
) -> list[dict]:
    """Take the lease, run `body`, and release it -- unless the caller already held it.

    Extracted so the sequence is testable with a fake `call` (review of the Task 13 follow-up).
    G-046 (1): a status that stays unknown (unreadable, an error, no object) stops the run before
    the acquire, with the lease left exactly as it was: whether the caller held it cannot be told,
    so neither taking it nor giving it back at the end is safe.
    """
    before: Any = None
    for attempt in range(LEASE_STATUS_TRIES):
        err, before = await call("vam_lease", {"mode": "status"})
        if not err and lease_status_known(before):
            break
        if attempt + 1 < LEASE_STATUS_TRIES:
            await asyncio.sleep(pause)
    else:
        raise SystemExit(
            f"lease status unknown (unreadable or refused) after {LEASE_STATUS_TRIES} tries, so "
            "nothing was run and "
            f"the lease was left alone (whether this session holds it is unknown): {before}"
        )
    release = release_after_run(before)
    lease_err, lease = await call(
        "vam_lease", {"mode": "acquire", "label": "live smoke suite (P05-5)"}
    )
    if not lease_granted(lease_err, lease):
        # Without the lease every mutating check fails with lease_held, which would read as a
        # regression. Stop and say why instead.
        raise SystemExit(f"lease not acquired, nothing was run: {lease}")
    # Everything after the grant is inside the try, so a failure never leaves the lease held
    # (review I-1).
    try:
        return await body()
    finally:
        if release:
            await call("vam_lease", {"mode": "release"})


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--vam-root", default="C:/Games/VaMX")
    ap.add_argument("--evidence", default="docs/evidence/live-smoke.json")
    ap.add_argument("--list", action="store_true", help="list the checks and exit")
    ap.add_argument(
        "--no-scene",
        action="store_true",
        help="skip every check that saves, replaces or reloads the open scene",
    )
    return ap.parse_args(argv)


def result_line(r: dict) -> str:
    """One check's console line. A check that could not be graded says so, with why, and not
    FAIL (AGENTS evidence rule 8: a cannot-grade is a result, and the prose agrees with the
    record and the exit code)."""
    if r.get("passed"):
        return f"PASS {r['check']}"
    if r.get("gradeable", True) is False:
        after = r.get("after")
        why = after.get("cannotGrade") if isinstance(after, dict) else None
        return f"CANNOT GRADE {r['check']} -- {why}" if why else f"CANNOT GRADE {r['check']}"
    return f"FAIL {r['check']}"


def run_verdict(results: list[dict]) -> dict[str, Any]:
    """The run's verdict: `passed` when every GRADED check passed, and the checks that could not
    be graded by name. Review round 3, AGENTS evidence rule 8 (as scripts/p2_07_install_live.py
    does): a cannot-grade is a result, not a failure, so it does not fail the run or its exit
    code; it is named in the evidence and on the console so nobody reads it as a pass."""
    graded = [r for r in results if r.get("gradeable", True)]
    return {
        "passed": all(r["passed"] for r in graded),
        # Not `cannotGrade`: in a check's evidence that names its reason (review round 4).
        "cannotGradeChecks": [r["check"] for r in results if not r.get("gradeable", True)],
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list:
        for fn in checks_for({"no_scene": args.no_scene}):
            print(fn.__name__)
        return 0
    try:
        results = asyncio.run(_live(args.vam_root, args.no_scene))
    except BaseExceptionGroup as group:
        # G-046 (5): a stop raised inside the MCP client (the lease checks' SystemExit) arrives
        # wrapped once per task group -- stdio_client's and ClientSession's, so two deep. Exit
        # with the first stop's own line, not a group traceback. Anything else in the group is a
        # real error and propagates unchanged.
        stops, rest = group.split(SystemExit)
        if stops is None or rest is not None:
            raise
        stop: BaseException = stops
        while isinstance(stop, BaseExceptionGroup):
            stop = stop.exceptions[0]
        raise stop from None
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain", "--", "scripts", "src"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    )
    verdict = run_verdict(results)
    doc = {
        "suite": "live-smoke (P05-5)",
        "git_sha": sha,
        # True when scripts/ or src/ had uncommitted changes: the sha then does not name the code.
        "dirty": dirty,
        "utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "passed": verdict["passed"],
        "cannotGradeChecks": verdict["cannotGradeChecks"],
        "results": results,
    }
    out = Path(args.evidence)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2, default=str) + "\n", encoding="utf-8", newline="\n")
    for r in results:
        print(result_line(r))
    short = verdict["cannotGradeChecks"]
    if short:
        print(
            f"{len(short)} check{'' if len(short) == 1 else 's'} could not be graded: "
            f"{', '.join(short)}"
        )
    note = scene_note(results)
    if note:
        print(note)
    print(f"evidence: {out}")
    return 0 if doc["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
