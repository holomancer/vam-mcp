# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-011 typed op-result contract + NFR-3 timeout tiers for the VaM transport.

A hub->VaM RESPONSE payload (per D-017 pin (i), the error rides in the RESPONSE payload) maps to a
:class:`~vam_mcp.transport.VamResponse`: either a success result or a typed error with a **closed**
D-011 category (SPEC §4). An unrecognized category **fails closed** (a non-retriable ``INTERNAL``
error, never a silent "ok"). Timeout tiers (NFR-3) set how long the hub waits per op class.

SimpleJSON note: VaM serializes bool/int/float as **quoted strings** (``"true"``/``"0.7"``), so
``ok`` is parsed with the string-aware :func:`_is_true` - never Python ``bool()`` (``bool("false")``
is ``True``, which would map a failure to a silent success).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from vam_mcp.transport import VamResponse


class D011Category(StrEnum):
    """The closed set of op-level failure categories (SPEC §4 / D-011)."""

    ITEM_MISSING = "item_missing"  # pre-refresh; retriable after a VPB force-refresh
    READBACK_MISMATCH = "readback_mismatch"
    PERMISSION_DENIED = "permission_denied"
    HARD_STOP_ACTIVE = "hard_stop_active"
    UN_SERIALIZABLE_STORABLE = "un_serializable_storable"
    SANDBOX_BLOCKED = "sandbox_blocked"
    MAIN_THREAD_MARSHAL_FAILED = "main_thread_marshal_failed"
    PROVIDER_ERROR = "provider_error"
    QUEUE_FULL = "queue_full"
    RATE_LIMITED = "rate_limited"
    SERIAL_QUEUE_TIMEOUT = "serial_queue_timeout"
    INDETERMINATE = "indeterminate"  # may_have_applied - agent must re-verify
    UNRECOVERABLE_HANG = "unrecoverable_hang"  # VaM frozen (distinct from timeout)
    TIMEOUT = "timeout"
    VAM_NOT_CONNECTED = "vam_not_connected"  # link down
    VAM_NOT_READY = "vam_not_ready"  # package index not synced
    #: P2-22, and these four are MEASURED rather than proposed: the in-VaM bridge already emits them
    #: (`Err("bad_request")` x25, `not_found` x14, `precondition_failed` x2, `not_batchable` x2 --
    #: counted from bepinex/*.cs on 2026-07-30), and because they were absent here
    #: `_coerce_category` turned all 43 of those results into INTERNAL. The category was being
    #: DISCARDED between the op that chose it and the agent told to read it -- the same defect P3-17
    #: fixed for error CONTENT, one field over. None is RETRIABLE: every one describes something a
    #: retry cannot change (a malformed request, a thing that does not exist, an unmet precondition,
    #: an op that cannot be batched).
    #:
    #: `tests/test_wire_categories.py` now pins this list against the .cs source in both directions,
    #: so neither side can add a category the other has never heard of.
    BAD_REQUEST = "bad_request"
    NOT_FOUND = "not_found"
    PRECONDITION_FAILED = "precondition_failed"
    NOT_BATCHABLE = "not_batchable"
    #: `ui click`/`ui set` (2026-08-21, Task 5): a ref that no longer resolves (the panel was
    #: rebuilt) or resolves to an object whose label no longer matches the one recorded when the
    #: ref was read (VaM recycled the GameObject to show a different row in a virtualised list).
    #: NOT retriable on the SAME ref -- the fix is re-reading the tree for a fresh one, not
    #: resending the identical request.
    STALE_REF = "stale_ref"
    #: `ui click` (2026-08-21, Task 6): the widget's label reads like it destroys something
    #: (delete/remove/overwrite/save/reset/clear/erase, case-insensitive substring match) and the
    #: caller did not pass `confirm: true`. A LABEL HEURISTIC, not a guarantee -- a badly-named
    #: destructive control evades it -- but it catches the overwhelmingly common case. NOT
    #: retriable on the SAME request: resending identical arguments repeats the same refusal;
    #: only a caller adding `confirm: true` proceeds, and that is a different request, not a retry.
    CONFIRM_REQUIRED = "confirm_required"
    INTERNAL = "internal"  # fail-closed fallback for genuinely-unrecognized input


# Categories the hub may safely retry (backpressure / transient readiness / pre-refresh).
# NOT retriable: indeterminate (may double-apply a non-idempotent mutate), unrecoverable_hang,
# timeout, permission/serialization failures, provider_error.
RETRIABLE: frozenset[D011Category] = frozenset(
    {
        D011Category.QUEUE_FULL,
        D011Category.RATE_LIMITED,
        D011Category.VAM_NOT_CONNECTED,
        D011Category.VAM_NOT_READY,
        D011Category.ITEM_MISSING,  # SPEC §4 retriable (content-load force-refreshes first)
    }
)


