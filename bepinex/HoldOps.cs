// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// watch_hold -- did a write HOLD all the way to the RENDERED frame?
//
// THE FAILURE: a write that is correct mid-frame and overwritten LATER IN THE SAME FRAME (an
// Animator resetting bone lengths, say), so a check taken in Update only ever sees the value it
// had just written. VaM has the same shape: animation, IK and LateUpdate all run AFTER a
// coroutine's normal resume point, which is exactly where `sample` reads. A positionState=Off
// controller echoing its old value and a pose preset re-applying are the same class.
//
// So this reads at END OF FRAME (`WaitForEndOfFrame`) -- after everything that could overwrite the
// value has run -- for N consecutive frames, and counts the frames where the value is off. A count,
// not an average: one bad frame is a visible defect, and averaging it away would hide it.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        const int DefaultHoldFrames = 30;
        // ~10 s at 60 fps: comfortably under the SLOW tier, and it holds the serial lane.
        const int MaxHoldFrames = 600;

        /// <summary>What a hold check watches: a float param, or a controller's world position.</summary>
        sealed class HoldTarget
        {
            public JSONStorableFloat Param;
            public FreeControllerV3 Controller;
            public float ExpectedScalar;
            public Vector3 ExpectedPosition;
            public string Describe;

            /// <summary>Distance from expected, plus the value as JSON; false when unreadable.</summary>
            public bool TryDrift(out float drift, out JSONNode value)
            {
                if (Param != null)
                {
                    float v = Param.val;
                    value = FloatNode(v);
                    drift = Math.Abs(v - ExpectedScalar);
                    return !float.IsNaN(v) && !float.IsInfinity(v);
                }
                Vector3 p = Controller.transform.position;
                var arr = new JSONArray();
                arr.Add(FloatNode(p.x));
                arr.Add(FloatNode(p.y));
                arr.Add(FloatNode(p.z));
                value = arr;
                float dx = p.x - ExpectedPosition.x, dy = p.y - ExpectedPosition.y,
                      dz = p.z - ExpectedPosition.z;
                drift = (float)Math.Sqrt(dx * dx + dy * dy + dz * dz);
                return !float.IsNaN(drift) && !float.IsInfinity(drift);
            }
        }

        JSONNode HoldOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            JSONNode nonFinite = NonFiniteArg(args, "watch", "tolerance");
            if (nonFinite != null) return nonFinite;
            float tolerance = args["tolerance"] != null && args["tolerance"].Value != ""
                ? args["tolerance"].AsFloat : 0f;
            if (tolerance <= 0f)
                return Err("bad_request",
                    "'tolerance' is required and must be > 0 -- 'held' means within it.");
            if (args["expected"] == null || (args["expected"].Value == "" && args["expected"].Count == 0))
                return Err("bad_request",
                    "'expected' is required -- the value you wrote, to check it stays.");

            string uid = args["atom"].Value;
            Atom atom = string.IsNullOrEmpty(uid) ? null : sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);

            var target = new HoldTarget();
            string controllerName = args["controller"].Value;
            if (!string.IsNullOrEmpty(controllerName))
            {
                FreeControllerV3 found = null;
                if (atom.freeControllers != null)
                    for (int i = 0; i < atom.freeControllers.Length; i++)
                    {
                        var fc = atom.freeControllers[i];
                        if (fc != null && fc.name == controllerName) { found = fc; break; }
                    }
                if (found == null)
                    return Err("not_found",
                        "atom '" + uid + "' has no controller '" + controllerName + "'");
                JSONNode e = args["expected"];
                if (e.Count != 3)
                    return Err("bad_request",
                        "a controller's 'expected' is its world position {x,y,z} "
                        + "(the hub sends it on the wire as a 3-number list).");
                target.Controller = found;
                target.ExpectedPosition = new Vector3(e[0].AsFloat, e[1].AsFloat, e[2].AsFloat);
                target.Describe = uid + "/" + controllerName + " position";
            }
            else
            {
                JSONNode error;
                ScalarSource source = ResolveSource(args, out error);
                if (source == null) return error;
                if (source.Param == null)
                    return Err("bad_request",
                        "it watches a float param or a controller, not a body-part distance.");
                target.Param = source.Param;
                target.ExpectedScalar = args["expected"].AsFloat;
                target.Describe = source.Describe;
            }

            int frames = args["frames"] != null && args["frames"].Value != ""
                ? args["frames"].AsInt : DefaultHoldFrames;
            if (frames <= 0) frames = DefaultHoldFrames;
            if (frames > MaxHoldFrames) frames = MaxHoldFrames;

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try { started = StartCoroutine(HoldCo(reply, target, frames, tolerance)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] watch (mode hold) coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        IEnumerator HoldCo(AsyncReply reply, HoldTarget target, int frames, float tolerance)
        {
            try
            {
                int observed = 0, bad = 0, unreadable = 0, firstBad = -1;
                float worst = 0f;
                JSONNode last = null;
                for (int i = 0; i < frames; i++)
                {
                    // THE line this op exists for: read after animation, IK and LateUpdate.
                    yield return new WaitForEndOfFrame();
                    float drift;
                    JSONNode value;
                    if (!target.TryDrift(out drift, out value)) { unreadable++; continue; }
                    last = value;
                    if (drift > worst) worst = drift;
                    if (drift > tolerance)
                    {
                        if (firstBad < 0) firstBad = i;   // counting the unreadable ones too
                        bad++;
                    }
                    observed++;
                }

                var content = new JSONClass();
                content["source"] = target.Describe;
                content["frames"].AsInt = observed;
                if (unreadable > 0) content["unreadableReads"].AsInt = unreadable;
                if (observed == 0)
                {
                    reply.Send(Err("indeterminate",
                        "no frame produced a readable value, so nothing is known about "
                        + "whether the write held.", content));
                    yield break;
                }
                content["badFrames"].AsInt = bad;
                content["firstBadFrame"].AsInt = firstBad;
                content["worstDrift"] = FloatNode(worst);
                content["tolerance"] = FloatNode(tolerance);
                content["lastValue"] = last;
                content["held"].AsBool = bad == 0;
                content["meansWhat"] = bad == 0
                    ? "HELD: within tolerance at the end of all " + observed + " frames."
                    : "DID NOT HOLD on " + bad + " of " + observed + " readable frames (first: frame "
                      + firstBad + " of the run, from 0; worst drift " + worst.ToString("F4") + "). Something "
                      + "overwrites it after the write -- animation, IK, a physics spring, a "
                      + "plugin, or a controller whose position state ignores writes.";
                reply.Send(Ok(content));
            }
            finally
            {
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }
    }
}
