// `UiInteractable` (UiOps.cs) deliberately does NOT read Popup's `topButton` or ColorPicker's four
// `Slider`s, although both are real fields reachable two hops in. Whether VaM GREYS a popup by
// disabling `topButton` is a runtime fact about VaM's construction code, and it is not verified;
// reading a member because it EXISTS, without evidence for what disabling it MEANS, is a guess.
//
// THIS FILE PINS THAT CHOICE: a disabled inner control must NOT flip either `ui tree`'s reported
// `interactable` field or `ui set`'s guard 3 (the SAME UiInteractable call backs both). Two callers
// do read `topButton` themselves: opening a dropdown's list, because a human opens it through that
// button, and setting an UNLABELLED dropdown (UiPopupOpenTests, UiSetUnlabelledPopupTests).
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
            // The same choice seen from `ui set`: the write must go through (via the widget route,
            // since no owner is staged), not be refused with "is not interactable right now".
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
