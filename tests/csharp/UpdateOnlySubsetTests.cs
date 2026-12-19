// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The update-only subset, the bridge's half. tests/fixtures/update_only/subset.json holds what a
// hub and a bridge on DIFFERENT wire protocols must still say to each other, for every future
// version: the bridge's handshake, the hub's two acks, the four `update_requested` frames and the
// status heartbeat. NEVER EDITED (see its README): a change that fails here is a compatibility
// break that needs a decision of its own, not a new recording.
//
// The fixture's bridge speaks protocol 2 and its hub protocol 1. This bridge speaks one protocol,
// so the tests play the fixture's bridge through HubTrust's protocol argument and
// BuildHandshake's: the frames, their bytes and the trust rules are what is pinned.
using System.Collections.Generic;
using System.IO;
using System.Text;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UpdateOnlySubsetTests
    {
        static JSONNode Subset()
        {
            string dir = Directory.GetCurrentDirectory();
            while (dir != null && !File.Exists(Path.Combine(dir, "pyproject.toml")))
                dir = Path.GetDirectoryName(dir);
            Assert.NotNull(dir);
            return JSON.Parse(File.ReadAllText(
                Path.Combine(Path.Combine(Path.Combine(dir, "tests"), "fixtures"),
                    Path.Combine("update_only", "subset.json"))));
        }

        static string ToHex(byte[] bytes)
        {
            var sb = new StringBuilder(bytes.Length * 2);
            foreach (byte b in bytes) sb.Append(b.ToString("x2"));
            return sb.ToString();
        }

        static byte[] FromHex(string hex)
        {
            var bytes = new byte[hex.Length / 2];
            for (int i = 0; i < bytes.Length; i++)
                bytes[i] = System.Convert.ToByte(hex.Substring(i * 2, 2), 16);
            return bytes;
        }

        static Frame One(string hex)
        {
            byte[] bytes = FromHex(hex);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            return frames[0];
        }

        /// <summary>A frame's JSON body with one piece of text replaced, framed again.</summary>
        static Frame Unmasked(string hex, string mask, string value)
        {
            byte[] bytes = FromHex(hex);
            string body = Encoding.UTF8.GetString(bytes, 4, bytes.Length - 4).Replace(mask, value);
            byte[] raw = Encoding.UTF8.GetBytes(body);
            var framed = new byte[4 + raw.Length];
            framed[0] = (byte)(raw.Length >> 24);
            framed[1] = (byte)(raw.Length >> 16);
            framed[2] = (byte)(raw.Length >> 8);
            framed[3] = (byte)raw.Length;
            System.Array.Copy(raw, 0, framed, 4, raw.Length);
            return One(ToHex(framed));
        }

        [Fact]
        public void The_handshake_is_the_frozen_bytes()
        {
            JSONNode h = Subset()["handshake"];
            Frame frozen = One(h["frame"].Value);
            string nonce = frozen.Payload["nonce"].Value;
            string ts = frozen.Payload["ts"].Value;
            Assert.Equal("2", frozen.Payload["protocol"].Value);

            JSONClass built = VamMcpBridge.BuildHandshake(h["token"].Value, nonce, ts, "2");
            Assert.Equal(h["frame"].Value, ToHex(Wire.Encode(new Frame(FrameType.Handshake, null, built))));
            // With no protocol given, as the plugin calls it, the handshake names this bridge's own.
            JSONClass ours = VamMcpBridge.BuildHandshake(h["token"].Value, nonce, ts);
            Assert.Equal(VamMcpBridge.T_ProtocolVersion, ours["protocol"].Value);
        }

        [Fact]
        public void The_update_only_ack_links_a_bridge_on_another_protocol_for_updates_only()
        {
            JSONNode a = Subset()["ackUpdateOnly"];
            var trust = new VamMcpBridge.HubTrust(a["token"].Value, a["clientNonce"].Value, "2");
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(One(a["frame"].Value)));
            Assert.True(trust.UpdateOnly);
            Assert.False(trust.Verified);
            Assert.Equal("1", trust.HubProtocol);
            // The mask is not a version, so nothing of it is kept; a real version is.
            Assert.Null(trust.HubVersion);
            var real = new VamMcpBridge.HubTrust(a["token"].Value, a["clientNonce"].Value, "2");
            real.Judge(Unmasked(a["frame"].Value, a["versionMask"].Value, VamMcpBridge.PluginVersion));
            Assert.True(real.UpdateOnly);
            Assert.Equal(VamMcpBridge.PluginVersion, real.HubVersion);
        }

        [Fact]
        public void The_update_only_ack_over_another_nonce_links_nothing()
        {
            JSONNode a = Subset()["ackUpdateOnly"];
            var trust = new VamMcpBridge.HubTrust(a["token"].Value, "a-different-nonce", "2");
            Assert.Equal(VamMcpBridge.FrameAction.DropLink, trust.Judge(One(a["frame"].Value)));
            Assert.False(trust.UpdateOnly);
        }

        [Fact]
        public void The_protocol_equal_ack_verifies_an_equal_bridge_and_is_skew_to_one_on_another()
        {
            JSONNode a = Subset()["ackProtocolEqual"];
            var equal = new VamMcpBridge.HubTrust(a["token"].Value, a["clientNonce"].Value, "1");
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, equal.Judge(One(a["frame"].Value)));
            Assert.True(equal.Verified);
            Assert.False(equal.UpdateOnly);

            var other = new VamMcpBridge.HubTrust(a["token"].Value, a["clientNonce"].Value, "2");
            Assert.Equal(VamMcpBridge.FrameAction.DropLink, other.Judge(One(a["frame"].Value)));
            Assert.False(other.UpdateOnly);
            Assert.Equal("1", other.SkewedProtocol);
        }

        [Theory]
        [InlineData("check", "check", null, false)]
        [InlineData("apply", "apply", null, false)]
        [InlineData("set_auto_on", "set", "auto_update", true)]
        [InlineData("set_check_off", "set", "update_check", false)]
        public void The_update_requested_frames_are_the_frozen_bytes(string key, string mode, string setting, bool on)
        {
            string frozen = Subset()["updateRequested"][key].Value;
            Assert.Equal(frozen, ToHex(Wire.Encode(Wire.Event(VamMcpBridge.UpdateRequestPayload(mode, setting, on)))));
        }

        [Fact]
        public void The_heartbeat_is_read_on_the_update_only_link_and_a_press_writes_the_frozen_bytes()
        {
            JSONNode subset = Subset();
            JSONNode a = subset["ackUpdateOnly"];
            JSONNode beat = subset["heartbeat"];
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);
                var trust = new VamMcpBridge.HubTrust(a["token"].Value, a["clientNonce"].Value, "2");
                w.Bridge.T_BeginLink(trust);   // what the read loop does before the first frame
                w.Bridge.T_HandleHubFrame(trust, One(a["frame"].Value));
                Assert.True(trust.UpdateOnly);
                w.Bridge.T_HandleHubFrame(trust, One(beat["frame"].Value));

                Assert.Equal(beat["aiSessions"].AsInt, w.Bridge.T_AiSessions);
                Assert.Equal(SetupState.UpdateOnly, w.Bridge.T_SetupState());
                UpdateStatus s = w.Bridge.T_UpdateStatus;
                Assert.NotNull(s);
                Assert.Equal(beat["news"]["latest_release"].Value, s.Version);
                Assert.Equal(beat["news"]["update_state"].Value, s.State);
                Assert.Equal(1, s.AutoUpdate);
                Assert.Equal(1, s.UpdateCheck);
                Assert.Equal(beat["news"]["result"].Value, s.Result);

                JSONNode frozen = subset["updateRequested"];
                Assert.True(w.Bridge.T_RequestUpdate("check", null, false));
                Assert.True(w.Bridge.T_RequestUpdate("apply", null, false));
                Assert.True(w.Bridge.T_RequestUpdate("set", "auto_update", true));
                Assert.True(w.Bridge.T_RequestUpdate("set", "update_check", false));
                Assert.Equal(frozen["check"].Value + frozen["apply"].Value + frozen["set_auto_on"].Value
                    + frozen["set_check_off"].Value, ToHex(sent.ToArray()));
            }
        }
    }
}
