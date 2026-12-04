// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 F9 + F10: `pov` (the camera at a viewer's eyes) and `scene-camera` (the scene author's
// WindowCamera), the reference engine's fixed vantages. `subject` keeps its one meaning -- the atom
// looked at -- so pov names the eyes with a new argument, `viewer`.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraVantageTests
    {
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

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static JSONNode Refused(VamWorld w, JSONClass args, string category)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.False(r["ok"].AsBool, r.ToString(""));
            Assert.True(category == r["category"].Value, r.ToString(""));
            return r;
        }

        // Guy stands 2 m along +Z from Girl (head at z 2, y 1.6), 1.1x.
        static Atom StageGuy(VamWorld w, float scale)
        {
            Atom guy = CameraSubjectTests.StagePerson(w, "Guy", scale);
            foreach (Rigidbody rb in guy.linkableRigidbodies)
                rb.position = new Vector3(rb.position.x, rb.position.y, rb.position.z + 2f);
            return guy;
        }

        static JSONClass Pov()
        {
            var a = new JSONClass();
            a["mode"] = "pov";
            a["viewer"] = "Guy";
            return a;
        }

        [Fact]
        public void Pov_stands_just_in_front_of_the_viewers_eyes_looking_at_her_head()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                StageGuy(w, 1.1f);
                JSONClass a = Pov();
                a["subject"] = "Girl";
                JSONNode c = Ok(w, a);
                Assert.Equal("subjectHead", c["lookAtSource"].Value);
                Assert.Equal(1.6f, c["lookAt"]["y"].AsFloat, 3);
                Assert.Equal(0f, c["lookAt"]["z"].AsFloat, 3);
                // 0.12 m x 1.1 from his head (z 2) toward hers (z 0).
                Assert.Equal(2f - 0.132f, c["placed"]["z"].AsFloat, 3);
                Assert.Equal("Guy", c["viewer"].Value);
                Assert.Equal(1.1f, c["viewerScale"].AsFloat, 4);
                // Her parts are scored, and no crown is added on a pov.
                bool headroom = false;
                for (int i = 0; i < c["keyPoints"].Count; i++)
                    if (c["keyPoints"][i]["part"].Value == "headroom") headroom = true;
                Assert.False(headroom);
                Assert.Equal("pov", c["mode"].Value);
            }
        }

        [Fact]
        public void The_viewer_never_blocks_his_own_view()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 1f);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Atom guy = StageGuy(w, 1f);
                var col = new Collider { name = "headCollider" };
                col.Stub_Parent = guy;
                var hit = new RaycastHit { collider = col, distance = 0.05f };
                Physics.Stub_RaycastAll = new[] { hit };
                JSONClass a = Pov();
                a["subject"] = "Girl";
                JSONNode c = Ok(w, a);
                Assert.True(c["allVisible"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void A_given_lookAt_wins_and_without_a_subject_his_eye_target_is_the_aim()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Atom guy = StageGuy(w, 1f);
                CameraSubjectTests.GiveController(guy, "eyeTargetControl", null, new Vector3(1f, 1.5f, 0f));
                JSONNode eye = Ok(w, Pov());
                Assert.Equal("eyeTarget", eye["lookAtSource"].Value);
                Assert.Equal(1f, eye["lookAt"]["x"].AsFloat, 3);
                JSONClass given = Pov();
                given["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                Assert.Equal("given", Ok(w, given)["lookAtSource"].Value);
            }
        }

        [Fact]
        public void Pov_refuses_what_it_cannot_do()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                StageGuy(w, 1f);
                var noViewer = new JSONClass();
                noViewer["mode"] = "pov";
                Refused(w, noViewer, "bad_request");
                JSONClass nobody = Pov();
                nobody["viewer"] = "Nobody";
                Refused(w, nobody, "not_found");
                Refused(w, Pov(), "item_missing");   // no lookAt, subject or eye target
                var cube = new Atom { uid = "Cube", type = "Cube" };
                cube.linkableRigidbodies = new[] { CameraSubjectTests.Rb("object", 0f, 1f, 0f) };
                w.Controller.Stub_Atoms["Cube"] = cube;
                JSONClass headless = Pov();
                headless["viewer"] = "Cube";
                headless["lookAt"] = CameraSubjectTests.P(0f, 1f, 1f);
                Refused(w, headless, "bad_request");
                foreach (string key in new[] { "position", "yaw", "pitch", "margin", "distance" })
                {
                    JSONClass a = Pov();
                    a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                    if (key == "position") a[key] = CameraSubjectTests.P(0f, 1f, 1f);
                    else a[key].AsFloat = 1f;
                    Assert.Contains(key, Refused(w, a, "bad_request")["error"].Value);
                }
                JSONClass search = Pov();
                search["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                search["autoSearch"] = "true";
                Refused(w, search, "bad_request");
                JSONClass facing = Pov();
                facing["subject"] = "Guy";
                facing["facing"] = "subject";
                Refused(w, facing, "bad_request");
            }
        }

        [Fact]
        public void Viewer_or_sceneCamera_on_another_mode_is_refused()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["viewer"] = "Girl";
                Assert.Contains("viewer", Refused(w, a, "bad_request")["error"].Value);
                JSONClass b = CameraSubjectTests.Frame("Girl");
                b["sceneCamera"] = "Cam";
                Assert.Contains("sceneCamera", Refused(w, b, "bad_request")["error"].Value);
                var get = new JSONClass();
                get["mode"] = "get";
                get["viewer"] = "Girl";
                Refused(w, get, "bad_request");
            }
        }

        static Atom StageWindowCamera(VamWorld w, string uid, Vector3 pos, Vector3 forwardTarget)
        {
            var atom = new Atom { uid = uid, type = "WindowCamera" };
            var fc = new FreeControllerV3 { name = "control" };
            fc.transform.position = pos;
            fc.transform.forward = (forwardTarget - pos).normalized;
            atom.mainController = fc;
            atom.freeControllers = new[] { fc };
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        [Fact]
        public void Scene_camera_takes_the_first_window_camera_and_looks_where_it_looks()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                StageWindowCamera(w, "Cam", new Vector3(0f, 1.5f, 3f), new Vector3(0f, 1.5f, 0f));
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                JSONNode c = Ok(w, a);
                Assert.Equal("Cam", c["sceneCamera"].Value);
                Assert.Equal(3f, c["placed"]["z"].AsFloat, 3);
                Assert.Equal("sceneCameraForward", c["lookAtSource"].Value);
                Assert.Equal(1f, c["lookAt"]["z"].AsFloat, 3);   // 2 m along its forward
            }
        }

        [Fact]
        public void Scene_camera_with_a_subject_looks_at_her_head()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                StageWindowCamera(w, "Cam", new Vector3(1f, 1.5f, 3f), new Vector3(1f, 1.5f, 10f));
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                a["sceneCamera"] = "Cam";
                a["subject"] = "Girl";
                JSONNode c = Ok(w, a);
                Assert.Equal("subjectHead", c["lookAtSource"].Value);
                Assert.Equal(1.6f, c["lookAt"]["y"].AsFloat, 3);
            }
        }

        // A fresh object per call: the hub sends one per call, and a read of a missing key can
        // leave a placeholder behind in a reused one.
        static JSONClass SceneCamera(string uid)
        {
            var a = new JSONClass();
            a["mode"] = "scene-camera";
            if (uid != null) a["sceneCamera"] = uid;
            return a;
        }

        [Fact]
        public void Scene_camera_refusals()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Refused(w, SceneCamera(null), "not_found");   // none in the scene
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Refused(w, SceneCamera("Girl"), "bad_request");   // not a WindowCamera
                Refused(w, SceneCamera("Nope"), "not_found");
            }
        }

        [Fact]
        public void Pov_with_dof_focuses_her_head()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                var dof = new UnityStandardAssets.ImageEffects.DepthOfField { enabled = true };
                cam.gameObject.Stub_AddComponent(dof);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                StageGuy(w, 1f);
                JSONClass a = Pov();
                a["subject"] = "Girl";
                a["dof"] = "true";
                JSONNode c = Ok(w, a);
                Assert.Equal(2f - 0.12f, dof.focalLength, 3);
                Assert.Equal("head", c["dof"]["focus"].Value);
            }
        }
    }
}
