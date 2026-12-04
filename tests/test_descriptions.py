"""Task 10 step 11 (pre-launch spec 6b): every published tool's first sentence says WHAT TO USE IT
FOR, as an imperative -- "Read ...", "List ...", "Freeze ..." -- never a noun phrase ("The LIVE tool
catalogue", "Commands a plugin publishes", "Several sessions can share ..."). The first sentence is
what a catalogue shows and what an agent skims to pick a tool; the tool-choice baseline's misses
(set_mode's "Change how VaM runs.") were first sentences that named no task.

A new tool must start with a verb on this list, or add its verb here deliberately. This is a SHAPE
check, not a check of meaning: it keeps noun phrases out, and the pinned tests below (plus the
tool-choice check) judge whether a first sentence really says when to use the tool. Too-generic
verbs ("change", "use") are left OFF the list so they cannot open a vague sentence; "When",
"Before", "After" and "If" are allowed, since they say WHEN most literally (review of step 11, I5).
"""

from __future__ import annotations

import re
from typing import cast

import pytest

from vam_mcp.router import hub_tool_definitions
from vam_mcp.vpb_adapter import tool_declarations

#: The opening verbs in use. Lower-cased; "START" (diagnose_scene's "START HERE when ...") and
#: "CALL" (vam_health's "CALL FIRST to ...") say WHEN, which is the point.
VERBS = frozenset(
    {
        "add", "after", "apply", "approve", "before", "build", "call", "capture", "create",
        "describe", "draw", "drive", "find", "fire", "freeze", "get", "if", "install", "link",
        "list", "load", "make", "move", "mute", "open", "place", "press", "prove", "re-mount",
        "read", "remove", "run", "save", "scroll", "search", "see", "set", "snapshot", "start",
        "take", "turn", "watch", "wear", "when",
    }
)  # fmt: skip


def _published() -> dict[str, str]:
    out = {d.name: d.description for d in hub_tool_definitions()}
    out.update({f"vam_adapter_vpb_{d.local_name}": d.description for d in tool_declarations()})
    return out


def _first_word(text: str) -> str:
    # "Place/orbit/frame", "Move/rotate", "Enable/disable": the first of the joined verbs.
    return re.split(r"[\s:,./]", text.strip(), maxsplit=1)[0].lower()


def _two_call() -> frozenset[str]:
    """The generated preview/commit pairs, by WHAT they are, not by a text prefix (review M-6)."""
    from vam_mcp.tools import two_call_records

    names = set(two_call_records())
    return frozenset(names | {n + "_commit" for n in names})


@pytest.mark.parametrize("name", sorted(_published()))
def test_every_first_sentence_opens_with_what_the_tool_is_for(name: str) -> None:
    if name in _two_call():
        return  # a generated two-call pair: its first sentence says what the commit WILL do
    text = _published()[name]
    assert _first_word(text) in VERBS, (name, text[:80])


def _first(name: str) -> str:
    """The first sentence as the catalogue cuts it (scripts/tool_catalogue.py)."""
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "tool_catalogue.py"
    spec = importlib.util.spec_from_file_location("tool_catalogue_desc", path)
    assert spec is not None and spec.loader is not None
    mod = sys.modules.get("tool_catalogue_desc") or importlib.util.module_from_spec(spec)
    if "tool_catalogue_desc" not in sys.modules:
        sys.modules["tool_catalogue_desc"] = mod
        spec.loader.exec_module(mod)
    return str(mod.first_sentence(_published()[name]))


@pytest.mark.parametrize("name", sorted(_published()))
def test_the_catalogue_never_cuts_a_first_sentence_mid_example(name: str) -> None:
    # Review M-5: "Fire a VaM action by name (e.g." -- the catalogue splits at any '.'.
    assert not _first(name).rstrip().endswith(("(e.g.", "e.g.", "i.e.")), _first(name)


@pytest.mark.parametrize(
    ("name", "must"),
    [
        # I1: 'hidden' only hides it from the atom list; 'on' is what stops it rendering.
        ("vam_core_set_atom_state", ("stops it rendering", "STILL renders")),
        # I2: the tool for finding a param's storable before get_param / set_param.
        ("vam_core_describe_atom", ("Find which storable holds a param",)),
        # I3: colours, urls and vectors are set here too (not by ui_set).
        ("vam_core_set_param", ("colour", "vector3")),
        # I4: only for a tool the client's cached list is missing.
        ("vam_invoke", ("missing",)),
        # M4: the zoomed shot is named up front (capture's nearest neighbour is camera).
        ("vam_core_capture", ("zoomed",)),
    ],
)
def test_a_first_sentence_says_the_thing_an_agent_would_otherwise_miss(
    name: str, must: tuple[str, ...]
) -> None:
    text = _published()[name]
    first = text.split(". ", 1)[0] if name != "vam_core_set_atom_state" else text[:220]
    for word in must:
        assert word in first, (name, word, first)


def test_meaning_kept_in_the_rewrites() -> None:
    text = _published()
    assert "anything physics-driven" in text["vam_core_watch"]  # M1: WHEN one read is not enough
    assert "usually far more numerous" in text["vam_core_bindings"]  # M2: not a universal claim
    assert "actions-provider protocol" in text["vam_core_bindings"]


def test_the_tool_choice_misses_name_their_task_first() -> None:
    # The baseline's misses (p02, p03: set_mode; p07: watch's hold): the task, up front.
    text = _published()
    set_mode = text["vam_core_set_mode"].split(". ")[0]
    assert "Freeze" in set_mode and "Play" in set_mode and "Edit" in set_mode
    assert "HELD" in text["vam_core_watch"].split(". ")[0]


def test_set_params_value_says_a_colour_is_accepted() -> None:
    # Review of step 11 (I3): the bridge sets a colour from '#RRGGBB' or 'r,g,b'; the value text
    # named only number / bool / string / vector3, so a colour task drifted to ui_set.
    schema = {d.name: d for d in hub_tool_definitions()}["vam_core_set_param"].input_schema
    text = schema["properties"]["value"]["description"]
    assert "#RRGGBB" in text and "r,g,b" in text


def test_generic_openers_stay_off_the_verb_list() -> None:
    # Review of step 11 (I5): "Change how VaM runs." passed a list that held "change". No tool opens
    # with it today, so only this pins that it cannot come back (sweep descriptions found it).
    assert not {"change", "use", "do", "handle", "manage"} & VERBS


def test_the_final_check_misses_route_a_single_read_to_the_tool_that_does_the_job() -> None:
    # Step 13's first final run (26/30): p06 and p24 read the value with get_param before acting,
    # and p07 answered from belief that a moved controller cannot be pulled back. Each is a
    # SINGLE read standing in for the job, so the read tools say where the job is.
    text = _published()
    get_param = text["vam_core_get_param"]
    assert "vam_core_set_param" in get_param and "reads it back" in get_param
    assert "vam_core_watch" in get_param
    get_transform = text["vam_core_get_transform"]
    assert "vam_core_watch" in get_transform and "hold" in get_transform


def test_the_instructions_name_watchs_hold_mode() -> None:
    # The instructions are loaded at session start, before any tool search: an agent that never
    # searches (p07) still learns a write can be checked to the drawn frame.
    from vam_mcp.router import HubRouter
    from vam_mcp.server import build_instructions

    # The router feeds only the two-call and audio lines, not the text under test.
    text = build_instructions(cast("HubRouter", None))
    assert re.search(r"vam_core_watch \([^)]*\bhold\b", text)
