// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-6 (c) (audit 03 rank 3): VaM's OWN plain sliders, popups and text fields -- the preference
// panels' Render Scale, MSAA Level, Physics Rate, finger-tracking sliders, Creator Name -- are not
// UIDynamic, so the UI tools could not see or set them (P1-6 (a) reached plain Toggles only).
//
// THE CAPTION RULES ARE OBSERVED, NOT GUESSED (live survey, 2026-11-12, an exploration build that
// dumped each control's hierarchy across the Performance / VR 1 / Misc / Security tabs):
//   * a plain Slider sits under a row object whose FIRST Text-bearing child is its caption
//     ("Render Scale" / "Text"=Render Scale, "Value Text"=1.00, then the preset buttons);
//   * a plain InputField likewise ("CreatorUI" / "Header Text"=Your Creator Name);
//   * a plain UIPopup leaves `labelText` NULL (so VaM's own `label` is null) and captions itself
//     with a DIRECT child "Text"; its current value is the text inside `topButton`, and its list
//     items are deeper, under the panel.
// A control with no caption at all (the Hub's RatingSlider) gets its GameObject name in brackets,
// the same fallback plain Buttons use.
//
// THE SAFETY POINT: VaM's UIPopup.set_currentValue -> SetCurrentValue (IL) stores ANY string and
// fires onValueChangeHandlers with it, so "Physics Rate = 999 HZ" would reach the preference code.
// `ui set` therefore refuses a value that is not one of popupValues, before anything is written --
// on plain popups AND on a UIDynamicPopup's widget route, which had the same hole.
using SimpleJSON;
using UnityEngine;
using UnityEngine.UI;
using Xunit;

