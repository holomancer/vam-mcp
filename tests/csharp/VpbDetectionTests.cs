// P3-07 slice 1: does the bridge report whether VPB is loaded?
//
// The task's acceptance is "VPB tools appear when VPB is present; degrade cleanly when absent", and
// neither half can be built until the hub can TELL. `ping` now carries it.
//
// DETECTED BY CAPABILITY, NEVER BY CONFIG -- the stance the bridge already takes elsewhere. What
// matters is whether the assembly is loaded in THIS process; a config file or an install marker can
// claim a plugin is present when it is not, and the reverse.
//
// The unit tier runs with VPB genuinely absent, which is exactly the case the acceptance's second
// half names, so ABSENCE is the condition under test here. The present-case cannot be faked from
// inside the same process -- a type that is not loaded cannot be made loaded -- so it stays a
// live-only claim and is NOT asserted as if it were covered.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class VpbDetectionTests
    {
        static JSONNode Ping(VamWorld w)
        {
            var payload = new JSONClass();
            payload["tool"] = "ping";
            payload["arguments"] = new JSONClass();
            return w.Bridge.T_Dispatch(payload, "req-1");
        }

        [Fact]
        public void PingReportsVpbAbsentWhenItIsNotLoaded()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Ping(w)["content"];

                // The field must be PRESENT and false -- not missing. A hub that cannot distinguish
                // "absent" from "the bridge did not say" would have to guess, and guessing wrong in
                // the safe direction means the adapter never appears for anyone.
                //
                // ASSERTED ON THE SERIALISED JSON, and that detail is the test. My first version
                // used Assert.NotNull(c["vpb"]) plus AsBool -- and a mutation DELETING the field
                // entirely left it green, because SimpleJSON hands back a default node for a
                // missing key, so `present` reads false whether the bridge said false or said
                // nothing at all. The assertion that claimed to tell those apart was the one thing
                // that could not.
                string json = c.ToString("");
                Assert.Contains("\"vpb\"", json);
                Assert.Contains("\"present\"", json);
                Assert.False(c["vpb"]["present"].AsBool);
            }
        }

        [Fact]
        public void AnAbsentVpbIsNotAnErrorAnywhereInThePingReport()
        {
            // "Degrade cleanly" starts here: with no VPB the ping is still a healthy ping, so the
            // hub keeps working for the overwhelming majority of installs that do not have it.
            using (var w = new VamWorld())
            {
                JSONNode r = Ping(w);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("", r["content"]["vpb"]["error"].Value);
            }
        }

        [Fact]
        public void NoVersionIsClaimedWhenVpbIsAbsent()
        {
            // A version string invented for a plugin that is not there would be worse than none:
            // any version-resilience logic downstream would branch on fiction.
            using (var w = new VamWorld())
            {
                JSONNode vpb = Ping(w)["content"]["vpb"];
                Assert.Equal("", vpb["version"].Value);
            }
        }
    }
}
