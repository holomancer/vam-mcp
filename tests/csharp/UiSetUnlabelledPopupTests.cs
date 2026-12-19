// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `ui set` on a DROPDOWN with no label. Like `ui click`, it accepts one identified by its current
// value, given in `current` (`value` is the NEW choice), or by its row (UiRowContextTests).
//
// The destructive and audio guards have no label to read, so they read the CHOICE and the row
// instead: choosing "Delete all" from an unlabelled dropdown needs confirm, and with
// `blockAudioOutput` (which the hub sends with every vam_core_ui_set) a dropdown whose choices,
// current value or row name output state is refused. Output state changes only through
// vam_core_audio_output. The row's own tests are in UiRowContextTests.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiSetUnlabelledPopupTests
    {
        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        static UIDynamicPopup StagePopup(string value, params string[] choices)
        {
            var p = new UIDynamicPopup { label = "" };
            p.popup = new UIPopup { popupValues = choices };
            p.popup.currentValue = value;
            p.gameObject.Stub_ActiveInHierarchy = true;
            Resources.Stub_Objects.Add(p);
            return p;
        }

        static JSONClass Set(string r, string current, string value, params string[] extra)
        {
            var a = Args.Of("mode", "set", "ref", r, "label", "", "current", current, "value", value);
            for (int i = 0; i + 1 < extra.Length; i += 2) a[extra[i]] = extra[i + 1];
            return a;
        }

        [Fact]
        public void AnUnlabelledDropdownIsSetWhenItsCurrentValueMatches()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("Embody_without_Left_Hand", "Embody_Full", "Embody_without_Left_Hand");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Embody_without_Left_Hand", "Embody_Full"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Embody_Full", p.popup.currentValue);
                Assert.Equal("Embody_Full", reply["content"]["value"].Value);
            }
        }

        static int Scans()
        {
            int n = 0;
            foreach (var kv in Resources.Stub_FindCallCounts) n += kv.Value;
            return n;
        }

        [Fact]
        public void TheRecheckPathScansTheUIOnceNotTwice()
        {
            // Resolving a ref is a full widget scan, so the value re-check and guard 1 share one: an
            // unlabelled set costs the same scans as a labelled one.
            using (var w = new VamWorld())
            {
                var labelled = new UIDynamicPopup { label = "Mode" };
                labelled.popup = new UIPopup { popupValues = new[] { "A", "B" }, currentValue = "A" };
                labelled.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(labelled);
                var p = StagePopup("A", "A", "B");
                string rl = w.Bridge.T_RefOf(labelled), ru = w.Bridge.T_RefOf(p);

                Resources.Stub_FindCallCounts.Clear();
                Assert.True(Act(w, Args.Of("mode", "set", "ref", rl, "label", "Mode",
                                           "value", "B"))["ok"].AsBool);
                int labelledScans = Scans();
                Resources.Stub_FindCallCounts.Clear();
                Assert.True(Act(w, Set(ru, "A", "B"))["ok"].AsBool);
                int unlabelledScans = Scans();

                Assert.True(labelledScans > 0);
                Assert.Equal(labelledScans, unlabelledScans);
            }
        }

        [Fact]
        public void AStaleCurrentValueIsRefusedAndNothingChanges()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("Embody_without_Left_Hand", "Embody_Full", "Embody_without_Left_Hand");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Embody_Full", "Embody_Full"));

                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal("Embody_without_Left_Hand", p.popup.currentValue);
                Assert.DoesNotContain("opened", reply["error"].Value);   // a set, not an open
            }
        }

        [Fact]
        public void WithoutCurrentAnUnlabelledDropdownIsRefused()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("A", "A", "B");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r, "label", "", "value", "B"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Equal("A", p.popup.currentValue);
            }
        }

        [Fact]
        public void AnUnlabelledNonDropdownIsRefusedEvenWithCurrent()
        {
            using (var w = new VamWorld())
            {
                var t = new UIDynamicToggle { label = "" };
                t.toggle = new UnityEngine.UI.Toggle();
                t.toggle.isOn = false;
                Resources.Stub_Objects.Add(t);
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Set(r, "false", "true"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.False(t.toggle.isOn);
            }
        }

        [Fact]
        public void ADestructiveLookingChoiceNeedsConfirm()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("Keep", "Keep", "Delete all");
                string r = w.Bridge.T_RefOf(p);

                JSONNode refused = Act(w, Set(r, "Keep", "Delete all"));
                Assert.Equal("confirm_required", refused["category"].Value);
                Assert.Equal("Keep", p.popup.currentValue);

                JSONNode confirmed = Act(w, Set(r, "Keep", "Delete all", "confirm", "true"));
                Assert.True(confirmed["ok"].AsBool, confirmed.ToString(""));
                Assert.Equal("Delete all", p.popup.currentValue);
            }
        }

        [Fact]
        public void AChoiceWhoseDISPLAYEDTextLooksDestructiveNeedsConfirm()
        {
            // The raw value can be an id while the list shows words: the guard reads both.
            using (var w = new VamWorld())
            {
                var p = StagePopup("k", "k", "x");
                p.popup.displayPopupValues = new[] { "Keep", "Erase everything" };
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "k", "x"));

                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal("k", p.popup.currentValue);
                // The refusal names the choice the way the list shows it.
                Assert.Contains("x (\"Erase everything\")", reply["error"].Value);
            }
        }

        // A LABELLED "Volume" dropdown is refused whichever way it moves. Unlabelled, the choices are
        // what say what the control IS, so the audio guard reads all of them (and the current value):
        // moving "Muted" -> "Normal" UN-mutes, though "Normal" names nothing.
        [Theory]
        [InlineData("Muted", "Normal", "Muted", "Normal")]
        [InlineData("Speakers (Realtek)", "Headphones", "Speakers (Realtek)", "Headphones")]
        public void AnAudioControlIsRefusedWhicheverChoiceIsMade(string current, string value,
            string choiceA, string choiceB)
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup(current, choiceA, choiceB);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, current, value, "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(current, p.popup.currentValue);
            }
        }

        [Fact]
        public void AnUnlabelledAudioDropdownRefusalSaysWhyOnlyTheAudioToolMayChangeIt()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("Muted", "Muted", "Normal");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Muted", "Normal", "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Contains("vam_core_audio_output (mode 'ui', the same arguments), so the "
                    + "user's client can gate it.", reply["error"].Value);
            }
        }

        [Fact]
        public void AnAudioControlRecognisedOnlyByAnUNTOUCHEDChoiceIsRefused()
        {
            // Neither the current value nor the new choice names anything; a third choice does.
            using (var w = new VamWorld())
            {
                var p = StagePopup("Normal", "Normal", "Loud", "Muted");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Normal", "Loud", "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal("Normal", p.popup.currentValue);
            }
        }

        [Fact]
        public void TheAudioUiModeSetsADropdownRecognisedOnlyByAChoice()
        {
            // The dropdown an ordinary `ui set` refuses must have a mode of vam_core_audio_output
            // that takes it.
            using (var w = new VamWorld())
            {
                var p = StagePopup("Normal", "Normal", "Loud", "Muted");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Normal", "Loud", "requireAudioOutput", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Loud", p.popup.currentValue);
            }
        }

        [Fact]
        public void TheAudioUiModeRefusesADropdownThatIsNotSound()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("Low", "Low", "High");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Low", "High", "requireAudioOutput", "true"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Equal("Low", p.popup.currentValue);
            }
        }

        [Fact]
        public void AnAudioControlWhoseListIsNotFilledYetIsJudgedByItsCurrentValue()
        {
            // A plugin may fill popupValues only when the list opens: then the current value is
            // the one thing that says what the control is.
            using (var w = new VamWorld())
            {
                var p = StagePopup("Muted");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Muted", "Normal", "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal("Muted", p.popup.currentValue);
            }
        }

        [Fact]
        public void AnAudioControlRecognisedOnlyByItsDISPLAYEDChoicesIsRefusedToo()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("0", "0", "1");
                p.popup.displayPopupValues = new[] { "Muted", "Normal" };
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "0", "1", "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal("0", p.popup.currentValue);
            }
        }

        [Fact]
        public void TheSameAudioControlIsSettableWithoutTheAudioFlag()
        {
            // The bridge guards only when the caller sends blockAudioOutput. The hub sends it with
            // every vam_core_ui_set; a direct caller without the flag gets no audio guard.
            using (var w = new VamWorld())
            {
                var p = StagePopup("Muted", "Muted", "Normal");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Muted", "Normal"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Normal", p.popup.currentValue);
            }
        }

        [Fact]
        public void AGreyedOutUnlabelledDropdownIsRefused()
        {
            // A human cannot open a dropdown whose topButton is disabled.
            using (var w = new VamWorld())
            {
                var p = StagePopup("A", "A", "B");
                p.popup.topButton = new UnityEngine.UI.Button { interactable = false };
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "A", "B"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
                Assert.Equal("A", p.popup.currentValue);
            }
        }

        [Fact]
        public void AChoiceOutsideTheListIsRefusedAndNothingChanges()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("A", "A", "B");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "A", "Z"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Equal("A", p.popup.currentValue);
            }
        }

        [Fact]
        public void AnAudioOutputChoiceIsRefusedWithTheAudioFlagEvenWhenConfirmed()
        {
            using (var w = new VamWorld())
            {
                var p = StagePopup("Normal", "Normal", "Mute all");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Set(r, "Normal", "Mute all", "blockAudioOutput", "true",
                                            "confirm", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal("Normal", p.popup.currentValue);
            }
        }
    }
}
