# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The two sides of the wire must agree on the set of failure categories.

The in-VaM plugin sends a category string with a failure. `_coerce_category` maps an unrecognised
one to `INTERNAL`, fail-closed, which is the right default and also a perfect silencer: a category
missing from the enum is thrown away between the op that chose it and the agent told to read it, and
nothing else would say so.

IT READS THE C# SOURCE. Pinning the python enum against a python list would be pinning it against
itself; the authority for "what does the bridge actually send" is the bridge. Both directions are
asserted, because each failure is different: a string the plugin sends and python lacks is a
DISCARDED category, and a category python knows that the plugin never sends is dead weight (or a
rename someone half-finished).
"""

from __future__ import annotations

import re
from pathlib import Path

from vam_mcp.errors import RETRIABLE, ErrorCategory

BEPINEX = Path(__file__).resolve().parent.parent / "bepinex"

#: The plugin's failure helper: `Err("category", "message")`. Only a literal first argument is seen
#: here. Some calls pass a variable, and a category sent only that way would go unnoticed.
#: An Err(...) call's first argument: a literal, or an expression choosing between literals.
_ERR_CALL = re.compile(r"\bErr\(([^,;]*),")

#: Categories the HUB produces, so the plugin never needs to send them. Check `src/` for the
#: producer before adding one.
_HUB_ONLY: dict[str, str] = {
    "rate_limited": "hub-side fairness, applied before anything reaches the wire",
    "serial_queue_timeout": "the hub's queue, which the plugin cannot observe",
    "vam_not_connected": "by definition unreachable from inside VaM",
    "timeout": "the hub's clock decides a timeout; the plugin never self-reports one",
}

#: Vocabulary that stays in the enum although a category here may have no producer on either side,
#: which is a different fact from "hub-only". Each names a real state this system can enter. Keeping
#: one costs a line here; dropping it means a two-sided change when something needs to send it.
#:
#: `readback_mismatch` does not belong here: `set_param` sends it for a write that VaM did not keep.
_DECLARED_BUT_UNEMITTED: dict[str, str] = {
    "un_serializable_storable": "KEEP: no producer; a save reports a storable it had to drop in "
    "its content, not as a category",
    "sandbox_blocked": "KEEP: no producer; names a plugin blocked by MVRScript's sandbox",
    "main_thread_marshal_failed": "KEEP: no producer; names a request that could not be run on "
    "VaM's main thread",
    "unrecoverable_hang": "KEEP: no producer; the stall watchdog sends a plugin_stall event, not "
    "a category",
}


def _wire_categories() -> set[str]:
    found: set[str] = set()
    for source in sorted(BEPINEX.glob("*.cs")):
        text = source.read_text(encoding="utf-8", errors="replace")
        for first in _ERR_CALL.findall(text):
            found |= set(re.findall(r'"([a-z_]+)"', first))
    return found


def test_the_plugin_sends_no_category_python_would_DISCARD() -> None:
    # A category missing from the enum would reach the agent as INTERNAL.
    wire = _wire_categories()
    assert wire, "no Err(...) calls found -- the extractor is broken, not the code"
    known = {c.value for c in ErrorCategory}
    assert wire <= known, f"the plugin sends categories python coerces to INTERNAL: {wire - known}"


def test_python_defines_no_category_the_plugin_never_sends_without_saying_why() -> None:
    # The other direction, which catches a half-finished rename and dead weight. Anything that is
    # legitimately hub-only must be listed WITH a reason, so the exemption cannot grow silently.
    known = {c.value for c in ErrorCategory}
    accounted = set(_HUB_ONLY) | set(_DECLARED_BUT_UNEMITTED) | {"internal", "indeterminate"}
    unexplained = known - _wire_categories() - accounted
    assert not unexplained, (
        f"python defines categories the plugin never sends and _HUB_ONLY does not explain: "
        f"{unexplained}"
    )


def test_the_exemption_list_itself_does_not_rot() -> None:
    # If a name is removed from the enum, its exemption must go too.
    known = {c.value for c in ErrorCategory}
    listed = set(_HUB_ONLY) | set(_DECLARED_BUT_UNEMITTED)
    assert listed <= known, f"the lists name non-existent categories: {listed - known}"
    # An entry for a category the plugin does send exempts nothing.
    assert not (listed & _wire_categories())
    # And the two lists must not overlap: each gives a different reason, so one of the two entries
    # would be wrong.
    assert not (set(_HUB_ONLY) & set(_DECLARED_BUT_UNEMITTED))


def test_a_category_a_retry_cannot_change_is_not_advertised_RETRIABLE() -> None:
    # Getting this wrong would tell an agent to re-send a malformed request or re-ask for a package
    # that does not exist. That is why "the Hub has no such package" is not `ITEM_MISSING`, which is
    # retriable.
    for category in (
        ErrorCategory.BAD_REQUEST,
        ErrorCategory.NOT_FOUND,
        ErrorCategory.PRECONDITION_FAILED,
        ErrorCategory.NOT_BATCHABLE,
    ):
        assert category not in RETRIABLE


def test_READBACK_MISMATCH_is_not_advertised_RETRIABLE() -> None:
    # A retry cannot change it: the param exists, the call was accepted, and VaM declined the value.
    # Advertised as retriable, it would put an agent in a loop re-sending a write that does not
    # take.
    assert ErrorCategory.READBACK_MISMATCH not in RETRIABLE


def test_the_set_param_READ_BACK_has_a_producer_in_the_plugin() -> None:
    # The reverse-direction test above would also catch this, by way of the exemption list -- but it
    # would report it as "python defines a category the plugin never sends", which is the symptom
    # rather than the cause. If nothing in the plugin reports a mismatch, set_param's read-back
    # tells the agent nothing.
    assert "readback_mismatch" in _wire_categories()
