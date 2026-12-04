// The owner, 2026-12-04, looking at the redesigned badge: "I'm wondering if the status badge should
// always be visible, or only when the VaM menu is open. Can the setting for this be Always, With
// Menu, Off?" These tests pin that F1 row and what each choice draws. The setting governs the small
// badge only: the setup panel keeps its own rules (it opens by itself, or from F1).
using System.Collections.Generic;
using BepInEx.Configuration;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class StatusBadgeSettingTests
    {
        const string BadgeKey = "setup.statusBadge";

        static ConfigurationManagerAttributes Attrs(ConfigDescription d)
        {
            foreach (object tag in d.Tags)
            {
                var a = tag as ConfigurationManagerAttributes;
                if (a != null) return a;
            }
            return null;
        }

        /// <summary>Not linked, nothing held yet: the panel is closed and the badge has something
        /// to say ("looking for its server").</summary>
        static void BadgeWorthy(VamWorld w)
        {
            w.Bridge.T_SetConnected(false);
            w.Bridge.T_NoteConnectFailed();
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
        }

        static bool BadgeDrawn()
        {
            foreach (string l in GUI.Stub_Labels)
                if (l.StartsWith("VaM MCP: ")) return true;
            return false;
        }

        [Fact]
        public void THE_BADGE_SETTING_SHOWS_IN_F1_WITH_THREE_CHOICES_defaulting_to_With_Menu()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.Config.Stub_Values["bridge.enabled"] = false;  // or Awake dials the hub
                w.Bridge.T_Awake();
                ConfigDescription d;
                Assert.True(w.Bridge.Config.Stub_Descriptions.TryGetValue(BadgeKey, out d));
                ConfigurationManagerAttributes a = Attrs(d);
                Assert.NotNull(a);
                Assert.NotEqual(false, a.Browsable);
                Assert.Equal("Status badge", a.DispName);
                var list = d.AcceptableValues as AcceptableValueList<string>;
                Assert.NotNull(list);
                Assert.Equal(new[] { "Always", "With Menu", "Off" }, list.AcceptableValues);
                Assert.Equal("With Menu", w.Bridge.T_StatusBadgeSetting);
                Assert.DoesNotContain("vam-mcp", d.Description);
            }
        }

        [Fact]
        public void WITH_MENU_DRAWS_THE_BADGE_ONLY_WHILE_VAMS_MENU_IS_SHOWN()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetStatusBadge("With Menu");
                BadgeWorthy(w);
                w.Controller.Stub_SetMainHUDVisible(false);
                w.Bridge.T_OnGUI();
                Assert.False(BadgeDrawn(), "badge drawn with VaM's menu hidden");
                Assert.Empty(GUI.Stub_BoxRects);

                w.Controller.Stub_SetMainHUDVisible(true);
                w.Bridge.T_OnGUI();
                Assert.True(BadgeDrawn(), "no badge with VaM's menu shown");
            }
        }

        [Fact]
        public void ALWAYS_DRAWS_THE_BADGE_WITH_VAMS_MENU_HIDDEN()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetStatusBadge("Always");
                BadgeWorthy(w);
                w.Controller.Stub_SetMainHUDVisible(false);
                w.Bridge.T_OnGUI();
                Assert.True(BadgeDrawn());
            }
        }

        [Fact]
        public void OFF_NEVER_DRAWS_THE_BADGE()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetStatusBadge("Off");
                BadgeWorthy(w);
                w.Controller.Stub_SetMainHUDVisible(true);
                w.Bridge.T_OnGUI();
                Assert.False(BadgeDrawn());
                Assert.Empty(GUI.Stub_Buttons);   // nor its Details button
                Assert.Empty(GUI.Stub_BoxRects);
            }
        }

        [Fact]
        public void OFF_LEAVES_THE_SETUP_PANEL_ALONE()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetStatusBadge("Off");
                BadgeWorthy(w);
                w.Bridge.T_ObserveSetupAt(0);
                w.Bridge.T_ObserveSetupAt(SetupPanel.HoldMs);   // NoHub held: the panel opens itself
                w.Bridge.T_OnGUI();
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains("Waiting for your AI app"));
            }
        }

        [Fact]
        public void WITH_MENU_DRAWS_NOTHING_WHILE_VAM_IS_STILL_STARTING()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetStatusBadge("With Menu");
                BadgeWorthy(w);
                SuperController.singleton = null;
                w.Bridge.T_OnGUI();
                Assert.False(BadgeDrawn());
            }
        }

        [Fact]
        public void A_HAND_EDITED_UNKNOWN_VALUE_COUNTS_AS_ALWAYS_like_BepInEx_clamps_it()
        {
            // BepInEx's AcceptableValueList.Clamp turns an unknown value into the list's first
            // entry; the badge agrees, so the file and the screen never disagree.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetStatusBadge("sometimes");
                BadgeWorthy(w);
                w.Controller.Stub_SetMainHUDVisible(false);
                w.Bridge.T_OnGUI();
                Assert.True(BadgeDrawn());
            }
        }
    }
}
