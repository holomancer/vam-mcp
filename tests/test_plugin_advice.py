# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-037 item 3: plugin conflict and supersession ADVICE (never a refusal; D-053, owner ruling).

The tables and rules are the prototype's (vamctl.py `_conflict_findings`, `_plugin_capability`),
ported as advice, with Deeper's scope corrected from the later deep read."""

from __future__ import annotations

from vam_mcp import plugin_advice as pa

EMBODY = "Acid Bubbles.Embody.60:/Custom/Scripts/AcidBubbles/Embody/Embody.cslist"
PASSENGER = "Acid Bubbles.Passenger.5:/Custom/Scripts/AcidBubbles/Passenger/Passenger.cslist"
GAZE = "MacGruber.Life.13:/Custom/Scripts/MacGruber/Life/Gaze.cs"
GLANCE = "AcidBubbles.Glance.8:/Custom/Scripts/AcidBubbles/Glance/Glance.cslist"
EASYGAZE = "Hunting-Succubus.EasyGaze.4:/Custom/Scripts/EasyGaze.cs"
DEEPER = "Boris47.DeeperPlugin.12:/Custom/Scripts/Boris47/DeeperPlugin.rls.cs"
BODYLANGUAGE = "CheesyFX.BodyLanguage.80:/Custom/Scripts/CheesyFX/BodyLanguage/BodyLanguage.cslist"
TITTY = "everlaster.TittyMagic.5:/Custom/Scripts/everlaster/TittyMagic/TittyMagic.cslist"
NATURALIS = "everlaster.Naturalis.2:/Custom/Scripts/everlaster/Naturalis/Naturalis.cslist"
ALTFUTA = "Stopper.AlternativeFuta.7:/Custom/Scripts/Stopper/AlternativeFuta/AlternativeFuta.cs"


def _row(uid: str, url: str) -> dict[str, str]:
    return {"uid": uid, "url": url}


def _kinds(found: list[dict[str, str]]) -> list[str]:
    return [f["kind"] for f in found]


# --- capability identity (P-07) ---------------------------------------------------------------


def test_capability_strips_extensions_rls_and_ee() -> None:
    assert pa.capability(DEEPER) == "deeperplugin"
    assert pa.capability(EMBODY) == "embody"
    # A fork suffix comes off only toward a KNOWN capability (review M1).
    assert pa.capability("X.Y.1:/Custom/Scripts/EmbodyEE.cslist") == "embody"
    assert pa.capability("X.Y.1:/Custom/Scripts/CameraExtra.cs") == "cameraextra"
    assert pa.capability("X.Y.1:/Custom/Scripts/HandsFree.cs") == "handsfree"


def test_two_unrelated_plugins_with_the_same_entry_name_are_not_duplicates() -> None:
    # review M1: many plugins ship ADD_ME.cslist; an unknown name needs the same package too.
    one = "Creator.One.1:/Custom/Scripts/Creator/One/ADD_ME.cslist"
    two = "Other.Two.3:/Custom/Scripts/Other/Two/ADD_ME.cslist"
    assert pa.findings(one, "atom", "Person", {"Person": [_row("plugin#0", two)]}) == []
    again = "Creator.One.2:/Custom/Scripts/Creator/One/ADD_ME.cslist"
    found = pa.findings(one, "atom", "Person", {"Person": [_row("plugin#0", again)]})
    assert [f["kind"] for f in found] == ["duplicate"]


def test_capability_keeps_trailing_digits_and_a_short_ee_base() -> None:
    assert pa.capability("X.Y.1:/Custom/Scripts/HeelAdjust2.cs") == "heeladjust2"
    # "Knee" minus "ee" leaves 2 chars: too short to be a fork suffix.
    assert pa.capability("X.Y.1:/Custom/Scripts/Knee.cs") == "knee"


def test_a_known_capability_ending_in_ee_is_not_stripped() -> None:
    # Glance is not "Glanc" + "e"; and a real table name never loses its tail.
    assert pa.capability(GLANCE) == "glance"


# --- same host ----------------------------------------------------------------------------------


