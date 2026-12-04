// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp P4-22: TEMPORAL PRIMITIVES -- sample a value OVER TIME instead of at an instant.
//
// THE FAILURE THIS EXISTS FOR, reported from live work and ranked by the reporter as the single
// highest-value gap: several confidently-wrong conclusions came from POINT readings of a settling or
// oscillating system.
//   * A value was sampled 16s after a change and slow convergence was called "no engagement".
//   * A value was read ONCE while the thing being measured was swinging +/-1.3cm at ~1Hz, giving a
//     different answer every time it was asked.
// A single-shot read of a physics system is inherently unreliable, and EVERY agent driving this
// server will hit it. One number cannot distinguish "settled here", "still moving toward here" and
// "oscillating through here" -- and those demand different next actions.
//
// TWO PUBLISHED TOOLS, ONE WIRE OP. `sample` answers "what is this value DOING over a window";
// `wait_until_stable` answers "tell me when it has STOPPED". They share every line of machinery but
// are different questions, and a caller must never be unsure which it asked -- the same reason
// scene_play and scene_stop are two tools over one `freeze` op.
//
// WHAT "STABLE" MEANS, stated rather than implied: the PEAK-TO-PEAK RANGE over a trailing window is
// within `tolerance`. Peak-to-peak rather than a standard deviation because an oscillation with a
// steady mean has a small mean-error and a large swing -- and the swing is what makes a reading
// unreliable. A trailing window rather than the whole run because a value that has settled should
// not stay "unstable" forever because of how it started.
//
// IT HOLDS THE SERIAL LANE FOR ITS WHOLE DURATION, which is why the cap is small and stated: this
// is the one op whose cost is time by design.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // The lane is SERIAL: everything else waits behind a sample. 20s covers the 16s window that
        // produced the reported false negative and still sits under the SLOW tier's 30s deadline,
        // so a sampler cannot routinely outlive the budget that is meant to contain it.
        const float MaxSampleSeconds = 20f;
        const float DefaultSampleSeconds = 3f;
        const float DefaultUntilSeconds = 10f;
        // Fast enough to see a ~1Hz oscillation properly (the reported case), slow enough that a
        // long window does not accumulate tens of thousands of points.
        const float DefaultSampleHz = 20f;
        const float MaxSampleHz = 90f;
        // A trailing window shorter than this cannot show a low-frequency swing at all, so calling
        // something "stable" from it would be exactly the point-reading mistake with extra steps.
        const float DefaultSettleWindowSec = 0.75f;
        // P7-02: a range at or below this is NOT motion. 0.8 um and 3 um of physics jitter on a
        // body that was not moving were labelled MOVING / OSCILLATING (live 2026-10-09). 1e-5 in
        // the source's own units: 10 um for a distance. A caller with other units sets noiseFloor.
        const float DefaultNoiseFloor = 0.00001f;

        /// <summary>What is being sampled, resolved ONCE before the loop starts.</summary>
        sealed class ScalarSource
        {
            public JSONStorableFloat Param;          // a float param
            public Rigidbody BodyA, BodyB;           // or the distance between two body parts
            public string Describe;

            public bool TryRead(out float value)
            {
                if (Param != null)
                {
                    value = Param.val;
                    // A blown-up physics value reads NaN/Infinity. It is a FAILED read, not a value:
                    // fed into the statistics it becomes a NaN mean, and against a wait_until
                    // threshold it compares false forever, so the wait times out quietly.
                    return !float.IsNaN(value) && !float.IsInfinity(value);
                }
                if (BodyA != null && BodyB != null)
                {
                    Vector3 a = BodyA.position, b = BodyB.position;
                    float dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
                    value = (float)Math.Sqrt(dx * dx + dy * dy + dz * dz);
                    return !float.IsNaN(value) && !float.IsInfinity(value);
                }
                value = 0f;
                return false;
            }
        }

        /// <summary>P6-02's stop condition: `value op threshold`, strict or inclusive as named.</summary>
        sealed class UntilCondition
        {
            readonly string _op;
            readonly float _threshold;

            public UntilCondition(string op, float threshold)
            {
                _op = op;
                _threshold = threshold;
            }

            public static bool Known(string op)
            {
                return op == "lt" || op == "le" || op == "gt" || op == "ge";
            }

            public bool Holds(float v)
            {
                switch (_op)
                {
                    case "lt": return v < _threshold;
                    case "le": return v <= _threshold;
                    case "gt": return v > _threshold;
                    default: return v >= _threshold;
                }
            }

            public string Describe()
            {
                return "value " + _op + " " + _threshold.ToString("R",
                    System.Globalization.CultureInfo.InvariantCulture);
            }
        }

        static Rigidbody FindBodyPart(Atom atom, string name)
        {
            if (atom == null || string.IsNullOrEmpty(name)) return null;
            Rigidbody[] bodies = atom.linkableRigidbodies;
            if (bodies == null) return null;
            string want = name.ToLowerInvariant();
            for (int i = 0; i < bodies.Length; i++)
            {
                if (bodies[i] == null) continue;
                string n = (bodies[i].name ?? "").ToLowerInvariant();
                if (n == want) return bodies[i];
            }
            for (int i = 0; i < bodies.Length; i++)   // substring fallback, exact preferred
            {
                if (bodies[i] == null) continue;
                string n = (bodies[i].name ?? "").ToLowerInvariant();
                if (n.IndexOf(want, StringComparison.Ordinal) >= 0) return bodies[i];
            }
            return null;
        }

        /// <summary>Resolve the scalar source, or explain precisely why not.</summary>
        ScalarSource ResolveSource(JSONNode args, out JSONNode error)
        {
            error = null;
            var sc = SuperController.singleton;
            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid))
            {
                error = Err("bad_request", "'atom' is required");
                return null;
            }
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null)
            {
                error = Err("not_found", "atom not found: " + uid);
                return null;
            }

            // SOURCE B: the DISTANCE between two body parts. This is the contact-geometry case and
            // the one the reported oscillation was actually about -- a gap that swings cannot be
            // judged from one reading.
            string partA = args["bodyPartA"].Value;
            string partB = args["bodyPartB"].Value;
            if (!string.IsNullOrEmpty(partA) || !string.IsNullOrEmpty(partB))
            {
                string otherUid = args["atomB"].Value;
                Atom atomB = string.IsNullOrEmpty(otherUid) ? atom : sc.GetAtomByUid(otherUid);
                if (atomB == null)
                {
                    error = Err("not_found", "atomB not found: " + otherUid);
                    return null;
                }
                Rigidbody a = FindBodyPart(atom, partA);
                Rigidbody b = FindBodyPart(atomB, partB);
                if (a == null || b == null)
                {
                    error = Err("item_missing",
                        "could not resolve both body parts ('" + partA + "' on " + uid
                        + ", '" + partB + "' on " + (atomB.uid ?? "?")
                        + "). Use list_body_parts to see the real names.");
                    return null;
                }
                var src = new ScalarSource();
                src.BodyA = a;
                src.BodyB = b;
                src.Describe = "distance " + uid + "/" + (a.name ?? "") + " -> "
                             + (atomB.uid ?? "") + "/" + (b.name ?? "");
                return src;
            }

            // SOURCE A: a float param.
            string storableId = args["storable"].Value;
            string paramName = args["param"].Value;
            if (string.IsNullOrEmpty(storableId) || string.IsNullOrEmpty(paramName))
            {
                error = Err("bad_request",
                    "give either 'storable'+'param' (a float param) or "
                    + "'bodyPartA'+'bodyPartB' (their distance). Neither was supplied.");
                return null;
            }
            JSONStorable st = atom.GetStorableByID(storableId);
            if (st == null)
            {
                error = Err("not_found",
                    "atom '" + uid + "' has no storable '" + storableId + "'");
                return null;
            }
            JSONStorableFloat f = st.GetFloatJSONParam(paramName);
            if (f == null)
            {
                error = Err("item_missing",
                    "'" + paramName + "' is not a FLOAT param on '" + storableId
                    + "'. Only numeric values can be sampled over time.");
                return null;
            }
            var s2 = new ScalarSource();
            s2.Param = f;
            s2.Describe = uid + "/" + storableId + "/" + paramName;
            return s2;
        }

        /// <summary>The window/rate/clock arguments every sampler shares (sample, engagement window):
        /// seconds (capped at the 20 s lane limit), hz (capped at 90), clock real|sim. Returns an
        /// error, or null with the outs set.</summary>
        static JSONNode ParseSamplingArgs(JSONNode args, string opName, out float seconds, out bool capped,
                                          out float hz, out bool simClock)
        {
            seconds = hz = 0f;
            capped = simClock = false;
            JSONNode nonFinite = NonFiniteArg(args, opName, "seconds", "hz");
            if (nonFinite != null) return nonFinite;
            seconds = args["seconds"] != null && args["seconds"].Value != ""
                ? args["seconds"].AsFloat : DefaultSampleSeconds;
            if (seconds <= 0f) seconds = DefaultSampleSeconds;
            capped = seconds > MaxSampleSeconds;
            if (capped) seconds = MaxSampleSeconds;

            hz = args["hz"] != null && args["hz"].Value != "" ? args["hz"].AsFloat : DefaultSampleHz;
            if (hz <= 0f) hz = DefaultSampleHz;
            if (hz > MaxSampleHz) hz = MaxSampleHz;

            // P7-05: which clock windows, settling and timeouts are counted in. "real" (default) is
            // wall-clock; "sim" is GAME time (Time.time), which falls behind when frames are slow --
            // live 2026-10-09 the sim ran ~40% speed unfocused, so wall-clock waits were 2.4x short.
            string clock = args["clock"].Value;
            if (string.IsNullOrEmpty(clock)) clock = "real";
            simClock = clock == "sim";
            if (clock != "real" && clock != "sim")
                return Err("bad_request",
                    "'clock' must be 'real' or 'sim' (got '" + clock + "').");
            return null;
        }

        /// <summary>P1-14 review finding 6: a NaN survives every `&lt;= 0` / `&gt; max` clamp, and a
        /// NaN window length never ends the loop (`elapsed >= NaN` is never true) -- the sampler held
        /// the serial lane forever. Any GIVEN argument among `keys` that is not a finite number is a
        /// bad request, refused before a coroutine starts.</summary>
        static JSONNode NonFiniteArg(JSONNode args, string opName, params string[] keys)
        {
            foreach (string k in keys)
            {
                if (args[k] == null || args[k].Value == "") continue;
                float v = args[k].AsFloat;
                if (float.IsNaN(v) || float.IsInfinity(v))
                    return Err("bad_request", "'" + k + "' must be a finite number (got '"
                        + args[k].Value + "')");
            }
            return null;
        }

        /// <summary>The run's timing, measured not assumed -- shared by every sampler so a caller
        /// reads the same fields (achieved vs requested rate, physics speed) from each.</summary>
        static void AppendRunRate(JSONClass content, int samples, float elapsedTotal, float simTotal,
                                  int frames, float hz, bool simClock, bool realCapReached)
        {
            content["samples"].AsInt = samples;
            content["seconds"] = FloatNode(elapsedTotal);
            content["frames"].AsInt = frames;
            // P7-05: how fast the SIMULATION ran over this window, measured, not assumed.
            float speed = elapsedTotal > 0f ? simTotal / elapsedTotal : 1f;
            content["clock"] = simClock ? "sim" : "real";
            content["simSeconds"] = FloatNode(simTotal);
            content["focused"].AsBool = Application.isFocused;
            if (realCapReached) content["realCapReached"].AsBool = true;
            // A rate needs FRAMES to be a rate. A sampler that ended on its first frame (a
            // condition already true) saw microseconds of real time and no game time, which read
            // as "0% sim speed, 0 fps" (review of P7-05) -- absent, not zero, when unmeasured.
            bool rated = frames >= 2;
            if (rated)
            {
                content["physicsSpeed"] = FloatNode(speed);
                content["fps"] = FloatNode(frames / elapsedTotal);
            }
            if (rated && speed < 0.9f)
                content["simWarning"] =
                    "SLOW SIM: physics ran at " + Mathf.RoundToInt(speed * 100f) + "% of real time ("
                    + (elapsedTotal > 0f ? frames / elapsedTotal : 0f).ToString("F0") + " fps, "
                    + (Application.isFocused ? "focused" : "VaM NOT focused") + "). "
                    + elapsedTotal.ToString("F2") + " real s simulated only " + simTotal.ToString("F2")
                    + " s, so anything settling takes ~" + (1f / Math.Max(speed, 0.01f)).ToString("F1")
                    + "x longer in wall-clock time. Pass clock:'sim' to count the window in "
                    + "simulated seconds.";

            // ACHIEVED, NOT REQUESTED. MEASURED LIVE 2026-08-07: a 2s window at hz=30 returned 8
            // samples (3.8 Hz) while the reply said `hz: 30`; 5, 30 and 90 Hz all delivered ~2 Hz.
            // The sampler can only read on a frame it is resumed on, so the game's frame rate is a
            // hard ceiling that nothing here can raise -- but reporting the rate we ASKED for as
            // though we got it is the same clean-looking-wrong-number failure this whole op exists
            // to prevent. `hz` is kept as `hzRequested` so the two can never be confused again.
            float achieved = elapsedTotal > 0f ? samples / elapsedTotal : 0f;
            content["hzRequested"] = FloatNode(hz);
            content["achievedHz"] = FloatNode(achieved);
            // Half the request is the threshold: sampling jitter costs a few percent, so anything
            // near half means the ceiling was hit rather than missed by rounding.
            if (achieved < hz * 0.5f)
                content["rateWarning"] =
                    "SPARSE: asked for " + hz.ToString("F0") + " Hz, achieved "
                    + achieved.ToString("F1") + " Hz (" + samples + " samples over "
                    + frames + " frames). A sample can only be taken on a frame, so VaM's frame "
                    + "rate is the ceiling -- treat this window as coarse, and do not read "
                    + "density into it.";
        }

        JSONNode SampleOp(JSONNode args, string requestId, bool untilStable)
        {
            // P1-14 (a), D-039: a METRIC other than the default scalar. The engagement reading is a
            // metric of sample, not a tool of its own (the tool budget). It is several readings over a
            // window, not one scalar, so it cannot be waited on or hold-checked.
            string metric = args["metric"].Value;
            if (!string.IsNullOrEmpty(metric))
            {
                if (metric != "engagement")
                    return Err("bad_request", "unknown metric '" + metric + "' (known: engagement)");
                if (untilStable || args["mode"].Value == "until" || args["mode"].Value == "hold")
                    return Err("bad_request", "the engagement metric is a window of several "
                        + "readings, not one scalar -- it cannot be waited on or hold-checked. Use "
                        + "vam_core_watch mode 'sample' with metric 'engagement'.");
                return EngagementMetricOp(args, requestId);
            }

            // P6-03: an end-of-frame hold check is a different question with its own op body.
            if (args["mode"].Value == "hold") return HoldOp(args, requestId);

            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            JSONNode error;
            ScalarSource source = ResolveSource(args, out error);
            if (source == null) return error;

            float seconds, hz;
            bool capped, simClock;
            JSONNode argError = ParseSamplingArgs(args, "sample", out seconds, out capped, out hz, out simClock);
            if (argError != null) return argError;

            float tolerance = args["tolerance"] != null && args["tolerance"].Value != ""
                ? args["tolerance"].AsFloat : 0f;
            if (untilStable && tolerance <= 0f)
                return Err("bad_request",
                    "'tolerance' is required and must be > 0 -- 'stable' means "
                    + "the peak-to-peak range over a trailing window is within it, and without a "
                    + "number that is not a question anyone can answer.");

            bool windowGiven = args["settleWindow"] != null && args["settleWindow"].Value != "";
            float window = windowGiven ? args["settleWindow"].AsFloat : DefaultSettleWindowSec;
            if (window <= 0f) window = DefaultSettleWindowSec;
            // A window as long as the run can NEVER be judged: every reading is taken before the run
            // ends, so none sits at or before the window's start (review of P7-01 -- clamping it to
            // the run made a flat value read "NEVER SETTLED"). An explicit one is the caller's error;
            // a defaulted one shrinks to half the run, and the reply states the window used.
            if (window >= seconds)
            {
                if (windowGiven && tolerance > 0f)
                    return Err("bad_request",
                        "settleWindow (" + window.ToString("G3") + " s) must be shorter than seconds ("
                        + seconds.ToString("G3") + " s): a trailing window cannot be judged until it "
                        + "has been watched whole, and the run ends first.");
                window = seconds * 0.5f;
            }

            float noiseFloor = args["noiseFloor"] != null && args["noiseFloor"].Value != ""
                ? args["noiseFloor"].AsFloat : DefaultNoiseFloor;
            if (noiseFloor < 0f) noiseFloor = DefaultNoiseFloor;

            // P6-02: mode=until -- hold until the value satisfies `op value`, or the window ends.
            UntilCondition until = null;
            if (args["mode"].Value == "until")
            {
                string opName = args["op"].Value;
                if (!UntilCondition.Known(opName))
                    return Err("bad_request",
                        "'op' must be one of lt, le, gt, ge (got '" + opName + "').");
                if (args["value"] == null || args["value"].Value == "")
                    return Err("bad_request", "'value' is required.");
                until = new UntilCondition(opName, args["value"].AsFloat);
                untilStable = false;
                // A wait is meant to WAIT: 10 s unless asked, not the 3 s a plain sample uses.
                if (args["seconds"] == null || args["seconds"].Value == "")
                    seconds = DefaultUntilSeconds;
            }

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try
            {
                started = StartCoroutine(SampleCo(reply, source, seconds, hz, tolerance, window,
                                                  untilStable, capped, until, noiseFloor,
                                                  simClock));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] sample coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // C#5: try/FINALLY only around the yields.
        IEnumerator SampleCo(AsyncReply reply, ScalarSource source, float seconds, float hz,
                             float tolerance, float window, bool untilStable, bool capped,
                             UntilCondition until, float noiseFloor, bool simClock)
        {
            try
            {
                var values = new List<float>();
                var times = new List<float>();
                float t0 = Time.realtimeSinceStartup;
                float s0 = Time.time;
                bool realCapReached = false;
                float interval = 1f / hz;
                float nextAt = 0f;
                bool becameStable = false;
                float stableAt = 0f;
                bool met = false;
                float metValue = 0f;
                float metAt = 0f;
                int unreadable = 0;
                // Resumes of this coroutine, i.e. FRAMES the sampler was alive for. Reported because
                // it is the one number that separates "the game is slow" from "the read is slow" --
                // see the achieved-rate note below.
                int frames = 0;
                float lastElapsed = 0f;

                while (true)
                {
                    float realElapsed = Time.realtimeSinceStartup - t0;
                    float elapsed = simClock ? Time.time - s0 : realElapsed;
                    // The lane is bounded in REAL time whatever the clock: 20 simulated seconds at
                    // 40% speed would otherwise hold every other call for 50.
                    if (simClock && realElapsed >= MaxSampleSeconds)
                    {
                        realCapReached = true;
                        break;
                    }
                    lastElapsed = elapsed;
                    if (elapsed >= seconds) break;
                    if (elapsed >= nextAt)
                    {
                        float v;
                        if (source.TryRead(out v))
                        {
                            values.Add(v);
                            times.Add(elapsed);
                            if (until != null && until.Holds(v))
                            {
                                met = true;
                                metValue = v;
                                metAt = elapsed;
                                break;
                            }
                            // STABILITY IS CHECKED AS WE GO, not at the end, because
                            // `wait_until_stable` must be able to STOP EARLY -- otherwise it holds
                            // the serial lane for the full timeout every single time.
                            if (tolerance > 0f && !becameStable
                                && TrailingRangeWithin(values, times, elapsed, window, tolerance))
                            {
                                becameStable = true;
                                stableAt = elapsed;
                                if (untilStable) break;
                            }
                        }
                        else
                        {
                            unreadable++;
                        }
                        nextAt += interval;
                        // A stall (a long frame) must not make the sampler burst to catch up.
                        if (nextAt < elapsed) nextAt = elapsed + interval;
                    }
                    frames++;
                    yield return null;
                }

                var content = new JSONClass();
                content["source"] = source.Describe;
                float elapsedTotal = Time.realtimeSinceStartup - t0;
                AppendRunRate(content, values.Count, elapsedTotal, Time.time - s0, frames, hz, simClock,
                              realCapReached);
                if (unreadable > 0) content["unreadableReads"].AsInt = unreadable;

                if (values.Count == 0)
                {
                    // NEVER a zero. A window that produced no readings is not a value of 0 -- that
                    // is the exact shape of false negative this op exists to prevent.
                    reply.Send(Err("indeterminate",
                        "the source produced NO readings in " + seconds.ToString("F2")
                        + "s, so there is no value to report. This is not a measurement of zero.",
                        content));
                    yield break;
                }

                float min = values[0], max = values[0], sum = 0f;
                for (int i = 0; i < values.Count; i++)
                {
                    float v = values[i];
                    if (v < min) min = v;
                    if (v > max) max = v;
                    sum += v;
                }
                float mean = sum / values.Count;
                float varSum = 0f;
                for (int i = 0; i < values.Count; i++)
                {
                    float d = values[i] - mean;
                    varSum += d * d;
                }
                float stdDev = (float)Math.Sqrt(varSum / values.Count);
                float range = max - min;

                content["min"] = FloatNode(min);
                content["max"] = FloatNode(max);
                content["mean"] = FloatNode(mean);
                content["stdDev"] = FloatNode(stdDev);
                content["range"] = FloatNode(range);
                content["first"] = FloatNode(values[0]);
                content["last"] = FloatNode(values[values.Count - 1]);
                // NET DRIFT vs SWING: a value that ends where it started may still have travelled.
                content["netChange"] = FloatNode(values[values.Count - 1] - values[0]);
                content["noiseFloor"] = FloatNode(noiseFloor);
                if (becameStable) content["secondsToStable"] = FloatNode(stableAt);
                if (tolerance > 0f)
                {
                    // Only a run with a tolerance JUDGED stability (live finding F3: a plain
                    // sample's "stable: false" beside "STILL" read as a contradiction).
                    content["stable"].AsBool = becameStable;
                    content["tolerance"] = FloatNode(tolerance);
                    content["settleWindow"] = FloatNode(window);
                }
                if (capped)
                    content["cappedTo"] = FloatNode(MaxSampleSeconds);

                if (untilStable && !becameStable)
                    content["timedOut"].AsBool = true;

                if (until != null)
                {
                    content["condition"] = until.Describe();
                    string stopped = realCapReached
                        ? "stopped at the 20 s real-time cap after " + lastElapsed.ToString("F1")
                          + " simulated s"
                        : "within " + seconds.ToString("F1") + "s";
                    content["met"].AsBool = met;
                    content["timedOut"].AsBool = !met;
                    // The value actually SEEN when it was met -- or, if never, the last reading,
                    // so a caller can see how far off it was. Never the threshold itself.
                    content["reachedValue"] = FloatNode(met ? metValue : values[values.Count - 1]);
                    if (met) content["secondsToMet"] = FloatNode(metAt);
                    content["meansWhat"] = met
                        ? "Condition met after " + metAt.ToString("F2") + "s at "
                          + metValue.ToString("G4") + "."
                        : "NOT MET (" + stopped + "); the last reading was "
                          + values[values.Count - 1].ToString("G4") + " (window min "
                          + min.ToString("G4") + ", max " + max.ToString("G4") + ").";
                    reply.Send(Ok(content));
                    yield break;
                }

                // THE INTERPRETATION, because the numbers alone reproduce the original mistake.
                // A caller reading `mean` and stopping is doing a point reading with extra steps.
                // JUDGED only if one whole window was watched. A run that ended first (the real
                // cap under clock:'sim', or a short run) has no stability verdict at all -- calling
                // that "never settled" would blame the value for the instrument's limit.
                bool judged = lastElapsed >= window;
                if (tolerance > 0f) content["judged"].AsBool = judged || becameStable;
                if (untilStable && !becameStable && !judged)
                    content["meansWhat"] =
                        "UNJUDGED: the run ended ("
                        + (realCapReached ? "at the 20 s real-time cap" : "out of time") + ") after "
                        + lastElapsed.ToString("F2") + " s, before one whole " + window.ToString("G3")
                        + " s window had been watched. No stability verdict is possible: run longer, "
                        + "or shorten settleWindow.";
                else if (untilStable && !becameStable)
                    content["meansWhat"] =
                        "IT NEVER SETTLED within " + seconds.ToString("F1") + "s: the trailing "
                        + window.ToString("F2") + "s still swings " + range.ToString("G4")
                        + " (tolerance " + tolerance.ToString("G4") + "). Do NOT treat 'last' as "
                        + "the value -- it is one point on a moving curve. Either it is still "
                        + "converging (check netChange) or it is oscillating (check range vs "
                        + "netChange).";
                else if (becameStable)
                    content["meansWhat"] =
                        "Settled after " + stableAt.ToString("F2") + "s. 'last' is a fair reading.";
                else if (range <= noiseFloor)
                    content["meansWhat"] =
                        "STILL: it varied by " + range.ToString("G3") + ", at or below the noise floor "
                        + noiseFloor.ToString("G3") + " -- that is jitter, not motion. 'last' is a fair "
                        + "reading.";
                else if (range > 0f && Math.Abs(values[values.Count - 1] - values[0]) < range * 0.5f)
                    content["meansWhat"] =
                        "OSCILLATING: it swings " + range.ToString("G3") + " but ends near where it "
                        + "began, so any SINGLE read lands somewhere in that band at random. Use "
                        + "mean/range, not a point read.";
                else
                    content["meansWhat"] =
                        "MOVING: net change " + (values[values.Count - 1] - values[0]).ToString("G3")
                        + " over the window with a " + range.ToString("G3") + " spread. It had not "
                        + "finished changing -- sample longer or watch with mode 'stable' before "
                        + "concluding anything from one number.";

                reply.Send(Ok(content));
            }
            finally
            {
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        /// <summary>
        /// Is the PEAK-TO-PEAK range over the trailing <paramref name="window"/> within tolerance?
        /// </summary>
        /// <remarks>
        /// PEAK-TO-PEAK, not a standard deviation: an oscillation with a steady mean has a small
        /// mean-error and a large swing, and it is the SWING that makes a single reading unreliable.
        /// TRAILING, not whole-run: a value that has settled must not stay "unstable" forever
        /// because of how it started.
        /// At least THREE samples are required -- two points are always "within range" of each
        /// other for a large enough tolerance, so a two-point stability claim is not evidence.
        /// AND THE WINDOW MUST BE OBSERVED END TO END (P7-01, live 2026-10-09: settleWindow=1.5
        /// returned stable after 0.13 s from 3 samples). A window counts only once a reading exists
        /// at or before its start; that boundary reading is part of the range, so a sparse frame
        /// rate brackets the window instead of leaving its start unseen.
        /// </remarks>
        static bool TrailingRangeWithin(List<float> values, List<float> times, float now,
                                        float window, float tolerance)
        {
            float cutoff = now - window;
            if (times.Count == 0 || times[0] > cutoff) return false;
            int n = 0;
            float min = 0f, max = 0f;
            for (int i = times.Count - 1; i >= 0; i--)
            {
                bool boundary = times[i] < cutoff;
                float v = values[i];
                if (n == 0) { min = v; max = v; }
                else
                {
                    if (v < min) min = v;
                    if (v > max) max = v;
                }
                n++;
                if (boundary) break;   // the reading AT the window's start, included, then done
            }
            if (n < 3) return false;
            return (max - min) <= tolerance;
        }
    }
}
