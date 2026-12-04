// P3-40: how the plugin reads a BOOLEAN off the wire, and why AsBool is banned for it.
//
// THE HAZARD IS NOT A STYLE PREFERENCE, and it was dumped from the IL rather than assumed.
// `SimpleJSON.JSONNode::get_AsBool` is:
//
//     Boolean.TryParse(Value, out b) ? b : !String.IsNullOrEmpty(Value)
//
// Correct for "true"/"false"/"True"; TRUE for every OTHER non-empty string -- "0" and "no" included.
// So a caller DISABLING something with "0" enabled it. Five arguments read this way: `merge`,
// `autoSearch`, `poll`, plus `recover`/`strict` which compared against literals instead.
//
// This file could not have existed before the stub was made faithful: its `AsBool` used to implement
// the SAFE version, so the hazard was invisible to every test. The first case below is therefore as
// much a check on the STUB as on the plugin -- if it ever passes for the wrong reason, the stub has
// drifted back to being kinder than reality.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class WireBooleanTests
    {
        static JSONNode Node(string raw)
        {
            var n = new JSONNode();
            n.Value = raw;
            return n;
        }

        [Theory]
        [InlineData("0")]
        [InlineData("no")]
        [InlineData("off")]
        [InlineData("nope")]
        public void AsBool_READS_A_DISABLING_STRING_AS_TRUE_which_is_the_whole_problem(string raw)
        {
            // Pinned so the reason the ban exists stays visible. If this ever fails, either the stub
            // stopped modelling the real IL or VaM's SimpleJSON changed -- both worth knowing.
            Assert.True(Node(raw).AsBool);
        }

        [Theory]
        [InlineData("true")]
        [InlineData("True")]
        [InlineData("TRUE")]
        [InlineData("1")]
        [InlineData("yes")]
        public void Truthy_accepts_every_form_a_caller_might_reasonably_send(string raw)
        {
            Assert.True(VamMcpBridge.T_Truthy(Node(raw)));
        }

        [Theory]
        [InlineData("false")]
        [InlineData("False")]
        [InlineData("0")]
        [InlineData("no")]
        [InlineData("")]
        [InlineData("garbage")]
        public void Truthy_treats_everything_else_as_FALSE(string raw)
        {
            // Including "garbage": an unrecognised value must not become an accidental YES, which is
            // exactly what AsBool does with it.
            Assert.False(VamMcpBridge.T_Truthy(Node(raw)));
        }

        [Fact]
        public void Truthy_of_a_NULL_node_is_false()
        {
            Assert.False(VamMcpBridge.T_Truthy(null));
        }

        [Theory]
        [InlineData("true", true)]
        [InlineData("1", true)]
        [InlineData("yes", true)]
        [InlineData("false", false)]
        [InlineData("0", false)]
        [InlineData("no", false)]
        public void TruthyOr_uses_the_VALUE_when_one_was_sent(string raw, bool expected)
        {
            // Both fallbacks, because a helper that ignored its argument would pass with one of them.
            Assert.Equal(expected, VamMcpBridge.T_TruthyOr(Node(raw), true));
            Assert.Equal(expected, VamMcpBridge.T_TruthyOr(Node(raw), false));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        public void TruthyOr_uses_the_FALLBACK_when_the_argument_is_absent_or_empty(string raw)
        {
            // THE CASE THAT MADE THIS HELPER NECESSARY. `recover` defaults to TRUE, so reading it
            // with plain `_Truthy` would have silently disabled load recovery for every caller who
            // said nothing -- a fix that broke the default is not a fix.
            JSONNode n = raw == null ? null : Node(raw);
            Assert.True(VamMcpBridge.T_TruthyOr(n, true));
            Assert.False(VamMcpBridge.T_TruthyOr(n, false));
        }
    }
}
