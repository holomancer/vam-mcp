// P4-14 state 3: what the plugin SAYS when the hub will not link, and what it must not give away.
//
// THE SHAPE OF THE PROBLEM. P1-33 made the plugin refuse any hub that does not prove itself, and made
// the refusal DELIBERATELY VAGUE ("hub did not prove itself") so a local impostor could not learn
// whether it failed on role, protocol or proof. The cost of that vagueness is that a legitimate
// VERSION SKEW -- the two halves of a two-component product installed at different versions -- looked
// identical to an attack, and SPEC 18.2 asks skew to fail-safe with a clear "run the updater".
//
// MEASURED FIRST, and the measurement moved the design: real skew never reaches the ack. The hub
// verifies OUR handshake before answering it, and on "protocol mismatch" it CLOSES without sending a
// frame. So the reachable symptom is a silent hang-up, not a bad ack, and it is indistinguishable
// from a token mismatch -- so that message names both causes rather than guessing one. The
// skew-specific message covers an ack that parses and differs, which any peer can produce.
//
// THE SECURITY PROPERTY THESE TESTS EXIST TO PIN: the specific message is a pure function of a field
// the peer chose plus a PUBLIC constant, and the vague message still covers the whole
// role-ok-and-protocol-ok space where proof discrimination would live. The action never changes: the
// link drops either way.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class VersionSkewTests
    {
        const string Token = "the-shared-secret";
        const string OurNonce = "0123456789abcdef0123456789abcdef";

        static JSONClass Ack(string proof, string role = "hub", string protocol = "1")
        {
            var p = new JSONClass();
            if (role != null) p["role"] = role;
            if (protocol != null) p["protocol"] = protocol;
            p["proof"] = proof ?? "";
            return p;
        }

        static Frame F(string type, JSONNode payload)
        {
            return new Frame(type, null, payload);
        }

        static VamMcpBridge.HubTrust Judged(JSONClass ack)
        {
            var trust = new VamMcpBridge.HubTrust(Token, OurNonce);
            Assert.Equal(
                VamMcpBridge.FrameAction.DropLink,
                trust.Judge(F(FrameType.Handshake, ack)));
            return trust;
        }

        // --- what counts as a version, which is also what counts as SAFE TO ECHO ----------------

        [Theory]
        [InlineData("1")]
        [InlineData("2")]
        [InlineData("10")]
        [InlineData("1.4")]
        [InlineData("12.34.5")]
        public void A_NUMERIC_VERSION_is_recognised(string value)
        {
            Assert.True(VamMcpBridge.HubTrust.LooksLikeProtocolVersion(value));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("v1")]
        [InlineData("1.")]
        [InlineData(".1")]
        [InlineData("1..2")]
        [InlineData("1-2")]
        [InlineData("999999999")]        // longer than any version of ours: refused on LENGTH
        [InlineData("1\nrun this")]      // the injection shape the echo has to be safe against
        [InlineData("1; DROP TABLE")]
        public void ANYTHING_ELSE_is_not(string value)
        {
            Assert.False(VamMcpBridge.HubTrust.LooksLikeProtocolVersion(value));
        }

        // --- when skew is recorded ---------------------------------------------------------------

        [Fact]
        public void AN_ACK_WHOSE_PROTOCOL_PARSES_AND_DIFFERS_records_SKEW()
        {
            Assert.Equal("3", Judged(Ack("whatever", protocol: "3")).SkewedProtocol);
        }

        // D-073: the first release speaks protocol 1; every hub from before it spoke 2. Such a hub
        // is refused as a skew, never linked.
        [Fact]
        public void A_HUB_FROM_BEFORE_PROTOCOL_1_is_refused_as_SKEW()
        {
            var trust = Judged(Ack("whatever", protocol: "2"));
            Assert.Equal("2", trust.SkewedProtocol);
            Assert.False(trust.Verified);
        }

        [Fact]
        public void A_MATCHING_PROTOCOL_records_NOTHING_even_though_the_ack_was_rejected()
        {
            // THE CASE THAT KEEPS THE GATE OPAQUE. Protocol and role are fine and only the PROOF is
            // wrong -- an impostor's normal state -- so it must fall through to the vague message.
            Assert.Null(Judged(Ack("not-the-right-proof")).SkewedProtocol);
        }

        [Theory]
        [InlineData("garbage")]
        [InlineData("")]
        [InlineData(null)]
        public void A_GARBAGE_OR_ABSENT_PROTOCOL_records_NOTHING(string protocol)
        {
            // A peer probing for a reaction gets the vague line, not a version.
            Assert.Null(Judged(Ack("whatever", protocol: protocol)).SkewedProtocol);
        }

        [Fact]
        public void A_PEER_NOT_CLAIMING_TO_BE_THE_HUB_records_NOTHING()
        {
            // Requiring role=hub costs an impostor nothing to satisfy; it just means a frame that is
            // not even shaped like our hub's ack stays in the vague bucket.
            Assert.Null(Judged(Ack("whatever", role: "vam", protocol: "3")).SkewedProtocol);
        }

        [Fact]
        public void SKEW_DOES_NOT_MAKE_A_BAD_ACK_TRUSTED()
        {
            // The whole point: a more helpful MESSAGE, never a weaker gate. `Judged` already asserts
            // the DropLink verdict; this pins the trust flag itself.
            Assert.False(Judged(Ack("whatever", protocol: "3")).Verified);
        }

        // D-094: a PROVEN ack on another protocol is the update-only link only when it says
        // `updateOnly` with a JSON true. Without it (a lenient or future hub, or a garbled key),
        // today's Skew stands: the link drops, the screen names both protocols.
        [Theory]
        [InlineData(null)]
        [InlineData("false")]
        [InlineData("1")]
        [InlineData("yes")]
        [InlineData("")]
        public void Ack_without_updateOnly_is_skew_as_before(string updateOnly)
        {
            JSONClass ack = Ack(VamMcpBridge.ProveToken(Token, OurNonce), protocol: "3");
            if (updateOnly != null) ack["updateOnly"] = updateOnly;
            ack["hubVersion"] = "99.0.0";
            var trust = Judged(ack);

            Assert.False(trust.UpdateOnly);
            Assert.False(trust.Proven);
            Assert.False(trust.Verified);
            Assert.Equal("3", trust.SkewedProtocol);
            using (var w = new VamWorld())
            {
                Assert.False(w.Bridge.T_AfterLink(trust, true));
                Assert.Equal(SetupState.Skew, w.Bridge.T_SetupState());
                Assert.Contains("protocol 3", w.Bridge.T_LinkRefusal);
            }
        }

        // --- the three messages ------------------------------------------------------------------

        static string Refusal(VamWorld w, VamMcpBridge.HubTrust trust, bool untrusted)
        {
            w.Bridge.T_ReportRefusal(trust, untrusted);
            return w.Bridge.T_LinkRefusal;
        }

        [Fact]
        public void A_SILENT_HANG_UP_NAMES_BOTH_CAUSES_AND_POINTS_AT_THE_HUBS_LOG()
        {
            // THE REACHABLE CASE, and the reason it does not simply say "run the updater": from the
            // plugin's side a rejected protocol and a rejected token are the same event. Naming one
            // would be a guess presented as a diagnosis.
            using (var w = new VamWorld())
            {
                string message = Refusal(w, new VamMcpBridge.HubTrust(Token, OurNonce), false);

                Assert.Contains("refused us", message);
                Assert.Contains("releases", message);
                Assert.Contains("tokens", message);
                Assert.Contains("log", message);
            }
        }

        [Fact]
        public void A_SKEWED_ACK_NAMES_BOTH_VERSIONS_AND_SAYS_TO_UPDATE()
        {
            using (var w = new VamWorld())
            {
                string message = Refusal(w, Judged(Ack("whatever", protocol: "3")), true);

                Assert.Contains("protocol 3", message);
                Assert.Contains("speaks 1", message);
                Assert.Contains("update VaM MCP", message);
            }
        }

        [Fact]
        public void AN_UNPROVEN_PEER_STILL_GETS_THE_VAGUE_LINE()
        {
            using (var w = new VamWorld())
            {
                string message = Refusal(w, Judged(Ack("not-the-right-proof")), true);

                Assert.Equal("the server did not prove itself; dropping link", message);
                // The property, stated as a test rather than only as a comment: the vague line names
                // no check, so it cannot tell an impostor which one it failed.
                Assert.DoesNotContain("protocol", message);
                Assert.DoesNotContain("token", message);
                Assert.DoesNotContain("proof", message);
            }
        }

        [Fact]
        public void EVERY_REFUSAL_IS_LOGGED_THROUGH_THE_SAME_THROTTLE()
        {
            // A hub that refuses us refuses every reconnect, so without this these lines would be the
            // state-1 complaint again in a new costume.
            using (var w = new VamWorld())
            {
                int[] clock = new int[] { 1000000 };
                w.Bridge.T_SetClock(delegate { return clock[0]; });

                for (int i = 0; i < 20; i++)
                    w.Bridge.T_ReportRefusal(Judged(Ack("not-the-right-proof")), true);

                int lines = 0;
                foreach (string m in w.Bridge.Logger.Stub_Messages)
                    if (m.Contains("did not prove itself")) lines++;
                Assert.Equal(1, lines);
            }
        }

        // --- reconnect pacing --------------------------------------------------------------------

        [Fact]
        public void A_CONNECTION_THAT_NEVER_PROVED_ITSELF_DOES_NOT_RESET_THE_BACKOFF()
        {
            // Before this, ANY connection that opened and closed reset the delay to 2s -- so a hub
            // that refused every handshake got hammered every 2 seconds forever, which is exactly the
            // noise state 1 removed, reintroduced through a door state 1 did not cover.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetReconnectDelayMs(30000);

                w.Bridge.T_NoteConnectionEnded(false);

                Assert.Equal(30000, w.Bridge.T_ReconnectDelayMs);
            }
        }

        [Fact]
        public void A_TRUSTED_CONNECTION_DOES_RESET_IT()
        {
            // The other half, or "never reset" would pass the test above while making a hub restart
            // wait up to 30s for no reason.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetReconnectDelayMs(30000);

                w.Bridge.T_NoteConnectionEnded(true);

                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
            }
        }

        // --- the in-game indicator ---------------------------------------------------------------

        [Fact]
        public void THE_INDICATOR_SHOWS_THE_REFUSAL_INSTEAD_OF_WAITING_FOR_THE_HUB()
        {
            // "Waiting for the hub" is actively misleading once a hub has answered and refused us: it
            // sends the user to check whether the hub is running, which it is.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_SetLinkRefusal("the hub refused us");

                w.Bridge.T_OnGUI();

                Assert.Single(GUI.Stub_Labels);
                Assert.Contains("the hub refused us", GUI.Stub_Labels[0]);
                Assert.DoesNotContain("waiting for the hub", GUI.Stub_Labels[0]);
            }
        }

        [Fact]
        public void A_REFUSAL_DOES_NOT_PUT_THE_LABEL_BACK_INTO_SCREENSHOTS()
        {
            // The state-1 ruling still holds for the new text: connected means no label, full stop.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetLinkRefusal("the hub refused us");
                w.Bridge.T_SetConnected(true);

                w.Bridge.T_OnGUI();

                Assert.Empty(GUI.Stub_Labels);
            }
        }
    }
}
