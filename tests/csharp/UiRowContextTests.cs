// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-026 (Possession Manager session, 2026-11-14, hit twice): an UNLABELLED dropdown whose value is
// EMPTY could be neither set nor opened. G-021 lets an unlabelled dropdown stand in its current
// value for the missing label, but "" == "" proves nothing, so it was refused -- and PM's editor
// rows are exactly that: a "Tracker 3" label button, then the atom and controller dropdowns, both
// unlabelled and both empty until chosen.
//
// The fix: an unlabelled widget is identified by its ROW -- the nearest preceding labelled sibling
// under the same parent, plus its position among the unlabelled widgets after it ("Tracker 3 #2").
// `ui tree` reports it; `ui set` / `ui click open` re-check it. A recycled row carries a different
// label, so the re-check catches it even when every value is empty.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiRowContextTests
    {
        static JSONNode Ui(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>Hang `c` on a new GameObject under `parent` (as Instantiate(prefab, host) does).</summary>
        static T Under<T>(Transform parent, T c) where T : Component
        {
            var go = new GameObject();
            go.Stub_AddComponent(c);
            c.Stub_BindGameObject(go);
            if (parent != null) parent.Stub_AddChild(go.transform);
            Resources.Stub_Objects.Add(c);
            return c;
        }

        static Transform Host()
        {
            var go = new GameObject();
            return go.transform;
        }

        static UIDynamicButton LabelButton(Transform row, string text)
        {
            return Under(row, new UIDynamicButton { label = text });
        }

        static UIDynamicPopup EmptyPopup(Transform row, params string[] choices)
        {
            var p = Under(row, new UIDynamicPopup { label = "" });
            p.popup = new UIPopup { popupValues = choices };
            p.popup.currentValue = "";
            return p;
        }

        /// <summary>PM's device row: "Tracker 3", the atom dropdown, the controller dropdown.</summary>
        static void TrackerRow(out UIDynamicButton label, out UIDynamicPopup atom,
                               out UIDynamicPopup ctrl)
        {
            Transform row = Host();
            label = LabelButton(row, "Tracker 3");
            atom = EmptyPopup(row, "", "Mia", "Guy");
            ctrl = EmptyPopup(row, "", "hipControl", "pelvisControl");
        }

        static JSONNode RowOf(JSONNode tree, string r)
        {
            foreach (JSONNode n in tree["content"]["widgets"].AsArray)
                if (n["ref"].Value == r) return n;
            return null;
        }

        [Fact]
        public void TheTreeNamesAnUnlabelledWidgetByItsRowLabelAndPosition()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);

                JSONNode tree = Ui(w, Args.Of("mode", "tree"));

                Assert.Equal("Tracker 3 #1", RowOf(tree, w.Bridge.T_RefOf(atom))["row"].Value);
                Assert.Equal("Tracker 3 #2", RowOf(tree, w.Bridge.T_RefOf(ctrl))["row"].Value);
                // A labelled widget is found by its label; it has no row.
                Assert.False(((JSONClass)RowOf(tree, w.Bridge.T_RefOf(label))).HasKey("row"));
            }
        }

        [Fact]
        public void AnAudioRowDropdownRefusalSaysWhyOnlyTheAudioToolMayChangeIt()
        {
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Volume");
                UIDynamicPopup p = EmptyPopup(row, "", "Low", "High");

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(p),
                    "label", "", "row", "Volume #1", "value", "High", "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Contains("vam_core_audio_output (mode 'ui'), so the user's client can "
                    + "gate it.", reply["error"].Value);
            }
        }

        [Fact]
        public void AnEmptyUnlabelledDropdownIsSetByItsRow()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(ctrl),
                    "label", "", "row", "Tracker 3 #2", "value", "pelvisControl"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("pelvisControl", ctrl.popup.currentValue);
                Assert.Equal("", atom.popup.currentValue);   // the neighbour is untouched
            }
        }

        [Fact]
        public void TheWrongPositionInTheRightRowIsRefusedAndNothingChanges()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(ctrl),
                    "label", "", "row", "Tracker 3 #1", "value", "pelvisControl"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal("", ctrl.popup.currentValue);
            }
        }

        [Fact]
        public void ARecycledRowIsCaughtEvenThoughEveryValueIsEmpty()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);
                string r = w.Bridge.T_RefOf(ctrl);
                label.label = "Tracker 4";   // the pooled row now shows another device

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "",
                    "row", "Tracker 3 #2", "value", "pelvisControl"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal("", ctrl.popup.currentValue);
            }
        }

        [Fact]
        public void AnEmptyUnlabelledDropdownCanBeOpenedByItsRow()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);
                atom.popup.topButton = new UnityEngine.UI.Button();
                atom.popup.topButton.interactable = true;
                // As UiPopupOpenTests stages it: the list panel exists and starts hidden.
                atom.popup.popupPanel = new Transform();
                atom.popup.popupPanel.gameObject.SetActive(false);
                atom.popup.popupPanel.gameObject.Stub_ActiveInHierarchy = false;

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", w.Bridge.T_RefOf(atom),
                    "label", "", "row", "Tracker 3 #1", "open", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(atom.popup.visible);
                Assert.Equal("", atom.popup.currentValue);   // opening chooses nothing
            }
        }

        [Fact]
        public void WithNoLabelledSiblingBeforeItThereIsNoRowAndAnEmptyDropdownStaysRefused()
        {
            using (var w = new VamWorld())
            {
                Transform row = Host();
                var lone = EmptyPopup(row, "", "A");
                string r = w.Bridge.T_RefOf(lone);

                JSONNode tree = Ui(w, Args.Of("mode", "tree"));
                Assert.False(((JSONClass)RowOf(tree, r)).HasKey("row"));

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "",
                    "row", "anything #1", "value", "A"));
                Assert.False(reply["ok"].AsBool);
                Assert.Equal("", lone.popup.currentValue);
            }
        }

        [Fact]
        public void ACurrentValueGivenWithTheRowIsReCheckedToo()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(atom),
                    "label", "", "row", "Tracker 3 #1", "current", "Mia", "value", "Guy"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal("", atom.popup.currentValue);
            }
        }

        [Fact]
        public void AnEmptyCurrentWithoutARowIsStillRefused()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(atom),
                    "label", "", "current", "", "value", "Mia"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("", atom.popup.currentValue);
            }
        }

        // ---------------------------------------------------------------- review of 4daec0d

        static JSONNode SetByRow(VamWorld w, Component c, string row, string value, params string[] extra)
        {
            var a = Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(c), "label", "", "row", row,
                            "value", value);
            for (int i = 0; i + 1 < extra.Length; i += 2) a[extra[i]] = extra[i + 1];
            return Ui(w, a);
        }

        [Fact]
        public void I1_TheAudioBlockReadsTheRowTheOnlyNameTheControlHas()
        {
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Volume");
                var p = EmptyPopup(row, "", "Low", "High");

                JSONNode reply = SetByRow(w, p, "Volume #1", "High", "blockAudioOutput", "true");

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal("", p.popup.currentValue);
            }
        }

        [Fact]
        public void I2_ANonEmptyDropdownStillNeedsItsCurrentValueAlongsideTheRow()
        {
            // Row + value is strictly stronger than row alone: a pooled popup rebound in place under
            // an unchanged anchor keeps its row but not its value.
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Your body");
                var p = EmptyPopup(row, "", "Mia", "Guy");
                p.popup.currentValue = "Mia";

                JSONNode refused = SetByRow(w, p, "Your body #1", "Guy");
                Assert.False(refused["ok"].AsBool);
                Assert.Contains("current", refused["error"].Value);
                Assert.Equal("Mia", p.popup.currentValue);

                JSONNode ok = SetByRow(w, p, "Your body #1", "Guy", "current", "Mia");
                Assert.True(ok["ok"].AsBool, ok.ToString(""));
                Assert.Equal("Guy", p.popup.currentValue);
            }
        }

        [Fact]
        public void M2_SpacersAndInactiveSiblingsDoNotShiftThePosition()
        {
            // #N must count only what the tree LISTS: a base-UIDynamic spacer (CreateSpacer) and an
            // inactive widget are not listed, so they must not move the number.
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Tracker 3");
                Under(row, new UIDynamic());                          // a spacer
                var hidden = EmptyPopup(row, "", "A");
                hidden.gameObject.Stub_ActiveInHierarchy = false;     // inactive
                var p = EmptyPopup(row, "", "A");

                JSONNode tree = Ui(w, Args.Of("mode", "tree"));

                Assert.Equal("Tracker 3 #1", RowOf(tree, w.Bridge.T_RefOf(p))["row"].Value);
            }
        }

        [Fact]
        public void M3_ATextFieldIsNeverTheAnchorItsTextIsContentNotALabel()
        {
            // A live status line would change the row every frame and leave every dropdown below it
            // permanently stale.
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Mode");
                Under(row, new UIDynamicTextField { text = "Status: 60 fps" });
                var p = EmptyPopup(row, "", "A");

                JSONNode tree = Ui(w, Args.Of("mode", "tree"));

                Assert.Equal("Mode #1", RowOf(tree, w.Bridge.T_RefOf(p))["row"].Value);
            }
        }

        [Fact]
        public void M5_OnlyDropdownsAreGivenARowSinceOnlyThemCanUseIt()
        {
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Tracker 3");
                var toggle = Under(row, new UIDynamicToggle { label = "" });

                JSONNode tree = Ui(w, Args.Of("mode", "tree"));

                Assert.False(((JSONClass)RowOf(tree, w.Bridge.T_RefOf(toggle))).HasKey("row"));
            }
        }

        [Fact]
        public void M6_AStaleRefWithARowSaysStale()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);
                string r = w.Bridge.T_RefOf(ctrl);
                ctrl.gameObject.Stub_ActiveInHierarchy = false;   // the panel was rebuilt

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "",
                    "row", "Tracker 3 #2", "value", "pelvisControl"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
            }
        }

        [Fact]
        public void ARowCannotStandInForTheLabelOfALabelledDropdown()
        {
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Tracker 3");
                var p = Under(row, new UIDynamicPopup { label = "Mode" });
                p.popup = new UIPopup { popupValues = new[] { "", "A" } };
                p.popup.currentValue = "";

                JSONNode reply = SetByRow(w, p, "Tracker 3 #1", "A");

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("", p.popup.currentValue);
            }
        }

        [Fact]
        public void TheDestructiveCheckStillReadsTheChoiceAfterARowReCheck()
        {
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Profile");
                var p = EmptyPopup(row, "", "Keep", "Delete all");

                JSONNode reply = SetByRow(w, p, "Profile #1", "Delete all");
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal("", p.popup.currentValue);
            }
        }

        [Fact]
        public void AGreyedOutDropdownIsStillRefusedAfterARowReCheck()
        {
            using (var w = new VamWorld())
            {
                UIDynamicButton label; UIDynamicPopup atom, ctrl;
                TrackerRow(out label, out atom, out ctrl);
                ctrl.popup.topButton = new UnityEngine.UI.Button();
                ctrl.popup.topButton.interactable = false;

                JSONNode reply = SetByRow(w, ctrl, "Tracker 3 #2", "pelvisControl");

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("", ctrl.popup.currentValue);
            }
        }

        [Fact]
        public void ADropdownInADestructiveRowNeedsConfirmWhateverItsChoice()
        {
            // The row is the control's only name: "Delete profile #1" is as destructive as a
            // dropdown LABELLED "Delete profile", even when the choice itself names nothing.
            using (var w = new VamWorld())
            {
                Transform row = Host();
                LabelButton(row, "Delete profile");
                var p = EmptyPopup(row, "", "Slot A", "Slot B");

                JSONNode refused = SetByRow(w, p, "Delete profile #1", "Slot A");
                Assert.Equal("confirm_required", refused["category"].Value);
                Assert.Equal("", p.popup.currentValue);

                JSONNode ok = SetByRow(w, p, "Delete profile #1", "Slot A", "confirm", "true");
                Assert.True(ok["ok"].AsBool, ok.ToString(""));
            }
        }
    }
}
