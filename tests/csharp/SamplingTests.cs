// The `sample` op reads a value OVER TIME instead of at one instant.
//
// Two mistakes a single read invites, both staged below:
//   * read while the value is still converging, it says nothing happened;
//   * read while it swings +/-1.3cm at ~1Hz, it gives a different answer every time.
//
// The stub drives Time.realtimeSinceStartup by hand, so a "3 second" window costs no wall clock and
// the SHAPE of the signal is staged deliberately -- an oscillation really oscillates and a settling
// curve really settles, so the interpretation the op reports can be checked rather than assumed.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class SamplingTests
    {
        /// <summary>A Person with one float param whose value is a FUNCTION OF TIME, so the sampler
        /// sees a real signal instead of a constant.</summary>
        static JSONStorableFloat StageParam(VamWorld w, System.Func<float, float> shape)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var st = new JSONStorable();
            var f = new JSONStorableFloat();
            f.Stub_Read = () => shape(Time.realtimeSinceStartup);
            st.Stub_FloatParams["probe"] = f;
            atom.Stub_Storables["geometry"] = st;
            w.Controller.Stub_Atoms["Person"] = atom;
            return f;
        }

        static JSONClass Args1(params object[] kv)
        {
            var a = Args.Of("atom", "Person", "storable", "geometry", "param", "probe");
            for (int i = 0; i + 1 < kv.Length; i += 2)
                a[(string)kv[i]] = System.Convert.ToString(
                    kv[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            return a;
        }

        /// <summary>Run the sampler, advancing the clock a fixed step per frame.</summary>
        static JSONNode Run(VamWorld w, JSONClass args, bool untilStable, int framesPerStep = 1)
        {
            JSONNode immediate = w.Bridge.T_SampleOp(args, untilStable);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            // The clock is DERIVED from frameCount in the stub (1/60s per frame), exactly as a
            // hand-stepped Unity test needs -- so a "20 second" window costs no wall clock while
            // still advancing time the way the coroutine sees it.
            for (int i = 0; i < 200000 && routine.MoveNext(); i++)
                Time.frameCount += framesPerStep;
            return w.Bridge.LastReply;
        }

        [Fact]
        public void ASTEADYValueIsReportedWithZeroRange()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);

                JSONNode c = Run(w, Args1("seconds", 1f), false)["content"];

                Assert.Equal("5", c["min"].Value);
                Assert.Equal("5", c["max"].Value);
                Assert.Equal("0", c["range"].Value);
                Assert.True(c["samples"].AsInt > 5, "the window produced too few samples to mean anything");
            }
        }

        [Fact]
        public void AnOSCILLATIONIsReportedAsOSCILLATINGRatherThanAsItsMean()
        {
            // Reading once while this swings lands anywhere in the band. The op has to say the band
            // exists: reporting only the mean would repeat the mistake with more authority.
            using (var w = new VamWorld())
            {
                // +/-0.013 at ~1Hz.
                StageParam(w, t => 0.5f + 0.013f * Mathf.Sin(t * 6.2832f));

                JSONNode c = Run(w, Args1("seconds", 3f), false)["content"];

                float range = float.Parse(c["range"].Value,
                                          System.Globalization.CultureInfo.InvariantCulture);
                Assert.InRange(range, 0.02f, 0.027f);          // ~2x amplitude
                Assert.Contains("OSCILLATING", c["meansWhat"].Value);
                Assert.Contains("SINGLE read", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void ASTILLMOVINGValueIsDistinguishedFromAnOscillationByNetChange()
        {
            // Slow convergence must not read as "nothing is happening". A ramp and an oscillation
            // can have the SAME range; only the net change separates them.
            using (var w = new VamWorld())
            {
                float t0 = Time.realtimeSinceStartup;
                StageParam(w, t => (t - t0) * 0.1f);           // a steady ramp

                JSONNode c = Run(w, Args1("seconds", 2f), false)["content"];

                float net = float.Parse(c["netChange"].Value,
                                        System.Globalization.CultureInfo.InvariantCulture);
                Assert.True(net > 0.1f, "the ramp did not move: " + net);
                Assert.Contains("MOVING", c["meansWhat"].Value);
                Assert.Contains("had not finished changing", c["meansWhat"].Value);
            }
        }

        // --- settling happens in SIMULATED time, and the sim slows when VaM is unfocused --------
        // Desktop physics runs at 72 Hz with at most 2 steps per rendered frame. At
        // the ~10-15 fps VaM renders unfocused, the sim runs at ~40% speed, so a wall-clock wait is
        // ~2.4x too short. The stub's Time.time runs at Time.Stub_SimRate x real time.

        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        [Fact]
        public void A_SLOW_SIMULATION_IS_MEASURED_AND_WARNED_ABOUT()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_SimRate = 0.4f;
                Application.isFocused = false;

                JSONNode c = Run(w, Args1("seconds", 2f), false)["content"];

                Assert.InRange(F(c["physicsSpeed"]), 0.38f, 0.42f);
                Assert.InRange(F(c["simSeconds"]), 0.75f, 0.85f);
                Assert.InRange(F(c["fps"]), 55f, 65f);
                Assert.Equal("false", c["focused"].Value);
                Assert.Contains("SLOW SIM", c["simWarning"].Value);
                Assert.Contains("clock", c["simWarning"].Value);   // names the remedy
            }
        }

        [Fact]
        public void A_REAL_TIME_SIMULATION_GETS_NO_WARNING()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                JSONNode c = Run(w, Args1("seconds", 1f), false)["content"];
                Assert.InRange(F(c["physicsSpeed"]), 0.97f, 1.03f);
                Assert.Equal("", c["simWarning"].Value);
                Assert.Equal("real", c["clock"].Value);
            }
        }

        [Fact]
        public void CLOCK_SIM_COUNTS_THE_WINDOW_IN_SIMULATED_SECONDS()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_SimRate = 0.5f;

                JSONNode c = Run(w, Args1("seconds", 1f, "clock", "sim"), false)["content"];

                Assert.Equal("sim", c["clock"].Value);
                Assert.InRange(F(c["simSeconds"]), 0.98f, 1.05f);
                Assert.InRange(F(c["seconds"]), 1.95f, 2.1f);       // real time it took
            }
        }

        [Fact]
        public void CLOCK_SIM_SETTLE_WINDOW_IS_SIMULATED_TOO()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_SimRate = 0.4f;

                JSONNode c = Run(w, Args1("seconds", 5f, "tolerance", 0.0005f, "settleWindow", 1.5f,
                                          "clock", "sim"), true)["content"];

                Assert.True(c["stable"].AsBool, c.ToString(""));
                Assert.True(F(c["secondsToStable"]) >= 1.5f);          // in sim seconds
                Assert.True(F(c["seconds"]) >= 1.5f / 0.4f - 0.05f);    // ~3.75 real seconds
            }
        }

        [Fact]
        public void CLOCK_SIM_RESPECTS_THE_REAL_TIME_CAP_ON_THE_SERIAL_LANE()
        {
            // A 20 simulated-second window at 40% speed would hold the lane 50 real seconds.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_SimRate = 0.4f;

                JSONNode c = Run(w, Args1("seconds", 20f, "clock", "sim"), false)["content"];

                Assert.True(F(c["seconds"]) <= 20.1f, c.ToString(""));
                Assert.Equal("true", c["realCapReached"].Value);
            }
        }

        // --- a window that cannot be judged says so and never blames the value ------------------

        [Fact]
        public void AN_EXPLICIT_WINDOW_THAT_CANNOT_FIT_IN_THE_RUN_IS_REFUSED()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                JSONNode r = w.Bridge.T_SampleOp(
                    Args1("seconds", 1f, "tolerance", 0.001f, "settleWindow", 1f), true);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("shorter than", r["error"].Value);
            }
        }

        [Fact]
        public void A_DEFAULT_WINDOW_LONGER_THAN_THE_RUN_SHRINKS_AND_A_FLAT_VALUE_SETTLES()
        {
            // seconds=0.5 with the 0.75 s default window, which shrinks to half the run. Clamped to
            // the whole run it could never be judged, and a flat value would read NEVER SETTLED.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                JSONNode c = Run(w, Args1("seconds", 0.5f, "tolerance", 0.001f), true)["content"];
                Assert.True(c["stable"].AsBool, c.ToString(""));
                Assert.True(F(c["settleWindow"]) < 0.5f, c.ToString(""));
            }
        }

        [Fact]
        public void A_RUN_THAT_ENDS_BEFORE_ONE_FULL_WINDOW_IS_UNJUDGED_NOT_NEVER_SETTLED()
        {
            // clock:'sim' at 40% speed: the 20 s REAL cap ends the run after 8 simulated seconds,
            // before a 10 s window was ever watched. That is no verdict at all, not "never settled".
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_SimRate = 0.4f;
                JSONNode c = Run(w, Args1("seconds", 20f, "tolerance", 0.001f, "settleWindow", 10f,
                                          "clock", "sim"), true)["content"];
                Assert.False(c["stable"].AsBool);
                Assert.Equal("false", c["judged"].Value);
                Assert.Contains("UNJUDGED", c["meansWhat"].Value);
                Assert.DoesNotContain("NEVER SETTLED", c["meansWhat"].Value);
                Assert.Contains("real-time cap", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void A_WAIT_UNTIL_STOPPED_BY_THE_REAL_CAP_SAYS_SO()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_SimRate = 0.4f;
                var a = Args1("seconds", 20f, "clock", "sim", "op", "gt", "value", 9f);
                a["mode"] = "until";
                JSONNode c = Run(w, a, false)["content"];
                Assert.Equal("false", c["met"].Value);
                Assert.Contains("real-time cap", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void A_WAIT_MET_ON_ITS_FIRST_FRAME_CLAIMS_NO_SIM_SPEED()
        {
            // A condition already true ends the sampler on its first frame. Real time has moved a
            // few microseconds and game time not at all, which would read as "SLOW SIM: 0%" and fps
            // 0: a false alarm, and a plausible zero for something never measured.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                Time.Stub_IntraFrameAdvance = 0.00001f;
                var a = Args1("op", "gt", "value", 1f);
                a["mode"] = "until";
                JSONNode c = Run(w, a, false)["content"];
                Assert.Equal("true", c["met"].Value);
                Assert.Equal("", c["physicsSpeed"].Value);
                Assert.Equal("", c["fps"].Value);
                Assert.Equal("", c["simWarning"].Value);
            }
        }

        [Fact]
        public void A_TINY_SWING_THAT_NEVER_SETTLED_IS_NOT_PRINTED_AS_ZERO()
        {
            // "IT NEVER SETTLED ... ranged over 0.0000 (tolerance 0.0000)" would be a verdict
            // whose own numbers read as no movement against no tolerance.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f + 0.000003f * Mathf.Sin(t * 6.2832f));
                JSONNode c = Run(w, Args1("seconds", 3f, "tolerance", 0.000001f), true)["content"];
                Assert.Contains("NEVER SETTLED", c["meansWhat"].Value);
                Assert.DoesNotContain("0.0000", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void AN_UNKNOWN_CLOCK_IS_REFUSED()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                JSONNode r = w.Bridge.T_SampleOp(Args1("clock", "frames"), false);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void A_PLAIN_SAMPLE_MAKES_NO_STABLE_CLAIM_IT_NEVER_JUDGED()
        {
            // Without a tolerance there is nothing to judge, so a plain sample has no `stable` key
            // at all: "stable: false" beside "STILL" would read as a contradiction.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);
                JSONNode plain = Run(w, Args1("seconds", 1f), false)["content"];
                Assert.Contains("STILL", plain["meansWhat"].Value);
                Assert.DoesNotContain("\"stable\"", plain.ToString(""));
            }
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);
                JSONNode judged = Run(w, Args1("seconds", 1f, "tolerance", 0.001f), false)["content"];
                Assert.Contains("\"stable\"", judged.ToString(""));
            }
        }

        [Fact]
        public void MICROMETRE_JITTER_IS_STILL_NOT_MOVING_OR_OSCILLATING()
        {
            // Physics jitter on a body that is not moving has a range of 0.8 to 3 um in
            // VaM. It must read as STILL, not as MOVING or OSCILLATING.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f + ((Time.frameCount & 1) == 0 ? 0.0000004f : -0.0000004f)
                                      + (t > 1f ? 0.0000008f : 0f));

                JSONNode c = Run(w, Args1("seconds", 2f), false)["content"];

                Assert.Contains("STILL", c["meansWhat"].Value);
                Assert.DoesNotContain("MOVING", c["meansWhat"].Value);
                Assert.DoesNotContain("OSCILLATING", c["meansWhat"].Value);
                Assert.Equal("1E-05", c["noiseFloor"].Value);
            }
        }

        [Fact]
        public void A_SWING_JUST_ABOVE_THE_FLOOR_IS_REPORTED_AS_MOTION()
        {
            // The floor must not hide real motion: 50 um at ~1 Hz is an oscillation.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f + 0.000025f * Mathf.Sin(t * 6.2832f));

                JSONNode c = Run(w, Args1("seconds", 3f), false)["content"];

                Assert.Contains("OSCILLATING", c["meansWhat"].Value);
                Assert.DoesNotContain("0.0000 ", c["meansWhat"].Value);   // a swing is never printed as zero
            }
        }

        [Fact]
        public void THE_CALLER_CAN_SET_THE_NOISE_FLOOR_FOR_ITS_UNITS()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f + 0.001f * Mathf.Sin(t * 6.2832f));   // 2 mm swing

                JSONNode c = Run(w, Args1("seconds", 3f, "noiseFloor", 0.005f), false)["content"];

                Assert.Contains("STILL", c["meansWhat"].Value);
                Assert.Equal("0.005", c["noiseFloor"].Value);
            }
        }

        [Theory]
        [InlineData(1)]   // 60 fps
        [InlineData(4)]   // 15 fps -- about what VaM renders unfocused
        [InlineData(9)]   // ~7 fps
        public void A_TRAILING_WINDOW_IS_NEVER_JUDGED_BEFORE_IT_HAS_ELAPSED(int framesPerStep)
        {
            // Three agreeing samples are not a window: settleWindow=1.5 must not answer stable:true
            // after 0.13 s. A value that is still from the very first frame is the HARDEST case:
            // every reading agrees, so only the elapsed time can stop a premature verdict.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);

                JSONNode c = Run(w, Args1("seconds", 5f, "tolerance", 0.0005f, "settleWindow", 1.5f),
                                 true, framesPerStep)["content"];

                Assert.True(c["stable"].AsBool, c.ToString(""));
                float at = float.Parse(c["secondsToStable"].Value,
                                       System.Globalization.CultureInfo.InvariantCulture);
                Assert.True(at >= 1.5f, "judged a 1.5 s window after " + at + " s: " + c.ToString(""));
                Assert.Equal("1.5", c["settleWindow"].Value);   // the window used is stated
            }
        }

        [Fact]
        public void WAITUNTILSTABLEReturnsEARLYOnceTheValueSettles()
        {
            // It must stop early, or it holds the SERIAL LANE for the whole timeout every time.
            using (var w = new VamWorld())
            {
                float t0 = Time.realtimeSinceStartup;
                // Moves for the first second, then holds.
                StageParam(w, t => (t - t0) < 1f ? (t - t0) : 1f);

                JSONNode c = Run(w, Args1("seconds", 10f, "tolerance", 0.01f), true)["content"];

                Assert.True(c["stable"].AsBool, c.ToString(""));
                float elapsed = float.Parse(c["seconds"].Value,
                                            System.Globalization.CultureInfo.InvariantCulture);
                Assert.True(elapsed < 5f, "it ran " + elapsed + "s instead of stopping early");
                Assert.Contains("Settled after", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void WAITUNTILSTABLEReportsTIMEDOUTAndWARNSAgainstTrustingTheLastRead()
        {
            // The dangerous case. A caller that took `last` here would be doing exactly the point
            // read the tool exists to replace, so the reply says so in words.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 0.5f + 0.05f * Mathf.Sin(t * 6.2832f));   // never settles

                JSONNode c = Run(w, Args1("seconds", 2f, "tolerance", 0.001f), true)["content"];

                Assert.False(c["stable"].AsBool);
                Assert.True(c["timedOut"].AsBool);
                Assert.Contains("IT NEVER SETTLED", c["meansWhat"].Value);
                Assert.Contains("Do NOT treat 'last' as the value", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void ASwingWiderThanTheToleranceIsNotStableAndItsStdDevIsSmallerThanTheSwing()
        {
            // An oscillation with a steady mean has a standard deviation smaller than its swing, so
            // judging by stdDev could call a live swing settled. The op judges the peak-to-peak
            // range.
            using (var w = new VamWorld())
            {
                // Swing 0.008 and stdDev about 0.0028, either side of the tolerance.
                StageParam(w, t => 1f + 0.004f * Mathf.Sin(t * 6.2832f));

                JSONNode c = Run(w, Args1("seconds", 3f, "tolerance", 0.005f), true)["content"];

                float std = float.Parse(c["stdDev"].Value,
                                        System.Globalization.CultureInfo.InvariantCulture);
                float range = float.Parse(c["range"].Value,
                                          System.Globalization.CultureInfo.InvariantCulture);
                Assert.True(std < 0.005f && range > 0.005f, "stdDev " + std + ", swing " + range);
                Assert.False(c["stable"].AsBool, "peak-to-peak must not call a live swing settled");
            }
        }

        [Fact]
        public void TheWindowIsCAPPEDAndSaysSo()
        {
            // It holds the serial lane, so an unbounded window is a denial of service on every
            // other client. Capping silently would leave the caller believing they sampled 60s.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);

                JSONNode c = Run(w, Args1("seconds", 60f), false, 30)["content"];

                Assert.Equal("20", c["cappedTo"].Value);
            }
        }

        [Fact]
        public void EveryReportedStatisticComesFromREADINGSThatWereActuallyTaken()
        {
            // The sample count is real and the stats describe those samples, not a default. (A
            // window without one good reading is an error, which the NaN tests below cover.)
            using (var w = new VamWorld())
            {
                StageParam(w, t => 7f);

                JSONNode c = Run(w, Args1("seconds", 1f), false)["content"];

                Assert.True(c["samples"].AsInt > 0);
                Assert.Equal("7", c["mean"].Value);
                Assert.Equal("7", c["first"].Value);
                Assert.Equal("7", c["last"].Value);
            }
        }

        [Fact]
        public void ItCanSampleTheDISTANCEBetweenTwoBODYPARTS()
        {
            // The contact-geometry case: a gap that swings cannot be judged from one reading, and a
            // gap is not a param.
            using (var w = new VamWorld())
            {
                var a = new Atom { uid = "Girl", type = "Person" };
                var rb1 = new Rigidbody { name = "pelvis", position = new Vector3(0f, 0f, 0f) };
                a.linkableRigidbodies = new[] { rb1 };
                var b = new Atom { uid = "Guy", type = "Person" };
                var rb2 = new Rigidbody { name = "penisTip", position = new Vector3(0f, 0f, 1f) };
                b.linkableRigidbodies = new[] { rb2 };
                w.Controller.Stub_Atoms["Girl"] = a;
                w.Controller.Stub_Atoms["Guy"] = b;

                var args = Args.Of("atom", "Girl", "bodyPartA", "pelvis",
                                   "atomB", "Guy", "bodyPartB", "penisTip", "seconds", "1");

                JSONNode c = Run(w, args, false)["content"];

                Assert.Equal("1", c["mean"].Value);
                Assert.Contains("distance Girl/pelvis", c["source"].Value);
            }
        }

        [Fact]
        public void AnUNRESOLVABLESourceIsAPreciseREFUSALBeforeAnySampling()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);

                JSONNode r = w.Bridge.T_SampleOp(
                    Args.Of("atom", "Person", "storable", "geometry", "param", "nope"), false);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("not a FLOAT param", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void WAITUNTILSTABLEWithoutATOLERANCEIsREFUSED()
        {
            // "Stable" without a number is not a question anyone can answer, and defaulting one
            // would silently decide what "settled" means on the caller's behalf.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);

                JSONNode r = w.Bridge.T_SampleOp(Args1("seconds", 1f), true);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("tolerance", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        // --- ACHIEVED vs REQUESTED rate ---------------------------------------------------------
        //
        // The sampler can only read on a frame it is resumed on, so VaM's frame rate is a hard
        // ceiling on hz that nothing in the op can raise. A 2-second window at hz=30
        // can return eight samples, 3.8 Hz. So the reply says the rate it actually got, and a
        // caller never divides by a rate that did not happen or reads density into a sparse window.

        [Fact]
        public void TheACHIEVEDRateIsReportedAndNotJustTheREQUESTEDOne()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);

                JSONNode c = Run(w, Args1("seconds", 1f, "hz", 30f), false)["content"];

                Assert.Equal("30", c["hzRequested"].Value);
                // ~30 Hz is genuinely achievable at the stub's 60 fps, so this is the honest case.
                float achieved = c["achievedHz"].AsFloat;
                Assert.True(achieved > 20f && achieved < 40f,
                    "achievedHz was " + c["achievedHz"].Value);
                Assert.Equal("", c["rateWarning"].Value); // nothing to warn about
            }
        }

        [Fact]
        public void AFrameRateTooSLOWForTheRequestIsFLAGGEDRatherThanEchoedBack()
        {
            // 30 frames of stub clock per resume = one resume every 0.5s = a 2 Hz ceiling. Asking
            // for 30 Hz here CANNOT be honoured.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);

                JSONNode c = Run(w, Args1("seconds", 2f, "hz", 30f), false, framesPerStep: 30)
                    ["content"];

                Assert.Equal("30", c["hzRequested"].Value);
                Assert.True(c["achievedHz"].AsFloat < 5f, "achievedHz was " + c["achievedHz"].Value);
                // The warning must NAME the ceiling, or a caller reads "slow" as "broken" and goes
                // hunting the read instead of the frame rate.
                Assert.Contains("frame", c["rateWarning"].Value);
                Assert.Contains("30", c["rateWarning"].Value);
            }
        }

        [Fact]
        public void AnEARLYReturnRatesItselfOverTheWindowItACTUALLYRanNotTheOneRequested()
        {
            // The rate divides by the ELAPSED time, not the requested `seconds`. In the tests above
            // the two are nearly equal; a wait for stability returns early, so here they are not.
            // Rating 6 samples from 0.3s over a 20s budget would report 0.3 Hz for a sampler that
            // ran at a healthy 20, and warn about it.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);   // dead steady: settles almost immediately

                JSONNode c = Run(w, Args1("seconds", 20f, "hz", 30f, "tolerance", 0.01f), true)
                    ["content"];

                Assert.True(c["stable"].AsBool, c.ToString(""));
                Assert.True(c["seconds"].AsFloat < 5f, "it should have returned early");
                float achieved = c["achievedHz"].AsFloat;
                Assert.True(achieved > 20f, "achievedHz was " + c["achievedHz"].Value
                    + " -- rated over the requested window rather than the real one");
                Assert.Equal("", c["rateWarning"].Value);
            }
        }

        [Fact]
        public void TheFRAMECountIsReportedSoASlowGameIsDistinguishableFromASlowREAD()
        {
            // The two causes of a sparse window need different fixes: a slow game is not the read's
            // fault, an expensive read is. One number separates them: if frames is high and samples
            // is low the READ is dropping them; if frames is low the game is.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);

                JSONNode c = Run(w, Args1("seconds", 2f, "hz", 30f), false, framesPerStep: 30)
                    ["content"];

                // 2s of stub clock at 0.5s per resume: a handful of frames, and every one of them
                // produced a sample, so the read is NOT the bottleneck.
                Assert.True(c["frames"].AsInt > 0, "frames was " + c["frames"].Value);
                Assert.True(c["frames"].AsInt < 12, "frames was " + c["frames"].Value);
                Assert.True(c["samples"].AsInt <= c["frames"].AsInt,
                    "more samples than frames is impossible: " + c["samples"].Value
                    + " vs " + c["frames"].Value);
            }
        }

        [Fact]
        public void ItIsReachableThroughDispatchUnderItsOwnName()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);
                var payload = new JSONClass();
                payload["tool"] = "sample";
                payload["arguments"] = Args1("seconds", 0.2f);
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "r1")));
            }
        }

        // --- mode=until: wait for a threshold -------------------------------------------------

        [Fact]
        public void UNTILStopsEarlyOnceTheConditionHoldsAndReportsTheValueReached()
        {
            // A ramp 0 -> 10 over 10 s; "hold until >= 5" must return around t=5, not run the
            // whole window, and must report the value it actually saw, not the threshold.
            using (var w = new VamWorld())
            {
                StageParam(w, t => t);
                JSONNode c = Run(w, Args1("mode", "until", "op", "ge", "value", 5f, "seconds", 10f),
                                 false)["content"];

                Assert.True(c["met"].AsBool, c.ToString(""));
                Assert.False(c["timedOut"].AsBool);
                Assert.True(c["reachedValue"].AsFloat >= 5f, c["reachedValue"].Value);
                Assert.True(c["seconds"].AsFloat < 6f, "it ran the whole window: " + c["seconds"].Value);
            }
        }

        [Fact]
        public void UNTILThatIsNeverMetTimesOutAndSaysSoWithTheLastValue()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);
                JSONNode c = Run(w, Args1("mode", "until", "op", "lt", "value", 0f, "seconds", 1f),
                                 false)["content"];

                Assert.False(c["met"].AsBool);
                Assert.True(c["timedOut"].AsBool);
                Assert.Equal("1", c["reachedValue"].Value);
            }
        }

        [Fact]
        public void EveryOperatorMeansWhatItSays()
        {
            // Strict vs inclusive matters at exactly the threshold: a constant 3 meets le/ge 3 and
            // fails lt/gt 3.
            var want = new System.Collections.Generic.Dictionary<string, bool>
            {
                { "lt", false }, { "le", true }, { "gt", false }, { "ge", true },
            };
            foreach (var kv in want)
            {
                using (var w = new VamWorld())
                {
                    StageParam(w, t => 3f);
                    JSONNode c = Run(w, Args1("mode", "until", "op", kv.Key, "value", 3f,
                                              "seconds", 0.3f), false)["content"];
                    Assert.True(kv.Value == c["met"].AsBool, kv.Key + " -> " + c.ToString(""));
                }
            }
        }

        [Fact]
        public void UNTILWithAMissingOrUnknownOperatorIsREFUSED()
        {
            using (var w = new VamWorld())
            {
                StageParam(w, t => 1f);
                JSONNode none = w.Bridge.T_SampleOp(Args1("mode", "until", "value", 1f), false);
                JSONNode bad = w.Bridge.T_SampleOp(Args1("mode", "until", "op", "eq", "value", 1f),
                                                   false);
                JSONNode noValue = w.Bridge.T_SampleOp(Args1("mode", "until", "op", "ge"), false);

                Assert.Equal("bad_request", none["category"].Value);
                Assert.Equal("bad_request", bad["category"].Value);
                Assert.Equal("bad_request", noValue["category"].Value);
            }
        }

        [Fact]
        public void UNTILWaitsTenSecondsByDefaultNotASamplesThree()
        {
            // A wait is meant to wait: a value that crosses at t=6 must be caught with no 'seconds'.
            using (var w = new VamWorld())
            {
                StageParam(w, t => t);
                JSONNode c = Run(w, Args1("mode", "until", "op", "ge", "value", 6f), false)["content"];
                Assert.True(c["met"].AsBool, c.ToString(""));
            }
        }

        [Theory]
        [InlineData("seconds")]
        [InlineData("hz")]
        public void ANonFiniteWindowArgumentIsRefusedBeforeTheSamplerStarts(string arg)
        {
            // seconds=NaN passes both `<= 0` and `> max`, and `elapsed >= NaN` is never true: the
            // sampler would hold the serial lane forever and never reply.
            using (var w = new VamWorld())
            {
                StageParam(w, t => 5f);
                JSONNode r = w.Bridge.T_SampleOp(Args1(arg, "NaN"), false);
                Assert.False(VamMcpBridge.T_IsAsyncPending(r));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains(arg, r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void ANaNBODYPARTPositionIsUNREADABLENeverADistance()
        {
            // The distance path has its own NaN guard. A rigidbody that has blown up reports a NaN
            // position; the distance is then NaN, which must count as a failed read, exactly like a
            // NaN param.
            using (var w = new VamWorld())
            {
                var a = new Atom { uid = "Girl", type = "Person" };
                var rb1 = new Rigidbody { name = "pelvis", position = new Vector3(float.NaN, 0f, 0f) };
                a.linkableRigidbodies = new[] { rb1 };
                var b = new Atom { uid = "Guy", type = "Person" };
                var rb2 = new Rigidbody { name = "penisTip", position = new Vector3(0f, 0f, 1f) };
                b.linkableRigidbodies = new[] { rb2 };
                w.Controller.Stub_Atoms["Girl"] = a;
                w.Controller.Stub_Atoms["Guy"] = b;

                var args = Args.Of("mode", "until", "op", "ge", "value", "1",
                                   "atom", "Girl", "bodyPartA", "pelvis",
                                   "atomB", "Guy", "bodyPartB", "penisTip", "seconds", "0.5");

                JSONNode r = Run(w, args, false);

                Assert.Equal("indeterminate", r["category"].Value);
                Assert.True(r["content"]["unreadableReads"].AsInt > 0, r.ToString(""));
            }
        }

        [Fact]
        public void ANaNReadingIsUNREADABLENeverAValue()
        {
            // A physics value that has blown up reads NaN. Fed into the statistics it becomes a NaN
            // "mean", and against a threshold it compares false forever -- a wait that times out
            // quietly. It is a FAILED READ, and a window of only failed reads is no value at all.
            using (var w = new VamWorld())
            {
                StageParam(w, t => float.NaN);
                JSONNode r = Run(w, Args1("mode", "until", "op", "ge", "value", 1f, "seconds", 0.5f),
                                 false);

                Assert.Equal("indeterminate", r["category"].Value);
                Assert.True(r["content"]["unreadableReads"].AsInt > 0, r.ToString(""));
            }
        }
    }
}
