// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-14 (a), MCP-GAPS G-009: the ENGAGEMENT reading -- "is he in her, how deep, how far off-axis?".
// Spec: docs/superpowers/specs/2026-11-12-engagement-reading-design.md. The formula is
// ToySerialController's production one, read from its installed source (MaleReference.cs Update,
// FemaleTarget.cs UpdateVaginaTarget, TCodeDevice.cs GetClosestPointOnReference/IsColliding); the
// formula is used, no code is copied. Landmarks are VaM's OWN: the male's Gen1..Gen3b capsule
// colliders and the receiver's CollisionTrigger rigidbodies -- never a control handle, never a
// third-party plugin's private state. Anything missing is an error naming it, never a zero.
//
// Two modes over one wire op: a single read, and mode=window (published as its own SLOW tool) that
// samples the same reading over time and hands each one to EngagementWindow for the analysis.
// Landmarks are RESOLVED ONCE and MEASURED per reading, so a window does not re-search the hierarchy
// every frame and a single read and a window cannot disagree about what was measured.
using System;
using System.Collections;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        static readonly string[] ShaftColliders =
        {
            "AutoColliderGen1Hard", "AutoColliderGen2Hard", "AutoColliderGen3aHard", "AutoColliderGen3bHard",
        };

        // A dropout shorter than this is a flicker, not a pull-out (spec: hysteresis). ~4 readings at
        // the default 20 Hz; a caller tunes it with debounceSeconds.
        const float DefaultEngagementDebounceSec = 0.15f;
        // A depth change smaller than this is not a stroke reversal: the live T0 tolerance (3 mm).
        const float DefaultReversalMinM = 0.003f;

        /// <summary>opening name -> (entrance trigger, deeper trigger) on the receiver. `vagina` is
        /// ToySerialController's own pair; `mouth` follows VaM's same trigger pattern (verified live).
        /// VaM has no native anal trigger.</summary>
        static bool OpeningTriggers(string opening, out string entrance, out string deeper)
        {
            switch (opening)
            {
                case "vagina": entrance = "LabiaTrigger"; deeper = "VaginaTrigger"; return true;
                case "mouth": entrance = "LipTrigger"; deeper = "MouthTrigger"; return true;
                default: entrance = deeper = null; return false;
            }
        }

        /// <summary>The receiver's native CollisionTrigger ladder for an opening, entrance first. Names
        /// OBSERVED as storable ids in saved scenes (Saves/scene/*.json), not guessed.</summary>
        static string[] LadderFor(string opening)
        {
            if (opening == "caller-chosen") return new string[0];   // no native ladder to read
            if (opening == "mouth") return new[] { "LipTrigger", "MouthTrigger", "ThroatTrigger" };
            return new[] { "LabiaTrigger", "VaginaTrigger", "DeepVaginaTrigger", "DeeperVaginaTrigger" };
        }

        /// <summary>Everything a reading needs, resolved once.</summary>
        sealed class EngagementTarget
        {
            public Atom Male, Receiver;
            public CapsuleCollider[] Caps;
            public Rigidbody Entrance, Deeper;
            public string Opening, EntranceName;
            public bool CallerChosen;
            public bool CaptureGiven;
            public float CaptureArg;
            // Ladder triggers that EXIST (a CollisionTrigger with a Trigger), entrance first; the rest
            // are listed missing and never read as inactive.
            public string[] LadderNames;
            public CollisionTrigger[] LadderTriggers;
            public string[] LadderMissing;
        }

        /// <summary>One reading's numbers, for the window analysis.</summary>
        struct EngagementSample
        {
            public bool Engaged;
            public float Depth;
            public bool[] Ladder;   // null when a resolved trigger became unreadable
        }

        /// <summary>Resolve the landmarks, or return the error naming what is missing.</summary>
        JSONNode ResolveEngagement(JSONNode args, out EngagementTarget tgt)
        {
            tgt = null;
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            Atom male = sc.GetAtomByUid(args["male"].Value);
            if (male == null) return Err("not_found", "no atom '" + args["male"].Value + "' (male)");
            Atom receiver = sc.GetAtomByUid(args["receiver"].Value);
            if (receiver == null)
                return Err("not_found", "no atom '" + args["receiver"].Value + "' (receiver)");
            // Review finding 5: an OFF atom keeps its last collider/rigidbody positions -- a stale
            // reading that looks valid. Refused, never measured.
            foreach (Atom a in new[] { male, receiver })
                if (!a.on)
                    return Err("precondition_failed", "atom '" + a.uid + "' is off -- its "
                        + "landmarks hold stale positions; turn it on to measure");
            JSONNode nonFinite = NonFiniteArg(args, "engagement", "captureRadius");
            if (nonFinite != null) return nonFinite;

            // A caller-named landmark (spec: VaM has no native anal trigger, so the caller names a body
            // part) REPLACES the native opening; asking for both is ambiguous, so it is refused.
            string landmark = args["landmark"].Value;
            bool callerChosen = !string.IsNullOrEmpty(landmark);
            if (callerChosen && !string.IsNullOrEmpty(args["opening"].Value))
                return Err("bad_request", "pass 'opening' OR 'landmark', not both");
            string opening = callerChosen ? "caller-chosen"
                : (string.IsNullOrEmpty(args["opening"].Value) ? "vagina" : args["opening"].Value);
            string entranceName, deeperName;
            if (callerChosen) { entranceName = landmark; deeperName = null; }
            else if (!OpeningTriggers(opening, out entranceName, out deeperName))
                return Err("bad_request", "opening '" + opening + "' is not one of vagina, mouth "
                    + "(VaM has no native anal trigger: name a body part with 'landmark')");

            // --- shaft (MaleReference.cs Update) ---
            var caps = new CapsuleCollider[4];
            foreach (CapsuleCollider c in male.GetComponentsInChildren<CapsuleCollider>(true))
            {
                if (c == null) continue;
                for (int i = 0; i < ShaftColliders.Length; i++)
                    if (caps[i] == null && c.gameObject.name == ShaftColliders[i]) caps[i] = c;
            }
            for (int i = 0; i < caps.Length; i++)
                if (caps[i] == null)
                    return Err("not_found", "atom '" + male.uid + "' has no " + ShaftColliders[i]
                        + " (not a male Person with genitals, or the atom is off)");

            // --- opening (FemaleTarget.cs UpdateVaginaTarget) ---
            Rigidbody entrance = RigidbodyNamed(receiver, entranceName);
            if (entrance == null && callerChosen)
                return Err("not_found", "atom '" + receiver.uid + "' has no body part '" + landmark
                    + "' (list them with list_body_parts)");
            Rigidbody deeper = callerChosen ? null : RigidbodyNamed(receiver, deeperName);
            if (entrance == null || (!callerChosen && deeper == null))
                return Err("not_found", "atom '" + receiver.uid + "' has no "
                    + (entrance == null ? entranceName : deeperName) + " (VaM's own trigger for '" + opening + "')");

            // --- ladder: each trigger's `trigger.active` (IL: set while any collider passing the
            // trigger's atom filter is inside its volume). Absent, not a CollisionTrigger, or no Trigger
            // = MISSING, never inactive.
            var names = new List<string>();
            var triggers = new List<CollisionTrigger>();
            var missing = new List<string>();
            foreach (string name in LadderFor(opening))
            {
                var ct = receiver.GetStorableByID(name) as CollisionTrigger;
                if (ct == null || ct.trigger == null) { missing.Add(name); continue; }
                names.Add(name);
                triggers.Add(ct);
            }

            tgt = new EngagementTarget();
            tgt.Male = male;
            tgt.Receiver = receiver;
            tgt.Caps = caps;
            tgt.Entrance = entrance;
            tgt.Deeper = deeper;
            tgt.Opening = opening;
            tgt.EntranceName = entranceName;
            tgt.CallerChosen = callerChosen;
            tgt.CaptureGiven = args["captureRadius"] != null && args["captureRadius"].Value != "";
            tgt.CaptureArg = tgt.CaptureGiven ? args["captureRadius"].AsFloat : 0f;
            tgt.LadderNames = names.ToArray();
            tgt.LadderTriggers = triggers.ToArray();
            tgt.LadderMissing = missing.ToArray();
            return null;
        }

        /// <summary>Is everything resolved still there? A Unity object destroyed mid-window compares
        /// equal to null; a reading from it would be a stale or zero position.
        /// LIVE-ONLY: the unit tier cannot model this -- the stub's UnityEngine.Object has no
        /// destroyed-means-null `==`, and its Rigidbody is not an Object at all -- so a mutation of this
        /// guard survives the C# tests. It is covered by reasoning, not by a test.</summary>
        static bool EngagementReadable(EngagementTarget tgt)
        {
            if (tgt.Male == null || tgt.Receiver == null || !tgt.Male.on || !tgt.Receiver.on) return false;
            for (int i = 0; i < tgt.Caps.Length; i++) if (tgt.Caps[i] == null) return false;
            if (tgt.Entrance == null) return false;
            if (!tgt.CallerChosen && tgt.Deeper == null) return false;
            return true;
        }

        /// <summary>One reading, as the single-read reply's content.</summary>
        static JSONClass MeasureEngagement(EngagementTarget tgt, out EngagementSample sample, bool json = true)
        {
            CapsuleCollider[] caps = tgt.Caps;
            Transform g1 = caps[0].transform;
            Vector3 up = g1.up;
            Vector3 basePos = g1.position - up * (caps[0].height / 2f - caps[0].radius);
            Vector3 gen2 = caps[1].transform.position;
            Vector3 gen3a = caps[2].transform.position;
            Vector3 tip = caps[3].transform.position + caps[3].transform.right * caps[3].radius;
            float length = Vector3.Distance(basePos, gen2) + Vector3.Distance(gen2, gen3a) + Vector3.Distance(gen3a, tip);
            float shaftRadius = caps[1].radius;

            Vector3 open = tgt.Entrance.position;
            // One caller-named point has no canal: report none rather than invent one.
            Vector3 canal = tgt.CallerChosen ? Vector3.zero : (tgt.Deeper.position - open).normalized;

            // --- reading (TCodeDevice.cs) ---
            float raw = Vector3.Dot(open - basePos, up);
            float t = Mathf.Clamp(raw, 0f, length);
            Vector3 closest = basePos + up * t;
            float lateral = Vector3.Distance(closest, open);
            float capture = tgt.CaptureGiven ? tgt.CaptureArg : shaftRadius;
            string clamped = raw < 0f ? "before-base" : (raw > length ? "past-tip" : "");
            // A clamped t is not a measured depth: the opening is not alongside the shaft at all.
            bool engaged = clamped.Length == 0 && lateral <= capture;

            bool[] flags = new bool[tgt.LadderTriggers.Length];
            bool ladderReadable = true;
            for (int i = 0; i < tgt.LadderTriggers.Length; i++)
            {
                CollisionTrigger ct = tgt.LadderTriggers[i];
                if (ct == null || ct.trigger == null) { ladderReadable = false; continue; }
                flags[i] = ct.trigger.active;
            }
            sample.Engaged = engaged;
            sample.Depth = length - t;
            sample.Ladder = ladderReadable ? flags : null;
            // The motion driver reads this every physics tick: numbers only, no JSON tree (GC hitches
            // at frame rate would themselves make the motion stepped).
            if (!json) return null;

            var content = new JSONClass();
            var shaft = new JSONClass();
            shaft["base"] = Vec3Node(basePos);
            shaft["up"] = Vec3Node(up);
            shaft["tip"] = Vec3Node(tip);
            shaft["length"].AsFloat = length;
            shaft["radius"].AsFloat = shaftRadius;
            var segments = new JSONArray();
            segments.Add(Vec3Node(basePos));
            segments.Add(Vec3Node(gen2));
            segments.Add(Vec3Node(gen3a));
            segments.Add(Vec3Node(tip));
            shaft["segments"] = segments;
            content["shaft"] = shaft;
            var openNode = new JSONClass();
            openNode["kind"] = tgt.Opening;
            openNode["landmark"] = tgt.EntranceName;
            openNode["position"] = Vec3Node(open);
            if (!tgt.CallerChosen) openNode["canal"] = Vec3Node(canal);
            content["opening"] = openNode;
            // Review finding 4: a clamped t is NOT a measured depth (before-base would read depth = L,
            // "fully inserted"). Absent, never a number; `clamped` says why.
            if (clamped.Length == 0)
            {
                content["alongShaft"].AsFloat = t;
                content["depth"].AsFloat = length - t;
                if (length > 0f) content["depthNorm"].AsFloat = 1f - t / length;
            }
            content["lateral"].AsFloat = lateral;
            if (!tgt.CallerChosen) content["angleDeg"].AsFloat = Vector3.Angle(canal, up);
            content["captureRadius"].AsFloat = capture;
            content["engaged"].AsBool = engaged;
            if (clamped.Length > 0) content["clamped"] = clamped;

            var ladder = new JSONArray();
            for (int i = 0; i < tgt.LadderTriggers.Length; i++)
            {
                CollisionTrigger ct = tgt.LadderTriggers[i];
                if (ct == null || ct.trigger == null) continue;
                var e = new JSONClass();
                e["name"] = tgt.LadderNames[i];
                e["active"].AsBool = flags[i];
                ladder.Add(e);
            }
            content["ladder"] = ladder;
            var missing = new JSONArray();
            foreach (string m in tgt.LadderMissing) missing.Add(m);
            content["ladderMissing"] = missing;
            content["ladderMeans"] = tgt.CallerChosen
                ? "a caller-chosen landmark has no native trigger ladder"
                : "active = some collider (any atom, unless the trigger's atom filter is "
                + "set) is inside that trigger volume: a second signal independent of the geometry, not a depth. "
                + "Needs collisions ON for BOTH atoms (live 2026-11-12): with either off it stays inactive at "
                + "any depth, so an all-inactive ladder then says nothing";
            content["formula"] = "ToySerialController: t = clamp(dot(opening - base, up), 0, L); "
                + "depth = L - t; lateral = |base + up*t - opening|; engaged = lateral <= captureRadius";

            return content;
        }

        JSONNode EngagementOp(JSONNode args, string requestId)
        {
            EngagementTarget tgt;
            JSONNode error = ResolveEngagement(args, out tgt);
            if (error != null) return error;
            if (args["mode"].Value == "window") return EngagementWindowOp(args, tgt, requestId);
            EngagementSample unused;
            return Ok(MeasureEngagement(tgt, out unused));
        }

        /// <summary>D-039: the PUBLISHED route -- `sample` with metric=engagement, `atom` the male and
        /// `atomB` the receiver (sample's own two-atom fields), always a window.</summary>
        JSONNode EngagementMetricOp(JSONNode args, string requestId)
        {
            if (string.IsNullOrEmpty(args["atom"].Value) || string.IsNullOrEmpty(args["atomB"].Value))
                return Err("bad_request", "metric 'engagement' needs 'atom' (the male, the shaft) "
                    + "and 'atomB' (the receiver)");
            var e = new JSONClass();
            e["male"] = args["atom"].Value;
            e["receiver"] = args["atomB"].Value;
            e["mode"] = "window";
            string[] carried =
            {
                "opening", "landmark", "captureRadius", "seconds", "hz", "clock", "debounceSeconds", "reversalMin",
            };
            foreach (string k in carried)
                if (args[k] != null && args[k].Value != "") e[k] = args[k].Value;
            return EngagementOp(e, requestId);
        }

        JSONNode EngagementWindowOp(JSONNode args, EngagementTarget tgt, string requestId)
        {
            float seconds, hz;
            bool capped, simClock;
            JSONNode argError = ParseSamplingArgs(args, "engagement window", out seconds, out capped, out hz,
                                                  out simClock);
            if (argError != null) return argError;
            JSONNode nonFinite = NonFiniteArg(args, "engagement window", "debounceSeconds", "reversalMin");
            if (nonFinite != null) return nonFinite;
            float debounce = args["debounceSeconds"] != null && args["debounceSeconds"].Value != ""
                ? args["debounceSeconds"].AsFloat : DefaultEngagementDebounceSec;
            if (debounce < 0f) debounce = DefaultEngagementDebounceSec;
            float reversalMin = args["reversalMin"] != null && args["reversalMin"].Value != ""
                ? args["reversalMin"].AsFloat : DefaultReversalMinM;
            if (reversalMin <= 0f) reversalMin = DefaultReversalMinM;

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try
            {
                string source = "engagement " + args["male"].Value + " -> " + args["receiver"].Value;
                started = StartCoroutine(EngagementWindowCo(reply, tgt, source, seconds, hz, capped, simClock,
                                                            debounce, reversalMin));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] engagement window coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "the engagement window could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // C#5: try/FINALLY only around the yields. Same timing discipline as SampleCo: the window is
        // counted on the chosen clock, the lane is bounded in REAL time, and a stall never bursts.
        IEnumerator EngagementWindowCo(AsyncReply reply, EngagementTarget tgt, string source, float seconds,
                                       float hz, bool capped, bool simClock, float debounce, float reversalMin)
        {
            try
            {
                var window = new EngagementWindow(debounce, reversalMin, tgt.LadderNames);
                float t0 = Time.realtimeSinceStartup;
                float s0 = Time.time;
                float interval = 1f / hz;
                float nextAt = 0f, lastElapsed = 0f;
                int frames = 0, samples = 0, unreadable = 0, ladderUnread = 0;
                bool realCapReached = false;
                JSONClass last = null;

                while (true)
                {
                    float realElapsed = Time.realtimeSinceStartup - t0;
                    float elapsed = simClock ? Time.time - s0 : realElapsed;
                    if (simClock && realElapsed >= MaxSampleSeconds) { realCapReached = true; break; }
                    if (elapsed >= seconds) break;
                    lastElapsed = elapsed;
                    if (elapsed >= nextAt)
                    {
                        if (EngagementReadable(tgt))
                        {
                            EngagementSample s;
                            last = MeasureEngagement(tgt, out s);
                            window.Add(elapsed, s.Engaged, s.Depth, s.Ladder);
                            samples++;
                            if (s.Ladder == null) ladderUnread++;
                        }
                        else
                        {
                            unreadable++;
                            window.Gap(elapsed);   // review finding 1: not credited to the last state
                        }
                        nextAt += interval;
                        if (nextAt < elapsed) nextAt = elapsed + interval;
                    }
                    frames++;
                    yield return null;
                }

                var content = new JSONClass();
                content["source"] = source;
                content["mode"] = "window";
                float elapsedTotal = Time.realtimeSinceStartup - t0;
                AppendRunRate(content, samples, elapsedTotal, Time.time - s0, frames, hz, simClock,
                              realCapReached);
                if (capped) content["cappedTo"] = FloatNode(MaxSampleSeconds);
                if (unreadable > 0) content["unreadableReads"].AsInt = unreadable;
                // An unread ladder credits no time, exactly like an inactive one -- so say how often.
                if (ladderUnread > 0) content["ladderUnreadableReads"].AsInt = ladderUnread;
                if (samples == 0)
                {
                    // NEVER a zero: a window with no reading is not a window of "not engaged".
                    reply.Send(Err("indeterminate",
                        "the engagement window: no reading in " + seconds.ToString("F2") + " s (the landmarks "
                        + "became unreadable -- an atom removed or turned off?). Not a measurement of zero.",
                        content));
                    yield break;
                }
                float end = simClock ? Math.Min(seconds, lastElapsed + interval) : Math.Min(seconds, elapsedTotal);
                content["window"] = window.Report(end);
                content["last"] = last;
                reply.Send(Ok(content));
            }
            finally
            {
                if (!reply.Sent)
                    reply.Send(Err("internal", "the engagement window ended without a reply"));
            }
        }

        static Rigidbody RigidbodyNamed(Atom atom, string name)
        {
            if (atom.rigidbodies == null) return null;
            foreach (Rigidbody rb in atom.rigidbodies)
                if (rb != null && rb.name == name) return rb;
            return null;
        }
    }
}