def test_the_same_plugin_twice_on_one_atom_is_a_duplicate() -> None:
    found = pa.findings(EMBODY, "atom", "Person", {"Person": [_row("plugin#0", EMBODY)]})
    assert _kinds(found) == ["duplicate"]
    assert found[0]["uid"] == "plugin#0"
    assert found[0]["host"] == "Person"


def test_two_embody_on_two_persons_is_not_a_finding() -> None:
    # One Embody per Person is normal (P-08); only the candidate's host and the scene/session are
    # read, so another Person's Embody never appears here at all.
    found = pa.findings(EMBODY, "atom", "Person", {"Person": [], "session": [], "scene": []})
    assert found == []


def test_embody_supersedes_passenger_and_names_the_uid_to_remove() -> None:
    found = pa.findings(EMBODY, "atom", "Person", {"Person": [_row("plugin#3", PASSENGER)]})
    assert "supersedes" in _kinds(found)
    hit = next(f for f in found if f["kind"] == "supersedes")
    assert hit["uid"] == "plugin#3"
    assert "vam_core_remove_plugin" in hit["message"]


def test_a_superseded_candidate_says_so() -> None:
    found = pa.findings(PASSENGER, "atom", "Person", {"Person": [_row("plugin#0", EMBODY)]})
    assert "supersededBy" in _kinds(found)


def test_naturalis_supersedes_tittymagic() -> None:
    found = pa.findings(NATURALIS, "atom", "Person", {"Person": [_row("plugin#0", TITTY)]})
    assert "supersedes" in _kinds(found)


def test_a_role_clash_add_proceeds_with_the_finding() -> None:
    # Two gaze-HEAD drivers fight every frame. Advice: the add already happened (P-10).
    found = pa.findings(EASYGAZE, "atom", "Person", {"Person": [_row("plugin#0", GAZE)]})
    assert _kinds(found) == ["roleClash"]
    assert "gaze-head" in found[0]["message"]


def test_gaze_head_plus_glance_eyes_is_fine() -> None:
    found = pa.findings(GLANCE, "atom", "Person", {"Person": [_row("plugin#0", GAZE)]})
    assert "roleClash" not in _kinds(found)


def test_bodylanguage_and_deeper_coexist_naming_the_setting() -> None:
    # Deeper runs at SESSION (or scene) scope; BodyLanguage on the Person (review I6).
    found = pa.findings(
        BODYLANGUAGE,
        "atom",
        "Person",
        {"Person": [], "session": [_row("plugin#14", DEEPER)], "scene": []},
    )
    assert "coexist" in _kinds(found)
    assert "roleClash" not in _kinds(found)
    hit = next(f for f in found if f["kind"] == "coexist")
    assert "bulge" in hit["message"].lower()


def test_gaze_head_with_possession_is_advisory() -> None:
    found = pa.findings(GAZE, "atom", "Person", {"Person": [_row("plugin#0", EMBODY)]})
    assert _kinds(found) == ["advisory"]


# --- across scopes (P-08) -------------------------------------------------------------------


def test_deeper_at_session_and_scene_is_a_duplicate() -> None:
    found = pa.findings(
        DEEPER, "scene", "scene", {"scene": [], "session": [_row("plugin#14", DEEPER)]}
    )
    assert _kinds(found) == ["duplicate"]
    assert found[0]["host"] == "session"


def test_an_atom_plugin_also_running_at_session_scope_is_a_duplicate() -> None:
    found = pa.findings(
        EMBODY, "atom", "Person", {"Person": [], "session": [_row("plugin#2", EMBODY)]}
    )
    assert _kinds(found) == ["duplicate"]


# --- fork and scope ----------------------------------------------------------------------------


def test_stopper_altfuta_points_at_the_maintained_fork() -> None:
    found = pa.findings(ALTFUTA, "atom", "Person", {"Person": []})
    assert _kinds(found) == ["fork"]
    assert "RunRudolf.AlternativeFuta" in found[0]["message"]


def test_the_fork_itself_gets_no_fork_finding() -> None:
    fork = ALTFUTA.replace("Stopper.AlternativeFuta.7", "RunRudolf.AlternativeFuta.11")
    assert pa.findings(fork, "atom", "Person", {"Person": []}) == []


