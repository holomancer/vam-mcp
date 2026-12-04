# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-22: the two sides of the wire must agree on D-011's category set.

THIS EXISTS BECAUSE THEY DIDN'T, AND NOTHING NOTICED. The in-VaM plugin emits a category string with
every failure; `_coerce_category` maps an unrecognised one to `INTERNAL`, fail-closed, which is the
right default and also a perfect silencer. Measured on 2026-07-30: `bad_request` (25 call
sites), `not_found` (14), `precondition_failed` (2) and `not_batchable` (2) were all absent from the
enum, so 43 error results arrived with their category replaced by "internal" -- the diagnostic
thrown away between the op that chose it and the agent told to read it.

IT READS THE C# SOURCE, which is the only way this can be a real check. Pinning the python enum
against a python list would be pinning it against itself; the authority for "what does the bridge
actually send" is the bridge. Both directions are asserted, because each failure is different: a
string the plugin sends and python lacks is a DISCARDED category, and a category python knows that
the plugin never sends is dead weight (or a rename someone half-finished).
"""

from __future__ import annotations

import re
from pathlib import Path

from vam_mcp.errors import RETRIABLE, D011Category

BEPINEX = Path(__file__).resolve().parent.parent / "bepinex"

#: The plugin's failure helper: `Err("category", "message")`. Only the literal first argument is a
#: category -- a variable there would be invisible here, which is why the plugin uses literals.
_ERR_CALL = re.compile(r'\bErr\(\s*"([a-z_]+)"')

#: Categories the HUB genuinely produces, so the plugin never needs to send them. Every entry was
#: verified by grep against `src/` before being listed -- the first draft of this list asserted the
#: hub emits `readback_mismatch` and it emits nothing of the kind, which is the exact "do not write
#: an excuse you have not checked" failure this project keeps paying for.
_HUB_ONLY: dict[str, str] = {
    "hard_stop_active": "the hub owns the stop controller",
    "rate_limited": "hub-side fairness, applied before anything reaches the wire",
    "serial_queue_timeout": "the hub's queue, which the plugin cannot observe",
    "vam_not_connected": "by definition unreachable from inside VaM",
    "timeout": "the hub's clock decides a timeout; the plugin never self-reports one",
}

#: Categories NOTHING emits -- measured 2026-07-30, not assumed. They are SPEC'd vocabulary with no
#: producer on either side, which is a different fact from "hub-only" and is recorded separately so
#: the distinction is not lost.
#:
#: `readback_mismatch` WAS the sixth entry and is now GONE FROM THIS LIST, because P2-23 gave it
#: the producer it always should have had: `set_param` compares the read-back against both the
#: requested value AND the value before the write, and a set that moved nothing is a typed failure
#: rather than a success. If it ever reappears here, the check was removed.
#:
#: THE FIVE THAT REMAIN ARE KEPT AS VOCABULARY, ruled on individually (P2-23) rather than dropped
#: as a batch. Each names a real state this system can enter, each has a CURRENT reporting path
#: recorded below, and each is a category some future task will emit rather than invent. The cost
#: of keeping them is one line here; the cost of dropping them is a wire vocabulary that has to
#: grow again, and every addition is a two-sided change.
_DECLARED_BUT_UNEMITTED: dict[str, str] = {
    "vam_not_ready": "KEEP: the hub reports not-connected instead today; the plugin has a "
    "readiness gate that could report it directly",
    "un_serializable_storable": "KEEP: the save path reports this in content, not a category; the "
    "storable it names (CheesyFX.FocusOnMe) is real and live",
    "sandbox_blocked": "KEEP: a plugin refusal surfaces as provider_error today; MVRScript's "
    "sandbox is a distinct cause worth its own name",
    "main_thread_marshal_failed": "KEEP: a marshal failure surfaces as indeterminate today, which "
    "is correct-but-vague -- the queue can distinguish them",
    "unrecoverable_hang": "KEEP: reserved for the stall watchdog, which exists and currently only "
    "logs",
}


def _wire_categories() -> set[str]:
    found: set[str] = set()
    for source in sorted(BEPINEX.glob("*.cs")):
        found |= set(_ERR_CALL.findall(source.read_text(encoding="utf-8", errors="replace")))
    return found


def test_the_plugin_sends_no_category_python_would_DISCARD() -> None:
    # The direction that was actually broken: 43 results lost their category to INTERNAL.
    wire = _wire_categories()
    assert wire, "no Err(...) calls found -- the extractor is broken, not the code"
    known = {c.value for c in D011Category}
    assert wire <= known, f"the plugin sends categories python coerces to INTERNAL: {wire - known}"


def test_python_defines_no_category_the_plugin_never_sends_without_saying_why() -> None:
    # The other direction, which catches a half-finished rename and dead weight. Anything that is
    # legitimately hub-only must be listed WITH a reason, so the exemption cannot grow silently.
    known = {c.value for c in D011Category}
    accounted = set(_HUB_ONLY) | set(_DECLARED_BUT_UNEMITTED) | {"internal", "indeterminate"}
    unexplained = known - _wire_categories() - accounted
    assert not unexplained, (
        f"python defines categories the plugin never sends and _HUB_ONLY does not explain: "
        f"{unexplained}"
    )


def test_the_exemption_list_itself_does_not_rot() -> None:
    # An exemption for a category that no longer exists is exactly the stale-allowlist failure this
    # project keeps hitting. If a name is removed from the enum, its excuse must go too.
    known = {c.value for c in D011Category}
    listed = set(_HUB_ONLY) | set(_DECLARED_BUT_UNEMITTED)
    assert listed <= known, f"the lists name non-existent categories: {listed - known}"
    # And the two lists must not overlap: a category is either produced hub-side or produced by
    # nobody, and claiming both would mean one of the two entries is wrong.
    assert not (set(_HUB_ONLY) & set(_DECLARED_BUT_UNEMITTED))


def test_none_of_the_four_NEW_categories_is_advertised_RETRIABLE() -> None:
    # Each describes something a retry cannot change. Getting this wrong would tell an agent to
    # re-send a malformed request or re-ask for a package that does not exist -- the trap that made
    # `ITEM_MISSING` the wrong home for "the Hub has no such package" (P2-21).
    for category in (
        D011Category.BAD_REQUEST,
        D011Category.NOT_FOUND,
        D011Category.PRECONDITION_FAILED,
        D011Category.NOT_BATCHABLE,
    ):
        assert category not in RETRIABLE


def test_READBACK_MISMATCH_is_not_advertised_RETRIABLE() -> None:
    # P2-23. A retry cannot change it: the param exists, the call was accepted, and VaM declined the
    # value. Advertising it retriable would put an agent in a loop re-sending a write that will keep
    # not taking -- the same trap that made ITEM_MISSING the wrong home for "the Hub has no such
    # package" (P2-21). Pinned here because the category only just acquired a producer, which is
    # when a wrong retriability flag would start actually reaching agents.
    assert D011Category.READBACK_MISMATCH not in RETRIABLE


def test_the_set_param_READ_BACK_still_has_a_producer_in_the_plugin() -> None:
    # The reverse-direction test above would also catch this, by way of the exemption list -- but it
    # would report it as "python defines a category the plugin never sends", which is the symptom
    # rather than the cause. This says the thing out loud: if set_param stops reporting a mismatch,
    # the tool's own "verified by read-back" promise is empty again.
    assert "readback_mismatch" in _wire_categories()
