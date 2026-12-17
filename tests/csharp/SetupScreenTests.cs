// Spec 9b: the in-VaM setup screen. Someone who installed only the VaM half used to get one line,
// "vam-mcp: waiting for the hub", and nothing about what vam-mcp is, what is missing or how to get
// it. The bridge already tells the link states apart; these tests pin what each one SAYS, when the
// panel opens and closes, and the three things a user can do from it (copy a command, check again,
// reopen it).
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class SetupScreenTests
    {
        const string Token = "the-shared-secret";
        const string OurNonce = "0123456789abcdef0123456789abcdef";
        // Fresh-install test 2026-12-04, finding 2: the plugin ships only in the release zip, whose
        // own Python runs these from the VaM folder. `vam-mcp` is not on PyPI, so uvx found nothing.
        const string Zip = @"vam-mcp\python\python.exe vam-mcp\boot.py ";
        const string Connect = Zip + "connect claude-code";
        const int Hold = SetupPanel.HoldMs;

        static Frame F(string type, JSONNode payload) { return new Frame(type, null, payload); }

        static JSONClass Ack(string proof, string protocol = "1")
        {
            var p = new JSONClass();
            p["role"] = "hub";
            p["protocol"] = protocol;
            p["proof"] = proof;
            return p;
        }

        static VamMcpBridge.HubTrust Fresh() { return new VamMcpBridge.HubTrust(Token, OurNonce); }

        static VamMcpBridge.HubTrust Verified(VamMcpBridge b)
        {
            var trust = Fresh();
            b.T_BeginLink(trust);   // what the read loop does before the first frame (wave B, M1)
            b.T_HandleHubFrame(trust, F(FrameType.Handshake, Ack(VamMcpBridge.ProveToken(Token, OurNonce))));
            Assert.True(trust.Verified);
            return trust;
        }

        static JSONClass Sessions(string value)
        {
            var p = new JSONClass();
            if (value != null) p["aiSessions"] = value;
            return p;
        }

        /// <summary>Observe the current state, then again once it has held long enough to count.</summary>
        static void Held(VamWorld w)
        {
            w.Bridge.T_ObserveSetupAt(0);
            w.Bridge.T_ObserveSetupAt(Hold);
        }

        // --- what the bridge can tell, mapped to a state ------------------------------------------

        [Fact]
        public void BEFORE_THE_FIRST_ATTEMPT_the_state_is_unknown_so_nothing_flashes_at_startup()
        {
            using (var w = new VamWorld())
                Assert.Equal(SetupState.Unknown, w.Bridge.T_SetupState());
        }

        [Fact]
        public void NOTHING_ANSWERING_is_no_hub()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_NoteConnectFailed();
                Assert.Equal(SetupState.NoHub, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_FAILED_CONNECT_clears_the_refusal_line_and_reads_as_no_hub()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ReportRefusal(Fresh(), false);
                w.Bridge.T_AfterConnectFailure("refused");
                Assert.Null(w.Bridge.T_LinkRefusal);
                Assert.Equal(SetupState.NoHub, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_HUB_THAT_HUNG_UP_ON_US_is_a_mismatch()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ReportRefusal(Fresh(), false);
                Assert.Equal(SetupState.Refused, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_HUB_THAT_DID_NOT_PROVE_ITSELF_is_a_mismatch_too()
        {
            using (var w = new VamWorld())
            {
                var trust = Fresh();
                trust.Judge(F(FrameType.Handshake, Ack("not-the-proof")));
                w.Bridge.T_ReportRefusal(trust, true);
                Assert.Equal(SetupState.Refused, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_HUB_ON_ANOTHER_PROTOCOL_is_skew()
        {
            using (var w = new VamWorld())
            {
                var trust = Fresh();
                trust.Judge(F(FrameType.Handshake, Ack("whatever", "3")));
                w.Bridge.T_ReportRefusal(trust, true);
                Assert.Equal(SetupState.Skew, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void LINKED_WITH_NO_AI_SESSION_is_no_ai_app()
        {
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("0")));
                Assert.Equal(SetupState.NoAiApp, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void LINKED_WITH_AN_AI_SESSION_needs_no_help()
        {
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("2")));
                Assert.Equal(SetupState.Linked, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_HUB_THAT_NEVER_SAYS_the_count_an_older_hub_counts_as_linked()
        {
            // An older hub sends no count. Telling its user "no AI app" would be a false alarm.
            using (var w = new VamWorld())
            {
                Verified(w.Bridge);
                Assert.Equal(SetupState.Linked, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_VERIFIED_LINK_CLEARS_AN_EARLIER_REFUSAL()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ReportRefusal(Fresh(), false);
                Verified(w.Bridge);
                Assert.Equal(SetupState.Linked, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void A_LINK_THAT_ENDS_after_a_refusal_then_a_good_link_is_not_a_stale_mismatch()
        {
            // Refused once, then a good link, then that link drops: the next screen is about the hub
            // being gone, not the refusal from before the good link.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ReportRefusal(Fresh(), false);
                Verified(w.Bridge);
                w.Bridge.T_LinkEnded();
                Assert.Equal(SetupState.NoHub, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void THE_HUB_GOING_AWAY_after_a_refusal_is_no_hub_not_a_stale_mismatch()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ReportRefusal(Fresh(), false);
                w.Bridge.T_NoteConnectFailed();
                Assert.Equal(SetupState.NoHub, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void THE_LINK_ENDING_forgets_the_count_and_the_verification()
        {
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("0")));
                w.Bridge.T_LinkEnded();
                w.Bridge.T_NoteConnectFailed();
                Assert.Equal(SetupState.NoHub, w.Bridge.T_SetupState());
                Assert.Equal(-1, w.Bridge.T_AiSessions);
            }
        }

        // --- the hub's count, as it arrives ------------------------------------------------------

        [Fact]
        public void THE_HUBS_COUNT_FRAME_from_the_wire_fixture_is_read()
        {
            // tests/fixtures/wire/hub-status.json is written by the hub's own encoder, so a field
            // renamed on either side fails here or in tests/test_hub_status.py.
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeat"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, frames[0]);
                Assert.Equal(2, w.Bridge.T_AiSessions);
            }
        }

        [Fact]
        public void A_COUNT_BEFORE_THE_HUB_PROVED_ITSELF_drops_the_link_and_is_not_believed()
        {
            using (var w = new VamWorld())
            {
                Assert.Equal(
                    VamMcpBridge.FrameAction.DropLink,
                    w.Bridge.T_HandleHubFrame(Fresh(), F(FrameType.Heartbeat, Sessions("0"))));
                Assert.Equal(-1, w.Bridge.T_AiSessions);
            }
        }

        [Theory]
        [InlineData("x")]
        [InlineData("-1")]
        [InlineData("1.5")]
        [InlineData(null)]
        public void A_MALFORMED_COUNT_changes_nothing(string value)
        {
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("3")));
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions(value)));
                Assert.Equal(3, w.Bridge.T_AiSessions);
            }
        }

        [Fact]
        public void A_REQUEST_after_verification_is_still_dispatched()
        {
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                Assert.Equal(
                    VamMcpBridge.FrameAction.Dispatch,
                    w.Bridge.T_HandleHubFrame(trust, new Frame(FrameType.Request, "r1", new JSONClass())));
            }
        }

        // --- what each state says ---------------------------------------------------------------

        [Theory]
        [InlineData(SetupState.NoHub, "Waiting for your AI app", Connect)]
        [InlineData(SetupState.Refused, "do not match", Zip + "doctor")]
        [InlineData(SetupState.Refused, "do not match", Zip + "hub status")]
        [InlineData(SetupState.NoAiApp, "No AI app", Connect)]
        public void EACH_STATE_SAYS_WHAT_IS_WRONG_AND_GIVES_THE_COMMAND(
            SetupState state, string inTitle, string command)
        {
            SetupMessage m = SetupText.For(state, null, "1", 8760);
            Assert.Contains(inTitle, m.Title);
            Assert.NotEmpty(m.Body);
            Assert.Contains(m.Steps, s => s.Copy == command);
        }

        [Fact]
        public void EVERY_COMMAND_RUNS_FROM_THE_VAM_FOLDER_AND_THE_STEPS_SAY_SO()
        {
            // The zip's Python is a durable interpreter, so `connect` needs no --via; the paths
            // are relative, so each step has to tell the person where to open the terminal.
            var screens = new[]
            {
                SetupText.For(SetupState.NoHub, null, "1", 8760),
                SetupText.For(SetupState.Refused, null, "1", 8760),
                SetupText.For(SetupState.NoAiApp, null, "1", 8760),
                SetupText.OnRequest(SetupState.Linked),
            };
            foreach (SetupMessage m in screens)
                foreach (SetupStep step in m.Steps)
                    if (step.Copy != null)
                    {
                        Assert.StartsWith(Zip, step.Copy);
                        Assert.DoesNotContain("uvx", step.Copy);
                        Assert.Contains("VaM folder", step.Text);
                    }
        }

        [Fact]
        public void A_MISMATCH_NAMES_THE_PORT_AND_THAT_ANOTHER_PROGRAM_LOOKS_THE_SAME()
        {
            SetupMessage m = SetupText.For(SetupState.Refused, null, "1", 8761);
            Assert.Contains("answered on port 8761", m.Body);
            Assert.Contains("Another program", m.Body);
            Assert.Contains(m.Steps, s => s.Text.Contains("restart your AI app and VaM"));
        }

        [Fact]
        public void NO_HUB_SAYS_THE_PLUGIN_IS_INSTALLED_AND_THE_SERVER_IS_NOT_RUNNING()
        {
            SetupMessage m = SetupText.For(SetupState.NoHub, null, "1", 8760);
            Assert.Contains("plugin is installed", m.Body);
            Assert.Contains("server that your AI app starts", m.Body);
            Assert.Contains(m.Steps, s => s.Text.Contains("Claude Desktop")
                && s.Text.Contains(".mcpb") && s.Text.Contains("Settings > Desktop app > Extensions"));
        }

        [Theory]
        [InlineData("2", "1", "This plugin is the older one")]
        [InlineData("1", "2", "The server is the older one")]
        [InlineData("1.10", "1.9", "This plugin is the older one")]
        public void SKEW_NAMES_THE_OLDER_PART(string hub, string ours, string expected)
        {
            SetupMessage m = SetupText.For(SetupState.Skew, hub, ours, 8760);
            Assert.Contains("different versions", m.Title);
            Assert.Contains(hub, m.Body);
            Assert.Contains(ours, m.Body);
            Assert.Contains(m.Steps, s => s.Text.Contains(expected));
        }

        [Fact]
        public void SKEW_WITH_NO_VERSION_TO_COMPARE_says_update_whichever_is_older()
        {
            SetupMessage m = SetupText.For(SetupState.Skew, null, "1", 8760);
            Assert.Contains(m.Steps, s => s.Text.Contains("whichever is older"));
        }

        [Fact]
        public void ONLY_THE_UNLINKED_STATES_OFFER_CHECK_AGAIN()
        {
            Assert.True(SetupText.For(SetupState.NoHub, null, "1", 8760).CanRetry);
            Assert.True(SetupText.For(SetupState.Refused, null, "1", 8760).CanRetry);
            Assert.True(SetupText.For(SetupState.Skew, "2", "1", 8760).CanRetry);
            Assert.False(SetupText.For(SetupState.NoAiApp, null, "1", 8760).CanRetry);
        }

        [Fact]
        public void A_WORKING_LINK_HAS_NO_SCREEN()
        {
            Assert.Null(SetupText.For(SetupState.Linked, null, "1", 8760));
            Assert.Null(SetupText.For(SetupState.Unknown, null, "1", 8760));
        }

        [Fact]
        public void EVERY_SCREEN_IS_ASCII_so_VaMs_font_can_draw_it()
        {
            foreach (SetupState s in new[] { SetupState.NoHub, SetupState.Refused, SetupState.Skew, SetupState.NoAiApp })
            {
                SetupMessage m = SetupText.For(s, "2", "1", 8760);
                AssertAscii(m.Title);
                AssertAscii(m.Body);
                foreach (SetupStep step in m.Steps)
                {
                    AssertAscii(step.Text);
                    if (step.Copy != null) AssertAscii(step.Copy);
                }
            }
        }

        // --- when the panel opens and closes ------------------------------------------------------

        static SetupPanel HeldOn(SetupState s)
        {
            var p = new SetupPanel();
            p.Observe(s, 0);
            p.Observe(s, Hold);
            return p;
        }

        [Fact]
        public void IT_OPENS_ONCE_A_STATE_THAT_NEEDS_HELP_HAS_HELD()
        {
            Assert.True(HeldOn(SetupState.NoHub).IsOpen);
        }

        [Fact]
        public void A_MOMENTARY_STATE_NEVER_OPENS_IT()
        {
            // A hub restart drops the count to 0 just before the link drops; a fresh daemon says 0
            // before the session that spawned it attaches. Neither should pop the panel.
            var p = new SetupPanel();
            p.Observe(SetupState.NoAiApp, 0);
            p.Observe(SetupState.NoAiApp, Hold - 1);
            p.Observe(SetupState.Linked, Hold);
            p.Observe(SetupState.Linked, 2 * Hold);
            Assert.False(p.IsOpen);
            Assert.Equal(SetupState.Linked, p.State);
        }

        [Fact]
        public void THE_HOLD_RESTARTS_WHEN_THE_STATE_FLICKERS()
        {
            var p = new SetupPanel();
            p.Observe(SetupState.NoHub, 0);
            p.Observe(SetupState.Linked, 100);
            p.Observe(SetupState.NoHub, 200);
            p.Observe(SetupState.NoHub, Hold);
            Assert.False(p.IsOpen);
            p.Observe(SetupState.NoHub, 200 + Hold);
            Assert.True(p.IsOpen);
        }

        [Fact]
        public void THE_HOLD_SURVIVES_THE_TICK_COUNTER_WRAPPING()
        {
            var p = new SetupPanel();
            p.Observe(SetupState.NoHub, int.MaxValue - 10);
            p.Observe(SetupState.NoHub, int.MaxValue - 5);   // 5 ms in: not yet
            Assert.False(p.IsOpen);
            p.Observe(SetupState.NoHub, unchecked(int.MaxValue - 10 + Hold));
            Assert.True(p.IsOpen);
        }

        [Fact]
        public void COMMITTING_A_HELP_STATE_says_so_ONCE()
        {
            var p = new SetupPanel();
            Assert.False(p.Observe(SetupState.NoHub, 0));
            Assert.True(p.Observe(SetupState.NoHub, Hold));
            Assert.False(p.Observe(SetupState.NoHub, 2 * Hold));
        }

        [Fact]
        public void A_CLOSED_PANEL_STAYS_CLOSED_WHILE_THE_STATE_HOLDS()
        {
            var p = HeldOn(SetupState.NoHub);
            p.Close();
            p.Observe(SetupState.NoHub, 2 * Hold);
            Assert.False(p.IsOpen);
        }

        [Fact]
        public void A_NEW_STATE_OPENS_IT_AGAIN()
        {
            var p = HeldOn(SetupState.NoHub);
            p.Close();
            p.Observe(SetupState.Refused, 2 * Hold);
            p.Observe(SetupState.Refused, 3 * Hold);
            Assert.True(p.IsOpen);
        }

        [Fact]
        public void A_STATE_THE_USER_ALREADY_CLOSED_does_not_reopen_on_its_own()
        {
            // A hub that comes and goes would otherwise put the same screen back every time.
            var p = HeldOn(SetupState.NoHub);
            p.Close();
            p.Observe(SetupState.Linked, 2 * Hold);
            p.Observe(SetupState.Linked, 3 * Hold);
            p.Observe(SetupState.NoHub, 4 * Hold);
            p.Observe(SetupState.NoHub, 5 * Hold);
            Assert.False(p.IsOpen);
        }

        [Fact]
        public void A_WORKING_LINK_CLOSES_IT()
        {
            var p = HeldOn(SetupState.NoAiApp);
            p.Observe(SetupState.Linked, 2 * Hold);
            p.Observe(SetupState.Linked, 3 * Hold);
            Assert.False(p.IsOpen);
        }

        [Fact]
        public void REOPEN_brings_it_back_in_a_state_that_needs_help()
        {
            var p = HeldOn(SetupState.NoHub);
            p.Close();
            p.Reopen();
            Assert.True(p.IsOpen);
        }

        [Fact]
        public void REOPEN_does_nothing_when_nothing_is_wrong()
        {
            var p = HeldOn(SetupState.Linked);
            p.Reopen();
            Assert.False(p.IsOpen);
        }

        [Fact]
        public void WITH_AUTOMATIC_OPENING_OFF_it_never_opens_on_its_own_but_reopen_works()
        {
            var p = new SetupPanel();
            p.AutoOpen = false;
            p.Observe(SetupState.NoHub, 0);
            p.Observe(SetupState.NoHub, Hold);
            Assert.False(p.IsOpen);
            p.Reopen();
            Assert.True(p.IsOpen);
        }

        [Fact]
        public void THE_SETTING_REACHES_THE_PANEL_EACH_FRAME()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetSetupAutoOpen(false);
                w.Bridge.T_NoteConnectFailed();
                Held(w);
                Assert.Equal(SetupState.NoHub, w.Bridge.T_Setup.State);
                Assert.False(w.Bridge.T_Setup.IsOpen);
            }
        }

        [Fact]
        public void A_REAL_FRAME_FOLLOWS_THE_STATE()
        {
            // Update is what Unity calls; a panel that only a test-only entry point could open would
            // never open in VaM.
            using (var w = new VamWorld())
            {
                int[] now = { 0 };
                w.Bridge.T_SetClock(delegate { return now[0]; });
                w.Bridge.T_NoteConnectFailed();
                w.Bridge.T_UpdateForReal();
                now[0] = Hold;
                w.Bridge.T_UpdateForReal();
                Assert.Equal(SetupState.NoHub, w.Bridge.T_Setup.State);
                Assert.True(w.Bridge.T_Setup.IsOpen);
            }
        }

        [Fact]
        public void NOTHING_IS_OBSERVED_BEFORE_VAM_IS_UP()
        {
            // Before SuperController exists, LogMessage goes to Unity's own log, which no VaM user
            // reads, and the one write for the state would be spent there.
            using (var w = new VamWorld())
            {
                SuperController.Stub_LoggedMessages.Clear();
                SuperController sc = SuperController.singleton;
                w.Bridge.T_NoteConnectFailed();
                try
                {
                    SuperController.singleton = null;
                    Held(w);
                    Assert.Equal(SetupState.Unknown, w.Bridge.T_Setup.State);
                }
                finally
                {
                    SuperController.singleton = sc;
                }
                w.Bridge.T_ObserveSetupAt(10 * Hold);
                w.Bridge.T_ObserveSetupAt(11 * Hold);
                Assert.Single(SuperController.Stub_LoggedMessages);
            }
        }

        // --- VR: the same words in VaM's own message log ------------------------------------------

        [Fact]
        public void ENTERING_A_STATE_THAT_NEEDS_HELP_writes_it_to_VaMs_message_log_ONCE()
        {
            // IMGUI draws on the desktop window only, never in a headset. VaM's message log is its own
            // panel and is visible in VR, so the same words go there -- once per state change, not
            // every frame.
            using (var w = new VamWorld())
            {
                SuperController.Stub_LoggedMessages.Clear();
                w.Bridge.T_NoteConnectFailed();
                Held(w);
                w.Bridge.T_ObserveSetupAt(2 * Hold);
                Assert.Single(SuperController.Stub_LoggedMessages);
                Assert.Contains("not running", SuperController.Stub_LoggedMessages[0]);
                Assert.Contains(Connect, SuperController.Stub_LoggedMessages[0]);
            }
        }

        [Fact]
        public void A_MOMENTARY_STATE_writes_nothing_to_the_message_log()
        {
            using (var w = new VamWorld())
            {
                SuperController.Stub_LoggedMessages.Clear();
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("0")));
                w.Bridge.T_ObserveSetupAt(0);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("1")));
                w.Bridge.T_ObserveSetupAt(Hold);
                Assert.Empty(SuperController.Stub_LoggedMessages);
            }
        }

        [Fact]
        public void A_WORKING_LINK_writes_nothing_to_the_message_log()
        {
            using (var w = new VamWorld())
            {
                SuperController.Stub_LoggedMessages.Clear();
                Verified(w.Bridge);
                Held(w);
                Assert.Empty(SuperController.Stub_LoggedMessages);
            }
        }

        [Fact]
        public void THE_MESSAGE_LOG_IS_WRITTEN_EVEN_WITH_AUTOMATIC_OPENING_OFF()
        {
            // The setting is about a panel appearing over the game, not about the user being told.
            using (var w = new VamWorld())
            {
                SuperController.Stub_LoggedMessages.Clear();
                w.Bridge.T_SetSetupAutoOpen(false);
                w.Bridge.T_NoteConnectFailed();
                Held(w);
                Assert.Single(SuperController.Stub_LoggedMessages);
            }
        }

        // --- the buttons and the retry wait --------------------------------------------------------

        [Fact]
        public void CHECK_AGAIN_RESETS_THE_BACK_OFF_AND_WAKES_THE_RETRY()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetReconnectDelayMs(30000);
                w.Bridge.T_CheckAgain();
                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
                Assert.True(w.Bridge.T_RetryWoken());
            }
        }

        [Fact]
        public void A_WAIT_CUT_SHORT_BY_CHECK_AGAIN_does_not_double_the_delay()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetReconnectDelayMs(30000);
                w.Bridge.T_CheckAgain();
                w.Bridge.T_WaitBeforeRetry();   // returns at once: the press woke it
                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
            }
        }

        [Fact]
        public void A_BRIDGE_THE_USER_DISABLED_DRAWS_NOTHING()
        {
            // Final review 2026-11-18: with `bridge / enabled` off nothing dials, so the line said
            // "waiting for the hub (retrying every 2s)" forever about a retry that never happens.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                w.Bridge.T_SetDisabled();
                w.Bridge.T_OnGUI();
                Assert.Empty(GUI.Stub_Labels);
                Assert.Empty(GUILayout.Stub_Labels);
            }
        }

        [Fact]
        public void CHECK_AGAIN_RACING_THE_DOUBLING_is_not_overwritten_by_it()
        {
            // Final review 2026-11-18: the doubling read the delay and wrote it back; a "Check again"
            // landing between the two was overwritten by the doubled old value.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetReconnectDelayMs(16000);
                w.Bridge.T_SetRetryWaitForTest(1, w.Bridge.T_CheckAgain);
                w.Bridge.T_WaitBeforeRetry();
                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
            }
        }

        [Fact]
        public void A_WAIT_THAT_RUNS_OUT_doubles_the_delay()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetReconnectDelayMs(1);
                w.Bridge.T_WaitBeforeRetry();
                Assert.Equal(2, w.Bridge.T_ReconnectDelayMs);
            }
        }

        [Fact]
        public void SHUTDOWN_WAKES_THE_RETRY_WAIT()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_OnDestroy();
                Assert.True(w.Bridge.T_RetryWoken());
            }
        }

        // Final review 2026-11-18: the panel's message was cached on the state alone, so a second
        // skewed hub speaking a different protocol kept the first one's version on screen.
        [Fact]
        public void A_DIFFERENT_SKEWED_PROTOCOL_IN_THE_SAME_STATE_UPDATES_THE_TEXT()
        {
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                w.Bridge.T_SetSkew("2");
                Held(w);
                w.Bridge.T_OnGUI();
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains("protocol 2,"));

                w.Bridge.T_SetSkew("3");
                GUILayout.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains("protocol 3,"));
                Assert.DoesNotContain(GUILayout.Stub_Labels, l => l.Contains("protocol 2,"));
            }
        }

        // Final review 2026-11-18: OnGUI runs several times a frame with the CPU patch holding GC
        // off, so text it can build once is built once.
        [Fact]
        public void A_REDRAW_BUILDS_NO_NEW_TEXT_OR_LAYOUT_OPTIONS()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                w.Bridge.T_SetLinkRefusal("x");
                w.Bridge.T_OnGUI();
                var firstLayout = new List<string>(GUILayout.Stub_Labels);
                int widths = GUILayout.Stub_WidthCalls;

                GUILayout.Stub_Reset();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();

                Assert.Equal(firstLayout.Count, GUILayout.Stub_Labels.Count);
                for (int i = 0; i < firstLayout.Count; i++)
                    Assert.Same(firstLayout[i], GUILayout.Stub_Labels[i]);
                Assert.Empty(GUI.Stub_Labels);  // no badge under an open panel; A_REDRAW_REUSES_A_BUILT_STATUS_LINE covers it
                Assert.Equal(widths, GUILayout.Stub_WidthCalls);
            }
        }

        [Fact]
        public void A_REDRAW_REUSES_A_BUILT_STATUS_LINE()
        {
            // A skewed hub's line is its title plus a pointer to the log: built text, so built once.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetSkew("2");
                w.Bridge.T_OnGUI();
                string first = GUI.Stub_Labels[0];
                Assert.EndsWith("(details in VaM's log)", first);

                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Same(first, GUI.Stub_Labels[0]);
            }
        }

        // Final review 2026-11-18: IMGUI calls OnGUI for LAYOUT and then for each event, and the
        // controls must match. `_checking` and the link state are written by the connection thread,
        // so one flipping between the two passes made GUILayout ask for a control Layout never
        // recorded. The state is read once, on Layout.
        [Fact]
        public void CHECKING_FLIPPING_BETWEEN_LAYOUT_AND_REPAINT_DOES_NOT_CHANGE_THE_CONTROLS()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                Event.current.type = EventType.Layout;
                w.Bridge.T_OnGUI();
                w.Bridge.T_CheckAgain();   // the connection thread, between the passes

                GUILayout.Stub_Reset();
                Event.current.type = EventType.Repaint;
                w.Bridge.T_OnGUI();

                Assert.Contains("Check again", GUILayout.Stub_Buttons);
                Assert.DoesNotContain("Checking...", GUILayout.Stub_Labels);

                GUILayout.Stub_Reset();
                Event.current.type = EventType.Layout;   // the next frame sees it
                w.Bridge.T_OnGUI();
                Assert.Contains("Checking...", GUILayout.Stub_Labels);
            }
        }

        [Fact]
        public void A_LINK_COMING_UP_BETWEEN_LAYOUT_AND_REPAINT_KEEPS_THE_PANEL_FOR_THAT_FRAME()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                Event.current.type = EventType.Layout;
                w.Bridge.T_OnGUI();
                w.Bridge.T_SetConnected(true);
                w.Bridge.T_SetLinked(2);

                GUILayout.Stub_Reset();
                Event.current.type = EventType.Repaint;
                w.Bridge.T_OnGUI();
                Assert.Contains("Close", GUILayout.Stub_Buttons);

                GUILayout.Stub_Reset();
                Event.current.type = EventType.Layout;
                w.Bridge.T_OnGUI();
                Assert.Empty(GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void AFTER_CHECK_AGAIN_THE_PANEL_SAYS_CHECKING_until_an_outcome()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                w.Bridge.T_CheckAgain();
                w.Bridge.T_OnGUI();
                Assert.Contains("Checking...", GUILayout.Stub_Labels);
                Assert.DoesNotContain("Check again", GUILayout.Stub_Buttons);

                w.Bridge.T_NoteConnectFailed();
                GUILayout.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Contains("Check again", GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void COPY_PUTS_THE_EXACT_COMMAND_ON_THE_CLIPBOARD()
        {
            using (var w = new VamWorld())
            {
                var copied = new List<string>();
                w.Bridge.T_SetClipboardSink(copied.Add);
                OpenOn(w);

                GUILayout.Stub_Click = "Copy";
                w.Bridge.T_OnGUI();

                Assert.Equal(new[] { Connect }, copied.ToArray());
            }
        }

        [Fact]
        public void CLOSE_CLOSES_IT()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                GUILayout.Stub_Click = "Close";
                w.Bridge.T_OnGUI();
                Assert.False(w.Bridge.T_Setup.IsOpen);
            }
        }

        [Fact]
        public void CLOSE_AND_CHECK_AGAIN_ARE_THE_LAST_CONTROLS_Check_again_first()
        {
            // Redesign 2026-12-04: the text reads first and the actions follow it, Check again on the
            // left and Close on the right. The text scrolls above them (capped height), so a long
            // message still cannot push Close out of reach.
            using (var w = new VamWorld())
            {
                OpenOn(w);
                w.Bridge.T_OnGUI();
                int n = GUILayout.Stub_Buttons.Count;
                Assert.Equal("Check again", GUILayout.Stub_Buttons[n - 2]);
                Assert.Equal("Close", GUILayout.Stub_Buttons[n - 1]);
                Assert.Equal(VamMcpBridge.PanelHeading, GUILayout.Stub_Labels[0]);
            }
        }

        [Fact]
        public void THE_CHECK_AGAIN_BUTTON_IS_WIRED()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                w.Bridge.T_SetReconnectDelayMs(30000);
                GUILayout.Stub_Click = "Check again";
                w.Bridge.T_OnGUI();
                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
            }
        }

        [Fact]
        public void THE_STATUS_LINE_REOPENS_A_CLOSED_PANEL()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                w.Bridge.T_Setup.Close();
                GUI.Stub_Reset();
                GUI.Stub_Click = VamMcpBridge.DetailsLabel;
                w.Bridge.T_OnGUI();
                Assert.True(w.Bridge.T_Setup.IsOpen);
            }
        }

        [Fact]
        public void AN_OPEN_PANEL_DRAWS_ITS_TITLE_AND_STEPS()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                w.Bridge.T_OnGUI();
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains("not running"));
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains(Connect));
            }
        }

        [Fact]
        public void NO_AI_APP_IS_DRAWN_although_the_link_is_up()
        {
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                w.Bridge.T_SetConnected(true);   // the connection first, then its link (M3)
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("0")));
                Held(w);
                w.Bridge.T_OnGUI();
                Assert.Contains(GUILayout.Stub_Labels, l => l.Contains("No AI app"));
                Assert.Empty(GUI.Stub_Labels);  // the badge waits while the panel says it all
                w.Bridge.T_Setup.Close();
                w.Bridge.T_OnGUI();
                Assert.Contains("VaM MCP: No AI app is connected", GUI.Stub_Labels);
            }
        }

        [Fact]
        public void AN_AI_APP_ATTACHING_CLEARS_THE_SCREEN_AT_ONCE_before_the_hold()
        {
            // Its first screenshot must be clean: drawing follows the LIVE state, not the held one.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(true);   // the connection first, then its link (M3)
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("0")));
                Held(w);
                Assert.True(w.Bridge.T_Setup.IsOpen);

                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, Sessions("1")));
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                w.Bridge.T_OnGUI();

                Assert.Empty(GUI.Stub_Labels);
                Assert.Empty(GUI.Stub_Buttons);
                Assert.Empty(GUILayout.Stub_Labels);
                Assert.Empty(GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void IN_A_STATE_WITH_A_PANEL_THE_STATUS_LINE_IS_ITS_SHORT_TITLE()
        {
            // Live 2026-11-18: the long refusal sentence ran off the right edge of a 2560 px screen.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_ReportRefusal(Fresh(), false);
                Held(w);
                w.Bridge.T_Setup.Close();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Equal(new[] { "VaM MCP: The plugin and the server do not match (details in VaM's log)" }, GUI.Stub_Labels.ToArray());
            }
        }

        [Fact]
        public void THE_STATUS_LINE_FOLLOWS_THE_LIVE_STATE_during_the_hold()
        {
            // The panel waits out the hold; the one-line status does not need to. Without this, the
            // long refusal sentence (the thing that ran off-screen) showed for the first 3 s of every
            // refusal, and a linked VaM read "the two halves do not match" after a refusal.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_ReportRefusal(Fresh(), false);
                w.Bridge.T_ObserveSetupAt(0);       // not held yet
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Single(GUI.Stub_Labels);
                Assert.StartsWith("VaM MCP: The plugin and the server do not match", GUI.Stub_Labels[0]);
            }
        }

        [Fact]
        public void A_REFUSAL_LINE_POINTS_TO_VAMS_LOG_for_the_hubs_actual_reason()
        {
            // The panel's words are fixed; the hub's actual reason is in VaM's log (LogThrottled).
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_ReportRefusal(Fresh(), false);
                Held(w);
                w.Bridge.T_Setup.Close();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Assert.Equal("VaM MCP: The plugin and the server do not match (details in VaM's log)", GUI.Stub_Labels[0]);
            }
        }

        [Fact]
        public void THE_STATUS_LINE_AND_ITS_BUTTON_SIT_IN_THE_TOP_STRIP_clear_of_VaMs_bottom_toolbar()
        {
            // Live 2026-11-18, twice: at the bottom-left the line was drawn over VaM's own bar ("Use F1
            // Key" / "Toggle UI", ~2.6% of the height), and once a scene is loaded VaM's full toolbar
            // (VPB, Play/Edit Mode, the icon grid) takes ~15% there. VaM draws nothing of its own in
            // the top-left strip.
            int before = Screen.height;
            using (var w = new VamWorld())
            try
            {
                Screen.height = 1600;
                OpenOn(w);
                w.Bridge.T_Setup.Close();
                GUI.Stub_Reset();
                w.Bridge.T_OnGUI();
                Rect line = GUI.Stub_LabelRects[0];
                Assert.True(line.y >= 1600 * 0.02f, "status line under the very top edge");
                Assert.Equal(new[] { VamMcpBridge.DetailsLabel }, GUI.Stub_Buttons.ToArray());
                Rect button = GUI.Stub_ButtonRects[0];
                // Redesign 2026-12-04: one badge, the button on the same row, right of the text.
                Assert.True(button.x >= line.x + line.width, "the button overlaps the text");
                Assert.Equal(line.y, button.y);
                // The badge's opaque fill holds both, and ends above the panel (12% of the height).
                Rect fill = GUI.Stub_BoxRects[0];
                Assert.True(fill.x <= line.x && fill.x + fill.width >= button.x + button.width, "fill too narrow");
                Assert.True(fill.y + fill.height <= 1600 * 0.12f, "the badge reaches the panel");
            }
            finally
            {
                Screen.height = before;
            }
        }

        [Fact]
        public void NOTHING_IS_DRAWN_MID_CAPTURE_even_in_a_state_that_needs_help()
        {
            using (var w = new VamWorld())
            {
                OpenOn(w);
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                w.Bridge.T_SetCaptureBusy(true);
                w.Bridge.T_OnGUI();
                Assert.Empty(GUI.Stub_Labels);
                Assert.Empty(GUILayout.Stub_Labels);
            }
        }

        // --- 1.2 spec B1: the Update section ---------------------------------------------------

        const string Newer = "99.0.0";

        static JSONClass WithControls(string sessions, string auto, string check, string result)
        {
            var p = new JSONClass();
            p["aiSessions"] = sessions;
            p["latestRelease"] = Newer;
            p["updateState"] = "available";
            p["autoUpdate"] = auto;
            p["updateCheck"] = check;
            p["updateControls"] = "1";
            if (result != null) p["updateResult"] = result;
            return p;
        }

        /// <summary>Linked (an AI app attached), the setup screen asked for from F1.</summary>
        static VamMcpBridge.HubTrust AskedFor(VamWorld w, MemoryStream sent, JSONClass first)
        {
            w.Bridge.T_SetStream(sent);   // the connection first, then its link (M3)
            var trust = Verified(w.Bridge);
            w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, first));
            Redraw(w);   // a frame of the working link first: the F1 press comes after it
            w.Bridge.T_Setup.RequestOpen();
            return trust;
        }

        static void Redraw(VamWorld w)
        {
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
            Event.current.type = EventType.Layout;
            w.Bridge.T_OnGUI();
        }

        static void Press(VamWorld w, string label)
        {
            Redraw(w);
            Assert.Contains(label, GUILayout.Stub_Buttons);
            GUILayout.Stub_Click = label;
            w.Bridge.T_OnGUI();
            Assert.Null(GUILayout.Stub_Click);
        }

        static List<JSONNode> SentEvents(MemoryStream sent)
        {
            byte[] bytes = sent.ToArray();
            var payloads = new List<JSONNode>();
            foreach (Frame f in new FrameReader().Feed(bytes, bytes.Length)) payloads.Add(f.Payload);
            return payloads;
        }

        [Fact]
        public void The_setup_window_has_an_update_section_from_a_hub_that_offers_it()
        {
            using (var w = new VamWorld())
            {
                AskedFor(w, new MemoryStream(), WithControls("1", "true", "false", null));
                Redraw(w);
                Assert.Contains("Connected", GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.Short(UpdateText.Available, Newer), GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.CheckNowLabel, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.NotNowLabel, GUILayout.Stub_Buttons);
                // On, with the check off: it waits for the check (D-093).
                Assert.Contains(UpdateText.AutoUpdateWaits, GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.TurnAutoUpdateOff, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.UpdateCheckOff, GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.TurnUpdateCheckOn, GUILayout.Stub_Buttons);
                // The window's own actions stay last.
                Assert.Equal("Close", GUILayout.Stub_Buttons[GUILayout.Stub_Buttons.Count - 1]);
            }
        }

        [Fact]
        public void No_buttons_without_the_capability()
        {
            // Review Focus 4: a 1.0-1.1 hub logs an event it does not know as a traceback, so a
            // bridge sends `update_requested` only to a hub whose heartbeat said `updateControls`.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                var old = new JSONClass();
                old["aiSessions"] = "1";
                old["latestRelease"] = Newer;
                old["updateState"] = "available";
                old["autoUpdate"] = "true";   // a switch without the capability is not enough
                AskedFor(w, sent, old);
                Redraw(w);
                Assert.Contains("Connected", GUILayout.Stub_Labels);
                foreach (string label in new[] { UpdateText.UpdateNowLabel, UpdateText.CheckNowLabel,
                    UpdateText.NotNowLabel, UpdateText.TurnAutoUpdateOff, UpdateText.TurnAutoUpdateOn,
                    UpdateText.TurnUpdateCheckOff, UpdateText.TurnUpdateCheckOn })
                {
                    Assert.DoesNotContain(label, GUILayout.Stub_Buttons);
                    GUILayout.Stub_Click = label;
                    w.Bridge.T_OnGUI();
                    GUILayout.Stub_Click = null;
                }
                Assert.Equal(0, sent.Length);

                // The send path itself refuses, whatever calls it.
                Assert.False(w.Bridge.T_RequestUpdate(VamMcpBridge.UpdateModeApply, null, false));
                Assert.False(w.Bridge.T_RequestUpdate(VamMcpBridge.UpdateModeCheck, null, false));
                Assert.Equal(0, sent.Length);
            }
        }

        [Fact]
        public void A_link_that_ends_takes_the_controls_with_it()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                AskedFor(w, sent, WithControls("1", "true", "true", null));
                Assert.True(w.Bridge.T_RequestUpdate(VamMcpBridge.UpdateModeCheck, null, false));
                Assert.Single(SentEvents(sent));
                w.Bridge.T_LinkEnded();
                Assert.False(w.Bridge.T_RequestUpdate(VamMcpBridge.UpdateModeCheck, null, false));
                Assert.Single(SentEvents(sent));
            }
        }

        [Fact]
        public void Set_sends_the_setting_and_shows_env_override()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                var trust = AskedFor(w, sent, WithControls("1", "false", "true", null));
                Press(w, UpdateText.TurnAutoUpdateOn);
                Press(w, UpdateText.TurnUpdateCheckOff);
                Press(w, UpdateText.CheckNowLabel);
                List<JSONNode> frames = SentEvents(sent);
                Assert.Equal(3, frames.Count);
                Assert.Equal("update_requested", frames[0]["event"].Value);
                Assert.Equal("set", frames[0]["mode"].Value);
                Assert.Equal("auto_update", frames[0]["setting"].Value);
                Assert.Equal("true", frames[0]["on"].Value);
                Assert.Equal("set", frames[1]["mode"].Value);
                Assert.Equal("update_check", frames[1]["setting"].Value);
                Assert.Equal("false", frames[1]["on"].Value);
                Assert.Equal("check", frames[2]["mode"].Value);
                Assert.False(((JSONClass)frames[2]).HasKey("setting"));
                Assert.False(((JSONClass)frames[2]).HasKey("on"));

                // The hub refused: the environment sets that switch. Fixed words, which say how.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat,
                    WithControls("1", "false", "true", "env_override")));
                Redraw(w);
                string said = UpdateText.ResultText(UpdateText.EnvOverride);
                Assert.Contains(said, GUILayout.Stub_Labels);
                Assert.Contains("VAM_MCP_AUTO_UPDATE", said);
                Assert.Contains("VAM_MCP_UPDATE_CHECK", said);
                Assert.Contains(UpdateText.AutoUpdateOff, GUILayout.Stub_Labels);

                // Saved: the next heartbeat carries the switch as the hub now applies it.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat,
                    WithControls("1", "true", "true", "saved")));
                Redraw(w);
                Assert.Contains(UpdateText.ResultText(UpdateText.Saved), GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.AutoUpdateOn, GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.TurnAutoUpdateOff, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void Auto_update_on_with_the_check_off_says_it_waits_for_the_check()
        {
            // D-093: the hub sends auto_update as STORED. On with the daily check off, it installs
            // nothing until the check is back on: the line says so, instead of "install by
            // themselves" (wrong now) or "off" (wrong once the check is turned back on).
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                var trust = AskedFor(w, sent, WithControls("1", "true", "false", null));
                Redraw(w);
                Assert.Contains(UpdateText.AutoUpdateWaits, GUILayout.Stub_Labels);
                Assert.DoesNotContain(UpdateText.AutoUpdateOn, GUILayout.Stub_Labels);
                Assert.DoesNotContain(UpdateText.AutoUpdateOff, GUILayout.Stub_Labels);
                Assert.Contains("waits for the daily check", UpdateText.AutoUpdateWaits);
                Assert.Contains(UpdateText.UpdateCheckOff, GUILayout.Stub_Labels);
                // Its button still turns auto-update off (the stored value is on).
                Press(w, UpdateText.TurnAutoUpdateOff);
                List<JSONNode> frames = SentEvents(sent);
                Assert.Single(frames);
                Assert.Equal("auto_update", frames[0]["setting"].Value);
                Assert.Equal("false", frames[0]["on"].Value);
                // With the check on, the plain line again.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, WithControls("1", "true", "true", null)));
                Redraw(w);
                Assert.Contains(UpdateText.AutoUpdateOn, GUILayout.Stub_Labels);
                Assert.DoesNotContain(UpdateText.AutoUpdateWaits, GUILayout.Stub_Labels);
                // Off stays off, whatever the check says.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, WithControls("1", "false", "false", null)));
                Redraw(w);
                Assert.Contains(UpdateText.AutoUpdateOff, GUILayout.Stub_Labels);
                Assert.DoesNotContain(UpdateText.AutoUpdateWaits, GUILayout.Stub_Labels);
                // A check the hub did not state is not taken for off.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, WithControls("1", "true", "maybe", null)));
                Redraw(w);
                Assert.Contains(UpdateText.AutoUpdateOn, GUILayout.Stub_Labels);
            }
        }

        [Fact]
        public void Env_override_also_names_a_hub_an_older_version_started()
        {
            // Review minor 8: a hub a 1.1 proxy started has no VAM_MCP_FILE_KEYS, so every value
            // the file supplied reads as the environment's. The text names that case too.
            string said = UpdateText.ResultText(UpdateText.EnvOverride);
            Assert.Contains("or VaM MCP was started by an older version; restart your AI app", said);
            Assert.Contains("VAM_MCP_AUTO_UPDATE", said);
        }

        [Fact]
        public void A_switch_the_hub_did_not_state_is_not_drawn()
        {
            using (var w = new VamWorld())
            {
                AskedFor(w, new MemoryStream(), WithControls("1", "maybe", "true", null));
                Redraw(w);
                Assert.DoesNotContain(UpdateText.TurnAutoUpdateOn, GUILayout.Stub_Buttons);
                Assert.DoesNotContain(UpdateText.TurnAutoUpdateOff, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.TurnUpdateCheckOff, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void A_hub_that_could_not_read_its_switches_keeps_the_section_without_them()
        {
            // Task 8 review: the hub's own frame (heartbeatControlsUnread) when its switch read
            // failed before any read worked: the capability, the news, no switch values. The
            // section stays (Update, Check, Not now) and draws no switch it was not told.
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeatControlsUnread"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            JSONNode payload = frames[0].Payload;
            Assert.Equal("1", payload["updateControls"].Value);
            var keys = new List<string>();
            foreach (string k in ((JSONClass)payload).Keys) keys.Add(k);
            Assert.DoesNotContain("autoUpdate", keys);
            Assert.DoesNotContain("updateCheck", keys);
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);   // the connection first, then its link (M3)
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, frames[0]);
                Redraw(w);
                w.Bridge.T_Setup.RequestOpen();
                Redraw(w);
                Assert.Contains(UpdateText.SectionTitle, GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.CheckNowLabel, GUILayout.Stub_Buttons);
                foreach (string label in new[] { UpdateText.TurnAutoUpdateOff, UpdateText.TurnAutoUpdateOn,
                    UpdateText.TurnUpdateCheckOff, UpdateText.TurnUpdateCheckOn })
                    Assert.DoesNotContain(label, GUILayout.Stub_Buttons);
                foreach (string line in new[] { UpdateText.AutoUpdateOn, UpdateText.AutoUpdateOff,
                    UpdateText.UpdateCheckOn, UpdateText.UpdateCheckOff })
                    Assert.DoesNotContain(line, GUILayout.Stub_Labels);
                Press(w, UpdateText.CheckNowLabel);
                Assert.Single(SentEvents(sent));
            }
        }

        [Fact]
        public void The_setup_window_with_its_update_section_allocates_nothing_per_frame()
        {
            using (var w = new VamWorld())
            {
                AskedFor(w, new MemoryStream(), WithControls("1", "true", "true", "checked"));
                for (int i = 0; i < 3; i++) Redraw(w);
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                System.Action frame = w.Bridge.T_OnGUI;
                frame();
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                Assert.Equal(0, AllocProbe.Measure(frame));
            }
        }

        // --- D-094: the update-only link (1.2 spec C3, F3) ----------------------------------------
        //
        // A proven hub on another protocol links for updates only. VaM is shown as NOT connected
        // (no AI app can use it), the window names both protocols and says VaM can still take
        // updates, and only the update controls are live. Update is offered by version order
        // (spec F3: either way; a hub that cannot update itself answers hub_first), and "restart
        // VaM to finish" appears only once the hub reports the plugin staged.

        const string OtherProtocol = "77";
        //: Older than this bridge whatever it is released as (no version-pinned tests).
        const string Older = "0.0.1";
        const string RestartToFinish = "Restart VaM to finish";

        static JSONClass UpdateOnlyAck(string hubVersion)
        {
            JSONClass a = Ack(VamMcpBridge.ProveToken(Token, OurNonce), OtherProtocol);
            a["updateOnly"] = "true";
            if (hubVersion != null) a["hubVersion"] = hubVersion;
            return a;
        }

        static JSONClass UpdateBeat(string sessions, string version, string state, string result = null,
            bool controls = true)
        {
            var p = new JSONClass();
            p["aiSessions"] = sessions;
            if (version != null) p["latestRelease"] = version;
            if (state != null) p["updateState"] = state;
            if (controls)
            {
                p["autoUpdate"] = "false";
                p["updateCheck"] = "true";
                p["updateControls"] = "1";
                if (result != null) p["updateResult"] = result;
            }
            return p;
        }

        /// <summary>Linked for updates only (hub `hubVersion`), `beat` heard, and the state held,
        /// so the setup window is open by itself.</summary>
        static VamMcpBridge.HubTrust UpdateOnlyLinked(VamWorld w, MemoryStream sent, string hubVersion,
            JSONClass beat)
        {
            var trust = Fresh();
            w.Bridge.T_SetStream(sent);
            w.Bridge.T_BeginLink(trust);   // what the read loop does before the first frame
            w.Bridge.T_HandleHubFrame(trust, F(FrameType.Handshake, UpdateOnlyAck(hubVersion)));
            Assert.True(trust.UpdateOnly);
            if (beat != null) w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, beat));
            Held(w);
            Assert.True(w.Bridge.T_Setup.IsOpen);
            return trust;
        }

        static bool Drawn(string fragment)
        {
            foreach (string label in GUILayout.Stub_Labels)
                if (label.Contains(fragment)) return true;
            return false;
        }

        [Theory]
        [InlineData("0")]
        [InlineData("2")]
        public void An_update_only_link_shows_VaM_as_not_connected(string sessions)
        {
            using (var w = new VamWorld())
            {
                SuperController.Stub_LoggedMessages.Clear();
                UpdateOnlyLinked(w, new MemoryStream(), Newer, UpdateBeat(sessions, null, null));
                // Neither NoAiApp nor Linked: VaM is not connected, whatever the hub's count.
                Assert.Equal(SetupState.UpdateOnly, w.Bridge.T_SetupState());
                Assert.True(SetupPanel.NeedsHelp(SetupState.UpdateOnly));
                Redraw(w);
                Assert.Contains(SetupText.UpdateOnlyTitle, GUILayout.Stub_Labels);
                Assert.True(Drawn("VaM's plugin speaks protocol " + VamMcpBridge.T_ProtocolVersion
                    + "; the VaM MCP server speaks protocol " + OtherProtocol));
                Assert.True(Drawn("VaM is not connected"));
                Assert.True(Drawn("VaM can still take updates"));
                Assert.True(Drawn("The server is VaM MCP " + Newer + "; this plugin is "
                    + VamMcpBridge.PluginVersion + "."));
                // Only the update controls are live: the Updates section, no Check again.
                Assert.Contains(UpdateText.SectionTitle, GUILayout.Stub_Labels);
                Assert.DoesNotContain("Check again", GUILayout.Stub_Buttons);
                // The VR path: the same words in VaM's message log, once.
                Assert.Single(SuperController.Stub_LoggedMessages);
                Assert.Contains(SetupText.UpdateOnlyTitle, SuperController.Stub_LoggedMessages[0]);
            }
        }

        // Round 1 (review): Update is offered only when the news offers it (CanUpdate). Version
        // order alone was a dead end: with no news the hub's `_plan` has no release to apply and
        // answers "up_to_date" while VaM stays unconnected. The first two rows used to expect
        // Update with no news; they now expect the Check now step. The order still picks the
        // step's words when Update IS offered (F3: either way, whenever the hub knows a release).
        [Theory]
        [InlineData(Newer, null, false, "Press Check now below")]
        [InlineData(Older, null, false, "Press Check now below")]
        [InlineData(null, null, false, "Press Check now below")]
        [InlineData(Newer, Newer, true, "This plugin is the older one. Press Update now")]
        [InlineData(Older, Newer, true, "The server is the older one. Press Update now")]
        [InlineData(null, Newer, true, "Press Update now below to bring both")]
        public void Update_offered_by_version_order(string hubVersion, string news, bool offered, string step)
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                UpdateOnlyLinked(w, sent, hubVersion,
                    UpdateBeat("0", news, news == null ? null : "available"));
                Redraw(w);
                Assert.True(Drawn(step), "no step saying: " + step);
                Assert.Equal(offered, GUILayout.Stub_Buttons.Contains(UpdateText.UpdateNowLabel));
                // Never "No update is waiting" beside a live Update button.
                if (offered) Assert.DoesNotContain(UpdateText.NothingWaiting, GUILayout.Stub_Labels);
                Assert.Equal(!offered, Drawn("Press Check now"));   // the one step or the other
                if (!offered) return;
                Press(w, UpdateText.UpdateNowLabel);
                List<JSONNode> events = SentEvents(sent);
                Assert.Single(events);
                Assert.Equal("update_requested", events[0]["event"].Value);
                Assert.Equal("apply", events[0]["mode"].Value);
            }
        }

        // Round 1 (review): "applied" follows F3's staged rule. Its press has nothing to do (the
        // hub's `plugin_waiting`, no answer), so Update beside it sat on "Updating..." for good.
        // It used to be in the no-restart list below; it is a restart row now.
        [Theory]
        [InlineData(Newer, "staged")]
        [InlineData(Older, "staged")]
        [InlineData(Newer, "applied")]
        [InlineData(Older, "applied")]
        public void Restart_vam_only_when_staged(string hubVersion, string waiting)
        {
            using (var w = new VamWorld())
            {
                var trust = UpdateOnlyLinked(w, new MemoryStream(), hubVersion,
                    UpdateBeat("0", Newer, waiting));
                Redraw(w);
                Assert.True(Drawn(RestartToFinish));
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);

                foreach (string state in new[] { "available", "restarting", "failed" })
                {
                    w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, UpdateBeat("0", Newer, state)));
                    Redraw(w);
                    Assert.False(Drawn(RestartToFinish), "restart offered for " + state);
                }
                // No news: no restart, and (Round 1) no Update either -- nothing to apply.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, UpdateBeat("0", null, null)));
                Redraw(w);
                Assert.False(Drawn(RestartToFinish));
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void With_no_news_the_update_only_screen_points_to_Check_now()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                UpdateOnlyLinked(w, sent, Newer, UpdateBeat("0", null, null));
                Redraw(w);
                Assert.True(Drawn("Press Check now below"));
                Assert.True(Drawn("Update now appears here"));
                Assert.True(Drawn("This plugin is the older one. Replace VamMcpBridge.dll"));   // the manual way too
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Press(w, UpdateText.CheckNowLabel);
                List<JSONNode> events = SentEvents(sent);
                Assert.Single(events);
                Assert.Equal("check", events[0]["mode"].Value);
            }
        }

        [Fact]
        public void An_update_only_hub_that_offers_no_controls_is_sent_nothing()
        {
            // Review Focus 4 / D-092 on this link too: no `updateControls`, no update_requested.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                UpdateOnlyLinked(w, sent, Newer, UpdateBeat("0", Newer, "available", controls: false));
                Redraw(w);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.DoesNotContain(UpdateText.SectionTitle, GUILayout.Stub_Labels);
                Assert.True(Drawn("Replace VamMcpBridge.dll"));   // the manual way, as Skew says it
                Assert.False(Drawn("Press Check now"));   // Round 1: no Check now is drawn to press
                Assert.False(w.Bridge.T_RequestUpdate("apply", null, false));
                Assert.Equal(0, sent.Length);
            }
        }

        [Fact]
        public void The_Check_now_step_follows_the_controls_arriving()
        {
            // The screen is built once and compared, not rebuilt every call: the controls
            // arriving (Check now drawn) must change it even when nothing else did.
            using (var w = new VamWorld())
            {
                var trust = UpdateOnlyLinked(w, new MemoryStream(), Newer,
                    UpdateBeat("0", null, null, controls: false));
                Redraw(w);
                Assert.False(Drawn("Press Check now"));
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, UpdateBeat("0", null, null)));
                Redraw(w);
                Assert.True(Drawn("Press Check now"));
            }
        }

        [Fact]
        public void Started_keeps_Update_disabled_on_the_update_only_link()
        {
            using (var w = new VamWorld())
            {
                UpdateOnlyLinked(w, new MemoryStream(), Newer, UpdateBeat("0", Newer, "available", "started"));
                Redraw(w);
                Assert.Contains(UpdateText.UpdatingLabel, GUILayout.Stub_Labels);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void The_update_only_link_ending_leaves_the_state()
        {
            using (var w = new VamWorld())
            {
                // An earlier attempt was refused as skew; the update-only link replaced that, and
                // its end is a link ending like any other (no refusal left over from before it).
                var skewed = Fresh();
                skewed.Judge(F(FrameType.Handshake, Ack("whatever", "3")));
                w.Bridge.T_ReportRefusal(skewed, true);
                Assert.Equal(SetupState.Skew, w.Bridge.T_SetupState());
                UpdateOnlyLinked(w, new MemoryStream(), Newer, UpdateBeat("0", null, null));
                w.Bridge.T_LinkEnded();
                Assert.Equal(SetupState.NoHub, w.Bridge.T_SetupState());
            }
        }

        [Fact]
        public void The_attached_link_after_an_update_only_one_keeps_its_own_Update_rule()
        {
            // The hub updated itself and came back on our protocol: the update-only link's version
            // order (the hub was newer) must not offer Update with nothing waiting.
            using (var w = new VamWorld())
            {
                UpdateOnlyLinked(w, new MemoryStream(), Newer, UpdateBeat("0", null, null));
                w.Bridge.T_LinkEnded();
                AskedFor(w, new MemoryStream(), UpdateBeat("1", null, null));
                Redraw(w);
                Assert.Contains(UpdateText.SectionTitle, GUILayout.Stub_Labels);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void Staged_news_about_this_very_build_says_no_restart()
        {
            // The own-build filter (AboutAnotherBuild) holds here too: "staged" names a version to
            // move to, so news naming this plugin's own version is not a reason to restart.
            using (var w = new VamWorld())
            {
                UpdateOnlyLinked(w, new MemoryStream(), Newer,
                    UpdateBeat("0", VamMcpBridge.PluginVersion, "staged"));
                Redraw(w);
                Assert.False(Drawn(RestartToFinish));
                // Round 1: no Update either (it used to be offered by version order alone).
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void The_update_only_window_allocates_nothing_per_frame()
        {
            using (var w = new VamWorld())
            {
                UpdateOnlyLinked(w, new MemoryStream(), Newer, UpdateBeat("0", Newer, "available", "checked"));
                for (int i = 0; i < 3; i++) Redraw(w);
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                System.Action frame = w.Bridge.T_OnGUI;
                frame();
                GUI.Stub_Reset();
                GUILayout.Stub_Reset();
                Assert.Equal(0, AllocProbe.Measure(frame));
            }
        }

        [Fact]
        public void Every_update_only_screen_is_ASCII_and_offers_no_check_again()
        {
            foreach (string hub in new[] { Newer, Older, null })
                foreach (bool restart in new[] { true, false })
                    foreach (bool offered in new[] { true, false })
                    foreach (bool checkFirst in new[] { true, false })
                    {
                        SetupMessage m = SetupText.ForUpdateOnly(OtherProtocol, "1", hub,
                            VamMcpBridge.PluginVersion, restart, offered, checkFirst);
                        Assert.False(m.CanRetry);
                        AssertAscii(m.Title);
                        AssertAscii(m.Body);
                        foreach (SetupStep step in m.Steps) AssertAscii(step.Text);
                    }
            SetupMessage plain = SetupText.For(SetupState.UpdateOnly, OtherProtocol, "1", 8760);
            Assert.Equal(SetupText.UpdateOnlyTitle, plain.Title);
            Assert.Contains("(unknown)", SetupText.For(SetupState.UpdateOnly, null, "1", 8760).Body);
        }

        // --- helpers ----------------------------------------------------------------------------

        /// <summary>No hub, held long enough that the panel is open.</summary>
        static void OpenOn(VamWorld w)
        {
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
            w.Bridge.T_SetConnected(false);
            w.Bridge.T_NoteConnectFailed();
            Held(w);
            Assert.True(w.Bridge.T_Setup.IsOpen);
        }

        static void AssertAscii(string s)
        {
            foreach (char c in s) Assert.True(c >= 32 && c < 127, "non-ASCII or control char in: " + s);
        }

        static string WireFixturesDir()
        {
            string dir = Directory.GetCurrentDirectory();
            while (dir != null && !File.Exists(Path.Combine(dir, "pyproject.toml")))
                dir = Path.GetDirectoryName(dir);
            Assert.NotNull(dir);
            return Path.Combine(dir, "tests", "fixtures", "wire");
        }

        static byte[] FromHex(string hex)
        {
            var bytes = new byte[hex.Length / 2];
            for (int i = 0; i < bytes.Length; i++)
                bytes[i] = System.Convert.ToByte(hex.Substring(i * 2, 2), 16);
            return bytes;
        }
    }
}