def test_deeper_scope_is_scene_or_session() -> None:
    # reference/plugins/deeper.md section 2 (the later deep read) overrides plugins.md's "atom".
    found = pa.findings(DEEPER, "atom", "Person", {"Person": []})
    assert _kinds(found) == ["scope"]
    assert pa.findings(DEEPER, "session", "session", {"session": []}) == []


def test_an_unknown_plugin_gets_no_finding() -> None:
    url = "Some.Body.1:/Custom/Scripts/Whatever.cs"
    assert pa.findings(url, "atom", "Person", {"Person": [_row("plugin#0", url + "x")]}) == []


# --- the check's own status (P-11) ------------------------------------------------------------


def test_an_unreadable_list_says_skipped() -> None:
    assert pa.check_status({"Person": None}, {"Person": "timeout"}).startswith("skipped")


def test_a_partly_read_set_says_which_list_is_missing() -> None:
    status = pa.check_status(
        {"Person": [], "session": None, "scene": []}, {"session": "no session host"}
    )
    assert status.startswith("partial")
    assert "session" in status and "no session host" in status


def test_global_roles_across_scene_and_session_clash() -> None:
    postmagic = "MacGruber.PostMagic.5:/Custom/Scripts/MacGruber/MacGruber_PostMagic.cs"
    other = "Someone.PostFX.1:/Custom/Scripts/PostProcessing.cs"
    found = pa.findings(postmagic, "scene", "scene", {"scene": [], "session": [_row("p#1", other)]})
    assert [f["kind"] for f in found] == ["roleClash"]


def test_an_atom_role_on_another_atom_scope_list_is_not_read_as_the_same_host() -> None:
    # Two gaze-head drivers on two DIFFERENT Persons is fine; only the session/scene are global.
    gaze = "MacGruber.Life.13:/Custom/Scripts/MacGruber/Life/Gaze.cs"
    found = pa.findings(EASYGAZE, "atom", "Person", {"Person": [], "Person#2": [_row("p", gaze)]})
    assert found == []


def test_no_list_at_all_is_skipped_not_done() -> None:
    assert pa.check_status({}, {}).startswith("skipped")


def test_the_coreControl_atom_is_read_as_the_scene() -> None:
    assert pa.hosts_to_read({"scope": "atom", "atom": "CoreControl"}) == [
        ("scene", {"scope": "scene"}),
        ("session", {"scope": "session"}),
    ]


def test_all_lists_read_is_done() -> None:
    assert pa.check_status({"Person": [], "session": [], "scene": []}, {}) == "done"


def test_hosts_to_read_dedupes_the_candidates_own_scope() -> None:
    assert pa.hosts_to_read({"scope": "atom", "atom": "Person"}) == [
        ("Person", {"scope": "atom", "atom": "Person"}),
        ("session", {"scope": "session"}),
        ("scene", {"scope": "scene"}),
    ]
    assert pa.hosts_to_read({"scope": "session"}) == [
        ("session", {"scope": "session"}),
        ("scene", {"scope": "scene"}),
    ]


# --- re-review N1: an atom-only plugin on the scene's atom is not the Person's twin ----------

TIMELINE = (
    "AcidBubbles.Timeline.291:/Custom/Scripts/AcidBubbles/Timeline/VamTimeline.AtomAnimation.cslist"
)


def test_a_person_timeline_beside_a_scene_timeline_is_fine() -> None:
    # A scene Timeline and a per-Person Timeline each animate their own targets.
    found = pa.findings(
        TIMELINE, "atom", "Person", {"Person": [], "session": [], "scene": [_row("p#0", TIMELINE)]}
    )
    assert found == []


def test_easygaze_with_a_scene_timeline_is_not_advisory() -> None:
    found = pa.findings(
        EASYGAZE, "atom", "Person", {"Person": [], "scene": [_row("p#0", TIMELINE)]}
    )
    assert found == []


def test_the_same_timeline_twice_on_one_person_is_still_a_duplicate() -> None:
    found = pa.findings(TIMELINE, "atom", "Person", {"Person": [_row("p#0", TIMELINE)]})
    assert [f["kind"] for f in found] == ["duplicate"]
