// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-14 (a) window mode: the ANALYSIS of a run of engagement readings, as a pure class, so every
// rule is checkable with hand-staged timestamps. Spec: docs/superpowers/specs/2026-11-12-engagement-
// reading-design.md "Window mode": % engaged, pull-outs WITH HYSTERESIS (a single-frame flicker is
// not a pull-out), min/max depth, depth at each direction reversal, per-stage time on the ladder.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class EngagementWindowTests
    {
        static readonly string[] NoLadder = new string[0];

        static EngagementWindow W(float debounce = 0.15f, float reversal = 0.003f, string[] ladder = null)
        {
            return new EngagementWindow(debounce, reversal, ladder ?? NoLadder);
        }

        [Fact]
        public void ANonFiniteDepthIsOmittedNotSentAsNaN()
        {
            // Review of the deferred-minors batch (M2): JSON cannot carry NaN or Infinity, the hub's
            // self-check refuses them, and a working call came back as an error. Absent, never 0.
            var w = W();
            w.Add(0.0f, true, float.PositiveInfinity, null);
            w.Add(1.0f, true, float.PositiveInfinity, null);
            JSONClass r = w.Report(2.0f);
            Assert.Null(r["depthMin"] as JSONData);
            Assert.Null(r["depthMax"] as JSONData);
            Assert.Equal(2.0f, r["engagedSeconds"].AsFloat, 4);   // the rest of the report stands
        }

        [Fact]
        public void AReportIsASnapshotThatChangesNothing()
        {
            // Deferred minor (review of P1-14 b): Report credited time and moved the clock, so a report
            // for an EARLIER time than the last reading rewound it and the next reading double-counted.
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Add(1.0f, true, 0.05f, null);
            string first = w.Report(1.5f).ToString();
            Assert.Equal(first, w.Report(1.5f).ToString());   // the same question, the same answer
            w.Report(0.5f);                                    // earlier than the last reading
            w.Add(2.0f, true, 0.05f, null);
            JSONClass r = w.Report(3.0f);
            Assert.Equal(3.0f, r["engagedSeconds"].AsFloat, 4);
            Assert.Equal(3.0f, r["windowSeconds"].AsFloat, 4);
        }

        [Fact]
        public void EngagedFractionIsTimeWeightedNotACountOfSamples()
        {
            // Uneven spacing: 2 of 3 samples are engaged, but they cover 1.0 s of a 2.0 s window.
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Add(0.5f, true, 0.05f, null);
            w.Add(1.0f, false, 0.05f, null);
            JSONClass r = w.Report(2.0f);
            Assert.Equal(2.0f, r["windowSeconds"].AsFloat, 4);
            Assert.Equal(1.0f, r["engagedSeconds"].AsFloat, 4);
            Assert.Equal(0.5f, r["engagedFraction"].AsFloat, 4);
        }

        static void Run(EngagementWindow w, float from, float to, bool engaged, float depth = 0.05f)
        {
            for (float t = from; t <= to + 1e-4f; t += 0.05f) w.Add(t, engaged, depth, null);
        }

        [Fact]
        public void AOneSampleDropOutIsAFlickerNotAPullOut()
        {
            var w = W();
            Run(w, 0.00f, 0.50f, true);
            w.Add(0.55f, false, 0.05f, null);
            Run(w, 0.60f, 1.20f, true);
            JSONClass r = w.Report(1.25f);
            Assert.Equal(0, r["pullOuts"].AsInt);
            Assert.Equal(1, r["flickers"].AsInt);
        }

        [Fact]
        public void AnOutThatOutlastsTheDebounceIsAPullOutAndTheReturnAnEntry()
        {
            var w = W();
            Run(w, 0.00f, 0.50f, true);
            Run(w, 0.55f, 0.80f, false);   // 0.25 s out >= 0.15 s debounce
            Run(w, 0.85f, 1.20f, true);
            JSONClass r = w.Report(1.25f);
            Assert.Equal(1, r["pullOuts"].AsInt);
            Assert.Equal(1, r["entries"].AsInt);
            Assert.Equal(0, r["flickers"].AsInt);
        }

        [Fact]
        public void AnOutJustShortOfTheDebounceIsStillAFlicker()
        {
            // Out from 0.55, back at 0.65: 0.10 s out (the same time the report charges) < 0.15 s.
            var w = W();
            Run(w, 0.00f, 0.50f, true);
            Run(w, 0.55f, 0.60f, false);
            Run(w, 0.65f, 1.20f, true);
            JSONClass r = w.Report(1.25f);
            Assert.Equal(0, r["pullOuts"].AsInt);
            Assert.Equal(1, r["flickers"].AsInt);
        }

        [Fact]
        public void AnOutLastingExactlyTheDebounceIsAPullOut()
        {
            // 0.70f - 0.55f is 0.14999998 in float: the boundary must not be lost to rounding.
            var w = W();
            w.Add(0.50f, true, 0.05f, null);
            w.Add(0.55f, false, 0.05f, null);
            w.Add(0.70f, false, 0.05f, null);
            w.Add(0.75f, true, 0.05f, null);
            JSONClass r = w.Report(0.80f);
            Assert.Equal(1, r["pullOuts"].AsInt);
            Assert.Equal(0, r["flickers"].AsInt);
        }

        [Fact]
        public void APullOutStillUnconfirmedAtTheEndIsFlaggedNotDropped()
        {
            var w = W();
            Run(w, 0.00f, 0.50f, true);
            w.Add(0.55f, false, 0.05f, null);
            JSONClass r = w.Report(0.60f);
            Assert.Equal(0, r["pullOuts"].AsInt);
            Assert.True(r["unconfirmedChangeAtEnd"].AsBool);
        }

        [Fact]
        public void DepthExtremesComeFromEngagedReadingsOnly()
        {
            var w = W();
            w.Add(0.0f, true, 0.03f, null);
            w.Add(0.1f, false, 0.20f, null);   // not engaged: its depth is not a measured depth
            w.Add(0.2f, true, 0.05f, null);
            JSONClass r = w.Report(0.3f);
            Assert.Equal(0.03f, r["depthMin"].AsFloat, 4);
            Assert.Equal(0.05f, r["depthMax"].AsFloat, 4);
        }

        [Fact]
        public void NoEngagedReadingMeansNoDepthNeverAZero()
        {
            var w = W();
            w.Add(0.0f, false, 0.03f, null);
            w.Add(0.1f, false, 0.05f, null);
            string wire = w.Report(0.2f).ToString();
            Assert.DoesNotContain("depthMin", wire);
            Assert.DoesNotContain("depthMax", wire);
        }

        [Fact]
        public void ReversalsAreTheStrokeExtremesAndMillimetreNoiseIsNotOne()
        {
            var w = W();
            // 1 mm wobbles BEFORE each true extreme (0.079 on the way in, 0.041 on the way out): with
            // the 3 mm threshold neither is a reversal, on either side of the stroke.
            float[] d = { 0.02f, 0.05f, 0.08f, 0.079f, 0.081f, 0.06f, 0.04f, 0.041f, 0.03f, 0.031f, 0.05f, 0.07f };
            // Starts at t=10 so atSeconds must be RELATIVE to the window, not the clock.
            for (int i = 0; i < d.Length; i++) w.Add(10f + i * 0.1f, true, d[i], null);
            JSONClass r = w.Report(11.2f);
            Assert.Equal(2, r["reversalCount"].AsInt);
            JSONNode rev = r["reversals"];
            Assert.Equal("deepest", rev[0]["kind"].Value);
            Assert.Equal(0.081f, rev[0]["depth"].AsFloat, 4);
            Assert.Equal(0.4f, rev[0]["atSeconds"].AsFloat, 4);
            Assert.Equal("shallowest", rev[1]["kind"].Value);
            Assert.Equal(0.03f, rev[1]["depth"].AsFloat, 4);
            Assert.Equal(0.8f, rev[1]["atSeconds"].AsFloat, 4);
        }

        [Fact]
        public void APullOutEndsTheStroke()
        {
            // Out 0.2 .. 0.5 (0.3 s >= debounce): a real pull-out. Without the reset, 0.06 -> (out)
            // -> 0.03 would read as a "deepest" reversal at 0.06.
            var w = W();
            w.Add(0.0f, true, 0.02f, null);
            w.Add(0.1f, true, 0.06f, null);
            w.Add(0.2f, false, 0.06f, null);
            w.Add(0.3f, false, 0.06f, null);
            w.Add(0.5f, true, 0.03f, null);
            w.Add(0.6f, true, 0.06f, null);
            JSONClass r = w.Report(0.7f);
            Assert.Equal(1, r["pullOuts"].AsInt);
            Assert.Equal(0, r["reversalCount"].AsInt);
        }

        [Fact]
        public void AFlickerMidStrokeDoesNotLoseTheReversal()
        {
            // Review finding 3: one disengaged reading at the peak (a flicker, not a pull-out) must not
            // restart the stroke -- the deepest point is still the stroke's reversal.
            var w = W();
            float[] d = { 0.02f, 0.05f, 0.08f };
            for (int i = 0; i < d.Length; i++) w.Add(i * 0.05f, true, d[i], null);
            w.Add(0.15f, false, 0.081f, null);
            float[] back = { 0.07f, 0.05f, 0.03f };
            for (int i = 0; i < back.Length; i++) w.Add(0.20f + i * 0.05f, true, back[i], null);
            JSONClass r = w.Report(0.40f);
            Assert.Equal(1, r["flickers"].AsInt);
            Assert.Equal(1, r["reversalCount"].AsInt);
            Assert.Equal("deepest", r["reversals"][0]["kind"].Value);
            Assert.Equal(0.08f, r["reversals"][0]["depth"].AsFloat, 4);
        }

        [Fact]
        public void ASparseDropOutIsChargedByItsIntervalNotItsReadingCount()
        {
            // Review finding 2: at 2 Hz one 'out' reading stands for 0.5 s -- the time the report
            // charges as not engaged -- so it is a pull-out (and the return an entry), not a flicker.
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Add(0.5f, false, 0.05f, null);
            w.Add(1.0f, true, 0.05f, null);
            w.Add(1.5f, true, 0.05f, null);
            JSONClass r = w.Report(2.0f);
            Assert.Equal(1, r["pullOuts"].AsInt);
            Assert.Equal(1, r["entries"].AsInt);
            Assert.Equal(0, r["flickers"].AsInt);
        }

        [Fact]
        public void AReturnIsTimedFromItsFirstReading()
        {
            // Out 0.5 .. 1.0 (a pull-out, judged when it reverts at 1.0); in from 1.0 to 1.2 is 0.20 s
            // >= 0.15, so it is an ENTRY -- timed from 1.0, the reading that reverted, not from 1.1.
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Add(0.5f, false, 0.05f, null);
            w.Add(1.0f, true, 0.05f, null);
            w.Add(1.1f, true, 0.05f, null);
            w.Add(1.2f, false, 0.05f, null);
            JSONClass r = w.Report(1.25f);
            Assert.Equal(1, r["pullOuts"].AsInt);
            Assert.Equal(1, r["entries"].AsInt);
            Assert.Equal(0, r["flickers"].AsInt);
        }

        [Fact]
        public void AChangePendingAtAGapIsNotConfirmedAcrossIt()
        {
            // Out at 0.5, unreadable from 0.55, out again at 1.0: nothing is known about 0.55 .. 1.0,
            // so the 'out' is timed from 1.0 -- unconfirmed at the end, not a pull-out.
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Add(0.5f, false, 0.05f, null);
            w.Gap(0.55f);
            w.Add(1.0f, false, 0.05f, null);
            JSONClass r = w.Report(1.05f);
            Assert.Equal(0, r["pullOuts"].AsInt);
            Assert.True(r["unconfirmedChangeAtEnd"].AsBool);
        }

        [Fact]
        public void AnOutLastingPastTheDebounceAtTheEndIsAPullOut()
        {
            // The last reading stands until the window ends (time-weighting), so it is judged there.
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Add(0.5f, false, 0.05f, null);
            JSONClass r = w.Report(0.8f);
            Assert.Equal(1, r["pullOuts"].AsInt);
            Assert.False(r["unconfirmedChangeAtEnd"].AsBool);
        }

        [Fact]
        public void UnreadableTimeIsNotCreditedToTheLastStateAndIsReported()
        {
            // Review finding 1: engaged until 1 s, landmarks gone from 2 s to the end. The gap must not
            // be charged as engaged; the fractions are of the time that WAS read.
            var w = W(ladder: new[] { "LabiaTrigger" });
            w.Add(0.0f, true, 0.05f, new[] { true });
            w.Add(1.0f, true, 0.05f, new[] { true });
            w.Gap(2.0f);
            w.Gap(3.0f);
            JSONClass r = w.Report(10.0f);
            Assert.Equal(10.0f, r["windowSeconds"].AsFloat, 4);
            Assert.Equal(2.0f, r["readSeconds"].AsFloat, 4);
            Assert.Equal(8.0f, r["unreadableSeconds"].AsFloat, 4);
            Assert.Equal(2.0f, r["engagedSeconds"].AsFloat, 4);
            Assert.Equal(1.0f, r["engagedFraction"].AsFloat, 4);
            Assert.Equal(1.0f, r["ladderTime"][0]["activeFraction"].AsFloat, 4);
            Assert.Equal(2.0f, r["ladderTime"][0]["activeSeconds"].AsFloat, 4);
        }

        [Fact]
        public void ReadingsAfterAGapAreCountedAgain()
        {
            var w = W();
            w.Add(0.0f, true, 0.05f, null);
            w.Gap(1.0f);
            w.Add(3.0f, false, 0.05f, null);
            JSONClass r = w.Report(4.0f);
            Assert.Equal(2.0f, r["readSeconds"].AsFloat, 4);
            Assert.Equal(2.0f, r["unreadableSeconds"].AsFloat, 4);
            Assert.Equal(1.0f, r["engagedSeconds"].AsFloat, 4);
            Assert.Equal(0.5f, r["engagedFraction"].AsFloat, 4);
        }

        [Fact]
        public void LadderTimeIsPerTriggerAndTimeWeighted()
        {
            var w = W(ladder: new[] { "LabiaTrigger", "VaginaTrigger" });
            w.Add(0.0f, true, 0.05f, new[] { true, false });
            w.Add(1.0f, true, 0.05f, new[] { true, true });
            JSONNode lt = w.Report(2.0f)["ladderTime"];
            Assert.Equal(2, lt.Count);
            Assert.Equal("LabiaTrigger", lt[0]["name"].Value);
            Assert.Equal(2.0f, lt[0]["activeSeconds"].AsFloat, 4);
            Assert.Equal(1.0f, lt[0]["activeFraction"].AsFloat, 4);
            Assert.Equal("VaginaTrigger", lt[1]["name"].Value);
            Assert.Equal(1.0f, lt[1]["activeSeconds"].AsFloat, 4);
            Assert.Equal(0.5f, lt[1]["activeFraction"].AsFloat, 4);
        }
    }
}