class OpClass(StrEnum):
    READ = "read"
    MUTATE = "mutate"
    SLOW = "slow"  # content-load, scene-load, view-set - multi-frame


#: WIRE OPS THE SIBLING MEASURED AS SLOW (P1-30c), from its `BridgeServer.SlowOps` -- a set arrived
#: at empirically, one timeout at a time, over a long live project. It is recorded here as the
#: reference our tier assignment is checked against, so a divergence has to be a DECISION rather
#: than an oversight. Names are the sibling's (hyphenated); ours differ where the op differs.
#:
#: We deliberately do NOT match it item-for-item: `merge`/`set-morph`/`open-plugin-ui` are ops we do
#: not publish, and `save` is not a hub tool here. What matters is that every op we DO share is at
#: least as generous as theirs.
#:
#: UPDATED 2026-07-29 (P3-36): `checkpoint` and `restore` USED to be listed above as "ops we do not
#: publish". They are published now, and both are SLOW-class here -- which is what this reference
#: set said they measured as, so the tier agrees with their evidence rather than merely not
#: contradicting it.
SIBLING_MEASURED_SLOW_OPS: frozenset[str] = frozenset(
    {
        "screenshot",
        "load",
        "save",
        "merge",
        "restore",
        "checkpoint",
        "batch",
        "camera",
        "camera-probe",
        "add-content",
        "content-refresh",
        "var-enable",
        "add-plugin",
        "add-atom",
        "set-morph",
        "open-plugin-ui",
    }
)

# NFR-3 per-op-class timeout tiers (seconds). Invariant: slow >= mutate >= read (asserted in tests).
TIMEOUT_TIERS: dict[OpClass, float] = {
    OpClass.READ: 5.0,
    OpClass.MUTATE: 10.0,
    OpClass.SLOW: 30.0,
}

#: Absolute ceiling on any caller-raised deadline. A caller may extend its own op past the tier --
#: a heavy mesh genuinely takes a while -- but not without bound, because the lane is SHARED and an
#: unbounded wait is a denial of service against every other client (MINOR-3).
MAX_OP_SECONDS: float = 180.0

#: Head-room added to a caller's IN-VaM budget to get the hub's deadline.
#:
#: These are two different clocks and confusing them is the whole of P3-22. `wear_item`'s `timeout`
#: argument is the budget the PLUGIN spends waiting for a mesh; the hub's deadline is how long it
#: waits for the plugin's reply. If they are equal the hub times out at the exact moment the plugin
#: is finishing, so an op that uses its full budget ALWAYS looks like a failure -- observed live
#: twice, reported as "VaM call timed out" while the item was in fact worn. The hub must therefore
#: outlast the plugin by a round trip plus the mount work that precedes the budgeted wait.
OP_DEADLINE_MARGIN_SECONDS: float = 20.0

#: Found live 2026-11-20: repair_scene allowed (and defaulted to) 300 s while the hub caps an op at
#: MAX_OP_SECONDS, so a repair that used its budget was abandoned mid-work. A repair's budget is the
#: lane ceiling less the margin -- schema maximum and default, the bridge's default and cap
#: (VamMcpBridge.RepairSceneTimeoutSec, pinned by a test) and the hub's assumed default.
REPAIR_BUDGET_MAX_S: float = MAX_OP_SECONDS - OP_DEADLINE_MARGIN_SECONDS


def transport_deadline(op_class: OpClass, caller_budget: float | None) -> float:
    """How long the hub should wait for one op, given its class and any caller-declared budget.

    Never SHORTER than the op's own tier, never longer than :data:`MAX_OP_SECONDS`, and always
    longer than the caller's in-VaM budget by :data:`OP_DEADLINE_MARGIN_SECONDS` -- see above for
    why the two clocks must not be equal.
    """
    tier = TIMEOUT_TIERS[op_class]
    if caller_budget is None or caller_budget <= 0:
        return tier
    return min(max(tier, caller_budget + OP_DEADLINE_MARGIN_SECONDS), MAX_OP_SECONDS)


#: The bridge's own ceiling on a scene load's settle wait (`SceneLoadCeilingSec`, VamMcpBridge.cs;
#: spec 2026-11-20 scene-load-progress). A test pins the two together.
SCENE_LOAD_CEILING_S: float = 3600.0

#: How much longer the queue holds a scene-load commit than the commit waits for the reply: the
#: commit's own wait must end first, so it can answer "loading" instead of being evicted.
SCENE_LOAD_DETACH_MARGIN_S: float = 5.0


