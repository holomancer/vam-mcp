// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-14 (b), MCP-GAPS G-010: the motion driver's PROFILES -- value(t) for keyframes, a sine, or a seeded
// "riding" pattern. Pure math, no Unity, unit-tested. Spec: docs/superpowers/specs/2026-11-12-motion-driver-
// design.md. The driver (MotionOps.cs) turns value(t) into a displacement or a param offset each physics tick.
//
// Riding is the reason this exists: stepped motion excites contact chatter, so every riding stroke is EASED
// (half-cosine) -- the velocity is zero at each reversal and peaks at pi/2 times the stroke's average speed.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using System.Globalization;
using SimpleJSON;

namespace VamMcp
{
    public abstract class MotionProfile
    {
        /// <summary>The longest run any profile is generated for (the driver's cap is 120 s).</summary>
        public const float MaxSeconds = 120f;
        // A riding profile whose strokes are tiny for their speed would need millions of segments.
        const int MaxSegments = 200000;

        public abstract float Value(float t);

        /// <summary>The profile's own end (keyframes: the last t); negative when it has none.</summary>
        public virtual float NaturalSeconds { get { return -1f; } }

        public static MotionProfile Parse(JSONNode p, out string error)
        {
            error = null;
            if (p == null || p["kind"] == null || p["kind"].Value == "")
            {
                error = "profile: 'kind' is required (keyframes, sine or riding)";
                return null;
            }
            switch (p["kind"].Value)
            {
                case "keyframes": return Keyframes.Parse(p, out error);
                case "sine": return Sine.Parse(p, out error);
                case "riding": return Riding.Parse(p, out error);
                default:
                    error = "profile: unknown kind '" + p["kind"].Value + "' (keyframes, sine or riding)";
                    return null;
            }
        }

        /// <summary>A required finite number, or an error naming it.</summary>
        static bool Num(JSONNode p, string key, out float v, ref string error)
        {
            v = 0f;
            if (p[key] == null || p[key].Value == "")
            {
                error = error ?? "profile: '" + key + "' is required";
                return false;
            }
            v = p[key].AsFloat;
            if (float.IsNaN(v) || float.IsInfinity(v))
            {
                error = error ?? "profile: '" + key + "' must be a finite number";
                return false;
            }
            return true;
        }

        static bool OptNum(JSONNode p, string key, float dflt, out float v, ref string error)
        {
            if (p[key] == null || p[key].Value == "") { v = dflt; return true; }
            return Num(p, key, out v, ref error);
        }

        sealed class Keyframes : MotionProfile
        {
            readonly float[] _t, _v;

            Keyframes(float[] t, float[] v) { _t = t; _v = v; }

            public static MotionProfile Parse(JSONNode p, out string error)
            {
                error = null;
                JSONNode pts = p["points"];
                if (pts == null || pts.Count < 2)
                {
                    error = "profile: keyframes need at least two points [{t, v}]";
                    return null;
                }
                var t = new float[pts.Count];
                var v = new float[pts.Count];
                for (int i = 0; i < pts.Count; i++)
                {
                    if (!Num(pts[i], "t", out t[i], ref error) || !Num(pts[i], "v", out v[i], ref error))
                    {
                        error = "points[" + i + "]: " + error;
                        return null;
                    }
                    if (i > 0 && t[i] <= t[i - 1])
                    {
                        error = "profile: keyframe times must ascend (points[" + i + "].t <= the one before)";
                        return null;
                    }
                }
                if (t[0] != 0f)
                {
                    error = "profile: the first keyframe must be at t = 0";
                    return null;
                }
                return new Keyframes(t, v);
            }

            public override float NaturalSeconds { get { return _t[_t.Length - 1]; } }

            public override float Value(float t)
            {
                if (t <= _t[0]) return _v[0];
                for (int i = 1; i < _t.Length; i++)
                    if (t <= _t[i])
                    {
                        float u = (t - _t[i - 1]) / (_t[i] - _t[i - 1]);
                        return _v[i - 1] + (_v[i] - _v[i - 1]) * u;
                    }
                return _v[_v.Length - 1];
            }
        }

        sealed class Sine : MotionProfile
        {
            float _amp, _hz, _phase, _center;

            public static MotionProfile Parse(JSONNode p, out string error)
            {
                error = null;
                var s = new Sine();
                if (!Num(p, "amplitude", out s._amp, ref error) || !Num(p, "hz", out s._hz, ref error)
                    || !OptNum(p, "phase", 0f, out s._phase, ref error)
                    || !OptNum(p, "center", 0f, out s._center, ref error))
                    return null;
                if (s._hz <= 0f)
                {
                    error = "profile: 'hz' must be > 0";
                    return null;
                }
                return s;
            }

