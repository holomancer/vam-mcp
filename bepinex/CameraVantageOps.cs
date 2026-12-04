// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2 (spec docs/superpowers/specs/2026-11-27-camera-framing-design.md, "Part 2 rulings"):
// the vantages a caller does not place by hand -- F9 `pov` (a viewer's eyes) and F10 `scene-camera`
// (the scene author's WindowCamera) -- and F7 depth of field.
//
//  * DoF writes ONLY the monitor camera's UnityStandardAssets.ImageEffects.DepthOfField. The reference
//    engine also wrote SuperController.focusDistance; IL shows that field is read by
//    SetMonitorRigPositionOffset (the HUD view offset) and by ProcessMouseControl (the mouse-orbit
//    pivot), so writing it shifts the user's view and changes how their mouse orbits. No VaM code
//    outside the ImageEffects namespace references the DepthOfField component, so whether it runs is
//    the user's post-FX choice: a missing or disabled one is refused, never switched on.
//  * pov and scene-camera add no crown (headroom is for a fitted shot; reference lesson).
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using UnityStandardAssets.ImageEffects;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        internal const float PovEyeOffsetAtScale1M = 0.12f;   // out of the skull, toward the aim
        // Review B1 (IL, DepthOfField.OnRenderImage): the shader curve is 1/(1 - aperture) - 1, so
        // the aperture is only meaningful in [0, 1) -- at 1 it is infinite, above it negative. The
        // reference engine's 0..60 clamp (and the lessons checklist's) was a prototype defect.
        internal const float MaxAperture = 0.99f;

        // ---- F7 depth of field -------------------------------------------------------------------

        static DepthOfField MonitorDof()
        {
            Camera cam = SuperController.singleton.MonitorCenterCamera;
            return cam == null ? null : cam.GetComponent<DepthOfField>();
        }

        /// <summary>Parse `dof` / `aperture` and check the component exists and is on. NaN aperture:
        /// none given. Null, else the refusal; nothing has moved yet.</summary>
        static JSONNode ParseDof(JSONNode args, out bool dof, out float aperture)
        {
            dof = _TruthyOr(args["dof"], false);
            aperture = float.NaN;
            if (Given(args, "aperture"))
            {
                if (!dof)
                    return Err("bad_request", "aperture shapes the depth of field; pass "
                        + "dof: true with it, or drop it");
                float v;
                if (!ParseAngleNumber(args["aperture"].Value, out v) || v < 0f || v > MaxAperture)
                    return Err("bad_request", "aperture is 0 to 0.99 (the blur grows as it "
                        + "nears 1; VaM's effect is undefined from 1); got '"
                        + args["aperture"].Value + "'");
                aperture = v;
            }
            if (!dof) return null;
            DepthOfField c = MonitorDof();
            if (c == null)
                return Err("precondition_failed", "this VaM's view camera has no depth of "
                    + "field effect (ImageEffects DepthOfField), so dof cannot focus it; drop dof");
            if (!c.enabled)
                return Err("precondition_failed", "VaM's depth of field is switched off; turn "
                    + "it on in VaM's own settings (it is the user's post-FX), then retry, or drop dof");
            return null;
        }

        // The snapshot, taken at the first dof change of a displacement and put back by reset unless
        // the user changed the focus since (the fov rule, D-054).
        bool _dofSnapshotTaken;
        float _dofFocal, _dofAperture, _dofLeftFocal, _dofLeftAperture;
        Transform _dofTransform;

        bool UserChangedTheDof(DepthOfField c)
        {
            return c.focalTransform != null || Mathf.Abs(c.focalLength - _dofLeftFocal) > 1e-4f
                || Mathf.Abs(c.aperture - _dofLeftAperture) > 1e-4f;
        }

        /// <summary>Focus the depth of field `focus` metres-distance from the camera. Writes the
        /// component only: focalTransform cleared (it overrides focalLength), focalLength, aperture.
        /// </summary>
        void ApplyDof(JSONClass rep, Vector3 focus, string focusName, float aperture)
        {
            var info = new JSONClass();
            DepthOfField c = MonitorDof();
            Camera cam = SuperController.singleton.MonitorCenterCamera;
            // Depth ALONG the view, not the straight line: IL, DepthOfField.FocalDistance01 places
            // the focal plane at camera + forward * (focalLength - near).
            float d = cam == null ? float.NaN
                : Vector3.Dot(focus - cam.transform.position, cam.transform.forward);
            if (c == null || !c.enabled || !Finite(d) || d <= 0f)
            {
                // Checked before the move; a component that went away since is said, not hidden.
                info["applied"].AsBool = false;
                rep["dof"] = info;
                return;
            }
            EnsureViewSnapshot();
            if (_dofSnapshotTaken && UserChangedTheDof(c)) _dofSnapshotTaken = false;
            if (!_dofSnapshotTaken)
            {
                _dofFocal = c.focalLength;
                _dofAperture = c.aperture;
                _dofTransform = c.focalTransform;
                _dofSnapshotTaken = true;
            }
            c.focalTransform = null;
            c.focalLength = d;
            if (!float.IsNaN(aperture)) c.aperture = aperture;
            _dofLeftFocal = c.focalLength;
            _dofLeftAperture = c.aperture;
            info["applied"].AsBool = true;
            info["focus"] = focusName;
            info["focalLength"].AsFloat = d;
            if (!float.IsNaN(aperture)) info["aperture"].AsFloat = c.aperture;
            rep["dof"] = info;
        }

        /// <summary>Reset half: put the user's focus back if this displacement changed it and they
        /// have not changed it since. Null when no dof ran (nothing to report).</summary>
        JSONNode RestoreDof()
        {
            if (!_dofSnapshotTaken) return null;
            _dofSnapshotTaken = false;
            DepthOfField c = MonitorDof();
            if (c == null || UserChangedTheDof(c)) return new JSONData("false");
            c.focalLength = _dofFocal;
            c.aperture = _dofAperture;
            c.focalTransform = _dofTransform;
            return new JSONData("true");
        }

        /// <summary>What the depth of field focuses on: the focused part, else one subject's head
        /// part, else the aim.</summary>
        static Vector3 DofFocus(SubjectShot shot, Atom subject, Vector3 aim, out string name)
        {
            if (shot != null && shot.Focus != null && shot.Points.Count > 0)
            {
                name = shot.Focus;
                return shot.Points[0];
            }
            if (shot != null && shot.Group == null && shot.HasHead)
            {
                name = "head";
                return shot.Head;
            }
            Vector3 head;
            if (subject != null && TryHeadPart(subject, out head))
            {
                name = "head";
                return head;
            }
            name = "lookAt";
            return aim;
        }

        static bool TryHeadPart(Atom a, out Vector3 head)
        {
            var order = new List<string>();
            return BodyParts(a, order).TryGetValue("head", out head);
        }

        // ---- F9 pov / F10 scene-camera ------------------------------------------------------------

        /// <summary>
        /// Where a pov or scene-camera vantage stands and looks. Null on success, else the refusal.
        /// `extra` collects the reply's vantage fields; `skip` gets the vantage's own atom (its
        /// colliders never block its own view).
        /// </summary>
        static JSONNode ResolveVantage(JSONNode args, string mode, bool lookAtGiven, Vector3 givenAim,
                                       Atom subject, List<Atom> skip, out Vector3 camPos,
                                       out Vector3 aim, out string aimSource, JSONClass extra,
                                       out bool exactRot, out Quaternion rot)
        {
            camPos = new Vector3();
            exactRot = false;
            rot = new Quaternion();
            aim = givenAim;
            aimSource = "given";
            var sc = SuperController.singleton;
            Vector3 subjectHead = new Vector3();
            bool hasSubjectHead = subject != null && TryHeadPart(subject, out subjectHead);

            if (mode == "pov")
            {
                if (!Given(args, "viewer"))
                    return Err("bad_request", "mode 'pov': pass 'viewer' (the atom whose eyes the camera "
                        + "takes); 'subject' is the atom looked at");
                string uid = args["viewer"].Value;
                Atom viewer = sc.GetAtomByUid(uid);
                if (viewer == null) return Err("not_found", "mode 'pov': viewer atom not found: " + uid);
                Vector3 head;
                if (!TryHeadPart(viewer, out head))
                    return Err("bad_request", "mode 'pov': viewer '" + uid + "' has no 'head' body part "
                        + "to see from");
                if (!lookAtGiven)
                {
                    if (hasSubjectHead) { aim = subjectHead; aimSource = "subjectHead"; }
                    else
                    {
                        FreeControllerV3 eye = null;
                        FreeControllerV3[] fcs = viewer.freeControllers;
                        if (fcs != null)
                            for (int i = 0; i < fcs.Length && eye == null; i++)
                                if (fcs[i] != null && fcs[i].name == "eyeTargetControl") eye = fcs[i];
                        if (eye == null)
                            return Err("item_missing", "mode 'pov': nothing to look at -- pass lookAt or "
                                + "a subject, or give the viewer an eyeTargetControl");
                        aim = eye.transform.position;
                        aimSource = "eyeTarget";
                    }
                }
                Vector3 dir = aim - head;
                if (!Finite(dir) || dir.sqrMagnitude < 1e-6f)
                    return Err("bad_request", "mode 'pov': the aim is at the viewer's own head");
                float scale = SubjectScale(viewer);
                camPos = head + dir.normalized * (PovEyeOffsetAtScale1M * scale);
                if (!InSubjects(viewer, skip)) skip.Add(viewer);
                extra["viewer"] = uid;
                extra["viewerScale"].AsFloat = scale;
                return null;
            }

            // scene-camera
            Atom camAtom = null;
            if (Given(args, "sceneCamera"))
            {
                string uid = args["sceneCamera"].Value;
                camAtom = sc.GetAtomByUid(uid);
                if (camAtom == null)
                    return Err("not_found", "mode 'scene-camera': atom not found: " + uid);
                if (camAtom.type != "WindowCamera")
                    return Err("bad_request", "mode 'scene-camera': '" + uid + "' is a " + camAtom.type
                        + ", not a WindowCamera");
            }
            else
            {
                List<Atom> atoms = sc.GetAtoms();
                for (int i = 0; atoms != null && i < atoms.Count && camAtom == null; i++)
                    if (atoms[i] != null && atoms[i].type == "WindowCamera") camAtom = atoms[i];
                if (camAtom == null)
                    return Err("not_found", "mode 'scene-camera': the scene has no WindowCamera atom; "
                        + "add one, or use place");
            }
            // G-040 finding 1: the pose of the camera the WindowCamera RENDERS through (its
            // CameraControl's cameraToControl), else its main controller. Found by type among its
            // storables, never by a guessed id; the reply says which one was used.
            CameraControl cc = SceneCameraControl(camAtom);
            Transform t;
            if (cc != null && cc.cameraToControl != null)
            {
                t = cc.cameraToControl.transform;
                extra["sceneCameraPoseFrom"] = "camera";
            }
            else
            {
                t = camAtom.mainController != null ? camAtom.mainController.transform
                                                   : camAtom.transform;
                extra["sceneCameraPoseFrom"] = "control";
            }
            // Its lens, for a caller who wants it too: the fov stays the call's to set (D-054).
            if (cc != null && Finite(cc.cameraFOV)) extra["sceneCameraFov"].AsFloat = cc.cameraFOV;
            camPos = t.position;
            if (!Finite(camPos))
                return Err("indeterminate", "mode 'scene-camera': its position is not finite");
            if (!lookAtGiven)
            {
                if (hasSubjectHead) { aim = subjectHead; aimSource = "subjectHead"; }
                else
                {
                    aim = camPos + t.forward * 2f;
                    aimSource = "sceneCameraForward";
                    // Looking where it looks: its own rotation, roll included (C-03: finite only).
                    rot = t.rotation;
                    exactRot = Finite(rot.x) && Finite(rot.y) && Finite(rot.z) && Finite(rot.w)
                        && (rot.x * rot.x + rot.y * rot.y + rot.z * rot.z + rot.w * rot.w) > 1e-6f;
                }
            }
            if (!InSubjects(camAtom, skip)) skip.Add(camAtom);
            extra["sceneCamera"] = camAtom.uid;
            return null;
        }

        static CameraControl SceneCameraControl(Atom camAtom)
        {
            List<string> ids;
            try { ids = camAtom.GetStorableIDs(); }
            catch (Exception) { return null; }
            if (ids == null) return null;
            for (int i = 0; i < ids.Count; i++)
            {
                CameraControl cc = camAtom.GetStorableByID(ids[i]) as CameraControl;
                if (cc != null) return cc;
            }
            return null;
        }

        // The move arguments a vantage mode does not take: it stands where its atom says.
        static readonly string[] VantageRefused = { "position", "yaw", "pitch", "margin", "distance" };
        // (margin and distance are also refused by ParseMargin / ParseMoveDistance; this check runs
        // first, so a vantage's refusal names the vantage.)

        static JSONNode RefuseVantageArgs(JSONNode args, string mode)
        {
            bool vantage = mode == "pov" || mode == "scene-camera";
            if (!vantage)
            {
                if (Given(args, "viewer"))
                    return Err("bad_request", "'viewer' is pov's (the atom whose eyes the "
                        + "camera takes); mode '" + mode + "' takes none");
                if (Given(args, "sceneCamera"))
                    return Err("bad_request", "'sceneCamera' is scene-camera's; mode '" + mode
                        + "' takes none");
                return null;
            }
            if (mode == "pov" && Given(args, "sceneCamera"))
                return Err("bad_request", "mode 'pov': 'sceneCamera' is scene-camera's; drop it");
            if (mode == "scene-camera" && Given(args, "viewer"))
                return Err("bad_request", "mode 'scene-camera': 'viewer' is pov's; drop it");
            for (int i = 0; i < VantageRefused.Length; i++)
                if (Given(args, VantageRefused[i])
                    || (args[VantageRefused[i]] is JSONClass && args[VantageRefused[i]].Count > 0))
                    return Err("bad_request", "mode '" + mode + "': '" + VantageRefused[i] + "' does "
                        + "not apply -- the vantage is the " + (mode == "pov" ? "viewer's eyes" : "scene "
                        + "camera's") + "; use place or orbit to choose one");
            if (_TruthyOr(args["autoSearch"], false))
                return Err("bad_request", "mode '" + mode + "': autoSearch sweeps an orbit's yaw, and "
                    + "this vantage is fixed");
            return null;
        }
    }
}
