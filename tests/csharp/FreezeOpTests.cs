// P3-33. A golden diff compares two captures of an untouched scene, so the scene has to actually
// BE untouched. Measured 2026-07-28 it is not: the unchanged-scene diff on a live Person is 0.0286
// against a 0.02 tolerance, and a per-pixel breakdown put 100% of that difference on SUBJECT pixels
// (background mean |diff| 0.0028, max 11 of 255). The capture path is stable; the Person is not.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class FreezeOpTests
    {
        static JSONClass Args(string on)
        {
            var a = new JSONClass();
            if (on != null) a["on"] = on;
            return a;
        }

        [Fact]
        public void Freezing_calls_VaMs_own_setter_and_reports_the_READ_BACK_state()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = w.Bridge.T_FreezeOp(Args("true"));

                Assert.True(w.Controller.freezeAnimation);   // VaM's own lever really moved
                Assert.True(reply["content"]["frozen"].AsBool);
                Assert.False(reply["content"]["queried"].AsBool);
            }
        }

        [Fact]
        public void Unfreezing_is_the_same_path_in_reverse()
        {
            using (var w = new VamWorld())
            {
                w.Controller.SetFreezeAnimation(true);

                JSONNode reply = w.Bridge.T_FreezeOp(Args("false"));

                Assert.False(w.Controller.freezeAnimation);
                Assert.False(reply["content"]["frozen"].AsBool);
            }
        }

        [Fact]
        public void Omitting_on_is_a_pure_QUERY_that_changes_nothing()
        {
            // This is what lets a driver RESTORE the caller's state instead of guessing it. A query
            // that silently set the value to its default would corrupt the thing it is reading.
            using (var w = new VamWorld())
            {
                w.Controller.SetFreezeAnimation(true);

                JSONNode reply = w.Bridge.T_FreezeOp(Args(null));

                Assert.True(w.Controller.freezeAnimation);   // UNCHANGED by the read
                Assert.True(reply["content"]["frozen"].AsBool);
                Assert.True(reply["content"]["queried"].AsBool);
            }
        }

        [Fact]
        public void An_EMPTY_on_is_not_a_provided_value_and_does_not_set()
        {
            using (var w = new VamWorld())
            {
                w.Controller.SetFreezeAnimation(true);

                JSONNode reply = w.Bridge.T_FreezeOp(Args(""));

                Assert.True(w.Controller.freezeAnimation);
                Assert.True(reply["content"]["queried"].AsBool);
            }
        }

        [Fact]
        public void The_SETTER_works_even_when_the_AGGREGATE_stays_true()
        {
            // The three-run misdiagnosis, pinned. `freezeAnimation` is
            // `_freezeAnimation || isLoading || resetSimulation || !autoSimulation`, so with a
            // holder set the aggregate reads true no matter what this op does -- and the old note
            // blamed the setter for it.
            using (var w = new VamWorld())
            {
                w.Controller.SetFreezeAnimation(true);
                w.Controller.autoSimulation = false;   // the holder

                JSONNode reply = w.Bridge.T_FreezeOp(Args("false"));
                JSONNode content = reply["content"];

                Assert.False(w.Controller.Stub_FreezeFlag);       // the setter DID work
                Assert.True(content["frozen"].AsBool);            // the aggregate is still true
                Assert.True(content["flagMasked"].AsBool);        // and the op says so
                Assert.True(content["holders"]["autoSimulationOff"].AsBool);
                Assert.Contains("autoSimulation is off", content["note"].Value);
            }
        }

        [Fact]
        public void Each_HOLDER_is_named_individually()
        {
            using (var w = new VamWorld())
            {
                w.Controller.isLoading = true;

                JSONNode content = w.Bridge.T_FreezeOp(Args("false"))["content"];

                Assert.True(content["holders"]["isLoading"].AsBool);
                Assert.False(content["holders"]["autoSimulationOff"].AsBool);
                Assert.Contains("isLoading", content["note"].Value);
            }
        }

        [Fact]
        public void With_NO_holder_the_aggregate_is_a_verdict_on_this_ops_own_flag()
        {
            // The other direction: nothing masking, so `frozen` really does answer the request and
            // `flagMasked` must not claim otherwise.
            using (var w = new VamWorld())
            {
                JSONNode content = w.Bridge.T_FreezeOp(Args("true"))["content"];

                Assert.True(content["frozen"].AsBool);
                Assert.False(content["flagMasked"].AsBool);
                Assert.DoesNotContain("note", content.ToString());
            }
        }

        [Fact]
        public void An_UNEXPLAINED_refusal_is_reported_as_unexplained()
        {
            // If the aggregate disagrees with the request and NO holder accounts for it, that is a
            // different situation and must not be dressed up as a known cause.
            using (var w = new VamWorld())
            {
                w.Controller.SetFreezeAnimation(true);
                w.Controller.Stub_RefuseFreezeSet = true;

                JSONNode content = w.Bridge.T_FreezeOp(Args("false"))["content"];

                Assert.True(content["frozen"].AsBool);
                Assert.False(content["flagMasked"].AsBool);
                Assert.Contains("no OBSERVABLE holder", content["note"].Value);
            }
        }

        [Fact]
        public void The_op_is_reachable_through_the_real_DISPATCH_table()
        {
            // Asserting on the method alone would leave the wire name unproven, and a driver calls
            // the wire name -- not the method.
            using (var w = new VamWorld())
            {
                var payload = new JSONClass();
                payload["tool"] = "freeze";
                payload["arguments"] = Args("true");

                JSONNode reply = w.Bridge.T_Dispatch(payload, "f-1");

                Assert.True(reply["ok"].AsBool);
                Assert.True(reply["content"]["frozen"].AsBool);
                Assert.True(w.Controller.freezeAnimation);
            }
        }
    }
}
