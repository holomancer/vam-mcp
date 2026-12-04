// P4-27 item 4: `UiInteractable` (UiOps.cs) deliberately does NOT read Popup's `topButton` or
// ColorPicker's four `Slider`s, even though both fields are real (probe_api.ps1 -Type UIPopup /
// HSVColorPicker) and reachable two hops in. The reason is stated in UiInteractable's own comment:
// whether VaM's own UI code actually GREYS a popup by disabling `topButton` is a runtime fact about
// VaM's construction code that neither a type probe nor an IL read can show, and VaM is closed for
// this whole task -- so reading the member because it EXISTS, without evidence for what disabling it
// MEANS, would be exactly the "an API call is not evidence" mistake this project keeps naming as its
// own root cause, one layer up.
//
// THIS FILE PINS THAT DECISION so a future edit cannot silently "improve" it into a guess: staging
// the underlying Unity control as disabled must NOT flip either `ui tree`'s reported `interactable`
// field or `ui set`'s guard 3 (the SAME UiInteractable call backs both, so they cannot disagree with
// each other by construction -- these tests prove that stays true for the two-hop types too).
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiInteractableTests
    {
        static JSONNode Tree(VamWorld w)
        {
            var args = new JSONClass();
            args["mode"] = "tree";
            return w.Bridge.T_UiOp(args, "req-1")["content"];
        }

        [Fact]
        public void APopupWithADISABLEDTopButtonIsStillReportedInteractableTRUE()
        {
            using (var w = new VamWorld())
            {
                var p = new UIDynamicPopup();
                p.label = "Mode";
                p.popup = new UIPopup { popupValues = new[] { "Slow", "Fast" } };
                p.popup.topButton = new UnityEngine.UI.Button();
                p.popup.topButton.interactable = false;   // the two-hop member, deliberately unread
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);

                JSONNode c = Tree(w);

                Assert.Equal(1, c["widgets"].Count);
                Assert.True(c["widgets"][0]["interactable"].AsBool);
            }
        }

        [Fact]
        public void ASetOnAPopupWithADisabledTopButtonIsNOTRefusedForInteractability()
        {
            // Consistency half: `ui tree` and `ui set`'s guard 3 share one function by construction,
            // but this proves it BEHAVIOURALLY too -- the write must go through (via the widget
            // route, since no owner is staged), not be refused with "is not interactable right now".
            using (var w = new VamWorld())
            {
                var p = new UIDynamicPopup();
                p.label = "Mode";
                p.popup = new UIPopup { popupValues = new[] { "Slow", "Fast" } };
                p.popup.topButton = new UnityEngine.UI.Button();
                p.popup.topButton.interactable = false;
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                string r = w.Bridge.T_RefOf(p);

                var args = Args.Of("mode", "set", "ref", r, "label", "Mode", "value", "Fast");
                JSONNode reply = w.Bridge.T_UiOp(args, "req-1");

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Fast", p.popup.currentValue);
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void AColorPickerWithDISABLEDSlidersIsStillReportedInteractableTRUE()
        {
            using (var w = new VamWorld())
            {
                var cp = new UIDynamicColorPicker();
                cp.label = "Tint";
                cp.colorPicker = new HSVColorPicker();
                cp.colorPicker.hueSlider = new UnityEngine.UI.Slider { interactable = false };
                cp.colorPicker.redSlider = new UnityEngine.UI.Slider { interactable = false };
                cp.colorPicker.greenSlider = new UnityEngine.UI.Slider { interactable = false };
                cp.colorPicker.blueSlider = new UnityEngine.UI.Slider { interactable = false };
                cp.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(cp);

                JSONNode c = Tree(w);

                Assert.Equal(1, c["widgets"].Count);
                Assert.True(c["widgets"][0]["interactable"].AsBool);
            }
        }

        [Fact]
        public void ASetOnAColorPickerWithDisabledSlidersIsNOTRefusedForInteractability()
        {
            using (var w = new VamWorld())
            {
                var cp = new UIDynamicColorPicker();
                cp.label = "Tint";
                cp.colorPicker = new HSVColorPicker();
                cp.colorPicker.hueSlider = new UnityEngine.UI.Slider { interactable = false };
                cp.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(cp);
                string r = w.Bridge.T_RefOf(cp);

                var args = Args.Of("mode", "set", "ref", r, "label", "Tint", "value", "#FF0000");
                JSONNode reply = w.Bridge.T_UiOp(args, "req-1");

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }
    }
}
