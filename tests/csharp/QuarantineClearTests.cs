// Refusal audit phase 6c (#8): a plugin that once blocked VaM's main thread past the stall deadline
// was quarantined until VaM restarted, with no other way out -- a slow-but-correct tool too. The
// refusal now says how long it blocked and names the route; `plugin_unquarantine` clears every
// quarantine (what the restart did, minus the restart), reached only through the hub's
// client-gated vam_trust_plugin mode clear_quarantine.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class QuarantineClearTests
    {
        const string Key = "4:atom|6:Person|plugin#0_Echo";

        static JSONClass CallArgs()
        {
            var a = new JSONClass();
            a["scope"] = "atom";
            a["atom"] = "Person";
            a["storable"] = "plugin#0_Echo";
            return a;
        }

        [Fact]
        public void TheRefusalSaysHowLongItBlockedAndNamesTheRoute()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_Stall(Key, "atom", "Person", "plugin#0_Echo", 15234);

                JSONNode r = w.Bridge.T_PluginCall(CallArgs());

                Assert.False(r["ok"].AsBool);
                Assert.Contains("QUARANTINED", r["error"].Value);
                Assert.Contains("15234", r["error"].Value);
                Assert.Contains("clear_quarantine", r["error"].Value);
            }
        }

        [Fact]
        public void UnquarantineClearsEveryHostAndSaysWhatEachBlocked()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_Stall(Key, "atom", "Person", "plugin#0_Echo", 15234);

                JSONNode r = w.Bridge.T_PluginUnquarantine(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["count"].AsInt);
                Assert.Equal(Key, r["content"]["cleared"][0]["host"].Value);
                Assert.Equal(15234, r["content"]["cleared"][0]["stallMs"].AsInt);
                JSONNode again = w.Bridge.T_PluginCall(CallArgs());
                Assert.DoesNotContain("QUARANTINED", again.ToString(""));
            }
        }

        [Fact]
        public void ACLEAREDPluginThatFreezesAgainIsQuarantinedAgain()
        {
            // Review of phase 6c, C1: the watchdog's per-host latch outlived the clear, so a second
            // stall of the same host was never reported or quarantined -- an unattributed freeze on
            // every later call, the exact failure the watchdog exists to prevent.
            using (var w = new VamWorld())
            {
                w.Bridge.T_WatchdogSeesStall(Key, "atom", "Person", "plugin#0_Echo", 15000);
                Assert.Contains("QUARANTINED", w.Bridge.T_PluginCall(CallArgs()).ToString(""));

                w.Bridge.T_PluginUnquarantine(new JSONClass());
                w.Bridge.T_WatchdogSeesStall(Key, "atom", "Person", "plugin#0_Echo", 15000);

                Assert.Contains("QUARANTINED", w.Bridge.T_PluginCall(CallArgs()).ToString(""));
            }
        }

        [Fact]
        public void NothingQuarantinedClearsNothing()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_PluginUnquarantine(new JSONClass());
                Assert.True(r["ok"].AsBool);
                Assert.Equal(0, r["content"]["count"].AsInt);
            }
        }
    }
}