            public override float Value(float t)
            {
                return _center + _amp * (float)Math.Sin(2.0 * Math.PI * _hz * t + _phase);
            }
        }

        sealed class Riding : MotionProfile
        {
            // Segment k runs from _t0[k] to _t0[k+1], from _v0[k] to _v1[k] (a pause has _v0 == _v1).
            readonly List<float> _t0 = new List<float>();
            readonly List<float> _v0 = new List<float>();
            readonly List<float> _v1 = new List<float>();

            public static MotionProfile Parse(JSONNode p, out string error)
            {
                error = null;
                // The seed is parsed EXACTLY as a non-negative int (deferred minor, review of P1-14 b): through
                // a float, 7.9 == 7, -7 == 7 (Random takes Abs), seeds past 2^24 collided and past 2^31
                // overflowed.
                int seed;
                string seedText = p["seed"] == null ? "" : p["seed"].Value.Trim();
                if (!int.TryParse(seedText, NumberStyles.None, CultureInfo.InvariantCulture, out seed))
                {
                    error = "profile: 'seed' must be an integer 0.." + int.MaxValue + " (got '" + seedText + "')";
                    return null;
                }
                float minStroke, maxStroke, minSpeed, maxSpeed, pauseChance, maxPause, center;
                if (!Num(p, "minStroke", out minStroke, ref error) || !Num(p, "maxStroke", out maxStroke, ref error)
                    || !Num(p, "minSpeed", out minSpeed, ref error) || !Num(p, "maxSpeed", out maxSpeed, ref error)
                    || !OptNum(p, "pauseChance", 0f, out pauseChance, ref error)
                    || !OptNum(p, "maxPause", 0f, out maxPause, ref error)
                    || !OptNum(p, "center", 0f, out center, ref error))
                    return null;
                if (minStroke <= 0f) { error = "profile: 'minStroke' must be > 0"; return null; }
                if (maxStroke < minStroke) { error = "profile: 'maxStroke' must be >= minStroke"; return null; }
                if (minSpeed <= 0f) { error = "profile: 'minSpeed' must be > 0"; return null; }
                if (maxSpeed < minSpeed) { error = "profile: 'maxSpeed' must be >= minSpeed"; return null; }
                if (pauseChance < 0f || pauseChance > 1f) { error = "profile: 'pauseChance' must be 0..1"; return null; }
                if (maxPause < 0f) { error = "profile: 'maxPause' must be >= 0"; return null; }

                var r = new Riding();
                var rng = new Random(seed);
                float t = 0f, v = center, sign = 1f;
                // One segment past the cap, so Value() never runs off the end inside a run.
                while (t <= MaxSeconds)
                {
                    if (r._t0.Count > MaxSegments)
                    {
                        error = "profile: strokes are too short for their speed (more than " + MaxSegments
                            + " in " + MaxSeconds + " s)";
                        return null;
                    }
                    float stroke = minStroke + (float)rng.NextDouble() * (maxStroke - minStroke);
                    float speed = minSpeed + (float)rng.NextDouble() * (maxSpeed - minSpeed);
                    float target = center + sign * stroke / 2f;
                    float dur = Math.Abs(target - v) / speed;
                    if (dur <= 0f) dur = 1e-3f;
                    r.Add(t, v, target);
                    t += dur;
                    v = target;
                    sign = -sign;
                    if (pauseChance > 0f && rng.NextDouble() < pauseChance)
                    {
                        float hold = (float)rng.NextDouble() * maxPause;
                        if (hold > 0f)
                        {
                            r.Add(t, v, v);
                            t += hold;
                        }
                    }
                }
                r._t0.Add(t);   // the end of the last segment
                return r;
            }

            void Add(float t0, float v0, float v1)
            {
                _t0.Add(t0);
                _v0.Add(v0);
                _v1.Add(v1);
            }

            public override float Value(float t)
            {
                if (t <= 0f) return _v0[0];
                // Binary search: the last segment starting at or before t.
                int lo = 0, hi = _v0.Count - 1;
                while (lo < hi)
                {
                    int mid = (lo + hi + 1) / 2;
                    if (_t0[mid] <= t) lo = mid; else hi = mid - 1;
                }
                float a = _t0[lo], b = _t0[lo + 1];
                if (t >= b) return _v1[lo];
                float u = (t - a) / (b - a);
                float ease = (1f - (float)Math.Cos(Math.PI * u)) / 2f;
                return _v0[lo] + (_v1[lo] - _v0[lo]) * ease;
            }
        }
    }
}