#: The bridge's own budgets after the commit wait (VamMcpBridge.cs UidSettleBudgetSec /
#: RecoveryBudgetSec; a test pins them to the C# source).
UID_SETTLE_BUDGET_S = 60.0
RECOVERY_BUDGET_S = 120.0


def scene_load_transport_s(sent_timeout: object) -> float:
    """How long the hub keeps listening for a scene load's reply after it stopped waiting: the
    bridge's worst case -- the commit wait, then the uid settle and the content recovery on their
    own clocks -- plus a minute. `sent_timeout` is the `timeout` on the wire (the bridge clamps it
    to its ceiling)."""
    sent = caller_budget({"timeout": sent_timeout})
    settle = min(sent, SCENE_LOAD_CEILING_S) if sent is not None else SCENE_LOAD_CEILING_S
    return settle + min(settle, UID_SETTLE_BUDGET_S) + min(settle, RECOVERY_BUDGET_S) + 60.0


def caller_budget(arguments: Mapping[str, Any]) -> float | None:
    """The caller's declared in-VaM budget, if the tool takes one and it is a usable number."""
    raw = arguments.get("timeout")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if value > 0 else None


def _is_true(raw: Any) -> bool:
    """True only for real ``True`` or the SimpleJSON string ``"true"`` - never Python ``bool()``."""
    return raw is True or (isinstance(raw, str) and raw.strip().lower() == "true")


def labelled(text: str, called: str, said: str, dispatched: str | None = None) -> str:
    """THE rule every refusal an agent reads follows (D-073): it starts with the name the agent
    called (`said`: a merged tool with its mode).

    The bridge's messages carry no name: it knows only its wire op, which no agent calls. The hub's
    own refusals mostly start with the tool's name already, and are not named twice. A hub refusal
    keyed on the record a call DISPATCHED to, or on any merged tool's member (a name no agent can
    call), gives that leading name way to `said`. Only a whole leading name counts:
    a tool name is never the start of a longer one."""
    if re.match(rf"{re.escape(called)}(?!\w)", text):
        return text
    from vam_mcp.tools.merges import member_names  # here: merges sits above errors

    hidden = set(member_names()) | ({dispatched} if dispatched else set())
    hidden.discard(called)
    for name in sorted(hidden, key=len, reverse=True):
        lead = re.match(rf"'?{re.escape(name)}'?(?!\w)", text)
        if lead is not None:
            return said + text[lead.end() :]
    return f"{said}: {text}"


def map_op_result(payload: dict[str, Any]) -> VamResponse:
    """Map a RESPONSE payload ``{ok, content, error, category}`` to a VamResponse, failing closed.

    A success requires ``ok`` truthy AND no failure category present. A present failure category, an
    unrecognized/missing category, or a non-truthy ``ok`` all yield a typed error (``INTERNAL`` on
    unrecognized input) - never a silent success.
    """
    category_raw = payload.get("category")
    if _is_true(payload.get("ok")) and category_raw is None:
        return VamResponse(ok=True, content=payload.get("content"))
    category = _coerce_category(category_raw)
    error = payload.get("error") or category.value
    # CONTENT IS PRESERVED ON FAILURE (P3-17). It used to be dropped here, which made several
    # error messages refer to fields the caller could never see -- add_atom says "see
    # availableTypes" and attaches them, and the agent got the sentence without the list. It also
    # pushed mount_package into reporting a failed mount as ok=true/status="not_found", because
    # returning a typed error would have thrown away entryCount/failures/recoveryError.
    # The content on an error comes from the FIRST-PARTY bridge, exactly like the content on a
    # success, so keeping it adds no trust surface -- it only stops the diagnostic being deleted
    # between the op that wrote it and the agent that was told to read it.
    return VamResponse(
        ok=False, content=payload.get("content"), error=str(error), category=category.value
    )


#: The category a lease refusal carries (D-032). It sits BESIDE the closed D-011 enum, as a
#: deliberate addition, and it is retriable: the holder will release, or lapse.
LEASE_HELD = "lease_held"


def is_retriable(category: str | None) -> bool:
    """True only for a recognized retriable category (or `lease_held`); unknown/None fails closed
    to non-retriable. The hub's error text and structure ask this, so there is one rule (G-032:
    asking only the enum reported a lease refusal as "not retriable")."""
    if category == LEASE_HELD:
        return True
    return _coerce_category(category) in RETRIABLE


def _coerce_category(raw: Any) -> D011Category:
    if raw is None:
        return D011Category.INTERNAL
    try:
        return D011Category(raw)
    except ValueError:
        return D011Category.INTERNAL
