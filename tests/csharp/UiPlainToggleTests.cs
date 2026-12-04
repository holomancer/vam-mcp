// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-6 (a) (audit 03 rank 3, 02 I3b; G-015's sequel): VaM's OWN plain UnityEngine.UI.Toggles --
// preferences, the main-menu side tabs (a ToggleGroup), panel switches -- are not UIDynamic, so the
// UI tools could not see them (G-015 reached only plain Buttons). They are now listed and settable,
// with the same label/recycle/destructive guards -- and THROUGH the P0-7 security deny, which this
// widening is exactly what made necessary: a plain toggle that IS one of VaM's security switches is
// refused by reference. A Toggle owned by a UIDynamicToggle stays covered by that row only.
using SimpleJSON;
using UnityEngine;
using UnityEngine.UI;
using Xunit;

namespace VamMcp.Tests
{
    public class UiPlainToggleTests
    {
        static JSONNode Ui(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        static Toggle StagePlain(string label, bool isOn = false)
        {
            var t = new Toggle { isOn = isOn };
            t.Stub_Children.Add(new Text { text = label });
            Resources.Stub_Objects.Add(t);
            return t;
        }

        [Fact]
        public void APlainToggleIsListedWithItsLabelAndValue()
        {
            using (var w = new VamWorld())
            {
                StagePlain("Show Hidden Atoms", true);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "hidden"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("Toggle", tree["widgets"][0]["type"].Value);
                Assert.True(tree["widgets"][0]["value"].AsBool);
            }
        }

        [Fact]
        public void APlainToggleCanBeSet()
        {
            using (var w = new VamWorld())
            {
                Toggle t = StagePlain("Show Hidden Atoms");
                string r = w.Bridge.T_RefOf(t);
                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "Show Hidden Atoms",
                                               "value", "true"));
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(t.isOn);
            }
        }

        [Fact]
        public void AToggleInsideAUIDynamicToggleIsNotListedTwice()
        {
            using (var w = new VamWorld())
            {
                var dyn = new UIDynamicToggle { label = "Auto Leg Bend", toggle = new Toggle() };
                dyn.toggle.Stub_Children.Add(new Text { text = "Auto Leg Bend" });
                dyn.toggle.Stub_Parent = dyn;
                Resources.Stub_Objects.Add(dyn);
                Resources.Stub_Objects.Add(dyn.toggle);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "leg"))["content"];
                Assert.Equal(1, tree["widgets"].Count);
                Assert.Equal("UIDynamicToggle", tree["widgets"][0]["type"].Value);
            }
        }

        [Fact]
        public void APlainSecurityToggleIsRefusedByReference()
        {
            // The case P0-7's deny was built for: VaM's own "Enable Plugins" switch, on screen as a
            // plain toggle once P1-6 lets the tools see plain toggles at all.
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enablePluginsToggle = StagePlain("Enable Plugins", true);
                UserPreferences.singleton = prefs;
                string r = w.Bridge.T_RefOf(prefs.enablePluginsToggle);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "Enable Plugins",
                                               "value", "false"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.True(prefs.enablePluginsToggle.isOn);
            }
        }
    }
}
