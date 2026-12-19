// Which lines of vam.mcp.bridge.cfg the F1 settings window (BepInEx Configuration Manager) shows. A
// user needs two of them: whether the setup screen opens by itself (these tests, with the button on
// that row that opens the screen at any time) and when the status badge shows
// (StatusBadgeSettingTests). The rest are bound but hidden: the link token is a secret, the port
// has to match the hub, bridge.enabled is read only when VaM starts, a wrong tuning value can hang
// or quarantine things, and testing.allowUnregisterPackage breaks VaM's package index on purpose.
using System.Collections.Generic;
using System.Text.RegularExpressions;
using BepInEx.Configuration;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class BridgeSettingsTests
    {
        const string SetupKey = "setup.openAutomatically";
        const string BadgeKey = "setup.statusBadge";

        static Dictionary<string, ConfigDescription> Bound(VamWorld w)
        {
            w.Bridge.Config.Stub_Values["bridge.enabled"] = false;  // or Awake dials the hub
            w.Bridge.T_Awake();
            return w.Bridge.Config.Stub_Descriptions;
        }

        static ConfigurationManagerAttributes Attrs(ConfigDescription d)
        {
            foreach (object tag in d.Tags)
            {
                var a = tag as ConfigurationManagerAttributes;
                if (a != null) return a;
            }
            return null;
        }

        [Fact]
        public void ONLY_THE_TWO_SETUP_SETTINGS_SHOW_IN_THE_F1_WINDOW()
        {
            using (var w = new VamWorld())
            {
                var bound = Bound(w);
                // Not vacuous: the hidden settings are all bound (configure.py writes token and
                // port, and support reads the file).
                foreach (string key in new[] { "bridge.enabled", "bridge.port", "bridge.token",
                    "bridge.heartbeatMs", "bridge.maxOpsPerFrame", "bridge.stallMs",
                    "testing.allowUnregisterPackage", SetupKey, BadgeKey })
                    Assert.True(bound.ContainsKey(key), key + " is not bound");
                foreach (var kv in bound)
                {
                    ConfigurationManagerAttributes a = Attrs(kv.Value);
                    if (kv.Key == SetupKey || kv.Key == BadgeKey)
                        Assert.True(a == null || a.Browsable != false, kv.Key + " is hidden");
                    else
                        Assert.True(a != null && a.Browsable == false, kv.Key + " shows in the F1 window");
                }
            }
        }

        [Fact]
        public void THE_HUB_ADDRESS_IS_NOT_A_SETTING()
        {
            // The hub listens on this machine only. A host setting could only ever send the link
            // token, unencrypted, to some other machine.
            using (var w = new VamWorld())
            {
                Assert.False(Bound(w).ContainsKey("bridge.host"));
                Assert.Equal("127.0.0.1", VamMcpBridge.HubHost);
            }
        }

        [Fact]
        public void EVERY_SETTING_DESCRIPTION_IS_PRESENT_AND_FREE_OF_INTERNAL_NUMBERS()
        {
            using (var w = new VamWorld())
            {
                foreach (var kv in Bound(w))
                {
                    Assert.False(string.IsNullOrEmpty(kv.Value.Description), kv.Key + " has no description");
                    // A short label of capitals, a hyphen and a number tells a user nothing, and so
                    // does one with three digits and no hyphen. A key name such as F1 is fine.
                    Assert.False(Regex.IsMatch(kv.Value.Description,
                            @"\b[A-Z]{1,3}(\d*-\d+|\d{3,})[a-z]?\b"),
                        kv.Key + ": " + kv.Value.Description);
                }
            }
        }

        [Fact]
        public void AN_OP_CAP_OF_ZERO_STILL_HANDLES_REQUESTS()
        {
            // Taken literally, maxOpsPerFrame = 0 would drain nothing: the link would stay up and
            // every call would hang.
            using (var w = new VamWorld())
            {
                var p = new JSONClass();
                p["op"] = "no_such_op";
                w.Bridge.T_EnqueueRequest(new Frame(FrameType.Request, "r1", p));
                w.Bridge.T_UpdateForReal(0);
                Assert.Equal(0, w.Bridge.T_QueuedRequests);
            }
        }

        // --- the setup row: its own toggle, and a way into the setup screen in any state ----------

        static System.Action<ConfigEntryBase> SetupDrawer(VamWorld w)
        {
            ConfigurationManagerAttributes a = Attrs(Bound(w)[SetupKey]);
            Assert.NotNull(a);
            Assert.NotNull(a.CustomDrawer);
            return a.CustomDrawer;
        }

        static void Linked(VamWorld w)
        {
            var trust = new VamMcpBridge.HubTrust("t", "0123456789abcdef0123456789abcdef");
            w.Bridge.T_HandleHubFrame(trust, new Frame(FrameType.Handshake, null, Ack(VamMcpBridge.ProveToken("t", "0123456789abcdef0123456789abcdef"))));
            var hb = new JSONClass();
            hb["aiSessions"] = "1";
            w.Bridge.T_HandleHubFrame(trust, new Frame(FrameType.Heartbeat, null, hb));
            w.Bridge.T_ObserveSetupAt(0);
            w.Bridge.T_ObserveSetupAt(SetupPanel.HoldMs);
            Assert.Equal(SetupState.Linked, w.Bridge.T_SetupState());
        }

        static JSONClass Ack(string proof)
        {
            var p = new JSONClass();
            p["role"] = "hub";
            p["protocol"] = "1";
            p["proof"] = proof;
            return p;
        }

        [Fact]
        public void THE_SETUP_ROW_TOGGLES_ITS_OWN_SETTING()
        {
            using (var w = new VamWorld())
            {
                var draw = SetupDrawer(w);
                GUILayout.Stub_Reset();
                GUILayout.Stub_Click = VamMcpBridge.SetupAutoOpenLabel;
                draw(null);
                Assert.False(w.Bridge.T_SetupAutoOpenSetting);
            }
        }

        [Fact]
        public void OPEN_SETUP_SCREEN_WORKS_WHILE_LINKED_and_Close_closes_it()
        {
            using (var w = new VamWorld())
            {
                var draw = SetupDrawer(w);
                w.Bridge.T_ClearDisabled();
                Linked(w);
                w.Bridge.T_SetConnected(true);
                AssertNothingDrawn(w);  // linked and fine: nothing on screen

                GUILayout.Stub_Click = VamMcpBridge.OpenSetupLabel;
                draw(null);
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Contains(GUILayout.Stub_Labels, l => l == "Connected");
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains(SetupText.ConnectCommand));
                Assert.Empty(GUI.Stub_Labels);  // no "Connecting" badge under it

                GUILayout.Stub_Reset();
                GUILayout.Stub_Click = "Close";
                w.Bridge.T_OnGUI();
                GUILayout.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Empty(GUILayout.Stub_Labels);
            }
        }

        // An AI app attaching must clear the screen at once, so that its first screenshot is clean.
        // A request is the one thing that draws while linked and fine, so it must not outlive the
        // panel it opened.
        static VamMcpBridge.HubTrust LinkedWithSessions(VamWorld w, string sessions)
        {
            var trust = new VamMcpBridge.HubTrust("t", "0123456789abcdef0123456789abcdef");
            w.Bridge.T_HandleHubFrame(trust, new Frame(FrameType.Handshake, null, Ack(VamMcpBridge.ProveToken("t", "0123456789abcdef0123456789abcdef"))));
            w.Bridge.T_SetConnected(true);
            Beat(w, trust, sessions);
            return trust;
        }

        static void Beat(VamWorld w, VamMcpBridge.HubTrust trust, string sessions)
        {
            var hb = new JSONClass();
            hb["aiSessions"] = sessions;
            w.Bridge.T_HandleHubFrame(trust, new Frame(FrameType.Heartbeat, null, hb));
        }

        static int _t;
        static void Hold(VamWorld w)
        {
            _t += 10 * SetupPanel.HoldMs;
            w.Bridge.T_ObserveSetupAt(_t);
            w.Bridge.T_ObserveSetupAt(_t + SetupPanel.HoldMs);
        }

        static void AssertNothingDrawn(VamWorld w)
        {
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
            w.Bridge.T_OnGUI();
            Assert.Empty(GUI.Stub_Labels);
            Assert.Empty(GUILayout.Stub_Labels);
        }

        [Fact]
        public void A_REQUEST_ENDS_WHEN_A_NEW_STATE_COMMITS()
        {
            using (var w = new VamWorld())
            {
                var trust = LinkedWithSessions(w, "1");
                Hold(w);
                w.Bridge.T_Setup.RequestOpen();
                Beat(w, trust, "0");          // the AI app leaves: the help panel takes over
                Hold(w);
                Assert.True(w.Bridge.T_Setup.IsOpen);
                Beat(w, trust, "1");          // and one attaches, before any hold
                AssertNothingDrawn(w);
            }
        }

        [Fact]
        public void A_REQUEST_MADE_WHILE_HELP_WAS_NEEDED_ENDS_WHEN_AN_AI_APP_ATTACHES()
        {
            // Asked for in NoAiApp, then the AI app attaches. The held state is still NoAiApp for
            // HoldMs, so a request that lived on would keep that help panel up in its screenshots.
            using (var w = new VamWorld())
            {
                var trust = LinkedWithSessions(w, "0");
                Hold(w);
                w.Bridge.T_OnGUI();
                w.Bridge.T_Setup.Close();
                w.Bridge.T_Setup.RequestOpen();
                w.Bridge.T_OnGUI();
                Beat(w, trust, "1");
                AssertNothingDrawn(w);
            }
        }

        // The panel's own bookkeeping, apart from OnGUI's attach edge (which also ends a request):
        // a request is over once the panel closes or a new state commits.
        [Fact]
        public void THE_PANEL_FORGETS_A_REQUEST_ON_CLOSE()
        {
            var p = new SetupPanel();
            p.RequestOpen();
            Assert.True(p.Requested && p.IsOpen);
            p.Close();
            Assert.False(p.Requested);
        }

        [Fact]
        public void THE_PANEL_FORGETS_A_REQUEST_WHEN_A_NEW_STATE_COMMITS()
        {
            var p = new SetupPanel();
            p.Observe(SetupState.Linked, 0);
            p.Observe(SetupState.Linked, SetupPanel.HoldMs);
            p.RequestOpen();
            p.Observe(SetupState.NoAiApp, 2 * SetupPanel.HoldMs);
            p.Observe(SetupState.NoAiApp, 3 * SetupPanel.HoldMs);
            Assert.Equal(SetupState.NoAiApp, p.State);
            Assert.False(p.Requested);
        }

        [Fact]
        public void THE_SETUP_ROW_CONTRACT_MATCHES_CONFIGURATION_MANAGER()
        {
            // Configuration Manager finds the tag by its type NAME and copies public instance
            // fields by name and type. A rename here would silently show every hidden setting.
            var t = typeof(ConfigurationManagerAttributes);
            Assert.Equal("ConfigurationManagerAttributes", t.Name);
            var flags = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public;
            Assert.Equal(typeof(bool?), t.GetField("Browsable", flags).FieldType);
            Assert.Equal(typeof(bool?), t.GetField("HideDefaultButton", flags).FieldType);
            Assert.Equal(typeof(string), t.GetField("DispName", flags).FieldType);
            Assert.Equal(typeof(System.Action<ConfigEntryBase>), t.GetField("CustomDrawer", flags).FieldType);
        }

        [Fact]
        public void A_CLOSED_REQUEST_DOES_NOT_RIDE_ALONG_ON_A_REOPEN()
        {
            using (var w = new VamWorld())
            {
                var trust = LinkedWithSessions(w, "0");
                Hold(w);                         // no AI app: the panel opens by itself
                w.Bridge.T_Setup.Close();
                w.Bridge.T_Setup.RequestOpen();  // F1's button
                w.Bridge.T_Setup.Close();
                w.Bridge.T_Setup.Reopen();       // the status line's button
                Beat(w, trust, "1");
                AssertNothingDrawn(w);
            }
        }

        [Fact]
        public void THE_SETUP_ROW_SAYS_SO_WHEN_THE_BRIDGE_IS_TURNED_OFF()
        {
            // With `enabled` off OnGUI draws nothing, so a button there would do nothing.
            using (var w = new VamWorld())
            {
                var draw = SetupDrawer(w);  // Bound() turned it off
                Assert.True(w.Bridge.T_Disabled);
                GUILayout.Stub_Reset();
                draw(null);
                Assert.DoesNotContain(VamMcpBridge.OpenSetupLabel, GUILayout.Stub_Buttons);
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains("enabled = false"));
            }
        }
    }
}