namespace VamMcp.Tests
{
    public class UiPlainControlTests
    {
        static JSONNode Ui(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>A GameObject named `name`, carrying `c` (when given), hung under `parent`.</summary>
        static Transform Node(string name, Transform parent, Component c = null)
        {
            var go = new GameObject();
            go.name = name;
            if (c != null)
            {
                go.Stub_AddComponent(c);
                c.Stub_BindGameObject(go);
            }
            Transform t = go.transform;
            if (parent != null) parent.Stub_AddChild(t);
            return t;
        }

        static Text Caption(string name, Transform parent, string text)
        {
            var t = new Text { text = text };
            Node(name, parent, t);
            return t;
        }

        /// <summary>The Render Scale row exactly as surveyed: caption, slider, value read-out.</summary>
        static Slider StageRenderScale(float value = 1f)
        {
            Transform row = Node("Render Scale", null);
            Caption("Text", row, "Render Scale");
            var s = new Slider { minValue = 0.5f, maxValue = 2f };
            s.value = value;
            Node("Slider", row, s);
            Caption("Value Text", row, "1.00");
            Resources.Stub_Objects.Add(s);
            return s;
        }

        /// <summary>The MSAA popup as surveyed: topButton holding the current value, a list panel
        /// with item texts BEFORE the caption, then the caption as a direct child "Text".</summary>
        static UIPopup StageMsaa(string current = "8X")
        {
            var p = new UIPopup { popupValues = new[] { "Off", "2X", "4X", "8X" } };
            Transform root = Node("MSAA Level", null, p);
            var button = new Button();
            Transform b = Node("Button", root, button);
            p.topButton = button;
            Caption("Text", b, current);
            Transform panel = Node("Panel", root);
            foreach (string item in p.popupValues) Caption("Text", panel, item);
            Caption("Text", root, "MSAA Level");
            p.currentValue = current;
            Resources.Stub_Objects.Add(p);
            return p;
        }

        static InputField StageCreatorName(string text = "Anonym")
        {
            Transform row = Node("CreatorUI", null);
            Caption("Header Text", row, "Your Creator Name");
            var f = new InputField { text = text };
            Node("InputField", row, f);
            Resources.Stub_Objects.Add(f);
            return f;
        }

        // --- tree ------------------------------------------------------------------------------

        [Fact]
        public void APlainSliderIsListedCaptionedByItsRowsTextWithItsValue()
        {
            using (var w = new VamWorld())
            {
                StageRenderScale(1.25f);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "render scale"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("Slider", tree["widgets"][0]["type"].Value);
                Assert.Equal("Render Scale", tree["widgets"][0]["label"].Value);
                Assert.Equal(1.25f, tree["widgets"][0]["value"].AsFloat);
            }
        }

        [Fact]
        public void APlainPopupIsCaptionedByItsDirectChildTextNotItsValueOrItsItems()
        {
            using (var w = new VamWorld())
            {
                StageMsaa("8X");
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "msaa"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("UIPopup", tree["widgets"][0]["type"].Value);
                Assert.Equal("MSAA Level", tree["widgets"][0]["label"].Value);
                Assert.Equal("8X", tree["widgets"][0]["value"].Value);
            }
        }

        [Fact]
        public void APopupsOwnLabelTextWinsWhenVaMSetsOne()
        {
            using (var w = new VamWorld())
            {
                UIPopup p = StageMsaa();
                p.labelText = new Text { text = "Anti-aliasing" };
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "anti"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
            }
        }

        [Fact]
        public void APlainInputFieldIsCaptionedByItsRowsHeader()
        {
            using (var w = new VamWorld())
            {
                StageCreatorName("Anonym");
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "creator"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("InputField", tree["widgets"][0]["type"].Value);
                Assert.Equal("Your Creator Name", tree["widgets"][0]["label"].Value);
                Assert.Equal("Anonym", tree["widgets"][0]["value"].Value);
            }
        }

        [Fact]
        public void AnInputFieldWithNoRowCaptionFallsBackToItsPlaceholder()
        {
            using (var w = new VamWorld())
            {
                var f = new InputField { text = "", placeholder = new Text { text = "Search..." } };
                Node("InputField", Node("Bar", null), f);
                Resources.Stub_Objects.Add(f);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "search"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
            }
        }

        [Fact]
        public void AHiddenChildTextIsNeverTheCaption()
        {
            using (var w = new VamWorld())
            {
                Transform row = Node("Render Scale", null);
                Caption("Text", row, "Old Caption").gameObject.SetActive(false);
                Caption("Text", row, "Render Scale");
                var s = new Slider();
                Node("Slider", row, s);
                Resources.Stub_Objects.Add(s);
                JSONNode tree = Ui(w, Args.Of("mode", "tree"))["content"];
                Assert.Equal("Render Scale", tree["widgets"][0]["label"].Value);
            }
        }

        [Fact]
        public void ASlidersOwnTextIsNotItsCaption()
        {
            // The control itself is skipped when its row is searched: a Text on the slider's own
            // object (a read-out) must not caption it.
            using (var w = new VamWorld())
            {
                Transform row = Node("Render Scale", null);
                var s = new Slider();
                Transform self = Node("Slider", row, s);
                self.gameObject.Stub_AddComponent(new Text { text = "1.00" });
                Caption("Text", row, "Render Scale");
                Resources.Stub_Objects.Add(s);
                JSONNode tree = Ui(w, Args.Of("mode", "tree"))["content"];
                Assert.Equal("Render Scale", tree["widgets"][0]["label"].Value);
            }
        }

        [Fact]
        public void AnUncaptionedSliderIsListedByItsBracketedName()
        {
            using (var w = new VamWorld())
            {
                var s = new Slider();
                Node("RatingSlider", Node("Rating", null), s);
                Resources.Stub_Objects.Add(s);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "rating"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("[RatingSlider]", tree["widgets"][0]["label"].Value);
            }
        }

        [Fact]
        public void ASliderInsideAUIDynamicSliderIsNotListedTwice()
        {
            using (var w = new VamWorld())
            {
                var dyn = new UIDynamicSlider { label = "Morph Strength", slider = new Slider() };
                // A real caption the inner slider WOULD be listed under on its own -- so only the
                // UIDynamic guard keeps it out, not the lack of a label.
                Transform row = Node("Morph Strength Row", null);
                Caption("Text", row, "Morph Strength");
                Node("Slider", row, dyn.slider);
                dyn.slider.Stub_Parent = dyn;
                Resources.Stub_Objects.Add(dyn);
                Resources.Stub_Objects.Add(dyn.slider);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "morph"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("UIDynamicSlider", tree["widgets"][0]["type"].Value);
            }
        }

        // --- set -------------------------------------------------------------------------------

        [Fact]
        public void APlainSliderSetMovesItThroughUnitysSetterAndReportsAClamp()
        {
            using (var w = new VamWorld())
            {
                Slider s = StageRenderScale(1f);
                float heard = -1f;
                s.onValueChanged.Stub_Handler = v => heard = v;
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "Render Scale",
                                               "value", "9"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(2f, s.value);
                Assert.Equal(2f, heard);   // VaM's listener heard it
                Assert.Contains("clamped", reply["content"]["note"].Value);
            }
        }

        [Fact]
        public void APlainPopupSetToOneOfItsChoicesReachesVaMsHandler()
        {
            using (var w = new VamWorld())
            {
                UIPopup p = StageMsaa("8X");
                string heard = null;
                p.onValueChangeHandlers = v => heard = v;
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "MSAA Level",
                                               "value", "4X"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("4X", p.currentValue);
                Assert.Equal("4X", heard);
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void AValueThatIsNotOneOfThePopupsChoicesIsRefusedAndNothingFires()
        {
            using (var w = new VamWorld())
            {
                UIPopup p = StageMsaa("8X");
                bool fired = false;
                p.onValueChangeHandlers = v => fired = true;
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "MSAA Level",
                                               "value", "16X"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Contains("4X", reply["error"].Value);   // names the real choices
                Assert.Equal("8X", p.currentValue);
                Assert.False(fired);
            }
        }

        [Fact]
        public void AUIDynamicPopupsWidgetRouteRefusesAnUnlistedValueToo()
        {
            // The same hole, one layer up: with no backing chooser, the UIDynamicPopup route wrote
            // straight through UIPopup.currentValue, which accepts anything.
            using (var w = new VamWorld())
            {
                var d = new UIDynamicPopup { label = "Mode" };
                d.popup = new UIPopup { popupValues = new[] { "Slow", "Fast" } };
                d.popup.currentValue = "Slow";
                Resources.Stub_Objects.Add(d);
                string r = w.Bridge.T_RefOf(d);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "Mode",
                                               "value", "Ludicrous"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Equal("Slow", d.popup.currentValue);
            }
        }

        // Refusal audit phase 2, review minor 4: a url param's own InputField (a browser's address
        // bar, an image panel's url box) is where an address navigates, whatever the atom type.
        // VaM sets disableOnEndEdit on those params (VRWebBrowser.Init, ImageControl.Init IL), so
        // onEndEdit would change nothing: the write goes through the param, under the url rule.
        static JSONStorableUrl StageUrlField(VamWorld w, InputField f, string atomType)
        {
            var atom = new Atom { uid = "Browser", type = atomType };
            // A browser's BrowserGUI is VaM's VRWebBrowser (Cecil); an image panel's is not.
            JSONStorable st = atomType == "WebBrowser" || atomType == "WebPanel"
                ? new VRWebBrowser() : new JSONStorable();
            st.Stub_SetStoreId("BrowserGUI");
            st.containingAtom = atom;
            var url = new JSONStorableUrl { val = "Custom/start.html", inputField = f };
            st.Stub_UrlParams["url"] = url;
            atom.Stub_Storables["BrowserGUI"] = st;
            w.Controller.Stub_Atoms["Browser"] = atom;
            return url;
        }

        [Theory]
        [InlineData("WebBrowser", "https://example.invalid")]
        [InlineData("WebPanel", "hub.virtamate.com")]
        [InlineData("ImagePanel", "https://example.invalid/x.png")]
        public void AUrlParamsFieldRefusesAWebAddressAndWritesNothing(string atomType, string value)
        {
            using (var w = new VamWorld())
            {
                InputField f = StageCreatorName("Custom/start.html");
                JSONStorableUrl url = StageUrlField(w, f, atomType);
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label",
                                               "Your Creator Name", "value", value));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal("Custom/start.html", url.val);
            }
        }

        [Theory]
        [InlineData("WebBrowser", true)]
        [InlineData("WebPanel", true)]
        [InlineData("ImagePanel", false)]
        public void TheAddressBarsRefusalNamesTheBrowserToolOnlyOnABrowser(string atomType,
                                                                          bool named)
        {
            // Refusal audit 2b, review I3: a web page in a browser has one route, vam_core_browser.
            using (var w = new VamWorld())
            {
                InputField f = StageCreatorName("Custom/start.html");
                StageUrlField(w, f, atomType);
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label",
                                               "Your Creator Name", "value", "https://example.invalid/"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(named, reply["error"].Value.Contains("vam_core_browser"));
            }
        }

        [Fact]
        public void AUrlParamsFieldTakesAFileThroughTheParam()
        {
            using (var w = new VamWorld())
            {
                InputField f = StageCreatorName("Custom/start.html");
                JSONStorableUrl url = StageUrlField(w, f, "ImagePanel");
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label",
                                               "Your Creator Name", "value", "Custom/Images/x.png"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Custom/Images/x.png", url.val);
                Assert.Equal("storable", reply["content"]["route"].Value);
            }
        }

        [Theory]
        // Any other field is text: a device server's loopback address is what a user types into
        // one, on a browser atom or not.
        [InlineData(null)]
        [InlineData("WebBrowser")]
        [InlineData("Person")]
        public void AnyOtherInputFieldTakesAWebAddress(string atomType)
        {
            using (var w = new VamWorld())
            {
                InputField f = StageCreatorName("Anonym");
                if (atomType != null) f.Stub_Parent = new Atom { type = atomType };
                string committed = null;
                f.onEndEdit.Stub_Handler = v => committed = v;
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label",
                                               "Your Creator Name", "value", "ws://127.0.0.1:12345"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("ws://127.0.0.1:12345", committed);
            }
        }

        [Fact]
        public void APlainInputFieldSetCommitsThroughOnEndEditAsEnterWould()
        {
            using (var w = new VamWorld())
            {
                InputField f = StageCreatorName("Anonym");
                string committed = null;
                f.onEndEdit.Stub_Handler = v => committed = v;
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label",
                                               "Your Creator Name", "value", "Holo"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Holo", f.text);
                Assert.Equal("Holo", committed);   // VaM's listener is on onEndEdit, not the text
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void AReadOnlyInputFieldIsRefusedUntouched()
        {
            using (var w = new VamWorld())
            {
                InputField f = StageCreatorName("Anonym");
                f.readOnly = true;
                bool committed = false;
                f.onEndEdit.Stub_Handler = v => committed = true;
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label",
                                               "Your Creator Name", "value", "Holo"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Contains("read-only", reply["error"].Value);   // refused for THAT reason
                Assert.Equal("Anonym", f.text);
                Assert.False(committed);
            }
        }
    }
}
