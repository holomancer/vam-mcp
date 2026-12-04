// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-040 findings 1 and 4 (spec docs/superpowers/specs/2026-11-28-g040-camera-wear-design.md):
// `avoid` places the camera EXACTLY, and every move that changes the position says why. Live
// (LockerRoom, lookAt (0,1.4,0)), a place from (1,1.6,1) was pushed out to (1.084,1.617,1.084)
// with pulledInForOcclusion:false and no blocker -- the embedded escape, unreported; and a
// scene-camera was pulled 1 m off its WindowCamera and captured a blank frame.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraExactTests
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
            return cam;
        }

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static Atom Room(VamWorld w)
        {
            var room = new Atom { uid = "Room", type = "CustomUnityAsset" };
            w.Controller.Stub_Atoms["Room"] = room;
            return room;
        }

        static Collider Owned(string name, Atom owner)
        {
            var col = new Collider { name = name };
            col.Stub_Parent = owner;
            return col;
        }

        // The live scenario: place from (1,1.6,1) at (0,1.4,0).
        static JSONClass Place(float x, float y, float z)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = CameraSubjectTests.P(x, y, z);
            a["lookAt"] = CameraSubjectTests.P(0f, 1.4f, 0f);
            return a;
        }

        static float Dist(JSONNode a, JSONNode b)
        {
            var va = new Vector3(a["x"].AsFloat, a["y"].AsFloat, a["z"].AsFloat);
            var vb = new Vector3(b["x"].AsFloat, b["y"].AsFloat, b["z"].AsFloat);
            return (va - vb).magnitude;
        }

        // The anti-goal, as an invariant: a position change always carries a reason.
        static void AssertHonest(JSONNode c)
        {
            bool moved = Dist(c["placed"], c["requested"]) > 1e-4f;
            Assert.True(moved == c["adjusted"].AsBool, c.ToString(""));
            Assert.True(c["adjustments"] is JSONArray, c.ToString(""));
            Assert.True(moved == (c["adjustments"].Count > 0), c.ToString(""));
            for (int i = 0; i < c["adjustments"].Count; i++)
                Assert.False(string.IsNullOrEmpty(c["adjustments"][i]["reason"].Value), c.ToString(""));
        }

        [Fact]
        public void The_embedded_escape_is_reported_with_its_atom()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                JSONNode c = Ok(w, Place(1f, 1.6f, 1f));
                Assert.Equal(1.084f, c["placed"]["x"].AsFloat, 3);
                Assert.Equal(1.617f, c["placed"]["y"].AsFloat, 3);
                Assert.Equal(1.084f, c["placed"]["z"].AsFloat, 3);
                Assert.True(c["adjusted"].AsBool);
                Assert.Equal(1, c["adjustments"].Count);
                JSONNode adj = c["adjustments"][0];
                Assert.Equal("embedded", adj["reason"].Value);
                Assert.Equal("Room", adj["atom"].Value);
                Assert.Equal("locker", adj["collider"].Value);
                Assert.Equal(0.12f, adj["movedM"].AsFloat, 3);
                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.True(c["avoid"].AsBool);
                AssertHonest(c);
            }
        }

        [Fact]
        public void Avoid_false_places_exactly_and_reports_the_embedding()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                JSONClass a = Place(1f, 1.6f, 1f);
                a["avoid"] = "false";   // SimpleJSON carries a bool as a string
                JSONNode c = Ok(w, a);
                Assert.Equal(1f, c["placed"]["x"].AsFloat, 4);
                Assert.Equal(1.6f, c["placed"]["y"].AsFloat, 4);
                Assert.Equal(1f, c["placed"]["z"].AsFloat, 4);
                Assert.Equal(1f, cam.transform.position.x, 4);
                Assert.False(c["adjusted"].AsBool);
                Assert.Equal(0, c["adjustments"].Count);
                Assert.False(c["avoid"].AsBool);
                Assert.True(c["embedded"].AsBool);
                Assert.Equal("Room", c["embeddedInAtom"].Value);
                AssertHonest(c);
            }
        }

        [Fact]
        public void A_pull_in_is_an_occlusion_adjustment()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = Owned("wall", Room(w));
                Physics.Stub_SphereCastDistance = 0.5f;
                JSONNode c = Ok(w, Place(0f, 1.6f, 1f));
                Assert.True(c["pulledInForOcclusion"].AsBool);
                Assert.Equal("occlusion", c["adjustments"][0]["reason"].Value);
                Assert.Equal("Room", c["adjustments"][0]["atom"].Value);
                Assert.Equal("wall", c["adjustments"][0]["collider"].Value);
                Assert.True(c["adjustments"][0]["movedM"].AsFloat > 0.1f);
                AssertHonest(c);
            }
        }

        [Fact]
        public void Avoid_false_with_a_blocker_does_not_move_and_says_noClearShot()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = Owned("wall", Room(w));
                Physics.Stub_SphereCastDistance = 0.5f;
                JSONClass a = Place(0f, 1.6f, 1f);
                a["avoid"] = "false";
                JSONNode c = Ok(w, a);
                Assert.Equal(1f, c["placed"]["z"].AsFloat, 4);
                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.True(c["noClearShot"].AsBool, c.ToString(""));
                Assert.Equal("Room", c["blockedByAtom"].Value);
                AssertHonest(c);
            }
        }

        [Fact]
        public void An_unmoved_camera_says_so()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                JSONNode c = Ok(w, Place(0f, 1.6f, 1f));
                Assert.False(c["adjusted"].AsBool);
                Assert.Equal(0, c["adjustments"].Count);
                Assert.False(c["embedded"].AsBool);
                AssertHonest(c);
            }
        }

        [Fact]
        public void Every_move_mode_reports_its_adjustments()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                var orbit = new JSONClass();
                orbit["mode"] = "orbit";
                orbit["subject"] = "Girl";
                orbit["yaw"].AsFloat = 30f;
                JSONNode o = Ok(w, orbit);
                Assert.Equal("embedded", o["adjustments"][0]["reason"].Value);
                AssertHonest(o);
                JSONNode f = Ok(w, CameraSubjectTests.Frame("Girl"));
                AssertHonest(f);
                Assert.True(f["adjusted"].AsBool);
            }
        }

        static Atom StageWindowCamera(VamWorld w, Vector3 pos, Vector3 forwardTarget)
        {
            var atom = new Atom { uid = "Cam", type = "WindowCamera" };
            var fc = new FreeControllerV3 { name = "control" };
            fc.transform.position = pos;
            fc.transform.forward = (forwardTarget - pos).normalized;
            atom.mainController = fc;
            atom.freeControllers = new[] { fc };
            w.Controller.Stub_Atoms["Cam"] = atom;
            return atom;
        }

        [Fact]
        public void A_scene_camera_is_exact_by_default_and_says_what_blocks_it()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                StageWindowCamera(w, new Vector3(0f, 1.5f, 0.155f), new Vector3(0f, 1.5f, 3f));
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = Owned("shelf", Room(w));
                Physics.Stub_SphereCastDistance = 0.5f;
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                JSONNode c = Ok(w, a);
                Assert.Equal(0.155f, c["placed"]["z"].AsFloat, 4);
                Assert.False(c["avoid"].AsBool);
                Assert.False(c["adjusted"].AsBool);
                Assert.True(c["noClearShot"].AsBool, c.ToString(""));
                Assert.True(c["embedded"].AsBool);
                AssertHonest(c);
                // The same meaning on a vantage: asked to avoid, it moves, and says why.
                var b = new JSONClass();
                b["mode"] = "scene-camera";
                b["avoid"] = "true";
                JSONNode moved = Ok(w, b);
                Assert.True(moved["adjusted"].AsBool);
                AssertHonest(moved);
            }
        }

        [Fact]
        public void A_scene_camera_takes_its_render_cameras_pose_and_roll()
        {
            using (var w = new VamWorld())
            {
                Camera view = Rig(w);
                Atom atom = StageWindowCamera(w, new Vector3(0f, 1.5f, 0.155f), new Vector3(0f, 1.5f, 3f));
                // The WindowCamera's own rendering camera, a little off its control, rolled.
                var render = new Camera();
                render.transform.position = new Vector3(0.05f, 1.55f, 0.2f);
                render.transform.forward = new Vector3(0f, 0f, 1f);
                var rolled = new Quaternion(0f, 0f, 0.0871557f, 0.9961947f);   // 10 deg roll
                render.transform.rotation = rolled;
                var cc = new CameraControl { cameraToControl = render, cameraFOV = 55f };
                atom.Stub_Storables["CameraControl"] = cc;
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                JSONNode c = Ok(w, a);
                Assert.Equal("camera", c["sceneCameraPoseFrom"].Value);
                Assert.Equal(0.05f, c["placed"]["x"].AsFloat, 4);
                Assert.Equal(1.55f, c["placed"]["y"].AsFloat, 4);
                Assert.Equal(0.2f, c["placed"]["z"].AsFloat, 4);
                Assert.Equal(rolled.z, view.transform.rotation.z, 5);
                Assert.Equal(rolled.w, view.transform.rotation.w, 5);
                Assert.Equal(55f, c["sceneCameraFov"].AsFloat, 3);
                Assert.Equal(2.2f, c["lookAt"]["z"].AsFloat, 3);   // 2 m along ITS forward
            }
        }

        [Fact]
        public void Without_a_CameraControl_the_control_pose_is_used_and_no_fov_is_invented()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                StageWindowCamera(w, new Vector3(0f, 1.5f, 0.155f), new Vector3(0f, 1.5f, 3f));
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                JSONNode c = Ok(w, a);
                Assert.Equal("control", c["sceneCameraPoseFrom"].Value);
                Assert.Equal(0.155f, c["placed"]["z"].AsFloat, 4);
                Assert.False(c["sceneCameraFov"] is JSONData, c.ToString(""));
            }
        }

        [Fact]
        public void A_scene_camera_aimed_at_a_subject_does_not_take_its_rotation()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Atom atom = StageWindowCamera(w, new Vector3(0f, 1.5f, 3f), new Vector3(0f, 1.5f, 10f));
                var render = new Camera();
                render.transform.position = new Vector3(0f, 1.5f, 3f);
                render.transform.rotation = new Quaternion(0f, 0f, 0.0871557f, 0.9961947f);
                atom.Stub_Storables["CameraControl"] = new CameraControl { cameraToControl = render };
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                a["subject"] = "Girl";
                Camera view = w.Controller.MonitorCenterCamera;
                Ok(w, a);
                // Aimed through LookRotation at her head (the stub records the last look forward),
                // and the WindowCamera's own (rolled) rotation is NOT laid over that aim.
                Assert.True(Quaternion.Stub_LastLookForward.z < -0.9f);
                Assert.NotEqual(0.0871557f, view.transform.rotation.z);
            }
        }

        [Fact]
        public void A_pov_is_exact_by_default()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Atom guy = CameraSubjectTests.StagePerson(w, "Guy", 1f);
                foreach (Rigidbody rb in guy.linkableRigidbodies)
                    rb.position = new Vector3(rb.position.x, rb.position.y, rb.position.z + 2f);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                var a = new JSONClass();
                a["mode"] = "pov";
                a["viewer"] = "Guy";
                a["subject"] = "Girl";
                JSONNode c = Ok(w, a);
                Assert.Equal(2f - 0.12f, c["placed"]["z"].AsFloat, 3);
                Assert.False(c["adjusted"].AsBool);
                Assert.True(c["embedded"].AsBool);
            }
        }

        // Review I3b: `embedded` is judged where the camera ENDED, not where it was asked to stand.
        [Fact]
        public void An_escape_that_clears_the_wall_says_embedded_false()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Collider locker = Owned("locker", Room(w));
                Physics.Stub_OverlapFor = p => p.x < 1.05f ? new[] { locker } : new Collider[0];
                JSONNode c = Ok(w, Place(1f, 1.6f, 1f));
                Assert.Equal("embedded", c["adjustments"][0]["reason"].Value);
                Assert.False(c["embedded"].AsBool, c.ToString(""));
                Assert.False(c["embeddedInAtom"] is JSONData);
            }
        }

        // Review round 2, M2: an escape under the epsilon is no move -- not made, not listed.
        [Fact]
        public void A_sub_epsilon_escape_is_not_listed()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                JSONClass a = Place(1f, 1.6f, 1f);
                a["radius"].AsFloat = 1e-5f;
                JSONNode c = Ok(w, a);
                Assert.False(c["adjusted"].AsBool, c.ToString(""));
                Assert.Equal(0, c["adjustments"].Count);
                Assert.True(c["embedded"].AsBool);
            }
        }

        // ...nor a pull-in under it (an obstacle met at the very end of a hair-thin sweep).
        [Fact]
        public void A_sub_epsilon_pull_in_is_not_listed()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                float len = new Vector3(0f, 0.2f, 1f).magnitude;
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = Owned("wall", Room(w));
                Physics.Stub_SphereCastDistance = len - 1e-5f;
                JSONClass a = Place(0f, 1.6f, 1f);
                a["radius"].AsFloat = 1e-5f;
                JSONNode c = Ok(w, a);
                Assert.False(c["pulledInForOcclusion"].AsBool, c.ToString(""));
                Assert.Equal(0, c["adjustments"].Count);
                Assert.False(c["adjusted"].AsBool);
            }
        }

        // Review I3c: a scene camera's rotation must not carry into the next move.
        [Fact]
        public void A_scene_cameras_rotation_does_not_leak_into_the_next_place()
        {
            using (var w = new VamWorld())
            {
                Camera view = Rig(w);
                Atom atom = StageWindowCamera(w, new Vector3(0f, 1.5f, 0.155f), new Vector3(0f, 1.5f, 3f));
                var render = new Camera();
                render.transform.position = new Vector3(0f, 1.5f, 0.155f);
                render.transform.forward = new Vector3(0f, 0f, 1f);
                render.transform.rotation = new Quaternion(0f, 0f, 0.0871557f, 0.9961947f);
                atom.Stub_Storables["CameraControl"] = new CameraControl { cameraToControl = render };
                var sc = new JSONClass();
                sc["mode"] = "scene-camera";
                Ok(w, sc);
                Assert.Equal(0.0871557f, view.transform.rotation.z, 5);
                Ok(w, Place(0f, 1.6f, 1f));
                Assert.NotEqual(0.0871557f, view.transform.rotation.z);
            }
        }

        // C-15 holds for an exact move too: a blocker on the arm, but the point IS seen.
        [Fact]
        public void Avoid_false_withdraws_noClearShot_when_a_key_point_is_seen()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 1f);
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = Owned("pole", Room(w));
                Physics.Stub_SphereCastDistance = 0.5f;
                JSONClass a = Place(0f, 1.6f, 1f);
                a["avoid"] = "false";
                var keys = new JSONArray();
                keys.Add(CameraSubjectTests.P(0f, 1.4f, 0f));
                a["keyPoints"] = keys;
                JSONNode c = Ok(w, a);
                Assert.Equal(1, c["visibleKeyPoints"].AsInt);
                Assert.False(c["noClearShot"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void Avoid_does_not_leak_into_the_next_call()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                JSONClass exact = Place(1f, 1.6f, 1f);
                exact["avoid"] = "false";
                Assert.False(Ok(w, exact)["adjusted"].AsBool);
                JSONNode next = Ok(w, Place(1f, 1.6f, 1f));
                Assert.True(next["avoid"].AsBool);
                Assert.True(next["adjusted"].AsBool, next.ToString(""));
            }
        }

        static JSONNode RunCapture(VamWorld w, JSONClass args)
        {
            JSONNode immediate = w.Bridge.T_CameraOp(args);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            JSONNode r = w.Bridge.LastReply;
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        // The capture routines run AFTER CameraOp has returned and reset its per-op state, so
        // they re-apply it around each placement (as they do the ignore list).
        [Fact]
        public void A_captured_move_or_view_set_keeps_the_calls_avoid()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                JSONClass place = Place(1f, 1.6f, 1f);
                place["avoid"] = "false";
                place["path"] = w.SavesPath("g040/place.jpg");
                JSONNode p = RunCapture(w, place);
                Assert.False(p["adjusted"].AsBool, p.ToString(""));
                Assert.Equal(1f, p["placed"]["x"].AsFloat, 4);

                JSONClass vs = CameraSubjectTests.ViewSet("Girl", "front");
                vs["avoid"] = "false";
                vs["path"] = w.SavesPath("g040/vs.jpg");
                JSONNode v = RunCapture(w, vs);
                Assert.False(v["angles"][0]["adjusted"].AsBool, v.ToString(""));
                Assert.False(v["avoid"].AsBool);
            }
        }

        [Fact]
        public void A_captured_scene_camera_keeps_its_rotation()
        {
            using (var w = new VamWorld())
            {
                Camera view = Rig(w);
                Atom atom = StageWindowCamera(w, new Vector3(0f, 1.5f, 0.155f), new Vector3(0f, 1.5f, 3f));
                var render = new Camera();
                render.transform.position = new Vector3(0f, 1.5f, 0.155f);
                render.transform.forward = new Vector3(0f, 0f, 1f);
                render.transform.rotation = new Quaternion(0f, 0f, 0.0871557f, 0.9961947f);
                atom.Stub_Storables["CameraControl"] = new CameraControl { cameraToControl = render };
                var a = new JSONClass();
                a["mode"] = "scene-camera";
                a["path"] = w.SavesPath("g040/scene.jpg");
                RunCapture(w, a);
                Assert.Equal(0.0871557f, view.transform.rotation.z, 5);
            }
        }

        [Fact]
        public void Avoid_on_get_or_reset_is_refused()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                foreach (string mode in new[] { "get", "reset" })
                {
                    var a = new JSONClass();
                    a["mode"] = mode;
                    a["avoid"] = "false";
                    JSONNode r = w.Bridge.T_CameraOp(a);
                    Assert.False(r["ok"].AsBool, r.ToString(""));
                    Assert.Equal("bad_request", r["category"].Value);
                    Assert.Contains("avoid", r["error"].Value);
                }
            }
        }

        [Fact]
        public void A_view_set_row_carries_its_adjustments()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Physics.Stub_OverlapColliders = new[] { Owned("locker", Room(w)) };
                JSONNode c = Ok(w, CameraSubjectTests.ViewSet("Girl", "front"));
                JSONNode row = c["angles"][0];
                Assert.True(row["adjusted"].AsBool, row.ToString(""));
                Assert.Equal("embedded", row["adjustments"][0]["reason"].Value);
                Assert.True(row["placed"] is JSONClass, row.ToString(""));
                Assert.True(row["embedded"].AsBool);
                Assert.Equal("Room", row["embeddedInAtom"].Value);
                Assert.True(row["requested"] is JSONClass, row.ToString(""));
                Assert.True(c["avoid"].AsBool);
                var exact = CameraSubjectTests.ViewSet("Girl", "front");
                exact["avoid"] = "false";
                JSONNode e = Ok(w, exact);
                Assert.False(e["angles"][0]["adjusted"].AsBool);
                Assert.Equal(0, e["angles"][0]["adjustments"].Count);
                Assert.False(e["avoid"].AsBool);
            }
        }
    }
}
