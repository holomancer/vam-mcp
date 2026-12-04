// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Final review 2026-11-18 (bridge, important): a peer that accepts the TCP connection and then says
// NOTHING kept the link open forever. The read loop answered every read timeout with a heartbeat --
// handing an unproven peer the plugin's runtime status -- and the setup screen sat on "Checking..."
// because no outcome ever arrived. A hub that is ours answers the handshake at once; one that has
// not done so within the deadline is treated as one that failed to prove itself.
using Xunit;

namespace VamMcp.Tests
{
    public class AckDeadlineTests
    {
        const int Heartbeat = 2000;

        [Fact]
        public void AnUnprovenPeerGetsNoHeartbeat()
        {
            Assert.Equal(VamMcpBridge.ReadTimeoutAction.Wait,
                VamMcpBridge.OnReadTimeout(false, 3000, Heartbeat));
        }

        [Fact]
        public void AnUnprovenPeerPastTheDeadlineIsDropped()
        {
            Assert.Equal(VamMcpBridge.ReadTimeoutAction.DropLink,
                VamMcpBridge.OnReadTimeout(false, 10001, Heartbeat));
        }

        [Fact]
        public void TheDeadlineIsAtLeastTenSeconds()
        {
            Assert.Equal(10000, VamMcpBridge.AckDeadlineMs(Heartbeat));
            Assert.Equal(VamMcpBridge.ReadTimeoutAction.Wait,
                VamMcpBridge.OnReadTimeout(false, 10000, Heartbeat));
        }

        [Fact]
        public void TheDeadlineGrowsWithALongHeartbeat()
        {
            // A slow heartbeat means long read timeouts: the deadline must cover two of them, or a
            // peer could be dropped on the very first tick.
            Assert.Equal(16000, VamMcpBridge.AckDeadlineMs(8000));
            Assert.Equal(VamMcpBridge.ReadTimeoutAction.Wait,
                VamMcpBridge.OnReadTimeout(false, 12000, 8000));
        }

        /// <summary>A peer as the read loop sees it: each Read either times out (IOException) or
        /// hands over one byte, and the clock moves on by a read timeout each time.</summary>
        sealed class PeerStream : System.IO.Stream
        {
            public bool Drips;
            public int Reads;
            public int Writes;
            public int Now;

            public override int Read(byte[] buffer, int offset, int count)
            {
                Reads++;
                Now += Heartbeat;
                if (Reads > 100) return 0;   // the loop never gave up: end it so the test fails
                if (!Drips) throw new System.IO.IOException("read timed out");
                // A header declaring a 1000-byte frame, then filler: never a whole frame.
                byte[] header = { 0x00, 0x00, 0x03, 0xE8 };
                buffer[offset] = Reads <= header.Length ? header[Reads - 1] : (byte)0x20;
                return 1;
            }

            public override void Write(byte[] buffer, int offset, int count) { Writes++; }
            public override bool CanRead { get { return true; } }
            public override bool CanSeek { get { return false; } }
            public override bool CanWrite { get { return true; } }
            public override long Length { get { return 0; } }
            public override long Position { get { return 0; } set { } }
            public override void Flush() { }
            public override long Seek(long offset, System.IO.SeekOrigin origin) { return 0; }
            public override void SetLength(long value) { }
        }

        static bool RunAgainst(VamWorld w, PeerStream peer)
        {
            w.Bridge.T_SetClock(() => peer.Now);
            w.Bridge.T_SetStream(peer);
            w.Bridge.T_SetRunning(true);
            try { return w.Bridge.ReadLink(peer, new VamMcpBridge.HubTrust("t", "n"), Heartbeat); }
            finally { w.Bridge.T_SetRunning(false); }
        }

        [Fact]
        public void ASilentPeerIsDroppedAndToldNothing()
        {
            using (var w = new VamWorld())
            {
                var peer = new PeerStream();
                Assert.True(RunAgainst(w, peer), "the link stayed up for " + peer.Reads + " reads");
                Assert.Equal(0, peer.Writes);
                Assert.InRange(peer.Reads, 5, 7);   // 10 s at 2 s a read
            }
        }

        [Fact]
        public void APeerDrippingPartOfAFrameIsDroppedToo()
        {
            using (var w = new VamWorld())
            {
                var peer = new PeerStream { Drips = true };
                Assert.True(RunAgainst(w, peer), "the link stayed up for " + peer.Reads + " reads");
                Assert.InRange(peer.Reads, 5, 7);
            }
        }

        [Fact]
        public void AProvenHubGetsAHeartbeatHoweverLongTheLinkHasRun()
        {
            Assert.Equal(VamMcpBridge.ReadTimeoutAction.Heartbeat,
                VamMcpBridge.OnReadTimeout(true, 3600000, Heartbeat));
        }
    }
}
