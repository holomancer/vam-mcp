// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2: edges the feature tests left open, found while writing the mutation sweep
// (sweeps/camera-followups-bridge.json) -- each pins behaviour a mutant could otherwise break unseen.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using UnityStandardAssets.ImageEffects;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraFollowupEdgeTests
    {
        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static Camera Rig(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            // The camera's forward is where the bridge last pointed it (the stub's LookRotation
            // records it), so the focal DEPTH along the view can be checked.
            cam.transform.Stub_Axes = i => i == 2 ? Quaternion.Stub_LastLookForward.normalized
                : (i == 0 ? new Vector3(1f, 0f, 0f) : new Vector3(0f, 1f, 0f));
            return cam;
        }

        static RaycastHit Hit(string colliderName, Atom owner, float distance)
        {
            var col = new Collider { name = colliderName };
            col.Stub_Parent = owner;
            var h = new RaycastHit();
            h.collider = col;
            h.distance = distance;
            return h;
        }

        [Fact]
        public void A_move_capture_keeps_the_ignore_list_for_its_placement()
        {
            // CameraOp clears the ignore list when it returns -- before the capture routine has
            // placed anything -- so the routine re-applies its own copy.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 2f);
                w.Controller.Stub_Atoms["Girl"] = new Atom { uid = "Girl", type = "Person" };
                var room = new Atom { uid = "Room", type = "CustomUnityAsset" };
                w.Controller.Stub_Atoms["Room"] = room;
                Physics.Stub_RaycastAll = new[] { Hit("wall", room, 0.5f) };
                var a = new JSONClass();
                a["mode"] = "place";
                a["position"] = CameraSubjectTests.P(0f, 1f, 2f);
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                var keys = new JSONArray();
                keys.Add(CameraSubjectTests.P(0f, 1f, 0f));
                a["keyPoints"] = keys;
                var ig = new JSONArray();
                ig.Add(new JSONData("Room"));
                a["ignore"] = ig;
                a["path"] = w.SavesPath("e/i.jpg");
                JSONNode immediate = w.Bridge.T_CameraOp(a);
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["keyPoints"][0]["visible"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void An_inactive_driven_body_falls_to_the_handle()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Rigidbody driven = CameraSubjectTests.Rb("lNippleSoft", 0.1f, 1.3f, 0.12f);
                driven.gameObject.Stub_ActiveInHierarchy = false;
                CameraSubjectTests.GiveController(girl, "lNippleControl", driven, new Vector3(0.1f, 1.3f, 0.4f));
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["controller"] = "lNippleControl";
                JSONNode c = Ok(w, a);
                Assert.Equal("handle", c["focusFrom"].Value);
                Assert.Equal(0.4f, c["lookAt"]["z"].AsFloat, 4);
            }
        }

        static DepthOfField StageDof(Camera cam)
        {
            var dof = new DepthOfField { enabled = true, focalLength = 10f, aperture = 0.5f };
            cam.gameObject.Stub_AddComponent(dof);
            return dof;
        }

        static JSONClass DofOrbit(float dist)
        {
            var a = new JSONClass();
            a["mode"] = "orbit";
            a["subject"] = "Girl";
            a["distance"].AsFloat = dist;
            a["dof"] = "true";
            return a;
        }

        static JSONClass Reset()
        {
            var a = new JSONClass();
            a["mode"] = "reset";
            return a;
        }

        [Fact]
        public void A_focus_the_user_set_between_two_dof_moves_is_what_reset_restores()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Ok(w, DofOrbit(3f));
                dof.focalLength = 6f;   // the user turned the focus between our moves
                Ok(w, DofOrbit(5f));
                Ok(w, Reset());
                Assert.Equal(6f, dof.focalLength, 4);
            }
        }

        [Fact]
        public void A_user_flight_between_dof_moves_ends_the_old_dof_snapshot()
        {
            // As the fov (D-054): a user who flew the camera owns the view from there on.
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Ok(w, DofOrbit(3f));
                float ours = dof.focalLength;
                Transform rig = w.Controller.navigationRig;
                rig.position = rig.position + new Vector3(0f, 0f, 1f);   // the user flies
                Ok(w, DofOrbit(5f));
                Ok(w, Reset());
                Assert.Equal(ours, dof.focalLength, 4);
            }
        }
    }
}
