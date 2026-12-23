// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The FRAME-RATE MOTION DRIVER. set_param / set_transform at the MCP's ~8 Hz give STEPPED motion,
// and stepped motion excites contact chatter; agents cannot wear the headset. So the driver runs
// here, on VaM's physics tick (FixedUpdate), OFF the serial lane: `start` returns at once and
// other calls keep working while it runs.
//
// ONE driver at a time: a start is refused while one is running. It moves ONE target -- a
// controller along an axis, or a float param by an offset -- by a MotionProfile value(t), and
// STOPS by itself on: completion, the stop action, a grab or possession of the driven controller
// (the user's hand is the brake), the target going away, a scene load, the hub link dropping
// (nothing moves things when no one is in control), or the starting session's lease being
// released. A run that ENDS (completes, or is stopped on request) eases the target back to its
// start state unless told not to; every other stop leaves it where it is and reports the start
// state, so the caller can put it back. Each tick first reads what the target holds and compares
// it with what the last tick wrote: `maxOverride` is the evidence that something else moved it
// (verify by effect).
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        sealed class MotionDriver
        {
            public MotionProfile Profile;
            public string Kind, Describe;
            public float Seconds;
            public bool Restore;
            public Atom Atom;
            public FreeControllerV3 Ctrl;
            public Vector3 StartPos, Axis;
            public JSONStorableFloat Param;
            public string StorableId, ParamName;
            // The storable of a control that is no param (a hidden morph's), else null.
            public JSONStorable Unregistered;
            public float StartVal;
            // The eased restore: runs on later ticks after a completed/stopped run.
            public bool Restoring, Restored;
            public float RestoreFrom;
            public Vector3 RestoreFromPos;
            public float RestoreFromVal;
            public EngagementTarget Eng;
            public EngagementWindow EngWin;

            // The driver's own clock, advanced by Time.fixedDeltaTime on every physics tick, in a double:
            // `fixedTime - start` in float is quantised to ~2 ms after hours of uptime.
            public double Clock;
            public bool Running;
            public string StopReason;
            public float Elapsed;
            public int Ticks, Clamped;
            public float LastValue, MaxOverride;
            public bool HaveLast;
            public Vector3 LastSetPos;
            public float LastSetVal;
        }

        MotionDriver _motion;

        // A stop must not SNAP the target back -- that is the stepped motion this
        // driver exists to prevent. The restore is eased (half-cosine) over this long.
        const float MotionRestoreSeconds = 0.3f;
        // ... and a profile whose value(0) is further than this from 0 would JUMP on the first tick.
        const float MotionStartJumpLimit = 0.001f;

        /// <summary>Is the hub on the other end? Overridable so the unit tier (no socket) can drop it.</summary>
        internal virtual bool HubConnected() { return _stream != null; }

        void FixedUpdate() { TickMotion(); }

        /// <summary>Test seam: one physics tick, exactly what FixedUpdate runs.</summary>
        public void T_MotionTick() { TickMotion(); }

        JSONNode MotionOp(JSONNode args)
        {
            switch (args["mode"].Value)
            {
                case "start": return MotionStart(args);
                case "status": return Ok(MotionReport());
                case "stop":
                    // The HUB sends reason "lease-released" when the starting session's
                    // lease goes -- another session may own the body now, so that stop never restores.
                    if (_motion != null && _motion.Running)
                        StopMotion(args["reason"].Value == "lease-released" ? "lease-released" : "stopped");
                    else if (_motion != null && _motion.Restoring
                             && args["reason"].Value == "lease-released")
                    {
                        // ... nor may a restore already under way go on writing.
                        _motion.Restoring = false;
                        _motion.StopReason = "lease-released";
                    }
                    return Ok(MotionReport());
                default:
                    return Err("bad_request", "'mode' must be start, status or stop");
            }
        }

        JSONNode MotionStart(JSONNode args)
        {
            if (_motion != null && _motion.Running)
                return Err("precondition_failed", "a driver is already running (" + _motion.Describe
                    + "); stop it first");
            // The start position is read below; mid-restore it would be a point on the way back.
            if (_motion != null && _motion.Restoring)
                return Err("queue_full", "the last run (" + _motion.Describe + ") is still easing its "
                    + "target back to where it started, which takes " + MotionRestoreSeconds
                    + " s while physics runs; retry when that is done");
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string error;
            MotionProfile profile = MotionProfile.Parse(args["profile"], out error);
            if (profile == null) return Err("bad_request", error);

            JSONNode nonFinite = NonFiniteArg(args, "seconds");
            if (nonFinite != null) return nonFinite;
            float seconds = args["seconds"] != null && args["seconds"].Value != ""
                ? args["seconds"].AsFloat : profile.NaturalSeconds;
            if (seconds <= 0f)
                return Err("bad_request", "'seconds' is required for a " + args["profile"]["kind"].Value
                    + " profile (it has no natural end) and must be > 0");
            if (seconds > MotionProfile.MaxSeconds)
                return Err("bad_request", "'seconds' is capped at " + MotionProfile.MaxSeconds
                    + " (under the lease TTL, so the lease outlives the driver)");

            float v0 = profile.Value(0f);
            if (Math.Abs(v0) > MotionStartJumpLimit)
                return Err("bad_request", "the profile starts at " + v0.ToString("G4") + ", not 0 -- the "
                    + "target would jump on the first tick. Start keyframes at v=0, give a sine no center/phase "
                    + "offset, a riding profile center 0.");

            Atom atom = sc.GetAtomByUid(args["atom"].Value);
            if (atom == null) return Err("not_found", "no atom '" + args["atom"].Value + "'");

            var d = new MotionDriver();
            d.Profile = profile;
            d.Kind = args["profile"]["kind"].Value;
            d.Seconds = seconds;
            d.Restore = args["restore"] == null || args["restore"].Value == "" || _Truthy(args["restore"]);
            d.Atom = atom;

            bool wantsCtrl = !string.IsNullOrEmpty(args["controller"].Value);
            bool wantsParam = !string.IsNullOrEmpty(args["storable"].Value) || !string.IsNullOrEmpty(args["param"].Value);
            if (wantsCtrl == wantsParam)
                return Err("bad_request", "give exactly one target -- 'controller' (+ axis) OR "
                    + "'storable' + 'param'");

            if (wantsCtrl)
            {
                FreeControllerV3 fc = ResolveController(atom, args["controller"].Value);
                if (fc == null)
                    return Err("not_found", "atom '" + atom.uid + "' has no controller '" + args["controller"].Value + "'");
                // Only On moves: Off is an IK hint that IGNORES writes (they echo back looking like success),
                // and a link state follows its link and would fight the driver.
                string state = fc.currentPositionState.ToString();
                if (state != "On")
                    return Err("precondition_failed", "controller '" + fc.name + "' has positionState "
                        + state + " -- only On follows a written position");
                if (fc.isGrabbing || fc.possessed)
                    return Err("precondition_failed", "controller '" + fc.name + "' is "
                        + (fc.isGrabbing ? "grabbed" : "possessed") + " -- the user has it");
                JSONNode ax = args["axis"];
                if (ax == null || ax["x"] == null || ax["x"].Value == "")
                    return Err("bad_request", "a controller target needs 'axis' {x, y, z}");
                var axis = new Vector3(ax["x"].AsFloat, ax["y"].AsFloat, ax["z"].AsFloat);
                if (float.IsNaN(axis.x) || float.IsNaN(axis.y) || float.IsNaN(axis.z)
                    || float.IsInfinity(axis.magnitude) || axis.magnitude < 1e-6f)
                    return Err("bad_request", "'axis' must be a finite, non-zero {x, y, z}");
                axis = axis.normalized;
                string space = string.IsNullOrEmpty(args["space"].Value) ? "world" : args["space"].Value;
                if (space != "world" && space != "local")
                    return Err("bad_request", "'space' must be world or local");
                if (space == "local") axis = fc.transform.TransformDirection(axis).normalized;
                d.Ctrl = fc;
                d.StartPos = fc.transform.position;
                d.Axis = axis;
                d.Describe = atom.uid + "/" + fc.name + " along (" + axis.x.ToString("F3") + ", "
                    + axis.y.ToString("F3") + ", " + axis.z.ToString("F3") + ")";
            }
            else
            {
                JSONStorable st = atom.GetStorableByID(args["storable"].Value);
                JSONStorableFloat f = st == null ? null : FloatParam(st, args["param"].Value);
                if (f == null)
                    return Err("not_found", "'" + args["storable"].Value + "/" + args["param"].Value
                        + "' on atom '" + atom.uid + "' is not a float param");
                d.Param = f;
                d.StorableId = args["storable"].Value;
                d.ParamName = args["param"].Value;
                if (st.GetFloatJSONParam(d.ParamName) == null) d.Unregistered = st;
                d.StartVal = f.val;
                d.Describe = atom.uid + "/" + args["storable"].Value + "/" + args["param"].Value;
            }

            JSONNode eng = args["engagement"];
            if (eng != null && eng["male"] != null && eng["male"].Value != "")
            {
                EngagementTarget tgt;
                JSONNode engErr = ResolveEngagement(eng, out tgt);
                if (engErr != null) return engErr;
                d.Eng = tgt;
                d.EngWin = new EngagementWindow(DefaultEngagementDebounceSec, DefaultReversalMinM, tgt.LadderNames);
            }

            d.Clock = 0.0;
            d.Running = true;
            _motion = d;

            var content = new JSONClass();
            content["started"].AsBool = true;
            content["target"] = d.Describe;
            content["profile"] = d.Kind;
            EngagementWindow.PutFinite(content, "seconds", seconds);
            content["restore"].AsBool = d.Restore;
            if (d.Ctrl != null) content["startPosition"] = Vec3Node(d.StartPos);
            else EngagementWindow.PutFinite(content, "startValue", d.StartVal);
            content["engagement"].AsBool = d.EngWin != null;
            content["meansWhat"] = "Running on VaM's physics tick, off the serial lane. Poll mode 'status'; "
                + "it stops by itself at 'seconds', or on a grab/possession of the target, a scene load, the "
                + "target going away, the VaM lease being released, or the hub disconnecting.";
            return Ok(content);
        }

        /// <summary>Why the driver must stop now, or null.</summary>
        string MotionStopCause(MotionDriver d)
        {
            var sc = SuperController.singleton;
            if (sc == null || sc.isLoading) return "scene-load";
            if (!HubConnected()) return "link-lost";
            if (d.Atom == null || d.Atom.destroyed || !d.Atom.on) return "target-gone";
            if (d.Param != null)
            {
                // A reloaded plugin serves a NEW param object; the one held is orphaned.
                JSONStorable st = d.Atom.GetStorableByID(d.StorableId);
                // A hidden morph's control is found by a walk over every morph, too slow for a tick.
                // Hidden morphs are built in, so the control lives as long as its storable.
                bool same = d.Unregistered != null ? st == d.Unregistered
                    : st != null && st.GetFloatJSONParam(d.ParamName) == d.Param;
                if (!same) return "target-gone";
            }
            if (d.Ctrl != null)
            {
                if (d.Ctrl.isGrabbing) return "grabbed";
                if (d.Ctrl.possessed) return "possessed";
            }
            return null;
        }

        void TickMotion()
        {
            MotionDriver d = _motion;
            if (d == null || (!d.Running && !d.Restoring)) return;
            try
            {
                if (d.Running) DriveTick(d);
                else RestoreTick(d);
            }
            catch (Exception e)
            {
                // An exception every FixedUpdate would flood VaM's log at 72/s. Stop
                // once, say why, and touch nothing more.
                Logger.LogError("[vam-mcp] motion stopped on an exception: " + e.Message);
                d.Running = false;
                d.Restoring = false;
                d.Restored = false;
                if (d.StopReason == null || d.StopReason == "completed" || d.StopReason == "stopped")
                    d.StopReason = "error: " + e.Message;
            }
        }

        void DriveTick(MotionDriver d)
        {
            string cause = MotionStopCause(d);
            if (cause != null) { StopMotion(cause); return; }

            d.Clock += Time.fixedDeltaTime;
            float t = (float)d.Clock;
            d.Elapsed = t;
            // Verify the last write held BEFORE writing the next: what else moved it?
            if (d.HaveLast)
            {
                float o = d.Ctrl != null
                    ? Vector3.Distance(d.Ctrl.transform.position, d.LastSetPos)
                    : Math.Abs(d.Param.val - d.LastSetVal);
                if (o > d.MaxOverride) d.MaxOverride = o;
            }
            if (t >= d.Seconds)
            {
                // Land EXACTLY on value(seconds), not one tick short.
                ApplyMotionValue(d, d.Profile.Value(d.Seconds));
                StopMotion("completed");
                return;
            }

            ApplyMotionValue(d, d.Profile.Value(t));
            d.Ticks++;

            if (d.EngWin != null)
            {
                if (EngagementReadable(d.Eng))
                {
                    EngagementSample s;
                    MeasureEngagement(d.Eng, out s, false);
                    d.EngWin.Add(t, s.Engaged, s.Depth, s.Ladder);
                }
                else
                {
                    d.EngWin.Gap(t);
                }
            }
        }

        void ApplyMotionValue(MotionDriver d, float v)
        {
            if (d.Ctrl != null)
            {
                Vector3 pos = d.StartPos + d.Axis * v;
                d.Ctrl.transform.position = pos;
                d.LastSetPos = pos;
            }
            else
            {
                float want = d.StartVal + v;
                d.Param.val = want;                 // VaM's own setter clamps a constrained param
                d.LastSetVal = d.Param.val;         // read back, not echoed
                if (Math.Abs(d.LastSetVal - want) > 1e-6f) d.Clamped++;
            }
            d.HaveLast = true;
            d.LastValue = v;
        }

        /// <summary>Ease the target back to its start state; any stop cause abandons it (the user's
        /// hand, a load, a lost link or target always win over the restore).</summary>
        void RestoreTick(MotionDriver d)
        {
            if (MotionStopCause(d) != null) { d.Restoring = false; d.Restored = false; return; }
            d.Clock += Time.fixedDeltaTime;
            float u = ((float)d.Clock - d.RestoreFrom) / MotionRestoreSeconds;
            bool done = u >= 1f;
            float ease = done ? 1f : (1f - (float)Math.Cos(Math.PI * u)) / 2f;
            if (d.Ctrl != null)
                d.Ctrl.transform.position = done ? d.StartPos : d.RestoreFromPos + (d.StartPos - d.RestoreFromPos) * ease;
            else
                d.Param.val = done ? d.StartVal : d.RestoreFromVal + (d.StartVal - d.RestoreFromVal) * ease;
            if (done) { d.Restoring = false; d.Restored = true; }
        }

        void StopMotion(string reason)
        {
            MotionDriver d = _motion;
            if (d == null || !d.Running) return;
            d.Running = false;
            d.StopReason = reason;
            d.Elapsed = Math.Min((float)d.Clock, d.Seconds);
            // Only a run that ENDED (completed, or stopped on request) restores.
            // A yield never does -- not out of the user's hand, not into a loading scene, not with no one
            // in control -- and the start state is reported so the agent can put it back itself.
            if (!d.Restore || (reason != "completed" && reason != "stopped")) return;
            d.Restoring = true;
            d.RestoreFrom = (float)d.Clock;
            if (d.Ctrl != null) d.RestoreFromPos = d.Ctrl.transform.position;
            else d.RestoreFromVal = d.Param.val;
        }

        JSONClass MotionReport()
        {
            var c = new JSONClass();
            MotionDriver d = _motion;
            if (d == null)
            {
                c["running"].AsBool = false;
                c["noDriver"].AsBool = true;
                return c;
            }
            c["running"].AsBool = d.Running;
            if (!d.Running) c["stopReason"] = d.StopReason;
            float elapsed = d.Running ? (float)d.Clock : d.Elapsed;
            c["target"] = d.Describe;
            c["profile"] = d.Kind;
            EngagementWindow.PutFinite(c, "seconds", d.Seconds);
            EngagementWindow.PutFinite(c, "elapsed", elapsed);
            c["ticks"].AsInt = d.Ticks;
            if (elapsed > 0f) EngagementWindow.PutFinite(c, "rateHz", d.Ticks / elapsed);
            if (d.Ticks > 0) EngagementWindow.PutFinite(c, "lastValue", d.LastValue);
            EngagementWindow.PutFinite(c, "maxOverride", d.MaxOverride);
            if (d.Param != null) c["clamped"].AsInt = d.Clamped;
            c["restore"].AsBool = d.Restore;
            if (!d.Running)
            {
                c["restored"].AsBool = d.Restored;
                if (d.Restoring) c["restoring"].AsBool = true;
            }
            if (d.Ctrl != null) c["startPosition"] = Vec3Node(d.StartPos);
            else EngagementWindow.PutFinite(c, "startValue", d.StartVal);
            if (d.EngWin != null) c["engagement"] = d.EngWin.Report(Math.Min(elapsed, d.Seconds));
            return c;
        }
    }
}
