// P1-33. `build_hub_ack` proves the hub knows the token, over a nonce the PLUGIN minted -- and the
// plugin never read it. The plugin DIALS OUT to 127.0.0.1:8760, so whoever holds that port receives
// the connection; an impostor cannot forge the ack, but it does not need to if skipping the ack
// still gets its requests dispatched. So these test the GATE, not just the comparison: the valid-ack
// path is one test out of eight, and the rest are the ways a peer fails to prove itself.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class HubTrustTests
    {
        const string Token = "vam-mcp-test-token";
        const string OurNonce = "9f86d081884c7d659a2feaa0c55ad015";

        //: Built the way the HUB builds it (`build_hub_ack`: role+protocol+nonce+proof over the
        //: client nonce), not the way this class checks it.
        static JSONClass Ack(string proof, string role = "hub", string protocol = "1")
        {
            var a = new JSONClass();
            a["protocol"] = protocol;
            a["role"] = role;
            a["nonce"] = "a-fresh-hub-nonce";
            if (proof != null) a["proof"] = proof;
            return a;
        }

        //: What `build_hub_ack("vam-mcp-test-token", OurNonce)` REALLY returns, taken from the
        //: python side. `ProveToken(Token, OurNonce)` would be self-consistent with whatever this
        //: plugin computes, so it would accept an ack no real hub ever sends.
        const string HubProof =
            "784e30b1acc331dc5004c192fb874619d0cc932d853e9b1fb9c2c0ba260b7cb9";

        static string GoodProof()
        {
            return HubProof;
        }

        [Fact]
        public void The_ack_this_plugin_accepts_is_the_one_the_HUB_actually_builds()
        {
            Assert.Equal(HubProof, VamMcpBridge.ProveToken(Token, OurNonce));
        }

        static Frame F(string type, JSONNode payload)
        {
            return new Frame(type, null, payload);
        }

        static VamMcpBridge.HubTrust Fresh()
        {
            return new VamMcpBridge.HubTrust(Token, OurNonce);
        }

        // --- the one direction that must SUCCEED ---------------------------------------------
        [Fact]
        public void A_hub_that_proves_token_knowledge_over_OUR_nonce_is_trusted()
        {
            var trust = Fresh();

            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Handshake, Ack(GoodProof()))));
            Assert.True(trust.Verified);
            Assert.Equal(VamMcpBridge.FrameAction.Dispatch, trust.Judge(F(FrameType.Request, new JSONClass())));
        }

        // --- and the seven that must NOT -------------------------------------------------------
        [Fact]
        public void An_ABSENT_proof_is_refused()
        {
            var trust = Fresh();

            Assert.Equal(VamMcpBridge.FrameAction.DropLink, trust.Judge(F(FrameType.Handshake, Ack(null))));
            Assert.False(trust.Verified);
        }

        [Fact]
        public void A_MALFORMED_proof_is_refused()
        {
            var trust = Fresh();

            Assert.Equal(
                VamMcpBridge.FrameAction.DropLink,
                trust.Judge(F(FrameType.Handshake, Ack("not-hex-and-far-too-short"))));
        }

        // The impostor's best move: a well-formed proof over the right nonce with the WRONG token.
        // Same length, same alphabet -- only the secret differs.
        [Fact]
        public void A_WRONG_proof_from_a_peer_that_does_not_know_the_token_is_refused()
        {
            var trust = Fresh();
            string forged = VamMcpBridge.ProveToken("a-different-token", OurNonce);

            Assert.Equal(VamMcpBridge.FrameAction.DropLink, trust.Judge(F(FrameType.Handshake, Ack(forged))));
            Assert.False(trust.Verified);
        }

        // A REPLAY: a valid proof, but over some earlier connection's nonce rather than ours. This is
        // what makes the plugin picking the challenge worth anything.
        [Fact]
        public void A_proof_over_a_DIFFERENT_nonce_is_refused_even_though_it_is_genuine()
        {
            var trust = Fresh();
            string stale = VamMcpBridge.ProveToken(Token, "an-earlier-connections-nonce");

            Assert.Equal(VamMcpBridge.FrameAction.DropLink, trust.Judge(F(FrameType.Handshake, Ack(stale))));
        }

        [Fact]
        public void An_ack_claiming_the_wrong_ROLE_or_PROTOCOL_is_refused()
        {
            Assert.Equal(
                VamMcpBridge.FrameAction.DropLink,
                Fresh().Judge(F(FrameType.Handshake, Ack(GoodProof(), role: "vam"))));
            Assert.Equal(
                VamMcpBridge.FrameAction.DropLink,
                Fresh().Judge(F(FrameType.Handshake, Ack(GoodProof(), protocol: "99"))));
        }

        // THE ATTACK THE GATE EXISTS FOR. Verifying an ack that happens to arrive, while still
        // obeying a peer that sends none, would leave this test passing a REQUEST straight through.
        [Fact]
        public void A_peer_that_SKIPS_the_ack_and_sends_a_REQUEST_is_dropped_not_obeyed()
        {
            var trust = Fresh();

            Assert.Equal(VamMcpBridge.FrameAction.DropLink, trust.Judge(F(FrameType.Request, new JSONClass())));
            Assert.False(trust.Verified);
        }

        [Fact]
        public void A_peer_that_sends_a_HEARTBEAT_before_proving_itself_is_dropped()
        {
            Assert.Equal(
                VamMcpBridge.FrameAction.DropLink,
                Fresh().Judge(F(FrameType.Heartbeat, new JSONClass())));
        }

        // Once trusted, the ordinary traffic rules apply again -- the gate must not become a
        // second filter that quietly changes what a verified hub can do.
        [Fact]
        public void After_trust_is_established_non_request_frames_are_still_merely_IGNORED()
        {
            var trust = Fresh();
            trust.Judge(F(FrameType.Handshake, Ack(GoodProof())));

            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Heartbeat, new JSONClass())));
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Response, new JSONClass())));
            Assert.True(trust.Verified);
        }

        [Fact]
        public void FixedTimeEquals_agrees_with_equality_including_on_length_and_null()
        {
            Assert.True(VamMcpBridge.HubTrust.FixedTimeEquals("abc", "abc"));
            Assert.False(VamMcpBridge.HubTrust.FixedTimeEquals("abc", "abd"));
            Assert.False(VamMcpBridge.HubTrust.FixedTimeEquals("abc", "abcd"));
            Assert.False(VamMcpBridge.HubTrust.FixedTimeEquals("abc", null));
            Assert.False(VamMcpBridge.HubTrust.FixedTimeEquals(null, "abc"));
        }
    }
}
