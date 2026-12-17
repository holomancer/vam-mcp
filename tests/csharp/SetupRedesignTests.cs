// The owner, 2026-12-04, looking at the NoHub panel: the panel's background was see-through, the
// badge was bare text over the scene, and the text said "vam-mcp". These pin the redesign: an
// opaque, draggable window; a badge that waits while the panel is open; "VaM MCP" in every
// sentence (commands and paths keep `vam-mcp`, since that is what a person types).
using System.Collections.Generic;
using System.Text.RegularExpressions;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class SetupRedesignTests
    {
        static readonly SetupState[] Every =
        {
            SetupState.Unknown, SetupState.Linked, SetupState.NoHub, SetupState.Refused,
            SetupState.Skew, SetupState.NoAiApp,
        };

        /// <summary>Every sentence a person reads in game, commands taken out.</summary>
        static IEnumerable<string> Prose()
        {
            foreach (SetupState s in Every)
            {
                foreach (SetupMessage m in new[] { SetupText.For(s, "2", "1", 8760), SetupText.OnRequest(s) })
                {
                    if (m == null) continue;
                    yield return m.Title;
                    yield return m.Body;
                    foreach (SetupStep step in m.Steps) yield return step.Text;
                }
            }
            foreach (string st in new[] { UpdateText.Available, UpdateText.Staged,
                UpdateText.Applied, UpdateText.Failed, UpdateText.Restarting })
            {
                yield return Regex.Replace(UpdateText.For(st, "1.2.0"), "`[^`]*`", "");
                yield return Regex.Replace(UpdateText.For(st, "1.2.0", false), "`[^`]*`", "");
                yield return UpdateText.Short(st, "1.2.0");
            }
            // 1.2 spec B: the update controls' own words.
            foreach (string r in new[] { UpdateText.Checked, UpdateText.UpToDate, UpdateText.Busy,
                UpdateText.RateLimited, UpdateText.Failed, UpdateText.EnvOverride, UpdateText.Saved,
                UpdateText.HubFirst, UpdateText.Started })
                yield return UpdateText.ResultText(r);
            foreach (string l in new[] { UpdateText.SectionTitle, UpdateText.UpdateNowLabel,
                UpdateText.CheckNowLabel, UpdateText.NotNowLabel, UpdateText.UpdatingLabel,
                UpdateText.SettingsLabel, UpdateText.AutoUpdateOn, UpdateText.AutoUpdateOff,
                UpdateText.AutoUpdateWaits,
                UpdateText.UpdateCheckOn, UpdateText.UpdateCheckOff, UpdateText.TurnAutoUpdateOn,
                UpdateText.TurnAutoUpdateOff, UpdateText.TurnUpdateCheckOn, UpdateText.TurnUpdateCheckOff,
                UpdateText.NothingWaiting })
                yield return l;
            // Review of D-084, M11: the most-seen badge line, both F1 rows and the turned-off label.
            using (var w = new VamWorld())
            {
                w.Bridge.Config.Stub_Values["bridge.enabled"] = false;
                w.Bridge.T_Awake();
                foreach (string key in new[] { "setup.openAutomatically", "setup.statusBadge" })
                    yield return w.Bridge.Config.Stub_Descriptions[key].Description;
                GUILayout.Stub_Reset();
                w.Bridge.T_DrawSetupSetting();      // `enabled` is off: the turned-off label
                foreach (string l in GUILayout.Stub_Labels) yield return l;
                w.Bridge.T_ClearDisabled();
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_NoteConnectFailed();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                foreach (string l in GUI.Stub_Labels) yield return l;
            }
        }

        [Fact]
        public void NO_SENTENCE_SAYS_vam_mcp_OUTSIDE_A_COMMAND()
        {
            int n = 0;
            foreach (string p in Prose())
            {
                if (p == null) continue;
                n++;
                string words = Regex.Replace(p, "`[^`]*`|vam\\.mcp\\.bridge\\.cfg", "");
                Assert.DoesNotContain("vam-mcp", words);
                // Our words, not theirs: the other part is "the VaM MCP server".
                Assert.DoesNotMatch(@"\bhub\b|\bhalf\b|\bhalves\b", words);
            }
            Assert.True(n > 25, "vacuous: only " + n + " strings");
        }

        [Fact]
        public void THE_LOG_TEXT_AND_THE_BADGE_LEAD_WITH_VaM_MCP()
        {
            SetupMessage m = SetupText.For(SetupState.NoHub, null, "1", 8760);
            Assert.StartsWith("VaM MCP: " + m.Title, m.AsText());
        }

        [Fact]
        public void THE_PANEL_IS_A_WINDOW_so_it_drags_and_stacks_above_F1()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_NoteConnectFailed();
                w.Bridge.T_ObserveSetupAt(0);
                w.Bridge.T_ObserveSetupAt(SetupPanel.HoldMs);
                GUILayout.Stub_Reset();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Equal(1, GUILayout.Stub_WindowCalls);
                Assert.Empty(GUI.Stub_Labels);   // and no badge under it
            }
        }

        [Fact]
        public void THE_FILLS_ARE_OPAQUE_and_the_window_and_badge_use_them()
        {
            // Live, 2026-12-04: at 0.97 VaM's Hub panel still showed through the text.
            Assert.Equal(1f, VamMcpBridge.PanelFill.a);
            Assert.Equal(1f, VamMcpBridge.CodeFill.a);
            using (var w = new VamWorld())
            {
                Opened(w);
                Assert.Equal(VamMcpBridge.PanelFill, w.Bridge.T_WindowFill);
                Assert.Equal(VamMcpBridge.PanelFill, w.Bridge.T_BadgeFill);
            }
        }

        static void Opened(VamWorld w)
        {
            w.Bridge.T_SetConnected(false);
            w.Bridge.T_NoteConnectFailed();
            w.Bridge.T_ObserveSetupAt(0);
            w.Bridge.T_ObserveSetupAt(SetupPanel.HoldMs);
            GUILayout.Stub_Reset();
            GUI.Stub_Reset();
            w.Bridge.T_OnGUI();
        }

        static float ScrollHeight()
        {
            Assert.NotNull(GUILayout.Stub_ScrollOptions);
            foreach (GUILayoutOption o in GUILayout.Stub_ScrollOptions)
                if (o.Stub_Kind == "Height") return o.Stub_Value;
            throw new Xunit.Sdk.XunitException("the text area asks for no height");
        }

        [Fact]
        public void THE_TEXT_AREA_ASKS_FOR_THE_HEIGHT_OF_ITS_TEXT()
        {
            // Review of D-084, C1 (checked in VaM's IMGUI IL): a scroll view with only a MaxHeight
            // lays out at most 32 px tall, and a window fed back its own height stays at its
            // minimum. Without an explicit height the window opened as a one-line strip.
            using (var w = new VamWorld())
            {
                Opened(w);
                float fs = System.Math.Max(14, Screen.height / 54);
                float h = ScrollHeight();
                Assert.True(h > fs * 1.6f * 8, "the text area is " + h + " px: not the text's height");
                Assert.True(h <= Screen.height * 0.6f + 0.01f);
            }
        }

        [Fact]
        public void A_SHORT_SCREEN_SCROLLS_THE_TEXT_within_60_percent()
        {
            using (var w = new VamWorld())
            {
                Screen.height = 200;   // the world puts it back
                Opened(w);
                Assert.Equal(200 * 0.6f, ScrollHeight(), 2);
            }
        }

        // Live, 2026-12-04: clicking Close also clicked the Scene Browser thumbnail under it, and VaM
        // loaded that scene. IMGUI does not stop VaM's uGUI from seeing the same click. Configuration
        // Manager (F1) avoids it by calling Input.ResetInputAxes() from OnGUI while the mouse is over its
        // window (its IL, 2026-12-04); the setup window and the badge do the same.
        static void MouseAtGui(float x, float y)
        {
            Input.Stub_MousePosition = new Vector3(x, Screen.height - y, 0f);
        }

        // A click, as Input sees it while the button is down.
        static void ClickAtGui(float x, float y)
        {
            MouseAtGui(x, y);
            Input.Stub_Held[0] = true;
        }

        // Review of the fix (2026-12-04): resetting input on every pass the mouse merely rests over
        // the window or badge also dropped VaM's held keys (WASD) and wheel zoom; with the badge on
        // Always, that is the top-left corner all evening. Only a mouse press, release or wheel there
        // is kept from VaM.
        [Fact]
        public void HOVERING_OVER_THE_WINDOW_OR_BADGE_LEAVES_VAMS_INPUT_ALONE()
        {
            using (var w = new VamWorld())
            {
                Opened(w);
                Rect r = GUILayout.Stub_WindowRects[GUILayout.Stub_WindowRects.Count - 1];
                MouseAtGui(r.x + 40f, Screen.height * 0.12f + 40f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.Equal(0, Input.Stub_ResetCalls);
            }
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Rect fill = GUI.Stub_BoxRects[0];
                MouseAtGui(fill.x + 4f, fill.y + 4f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.Equal(0, Input.Stub_ResetCalls);
            }
        }

        [Fact]
        public void A_RELEASE_A_RIGHT_BUTTON_OR_A_WHEEL_OVER_THE_WINDOW_STAYS_OURS()
        {
            using (var w = new VamWorld())
            {
                Opened(w);
                Rect r = GUILayout.Stub_WindowRects[GUILayout.Stub_WindowRects.Count - 1];
                MouseAtGui(r.x + 40f, Screen.height * 0.12f + 40f);

                Input.Stub_Released[0] = true;
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.True(Input.Stub_ResetCalls > 0, "a release over the window reaches VaM");
                Input.Stub_Released[0] = false;

                Input.Stub_Held[1] = true;
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.True(Input.Stub_ResetCalls > 0, "a right-button press over the window reaches VaM");
                Input.Stub_Held[1] = false;

                Input.Stub_ScrollDelta = new Vector2(0f, 1f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.True(Input.Stub_ResetCalls > 0, "the wheel over the window zooms VaM's camera");
            }
        }

        [Fact]
        public void A_CLICK_ON_THE_WINDOW_DOES_NOT_REACH_VAMS_UI()
        {
            using (var w = new VamWorld())
            {
                Opened(w);                          // the window now has its laid-out rect
                Rect r = GUILayout.Stub_WindowRects[GUILayout.Stub_WindowRects.Count - 1];
                ClickAtGui(r.x + 40f, Screen.height * 0.12f + 40f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.True(Input.Stub_ResetCalls > 0, "a click on the window reaches VaM's UI");
            }
        }

        [Fact]
        public void A_CLICK_BESIDE_THE_WINDOW_IS_VAMS()
        {
            using (var w = new VamWorld())
            {
                Opened(w);
                ClickAtGui(Screen.width - 20f, Screen.height - 20f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.Equal(0, Input.Stub_ResetCalls);
            }
        }

        [Fact]
        public void A_CLICK_ON_THE_BADGE_DOES_NOT_REACH_VAMS_UI_and_one_beside_it_does()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Rect fill = GUI.Stub_BoxRects[0];
                ClickAtGui(fill.x + 4f, fill.y + 4f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.True(Input.Stub_ResetCalls > 0, "a click on the badge reaches VaM's UI");

                ClickAtGui(fill.x + fill.width + 30f, fill.y + 4f);
                Input.Stub_ResetCalls = 0;
                w.Bridge.T_OnGUI();
                Assert.Equal(0, Input.Stub_ResetCalls);
            }
        }

        [Fact]
        public void A_SCREEN_MADE_SHORTER_REMEASURES_THE_TEXT()
        {
            // Review of D-084, M8: below 756 px the font size stops changing, so the styles are not
            // rebuilt; the text area must still follow the screen's height.
            using (var w = new VamWorld())
            {
                Opened(w);
                Screen.height = 200;   // the world puts it back
                GUILayout.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Equal(200 * 0.6f, ScrollHeight(), 2);
            }
        }

        [Fact]
        public void A_DRAG_STICKS_and_the_heading_is_the_handle()
        {
            using (var w = new VamWorld())
            {
                Opened(w);
                Assert.True(GUI.Stub_DragCalls > 0, "nothing drags the window");
                GUILayout.Stub_WindowMoveTo = new Rect(300f, 200f, 0f, 0f);
                w.Bridge.T_OnGUI();                       // the user drags it
                GUILayout.Stub_WindowMoveTo = null;
                w.Bridge.T_OnGUI();
                Rect last = GUILayout.Stub_WindowRects[GUILayout.Stub_WindowRects.Count - 1];
                Assert.Equal(300f, last.x);
                Assert.Equal(200f, last.y);
            }
        }

        [Fact]
        public void A_NEWLY_SHOWN_WINDOW_COMES_TO_THE_FRONT_once()
        {
            // Review of D-084, M9: "Open setup screen" is clicked in F1's window, which keeps focus;
            // the setup window must not open behind it.
            using (var w = new VamWorld())
            {
                Opened(w);
                w.Bridge.T_OnGUI();
                w.Bridge.T_OnGUI();
                Assert.Equal(1, GUI.Stub_BroughtToFront.Count);
                w.Bridge.T_Setup.Close();
                w.Bridge.T_OnGUI();
                w.Bridge.T_Setup.Reopen();
                w.Bridge.T_OnGUI();
                Assert.Equal(2, GUI.Stub_BroughtToFront.Count);
            }
        }

        [Fact]
        public void THE_BADGE_CLIPS_ITS_TEXT_to_its_fill()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_NoteConnectFailed();
                w.Bridge.T_OnGUI();
                Assert.Equal(TextClipping.Clip, w.Bridge.T_BadgeClipping);
            }
        }

        [Fact]
        public void THE_CONNECTING_BADGE_MATCHES_THE_PANELS_WORD()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);    // not dialled yet: Unknown
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.StartsWith("VaM MCP: Connecting (checking every ", GUI.Stub_Labels[0]);
                Assert.Equal("Connecting", SetupText.OnRequest(SetupState.Unknown).Title);
            }
        }

        [Fact]
        public void A_REFUSAL_SAYS_THE_LINK_WAS_REFUSED_not_that_the_server_is_an_impostor()
        {
            // Review of D-084, I2: the common refusal is the server turning the plugin away (a token
            // or release mismatch); the text must be true of both cases.
            SetupMessage m = SetupText.For(SetupState.Refused, null, "1", 8760);
            Assert.Contains("Something answered on port 8760, but the link was refused.", m.Body);
            Assert.DoesNotContain("prove", m.Body);
        }

        [Fact]
        public void EACH_F1_ROW_SAYS_WHAT_THE_OTHER_ONE_CHANGES()
        {
            // Review of D-084, M4: with both Off nothing shows in game, and each row must say so.
            using (var w = new VamWorld())
            {
                w.Bridge.Config.Stub_Values["bridge.enabled"] = false;
                w.Bridge.T_Awake();
                string open = w.Bridge.Config.Stub_Descriptions["setup.openAutomatically"].Description;
                string badge = w.Bridge.Config.Stub_Descriptions["setup.statusBadge"].Description;
                Assert.Contains("Status badge", open);
                Assert.Contains("Open setup screen", badge);
                Assert.Contains("message log", badge);
            }
        }

        [Fact]
        public void THE_BADGE_SITS_ON_A_SOLID_FILL()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_NoteConnectFailed();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Single(GUI.Stub_BoxRects);
                Rect fill = GUI.Stub_BoxRects[0];
                Rect text = GUI.Stub_LabelRects[0];
                Assert.True(fill.x <= text.x && fill.x + fill.width >= text.x + text.width, "text overhangs");
                Assert.True(fill.y <= text.y && fill.y + fill.height >= text.y + text.height, "text overhangs");
            }
        }
    }
}
