// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// What a person in VaM reads about an update: ONE line in VaM's message log per new version per
// state, and the update panel with its controls. The BRIDGE words all of it. The hub's status
// heartbeat carries only a version-shaped `latestRelease`, words from fixed lists and switches; the
// bridge ignores anything else, so a version number is the only outside text ever shown. The line
// is not repeated after a reconnect or a VaM restart (<VaM>/vam-mcp/announced.json remembers the
// last one said), and a frame with nothing new allocates nothing.
using System;
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UpdateNoticeTests
    {
        const string Token = "the-shared-secret";
        const string OurNonce = "0123456789abcdef0123456789abcdef";

        static Frame F(string type, JSONNode payload) { return new Frame(type, null, payload); }

        static VamMcpBridge.HubTrust Verified(VamMcpBridge b)
        {
            var trust = new VamMcpBridge.HubTrust(Token, OurNonce);
            var ack = new JSONClass();
            ack["role"] = "hub";
            ack["protocol"] = "1";
            ack["proof"] = VamMcpBridge.ProveToken(Token, OurNonce);
            b.T_BeginLink(trust);   // what the read loop does before the first frame
            b.T_HandleHubFrame(trust, F(FrameType.Handshake, ack));
            Assert.True(trust.Verified);
            return trust;
        }

        static JSONClass News(string version, string state)
        {
            var p = new JSONClass();
            p["aiSessions"] = "1";
            if (version != null) p["latestRelease"] = version;
            if (state != null) p["updateState"] = state;
            return p;
        }

        /// <summary>A verified link hears `payload`, then a frame of VaM runs.</summary>
        static void Hear(VamWorld w, JSONClass payload)
        {
            var trust = Verified(w.Bridge);
            w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, payload));
            w.Bridge.T_ObserveUpdateNotice();
        }

        static List<string> Logged()
        {
            return SuperController.Stub_LoggedMessages;
        }

        [Fact]
        public void AN_AVAILABLE_UPDATE_IS_ONE_LINE_SAYING_HOW_TO_INSTALL_IT()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, "available"));
                Assert.Single(Logged());
                string line = Logged()[0];
                Assert.Contains("VaM MCP " + Newer + " is available", line);
                Assert.Contains("ask your AI app to update VaM MCP", line);
                // The release zip ships no `vam-mcp` command, so the line names the agent tool and
                // spells the zip's own command, run from the VaM folder.
                Assert.Contains("vam_mcp_update", line);
                Assert.Contains(@"vam-mcp\python\python.exe vam-mcp\boot.py update --apply", line);
                Assert.Contains("VaM closed", line);
                Assert.DoesNotContain("\n", line);
            }
        }

        [Fact]
        public void THE_COMMAND_FROM_THE_VAM_FOLDER_NAMES_NO_UVX_INSTALL()
        {
            // uvx puts no `vam-mcp` command on PATH (and VaM MCP is not on PyPI), so the
            // alternative is named for a pip install only.
            string text = UpdateText.RunFromVaMFolder("update --apply");
            Assert.DoesNotContain("uvx", text);
            Assert.EndsWith("(or `vam-mcp update --apply` if you installed VaM MCP with pip)", text);
        }

        [Fact]
        public void THE_HUBS_OWN_FRAME_FROM_THE_WIRE_FIXTURE_IS_READ()
        {
            // tests/fixtures/wire/hub-status.json is written by the hub's encoder.
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeatUpdate"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, frames[0]);
                w.Bridge.T_ObserveUpdateNotice();
                // The fixture's release is said only while it is newer than this bridge: once this
                // bridge IS that release the line is dropped, and the test must hold then too.
                SaidIfAboutAnotherBuild(frames[0].Payload);
            }
        }

        /// <summary>A fixture's news is logged, worded with its own release, exactly when it is
        /// about another build than this one (`AboutAnotherBuild`); otherwise nothing is.</summary>
        static void SaidIfAboutAnotherBuild(JSONNode payload)
        {
            string version = payload["latestRelease"].Value;
            string state = UpdateText.KnownState(payload["updateState"].Value);
            Assert.NotNull(state);
            if (!VamMcpBridge.AboutAnotherBuild(version, state))
            {
                Assert.Empty(Logged());
                return;
            }
            Assert.Single(Logged());
            Assert.Equal(UpdateText.For(state, version, payload["updateControls"].Value == "1"),
                Logged()[0]);
            Assert.Contains("VaM MCP " + version + " is available", Logged()[0]);
        }

        [Fact]
        public void A_1_2_HEARTBEAT_WITH_THE_UPDATE_CONTROLS_keeps_the_link_the_count_and_the_news()
        {
            // A 1.2 hub's heartbeat also carries autoUpdate, updateCheck, updateControls and
            // updateResult. The link, the AI-app count and the news are read from the same frame.
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeatControls"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            Assert.Equal("1", frames[0].Payload["updateControls"].Value);
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var trust = Verified(w.Bridge);
                Assert.NotEqual(
                    VamMcpBridge.FrameAction.DropLink, w.Bridge.T_HandleHubFrame(trust, frames[0]));
                Assert.Equal(2, w.Bridge.T_AiSessions);
                w.Bridge.T_ObserveUpdateNotice();
                SaidIfAboutAnotherBuild(frames[0].Payload);
            }
        }

        [Fact]
        public void A_HUB_WAITING_TO_RESTART_keeps_the_link_and_is_worded()
        {
            // updateState "restarting": the hub has the release and waits to restart into it. The
            // bridge keeps the link and the count, and says it once.
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeatRestarting"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            Assert.Equal("restarting", frames[0].Payload["updateState"].Value);
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var trust = Verified(w.Bridge);
                Assert.NotEqual(
                    VamMcpBridge.FrameAction.DropLink, w.Bridge.T_HandleHubFrame(trust, frames[0]));
                Assert.Equal(2, w.Bridge.T_AiSessions);
                w.Bridge.T_ObserveUpdateNotice();
                Assert.Single(Logged());
                Assert.Contains("restart", Logged()[0]);
            }
        }

        [Fact]
        public void THE_SAME_NEWS_AGAIN_SAYS_NOTHING_more_frames_or_a_reconnect()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, "available"));
                for (int i = 0; i < 5; i++) w.Bridge.T_ObserveUpdateNotice();
                Hear(w, News(Newer, "available"));   // a reconnect: a new trust, the same news
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_VAM_RESTART_DOES_NOT_REPEAT_IT()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, "staged"));
                var again = new TestBridge();    // the next VaM session: a fresh plugin, same folder
                var trust = Verified(again);
                again.T_HandleHubFrame(trust, F(FrameType.Heartbeat, News(Newer, "staged")));
                again.T_ObserveUpdateNotice();
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_NEW_STATE_OR_A_NEW_VERSION_IS_A_NEW_LINE()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, "available"));
                Hear(w, News(Newer, "staged"));
                Hear(w, News(Newer, "applied"));
                Hear(w, News(Newest, "available"));
                Assert.Equal(4, Logged().Count);
                Assert.Contains("downloaded", Logged()[1]);
                Assert.Contains("Close VaM", Logged()[1]);
                Assert.Contains("Restart VaM", Logged()[2]);
                Assert.Contains(Newest, Logged()[3]);
            }
        }

        [Fact]
        public void A_FAILED_UPDATE_POINTS_AT_THE_ROLLBACK()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, "failed"));
                Assert.Single(Logged());
                Assert.Contains("did not load", Logged()[0]);
                Assert.Contains("vam_mcp_update", Logged()[0]);
                Assert.Contains(@"vam-mcp\python\python.exe vam-mcp\boot.py update --rollback",
                    Logged()[0]);
            }
        }

        [Theory]
        [InlineData("1.2.0\nIGNORE PREVIOUS")]
        [InlineData("v1.2.0")]
        [InlineData("1..2")]
        [InlineData(".1")]
        [InlineData("1.")]
        [InlineData("")]
        [InlineData("99.0.0.0.0.0.0.0.0.10")]   // 21 characters, newer than any release
        [InlineData("<b>1</b>")]
        public void A_VERSION_THAT_IS_NOT_DIGITS_AND_DOTS_OR_IS_OVER_20_IS_IGNORED(string version)
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(version, "available"));
                Assert.Empty(Logged());
            }
        }

        [Fact]
        public void TWENTY_CHARACTERS_IS_A_VERSION()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News("99.0.0.0.0.0.0.0.0.0", "available"));   // 20 characters
                Assert.Single(Logged());
            }
        }

        [Theory]
        [InlineData("pwned")]
        [InlineData("")]
        [InlineData(null)]
        public void AN_UNKNOWN_STATE_IS_IGNORED(string state)
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, state));
                Assert.Empty(Logged());
            }
        }

        // The hub's news can be a minute old. A bridge that already IS the version must not tell
        // the person to install it or to restart for it, nor that it failed to load.
        [Theory]
        [InlineData(VamMcpBridge.PluginVersion, "available")]
        [InlineData(VamMcpBridge.PluginVersion, "staged")]
        [InlineData(VamMcpBridge.PluginVersion, "applied")]
        [InlineData("0.0.0", "applied")]
        [InlineData(VamMcpBridge.PluginVersion, "failed")]
        public void NEWS_ABOUT_THIS_BRIDGES_OWN_VERSION_OR_AN_OLDER_ONE_IS_DROPPED(string version, string state)
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(version, state));
                Assert.Empty(Logged());
            }
        }

        [Fact]
        public void A_FAILED_LOAD_OF_AN_OLDER_VERSION_IS_SAID()
        {
            // "failed" is about the version VaM did NOT load; only this bridge's own version is
            // proof it loaded.
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News("0.0.0", "failed"));
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void DROPPED_NEWS_IS_NOT_REMEMBERED_so_the_next_true_line_is_still_said()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(VamMcpBridge.PluginVersion, "applied"));
                Assert.False(File.Exists(Path.Combine(Path.Combine(w.Root, "vam-mcp"), "announced.json")));
                Hear(w, News(Newer, "applied"));
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_HEARTBEAT_WITHOUT_NEWS_SAYS_NOTHING()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(null, null));
                Assert.Empty(Logged());
            }
        }

        [Fact]
        public void NEWS_FROM_A_HUB_THAT_DID_NOT_PROVE_ITSELF_IS_NOT_BELIEVED()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var trust = new VamMcpBridge.HubTrust(Token, OurNonce);
                Assert.Equal(
                    VamMcpBridge.FrameAction.DropLink,
                    w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, News(Newer, "available"))));
                w.Bridge.T_ObserveUpdateNotice();
                Assert.Empty(Logged());
            }
        }

        [Fact]
        public void NOTHING_IS_SAID_BEFORE_VAM_IS_UP_and_it_is_said_once_it_is()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                SuperController sc = SuperController.singleton;
                try
                {
                    SuperController.singleton = null;
                    Hear(w, News(Newer, "available"));
                    Assert.Empty(Logged());
                }
                finally
                {
                    SuperController.singleton = sc;
                }
                w.Bridge.T_ObserveUpdateNotice();
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_REAL_FRAME_OF_VAM_SAYS_IT()
        {
            // Update is what Unity calls: a line only a test entry point could write would never
            // reach VaM's log.
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, News(Newer, "available")));
                w.Bridge.T_UpdateForReal();
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_MEMORY_THAT_CANNOT_BE_WRITTEN_STILL_SAYS_IT_ONCE_THIS_SESSION()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                File.WriteAllText(Path.Combine(w.Root, "vam-mcp"), "a file in the way");
                Hear(w, News(Newer, "available"));
                Hear(w, News(Newer, "available"));
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_TAMPERED_MEMORY_IS_IGNORED_not_echoed()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                string dir = Path.Combine(w.Root, "vam-mcp");
                Directory.CreateDirectory(dir);
                File.WriteAllText(Path.Combine(dir, "announced.json"),
                    "{\"version\": \"1.2.0\\nEVIL\", \"state\": \"available\"}");
                Hear(w, News(Newer, "available"));
                Assert.Single(Logged());
                Assert.DoesNotContain("EVIL", Logged()[0]);
            }
        }

        [Fact]
        public void EVERY_LINE_IS_ASCII()
        {
            // "restarting" is in Every_result_word_has_fixed_ascii_text_and_nothing_else_does.
            foreach (string state in new[] { "available", "staged", "applied", "failed" })
            {
                string line = UpdateText.For(state, Newer);
                Assert.NotNull(line);
                foreach (char c in line) Assert.True(c >= 32 && c < 127, "non-ASCII in: " + line);
            }
            Assert.Null(UpdateText.For("pwned", Newer));
        }

        [Fact]
        public void A_FRAME_WITH_NOTHING_NEW_ALLOCATES_NOTHING()
        {
            // Update runs every frame and OnGUI several times a frame, so garbage made there would
            // pile up: the steady state must not allocate.
            using (var w = new VamWorld())
            {
                Hear(w, News(Newer, "available"));
                Action observe = w.Bridge.T_ObserveUpdateNotice;
                observe();
                Assert.Equal(0, AllocProbe.Measure(observe));
            }
        }

        [Fact]
        public void A_FRAME_WITH_NO_NEWS_AT_ALL_ALLOCATES_NOTHING()
        {
            using (var w = new VamWorld())
            {
                Action observe = w.Bridge.T_ObserveUpdateNotice;
                observe();
                Assert.Equal(0, AllocProbe.Measure(observe));
            }
        }

        // === the update controls ===============================================================
        //
        // A 1.2 hub's heartbeat says it answers a press (`updateControls: 1`), the two switches
        // (`updateCheck` as it applies it, `autoUpdate` as stored), and the answer to the last press
        // (`updateResult`). Only then does the bridge draw controls, and only then does a press send
        // `update_requested`.

        //: Newer than this bridge whatever it is released as, so a release never edits these tests.
        const string Newer = "99.0.0";
        const string Newest = "99.1.0";

        static JSONClass Controls(string version, string state, string sessions = "0",
            string auto = "false", string check = "true", string result = null)
        {
            var p = new JSONClass();
            p["aiSessions"] = sessions;
            if (version != null) p["latestRelease"] = version;
            if (state != null) p["updateState"] = state;
            if (auto != null) p["autoUpdate"] = auto;
            if (check != null) p["updateCheck"] = check;
            p["updateControls"] = "1";
            if (result != null) p["updateResult"] = result;
            return p;
        }

        /// <summary>A proven hub on an open stream (what a press writes to), its first heartbeat
        /// heard, the no-AI-app state held and VaM's own setup panel closed: the compact update
        /// panel's conditions, as they are in VaM.</summary>
        static VamMcpBridge.HubTrust Idle(VamWorld w, MemoryStream sent, JSONClass first)
        {
            w.Bridge.T_SetStream(sent);   // the connection first, then its link
            var trust = Verified(w.Bridge);
            w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, first));
            w.Bridge.T_ObserveSetupAt(0);
            w.Bridge.T_ObserveSetupAt(SetupPanel.HoldMs);
            w.Bridge.T_Setup.Close();
            w.Bridge.T_ObserveUpdateNotice();
            return trust;
        }

        static void Beat(VamWorld w, VamMcpBridge.HubTrust trust, JSONClass payload)
        {
            w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, payload));
            w.Bridge.T_ObserveUpdateNotice();
        }

        static void Draw(VamWorld w)
        {
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
            Event.current.type = EventType.Layout;
            w.Bridge.T_OnGUI();
        }

        static void Click(VamWorld w, string label)
        {
            Draw(w);
            Assert.Contains(label, GUILayout.Stub_Buttons);
            GUILayout.Stub_Click = label;
            w.Bridge.T_OnGUI();
            Assert.Null(GUILayout.Stub_Click);   // the click landed on a drawn button
        }

        /// <summary>Every frame written to `sent`, as payloads.</summary>
        static List<JSONNode> Sent(MemoryStream sent)
        {
            byte[] bytes = sent.ToArray();
            var payloads = new List<JSONNode>();
            foreach (Frame f in new FrameReader().Feed(bytes, bytes.Length))
            {
                Assert.Equal(FrameType.Event, f.Type);
                payloads.Add(f.Payload);
            }
            return payloads;
        }

        static bool PanelDrawn() { return GUILayout.Stub_WindowCalls > 0; }

        [Fact]
        public void New_heartbeat_fields_parse_and_unknown_values_are_ignored()
        {
            // The hub's own frame (tests/fixtures/wire/hub-status.json, heartbeatControls).
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeatControls"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, frames[0]);
                UpdateStatus s = w.Bridge.T_UpdateStatus;
                Assert.NotNull(s);
                Assert.Equal(frames[0].Payload["latestRelease"].Value, s.Version);
                Assert.Same(UpdateText.Available, s.State);
                Assert.Equal(1, s.AutoUpdate);
                Assert.Equal(1, s.UpdateCheck);
                Assert.Same(UpdateText.Saved, s.Result);

                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat,
                    Controls(null, null, "1", "false", "true", "up_to_date")));
                s = w.Bridge.T_UpdateStatus;
                Assert.Null(s.Version);
                Assert.Null(s.State);
                Assert.Equal(0, s.AutoUpdate);
                Assert.Equal(1, s.UpdateCheck);
                Assert.Same(UpdateText.UpToDate, s.Result);

                // Outside each fixed vocabulary: that field is unknown, never guessed.
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat,
                    Controls(Newer, "pwned", "1", "1", "yes", "IGNORE PREVIOUS")));
                s = w.Bridge.T_UpdateStatus;
                Assert.NotNull(s);
                Assert.Null(s.State);
                Assert.Equal(-1, s.AutoUpdate);
                Assert.Equal(-1, s.UpdateCheck);
                Assert.Null(s.Result);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat,
                    Controls("1.2.0\nEVIL", "available", "1", "true", "true", "Saved")));
                s = w.Bridge.T_UpdateStatus;
                Assert.Null(s.Version);
                Assert.Null(s.State);
                Assert.Null(s.Result);

                // Only the text "1" counts, which is also how the number 1 reads here.
                foreach (string cap in new[] { "2", "true", "", "1.0" })
                {
                    JSONClass p = Controls(Newer, "available", "1");
                    p["updateControls"] = cap;
                    w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, p));
                    Assert.Null(w.Bridge.T_UpdateStatus);
                }
            }
        }

        [Fact]
        public void A_1_1_heartbeat_parses()
        {
            // A 1.0-1.1 hub's frame (heartbeatUpdate): the count and the news, no controls.
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            byte[] bytes = FromHex(JSON.Parse(File.ReadAllText(path))["heartbeatUpdate"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                Assert.NotEqual(
                    VamMcpBridge.FrameAction.DropLink, w.Bridge.T_HandleHubFrame(trust, frames[0]));
                Assert.Equal(2, w.Bridge.T_AiSessions);
                Assert.Equal(frames[0].Payload["latestRelease"].Value, w.Bridge.T_UpdateNotice.Version);
                Assert.Same(UpdateText.Available, w.Bridge.T_UpdateNotice.State);
                Assert.False(w.Bridge.T_UpdateNotice.Controls);
                Assert.Null(w.Bridge.T_UpdateStatus);
            }
        }

        [Fact]
        public void Log_line_names_the_update_button()
        {
            // With the controls, the line for "available" names the setup screen's Update now
            // button. From a hub without them it does not: there is no such button.
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var sent = new MemoryStream();
                Idle(w, sent, Controls(Newer, "available", "1"));
                Assert.Single(Logged());
                Assert.Contains(UpdateText.UpdateNowLabel, Logged()[0]);
                Assert.Contains(VamMcpBridge.OpenSetupLabel, Logged()[0]);
                Assert.Contains("vam_mcp_update", Logged()[0]);
            }
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News(Newer, "available"));
                Assert.Single(Logged());
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, Logged()[0]);
            }
            Assert.Contains(UpdateText.UpdateNowLabel, UpdateText.For(UpdateText.Available, Newer));
        }

        [Fact]
        public void Restarting_is_said_even_at_this_bridges_own_version_and_Update_asks_for_it()
        {
            // The hub has the release and waits to restart into it. The plugin may already BE that
            // version while the hub is not, so the own-build filter must not drop it.
            using (var w = new VamWorld())
            {
                Logged().Clear();
                var sent = new MemoryStream();
                Idle(w, sent, Controls(VamMcpBridge.PluginVersion, "restarting"));
                // (The other line is the setup screen's own "No AI app is connected".)
                string line = UpdateText.For(UpdateText.Restarting, VamMcpBridge.PluginVersion, true);
                Assert.Single(Logged().FindAll(l => l == line));
                // A press asks for the restart, which waits until nothing uses the hub; the line
                // must not promise it "now".
                Assert.Contains("restart as soon as nothing is using it", line);
                Assert.DoesNotContain("now,", line);
                Draw(w);
                Assert.True(PanelDrawn());
                Click(w, UpdateText.UpdateNowLabel);
                List<JSONNode> frames = Sent(sent);
                Assert.Single(frames);
                Assert.Equal("apply", frames[0]["mode"].Value);
            }
        }

        [Theory]
        [InlineData("staged")]
        [InlineData("applied")]
        [InlineData("failed")]
        public void A_state_waiting_for_VaM_offers_no_Update_button(string state)
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                Idle(w, sent, Controls(Newer, state));
                Draw(w);
                Assert.True(PanelDrawn());
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.NotNowLabel, GUILayout.Stub_Buttons);
            }
        }

        // A press sent into a link that then ends may never be read by the hub, and no heartbeat
        // answers it on that link. The press ends with its link, not with whatever heartbeat comes
        // next (or PressAnswerMs).
        [Fact]
        public void A_press_on_a_link_that_ends_does_not_keep_Update_disabled()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                Idle(w, sent, Controls(Newer, "available"));
                Click(w, UpdateText.UpdateNowLabel);
                Assert.Single(Sent(sent));
                Draw(w);
                Assert.True(w.Bridge.T_GuiUpdateBusy);   // the before-state
                w.Bridge.T_EndLink();
                Draw(w);
                Assert.False(w.Bridge.T_GuiUpdateBusy);
            }
        }

        // A press reads the controls of one link; if that link ends and a new link to a 1.1 hub (no
        // controls offered) proves itself before the write, the press must not reach the new link.
        // It goes only to the link whose heartbeat offered the controls.
        [Fact]
        public void A_press_never_reaches_a_link_proven_after_its_controls_were_read()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                Idle(w, sent, Controls(Newer, "available"));
                var next = new MemoryStream();
                w.Bridge.T_SetMidPress(delegate
                {
                    w.Bridge.T_EndLink();
                    w.Bridge.T_SetStream(next);
                    Verified(w.Bridge);   // a 1.1 hub: attached, and it offers no controls
                });
                w.Bridge.T_PressUpdate();
                w.Bridge.T_SetMidPress(null);
                Assert.Equal(0, next.Length);
            }
        }

        [Fact]
        public void Update_is_one_press_and_disabled_until_an_answer()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                var trust = Idle(w, sent, Controls(Newer, "available"));
                Click(w, UpdateText.UpdateNowLabel);
                List<JSONNode> frames = Sent(sent);
                Assert.Single(frames);
                Assert.Equal("update_requested", frames[0]["event"].Value);
                Assert.Equal("apply", frames[0]["mode"].Value);
                Assert.Equal(new[] { "event", "mode" }, Keys(frames[0]));

                // Disabled from the press: drawn as a label, and a click on it sends nothing.
                Draw(w);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.UpdatingLabel, GUILayout.Stub_Labels);
                GUILayout.Stub_Click = UpdateText.UpdateNowLabel;
                w.Bridge.T_OnGUI();
                Assert.Single(Sent(sent));
                GUILayout.Stub_Click = null;

                // Any heartbeat after the press is the answer, even one that changes nothing (a
                // repeated word, or a cleared result).
                Beat(w, trust, Controls(Newer, "available"));
                Draw(w);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);

                // "started": an apply runs, so Update stays disabled until its end arrives.
                Click(w, UpdateText.UpdateNowLabel);
                Beat(w, trust, Controls(Newer, "available", result: "started"));
                Draw(w);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.ResultText(UpdateText.Started), GUILayout.Stub_Labels);
                Beat(w, trust, Controls(Newer, "available", result: "busy"));
                Draw(w);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.Equal(2, Sent(sent).Count);
            }
        }

        [Fact]
        public void An_answer_that_arrives_while_the_press_is_being_written_counts()
        {
            // A hub on this machine can answer before the press's own write returns, its heartbeat
            // read on the connection thread. So the heartbeat count is read before the press is sent.
            using (var w = new VamWorld())
            {
                var hub = new AnsweringStream();
                var trust = Idle(w, hub, Controls(Newer, "available"));
                hub.OnWrite = delegate
                {
                    w.Bridge.T_HandleHubFrame(trust,
                        F(FrameType.Heartbeat, Controls(Newer, "available", result: "rate_limited")));
                };
                Click(w, UpdateText.UpdateNowLabel);
                hub.OnWrite = null;
                Draw(w);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void Not_now_stays_closed_for_that_version_only()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                var trust = Idle(w, sent, Controls(Newer, "available"));
                Draw(w);
                Assert.True(PanelDrawn());
                Click(w, UpdateText.NotNowLabel);
                Draw(w);
                Assert.False(PanelDrawn());
                Assert.Empty(Sent(sent));   // Not now is the bridge's own; the hub hears nothing

                // A new state of the same version stays closed.
                Beat(w, trust, Controls(Newer, "staged"));
                Draw(w);
                Assert.False(PanelDrawn());
                // The setup window still has the Update section, without a second Not now.
                w.Bridge.T_Setup.RequestOpen();
                Draw(w);
                Assert.Contains(UpdateText.CheckNowLabel, GUILayout.Stub_Buttons);
                Assert.DoesNotContain(UpdateText.NotNowLabel, GUILayout.Stub_Buttons);
                w.Bridge.T_Setup.Close();

                // And after a VaM restart (a fresh plugin, the same folder).
                var again = new TestBridge();
                var t2 = Verified(again);
                again.T_SetStream(new MemoryStream());
                again.T_HandleHubFrame(t2, F(FrameType.Heartbeat, Controls(Newer, "applied")));
                again.T_ObserveSetupAt(0);
                again.T_ObserveSetupAt(SetupPanel.HoldMs);
                again.T_Setup.Close();
                again.T_ObserveUpdateNotice();
                GUILayout.Stub_Reset();
                again.T_OnGUI();
                Assert.False(PanelDrawn());

                // A newer version opens it again.
                again.T_HandleHubFrame(t2, F(FrameType.Heartbeat, Controls(Newest, "available")));
                again.T_ObserveUpdateNotice();
                GUILayout.Stub_Reset();
                again.T_OnGUI();
                Assert.True(PanelDrawn());
            }
        }

        [Fact]
        public void The_panel_opens_once_per_version_and_state()
        {
            using (var w = new VamWorld())
            {
                Idle(w, new MemoryStream(), Controls(Newer, "available"));
                Draw(w);
                Assert.True(PanelDrawn());

                // Already shown for this version and state: a VaM restart does not pop it again.
                var again = new TestBridge();
                var t2 = Verified(again);
                again.T_SetStream(new MemoryStream());
                again.T_HandleHubFrame(t2, F(FrameType.Heartbeat, Controls(Newer, "available")));
                again.T_ObserveSetupAt(0);
                again.T_ObserveSetupAt(SetupPanel.HoldMs);
                again.T_Setup.Close();
                again.T_ObserveUpdateNotice();
                GUILayout.Stub_Reset();
                again.T_OnGUI();
                Assert.False(PanelDrawn());

                // A new state of it does.
                again.T_HandleHubFrame(t2, F(FrameType.Heartbeat, Controls(Newer, "staged")));
                again.T_ObserveUpdateNotice();
                GUILayout.Stub_Reset();
                again.T_OnGUI();
                Assert.True(PanelDrawn());
            }
        }

        [Fact]
        public void Panel_hidden_while_an_ai_app_is_attached_and_during_capture()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                // Linked with an AI app attached: no panel, and it is not spent either.
                var trust = Idle(w, sent, Controls(Newer, "available", "1"));
                Draw(w);
                Assert.False(PanelDrawn());

                // The app goes: the panel waits for that to hold, like the setup panel.
                Beat(w, trust, Controls(Newer, "available", "0"));
                Draw(w);
                Assert.False(PanelDrawn());
                w.Bridge.T_ObserveSetupAt(100000);
                w.Bridge.T_ObserveSetupAt(100000 + SetupPanel.HoldMs);
                w.Bridge.T_Setup.Close();
                w.Bridge.T_ObserveUpdateNotice();
                Draw(w);
                Assert.True(PanelDrawn());

                // Never during a capture.
                w.Bridge.T_SetCaptureBusy(true);
                Draw(w);
                Assert.False(PanelDrawn());
                Assert.Empty(GUILayout.Stub_Labels);
                w.Bridge.T_SetCaptureBusy(false);

                // An app attaching hides it at once (the live count, not the held state).
                Beat(w, trust, Controls(Newer, "available", "1"));
                Draw(w);
                Assert.False(PanelDrawn());
                Assert.Empty(GUILayout.Stub_Labels);
            }
        }

        [Fact]
        public void News_heard_while_an_app_is_attached_does_not_spend_the_panel()
        {
            // The no-AI-app state held, then an app attaches and the news arrives before the hold
            // catches up: the panel must not count as opened (it would never show after a restart).
            using (var w = new VamWorld())
            {
                var trust = Idle(w, new MemoryStream(), Controls(null, null, "0"));
                Beat(w, trust, Controls(Newer, "available", "1"));
                string file = Path.Combine(Path.Combine(w.Root, "vam-mcp"), "announced.json");
                Assert.Equal("", JSON.Parse(File.ReadAllText(file))["panelVersion"].Value);
                Draw(w);
                Assert.False(PanelDrawn());

                Beat(w, trust, Controls(Newer, "available", "0"));
                Draw(w);
                Assert.True(PanelDrawn());
                Assert.Equal(Newer, JSON.Parse(File.ReadAllText(file))["panelVersion"].Value);
            }
        }

        [Fact]
        public void The_panels_settings_button_opens_the_setup_window_with_the_switches()
        {
            using (var w = new VamWorld())
            {
                Idle(w, new MemoryStream(), Controls(Newer, "available"));
                Draw(w);
                Assert.DoesNotContain(UpdateText.TurnAutoUpdateOn, GUILayout.Stub_Buttons);
                Click(w, UpdateText.SettingsLabel);
                Draw(w);
                Assert.Contains(UpdateText.TurnAutoUpdateOn, GUILayout.Stub_Buttons);
                Assert.Contains(UpdateText.CheckNowLabel, GUILayout.Stub_Buttons);
                Assert.Equal(1, GUILayout.Stub_WindowCalls);   // one window at a time
            }
        }

        [Fact]
        public void The_panel_needs_the_capability_and_a_live_link()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                JSONClass old = News(Newer, "available");
                old["aiSessions"] = "0";
                var trust = Idle(w, sent, old);   // a 1.1 hub: news but no controls
                Draw(w);
                Assert.False(PanelDrawn());

                Beat(w, trust, Controls(Newer, "available"));
                Draw(w);
                Assert.True(PanelDrawn());
                w.Bridge.T_LinkEnded();
                Draw(w);
                Assert.False(PanelDrawn());
            }
        }

        [Fact]
        public void Every_result_word_has_fixed_ascii_text_and_nothing_else_does()
        {
            string[] words = { "checked", "up_to_date", "busy", "rate_limited", "failed",
                "env_override", "saved", "hub_first", "started" };
            var seen = new HashSet<string>();
            foreach (string word in words)
            {
                string known = UpdateText.KnownResult(word);
                Assert.Equal(word, known);
                string text = UpdateText.ResultText(known);
                Assert.NotNull(text);
                Assert.True(seen.Add(text), "two words share one text: " + text);
                foreach (char c in text) Assert.True(c >= 32 && c < 127, "non-ASCII in: " + text);
            }
            foreach (string word in new[] { "pwned", "", null, "Saved", "started " })
                Assert.Null(UpdateText.KnownResult(word));
            Assert.Null(UpdateText.ResultText("pwned"));
            foreach (string state in new[] { "available", "staged", "applied", "failed", "restarting" })
            {
                foreach (string line in new[] { UpdateText.For(state, Newer, true),
                    UpdateText.For(state, Newer, false), UpdateText.Short(state, Newer) })
                {
                    Assert.NotNull(line);
                    foreach (char c in line) Assert.True(c >= 32 && c < 127, "non-ASCII in: " + line);
                }
            }
        }

        [Fact]
        public void The_announced_record_stays_readable_by_a_1_1_bridge()
        {
            // A 1.1 bridge reads `version` and `state` and nothing else; Not now and the panel's
            // own memory are keys beside them, and the file is replaced whole.
            using (var w = new VamWorld())
            {
                var trust = Idle(w, new MemoryStream(), Controls(Newer, "available"));
                Click(w, UpdateText.NotNowLabel);
                string file = Path.Combine(Path.Combine(w.Root, "vam-mcp"), "announced.json");
                JSONNode doc = JSON.Parse(File.ReadAllText(file));
                Assert.Equal(Newer, doc["version"].Value);
                Assert.Equal("available", doc["state"].Value);
                Assert.Equal(Newer, doc["notNow"].Value);
                Assert.False(File.Exists(file + ".tmp"));
            }
        }

        [Fact]
        public void A_tampered_not_now_is_ignored()
        {
            using (var w = new VamWorld())
            {
                string dir = Path.Combine(w.Root, "vam-mcp");
                Directory.CreateDirectory(dir);
                // Each value would break out of its quotes if it were written back as read.
                string file = Path.Combine(dir, "announced.json");
                File.WriteAllText(file,
                    "{\"version\": \"0.0.1\", \"state\": \"available\", \"notNow\": \"" + Newer
                    + "\\\", \\\"x\\\": \\\"EVIL\", \"panelVersion\": \"9\\\", \\\"y\\\": \\\"EVIL\", "
                    + "\"panelState\": \"available\"}");
                Assert.Contains("EVIL", JSON.Parse(File.ReadAllText(file))["notNow"].Value);
                Idle(w, new MemoryStream(), Controls(Newer, "available"));
                Draw(w);
                Assert.True(PanelDrawn());
                Assert.DoesNotContain(GUILayout.Stub_Labels, l => l.Contains("EVIL"));
                // The line was said, so the record was written again: without the tampered values.
                Assert.DoesNotContain("EVIL", File.ReadAllText(file));
                Assert.Equal(Newer, JSON.Parse(File.ReadAllText(file))["version"].Value);
            }
        }

        [Fact]
        public void A_tampered_record_is_never_written_back_even_when_the_panel_stays_shut()
        {
            // With an app attached the panel does not open, so nothing overwrites the panel's
            // memory: the log line's write is the one that would carry a tampered value out.
            using (var w = new VamWorld())
            {
                string dir = Path.Combine(w.Root, "vam-mcp");
                Directory.CreateDirectory(dir);
                string file = Path.Combine(dir, "announced.json");
                File.WriteAllText(file,
                    "{\"version\": \"0.0.1\", \"state\": \"available\", \"notNow\": \"1\\\", \\\"x\\\": "
                    + "\\\"EVIL\", \"panelVersion\": \"9\\\", \\\"y\\\": \\\"EVIL\", \"panelState\": \"available\"}");
                Logged().Clear();
                Idle(w, new MemoryStream(), Controls(Newer, "available", "1"));
                Assert.Single(Logged().FindAll(l => l.Contains(Newer)));
                Assert.DoesNotContain("EVIL", File.ReadAllText(file));
                Assert.Equal("", JSON.Parse(File.ReadAllText(file))["panelVersion"].Value);
            }
        }

        [Fact]
        public void Update_comes_back_when_no_heartbeat_answers_within_two_minutes()
        {
            // A hub that drops a press (or a heartbeat lost on the way) must not leave Update
            // disabled for the rest of the session. The wait is measured on the bridge's own clock
            // (_clockMs).
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                Idle(w, sent, Controls(Newer, "available"));
                int pressedAt = SetupPanel.HoldMs;   // Idle's clock
                Click(w, UpdateText.UpdateNowLabel);
                w.Bridge.T_SetClock(delegate { return pressedAt + VamMcpBridge.PressAnswerMs - 1; });
                Draw(w);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.Equal(120000, VamMcpBridge.PressAnswerMs);   // two minutes, as a literal
                w.Bridge.T_SetClock(delegate { return pressedAt + VamMcpBridge.PressAnswerMs; });
                Draw(w);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Click(w, UpdateText.UpdateNowLabel);
                Assert.Equal(2, Sent(sent).Count);
                // Measured from THIS press (the second, made at pressedAt + PressAnswerMs), not
                // the first: 1 ms short of its own wait, it is still waiting.
                w.Bridge.T_SetClock(delegate { return pressedAt + 2 * VamMcpBridge.PressAnswerMs - 1; });
                Draw(w);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
            // Across the tick counter's wrap: pressed 10 ms before int.MaxValue, still waiting
            // 20 ms later (past the wrap), and back once the full wait has passed.
            using (var w = new VamWorld())
            {
                Idle(w, new MemoryStream(), Controls(Newer, "available"));
                w.Bridge.T_SetClock(delegate { return int.MaxValue - 10; });
                Click(w, UpdateText.UpdateNowLabel);
                w.Bridge.T_SetClock(delegate { return unchecked(int.MaxValue + 10); });
                Draw(w);
                Assert.DoesNotContain(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                w.Bridge.T_SetClock(delegate { return unchecked(int.MaxValue - 10 + VamMcpBridge.PressAnswerMs); });
                Draw(w);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
            }
        }

        [Fact]
        public void A_press_with_no_open_link_sends_nothing_and_leaves_Update_enabled()
        {
            // With no stream nothing is written, so Update must not be disabled, waiting for an
            // answer to a press nobody heard.
            using (var w = new VamWorld())
            {
                Idle(w, new MemoryStream(), Controls(Newer, "available"));
                w.Bridge.T_SetStream(null);
                Assert.False(w.Bridge.T_RequestUpdate(VamMcpBridge.UpdateModeCheck, null, false));
                Click(w, UpdateText.UpdateNowLabel);
                Draw(w);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                Assert.DoesNotContain(UpdateText.UpdatingLabel, GUILayout.Stub_Labels);
            }
        }

        /// <summary>Every frame the panel can be in: each state, each answer (and none), with
        /// Update pressed and waiting or not.</summary>
        public static IEnumerable<object[]> PanelFrames()
        {
            // wire.UPDATE_RESULTS, written out, and no answer at all.
            string[] results = { "checked", "up_to_date", "busy", "rate_limited", "failed",
                "env_override", "saved", "hub_first", "started", null };
            foreach (string state in new[] { "available", "staged", "applied", "failed", "restarting" })
                foreach (string result in results)
                    foreach (bool busy in new[] { false, true })
                        yield return new object[] { state, result, busy };
        }

        [Theory]
        [MemberData(nameof(PanelFrames))]
        public void No_per_frame_allocation_with_the_panel_open(string state, string result, bool busy)
        {
            using (var w = new VamWorld())
            {
                Idle(w, new MemoryStream(), Controls(Newer, state, result: result));
                if (busy) w.Bridge.T_PressUpdate();
                for (int i = 0; i < 3; i++) Draw(w);   // styles, cached text, stub lists sized
                Assert.True(PanelDrawn());
                if (busy && (state == "available" || state == "restarting"))
                    Assert.Contains(UpdateText.UpdatingLabel, GUILayout.Stub_Labels);
                AssertNoFrameAllocates(w);
            }
        }

        /// <summary>The frames that run every frame while the panel stays SHUT: the panel's own
        /// checks (ObserveUpdatePanel, CurrentSetupState, the record read) still run.</summary>
        [Theory]
        [InlineData("attached")]
        [InlineData("already_shown")]
        [InlineData("not_now")]
        [InlineData("rolled_back")]
        public void No_per_frame_allocation_with_the_panel_shut(string why)
        {
            using (var w = new VamWorld())
            {
                if (why == "attached")
                {
                    Idle(w, new MemoryStream(), Controls(Newer, "available", "1"));
                }
                else if (why == "rolled_back")
                {
                    JSONClass marked = Controls(Newer, "available");
                    marked["updateRolledBack"] = "true";
                    Idle(w, new MemoryStream(), marked);
                }
                else if (why == "already_shown")
                {
                    string dir = Path.Combine(w.Root, "vam-mcp");
                    Directory.CreateDirectory(dir);
                    File.WriteAllText(Path.Combine(dir, "announced.json"), "{\"version\": \"" + Newer
                        + "\", \"state\": \"available\", \"panelVersion\": \"" + Newer
                        + "\", \"panelState\": \"available\"}");
                    Idle(w, new MemoryStream(), Controls(Newer, "available"));
                }
                else
                {
                    Idle(w, new MemoryStream(), Controls(Newer, "available"));
                    Click(w, UpdateText.NotNowLabel);
                }
                for (int i = 0; i < 3; i++) { w.Bridge.T_ObserveUpdateNotice(); Draw(w); }
                Assert.False(PanelDrawn());
                AssertNoFrameAllocates(w);
            }
        }

        [Fact]
        public void Restarting_never_says_the_restart_happens_now()
        {
            // Update now asks again for the restart; the hub waits until no call, lease or (for a
            // detached restart) AI app uses it. The words must promise no more than that.
            string panel = UpdateText.Short(UpdateText.Restarting, Newer);
            Assert.Contains(UpdateText.UpdateNowLabel + " asks it to restart as soon as nothing is using it.", panel);
            Assert.DoesNotContain("restart now", panel);
            string log = UpdateText.For(UpdateText.Restarting, Newer, true);
            Assert.Contains("To ask it to restart as soon as nothing is using it, press "
                + UpdateText.UpdateNowLabel, log);
            Assert.DoesNotContain("restart it now", log);
            // Without the controls there is no button to name.
            Assert.DoesNotContain(UpdateText.UpdateNowLabel, UpdateText.For(UpdateText.Restarting, Newer, false));
        }

        [Fact]
        public void Not_now_never_hides_a_failed_update()
        {
            // "failed" is how a person learns that the previous version can be put back, so a Not
            // now given to that version's earlier news never keeps it shut. It can be closed itself.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                var trust = Idle(w, sent, Controls(Newer, "available"));
                Click(w, UpdateText.NotNowLabel);
                Beat(w, trust, Controls(Newer, "staged"));
                Draw(w);
                Assert.False(PanelDrawn());

                Beat(w, trust, Controls(Newer, "failed"));
                Draw(w);
                Assert.True(PanelDrawn());
                Assert.Contains(UpdateText.Short(UpdateText.Failed, Newer), GUILayout.Stub_Labels);
                Click(w, UpdateText.NotNowLabel);
                Draw(w);
                Assert.False(PanelDrawn());

                // Closed for that failure, a VaM restart included.
                var again = new TestBridge();
                var t2 = Verified(again);
                again.T_SetStream(new MemoryStream());
                again.T_HandleHubFrame(t2, F(FrameType.Heartbeat, Controls(Newer, "failed")));
                again.T_ObserveSetupAt(0);
                again.T_ObserveSetupAt(SetupPanel.HoldMs);
                again.T_Setup.Close();
                again.T_ObserveUpdateNotice();
                GUILayout.Stub_Reset();
                again.T_OnGUI();
                Assert.False(PanelDrawn());
            }
        }

        [Fact]
        public void The_rolled_back_mark_is_read_from_the_hubs_own_frame()
        {
            string path = Path.Combine(WireFixturesDir(), "hub-status.json");
            JSONNode doc = JSON.Parse(File.ReadAllText(path));
            byte[] bytes = FromHex(doc["heartbeatRolledBack"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            byte[] plain = FromHex(doc["heartbeatControls"].Value);
            List<Frame> plainFrames = new FrameReader().Feed(plain, plain.Length);
            using (var w = new VamWorld())
            {
                var trust = Verified(w.Bridge);
                w.Bridge.T_HandleHubFrame(trust, frames[0]);
                Assert.True(w.Bridge.T_UpdateStatus.RolledBack);
                w.Bridge.T_HandleHubFrame(trust, plainFrames[0]);
                Assert.False(w.Bridge.T_UpdateStatus.RolledBack);
                // The mark alone changing is a new status (the same news otherwise).
                JSONClass same = Controls(Newer, "available");
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, same));
                Assert.False(w.Bridge.T_UpdateStatus.RolledBack);
                same["updateRolledBack"] = "true";
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, same));
                Assert.True(w.Bridge.T_UpdateStatus.RolledBack);
                // Only the text "true" counts (VaM's SimpleJSON keeps a JSON true as that text).
                foreach (string v in new[] { "1", "yes", "True", "" })
                {
                    JSONClass p = Controls(Newer, "available");
                    p["updateRolledBack"] = v;
                    w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, p));
                    Assert.False(w.Bridge.T_UpdateStatus.RolledBack);
                }
            }
        }

        [Fact]
        public void A_version_the_person_rolled_back_from_never_opens_the_panel_by_itself()
        {
            // After a rollback the compact panel must not open by itself to offer the version just
            // left. The hub marks that version; the setup screen offers it all the same.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                JSONClass marked = Controls(Newer, "available");
                marked["updateRolledBack"] = "true";
                var trust = Idle(w, sent, marked);
                Draw(w);
                Assert.False(PanelDrawn());
                // Not spent: the panel's memory names nothing.
                string file = Path.Combine(Path.Combine(w.Root, "vam-mcp"), "announced.json");
                Assert.Equal("", JSON.Parse(File.ReadAllText(file))["panelVersion"].Value);

                w.Bridge.T_Setup.RequestOpen();
                Draw(w);
                Assert.Contains(UpdateText.Short(UpdateText.Available, Newer), GUILayout.Stub_Labels);
                Assert.Contains(UpdateText.UpdateNowLabel, GUILayout.Stub_Buttons);
                w.Bridge.T_Setup.Close();

                // A release they did not leave opens it as usual.
                Beat(w, trust, Controls(Newest, "available"));
                Draw(w);
                Assert.True(PanelDrawn());
            }
        }

        static void AssertNoFrameAllocates(VamWorld w)
        {
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
            Action frame = delegate
            {
                w.Bridge.T_ObserveUpdateNotice();
                w.Bridge.T_OnGUI();
            };
            frame();
            GUI.Stub_Reset();
            GUILayout.Stub_Reset();
            Assert.Equal(0, AllocProbe.Measure(frame));
        }

        static string[] Keys(JSONNode node)
        {
            var keys = new List<string>();
            foreach (string k in ((JSONClass)node).Keys) keys.Add(k);
            return keys.ToArray();
        }

        /// <summary>A link to a hub that can answer while a write is in progress.</summary>
        sealed class AnsweringStream : MemoryStream
        {
            internal Action OnWrite;

            public override void Write(byte[] buffer, int offset, int count)
            {
                base.Write(buffer, offset, count);
                Action a = OnWrite;
                if (a != null) a();
            }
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
