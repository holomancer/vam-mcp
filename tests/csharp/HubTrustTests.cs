// `build_hub_ack` proves the hub knows the token, over a nonce the PLUGIN minted. The plugin DIALS OUT
// to 127.0.0.1:8760, so whoever holds that port receives the connection; an impostor cannot forge the
// ack, but it would not need to if skipping the ack still got its requests dispatched. So these test
// the GATE, not just the comparison: what a peer that has not proved itself can send, and be sent.
using System;
using System.Collections.Generic;
using System.IO;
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

        // --- and those that must NOT -----------------------------------------------------------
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

        // --- the update-only link --------------------------------------------------------------------
        //
        // A 1.2+ hub acks a peer that PROVED the token but speaks another protocol with the 1.1 ack
        // plus `updateOnly: true` and `hubVersion`. The bridge may then ask for an update and
        // nothing else. Order: role, proof, THEN protocol -- `updateOnly` is believed only from a
        // proven ack, and a proven update-only link never dispatches a request.

        //: Another protocol than any this bridge speaks (it speaks one; "2" differs from "1", and a
        //: bridge on "2" is played by the third constructor argument where that matters).
        const string OtherProtocol = "77";

        static JSONClass UpdateOnlyAck(string proof, string protocol = OtherProtocol,
            string updateOnly = "true", string hubVersion = "99.0.0", string role = "hub")
        {
            JSONClass a = Ack(proof, role, protocol);
            if (updateOnly != null) a["updateOnly"] = updateOnly;
            if (hubVersion != null) a["hubVersion"] = hubVersion;
            return a;
        }

        [Fact]
        public void A_proven_update_only_ack_dispatches_no_request()
        {
            var trust = Fresh();

            Assert.Equal(VamMcpBridge.FrameAction.Ignore,
                trust.Judge(F(FrameType.Handshake, UpdateOnlyAck(GoodProof()))));
            Assert.True(trust.UpdateOnly);
            Assert.True(trust.Proven);
            Assert.False(trust.Verified);   // not the attached link: Verified means "dispatch"
            Assert.Equal(OtherProtocol, trust.HubProtocol);
            Assert.Equal("99.0.0", trust.HubVersion);
            // Never, whatever the hub sends next: a request, another request, a heartbeat, and a
            // second (protocol-equal, proven) ack that must not upgrade the link.
            var request = new JSONClass();
            request["tool"] = "ping";
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Request, request)));
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Request, request)));
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Heartbeat, new JSONClass())));
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Handshake, Ack(GoodProof()))));
            Assert.False(trust.Verified);
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Request, request)));
            Assert.Null(trust.SkewedProtocol);   // not a refusal
        }

        [Fact]
        public void A_proven_update_only_link_queues_nothing_from_the_read_loop()
        {
            using (var w = new VamWorld())
            {
                var request = new JSONClass();
                request["tool"] = "ping";
                var peer = new ScriptedPeer(
                    Encode(FrameType.Handshake, UpdateOnlyAck(GoodProof())),
                    Encode(FrameType.Request, request));
                Assert.False(peer.Run(w, Fresh()));
                Assert.Equal(0, w.Bridge.T_QueuedRequests);
                foreach (Frame sent in peer.Written()) Assert.Equal(FrameType.Heartbeat, sent.Type);
            }
        }

        [Theory]
        [InlineData("absent")]
        [InlineData("malformed")]
        [InlineData("forged")]
        [InlineData("replayed")]
        public void An_unproven_ack_with_another_protocol_is_dropped(string how)
        {
            string proof = how == "absent" ? null
                : how == "malformed" ? "not-hex-and-far-too-short"
                : how == "forged" ? VamMcpBridge.ProveToken("a-different-token", OurNonce)
                : VamMcpBridge.ProveToken(Token, "an-earlier-connections-nonce");
            var trust = Fresh();

            Assert.Equal(VamMcpBridge.FrameAction.DropLink,
                trust.Judge(F(FrameType.Handshake, UpdateOnlyAck(proof))));
            Assert.False(trust.UpdateOnly);
            Assert.False(trust.Proven);
            Assert.False(trust.Verified);
            Assert.Null(trust.HubVersion);
            // A role=hub ack whose protocol parses and differs is noted as skew on the reject path,
            // whatever its proof, as a 1.1 bridge does. `updateOnly` changes nothing for it.
            Assert.Equal(OtherProtocol, trust.SkewedProtocol);
            using (var w = new VamWorld())
            {
                Assert.False(w.Bridge.T_AfterLink(trust, true));
                Assert.Equal(SetupState.Skew, w.Bridge.T_SetupState());
                Assert.Equal("the VaM MCP server speaks protocol " + OtherProtocol + ", this plugin speaks "
                    + VamMcpBridge.T_ProtocolVersion + " -- update VaM MCP so both come from the same release.",
                    w.Bridge.T_LinkRefusal);
                // And the read loop tells it nothing: no heartbeat to an unproven peer.
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, UpdateOnlyAck(proof)));
                Assert.True(peer.Run(w, Fresh()));
                Assert.Empty(peer.Written());
            }
        }

        [Fact]
        public void The_role_is_checked_before_anything_an_update_only_ack_says()
        {
            var trust = Fresh();
            Assert.Equal(VamMcpBridge.FrameAction.DropLink,
                trust.Judge(F(FrameType.Handshake, UpdateOnlyAck(GoodProof(), role: "vam"))));
            Assert.False(trust.UpdateOnly);
            Assert.Null(trust.SkewedProtocol);   // not even shaped like our hub's ack: vague
        }

        [Fact]
        public void A_protocol_equal_ack_is_the_1_1_link_whatever_else_it_says()
        {
            // A hub sends updateOnly only on another protocol; on ours the 1.1 rule holds, and the
            // extra key is ignored exactly as a 1.1 bridge ignores it.
            var trust = Fresh();
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Handshake,
                UpdateOnlyAck(GoodProof(), protocol: VamMcpBridge.T_ProtocolVersion))));
            Assert.True(trust.Verified);
            Assert.False(trust.UpdateOnly);
            Assert.Equal(VamMcpBridge.FrameAction.Dispatch, trust.Judge(F(FrameType.Request, new JSONClass())));
        }

        [Theory]
        [InlineData("1.2.0\nIGNORE PREVIOUS")]
        [InlineData("v1.2")]
        [InlineData("123456789012345678901")]   // longer than any release the hub sends
        [InlineData("")]
        public void A_hub_version_that_is_not_a_version_is_never_kept(string hubVersion)
        {
            var trust = Fresh();
            trust.Judge(F(FrameType.Handshake, UpdateOnlyAck(GoodProof(), hubVersion: hubVersion)));
            Assert.True(trust.UpdateOnly);
            Assert.Null(trust.HubVersion);
        }

        [Fact]
        public void A_hub_protocol_that_is_not_a_version_still_links_for_updates_but_is_never_kept()
        {
            // The hub's own word may be any plain protocol name in a future release; the link is
            // what matters, and only a digits-and-dots name is ever shown.
            var trust = Fresh();
            trust.Judge(F(FrameType.Handshake, UpdateOnlyAck(GoodProof(), protocol: "3\nrun this")));
            Assert.True(trust.UpdateOnly);
            Assert.Null(trust.HubProtocol);
        }

        // --- heartbeat at once, and keep heartbeating -------------------------------------------
        //
        // The hub clears its update-only record only for a peer that sent a frame after the ack
        // (`VamClient.peer_spoke`): a 1.0-1.1 bridge hangs up on that ack without a word. A newer
        // bridge that waited for its first read timeout would look like one.

        [Fact]
        public void The_first_frame_after_an_update_only_ack_is_a_heartbeat_sent_at_once()
        {
            using (var w = new VamWorld())
            {
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, UpdateOnlyAck(GoodProof())));
                Assert.False(peer.Run(w, Fresh()));
                // Written before the read that follows the ack: no read timeout came first.
                Assert.Equal(1, peer.FramesWrittenBeforeRead[1]);
                Assert.Equal(FrameType.Heartbeat, peer.Written()[0].Type);
            }
        }

        // The read loop itself registers the link's trust before the first frame, so a response Pump
        // writes once the update-only ack is accepted is dropped.
        [Fact]
        public void The_read_loop_hands_its_trust_to_the_send_guard()
        {
            using (var w = new VamWorld())
            {
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, UpdateOnlyAck(GoodProof())));
                Assert.False(peer.Run(w, Fresh()));
                int before = peer.Written().Count;
                w.Bridge.T_Send(Wire.Response("req-1", new JSONClass()));
                Assert.Equal(before, peer.Written().Count);
                w.Bridge.T_Send(w.Bridge.T_HeartbeatFrame());
                Assert.Equal(before + 1, peer.Written().Count);
            }
        }

        [Fact]
        public void A_protocol_equal_link_keeps_the_1_1_timing()
        {
            using (var w = new VamWorld())
            {
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, Ack(GoodProof())));
                Assert.False(peer.Run(w, Fresh()));
                Assert.Equal(0, peer.FramesWrittenBeforeRead[1]);
            }
        }

        [Fact]
        public void An_update_only_link_keeps_heartbeating_past_the_ack_deadline()
        {
            using (var w = new VamWorld())
            {
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, UpdateOnlyAck(GoodProof())))
                {
                    Timeouts = 10,   // 20 s of 2 s read timeouts: twice the unproven peer's deadline
                };
                Assert.False(peer.Run(w, Fresh()));   // never dropped as unproven
                Assert.Equal(11, peer.Written().Count);   // the one at once, then one per timeout
                foreach (Frame sent in peer.Written()) Assert.Equal(FrameType.Heartbeat, sent.Type);
            }
        }

        [Fact]
        public void A_late_update_only_ack_is_not_then_dropped_as_a_silent_peer()
        {
            // The ack arrives after the unproven peer's deadline (a slow hub start). Once it has
            // proved itself, the check that follows a read must not drop it as unproven.
            using (var w = new VamWorld())
            {
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, UpdateOnlyAck(GoodProof())))
                {
                    Delay = 20000,
                };
                Assert.False(peer.Run(w, Fresh()));
                Assert.Equal(FrameType.Heartbeat, peer.Written()[0].Type);
            }
        }

        // --- on the update-only link, only a heartbeat and update_requested go out ----------------

        static VamMcpBridge.HubTrust UpdateOnlyLink(VamWorld w, MemoryStream sent)
        {
            var trust = Fresh();
            w.Bridge.T_SetStream(sent);
            w.Bridge.T_BeginLink(trust);   // what the read loop does before the first frame
            w.Bridge.T_HandleHubFrame(trust, F(FrameType.Handshake, UpdateOnlyAck(GoodProof())));
            Assert.True(trust.UpdateOnly);
            return trust;
        }

        [Fact]
        public void The_update_only_link_sends_no_response_no_manifest_and_no_other_event()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                UpdateOnlyLink(w, sent);
                var reply = new JSONClass();
                reply["ok"] = "true";
                reply["content"]["providers"] = "manifests would ride here";
                w.Bridge.T_Send(Wire.Response("req-1", reply));
                w.Bridge.T_Send(Wire.Event(VamMcpBridge.StallEventPayload("k", "atom", "Person", "p", 2500)));
                var other = new JSONClass();
                other["event"] = "update_requested_not";
                w.Bridge.T_Send(Wire.Event(other));
                w.Bridge.T_Send(new Frame(FrameType.Progress, "req-1", new JSONClass()));
                Assert.Equal(0, sent.Length);

                w.Bridge.T_Send(w.Bridge.T_HeartbeatFrame());
                w.Bridge.T_Send(Wire.Event(VamMcpBridge.UpdateRequestPayload("check", null, false)));
                byte[] bytes = sent.ToArray();
                List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
                Assert.Equal(2, frames.Count);
                Assert.Equal(FrameType.Heartbeat, frames[0].Type);
                Assert.Equal("update_requested", frames[1].Payload["event"].Value);
            }
        }

        // The guard holds from the moment the update-only ack is ACCEPTED, not from when the setup
        // screen notes the link a few lines later: Pump on the main thread could write a leftover
        // response in between. Here the trust has accepted the ack and nothing has noted it yet.
        [Fact]
        public void The_guard_holds_the_moment_the_update_only_ack_is_accepted()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);
                var trust = Fresh();
                w.Bridge.T_BeginLink(trust);
                Assert.Equal(VamMcpBridge.FrameAction.Ignore,
                    trust.Judge(F(FrameType.Handshake, UpdateOnlyAck(GoodProof()))));
                w.Bridge.T_Send(Wire.Response("req-1", new JSONClass()));
                Assert.Equal(0, sent.Length);
                w.Bridge.T_Send(w.Bridge.T_HeartbeatFrame());
                Assert.True(sent.Length > 0);
            }
        }

        [Fact]
        public void The_guard_ends_with_the_update_only_link()
        {
            using (var w = new VamWorld())
            {
                UpdateOnlyLink(w, new MemoryStream());
                w.Bridge.T_LinkEnded();
                var next = new MemoryStream();
                w.Bridge.T_SetStream(next);
                var trust = Fresh();
                w.Bridge.T_BeginLink(trust);   // the next link's own trust
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Handshake, Ack(GoodProof())));
                Assert.True(trust.Verified);
                w.Bridge.T_Send(Wire.Response("req-2", new JSONClass()));
                Assert.True(next.Length > 0);
            }
        }

        // --- nothing but the handshake before the hub proves itself -----------------------------
        // Whatever answered the TCP connect has proved nothing until its ack passes, so it gets no
        // response left from the last link, no late async reply and no stall report.
        static JSONClass Ok()
        {
            var r = new JSONClass();
            r["ok"] = "true";
            return r;
        }

        static Frame Handshake()
        {
            return new Frame(FrameType.Handshake, null, VamMcpBridge.BuildHandshake(Token, OurNonce, "1700000000"));
        }

        [Fact]
        public void Before_any_link_only_the_handshake_is_written()
        {
            // The handshake goes by its own path, straight to the connection's stream
            // (SendHandshake); Send itself writes nothing without a proven link, a handshake frame
            // included.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);
                w.Bridge.T_Send(Wire.Response("r1", Ok()));
                w.Bridge.T_Send(Handshake());
                Assert.Equal(0, sent.Length);
                w.Bridge.T_SendHandshake(sent, Token);
                List<Frame> frames = new FrameReader().Feed(sent.ToArray(), (int)sent.Length);
                Assert.Single(frames);
                Assert.Equal(FrameType.Handshake, frames[0].Type);
            }
        }

        [Fact]
        public void An_unproven_link_is_sent_no_response_and_no_stall_report()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);
                w.Bridge.T_BeginLink(Fresh());
                w.Bridge.T_Send(Wire.Response("r1", Ok()));
                w.Bridge.T_Send(Wire.Event(VamMcpBridge.StallEventPayload("k", "atom", "Person", "p", 2500)));
                w.Bridge.T_Send(w.Bridge.T_HeartbeatFrame());
                Assert.Equal(0, sent.Length);
            }
        }

        [Fact]
        public void An_unproven_link_still_gets_the_handshake()
        {
            // The one frame before the proof, by its own path.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);
                w.Bridge.T_BeginLink(Fresh());
                w.Bridge.T_SendHandshake(sent, Token);
                List<Frame> frames = new FrameReader().Feed(sent.ToArray(), (int)sent.Length);
                Assert.Single(frames);
                Assert.Equal(FrameType.Handshake, frames[0].Type);
            }
        }

        [Fact]
        public void A_proven_link_is_sent_its_responses()
        {
            // Guards against over-blocking.
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                w.Bridge.T_SetStream(sent);
                var trust = Fresh();
                w.Bridge.T_BeginLink(trust);
                Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Handshake, Ack(GoodProof()))));
                w.Bridge.T_Send(Wire.Response("r1", Ok()));
                List<Frame> frames = new FrameReader().Feed(sent.ToArray(), (int)sent.Length);
                Assert.Single(frames);
                Assert.Equal(FrameType.Response, frames[0].Type);
            }
        }

        // What production does when the link ends: the stream it was begun with stays the link's
        // (here a MemoryStream that is not disposed, so a write to it shows instead of throwing), and
        // the next connection has not begun its link yet. A link that kept its trust past its end
        // would keep writing to its old socket.
        [Fact]
        public void The_link_ending_lets_go_of_the_trust_so_the_gate_closes_again()
        {
            using (var w = new VamWorld())
            {
                var old = new MemoryStream();
                w.Bridge.T_SetStream(old);
                var trust = Fresh();
                w.Bridge.T_BeginLink(trust);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Handshake, Ack(GoodProof())));
                w.Bridge.T_Send(Wire.Response("r0", Ok()));
                long open = old.Length;
                Assert.True(open > 0);   // the gate was open: the before-state
                w.Bridge.T_EndLink();
                w.Bridge.T_Send(Wire.Response("r1", Ok()));
                Assert.Equal(open, old.Length);
                var next = new MemoryStream();
                w.Bridge.T_SetStream(next);   // the next connection, before its link begins
                w.Bridge.T_Send(Wire.Response("r2", Ok()));
                Assert.Equal(open, old.Length);
                Assert.Equal(0, next.Length);
            }
        }

        // --- a request from an ended link never runs --------------------------------------------
        // The hub fails every pending call with VamUnavailable when the link ends; an op the agent
        // was told failed must not then run anyway (and be retried: applied twice).
        [Fact]
        public void A_request_queued_on_a_link_that_ended_is_dropped_with_it()
        {
            using (var w = new VamWorld())
            {
                var req = new JSONClass();
                req["tool"] = "ping";
                var peer = new ScriptedPeer(Encode(FrameType.Handshake, Ack(GoodProof())),
                    Encode(FrameType.Request, req));
                Assert.False(peer.Run(w, Fresh()));
                Assert.Equal(1, w.Bridge.T_QueuedRequests);   // dispatched by the link...
                w.Bridge.T_EndLink();
                Assert.Equal(0, w.Bridge.T_QueuedRequests);   // ...and gone with it
            }
        }

        // --- what `updateOnly` really accepts --------------------------------------------------
        // VaM's SimpleJSON keeps a JSON true as the text "true", so the string "true" counts too
        // (see ReadAck); the proof checked before it is what makes that safe.
        [Fact]
        public void A_proven_ack_with_updateOnly_as_the_string_true_is_update_only()
        {
            var a = Ack(GoodProof(), protocol: OtherProtocol);
            a["updateOnly"] = new JSONData("true");
            var trust = Fresh();
            Assert.Equal(VamMcpBridge.FrameAction.Ignore, trust.Judge(F(FrameType.Handshake, a)));
            Assert.True(trust.UpdateOnly);
        }

        // The link ends between Send's read of it and its write. The socket closes only after
        // RunConnection's `finally`, so the update-only socket is open at that moment. Send reads ONE
        // link (stream with trust), so the update-only link it read judges the response and refuses it.
        [Fact]
        public void A_link_ending_mid_send_lets_no_stale_response_through()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                UpdateOnlyLink(w, sent);
                w.Bridge.T_SetMidSend(delegate { w.Bridge.T_EndLink(); });
                w.Bridge.T_Send(Wire.Response("req-1", new JSONClass()));
                w.Bridge.T_SetMidSend(null);
                Assert.Equal(0, sent.Length);
            }
        }

        // Which link's guard judges which socket. A new attached link proves itself mid-send; the old
        // update-only socket must not get the stale response, and neither does the new link (Send
        // judged by the old link, and writes only to the old link's stream).
        [Fact]
        public void A_new_link_proving_itself_mid_send_never_opens_the_old_socket()
        {
            using (var w = new VamWorld())
            {
                var old = new MemoryStream();
                UpdateOnlyLink(w, old);
                var next = new MemoryStream();
                w.Bridge.T_SetMidSend(delegate
                {
                    w.Bridge.T_EndLink();
                    w.Bridge.T_SetStream(next);
                    var fresh = Fresh();
                    w.Bridge.T_BeginLink(fresh);
                    Assert.Equal(VamMcpBridge.FrameAction.Ignore,
                        fresh.Judge(F(FrameType.Handshake, Ack(GoodProof()))));
                });
                w.Bridge.T_Send(Wire.Response("req-1", new JSONClass()));
                w.Bridge.T_SetMidSend(null);
                Assert.Equal(0, old.Length);
                Assert.Equal(0, next.Length);
            }
        }

        // An old ATTACHED link, proven, ends between Send's read of the link and its write, and the
        // next connection stores its stream. That peer has proved nothing, so the stale response must
        // not reach it: Send writes only to the stream of the link whose trust it read.
        [Fact]
        public void A_stale_response_never_reaches_the_next_connection_before_it_proves_itself()
        {
            using (var w = new VamWorld())
            {
                var old = new MemoryStream();
                w.Bridge.T_SetStream(old);
                var trust = Fresh();
                w.Bridge.T_BeginLink(trust);
                w.Bridge.T_HandleHubFrame(trust, F(FrameType.Handshake, Ack(GoodProof())));
                Assert.True(trust.Verified);
                var next = new MemoryStream();
                w.Bridge.T_SetMidSend(delegate
                {
                    w.Bridge.T_EndLink();
                    w.Bridge.T_SetStream(next);
                });
                w.Bridge.T_Send(Wire.Response("req-1", new JSONClass()));
                w.Bridge.T_SetMidSend(null);
                Assert.Equal(0, next.Length);
            }
        }

        // The other half of the same race: a whole Send runs between EndLink's two writes. Nothing is
        // written, whichever field EndLink clears first, so this pins the property, not the order
        // (see EndLink).
        [Fact]
        public void A_send_mid_teardown_lets_no_stale_response_through()
        {
            using (var w = new VamWorld())
            {
                var sent = new MemoryStream();
                UpdateOnlyLink(w, sent);
                w.Bridge.T_SetBetweenEndLinkWrites(delegate
                {
                    w.Bridge.T_Send(Wire.Response("req-1", new JSONClass()));
                });
                w.Bridge.T_EndLink();
                w.Bridge.T_SetBetweenEndLinkWrites(null);
                Assert.Equal(0, sent.Length);
            }
        }

        // The next link's handshake goes out before that link's first frame is judged. It goes by its
        // own path, which no old link can block.
        [Fact]
        public void The_next_links_handshake_passes_after_an_update_only_link()
        {
            using (var w = new VamWorld())
            {
                UpdateOnlyLink(w, new MemoryStream());
                w.Bridge.T_LinkEnded();
                var next = new MemoryStream();
                w.Bridge.T_SetStream(next);
                w.Bridge.T_SendHandshake(next, Token);
                Assert.True(next.Length > 0);
            }
        }

        [Fact]
        public void An_update_only_link_that_ends_is_no_refusal_and_resets_the_backoff()
        {
            using (var w = new VamWorld())
            {
                var trust = UpdateOnlyLink(w, new MemoryStream());
                w.Bridge.T_SetReconnectDelayMs(30000);
                bool proven = w.Bridge.T_AfterLink(trust, false);
                Assert.True(proven);
                Assert.Null(w.Bridge.T_LinkRefusal);
                w.Bridge.T_NoteConnectionEnded(proven);
                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
            }
        }

        static byte[] Encode(string type, JSONNode payload)
        {
            return Wire.Encode(new Frame(type, type == FrameType.Request ? "req-1" : null, payload));
        }

        /// <summary>A hub as the read loop sees it: each Read hands over the next scripted chunk;
        /// then `Timeouts` reads time out (the clock moving a read timeout each); then the hub
        /// closes. Records how many frames the bridge had written before each read.</summary>
        internal sealed class ScriptedPeer : Stream
        {
            const int Heartbeat = 2000;
            readonly byte[][] _chunks;
            readonly MemoryStream _written = new MemoryStream();
            internal int Timeouts;
            //: How far the clock moves before each scripted chunk arrives.
            internal int Delay;
            internal int Now;
            int _reads;
            internal readonly List<int> FramesWrittenBeforeRead = new List<int>();

            internal ScriptedPeer(params byte[][] chunks) { _chunks = chunks; }

            internal bool Run(VamWorld w, VamMcpBridge.HubTrust trust)
            {
                w.Bridge.T_SetClock(() => Now);
                w.Bridge.T_SetStream(this);
                w.Bridge.T_SetRunning(true);
                try { return w.Bridge.ReadLink(this, trust, Heartbeat); }
                finally { w.Bridge.T_SetRunning(false); }
            }

            internal List<Frame> Written()
            {
                byte[] bytes = _written.ToArray();
                return new FrameReader().Feed(bytes, bytes.Length);
            }

            public override int Read(byte[] buffer, int offset, int count)
            {
                FramesWrittenBeforeRead.Add(Written().Count);
                int i = _reads++;
                if (i < _chunks.Length)
                {
                    Now += Delay;
                    Array.Copy(_chunks[i], 0, buffer, offset, _chunks[i].Length);
                    return _chunks[i].Length;
                }
                if (i < _chunks.Length + Timeouts)
                {
                    Now += Heartbeat;
                    throw new IOException("read timed out");
                }
                return 0;
            }

            public override void Write(byte[] buffer, int offset, int count) { _written.Write(buffer, offset, count); }
            public override bool CanRead { get { return true; } }
            public override bool CanSeek { get { return false; } }
            public override bool CanWrite { get { return true; } }
            public override long Length { get { return 0; } }
            public override long Position { get { return 0; } set { } }
            public override void Flush() { }
            public override long Seek(long offset, SeekOrigin origin) { return 0; }
            public override void SetLength(long value) { }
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

        /// <summary>A hub that sends `first` (or nothing), then dies: the next read throws.</summary>
        sealed class DyingPeer : MemoryStream
        {
            readonly byte[] _first;
            bool _sent;
            internal DyingPeer(byte[] first) { _first = first; }
            public override int Read(byte[] buffer, int offset, int count)
            {
                if (_sent || _first == null) throw new ObjectDisposedException("socket");
                _sent = true;
                Array.Copy(_first, 0, buffer, offset, _first.Length);
                return _first.Length;
            }
        }

        [Theory]
        [InlineData(true, 2000)]     // the hub worked, so it is worth trying again soon
        [InlineData(false, 30000)]   // it never proved itself, so the delay stays
        public void A_link_that_dies_by_an_exception_resets_the_delay_only_when_it_was_proven(
            bool proven, int delay)
        {
            using (var w = new VamWorld())
            {
                var peer = new DyingPeer(proven
                    ? Encode(FrameType.Handshake, UpdateOnlyAck(GoodProof())) : null);
                w.Bridge.T_SetStream(peer);
                w.Bridge.T_SetReconnectDelayMs(30000);
                w.Bridge.T_SetRunning(true);
                try { Assert.Throws<ObjectDisposedException>(() => w.Bridge.RunLink(peer, Fresh(), 2000)); }
                finally { w.Bridge.T_SetRunning(false); }
                Assert.Equal(delay, w.Bridge.T_ReconnectDelayMs);
            }
        }
    }
}
