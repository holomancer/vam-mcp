// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-14 (b), G-010: the motion driver's profile math, pure. Spec: docs/superpowers/specs/2026-11-12-motion-
// driver-design.md "Profiles". Values are checkable by hand; riding is checked by its PROPERTIES (seeded,
// bounded, zero velocity at every reversal, peak speed bounded) since its numbers are random by design.
using System;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class MotionProfileTests
    {
        static MotionProfile P(string json)
        {
            string error;
            MotionProfile p = MotionProfile.Parse(JSON.Parse(json), out error);
            Assert.True(p != null, error);
            return p;
        }

        static string Refused(string json)
        {
            string error;
            MotionProfile p = MotionProfile.Parse(JSON.Parse(json), out error);
            Assert.Null(p);
            Assert.False(string.IsNullOrEmpty(error));
            return error;
        }

        [Fact]
        public void KeyframesInterpolateLinearlyAndHoldTheLastValue()
        {
            MotionProfile p = P("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0},{\"t\":1,\"v\":0.1},{\"t\":2,\"v\":-0.1}]}");
            Assert.Equal(0.05f, p.Value(0.5f), 5);
            Assert.Equal(0.0f, p.Value(1.5f), 5);
            Assert.Equal(-0.1f, p.Value(5f), 5);
            Assert.Equal(2f, p.NaturalSeconds, 5);
        }

        [Fact]
        public void KeyframesMustStartAtZeroAndAscend()
        {
            Assert.Contains("ascend", Refused("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0},{\"t\":2,\"v\":1},{\"t\":1,\"v\":0}]}"));
            Assert.Contains("0", Refused("{\"kind\":\"keyframes\",\"points\":[{\"t\":0.5,\"v\":0},{\"t\":1,\"v\":1}]}"));
            Assert.Contains("two", Refused("{\"kind\":\"keyframes\",\"points\":[{\"t\":0,\"v\":0}]}"));
        }

        [Fact]
        public void SineIsCenterPlusAmplitudeSine()
        {
            MotionProfile p = P("{\"kind\":\"sine\",\"amplitude\":0.02,\"hz\":1,\"center\":0.01}");
            Assert.Equal(0.01f, p.Value(0f), 5);
            Assert.Equal(0.03f, p.Value(0.25f), 5);
            Assert.Equal(-0.01f, p.Value(0.75f), 5);
            Assert.True(p.NaturalSeconds < 0f);   // a sine has no natural end: seconds is required
        }

        [Fact]
        public void SinePhaseShifts()
        {
            MotionProfile p = P("{\"kind\":\"sine\",\"amplitude\":1,\"hz\":1,\"phase\":1.5707963}");
            Assert.Equal(1f, p.Value(0f), 4);
        }

        static readonly string Riding =
            "{\"kind\":\"riding\",\"seed\":7,\"minStroke\":0.02,\"maxStroke\":0.06,\"minSpeed\":0.05," +
            "\"maxSpeed\":0.15,\"pauseChance\":0.3,\"maxPause\":0.4,\"center\":0.01}";

        [Fact]
        public void RidingIsReproducibleBySeedAndDiffersAcrossSeeds()
        {
            MotionProfile a = P(Riding), b = P(Riding), c = P(Riding.Replace("\"seed\":7", "\"seed\":8"));
            bool differs = false;
            for (float t = 0f; t < 30f; t += 0.05f)
            {
                Assert.Equal(a.Value(t), b.Value(t));
                if (Math.Abs(a.Value(t) - c.Value(t)) > 1e-4f) differs = true;
            }
            Assert.True(differs);
        }

        [Fact]
        public void RidingStaysWithinHalfTheLongestStrokeOfCenter()
        {
            MotionProfile p = P(Riding);
            for (float t = 0f; t < 120f; t += 0.01f)
                Assert.InRange(p.Value(t), 0.01f - 0.03f - 1e-5f, 0.01f + 0.03f + 1e-5f);
        }

        [Fact]
        public void RidingIsSmoothItsSpeedNeverExceedsTheEasedPeak()
        {
            // A half-cosine ease peaks at pi/2 times the stroke's average speed.
            MotionProfile p = P(Riding);
            float dt = 0.001f, limit = 0.15f * (float)Math.PI / 2f * 1.01f;
            for (float t = 0f; t < 60f; t += dt)
                Assert.True(Math.Abs(p.Value(t + dt) - p.Value(t)) / dt <= limit, "too fast at t=" + t);
        }

        [Fact]
        public void RidingReversesWithZeroVelocity()
        {
            // At every direction change the velocity is (near) zero: no instantaneous reversals.
            MotionProfile p = P(Riding);
            float dt = 0.001f;
            int reversals = 0;
            float prevV = 0f;
            for (float t = dt; t < 60f; t += dt)
            {
                float v = (p.Value(t + dt) - p.Value(t)) / dt;
                if (prevV * v < 0f)
                {
                    reversals++;
                    Assert.True(Math.Abs(v) < 0.005f && Math.Abs(prevV) < 0.005f, "hard reversal at t=" + t);
                }
                if (Math.Abs(v) > 1e-7f) prevV = v;
            }
            Assert.True(reversals > 10, "riding produced only " + reversals + " reversals in 60 s");
        }

        [Fact]
        public void RidingPausesWhenAskedAndNeverWhenNot()
        {
            MotionProfile none = P(Riding.Replace("\"pauseChance\":0.3", "\"pauseChance\":0"));
            MotionProfile always = P(Riding.Replace("\"pauseChance\":0.3", "\"pauseChance\":1"));
            Assert.True(HeldSeconds(always) > 1f);
            Assert.True(HeldSeconds(none) < 0.2f);
        }

        static float HeldSeconds(MotionProfile p)
        {
            // Time spent with the value unchanged across a 50 ms step (excluding ease ends): pauses.
            float held = 0f;
            for (float t = 0f; t < 30f; t += 0.05f)
                if (Math.Abs(p.Value(t + 0.05f) - p.Value(t)) < 1e-7f) held += 0.05f;
            return held;
        }

        [Theory]
        [InlineData("7.9")]
        [InlineData("-7")]
        [InlineData("3000000000")]
        [InlineData("abc")]
        public void ARidingSeedMustBeANonNegativeIntegerThatFitsAnInt(string seed)
        {
            // Deferred minor: parsed as a float and cast, 7.9 == 7, -7 == 7 (Random takes Abs) and
            // anything past 2^31 overflowed.
            Assert.Contains("seed", Refused(Riding.Replace("\"seed\":7", "\"seed\":\"" + seed + "\"")));
        }

        [Fact]
        public void LargeSeedsAreDistinctNotRoundedThroughAFloat()
        {
            // 16777217 and 16777216 are the same float; they must be different seeds.
            MotionProfile a = P(Riding.Replace("\"seed\":7", "\"seed\":16777216"));
            MotionProfile b = P(Riding.Replace("\"seed\":7", "\"seed\":16777217"));
            bool differs = false;
            for (float t = 0f; t < 30f; t += 0.05f)
                if (Math.Abs(a.Value(t) - b.Value(t)) > 1e-4f) differs = true;
            Assert.True(differs);
        }

        [Theory]
        [InlineData("{\"kind\":\"spin\"}", "kind")]
        [InlineData("{\"kind\":\"sine\",\"amplitude\":0.01}", "hz")]
        [InlineData("{\"kind\":\"sine\",\"amplitude\":\"NaN\",\"hz\":1}", "amplitude")]
        [InlineData("{\"kind\":\"riding\",\"seed\":1,\"minStroke\":0.05,\"maxStroke\":0.02,\"minSpeed\":0.1,\"maxSpeed\":0.2}", "maxStroke")]
        [InlineData("{\"kind\":\"riding\",\"seed\":1,\"minStroke\":0.01,\"maxStroke\":0.02,\"minSpeed\":0,\"maxSpeed\":0.2}", "minSpeed")]
        [InlineData("{\"kind\":\"riding\",\"seed\":1,\"minStroke\":0.01,\"maxStroke\":0.02,\"minSpeed\":0.2,\"maxSpeed\":0.1}", "maxSpeed")]
        [InlineData("{\"kind\":\"riding\",\"seed\":1,\"minStroke\":0.01,\"maxStroke\":0.02,\"minSpeed\":0.1,\"maxSpeed\":0.2,\"pauseChance\":2}", "pauseChance")]
        public void ABadProfileIsRefusedNamingTheField(string json, string field)
        {
            Assert.Contains(field, Refused(json));
        }
    }
}
