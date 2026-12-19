// BepInEx's ConfigFile.Bind SAVES vam.mcp.bridge.cfg, and a transient lock on the file (a scan, an
// indexer) throws "IOException: Sharing violation". Out of Awake that would leave the whole bridge
// dead for the VaM session, with nothing in-game to say so. A failed Bind has already registered
// its entry, so asking again returns it without another save: a short retry rides out the lock.
using System;
using System.IO;
using Xunit;

namespace VamMcp.Tests
{
    public class ConfigBindRetryTests
    {
        static void NoPause(int ms) { }

        [Fact]
        public void IT_PAUSES_BETWEEN_TRIES_and_not_after_the_last()
        {
            // A lock from a scan needs a moment to clear; retrying in a tight loop would fail five
            // times within the same instant.
            var pauses = new System.Collections.Generic.List<int>();
            Assert.Throws<IOException>(delegate
            {
                VamMcpBridge.BindRetrying<int>(delegate { throw new IOException("Sharing violation"); }, pauses.Add);
            });
            Assert.Equal(VamMcpBridge.ConfigBindAttempts - 1, pauses.Count);
            Assert.All(pauses, ms => Assert.Equal(VamMcpBridge.ConfigBindPauseMs, ms));
            Assert.True(VamMcpBridge.ConfigBindPauseMs >= 50, "the pause must give a lock time to clear");
        }

        [Fact]
        public void A_TRANSIENT_SHARING_VIOLATION_IS_RETRIED()
        {
            int calls = 0;
            int got = VamMcpBridge.BindRetrying(delegate
            {
                calls++;
                if (calls < 3) throw new IOException("Sharing violation on path vam.mcp.bridge.cfg");
                return 42;
            }, NoPause);
            Assert.Equal(42, got);
            Assert.Equal(3, calls);
        }

        [Fact]
        public void A_LOCK_THAT_NEVER_CLEARS_STILL_SAYS_SO()
        {
            int calls = 0;
            Assert.Throws<IOException>(delegate
            {
                VamMcpBridge.BindRetrying<int>(delegate
                {
                    calls++;
                    throw new IOException("Sharing violation");
                }, NoPause);
            });
            Assert.Equal(VamMcpBridge.ConfigBindAttempts, calls);
        }

        [Fact]
        public void ANY_OTHER_ERROR_IS_NOT_RETRIED()
        {
            int calls = 0;
            Assert.Throws<ArgumentException>(delegate
            {
                VamMcpBridge.BindRetrying<int>(delegate
                {
                    calls++;
                    throw new ArgumentException("bad key");
                }, NoPause);
            });
            Assert.Equal(1, calls);
        }
    }
}
