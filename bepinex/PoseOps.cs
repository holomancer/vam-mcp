// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// A WHOLE POSE in one read (pose_snapshot), and a whole pose written in one call (pose_apply).
//
// THE NEED: a pose snapshot would otherwise take ~30 reads -- transform per controller (not
// batchable: its wire op is shared with the async write), plus states, plus springs -- and it is the
// "before" of every pose diff and the input to a pose compiler.
//
// TARGET AND BODY ARE DIFFERENT THINGS, and both are reported. A controller's transform is where it
// is TOLD to be; `followWhenOffRB` is the body part it drives, which a spring pulls toward the target
// but need not reach (a 15 deg chest lean can come out -0.8 deg, because the chest's rotation spring
// loses to stiffer neighbours), and a frozen body does not move at all. `targetToBodyM` states the
// gap so nobody reads the target as the pose.
//
// pose_snapshot is READ ONLY: nothing in it assigns to VaM. pose_apply (below) writes.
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
        JSONNode PoseSnapshotOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string atomUid = args["atom"].Value;
            if (string.IsNullOrEmpty(atomUid)) return Err("bad_request", "requires an 'atom'");
            var atom = sc.GetAtomByUid(atomUid);
            if (atom == null) return Err("item_missing", "no atom '" + atomUid + "'");

            var list = new JSONArray();
            var all = atom.freeControllers;
            int count = 0;
            if (all != null)
            {
                for (int i = 0; i < all.Length; i++)
                {
                    var fc = all[i];
                    if (fc == null) continue;
                    list.Add(ControllerSnapshot(fc));
                    count++;
                }
            }

            var content = new JSONClass();
            content["atom"] = atom.uid;
            content["physicsFrozen"].AsBool = atom.isPhysicsFrozen;
            content["count"].AsInt = count;
            content["controllers"] = list;
            return Ok(content);
        }

        // ---- apply a whole pose -------------------------------------------------------------------

        // VaM's own enum names (FreeControllerV3.PositionState / RotationState in Assembly-CSharp).
        // Validated HERE because VaM's string setters only LogError on a bad name (IL): passing one
        // through would report a state change that never happened.
        static readonly string[] PositionStateNames =
            { "On", "Off", "Following", "Hold", "Lock", "ParentLink", "PhysicsLink", "Comply" };
        static readonly string[] RotationStateNames =
            { "On", "Off", "Following", "Hold", "Lock", "LookAt", "ParentLink", "PhysicsLink", "Comply" };
        const int MaxPoseControllers = 64;
        const int MaxPoseParams = 128;
        // A 15 deg chest lean settles at about 3.01 simulated s -- a 3 s default only just held it,
        // since the 1 s quiet window comes AFTER the motion. Within the 20 s real budget.
        const float DefaultPoseSettleSeconds = 5f;
        // Settled = a whole QUIET WINDOW of simulated time in which no body MOVED more than
        // SettlePathM or TURNED more than SettlePathDeg from where the window began (displacement --
        // a reported velocity can be nonzero on a body that never moves; see SettleCo). A
        // speed-based criterion (linear speed under 0.1 m/s for 3 frames) reports "settled" while
        // the chest is still leaning (10.18 -> 10.79 deg): a lean pivots near its own body, so its
        // LINEAR speed is tiny, and 3 frames is ~55 ms.
        const float SettleWindowSimSec = 1f;
        const float SettlePathM = 0.002f;
        const float SettlePathDeg = 0.25f;
        const int SettleLeadFrames = 3;
        // ONE real-time budget for the WHOLE op (two 20 s settles could outlive the hub's 30 s
        // SLOW deadline, and a timed-out call would keep running while a retry captured its
        // collision-off as "prior" state). Kept under the deadline with margin.
        const float PoseOpRealBudgetSec = 20f;
        // After collision returns, a short re-judge: interpenetration shoves bodies apart. Longer
        // than one quiet window, or it could never report settled.
        const float PostCollisionSettleSec = 1.5f;
        const float GroundToleranceM = 0.005f;
        const float RotationHeldToleranceDeg = 2f;

        // One pose at a time on this VaM (see PoseOpRealBudgetSec). Reset in the coroutine's finally.
        bool _poseApplyRunning;

        sealed class SettleResult
        {
            public bool Measurable, Settled, RealCapReached, SimStalled;
            public float SimSeconds, RealSeconds, MaxSpeed, MaxAngularDegPerSec;
            // The worst single body's displacement / turn since the current quiet window began.
            public float WindowPathM, WindowPathDeg;
            // The WORST body when a quiet window last broke, with what it measured then (null/0 when
            // no window ever broke). NonFinite: its position or axes read NaN/Infinity.
            public string MovingBody;
            public float MovingM, MovingDeg, MovingAtSim;
            public bool NonFinite;
        }

        // The foot ANATOMY bodies a VaM Person reports in atom.rigidbodies. An exact list, not a
        // name rule: a "contains foot/toe" rule also matches the controller HANDLE bodies
        // (rFootControl, rFootLink, rToeControl...), whose larger colliders reach 0.1 m below the
        // real soles -- the Person would be lifted ~0.2 m and the after-check would re-measure the
        // same handles. An unlisted rig fails CLOSED: "unavailable", no lift.
        static readonly string[] SoleBodyNames =
        {
            "lFoot", "rFoot", "lToe", "rToe", "lBigToe", "rBigToe",
            "lSmallToe1", "lSmallToe2", "lSmallToe3", "lSmallToe4",
            "rSmallToe1", "rSmallToe2", "rSmallToe3", "rSmallToe4",
        };

        /// <summary>
        /// The lowest SOLE surface: min collider bounds over the foot anatomy bodies (SoleBodyNames).
        /// The bodies used are reported, so a wrong match is visible. Trigger and disabled colliders
        /// are not surfaces. +Infinity when there is none.
        /// </summary>
        static float LowestSole(Atom atom, JSONArray used)
        {
            float lowest = float.PositiveInfinity;
            var rbs = atom.rigidbodies;
            if (rbs == null) return lowest;
            for (int i = 0; i < rbs.Length; i++)
            {
                var rb = rbs[i];
                if (rb == null || rb.transform == null || rb.name == null) continue;
                if (Array.IndexOf(SoleBodyNames, rb.name) < 0) continue;
                var cols = rb.transform.GetComponentsInChildren<Collider>();
                bool any = false;
                for (int j = 0; j < cols.Length; j++)
                {
                    if (cols[j].isTrigger || !cols[j].enabled) continue;
                    float y = cols[j].bounds.min.y;
                    if (y < lowest) lowest = y;
                    any = true;
                }
                if (any && used != null) used.Add(new JSONData(rb.name));
            }
            return lowest;
        }

        static float Magnitude(Vector3 v)
        {
            return (float)Math.Sqrt(v.x * v.x + v.y * v.y + v.z * v.z);
        }

        /// <summary>
        /// Wait until the BODY stops: a whole quiet window (SettleWindowSimSec) of SIMULATED time in
        /// which no non-kinematic body MOVED more than SettlePathM from where it was at the window's
        /// start, or TURNED any of its three axes more than SettlePathDeg -- displacement, not reported
        /// velocity. A finger body (rIndex2) can report a constant 2.72 deg/s it never acts on
        /// (shots 10 s apart are identical), so a velocity-based judge would say "still moving"
        /// forever. Velocities are still reported, as information only. Simulated time because
        /// physics runs ~40% speed unfocused; bounded by the op's ONE real-time deadline.
        /// Kinematic bodies are moved by script, not physics, so they say nothing about settling. A
        /// simulation that is not advancing is never "settled".
        /// </summary>
        IEnumerator SettleCo(Atom atom, float settleSeconds, float realDeadline, SettleResult result)
        {
            for (int i = 0; i < SettleLeadFrames; i++) yield return null;
            float s0 = Time.time, r0 = Time.realtimeSinceStartup;
            float windowStart = s0;
            Vector3[] pos0 = null, rgt0 = null, up0 = null, fwd0 = null;
            Rigidbody[] watched = null;
            while (true)
            {
                float now = Time.time;
                var rbs = atom.rigidbodies;
                int n = rbs != null ? rbs.Length : 0;
                bool rebuilt = watched == null || watched.Length != n;
                for (int i = 0; !rebuilt && i < n; i++) rebuilt = rbs[i] != watched[i];
                if (rebuilt)
                {
                    // New or REPLACED bodies (VaM rebuilt them): every body gets a whole new window,
                    // never the remainder of one it was not watched for.
                    watched = new Rigidbody[n];
                    pos0 = new Vector3[n];
                    rgt0 = new Vector3[n];
                    up0 = new Vector3[n];
                    fwd0 = new Vector3[n];
                    for (int i = 0; i < n; i++) Anchor(rbs, i, watched, pos0, rgt0, up0, fwd0);
                    windowStart = now;
                }
                bool any = false;
                float maxV = 0f, maxW = 0f, worstM = 0f, worstDeg = 0f;
                int breaker = -1;
                float breakScore = 1f, breakM = 0f, breakDeg = 0f;
                bool breakNonFinite = false;
                for (int i = 0; i < n; i++)
                {
                    var rb = rbs[i];
                    if (rb == null || rb.isKinematic) continue;
                    any = true;
                    float v = Magnitude(rb.velocity);
                    float w = Magnitude(rb.angularVelocity) * Mathf.Rad2Deg;
                    if (v > maxV) maxV = v;
                    if (w > maxW) maxW = w;
                    float m = Vector3.Distance(rb.position, pos0[i]);
                    float deg = 0f;
                    var t = rb.transform;
                    // The largest angle any of the three axes moved: >= sqrt(2/3) (~0.82) of the true
                    // rotation for every axis of rotation (two axes alone can see only ~0.71).
                    if (t != null)
                        deg = Math.Max(Vector3.Angle(rgt0[i], t.right),
                              Math.Max(Vector3.Angle(up0[i], t.up), Vector3.Angle(fwd0[i], t.forward)));
                    // NaN compares false against every limit; an exploded body must never read quiet.
                    bool nonFinite = !IsFinite(m) || !IsFinite(deg);
                    float score = nonFinite ? float.PositiveInfinity
                        : Math.Max(m / SettlePathM, deg / SettlePathDeg);
                    if (!nonFinite)
                    {
                        if (m > worstM) worstM = m;
                        if (deg > worstDeg) worstDeg = deg;
                    }
                    if (score > breakScore)
                    {
                        breakScore = score;
                        breaker = i;
                        breakM = m;
                        breakDeg = deg;
                        breakNonFinite = nonFinite;
                    }
                }
                result.Measurable = any;
                result.MaxSpeed = maxV;
                result.MaxAngularDegPerSec = maxW;
                result.WindowPathM = worstM;
                result.WindowPathDeg = worstDeg;
                result.SimSeconds = now - s0;
                result.RealSeconds = Time.realtimeSinceStartup - r0;
                result.SimStalled = result.SimSeconds <= 0f;
                if (!any) yield break;
                if (breaker >= 0)
                {
                    // Moved too far for this window: the quiet window starts again from here.
                    result.MovingBody = rbs[breaker].name;
                    result.MovingM = breakM;
                    result.MovingDeg = breakDeg;
                    result.MovingAtSim = result.SimSeconds;
                    result.NonFinite = breakNonFinite;
                    for (int i = 0; i < n; i++) Anchor(rbs, i, watched, pos0, rgt0, up0, fwd0);
                    windowStart = now;
                }
                else if (!result.SimStalled && now - windowStart >= SettleWindowSimSec)
                {
                    result.Settled = true;
                    yield break;
                }
                if (result.SimSeconds >= settleSeconds) yield break;
                if (Time.realtimeSinceStartup >= realDeadline) { result.RealCapReached = true; yield break; }
                yield return null;
            }
        }

        static bool IsFinite(float f)
        {
            return !float.IsNaN(f) && !float.IsInfinity(f);
        }

        /// <summary>Record where body `i` is now: the start of its quiet window.</summary>
        static void Anchor(Rigidbody[] rbs, int i, Rigidbody[] watched, Vector3[] pos0,
                           Vector3[] rgt0, Vector3[] up0, Vector3[] fwd0)
        {
            var rb = rbs[i];
            watched[i] = rb;
            if (rb == null) return;
            pos0[i] = rb.position;
            var t = rb.transform;
            if (t != null) { rgt0[i] = t.right; up0[i] = t.up; fwd0[i] = t.forward; }
        }

        sealed class PoseTarget
        {
            public FreeControllerV3 Fc;
            public bool HasPos, HasRot, AtomFrame;
            public Vector3 Pos, Rot;
            public string PState, RState;
            // What the target WAS (computed at placement) -- never a read-back of the write.
            public Vector3 WantPos;
            public Quaternion WantRot;
            // Measured right after placement (CheckPoseTarget), written into the row at the end.
            public float DriftM, RotErrDeg;
        }

        sealed class PoseRequest
        {
            public Atom Atom;
            public readonly List<PoseTarget> Targets = new List<PoseTarget>();
            public readonly List<JSONClass> Params = new List<JSONClass>();
            public bool Freeze = true, CollisionOff = true, Ground;
            public float GroundY, SettleSeconds = DefaultPoseSettleSeconds;
        }

        static bool KnownState(string name, string[] names)
        {
            for (int i = 0; i < names.Length; i++) if (names[i] == name) return true;
            return false;
        }

        static bool ParamExists(JSONStorable st, string param)
        {
            return st.GetFloatJSONParam(param) != null || st.GetBoolJSONParam(param) != null
                || st.GetStringJSONParam(param) != null || st.GetStringChooserJSONParam(param) != null;
        }

        /// <summary>
        /// Every name, vector, state and limit is checked before ANYTHING is touched: one bad name
        /// refuses the whole pose. A param's VALUE is judged only when it is written, and a refused
        /// one is reported in its own row. A pose stopped part-way (the atom removed, say) says what
        /// it had applied.
        /// </summary>
        JSONNode PoseApplyOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            if (_poseApplyRunning)
                return Err("precondition_failed", "another pose is still being applied on "
                    + "this VaM (a call the hub timed out keeps running here). Wait for it to finish, "
                    + "then re-read the pose before applying another.");
            string atomUid = args["atom"].Value;
            if (string.IsNullOrEmpty(atomUid)) return Err("bad_request", "requires an 'atom'");
            var atom = sc.GetAtomByUid(atomUid);
            if (atom == null) return Err("item_missing", "no atom '" + atomUid + "'");

            var req = new PoseRequest { Atom = atom };
            JSONArray ctrls = args["controllers"] != null ? args["controllers"].AsArray : null;
            int nCtrls = ctrls != null ? ctrls.Count : 0;
            if (nCtrls > MaxPoseControllers)
                return Err("bad_request", "at most " + MaxPoseControllers + " controllers ("
                    + nCtrls + " given)");
            var seen = new HashSet<FreeControllerV3>();
            for (int i = 0; i < nCtrls; i++)
            {
                JSONNode c = ctrls[i];
                string name = c["controller"].Value;
                var fc = ResolveController(atom, name);
                if (fc == null)
                {
                    var e = Err("item_missing", "no controller '" + name + "' on '" + atomUid
                        + "' -- nothing was applied");
                    ((JSONClass)e)["available"] = ListControllers(atom);
                    return e;
                }
                if (!seen.Add(fc))
                    return Err("bad_request", "controller '" + name + "' is listed twice");
                var t = new PoseTarget { Fc = fc };
                t.HasPos = TryVec3(c["position"], out t.Pos);
                t.HasRot = TryVec3(c["rotation"], out t.Rot);
                // A vector that is PRESENT but unreadable (not an object with an x) is refused, never
                // silently skipped. y and z are not checked: a missing one reads as 0.
                if (!t.HasPos && HasNode(c["position"]))
                    return Err("bad_request", name + ".position must be {x, y, z}");
                if (!t.HasRot && HasNode(c["rotation"]))
                    return Err("bad_request", name + ".rotation must be {x, y, z}");
                string frame = c["frame"].Value;
                if (!string.IsNullOrEmpty(frame) && frame != "world" && frame != "atom")
                    return Err("bad_request", "frame must be 'world' or 'atom' (got '" + frame + "')");
                t.AtomFrame = frame == "atom";
                t.PState = c["positionState"].Value;
                t.RState = c["rotationState"].Value;
                if (t.PState != "" && !KnownState(t.PState, PositionStateNames))
                    return Err("bad_request", "unknown positionState '" + t.PState + "' on "
                        + name + "; VaM's are " + string.Join(", ", PositionStateNames));
                if (t.RState != "" && !KnownState(t.RState, RotationStateNames))
                    return Err("bad_request", "unknown rotationState '" + t.RState + "' on "
                        + name + "; VaM's are " + string.Join(", ", RotationStateNames));
                // Refused with the rest of validation, so nothing is applied. A state equal
                // to the one it already has is a no-op, not a change -- dropped, so a pose_snapshot
                // replay (which lists EVERY controller's state) is not refused over a fixed one.
                if (StateIsFixed(fc))
                {
                    if (t.PState == fc.currentPositionState.ToString()) t.PState = "";
                    if (t.RState == fc.currentRotationState.ToString()) t.RState = "";
                }
                if ((t.PState != "" || t.RState != "") && StateIsFixed(fc))
                    return Err("bad_request", "VaM does not let " + name + "'s state "
                        + "change (stateCanBeModified is false) -- nothing was applied; drop its "
                        + "positionState/rotationState to move it");
                req.Targets.Add(t);
            }

            JSONArray ps = args["params"] != null ? args["params"].AsArray : null;
            int nParams = ps != null ? ps.Count : 0;
            if (nParams > MaxPoseParams)
                return Err("bad_request", "at most " + MaxPoseParams + " params (" + nParams + " given)");
            for (int i = 0; i < nParams; i++)
            {
                var pa = new JSONClass();
                pa["atom"] = atomUid;
                pa["storable"] = ps[i]["storable"].Value;
                pa["param"] = ps[i]["param"].Value;
                pa["value"] = ps[i]["value"];
                string err;
                JSONStorable st = ResolveStorable(pa, out err);
                if (st == null) return Err("item_missing", err + " -- nothing was applied");
                if (!ParamExists(st, pa["param"].Value))
                    return Err("item_missing", "no param '" + pa["param"].Value + "' on '"
                        + pa["storable"].Value + "' -- nothing was applied");
                req.Params.Add(pa);
            }

            if (args["freeze"] != null && args["freeze"].Value != "") req.Freeze = _Truthy(args["freeze"]);
            if (args["collisionOff"] != null && args["collisionOff"].Value != "")
                req.CollisionOff = _Truthy(args["collisionOff"]);
            // `ground` is an object ({} or {y}); its presence asks for grounding.
            if (args["ground"] is JSONClass)
            {
                req.Ground = true;
                req.GroundY = args["ground"]["y"] != null && args["ground"]["y"].Value != ""
                    ? args["ground"]["y"].AsFloat : 0f;
            }
            if (args["settleSeconds"] != null && args["settleSeconds"].Value != "")
            {
                float s = args["settleSeconds"].AsFloat;
                // Shorter than one quiet window could never report settled; refuse, don't mislead.
                if (float.IsNaN(s) || s < SettleWindowSimSec || s > PoseOpRealBudgetSec)
                    return Err("bad_request", "settleSeconds must be " + SettleWindowSimSec
                        + ".." + PoseOpRealBudgetSec + " (settled needs a " + SettleWindowSimSec
                        + " s quiet window)");
                req.SettleSeconds = s;
            }

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            _poseApplyRunning = true;
            Coroutine started = null;
            try { started = StartCoroutine(PoseApplyCo(reply, req)); }
            catch (Exception e) { Logger.LogError("[vam-mcp] pose_apply failed to start: " + e.Message); }
            if (started == null && !reply.Sent)
            {
                _poseApplyRunning = false;
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        /// <summary>Place one target (world, or relative to the root), apply its states, and record
        /// what was ASKED FOR -- the comparison is against that, never against a read-back.</summary>
        static void PlacePoseTarget(PoseTarget t, Atom atom)
        {
            var tr = t.Fc.transform;
            Transform root = atom.mainController != null ? atom.mainController.transform : null;
            bool rel = t.AtomFrame && root != null && t.Fc != atom.mainController;
            if (t.HasPos)
            {
                t.WantPos = rel ? root.TransformPoint(t.Pos) : t.Pos;
                tr.position = t.WantPos;
            }
            if (t.HasRot)
            {
                t.WantRot = rel ? root.rotation * Quaternion.Euler(t.Rot) : Quaternion.Euler(t.Rot);
                tr.rotation = t.WantRot;
            }
            ApplyControllerStates(t.Fc, t.PState, t.RState);   // keeps VaM's choosers in step
        }

        /// <summary>Did each REQUESTED component stick? Measured right after placement.</summary>
        static void CheckPoseTarget(PoseTarget t)
        {
            var tr = t.Fc.transform;
            if (t.HasPos) t.DriftM = Vector3.Distance(tr.position, t.WantPos);
            if (t.HasRot) t.RotErrDeg = Quaternion.Angle(tr.rotation, t.WantRot);
        }

        /// <summary>Only what was ASKED FOR is reported as requested, checked or held.</summary>
        static void WritePoseCheck(PoseTarget t, JSONClass row)
        {
            if (t.HasPos)
            {
                row["requested"] = Vec3Node(t.WantPos);
                row["driftFromTargetM"] = FloatNode(t.DriftM);
                row["targetHeld"].AsBool = t.DriftM < TransformHeldToleranceM;
            }
            if (t.HasRot)
            {
                row["rotationErrorDeg"] = FloatNode(t.RotErrDeg);
                row["rotationHeld"].AsBool = t.RotErrDeg < RotationHeldToleranceDeg;
            }
        }

        /// <summary>One restore step that cannot stop the others. Returns the error, or null.</summary>
        static string TryRestore(Action restore)
        {
            try { restore(); return null; }
            catch (Exception e) { return e.Message; }
        }

        // C#5: try/FINALLY only around the yields. The freeze, collision and animation states are
        // restored -- in the body on success, and again in the finally on any failure, each step
        // unable to skip the next. The pose and the params written are not undone.
        IEnumerator PoseApplyCo(AsyncReply reply, PoseRequest req)
        {
            var sc = SuperController.singleton;
            var atom = req.Atom;
            float realDeadline = Time.realtimeSinceStartup + PoseOpRealBudgetSec;
            // freezeAnimation is an AGGREGATE (flag || loading || resetSimulation || !autoSimulation,
            // IL), so its prior VALUE cannot be written back. Already frozen => leave it entirely
            // alone.
            bool animWasFrozen = false, collisionBefore = false;
            // isPhysicsFrozen is ALSO an aggregate (temp || own || grab, IL): it answers "can the body
            // move", while only the atom's OWN flag may be written back.
            bool frozenBefore = false, ownFreezeBefore = false;
            bool touchedAnim = false, touchedCollision = false, touchedFreeze = false;
            var applied = new List<string>();
            var restoreErrors = new JSONArray();
            try
            {
                // Read inside the try: if one of these throws, the finally still answers the request
                // and lets the next pose_apply run.
                animWasFrozen = sc.freezeAnimation;
                collisionBefore = atom.collisionEnabled;
                frozenBefore = atom.isPhysicsFrozen;
                ownFreezeBefore = atom.freezePhysicsJSON.val;
                if (!animWasFrozen) { touchedAnim = true; sc.SetFreezeAnimation(true); }
                if (req.CollisionOff) { touchedCollision = true; atom.SetCollisionEnabled(false); }
                if (req.Freeze) { touchedFreeze = true; atom.SetFreezePhysics(true); }

                // ROOT FIRST, then a frame, then the limbs: limbs placed in the same frame as a
                // moving root are placed relative to where it WAS.
                PoseTarget rootT = null;
                for (int i = 0; i < req.Targets.Count; i++)
                    if (req.Targets[i].Fc == atom.mainController) rootT = req.Targets[i];
                if (rootT != null)
                {
                    PlacePoseTarget(rootT, atom);
                    applied.Add(rootT.Fc.name);
                }
                yield return null;
                if (atom == null) throw new InvalidOperationException("the atom was removed mid-pose");
                for (int i = 0; i < req.Targets.Count; i++)
                {
                    var t = req.Targets[i];
                    if (t == rootT) continue;
                    PlacePoseTarget(t, atom);
                    applied.Add(t.Fc.name);
                }
                yield return null;
                if (atom == null) throw new InvalidOperationException("the atom was removed mid-pose");

                // VERIFY each target now, before anything else can move it: a link or
                // state that yanks it back shows here; grounding later must not blur this check.
                for (int i = 0; i < req.Targets.Count; i++) CheckPoseTarget(req.Targets[i]);

                var paramRows = new JSONArray();
                for (int i = 0; i < req.Params.Count; i++)
                {
                    var pa = req.Params[i];
                    JSONNode r = SetParam(pa);
                    var row = new JSONClass();
                    row["storable"] = pa["storable"].Value;
                    row["param"] = pa["param"].Value;
                    row["set"].AsBool = r["ok"].AsBool;   // read back at WRITE time, by SetParam
                    if (!r["ok"].AsBool) row["error"] = r["error"].Value;
                    paramRows.Add(row);
                    applied.Add(pa["storable"].Value + "." + pa["param"].Value);
                }

                if (touchedFreeze) { atom.SetFreezePhysics(ownFreezeBefore); touchedFreeze = false; }

                // SETTLE, with collision still off unless the caller kept it on (measured: the
                // unfreeze snap overshoots ~10%). Not when the body could not move before the call
                // (a user freeze, a temp or grab freeze).
                SettleResult settle = null;
                if (!frozenBefore)
                {
                    settle = new SettleResult();
                    var s = SettleCo(atom, req.SettleSeconds, realDeadline, settle);
                    while (s.MoveNext()) yield return s.Current;
                    if (atom == null) throw new InvalidOperationException("the atom was removed mid-pose");
                }

                // GROUND, still with collision off (unless the caller kept it on), and VERIFIED: shift
                // the ROOT by the measured gap, re-settle, and MEASURE the soles again. Whether moving
                // the root drags a posed body is not assumed (an On-posed body may hold its targets),
                // so "grounded" is only claimed from the re-measurement.
                JSONClass grounded = null;
                if (req.Ground)
                {
                    grounded = new JSONClass();
                    grounded["by"] = "collider";
                    var used = new JSONArray();
                    float lowest = frozenBefore ? float.PositiveInfinity : LowestSole(atom, used);
                    if (frozenBefore)
                    {
                        grounded["available"].AsBool = false;
                        grounded["reason"] = "physics was frozen before the call, so the body has not moved: "
                            + "its feet say nothing about where the pose will land. Not grounded.";
                    }
                    else if (float.IsPositiveInfinity(lowest) || atom.mainController == null)
                    {
                        grounded["available"].AsBool = false;
                        grounded["reason"] = "none of the foot anatomy bodies a VaM Person has (lFoot, rToe, "
                            + "lBigToe, rSmallToe1-4 ...) has a collider here, so there is no sole to put on "
                            + "the floor. Not grounded (an unknown rig is refused, never guessed).";
                    }
                    else
                    {
                        float dy = req.GroundY - lowest;
                        var rt = atom.mainController.transform;
                        Vector3 rp = rt.position;
                        rt.position = new Vector3(rp.x, rp.y + dy, rp.z);
                        grounded["available"].AsBool = true;
                        grounded["y"] = FloatNode(req.GroundY);
                        grounded["lowestY"] = FloatNode(lowest);
                        grounded["shiftM"] = FloatNode(dy);
                        grounded["soleBodies"] = used;
                        settle = new SettleResult();
                        var s2 = SettleCo(atom, req.SettleSeconds, realDeadline, settle);
                        while (s2.MoveNext()) yield return s2.Current;
                        if (atom == null) throw new InvalidOperationException("the atom was removed mid-pose");
                        float after = LowestSole(atom, null);
                        float residual = req.GroundY - after;
                        grounded["lowestYAfter"] = FloatNode(after);
                        grounded["residualM"] = FloatNode(residual);
                        grounded["achieved"].AsBool = Math.Abs(residual) < GroundToleranceM;
                        if (Math.Abs(residual) >= GroundToleranceM)
                            grounded["note"] = "the root moved " + dy.ToString("G3") + " m but the soles "
                                + "are still " + residual.ToString("G3") + " m off the floor: moving the "
                                + "root did not carry the posed body. Lift the pose's targets instead.";
                    }
                }

                // Collision back, then a short RE-JUDGE: interpenetration (floor, self, other atoms)
                // shoves bodies apart, and the verdict must describe the state the user is left with.
                bool collisionRestoredHere = touchedCollision;
                if (touchedCollision) { atom.SetCollisionEnabled(collisionBefore); touchedCollision = false; }
                SettleResult withCollision = null;
                if (collisionRestoredHere && collisionBefore && !frozenBefore)
                {
                    withCollision = new SettleResult();
                    var s3 = SettleCo(atom, PostCollisionSettleSec, realDeadline, withCollision);
                    while (s3.MoveNext()) yield return s3.Current;
                    if (atom == null) throw new InvalidOperationException("the atom was removed mid-pose");
                }
                if (touchedAnim) { sc.SetFreezeAnimation(false); touchedAnim = false; }

                var rows = new JSONArray();
                for (int i = 0; i < req.Targets.Count; i++)
                {
                    var t = req.Targets[i];
                    JSONClass row = ControllerSnapshot(t.Fc);
                    WritePoseCheck(t, row);
                    rows.Add(row);
                }
                var content = new JSONClass();
                content["atom"] = atom.uid;
                content["applied"].AsInt = req.Targets.Count;
                content["controllers"] = rows;
                content["params"] = paramRows;
                content["physicsFrozenBefore"].AsBool = frozenBefore;
                content["restored"] = RestoredView(sc, atom, restoreErrors);
                if (grounded != null) content["grounded"] = grounded;
                bool stalled = settle != null && settle.Measurable && settle.SimStalled;
                if (settle != null && settle.Measurable && !stalled)
                {
                    content["settled"].AsBool = settle.Settled;
                    content["settleSimSeconds"] = FloatNode(settle.SimSeconds);
                    content["settleRealSeconds"] = FloatNode(settle.RealSeconds);
                    content["maxSpeed"] = FloatNode(settle.MaxSpeed);
                    content["maxAngularDegPerSec"] = FloatNode(settle.MaxAngularDegPerSec);
                    var quiet = new JSONClass();
                    quiet["windowSimSeconds"] = FloatNode(SettleWindowSimSec);
                    quiet["limitM"] = FloatNode(SettlePathM);
                    quiet["limitDeg"] = FloatNode(SettlePathDeg);
                    quiet["worstMovedM"] = FloatNode(settle.WindowPathM);
                    quiet["worstTurnedDeg"] = FloatNode(settle.WindowPathDeg);
                    quiet["turnMeasures"] = "the largest angle any of a body's three axes moved (at least "
                        + "0.82x its true rotation)";
                    if (!settle.Settled && settle.MovingBody != null)
                    {
                        quiet["movingBody"] = settle.MovingBody;
                        quiet["movingBodyM"] = FloatNode(settle.MovingM);
                        quiet["movingBodyDeg"] = FloatNode(settle.MovingDeg);
                        quiet["lastBrokeAtSimSeconds"] = FloatNode(settle.MovingAtSim);
                    }
                    content["velocitiesAre"] = "REPORTED by the physics engine, information only: a body "
                        + "can report a velocity it never acts on (for example a finger that reports 2.72 deg/s while it is still)";
                    content["settleCriterion"] = quiet;
                }
                if (settle != null && settle.RealCapReached) content["realCapReached"].AsBool = true;
                if (withCollision != null && withCollision.Measurable && !withCollision.SimStalled)
                    content["settledWithCollision"].AsBool = withCollision.Settled;
                content["meansWhat"] = frozenBefore
                    ? "Physics was frozen before the call (by the user, a plugin, a temp or grab freeze) "
                      + "and is left as it was: the targets are stored and the body will move to them "
                      + "on unfreeze. Not settled."
                    : stalled
                        ? "Applied, but the simulation is not advancing (animation/physics stopped, "
                          + "autoSimulation off or timeScale 0): velocities read zero because nothing is "
                          + "simulated, so settling cannot be judged."
                        : settle == null || !settle.Measurable
                            ? "Applied. The atom has no non-kinematic rigidbodies, so settling was not judged."
                            : settle.Settled
                                ? "Applied and settled after " + settle.SimSeconds.ToString("F2")
                                  + " simulated s. Rows show each target AND where its body ended up."
                                : "Applied but NOT settled: no whole " + SettleWindowSimSec.ToString("G3")
                                  + " s window without movement in " + settle.SimSeconds.ToString("F2")
                                  + " simulated s"
                                  + (settle.RealCapReached ? " (stopped at the op's real-time budget)" : "")
                                  + (settle.MovingBody == null ? ""
                                     : settle.NonFinite
                                       ? "; '" + settle.MovingBody + "' read NaN/Infinity at "
                                         + settle.MovingAtSim.ToString("F2") + " s (a physics explosion?)"
                                       : "; the last window broke at " + settle.MovingAtSim.ToString("F2")
                                         + " s when '" + settle.MovingBody + "' moved "
                                         + (settle.MovingM * 1000f).ToString("G3") + " mm / turned "
                                         + settle.MovingDeg.ToString("G3") + " deg (limits "
                                         + (SettlePathM * 1000f).ToString("G3") + " mm / "
                                         + SettlePathDeg.ToString("G3") + " deg)")
                                  + ". Wait longer (vam_core_watch mode 'stable') before trusting the anatomy.";
                reply.Send(Ok(content));
            }
            finally
            {
                // The GLOBAL freeze first: it affects the whole scene, not just this atom.
                if (touchedAnim)
                {
                    string e = TryRestore(() => sc.SetFreezeAnimation(false));
                    if (e != null) restoreErrors.Add(new JSONData("freezeAnimation: " + e));
                }
                if (touchedFreeze)
                {
                    string e = TryRestore(() => atom.SetFreezePhysics(ownFreezeBefore));
                    if (e != null) restoreErrors.Add(new JSONData("freezePhysics: " + e));
                }
                if (touchedCollision)
                {
                    string e = TryRestore(() => atom.SetCollisionEnabled(collisionBefore));
                    if (e != null) restoreErrors.Add(new JSONData("collision: " + e));
                }
                _poseApplyRunning = false;
                if (!reply.Sent)
                {
                    var content = new JSONClass();
                    var appliedArr = new JSONArray();
                    for (int i = 0; i < applied.Count; i++) appliedArr.Add(new JSONData(applied[i]));
                    content["applied"] = appliedArr;
                    content["restored"] = RestoredView(sc, atom, restoreErrors);
                    reply.Send(Err("indeterminate", "stopped part-way. Applied before it "
                        + "stopped: " + (applied.Count > 0 ? string.Join(", ", applied.ToArray()) : "nothing")
                        + ". 'restored' holds the freeze, collision and animation states READ BACK "
                        + "afterwards -- check them; they are not assumed.", content));
                }
            }
        }

        /// <summary>The states as READ BACK after restoring -- reported, never assumed.</summary>
        static JSONClass RestoredView(SuperController sc, Atom atom, JSONArray errors)
        {
            var r = new JSONClass();
            try { r["freezeAnimation"].AsBool = sc.freezeAnimation; } catch (Exception) { r["freezeAnimation"] = "unreadable"; }
            // freezeAnimation can read TRUE while only an atom's own physics freeze is on.
            r["freezeAnimationIs"] = "VaM's scene-wide aggregate (IL: the freeze flag OR a scene load "
                + "OR a simulation reset OR autoSimulation off) -- not only the flag pose_apply set and "
                + "cleared. Observed true while an atom's own physics freeze was on.";
            try { r["freezePhysics"].AsBool = atom.freezePhysicsJSON.val; } catch (Exception) { r["freezePhysics"] = "unreadable"; }
            try { r["collision"].AsBool = atom.collisionEnabled; } catch (Exception) { r["collision"] = "unreadable"; }
            if (errors.Count > 0) r["errors"] = errors;
            return r;
        }

        static JSONClass ControllerSnapshot(FreeControllerV3 fc)
        {
            var t = fc.transform;
            var o = new JSONClass();
            o["controller"] = fc.name;
            o["position"] = Vec3Node(t.position);
            o["rotation"] = Vec3Node(t.rotation.eulerAngles);
            o["positionState"] = fc.currentPositionState.ToString();
            o["rotationState"] = fc.currentRotationState.ToString();

            var hold = new JSONClass();
            hold["positionSpring"] = FloatNode(fc.RBHoldPositionSpring);
            hold["positionDamper"] = FloatNode(fc.RBHoldPositionDamper);
            hold["positionMaxForce"] = FloatNode(fc.RBHoldPositionMaxForce);
            hold["rotationSpring"] = FloatNode(fc.RBHoldRotationSpring);
            hold["rotationDamper"] = FloatNode(fc.RBHoldRotationDamper);
            hold["rotationMaxForce"] = FloatNode(fc.RBHoldRotationMaxForce);
            o["hold"] = hold;

            // ABSENT, not zero, when the controller drives no body (the root `control`): a zero
            // position would read as a body sitting at the world origin.
            Rigidbody body = fc.followWhenOffRB;
            if (body != null)
            {
                var b = new JSONClass();
                b["name"] = body.name;
                // An INACTIVE body has no physics body and reads (0,0,0): no position, no gap --
                // a female's Gen2/Gen3 can read at the origin, 0.91 m off target.
                bool active = body.gameObject != null && body.gameObject.activeInHierarchy;
                b["active"].AsBool = active;
                if (active)
                {
                    b["position"] = Vec3Node(body.position);
                    b["rotation"] = Vec3Node(body.rotation.eulerAngles);
                }
                o["body"] = b;
                if (active) o["targetToBodyM"] = FloatNode(Vector3.Distance(t.position, body.position));
            }
            return o;
        }
    }
}
