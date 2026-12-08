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

        // VaM's plugin network-access toggles are PRIVATE fields of UserPreferences (Cecil), and the
        // bridge no longer reaches them by reflection: it recognises them by name, through public
        // Unity API only. Each test below is one of the ways a name can show on the control.

        [Fact]
        public void VaMsNetworkAccessToggleIsRefusedByItsLabel()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var toggle = new UnityEngine.UI.Toggle();
                var t = Wrap(toggle, "Allow Plugins Network Access");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Allow Plugins Network Access", "value", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Contains("vam_core_security_pref", reply["error"].Value);
                Assert.False(toggle.isOn);
            }
        }

        [Fact]
        public void ANetworkAccessToggleIsRefusedByItsGameObjectName()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var toggle = new UnityEngine.UI.Toggle();
                toggle.gameObject.name = "allowPluginsNetworkAccessToggle";
                var t = Wrap(toggle, "Allow");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Allow"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(toggle.isOn);
            }
        }

        [Fact]
        public void ANetworkAccessToggleIsRefusedByItsOwnChildText()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var toggle = new UnityEngine.UI.Toggle();
                var caption = new UnityEngine.UI.Text { text = "Allow plugins network access" };
                toggle.Stub_Children.Add(caption);
                Resources.Stub_Objects.Add(toggle);
                string r = w.Bridge.T_RefOf(toggle);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "x", "value", "true"));

                Assert.True(reply["category"].Value == "permission_denied", reply.ToString(""));
                Assert.False(toggle.isOn);
            }
        }

        // Names from a live dump of VaM's Preferences > Security tab (vam_core_ui_tree, 2026-12-08).
        static UnityEngine.UI.Toggle InSecurityTab(string goName, string parentName = "Panel",
                                                   string tabName = "TabSecurity#13")
        {
            var tab = new Transform();
            tab.gameObject.name = tabName;
            var panel = new Transform();
            panel.gameObject.name = parentName;
            panel.parent = tab;
            var toggle = new UnityEngine.UI.Toggle();
            toggle.gameObject.name = goName;
            toggle.transform.parent = panel;
            return toggle;
        }

        [Fact]
        public void TheLiveNetworkToggleIsRefusedEvenWithNoPreferencesLoaded()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = null;
                var toggle = InSecurityTab("AlwaysPluginsNetworkAccessToggle");
                string r = w.Bridge.T_RefOf(Wrap(toggle, "Allow Plugins Network Access"));

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Allow Plugins Network Access", "value", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(toggle.isOn);
            }
        }

        [Theory]
        [InlineData("EnablePluginsToggle", "Enable Plugins")]
        [InlineData("AlwaysAllowPluginsFromHubToggle", "Always allow plugins from Hub")]
        [InlineData("EnableWebBrowserToggle", "Enable Web Browser")]
        [InlineData("EnableAllSitesToggle", "Allow All Sites")]
        [InlineData("EnableAllSitesToggle2", "Allow All Sites")]
        [InlineData("Disable Web Warnings Toggle", "Disable Web Warnings")]
        [InlineData("EnablePackageDownloader", "Enable Package Downloader")]
        [InlineData("EnableHubToggle", "Enable Hub")]
        public void EveryToggleOnTheSecurityTabPanelIsRefusedByPlace(string goName, string label)
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = null;
                var toggle = InSecurityTab(goName);
                string r = w.Bridge.T_RefOf(Wrap(toggle, label));

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", label));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(toggle.isOn);
            }
        }

        [Fact]
        public void TheSecuritySubTabSelectorStaysSettable()
        {
            // It only switches the tab: object "TabSecurity#12" under TabUserPrefs/Content/TabGroup.
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var toggle = InSecurityTab("TabSecurity#12", "TabGroup", "TabUserPrefs");
                string r = w.Bridge.T_RefOf(Wrap(toggle, "Security"));

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Security", "value", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(toggle.isOn);
            }
        }

        [Fact]
        public void ACaptionTextAloneRefusesAToggleWhoseWrapperLabelDoesNot()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var toggle = new UnityEngine.UI.Toggle();
                toggle.Stub_Children.Add(new UnityEngine.UI.Text { text = "Plugins network access" });
                string r = w.Bridge.T_RefOf(Wrap(toggle, "Allow"));

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Allow", "value", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
            }
        }

        [Fact]
        public void ANetworkNamedParentRefusesItsToggle()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var parent = new Transform();
                parent.gameObject.name = "PluginsNetworkRow";
                var toggle = new UnityEngine.UI.Toggle();
                toggle.gameObject.name = "Toggle";
                toggle.transform.parent = parent;
                string r = w.Bridge.T_RefOf(Wrap(toggle, "Allow"));

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Allow", "value", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.False(toggle.isOn);
            }
        }

        [Fact]
        public void ANetworkNamedTogglePluginsOwnUiIsRefusedToo()
        {
            // The name rule errs toward refusing (documented on IsNetworkAccessToggleByName).
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                var t = Wrap(new UnityEngine.UI.Toggle(), "Network sync");
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Network sync", "value", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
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
