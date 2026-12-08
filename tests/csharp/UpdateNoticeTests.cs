// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Update channel (spec 7.4.2): ONE line in VaM's message log per new version per state, worded by
// the bridge. The hub sends only a version-shaped `latestRelease` and a fixed `updateState` on the
// status heartbeat; the bridge ignores anything else, never repeats a line after a reconnect or a
// VaM restart (it remembers what it said in <VaM>/vam-mcp/announced.json), and allocates nothing
// per frame.
using System;
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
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
                Hear(w, News("1.2.0", "available"));
                Assert.Single(Logged());
                string line = Logged()[0];
                Assert.Contains("VaM MCP 1.2.0 is available", line);
                Assert.Contains("ask your AI app to update VaM MCP", line);
                // Review of #310, I2: the release zip ships no `vam-mcp` command, so the line
                // names the agent tool and spells the bundle's own command from the VaM folder.
                Assert.Contains("vam_mcp_update", line);
                Assert.Contains(@"vam-mcp\python\python.exe vam-mcp\boot.py update --apply", line);
                Assert.Contains("VaM closed", line);
                Assert.DoesNotContain("\n", line);
            }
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
                Assert.Single(Logged());
                Assert.Contains("1.2.0", Logged()[0]);
            }
        }

        [Fact]
        public void THE_SAME_NEWS_AGAIN_SAYS_NOTHING_more_frames_or_a_reconnect()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News("1.2.0", "available"));
                for (int i = 0; i < 5; i++) w.Bridge.T_ObserveUpdateNotice();
                Hear(w, News("1.2.0", "available"));   // a reconnect: a new trust, the same news
                Assert.Single(Logged());
            }
        }

        [Fact]
        public void A_VAM_RESTART_DOES_NOT_REPEAT_IT()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News("1.2.0", "staged"));
                var again = new TestBridge();    // the next VaM session: a fresh plugin, same folder
                var trust = Verified(again);
                again.T_HandleHubFrame(trust, F(FrameType.Heartbeat, News("1.2.0", "staged")));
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
                Hear(w, News("1.2.0", "available"));
                Hear(w, News("1.2.0", "staged"));
                Hear(w, News("1.2.0", "applied"));
                Hear(w, News("1.3.0", "available"));
                Assert.Equal(4, Logged().Count);
                Assert.Contains("downloaded", Logged()[1]);
                Assert.Contains("Close VaM", Logged()[1]);
                Assert.Contains("Restart VaM", Logged()[2]);
                Assert.Contains("1.3.0", Logged()[3]);
            }
        }

        [Fact]
        public void A_FAILED_UPDATE_POINTS_AT_THE_ROLLBACK()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News("1.2.0", "failed"));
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
        [InlineData("1.2.3.4.5.6.7.8.9.10.1")]   // 21 characters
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
        public void TWENTY_CHARACTERS_IS_STILL_A_VERSION()
        {
            using (var w = new VamWorld())
            {
                Logged().Clear();
                Hear(w, News("1.2.3.4.5.6.7.8.9.10", "available"));   // 20 characters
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
                Hear(w, News("1.2.0", state));
                Assert.Empty(Logged());
            }
        }

        // Review I3: the hub's news can be a minute old, and an attach used to re-send it. A
        // bridge that already IS the version must not be told to install or restart for it, nor
        // that it failed to load.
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
        public void A_FAILED_LOAD_OF_AN_OLDER_VERSION_IS_STILL_SAID()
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
                Hear(w, News("1.2.0", "applied"));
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
                    w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, News("1.2.0", "available"))));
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
                    Hear(w, News("1.2.0", "available"));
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
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Heartbeat, News("1.2.0", "available")));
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
                Hear(w, News("1.2.0", "available"));
                Hear(w, News("1.2.0", "available"));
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
                Hear(w, News("1.2.0", "available"));
                Assert.Single(Logged());
                Assert.DoesNotContain("EVIL", Logged()[0]);
            }
        }

        [Fact]
        public void EVERY_LINE_IS_ASCII()
        {
            foreach (string state in new[] { "available", "staged", "applied", "failed" })
            {
                string line = UpdateText.For(state, "1.2.0");
                Assert.NotNull(line);
                foreach (char c in line) Assert.True(c >= 32 && c < 127, "non-ASCII in: " + line);
            }
            Assert.Null(UpdateText.For("pwned", "1.2.0"));
        }

        [Fact]
        public void A_FRAME_WITH_NOTHING_NEW_ALLOCATES_NOTHING()
        {
            // OnGUI and Update run every frame with GC held off by the CPU patch: the steady state
            // must not allocate.
            using (var w = new VamWorld())
            {
                Hear(w, News("1.2.0", "available"));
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
