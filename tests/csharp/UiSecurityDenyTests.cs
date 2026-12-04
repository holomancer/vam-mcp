// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Audit 2026-11-12, P0-7 (04 C1): VaM's own SECURITY switches are human-only. These are the
// UserPreferences toggles behind "Enable Plugins", "Always allow plugins downloaded from Hub",
// "Allow non-whitelisted domains", the Hub and the web browser (and their Alt copies in other
// panels). An agent that could flip "Enable Plugins" or "allow non-whitelisted domains" through the
// generic UI tools could switch off the very protections the user relies on. The bridge refuses any
// ui click/set whose control IS one of them, compared by reference to VaM's own fields -- so a label
// or translation change cannot dodge it. P1-6 widens the UI lane to plain Toggles; it must route
// them through the same check (that is why P1-6 is blocked on this item in the plan).
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiSecurityDenyTests
    {
        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        static UIDynamicToggle Wrap(UnityEngine.UI.Toggle toggle, string label)
        {
            var t = new UIDynamicToggle();
            t.label = label;
            t.toggle = toggle;
            Resources.Stub_Objects.Add(t);
            return t;
        }

        [Fact]
        public void SettingVaMsEnablePluginsToggleIsRefusedAndNothingChanges()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enablePluginsToggle = new UnityEngine.UI.Toggle();
                prefs.enablePluginsToggle.isOn = true;
                UserPreferences.singleton = prefs;
                var t = Wrap(prefs.enablePluginsToggle, "Enable Plugins");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Enable Plugins", "value", "false"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Contains("vam_core_security_pref", reply["error"].Value);  // refusal audit 6c
                Assert.True(prefs.enablePluginsToggle.isOn);   // untouched
            }
        }

        [Fact]
        public void VaMsPRIVATENetworkAccessToggleIsRefusedToo()
        {
            // Review of phase 6c, I1: the toggle is a private field, so the public-field set missed
            // it and ui_set could turn plugin network access on with no prompt.
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.Stub_InitNetworkToggle();
                UserPreferences.singleton = prefs;
                var t = Wrap(prefs.Stub_NetworkToggle, "Allow Plugins Network Access");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Allow Plugins Network Access", "value", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(prefs.Stub_NetworkToggle.isOn);
            }
        }

        [Fact]
        public void TheTermsOfUseToggleIsRefused()
        {
            // Accepting VaM's terms stays the user's own act, through every tool.
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.termsOfUseAcceptedToggle = new UnityEngine.UI.Toggle();
                UserPreferences.singleton = prefs;
                var t = Wrap(prefs.termsOfUseAcceptedToggle, "Accept Terms");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Accept Terms", "value", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.False(prefs.termsOfUseAcceptedToggle.isOn);
            }
        }

        [Fact]
        public void TheTermsAcceptedButtonIsNotClicked()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.termsAndSettingsAcceptedButton = new UnityEngine.UI.Button();
                UserPreferences.singleton = prefs;
                var b = new UIDynamicButton { label = "Accept", button = prefs.termsAndSettingsAcceptedButton };
                Resources.Stub_Objects.Add(b);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Accept"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(0, prefs.termsAndSettingsAcceptedButton.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AnAltCopyInAnotherPanelIsRefusedToo()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.allowNonWhitelistDomainsToggleAlt3 = new UnityEngine.UI.Toggle();
                UserPreferences.singleton = prefs;
                var t = Wrap(prefs.allowNonWhitelistDomainsToggleAlt3, "Allow All Domains");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Allow All Domains", "value", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(prefs.allowNonWhitelistDomainsToggleAlt3.isOn);
            }
        }

        [Fact]
        public void ClickingASecurityToggleIsRefusedAsWell()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enableHubDownloaderToggle = new UnityEngine.UI.Toggle();
                UserPreferences.singleton = prefs;
                var t = Wrap(prefs.enableHubDownloaderToggle, "Enable Hub Downloader");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r,
                                                "label", "Enable Hub Downloader"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(prefs.enableHubDownloaderToggle.isOn);
            }
        }

        [Fact]
        public void AnOrdinaryToggleIsStillSettableWithSecurityPrefsPresent()
        {
            // The before-state for the cases above: the guard must deny by IDENTITY, not by type.
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enablePluginsToggle = new UnityEngine.UI.Toggle();
                UserPreferences.singleton = prefs;
                var t = Wrap(new UnityEngine.UI.Toggle(), "Auto Leg Bend");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Auto Leg Bend", "value", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(t.toggle.isOn);
            }
        }
    }
}
