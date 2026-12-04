# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`batch_read` must not answer "unknown tool" about a tool that exists.

REPORTED FROM USE (2026-08-07, G-003). A caller batching reads was told `unknown tool`, spent three
calls trying naming variants, and the name was never the problem -- the tool was real and simply not
batchable. In the same position `vam_core_get_transform` gives an excellent error naming the actual
reason, which is what made the contrast obvious.

SAME PRINCIPLE AS THE `link_cause` FIX: a MISLEADING error is worse than a vague one. "Unknown tool"
does not merely fail to help, it asserts something false and sends the reader to check their
spelling. The two ways to arrive here are both names that exist somewhere:

  * the WIRE name (`list_body_parts`) rather than the MCP name (`vam_core_list_body_parts`) -- and
    every driver script in this repo uses wire names, so this is the likely first attempt;
  * a real tool that is not a CORE read at all (`vam_health`, a provider's tool), which cannot ride
    the VaM frame this batch occupies.

The rule these pin: an error about a name must either PROVE the name is wrong or say what is
actually true, and it must always leave the caller with a usable next name.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from vam_mcp.core_tools import CoreToolError, batch_read_rejection


def test_the_WIRE_name_is_recognised_and_the_MCP_name_is_offered() -> None:
    # The exact first attempt a reader of this repo's drivers would make.
    message = batch_read_rejection("list_body_parts")

    assert "unknown" not in message.lower(), message
    assert "vam_core_list_body_parts" in message


def test_a_REAL_but_non_core_tool_is_not_called_unknown() -> None:
    message = batch_read_rejection("vam_health")

    assert "unknown" not in message.lower(), message
    # It must say what IS true -- that this lane carries core VaM reads -- rather than deny the
    # tool's existence.
    assert "core" in message.lower()


def test_every_rejection_NAMES_the_tools_that_CAN_be_batched() -> None:
    # What actually cost three calls: being told what was wrong and never what would work. The
    # batchable set is small and bounded, so there is no excuse for withholding it.
    for name in ("list_body_parts", "vam_health", "totally_made_up"):
        message = batch_read_rejection(name)
        assert "vam_core_list_body_parts" in message, f"{name}: {message}"
        assert "vam_core_find_morphs" in message, f"{name}: {message}"


def test_the_offered_list_EXCLUDES_what_the_gate_would_refuse() -> None:
    """The list is only worth printing if it is true.

    A mutation that widened the derivation (dropping the READ-class filter) survived, because every
    assertion only checked that two known-good names were PRESENT. Presence is the easy half: what
    makes the list trustworthy is that a SLOW read -- writes=False, but answers over frames -- never
    appears in it, because a caller who tries one gets refused by the very gate that offered it.
    """
    from vam_mcp.core_tools import batchable_core_reads

    offered = batchable_core_reads()

    assert "vam_core_screenshot" not in offered  # SLOW: answers over frames
    assert "vam_core_checkpoint" not in offered  # SLOW
    assert "vam_core_get_transform" not in offered  # shares a wire op with an async write
    assert "vam_core_set_param" not in offered  # a write
    assert "vam_core_list_body_parts" in offered  # ...and the real ones survive the filter

    # Every offered name must itself pass the gate. Anything else is a list that lies.
    for name in offered:
        assert batch_read_rejection(name) == "", name


def test_a_GENUINELY_unknown_name_is_still_called_unknown() -> None:
    # The fix must not overcorrect into never saying "unknown". A name that matches nothing IS
    # unknown, and softening that would be the same sin in the other direction.
    message = batch_read_rejection("totally_made_up")

    assert "unknown" in message.lower()


def test_a_PUBLISHED_tool_with_a_bespoke_dispatch_path_is_not_called_unknown() -> None:
    """The likeliest thing the reporter actually hit, and it is worse than a wording problem.

    FIVE published core tools had no CoreToolSpec, so the table lookup missed them and a real tool
    was denied by name. P4-25 fixed the MESSAGE; P4-26 then fixed the two that were genuinely
    batchable -- `vam_core_list_atoms` and `vam_core_describe_atom` now have specs and are offered,
    which is why this test no longer names them. Three remain bespoke (`camera`, `add_light_rig`,
    `batch_read` itself), and the property they need is unchanged: a published tool is never called
    unknown.
    """
    message = batch_read_rejection("vam_core_camera")

    assert "unknown" not in message.lower(), message
    assert "real tool" in message


def test_the_two_tools_P4_26_ADMITTED_are_no_longer_rejected_at_all() -> None:
    # The other side of the same change: the message improved for these two, and then the reason
    # for the message went away. Pinning it here so "it says something nice about them" can never
    # be mistaken for "they work".
    assert batch_read_rejection("vam_core_list_atoms") == ""
    assert batch_read_rejection("vam_core_describe_atom") == ""


def test_the_bespoke_set_is_DERIVED_so_a_sixth_one_cannot_regress() -> None:
    # A hand-kept list would let the next bespoke tool quietly go back to "unknown". Compared
    # against the published surface, which is the thing that would change.
    from vam_mcp.core_tools import CORE_TOOLS, core_tool_definitions

    published = {d.name for d in core_tool_definitions()}
    for name in published - set(CORE_TOOLS):
        assert "unknown" not in batch_read_rejection(name).lower(), name


def test_an_absent_name_in_OUR_OWN_namespace_is_unknown_not_someone_elses_tool() -> None:
    # Caught by an existing test when the first version of this fix got it backwards. `vam_core_*`
    # is this table's whole namespace, so a name missing from it cannot belong to another provider
    # -- calling it "not a core read" would swap one false claim for another.
    message = batch_read_rejection("vam_core_nope")

    assert "unknown" in message.lower()


def test_the_get_transform_refusal_still_names_its_REASON_and_now_points_somewhere() -> None:
    # This one was already good and must stay good -- the reporter singled it out. It now also
    # names the tool that is the right instrument for contact work anyway, which is where the
    # constraint was pushing them regardless.
    message = batch_read_rejection("vam_core_get_transform")

    assert "set_transform" in message
    # ASSERTED ON THE POINTER'S OWN WORDS, not on the tool name: every rejection ends with the
    # batchable list, which contains 'vam_core_list_body_parts' regardless. Checking the name alone
    # was a test that could not fail -- a mutation deleting the entire pointer left it green.
    assert "right instrument" in message
    assert "joint centre" in message


async def test_the_DISPATCHER_raises_these_messages_not_just_the_helper() -> None:
    """THE WIRING. A helper nothing calls would leave the reported error exactly as it was -- and
    an untested composition point is the bug this repo keeps rediscovering."""
    from vam_mcp.core_tools import CoreDispatcher
    from vam_mcp.op_queue import SerialOpQueue
    from vam_mcp.policy import PolicyEngine

    queue = SerialOpQueue()
    queue.start()
    # A transport that would EXPLODE if reached. Validation must refuse before dispatch, and a
    # cooperative mock could hide it doing otherwise.
    dispatcher = CoreDispatcher(
        transport=cast("Any", object()), queue=queue, policy=PolicyEngine(), now=lambda: 0.0
    )
    try:
        with pytest.raises(CoreToolError) as caught:
            # Validation refuses before anything reaches the (absent) transport.
            await dispatcher.dispatch_batch_read("p", "c", [{"tool": "list_body_parts"}])

        assert "vam_core_list_body_parts" in str(caught.value)
        assert "unknown" not in str(caught.value).lower()
    finally:
        await queue.aclose()
