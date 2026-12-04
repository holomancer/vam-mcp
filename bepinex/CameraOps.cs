// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P3-02 camera composition + occlusion, ported from the sibling ClaudeBridge's PROVEN engine
// (vam-scene-builder/bepinex/CameraOps.cs, live-validated over a full P0-P7 campaign). This is a
// deliberate port of hard-won mechanics rather than a fresh implementation -- each of the findings
// below cost the sibling real debugging time, and re-deriving them would cost it again:
//
//  * PLACEMENT GOES THROUGH navigationRig, NOT the camera transform. Writing
//    MonitorCenterCamera.transform.position directly DRIFTS (~0.31m measured), because the camera
//    rides a rig that re-syncs and carries worldScale + a monitor offset. Setting the rig and
//    CONVERGING on the achieved camera position by READ-BACK absorbs both with no hard-coded metric
//    formula. We report the residual drift so a regression is visible instead of silent.
//  * OCCLUSION IS A SPHERECAST FROM CAMERA TOWARD THE FOCUS, and the subject's own colliders must be
//    SKIPPED -- resolved via GetComponentInParent<Atom>(), not by comparing rigidbodies, because a
//    Person is many bodies and a rigidbody match misses most of them.
//  * VISIBILITY IS THE GROUND TRUTH, not the placement: WorldToViewportPoint (in frame, in front)
//    PLUS a Linecast (clear line of sight). A camera can be perfectly placed and still see nothing.
//  * EVERY VECTOR IS FINITE-GUARDED before it touches the rig. A NaN written into navigationRig
//    corrupts the user's view and survives the op.
//
// Mono-2.0/.NET-3.5 safe; zero per-frame allocation on the cast paths. Keep ASCII.
using System;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Buffer for the zero-alloc embedded-camera check. If it ever fills we cannot be sure we saw
        // every overlapping collider, so the op says so rather than reporting a confident "clear".
        readonly Collider[] _overlap = new Collider[64];
        bool _castSaturated;

        // P7-11: MULTI-hit casts, so an ignored atom can be looked PAST rather than ending the cast.
        // NOT the _overlap saturation rule: measured live 2026-10-09, aiming at a point INSIDE a Person
        // (the normal case -- hip, chest) fills 64 slots with her own colliders on every shot, and a
        // full NonAlloc buffer holds an ARBITRARY subset, so the nearest real blocker could be the one
        // dropped. A full buffer therefore re-casts with the allocating form, which returns every hit.
        readonly RaycastHit[] _hits = new RaycastHit[64];

        // Atoms whose colliders do not count as occluders for THIS op (one-sided environment walls:
        // their back face is culled, so the render sees through them, but their collider still stops
        // a cast). Set per op by CameraOp and cleared when it returns; empty means "ignore nothing".
        readonly List<Atom> _camIgnore = new List<Atom>();

        const string IgnoreNote =
            "colliders of ignored atoms are not occluders, so a REAL blocker that belongs to one "
            + "(furniture baked into a room asset) is not flagged either";

        const float DefaultCastRadius = 0.06f;   // ~ a camera's near volume, not a point
        internal const float InFrameMargin = 0.03f;   // viewport share kept clear of each edge (C-19)
        const float MinFocusDistance = 0.15f;    // never shove the camera inside the subject

        static bool Finite(float f) { return !(float.IsNaN(f) || float.IsInfinity(f)); }

        static bool Finite(Vector3 v) { return Finite(v.x) && Finite(v.y) && Finite(v.z); }

        static Vector3 Vec(JSONNode n)
        {
            var v = new Vector3();
            if (n == null) return v;
            v.x = n["x"].AsFloat; v.y = n["y"].AsFloat; v.z = n["z"].AsFloat;
            return v;
        }

        // Did the caller actually SEND this argument? Judged by what the parser produced, not by
        // `!= null`: a missing key reads back as SimpleJSON's lazy placeholder, whose null-equality
        // is the library's to decide (and is not the same in every copy of it).
        static bool Supplied(JSONNode n) { return n is JSONClass || n is JSONArray || n is JSONData; }

        static JSONClass VecNode(Vector3 v)
        {
            var n = new JSONClass();
            n["x"].AsFloat = v.x; n["y"].AsFloat = v.y; n["z"].AsFloat = v.z;
            return n;
        }

        static Atom AtomOf(Collider col)
        {
            if (col == null) return null;
            return col.GetComponentInParent<Atom>();   // a Person is MANY bodies; parent-walk, don't match rigidbodies
        }

        static bool InSubjects(Atom a, List<Atom> subjects)
        {
            if (a == null || subjects == null) return false;
            for (int i = 0; i < subjects.Count; i++) if (subjects[i] == a) return true;
            return false;
        }

        // Every hit along the path: NonAlloc first, the allocating cast only when the buffer filled.
        RaycastHit[] CastAll(bool sphere, Vector3 origin, float radius, Vector3 dir, float dist,
                             out int n)
        {
            n = sphere
                ? Physics.SphereCastNonAlloc(origin, radius, dir, _hits, dist,
                                             Physics.DefaultRaycastLayers,
                                             QueryTriggerInteraction.Ignore)
                : Physics.RaycastNonAlloc(origin, dir, _hits, dist, Physics.DefaultRaycastLayers,
                                          QueryTriggerInteraction.Ignore);
            if (n < _hits.Length) return _hits;
            RaycastHit[] all = sphere
                ? Physics.SphereCastAll(origin, radius, dir, dist, Physics.DefaultRaycastLayers,
                                        QueryTriggerInteraction.Ignore)
                : Physics.RaycastAll(origin, dir, dist, Physics.DefaultRaycastLayers,
                                     QueryTriggerInteraction.Ignore);
            n = all.Length;
            return all;
        }

        // The NEAREST hit that counts, or -1. NonAlloc casts return hits in no particular order, so
        // "first" has to be computed -- hits[0] is just whatever came back first.
        //
        // Two casts, two rules for the SUBJECT:
        //   - a visibility ray (camera -> key point): a subject hit COUNTS, even if it is also in
        //     `ignore` -- hitting the subject is seeing it;
        //   - the spring-arm (`outward`, focus -> camera): the focus sits INSIDE the subject (hip,
        //     chest), so her own body is the first thing met -- it is passed through, never an obstacle.
        // The spring-arm also skips distance-0 hits: the multi-hit sphere cast reports a collider it
        // ALREADY overlaps at the start with distance 0 (the single-hit SphereCast never did), and
        // taking that as "nearest" invents a blocker at the start of the cast.
        int NearestCounted(RaycastHit[] hits, int n, List<Atom> subjects, bool outward)
        {
            int best = -1;
            for (int i = 0; i < n; i++)
            {
                if (outward && hits[i].distance <= 0f) continue;
                Atom owner = AtomOf(hits[i].collider);
                bool subject = InSubjects(owner, subjects);
                if (outward && subject) continue;
                if (!subject && InSubjects(owner, _camIgnore)) continue;
                if (best < 0 || hits[i].distance < hits[best].distance) best = i;
            }
            return best;
        }

        // AUTO-RESET support. Snapshot the user's view the FIRST time we move it, so the pre-op pose
        // can always be restored -- required in VR (P1-22), where leaving the user's viewpoint
        // somewhere they did not put it is a comfort/safety problem, not a cosmetic one. Snapshot
        // once per DISPLACEMENT: re-snapshotting on every op would capture our own placement and
        // make "restore" a no-op that looks like it worked; but a reset ends the displacement, so
        // the next move snapshots again. (Until 2026-11-16 it was once per VaM session, so a user
        // who moved the camera after any earlier op was sent back to the first-ever view.)
        bool _viewSnapshotTaken;
        Vector3 _viewPos;
        Quaternion _viewRot;

        // Where the bridge LEFT the navigation rig after its last move. A move with auto_reset=false
        // keeps the snapshot; if the rig is no longer where we left it, the user has flown the
        // camera since, and the old snapshot is not their view any more. The RIG is compared, not
        // the camera: in VR head tracking moves the camera on its own.
        bool _rigLeftValid;
        Vector3 _rigLeftPos;
        Quaternion _rigLeftRot;
        const float RigTakenOverM = 0.01f;
        const float RigTakenOverDeg = 0.5f;
        const float ResetConvergedM = 0.05f;

        void RememberWhereWeLeftTheRig()
        {
            var rig = SuperController.singleton.navigationRig;
            _rigLeftPos = rig.position;
            _rigLeftRot = rig.rotation;
            _rigLeftValid = true;
        }

        bool UserTookOverTheRig()
        {
            if (!_rigLeftValid) return false;
            var rig = SuperController.singleton.navigationRig;
            return (rig.position - _rigLeftPos).magnitude > RigTakenOverM
                || Quaternion.Angle(rig.rotation, _rigLeftRot) > RigTakenOverDeg;
        }

        void EnsureViewSnapshot()
        {
            if (_viewSnapshotTaken && UserTookOverTheRig())
            {
                // The user flew since our last move: the view they have now -- its fov included --
                // is theirs, and the old displacement is over.
                _viewSnapshotTaken = false;
                _fovSnapshotTaken = false;
                _dofSnapshotTaken = false;
            }
            if (_viewSnapshotTaken) return;
            var t = SuperController.singleton.MonitorCenterCamera.transform;
            _viewPos = t.position;
            _viewRot = t.rotation;
            _viewSnapshotTaken = true;
            // A new displacement has no "where we left the rig" yet; without this a second call in
            // the same op would read the user's old flight as a fresh takeover.
            _rigLeftValid = false;
        }

        // G-017: the fov half of the snapshot. Taken at the FIRST fov change of a displacement --
        // never by a fov-less move, so a move made while VaM's world UI is up (its getter then reads
        // 40) cannot capture 40 and later "restore" it over the user's real setting.
        bool _fovSnapshotTaken;
        float _viewFov;
        float _fovLeft;   // the fov this bridge last set: anything else means the user changed it

        bool UserChangedTheFov()
        {
            var sc = SuperController.singleton;
            // While the world UI is up the getter reads 40, which says nothing about the user.
            return !sc.worldUIActivated && Mathf.Abs(sc.monitorCameraFOV - _fovLeft) > FovReadbackTolerance;
        }

        void EnsureFovSnapshot()
        {
            EnsureViewSnapshot();   // first: a user takeover it detects also ends the fov snapshot
            if (_fovSnapshotTaken && UserChangedTheFov()) _fovSnapshotTaken = false;
            if (_fovSnapshotTaken) return;
            _viewFov = SuperController.singleton.monitorCameraFOV;
            _fovSnapshotTaken = true;
        }

        // Put the user's fov back if this displacement changed it and they have not changed it
        // since. Returns whether it was put back.
        bool RestoreFov()
        {
            if (!_fovSnapshotTaken) return false;
            _fovSnapshotTaken = false;
            if (UserChangedTheFov()) return false;
            var sc = SuperController.singleton;
            sc.monitorCameraFOV = _viewFov;
            // Verified by effect; while the world UI is up VaM applies the setting when it closes.
            return sc.worldUIActivated
                || Mathf.Abs(sc.MonitorCenterCamera.fieldOfView - _viewFov) <= FovReadbackTolerance;
        }

        // --- monitor-rig offset normalisation -----------------------------------------------------
        //
        // VaM SHIFTS the desktop view sideways while its main HUD is open, so the subject is not hidden
        // behind the UI panel. Measured live 2026-07-26 and root-caused in Assembly-CSharp IL:
        //
        //   HideMonitorUI -> HideMainHUD -> SyncMonitorRigPosition
        //     HUD open  + MainHUDAnchoredOnMonitor + no head-possess + useMonitorViewOffsetWhenUIOpen
        //        -> SetMonitorRigPositionOffset : MonitorRig.localPosition.x = offset * focusDistance
        //     otherwise
        //        -> SetMonitorRigPositionZero   : MonitorRig.localPosition.x = 0
        //
        // Left alone this silently breaks the camera engine's central promise. A camera op computes
        // placement and per-keypoint VISIBILITY at the current viewpoint; a capture with
        // includeUi=false then hides the UI, VaM zeroes the offset, and the frame is rendered from a
        // DIFFERENT position than the one whose visibility was just certified.
        //
        // The whole offset is one local-X translation on a public Transform, so the fix needs no
        // preference write (a Tier-0 target) and no forced UI state: both measuring and capturing pin
        // the rig to the SAME canonical position -- x = 0, VaM's own un-offset viewpoint -- and restore
        // the user's value afterwards. Because the canonical state is identical in both ops, they agree
        // without persisting anything between calls.
        const float MonitorRigEpsilon = 1e-5f;

        // Pin the rig to canonical zero. Returns the previous local X so the caller can put it back;
        // returns 0 (a no-op restore) when there is nothing to normalise.
        float NormalizeMonitorRig()
        {
            var sc = SuperController.singleton;
            if (sc == null || sc.MonitorRig == null) return 0f;
            try
            {
                Vector3 lp = sc.MonitorRig.localPosition;
                float prev = lp.x;
                if (Mathf.Abs(prev) < MonitorRigEpsilon) return 0f;
                lp.x = 0f;
                sc.MonitorRig.localPosition = lp;
                return prev;
            }
            catch (Exception) { return 0f; }
        }

        // Restore whatever NormalizeMonitorRig displaced. Never leaves the user's view shifted by us.
        void RestoreMonitorRig(float prevX)
        {
            if (Mathf.Abs(prevX) < MonitorRigEpsilon) return;
            var sc = SuperController.singleton;
            if (sc == null || sc.MonitorRig == null) return;
            try
            {
                Vector3 lp = sc.MonitorRig.localPosition;
                lp.x = prevX;
                sc.MonitorRig.localPosition = lp;
            }
            catch (Exception) { }
        }

        /// <summary>
        /// P4-21: READ the current camera pose. The one camera thing an agent could not do.
        /// </summary>
        /// <remarks>
        /// Reported from a live session: a HUMAN can pick a far better diagnostic angle than any
        /// generated grid, and without a read there was no way to CAPTURE the one they had set --
        /// the reporter got at it through a reflective
        /// `SuperController.singleton.MonitorCenterCamera.transform.position`, which is fragile and
        /// non-obvious. Every other camera mode WRITES; none of them read.
        ///
        /// SUBJECT-RELATIVE IS THE USEFUL FORM, and it is why this reports more than a position.
        /// A world pose does not reproduce across scenes, and it does not survive the subject being
        /// RESCALED -- which this project has already been bitten by (a scale-4.94 Person breaks any
        /// framing that assumes ~1.7m). So when `subject` is given, the pose is ALSO reported as
        /// azimuth/elevation/distance about that subject, plus `distanceInHeights` -- the distance
        /// expressed in multiples of the subject's own measured height, which is the term that makes
        /// an angle reproducible on a body of a different size.
        ///
        /// The height is MEASURED from the subject's body parts rather than assumed, for the same
        /// reason: assuming 1.7m is the bug this is meant to avoid.
        /// </remarks>
        JSONNode CameraGet(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null || sc.MonitorCenterCamera == null)
                return Err("indeterminate", "no monitor camera");
            var t = sc.MonitorCenterCamera.transform;

            var content = new JSONClass();
            content["position"] = Vec3Node(t.position);
            // Task 13 review I1: the live position carries VaM's HUD offset while its menu is open,
            // and place measures (and screenshots render) at the canonical rig. Both are reported,
            // so a get-then-place reproduces a human-set view from 'positionCanonical'.
            float rigPrevX = NormalizeMonitorRig();
            Vector3 canonical;
            try { canonical = t.position; }
            finally { RestoreMonitorRig(rigPrevX); }
            content["positionCanonical"] = Vec3Node(canonical);
            content["hudOffsetMeters"] = FloatNode(Vector3.Distance(t.position, canonical));
            content["rotation"] = Vec3Node(t.rotation.eulerAngles);
            content["forward"] = Vec3Node(t.forward);
            content["fov"] = FloatNode(sc.MonitorCenterCamera.fieldOfView);
            // G-017: the range VaM's own FOV slider offers (its prefab's; widened by a set outside it).
            var fovSlider = sc.monitorCameraFOVSlider;
            if (fovSlider != null)
            {
                var sl = new JSONClass();
                sl["min"] = FloatNode(fovSlider.minValue);
                sl["max"] = FloatNode(fovSlider.maxValue);
                sl["wholeNumbers"].AsBool = fovSlider.wholeNumbers;
                content["fovSlider"] = sl;
            }

            string subjectUid = args == null ? null : args["subject"].Value;
            if (!string.IsNullOrEmpty(subjectUid))
            {
                Atom subject = sc.GetAtomByUid(subjectUid);
                if (subject == null)
                    return Err("not_found", "subject atom not found: " + subjectUid, content);

                Vector3 centre;
                float height;
                if (!SubjectExtent(subject, out centre, out height))
                    return Err("bad_request",
                        "subject '" + subjectUid + "' exposes no body parts to measure "
                        + "against, so a subject-relative pose cannot be computed. The world pose "
                        + "above is still valid.", content);

                Vector3 offset = t.position - centre;
                float dist = offset.magnitude;
                var rel = new JSONClass();
                rel["subject"] = subjectUid;
                rel["centre"] = Vec3Node(centre);
                rel["subjectHeightM"] = FloatNode(height);
                rel["distanceM"] = FloatNode(dist);
                // THE REPRODUCIBLE TERM. Distance in multiples of the subject's OWN height survives
                // a rescale; metres do not.
                rel["distanceInHeights"] = FloatNode(height > 1e-4f ? dist / height : 0f);
                // Azimuth 0 = world +Z, increasing toward +X; elevation is signed from the
                // horizontal. Stated because an unlabelled angle convention is a coin flip.
                rel["azimuthDeg"] = FloatNode(Mathf.Atan2(offset.x, offset.z) * Mathf.Rad2Deg);
                float horiz = (float)Math.Sqrt(offset.x * offset.x + offset.z * offset.z);
                rel["elevationDeg"] = FloatNode(Mathf.Atan2(offset.y, horiz) * Mathf.Rad2Deg);
                rel["convention"] =
                    "azimuth 0 = world +Z increasing toward +X; elevation signed from horizontal; "
                    + "distanceInHeights is distance / the subject's MEASURED height, which is the "
                    + "term that reproduces on a rescaled or different-sized subject.";
                content["subjectRelative"] = rel;
            }
            return Ok(content);
        }

        /// <summary>Centre and HEIGHT of a subject, measured from its body parts.</summary>
        /// <remarks>
        /// Measured rather than assumed: a Person at scale 4.94 is ~8m tall, and every framing rule
        /// keyed to ~1.7m produces nonsense on one. Falls back to the main controller when the atom
        /// has no linkable bodies (a prop), reporting failure rather than inventing a height.
        /// </remarks>
        static bool SubjectExtent(Atom subject, out Vector3 centre, out float height)
        {
            centre = new Vector3();
            height = 0f;
            Rigidbody[] bodies = subject.linkableRigidbodies;
            if (bodies == null || bodies.Length == 0) return false;
            // G-033: measured on the ANATOMY (CameraSubjectOps.BodyParts: no handle bodies, no
            // inactive ones) -- the root `control` at the floor and a held handle are not the body.
            // An atom with no anatomy (a prop's object + control only) keeps every body.
            var order = new List<string>();
            Dictionary<string, Vector3> anatomy = BodyParts(subject, order);
            var points = new List<Vector3>();
            if (anatomy.Count > 1)
                for (int i = 0; i < order.Count; i++) points.Add(anatomy[order[i]]);
            else
                for (int i = 0; i < bodies.Length; i++)
                    if (bodies[i] != null) points.Add(bodies[i].position);
            float minY = float.MaxValue, maxY = float.MinValue;
            Vector3 sum = new Vector3();
            int n = 0;
            for (int i = 0; i < points.Count; i++)
            {
                Vector3 p = points[i];
                if (p.y < minY) minY = p.y;
                if (p.y > maxY) maxY = p.y;
                sum = new Vector3(sum.x + p.x, sum.y + p.y, sum.z + p.z);
                n++;
            }
            if (n == 0) return false;
            centre = new Vector3(sum.x / n, sum.y / n, sum.z / n);
            height = maxY - minY;
            return height > 1e-4f;
        }

        // --- field of view (G-017) -------------------------------------------------------------
        //
        // `fov` is the VERTICAL field of view in degrees, the one meaning it has everywhere on the
        // surface: camera sets the desktop view's, zoom renders its own shot at it. ONE range for
        // both (zoom reads these too); the hub's schema carries the same bounds
        // (tools/schema_parts.py FOV_DEGREES_MIN/MAX), and a test pins the two together.
        internal const float MinFovDeg = 1f;
        internal const float MaxFovDeg = 120f;
        const float FovReadbackTolerance = 0.01f;

        // The fov a call asked for: NaN when it asked for none, else the error that refuses it.
        // Refused, never clamped: a lens other than the one asked for frames a different shot.
        static JSONNode ParseFov(JSONNode args, out float fov)
        {
            fov = float.NaN;
            JSONNode n = args == null ? null : args["fov"];
            if (!Supplied(n) || n.Value == "") return null;
            float v;
            if (!float.TryParse(n.Value, System.Globalization.NumberStyles.Float,
                                System.Globalization.CultureInfo.InvariantCulture, out v)
                || !Finite(v) || v < MinFovDeg || v > MaxFovDeg)
                return Err("bad_request", "fov is the vertical field of view in degrees, "
                    + "1 to 120; got '" + n.Value + "'");
            fov = v;
            return null;
        }

        // Set the desktop view's fov through VaM's OWN setting, then verify it by effect: what the
        // camera renders at. Writing Camera.fieldOfView directly would be undone by VaM the next
        // time its world UI closes (SyncMonitorCameraFOV re-applies the setting); the setting also
        // keeps VaM's own slider honest. Returns null when the camera renders at `fov`.
        JSONNode ApplyFov(float fov)
        {
            var sc = SuperController.singleton;
            EnsureFovSnapshot();
            float before = sc.monitorCameraFOV;
            WidenFovSlider(fov);
            if (Mathf.Abs(before - fov) <= FovReadbackTolerance
                && Mathf.Abs(sc.MonitorCenterCamera.fieldOfView - fov) > FovReadbackTolerance)
            {
                // The setting already reads `fov` but the camera does not (something else wrote
                // it). VaM's setter returns early on an unchanged value and SyncMonitorCameraFOV is
                // private, so step off the value and back -- both through VaM's setter -- and VaM
                // re-syncs its own camera.
                float step = fov + 1f <= MaxFovDeg ? fov + 1f : fov - 1f;
                WidenFovSlider(step);
                sc.monitorCameraFOV = step;
            }
            sc.monitorCameraFOV = fov;
            float got = sc.MonitorCenterCamera.fieldOfView;
            if (Mathf.Abs(got - fov) <= FovReadbackTolerance)
            {
                _fovLeft = fov;
                return null;
            }
            UndoFov(before);   // never leave a setting the camera is not showing
            var c = new JSONClass();
            c["fov"] = FloatNode(got);
            c["fovRequested"] = FloatNode(fov);
            return Err("readback_mismatch", "VaM did not apply the field of view (asked "
                + fov + ", the camera renders at " + got + "); the setting is put back and the "
                + "camera did not move", c);
        }

        // VaM's setter moves its FOV slider, and the slider's onValueChanged calls the setter back
        // (InitUI wiring, IL). A Unity slider clamps to its range, so a value outside the prefab's
        // range would come back clamped. The range is widened, for this session only (UI state, never
        // saved), to take the asked value -- the setting itself takes any float.
        static void WidenFovSlider(float v)
        {
            var sl = SuperController.singleton.monitorCameraFOVSlider;
            if (sl == null) return;
            if (sl.minValue > v) sl.minValue = v;
            if (sl.maxValue < v) sl.maxValue = v;
        }

        // A whole-degree slider ROUNDS what the setter hands it (the same loop), so a fractional fov
        // would come back changed: refused with the value that would work. Null when it is fine.
        static JSONNode CheckFovAgainstSlider(float fov)
        {
            var sl = SuperController.singleton.monitorCameraFOVSlider;
            if (sl == null || !sl.wholeNumbers) return null;
            float whole = (float)Math.Round(fov);
            if (Mathf.Abs(fov - whole) < 1e-4f) return null;
            return Err("bad_request", "VaM's FOV slider takes whole degrees, and VaM writes "
                + "the setting through it; ask for " + whole);
        }

        // Put back the fov a call set before it failed, and mark where the rig is: nothing moved,
        // so a later flight by the user must still read as the user taking over.
        void UndoFov(float before)
        {
            SuperController.singleton.monitorCameraFOV = before;
            _fovLeft = before;
            RememberWhereWeLeftTheRig();
        }

        // Every move says which lens it was scored and fitted through: the read-back.
        static void ReportFov(JSONClass rep, float requested)
        {
            rep["fov"] = FloatNode(SuperController.singleton.MonitorCenterCamera.fieldOfView);
            if (!float.IsNaN(requested)) rep["fovRequested"] = FloatNode(requested);
        }

        JSONNode ResetView()
        {
            var content = new JSONClass();
            content["fovRestored"].AsBool = RestoreFov();
            // F7: reported only when a dof move ran in this displacement (C-40: otherwise the
            // user's focus is not ours to mention or touch).
            JSONNode dofBack = RestoreDof();
            if (dofBack != null) content["dofRestored"] = dofBack;
            content["fov"] = FloatNode(SuperController.singleton.MonitorCenterCamera.fieldOfView);
            if (!_viewSnapshotTaken)
            {
                content["restored"].AsBool = false;
                content["reason"] = "nothing to restore: the view is already where the user had it "
                    + "(or was never moved)";
                return Ok(content);
            }
            var sc = SuperController.singleton;
            var cam = sc.MonitorCenterCamera.transform;
            var rig = sc.navigationRig;
            bool finite = true;
            for (int i = 0; i < 2; i++)
            {
                Vector3 delta = _viewPos - cam.position;
                if (!Finite(delta)) { finite = false; break; }
                rig.position += delta;
            }
            cam.rotation = _viewRot;
            float drift = (cam.position - _viewPos).magnitude;
            content["driftMeters"].AsFloat = drift;
            if (!finite || !(drift < ResetConvergedM))
            {
                // Keep the snapshot: a later reset can still try to reach the user's view. WE moved
                // the rig, so note where: otherwise the next op reads our move as the user taking
                // over and snapshots this half-way view in place of theirs.
                RememberWhereWeLeftTheRig();
                content["restored"].AsBool = false;
                content["reason"] = "the view did not come back (" + drift + " m off); the user's "
                    + "view is kept for the next reset";
                return Ok(content);
            }
            _viewSnapshotTaken = false;   // the user has their view back: the next move snapshots anew
            _rigLeftValid = false;
            content["restored"].AsBool = true;
            return Ok(content);
        }

        // Place by moving the navigationRig and converging on the requested camera pose via READ-BACK.
        // Two iterations converge when the camera rides the rig rigidly; the residual is REPORTED so
        // a build where it does not converge is caught rather than silently mis-framed.
        float PlaceCameraViaRig(Vector3 pos, Vector3 lookAt)
        {
            var sc = SuperController.singleton;
            var cam = sc.MonitorCenterCamera.transform;
            var rig = sc.navigationRig;
            for (int i = 0; i < 2; i++)
            {
                Vector3 cur = cam.position;
                Vector3 delta = pos - cur;
                if (!Finite(delta)) break;
                rig.position += delta;
            }
            Vector3 dir = lookAt - pos;
            if (dir.sqrMagnitude > 1e-8f && Finite(dir))
            {
                Vector3 d = dir.normalized;
                // C-30: only EXACTLY straight down (or up) makes world up parallel to the view and
                // LookRotation degenerate (a `place` overhead); the frame top then points along world
                // +Z. Review I5: any pitch the angles allow (|pitch| <= 89) keeps world up, so the
                // image agrees with CameraBasis and does not flip between 87 and 88 degrees.
                Vector3 upHint = d.x * d.x + d.z * d.z < 1e-6f ? new Vector3(0f, 0f, 1f) : Vector3.up;
                cam.rotation = Quaternion.LookRotation(d, upHint);
            }
            RememberWhereWeLeftTheRig();
            return (cam.position - pos).magnitude;   // achieved-vs-requested drift
        }

        // P7-14: SphereCast FROM the focus OUT toward the camera -- a spring-arm. The first obstacle met
        // is the one nearest the SUBJECT, so a camera stopped just short of it has nothing between it and
        // the subject. Casting the other way (camera -> focus, the original) found the obstacle nearest
        // the CAMERA and parked the camera on its near face: live 2026-10-09/13 that left the camera on
        // the OUTSIDE of the locker-room wall, and in front of a cube standing before the subject --
        // pulled in, and still 0/4 visible both times. Returns true when an obstacle is in the way, with
        // its distance FROM THE FOCUS (the sphere's centre where it first touches).
        bool SpringArm(Vector3 focus, Vector3 camPos, float radius, List<Atom> subjects,
                       out float clearDistFromFocus, out string blockerName, out string blockerAtom)
        {
            clearDistFromFocus = 0f; blockerName = null; blockerAtom = null;
            Vector3 delta = camPos - focus;
            float dist = delta.magnitude;
            if (dist < 1e-4f) return false;
            Vector3 dir = delta / dist;
            // The sweep stops a radius SHORT of the camera: the sphere's leading edge then reaches the
            // camera exactly, so a wall just BEHIND the camera is never touched -- and never blamed.
            float sweep = dist > radius ? dist - radius : dist;
            int n;
            RaycastHit[] hits = CastAll(true, focus, radius, dir, sweep, out n);
            int k = NearestCounted(hits, n, subjects, true);
            Collider hitCol = k >= 0 ? hits[k].collider : null;
            float hitDist = k >= 0 ? hits[k].distance : float.MaxValue;

            // A non-subject the sphere STARTS in is reported once, at distance 0, and never again, so
            // NearestCounted skips it -- and a wall within a radius of the focus, standing between
            // subject and camera, would vanish. A radius-0 ray along the arm finds its real distance
            // when it is AHEAD; when it is behind the subject (her back on the wall) the ray meets
            // nothing. Read before the ray: CastAll reuses the same buffer.
            bool startsInObstacle = false;
            for (int i = 0; i < n && !startsInObstacle; i++)
            {
                if (hits[i].distance > 0f) continue;
                Atom o = AtomOf(hits[i].collider);
                if (!InSubjects(o, subjects) && !InSubjects(o, _camIgnore)) startsInObstacle = true;
            }
            if (startsInObstacle)
            {
                int rn;
                RaycastHit[] ray = CastAll(false, focus, 0f, dir, dist, out rn);
                int rk = NearestCounted(ray, rn, subjects, true);
                // A ray reports the SURFACE; the sweep reports the sphere's CENTRE at contact, a
                // radius short of it. Convert, so both keep the camera the same 2r off the obstacle.
                float rayAsSweep = rk >= 0 ? ray[rk].distance - radius : float.MaxValue;
                if (rk >= 0 && rayAsSweep < hitDist)
                {
                    hitCol = ray[rk].collider;
                    hitDist = rayAsSweep;
                }
            }
            if (hitDist == float.MaxValue) return false;   // nothing between => clear
            Atom owner = AtomOf(hitCol);
            blockerName = hitCol != null ? hitCol.name : "?";
            // P3-32: WHOSE collider, not just which one. A collider called "control" is the root
            // control of SOME atom, and the caller cannot tell from that name whether it is a wall
            // or the very subject they meant to frame. Naming the owning atom turns an unexplained
            // pull-in into a self-diagnosing one -- measured 2026-07-28, where `blockedBy:"control"`
            // was the Person itself because `subjects` had not been passed at all.
            blockerAtom = owner != null ? owner.uid : null;
            clearDistFromFocus = hitDist;
            return true;
        }

        // Is the camera INSIDE geometry? A spring-arm alone cannot tell -- a camera buried in a wall
        // casts out of it and reports "clear" while rendering the wall's interior.
        // G-040: also says WHICH atom and collider it is inside, so a move it causes names its cause.
        bool EmbeddedAt(Vector3 p, float radius, List<Atom> subjects, out string atom,
                        out string collider)
        {
            atom = null;
            collider = null;
            int n = Physics.OverlapSphereNonAlloc(p, radius, _overlap, Physics.DefaultRaycastLayers,
                                                  QueryTriggerInteraction.Ignore);
            if (n >= _overlap.Length) _castSaturated = true;
            for (int i = 0; i < n; i++)
            {
                Atom owner = AtomOf(_overlap[i]);
                if (InSubjects(owner, subjects) || InSubjects(owner, _camIgnore)) continue;
                atom = owner != null ? owner.uid : null;
                collider = _overlap[i] != null ? _overlap[i].name : null;
                return true;
            }
            return false;
        }

        // ---- G-040: the per-op placement rules (findings 1 and 4) ---------------------------------
        //
        // `avoid`: may the bridge MOVE the camera off the pose the call computed, to see past an
        // obstacle (the pull-in, the embedded escape, the ceiling clamp)? One meaning on every move
        // mode; true by default on place / orbit / frame / view-set, false on pov and scene-camera (a
        // fixed vantage moved off its pose is no longer that vantage -- live, a WindowCamera pulled 1 m
        // forward captured a blank frame). Per op, like _camIgnore: set by CameraOpCore, re-applied by a
        // capture routine around each placement, reset when the op returns.
        bool _camAvoid = true;
        // scene-camera with no aim of its own: the WindowCamera's rotation, roll included.
        bool _camExactRot;
        Quaternion _camRot;

        void ResetPlaceRules()
        {
            // CameraOpCore sets _camAvoid on every move before anything is placed, so this reset is
            // a belt: no test can see it (an equivalent mutant), and it is kept so a future caller
            // of PlaceAndReport outside CameraOpCore starts from the default. _camExactRot is set
            // only by a vantage, so ITS reset is what keeps a later place from taking a scene
            // camera's rotation (pinned: CameraExactTests).
            _camAvoid = true;
            _camExactRot = false;
        }

        const float AdjustedEpsilonM = 1e-4f;   // placed vs requested (G-10: never Approximately)

        // G-040 finding 2: a ceiling over the camera. Never a subject's collider, nor a Person's (a
        // person is never a ceiling). Two cases, each where only it can be seen (review I2: a probe
        // that took the first surface above the aim lowered a camera under a counter it stood over):
        //  (a) TOUCHING: any collider within 2r ABOVE the camera, in its own column -- the camera is
        //      up against a ceiling or among its fixtures. Ignored atoms count.
        //  (b) ABOVE IT: the camera stands over a surface the spring-arm cannot see because its atom
        //      is IGNORED (a room whose one-sided walls are ignored). Counted only when the same atom
        //      also spans the AIM's column within CeilingSpanM of that height: a ceiling covers the
        //      subject too, a counter or locker top under the camera does not. A non-ignored surface
        //      between the aim and the camera already stops the spring-arm.
        // Only a camera standing above the aim is probed. Returns the height of the lowest such
        // surface.
        const float CeilingSpanM = 0.3f;

        bool CeilingOver(Vector3 cam, Vector3 aim, float radius, List<Atom> subjects,
                         out float ceilingY, out string atom, out string collider)
        {
            ceilingY = 0f; atom = null; collider = null;
            float rise = cam.y - aim.y;
            if (!(rise > AdjustedEpsilonM)) return false;
            var camColumn = new Vector3(cam.x, aim.y, cam.z);
            float top = rise + 2f * radius;
            int n;
            RaycastHit[] hits = CastAll(false, camColumn, 0f, Vector3.up, top, out n);
            // Copied: the aim-column cast below reuses the same buffer.
            var found = new List<KeyValuePair<float, Collider>>();
            for (int i = 0; i < n; i++)
            {
                if (hits[i].distance <= 0f || hits[i].distance > top) continue;
                Atom owner = AtomOf(hits[i].collider);
                if (InSubjects(owner, subjects)) continue;
                if (owner != null && owner.type == "Person") continue;
                bool touching = hits[i].distance >= rise;
                if (!touching && !InSubjects(owner, _camIgnore)) continue;
                found.Add(new KeyValuePair<float, Collider>(hits[i].distance, hits[i].collider));
            }
            float nearest = float.MaxValue;
            Collider best = null;
            for (int i = 0; i < found.Count; i++)
            {
                float d = found[i].Key;
                if (d >= nearest) continue;
                if (d < rise && !SpansAim(aim, top, AtomOf(found[i].Value), aim.y + d, subjects))
                    continue;
                nearest = d;
                best = found[i].Value;
            }
            if (best == null) return false;
            Atom o = AtomOf(best);
            atom = o != null ? o.uid : null;
            collider = best.name;
            ceilingY = camColumn.y + nearest;
            return true;
        }

        // Does `owner` stand over the aim within CeilingSpanM of height `y`?
        bool SpansAim(Vector3 aim, float top, Atom owner, float y, List<Atom> subjects)
        {
            if (owner == null) return false;
            int n;
            RaycastHit[] hits = CastAll(false, aim, 0f, Vector3.up, top, out n);
            for (int i = 0; i < n; i++)
            {
                if (hits[i].distance <= 0f || AtomOf(hits[i].collider) != owner) continue;
                if (Mathf.Abs(aim.y + hits[i].distance - y) <= CeilingSpanM) return true;
            }
            return false;
        }

        static JSONClass Adjustment(string reason, string atom, string collider, float movedM)
        {
            var a = new JSONClass();
            a["reason"] = reason;
            if (!string.IsNullOrEmpty(atom)) a["atom"] = atom;
            if (!string.IsNullOrEmpty(collider)) a["collider"] = collider;
            a["movedM"].AsFloat = movedM;
            return a;
        }

        // The ground-truth "can the camera actually SEE this point" test: inside the frustum AND with
        // an unobstructed line of sight. Placement alone proves nothing.
        bool PointVisible(Camera cam, Vector3 p, List<Atom> subjects, out bool inFrame,
                          out string blockerAtom, out string throughIgnored)
        {
            blockerAtom = null;
            throughIgnored = null;
            Vector3 vp = cam.WorldToViewportPoint(p);
            // C-19 (reference lesson): a point at 0.98 with the scalp actually cut read as in frame;
            // a point counts only inside a 3% margin from every edge.
            inFrame = vp.z > 0f && vp.x >= InFrameMargin && vp.x <= 1f - InFrameMargin
                && vp.y >= InFrameMargin && vp.y <= 1f - InFrameMargin;
            if (!inFrame) return false;
            Vector3 from = cam.transform.position;
            Vector3 delta = p - from;
            if (delta.sqrMagnitude < 1e-6f) return true;
            int n;
            RaycastHit[] hits = CastAll(false, from, 0f, delta.normalized, delta.magnitude, out n);
            int k = NearestCounted(hits, n, subjects, false);
            if (k >= 0 && !InSubjects(AtomOf(hits[k].collider), subjects))
            {
                // P3-32 again, and this is the half a caller actually reads: "0 of 2 visible" with
                // no named blocker is an observation nobody can act on.
                Atom blocker = AtomOf(hits[k].collider);
                blockerAtom = blocker != null ? blocker.uid : null;
                return false;
            }
            // Part 2 (L4): visible -- but did an IGNORED atom's collider stand in front of what was
            // seen? Then the render may well show that atom (a locker baked into the room), and the
            // caller asked for exactly that trade-off; say so per point.
            float seenAt = k >= 0 ? hits[k].distance : delta.magnitude;
            for (int i = 0; i < n && _camIgnore.Count > 0; i++)
            {
                if (hits[i].distance >= seenAt) continue;
                Atom o = AtomOf(hits[i].collider);
                if (o != null && !InSubjects(o, subjects) && InSubjects(o, _camIgnore))
                {
                    throughIgnored = o.uid;
                    break;
                }
            }
            return true;
        }

        // op=camera. Mode `place` for now (orbit/frame/view-set layer on next). Always returns a
        // VISIBILITY report: the useful answer is "can it see the subject", not "did the setter run".
        // Yaw sweep for a CLEAR angle. Ported from the sibling's TryAutoSearch including the
        // properties that make it safe rather than merely clever: SEED with the original result so a
        // search can never downgrade a shot, break immediately on a fully-clear angle, keep only
        // STRICTLY-better partials otherwise, and RE-PLACE the winner at the end so the camera
        // actually matches the report returned (a report describing a pose the camera is not in
        // would be worse than no search at all).
        static readonly float[] SearchSteps =
            { 30f, -30f, 60f, -60f, 90f, -90f, 120f, -120f, 150f, -150f, 180f };

        JSONClass AutoSearchYaw(Vector3 focus, float yaw, float pitch, float dist, float radius,
                                List<Atom> subjects, List<Vector3> keys, JSONClass seed,
                                List<string> names = null)
        {
            return AutoSearchYaw(yaw, seed, y => PlaceAndReport(OrbitPosition(focus, y, pitch, dist),
                                                                focus, radius, subjects, keys, names));
        }

        // The search itself, over HOW a yaw is placed: a fixed orbit above, or (G-033) a subject
        // shot refitted at each candidate yaw, whose aim and kept points depend on the yaw.
        JSONClass AutoSearchYaw(float yaw, JSONClass seed, Func<float, JSONClass> placeAt)
        {
            JSONClass best = seed;
            int bestVisible = seed["visibleKeyPoints"].AsInt;
            float bestYaw = yaw;
            float lastPlacedYaw = yaw;
            for (int i = 0; i < SearchSteps.Length; i++)
            {
                float y = yaw + SearchSteps[i];
                JSONClass r = placeAt(y);
                if (!r["ok"].AsBool) continue;
                lastPlacedYaw = y;
                int good = r["visibleKeyPoints"].AsInt;
                if (r["allVisible"].AsBool) { best = r; bestYaw = y; break; }
                if (good > bestVisible) { bestVisible = good; best = r; bestYaw = y; }
            }
            JSONClass finalRep = placeAt(bestYaw);
            if (!finalRep["ok"].AsBool)
            {
                // The re-placement failed: the camera is where the LAST candidate put it, not where
                // `best` describes. Say so rather than report a pose the camera is not in.
                best["searchFinalPlacementFailed"].AsBool = true;
                best["cameraLeftAtYaw"].AsFloat = lastPlacedYaw;
                return best;
            }
            finalRep["yaw"].AsFloat = bestYaw;
            finalRep["autoSearched"].AsBool = true;
            return finalRep;
        }

        // Default coverage set. Named angles beat raw yaw numbers for an agent: "back" is a
        // recognisable intent, 180 is a magic number someone has to decode.
        static readonly string[] DefaultAngles = { "front", "left", "right", "back" };

        internal const string UnknownAngle = "unknown angle name";
        internal const string PoleAngle = "angle pitch must be within -89 and 89";
        const float MaxAnglePitch = 89f;   // the camera basis degenerates at the pole

        /// <summary>
        /// G-033 F1: an angle name to (yaw, pitch). The compass names keep the call's pitch; the
        /// named heights (high, top, low -- the reference engine's) carry their own; "yaw" and
        /// "yaw/pitch" are invariant-culture numbers. Null on success, else the row's error.
        /// </summary>
        static string AngleFor(string name, float callPitch, out float yaw, out float pitch)
        {
            pitch = callPitch;
            yaw = 0f;
            switch ((name ?? "").ToLowerInvariant())
            {
                case "front": return null;
                case "right": yaw = 90f; return null;
                case "back": yaw = 180f; return null;
                case "left": yaw = 270f; return null;
                case "front-left": yaw = 315f; return null;
                case "front-right": yaw = 45f; return null;
                case "back-left": yaw = 225f; return null;
                case "back-right": yaw = 135f; return null;
                case "high": pitch = 22f; return null;
                case "top": pitch = 72f; return null;
                case "low": pitch = -15f; return null;
            }
            string[] parts = (name ?? "").Split('/');
            if (parts.Length > 2 || !ParseAngleNumber(parts[0], out yaw)) { yaw = 0f; return UnknownAngle; }
            if (parts.Length == 2)
            {
                if (!ParseAngleNumber(parts[1], out pitch)) { yaw = 0f; pitch = callPitch; return UnknownAngle; }
                if (pitch < -MaxAnglePitch || pitch > MaxAnglePitch) return PoleAngle;
            }
            return null;
        }

        static bool ParseAngleNumber(string s, out float v)
        {
            return float.TryParse(s, System.Globalization.NumberStyles.Float,
                                  System.Globalization.CultureInfo.InvariantCulture, out v)
                && Finite(v);
        }

        /// <summary>A file-name suffix for an angle: "/" would be a directory, so every character
        /// outside [A-Za-z0-9._-] becomes "_" ("45/10" -> "45_10").</summary>
        static string AngleFileName(string name)
        {
            var sb = new System.Text.StringBuilder(name.Length);
            for (int i = 0; i < name.Length; i++)
            {
                char ch = name[i];
                bool ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9')
                    || ch == '.' || ch == '_' || ch == '-';
                sb.Append(ok ? ch : '_');
            }
            return sb.ToString();
        }

        // FIT the given key points into the frustum: compute the distance at which the points'
        // extent subtends the vertical FOV, with margin. Framing by a hand-picked distance is how a
        // shot ends up cropping a head or leaving the subject a speck -- the distance has to come
        // from the geometry.
        //
        // The extent is measured PERPENDICULAR to the view direction (a camera-aligned bound), not
        // as a world-axis bounding box: a world box over-estimates whenever the subject is not axis
        // aligned, which silently pushes the camera too far back.
        static float FitDistance(List<Vector3> pts, Vector3 focus, float yawDeg, float pitchDeg,
                                 float vFovDeg, float margin)
        {
            if (pts == null || pts.Count == 0) return 1.6f;
            Vector3 right, up;
            CameraBasis(yawDeg, pitchDeg, out right, out up);

            float maxPerp = 0f;
            for (int i = 0; i < pts.Count; i++)
            {
                Vector3 d = pts[i] - focus;
                float h = Mathf.Abs(Vector3.Dot(d, right));
                float v = Mathf.Abs(Vector3.Dot(d, up));
                if (h > maxPerp) maxPerp = h;
                if (v > maxPerp) maxPerp = v;
            }
            if (margin <= 0f) margin = 1.25f;
            float half = Mathf.Max(maxPerp * margin, 0.12f);   // never collapse onto a single point
            float halfFov = Mathf.Max(vFovDeg, 5f) * 0.5f * Mathf.Deg2Rad;
            float t = Mathf.Tan(halfFov);
            if (t < 1e-4f) t = 1e-4f;
            return Mathf.Max(half / t, MinFocusDistance);
        }

        // Subject-relative orbit in the WORLD frame. The sibling proved `control.forward` unusable as
        // a facing source, so world-yaw is the default rather than a body-relative guess.
        static Vector3 OrbitPosition(Vector3 focus, float yawDeg, float pitchDeg, float dist)
        {
            float yaw = yawDeg * Mathf.Deg2Rad;
            float pitch = pitchDeg * Mathf.Deg2Rad;
            float horiz = Mathf.Cos(pitch) * dist;
            var v = new Vector3();
            v.x = focus.x + Mathf.Sin(yaw) * horiz;
            v.y = focus.y + Mathf.Sin(pitch) * dist;
            v.z = focus.z + Mathf.Cos(yaw) * horiz;
            return v;
        }

        // Place (handling occlusion) and report visibility. Shared by every mode, so a searched angle
        // is scored by exactly the same rules as a directly-placed one.
        JSONClass PlaceAndReport(Vector3 pos, Vector3 lookAt, float radius, List<Atom> subjects,
                                 List<Vector3> keys, List<string> names = null)
        {
            var sc = SuperController.singleton;
            Vector3 finalPos = pos;
            string blocker = null;
            string blockerAtom = null;
            bool pulledIn = false;
            bool noClearShot = false;
            // G-040 finding 4: every move off `pos` is listed here with its cause.
            var adjustments = new JSONArray();
            string armCollider = null;

            float clearFromFocus;
            if (SpringArm(lookAt, pos, radius, subjects, out clearFromFocus, out blocker,
                          out blockerAtom))
            {
                Vector3 back = pos - lookAt;
                float len = back.magnitude;
                float want = clearFromFocus - radius;
                armCollider = blocker;
                if (!_camAvoid)
                {
                    // avoid:false -- the line from the aim is blocked and the camera stays where it
                    // was asked to stand: the same "no clear shot" a pull-in that cannot help gives.
                    noClearShot = true;
                }
                else if (want < MinFocusDistance)
                {
                    // Too close to the subject for a camera to fit between them: nowhere on this line
                    // sees her. Pulling in cannot help -- parked at the minimum the camera straddled
                    // the obstacle and the escape below pushed it out the far side -- so it is NOT
                    // pulled in, and the reply says why the shot is blocked. (A requested position
                    // inside geometry still gets the embedded escape below, as any unmoved camera does.)
                    // The `<` boundary itself is not pinned by a test: want and MinFocusDistance are
                    // non-representable floats there, so `<` vs `<=` would test rounding, not behaviour.
                    noClearShot = true;
                }
                else if (len > 1e-4f)
                {
                    Vector3 cand = lookAt + back / len * Mathf.Min(len, want);
                    // Review M4: a move under the epsilon is no move, so it is neither made nor
                    // listed -- `adjusted` and `adjustments` cannot disagree. Written as !(<=) so a
                    // NaN candidate still moves, and is refused below as not finite.
                    if (!(Vector3.Distance(pos, cand) <= AdjustedEpsilonM))
                    {
                        finalPos = cand;
                        pulledIn = true;
                        adjustments.Add(Adjustment("occlusion", blockerAtom, armCollider,
                                                   Vector3.Distance(pos, finalPos)));
                    }
                }
            }
            // The embedded-camera escape moves AWAY from the subject. After a pull-in that is straight
            // back toward the obstacle just cleared, and the pull-in is already clear of everything
            // the sweep met -- so it applies only to an unmoved camera.
            string inAtom, inCollider;
            if (_camAvoid && !pulledIn && EmbeddedAt(finalPos, radius, subjects, out inAtom, out inCollider))
            {
                Vector3 back = finalPos - lookAt;
                if (back.sqrMagnitude > 1e-6f && radius * 2f > AdjustedEpsilonM)
                {
                    Vector3 was = finalPos;
                    finalPos = finalPos + back.normalized * (radius * 2f);
                    adjustments.Add(Adjustment("embedded", inAtom, inCollider,
                                               Vector3.Distance(was, finalPos)));
                }
            }
            // G-040 finding 2: keep an in-room camera under the ceiling. Moved ALONG the aim line (the
            // view's yaw and pitch kept: `top` stays 72 degrees) to the spring-arm's 2r clearance; with
            // avoid:false, or no room for that above the aim, it stays and says aboveCeiling.
            bool aboveCeiling = false;
            string ceilingAtom = null;
            float ceilY;
            string ceilAtom, ceilCollider;
            if (Finite(finalPos)
                && CeilingOver(finalPos, lookAt, radius, subjects, out ceilY, out ceilAtom, out ceilCollider))
            {
                bool lowered = false;
                float target = ceilY - 2f * radius;
                float rise = finalPos.y - lookAt.y;
                // Already at the clearance (a hit at the probe's very end): nothing to say or do.
                bool clear = finalPos.y - target <= AdjustedEpsilonM;
                if (clear) lowered = true;
                else if (_camAvoid && target > lookAt.y)
                {
                    Vector3 cand = lookAt + (finalPos - lookAt) * ((target - lookAt.y) / rise);
                    if (Finite(cand) && (cand - lookAt).magnitude >= MinFocusDistance)
                    {
                        JSONClass adj = Adjustment("ceiling", ceilAtom, ceilCollider,
                                                   Vector3.Distance(finalPos, cand));
                        adj["ceilingY"].AsFloat = ceilY;
                        adjustments.Add(adj);
                        finalPos = cand;
                        lowered = true;
                    }
                }
                if (!lowered)
                {
                    aboveCeiling = true;
                    ceilingAtom = ceilAtom;
                }
            }
            // Where the camera ENDED: still inside geometry (an escape that did not clear it, or
            // avoid:false), the render may show the inside of a wall.
            string endAtom = null, endCollider;
            bool embeddedEnd = Finite(finalPos)
                && EmbeddedAt(finalPos, radius, subjects, out endAtom, out endCollider);

            var content = new JSONClass();
            if (!Finite(finalPos))
            {
                content["ok"].AsBool = false;
                content["visibleKeyPoints"].AsInt = 0;
                content["totalKeyPoints"].AsInt = keys != null ? keys.Count : 0;
                return content;
            }

            EnsureViewSnapshot();   // before the FIRST move, never after

            // Measure at the CANONICAL viewpoint, which is the one a capture will render from. Without
            // this, placement and visibility are computed through VaM's UI-open rig offset and a clean
            // capture silently renders from somewhere else.
            float rigPrevX = NormalizeMonitorRig();
            float drift;
            var report = new JSONArray();
            int visible = 0, total = 0, throughIgnoredCount = 0;
            string throughIgnoredAtom = null;
            var camComp = sc.MonitorCenterCamera;
            Vector3 forCapture;
            try
            {
                drift = PlaceCameraViaRig(finalPos, lookAt);
                // G-040: a scene camera with no aim of its own keeps its rotation, roll included.
                // Every adjustment moves along its aim line, so the rotation stays right.
                if (_camExactRot) sc.MonitorCenterCamera.transform.rotation = _camRot;
                camComp = sc.MonitorCenterCamera;
                // Where a capture renders from: the canonical rig, before the user's HUD offset is
                // put back below.
                forCapture = camComp.transform.position;

                if (keys != null)
                {
                    for (int i = 0; i < keys.Count; i++)
                    {
                        total++;
                        bool inFrame;
                        string keyBlocker, through;
                        bool vis = PointVisible(camComp, keys[i], subjects, out inFrame,
                                                out keyBlocker, out through);
                        if (vis) visible++;
                        if (through != null)
                        {
                            throughIgnoredCount++;
                            if (throughIgnoredAtom == null) throughIgnoredAtom = through;
                        }
                        var n = new JSONClass();
                        // G-033: a subject shot names each point (a body part, or "headroom").
                        if (names != null && i < names.Count) n["part"] = names[i];
                        n["point"] = VecNode(keys[i]);
                        n["inFrame"].AsBool = inFrame;
                        n["visible"].AsBool = vis;
                        if (keyBlocker != null) n["blockedByAtom"] = keyBlocker;
                        if (through != null) n["throughIgnored"] = through;
                        report.Add(n);
                    }
                }
            }
            finally { RestoreMonitorRig(rigPrevX); }

            // The cast met something, but the shot sees the subject anyway (a thin pole near the
            // axis): the per-point report is the ground truth, so the verdict is withdrawn.
            if (noClearShot && visible > 0) noClearShot = false;
            content["ok"].AsBool = true;
            content["requested"] = VecNode(pos);
            content["placed"] = VecNode(finalPos);
            // Task 13 follow-up (live: requested x 0, achieved x 0.15, driftMeters 0): the drift is
            // measured at the canonical rig, and the user's view then gets VaM's HUD offset back (an
            // offset along the navigation rig's local X, which need not be the camera's right). Both
            // are said: 'achieved' is the live camera, 'achievedCanonical' the canonical position
            // (screenshots and view-set captures render from it; a zoom shot renders from the live
            // view), 'hudOffsetMeters' the distance between them.
            content["achieved"] = VecNode(camComp.transform.position);
            content["achievedCanonical"] = VecNode(forCapture);
            content["hudOffsetMeters"].AsFloat = Vector3.Distance(camComp.transform.position, forCapture);
            content["driftMeters"].AsFloat = drift;
            content["placeMethod"] = "rig";
            content["pulledInForOcclusion"].AsBool = pulledIn;
            // G-040 finding 4: the effective rule, and every move off `requested` with its cause.
            content["avoid"].AsBool = _camAvoid;
            content["adjusted"].AsBool = Vector3.Distance(pos, finalPos) > AdjustedEpsilonM;
            content["adjustments"] = adjustments;
            content["embedded"].AsBool = embeddedEnd;
            if (embeddedEnd && endAtom != null) content["embeddedInAtom"] = endAtom;
            content["aboveCeiling"].AsBool = aboveCeiling;
            if (aboveCeiling && ceilingAtom != null) content["ceilingAtom"] = ceilingAtom;
            content["noClearShot"].AsBool = noClearShot;
            if (blocker != null) content["blockedBy"] = blocker;
            if (blockerAtom != null) content["blockedByAtom"] = blockerAtom;
            content["visibleKeyPoints"].AsInt = visible;
            content["totalKeyPoints"].AsInt = total;
            content["allVisible"].AsBool = total > 0 && visible == total;
            content["visibleThroughIgnored"].AsInt = throughIgnoredCount;
            if (throughIgnoredCount > 0)
                content["ignoreHint"] = throughIgnoredCount + " visible key point(s) are seen only "
                    + "past ignored atom '" + throughIgnoredAtom + "' (first of them): its colliders "
                    + "stand in front of them, so the render may show it there (a solid prop baked "
                    + "into a room); check the image, or drop it from ignore";
            content["keyPoints"] = report;
            content["castSaturated"].AsBool = _castSaturated;
            // Observable, so a caller can tell whether VaM's UI-open offset was in play at all. Zero
            // means the rig was already canonical and nothing had to be normalised.
            content["monitorRigOffsetNormalized"].AsFloat = rigPrevX;
            return content;
        }

        JSONNode CameraOp(JSONNode args, string requestId)
        {
            try { return CameraOpCore(args, requestId); }
            finally
            {
                _camIgnore.Clear();   // per op: never leak one call's ignore list into the next
                ResetPlaceRules();    // ... nor its avoid / exact rotation (G-040)
            }
        }

        // P8-05: a view-set capture shares the burst's bound -- its frames sit side by side too.
        const int MaxViewSetCaptures = MaxBurstFrames;
        internal const int MaxViewSetAngles = 24;

        JSONNode CameraOpCore(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            var camT = sc.MonitorCenterCamera;
            if (camT == null) return Err("indeterminate", "MonitorCenterCamera unavailable");

            string mode = (args["mode"].Value ?? "place").ToLowerInvariant();
            // P8-05 review I2. A view-set capture places the camera over several frames. Any other
            // move in between would be saved under the next angle's label and then overridden, so
            // it is refused; a `reset` -- which the hub sends when it stops waiting (timeout, hard
            // stop) -- STOPS the capture, which then restores the view once its own rig and UI
            // restore has run. Reading the pose is harmless and allowed.
            if (_viewSetCapturing && mode != "get")
            {
                if (mode != "reset")
                    return Err("queue_full",
                        "a view-set capture is placing the camera; retry when it completes");
                _viewSetAbort = true;
                var deferred = new JSONClass();
                deferred["restored"].AsBool = false;
                deferred["deferred"].AsBool = true;
                deferred["reason"] = "a view-set capture was running: it stops at its next frame "
                    + "and restores the view itself";
                return Ok(deferred);
            }
            if ((mode == "reset" || mode == "get") && Supplied(args["fov"]) && args["fov"].Value != "")
                return Err("bad_request", "'fov' is set by a move (place, orbit, frame, "
                    + "view-set); get reports the current fov and reset puts the user's back");
            // G-033: the framing arguments shape a MOVE; get and reset take none of them.
            if (mode == "reset" || mode == "get")
            {
                JSONNode framingErr = RefuseFramingArgs(args, mode);
                if (framingErr == null && mode == "reset" && Given(args, "subject"))
                    framingErr = Err("bad_request", "'subject' frames a move, or reports a "
                        + "pose relative to it on get; reset takes none");
                // A capture would be silently skipped, and the caller would wait for an image.
                if (framingErr == null && Given(args, "path"))
                    framingErr = Err("bad_request", "'path' captures a move (place, orbit, "
                        + "frame, view-set); " + mode + " moves nothing to capture -- use "
                        + "vam_core_capture (mode view) for the current view");
                if (framingErr != null) return framingErr;
            }
            if (mode == "reset") return ResetView();
            if (mode == "get") return CameraGet(args);
            if (mode != "place" && mode != "orbit" && mode != "frame" && mode != "view-set"
                && mode != "pov" && mode != "scene-camera")
                return Err("item_missing", "mode must be 'get', 'place', 'orbit', 'frame', "
                    + "'view-set', 'pov', 'scene-camera' or 'reset'");
            JSONNode vantageArgErr = RefuseVantageArgs(args, mode);
            if (vantageArgErr != null) return vantageArgErr;
            // G-040: a fixed vantage reproduces its pose unless asked to avoid; every other move
            // avoids unless asked not to.
            _camAvoid = _TruthyOr(args["avoid"], !(mode == "pov" || mode == "scene-camera"));
            // F7: checked before anything moves -- a missing or disabled effect is refused.
            bool dof;
            float aperture;
            JSONNode dofErr = ParseDof(args, out dof, out aperture);
            if (dofErr != null) return dofErr;
            // G-017: checked before anything moves; applied just before the first move.
            float fovReq;
            JSONNode fovErr = ParseFov(args, out fovReq);
            if (fovErr != null) return fovErr;
            if (!float.IsNaN(fovReq) && sc.worldUIActivated)
                return Err("precondition_failed", "VaM's world UI (its on-monitor scene "
                    + "browser, wizard or Hub panel) is open, and VaM renders at 40 degrees while it "
                    + "is; close it, then set fov");
            if (!float.IsNaN(fovReq))
            {
                JSONNode sliderErr = CheckFovAgainstSlider(fovReq);
                if (sliderErr != null) return sliderErr;
            }
            // Frame and view-set fit with the lens the camera WILL render through: the one this
            // call sets, else the current one (never an assumed 40).
            float fitFov = float.IsNaN(fovReq) ? camT.fieldOfView : fovReq;
            // P8-05: `path` captures the angles of a view-set; G-033 F4: on place / orbit / frame it
            // captures the placed view, inside the call (get / reset refuse it above).
            bool capture = Supplied(args["path"]) && args["path"].Value != "";

            JSONNode lookAtNode = args["lookAt"];
            bool lookAtGiven = Supplied(lookAtNode);
            if (lookAtGiven && !(lookAtNode is JSONClass && lookAtNode.Count > 0))
                return Err("indeterminate", "lookAt must be a point {x, y, z}");
            Vector3 lookAt = Vec(lookAtNode);
            if (!Finite(lookAt))
                return Err("indeterminate", "lookAt must be finite numbers");

            var subjects = new List<Atom>();
            var dropped = new JSONArray();
            var subjNode = args["subjects"];
            if (subjNode != null && subjNode.Count > 0)
            {
                for (int i = 0; i < subjNode.Count; i++)
                {
                    var a = sc.GetAtomByUid(subjNode[i].Value);
                    if (a != null) subjects.Add(a);
                    // C-41: an unresolved uid is said (a group frame refuses it instead).
                    else dropped.Add(new JSONData(subjNode[i].Value));
                }
            }

            var ignored = new JSONArray();
            var ignoreNode = args["ignore"];
            if (Supplied(ignoreNode) && !(ignoreNode is JSONArray))
                return Err("indeterminate", "ignore must be a list of atom uids");
            if (ignoreNode != null && ignoreNode.Count > 0)
            {
                for (int i = 0; i < ignoreNode.Count; i++)
                {
                    string uid = ignoreNode[i].Value;
                    var a = sc.GetAtomByUid(uid);
                    // A typo here would silently ignore NOTHING and the shot would still read
                    // "blocked by Room" -- the exact confusion this option exists to end.
                    if (a == null)
                        return Err("item_missing", "ignore names no atom '" + uid + "'");
                    _camIgnore.Add(a);
                    ignored.Add(new JSONData(uid));
                }
            }

            float radius = args["radius"] != null && args["radius"].Value != ""
                ? args["radius"].AsFloat : DefaultCastRadius;
            if (!Finite(radius) || radius <= 0f) radius = DefaultCastRadius;

            var keys = new List<Vector3>();
            var keyNode = args["keyPoints"];
            if (keyNode != null)
            {
                for (int i = 0; i < keyNode.Count; i++)
                {
                    Vector3 kp = Vec(keyNode[i]);
                    if (Finite(kp)) keys.Add(kp);
                }
            }

            // G-033: `subject` frames an atom by name -- its body parts are the key points.
            SubjectShot shot;
            Atom subjectAtom;
            JSONNode subjErr = ResolveSubjectArgs(args, mode, keys.Count > 0, subjects,
                                                  out subjectAtom, out shot);
            if (subjErr != null) return subjErr;
            string facing;
            float facingYaw;
            bool facingFallback;
            JSONNode facingErr = ResolveFacing(args, mode, subjectAtom, out facing, out facingYaw,
                                               out facingFallback);
            if (facingErr != null) return facingErr;
            bool reportFacing = mode != "place" && (subjectAtom != null || Given(args, "facing"));
            float topFrac;
            JSONNode topErr = ParseTopFrac(args, mode, lookAtGiven, out topFrac);
            if (topErr != null) return topErr;
            float vsDistance;
            JSONNode distErr = ParseMoveDistance(args, mode, out vsDistance);
            if (distErr != null) return distErr;
            float marginArg;
            JSONNode marginErr = ParseMargin(args, mode, out marginArg);
            if (marginErr != null) return marginErr;
            bool autoSearch = _TruthyOr(args["autoSearch"], false);
            if (autoSearch && mode == "place")
                return Err("bad_request", "autoSearch sweeps an orbit's yaw, and place has "
                    + "none (it takes a position); use orbit, frame or view-set");
            List<string> keyNames = null;
            if (shot != null)
            {
                keys = shot.Points;
                keyNames = shot.Names;
            }
            JSONNode thirdsErr = ResolveThirds(args, mode, lookAtGiven, shot, facing, facingFallback,
                                               facingYaw, camT.aspect);
            if (thirdsErr != null) return thirdsErr;
            bool leadRoom = false;
            // Frame and view-set aim a subject shot at its fitted box (SubjectFit), not at the
            // bounding-box centre.
            bool subjectFit = shot != null && !lookAtGiven && (mode == "frame" || mode == "view-set");

            // P7-11 (a). An omitted lookAt used to read as (0,0,0): the world origin, at FLOOR level,
            // so a 'frame' with no lookAt orbited the floor and stood the camera at y=0. Default to
            // the key points' bounding-box centre, which is what a caller framing them means; with no
            // key points either there is nothing to aim at, so refuse rather than guess.
            string lookAtSource = "given";
            // F9 / F10: the vantage atom says where the camera stands and (unless lookAt) where it
            // looks.
            bool vantage = mode == "pov" || mode == "scene-camera";
            Vector3 vantagePos = new Vector3();
            var vantageReport = new JSONClass();
            if (vantage)
            {
                JSONNode vErr = ResolveVantage(args, mode, lookAtGiven, lookAt, subjectAtom, subjects,
                                               out vantagePos, out lookAt, out lookAtSource,
                                               vantageReport, out _camExactRot, out _camRot);
                if (vErr != null) return vErr;
            }
            if (subjectFit) lookAtSource = "subjectShot";
            else if (!lookAtGiven && !vantage)
            {
                if (keys.Count == 0)
                    return Err("item_missing",
                        "pass lookAt, or keyPoints to aim at their centre (an omitted "
                        + "lookAt is no longer read as the world origin)");
                Vector3 lo = keys[0], hi = keys[0];
                for (int i = 1; i < keys.Count; i++)
                {
                    lo.x = Mathf.Min(lo.x, keys[i].x); lo.y = Mathf.Min(lo.y, keys[i].y);
                    lo.z = Mathf.Min(lo.z, keys[i].z);
                    hi.x = Mathf.Max(hi.x, keys[i].x); hi.y = Mathf.Max(hi.y, keys[i].y);
                    hi.z = Mathf.Max(hi.z, keys[i].z);
                }
                lookAt = (lo + hi) * 0.5f;
                lookAtSource = "keyPointsCentre";
            }

            _castSaturated = false;
            Vector3 startPos;
            float yaw = 0f, pitch = 0f, dist = 0f;
            int croppedParts = -1;   // -1: no topFrac cut applies to this call
            float fitMargin = 1.25f;   // frame's margin, kept for a subject autoSearch's refits
            if (mode == "frame")
            {
                // Same orbit geometry, but the DISTANCE is derived so every key point fits.
                yaw = args["yaw"].AsFloat + facingYaw;
                pitch = args["pitch"].AsFloat;
                float margin = marginArg;
                fitMargin = margin;
                if (!Finite(yaw) || !Finite(pitch) || !Finite(fitFov) || !Finite(margin))
                    return Err("indeterminate", "yaw/pitch/fov/margin must be finite");
                if (keys.Count == 0)
                    return Err("item_missing", "mode 'frame': needs keyPoints to fit");
                if (subjectFit)
                {
                    var kept = new List<int>();
                    leadRoom = SubjectFit(shot, yaw, pitch, fitFov, margin, topFrac, out lookAt,
                                          out dist, kept);
                    croppedParts = KeepOnly(kept, ref keys, ref keyNames);
                }
                else dist = FitDistance(keys, lookAt, yaw, pitch, fitFov, margin);
                startPos = OrbitPosition(lookAt, yaw, pitch, dist);
            }
            else if (mode == "orbit")
            {
                yaw = args["yaw"].AsFloat + facingYaw;
                pitch = args["pitch"].AsFloat;
                dist = args["distance"] != null && args["distance"].Value != ""
                    ? args["distance"].AsFloat : 1.6f;
                if (!Finite(yaw) || !Finite(pitch) || !Finite(dist) || dist <= 0f)
                    return Err("indeterminate", "yaw/pitch/distance must be finite, distance > 0");
                startPos = OrbitPosition(lookAt, yaw, pitch, dist);
            }
            else if (vantage) startPos = vantagePos;
            else
            {
                startPos = Vec(args["position"]);
                if (!Finite(startPos))
                    return Err("indeterminate", "position must be finite numbers");
            }

            // view-set: score N angles in ONE call. An agent choosing a camera angle otherwise has
            // to guess, place, look, and retry -- several round trips per shot, each moving the
            // user's view. Scoring them together turns that into one decision.
            if (mode == "view-set")
            {
                float vsPitch = args["pitch"].AsFloat;
                float vsFov = fitFov;
                float vsMargin = marginArg;
                if (!Finite(vsPitch) || !Finite(vsFov) || !Finite(vsMargin))
                    return Err("indeterminate", "mode 'view-set': pitch/fov/margin must be finite");
                if (keys.Count == 0)
                    return Err("item_missing", "mode 'view-set': needs keyPoints to fit + score");

                var names = new List<string>();
                var angNode = args["angles"];
                if (angNode != null && angNode.Count > 0)
                    for (int i = 0; i < angNode.Count; i++) names.Add(angNode[i].Value);
                else names.AddRange(DefaultAngles);
                // C-34: the angle count is bounded with the call's time (each angle may search 12
                // yaws on the main thread); the reference capped it at 24 too.
                if (names.Count > MaxViewSetAngles)
                    return Err("bad_request", "mode 'view-set': at most " + MaxViewSetAngles
                        + " angles (" + names.Count + " asked)");

                var spec = new ViewSetSpec
                {
                    Names = names, Keys = keys, LookAt = lookAt, LookAtSource = lookAtSource,
                    Pitch = vsPitch, Fov = vsFov, Margin = vsMargin, Radius = radius,
                    Subjects = subjects, Ignore = new List<Atom>(_camIgnore), Ignored = ignored,
                    RequestedFov = fovReq,
                    Shot = shot, SubjectAtom = subjectAtom, SubjectFit = subjectFit, TopFrac = topFrac,
                    TopFracGiven = Given(args, "topFrac"), FacingYaw = facingYaw, Facing = facing,
                    FacingFallback = facingFallback, ReportFacing = reportFacing,
                    AutoSearch = autoSearch, Distance = vsDistance,
                    Dof = dof, Aperture = aperture, Dropped = dropped, Avoid = _camAvoid,
                };
                // A capture applies the fov itself, once its lane is claimed: a refused capture
                // must leave the user's fov alone.
                if (capture) return BeginViewSetCapture(args, requestId, spec);
                if (!float.IsNaN(fovReq))
                {
                    JSONNode vsApplied = ApplyFov(fovReq);
                    if (vsApplied != null) return vsApplied;
                }

                var tally = new ViewSetTally();
                var results = new JSONArray();
                for (int i = 0; i < names.Count; i++)
                {
                    bool known;
                    results.Add(ViewSetRow(spec, i, tally, out known));
                }
                JSONClass vs = ViewSetSummary(spec, results, tally);
                vs["captured"].AsBool = false;   // pass `path` to capture each angle
                return Ok(vs);
            }

            // The move itself. G-033 F4: with `path` it runs INSIDE the capture lane (one row), so
            // the image is read from the frame this placement renders; the lane applies the fov.
            Func<float, JSONNode> move = fovBefore =>
            {
                JSONClass rep = PlaceAndReport(startPos, lookAt, radius, subjects, keys, keyNames);
                if (!rep["ok"].AsBool)
                {
                    if (!float.IsNaN(fovReq)) UndoFov(fovBefore);   // refused: nothing it set stays
                    return Err("indeterminate", "computed position was not finite; refused");
                }

                // Only orbit can auto-search: sweeping yaw is meaningless without a subject to orbit.
                if ((mode == "orbit" || mode == "frame") && autoSearch && !rep["allVisible"].AsBool)
                {
                    if (subjectFit)
                    {
                        // Review M1: refit at every candidate yaw (aim, distance and the topFrac cut
                        // all turn with the camera), and report the winner's fit, not the seed's.
                        float sPitch = pitch, sFov = fitFov, sMargin = fitMargin;
                        rep = AutoSearchYaw(yaw, rep, y => PlaceSubjectShot(shot, y, sPitch, sFov, sMargin,
                                                                            topFrac, radius, subjects));
                        if (Supplied(rep["subjectFitLookAt"]))
                        {
                            lookAt = Vec(rep["subjectFitLookAt"]);
                            dist = rep["fitDistance"].AsFloat;
                            croppedParts = rep["croppedParts"].AsInt;
                            leadRoom = rep["leadRoom"].AsBool;
                            rep.Remove("subjectFitLookAt");
                        }
                    }
                    else
                        rep = AutoSearchYaw(lookAt, yaw, pitch, dist, radius, subjects, keys, rep,
                                            keyNames);
                }

                if (dof)
                {
                    string focusName;
                    Vector3 focus = DofFocus(shot, subjectAtom, lookAt, out focusName);
                    ApplyDof(rep, focus, focusName, aperture);
                }
                foreach (KeyValuePair<string, JSONNode> kv in vantageReport) rep[kv.Key] = kv.Value;
                ReportFov(rep, fovReq);   // after the search: it returns a fresh report
                rep["mode"] = mode;
                if (dropped.Count > 0) rep["droppedTargets"] = dropped;
                if (mode == "frame") rep["fitDistance"].AsFloat = dist;
                ReportAim(rep, lookAt, lookAtSource, ignored);
                ReportSubject(rep, shot, subjectAtom);
                if (reportFacing) ReportFacing(rep, facing, facingYaw, facingFallback);
                if (shot != null && shot.Thirds)
                {
                    rep["thirdsApplied"].AsBool = true;
                    rep["leadRoom"].AsBool = leadRoom;
                    // A thirds shift crops below the frame like a topFrac cut does.
                    if (!Given(args, "topFrac")) rep["croppedParts"].AsInt = croppedParts < 0 ? 0 : croppedParts;
                }
                if (Given(args, "topFrac"))
                {
                    rep["topFrac"].AsFloat = topFrac;
                    rep["croppedParts"].AsInt = croppedParts < 0 ? 0 : croppedParts;
                }
                return Ok(rep);
            };
            if (capture)
                return BeginMoveCapture(args, requestId, new List<Atom>(_camIgnore), fovReq, move);
            float before = sc.monitorCameraFOV;
            if (!float.IsNaN(fovReq))
            {
                JSONNode applied = ApplyFov(fovReq);
                if (applied != null) return applied;
            }
            return move(before);
        }

        internal const float MaxMoveDistanceM = 1000f;   // review minor 8: a sane bound
        // Review I2: the fit puts its extreme points at 0.5 +/- 0.5 / margin of the view, and a point
        // counts as in frame only inside InFrameMargin of the edge -- so a margin below
        // 1 / (1 - 2 x InFrameMargin) (1.064) could never report every point visible.
        internal const float MinFitMargin = 1.07f;
        internal const float MaxFitMargin = 10f;

        /// <summary>`margin` (frame / view-set fit): 1.25 when not given. Null, else the refusal.</summary>
        static JSONNode ParseMargin(JSONNode args, string mode, out float margin)
        {
            margin = 1.25f;
            if (!Given(args, "margin")) return null;
            if (mode != "frame" && mode != "view-set")
                return Err("bad_request", "'margin' shapes a fit, so frame or view-set only "
                    + "(mode '" + mode + "')");
            float v;
            if (!ParseAngleNumber(args["margin"].Value, out v) || v < MinFitMargin || v > MaxFitMargin)
                return Err("bad_request", "margin is the fit's room around the shot, 1.07 "
                    + "to 10 (below 1.07 the edge points fall in the 3% edge band and never count as "
                    + "in frame); got '" + args["margin"].Value + "'");
            margin = v;
            return null;
        }

        // G-033 F3: `distance` is orbit's radius (parsed there), a view-set's fixed distance per angle
        // (NaN: fit), and refused where the distance is not the caller's to give. Null, else the
        // refusal.
        static JSONNode ParseMoveDistance(JSONNode args, string mode, out float dist)
        {
            dist = float.NaN;
            if (!Given(args, "distance") || mode == "orbit") return null;
            if (mode == "frame")
                return Err("bad_request", "frame FITS the distance to the key points; drop "
                    + "'distance', or use orbit / view-set for a fixed one");
            if (mode != "view-set")
                return Err("bad_request", "'distance' is an orbit / view-set radius, and "
                    + mode + " takes none");
            float v;
            if (!ParseAngleNumber(args["distance"].Value, out v) || v <= 0f || v > MaxMoveDistanceM)
                return Err("bad_request", "mode 'view-set': distance is metres from the aim, above "
                    + "0 and at most 1000; got '" + args["distance"].Value + "'");
            if (Given(args, "margin"))
                return Err("bad_request", "mode 'view-set': a fixed distance replaces the fit, so "
                    + "'margin' (which shapes the fit) does not apply; drop one");
            dist = v;
            return null;
        }

        // Say what the op aimed at and what it ignored. Both used to be invisible: a defaulted aim
        // point and an ignored wall each change what "visible" means, so the reply carries them.
        static void ReportAim(JSONClass rep, Vector3 lookAt, string source, JSONArray ignored)
        {
            rep["lookAt"] = VecNode(lookAt);
            rep["lookAtSource"] = source;
            if (ignored.Count > 0)
            {
                rep["ignored"] = ignored;
                rep["ignoreNote"] = IgnoreNote;
            }
        }
    }
}
